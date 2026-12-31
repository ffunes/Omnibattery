"""Multi-battery PD load-sharing for Marstek Venus.

Owns the power-distribution algorithm extracted from ChargeDischargeController:
- Power allocation across selected batteries, capped at per-battery limits: in
  proportion to them on discharge, inside each one's efficient band on charge.
- Minimum-battery selection with SOC ordering, per-step activation thresholds,
  power/SOC hysteresis, and wall-clock split-load holds.
- Deadband hold release (re-select + re-write when a split hold expires).

The split-load wall-clock holds are private to this module. The *active battery*
lists (``_active_charge_batteries`` / ``_active_discharge_batteries``) remain on
the controller because sensor.py, switch.py, and the main control loop read and
mutate them; this module reads/writes them by reference via ``self._controller``.

Per-battery limit and capacity primitives (``_battery_power_limit``,
``_clamp_to_system_capacity``) stay on the controller — they are entangled with
slot ceilings, voltage taper, and system caps — and are queried here as inputs.
"""
from __future__ import annotations

import logging
import math
import time
from typing import TYPE_CHECKING, Any

from ..const import (
    MULTI_BATTERY_DISCHARGE_CROSSOVER_W,
    MULTI_BATTERY_HYSTERESIS_GAP,
    MULTI_BATTERY_LAST_JOIN_SECONDS,
    MULTI_BATTERY_MAX_ACTIVATION,
    MULTI_BATTERY_MIN_ACTIVATION,
    MULTI_BATTERY_MIN_CHARGE_SHARE_W,
    MULTI_BATTERY_SELECTION_HOLD_SECONDS,
)
from ..tracking.power_profile import fixed_band
from .charge_order import charge_ceiling_soc, charge_order, surplus_order, take_turn
from .residual_load import discharge_order_key, primary_coordinator

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

from ..drivers.base import can_take_setpoint

_LOGGER = logging.getLogger(__name__)

# What the fleet may lose (0-1) against its best split for another battery to charge.
_MAX_FLEET_LOSS = 0.01


def _charge_split(power: float, batteries: list, bands: dict, limits: dict) -> dict:
    """Give each battery the start of its band, then what is left in order.

    The bands' ends are the ceiling while the power fits in them, else the
    limits: no surplus is left unused for efficiency.
    """
    fits = power <= sum(bands[c][1] for c in batteries)
    split = {}
    for c in batteries:
        split[c] = min(power, bands[c][0])
        power -= split[c]
    for c in batteries:
        extra = min(power, (bands[c][1] if fits else limits[c]) - split[c])
        split[c] += extra
        power -= extra
    return split


class PowerDistribution:
    """Multi-battery load-sharing allocation and selection."""

    def __init__(
        self,
        hass: "HomeAssistant",
        config_entry: "ConfigEntry",
        controller: Any,
    ) -> None:
        self._hass = hass
        self._config_entry = config_entry
        self._controller = controller
        # Wall-clock split-load holds (private to PD load sharing).
        self._charge_selection_hold_until = {}
        self._discharge_selection_hold_until = {}
        # Since when the request has called for the battery named to discharge
        # last; None while it does not.
        self._last_join_wanted_since = None
        # Batteries past their target taking surplus beside a grid purchase.
        self._active_surplus_batteries: list = []

    def _is_battery_manual_owned(self, coordinator) -> bool:
        """Return whether a battery is outside automatic ownership."""
        helper = getattr(self._controller, "_is_battery_manual_owned", None)
        if helper is not None:
            return bool(helper(coordinator))
        return bool(getattr(coordinator, "battery_manual_mode_enabled", False))

    def _is_outside_power_control(self, coordinator) -> bool:
        """Whether this battery may not receive an allocation at all.

        Two different reasons, one answer. The user may own it (manual mode), or
        the device may simply take no power command -- a battery Omnibattery can
        only observe. Allocating to the latter is worse than wasteful: the share
        it is handed is subtracted from the deficit the commandable batteries
        were meant to cover, so the fleet silently under-delivers.
        """
        if self._is_battery_manual_owned(coordinator):
            return True
        return not can_take_setpoint(coordinator)

    def _round_to_5w(self, value: float) -> int:
        """Round value to nearest 5W granularity."""
        return round(value / 5) * 5

    def _ordered_batteries_for_operation(
        self,
        available_batteries: list,
        is_charging: bool,
    ) -> list:
        """Return batteries in the order they should be brought in.

        Charging goes by turns, the emptiest first (see ``control/charge_order.py``).

        Discharging keeps the fullest-first ladder, with a nominated primary
        battery sorted ahead of it so it is the one that serves the house while
        a single battery suffices, and the battery named to discharge last
        behind it (see :func:`~.residual_load.discharge_order_key`). Named both,
        the primary wins.
        """
        available_batteries = [
            coordinator for coordinator in available_batteries
            if not self._is_outside_power_control(coordinator)
        ]
        if is_charging:
            return charge_order(self._controller, available_batteries)

        primary = primary_coordinator(self._controller)

        def sort_key(coordinator):
            rank = 0 if coordinator is primary else 1
            return (rank, *discharge_order_key(self._controller, coordinator))

        return sorted(available_batteries, key=sort_key)

    def _distribute_power_by_limits(self, total_power: float, available_batteries: list, is_charging: bool) -> dict:
        """Distribute power among batteries, capped at their individual limits.

        Discharging shares out proportionally to each battery's limit, which is
        what it can contribute now; a battery that would exceed it is capped and
        the excess redistributed. One passing its panels through at its floor
        gives all of them first. Charging keeps each battery in its efficient
        band and gives the rest to the first ones, see :func:`_charge_split`. No
        battery is left charging on a trickle, see
        :meth:`_raise_small_charge_shares`.

        Returns dict mapping coordinator -> power (int, rounded to 5W).
        """
        available_batteries = [
            coordinator for coordinator in available_batteries
            if not self._is_outside_power_control(coordinator)
        ]
        if not available_batteries:
            return {}

        # Get each battery's individual limit
        if is_charging:
            limits = self._charge_limits(available_batteries)
        else:
            limits = {
                c: self._controller._battery_power_limit(c, is_charging)
                for c in available_batteries
            }

        total_capacity = sum(limits.values())
        if total_capacity <= 0:
            return {c: 0 for c in available_batteries}

        # Clamp total request to selected-battery capacity and optional system cap.
        remaining_power = self._controller._clamp_to_system_capacity(
            min(total_power, total_capacity),
            available_batteries,
            is_charging,
        )

        if is_charging:
            split = _charge_split(
                remaining_power,
                charge_order(self._controller, available_batteries),
                self._charge_bands(limits),
                limits,
            )
            allocation = {c: self._round_to_5w(share) for c, share in split.items()}
            remaining_batteries = []
        else:
            allocation = {}
            remaining_batteries = list(available_batteries)
            # Panels passed through at the floor go first: a smaller share throttles
            # them to it, and their reading then lowers the next share (#1087).
            passes_panels = getattr(self._controller, "_passes_panels_through", None)
            for c in available_batteries:
                if passes_panels is not None and passes_panels(c):
                    share = min(remaining_power, limits[c])
                    allocation[c] = self._round_to_5w(share)
                    remaining_power -= share
                    remaining_batteries.remove(c)

        # Iterative allocation: distribute proportionally, cap at limits, redistribute excess
        while remaining_power > 0 and remaining_batteries:
            current_capacity = sum(limits[c] for c in remaining_batteries)
            if current_capacity <= 0:
                break

            all_fit = True
            for c in list(remaining_batteries):
                share = remaining_power * (limits[c] / current_capacity)
                if share >= limits[c]:
                    # This battery is at its limit
                    allocation[c] = self._round_to_5w(limits[c])
                    remaining_power -= limits[c]
                    remaining_batteries.remove(c)
                    all_fit = False

            if all_fit:
                # All remaining batteries can handle their proportional share
                for c in remaining_batteries:
                    share = remaining_power * (limits[c] / current_capacity)
                    allocation[c] = self._round_to_5w(share)
                break

        # Ensure all batteries have an entry
        for c in available_batteries:
            if c not in allocation:
                allocation[c] = 0

        if is_charging:
            allocation = self._raise_small_charge_shares(allocation, limits)
            turns = getattr(self._controller, "_charge_turns", None)
            if turns is not None:
                turns.charged([c for c, power in allocation.items() if power > 0])

        # Preserve the normal selector and proportional distribution exactly.
        # Three-phase protection is a final aggregate cap on that plan: it must
        # never activate an unselected battery or move rejected power elsewhere.
        phase_limiter = getattr(self._controller, "_phase_power_limiter", None)
        if phase_limiter is not None and phase_limiter.enabled:
            all_available = list(available_batteries)
            get_available = getattr(self._controller, "_get_available_batteries", None)
            if get_available is not None:
                try:
                    all_available = list(get_available(is_charging))
                except TypeError:
                    all_available = list(get_available(is_charging, True))
            return phase_limiter.limit_allocation(
                allocation,
                is_charging,
                self._ordered_batteries_for_operation(all_available, is_charging),
            )

        return allocation

    def _charge_limits(self, batteries: list) -> dict:
        """Each battery's charge limit now; 0 for a full one next to others that are not.

        Full is the ceiling the controller charges to, so 100 % during a weekly charge.
        """
        filling = [
            c for c in batteries
            if ((c.data or {}).get("battery_soc") or 0) < charge_ceiling_soc(c, self._controller)
        ] or batteries
        return {
            c: self._controller._battery_power_limit(c, True) if c in filling else 0
            for c in batteries
        }

    def _charge_bands(self, limits: dict) -> dict:
        """Each battery's efficient charge band (W), cut to its limit now.

        A grid purchase was planned with the limits, so there the band ends at
        the limit: a battery held under it would still be filling at the end.
        """
        profile = getattr(self._controller, "_power_profile", None)
        buying = getattr(self._controller, "grid_charging_active", False)
        bands = {}
        for c, limit in limits.items():
            if profile is None:
                start, end = fixed_band(getattr(c, "max_charge_power", limit), True)
            else:
                start, end = profile.efficient_band(c, True)
            bands[c] = min(start, limit), limit if buying else min(end, limit)
        return bands

    def _fleet_charge_efficiency(
        self, power: float, batteries: list, bands: dict, limits: dict
    ) -> float | None:
        """Energy into the cells over energy taken (0-1), or None without every curve."""
        profile = getattr(self._controller, "_power_profile", None)
        if profile is None:
            return None
        stored = 0.0
        for c, share in _charge_split(power, batteries, bands, limits).items():
            efficiency = profile.efficiency_at(c, True, share)
            if efficiency is None:
                return None
            stored += share * efficiency
        return stored / power

    def _charge_count(self, power: float, batteries: list, bands: dict, limits: dict) -> int:
        """How many of these, in order, should share this power.

        The most that charge inside their efficient bands. A set that loses more
        than a point against the best one is left out, when there are curves to
        tell. When the power fits in no bands, the fewest that can take it.
        """
        fitting = {}
        for count in range(1, len(batteries) + 1):
            option = batteries[:count]
            if sum(bands[c][0] for c in option) <= power <= sum(bands[c][1] for c in option):
                fitting[count] = self._fleet_charge_efficiency(power, option, bands, limits)
        if fitting:
            if None in fitting.values():
                return max(fitting)
            best = max(fitting.values())
            return max(n for n, value in fitting.items() if value >= best - _MAX_FLEET_LOSS)
        for count in range(1, len(batteries)):
            if sum(limits[c] for c in batteries[:count]) >= power:
                return count
        return len(batteries)

    def _select_for_charge(self, power: float, batteries: list, previous_active: list) -> list:
        """The first ones in charge order, as many as :meth:`_charge_count` says.

        One that is charging stays until the power is a tenth under what brings
        it in, so a surplus near that point does not move it in and out.
        """
        limits = self._charge_limits(batteries)
        batteries = [c for c in batteries if limits[c] > 0]
        take_turn(self._controller, batteries)
        return self._as_many_as_fit(
            power, charge_order(self._controller, batteries), limits, previous_active
        )

    def select_for_surplus(self, power: float, batteries: list) -> list:
        """The batteries that take the surplus beside a grid purchase (#470).

        As many as in any other charge, but the turns are left to the purchase.
        """
        previous, self._active_surplus_batteries = self._active_surplus_batteries, []
        if power > 0:
            batteries = [c for c in batteries if not self._is_outside_power_control(c)]
            limits = self._charge_limits(batteries)
            ordered = surplus_order(
                self._controller, [c for c in batteries if limits[c] > 0], previous
            )
            self._active_surplus_batteries = self._as_many_as_fit(
                power, ordered, limits, previous
            )
        return self._active_surplus_batteries

    def _as_many_as_fit(
        self, power: float, batteries: list, limits: dict, previous_active: list
    ) -> list:
        """The first of these, in order, that should share this power."""
        bands = self._charge_bands({c: limits[c] for c in batteries})
        count = self._charge_count(power, batteries, bands, limits)
        staying = self._charge_count(
            power / (1 - MULTI_BATTERY_HYSTERESIS_GAP), batteries, bands, limits
        )
        while staying > count and batteries[staying - 1] not in previous_active:
            staying -= 1
        return batteries[:max(count, staying)]

    def _raise_small_charge_shares(self, allocation: dict, limits: dict) -> dict:
        """Give every charging battery at least MULTI_BATTERY_MIN_CHARGE_SHARE_W.

        Or its own limit, when lower. It comes out of what the others have above
        their own minimum, so the total stays the same. A full battery (limit 0)
        stays at 0.

        shortcut: a charge too small for everyone's minimum is shared in
        proportion to the minimums, so each gets less than it; stop the smallest
        battery in the selector, with hysteresis, if that range matters.
        """
        minimum = {
            c: min(MULTI_BATTERY_MIN_CHARGE_SHARE_W, limits[c]) for c in allocation
        }
        total = sum(allocation.values())
        if total < sum(minimum.values()):
            scale = total / sum(minimum.values())
            minimum = {c: watts * scale for c, watts in minimum.items()}

        missing = sum(max(0, minimum[c] - watts) for c, watts in allocation.items())
        if missing < 1:  # not 0: float noise, and then nobody may have any spare
            return allocation
        spare = sum(max(0, watts - minimum[c]) for c, watts in allocation.items())
        return {
            c: self._round_to_5w(
                minimum[c] + max(0, watts - minimum[c]) * (1 - missing / spare)
            )
            for c, watts in allocation.items()
        }

    def _select_batteries_for_operation(
        self,
        total_power: float,
        available_batteries: list,
        is_charging: bool
    ) -> list:
        """Select the batteries that take part in this charge or discharge.

        Charge: see :meth:`_select_for_charge`. The rest of this describes the
        discharge, which takes the minimum batteries for efficient load sharing.

        Activation threshold is derived per step from the absolute efficiency crossover
        (where splitting across 2 batteries beats a single battery on η external):
        1500 W → threshold = 1500 / this_battery_max
        Clamped to [MIN_ACTIVATION, MAX_ACTIVATION] from const.py.
        Using each battery's own capacity ensures correct behaviour in heterogeneous
        setups (e.g. v3 2500 W + Venus A 1500 W).

        Prioritizes: Highest SOC first (drain fullest battery first)

        Hysteresis:
        - SOC: Active batteries get 5% effective SOC advantage to avoid ping-pong
        - Power: Deactivation threshold = activation threshold − 10 pp

        The battery named to discharge last ignores the crossover: it joins only
        above MAX_ACTIVATION of the others' power, once the request has stayed
        there for MULTI_BATTERY_LAST_JOIN_SECONDS, and leaves 10 pp below that.
        """
        # Any call that does not find it waiting starts the count again.
        # shortcut: only a call resets it, so after a stretch with no selection
        # at all one sample can join at once and cost one split hold; keep the
        # time of the last call too if that shows up.
        join_wanted_since, self._last_join_wanted_since = self._last_join_wanted_since, None
        available_batteries = [
            coordinator for coordinator in available_batteries
            if not self._is_outside_power_control(coordinator)
        ]
        # No power requested: clear load-sharing state. This must run before
        # the single-battery fast path so a one-battery system is not retained
        # as active while the controller is intentionally idle.
        if total_power <= 0:
            self._controller._active_discharge_batteries = []
            self._controller._active_charge_batteries = []
            self._discharge_selection_hold_until.clear()
            self._charge_selection_hold_until.clear()
            return []

        if len(available_batteries) <= 1:
            # Even with a single battery, update tracking state so the Active
            # Batteries diagnostic sensor correctly reflects charging/discharging
            # instead of always showing "Idle".
            selected = list(available_batteries)
            if is_charging:
                take_turn(self._controller, selected)
                self._controller._active_charge_batteries = selected
                self._controller._active_discharge_batteries = []
                self._discharge_selection_hold_until.clear()
                self._charge_selection_hold_until.clear()
            else:
                self._controller._active_discharge_batteries = selected
                self._controller._active_charge_batteries = []
                self._discharge_selection_hold_until.clear()
                self._charge_selection_hold_until.clear()
            return selected

        # Clamp the request to the capacity of currently available batteries.
        total_power = self._controller._clamp_to_system_capacity(
            total_power,
            available_batteries,
            is_charging,
        )

        crossover_w = MULTI_BATTERY_DISCHARGE_CROSSOVER_W
        activation_threshold = MULTI_BATTERY_MIN_ACTIVATION  # updated per step in loop
        previous_active = (
            self._controller._active_charge_batteries if is_charging
            else self._controller._active_discharge_batteries
        )
        hold_until = (
            self._charge_selection_hold_until if is_charging
            else self._discharge_selection_hold_until
        )
        now = time.monotonic()

        if is_charging:
            selected = self._select_for_charge(total_power, available_batteries, previous_active)
        else:
            sorted_batteries = self._ordered_batteries_for_operation(
                available_batteries,
                is_charging,
            )
            # The battery named to discharge last, when it sorts last: named primary
            # too it sorts first, and the primary wins.
            last_name = "" if is_charging else (
                getattr(self._controller, "discharge_last_battery", "") or ""
            ).strip()
            held_back = (
                sorted_batteries[-1]
                if last_name and sorted_batteries[-1].name == last_name
                else None
            )

            # Select minimum batteries needed
            selected = []
            combined_capacity = 0

            for battery in sorted_batteries:
                limit = self._controller._battery_power_limit(battery, is_charging)
                if limit <= 0:
                    # Can't contribute in this direction (e.g. hardware
                    # max_charge/discharge_power register reads 0) — skipping also
                    # avoids a ZeroDivisionError below (issue: Venus D idle).
                    continue
                # Kept full for an outage, it waits until the others are near their
                # limit rather than joining where sharing would be more efficient.
                if battery is held_back:
                    if total_power <= combined_capacity * MULTI_BATTERY_MAX_ACTIVATION:
                        break
                    # One request above the line is not saturation: a load step, or
                    # the hand-over when it leaves a split, overshoots for a cycle,
                    # and joining on that re-arms the split hold every time. While
                    # it waits the discharge ceiling keeps the request near the house
                    # demand, as long as that can be read.
                    if selected and battery not in previous_active:
                        if join_wanted_since is None:
                            join_wanted_since = now
                        self._last_join_wanted_since = join_wanted_since
                        if now - join_wanted_since < MULTI_BATTERY_LAST_JOIN_SECONDS:
                            break
                selected.append(battery)
                combined_capacity += limit
                activation_threshold = max(
                    MULTI_BATTERY_MIN_ACTIVATION,
                    min(MULTI_BATTERY_MAX_ACTIVATION, crossover_w / limit)
                )
                if total_power <= combined_capacity * activation_threshold:
                    break

            # Power hysteresis: avoid oscillating near the activation threshold.
            if len(available_batteries) > 1 and previous_active:
                # The battery named to discharge last gets no deactivation hysteresis
                # while another one was idle: active alone while the others were out,
                # it would otherwise keep sharing the load once they are back. After a
                # real split the band applies; the hold below applies either way.
                idle_other = any(
                    b not in previous_active
                    and self._controller._battery_power_limit(b, is_charging) > 0
                    for b in available_batteries
                )
                # Case A — deactivation hysteresis: the loop dropped a previously-active battery.
                # Only confirm its removal if power fell clearly below the activation threshold;
                # otherwise re-add it so it stays active until the load genuinely drops.
                for battery in previous_active:
                    if battery is held_back and idle_other:
                        continue
                    if battery not in selected and battery in available_batteries:
                        limit = self._controller._battery_power_limit(battery, is_charging)
                        if limit <= 0:
                            continue
                        first_limit = (
                            self._controller._battery_power_limit(selected[0], is_charging)
                        ) if selected else limit
                        act_thr = max(MULTI_BATTERY_MIN_ACTIVATION,
                                      min(MULTI_BATTERY_MAX_ACTIVATION, crossover_w / first_limit))
                        deact_thr = max(MULTI_BATTERY_MIN_ACTIVATION, act_thr - MULTI_BATTERY_HYSTERESIS_GAP)
                        if battery is held_back:
                            deact_thr = MULTI_BATTERY_MAX_ACTIVATION - MULTI_BATTERY_HYSTERESIS_GAP
                        if total_power > combined_capacity * deact_thr:
                            selected.append(battery)
                            combined_capacity += limit

                # Case B — activation hysteresis: the loop just added a battery that was not
                # previously active.  Only commit to using it if power is clearly above the
                # threshold; if it is near the boundary, keep a single battery to prevent
                # rapid on/off cycling.
                if len(selected) > 1:
                    last = selected[-1]
                    if last not in previous_active:
                        last_limit = self._controller._battery_power_limit(last, is_charging)
                        capacity_without_last = combined_capacity - last_limit
                        prev_limit = self._controller._battery_power_limit(selected[-2], is_charging)
                        act_thr_with_hyst = min(
                            max(MULTI_BATTERY_MIN_ACTIVATION,
                                min(MULTI_BATTERY_MAX_ACTIVATION, crossover_w / prev_limit))
                            + MULTI_BATTERY_HYSTERESIS_GAP,
                            MULTI_BATTERY_MAX_ACTIVATION,
                        )
                        if total_power <= capacity_without_last * act_thr_with_hyst:
                            selected.pop()
                            combined_capacity -= last_limit

        split_condition_active = len(selected) > 1
        hold_refreshed = set()

        # Minimum split duration: when the selector decides that more than one
        # battery should participate, refresh a wall-clock hold for every battery
        # in the split. Deadband early returns may skip selector calls, so expiry
        # must be time-based rather than tied to PD write cycles.
        if split_condition_active:
            for battery in selected:
                hold_until[battery] = now + MULTI_BATTERY_SELECTION_HOLD_SECONDS
                hold_refreshed.add(battery)

        for battery in previous_active:
            if (
                battery not in selected
                and battery in available_batteries
                and hold_until.get(battery, 0) > now
            ):
                selected.append(battery)
                remaining_seconds = math.ceil(hold_until[battery] - now)
                _LOGGER.debug(
                    "Load sharing [%s]: holding %s active for %d more seconds",
                    "charge" if is_charging else "discharge",
                    battery.name,
                    remaining_seconds,
                )

        for battery in list(hold_until):
            if hold_until[battery] <= now or battery not in selected:
                hold_until.pop(battery, None)

        # Log when selection changes
        if set(selected) != set(previous_active):
            mode = "charge" if is_charging else "discharge"
            _LOGGER.info(
                "Load sharing [%s]: %d/%d batteries active (%s) for %dW "
                "(activation=%.0f%%)",
                mode, len(selected), len(available_batteries),
                ", ".join(c.name for c in selected), int(total_power),
                activation_threshold * 100,
            )

        # Update tracking state: clear opposite list since charge/discharge are mutually exclusive
        if is_charging:
            self._controller._active_charge_batteries = list(selected)
            self._controller._active_discharge_batteries = []
            self._discharge_selection_hold_until.clear()
        else:
            self._controller._active_discharge_batteries = list(selected)
            self._controller._active_charge_batteries = []
            self._charge_selection_hold_until.clear()

        return selected

    async def _rebalance_expired_load_sharing_hold(
        self,
        *,
        grid_w: float,
        target_w: float,
    ) -> bool:
        """Release expired split-load holds even when the PD loop is in deadband."""
        if self._controller.previous_power == 0:
            return False

        is_charging = self._controller.previous_power > 0
        active_batteries = (
            self._controller._active_charge_batteries if is_charging
            else self._controller._active_discharge_batteries
        )
        active_batteries = [
            coordinator for coordinator in active_batteries
            if not self._is_outside_power_control(coordinator)
        ]
        if is_charging:
            self._controller._active_charge_batteries = active_batteries
        else:
            self._controller._active_discharge_batteries = active_batteries
        if len(active_batteries) <= 1:
            return False

        hold_until = (
            self._charge_selection_hold_until if is_charging
            else self._discharge_selection_hold_until
        )
        now = time.monotonic()
        if not any(hold_until.get(battery, 0) <= now for battery in active_batteries):
            return False

        available_batteries = self._controller._get_available_batteries(is_charging)
        if not available_batteries:
            return False

        selected_batteries = self._select_batteries_for_operation(
            abs(self._controller.previous_power),
            available_batteries,
            is_charging,
        )
        if set(selected_batteries) == set(active_batteries):
            return False

        requested_power = self._controller.previous_power
        power_allocation = self._distribute_power_by_limits(
            abs(requested_power),
            selected_batteries,
            is_charging,
        )
        assigned_power = sum(power_allocation.values())
        phase_limiter = getattr(self._controller, "_phase_power_limiter", None)
        if phase_limiter is not None and phase_limiter.enabled:
            self._controller.previous_power = (
                assigned_power if is_charging else -assigned_power
            )
        self._controller._log_power_command_plan(
            phase="hold_expired_deadband",
            grid_w=grid_w,
            target_w=target_w,
            previous_power_w=requested_power,
            requested_power_w=requested_power,
            is_charging=is_charging,
            available_batteries=available_batteries,
            selected_batteries=selected_batteries,
            power_allocation=power_allocation,
        )

        allocated_batteries = {
            coordinator
            for coordinator, power in power_allocation.items()
            if power > 0
        }
        for coordinator, power in power_allocation.items():
            if power <= 0:
                continue
            if is_charging:
                await self._controller._set_battery_power(coordinator, power, 0)
            else:
                await self._controller._set_battery_power(coordinator, 0, power)

        for coordinator in self._controller.coordinators:
            if self._is_outside_power_control(coordinator):
                continue
            if coordinator not in allocated_batteries:
                await self._controller._set_battery_power(coordinator, 0, 0)

        return True
