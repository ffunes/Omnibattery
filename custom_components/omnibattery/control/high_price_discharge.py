"""Deliberate export in high-price slots (#270, trigger 2).

The pure planner lives in ``pricing/high_price_discharge.py``; this module is
its runtime adapter. It builds the horizon it needs, caches the plan, and
turns the allocation covering *now* into a single setpoint override.

Three things are worth knowing before changing anything here.

**The timezone boundary is this module.** The planner rejects naive datetimes
and fails safe, because subtracting two aware datetimes that share a ``tzinfo``
object compares wall clocks: an hour across a DST change reads as 2 h or 0 h,
which over-sells or drops a slot. The price layer, on the other hand, is naive
local end to end (``calculations.py`` strips tzinfo in a dozen parsers). Fixing
that layer is a separate project, so the two meet here: everything below runs
on naive local wall clocks like its siblings, and :meth:`_aware` re-attaches
the local zone at the exact moment a value crosses into the planner.

**One entry point.** :meth:`refresh_override` runs synchronously from
``_refresh_operation_blockers`` every control cycle and rebuilds the plan
itself when the throttle is due. There is deliberately no async rebuild hook
and no ``mark_stale`` plumbing: the plan is re-derived when the configuration
it was built from changes (see ``_plan_config``), and withdrawal — the only
direction that matters for safety — happens on the very next cycle through the
guards, not through a rebuild.

**Every uncertainty removes the override.** A missing plan, a coverage gap, a
guard, an expired slot: all of them fall through to
``remove_setpoint_override`` before returning.
"""
from __future__ import annotations

import dataclasses
import logging
import math
from datetime import datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from ..infra.clock import local_now
from ..energy import effective_round_trip_efficiency
from ..const import PREDICTIVE_MODE_DYNAMIC_PRICING
from ..drivers.base import can_take_setpoint
from ..pricing import PriceSlot
from ..pricing.calculations import solar_safety_margin_kwh
from ..pricing.curtailment import distribute_solar_forecast
from ..pricing.discharge_reserve import consumption_by_slot
from ..pricing.plan_inputs import energy_over
from ..pricing.planned_load import planned_kwh
from ..pricing.high_price_discharge import (
    STATUS_FAIL_SAFE,
    STATUS_PLANNED,
    HighPriceDischargePlan,
    HorizonSlot,
    plan_high_price_discharge,
)
from ..solar_forecast import (
    async_fetch_energy_solar_forecast,
    get_configured_solar_forecast_sensor,
    periods_from_wh_hours,
    wh_period_ends,
    without_solar_off_hours,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

OVERRIDE_SOURCE = "high_price_discharge"

# Below both curtailment overrides on purpose. ``curtailment_negative_window``
# (6) forces 0 W precisely so nothing is injected while injection is penalised,
# and ``curtailment_predischarge`` (5) exports to avoid clipping losses that are
# already happening. Both are risk decisions; this one is an opportunity, and
# RF-034 puts the opportunity last. ``capacity_protection`` (10) still wins.
OVERRIDE_PRIORITY = 4

# A day-ahead curve and a consumption profile do not move on the 2.5 s control
# cycle. The live price is therefore revalidated at this cadence, not per cycle.
REBUILD_INTERVAL_S = 300.0

STATE_DISABLED = "disabled"
STATE_INVALID_CONFIGURATION = "invalid_configuration"
STATE_NO_DATA = "no_data"
STATE_BLOCKED = "blocked"
STATE_WAITING = "waiting"
STATE_ACTIVE = "active"

GUARD_NOT_ENABLED = "not_enabled"
GUARD_NO_MAX_POWER = "no_max_export_power"
GUARD_NO_PRICING = "no_pricing_manager"
GUARD_NO_PLAN = "no_plan"
GUARD_CHARGE_ORDER = "charge_order_active"
GUARD_WEEKLY_FULL_CHARGE = "weekly_full_charge"
GUARD_CURTAILMENT = "curtailment_active"
GUARD_CAPACITY_PROTECTION = "capacity_protection"
GUARD_MANUAL = "manual_control"
GUARD_DISCHARGE_BLOCKED = "discharge_blocked"
GUARD_GRID_METER = "invalid_grid_meter"
REASON_NO_ALLOCATION = "no_allocation_now"
REASON_PLANNED = "high_price_slot"

_CURTAILMENT_ACTIVE_STATES = frozenset({"protected_window", "predischarging"})
SOLAR_REFRESH_INTERVAL_S = 1800.0


def solar_wh_by_slot(slots: list, wh_hours: dict, horizon_end: datetime) -> dict:
    """Spread provider periods over the part of each slot after ``horizon_end``.

    Keys are period starts (lengths per :func:`wh_period_ends`); providers
    omit zero periods (Solcast), so a missing key inside the covered span is
    zero. Past the last period is unknown, never zero.
    """
    entries = []
    for timestamp, wh in wh_hours.items():
        try:
            moment = datetime.fromisoformat(timestamp)
            if moment.tzinfo is None:
                continue
            entries.append((dt_util.as_local(moment).replace(tzinfo=None), float(wh)))
        except (TypeError, ValueError):
            continue
    if not entries:
        return {}
    entries.sort()
    periods = [
        (moment, end, wh)
        for (moment, wh), end in zip(entries, wh_period_ends([m for m, _ in entries]))
    ]
    covered_end = periods[-1][1]
    result = {}
    for slot in slots:
        start = max(slot.start, horizon_end)
        if slot.end <= start or start >= covered_end:
            continue
        result[slot] = sum(
            wh * max(0.0, (min(slot.end, end) - max(start, moment))
                     .total_seconds()) / (end - moment).total_seconds()
            for moment, end, wh in periods
        ) / 1000.0
    return result


class HighPriceDischargeManager:
    """Sells stored energy into a price peak, one slot at a time."""

    def __init__(self, hass: "HomeAssistant", controller: Any) -> None:
        self._hass = hass
        self._controller = controller
        self._plan: HighPriceDischargePlan | None = None
        self._last_rebuild_mono: float | None = None
        self._plan_config: tuple | None = None
        self._solar_wh_hours: dict = {}
        self._solar_wh_fetched_mono: float | None = None
        self._solar_fetch_task = None
        self._status: dict[str, Any] = {
            "state": STATE_DISABLED,
            "reason": GUARD_NOT_ENABLED,
        }

    # ------------------------------------------------------------------
    # Public surface
    # ------------------------------------------------------------------

    @property
    def plan(self) -> HighPriceDischargePlan | None:
        return self._plan

    def get_status(self) -> dict[str, Any]:
        """Return the diagnostic snapshot (RF-037, RF-038)."""
        return dict(self._status)

    def feature_enabled(self) -> bool:
        """Return the complete scope gate (RF-001, RF-003, RF-004).

        Only dynamic pricing carries the forward import curve the buy-back
        threshold is computed from.
        """
        controller = self._controller
        return bool(
            (getattr(controller, "high_price_discharge_enabled", False)
             or getattr(controller, "high_price_surplus_export_enabled", False))
            and getattr(controller, "predictive_charging_enabled", False)
            and not getattr(controller, "predictive_charging_overridden", False)
            and getattr(controller, "predictive_charging_mode", None)
            == PREDICTIVE_MODE_DYNAMIC_PRICING
        )

    def clear_runtime(self, reason: str = "cleanup") -> None:
        """Drop the override outside the control cycle (RF-036, criterion 13).

        Withdrawal normally rides on the next :meth:`refresh_override`, but on
        unload there is no next cycle: the control timer and the entities are
        already going away. Named and shaped like its siblings on the pricing
        manager so the unload block reads as one list.
        """
        self._release(STATE_DISABLED, reason)

    def refresh_override(self) -> None:
        """Apply or withdraw the deliberate-export setpoint for this cycle."""
        if not self.feature_enabled():
            self._release(STATE_DISABLED, GUARD_NOT_ENABLED)
            return

        config = self._config()
        if config is None:
            self._release(STATE_INVALID_CONFIGURATION, GUARD_NO_MAX_POWER)
            return

        sales = getattr(self._controller, "_dp_plan_sales", None)
        if sales is not None:
            # Our own plan is not in force: the status must not show it (#1000).
            self._plan = None
            self._refresh_plan_sale(sales)
            return
        if getattr(self._controller, "_dp_startup_pending", False):
            # Fresh after a reload, the optimizer has not planned the sales yet:
            # selling from our own plan sold inside its holds (#1000).
            self._release(STATE_NO_DATA, GUARD_NO_PLAN)
            return

        self._maybe_rebuild(config)

        plan = self._plan
        if plan is None or plan.status == STATUS_FAIL_SAFE:
            self._release(
                STATE_NO_DATA, plan.reason if plan is not None else GUARD_NO_PLAN
            )
            return

        guard = self._block_guard()
        if guard is not None:
            self._release(STATE_BLOCKED, guard)
            return

        allocation = plan.allocation_at(self._aware(self._now()))
        if allocation is None or allocation.power_w <= 0:
            self._release(
                STATE_WAITING,
                plan.reason if plan.status != STATUS_PLANNED else REASON_NO_ALLOCATION,
            )
            return

        # A *net* grid target, not a battery target: while solar is already
        # exporting, PD credits it against this figure and the battery delivers
        # the remainder. The sale still happens at the planned power, the
        # contractual ceiling is never exceeded, and the battery keeps the
        # energy solar covered for it.
        self._controller.set_setpoint_override(
            OVERRIDE_SOURCE, -allocation.power_w, priority=OVERRIDE_PRIORITY
        )
        self._set_status(STATE_ACTIVE, REASON_PLANNED, power_w=-allocation.power_w)

    def _refresh_plan_sale(self, sales: dict) -> None:
        """Run the 2.0.0 optimizer's sale (step 7) through this override and
        all its guards. It sells while the reading is at least the whole
        percent of the lower end of the slot's projection: on the plan it runs
        the whole slot (planned = executed, measured), behind the plan it sells
        less, and it never goes more than one reading step past the plan. The
        lower end because a sale at the floor exports the sun and one whose
        extra sun charges the battery projects a rise: neither has energy to
        stop at. No all-or-nothing "on the plan's track" check: a 5 kW quarter
        is 12 points of a 10 kWh fleet and a 2-point margin skipped whole
        planned quarters."""
        controller = self._controller
        now = self._now()
        pricing = getattr(controller, "_pricing_mgr", None)
        slot = next((s for s in sales if s.start <= now < s.end), None)
        if slot is None or pricing is None:
            self._release(STATE_WAITING, REASON_NO_ALLOCATION)
            return
        guard = self._block_guard()
        if guard is not None:
            self._release(STATE_BLOCKED, guard)
            return
        ends = (pricing.projected_soc_now(slot.start), pricing.projected_soc_now(slot.end))
        stop_soc = None if None in ends else math.floor(min(ends) + 1e-9)
        coords = [
            c for c in controller.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and can_take_setpoint(c)
        ]
        current = (
            sum(float(c.data.get("battery_soc", 0) or 0) for c in coords) / len(coords)
            if coords else None
        )
        if stop_soc is None or current is None or current < stop_soc:
            self._release(STATE_WAITING, REASON_NO_ALLOCATION)
            return
        power_w = float(sales[slot]) * 1000.0
        controller.set_setpoint_override(OVERRIDE_SOURCE, -power_w, priority=OVERRIDE_PRIORITY)
        self._set_status(STATE_ACTIVE, REASON_PLANNED, power_w=-power_w)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _now(self) -> datetime:
        """Local wall clock, naive like the rest of the pricing layer."""
        return local_now()

    @staticmethod
    def _aware(moment: datetime) -> datetime:
        """Re-attach the local zone before a value crosses into the planner."""
        if moment.tzinfo is not None:
            return moment
        return moment.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)

    def _release(self, state: str, reason: str) -> None:
        self._controller.remove_setpoint_override(OVERRIDE_SOURCE)
        self._set_status(state, reason)

    def _config(self) -> tuple | None:
        """Return export power, margin, flags, safety margin and coverage, or None.

        RF-040: a positive export power is part of a valid activation, so zero
        is an invalid configuration rather than a silent no-op. ``power`` here
        is whatever the controller resolved: config_entry.data when the slider
        was touched, or the fleet's own discharge power otherwise (see
        ``default_high_price_discharge_max_power`` in ``const``). Zero only
        survives that resolution when no battery is configured yet, or the
        user explicitly set it, so this stays the correct guard either way.

        The margin is ``min_arbitrage_margin``, the knob the charge side already
        uses. Both ask the same question — does the spread repay the round trip
        — so a second per-kWh field would only let the two answers disagree.
        Unset (``None``) means no margin, exactly as when charging.
        """
        controller = self._controller
        try:
            power = float(
                getattr(controller, "high_price_discharge_max_power_w", 0.0) or 0.0
            )
            cost = float(getattr(controller, "min_arbitrage_margin", 0.0) or 0.0)
            safety_margin = float(
                getattr(controller, "_predictive_safety_margin_pct", 0.0) or 0.0
            )
        except (TypeError, ValueError):
            return None
        if not math.isfinite(power) or not math.isfinite(cost):
            return None
        if power <= 0 or cost < 0:
            return None
        return (
            power, cost,
            bool(getattr(controller, "high_price_discharge_enabled", False)),
            bool(getattr(controller, "high_price_surplus_export_enabled", False)),
            safety_margin,
            # Chronological coverage unless the plan may hold the battery for
            # later (#888): the previous allocator holds nothing (D2).
            getattr(controller, "_dp_plan_holds", None) is None,
            # The planned loads (evcc) the last plan reserved: a re-plan that
            # moves them rebuilds the sale.
            getattr(controller, "_dp_planned_loads", None) or (),
        )

    async def _fetch_solar_forecast(self) -> None:
        """Refresh the Energy dashboard hourly forecast for the configured sensor."""
        controller = self._controller
        sensor = (get_configured_solar_forecast_sensor(controller, "remaining")
                  or get_configured_solar_forecast_sensor(controller, "today"))
        self._solar_wh_hours = await async_fetch_energy_solar_forecast(self._hass, sensor)
        self._solar_wh_fetched_mono = monotonic()
        self._last_rebuild_mono = None

    def _maybe_rebuild(self, config: tuple) -> None:
        """Rebuild the plan when the throttle is due or the config changed."""
        if config[3] and (self._solar_wh_fetched_mono is None or
                          monotonic() - self._solar_wh_fetched_mono >= SOLAR_REFRESH_INTERVAL_S):
            if self._solar_fetch_task is None or self._solar_fetch_task.done():
                self._solar_fetch_task = self._hass.async_create_task(self._fetch_solar_forecast())
        due = (
            self._plan is None
            or self._last_rebuild_mono is None
            or self._plan_config != config
            or monotonic() - self._last_rebuild_mono >= REBUILD_INTERVAL_S
        )
        if not due:
            return

        self._last_rebuild_mono = monotonic()
        self._plan_config = config
        pricing = getattr(self._controller, "_pricing_mgr", None)
        if pricing is None:
            self._plan = None
            return

        now = self._now()
        try:
            # Between midnight and sunrise the night being protected ends at
            # *today's* sunrise; ``energy_horizon_end`` always answers the next
            # day's, which needs prices that are not published until ~13:00
            # and left the whole night in a coverage-gap fail-safe.
            horizon_end = pricing.energy_horizon_end(now - timedelta(days=1))
            if now >= horizon_end:
                horizon_end = pricing.energy_horizon_end(now)
            slots = self._build_horizon(pricing, now, horizon_end)
            # The safety margin is in the config only so a change rebuilds:
            # it reaches the plan through the slots' solar.
            (max_power_w, margin, trigger_2, trigger_1, _safety_margin, chronological_coverage,
             _planned_loads) = config
            plan = plan_high_price_discharge(
                slots,
                pricing._curtailment_battery_snapshots(),
                now=self._aware(now),
                horizon_end=self._aware(horizon_end),
                enabled=trigger_2,
                trigger_1_enabled=trigger_1,
                chronological_coverage=chronological_coverage,
                fill_slots=self._build_fill_slots(pricing, now, horizon_end) if trigger_1 else (),
                additional_cost_per_kwh=margin,
                max_export_power_w=max_power_w,
                # The grid import cap the planners read (#506).
                max_import_power_w=getattr(self._controller, "max_contracted_power", None),
                # Reuses the arbitrage knob rather than adding a second one.
                # It is the round trip, so it understates the AC energy a full
                # battery can deliver — the safe direction for a sale.
                discharge_efficiency=float(
                    effective_round_trip_efficiency(self._controller)[0] or 1.0
                ),
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("High-price discharge: plan rebuild failed: %s", err)
            self._plan = None
            return

        self._plan = plan
        _LOGGER.debug(
            "High-price discharge: rebuilt status=%s reason=%s slots=%d allocated=%.2f kWh",
            plan.status, plan.reason, len(slots), plan.total_allocated_kwh,
        )

    def _build_horizon(
        self, pricing: Any, now: datetime, horizon_end: datetime
    ) -> list[HorizonSlot]:
        """Build the atomic slot timeline the planner consumes.

        Returns an empty list — which the planner turns into a fail-safe —
        whenever a required source is missing, gapped or immature (RF-030).
        The export curve provides the timeline; consumption and solar are
        integrated onto it, and the import price is sampled from its own curve.
        """
        slots = pricing.get_future_export_price_slots(horizon_end=horizon_end)
        if not slots:
            return []
        import_slots = pricing.get_future_price_slots(horizon_end=horizon_end)
        if not import_slots:
            # The planner would read this as "no eligible candidate" and report
            # waiting. A broken price sensor is missing data, and has to say so.
            return []

        forecast_kwh, fraction_fn, _daily = pricing._curtailment_forecast_model(now)
        if forecast_kwh is None:
            controller = self._controller
            if get_configured_solar_forecast_sensor(
                controller, "remaining"
            ) or get_configured_solar_forecast_sensor(controller, "today"):
                # A configured forecast that cannot be read is missing data,
                # never zero production (RF-030).
                return []
            # No solar at all: zero is the truth, not a guess.
            forecast_kwh, fraction_fn = 0.0, None
        # Less the safety margin, as the planner's projection that replaces
        # this below when there is one.
        forecast_kwh -= solar_safety_margin_kwh(
            getattr(self._controller, "_predictive_safety_margin_pct", 0.0),
            forecast_kwh,
        )
        solar_by_slot = distribute_solar_forecast(
            slots, forecast_kwh, fraction_fn, normalize_future=True
        )

        # The learned quarter-hour shape mapped onto the price slots, exactly
        # as the discharge reserve does it: one shape per date, so a horizon
        # crossing midnight does not apply tonight's evening to tomorrow's.
        # Empty means no usable profile, and demand this feature cannot measure
        # is demand it must not sell against (RF-030).
        # Before the next day's curve is published the prices stop at midnight.
        # The night up to sunrise is still protected: one unpriced tail slot
        # the planner never sells into nor links a buy-back to (#530).
        priced_end = max(slot.end for slot in slots)
        tail = (
            [PriceSlot(priced_end, horizon_end, None)] if priced_end < horizon_end else []
        )

        forecast = pricing._profile_remaining_consumption(now, horizon_end)
        if forecast is None:
            return []
        consumption = consumption_by_slot(
            [*slots, *tail],
            getattr(forecast, "intervals_by_date", None) or {},
            getattr(forecast, "intervals_kwh", None),
        )
        if not consumption:
            return []

        # The planned loads (evcc) the plan reserved, on the naive slots.
        planned = getattr(self._controller, "_dp_planned_loads", None) or ()
        horizon: list[HorizonSlot] = []
        for slot in slots:
            horizon.append(
                HorizonSlot(
                    start=self._aware(slot.start),
                    end=self._aware(slot.end),
                    export_price=slot.price,
                    import_price=self._import_price(import_slots, slot),
                    consumption_kwh=float(consumption.get(slot, 0.0) or 0.0),
                    solar_kwh=float(solar_by_slot.get(slot, 0.0) or 0.0),
                    reserved_import_kwh=planned_kwh(planned, slot.start, slot.end),
                )
            )
        for slot in tail:
            horizon.append(
                HorizonSlot(
                    start=self._aware(slot.start),
                    end=self._aware(slot.end),
                    export_price=None,
                    import_price=None,
                    consumption_kwh=float(consumption.get(slot, 0.0) or 0.0),
                    solar_kwh=0.0,
                )
            )
        # The planner's own solar (excluded-device claim and safety margin
        # included) replaces the curtailment model's over the priced slots.
        energy_projection = getattr(pricing, "energy_projection", None)
        projection = (
            energy_projection(now, horizon_end) if callable(energy_projection) else None
        )
        if projection is not None:
            for index, slot in enumerate(slots):
                horizon[index] = dataclasses.replace(
                    horizon[index],
                    solar_kwh=energy_over(
                        projection.boundaries,
                        projection.solar_kwh,
                        slot.start,
                        slot.end,
                    ),
                )
        return horizon

    def _build_fill_slots(
        self, pricing: Any, now: datetime, horizon_end: datetime
    ) -> tuple[HorizonSlot, ...]:
        """Build tomorrow's covered solar/refill window from existing sources."""
        if not self._solar_wh_hours:
            return ()
        # Sunrise is not on a slot boundary: the slot straddling it is kept and
        # clipped to start at the horizon, as the planner clips the one before.
        slots = sorted(
            (slot for slot in pricing.get_future_export_price_slots(
                horizon_end=horizon_end + timedelta(hours=24)
            ) if slot.end > horizon_end), key=lambda slot: slot.start
        )
        dated = periods_from_wh_hours(self._solar_wh_hours)
        kept = without_solar_off_hours(self._controller, dated)
        solar = solar_wh_by_slot(
            slots,
            self._solar_wh_hours if kept is dated
            else {p.start.isoformat(): p.energy_kwh * 1000.0 for p in kept},
            horizon_end,
        )
        if not solar or slots[0].start > horizon_end:
            return ()
        covered = list(solar)
        if any(previous.end != following.start
               for previous, following in zip(covered, covered[1:])):
            return ()
        forecast = pricing._profile_remaining_consumption(now, covered[-1].end)
        if forecast is None:
            return ()
        consumption = consumption_by_slot(
            covered,
            getattr(forecast, "intervals_by_date", None) or {},
            getattr(forecast, "intervals_kwh", None),
        )
        if not consumption:
            return ()
        def share(slot):
            start = max(slot.start, horizon_end)
            return (slot.end - start) / (slot.end - slot.start)

        return tuple(HorizonSlot(
            start=self._aware(max(slot.start, horizon_end)), end=self._aware(slot.end),
            export_price=slot.price, import_price=None,
            consumption_kwh=float(consumption.get(slot, 0.0) or 0.0) * share(slot),
            solar_kwh=solar[slot],
        ) for slot in covered)

    @staticmethod
    def _import_price(import_slots: list, slot: Any) -> float | None:
        """Return the highest import price overlapping ``slot``, or None.

        ponytail: O(n·m) over at most a day of slots, rebuilt every 5 minutes.
        Taking the maximum instead of splitting the timeline on the union of
        both curves' boundaries (RF-005) is the conservative simplification: a
        finer import curve can only raise the buy-back threshold, never lower
        it, so a sale is never authorised on an averaged-away spike.
        """
        overlapping = [
            other.price
            for other in import_slots
            if other.start < slot.end and slot.start < other.end
        ]
        if not overlapping:
            return None
        return max(overlapping)

    def _block_guard(self) -> str | None:
        """Return the first live reason not to export, if any (RF-033..RF-035).

        Ordered so the reason a user sees is the one they would name first.
        """
        controller = self._controller
        pricing = getattr(controller, "_pricing_mgr", None)
        if pricing is None:
            return GUARD_NO_PRICING

        # Never charge and discharge at the same time.
        try:
            if pricing.is_in_dynamic_pricing_slot():
                return GUARD_CHARGE_ORDER
        except Exception:  # noqa: BLE001
            return GUARD_CHARGE_ORDER
        if getattr(controller, "_current_price_slot_active", False):
            return GUARD_CHARGE_ORDER

        if getattr(controller, "_force_full_charge", False):
            return GUARD_WEEKLY_FULL_CHARGE
        weekly = getattr(controller, "_weekly_charge_mgr", None)
        if weekly is not None:
            try:
                if weekly.is_active():
                    return GUARD_WEEKLY_FULL_CHARGE
            except Exception:  # noqa: BLE001
                return GUARD_WEEKLY_FULL_CHARGE

        # Anti-curtailment owns the grid target whenever it is acting, and its
        # negative-injection window exists to stop exactly this export.
        if (
            getattr(controller, "_curtailment_runtime_status", None)
            in _CURTAILMENT_ACTIVE_STATES
        ):
            return GUARD_CURTAILMENT

        if getattr(controller, "_capacity_protection_active", False):
            return GUARD_CAPACITY_PROTECTION

        # Per-battery manual ownership already drops out of the snapshots; this
        # is the global control the user took.
        if getattr(controller, "manual_mode_enabled", False) or getattr(
            controller, "_manual_slot_owned", None
        ):
            return GUARD_MANUAL

        # The registry this cycle just rebuilt: price floor, time slots, EV,
        # temperature, reserves, user blocks and export prohibitions all land
        # here, so none of them needs its own guard.
        try:
            if controller.is_discharge_blocked():
                return GUARD_DISCHARGE_BLOCKED
        except (AttributeError, TypeError):
            return GUARD_DISCHARGE_BLOCKED

        return self._grid_meter_guard()

    def _grid_meter_guard(self) -> str | None:
        """Refuse deliberate export without a trustworthy net measurement.

        RF-026: the configured ceiling is a net figure at the connection point.
        Without a live meter PD holds its last command, which is exactly how a
        contractual export limit gets exceeded.
        """
        controller = self._controller
        states = getattr(self._hass, "states", None)
        sensor = getattr(controller, "consumption_sensor", None)
        if states is None or not sensor:
            return GUARD_GRID_METER
        try:
            state = states.get(sensor)
            if controller._apply_meter_transform(state) is None:
                return GUARD_GRID_METER
            reported_at = getattr(state, "last_reported", None)
            if reported_at is not None and not controller._sensor_is_within_stale_tolerance(
                reported_at
            ):
                return GUARD_GRID_METER
        except Exception:  # noqa: BLE001
            return GUARD_GRID_METER
        return None

    def _set_status(self, state: str, reason: str, *, power_w: float | None = None) -> None:
        plan = self._plan
        status: dict[str, Any] = {
            "state": state,
            "reason": reason,
            "enabled": bool(
                getattr(self._controller, "high_price_discharge_enabled", False)
            ),
            "surplus_export_enabled": bool(getattr(
                self._controller, "high_price_surplus_export_enabled", False
            )),
            "trigger_1_budget_kwh": round(getattr(plan, "trigger_1_budget_kwh", 0.0), 3) if plan else 0.0,
            "refill_price": getattr(plan, "refill_price", None) if plan else None,
            "trigger_1_reason": getattr(plan, "trigger_1_reason", None) if plan else None,
            "target_w": round(power_w, 1) if power_w is not None else None,
        }
        if plan is not None:
            status.update(
                {
                    "plan_status": plan.status,
                    "plan_reason": plan.reason,
                    "horizon_end": (
                        plan.horizon_end.isoformat() if plan.horizon_end else None
                    ),
                    "protected_demand_kwh": round(plan.protected_demand_kwh, 3),
                    "usable_energy_kwh": round(plan.usable_energy_kwh, 3),
                    "total_allocated_kwh": round(plan.total_allocated_kwh, 3),
                    "allocations": [
                        {
                            "start": allocation.start.isoformat(),
                            "end": allocation.end.isoformat(),
                            "export_price": round(allocation.export_price, 5),
                            "threshold": round(allocation.threshold, 5),
                            "energy_kwh": round(allocation.energy_kwh, 3),
                            "surplus_kwh": round(getattr(allocation, "surplus_kwh", 0.0), 3),
                            "power_w": round(allocation.power_w, 1),
                        }
                        for allocation in plan.allocations
                    ],
                }
            )
        self._status = status
