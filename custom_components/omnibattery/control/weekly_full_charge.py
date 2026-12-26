"""Weekly full charge management for Marstek Venus.

Owns:
- Day-based activation logic (is_active)
- Persistence of completion / registers-written across HA restarts
- Hardware register (44000) writes to allow charging to 100% on v2 batteries
- Completion detection (top-voltage measurement, 100% SOC, or BMS cutoff at 99%)
- Register restore and hysteresis re-enable on completion
- Mid-charge abort handling when day or feature flag changes

Weekly uses the same 100% top-voltage taper/measurement flow as a user-selected
max_soc=100. Active balancing, when desired, is provided by the optional
Home Assistant blueprint.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..infra.clock import local_now
from .charge_delay import _PROVISIONAL_ZERO_HOLD_HOUR, _energy_needed_kwh
from .pack_soc import cell_voltage_profile, control_vmax, soc_vs_ceiling
from ..const import (
    DEFAULT_WEEKLY_FULL_CHARGE_SKIP_RECENT_DAYS,
    DISCHARGE_ENGAGE_GRACE_S,
    DOMAIN,
    NORMAL_BALANCE_RECAL_CUTOFF_CYCLES,
    NOTIFICATION_ID_PREFIX,
    WEEKDAY_MAP,
)
from ..drivers.base import InverterStatus, can_take_setpoint
from ..notifications import WEEKLY_CHARGE, dismiss, notify, text
from ..solar_forecast import read_remaining_solar_kwh

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

# Battery power below this (W) is treated as "not charging" for BMS-cutoff detection.
_BMS_CUTOFF_POWER_W = 10
# Refusal samples (one per control cycle) required before declaring completion at
# 99%. Keep this shared with the Venus A/D retry-acceptance debounce.
_BMS_CUTOFF_REQUIRED_CYCLES = NORMAL_BALANCE_RECAL_CUTOFF_CYCLES
# A cutoff is also confirmed no sooner than this many seconds after its first
# refusal sample. The control cycle runs on every meter sample and on the 2s
# safety tick, so the sample count alone can pass within about 3s. Timed on the
# controller's clock, not by reading age: a driver that serves a cached device
# state makes every poll look fresh.
_BMS_CUTOFF_CONFIRM_S = 10
_OUTLOOK_NOTIFICATION_ID = f"{NOTIFICATION_ID_PREFIX}weekly_full_charge_solar"
_OUTLOOK_KEYS = ("solar_sufficient", "energy_needed_kwh", "net_solar_kwh")
# Default number of days before the target day during which reaching 100%
# skips that week's full charge (configurable via weekly_full_charge_skip_recent_days).
_SKIP_RECENT_FULL_DAYS = DEFAULT_WEEKLY_FULL_CHARGE_SKIP_RECENT_DAYS


class WeeklyFullChargeManager:
    """Manages weekly full charge state, persistence and register writes."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        controller: Any,
    ) -> None:
        self._hass = hass
        self._controller = controller
        # Bundled store: weekly charge flags + delay_unlocked + solar_t_start.
        # Format preserved for backward-compat with existing user installs.
        self._store = Store(hass, 1, f"{DOMAIN}.{config_entry.entry_id}.weekly_charge_state")
        # Per-battery debounce counter for BMS-cutoff detection (in-memory only).
        self._bms_cutoff_counts: dict[str, int] = {}
        # Re-apply the temporary 100% cutoff once per HA session.  This set is
        # intentionally not persisted: an empty set after restart makes the
        # active weekly run re-assert 100% while retaining the persisted
        # original SOC values for the eventual restore.
        self._cutoff_applied_names: set[str] = set()
        # Edge-trigger guard so the "already completed" debug line logs once per
        # completion, not once per is_active() call (called per-battery per-cycle).
        self._already_complete_logged = False
        # Battery name -> the last day it reached 100% (persisted).
        self._last_full: dict[str, date] = {}

    def _create_background_task(self, coroutine, name: str) -> asyncio.Task | None:
        """Create persistence work through the owning entry controller."""
        create = getattr(self._controller, "_create_entry_background_task", None)
        if callable(create):
            task = create(coroutine, name)
        else:
            hass = getattr(self, "_hass", None)
            if hass is None:
                close = getattr(coroutine, "close", None)
                if callable(close):
                    close()
                return None
            create = getattr(hass, "async_create_task", None)
            if callable(create):
                try:
                    task = create(coroutine, name=name)
                except TypeError:
                    task = create(coroutine)
            else:
                try:
                    task = asyncio.get_running_loop().create_task(coroutine, name=name)
                except TypeError:
                    task = asyncio.get_running_loop().create_task(coroutine)
        if isinstance(task, asyncio.Task):
            return task
        close = getattr(coroutine, "close", None)
        if callable(close):
            close()
        return None

    @property
    def store(self) -> Store:
        """Expose the underlying Store (for legacy attribute compatibility)."""
        return self._store

    def tick_bms_cutoff(self) -> None:
        """Update per-battery BMS-cutoff counters for the current cycle.

        Must be called exactly once per update cycle, unconditionally, at the
        top of handle_registers() before any early returns.  Both
        handle_registers() and _get_available_batteries() then query
        is_battery_full() as a read-only state check.
        """
        ctrl = self._controller
        self.is_active()  # side effect: day-boundary flag reset
        top_charge_manager = getattr(ctrl, "_max_soc_mgr", None)
        tick_retry_acceptance = getattr(
            top_charge_manager, "tick_bms_cutoff_retry_acceptance", None
        )
        if tick_retry_acceptance is not None:
            # The acceptance debounce must advance once here, not from
            # is_battery_full()/availability checks which can run repeatedly
            # during the same control cycle.
            tick_retry_acceptance()
        # Consecutive accepted-charge samples that must precede a counter reset.
        accept_counts = self.__dict__.setdefault("_bms_accept_counts", {})
        # When each battery's current charge command started, and when its
        # current run of refusal samples started (monotonic seconds).
        charge_commanded_at = self.__dict__.setdefault("_bms_charge_commanded_at", {})
        first_refusal_at = self.__dict__.setdefault("_bms_cutoff_first_at", {})
        now = monotonic()
        for c in ctrl.coordinators:
            commanded = getattr(c, "commanded_charge_power", 0) or 0
            if commanded > _BMS_CUTOFF_POWER_W:
                charge_commanded_at.setdefault(c.name, now)
            else:
                charge_commanded_at.pop(c.name, None)
            if getattr(c, "battery_manual_mode_enabled", False):
                # Individual manual mode owns the battery. Freeze its cutoff
                # evidence so weekly charge cannot classify or reconfigure it.
                continue
            if not can_take_setpoint(c):
                # Same reasoning, permanently: no command, no cutoff evidence.
                continue
            if not c.data:
                self._bms_cutoff_counts[c.name] = 0
                continue
            soc = c.data.get("battery_soc", 0)
            # Also arm the counter when cells are in the top taper zone regardless
            # of SOC — handles BMS coulomb drift where the BMS cuts at ~3.65 V but
            # reports e.g. 95-98% SOC. Not gated on weekly charge: an everyday BMS
            # cutoff below 99% during normal charging needs this too, otherwise the
            # charge hysteresis never latches and we keep commanding a refusing BMS.
            # control_vmax carries the coupled-pack qualifier this clause has
            # applied since #350: on a battery whose packs fill in sequence, a
            # pack that finished hours ago holds the top cell high while later
            # packs are still filling, so a lull in acceptance during a handover
            # would be counted as a cutoff at 89% SOC.
            vmax = control_vmax(c)
            in_taper_zone = (
                vmax is not None
                and vmax >= cell_voltage_profile(c).taper_entry_v
            )
            if soc >= 99 or in_taper_zone:
                power = c.data.get("battery_power", None)
                inv_state = c.data.get("inverter_state", None)
                inverter = c.driver.inverter_status(c.data)
                # A real top-of-charge cutoff only counts when we are actually
                # commanding the battery to charge but it refuses (≤10 W +
                # Standby). A battery that is merely idle — not allocated charge
                # this cycle (solar lull, PD prioritising another battery, or
                # already excluded as full) — reads the same ≤10 W + Standby
                # without being full. Gating on the commanded setpoint is what
                # separates a real BMS cut from "nobody asked it to charge", and
                # stops an idle battery from racking up cutoff cycles forever.
                cutoff = (
                    power is not None
                    and commanded > _BMS_CUTOFF_POWER_W
                    and power <= _BMS_CUTOFF_POWER_W
                    and (
                        inverter is InverterStatus.STANDBY
                        # Zendure's local API has no inverter_state field.  Its
                        # commanded setpoint is the equivalent idle guard, and
                        # the SOC >= 99 gate above prevents lower-SOC false hits.
                        or (
                            c.traits.cutoff_without_inverter_state
                            and inv_state is None
                            and soc >= 99
                        )
                    )
                )
                if cutoff and now - charge_commanded_at[c.name] < self._engage_grace_s(c):
                    # A battery starting from standby reads ≤10 W + Standby until it
                    # engages, which can take well over 10s, and its readings may
                    # predate the command. Neither proves a cutoff: freeze the
                    # counter until the engage grace has passed.
                    continue
                if cutoff:
                    accept_counts.pop(c.name, None)
                    count = self._bms_cutoff_counts.get(c.name, 0) + 1
                    if count == 1 or c.name not in first_refusal_at:
                        first_refusal_at[c.name] = now
                    refusing_s = now - first_refusal_at[c.name]
                    if count == _BMS_CUTOFF_REQUIRED_CYCLES and refusing_s < _BMS_CUTOFF_CONFIRM_S:
                        # Enough samples but not enough time: hold one short of
                        # confirmation, so a count at the threshold still means
                        # confirmed for every reader.
                        count -= 1
                    self._bms_cutoff_counts[c.name] = count
                    if count == 1:
                        _LOGGER.info(
                            "%s: SOC %d%%, commanded=%.0fW, power=%.1fW, inverter=Standby — "
                            "possible BMS cutoff, confirming (%d/%d cycles)",
                            c.name, soc, commanded, power, count, _BMS_CUTOFF_REQUIRED_CYCLES,
                        )
                    elif count == _BMS_CUTOFF_REQUIRED_CYCLES:
                        _LOGGER.info(
                            "%s: BMS cutoff confirmed at %d%% (%d cycles over %.0fs at ≤%.0fW + "
                            "Standby while commanded to charge)",
                            c.name, soc, count, refusing_s, _BMS_CUTOFF_POWER_W,
                        )
                elif power is not None and power > _BMS_CUTOFF_POWER_W:
                    # Battery is accepting charge → genuinely not full, but only
                    # once acceptance is sustained. A BMS that flaps Charge ↔
                    # Standby every few seconds at its cutoff (v3 at 88% with
                    # every cell full) never refuses 5 cycles in a row, and a
                    # one-sample reset kept it from ever confirming.
                    accepts = accept_counts.get(c.name, 0) + 1
                    accept_counts[c.name] = accepts
                    if accepts < _BMS_CUTOFF_REQUIRED_CYCLES:
                        continue
                    accept_counts.pop(c.name, None)
                    if self._bms_cutoff_counts.get(c.name, 0) > 0:
                        _LOGGER.debug(
                            "%s: BMS cutoff condition cleared (charging at %.1fW) — "
                            "resetting counter",
                            c.name, power,
                        )
                    self._bms_cutoff_counts[c.name] = 0
                # else: idle / not commanded to charge this cycle — freeze the
                # counter (neither increment nor reset) so a confirmed cutoff
                # latches through the charge-exclusion that follows it (a full
                # battery stops being commanded, which would otherwise reset it).
            else:
                self._bms_cutoff_counts[c.name] = 0
                accept_counts.pop(c.name, None)

    @staticmethod
    def _engage_grace_s(coordinator: Any) -> float:
        """Return how long a new charge command may go undelivered while engaging."""
        engage_grace_s = getattr(
            getattr(coordinator, "capabilities", None), "engage_grace_s", None
        )
        return DISCHARGE_ENGAGE_GRACE_S if engage_grace_s is None else engage_grace_s

    def reset_bms_cutoff_confirmation(self, coordinator: Any) -> None:
        """Forget a provisional cutoff before the one-shot retry begins."""
        self._bms_cutoff_counts.pop(getattr(coordinator, "name", coordinator), None)
        # Accept older/test state keyed directly by coordinator identity.
        self._bms_cutoff_counts.pop(coordinator, None)

    def is_battery_full(self, coordinator: Any) -> bool:
        """Return True if this battery counts as fully charged.

        The cutoff counter is advanced only by tick_bms_cutoff(); a provisional
        Venus A/D cutoff may be promoted to the one-shot retry here before the
        battery is considered complete.
        Used by both handle_registers() (weekly completion) and
        _get_available_batteries() (normal max_soc=100% case).
        """
        if getattr(coordinator, "battery_manual_mode_enabled", False):
            return False
        if not can_take_setpoint(coordinator):
            # Never charged, so never "full": a battery Omnibattery only
            # observes must not hold the weekly run open waiting for a top of
            # charge this integration is not driving towards.
            return False
        if not coordinator.data:
            return False
        # The least full pack decides on a coupled-pack battery: its aggregate
        # reaches 100% while a later pack is still filling (issue #350). Returns
        # the aggregate unchanged for every battery without per-pack telemetry.
        soc = soc_vs_ceiling(coordinator, coordinator.data.get("battery_soc", 0))
        top_charge_manager = getattr(self._controller, "_max_soc_mgr", None)
        prepare_retry = getattr(top_charge_manager, "prepare_bms_cutoff_retry", None)
        if prepare_retry is not None:
            retry_state = prepare_retry(coordinator)
            if retry_state in {"pending", "active"}:
                # A provisional first refusal must neither complete a weekly
                # charge nor block the normal path permanently.
                return False
        if soc >= 100:
            # Venus A/D can expose 100% as soon as the first coupled pack is
            # full. When the voltage taper is active, let the top-charge path
            # keep the command alive until the shared BMS detector confirms the
            # real cutoff for all packs.
            should_charge_to_bms = getattr(
                top_charge_manager, "should_charge_to_bms_cutoff", None
            )
            if should_charge_to_bms is not None and should_charge_to_bms(coordinator, 100):
                return False
            return True
        # BMS cutoff confirmed — safe without SOC gate because tick_bms_cutoff
        # only increments the counter when soc >= 99 OR (weekly active AND cells
        # in taper zone), so the count is 0 outside those conditions.
        return self._bms_cutoff_counts.get(coordinator.name, 0) >= _BMS_CUTOFF_REQUIRED_CYCLES

    def is_bms_cutoff_confirmed(self, coordinator: Any) -> bool:
        """Return only the debounced BMS-cutoff state, independent of SOC."""
        return self._bms_cutoff_counts.get(coordinator.name, 0) >= _BMS_CUTOFF_REQUIRED_CYCLES

    def _sunrise_on(self, day: date) -> datetime | None:
        """Local sunrise on ``day`` (naive), or None when it cannot be told."""
        tracker = getattr(self._controller, "_consumption_tracker", None)
        calculate = getattr(tracker, "calculate_sunrise", None)
        if not callable(calculate):
            return None
        try:
            hours = calculate(day)
        except Exception:  # noqa: BLE001
            return None
        if hours is None:
            return None
        return datetime.combine(day, datetime.min.time()) + timedelta(hours=float(hours))

    def window_end(self, now: datetime) -> datetime | None:
        """When the current charge window ends: the sunrise after the target day.

        The remaining gap is bought after the target day's sun has set, so the
        cheap hours of the night after it belong to the same run. Without a
        known sunrise the window ends at midnight, as it always did. Returned in
        ``now``'s timezone (naive for a naive ``now``); None outside the window.
        """
        target_weekday = WEEKDAY_MAP[self._controller.weekly_full_charge_day]
        local = now.replace(tzinfo=None) if now.tzinfo else now
        if local.weekday() == target_weekday:
            day_after = local.date() + timedelta(days=1)
        elif self.in_overnight_extension(local):
            day_after = local.date()
        else:
            return None
        end = self._sunrise_on(day_after) or datetime.combine(day_after, datetime.min.time())
        return end.replace(tzinfo=now.tzinfo) if now.tzinfo else end

    def in_overnight_extension(self, now: datetime) -> bool:
        """True in the night after the target day, before its sunrise."""
        target_weekday = WEEKDAY_MAP[self._controller.weekly_full_charge_day]
        local = now.replace(tzinfo=None) if now.tzinfo else now
        if local.weekday() != (target_weekday + 1) % 7:
            return False
        end = self._sunrise_on(local.date())
        return end is not None and local < end

    def run_date(self, now: datetime | None = None) -> date:
        """The target day the skip verdict counts from: today on the target
        day, yesterday in the night after it, otherwise the next one. Fixed
        through the whole run, so the verdict does not move during it."""
        now = now or local_now()
        local = now.replace(tzinfo=None) if now.tzinfo else now
        today = local.date()
        if self.in_overnight_extension(local):
            return today - timedelta(days=1)
        target_weekday = WEEKDAY_MAP[self._controller.weekly_full_charge_day]
        return today + timedelta(days=(target_weekday - today.weekday()) % 7)

    def _skip_recent_days(self) -> int:
        """Return configured lookback days for skipping weekly full charge (0 = never skip)."""
        raw = getattr(
            self._controller,
            "weekly_full_charge_skip_recent_days",
            DEFAULT_WEEKLY_FULL_CHARGE_SKIP_RECENT_DAYS,
        )
        return max(0, int(DEFAULT_WEEKLY_FULL_CHARGE_SKIP_RECENT_DAYS if raw is None else raw))

    @staticmethod
    def _recently_full(
        last_full: date | None,
        run: date,
        skip_days: int = _SKIP_RECENT_FULL_DAYS,
    ) -> bool:
        if skip_days <= 0:
            return False
        return last_full is not None and (
            run - timedelta(days=skip_days) <= last_full <= run - timedelta(days=1)
        )

    def skips(self, coordinator: Any) -> bool:
        """True when this battery keeps its normal ceiling this week: it
        reached 100% within the configured days before the target day. The
        force button charges every battery."""
        last_full = getattr(self, "_last_full", None)
        if not last_full or getattr(self._controller, "_force_full_charge", False):
            return False
        seen = last_full.get(getattr(coordinator, "name", None))
        return seen is not None and self._recently_full(
            seen, self.run_date(), self._skip_recent_days()
        )

    def fleet_skips(self) -> bool:
        """True when every battery the run would charge skips it."""
        if not getattr(self, "_last_full", None):
            return False
        batteries = [
            c
            for c in getattr(self._controller, "coordinators", None) or ()
            if not getattr(c, "battery_manual_mode_enabled", False) and can_take_setpoint(c)
        ]
        return bool(batteries) and all(self.skips(c) for c in batteries)

    def _record_full(self) -> None:
        """Note the batteries at 100% today. ``soc_vs_ceiling``, not
        ``is_battery_full``: a BMS cutoff far below 100% (#884) is the battery
        that needs the weekly charge."""
        last_full = self.__dict__.setdefault("_last_full", {})
        now = local_now()
        today = now.date()
        changed = False
        for c in getattr(self._controller, "coordinators", None) or ():
            data = getattr(c, "data", None)
            if not data or soc_vs_ceiling(c, data.get("battery_soc") or 0) < 100:
                continue
            seen = last_full.get(c.name)
            if seen == today:
                continue
            run = self.run_date(now)
            if today >= run and self._recently_full(seen, run, self._skip_recent_days()):
                # A skipped battery its sun fills during the run stays
                # skipped: the run must not start in the middle of the day.
                continue
            last_full[c.name] = today
            changed = True
        if changed:
            self._create_background_task(
                self.save_state(), "omnibattery_weekly_charge_state_save"
            )

    def _skipped_status(self) -> dict:
        """``{battery: {"skipped_last_full": day}}`` for the status sensor."""
        last_full = getattr(self, "_last_full", None) or {}
        return {
            c.name: {"skipped_last_full": last_full[c.name].isoformat()}
            for c in getattr(self._controller, "coordinators", None) or ()
            if self.skips(c)
        }

    def reset_run(self, reason: str) -> None:
        """Drop the current run: its day changed or the feature was turned off.

        A charge still in progress gets its hardware restored on the next
        cycle. A "Skipped" or "Complete" status belongs to the old day: left in
        place, the status sensor showed it until the new day's window.
        """
        ctrl = self._controller
        _LOGGER.info("Weekly Full Charge: %s - resetting completion state", reason)
        if ctrl.weekly_full_charge_registers_written and not ctrl.weekly_full_charge_complete:
            _LOGGER.info("Weekly Full Charge: Mid-charge abort detected - hardware restore pending")
            ctrl._weekly_charge_needs_restore = True
        ctrl.weekly_full_charge_complete = False
        ctrl.weekly_full_charge_registers_written = False
        status = ctrl._weekly_charge_status
        if status.get("state") in ("Skipped", "Complete"):
            status["state"] = "Idle"
            status.pop("completion_reason", None)
            status.pop("batteries", None)
        # A restart later today would otherwise restore the old day's run.
        self._create_background_task(
            self.save_state(), "omnibattery_weekly_charge_state_save"
        )

    def is_active(self) -> bool:
        """Check if weekly full charge is currently active.

        Returns True if:
        - Feature is enabled
        - It is the selected day, or the night after it before sunrise
        - NOT all batteries have reached 100% yet
        - At least one battery did not reach 100% in the 3 days before it

        Also handles the end of that window to reset the flags.
        """
        ctrl = self._controller
        if not ctrl.weekly_full_charge_enabled:
            return False

        # Re-arm the "already completed" edge-trigger log whenever completion clears
        # (day boundary, feature toggle, force-charge reset — wherever it happens).
        if not ctrl.weekly_full_charge_complete:
            self._already_complete_logged = False

        now = local_now()
        current_weekday = now.weekday()
        target_weekday = WEEKDAY_MAP[ctrl.weekly_full_charge_day]

        overnight = self.in_overnight_extension(now)
        in_window = current_weekday == target_weekday or overnight
        was_in_window = ctrl.last_checked_weekday is not None and (
            ctrl.last_checked_weekday == target_weekday
            or getattr(self, "_last_check_overnight", False)
        )

        # Handle the end of the window: the target day and, while the sunrise
        # is known, the night after it.
        if was_in_window and not in_window:
            # Just left the window - reset flags for next week
            _LOGGER.info("Weekly Full Charge: Exited %s, resetting flags for next week",
                        ctrl.weekly_full_charge_day.upper())
            if ctrl.weekly_full_charge_registers_written and not ctrl.weekly_full_charge_complete:
                # The charge may not have reached its completion condition
                # before the window closed. Resetting the flags alone would
                # leave a Zendure socSet=100 in place until the next weekly run.
                ctrl._weekly_charge_needs_restore = True
                _LOGGER.info(
                    "Weekly Full Charge: Mid-charge day rollover detected - hardware restore pending"
                )
            ctrl.weekly_full_charge_complete = False
            ctrl.weekly_full_charge_registers_written = False
            ctrl._force_full_charge = False
            ctrl._weekly_charge_status["state"] = "Idle"
            ctrl._weekly_charge_status.pop("completion_reason", None)
            self._clear_solar_outlook()
            # Save the cleared state asynchronously (don't await to avoid blocking)
            self._create_background_task(
                self.save_state(), "omnibattery_weekly_charge_state_save"
            )

        ctrl.last_checked_weekday = current_weekday
        self._last_check_overnight = overnight

        # Force full charge button overrides the day check
        if ctrl._force_full_charge:
            if ctrl.weekly_full_charge_complete:
                return False
            return True

        if not in_window:
            return False

        if ctrl.weekly_full_charge_complete:
            if not self._already_complete_logged:
                _LOGGER.debug("Weekly Full Charge: On target day but already completed - using normal max_soc")
                self._already_complete_logged = True
            return False

        status = ctrl._weekly_charge_status
        if self.fleet_skips():
            # Every battery reached 100% in the last days: no run this week.
            status["state"] = "Skipped"
            return False
        if status.get("state") == "Skipped":
            status["state"] = "Idle"

        # Active: on target day and not yet complete
        return True

    def update_solar_outlook(self, batteries: list) -> None:
        """Will today's remaining sun alone fill ``batteries`` to 100%? (#876)

        Publishes ``solar_sufficient`` (absent = unknown) and the kWh behind it
        on the weekly status sensor, so an automation can buy the gap from the
        grid, and notifies once per run while Predictive Charging, the only
        built-in grid path, is off. Bare balance, no safety factor: False means
        the forecast does not cover the gap. Recomputed only when the remaining
        forecast moves by more than 0.25 kWh.
        """
        ctrl = self._controller
        now = dt_util.now()
        # After the target day, "remaining today" is tomorrow's sun: keep the verdict.
        if self.in_overnight_extension(now):
            return
        forecast = read_remaining_solar_kwh(ctrl.hass, ctrl, now=now, update_controller=False)
        if forecast.source == "fallback":
            return  # no forecast sensor, or briefly unavailable: keep the last verdict
        solar_kwh = forecast.remaining_kwh
        now_h = now.hour + now.minute / 60.0
        if solar_kwh <= 1e-9 and now_h < _PROVISIONAL_ZERO_HOLD_HOUR:
            return  # the provider has not published today's budget yet (#457)
        cached = getattr(self, "_outlook_forecast_kwh", None)
        if cached is not None and abs(solar_kwh - cached) <= 0.25:
            return
        tracker = ctrl._consumption_tracker
        if ctrl._solar_t_start is not None:
            t_end = tracker.estimate_t_end()
        else:
            # No solar start yet: before the morning's detection, and all day
            # with Charge Delay off, which is what detects it. Use the sunrise,
            # as the detection's own fallback does.
            sunrise = tracker.calculate_sunrise()
            if sunrise is None:
                return  # no location, or polar night/day: try again next cycle
            t_end = 2 * tracker.calculate_solar_noon() - sunrise
        self._outlook_forecast_kwh = solar_kwh

        # Same inputs as the charge delay's solar balance (charge_delay.py).
        delay = ctrl._charge_delay_mgr
        solar_kwh -= delay._excluded_claim_kwh(solar_kwh)
        profile = delay._profile_forecast_between(now_h, t_end)
        if profile is not None:
            consumption_kwh = profile.energy_kwh
        else:
            window_h = tracker.get_consumption_window_hours_per_day()
            consumption_kwh = (
                tracker.get_avg_daily_consumption()
                * tracker.consumption_window_hours_in_range(now_h, t_end)
                / window_h
                if window_h > 0 and t_end > now_h
                else 0.0
            )
        needed_kwh = max(0.0, _energy_needed_kwh(batteries, 100))
        net_kwh = solar_kwh - consumption_kwh
        sufficient = needed_kwh <= 0 or net_kwh >= needed_kwh
        status = ctrl._weekly_charge_status
        changed = status.get("solar_sufficient") != sufficient
        status.update(
            solar_sufficient=sufficient,
            energy_needed_kwh=round(needed_kwh, 2),
            net_solar_kwh=round(net_kwh, 2),
        )
        _LOGGER.log(
            logging.INFO if changed else logging.DEBUG,
            "Weekly Full Charge: solar outlook net=%.2f kWh vs needed=%.2f kWh -> %s",
            net_kwh, needed_kwh, "sufficient" if sufficient else "insufficient",
        )
        notified = getattr(self, "_outlook_notified", False)
        if sufficient and notified:
            # A late or revised forecast now covers the gap: the warning is wrong.
            # The flag stays set, so a forecast hovering at the edge warns once a run.
            dismiss(ctrl.hass, _OUTLOOK_NOTIFICATION_ID)
        if sufficient or notified or ctrl.predictive_charging_enabled:
            return
        self._outlook_notified = True
        notify(
            ctrl.hass,
            WEEKLY_CHARGE,
            _OUTLOOK_NOTIFICATION_ID,
            text(ctrl.hass, "weekly.title"),
            text(
                ctrl.hass,
                "weekly.not_enough_solar",
                net=net_kwh,
                needed=needed_kwh,
            ),
        )

    def _clear_solar_outlook(self) -> None:
        """Drop the run's solar verdict and its notification."""
        for key in _OUTLOOK_KEYS:
            self._controller._weekly_charge_status.pop(key, None)
        self._outlook_forecast_kwh = None
        if getattr(self, "_outlook_notified", False):
            self._outlook_notified = False
            dismiss(self._controller.hass, _OUTLOOK_NOTIFICATION_ID)

    async def load_state(self) -> None:
        """Load persisted weekly charge state from storage.

        This ensures that if Home Assistant is reloaded after the weekly charge
        completes, the system remembers not to restart the charging process.
        """
        ctrl = self._controller
        if not ctrl.weekly_full_charge_enabled:
            return

        try:
            data = await self._store.async_load()
            if data is None:
                _LOGGER.debug("Weekly Full Charge: No persisted state found")
                return

            # Outside the run's own state below: the history decides next week.
            last_full = self.__dict__.setdefault("_last_full", {})
            last_full.clear()
            stored_full = data.get("last_full")
            for name, day in (stored_full.items() if isinstance(stored_full, dict) else ()):
                try:
                    last_full[str(name)] = date.fromisoformat(day)
                except (TypeError, ValueError):
                    continue

            now = local_now()
            today = now.date()
            stored_date = data.get("date")
            # A run saved on the target day carries on in the night after it.
            same_run = stored_date == today.isoformat() or (
                stored_date == (today - timedelta(days=1)).isoformat()
                and self.in_overnight_extension(now)
            )

            # Only restore state if saved on the same calendar date (prevents last week's
            # completion from being incorrectly restored on the same weekday next week)
            if same_run:
                ctrl.weekly_full_charge_complete = data.get("complete", False)
                ctrl.weekly_full_charge_registers_written = data.get("registers_written", False)
                # Restore visible status so the sensor reflects the correct state immediately.
                # (handle_registers() will also correct it on the next tick, but this avoids
                # a transient "Idle" flash and is correct for the "Complete" case too.)
                saved_state = data.get("state")
                if saved_state:
                    ctrl._weekly_charge_status["state"] = saved_state
                # Restore delay state
                ctrl._charge_delay_unlocked = data.get("delay_unlocked", False)
                ctrl._solar_t_start = data.get("solar_t_start")
                ctrl._weekly_charge_needs_restore = bool(data.get("restore_pending", False))
                self._restore_saved_max_soc(data.get("saved_max_soc"))
                getattr(self, "_cutoff_applied_names", set()).clear()
                _LOGGER.info(
                    "Weekly Full Charge: Restored state - complete=%s, "
                    "registers_written=%s, delay_unlocked=%s, restore_pending=%s",
                    ctrl.weekly_full_charge_complete,
                    ctrl.weekly_full_charge_registers_written,
                    ctrl._charge_delay_unlocked,
                    ctrl._weekly_charge_needs_restore,
                )
            else:
                # A run may span midnight, or HA may restart the next day. The
                # normal same-day restoration path cannot run in that case, so
                # carry the original limits forward and restore them before the
                # next weekly evaluation.
                restore_pending = bool(data.get("restore_pending", False))
                unfinished_run = bool(data.get("registers_written", False)) and not data.get("complete", False)
                self._restore_saved_max_soc(data.get("saved_max_soc"))
                getattr(self, "_cutoff_applied_names", set()).clear()
                if restore_pending or unfinished_run:
                    ctrl.weekly_full_charge_complete = bool(data.get("complete", False))
                    ctrl.weekly_full_charge_registers_written = False
                    ctrl._weekly_charge_needs_restore = True
                    ctrl._weekly_charge_status["state"] = (
                        "Complete" if ctrl.weekly_full_charge_complete else "Idle"
                    )
                    _LOGGER.info(
                        "Weekly Full Charge: Stored state from %s needs cutoff restoration before continuing",
                        stored_date,
                    )
                else:
                    _LOGGER.debug("Weekly Full Charge: Stored state is from %s, today is %s - ignoring",
                                  stored_date, today.isoformat())

        except Exception as e:
            _LOGGER.error("Weekly Full Charge: Failed to load persisted state: %s", e)

    async def save_state(self) -> None:
        """Save weekly charge state to persistent storage."""
        ctrl = self._controller
        if not ctrl.weekly_full_charge_enabled:
            return

        try:
            now = local_now()
            data = {
                "complete": ctrl.weekly_full_charge_complete,
                "registers_written": ctrl.weekly_full_charge_registers_written,
                "state": ctrl._weekly_charge_status.get("state", "Idle"),
                "restore_pending": bool(getattr(ctrl, "_weekly_charge_needs_restore", False)),
                "saved_max_soc": dict(getattr(ctrl, "_weekly_charge_saved_max_soc", {})),
                "last_full": {
                    name: day.isoformat()
                    for name, day in (getattr(self, "_last_full", None) or {}).items()
                },
                "date": now.date().isoformat(),
                "timestamp": now.isoformat(),
                # Delay state (bundled in the same store for legacy reasons)
                "delay_unlocked": ctrl._charge_delay_unlocked,
                "solar_t_start": ctrl._solar_t_start,
            }
            await self._store.async_save(data)
            _LOGGER.debug("Weekly Full Charge: Saved state to storage")
        except Exception as e:
            _LOGGER.error("Weekly Full Charge: Failed to save state: %s", e)

    async def async_flush_state(self) -> None:
        """Persist the coherent weekly state during config-entry unload."""
        await self.save_state()

    def _restore_saved_max_soc(self, stored: Any) -> None:
        """Restore per-battery SOC values saved before a 100% override."""
        saved = getattr(self._controller, "_weekly_charge_saved_max_soc", None)
        if saved is None:
            return
        saved.clear()
        if not isinstance(stored, dict):
            return
        for name, value in stored.items():
            try:
                value_int = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= value_int <= 100:
                saved[str(name)] = value_int

    @staticmethod
    def _original_max_soc(coordinator: Any) -> int:
        """The ceiling to restore after the run.

        A battery that reports its own Target SOC (Zendure: ``socSet``) is
        restored to what it reported before the raise. The integration's stored
        config may be older, because the device's own Target SOC entity writes
        only the device.
        """
        if coordinator.driver.device_max_soc(
            getattr(coordinator, "data", None) or {}
        ) is not None:
            try:
                live = int(getattr(coordinator, "max_soc", 100))
            except (TypeError, ValueError):
                live = 100
            if 0 < live < 100:
                return live
        return WeeklyFullChargeManager._get_configured_max_soc(coordinator)

    @staticmethod
    def _get_configured_max_soc(coordinator: Any) -> int:
        """Return the persisted user ceiling before falling back to live telemetry."""
        fallback = getattr(coordinator, "max_soc", 100)
        config_entry = getattr(coordinator, "_config_entry", None)
        entry_data = getattr(config_entry, "data", {})
        battery_configs = entry_data.get("batteries", []) if isinstance(entry_data, dict) else []
        for battery_config in battery_configs:
            if battery_config.get("name") == getattr(coordinator, "name", None):
                fallback = battery_config.get("max_soc", fallback)
                break
        try:
            return max(0, min(100, int(fallback)))
        except (TypeError, ValueError):
            return 100

    async def _restore_hardware_cutoffs(self, reason: str) -> bool:
        """Restore saved hardware SOC cutoffs and report whether all writes worked."""
        ctrl = self._controller
        all_ok = True
        saved = getattr(ctrl, "_weekly_charge_saved_max_soc", {})
        for coordinator in ctrl.coordinators:
            if getattr(coordinator, "battery_manual_mode_enabled", False):
                continue
            if not can_take_setpoint(coordinator):
                continue
            if ctrl._is_backup_function_active(coordinator):
                continue
            if not coordinator.capabilities.hardware_soc_cutoff:
                _LOGGER.debug(
                    "%s: No hardware cutoff to restore (software-enforced battery)",
                    coordinator.name,
                )
                continue
            if saved and coordinator.name not in saved:
                # Never raised to 100% (the run skipped it): nothing to put
                # back. With no saved values at all (older state) every
                # battery goes back to its configured ceiling.
                continue

            original_max_soc = saved.get(
                coordinator.name, self._get_configured_max_soc(coordinator)
            )
            try:
                ok = await coordinator.set_charge_cutoff(original_max_soc)
            except Exception as e:
                ok = False
                _LOGGER.error(
                    "%s: Failed to restore charging cutoff to %d%% after %s: %s",
                    coordinator.name,
                    original_max_soc,
                    reason,
                    e,
                )
            if ok:
                _LOGGER.info(
                    "%s: Restored hardware cutoff to %d%% after %s",
                    coordinator.name,
                    original_max_soc,
                    reason,
                )
            else:
                all_ok = False
                _LOGGER.error(
                    "%s: Charging cutoff restore to %d%% was rejected after %s; will retry",
                    coordinator.name,
                    original_max_soc,
                    reason,
                )
        return all_ok

    async def handle_registers(self) -> None:
        """Manage weekly full charge register writes and completion detection.

        Runs independently of control mode (predictive/normal) to ensure
        hardware registers are properly configured when weekly charge is active.

        Responsibilities:
        - Write register 44000 to 100% on first activation (v2 only)
        - Detect completion (all batteries at 100% or BMS cutoff at 99%)
        - Restore register 44000 to configured max_soc when complete
        - Re-enable hysteresis after completion
        """
        ctrl = self._controller

        # Always tick BMS-cutoff counters unconditionally — _get_available_batteries()
        # reads is_battery_full() later in the same cycle for the normal max_soc=100% case.
        self.tick_bms_cutoff()
        self._record_full()

        # Mid-charge abort: day changed (or feature disabled) while registers were already at 100%.
        # Restore hardware cutoff to max_soc before anything else.
        if ctrl._weekly_charge_needs_restore:
            _LOGGER.info("Weekly Full Charge: Restoring hardware cutoff registers after mid-charge abort")
            was_complete = ctrl.weekly_full_charge_complete
            restored = await self._restore_hardware_cutoffs("mid-charge abort")
            if not restored:
                await self.save_state()
                return
            ctrl._weekly_charge_saved_max_soc.clear()
            getattr(self, "_cutoff_applied_names", set()).clear()
            ctrl._weekly_charge_needs_restore = False
            if not was_complete:
                ctrl._weekly_charge_status["state"] = "Idle"
                ctrl._weekly_charge_status.pop("completion_reason", None)
            await self.save_state()

        if (
            not ctrl.weekly_full_charge_enabled and not ctrl._force_full_charge
        ) or not self.is_active():
            # A verdict left behind would keep an automation buying from the grid.
            self._clear_solar_outlook()
            if ctrl._weekly_charge_status.get("state") == "Skipped":
                ctrl._weekly_charge_status["batteries"] = self._skipped_status()
            return

        automatic_batteries = [
            coordinator
            for coordinator in ctrl.coordinators
            if not getattr(coordinator, "battery_manual_mode_enabled", False)
            and can_take_setpoint(coordinator)
        ]
        if not automatic_batteries:
            # Do not mark a weekly run as active when every battery is owned by
            # individual manual mode. Nothing may be written until a battery
            # returns to the automatic pool.
            ctrl._weekly_charge_status["state"] = "Idle"
            ctrl._weekly_charge_status.pop("completion_reason", None)
            self._clear_solar_outlook()
            return

        # Before the delay gate below: the verdict must not wait for a charge attempt.
        # A skipped battery is not part of the run: no 100% cutoff, no place
        # in its balance or in its completion.
        self.update_solar_outlook([c for c in automatic_batteries if not self.skips(c)])

        # Check if unified charge delay is active - if so, don't write registers yet
        # Skip delay logic when force button was pressed
        if (ctrl.charge_delay_enabled and not ctrl._charge_delay_unlocked
                and not ctrl._force_full_charge and not ctrl._balance_monitor_overrides_delay()
                and not getattr(ctrl, "_weekly_delay_released", False)):
            return  # Delay is handled by _is_charge_delayed() in _is_operation_allowed()

        # Write register 44000 to 100% on first activation (v2 only - v3 uses software enforcement).
        # Also re-write after HA restart: registers_written may be True (from persisted state)
        # but async_setup_entry wrote max_soc back to the hardware register.  The
        # in-memory _cutoff_applied_names set starts empty on every restart, so the
        # persisted original SOC can be retained while 100% is re-applied.
        applied_names = getattr(self, "_cutoff_applied_names", set())
        pending_hardware = {
            coordinator.name
            for coordinator in ctrl.coordinators
            if not getattr(coordinator, "battery_manual_mode_enabled", False)
            and can_take_setpoint(coordinator)
            and not ctrl._is_backup_function_active(coordinator)
            and coordinator.capabilities.hardware_soc_cutoff
            and not self.skips(coordinator)
        }
        need_write = (
            not ctrl.weekly_full_charge_registers_written
            or not ctrl._weekly_charge_saved_max_soc
            or bool(pending_hardware - applied_names)
        )
        if need_write:
            is_restart_reapply = ctrl.weekly_full_charge_registers_written
            if is_restart_reapply:
                _LOGGER.info("Weekly Full Charge: Re-applying 100%% cutoff after HA restart")
            else:
                _LOGGER.info("Weekly Full Charge: Activating for compatible batteries")
            for coordinator in ctrl.coordinators:
                if getattr(coordinator, "battery_manual_mode_enabled", False):
                    continue
                if not can_take_setpoint(coordinator):
                    continue
                if self.skips(coordinator):
                    continue
                if ctrl._is_backup_function_active(coordinator):
                    _LOGGER.debug("%s: Skipping weekly full charge - backup function is active", coordinator.name)
                    continue

                if not coordinator.capabilities.hardware_soc_cutoff:
                    _LOGGER.debug(
                        "%s: Weekly full charge - no hardware cutoff register (v3 battery). "
                        "Using software enforcement to 100%%.",
                        coordinator.name
                    )
                    # v3 batteries: mark as verified so the restart-proxy check doesn't
                    # loop forever when all coordinators are v3.
                    ctrl._weekly_charge_saved_max_soc.setdefault(
                        coordinator.name, int(coordinator.max_soc)
                    )
                    applied_names.add(coordinator.name)
                    continue

                # v2 batteries: write hardware register
                try:
                    # Save original max_soc before overwriting the hardware register.
                    # setdefault preserves the value restored from storage after HA
                    # restarts, when the live poll already reports 100%.
                    ctrl._weekly_charge_saved_max_soc.setdefault(
                        coordinator.name, self._original_max_soc(coordinator)
                    )
                    # Raise the hardware charging cutoff to 100%
                    ok = await coordinator.set_charge_cutoff(100)
                    if ok:
                        applied_names.add(coordinator.name)
                        _LOGGER.debug(
                            "%s: Set hardware charging cutoff to 100%% (saved original max_soc=%d%%)",
                            coordinator.name,
                            ctrl._weekly_charge_saved_max_soc[coordinator.name],
                        )
                    else:
                        _LOGGER.error(
                            "%s: Failed to set hardware charging cutoff to 100%%; will retry",
                            coordinator.name,
                        )
                except Exception as e:
                    _LOGGER.error("%s: Failed to write charging cutoff register: %s", coordinator.name, e)

            ctrl.weekly_full_charge_registers_written = True
            ctrl._weekly_charge_status["state"] = "Charging to 100%"
            ctrl._weekly_charge_status.pop("completion_reason", None)
            # Persist state so that the next restart can restore both registers_written
            # and the status field immediately.
            self._create_background_task(
                self.save_state(), "omnibattery_weekly_charge_state_save"
            )

        if hasattr(ctrl, "_normal_balance_reset_if_new_day"):
            ctrl._normal_balance_reset_if_new_day()

        # Completion: when every battery has reached the taper zone (top voltage
        # seen latch) or has a hardware/BMS full signal.  The 60-second delta-V
        # measurement in MaxSocChargeManager.handle_measurement continues as a
        # diagnostic but no longer gates completion.
        # An observed battery is left out of the completion test. The run ends
        # when every battery Omnibattery *charges* has reached the top; one it
        # cannot charge would never report full, and the run would stay pending
        # until the next sunrise cancelled it.
        batteries_with_data = [
            c
            for c in ctrl.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and can_take_setpoint(c)
            and not self.skips(c)
        ]
        all_batteries_full = bool(batteries_with_data) and all(
            self.is_battery_full(c)
            for c in batteries_with_data
        )

        ctrl._weekly_charge_status["batteries"] = {
            c.name: {
                "soc": (c.data or {}).get("battery_soc"),
                "bms_cutoff_cycles": self._bms_cutoff_counts.get(c.name, 0),
                "is_full": self.is_battery_full(c),
            }
            for c in ctrl.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and can_take_setpoint(c)
        }
        for name, skipped in self._skipped_status().items():
            ctrl._weekly_charge_status["batteries"].setdefault(name, {}).update(skipped)

        if all_batteries_full and not ctrl.weekly_full_charge_complete:
            await self._complete_weekly_charge("all_batteries_full")

    async def _complete_weekly_charge(self, reason: str) -> None:
        """Mark weekly full charge complete and restore configured limits."""
        ctrl = self._controller
        _LOGGER.info("Weekly Full Charge: Complete (%s) - reverting to configured limits", reason)
        ctrl.weekly_full_charge_complete = True
        ctrl._weekly_charge_status["state"] = "Complete"
        ctrl._weekly_charge_status["completion_reason"] = reason
        self._clear_solar_outlook()
        # D-9: the plan in force charges to 100 % and holds for the run;
        # re-plan now with max_soc (the configuration-change trigger, no settle).
        ctrl._dp_config_dirty = True
        ctrl._dp_config_dirty_at = 0.0
        completion_batteries: dict = {}
        for coordinator in ctrl.coordinators:
            if getattr(coordinator, "battery_manual_mode_enabled", False):
                continue
            if not can_take_setpoint(coordinator):
                continue
            if self.skips(coordinator):
                continue
            data = coordinator.data or {}
            soc = data.get("battery_soc")
            bms_cutoff_confirmed = self.is_battery_full(coordinator)
            if soc is not None and soc >= 100:
                per_battery_reason = "soc_100"
            elif bms_cutoff_confirmed:
                per_battery_reason = "bms_cutoff"
            else:
                per_battery_reason = "not_confirmed"
            completion_batteries[coordinator.name] = {
                "soc_at_completion": soc,
                "max_cell_voltage_at_completion": data.get("max_cell_voltage"),
                "completion_reason": per_battery_reason,
                "bms_cutoff_cycles": self._bms_cutoff_counts.get(coordinator.name, 0),
            }
        ctrl._weekly_charge_status["batteries"] = completion_batteries

        # Preserve the post-cutoff measurement request while clearing the
        # debounce counters used by the weekly completion detector. A Venus E
        # pack may be cut by its BMS below 3.60 V, so this is not exclusive to
        # the coupled Venus A/D path.
        measurement_state = getattr(
            ctrl, "_normal_balance_bms_cutoff_measurement", None
        )
        if measurement_state is not None:
            for coordinator in ctrl.coordinators:
                data = coordinator.data or {}
                profile = cell_voltage_profile(coordinator)
                try:
                    vmax = float(data.get("max_cell_voltage"))
                except (TypeError, ValueError):
                    vmax = None
                taper_latched = getattr(
                    ctrl, "_normal_balance_voltage_tapered", {}
                ).get(coordinator, False)
                in_taper_zone = (
                    profile is not None
                    and vmax is not None
                    and vmax >= profile.taper_entry_v
                )
                if (
                    self._bms_cutoff_counts.get(coordinator.name, 0)
                    >= _BMS_CUTOFF_REQUIRED_CYCLES
                    and (
                        coordinator.traits.bms_owns_top_cutoff
                        or in_taper_zone
                        or taper_latched
                    )
                ):
                    measurement_state[coordinator] = "pending"
        self._bms_cutoff_counts.clear()

        # Restore the saved hardware ceiling. Keep the saved values when a write
        # fails so the next control cycle can retry instead of silently
        # completing with the device still at 100%.
        restored = await self._restore_hardware_cutoffs("weekly charge completion")
        if restored:
            ctrl._weekly_charge_saved_max_soc.clear()
            getattr(self, "_cutoff_applied_names", set()).clear()
            ctrl._weekly_charge_needs_restore = False
        else:
            ctrl._weekly_charge_needs_restore = True

        # Clear the normal top-charge pause so next week starts fresh.

        # Fire a one-shot delta-V capture for batteries that did not complete
        # the 60-second diagnostic measurement (measurement is best-effort).
        measured = getattr(ctrl, "_normal_balance_last_delta_v", {})
        for coordinator in ctrl.coordinators:
            if getattr(coordinator, "battery_manual_mode_enabled", False):
                continue
            if not can_take_setpoint(coordinator):
                continue
            if self.skips(coordinator):
                continue
            if (
                measurement_state is not None
                and measurement_state.get(coordinator) == "pending"
            ):
                # A BMS cutoff measurement gets its 60 s rest window in the
                # normal measurement handler; do not replace it with the
                # immediate completion snapshot.
                continue
            if coordinator in measured:
                continue
            if not coordinator.data:
                continue
            try:
                vmax = float(coordinator.data.get("max_cell_voltage"))
                vmin = float(coordinator.data.get("min_cell_voltage"))
            except (TypeError, ValueError):
                continue
            soc = coordinator.data.get("battery_soc")
            _LOGGER.info(
                "%s: Recording top-balance snapshot at completion: vmax=%.3f vmin=%.3f delta=%.4f V",
                coordinator.name, vmax, vmin, round(vmax - vmin, 4),
            )
            ctrl._normal_balance_last_delta_v[coordinator] = round(vmax - vmin, 4)
            if ctrl._balance_monitor is not None:
                await ctrl._balance_monitor.async_record_top_balance_measurement(
                    coordinator,
                    vmax,
                    vmin,
                    soc,
                    phase="top_charge_taper_complete",
                )

        # Re-enable hysteresis for batteries that have it configured.
        for coordinator in ctrl.coordinators:
            if getattr(coordinator, "battery_manual_mode_enabled", False):
                continue
            if not can_take_setpoint(coordinator):
                continue
            if self.skips(coordinator):
                # Latched at its present SOC it would not charge again.
                continue
            if coordinator.enable_charge_hysteresis:
                coordinator._hysteresis_active = True
                current_soc = coordinator.data.get("battery_soc", 100) if coordinator.data else 100
                coordinator._hysteresis_base_soc = current_soc
                coordinator._hysteresis_latch_max_soc = coordinator.max_soc
                _LOGGER.debug(
                    "%s: Re-enabled hysteresis after weekly full charge (base SOC: %.1f%%)",
                    coordinator.name,
                    coordinator._hysteresis_base_soc,
                )

        await self.save_state()
