"""Runtime dynamic-pricing / real-time-price engine.

``PricingManager`` owns the pricing evaluation, scheduling, control-loop handlers
and discharge-block logic extracted from ``ChargeDischargeController`` (module-8
PR3). Following the ``MaxSocChargeManager`` template, the manager owns the logic
but the runtime *state* stays on the controller by reference
(``_dynamic_pricing_schedule``, ``_dp_*``, ``_realtime_price_charging``,
``_price_based_discharge_blocked``, ``_current_price_slot_active``,
``_price_data_status``, ``_last_decision_data``,
``_last_chronological_diagnostics``) because ``sensor.py`` /
``binary_sensor.py`` read it and the PD section of the control loop consumes the
discharge block. The manager reaches all controller state and collaborators via
``self._controller``; price math goes straight to the pure ``calculations``
helpers. No persistence (no Store).
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, time as dt_time, timedelta
from enum import Enum
from time import monotonic
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Optional

from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from ..infra.clock import local_now
from ..const import (
    DOMAIN,
    PRICE_DATA_ISSUE_DELAY_S,
    PRICE_HEALTH_CHECK_INTERVAL_S,
    PRICE_INTEGRATION_NORDPOOL,
    PRICE_INTEGRATION_CKW,
    PRICE_INTEGRATION_EPEX,
    PRICE_INTEGRATION_ENTSOE,
    PRICE_INTEGRATION_ENERPRICE,
    PRICE_INTEGRATION_ENERGYZERO,
    PRICE_INTEGRATION_BE_ELECTRICITY,
    PRICE_INTEGRATION_TIBBER,
    PRICE_INTEGRATION_TD20,
    PRICE_INTEGRATION_FIXED_TARIFF,
    PRICE_INTEGRATION_ZONNEPLAN,
    ZONNEPLAN_EXPORT_BONUS_RATE,
    ZONNEPLAN_EXPORT_BONUS_FIXED_EUR_PER_KWH,
    DUTCH_NET_METERING_END_DATE,
    NORDPOOL_REFRESH_MINUTES,
    TIBBER_REFRESH_MINUTES,
    ENERGYZERO_REFRESH_MINUTES,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PREDICTIVE_MODE_REALTIME_PRICE,
    PREDICTIVE_MODE_TIME_SLOT,
    NOTIFICATION_ID_PREFIX,
    SOC_REEVALUATION_THRESHOLD,
    EVENING_REEVAL_HOURS_BEFORE_TEND,
    EVENING_REEVAL_FALLBACK_HOUR,
    EXCLUDED_DEMAND_REEVAL_KWH,
    PLANNED_LOAD_REEVAL_KWH,
    REEVAL_BACKOFF_MIN,
    REEVAL_QUIET_MIN,
    SOLAR_FORECAST_REEVAL_KWH,
    SOLAR_FORECAST_REEVAL_COOLDOWN_MIN,
    SOLAR_FORECAST_PERIOD_REEVAL_KWH,
    SOLAR_FORECAST_DAILY_RETRY_LIMIT,
    T_START_FALLBACK_HOUR,
    FLOOR_HYSTERESIS_PCT,
    CHARGE_EFFICIENCY,
    CONF_FULL_CHARGE_VOLTAGE_TAPER_ENABLED,
    NORMAL_BALANCE_CHARGE_POWER_W,
    WEEKLY_CHARGE_MARGIN_MIN_H,
    WEEKLY_CHARGE_MARGIN_RATIO,
    WEEKLY_CHARGE_TAIL_PCT,
    WEEKLY_CHARGE_TAIL_POWER_RATIO,
    normalize_solar_profile_mode,
)
from ..solar_forecast import (
    SolarForecastInput,
    SolarForecastPeriod,
    get_configured_solar_forecast_sensor,
    read_remaining_solar_kwh,
    read_solar_forecast_kwh,
    period_overlap_energy,
    solar_forecast_local_timezone,
    solar_forecast_period_energy_between,
    without_solar_off_hours,
)
from .energyzero import (
    ENERGYZERO_DOMAIN,
    ENERGYZERO_GET_PRICES_SERVICE,
    resolve_energyzero_source,
)
from ..control.max_soc_charge import MaxSocChargeManager
from ..control.pack_soc import effective_min_soc, soc_vs_ceiling
from ..drivers.base import can_take_setpoint, has_solar_production_source
from ..tracking.consumption_profile import adjust_remaining_fallback_energy
from ..tracking.charge_power_learner import planning_power_w
from ..energy import effective_round_trip_efficiency
from . import (
    DynamicPricingSchedule,
    PriceSlot,
    SLOT_PURPOSE_COMBINED,
    SLOT_PURPOSE_DEFICIT,
    SLOT_PURPOSE_NEGATIVE_PRICE,
    calculations,
)
from ..notifications import async_dismiss, async_notify, language
from ..notifications import plan as notifications
from .calculations import normalize_price_slots
from .chronological import (
    ENERGY_TOLERANCE_KWH,
    ChronologicalEvaluationRequest,
    ChronologicalEvaluationResult,
    ChronologicalPlan,
    EnergyDeadline,
    EnergyInterval,
    build_energy_deadlines,
    cap_battery_drain,
    evaluate_chronological_request,
    simulate_allocations,
)
from .optimizer import optimize_charge, optimizer_fallback_reason
from .planned_load import ceiling_overruns, planned_kwh, reserve_planned_import, same_readings
from .plan_inputs import (  # noqa: F401  (_apply_excluded_demand_claim: re-exported)
    _apply_excluded_demand_claim,
    fleet_plan_state,
    guaranteed_floor,
    weekly_charge_curve,
    weekly_reserve,
    battery_idle_intervals,
    EnergyProjection,
    energy_over,
    consumption_shape,
    solar_timeline,
    time_slot_window_hold,
    time_slot_window_keeps,
)
from .solar_timeline import (
    build_boundaries,
    build_solar_timeline,
    progress_shape_weights,
    provider_weights,
)
from .curtailment import (
    _export_price,
    BatterySnapshot,
    CurtailmentPlan,
    EXPORT_MODE_AUTOMATIC,
    EXPORT_MODE_CUSTOM,
    EXPORT_MODE_SELF_CONSUMPTION,
    calculate_opportunistic_space_kwh,
    normalize_export_mode,
    plan_curtailment,
)
from .nordpool import (
    NORDPOOL_DOMAIN,
    NORDPOOL_GET_PRICES_SERVICE,
    OfficialNordPoolSource,
    resolve_official_nordpool_source,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Import curves typed by hand: no sensor, the slots come from the clock.
_CLOCK_TARIFFS = (PRICE_INTEGRATION_TD20, PRICE_INTEGRATION_FIXED_TARIFF)


def _counts_towards_fleet_energy(controller, coordinator) -> bool:
    """Whether a battery's kilowatt-hours belong in the chronological plan.

    Delegates to the controller so there is one definition of "the fleet this
    integration plans for". Falls back to the shared capability helper for the
    test doubles that stand in for the controller here.
    """
    helper = getattr(controller, "_counts_towards_fleet_energy", None)
    if helper is not None:
        return bool(helper(coordinator))
    return can_take_setpoint(coordinator)


@dataclass(frozen=True)
class PlanRoom:
    """Smart Pre-Discharge as the optimizer planned it (``_dp_plan_room``;
    None = the module decides)."""

    # slot -> (net export kW, usable kWh it stops at, relative to the plan's start)
    orders: Mapping[PriceSlot, tuple[float, float]]
    # Slots with a risk quarter: the grid is held at 0 W there.
    risk: frozenset
    # Risk slot -> the stored kWh its sun can add (the reserve the
    # negative-price limiter protects).
    reserve: Mapping[PriceSlot, float]


# Seconds a settings change must stand before it re-plans (see the dirty flag).
CONFIG_REPLAN_SETTLE_S = 3.0

# A configured forecast may briefly be unavailable while its provider refreshes
# around midnight.  This is a retry grace period, not a delay applied to every
# predictive time slot.  The controller's existing charge-delay grace can
# override it at runtime; the local default keeps lightweight callers safe.
TIME_SLOT_FORECAST_GRACE_S = 300.0

# A plan is intentionally not rebuilt on every control sample: that would make
# the selected high-value blocks chatter while SOC telemetry is settling.  It
# is rebuilt when the available headroom has moved enough to change the answer,
# with a short cooldown to keep the Modbus/control path stable.
CURTAILMENT_AUTO_REPLAN_HEADROOM_DELTA_KWH = 0.5
CURTAILMENT_AUTO_REPLAN_COOLDOWN_S = 60.0

# Sensor attributes each integration expects to hold a LIST of price entries
# live in ``calculations.PRICE_LIST_ATTRS`` so the import and export curves
# share one definition.

# These values describe the forecast/timeline simulation itself.  They are
# deliberately kept separate from the current balance decision because the
# latter is replaced by pre-slot and evening re-evaluations that do not run
# the chronological planner.
_CHRONOLOGICAL_DIAGNOSTIC_KEYS = (
    "chronological_source",
    "battery_discharge_limit_w",
    "grid_carried_load_kwh",
    "battery_charge_power_w",
    "solar_timeline_source",
    "solar_forecast_original_source",
    "solar_forecast_conversion",
    "solar_remaining_raw_kwh",
    "solar_safety_margin_kwh",
    "solar_remaining_effective_kwh",
    "excluded_demand_claim_kwh",
    "solar_available_to_battery_kwh",
    "solar_timeline_effective_kwh",
    "solar_timeline_energy_error_kwh",
    "solar_timeline_fallback_reason",
    "solar_shown_fallback_reason",
    "solar_profile_mature",
    "solar_profile_days",
    "solar_profile_coverage_ratio",
    "solar_profile_generation",
    "solar_shadow_selected_source",
    "curtailment_timeline_mismatch",
    "earliest_projected_depletion",
    "minimum_projected_energy_kwh",
    "minimum_projected_soc",
    "deadline_required_kwh",
    "flexible_required_kwh",
    "deadline_shortfall_kwh",
    "total_shortfall_kwh",
    "energy_deadlines",
    "chronological_plan_reason",
    "guaranteed_floor_deadline",
    "cheaper_to_import_kwh",
    "awaiting_prices_kwh",
    "cheapest_rejected_slot",
)


def _in_frame_of(value: datetime, now: datetime) -> datetime:
    """Express a stored control-calendar time in ``now``'s frame.

    The control plan runs on naive local time, the Daily Operation projection
    and the diagnostics refresh on Home Assistant's aware now; a slot kept
    from one plan is compared with the other's clock.
    """
    if now.tzinfo is None:
        return value.replace(tzinfo=None)
    if value.tzinfo is None:
        return value.replace(tzinfo=now.tzinfo)
    return value.astimezone(now.tzinfo)


def _reeval_wait(step: int) -> timedelta:
    """The wait after a trigger's re-plan at ``step`` of REEVAL_BACKOFF_MIN."""
    return timedelta(minutes=REEVAL_BACKOFF_MIN[min(step, len(REEVAL_BACKOFF_MIN) - 1)])


def _reeval_ready(last_at: datetime | None, step: int, now: datetime) -> bool:
    """Whether the wait after a trigger's last re-plan is over. ``step`` 0 is
    the base wait, the one a release (energy handed back) keeps."""
    return last_at is None or now - last_at >= _reeval_wait(step)


def _reeval_next_step(last_at: datetime | None, step: int, now: datetime) -> int:
    """The step a growth re-plan at ``now`` leaves: one more, or the first
    again when REEVAL_QUIET_MIN went by after the last wait ended."""
    if last_at is None or now - last_at >= _reeval_wait(step) + timedelta(minutes=REEVAL_QUIET_MIN):
        return 0
    return min(step + 1, len(REEVAL_BACKOFF_MIN) - 1)


def _periods_cover(
    periods: Sequence[SolarForecastPeriod] | None,
    start: datetime,
    end: datetime,
    tz: Any,
) -> bool:
    """Whether any dated period overlaps [start, end); 0 kWh counts as data."""

    def _local(value: datetime) -> datetime:
        return value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)

    return bool(periods) and any(
        period.end > _local(start) and period.start < _local(end)
        for period in periods
    )


@dataclass(frozen=True)
class ChronologicalProjectionResult:
    """Read-only dashboard projection adapted from current runtime inputs.

    Unlike :class:`ChronologicalEvaluationResult`, this contains the source and
    solar diagnostics gathered by ``PricingManager``.  It never aliases or
    mutates the caller's base decision mapping and never persists controller
    diagnostics.
    """

    plan: ChronologicalPlan | None
    diagnostics: Mapping[str, Any]


class DynamicPricingEvaluationHorizon(Enum):
    """Energy horizon used to construct a dynamic-pricing calendar.

    The caller must choose deliberately: the automatic 00:05 run plans the
    complete horizon, whereas every later reconstruction only plans what remains
    until the next sunrise (``energy_horizon_end``). Keeping this as an enum rather
    than inferring it from the clock prevents a manual rebuild or a delayed retry
    from double-counting energy that has already been consumed or produced.
    """

    DAILY = "daily"
    REMAINING = "remaining"


# Points of fleet SOC below the plan's projected line that re-plan (step 10,
# measured: 3 recovers 87 % of what a consumption-deviation rule did, 5 less).
SOC_DROP_BELOW_PROJECTION = 3.0
# The same points above the line re-plan too, once the plan is this old.
SOC_RISE_MIN_PLAN_AGE = timedelta(hours=1)
# Within this time before a grid charge the margin's sun counts too (#958).
# No longer than SOC_RISE_MIN_PLAN_AGE, so it re-plans at most once a slot.
SOC_RISE_PRE_SLOT = timedelta(hours=1)
# After the plan's own completion time, how long a pending weekly full charge
# waits for the manager to see 100 % before the plan is rebuilt: its cutoff
# check takes seconds, and every minute after the slot the battery covers the
# house and the rest is bought back later.
WEEKLY_OVERDUE_GRACE = timedelta(minutes=2)
# Time Slot: wait before asking again while the SOC stays under the guaranteed
# minimum and the last evaluation decided not to charge.
FLOOR_REEVAL_INTERVAL = timedelta(minutes=15)


class PricingManager:
    """Dynamic-pricing / real-time-price engine for one config entry."""

    # Per-cycle state messages: INFO on a change, DEBUG while it repeats.
    _state_log_prev: str | None = None
    _state_log_cur: str | None = None
    # Real-Time Price: (when, average SOC, price, plan stamp) of the last
    # "charging not needed" decision, reused while none of them has moved.
    _rt_not_needed: tuple | None = None

    def __init__(self, hass: "HomeAssistant", controller: Any) -> None:
        self._hass = hass
        self._controller = controller
        self._last_dp_notification_key: tuple | None = None
        self._planned_load_checked_at: datetime | None = None  # last read of the planned-load trigger
        # The slot-start notice took the plan's card (#955).
        self._slot_start_shown = False
        self._last_dp_plan_args: tuple | None = None
        self._future_price_slots_cache_base: tuple[Any, ...] | None = None
        self._future_price_slots_cache: dict[Any, tuple[PriceSlot, ...]] = {}
        # Why the last sensor parse failed. Only the import caller promotes it
        # to ``controller._price_data_status``; the export curve must never
        # raise the import-price repair issue.
        self._last_sensor_parse_status: str | None = None
        # ((minute, threshold), windows) of the last solar_off_windows() answer.
        self._solar_off_cache: tuple[Any, ...] | None = None
        # Planner fallback visibility: ERROR log once per instance, and a
        # Repairs issue that is deleted once when the planner recovers.
        self._planner_fallback_logged = False
        self._planner_fallback_issue_created = False

    def _roll_state_log(self) -> None:
        """Start a control cycle: a state not logged in it is forgotten."""
        self._state_log_prev, self._state_log_cur = self._state_log_cur, None

    def _log_state_once(self, key: str, message: str, *args: Any) -> None:
        """Log at INFO when ``key`` differs from the previous cycle, else DEBUG."""
        level = logging.DEBUG if key == self._state_log_prev else logging.INFO
        self._state_log_cur = key
        _LOGGER.log(level, message, *args)

    def _now(self) -> datetime:
        """Return local wall-clock time, isolated for deterministic slot tests."""
        return local_now()

    def energy_horizon_end(self, now: datetime) -> datetime:
        """Return the next local day's sunrise, bounded to its first 12 hours."""
        from zoneinfo import ZoneInfo

        time_zone = getattr(getattr(self._hass, "config", None), "time_zone", "UTC")
        tz = ZoneInfo(time_zone)
        local_now = now.astimezone(tz) if now.tzinfo is not None else now
        horizon_date = local_now.date() + timedelta(days=1)
        # The control path compares horizons against naive local wall clocks,
        # so mirror the caller's awareness instead of forcing one of the two.
        midnight = datetime.combine(
            horizon_date,
            dt_time.min,
            tzinfo=tz if now.tzinfo is not None else None,
        )
        tracker = getattr(self._controller, "_consumption_tracker", None)
        calculate_sunrise = getattr(tracker, "calculate_sunrise", None)
        sunrise = calculate_sunrise(horizon_date) if callable(calculate_sunrise) else None
        if sunrise is None:
            return midnight
        return midnight + timedelta(hours=max(0.0, min(12.0, float(sunrise))))

    def _time_slot_windows(
        self, now: datetime
    ) -> list[tuple[int, datetime, datetime]]:
        """Configured windows as ``(index, start, end)`` runs around ``now``.

        Uses the ``days`` semantics of ``_time_slot_price_slots_for_horizon``:
        a window runs on each listed date by the date of its parts. Parts of
        the same window that touch at midnight are joined, so an overnight
        window is one run.
        """
        tz = now.tzinfo
        day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        runs: list[tuple[int, datetime, datetime]] = []
        today = now.date()
        for index, configured in enumerate(
            getattr(self._controller, "charging_time_slots", [])
        ):
            if not isinstance(configured, dict):
                continue
            if configured.get("enabled", True) is False:
                continue
            days = configured.get("days", []) or []
            try:
                start_time = dt_time.fromisoformat(str(configured["start_time"]))
                end_time = dt_time.fromisoformat(str(configured["end_time"]))
            except (KeyError, TypeError, ValueError):
                continue
            parts: list[tuple[datetime, datetime]] = []
            for offset in range(-1, 9):
                day = today + timedelta(days=offset)
                if day_names[day.weekday()] not in days:
                    continue
                day_start = datetime.combine(day, dt_time.min, tzinfo=tz)
                start = datetime.combine(day, start_time, tzinfo=tz)
                end = datetime.combine(day, end_time, tzinfo=tz)
                if start_time <= end_time:
                    parts.append((start, end))
                else:
                    parts.append((day_start, end))
                    parts.append((start, day_start + timedelta(days=1)))
            parts.sort()
            for start, end in parts:
                if end <= start:
                    continue
                if runs and runs[-1][0] == index and runs[-1][2] >= start:
                    runs[-1] = (index, runs[-1][1], max(runs[-1][2], end))
                else:
                    runs.append((index, start, end))
        return runs

    def _next_time_slot_start(self, now: datetime) -> datetime | None:
        """Start of the next window after the active one, or None.

        The next occurrence of a different configured window, at or after
        the end of the reference window (the active one, else the next to
        open): the same window's next day does not count. Looks at most 7
        days ahead and respects ``days`` and ``enabled`` (#611).
        """
        runs = self._time_slot_windows(now)
        # The window active now, else the upcoming one as if evaluating at
        # its start: a preview before a window sizes through to the one after.
        reference = next(
            (run for run in runs if run[1] <= now < run[2]), None
        ) or min((run for run in runs if run[1] > now), key=lambda r: r[1], default=None)
        if reference is None:
            return None
        limit = now + timedelta(days=7)
        starts = [
            start
            for index, start, _end in runs
            if index != reference[0] and reference[2] <= start <= limit
        ]
        return min(starts) if starts else None

    def _time_slot_horizon_end(self, now: datetime) -> tuple[datetime, bool]:
        """Horizon the Time Slot balance and plan size the charge against.

        ``(horizon_end, from_next_window)``: the next window's start, never
        past the next sunrise; local midnight when there is no next window.
        """
        next_start = self._next_time_slot_start(now)
        if next_start is None:
            midnight = now.replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            return midnight, False
        return min(next_start, self.energy_horizon_end(now)), True

    def time_slot_control_horizon(self, at: datetime) -> datetime:
        """Horizon the control plans against when a window opens at ``at``
        (``_apply_time_slot_chronological_plan``)."""
        end, from_next_window = self._time_slot_horizon_end(at)
        return end if from_next_window else self.energy_horizon_end(at)

    def time_slot_preview_horizon(
        self, now: datetime, opens: datetime
    ) -> datetime | None:
        """``time_slot_control_horizon`` of a window that opens at ``opens``,
        when the panel's plan can reach it from ``now``; else None.

        Past midnight the plan only has the sun the provider dates: without
        dated periods for tomorrow it would plan a sunless day, which the
        control, reading tomorrow's forecast when the window opens, will not.
        """
        horizon = self.time_slot_control_horizon(opens)
        tomorrow = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        if horizon <= tomorrow:
            return horizon
        if normalize_solar_profile_mode(
            getattr(self._controller, "solar_profile_mode", None)
        ) == "off":
            return None
        solar_input = self._read_remaining_solar_input(
            now=now, update_controller=False
        )
        covered = _periods_cover(
            solar_input.periods if solar_input is not None else None,
            tomorrow,
            min(horizon, tomorrow + timedelta(days=1)),
            solar_forecast_local_timezone(self._hass, self._controller, now),
        )
        return horizon if covered else None

    def planning_horizon_end(self, now: datetime, slots: Sequence[PriceSlot]) -> datetime:
        """Horizon the charge planner looks at, given the known price ``slots``.

        Normally ``energy_horizon_end``. Once tomorrow's prices are published it
        extends to the end of the price data, bounded to the sunrise after
        tomorrow (#710), so tonight's slots are valued against tomorrow's solar
        and evening peak. It only extends with the solar profile mode not off
        and a learned consumption profile. Without dated periods for tomorrow a
        mature learned solar profile stands in for them; without that it
        extends only to tomorrow's solar noon (the morning peak), so it never
        buys tonight for tomorrow afternoon/evening on a sun it cannot see.
        Without panels (nothing measures production, no forecast sensor) there
        is no such sun and the noon bound does not apply (#1038).
        """
        control_end = self.energy_horizon_end(now)
        # Why the horizon did (not) extend, published as a diagnostic (#817).
        if not slots:
            self.planning_horizon_reason = "no_price_slots"
            return control_end
        if normalize_solar_profile_mode(
            getattr(self._controller, "solar_profile_mode", None)
        ) == "off":
            # "off" ignores the provider's periods, so tomorrow's sun would
            # reach the balance but not the timeline.
            self.planning_horizon_reason = "solar_profile_off"
            return control_end
        end = min(
            max(slot.end for slot in slots),
            self.energy_horizon_end(now + timedelta(days=1)),
        )
        if end <= control_end:
            self.planning_horizon_reason = "no_tomorrow_prices"
            return control_end
        solar_input = self._read_remaining_solar_input(now=now, update_controller=False)
        periods = solar_input.periods if solar_input is not None else None
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        timezone = solar_forecast_local_timezone(self._hass, self._controller, now)
        # Coverage, not energy: a dated forecast of 0 kWh (snowy day) is data.
        covered = _periods_cover(periods, tomorrow, end, timezone)
        learned = False
        if not covered:
            learned = _periods_cover(
                self._learned_solar_periods(now, solar_input), tomorrow, end, timezone
            )
        no_solar = not (
            covered
            or learned
            or has_solar_production_source(self._controller)
            or get_configured_solar_forecast_sensor(self._controller, "remaining")
            or get_configured_solar_forecast_sensor(self._controller, "today")
        )
        if not covered and not learned and not no_solar:
            tracker = getattr(self._controller, "_consumption_tracker", None)
            try:
                noon_h = tracker.calculate_solar_noon(tomorrow.date())
            except (AttributeError, TypeError, ValueError):
                noon_h = None
            if noon_h is None:
                noon_h = 12.0
            # ponytail: neither a dated forecast nor a mature learned profile
            # sees tomorrow's sun; the noon cut keeps the purchase bounded.
            end = min(end, tomorrow + timedelta(hours=float(noon_h)))
            if end <= control_end:
                self.planning_horizon_reason = "no_tomorrow_solar_periods"
                return control_end
        forecast = self._profile_remaining_consumption(now, end)
        if forecast is None or forecast.source != "profile":
            self.planning_horizon_reason = "no_consumption_profile"
            return control_end
        self.planning_horizon_reason = (
            "extended"
            if covered
            else "extended_learned_solar" if learned
            else "extended_no_solar" if no_solar
            else "extended_no_tomorrow_solar"
        )
        return end

    def _extended_planning_end(self, now: datetime) -> datetime | None:
        """``planning_horizon_end`` when it extends past the control horizon."""
        slots = self.get_future_price_slots(
            horizon_end=self.energy_horizon_end(now + timedelta(days=1))
        )
        end = self.planning_horizon_end(now, slots)
        return end if end > self.energy_horizon_end(now) else None

    @staticmethod
    def evaluate_chronological_projection(
        request: ChronologicalEvaluationRequest,
    ) -> ChronologicalEvaluationResult:
        """Run the side-effect-free chronological evaluator.

        This small forwarding API is intentionally safe for dashboard callers:
        it receives an immutable request and cannot inspect or alter the
        controller.  Runtime-control code is responsible for adapting live
        state and explicitly persisting any diagnostics it wants to retain.
        """
        return evaluate_chronological_request(request)

    @classmethod
    def evaluate_dynamic_pricing_plan(
        cls, request: ChronologicalEvaluationRequest
    ) -> ChronologicalEvaluationResult:
        """Dynamic Pricing's control plan: the 2.0.0 optimizer (step 3, grid
        charge only), or the previous allocator for what it does not model yet.

        Pure: runs in an executor. The plan says which one built it.
        """
        reason = optimizer_fallback_reason(request)
        if reason is None:
            try:
                result = optimize_charge(request)
            except Exception:  # noqa: BLE001 - a plan from the allocator beats none
                _LOGGER.exception("Dynamic pricing: optimizer failed, previous planner used")
                reason = "optimizer_error"
            else:
                result.plan.planner = "optimizer"
                return result
        result = cls.evaluate_chronological_projection(request)
        result.plan.planner = f"allocator: {reason}"
        return result

    @staticmethod
    def _run_plan_steps(steps, evaluate):
        """Drive ``_chronological_plan_steps`` with a synchronous evaluator."""
        try:
            request = next(steps)
            try:
                evaluation = evaluate(request)
            except Exception as exc:  # noqa: BLE001 - the builder's fallback decides
                return steps.throw(exc)
            return steps.send(evaluation)
        except StopIteration as stop:
            return stop.value

    async def _async_run_plan_steps(self, steps, evaluate):
        """Drive ``_chronological_plan_steps`` with ``evaluate`` in an executor:
        the optimizer takes up to a second on a PC (design §6)."""
        if not hasattr(steps, "send"):
            return steps  # a test seam replaced the builder with its result
        try:
            request = next(steps)
            run = getattr(self._hass, "async_add_executor_job", None)
            try:
                if callable(run):
                    evaluation = await run(evaluate, request)
                else:  # test stand-ins without an executor
                    evaluation = evaluate(request)
            except Exception as exc:  # noqa: BLE001 - the builder's fallback decides
                return steps.throw(exc)
            return steps.send(evaluation)
        except StopIteration as stop:
            return stop.value

    def build_extended_chronological_projection(
        self,
        *,
        now: datetime,
        slots: Sequence[PriceSlot],
        base_decision_data: Mapping[str, Any] | None,
        price_ceiling: float | None,
        horizon_end: datetime,
    ) -> ChronologicalProjectionResult:
        """Build a cross-midnight dashboard projection without runtime writes.

        This is the only controller-aware adapter intended for Daily
        Operation.  It reads the current forecast/profile collaborators, but
        works on a private copy of ``base_decision_data`` and explicitly
        disables diagnostic persistence.  The required extended horizon keeps
        it distinct from the control planner's end-of-local-day contract.
        """
        daily_horizon_end = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        comparable_horizon_end = horizon_end
        if comparable_horizon_end.tzinfo is None and now.tzinfo is not None:
            comparable_horizon_end = comparable_horizon_end.replace(tzinfo=now.tzinfo)
        elif comparable_horizon_end.tzinfo is not None and now.tzinfo is None:
            comparable_horizon_end = comparable_horizon_end.replace(tzinfo=None)
        elif comparable_horizon_end.tzinfo is not None:
            comparable_horizon_end = comparable_horizon_end.astimezone(now.tzinfo)
        if comparable_horizon_end <= daily_horizon_end:
            raise ValueError(
                "dashboard projection horizon must extend beyond the local day"
            )

        diagnostics_data = dict(base_decision_data or {})
        # Daily Operation refreshes independently of predictive decisions. Its
        # curve must use the live remaining forecast, not the budget retained
        # by a morning evaluation. Read without updating controller diagnostics:
        # this adapter is deliberately a read-only dashboard boundary.
        live_solar_input = self._read_remaining_solar_input(
            now=now,
            update_controller=False,
        )
        if live_solar_input is not None and live_solar_input.source != "fallback":
            diagnostics_data["solar_forecast_input"] = live_solar_input
        plan = self._build_chronological_plan_for_horizon(
            now=now,
            slots=list(slots),
            decision_data=diagnostics_data,
            price_ceiling=price_ceiling,
            diagnostic_only=True,
            horizon_end=comparable_horizon_end,
            persist_diagnostics=False,
        )
        return ChronologicalProjectionResult(
            plan=plan,
            diagnostics=self._freeze_chronological_projection_diagnostics(
                diagnostics_data
            ),
        )

    async def async_refresh_chronological_diagnostics(
        self, *, now: datetime | None = None
    ) -> bool:
        """Refresh only the canonical control-horizon diagnostic snapshot.

        This is deliberately separate from both executable pricing plans and
        the Daily Operation view.  It builds a private current-horizon balance
        and persists only the chronological fields consumed by diagnostic
        entities.  In particular it must not replace the live decision,
        schedule, charge-delay state, or issue a battery command.
        """
        current = now if isinstance(now, datetime) else self._now()
        horizon_end = self.energy_horizon_end(current)
        if horizon_end <= current:
            return False

        try:
            # The balance calculation is intentionally local.  It supplies
            # the remaining-horizon scalar inputs needed by the canonical planner,
            # but is never assigned to ``_last_decision_data`` here.
            decision_data = dict(
                await self._evaluate_remaining_grid_charging(now=current)
            )
            plan = self._build_chronological_plan_for_horizon(
                now=current,
                slots=[],
                decision_data=decision_data,
                price_ceiling=None,
                diagnostic_only=True,
                horizon_end=horizon_end,
                persist_diagnostics=True,
            )
        except Exception as exc:  # noqa: BLE001 - diagnostics must not gate setup
            _LOGGER.debug(
                "Chronological diagnostics refresh failed: %s",
                exc,
                exc_info=True,
            )
            return False
        return plan is not None

    @staticmethod
    def _freeze_chronological_projection_diagnostics(
        diagnostics: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Return the projection fields as a mapping no caller can mutate."""
        result: dict[str, Any] = {
            key: diagnostics[key]
            for key in _CHRONOLOGICAL_DIAGNOSTIC_KEYS
            if key in diagnostics
        }
        result["chronological_planning_active"] = bool(
            diagnostics.get("chronological_planning_active", False)
        )
        if isinstance(result.get("energy_deadlines"), list):
            result["energy_deadlines"] = tuple(
                MappingProxyType(dict(item)) if isinstance(item, dict) else item
                for item in result["energy_deadlines"]
            )
        return MappingProxyType(result)

    def _time_slot_forecast_grace_s(self) -> float:
        """Return the configured forecast retry grace for Time Slot mode."""
        raw_grace = getattr(
            self._controller,
            "_forecast_grace_s",
            TIME_SLOT_FORECAST_GRACE_S,
        )
        try:
            grace = float(raw_grace)
        except (TypeError, ValueError):
            grace = TIME_SLOT_FORECAST_GRACE_S
        if not math.isfinite(grace):
            grace = TIME_SLOT_FORECAST_GRACE_S
        return max(0.0, grace)

    @staticmethod
    def _decision_day(now: datetime):
        """The day a midnight-horizon decision made at ``now`` belongs to.

        A decision made between 00:00 and 00:05 still reads the previous
        day's settling forecast, so it is stamped with that day: the 00:05
        new-day re-evaluation then still runs.
        """
        if now.time() < dt_time(0, 5):
            return (now - timedelta(days=1)).date()
        return now.date()

    @staticmethod
    def _is_new_day_since(
        eval_date: Any,
        now: datetime,
        *,
        is_initial_eval: bool = False,
    ) -> bool:
        """True once a midnight-horizon decision from an earlier day is stale.

        Time Slot and Real-Time Price size their charge only until local
        midnight. A decision still in force after midnight must be redone for
        the new day; 00:00-00:05 is left to settle like the daily evaluation.
        """
        if is_initial_eval or eval_date is None:
            return False
        try:
            return now.date() != eval_date and now.time() >= dt_time(0, 5)
        except (AttributeError, TypeError):
            return False

    def _time_slot_forecast_unavailable_elapsed_s(self, now: datetime) -> float:
        """Return seconds since the current slot began, tolerating old state."""
        entry_time = getattr(self._controller, "_slot_entry_time", None)
        if not isinstance(entry_time, datetime):
            return 0.0
        try:
            return max(0.0, (now - entry_time).total_seconds())
        except (TypeError, ValueError):
            # A restored aware/naive mismatch must not create an indefinite
            # retry.  Restart the grace clock from the current cycle instead.
            self._controller._slot_entry_time = now
            return 0.0

    def _reset_predictive_demand_runtime(self) -> None:
        """Clear demand-protection state whenever a predictive slot aborts."""
        reset = getattr(self._controller, "_reset_predictive_demand_runtime", None)
        if callable(reset):
            reset()
            return
        # Lightweight controller stand-ins and older restored runtimes.
        self._controller._predictive_charge_suspended_for_demand = False
        self._controller._predictive_demand_state = "charging"
        self._controller._predictive_demand_fresh_samples = 0
        self._controller._predictive_demand_recovery_samples = 0
        self._controller._predictive_protection_command_w = 0.0
        self._controller._predictive_protection_reason = None

    def _record_predictive_shortfall(self, mode: str) -> float:
        """Record target energy still missing when a non-calendar slot ends."""
        targets = getattr(self._controller, "_predictive_charge_target_soc", None) or {}
        missing = 0.0
        for coordinator, target_soc in targets.items():
            data = getattr(coordinator, "data", None) or {}
            try:
                capacity = max(0.0, float(data.get("battery_total_energy", 0.0) or 0.0))
                current = float(data.get("battery_soc", 0.0) or 0.0)
                missing += max(0.0, float(target_soc) - current) * capacity / 100.0
            except (TypeError, ValueError):
                continue
        if missing <= 0.01:
            self._controller._predictive_charge_target_soc = None
            return 0.0
        decision = getattr(self._controller, "_last_decision_data", None)
        if not isinstance(decision, dict):
            decision = {}
            self._controller._last_decision_data = decision
        # RT has no future calendar. Time Slot may immediately replace this
        # with a rebuilt quota for a later configured window.
        decision["predictive_shortfall_kwh"] = round(missing, 3)
        decision["deadline_shortfall_kwh"] = round(missing, 3)
        decision["shortfall_mode"] = mode
        self._controller._predictive_charge_target_soc = None
        _LOGGER.info("%s predictive slot ended with %.2f kWh pending", mode, missing)
        return missing

    # =========================================================================
    # Startup
    # =========================================================================

    async def startup_evaluation(self) -> None:
        """Run dynamic pricing evaluation at startup if the 00:05 window was missed.

        Called once via async_create_task after integration load. Waits 15 s for
        coordinators to complete their first poll, then evaluates if today's schedule
        has not been built yet (e.g. HA restarted after 00:05).
        """
        now = self._now()

        # Nothing to do if we're still before the normal 00:05 window
        eval_cutoff = now.replace(hour=0, minute=5, second=0, microsecond=0)
        if now < eval_cutoff:
            _LOGGER.debug("Dynamic pricing: startup check skipped — before 00:05 window")
            return

        # Already evaluated today (00:05 ran before the restart)
        if self._controller._dynamic_pricing_evaluated_date == now.date():
            _LOGGER.debug("Dynamic pricing: startup check skipped — already evaluated today")
            return

        # Give coordinators time to finish their first Modbus poll cycle
        await asyncio.sleep(15)

        if (
            not self._controller.predictive_charging_enabled
            or getattr(self._controller, "predictive_charging_overridden", False)
        ):
            return  # Unloaded during sleep

        coordinators_with_data = [
            c for c in self._controller.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and _counts_towards_fleet_energy(self._controller, c)
        ]
        if not coordinators_with_data:
            _LOGGER.warning(
                "Dynamic pricing: startup evaluation skipped — no coordinator data after 15 s"
            )
            return

        _LOGGER.info(
            "Dynamic pricing: running startup evaluation "
            "(restarted at %s, schedule not yet built for %s)",
            now.strftime("%H:%M"), now.date()
        )
        await self.evaluate_dynamic_pricing_now(
            horizon=DynamicPricingEvaluationHorizon.REMAINING,
            extended_horizon=True,
        )

    # =========================================================================
    # DYNAMIC PRICING: Price reading
    # =========================================================================

    def _get_price_unit(self) -> str:
        """Return the price unit label for the configured integration."""
        if self._controller.price_integration_type == PRICE_INTEGRATION_CKW:
            return "CHF/kWh"
        states = getattr(self._hass, "states", None)
        if states is not None and self._controller.price_sensor:
            state = states.get(self._controller.price_sensor)
            if state is not None:
                if (
                    self._controller.price_integration_type
                    == PRICE_INTEGRATION_NORDPOOL
                    and "raw_today" in state.attributes
                ):
                    # HACS may expose cents and/or MWh/Wh, but its parser
                    # normalizes every price to major currency/kWh.
                    currency = state.attributes.get("currency", "EUR")
                    return f"{currency}/kWh".replace("EUR/", "€/")
                unit = state.attributes.get("unit_of_measurement")
                if unit:
                    return str(unit).replace("EUR/", "€/")
        if self._controller.price_integration_type == PRICE_INTEGRATION_FIXED_TARIFF:
            # Typed by hand, in the currency Home Assistant is set to.
            return f"{self._hass.config.currency}/kWh".replace("EUR/", "€/")
        return "€/kWh"

    def _get_current_price(self) -> Optional[float]:
        """Return the current period price from the configured price sensor."""
        # Tibber is service-based: read the cached slots, not a sensor.
        if self._controller.price_integration_type == PRICE_INTEGRATION_TIBBER:
            now = self._now()
            for slot in self._controller._tibber_price_slots:
                if slot.start <= now < slot.end:
                    return slot.price
            return None

        if self._controller.price_integration_type in _CLOCK_TARIFFS:
            now = self._now()
            for slot in self._clock_tariff_price_slots():
                if slot.start <= now < slot.end:
                    return slot.price
            return None

        if self._controller.price_integration_type == PRICE_INTEGRATION_ENERGYZERO:
            now = self._now()
            for slot in self._energyzero_price_slots(self._controller.price_sensor):
                if slot.start <= now < slot.end:
                    return slot.price

        # The official Nord Pool service cache and sensor use the same
        # currency/kWh scale. Prefer the interval data so any official Nord Pool
        # price entity can be used to identify the desired market area.
        if self._official_nordpool_source() is not None:
            now = self._now()
            for slot in self._controller._nordpool_price_slots:
                if slot.start <= now < slot.end:
                    return slot.price

        if not self._controller.price_sensor:
            return None

        price_state = self._hass.states.get(self._controller.price_sensor)
        if price_state is None:
            return None

        if self._controller.price_integration_type == PRICE_INTEGRATION_CKW:
            now = self._now()
            for slot in calculations.parse_ckw_prices(price_state.attributes):
                if slot.start <= now < slot.end:
                    return slot.price

        if self._controller.price_integration_type == PRICE_INTEGRATION_EPEX:
            now = self._now()
            for slot in calculations.parse_epex_prices(price_state.attributes):
                if slot.start <= now < slot.end:
                    return slot.price

        if self._controller.price_integration_type in (
            PRICE_INTEGRATION_ENTSOE, PRICE_INTEGRATION_ENERPRICE
        ):
            now = self._now()
            for slot in calculations.parse_entsoe_prices(price_state.attributes):
                if slot.start <= now < slot.end:
                    return slot.price

        if self._controller.price_integration_type == PRICE_INTEGRATION_BE_ELECTRICITY:
            now = self._now()
            for slot in calculations.parse_be_electricity_prices(price_state.attributes):
                if slot.start <= now < slot.end:
                    return slot.price

        try:
            if self._controller.price_integration_type == PRICE_INTEGRATION_NORDPOOL:
                return calculations.normalize_nordpool_hacs_price(
                    price_state.state,
                    price_state.attributes,
                )
            return float(price_state.state)
        except (ValueError, TypeError):
            return None

    def _official_nordpool_source(self) -> OfficialNordPoolSource | None:
        """Return source metadata when the selected sensor is official Nord Pool."""
        if self._controller.price_integration_type != PRICE_INTEGRATION_NORDPOOL:
            return None
        if not self._controller.price_sensor:
            return None

        state = self._hass.states.get(self._controller.price_sensor)
        attributes = state.attributes if state is not None else None
        if attributes is not None and "raw_today" in attributes:
            return None
        services = getattr(self._hass, "services", None)
        if services is None or not services.has_service(
            NORDPOOL_DOMAIN,
            NORDPOOL_GET_PRICES_SERVICE,
        ):
            return None
        return resolve_official_nordpool_source(
            self._hass,
            self._controller.price_sensor,
        )

    # A failing provider (cloud outage, integration not loaded yet) used to be
    # called again on every 2.5 s control cycle, inside the control lock, with
    # a WARNING each time. Failed refreshes now back off; a success resets it.
    _REFRESH_BACKOFF_S = (60.0, 300.0, 900.0)
    _REFRESH_TIMEOUT_S = 30.0

    def _refresh_backoff_active(self, key: Any) -> bool:
        """True while a failed refresh of ``key`` must not be retried yet."""
        state = self.__dict__.get("_refresh_failures", {}).get(key)
        return state is not None and monotonic() < state[1]

    def _record_refresh_result(self, key: Any, ok: bool) -> int:
        """Track a refresh outcome; return the consecutive failure count."""
        failures = self.__dict__.setdefault("_refresh_failures", {})
        if ok:
            failures.pop(key, None)
            return 0
        count = failures.get(key, (0, 0.0))[0] + 1
        delay = self._REFRESH_BACKOFF_S[
            min(count, len(self._REFRESH_BACKOFF_S)) - 1
        ]
        failures[key] = (count, monotonic() + delay)
        return count

    async def _call_price_service(self, domain: str, service: str, data: dict):
        """Call a price service with a timeout, so a hung provider cannot
        stall the control cycle that awaits it."""
        return await asyncio.wait_for(
            self._hass.services.async_call(
                domain,
                service,
                data,
                blocking=True,
                return_response=True,
            ),
            timeout=self._REFRESH_TIMEOUT_S,
        )

    async def _maybe_refresh_tibber_prices(self, *, force: bool = False) -> None:
        """Poll ``tibber.get_prices`` and cache the slots when stale.

        Tibber has no price sensor. Without an explicit ``end``, the service
        defaults to today only (start of today to start of tomorrow); tomorrow's
        already-published slots (available after ~13:00) are only returned if
        ``end`` reaches past tomorrow midnight, so ``end`` is requested as the
        start of the day after tomorrow. Refreshes when the cache is empty,
        older than ``TIBBER_REFRESH_MINUTES``, or when ``force`` (before each
        evaluation). No-op for every other integration type.
        """
        if self._controller.price_integration_type != PRICE_INTEGRATION_TIBBER:
            return

        now = self._now()
        fetched = self._controller._tibber_prices_fetched_at
        if (
            not force
            and self._controller._tibber_price_slots
            and fetched is not None
            and (now - fetched) < timedelta(minutes=TIBBER_REFRESH_MINUTES)
        ):
            return
        if not force and self._refresh_backoff_active("tibber"):
            return

        if not self._hass.services.has_service("tibber", "get_prices"):
            _LOGGER.warning("Dynamic pricing: tibber.get_prices service not available")
            return

        from homeassistant.util import dt as dt_util

        end = dt_util.start_of_local_day() + timedelta(days=2)
        try:
            response = await self._call_price_service(
                "tibber", "get_prices", {"end": end.isoformat()}
            )
        except Exception as exc:
            failures = self._record_refresh_result("tibber", False)
            (_LOGGER.warning if failures == 1 else _LOGGER.debug)(
                "Dynamic pricing: tibber.get_prices call failed (%d in a row): %r",
                failures,
                exc,
            )
            return

        slots = calculations.parse_tibber_prices((response or {}).get("prices") or {})
        if slots:
            self._controller._tibber_price_slots = slots
            self._controller._tibber_prices_fetched_at = now
            self._record_refresh_result("tibber", True)
            _LOGGER.info("Dynamic pricing: refreshed %d Tibber price slots", len(slots))
        else:
            failures = self._record_refresh_result("tibber", False)
            (_LOGGER.warning if failures == 1 else _LOGGER.debug)(
                "Dynamic pricing: tibber.get_prices returned no usable slots"
            )

    async def _maybe_refresh_nordpool_prices(self, *, force: bool = False) -> None:
        """Poll the official Nord Pool service for today's and tomorrow's prices.

        HACS Nordpool sensors keep using ``raw_today`` / ``raw_tomorrow`` and
        never enter this path. The official integration's entities only expose
        scalar prices, so their selected entity supplies the config entry and
        market area for ``nordpool.get_prices_for_date``.
        """
        source = self._official_nordpool_source()
        if source is None:
            return

        from homeassistant.util import dt as dt_util

        now = self._now()
        service_date = dt_util.now().date()
        source_key = (source.config_entry_id, source.area, service_date)
        fetched = self._controller._nordpool_prices_fetched_at
        cached_source_key = getattr(
            self._controller,
            "_nordpool_price_source_key",
            None,
        )
        if (
            not force
            and self._controller._nordpool_price_slots
            and cached_source_key == source_key
            and fetched is not None
            and (now - fetched) < timedelta(minutes=NORDPOOL_REFRESH_MINUTES)
        ):
            return
        backoff_key = ("nordpool", source_key)
        if not force and self._refresh_backoff_active(backoff_key):
            return

        async def _fetch(date) -> dict:
            service_data: dict[str, Any] = {
                "config_entry": source.config_entry_id,
                "date": date,
            }
            if source.area:
                service_data["areas"] = [source.area]
            return await self._call_price_service(
                NORDPOOL_DOMAIN, NORDPOOL_GET_PRICES_SERVICE, service_data
            )

        try:
            response = await _fetch(service_date)
        except Exception as exc:
            failures = self._record_refresh_result(backoff_key, False)
            (_LOGGER.warning if failures == 1 else _LOGGER.debug)(
                "Dynamic pricing: nordpool.get_prices_for_date call failed "
                "(%d in a row): %r",
                failures,
                exc,
            )
            return

        slots = calculations.parse_nordpool_service_prices(response or {}, source.area)
        if slots:
            # The service answers one delivery day per call. Without tomorrow,
            # an evening plan can only see slots before midnight and books
            # today's remaining hours even when the night is cheaper. Tomorrow
            # is published around 13:00 CET; before that the call fails or
            # returns nothing, which is normal and retried on the next refresh.
            try:
                tomorrow_response = await _fetch(service_date + timedelta(days=1))
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug(
                    "Dynamic pricing: Nord Pool prices for tomorrow not available yet: %s",
                    exc,
                )
                tomorrow_response = None
            if tomorrow_response:
                known = {slot.start for slot in slots}
                slots.extend(
                    slot
                    for slot in calculations.parse_nordpool_service_prices(
                        tomorrow_response, source.area
                    )
                    if slot.start not in known
                )
                slots.sort(key=lambda slot: slot.start)
            self._controller._nordpool_price_slots = slots
            self._controller._nordpool_prices_fetched_at = now
            self._controller._nordpool_price_source_key = source_key
            self._record_refresh_result(backoff_key, True)
            _LOGGER.info(
                "Dynamic pricing: refreshed %d official Nord Pool price slots for %s",
                len(slots),
                source.area or "the configured area",
            )
        else:
            failures = self._record_refresh_result(backoff_key, False)
            (_LOGGER.warning if failures == 1 else _LOGGER.debug)(
                "Dynamic pricing: nordpool.get_prices_for_date returned no usable slots"
            )

    def _td20_price_slots(self) -> list:
        """Slots of the Spanish 2.0TD fixed tariff for today and tomorrow."""
        ctrl = self._controller
        prices = (ctrl.td20_price_punta, ctrl.td20_price_llano, ctrl.td20_price_valle)
        if None in prices:
            return []
        today = self._now().date()
        # ponytail: two days, like every other provider; the tariff is known
        # further ahead, widen this if the planner ever looks past tomorrow.
        return calculations.td20_price_slots(
            (today, today + timedelta(days=1)), *prices, ctrl._td20_workdays
        )

    def _fixed_tariff_price_slots(self) -> list:
        """Slots of the fixed tariff by time bands for today and tomorrow."""
        ctrl = self._controller
        bands = getattr(ctrl, "fixed_tariff_bands", None)
        base_price = getattr(ctrl, "fixed_tariff_base_price", None)
        if not bands or base_price is None:
            return []
        today = self._now().date()
        return calculations.fixed_tariff_price_slots(
            (today, today + timedelta(days=1)), bands, base_price, ctrl._td20_workdays
        )

    def _clock_tariff_price_slots(self) -> list:
        """Slots of whichever hand-typed tariff is the import curve."""
        if self._controller.price_integration_type == PRICE_INTEGRATION_FIXED_TARIFF:
            return self._fixed_tariff_price_slots()
        return self._td20_price_slots()

    async def _maybe_refresh_td20_workdays(self) -> None:
        """Ask the Workday integration whether today and tomorrow are holidays.

        The Workday binary sensor only knows today, and the eve of a holiday is
        exactly when the all-valle day ahead matters, so the dates are asked
        through ``workday.check_date``. Without a Workday entity only weekends
        are valle. One round of calls per day: the answer for a date is fixed.
        """
        ctrl = self._controller
        entity_id = getattr(ctrl, "td20_workday_entity", None)
        if ctrl.price_integration_type not in _CLOCK_TARIFFS or not entity_id:
            return
        today = self._now().date()
        days = (today, today + timedelta(days=1))
        if all(day in ctrl._td20_workdays for day in days):
            return
        if self._refresh_backoff_active("td20"):
            return
        try:
            workdays = {}
            for day in days:
                response = await self._call_price_service(
                    "workday",
                    "check_date",
                    {"entity_id": entity_id, "check_date": day.isoformat()},
                )
                workdays[day] = bool(response[entity_id]["workday"])
        except Exception as exc:  # noqa: BLE001 - weekends-only until it answers
            failures = self._record_refresh_result("td20", False)
            (_LOGGER.warning if failures == 1 else _LOGGER.debug)(
                "Dynamic pricing: workday.check_date on %s failed (%d in a row), "
                "%s holidays are not applied: %r",
                entity_id, failures,
                "2.0TD" if ctrl.price_integration_type == PRICE_INTEGRATION_TD20
                else "fixed tariff",
                exc,
            )
            return
        ctrl._td20_workdays = workdays
        self._record_refresh_result("td20", True)

    async def _maybe_refresh_service_prices(self, *, force: bool = False) -> None:
        """Refresh whichever service-based price provider is configured."""
        await self._maybe_refresh_td20_workdays()
        await self._maybe_refresh_tibber_prices(force=force)
        await self._maybe_refresh_nordpool_prices(force=force)
        await self._maybe_refresh_energyzero_prices(force=force)

    def _energyzero_source(self, entity_id: str | None):
        """Resolve an EnergyZero entity only while its response service exists."""
        services = getattr(self._hass, "services", None)
        if services is None or not services.has_service(
            ENERGYZERO_DOMAIN, ENERGYZERO_GET_PRICES_SERVICE
        ):
            return None
        return resolve_energyzero_source(self._hass, entity_id)

    @staticmethod
    def _energyzero_source_key(source) -> tuple:
        return source.config_entry_id, source.price_type, source.interval

    def _energyzero_price_slots(self, entity_id: str | None) -> list:
        """Return cached service slots for the selected EnergyZero entity."""
        source = self._energyzero_source(entity_id)
        if source is None:
            return []
        key = self._energyzero_source_key(source)
        return list(self._controller._energyzero_price_slots.get(key, ()))

    async def _maybe_refresh_energyzero_prices(self, *, force: bool = False) -> None:
        """Fetch today's and, when published, tomorrow's EnergyZero prices."""
        services = getattr(self._hass, "services", None)
        if services is None or not services.has_service(
            ENERGYZERO_DOMAIN, ENERGYZERO_GET_PRICES_SERVICE
        ):
            return

        entity_ids = [self._controller.price_sensor]
        export_sensor = getattr(self._controller, "export_price_sensor", None)
        if export_sensor:
            entity_ids.append(export_sensor)

        from homeassistant.util import dt as dt_util

        now = self._now()
        today = dt_util.now().date()
        for entity_id in dict.fromkeys(entity_ids):
            source = self._energyzero_source(entity_id)
            if source is None:
                continue
            key = self._energyzero_source_key(source)
            fetched_at = self._controller._energyzero_prices_fetched_at.get(key)
            if (
                not force
                and self._controller._energyzero_price_slots.get(key)
                and fetched_at is not None
                and (now - fetched_at) < timedelta(minutes=ENERGYZERO_REFRESH_MINUTES)
            ):
                continue
            backoff_key = ("energyzero", key)
            if not force and self._refresh_backoff_active(backoff_key):
                continue

            slots = []
            for request_date in (today, today + timedelta(days=1)):
                service_data = {
                    "config_entry": source.config_entry_id,
                    "incl_vat": True,
                    "price_type": source.price_type,
                    "interval": source.interval,
                    "start": request_date.isoformat(),
                    "end": request_date.isoformat(),
                }
                try:
                    response = await self._call_price_service(
                        ENERGYZERO_DOMAIN,
                        ENERGYZERO_GET_PRICES_SERVICE,
                        service_data,
                    )
                except Exception as exc:
                    _LOGGER.debug(
                        "Dynamic pricing: EnergyZero prices unavailable for %s: %s",
                        request_date,
                        exc,
                    )
                    continue
                slots.extend(calculations.parse_energyzero_prices(response or {}))

            if slots:
                unique_slots = {
                    (slot.start, slot.end): slot for slot in slots
                }
                self._controller._energyzero_price_slots[key] = sorted(
                    unique_slots.values(), key=lambda slot: slot.start
                )
                self._controller._energyzero_prices_fetched_at[key] = now
                self._record_refresh_result(backoff_key, True)
                _LOGGER.info(
                    "Dynamic pricing: refreshed %d EnergyZero price slots",
                    len(self._controller._energyzero_price_slots[key]),
                )
            else:
                failures = self._record_refresh_result(backoff_key, False)
                (_LOGGER.warning if failures == 1 else _LOGGER.debug)(
                    "Dynamic pricing: energyzero.get_energy_prices returned no usable "
                    "slots for %s",
                    entity_id,
                )

    def maybe_check_price_data_health(self) -> None:
        """Periodically re-parse prices and raise/clear the price-data Repairs issue.

        ``_price_data_status`` is only refreshed when something actually asks for
        prices. In dynamic-pricing mode that is the 00:05 evaluation and whatever
        the control loop happens to need, so a price sensor that stops delivering
        usable slots can go unnoticed for days: charging silently falls back to its
        no-price behaviour and only an attribute buried on the predictive-charging
        binary sensor says why. Poll it on a slow timer instead and surface a
        sustained failure in Repairs.
        """
        ctrl = self._controller
        mono = monotonic()

        if not self._prices_are_load_bearing():
            # Feature off, or a mode that does not consume price slots: prices
            # cannot be "broken" here. Clear a stale issue (it is persistent, so it
            # can outlive the run that raised it) and stop tracking.
            ctrl._price_data_bad_since = None
            self._clear_price_data_issue()
            return

        last = ctrl._price_health_last_check
        if last is not None and mono - last < PRICE_HEALTH_CHECK_INTERVAL_S:
            return
        ctrl._price_health_last_check = mono
        self._parse_price_data(quiet=True)  # refreshes _price_data_status
        self._update_price_data_issue(mono)

    def _prices_are_load_bearing(self) -> bool:
        """Whether something in this configuration actually consumes price slots.

        Dynamic pricing schedules from them directly. Real-time price mode charges
        off the scalar current price, so slots only matter there for the charge
        delay's price-aware release — without it a slot-less sensor is no defect
        and must not raise a repair.
        """
        ctrl = self._controller
        if not getattr(ctrl, "predictive_charging_enabled", False):
            return False
        mode = getattr(ctrl, "predictive_charging_mode", None)
        if mode == PREDICTIVE_MODE_DYNAMIC_PRICING:
            return True
        return mode == PREDICTIVE_MODE_REALTIME_PRICE and bool(
            getattr(ctrl, "charge_delay_enabled", False)
        )

    def _clear_price_data_issue(self) -> None:
        """Delete the price-data issue, at most once per controller run.

        The issue is created with ``is_persistent=True``, so it survives a restart
        while ``_price_data_issue_created`` does not. Keying the delete on that flag
        would therefore strand an issue raised in an earlier run forever. Key it on
        a separate "already cleared this run" flag instead, so the first healthy
        check after any start removes a stale issue.
        """
        ctrl = self._controller
        if ctrl._price_data_issue_cleared:
            return
        ctrl._price_data_issue_cleared = True
        ctrl._price_data_issue_created = False
        ir.async_delete_issue(
            ctrl.hass, DOMAIN, f"price_data_unusable_{ctrl.config_entry.entry_id}"
        )

    def _update_price_data_issue(self, mono: float) -> None:
        """Create or clear the Repairs issue for unusable price data.

        Only a failure sustained for ``PRICE_DATA_ISSUE_DELAY_S`` raises the issue,
        so an integration reload, a provider outage or the day-ahead publication gap
        does not flap it. Mirrors the slow-sensor repair: at most one creation per
        controller run, cleared as soon as prices parse again.
        """
        ctrl = self._controller
        status = ctrl._price_data_status or ""

        if status.startswith("ok"):
            ctrl._price_data_bad_since = None
            self._clear_price_data_issue()
            return

        if ctrl._price_data_bad_since is None:
            ctrl._price_data_bad_since = mono
            return
        if (
            ctrl._price_data_issue_created
            or mono - ctrl._price_data_bad_since < PRICE_DATA_ISSUE_DELAY_S
        ):
            return

        ctrl._price_data_issue_created = True
        ctrl._price_data_issue_cleared = False
        _LOGGER.warning(
            "Dynamic pricing: price data unusable (%s) for over %.0f minutes - "
            "price-aware charging is inactive",
            status, PRICE_DATA_ISSUE_DELAY_S / 60,
        )
        ir.async_create_issue(
            ctrl.hass,
            DOMAIN,
            f"price_data_unusable_{ctrl.config_entry.entry_id}",
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="price_data_unusable",
            translation_placeholders={
                "sensor": ctrl.price_sensor or "-",
                "status": status,
                "minutes": f"{PRICE_DATA_ISSUE_DELAY_S / 60:.0f}",
            },
        )

    def get_future_price_slots(self, horizon_end=None) -> list:
        """Public accessor for parsed future PriceSlots (today, future-only).

        Thin, quiet wrapper around :meth:`_parse_price_data` for other managers
        (e.g. the charge-delay price-aware release) that poll prices every control
        cycle and must not spam the log. Logging is demoted to debug level here.
        """
        now = self._now()
        state = None
        states = getattr(self._hass, "states", None)
        price_sensor = getattr(self._controller, "price_sensor", None)
        if states is not None and price_sensor:
            try:
                state = states.get(price_sensor)
            except (AttributeError, TypeError):
                state = None
        base_key = (
            now.date(),
            now.hour,
            now.minute // 15,
            price_sensor,
            id(state),
            getattr(state, "last_updated", None),
            tuple(sorted(getattr(self._controller, "_td20_workdays", {}).items())),
            id(getattr(self._controller, "_tibber_price_slots", None)),
            getattr(self._controller, "_tibber_prices_fetched_at", None),
            id(getattr(self._controller, "_nordpool_price_slots", None)),
            getattr(self._controller, "_nordpool_prices_fetched_at", None),
            tuple(sorted(getattr(self._controller, "_energyzero_prices_fetched_at", {}).items())),
        )
        # ponytail: the dict only holds the horizons used inside one 15-minute
        # window; it is reset with the base key, so it cannot grow.
        if base_key != self._future_price_slots_cache_base:
            self._future_price_slots_cache_base = base_key
            self._future_price_slots_cache = {}
        cached = self._future_price_slots_cache.get(horizon_end)
        if cached is not None:
            return list(cached)
        slots = self._parse_price_data(horizon_end=horizon_end, quiet=True)
        self._future_price_slots_cache[horizon_end] = tuple(slots)
        return list(slots)

    def get_future_export_price_slots(self, horizon_end=None, *, now=None) -> list:
        """Return future slots from the export/feed-in curve.

        Falls back to the import curve when no export sensor is configured,
        which is both the historical behaviour and the economically correct one
        under net metering, where export is credited at the import price.

        This path deliberately never writes ``_price_data_status``: a flaky
        export sensor must not raise the import-price repair issue, which gates
        load-bearing pricing features.

        An earlier ``now`` also returns the slots since then (the chart's past).
        """
        now = now or self._now()
        controller = self._controller
        entity_id = getattr(controller, "export_price_sensor", None)
        if not entity_id and self._td20_export_price() is not None:
            # Flat surplus compensation on the hourly grid of the import curve.
            slots = self._filter_future_slots(
                normalize_price_slots(self._clock_tariff_price_slots()),
                horizon_end,
                now=now,
            )
            return [slot._replace(price=self._td20_export_price()) for slot in slots]
        if not entity_id:
            # The import parse writes its own health status, and this caller
            # asks for a short horizon (the solar window), which legitimately
            # empties after sunset. Restore the status so the import diagnostic
            # does not flap to "no_future_slots" on a healthy price feed.
            # Only that one artifact is restored: an unavailable sensor or a
            # bad payload is a real fault the health check must still see.
            previous_status = getattr(controller, "_price_data_status", None)
            slots = self.get_future_price_slots(horizon_end)
            if getattr(controller, "_price_data_status", None) == "no_future_slots":
                controller._price_data_status = previous_status
            return slots
        integration_type = (
            getattr(controller, "export_price_integration_type", None)
            or controller.price_integration_type
        )
        if integration_type == PRICE_INTEGRATION_ZONNEPLAN:
            export_entries = self._parse_sensor_price_slots(
                entity_id, integration_type, quiet=True,
                parser=calculations.parse_zonneplan_export_slots,
            )
            horizon = self._effective_horizon(horizon_end, now=now)
            future_entries = [
                (slot, bare_epex)
                for slot, bare_epex in export_entries
                if slot.end > now and slot.start <= horizon
            ]
            return self._apply_zonneplan_export_curve_entries(future_entries)

        raw_slots = self._parse_sensor_price_slots(
            entity_id, integration_type, quiet=True
        )
        return self._filter_future_slots(raw_slots, horizon_end, now=now)

    def _td20_export_price(self) -> float | None:
        """The flat 2.0TD surplus price, when that tariff is the import curve."""
        if getattr(self._controller, "price_integration_type", None) not in _CLOCK_TARIFFS:
            return None
        return getattr(self._controller, "td20_export_price", None)

    def _has_export_curve(self) -> bool:
        """True when export has its own price: a sensor or the 2.0TD surplus price."""
        return bool(getattr(self._controller, "export_price_sensor", None)) or (
            self._td20_export_price() is not None
        )

    def current_trade_prices(self) -> tuple[float, float, float] | None:
        """Buy price and the two sell prices of the moment, or None without one.

        Solar and battery export sell at the same price: Zonneplan's sun bonus
        pays both (#997). With no export curve both are the buy price (net
        metering); the optimizer values export at 0 instead.
        """
        buy = self._get_current_price()
        if buy is None:
            return None
        if not self._has_export_curve():
            return buy, buy, buy
        now = self._now()
        for slot in self.get_future_export_price_slots():
            if slot.start <= now < slot.end:
                return buy, slot.price, slot.price
        return None

    def _apply_zonneplan_export_curve_entries(
        self,
        slot_entries: list[tuple[PriceSlot, float | None]],
    ) -> list:
        """Apply Zonneplan export pricing to ``(slot, bare_epex)`` pairs.

        Under Dutch net metering (through 31 December 2026), export is credited
        at the full tax-inclusive import price. From 1 January 2027, net metering
        expires and export is compensated at bare EPEX derived from
        ``price_tax_excluded``:
            bare EPEX = (price_tax_excluded - 0.02) / 1.21
        ``calculations.zonneplan_export_price`` adds the sun bonus and the
        statutory minimum to it.

        When ``zonneplan_export_bonus_enabled`` is on, daylight slots receive the
        sun bonus (for both solar and battery export, per #997). Under net
        metering, slots with (bare EPEX + 0.02) > 0 get it as an uplift:
            uplift = (bare EPEX + 0.02) * 1.10 - bare EPEX
        Night export stays at the base export price. Entries without
        ``bare_epex`` keep their existing price with no bonus.
        """
        controller = self._controller
        bonus_enabled = bool(getattr(controller, "zonneplan_export_bonus_enabled", False))
        tracker = getattr(controller, "_consumption_tracker", None)
        calculate_sunrise = getattr(tracker, "calculate_sunrise", None)
        calculate_sunset = getattr(tracker, "calculate_sunset", None)
        sun_times: dict = {}

        def in_daylight(slot) -> bool:
            if not callable(calculate_sunrise) or not callable(calculate_sunset):
                return False
            day = slot.start.date()
            if day not in sun_times:
                sun_times[day] = (calculate_sunrise(day), calculate_sunset(day))
            sunrise, sunset = sun_times[day]
            if sunrise is None or sunset is None:
                return False
            midpoint = slot.start + (slot.end - slot.start) / 2
            hour = midpoint.hour + midpoint.minute / 60 + midpoint.second / 3600
            return float(sunrise) <= hour < float(sunset)

        result = []
        for slot, bare_epex in slot_entries:
            # Entries without a tax-excluded price keep theirs without a bonus.
            if bare_epex is None:
                result.append(slot)
                continue

            sun_bonus = bonus_enabled and in_daylight(slot)
            if slot.start >= DUTCH_NET_METERING_END_DATE:
                price = calculations.zonneplan_export_price(
                    bare_epex, slot.start, sun_bonus=sun_bonus
                )
                result.append(slot._replace(price=price))
                continue

            if sun_bonus and bare_epex + ZONNEPLAN_EXPORT_BONUS_FIXED_EUR_PER_KWH > 0:
                bonus_uplift = (
                    (bare_epex + ZONNEPLAN_EXPORT_BONUS_FIXED_EUR_PER_KWH)
                    * (1 + ZONNEPLAN_EXPORT_BONUS_RATE)
                    - bare_epex
                )
                slot = slot._replace(price=slot.price + bonus_uplift)
            result.append(slot)
        return result

    def _parse_sensor_price_slots(
        self,
        entity_id: str,
        integration_type: str,
        *,
        quiet: bool = False,
        parser: Callable[[dict], list] | None = None,
    ) -> list:
        """Parse one price sensor without changing the import-price health status.

        ``parser`` overrides the provider's default parser for Zonneplan export
        entries that also carry bare EPEX. Failures are reported through the
        logger and ``_last_sensor_parse_status`` for the import caller.
        """
        _warn = _LOGGER.debug if quiet else _LOGGER.warning
        # Service-based: the cache does not depend on the sensor's state.
        if integration_type == PRICE_INTEGRATION_ENERGYZERO:
            slots = self._energyzero_price_slots(entity_id)
            if not slots:
                _warn("Dynamic pricing: no EnergyZero price data cached for %s", entity_id)
                self._last_sensor_parse_status = "no_slots"
                return []
            self._last_sensor_parse_status = None
            return slots

        state = self._hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            _warn("Dynamic pricing: price sensor %s unavailable", entity_id)
            self._last_sensor_parse_status = "sensor_unavailable"
            return []

        attrs = state.attributes
        # A template-built price sensor whose attribute renders to something
        # Home Assistant cannot literal_eval (e.g. a list containing datetime
        # objects) lands here as a plain string. Iterating it would walk single
        # characters, and every per-entry parse failure is debug-level, so the
        # integration would silently run without prices. Catch the type here.
        stringified = calculations.stringified_price_attrs(integration_type, attrs)
        if stringified:
            _warn(
                "Dynamic pricing: price sensor %s exposes attribute(s) %s as a string "
                "instead of a list — the sensor's template most likely renders values "
                "(e.g. datetimes) that Home Assistant cannot convert back to a list. "
                "Emit ISO-8601 strings instead.",
                entity_id, ", ".join(stringified),
            )
            self._last_sensor_parse_status = "bad_format"
            return []

        raw_slots = (
            parser(attrs) if parser is not None
            else calculations.parse_prices_for_integration(integration_type, attrs)
        )
        if not raw_slots:
            _warn(
                "Dynamic pricing: no price data parsed from %s (integration=%s)",
                entity_id, integration_type,
            )
            self._last_sensor_parse_status = "no_slots"
            return []

        self._last_sensor_parse_status = None
        return raw_slots

    @staticmethod
    def _effective_horizon(horizon_end, *, now: datetime) -> datetime:
        """Default to end of local day when ``horizon_end`` is omitted."""
        if horizon_end is not None:
            return horizon_end
        return now.replace(hour=23, minute=59, second=59, microsecond=0)

    @classmethod
    def _filter_future_slots(cls, raw_slots: list, horizon_end=None, *, now: datetime) -> list:
        """Keep slots that end in the future and start within the horizon.

        Default (``horizon_end=None``) keeps today-only semantics so mid-day
        restarts do not pull in tomorrow — callers that need cross-midnight
        slots pass an explicit horizon.
        """
        effective_horizon = cls._effective_horizon(horizon_end, now=now)
        return [s for s in raw_slots if s.end > now and s.start <= effective_horizon]

    def _raw_price_slots(self, *, quiet=False) -> tuple[list, str]:
        """Return every parsed slot of the configured price source.

        The second item is the price-data status to report when the list is
        empty. Nothing is filtered by time and no status is stored. Slots are
        normalized for DST nights (see ``normalize_price_slots``).
        """
        raw_slots, failure = self._raw_price_slots_unnormalized(quiet=quiet)
        return normalize_price_slots(raw_slots), failure

    def _raw_price_slots_unnormalized(self, *, quiet=False) -> tuple[list, str]:
        """Every parsed slot of the configured source, as the parsers return it."""
        _warn = _LOGGER.debug if quiet else _LOGGER.warning
        official_nordpool = self._official_nordpool_source()
        if official_nordpool is not None:
            # Official integration: use the service cache refreshed by
            # _maybe_refresh_nordpool_prices. HACS remains in the sensor branch.
            raw_slots = list(self._controller._nordpool_price_slots)
            if not raw_slots:
                _warn("Dynamic pricing: no official Nord Pool price data cached")
            return raw_slots, "no_slots"
        if self._controller.price_integration_type == PRICE_INTEGRATION_TIBBER:
            # Service-based: use the cached slots refreshed by _maybe_refresh_tibber_prices.
            raw_slots = list(self._controller._tibber_price_slots)
            if not raw_slots:
                _warn("Dynamic pricing: no Tibber price data cached")
            return raw_slots, "no_slots"
        if self._controller.price_integration_type == PRICE_INTEGRATION_TD20:
            raw_slots = self._td20_price_slots()
            if not raw_slots:
                _warn("Dynamic pricing: the 2.0TD period prices are not configured")
            return raw_slots, "no_slots"
        if self._controller.price_integration_type == PRICE_INTEGRATION_FIXED_TARIFF:
            raw_slots = self._fixed_tariff_price_slots()
            if not raw_slots:
                _warn("Dynamic pricing: the fixed tariff bands and prices are not configured")
            return raw_slots, "no_slots"
        if self._controller.price_integration_type == PRICE_INTEGRATION_ENERGYZERO:
            raw_slots = self._energyzero_price_slots(self._controller.price_sensor)
            if not raw_slots:
                _warn("Dynamic pricing: no EnergyZero price data cached")
            return raw_slots or [], "no_slots"
        if not self._controller.price_sensor:
            _warn("Dynamic pricing: no price sensor configured")
            return [], "no_sensor"
        self._last_sensor_parse_status = None
        raw_slots = self._parse_sensor_price_slots(
            self._controller.price_sensor,
            self._controller.price_integration_type,
            quiet=quiet,
        )
        return raw_slots or [], self._last_sensor_parse_status or "no_slots"

    def price_slots_between(self, start: datetime, end: datetime) -> list:
        """Return the price slots overlapping ``[start, end)``, past ones included.

        For display (the daily operation chart): it reads the same source as
        the planner, but leaves the price-data status and the log alone.
        """
        try:
            raw_slots, _failure = self._raw_price_slots(quiet=True)
        except Exception:  # noqa: BLE001 - display data must not break control
            _LOGGER.debug("Price slots for display unavailable", exc_info=True)
            return []
        return sorted(
            (slot for slot in raw_slots if slot.end > start and slot.start < end),
            key=lambda slot: slot.start,
        )

    def export_price_slots_for(self, slots: list[PriceSlot]) -> list[PriceSlot]:
        """``slots``, past ones included, at the export price the plan uses.

        For display, like ``price_slots_between``, which gives the slots. Empty
        when export has no price of its own.
        """
        if not slots:
            return []
        prices = self._optimizer_export_prices(
            slots, slots[-1].end, now=slots[0].start
        ) or {}
        return [
            slot._replace(price=prices[slot.start])
            for slot in slots
            if slot.start in prices
        ]

    def _whole_day_average_price(self, now: datetime) -> float | None:
        """Time-weighted mean price of ``now``'s local day, 00:00 to 24:00.

        None unless the feed still reaches back to the start of the day.
        """
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        day_slots = self.price_slots_between(day_start, day_end)
        if not day_slots or day_slots[0].start > day_start:
            return None
        weighted = seconds = 0.0
        for slot in day_slots:
            duration = (
                min(slot.end, day_end) - max(slot.start, day_start)
            ).total_seconds()
            weighted += slot.price * duration
            seconds += duration
        return weighted / seconds

    def _dp_blocked_price_slots(
        self, now: datetime, horizon_end: datetime, price_block: float
    ) -> list[PriceSlot]:
        """Price-block slots using each day's published average, independent of plan horizon."""
        local_end = (
            horizon_end.replace(tzinfo=None)
            if horizon_end.tzinfo is None
            else horizon_end.astimezone(now.tzinfo).replace(tzinfo=None)
        )
        future_price_slots = self.get_future_price_slots(horizon_end=local_end)
        price_reference = self._dp_price_discharge_references(now, price_block)
        return [
            slot for slot in future_price_slots
            if slot.price <= price_reference(slot.start.date())
        ]

    def _dp_price_discharge_references(
        self, now: datetime, fallback: float
    ) -> Callable[[Any], float]:
        """Return cached per-day automatic discharge references.

        Explicit thresholds stay fixed across the horizon. Automatic references
        use all published prices for each day, falling back to today's threshold
        when a day's average is not available.
        """
        controller = self._controller
        fixed_threshold = (
            getattr(controller, "discharge_price_threshold", None)
            if getattr(controller, "discharge_price_threshold", None) is not None
            else getattr(controller, "max_price_threshold", None)
        )
        references = {now.date(): fallback}

        def reference(day) -> float:
            if day not in references:
                average = (
                    self._whole_day_average_price(datetime.combine(day, dt_time.min))
                    if fixed_threshold is None
                    else None
                )
                references[day] = fallback if average is None else average
            return references[day]

        return reference

    def _parse_price_data(self, *, horizon_end=None, quiet=False) -> list:
        """Read price sensor and return list[PriceSlot] for remaining slots up to horizon_end.

        Dispatches to the correct parser based on price_integration_type.
        When horizon_end is None, defaults to end of current day (today 23:59:59).
        Returns empty list on error. When quiet=True, status logging is demoted to
        debug so high-frequency callers do not spam the log.
        """
        raw_slots, failure = self._raw_price_slots(quiet=quiet)
        if not raw_slots:
            self._controller._price_data_status = failure
            return []

        # Filter to remaining slots within the requested horizon.
        filtered = self._filter_future_slots(raw_slots, horizon_end, now=self._now())
        # Slots that parse but all lie in the past leave price-aware charging just as
        # dead as a parse failure (e.g. a template sensor frozen on yesterday's
        # entries), so this is a distinct status rather than "ok (0 slots)" — the
        # latter reads as healthy to the health check. In normal operation the
        # horizon only empties in the last minutes before midnight, far short of the
        # sustained window that raises a repair.
        if not filtered:
            self._controller._price_data_status = "no_future_slots"
        else:
            self._controller._price_data_status = f"ok ({len(filtered)} slots)"
        (_LOGGER.debug if quiet else _LOGGER.info)(
            "Dynamic pricing: parsed %d slots (%d within horizon)", len(raw_slots), len(filtered)
        )
        return filtered

    # =========================================================================
    # DYNAMIC PRICING: Scheduling helpers
    # =========================================================================

    def is_in_dynamic_pricing_slot(self) -> bool:
        """Return True if current time falls within a selected cheap slot."""
        if not self._controller._dynamic_pricing_schedule:
            return False
        now = self._now()
        return any(s.start <= now < s.end for s in self._controller._dynamic_pricing_schedule.selected_slots)

    def _negative_price_feature_enabled(self) -> bool:
        """Return the complete scope gate for opportunistic import charging."""
        controller = self._controller
        return bool(
            getattr(controller, "negative_price_charging_enabled", False)
            and getattr(controller, "predictive_charging_enabled", False)
            and getattr(controller, "predictive_charging_mode", None)
            == PREDICTIVE_MODE_DYNAMIC_PRICING
        )

    def _opportunistic_target_for(self, coordinator) -> float:
        """Return the SOC ceiling the controller charges to (100% on a weekly day)."""
        ceiling = getattr(self._controller, "_charge_ceiling_soc", None)
        return float(ceiling(coordinator)) if callable(ceiling) else float(coordinator.max_soc)

    def _opportunistic_battery_eligible(self, coordinator) -> bool:
        """Return whether runtime ownership allows this battery to participate."""
        if (
            getattr(coordinator, "data", None) is None
            or not getattr(coordinator, "is_available", True)
            or getattr(coordinator, "battery_manual_mode_enabled", False)
            or not can_take_setpoint(coordinator)
            or not getattr(coordinator, "allow_charge", True)
            or getattr(coordinator, "rs485_user_disabled", False)
        ):
            return False
        controller = self._controller
        tracker = getattr(controller, "_non_responsive", None)
        if tracker is not None and tracker.is_excluded(coordinator):
            return False
        for method_name in ("_is_backup_function_active", "_is_manual_slot_owned"):
            method = getattr(controller, method_name, None)
            if method is not None and method(coordinator):
                return False
        return True

    def _negative_price_energy_needed_kwh(self) -> float:
        """Battery energy still required to reach all opportunistic SOC targets."""
        needed = 0.0
        for coordinator in getattr(self._controller, "coordinators", []):
            data = getattr(coordinator, "data", None)
            if not self._opportunistic_battery_eligible(coordinator):
                continue
            try:
                capacity = float(data.get("battery_total_energy", 0.0) or 0.0)
                soc = float(data.get("battery_soc", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if capacity <= 0:
                continue
            needed += max(0.0, self._opportunistic_target_for(coordinator) - soc) / 100.0 * capacity
        return needed

    def _opportunistic_target_pending(self) -> bool:
        """Return whether at least one battery remains below its own target.

        With no eligible battery this cycle the answer is unknown, not
        "target reached": report True so the plan survives a transient gap.
        """
        any_eligible = False
        for coordinator in getattr(self._controller, "coordinators", []):
            data = getattr(coordinator, "data", None)
            if not self._opportunistic_battery_eligible(coordinator):
                continue
            any_eligible = True
            try:
                if float(data.get("battery_soc", 0.0) or 0.0) < self._opportunistic_target_for(coordinator):
                    return True
            except (TypeError, ValueError):
                continue
        return not any_eligible

    def _current_price_is_opportunistic(self) -> bool:
        """Validate the live normalized import price against the inclusive gate."""
        if not self._negative_price_feature_enabled():
            return False
        price = self._get_current_price()
        if price is None or not math.isfinite(price):
            return False
        return price < 0.0

    @staticmethod
    def _merge_slot_purpose(left: str | None, right: str) -> str:
        """Combine independent reasons assigned to the same physical interval."""
        if left is None or left == right:
            return right
        return SLOT_PURPOSE_COMBINED

    @staticmethod
    def _schedule_type_from_purposes(purposes) -> str:
        """Summarise typed slots as deficit, negative_price or combined."""
        values = set(purposes)
        if SLOT_PURPOSE_COMBINED in values or {
            SLOT_PURPOSE_DEFICIT,
            SLOT_PURPOSE_NEGATIVE_PRICE,
        }.issubset(values):
            return SLOT_PURPOSE_COMBINED
        if SLOT_PURPOSE_NEGATIVE_PRICE in values:
            return SLOT_PURPOSE_NEGATIVE_PRICE
        return SLOT_PURPOSE_DEFICIT

    def _slot_overlaps_curtailment_risk(self, slot: PriceSlot) -> bool:
        """Return whether Smart Pre-discharge protects this solar-risk window."""
        if not self._smart_predischarge_enabled():
            return False
        room = self._plan_room()
        if room is not None:
            return any(slot.start < risk.end and risk.start < slot.end for risk in room.risk)
        plan = getattr(self._controller, "_curtailment_plan", None)
        return bool(
            plan
            and not bool(getattr(plan, "is_fail_safe", False))
            and any(
                slot.start < risk.end and risk.start < slot.end
                for risk in getattr(plan, "risk_slots", [])
            )
        )

    def _curtailment_opportunistic_space(self, plan: CurtailmentPlan) -> float:
        """Return live free space after protecting the remaining solar reserve."""
        controller_space = getattr(
            self._controller, "_curtailment_opportunistic_space_kwh", None
        )
        if controller_space is not None:
            try:
                value = float(controller_space)
                if math.isfinite(value):
                    return max(0.0, value)
            except (TypeError, ValueError):
                pass

        explicit_space = getattr(plan, "opportunistic_space_kwh", None)
        try:
            explicit_value = float(explicit_space or 0.0)
        except (TypeError, ValueError):
            explicit_value = 0.0
        if math.isfinite(explicit_value) and explicit_value > 1e-6:
            return explicit_value

        # This fallback makes manually-created legacy plans safe and useful in
        # tests: derive the value from their old headroom fields when present.
        try:
            free = float(getattr(plan, "current_headroom_kwh", 0.0) or 0.0)
            reserve = float(
                getattr(plan, "solar_reserve_remaining_kwh", None)
                or getattr(plan, "required_headroom_kwh", 0.0)
                or 0.0
            )
        except (TypeError, ValueError):
            return 0.0
        return calculate_opportunistic_space_kwh(free, reserve)

    def _curtailment_opportunistic_targets(
        self, space_kwh: float
    ) -> dict[object, float] | None:
        """Allocate only the spare, non-reserved SOC to import charging."""
        if space_kwh <= 1e-6:
            return None
        entries: list[tuple[object, float, float, float]] = []
        for coordinator in getattr(self._controller, "coordinators", []):
            if not self._opportunistic_battery_eligible(coordinator):
                continue
            data = getattr(coordinator, "data", None) or {}
            try:
                soc = float(data.get("battery_soc", 0.0) or 0.0)
                capacity = float(data.get("battery_total_energy", 0.0) or 0.0)
                max_soc = float(getattr(coordinator, "max_soc", 100.0))
            except (TypeError, ValueError):
                continue
            free = max(0.0, (max_soc - soc) / 100.0 * capacity)
            if capacity > 0 and free > 1e-6:
                entries.append((coordinator, soc, capacity, free))
        total_free = sum(entry[3] for entry in entries)
        if total_free <= 1e-6:
            return None

        allowed = min(max(0.0, space_kwh), total_free)
        targets: dict[object, float] = {}
        for coordinator, soc, capacity, free in entries:
            allocation = allowed * free / total_free
            targets[coordinator] = min(
                float(getattr(coordinator, "max_soc", 100.0)),
                soc + allocation / capacity * 100.0,
            )
        return targets or None

    def _prepare_curtailment_opportunistic_charge(
        self,
        plan: CurtailmentPlan,
        slot: PriceSlot | None,
        purpose: str | None,
    ) -> bool:
        """Apply a transient SOC ceiling for a risk-window opportunity charge."""
        controller = self._controller
        limited = bool(
            slot is not None
            and purpose in {SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED}
            and self._slot_overlaps_curtailment_risk(slot)
        )
        was_limited = bool(
            getattr(controller, "_curtailment_opportunity_limited", False)
        )
        had_transient_target = getattr(
            controller, "_curtailment_opportunistic_target_soc", None
        ) is not None
        controller._curtailment_opportunity_limited = limited
        if not limited:
            # A slot can remain active while the live risk window moves past
            # it. Remove the old reserve ceiling in that transition so normal
            # negative-price charging resumes up to the configured SOC max.
            controller._curtailment_opportunistic_target_soc = None
            if purpose in {SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED} and (
                was_limited or had_transient_target
            ):
                controller._predictive_charge_target_soc = None
                controller._grid_charging_initialized = False
            return False

        space = self._curtailment_opportunistic_space(plan)
        targets = self._curtailment_opportunistic_targets(space)
        if not targets:
            controller._curtailment_opportunity_limited = False
            return False

        # A combined slot still has to satisfy its ordinary predictive deficit.
        # The solar-space ceiling only limits the opportunistic part; it must
        # never turn a required charge (especially the guaranteed-minimum-SOC
        # safety exception) into an under-charge.
        if purpose == SLOT_PURPOSE_COMBINED:
            deficit_targets = getattr(
                controller, "_predictive_deficit_target_soc", None
            )
            if not deficit_targets:
                compute_deficit = getattr(
                    controller, "_compute_deficit_target_soc", None
                )
                if callable(compute_deficit):
                    try:
                        deficit_targets = compute_deficit()
                    except (AttributeError, TypeError, ValueError):
                        deficit_targets = None
            if isinstance(deficit_targets, dict):
                for coordinator, deficit_target in deficit_targets.items():
                    if coordinator in targets:
                        targets[coordinator] = max(
                            targets[coordinator], float(deficit_target)
                        )

        # The guaranteed floor is an explicit safety override even for a pure
        # opportunity slot.  Keep it per battery so another battery's spare
        # headroom cannot mask a battery that is below its own floor.
        if getattr(controller, "_predictive_min_soc_floor_enabled", False):
            floor = float(
                getattr(controller, "_predictive_min_soc_floor", 0.0) or 0.0
            )
            for coordinator in list(targets):
                try:
                    current_soc = float(
                        (getattr(coordinator, "data", None) or {}).get(
                            "battery_soc", 0.0
                        )
                        or 0.0
                    )
                except (AttributeError, TypeError, ValueError):
                    continue
                if current_soc < floor:
                    targets[coordinator] = max(targets[coordinator], floor)

        # The controller normally recomputes its typed target when the grid
        # handler is uninitialised.  Mark this transient target as initialized so
        # that it cannot silently replace the solar reserve with max_soc.
        controller._predictive_charge_target_soc = targets
        controller._curtailment_opportunistic_target_soc = targets
        if not getattr(controller, "_grid_charging_initialized", False):
            max_power = min(
                self._contracted_charge_ceiling(),
                max(0.0, float(getattr(controller, "max_charge_capacity", 0.0) or 0.0)),
            )
            controller.previous_power = -max_power
            controller.previous_error = 0
            controller._grid_charging_initialized = True
            controller.first_execution = False
        return True

    def _effective_slot_purpose(self, slot: PriceSlot) -> str | None:
        """Return the purpose still authorised for a slot at this instant."""
        schedule = getattr(self._controller, "_dynamic_pricing_schedule", None)
        if schedule is None:
            return None
        purpose = (
            schedule.purpose_for(slot)
            if hasattr(schedule, "purpose_for")
            else getattr(schedule, "slot_purposes", {}).get(slot, SLOT_PURPOSE_DEFICIT)
        )

        pre_purposes = getattr(self._controller, "_dp_pre_evaluated_purposes", {})
        if slot.start in pre_purposes:
            purpose = pre_purposes[slot.start]
            if purpose is None:
                return None

        has_deficit = purpose in {SLOT_PURPOSE_DEFICIT, SLOT_PURPOSE_COMBINED}
        has_opportunity = purpose in {
            SLOT_PURPOSE_NEGATIVE_PRICE,
            SLOT_PURPOSE_COMBINED,
        }
        deficit_needed = bool(
            getattr(
                schedule,
                "deficit_charging_needed",
                getattr(schedule, "charging_needed", True),
            )
        )
        if (
            slot.start in getattr(self._controller, "_dp_pre_evaluated_slots", {})
            and slot.start not in pre_purposes
        ):
            deficit_needed = bool(
                self._controller._dp_pre_evaluated_slots[slot.start]
            )

        opportunity_needed = bool(
            has_opportunity
            and self._current_price_is_opportunistic()
            and self._opportunistic_target_pending()
            and (
                not self._slot_overlaps_curtailment_risk(slot)
                or self._curtailment_opportunistic_space(
                    getattr(self._controller, "_curtailment_plan", None)
                    or CurtailmentPlan()
                )
                > 1e-6
            )
        )
        deficit_needed = has_deficit and deficit_needed
        if deficit_needed and opportunity_needed:
            return SLOT_PURPOSE_COMBINED
        if opportunity_needed:
            return SLOT_PURPOSE_NEGATIVE_PRICE
        if deficit_needed:
            return SLOT_PURPOSE_DEFICIT
        return None

    def _prune_completed_opportunities(self) -> None:
        """Drop future opportunistic work once every battery reached its target."""
        schedule = getattr(self._controller, "_dynamic_pricing_schedule", None)
        if schedule is None or not hasattr(schedule, "slot_purposes"):
            return
        keep = []
        purposes = {}
        deficit_needed = bool(getattr(schedule, "deficit_charging_needed", False))
        for slot in schedule.selected_slots:
            purpose = schedule.purpose_for(slot)
            if purpose == SLOT_PURPOSE_NEGATIVE_PRICE:
                continue
            if purpose == SLOT_PURPOSE_COMBINED:
                if not deficit_needed:
                    continue
                purpose = SLOT_PURPOSE_DEFICIT
            keep.append(slot)
            purposes[slot] = purpose
        schedule.selected_slots = keep
        schedule.slot_purposes = purposes
        schedule.negative_price_charging_needed = False
        schedule.negative_price_hours_needed = 0.0
        schedule.negative_price_energy_kwh = 0.0
        schedule.charging_needed = deficit_needed
        schedule.schedule_type = self._schedule_type_from_purposes(purposes.values())
        schedule.hours_needed = sum(
            max(0.0, (slot.end - slot.start).total_seconds() / 3600.0)
            for slot in keep
        )
        if keep:
            effective_power_kw = min(
                self._contracted_charge_ceiling(),
                self._planning_charge_capacity(),
            ) / 1000.0
            (
                schedule.average_price,
                schedule.estimated_cost,
            ) = calculations.schedule_price_summary(
                keep,
                effective_power_kw,
                getattr(schedule, "slot_cost_energy_kwh", None),
            )
        if not keep:
            self._controller._dynamic_pricing_schedule = None

    def clear_negative_price_runtime(self, reason: str = "cleanup") -> None:
        """Clear transient opportunity state without disturbing deficit charging."""
        self._prune_completed_opportunities()
        controller = self._controller
        if getattr(controller, "predictive_charging_mode", None) != PREDICTIVE_MODE_DYNAMIC_PRICING:
            controller._predictive_charge_suspended_for_demand = False
        active_purpose = getattr(controller, "_active_dynamic_slot_purpose", None)
        if active_purpose == SLOT_PURPOSE_NEGATIVE_PRICE:
            controller.grid_charging_active = False
            controller._current_price_slot_active = False
            controller._grid_charging_initialized = False
            controller._predictive_charge_suspended_for_demand = False
            controller._active_dynamic_slot_purpose = None
            controller._predictive_charge_target_soc = None
            controller.previous_power = 0
            controller.previous_error = 0
        elif active_purpose == SLOT_PURPOSE_COMBINED:
            controller._active_dynamic_slot_purpose = SLOT_PURPOSE_DEFICIT
            deficit_target = getattr(
                controller, "_predictive_deficit_target_soc", None
            )
            controller._predictive_charge_target_soc = deficit_target
            if deficit_target is None:
                controller._grid_charging_initialized = False
        elif active_purpose == SLOT_PURPOSE_DEFICIT:
            # Cleanup is opportunity-specific; an ordinary active deficit slot
            # keeps both ownership and its already-calculated target.
            pass
        else:
            controller._active_dynamic_slot_purpose = None
            controller._predictive_charge_target_soc = None
        if hasattr(controller, "_dp_pre_evaluated_purposes"):
            controller._dp_pre_evaluated_purposes = {}
        _LOGGER.debug("Negative-price charging runtime cleared: %s", reason)

    # =========================================================================
    # SMART PREDISCHARGE / ANTI-CURTAILMENT
    # =========================================================================

    def _smart_predischarge_enabled(self) -> bool:
        """Return the feature gate, including the dynamic-pricing scope."""
        return bool(
            getattr(self._controller, "smart_predischarge_enabled", False)
            and getattr(self._controller, "predictive_charging_enabled", False)
            and not getattr(self._controller, "predictive_charging_overridden", False)
            and getattr(self._controller, "predictive_charging_mode", None)
            == PREDICTIVE_MODE_DYNAMIC_PRICING
        )

    def _curtailment_plan_slots(self, slots: list[PriceSlot], now: datetime) -> list[PriceSlot]:
        """Keep the daily solar plan on the current local day only."""
        return [slot for slot in slots if slot.end > now and slot.start.date() == now.date()]

    @staticmethod
    def _future_slot_matches_operation_block(slot: PriceSlot, operation_slots: list[dict]) -> bool:
        """Return whether the user's time slots forbid discharge in ``slot``."""
        # The control's rule (_is_time_slot_allowed): discharge is restricted only
        # once an enabled slot allows it, and then to the slots that do.
        allowing = [
            item for item in operation_slots
            if item.get("enabled", True) and item.get("allow_discharge", False)
        ]
        # shortcut: only an "all" slot surely restricts every battery; a fleet
        # restricted by per-battery slots alone is not projected.
        if not any(item.get("battery_scope", "all") == "all" for item in allowing):
            return False

        def covers(operation_slot: dict) -> bool:
            days = operation_slot.get("days", [])
            try:
                # HA's TimeSelector stores "HH:MM:SS"; fromisoformat takes both.
                start = dt_time.fromisoformat(str(operation_slot.get("start_time")))
                end = dt_time.fromisoformat(str(operation_slot.get("end_time")))
            except ValueError:
                return False

            def matches(moment: datetime) -> bool:
                day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[moment.weekday()]
                if day not in days:
                    return False
                if start <= end:
                    return start <= moment.time() < end
                return moment.time() >= start or moment.time() < end

            # Checking both ends catches ordinary and cross-midnight recurring slots.
            return matches(slot.start) or matches(slot.end - timedelta(seconds=1))

        return not any(covers(item) for item in allowing)

    def _curtailment_operation_blocked_slots(self, slots: list[PriceSlot]) -> list[PriceSlot]:
        configured = self._controller.config_entry.data.get("no_discharge_time_slots", [])
        if not configured:
            return []
        if isinstance(configured, dict):
            configured = [configured]
        return [
            slot
            for slot in slots
            if self._future_slot_matches_operation_block(slot, configured)
        ]

    def _curtailment_battery_snapshots(self) -> list[BatterySnapshot]:
        """Read live battery limits without bypassing any user ownership."""
        snapshots: list[BatterySnapshot] = []
        reserve = max(0.0, float(getattr(self._controller, "predischarge_reserve_soc", 0.0) or 0.0))
        guaranteed = (
            float(getattr(self._controller, "_predictive_min_soc_floor", 0.0) or 0.0)
            if getattr(self._controller, "_predictive_min_soc_floor_enabled", False)
            else 0.0
        )
        for coordinator in self._controller.coordinators:
            data = coordinator.data or {}
            eligible = bool(
                data
                and coordinator.is_available
                and not getattr(coordinator, "battery_manual_mode_enabled", False)
                and _counts_towards_fleet_energy(self._controller, coordinator)
                and not self._controller._non_responsive.is_excluded(coordinator)
                and not self._controller._is_backup_function_active(coordinator)
                and not coordinator.rs485_user_disabled
                and not self._controller._is_manual_slot_owned(coordinator)
            )
            # A user/time-slot blocker must prevent a forced plan.  Price and
            # this feature's own transient blockers are deliberately ignored:
            # the former changes with each future slot and the latter is rebuilt.
            blockers = self._controller.get_discharge_blockers(coordinator)
            hard_blockers = set(blockers) - {
                "price_discharge",
                "price_reserve",
                "curtailment_negative_window",
                "curtailment_floor",
            }
            can_discharge = eligible and not hard_blockers
            try:
                soc = float(data.get("battery_soc"))
                capacity = float(data.get("battery_total_energy"))
                max_discharge = float(self._controller._battery_power_limit(coordinator, False))
                max_soc = float(coordinator.max_soc)
                floor = max(
                    float(self._controller._effective_discharge_min_soc(coordinator)[0]),
                    guaranteed,
                    reserve,
                )
            except (AttributeError, TypeError, ValueError):
                eligible = False
                can_discharge = False
                soc = capacity = max_discharge = max_soc = floor = 0.0
            snapshots.append(
                BatterySnapshot(
                    name=coordinator.name,
                    soc_pct=soc,
                    capacity_kwh=capacity,
                    max_soc_pct=max_soc,
                    floor_soc_pct=floor,
                    max_discharge_power_w=max_discharge,
                    eligible=eligible,
                    can_discharge=can_discharge,
                )
            )
        # The sale and pre-discharge planners sum these powers; together the
        # batteries never discharge above the optional system limit (#1005).
        system_limit = getattr(self._controller, "_configured_system_limit", None)
        cap = system_limit(False) if system_limit is not None else 0
        total = sum(
            snapshot.max_discharge_power_w
            for snapshot in snapshots
            if snapshot.eligible and snapshot.can_discharge
        )
        if 0 < cap < total:
            snapshots = [
                replace(
                    snapshot,
                    max_discharge_power_w=snapshot.max_discharge_power_w * cap / total,
                )
                if snapshot.eligible and snapshot.can_discharge
                else snapshot
                for snapshot in snapshots
            ]
        return snapshots

    def _refresh_curtailment_floor_blocks(
        self, snapshots: list[BatterySnapshot]
    ) -> None:
        """Guard the configured smart reserve while a smart discharge is live."""
        controller = self._controller
        for coordinator in controller.coordinators:
            controller.remove_discharge_block("curtailment_floor", coordinator=coordinator)

        snapshots_by_name = {snapshot.name: snapshot for snapshot in snapshots}
        for coordinator in controller.coordinators:
            snapshot = snapshots_by_name.get(coordinator.name)
            if snapshot is None or not snapshot.eligible or not snapshot.can_discharge:
                continue
            if snapshot.soc_pct <= snapshot.floor_soc_pct + 1e-6:
                controller.set_discharge_block(
                    "curtailment_floor",
                    "predischarge_reserve_or_soc_floor",
                    {
                        "battery": snapshot.name,
                        "soc": snapshot.soc_pct,
                        "floor_soc": snapshot.floor_soc_pct,
                    },
                    coordinator=coordinator,
                )

    def _solar_forecast_is_remaining(self) -> bool:
        """Whether the configured solar sensor reports production still to come.

        A whole-day figure must keep its cumulative day-share when it is spread
        over future slots; only a remaining-today figure may be renormalised
        onto them. One reader, so every consumer answers this the same way.
        """
        forecast = read_solar_forecast_kwh(self._hass, self._controller)
        return bool(forecast is not None and forecast.source == "remaining")

    def _curtailment_forecast_model(self, now: datetime) -> tuple[float | None, object | None, float | None]:
        """Return the forecast and matching future horizon for curtailment."""
        forecast = read_solar_forecast_kwh(self._hass, self._controller)
        if forecast is None:
            return None, None, None
        forecast_kwh = forecast.kwh
        is_remaining = forecast.source == "remaining"

        tracker = getattr(self._controller, "_consumption_tracker", None)
        if tracker is None:
            return None, None, None
        try:
            t_start = getattr(self._controller, "_solar_t_start", None)
            if t_start is None:
                t_start = tracker.calculate_sunrise()
            if t_start is None:
                return None, None, None
            if getattr(self._controller, "_solar_t_start", None) is not None:
                t_end = tracker.estimate_t_end()
            else:
                t_end = 2 * tracker.calculate_solar_noon() - t_start
            if t_end <= t_start:
                return None, None, None
            fraction_fn = self._provider_solar_fraction(now, t_start, t_end)
            if fraction_fn is None:
                fraction_fn = lambda hour: tracker.get_solar_fraction_done(hour, t_start, t_end)
            daily_consumption = float(tracker.get_avg_daily_consumption())
            # A remaining solar sensor applies only to future slots.  Use the
            # matching remaining load instead of comparing it to a full day.
            if is_remaining:
                now_h = now.hour + now.minute / 60.0 + now.second / 3600.0
                window_hours = tracker.get_consumption_window_hours_per_day()
                remaining_window = tracker.consumption_window_hours_in_range(now_h, 24.0)
                daily_consumption *= remaining_window / window_hours if window_hours > 0 else 0.0
        except (AttributeError, TypeError, ValueError):
            return None, None, None
        return forecast_kwh, fraction_fn, daily_consumption

    def _provider_solar_fraction(self, now: datetime, t_start: float, t_end: float):
        """Today's share of solar done by an hour, from the provider's periods.

        The sine from sunrise to sunset assumes a flat horizon: it puts the
        morning sun where a hill, a building or the provider's damping keeps
        the panels dark, and the charge planner (which follows the provider)
        then disagrees with every caller of this model. A provider's dated
        periods know when the panels see the sun. Returns None, so the caller
        keeps the sine, when the periods do not cover today's daylight.
        """
        periods = getattr(self._controller, "solar_forecast_periods", None)
        if not periods:
            return None
        try:
            timezone = solar_forecast_local_timezone(self._hass, self._controller, now)
            local_now = (
                now.astimezone(timezone) if now.tzinfo else now.replace(tzinfo=timezone)
            )
            midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            step = timedelta(minutes=15)
            boundaries = [(midnight + step * i, midnight + step * (i + 1)) for i in range(96)]
            weights, reason = provider_weights(
                boundaries,
                periods,
                solar_start=midnight + timedelta(hours=float(t_start)),
                solar_end=midnight + timedelta(hours=float(t_end)),
            )
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None
        if weights is None:
            _LOGGER.debug("Curtailment model: provider solar curve not used (%s)", reason)
            return None
        total = sum(weights)
        if total <= 0.0:
            return None
        cumulative = [0.0]
        for weight in weights:
            cumulative.append(cumulative[-1] + weight / total)

        def fraction(hour: float) -> float:
            position = max(0.0, min(96.0, float(hour) * 4.0))
            index = min(95, int(position))
            return min(
                1.0,
                cumulative[index]
                + (cumulative[index + 1] - cumulative[index]) * (position - index),
            )

        return fraction

    def _curtailment_export_settings(self) -> tuple[str, float]:
        """Return the selector mode and deliberate-export limit.

        The configuration migration is intentionally outside this module.  The
        runtime accepts the likely new attribute names and falls back to the old
        ``predischarge_max_export_power_w`` value, so old entries keep their
        exact meaning during a rolling upgrade.
        """
        controller = self._controller
        mode = None
        for name in (
            "predischarge_export_mode",
            "smart_predischarge_export_mode",
            "curtailment_export_mode",
        ):
            value = getattr(controller, name, None)
            if value is not None:
                mode = value
                break

        limit = None
        for name in (
            "predischarge_export_limit_w",
            "predischarge_custom_export_power_w",
            "predischarge_max_export_power_w",
        ):
            value = getattr(controller, name, None)
            if value is not None:
                limit = value
                break
        try:
            limit_w = max(0.0, float(limit or 0.0))
        except (TypeError, ValueError):
            limit_w = 0.0

        normalized = normalize_export_mode(mode, limit_w)
        if normalized != EXPORT_MODE_CUSTOM:
            limit_w = 0.0
        return normalized, limit_w

    @staticmethod
    def _mapping_value(mapping: object, key: PriceSlot, fallback: float) -> float:
        """Read a finite non-negative value from a slot mapping."""
        if not hasattr(mapping, "get"):
            return max(0.0, fallback)
        try:
            value = float(mapping.get(key, fallback) or 0.0)
        except (TypeError, ValueError):
            return max(0.0, fallback)
        return value if math.isfinite(value) else max(0.0, fallback)

    def _curtailment_actual_solar_mapping(self, plan: CurtailmentPlan) -> object | None:
        """Return optional per-slot measured solar energy supplied by telemetry.

        The normal controller publishes a daily accumulator, while tests and
        future telemetry providers may expose per-slot values.  Only the latter
        can safely identify how much of each protected interval actually arrived;
        absent such data the forecast remains the conservative source of truth.
        """
        for owner in (self._controller, plan):
            for name in (
                "_curtailment_actual_solar_by_slot",
                "curtailment_actual_solar_by_slot",
                "actual_solar_by_slot",
            ):
                mapping = getattr(owner, name, None)
                if hasattr(mapping, "get"):
                    return mapping
        return None

    def _curtailment_daily_solar_ratio(
        self, plan: CurtailmentPlan, now: datetime
    ) -> float | None:
        """Estimate actual-versus-expected PV performance from today's accumulator.

        The accumulator is a daily total, so comparing it with the full-day
        forecast would make the reserve jump at sunrise.  Compare it with the
        forecast fraction that should have arrived by ``now`` instead.  Keep a
        small warm-up threshold to avoid making a decision from the first few
        watts of the day; until then the forecast remains the safe fallback.
        """
        if getattr(plan, "solar_forecast_is_remaining", False):
            # A daily production accumulator cannot be compared with a scalar
            # that represents only the post-evaluation forecast horizon.
            return None

        controller = self._controller
        actual_date = getattr(controller, "_daily_solar_energy_date", None)
        if actual_date is not None and actual_date != now.date():
            return None
        try:
            actual_kwh = float(getattr(controller, "_daily_solar_energy_kwh", 0.0) or 0.0)
            forecast_kwh = float(getattr(plan, "solar_forecast_kwh", 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        if (
            not math.isfinite(actual_kwh)
            or not math.isfinite(forecast_kwh)
            or forecast_kwh <= 1e-6
        ):
            return None

        tracker = getattr(controller, "_consumption_tracker", None)
        try:
            t_start = getattr(controller, "_solar_t_start", None)
            if t_start is None:
                t_start = tracker.calculate_sunrise()
            if t_start is None:
                return None
            t_end = tracker.estimate_t_end()
            if t_end <= t_start:
                return None
            now_hour = now.hour + now.minute / 60.0 + now.second / 3600.0
            expected_fraction = float(
                tracker.get_solar_fraction_done(now_hour, t_start, t_end)
            )
        except (AttributeError, TypeError, ValueError):
            return None
        if not math.isfinite(expected_fraction):
            return None
        expected_fraction = max(0.0, min(1.0, expected_fraction))
        expected_to_now = forecast_kwh * expected_fraction
        if expected_to_now < max(0.1, forecast_kwh * 0.05):
            return None
        return max(0.0, min(2.0, actual_kwh / expected_to_now))

    def _update_curtailment_opportunistic_diagnostics(
        self,
        plan: CurtailmentPlan,
        snapshots: list[BatterySnapshot],
        now: datetime,
    ) -> tuple[float, float]:
        """Refresh solar reserve and usable opportunistic space from live SOC.

        This is deliberately recalculated every control cycle.  If measured
        per-slot solar is lower than forecast, the reserve shrinks and more
        import charging is admitted; if it is higher, the reserve grows and the
        charge target is reduced or stopped.  A missing measurement never shrinks
        the forecast reserve.
        """
        room = self._plan_room()
        risk_slots = [
            slot
            for slot in (room.risk if room is not None else getattr(plan, "risk_slots", []))
            if slot.end > now
        ]
        if room is not None and risk_slots:
            # Only the next risk day, as the plan's cap: tomorrow's risk gets
            # tomorrow's room, it must not stop today's negative-price charge.
            day = min(slot.start for slot in risk_slots).date()
            risk_slots = [slot for slot in risk_slots if slot.start.date() == day]
        # With the plan deciding, its own per-slot reserve (the cap's measure,
        # no solar margin, no measured scaling: the plan re-plans on those).
        forecast_reserves = (
            room.reserve if room is not None else getattr(plan, "solar_reserve_by_slot", {}) or {}
        )
        forecast_solar = getattr(plan, "solar_forecast_by_slot", {}) or {}
        forecast_consumption = getattr(plan, "consumption_forecast_by_slot", {}) or {}
        actual_mapping = None if room is not None else self._curtailment_actual_solar_mapping(plan)
        actual_total_ratio: float | None = None
        if (
            room is None
            and actual_mapping is None
            and risk_slots
            and not getattr(plan, "solar_forecast_is_remaining", False)
        ):
            for name in (
                "_curtailment_actual_solar_kwh",
                "curtailment_actual_solar_kwh",
            ):
                raw_actual = getattr(self._controller, name, None)
                try:
                    actual_total = float(raw_actual)
                    forecast_total = float(getattr(plan, "solar_forecast_kwh", 0.0) or 0.0)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(actual_total) and math.isfinite(forecast_total) and forecast_total > 1e-6:
                    actual_total_ratio = max(0.0, min(2.0, actual_total / forecast_total))
                    break
            if actual_total_ratio is None:
                actual_total_ratio = self._curtailment_daily_solar_ratio(plan, now)

        reserve = 0.0
        measured_underproduction = False
        measured_overproduction = False
        legacy_reserve_per_slot = 0.0
        if risk_slots and not forecast_reserves:
            legacy_reserve_per_slot = max(
                0.0,
                float(getattr(plan, "required_headroom_kwh", 0.0) or 0.0),
            ) / len(risk_slots)
        for slot in risk_slots:
            fallback_reserve = self._mapping_value(
                forecast_reserves,
                slot,
                legacy_reserve_per_slot,
            )
            forecast_value = self._mapping_value(forecast_solar, slot, 0.0)
            consumption = self._mapping_value(forecast_consumption, slot, 0.0)
            if actual_mapping is None or not hasattr(actual_mapping, "get"):
                if actual_total_ratio is not None:
                    reserve += fallback_reserve * actual_total_ratio
                    measured_underproduction |= actual_total_ratio < 1.0 - 1e-6
                    measured_overproduction |= actual_total_ratio > 1.0 + 1e-6
                else:
                    reserve += fallback_reserve
                continue

            actual_value = self._mapping_value(actual_mapping, slot, forecast_value)
            forecast_surplus = max(0.0, forecast_value - consumption)
            actual_surplus = max(0.0, actual_value - consumption)
            if actual_surplus + 1e-6 < forecast_surplus:
                measured_underproduction = True
            elif actual_surplus > forecast_surplus + 1e-6:
                measured_overproduction = True
            if forecast_surplus <= 1e-6:
                reserve += fallback_reserve
            else:
                # Preserve the planner's charge-power cap by scaling the
                # already-capped forecast reserve by the observed surplus ratio.
                reserve += fallback_reserve * actual_surplus / forecast_surplus

        if risk_slots and room is None:
            reserve += max(0.0, float(getattr(plan, "headroom_margin_kwh", 0.0) or 0.0))
        elif not risk_slots:
            reserve = 0.0

        current_headroom = sum(
            max(
                0.0,
                (snapshot.max_soc_pct - snapshot.soc_pct)
                / 100.0
                * snapshot.capacity_kwh,
            )
            for snapshot in snapshots
            if snapshot.eligible
        )
        space = calculate_opportunistic_space_kwh(current_headroom, reserve)
        plan.current_headroom_kwh = current_headroom
        plan.solar_reserve_remaining_kwh = reserve
        plan.opportunistic_space_kwh = space

        if not risk_slots:
            reason = "no_solar_risk_reserve"
        elif measured_overproduction:
            reason = "solar_overproduction_reduced_space"
        elif space <= 1e-6:
            reason = "solar_reserve_protected"
        elif measured_underproduction:
            reason = "solar_underproduction_released_space"
        else:
            reason = "solar_reserve_space_available"
        plan.opportunistic_charge_reason = reason

        # This is a diagnostic ceiling, not a replacement for the controller's
        # per-battery charge limits.  The actual power path clamps again.
        max_charge_power = max(
            0.0, float(getattr(self._controller, "max_charge_capacity", 0.0) or 0.0)
        )
        remaining_hours = sum(
            max(0.0, (slot.end - max(now, slot.start)).total_seconds() / 3600.0)
            for slot in risk_slots
        )
        plan.opportunistic_charge_limit_w = (
            min(max_charge_power, space / remaining_hours * 1000.0)
            if remaining_hours > 1e-6
            else 0.0
        )
        controller = self._controller
        controller._curtailment_solar_reserve_remaining_kwh = reserve
        controller._curtailment_opportunistic_space_kwh = space
        controller._curtailment_opportunistic_charge_reason = reason
        controller._curtailment_opportunistic_target_soc = None
        controller._curtailment_opportunistic_charge_limit_w = (
            plan.opportunistic_charge_limit_w
        )
        return reserve, space

    def _maybe_rebuild_curtailment_plan(
        self,
        plan: CurtailmentPlan,
        snapshots: list[BatterySnapshot],
        now: datetime,
    ) -> bool:
        """Rebuild a stale pre-discharge plan after a material SOC change.

        The daily dynamic-pricing evaluation is made before the battery has
        necessarily completed its morning charge.  Without this refresh, a plan
        that was valid at midnight can have no future discharge slot left when
        the battery fills later in the day; pressing the re-evaluation button
        then appears to "fix" it.  Keep the refresh local and synchronous so it
        can run from the existing control-cycle blocker refresh.
        """
        controller = self._controller
        if not self._smart_predischarge_enabled() or plan.status == "fail_safe":
            return False

        future_risk_slots = [
            slot for slot in getattr(plan, "risk_slots", []) if slot.end > now
        ]
        if not future_risk_slots:
            return False

        # Once the first risk window has started, pre-discharge cannot create
        # useful headroom for it anymore.  Live reserve accounting continues to
        # be updated by the normal runtime path.
        if now >= min(slot.start for slot in future_risk_slots):
            return False

        current_headroom = sum(
            max(
                0.0,
                (snapshot.max_soc_pct - snapshot.soc_pct)
                / 100.0
                * snapshot.capacity_kwh,
            )
            for snapshot in snapshots
            if snapshot.eligible
        )
        planned_headroom = getattr(
            controller, "_curtailment_last_planned_headroom_kwh", None
        )
        if planned_headroom is None:
            controller._curtailment_last_planned_headroom_kwh = current_headroom
            return False

        selected_future_slot = any(
            slot.end > now for slot in getattr(plan, "selected_discharge_slots", [])
        )
        required = max(
            0.0,
            float(
                getattr(plan, "solar_reserve_remaining_kwh", None)
                or getattr(plan, "required_headroom_kwh", 0.0)
                or 0.0
            ),
        )
        headroom_changed = (
            abs(current_headroom - float(planned_headroom))
            >= CURTAILMENT_AUTO_REPLAN_HEADROOM_DELTA_KWH
        )
        missing_future_slot = (
            current_headroom + 1e-6 < required and not selected_future_slot
        )
        if not headroom_changed and not missing_future_slot:
            return False

        last_replan = getattr(
            controller, "_curtailment_last_auto_replan", None
        )
        if last_replan is not None:
            try:
                if (now - last_replan).total_seconds() < CURTAILMENT_AUTO_REPLAN_COOLDOWN_S:
                    return False
            except (TypeError, ValueError):
                pass

        slots = self.get_future_price_slots()
        if not slots:
            return False
        schedule = getattr(controller, "_dynamic_pricing_schedule", None)
        reserved_slots = list(getattr(schedule, "selected_slots", []) or [])
        _LOGGER.info(
            "Smart pre-discharge: rebuilding stale plan (headroom %.2f -> %.2f kWh)",
            float(planned_headroom),
            current_headroom,
        )
        self._build_curtailment_plan(slots, reserved_slots, now=now)
        controller._curtailment_last_auto_replan = now
        return True

    def _curtailment_export_slots(self, slots: list[PriceSlot]) -> list[PriceSlot]:
        """Return the curve solar power is exported at over ``slots``.

        Curtailment risk is about what exported solar earns, which differs from
        the import price when a separate export curve (or the Zonneplan sun
        bonus) is configured. Empty keeps the import price.
        """
        if not self._has_export_curve() or not slots:
            return []
        return self.get_future_export_price_slots(
            horizon_end=max(slot.end for slot in slots)
        )

    def solar_off_windows(self) -> tuple[tuple[float, float], ...]:
        """Priced hours from now on when the inverter switches itself off (D#719).

        (start, end) timestamps of the slots Smart Pre-Discharge's own rule puts
        at or below the negative feed-in threshold; empty with the switch off.
        Every solar read asks, so the answer is kept for the minute.
        """
        controller = self._controller
        if not (
            getattr(controller, "solar_off_negative_price_enabled", False)
            and getattr(controller, "predictive_charging_enabled", False)
            and getattr(controller, "predictive_charging_mode", None)
            == PREDICTIVE_MODE_DYNAMIC_PRICING
        ):
            return ()
        now = self._now()
        threshold = float(getattr(controller, "negative_injection_threshold", 0.0) or 0.0)
        key = (now.replace(second=0, microsecond=0), threshold)
        cached = getattr(self, "_solar_off_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        slots = self.price_slots_between(now, now + timedelta(days=2))
        export_slots = self._curtailment_export_slots(slots)
        timezone = solar_forecast_local_timezone(self._hass, controller, now)
        windows: list[tuple[float, float]] = []
        for slot in slots:
            if _export_price(slot, export_slots) > threshold:
                continue
            start, end = (
                (at if at.tzinfo else at.replace(tzinfo=timezone)).timestamp()
                for at in (slot.start, slot.end)
            )
            if windows and windows[-1][1] == start:
                start = windows.pop()[0]
            windows.append((start, end))
        self._solar_off_cache = (key, tuple(windows))
        return self._solar_off_cache[1]

    def _build_curtailment_plan(
        self,
        slots: list[PriceSlot],
        reserved_slots: list[PriceSlot] | None = None,
        *,
        now: datetime | None = None,
    ) -> CurtailmentPlan:
        """Calculate and publish a new non-persistent smart plan."""
        evaluated_at = now or self._now()
        if not self._smart_predischarge_enabled():
            plan = CurtailmentPlan(
                status="disabled", reason="feature_disabled", evaluation_time=evaluated_at
            )
            self._controller._curtailment_plan = plan
            # Small pricing-engine test doubles and legacy startup paths may not
            # expose the full controller blocker API.  Runtime cleanup is owned
            # by the real controller's refresh/update paths.
            if (
                hasattr(self._controller, "remove_setpoint_override")
                and hasattr(self._controller, "coordinators")
            ):
                self.clear_curtailment_runtime("disabled", preserve_plan=True)
            return plan

        daily_slots = self._curtailment_plan_slots(slots, evaluated_at)
        forecast, solar_model, daily_consumption = self._curtailment_forecast_model(evaluated_at)
        is_remaining = getattr(self._controller, "solar_forecast_source", None) == "remaining"
        if forecast is None or solar_model is None or daily_consumption is None:
            plan = CurtailmentPlan(
                status="fail_safe",
                reason="missing_forecast_or_solar_model",
                evaluation_time=evaluated_at,
            )
            self._controller._curtailment_plan = plan
            self.clear_curtailment_runtime(plan.reason, preserve_plan=True)
            self._set_curtailment_runtime("fail_safe", plan.reason)
            return plan

        reserved = list(reserved_slots or [])
        reserved.extend(self._curtailment_operation_blocked_slots(daily_slots))
        export_mode, export_limit_w = self._curtailment_export_settings()
        # The house load follows the learned profile the planner uses; without
        # a projection the planner keeps its flat share of the daily average.
        projection = (
            self.energy_projection(evaluated_at, max(slot.end for slot in daily_slots))
            if daily_slots
            else None
        )
        consumption_by_slot = (
            {
                slot: energy_over(
                    projection.boundaries,
                    projection.consumption_kwh,
                    slot.start,
                    slot.end,
                )
                for slot in daily_slots
            }
            if projection is not None
            else None
        )
        try:
            plan = plan_curtailment(
                daily_slots,
                forecast,
                daily_consumption,
                self._curtailment_battery_snapshots(),
                negative_injection_threshold=float(
                    getattr(self._controller, "negative_injection_threshold", 0.0)
                ),
                predischarge_reserve_soc=float(
                    getattr(self._controller, "predischarge_reserve_soc", 0.0)
                ),
                headroom_margin_pct=float(
                    getattr(
                        self._controller,
                        "_solar_headroom_margin_pct",
                        getattr(self._controller, "_predictive_safety_margin_pct", 0.0),
                    )
                    or 0.0
                ),
                # The configured power: room kept for the sun errs on the
                # large side, and a learned night power need not hold at noon.
                charge_power_w=self._configured_charge_capacity(),
                max_export_power_w=export_limit_w,
                export_mode=export_mode,
                solar_fraction_fn=solar_model,
                solar_forecast_is_remaining=is_remaining,
                consumption_forecast_is_remaining=is_remaining,
                consumption_by_slot=consumption_by_slot,
                reserved_slots=reserved,
                export_slots=self._curtailment_export_slots(daily_slots),
                now=evaluated_at,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Smart pre-discharge planner failed; using fail-safe: %s", err)
            plan = CurtailmentPlan(
                status="fail_safe",
                reason="planner_error",
                evaluation_time=evaluated_at,
            )
            self._controller._curtailment_plan = plan
            self.clear_curtailment_runtime(plan.reason, preserve_plan=True)
            self._set_curtailment_runtime("fail_safe", plan.reason)
            return plan
        self._controller._curtailment_plan = plan
        self._controller._curtailment_last_evaluation = evaluated_at
        snapshots = self._curtailment_battery_snapshots()
        self._update_curtailment_opportunistic_diagnostics(
            plan,
            snapshots,
            evaluated_at,
        )
        self._controller._curtailment_last_planned_headroom_kwh = (
            plan.current_headroom_kwh
        )
        self._set_curtailment_runtime(plan.status, plan.reason)
        return plan

    def _set_curtailment_runtime(
        self, status: str, reason: str, active_export_target_w: float | None = None
    ) -> None:
        """Publish runtime state and log only transitions."""
        controller = self._controller
        target = 0.0 if active_export_target_w is None else float(active_export_target_w)
        old = (
            getattr(controller, "_curtailment_runtime_status", "disabled"),
            getattr(controller, "_curtailment_runtime_reason", "disabled"),
            round(getattr(controller, "_curtailment_active_export_target_w", 0.0), 1),
        )
        controller._curtailment_runtime_status = status
        controller._curtailment_runtime_reason = reason
        controller._curtailment_active_export_target_w = target
        new = (status, reason, round(target, 1))
        if old != new:
            _LOGGER.info(
                "Smart pre-discharge: %s (%s)%s",
                status,
                reason,
                f", export target={target:.0f}W" if status == "predischarging" else "",
            )

    def clear_curtailment_runtime(self, reason: str = "cleanup", *, preserve_plan: bool = False) -> None:
        """Remove every smart override/block and optionally keep diagnostics."""
        controller = self._controller
        controller.remove_setpoint_override("curtailment_predischarge")
        controller.remove_setpoint_override("curtailment_negative_window")
        controller.remove_discharge_block("curtailment_negative_window")
        self._room_charge_block(False)
        for coordinator in controller.coordinators:
            controller.remove_discharge_block("curtailment_negative_window", coordinator=coordinator)
            controller.remove_discharge_block("curtailment_floor", coordinator=coordinator)
        controller._curtailment_active = False
        controller._curtailment_active_export_target_w = 0.0
        preserved = getattr(controller, "_curtailment_plan", None) if preserve_plan else None
        controller._curtailment_solar_reserve_remaining_kwh = max(
            0.0,
            float(
                getattr(preserved, "solar_reserve_remaining_kwh", 0.0) or 0.0
            ),
        ) if preserved is not None else 0.0
        controller._curtailment_opportunistic_space_kwh = max(
            0.0,
            float(getattr(preserved, "opportunistic_space_kwh", 0.0) or 0.0),
        ) if preserved is not None else 0.0
        controller._curtailment_opportunistic_charge_limit_w = max(
            0.0,
            float(getattr(preserved, "opportunistic_charge_limit_w", 0.0) or 0.0),
        ) if preserved is not None else 0.0
        controller._curtailment_opportunistic_charge_reason = (
            getattr(preserved, "opportunistic_charge_reason", reason)
            if preserved is not None
            else reason
        )
        controller._curtailment_opportunistic_target_soc = None
        controller._curtailment_opportunity_limited = False
        if not preserve_plan:
            controller._curtailment_plan = CurtailmentPlan(
                status="disabled", reason=reason, evaluation_time=self._now()
            )
            controller._curtailment_last_planned_headroom_kwh = None
            controller._curtailment_last_auto_replan = None
        self._set_curtailment_runtime("disabled" if not preserve_plan else getattr(
            getattr(controller, "_curtailment_plan", None), "status", "disabled"
        ), reason)

    def _current_curtailment_risk_slot(self, plan: CurtailmentPlan, now: datetime) -> PriceSlot | None:
        return next((slot for slot in plan.risk_slots if slot.start <= now < slot.end), None)

    def _current_predischarge_slot(self, plan: CurtailmentPlan, now: datetime):
        return next((slot for slot in plan.selected_discharge_slots if slot.start <= now < slot.end), None)

    def refresh_curtailment_runtime(self) -> None:
        """Apply or clear the live action, with fail-safe cleanup on errors."""
        self._room_hold = False
        try:
            self._refresh_curtailment_runtime()
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Smart pre-discharge runtime failed; cleaning up: %s", err)
            try:
                self.clear_curtailment_runtime("runtime_error", preserve_plan=True)
            except Exception as cleanup_err:  # noqa: BLE001
                _LOGGER.error("Smart pre-discharge cleanup also failed: %s", cleanup_err)
            try:
                self._set_curtailment_runtime("fail_safe", "runtime_error")
            except Exception:  # noqa: BLE001
                # Do not let diagnostics compromise the PD loop's safety path.
                pass
        # A plan order holding the battery at its level keeps it from charging
        # this cycle only; every other path drops it (set or dropped once a
        # cycle, so the blocker's start time stays).
        self._room_charge_block(self._room_hold)

    def _room_charge_block(self, hold: bool) -> None:
        controller = self._controller
        if hold:
            controller.set_charge_block("curtailment_room", "plan_room_level")
        elif hasattr(controller, "remove_charge_block"):
            controller.remove_charge_block("curtailment_room")

    def _refresh_curtailment_runtime(self) -> None:
        """Apply or clear the live block/override for the current slot."""
        if not self._smart_predischarge_enabled():
            self.clear_curtailment_runtime("feature_disabled")
            return
        room = self._plan_room()
        plan = getattr(self._controller, "_curtailment_plan", None)
        # The module's own plan stops only its own decisions: with the
        # optimizer deciding (``room``) an order for tomorrow's risk must run
        # even when today's module plan has none.
        if room is None and plan is None:
            self.clear_curtailment_runtime("no_plan", preserve_plan=True)
            self._set_curtailment_runtime("fail_safe", "no_plan")
            return
        if room is None and plan.status == "fail_safe":
            self.clear_curtailment_runtime(plan.reason, preserve_plan=True)
            self._set_curtailment_runtime("fail_safe", plan.reason)
            return
        meter_state = self._hass.states.get(getattr(self._controller, "consumption_sensor", None))
        if self._controller._apply_meter_transform(meter_state) is None:
            self.clear_curtailment_runtime("invalid_grid_meter", preserve_plan=True)
            self._set_curtailment_runtime("fail_safe", "invalid_grid_meter")
            return
        reported_at = getattr(meter_state, "last_reported", None)
        if reported_at is not None and hasattr(self._controller, "_sensor_is_within_stale_tolerance"):
            try:
                if not self._controller._sensor_is_within_stale_tolerance(reported_at):
                    self.clear_curtailment_runtime("stale_grid_meter", preserve_plan=True)
                    self._set_curtailment_runtime("fail_safe", "stale_grid_meter")
                    return
            except (TypeError, ValueError):
                self.clear_curtailment_runtime("invalid_grid_meter_timestamp", preserve_plan=True)
                self._set_curtailment_runtime("fail_safe", "invalid_grid_meter_timestamp")
                return
        current_price = self._get_current_price()
        if current_price is None or not math.isfinite(float(current_price)):
            self.clear_curtailment_runtime("invalid_price", preserve_plan=True)
            self._set_curtailment_runtime("fail_safe", "invalid_price")
            return
        if room is not None:
            self._refresh_plan_room(room, plan)
            return
        if plan.status == "no_risk":
            self.clear_curtailment_runtime(plan.reason, preserve_plan=True)
            self._set_curtailment_runtime("no_risk", plan.reason)
            return

        now = self._now()
        snapshots = self._curtailment_battery_snapshots()
        if self._maybe_rebuild_curtailment_plan(plan, snapshots, now):
            plan = getattr(self._controller, "_curtailment_plan", plan)
        risk_slot = self._current_curtailment_risk_slot(plan, now)
        # Keep the old per-battery blocker cleanup for plans created by older
        # versions, then replace it during the active risk window with a net-zero
        # grid target.  A blanket discharge block makes the house import from
        # the grid even when the battery could safely cover domestic load.
        for coordinator in self._controller.coordinators:
            self._controller.remove_discharge_block(
                "curtailment_negative_window", coordinator=coordinator
            )
            self._controller.remove_discharge_block(
                "curtailment_floor", coordinator=coordinator
            )
        self._controller.remove_setpoint_override("curtailment_predischarge")
        self._controller._curtailment_active = False

        self._update_curtailment_opportunistic_diagnostics(plan, snapshots, now)

        if risk_slot is not None:
            self._refresh_curtailment_floor_blocks(snapshots)
            overrides = getattr(self._controller, "_setpoint_overrides", {}) or {}
            if overrides.get("curtailment_negative_window") != (6, 0.0):
                self._controller.set_setpoint_override(
                    "curtailment_negative_window", 0.0, priority=6
                )
            self._set_curtailment_runtime("protected_window", "negative_injection_window")
            return

        self._controller.remove_setpoint_override("curtailment_negative_window")
        current_headroom = plan.current_headroom_kwh
        required = max(
            0.0,
            float(
                getattr(plan, "solar_reserve_remaining_kwh", None)
                or getattr(plan, "required_headroom_kwh", 0.0)
                or 0.0
            ),
        )
        if current_headroom + 1e-6 >= required:
            self._set_curtailment_runtime("target_reached", "headroom_sufficient")
            return

        active_slot = self._current_predischarge_slot(plan, now)
        if active_slot is None:
            self._set_curtailment_runtime("planned", plan.reason)
            return

        self._refresh_curtailment_floor_blocks(snapshots)
        remaining_kwh = max(0.0, required - current_headroom)
        hours_left = max(0.0, (active_slot.end - now).total_seconds() / 3600.0)
        max_power = sum(
            snapshot.max_discharge_power_w
            for snapshot in snapshots
            if snapshot.eligible and snapshot.can_discharge
        )
        export_mode, export_limit = self._curtailment_export_settings()
        if hours_left <= 0 or max_power <= 0 or remaining_kwh <= 1e-6:
            self._set_curtailment_runtime("shortfall", "no_live_discharge_capacity")
            return
        needed_export_w = min(max_power, remaining_kwh / hours_left * 1000.0)
        if export_mode == EXPORT_MODE_SELF_CONSUMPTION or not active_slot.export_allowed:
            # Zero means domestic self-consumption only.  A target of 0 W lets
            # normal PD cover household load but never deliberately export.
            target_export = 0.0
        elif export_mode == EXPORT_MODE_CUSTOM:
            target_export = -min(export_limit, needed_export_w)
        else:
            # Automatic mode deliberately exports only the power required to
            # create the missing headroom, never the battery's full capability.
            target_export = -needed_export_w
        self._controller.set_setpoint_override(
            "curtailment_predischarge", target_export, priority=5
        )
        self._controller._curtailment_active = True
        self._set_curtailment_runtime("predischarging", "selected_discharge_slot", target_export)

    def _plan_room(self) -> PlanRoom | None:
        """The optimizer's Smart Pre-Discharge, while predictive charging still
        runs in Dynamic Pricing (after a mode switch the module decides)."""
        controller = self._controller
        room = getattr(controller, "_dp_plan_room", None)
        if (
            room is None
            or not getattr(controller, "predictive_charging_enabled", False)
            or getattr(controller, "predictive_charging_mode", None) != PREDICTIVE_MODE_DYNAMIC_PRICING
        ):
            return None
        return room

    def _refresh_plan_room(self, room: PlanRoom, plan: CurtailmentPlan | None) -> None:
        """Execute the plan's risk and room orders with the module's guards.

        In a risk slot the grid is held at 0 W (as the module does). In a room
        slot, three bands of the fleet's reading against the whole percent of
        the order's level: at or above it the grid goes to -kW (the sale's
        rule: the reading truncates, so at most one step past the level), with
        the reserve's floor blocks; one point under it the battery holds (a
        charge block: the sun surplus goes out, the battery still covers the
        house), as the plan's model does at its level, so a sunny slot does not
        switch on and off; lower, normal. A battery that may not discharge,
        capacity protection and the global manual mode release the order.
        """
        controller = self._controller
        now = self._now()
        snapshots = self._curtailment_battery_snapshots()
        for coordinator in controller.coordinators:
            controller.remove_discharge_block("curtailment_negative_window", coordinator=coordinator)
            controller.remove_discharge_block("curtailment_floor", coordinator=coordinator)
        controller.remove_setpoint_override("curtailment_predischarge")
        controller._curtailment_active = False
        self._update_curtailment_opportunistic_diagnostics(
            plan or CurtailmentPlan(status="planned", reason="plan"), snapshots, now
        )
        if any(slot.start <= now < slot.end for slot in room.risk):
            self._refresh_curtailment_floor_blocks(snapshots)
            overrides = getattr(controller, "_setpoint_overrides", {}) or {}
            if overrides.get("curtailment_negative_window") != (6, 0.0):
                controller.set_setpoint_override("curtailment_negative_window", 0.0, priority=6)
            self._set_curtailment_runtime("protected_window", "negative_injection_window")
            return
        controller.remove_setpoint_override("curtailment_negative_window")
        slot = next((s for s in room.orders if s.start <= now < s.end), None)
        if slot is None:
            self._set_curtailment_runtime("planned", "plan")
            return
        power_kw, level = room.orders[slot]
        ref = getattr(controller, "_dp_last_eval_soc", None)
        capacity = getattr(controller, "_dp_eval_projection_capacity_kwh", 0.0) or 0.0
        coords = [
            c for c in controller.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and _counts_towards_fleet_energy(controller, c)
        ]
        if ref is None or capacity <= 0 or not coords:
            self._set_curtailment_runtime("planned", "no_projection")
            return
        # ponytail: plain mean SOC, like the sale and the SOC-drop trigger
        # (unequal fleets drift; the energy-weighted reading is the upgrade).
        current = sum(float(c.data.get("battery_soc", 0) or 0) for c in coords) / len(coords)
        stop = math.floor(ref + level / capacity * 100.0 + 1e-6)
        if current < stop - 1:
            self._set_curtailment_runtime("target_reached", "plan_level")
            return
        max_power = sum(
            snapshot.max_discharge_power_w
            for snapshot in snapshots
            if snapshot.eligible and snapshot.can_discharge
        )
        if (
            max_power <= 0
            or getattr(controller, "_capacity_protection_active", False)
            or getattr(controller, "manual_mode_enabled", False)
        ):
            self._set_curtailment_runtime("shortfall", "no_live_discharge_capacity")
            return
        if current < stop:
            self._room_hold = True
            self._set_curtailment_runtime("predischarging", "plan_room_level")
            return
        self._refresh_curtailment_floor_blocks(snapshots)
        target = -min(power_kw * 1000.0, max_power)
        controller.set_setpoint_override("curtailment_predischarge", target, priority=5)
        controller._curtailment_active = True
        self._set_curtailment_runtime("predischarging", "plan_room", target)

    # =========================================================================
    # DYNAMIC PRICING: Evaluation and notification methods
    # =========================================================================

    def _solar_timeline_window(
        self,
        now: datetime,
        tracker: Any,
    ) -> tuple[datetime | None, datetime | None]:
        """Resolve today's direct/astronomical solar window for pure mapping."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        profile = getattr(tracker, "solar_profile", None) if tracker is not None else None
        day = None
        if profile is not None:
            day = getattr(profile, "_days", {}).get(now.date())
        observed_start = getattr(day, "solar_start", None) if day is not None else None
        observed_end = getattr(day, "solar_end", None) if day is not None else None
        if observed_start is not None and observed_start.tzinfo is None:
            observed_start = observed_start.replace(tzinfo=now.tzinfo)
        if observed_end is not None and observed_end.tzinfo is None:
            observed_end = observed_end.replace(tzinfo=now.tzinfo)
        if now.tzinfo is None:
            if observed_start is not None and observed_start.tzinfo is not None:
                observed_start = observed_start.replace(tzinfo=None)
            if observed_end is not None and observed_end.tzinfo is not None:
                observed_end = observed_end.replace(tzinfo=None)
        if observed_start is not None and observed_start <= now:
            start = observed_start
        else:
            # Charge Delay owns its persisted start marker. Once disabled it
            # may legitimately remain in runtime state across midnight, but it
            # must no longer define the read-only dashboard forecast window.
            start_hour = (
                getattr(self._controller, "_solar_t_start", None)
                if bool(getattr(self._controller, "charge_delay_enabled", False))
                else None
            )
            if start_hour is None and tracker is not None:
                try:
                    start_hour = tracker.calculate_sunrise()
                except (AttributeError, TypeError, ValueError):
                    start_hour = None
            if start_hour is None:
                return None, None
            start = midnight + timedelta(hours=float(start_hour))

        end: datetime | None = None
        # An observed end is safe only after it is in the past; while the
        # window is live it is merely the last positive sample, not a future
        # sunset prediction.
        if observed_end is not None and getattr(day, "complete", False):
            end = observed_end
        if end is None and tracker is not None:
            try:
                # Keep both ends of the dashboard window on the same temporal
                # basis. ``estimate_t_end()`` uses Charge Delay's persisted
                # ``_solar_t_start`` and may extend a past estimate to
                # ``now + 1 hour`` while a battery is charging. Reusing it here
                # could compress the entire remaining solar budget into that
                # moving hour even after Charge Delay was disabled.
                end_hour = 2 * tracker.calculate_solar_noon() - (
                    start - midnight
                ).total_seconds() / 3600.0
            except (AttributeError, TypeError, ValueError):
                end_hour = None
            if end_hour is not None:
                end = midnight + timedelta(hours=float(end_hour))
        if end is None or end <= start:
            return None, None
        return start, end

    def _learned_solar_periods(
        self, now: datetime, solar_input: SolarForecastInput | None
    ) -> tuple[SolarForecastPeriod, ...] | None:
        """Today's remaining sun plus tomorrow's learned sun as dated periods.

        Today must be included: the extended timeline maps every boundary from
        the periods, so omitting it would smear today's scalar onto tomorrow.
        """
        controller = self._controller
        mode = normalize_solar_profile_mode(getattr(controller, "solar_profile_mode", None))
        tracker = getattr(controller, "_consumption_tracker", None)
        profile = getattr(tracker, "solar_profile", None)
        if mode == "off" or tracker is None or profile is None:
            return None
        tz = solar_forecast_local_timezone(self._hass, controller, now)
        local_now = now.replace(tzinfo=tz) if now.tzinfo is None else now.astimezone(tz)
        today = local_now.date()
        tomorrow = today + timedelta(days=1)
        today_midnight = datetime.combine(today, dt_time.min, tzinfo=tz)
        tomorrow_midnight = today_midnight + timedelta(days=1)
        try:
            snapshot = profile.get_snapshot(target_date=tomorrow)
            budget = profile.recent_daily_energy_kwh(tomorrow)
            sunrise = tracker.calculate_sunrise(tomorrow)
            noon = tracker.calculate_solar_noon(tomorrow)
            remaining = solar_input.remaining_kwh if solar_input else 0.0
            if remaining > 0 and not (solar_input and solar_input.periods):
                today_snapshot = profile.get_snapshot(target_date=today)
                solar_start, solar_end = self._solar_timeline_window(local_now, tracker)
        except (AttributeError, TypeError, ValueError):
            return None
        if (
            not snapshot.mature
            or budget is None
            or sunrise is None
            or noon is None
            or float(noon) <= float(sunrise)
        ):
            return None
        start = tomorrow_midnight + timedelta(hours=float(sunrise))
        end = tomorrow_midnight + timedelta(hours=2 * float(noon) - float(sunrise))
        boundaries = build_boundaries(start, end)
        weights, _reason = progress_shape_weights(boundaries, snapshot.shape, start, end)
        total = sum(weights) if weights else 0.0
        if not weights or total <= 0.0:
            return None
        # A provider's own curve for today is kept; only tomorrow is learned.
        periods: list[SolarForecastPeriod] = list(solar_input.periods or ()) if solar_input else []
        if remaining > 0 and not periods:
            today_boundaries = build_boundaries(local_now, tomorrow_midnight)
            timeline = build_solar_timeline(
                today_boundaries,
                remaining,
                safety_margin_kwh=0.0,
                temporal_shape=solar_input.temporal_shape,
                learned_shape=today_snapshot.shape,
                learned_mature=today_snapshot.mature,
                solar_start=solar_start,
                solar_end=solar_end,
                mode=mode,
            )
            if sum(timeline.intervals_kwh) < remaining - 1e-6:
                return None
            periods.extend(
                SolarForecastPeriod(b_start, b_end, kwh)
                for (b_start, b_end), kwh in zip(today_boundaries, timeline.intervals_kwh)
            )
        # ponytail: the timeline will label these periods "provider"; the
        # "learned_profile_periods" conversion tag is the only trace. The budget
        # is a plain median of recent days, not weather-aware.
        # The read already took the price-off hours out of dated periods (D#719).
        periods.extend(without_solar_off_hours(controller, tuple(
            SolarForecastPeriod(b_start, b_end, budget * weight / total)
            for (b_start, b_end), weight in zip(boundaries, weights)
        )))
        return tuple(periods)

    def _with_learned_periods(
        self, solar_input: SolarForecastInput | None, now: datetime
    ) -> SolarForecastInput | None:
        """``solar_input`` with learned periods when it has none for tomorrow."""
        tz = solar_forecast_local_timezone(self._hass, self._controller, now)
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        periods = solar_input.periods if solar_input is not None else None
        if _periods_cover(periods, tomorrow, tomorrow + timedelta(days=1), tz):
            return solar_input
        periods = self._learned_solar_periods(now, solar_input)
        if periods is None:
            return solar_input
        existing = solar_input.conversion if solar_input is not None else "none"
        # A "fallback" input is the unsafe-zero marker the decision must not keep.
        source = (
            solar_input.source
            if solar_input is not None and solar_input.source != "fallback"
            else "learned_profile"
        )
        return SolarForecastInput(
            remaining_kwh=solar_input.remaining_kwh if solar_input is not None else 0.0,
            source=source,
            temporal_shape=None,
            periods=periods,
            original_source=solar_input.original_source if solar_input is not None else None,
            conversion="+".join(
                part for part in (existing, "learned_profile_periods") if part != "none"
            ),
            horizon=solar_input.horizon if solar_input is not None else "remaining",
        )

    def _solar_timeline_input(
        self,
        now: datetime,
        decision_data: dict[str, Any],
        *,
        horizon_end: datetime | None = None,
    ) -> SolarForecastInput:
        """Read one normalized forecast input while preserving dated periods."""
        provided = decision_data.get("solar_forecast_input")
        if isinstance(provided, SolarForecastInput):
            solar_input = provided
        else:
            existing_conversion = str(
                decision_data.get("solar_forecast_conversion", "none") or "none"
            )
            raw = (
                None
                if "extended_dated_periods" in existing_conversion
                else decision_data.get("solar_remaining_raw_kwh")
            )
            if raw is None:
                raw = decision_data.get(
                    "remaining_solar_kwh",
                    decision_data.get("solar_forecast_kwh"),
                )
            periods = decision_data.get("solar_forecast_periods")
            temporal_shape = decision_data.get("solar_temporal_shape")
            if temporal_shape is not None:
                try:
                    temporal_shape = tuple(temporal_shape)
                except TypeError:
                    temporal_shape = None
            solar_input = (
                None
                if raw is None
                else SolarForecastInput(
                    raw,
                    decision_data.get("solar_forecast_diagnostic_source")
                    or decision_data.get("solar_forecast_source")
                    or "remaining",
                    temporal_shape=temporal_shape,
                    periods=tuple(periods) if periods else None,
                    original_source=decision_data.get(
                        "solar_forecast_original_source"
                    ),
                    conversion=decision_data.get(
                        "solar_forecast_conversion", "none"
                    ),
                )
            )

        if solar_input is None:
            try:
                solar_input = read_remaining_solar_kwh(
                    self._hass,
                    self._controller,
                    now=now,
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Solar timeline: forecast adapter failed: %s", exc)
                solar_input = SolarForecastInput(
                    0.0,
                    "fallback",
                    original_source=None,
                    conversion="unsafe_zero",
                )

        periods = solar_input.periods
        if not periods:
            return solar_input

        timezone = solar_forecast_local_timezone(
            self._hass,
            self._controller,
            now,
        )
        local_now = (
            now.replace(tzinfo=timezone)
            if now.tzinfo is None
            else now.astimezone(timezone)
        )
        day_end = local_now.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        ) + timedelta(days=1)
        local_horizon_end = day_end
        if horizon_end is not None:
            local_horizon_end = (
                horizon_end.replace(tzinfo=timezone)
                if horizon_end.tzinfo is None
                else horizon_end.astimezone(timezone)
            )

        remaining = solar_input.remaining_kwh
        conversions = []
        if solar_input.conversion and solar_input.conversion != "none":
            conversions.append(solar_input.conversion)
        current_day_periods = solar_forecast_period_energy_between(
            periods,
            local_now,
            min(day_end, local_horizon_end),
            timezone=timezone,
        )
        if remaining <= 1e-9 and current_day_periods > 1e-9:
            remaining = current_day_periods
            conversions.append("dated_periods_zero_scalar")

        if local_horizon_end > day_end:
            extension = solar_forecast_period_energy_between(
                periods,
                day_end,
                local_horizon_end,
                timezone=timezone,
            )
            if extension > 1e-9:
                remaining += extension
                conversions.append("extended_dated_periods")

        conversion = "+".join(dict.fromkeys(conversions)) or "none"
        if (
            abs(remaining - solar_input.remaining_kwh) <= 1e-9
            and conversion == solar_input.conversion
        ):
            return solar_input
        return SolarForecastInput(
            remaining,
            solar_input.source,
            temporal_shape=solar_input.temporal_shape,
            periods=periods,
            original_source=solar_input.original_source,
            conversion=conversion,
            horizon=("extended" if local_horizon_end > day_end else solar_input.horizon),
        )

    def _store_chronological_diagnostics(
        self, decision_data: dict[str, Any]
    ) -> None:
        """Retain the latest successful timeline simulation independently.

        ``_last_decision_data`` is intentionally mutable runtime state and is
        replaced by several cheaper balance checks.  Keep only the fields
        produced by the chronological planner so those checks cannot turn a
        valid forecast diagnostic into ``unknown`` in the status entity.
        """
        snapshot = {
            key: decision_data[key]
            for key in _CHRONOLOGICAL_DIAGNOSTIC_KEYS
            if key in decision_data
        }
        if "energy_deadlines" in snapshot and isinstance(
            snapshot["energy_deadlines"], list
        ):
            snapshot["energy_deadlines"] = [
                dict(item) if isinstance(item, dict) else item
                for item in snapshot["energy_deadlines"]
            ]
        if snapshot:
            self._controller._last_chronological_diagnostics = snapshot

    def _sale_enabled(self) -> bool:
        """Whether High-Price Sale's "surplus + arbitrage" trigger is on."""
        manager = getattr(self._controller, "_high_price_discharge_mgr", None)
        try:
            return bool(
                manager is not None
                and manager.feature_enabled()
                and getattr(self._controller, "high_price_discharge_enabled", False)
            )
        except Exception:  # noqa: BLE001
            return False

    def _solar_delay_planned(self) -> bool:
        """Whether Solar Charge Delay is on and not skipped (weekly full charge day)."""
        controller = self._controller
        if not getattr(controller, "charge_delay_enabled", False):
            return False
        overrides = getattr(controller, "_balance_monitor_overrides_delay", None)
        try:
            return not (callable(overrides) and overrides())
        except Exception:  # noqa: BLE001
            return False

    def _surplus_hold_enabled(self) -> bool:
        """Whether the surplus price hold may export solar for later cheap hours."""
        manager = getattr(self._controller, "_surplus_hold_mgr", None)
        try:
            return bool(manager is not None and manager.feature_enabled())
        except Exception:  # noqa: BLE001
            return False

    def _fleet_charge_power_kw(
        self,
        coordinators: Sequence[Any],
        room_kwh: Sequence[float],
        energy_kwh: float,
        *,
        learned: bool = True,
    ) -> float | None:
        """Average power at which ``coordinators`` charge ``energy_kwh``; ``None`` if unknown.

        Each battery at its configured charge power, not this cycle's limit:
        the slots are charged later, after the top-of-charge taper and the
        temperature derate of now are gone (#984: a battery tapering at
        200 W sized the whole night at 0.175 kWh an hour). A battery that
        held less over its recent grid charges is sized with that (#1021),
        unless ``learned`` is False (solar surplus).
        """
        batteries = []
        for coordinator, room in zip(coordinators, room_kwh):
            try:
                power_w = float(
                    self._planning_battery_power_w(coordinator)
                    if learned
                    else coordinator.effective_max_charge_power
                )
            except (TypeError, ValueError, AttributeError):
                return None
            batteries.append((room, max(0.0, power_w) / 1000.0))
        return calculations.fleet_charge_power_kw(batteries, energy_kwh)

    def _planning_battery_power_w(self, coordinator) -> float:
        """One battery's charge power for slots booked ahead (#1021).

        The controller's learned-or-configured power; the configured power for
        the test doubles that stand in for the controller.
        """
        return planning_power_w(
            getattr(self._controller, "_charge_power_learner", None), coordinator
        )

    def _fleet_discharge_limit_w(self, coordinators: Sequence[Any]) -> float | None:
        """Summed discharge power of ``coordinators``; ``None`` if unknown.

        Never above the optional system-wide discharge limit (#1005).
        """
        if not coordinators:
            return None
        total = 0.0
        for c in coordinators:
            try:
                total += max(0.0, float(getattr(
                    c,
                    "effective_max_discharge_power",
                    getattr(c, "max_discharge_power", None),
                )))
            except (TypeError, ValueError):
                return None
        if not math.isfinite(total):
            return None
        system_limit = getattr(self._controller, "_configured_system_limit", None)
        cap = system_limit(False) if system_limit is not None else 0
        return min(total, float(cap)) if cap > 0 else total

    def _scalar_horizon_end(
        self, decision_data: Mapping[str, Any], *, now: datetime, default: datetime
    ) -> datetime:
        """End of the horizon the scalar balance in ``decision_data`` covers."""
        end = decision_data.get("energy_horizon_end")
        if not isinstance(end, datetime):
            return default
        if end.tzinfo is None and now.tzinfo is not None:
            return end.replace(tzinfo=now.tzinfo)
        if end.tzinfo is not None and now.tzinfo is None:
            # Naive control times are the HA local wall clock, not the host's.
            from zoneinfo import ZoneInfo

            zone = getattr(getattr(self._hass, "config", None), "time_zone", None)
            try:
                tz = ZoneInfo(zone) if zone else None
            except (KeyError, ValueError):
                tz = None
            return end.astimezone(tz).replace(tzinfo=None)
        if end.tzinfo is not None:
            return end.astimezone(now.tzinfo)
        return end

    def _net_grid_carried_load(
        self,
        decision_data: dict[str, Any],
        carried_kwh: float,
        *,
        publish: bool,
    ) -> float:
        """Scalar grid charge less the house load the grid carries anyway.

        The scalar balance counts the whole house load as battery drain, but
        the load above the fleet's discharge power comes from the grid. The
        first published call keeps the uncapped figures under ``scalar_*``
        keys, so the plan builder, which runs more than once per decision,
        nets them once instead of again on every rebuild. A floor deficit is
        a SOC gap, not load, and a weekly full charge fills the gap to 100%,
        so neither shrinks.
        """
        def number(key: str, fallback: str) -> float:
            value = decision_data.get(key, decision_data.get(fallback, 0.0))
            try:
                value = float(value or 0.0)
            except (TypeError, ValueError):
                return 0.0
            return value if math.isfinite(value) else 0.0

        planned = max(0.0, number(
            "scalar_planned_grid_charge_kwh", "planned_grid_charge_kwh"
        ))
        deficit = number("scalar_energy_deficit_kwh", "energy_deficit_kwh")
        carried = max(0.0, float(carried_kwh or 0.0))
        weekly_fn = getattr(self._controller, "_weekly_full_charge_pending", None)
        if carried <= 1e-9 or (callable(weekly_fn) and weekly_fn()):
            netted_planned, netted_deficit = planned, deficit
        else:
            try:
                floor = max(
                    0.0, float(decision_data.get("floor_deficit_kwh") or 0.0)
                )
            except (TypeError, ValueError):
                floor = 0.0
            # The carried load comes off the deficit, not off the planned
            # charge: that one is already capped by the room in the battery.
            # Subtracting a long horizon's carried load from the capped figure
            # booked nothing for a battery that ran empty at 02:00 (deficit
            # 33.3 kWh, room 5.5 kWh, carried 11.8 kWh -> 0 kWh planned).
            netted_planned = max(
                min(planned, max(0.0, deficit - carried)), min(planned, floor)
            )
            netted_deficit = max(deficit - carried, min(deficit, floor))
        if publish:
            decision_data.setdefault("scalar_planned_grid_charge_kwh", planned)
            decision_data.setdefault("scalar_energy_deficit_kwh", deficit)
            scalar_should = decision_data.setdefault(
                "scalar_should_charge", bool(decision_data.get("should_charge"))
            )
            decision_data["planned_grid_charge_kwh"] = netted_planned
            decision_data["energy_deficit_kwh"] = netted_deficit
            decision_data["should_charge"] = bool(
                scalar_should and netted_deficit > 1e-9
            )
        return netted_planned

    def _planning_coordinators(self) -> list[Any]:
        """Batteries the planner sizes for: with data, not manually owned."""
        owned = getattr(self._controller, "_is_battery_manual_owned", None)
        return [
            c for c in getattr(self._controller, "coordinators", None) or []
            if c.data
            and not (callable(owned) and owned(c))
            and _counts_towards_fleet_energy(self._controller, c)
        ]

    def _net_scalar_grid_carried_load(
        self,
        decision_data: dict[str, Any],
        *,
        now: datetime,
        fallback_kwh: float = 0.0,
    ) -> float:
        """Net the load above the discharge power from a scalar decision.

        For paths with no interval plan (no consumption profile, Real-Time
        Price): the carried load is estimated at the average rate over the
        scalar horizon. Publishes the netted figures into ``decision_data``.
        """
        scalar_end = self._scalar_horizon_end(
            decision_data, now=now, default=self.energy_horizon_end(now)
        )
        scalar_hours = max(0.0, (scalar_end - now).total_seconds() / 3600.0)
        remaining_kwh = decision_data.get("remaining_consumption_kwh")
        solar_kwh = decision_data.get("solar_available_to_battery_kwh", 0.0)
        if isinstance(remaining_kwh, (int, float)):
            grid_carried_kwh = self._grid_carried_load_without_profile(
                remaining_kwh, scalar_hours, solar_kwh
            )
        else:
            grid_carried_kwh = self._grid_carried_load_without_profile(
                float(decision_data.get("avg_consumption_kwh", 0.0) or 0.0),
                24.0,
                solar_kwh,
            )
        scalar_kwh = float(decision_data.get(
            "scalar_planned_grid_charge_kwh",
            decision_data.get("planned_grid_charge_kwh", fallback_kwh),
        ) or 0.0)
        netted_kwh = self._net_grid_carried_load(
            decision_data, grid_carried_kwh, publish=True
        )
        # What actually came off the total (a floor gap stays whole).
        decision_data["grid_carried_load_kwh"] = round(
            max(0.0, scalar_kwh - netted_kwh), 3
        )
        return netted_kwh

    def _grid_carried_load_without_profile(
        self, consumption_kwh: float, hours: float, solar_kwh: float = 0.0
    ) -> float:
        """Load above the discharge power when no interval shape is known.

        ``load - solar - limit x hours`` never overstates it: per interval the
        carried load is at least that interval's share, and a peaky load or
        solar that misses the night only adds to it.
        """
        hours = max(0.0, float(hours or 0.0))
        if hours <= 0.0:
            return 0.0
        limit_w = self._fleet_discharge_limit_w(self._planning_coordinators())
        if limit_w is None:
            return 0.0
        return max(
            0.0,
            max(0.0, float(consumption_kwh or 0.0))
            - max(0.0, float(solar_kwh or 0.0))
            - limit_w / 1000.0 * hours,
        )

    def _build_chronological_plan(
        self,
        *,
        now: datetime,
        slots: list[PriceSlot],
        decision_data: dict[str, Any],
        price_ceiling: float | None,
        diagnostic_only: bool = False,
        slot_ceilings: Mapping[datetime, float] | None = None,
        planning_end: datetime | None = None,
        horizon_end: datetime | None = None,
        steps_only: bool = False,
        price_curve: Sequence[PriceSlot] | None = None,
    ) -> ChronologicalPlan | None:
        """Build the controller-owned plan through the energy horizon.

        ``planning_end`` is the extended horizon of ``planning_horizon_end``
        (#710); the plan is then sized from its deadlines, not the scalar.
        ``horizon_end`` only moves the end (Time Slot's next window, #611).
        ``steps_only`` returns the builder unevaluated (``_async_build_dp_plan``).
        """
        horizon_end = horizon_end or planning_end or self.energy_horizon_end(now)
        build = (
            self._chronological_plan_steps
            if steps_only
            else self._build_chronological_plan_for_horizon
        )
        return build(
            now=now,
            slots=slots,
            decision_data=decision_data,
            price_ceiling=price_ceiling,
            diagnostic_only=diagnostic_only,
            horizon_end=horizon_end,
            persist_diagnostics=True,
            slot_ceilings=slot_ceilings,
            control_extension=planning_end is not None,
            price_curve=price_curve,
        )

    def _clear_plan_orders(self) -> None:
        """Drop the optimizer's holds and exports: the modules decide until the
        next plan. Every evaluation starts here, so one that ends early leaves
        no order of a plan it replaced."""
        controller = self._controller
        controller._dp_plan_holds = None
        controller._dp_plan_saving = None
        controller._dp_plan_quarters = None
        controller._dp_plan_weekly_holds = None
        controller._dp_plan_weekly_charges = None
        controller._dp_weekly_full_at = None
        controller._dp_plan_exports = None
        controller._dp_export_decision = None
        controller._dp_plan_sales = None
        controller._dp_plan_solar_delay = False
        controller._dp_plan_room = None

    def _plan_reaches_past(self, when: datetime) -> bool:
        """Whether the published optimizer plan decided for the time after
        ``when``: its stored trajectory ends later."""
        projection = getattr(self._controller, "_dp_eval_projection", None)
        if not projection:
            return False
        end = projection[-1][0]
        if not isinstance(end, datetime):
            return False
        if (end.tzinfo is None) != (when.tzinfo is None):
            end = end.replace(tzinfo=when.tzinfo)
        return end > when

    def _publish_plan_holds(self, plan, decision_data: Mapping[str, Any]) -> None:
        """The optimizer's holds (#888), kept apart from the schedule, which
        does not exist when nothing is charged. None: the previous allocator
        planned, and nothing is held (D2)."""
        self._controller._dp_plan_holds = (
            frozenset(getattr(plan, "holds", None) or ())
            if decision_data.get("planner") == "optimizer"
            else None
        )
        # The hold slots that ride on a hold start no charge has used (#958),
        # for the next evaluation: _clear_plan_orders leaves them alone.
        self._controller._dp_plan_paid_holds = (
            frozenset(getattr(plan, "paid_holds", None) or ())
            if decision_data.get("planner") == "optimizer"
            else frozenset()
        )
        self._controller._dp_plan_saving = (
            getattr(plan, "plan_saving", None)
            if decision_data.get("planner") == "optimizer"
            else None
        )
        self._controller._dp_plan_quarters = (
            tuple(getattr(plan, "quarter_actions", ()) or ())
            if decision_data.get("planner") == "optimizer"
            else None
        )
        # Step 4: a pending weekly charge's holds, executed by the weekly
        # hold whether the Discharge Reserve is on or not (D-5).
        weekly_pending = getattr(self._controller, "_weekly_full_charge_pending", None)
        weekly_on = (
            decision_data.get("planner") == "optimizer"
            and callable(weekly_pending)
            and weekly_pending()
        )
        self._controller._dp_plan_weekly_holds = (
            frozenset(getattr(plan, "weekly_holds", None) or ()) if weekly_on else None
        )
        # Its charges, for the status attributes only (``weekly_full``).
        self._controller._dp_plan_weekly_charges = (
            frozenset(getattr(plan, "weekly_charges", None) or ()) if weekly_on else None
        )
        # A guaranteed floor and a weekly charge are paid for; without them a
        # plan dearer than no plan is a fault of the plan (the sweep's I8).
        saving = self._controller._dp_plan_saving
        if (
            saving is not None
            and saving < -0.01
            and not weekly_on
            and not decision_data.get("floor_active")
        ):
            _LOGGER.warning(
                "Dynamic pricing: the plan costs %.2f more than the battery with no plan",
                -saving,
            )
        self._controller._dp_weekly_full_at = (
            getattr(plan, "weekly_full_at", None) if weekly_on else None
        )
        # Step 6: likewise the exports replace the surplus price hold's own plan,
        # when the plan could choose them (export prices known).
        request_allowed = bool(getattr(plan, "export_choice_allowed", False))
        # Step 8: with Solar Charge Delay on the plan delays the sun itself
        # (its exports, even without export prices) and the module stands aside.
        solar_delay = decision_data.get("planner") == "optimizer" and bool(
            getattr(plan, "solar_delay", False)
        )
        self._controller._dp_plan_solar_delay = solar_delay
        if solar_delay and weekly_on:
            # The plan delays the sun and plans the 100 % (the delay's export
            # keeps it reachable): the delay counts as over for the weekly
            # charge, latched for the run, or the ceiling stayed at max_soc
            # and the run never completed (the module that unlocks it stands
            # aside, and its own unlock resets at midnight).
            self._controller._weekly_delay_released = True
        if solar_delay and getattr(plan, "solar_delay_day_closed", False):
            # Kept until the date changes (not by the next evaluation's clear):
            # in memory, a restart evaluates the day again.
            self._controller._dp_solar_delay_closed_date = self._now().date()
        self._controller._dp_plan_exports = (
            frozenset(getattr(plan, "exports", None) or ())
            if decision_data.get("planner") == "optimizer"
            and ((self._surplus_hold_enabled() and request_allowed) or solar_delay)
            else None
        )
        # Step 7: the sales replace High-Price Sale's own plan.
        self._controller._dp_plan_sales = (
            dict(getattr(plan, "sales", None) or ())
            if decision_data.get("planner") == "optimizer"
            and getattr(plan, "sell_allowed", False)
            else None
        )
        # Smart Pre-Discharge: with export prices the plan decides the room and
        # the risk; the module executes them with its guards (design §2.6 A).
        inputs = getattr(plan, "projection_inputs", None)
        self._controller._dp_plan_room = (
            PlanRoom(
                orders={s: (kw, level - inputs[0]) for s, kw, level in plan.room_sales},
                risk=frozenset(plan.risk_slots),
                reserve=dict(getattr(plan, "risk_reserve", None) or {}),
            )
            if decision_data.get("planner") == "optimizer"
            and getattr(plan, "room_allowed", False)
            and inputs is not None
            else None
        )
        if decision_data.get("planner") == "optimizer":
            # The SOC-drop trigger needs the projection even when nothing is
            # charged (no schedule): without it the rule fell back to a 30-point
            # drop. The schedule, when built, stores the same trajectory again.
            self._store_eval_projection(plan)

    async def _async_build_dp_plan(self, **kwargs) -> ChronologicalPlan | None:
        """Dynamic Pricing's control plan, evaluated in an executor by
        ``evaluate_dynamic_pricing_plan`` (the optimizer)."""
        return await self._async_run_plan_steps(
            self._build_chronological_plan(steps_only=True, **kwargs),
            self.evaluate_dynamic_pricing_plan,
        )

    def _optimizer_export_prices(
        self,
        slots: Sequence[PriceSlot],
        horizon_end: datetime,
        *,
        now: datetime | None = None,
    ) -> dict[datetime, float] | None:
        """Export price per import slot start, from the export sensor (lowest
        overlapping price); without a sensor solar exports at 0 (design §3)."""
        if not self._has_export_curve() or not slots:
            return None
        local_end = (
            horizon_end.replace(tzinfo=None)
            if horizon_end.tzinfo is None
            else horizon_end.astimezone(self._now().tzinfo).replace(tzinfo=None)
        )
        try:
            exports = self.get_future_export_price_slots(local_end, now=now)
        except Exception:  # noqa: BLE001 - a flaky export sensor exports at 0
            return None
        prices: dict[datetime, float] = {}
        for slot in slots:
            overlapping = [
                float(other.price)
                for other in exports
                if other.start < slot.end and slot.start < other.end
                and math.isfinite(float(other.price))
            ]
            if overlapping:
                prices[slot.start] = min(overlapping)
        return prices

    def _learned_solar_snapshot(
        self,
        now: datetime,
        horizon_end: datetime,
        tracker: Any,
        solar_profile_mode: str,
        solar_start_dt: datetime | None,
        solar_end_dt: datetime | None,
    ) -> Any:
        """Learned solar profile snapshot for the horizon, or None."""
        solar_profile = getattr(tracker, "solar_profile", None) if tracker is not None else None
        learned_snapshot = None
        if solar_profile is not None and solar_profile_mode != "off":
            try:
                future_start = future_end = None
                if solar_start_dt is not None and solar_end_dt is not None:
                    daylight_seconds = solar_end_dt.timestamp() - solar_start_dt.timestamp()
                    if daylight_seconds > 0:
                        future_start = max(
                            0.0,
                            min(
                                1.0,
                                (now.timestamp() - solar_start_dt.timestamp())
                                / daylight_seconds,
                            ),
                        )
                        future_end = max(
                            future_start,
                            min(
                                1.0,
                                (horizon_end.timestamp() - solar_start_dt.timestamp())
                                / daylight_seconds,
                            ),
                        )
                try:
                    learned_snapshot = solar_profile.get_snapshot(
                        target_date=now.date(),
                        future_progress_start=future_start,
                        future_progress_end=future_end,
                    )
                except TypeError:
                    # Keep lightweight tracker doubles and older profile
                    # implementations compatible during the rollout.
                    learned_snapshot = solar_profile.get_snapshot(
                        target_date=now.date()
                    )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Solar timeline: learned profile unavailable: %s", exc)
        return learned_snapshot

    def energy_projection(
        self, now: datetime, horizon_end: datetime
    ) -> EnergyProjection | None:
        """Consumption and solar of the planner's boundaries, or None.

        The planner's own reads and pure inputs, without its battery-idle masks
        or discharge cap: other features share this one view of the sun and the
        house and apply their own limits. Callers fall back to their own model
        when this returns None.
        """
        try:
            tracker = getattr(self._controller, "_consumption_tracker", None)
            if getattr(tracker, "consumption_profile", None) is None:
                return None
            if horizon_end.tzinfo is None:
                horizon_end = horizon_end.replace(tzinfo=now.tzinfo)
            elif now.tzinfo is None:
                horizon_end = horizon_end.replace(tzinfo=None)
            else:
                horizon_end = horizon_end.astimezone(now.tzinfo)
            if horizon_end <= now:
                return None
            claim = self._read_excluded_demand_claim_kwh() or 0.0
            safety = max(
                0.0,
                float(
                    getattr(self._controller, "_predictive_safety_margin_pct", 0.0)
                    or 0.0
                ),
            )
            quarter = now.replace(
                minute=now.minute // 15 * 15, second=0, microsecond=0
            )
            # The claim, the margin, the announced extra and the hours without
            # sun (D#719) change on their own: keyed in so a new value never
            # waits for the next quarter-hour.
            extra = getattr(tracker, "_extra_consumption", None)
            key = (quarter, horizon_end, claim, safety, extra, self.solar_off_windows())
            cached = getattr(self, "_energy_projection_cache", None)
            if cached is not None and cached[0] == key:
                return cached[1]
            solar_profile_mode = normalize_solar_profile_mode(
                getattr(self._controller, "solar_profile_mode", None)
            )
            forecast = tracker.forecast_consumption_between(
                now, horizon_end, fallback="legacy_daily"
            )
            if forecast is None:
                return None
            daily_horizon_end = now.replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            boundaries = build_boundaries(now, horizon_end)
            consumption = consumption_shape(
                forecast,
                boundaries,
                horizon_end=horizon_end,
                daily_horizon_end=daily_horizon_end,
                scalar_total_kwh=forecast.energy_kwh,
            )
            is_extended = horizon_end > self.energy_horizon_end(now)
            # The input the planner's decision carries: the live read, with
            # learned periods for tomorrow when the horizon is extended.
            live_input = self._read_remaining_solar_input(
                now=now, update_controller=False
            )
            if is_extended:
                live_input = self._with_learned_periods(live_input, now)
            solar_input = self._solar_timeline_input(
                now,
                (
                    {"solar_forecast_input": live_input}
                    if live_input is not None and live_input.source != "fallback"
                    else {}
                ),
                horizon_end=horizon_end,
            )
            solar_start_dt, solar_end_dt = self._solar_timeline_window(now, tracker)
            learned_snapshot = self._learned_solar_snapshot(
                now, horizon_end, tracker, solar_profile_mode, solar_start_dt, solar_end_dt
            )
            solar_result = solar_timeline(
                boundaries,
                solar_input,
                learned_snapshot,
                solar_start=solar_start_dt,
                solar_end=solar_end_dt,
                mode=solar_profile_mode,
                safety_margin_pct=safety,
                extended_timezone=(
                    solar_forecast_local_timezone(self._hass, self._controller, now)
                    if is_extended and solar_input.periods
                    else None
                ),
                excluded_claim_kwh=claim,
                today_end=daily_horizon_end,
            )
            projection = EnergyProjection(
                boundaries=tuple(boundaries),
                consumption_kwh=tuple(consumption),
                solar_kwh=tuple(solar_result.intervals_kwh),
                solar_source=solar_result.source,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Energy projection unavailable: %s", exc)
            return None
        self._energy_projection_cache = (key, projection)
        return projection

    def _build_chronological_plan_for_horizon(self, **kwargs) -> ChronologicalPlan | None:
        """``_chronological_plan_steps`` evaluated by the allocator (dashboard,
        diagnostics, Time Slot)."""
        return self._run_plan_steps(
            self._chronological_plan_steps(**kwargs),
            self.evaluate_chronological_projection,
        )

    def _chronological_plan_steps(
        self,
        *,
        now: datetime,
        slots: list[PriceSlot],
        decision_data: dict[str, Any],
        price_ceiling: float | None,
        diagnostic_only: bool,
        horizon_end: datetime,
        persist_diagnostics: bool,
        slot_ceilings: Mapping[datetime, float] | None = None,
        control_extension: bool = False,
        price_curve: Sequence[PriceSlot] | None = None,
    ):
        """Adapt live forecasts for a bounded control or display horizon.

        A generator: it yields the planner request once and resumes with the
        evaluation, so the caller chooses the evaluator and where it runs.

        A diagnostic-only build simulates the same horizon without claiming
        that an executable chronological charge calendar is active.  This is
        useful when the balance is already sufficient: the projection is still
        valuable even though no grid charge will be scheduled. Only the
        read-only projection adapter may request a horizon beyond control.
        """
        tracker = getattr(self._controller, "_consumption_tracker", None)
        profile = getattr(tracker, "consumption_profile", None)
        if profile is None:
            return None
        if False:  # pragma: no cover - keeps this a generator on every path
            yield

        daily_horizon_end = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        control_horizon_end = self.energy_horizon_end(now)
        if horizon_end.tzinfo is None:
            horizon_end = horizon_end.replace(tzinfo=now.tzinfo)
        elif now.tzinfo is None:
            horizon_end = horizon_end.replace(tzinfo=None)
        else:
            horizon_end = horizon_end.astimezone(now.tzinfo)
        is_extended_horizon = horizon_end > control_horizon_end
        if horizon_end <= now:
            return None
        try:
            solar_profile_mode = normalize_solar_profile_mode(
                getattr(self._controller, "solar_profile_mode", None)
            )
            forecast = tracker.forecast_consumption_between(
                now, horizon_end, fallback="legacy_daily"
            )
            boundaries = build_boundaries(now, horizon_end)
            consumption = consumption_shape(
                forecast,
                boundaries,
                horizon_end=horizon_end,
                daily_horizon_end=daily_horizon_end,
                scalar_total_kwh=decision_data.get(
                    "avg_consumption_kwh", forecast.energy_kwh
                ),
            )

            solar_input = self._solar_timeline_input(
                now,
                decision_data,
                horizon_end=horizon_end,
            )
            safety = max(
                0.0,
                float(
                    getattr(
                        self._controller, "_predictive_safety_margin_pct", 0.0
                    )
                    or 0.0
                ),
            )
            solar_start_dt, solar_end_dt = self._solar_timeline_window(now, tracker)
            learned_snapshot = self._learned_solar_snapshot(
                now, horizon_end, tracker, solar_profile_mode, solar_start_dt, solar_end_dt
            )
            solar_kwargs = dict(
                solar_start=solar_start_dt,
                solar_end=solar_end_dt,
                mode=solar_profile_mode,
                # Only an extended horizon with provider periods needs the
                # timezone, so only then is it read.
                extended_timezone=(
                    solar_forecast_local_timezone(self._hass, self._controller, now)
                    if is_extended_horizon and solar_input.periods
                    else None
                ),
                excluded_claim_kwh=float(
                    decision_data.get("excluded_demand_claim_kwh", 0.0) or 0.0
                ),
                today_end=daily_horizon_end,
            )
            solar_result = solar_timeline(
                boundaries,
                solar_input,
                learned_snapshot,
                safety_margin_pct=safety,
                **solar_kwargs,
            )
            timeline = solar_result.timeline
            solar = solar_result.intervals_kwh
            excluded_claim_kwh = solar_result.excluded_claim_kwh
            solar_source = solar_result.source
            # Peak shaving that is conserving now holds the battery to the
            # excess above its limit; the grid carries the rest of the load.
            # Projecting a full overnight drain instead booked a phantom
            # guaranteed-floor charge for a battery that never moved.
            # ponytail: assumes the hold lasts until sunrise; a release inside
            # a slot re-evaluates (see handle_time_slot_predictive_charging).
            # After sunrise nothing is trimmed, so the band stays a peak
            # reserve instead of feeding normal load to min_soc (#1067).
            held_check = getattr(
                self._controller, "_is_capacity_protection_soc_limited", None
            )
            held_until = (
                solar_start_dt
                if solar_start_dt is not None
                and solar_start_dt > now
                and callable(held_check)
                and held_check() is True
                else None
            )
            limit_kw = max(
                0.0,
                float(getattr(self._controller, "max_contracted_power", 0.0) or 0.0),
            ) / 1000.0
            # A no-discharge window idles the battery, but not for the load
            # above the grid import cap, which overrides it (#506).
            configured = getattr(
                getattr(self._controller, "config_entry", None), "data", {}
            ).get("no_discharge_time_slots", []) or []
            if isinstance(configured, dict):
                configured = [configured]
            # Price-based discharge control idles the battery whenever the
            # slot price is at or below its threshold (#594), so those
            # intervals drain nothing either. Prices come from the full
            # cached feed, not ``slots``: callers pass only charge candidates
            # (the dashboard its selected slots, the diagnostics refresh none).
            price_block = self._dp_price_discharge_threshold()
            blocked_price_slots = None
            if price_block is not None:
                # Daily references use all published prices, even when the
                # plan's candidate slots stop at sunrise or solar noon.
                blocked_price_slots = self._dp_blocked_price_slots(
                    now, horizon_end, price_block
                )
            idle_kwargs = dict(
                held_until=held_until,
                limit_kw=limit_kw,
                # One "block": the whole list, as the rule reads all slots at once.
                fleet_blocks=[configured],
                block_matches=self._future_slot_matches_operation_block,
                blocked_price_slots=blocked_price_slots,
                tz=now.tzinfo,
            )
            intervals = battery_idle_intervals(
                boundaries, consumption, solar, **idle_kwargs
            )

            # Time Slot: inside a configured window the battery holds at the
            # energy needed after it (apply_time_slot_floor_hold), so the grid
            # carries that load and the plan buys only what comes after the
            # window. Not during a weekly full charge, whose gap to 100% the
            # load does not shrink.
            weekly_fn = getattr(self._controller, "_weekly_full_charge_pending", None)
            windows = (
                self._time_slot_price_slots_for_horizon(now, horizon_end)
                if getattr(self._controller, "predictive_charging_mode", None)
                == PREDICTIVE_MODE_TIME_SLOT
                and not (callable(weekly_fn) and weekly_fn())
                else []
            )
            intervals, window_load_on_grid = time_slot_window_hold(
                intervals, windows
            )

            eligible = [
                c for c in self._controller.coordinators
                if c.data
                and not self._controller._is_battery_manual_owned(c)
                and _counts_towards_fleet_energy(self._controller, c)
            ]
            # The batteries hand out at most their discharge power; the grid
            # carries the rest of the house load. Without this cap an 800 W
            # battery under a 1.2 kW night load was charged for the full load
            # and reached sunrise half full.
            discharge_limit_w = self._fleet_discharge_limit_w(eligible)
            grid_carried_kwh = 0.0
            if discharge_limit_w is not None:
                uncapped = intervals
                intervals = cap_battery_drain(intervals, discharge_limit_w / 1000.0)
                # Only the part inside the scalar balance's horizon comes off
                # its total: that balance counted it as battery drain.
                scalar_end = self._scalar_horizon_end(
                    decision_data, now=now, default=horizon_end
                )
                grid_carried_kwh = max(0.0, sum(
                    before.consumption_kwh - after.consumption_kwh
                    for before, after in zip(uncapped, intervals)
                    if before.end <= scalar_end
                ))
            # D7-a (docs/plans/ocpp-ev-charging §6.1): quarters the car's
            # planner booked take import room from the battery's grid charge.
            # Grid ceiling only: the car is never battery load.
            ev_mgr = getattr(self._controller, "_ev_charging_mgr", None)
            if ev_mgr is not None:
                intervals = ev_mgr.reserve_import(intervals)
            # The excluded devices' planned loads (evcc) add to that. Estimated
            # on the whole price curve; a view reuses the control plan's list,
            # since its ``slots`` are not that curve. Time Slot has no price
            # curve (its slots are the windows at one synthetic price): no
            # prices, one block at the window's end, as evcc without a tariff.
            estimate_slots = (
                ()
                if getattr(self._controller, "predictive_charging_mode", None)
                == PREDICTIVE_MODE_TIME_SLOT
                else tuple(price_curve or slots)
            )
            external_loads = getattr(self._controller, "_external_loads", None)
            # The sun the house leaves over: a device on solar surplus takes
            # it before its grid quarters.
            surplus = tuple(
                (i.start, i.end, i.solar_kwh - i.grid_load_kwh)
                for i in intervals
                if i.solar_kwh > i.grid_load_kwh
            )
            if diagnostic_only:
                planned = [
                    replace(load, pieces=tuple(
                        replace(p, start=_in_frame_of(p.start, now), end=_in_frame_of(p.end, now))
                        for p in load.pieces
                    ))
                    for load in getattr(self._controller, "_dp_planned_loads", None) or ()
                ]
            elif external_loads is not None:
                planned = external_loads.planned_loads(
                    now=now, horizon_end=horizon_end, price_slots=estimate_slots, surplus=surplus
                )
            else:
                planned = []
            intervals = reserve_planned_import(intervals, planned)
            # What the panel draws: the sun without the safety margin, which
            # is a cushion for the decisions and not a prediction, through
            # the same masks. The plan itself keeps the margin.
            shown_solar, shown_intervals = solar, intervals
            shown_fallback_reason = timeline.fallback_reason
            if safety > 0.0:
                shown_result = solar_timeline(
                    boundaries,
                    solar_input,
                    learned_snapshot,
                    safety_margin_pct=0.0,
                    **solar_kwargs,
                )
                shown_solar = shown_result.intervals_kwh
                shown_fallback_reason = shown_result.timeline.fallback_reason
            if safety > 0.0 or windows:
                # The windows are not idled here: the panel holds each one at
                # the energy the control keeps (``plan.window_keeps``) and
                # lets the battery spend the rest, as the control does.
                shown_intervals = battery_idle_intervals(
                    boundaries, consumption, shown_solar, **idle_kwargs
                )
                if discharge_limit_w is not None:
                    shown_intervals = cap_battery_drain(
                        shown_intervals, discharge_limit_w / 1000.0
                    )
                # Or the panel hands the sun a planned load takes back to the battery.
                shown_intervals = reserve_planned_import(shown_intervals, planned)
            # Peak shaving's SOC band is a peak reserve, not normal-load
            # energy (#627). While it already holds the battery the intervals
            # above carry only the load over the limit, which that band covers.
            planning_floor = getattr(self._controller, "_planning_floor_soc", None)

            def floor_of(c) -> float:
                if held_until is not None or not callable(planning_floor):
                    return effective_min_soc(c)
                return float(planning_floor(c))

            # 100% while a weekly full charge is pending, so the plan may size
            # the cheap slots for the whole cycle instead of stopping at max_soc.
            ceiling = getattr(self._controller, "_charge_ceiling_soc", None)
            fleet_batteries = [
                (
                    float(c.data.get("battery_total_energy", 0) or 0),
                    float(c.data.get("battery_soc", 0) or 0),
                    floor_of(c),
                    float(ceiling(c)) if callable(ceiling) else float(c.max_soc),
                )
                for c in eligible
            ]
            fleet = fleet_plan_state(fleet_batteries)
            total_capacity = fleet.total_capacity_kwh
            weighted_min_soc = fleet.weighted_min_soc
            usable = fleet.usable_kwh
            # The panel's convention, read with the plan's own inputs: every
            # battery's stored energy over every capacity (a manual battery
            # counts and stays idle; the plan's change excludes it).
            panel_batteries = [
                (float(c.data.get("battery_total_energy", 0) or 0),
                 min(100.0, max(0.0, float(c.data.get("battery_soc", 0) or 0))))
                for c in self._controller.coordinators
                if c.data and float(c.data.get("battery_total_energy", 0) or 0) > 0
            ]
            panel_anchor = (
                sum(cap * soc / 100.0 for cap, soc in panel_batteries),
                sum(cap for cap, _soc in panel_batteries),
            )
            room_kwh = fleet.room_kwh
            headroom = fleet.headroom_kwh
            weekly_pending = getattr(
                self._controller, "_weekly_full_charge_pending", None
            )
            weekly_window_end, weekly_overnight = self._weekly_charge_window(now)
            # Once the target day's sun is over (its evening, or the night after
            # it) an evaluation, a restart for one, must still book the run.
            weekly_from_now = weekly_overnight or (
                weekly_window_end is not None
                and solar_end_dt is not None
                and solar_end_dt <= now
            )
            if (
                callable(weekly_pending)
                and weekly_pending()
                and (
                    weekly_from_now
                    or (solar_end_dt is not None and solar_end_dt > now)
                )
            ):
                decision_data.update(
                    weekly_reserve(
                        intervals,
                        usable=usable,
                        # Only the batteries the run takes to 100 %.
                        headroom=sum(
                            room for c, room in zip(eligible, room_kwh)
                            if not self._weekly_skips(c)
                        ),
                        now=now,
                        weekly_from_now=weekly_from_now,
                        weekly_window_end=weekly_window_end,
                        solar_end=solar_end_dt,
                    )
                )
            deadlines = build_energy_deadlines(
                intervals, usable, usable_capacity_kwh=usable + headroom
            )
            # The scalar balance counts the load above the discharge power as
            # battery drain; take it off the total, not just the deadlines, or
            # the gap is bought back as flexible charge. Published too, so the
            # notification and the SOC stop target (#409) agree with the plan.
            scalar_required = max(0.0, float(decision_data.get(
                "scalar_planned_grid_charge_kwh",
                decision_data.get("planned_grid_charge_kwh", 0.0),
            ) or 0.0))
            required = self._net_grid_carried_load(
                decision_data, grid_carried_kwh, publish=not diagnostic_only
            )
            # What actually came off the total: a floor gap or a pending
            # weekly full charge keeps it whole.
            grid_carried_kwh = max(0.0, scalar_required - required)
            # The scalar balance counts the window load as battery drain too.
            # Netting it can leave less than the deadlines, which already idle
            # the window, need after it: a balance capped at the room to
            # max_soc booked 0.06 of 3.2 kWh and the battery ran out at 18:00.
            if window_load_on_grid is not None:
                required = max(
                    required - window_load_on_grid,
                    min(
                        headroom,
                        max(
                            (d.required_cumulative_kwh for d in deadlines),
                            default=0.0,
                        ),
                    ),
                    0.0,
                )
            # Only guaranteed-floor energy may skip the arbitrage margin (#724):
            # the reactive under-floor gap beyond the ordinary deficit, or the
            # planner's floor requirement beyond ordinary pre-sunrise depletion.
            premium_kwh = 0.0
            floor_until = None
            # A battery under the guaranteed floor keeps it also when the
            # ordinary deficit is the larger one (#834): the optimizer buys
            # only what pays, so the larger deficit alone does not reach it.
            if not diagnostic_only and float(
                decision_data.get("floor_deficit_kwh", 0.0) or 0.0
            ) > 0:
                decision_data["floor_active"] = True
            if decision_data.get("floor_active", False):
                premium_kwh = max(
                    0.0,
                    float(decision_data.get("floor_deficit_kwh", 0.0) or 0.0)
                    - max(
                        0.0,
                        float(decision_data.get("avg_consumption_kwh", 0.0) or 0.0)
                        - float(decision_data.get("total_available_kwh", 0.0) or 0.0),
                    ),
                )
            if (
                not diagnostic_only
                and getattr(self._controller, "_predictive_min_soc_floor_enabled", False)
                and solar_start_dt is not None
                and solar_start_dt > now
            ):
                floor = max(
                    0.0,
                    float(
                        getattr(
                            self._controller, "_predictive_min_soc_floor", 0.0
                        )
                        or 0.0
                    ),
                )
                result = guaranteed_floor(
                    intervals,
                    deadlines,
                    usable=usable,
                    headroom=headroom,
                    required=required,
                    premium_kwh=premium_kwh,
                    floor=floor,
                    batteries=[
                        (
                            float(c.data.get("battery_total_energy", 0) or 0),
                            float(c.data.get("battery_soc", 0) or 0),
                            floor_of(c),
                        )
                        for c in eligible
                    ],
                    solar_start=solar_start_dt,
                    energy_deficit_kwh=float(
                        decision_data.get("energy_deficit_kwh", 0.0) or 0.0
                    ),
                )
                if result is not None:
                    deadlines = result.deadlines
                    premium_kwh = result.premium_kwh
                    required = result.required
                    decision_data["should_charge"] = True
                    decision_data["floor_active"] = True
                    decision_data["energy_deficit_kwh"] = result.energy_deficit_kwh
                    decision_data["planned_grid_charge_kwh"] = (
                        result.planned_grid_charge_kwh
                    )
                    decision_data["guaranteed_floor_deadline"] = (
                        result.guaranteed_floor_deadline
                    )
                    floor_until = solar_start_dt
            # The optimizer's view of the floor: while it is active the
            # controller raises every slot target to it (_compute_deficit_target_soc).
            floor_kwh = 0.0
            if decision_data.get("floor_active", False) and getattr(
                self._controller, "_predictive_min_soc_floor_enabled", False
            ):
                floor_soc = float(
                    getattr(self._controller, "_predictive_min_soc_floor", 0.0) or 0.0
                )
                floor_kwh = sum(
                    max(0.0, floor_soc - floor_of(c))
                    / 100.0
                    * float(c.data.get("battery_total_energy", 0) or 0)
                    for c in eligible
                )
                if floor_until is None and solar_start_dt is not None:
                    # Active from the controller's own trigger (under the
                    # floor after today's sun): kept until the next sun.
                    floor_until = solar_start_dt
                    while floor_until <= now:
                        floor_until += timedelta(days=1)
            power_kw = min(
                self._contracted_charge_ceiling(),
                self._planning_charge_capacity(),
            ) / 1000.0
            # Value deadline energy against the import it displaces (#662)
            # in Dynamic Pricing (zero margin means round-trip losses only),
            # never in Time Slot: its prices are synthetic.
            value_deadlines = (
                getattr(self._controller, "predictive_charging_mode", None)
                == PREDICTIVE_MODE_DYNAMIC_PRICING
            )
            # Size the plan from the deadlines, each slot bounded by the room
            # it has when it opens, not by the room now: a battery that drains
            # before the cheap slots can store more then (a 60 % battery at
            # 00:05 booked only its 2.05 kWh room for 06:00, 4.6 fit). Valued
            # deadlines keep it to energy worth storing.
            size_from_deadlines = control_extension or value_deadlines
            # A battery that is full stops charging, so the fleet stores the
            # end of a charge at less than its summed power: a slot sized at
            # the sum left the battery with more room short (11 Nov 2026: 12
            # slots booked for 11.4 kWh, the larger battery needed 14).
            fleet_energy = max(
                [required]
                + [
                    item.required_cumulative_kwh
                    for item in deadlines
                    if size_from_deadlines
                ]
            )
            fleet_room = list(room_kwh)
            if size_from_deadlines:
                # Sized from the deadlines, the energy beyond the room now is
                # stored after the batteries drain: weighed by the room now, a
                # battery full at noon added no power to the night (#984).
                fleet_room = calculations.room_after_drain_kwh(
                    [
                        (room, max(0.0, (top - floor) / 100.0 * cap), cap)
                        for room, (cap, _soc, floor, top) in zip(
                            room_kwh, fleet_batteries
                        )
                    ],
                    fleet_energy,
                )
            fleet_kw = self._fleet_charge_power_kw(
                eligible, fleet_room, min(sum(fleet_room), fleet_energy)
            )
            if fleet_kw is not None:
                power_kw = min(power_kw, fleet_kw)
            # Solar surplus stores at the configured power: the learned one
            # is measured over hours of grid charge at full power, and a
            # varying surplus, often below it, warms the packs less (#1021).
            solar_kw = min(
                self._contracted_charge_ceiling(),
                self._configured_charge_capacity(),
            ) / 1000.0
            solar_fleet_kw = self._fleet_charge_power_kw(
                eligible, fleet_room, min(sum(fleet_room), fleet_energy),
                learned=False,
            )
            if solar_fleet_kw is not None:
                solar_kw = min(solar_kw, solar_fleet_kw)
            margin = max(
                0.0,
                float(getattr(self._controller, "min_arbitrage_margin", None) or 0.0),
            )
            capacity_sum = sum(
                float(c.data.get("battery_total_energy", 0) or 0) for c in eligible
            )
            export_prices = (
                self._optimizer_export_prices(slots, horizon_end)
                if value_deadlines and not diagnostic_only
                else None
            )
            battery_export_prices = (
                export_prices if export_prices and self._sale_enabled() else None
            )
            # Smart Pre-Discharge in the plan: only with export prices (without
            # them the module keeps deciding, design §2.6 A).
            room_on = bool(value_deadlines and export_prices and self._smart_predischarge_enabled())
            room_kw = room_floor = 0.0
            room_prices = None
            if room_on:
                mode, limit_w = self._curtailment_export_settings()
                fleet_w = discharge_limit_w or 0.0
                room_kw = (
                    fleet_w if mode == EXPORT_MODE_AUTOMATIC
                    else min(limit_w, fleet_w) if mode == EXPORT_MODE_CUSTOM
                    else 0.0
                ) / 1000.0
                # The Pre-discharge Reserve SOC, or the guaranteed floor when higher.
                reserve_soc = max(
                    float(getattr(self._controller, "predischarge_reserve_soc", 0.0) or 0.0),
                    float(getattr(self._controller, "_predictive_min_soc_floor", 0.0) or 0.0)
                    if getattr(self._controller, "_predictive_min_soc_floor_enabled", False)
                    else 0.0,
                )
                room_floor = sum(
                    max(0.0, reserve_soc - floor_of(c)) / 100.0
                    * float(c.data.get("battery_total_energy", 0) or 0)
                    for c in eligible
                )
                # Battery energy, only where the battery may discharge: no
                # no-discharge window, above the discharge price threshold when
                # that control is on (D4 stays in real time).
                room_prices = export_prices
                blocked = {s.start for s in self._curtailment_operation_blocked_slots(list(slots))}
                floor_price = self._dp_price_discharge_threshold()
                by_start = {s.start: s.price for s in (price_curve or slots)}
                if floor_price is not None:
                    price_reference = self._dp_price_discharge_references(
                        now, floor_price
                    )
                room_prices = {
                    t: p for t, p in room_prices.items()
                    if t not in blocked and (
                        floor_price is None
                        or by_start.get(t, math.inf) > price_reference(t.date())
                    )
                }
            # Weekly Full Charge pending (step 4): the optimizer plans the day
            # to touch 100 % by the window's end, with the fleet's charge curve
            # (D-6: a battery that is full stops; D-7: the last percent at the
            # taper's power).
            full_by = self._weekly_full_by(now)
            tails = list(self._weekly_tails()) if full_by is not None else []
            # A battery the run skips (full in the last days) stores but is
            # not part of the 100 %: the weekly top is the others' room.
            weekly_room = [
                room for c, room in zip(eligible, room_kwh) if not self._weekly_skips(c)
            ]
            full_headroom = (
                sum(weekly_room)
                if full_by is not None and len(weekly_room) < len(eligible)
                else None
            )
            # The skipped ones can cover the house alone while the others are
            # kept for their charge: the plan weighs that too.
            skipped_batteries = None
            if full_headroom is not None:
                skipped = [
                    (c, battery) for c, battery in zip(eligible, fleet_batteries)
                    if self._weekly_skips(c)
                ]
                skipped_discharge_w = self._fleet_discharge_limit_w([c for c, _b in skipped])
                if skipped_discharge_w is not None:
                    skipped_batteries = (
                        sum(
                            max(0.0, (soc - floor) / 100.0 * cap)
                            for _c, (cap, soc, floor, _top) in skipped
                        ),
                        skipped_discharge_w / 1000.0,
                        sum(max(0.0, float(c.effective_max_charge_power)) for c, _b in skipped)
                        / 1000.0,
                    )
            evaluation = yield (
                ChronologicalEvaluationRequest(
                    now=now,
                    horizon_end=horizon_end,
                    intervals=tuple(intervals),
                    price_slots=tuple(slots),
                    total_required_kwh=required,
                    effective_power_kw=power_kw,
                    solar_charge_power_kw=(
                        solar_kw if solar_kw > power_kw + 1e-9 else None
                    ),
                    headroom_kwh=headroom,
                    usable_initial_kwh=usable,
                    max_price_threshold=price_ceiling,
                    deadlines=tuple(deadlines),
                    premium_kwh=premium_kwh,
                    premium_price_threshold=self._controller.max_price_threshold,
                    slot_ceilings=slot_ceilings,
                    required_from_deadlines=size_from_deadlines,
                    import_value_efficiency=(
                        effective_round_trip_efficiency(self._controller)[0]
                        if value_deadlines
                        else None
                    ),
                    import_value_margin=(
                        margin if value_deadlines else 0.0
                    ),
                    # The optimizer holds whenever the plan costs less (#888).
                    hold_allowed=value_deadlines,
                    # The optimizer chooses which surplus to export (step 6).
                    # Only with export prices: valued at 0 the plan never
                    # exports and the module (import curve) must keep deciding.
                    export_choice_allowed=bool(
                        value_deadlines and export_prices and self._surplus_hold_enabled()
                    ),
                    export_choice_min_saving=max(0.0, float(
                        getattr(self._controller, "surplus_hold_min_saving", 0.0) or 0.0
                    )),
                    # The optimizer sells ("surplus + arbitrage", step 7).
                    sell_allowed=bool(value_deadlines and battery_export_prices),
                    sell_power_kw=max(0.0, float(
                        getattr(self._controller, "high_price_discharge_max_power_w", 0.0) or 0.0
                    )) / 1000.0,
                    battery_export_prices=battery_export_prices,
                    # Solar Charge Delay (step 8, D9): the plan delays the sun.
                    solar_delay_margin_h=(
                        float(getattr(self._controller, "_delay_safety_margin_h", 0.0) or 0.0)
                        if value_deadlines and self._solar_delay_planned()
                        else None
                    ),
                    solar_delay_setpoint_pct=(
                        float(self._controller._delay_soc_setpoint)
                        if value_deadlines
                        and self._solar_delay_planned()
                        and getattr(self._controller, "_delay_soc_setpoint_enabled", False)
                        else None
                    ),
                    solar_delay_deadband_kwh=float(
                        getattr(self._controller, "_charge_delay_balance_deadband_kwh", 0.5) or 0.0
                    ),
                    solar_delay_closed_until=(
                        (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                        if getattr(self._controller, "_dp_solar_delay_closed_date", None) == now.date()
                        else None
                    ),
                    # A weekly full charge fills the gap to 100%; the load
                    # the grid carries meanwhile does not shrink that gap.
                    # A held Time Slot window already left its load out.
                    grid_carries_load_while_charging=not (
                        callable(weekly_pending) and weekly_pending()
                    ) and window_load_on_grid is None,
                    # The runtime regulates import incl. the house load to this
                    # ceiling, so a slot stores less while the house draws.
                    grid_ceiling_kw=self._contracted_charge_ceiling() / 1000.0,
                    # The 2.0.0 optimizer's inputs (the allocator ignores them).
                    fleet_capacity_kwh=capacity_sum if capacity_sum > 0 else None,
                    fleet_soc_pct=(
                        sum(
                            float(c.data.get("battery_total_energy", 0) or 0)
                            * float(c.data.get("battery_soc", 0) or 0)
                            for c in eligible
                        ) / capacity_sum
                        if capacity_sum > 0
                        else None
                    ),
                    discharge_kw=(
                        None if discharge_limit_w is None else discharge_limit_w / 1000.0
                    ),
                    export_prices=export_prices,
                    negative_price_charging=self._negative_price_feature_enabled(),
                    floor_kwh=floor_kwh,
                    floor_until=floor_until if floor_kwh > 0 else None,
                    price_curve=None if price_curve is None else tuple(price_curve),
                    room_threshold=(
                        float(getattr(self._controller, "negative_injection_threshold", 0.0) or 0.0)
                        if room_on
                        else None
                    ),
                    room_power_kw=room_kw,
                    room_floor_kwh=room_floor,
                    room_export_prices=room_prices,
                    full_by=full_by,
                    full_headroom_kwh=full_headroom,
                    skipped_batteries=skipped_batteries,
                    done_headroom_kwh=(
                        sum(
                            max(0.0, min(100.0, float(c.max_soc))
                                - float(c.data.get("battery_soc", 0) or 0))
                            / 100.0 * float(c.data.get("battery_total_energy", 0) or 0)
                            for c in eligible
                        )
                        if full_by is not None
                        else None
                    ),
                    charge_curve=weekly_charge_curve(tails),
                    full_by_power_kw=(
                        min(self._contracted_charge_ceiling(), sum(t[2] for t in tails)) / 1000.0
                        if tails
                        else None
                    ),
                    # A slot charging now goes on without the optimizer's
                    # start cost (a re-plan would otherwise cut it).
                    charging_now=bool(
                        getattr(self._controller, "_current_price_slot_active", False)
                        and getattr(self._controller, "grid_charging_active", False)
                    ),
                    # Likewise a battery the plan holds now (its hold start
                    # cost): the last control cycle's block, since every
                    # evaluation starts by dropping the plan's holds.
                    # A weekly charge's hold is the weekly blocker, not the
                    # reserve's: without it every re-plan paid the start
                    # again to go on holding.
                    holding_now=bool(
                        (getattr(self._controller, "_plan_hold_status", None) or {})
                        .get("held_batteries")
                        or any(
                            ((blockers.get("weekly_refill_hold") or {}).get("details") or {})
                            .get("origin") == "plan"
                            for blockers in (
                                getattr(self._controller, "_global_discharge_blockers", None) or {},
                                *(getattr(
                                    self._controller, "_battery_discharge_blockers", None
                                ) or {}).values(),
                            )
                        )
                    ),
                    # Read from the last plan, not from a flag a control
                    # cycle could set again once a charge has used the start;
                    # after a restart there is none and the charge pays its own.
                    hold_start_unused=any(
                        _in_frame_of(s.start, now) <= now < _in_frame_of(s.end, now)
                        for s in getattr(self._controller, "_dp_plan_paid_holds", None) or ()
                    ),
                )
            )
            plan = evaluation.plan
            # The sun (without the safety margin) and the house before the
            # battery-idle masks and the discharge cap, as (solar, house) by
            # interval start: what the panel draws. ``plan.intervals`` carry
            # the battery's drain; ``shown_intervals`` are those intervals
            # with the unmargined sun, for the panel's own simulation.
            plan.house_forecast = {
                start: (shown_solar[index], consumption[index])
                for index, (start, _end) in enumerate(boundaries)
            }
            plan.shown_intervals = tuple(shown_intervals)
            live_floor = getattr(self._controller, "_time_slot_floor_kwh", None)
            plan.window_keeps = time_slot_window_keeps(
                intervals,
                plan.allocations,
                windows,
                usable_kwh=usable,
                capacity_kwh=usable + headroom,
                now=now,
                horizon_of=self.time_slot_control_horizon,
                # The control's floor is stored energy; the panel reserves
                # usable energy, above the batteries' minimum.
                active_keep_kwh=(
                    None
                    if live_floor is None
                    else max(
                        0.0,
                        float(live_floor) - (self._fleet_stored_kwh() - usable),
                    )
                ),
            )
            if not diagnostic_only:
                # What the published projection starts from and is capped at.
                plan.projection_inputs = (usable, usable + headroom)
                plan.panel_anchor = panel_anchor
                decision_data["planner"] = getattr(plan, "planner", "allocator")
                # The planned loads this control plan reserved: what the
                # trigger, the chart and the notification read; and what they
                # were estimated on, for the trigger to read them again alike.
                self._controller._dp_planned_loads = tuple(planned)
                self._controller._dp_planned_basis = (horizon_end, estimate_slots, surplus)
                # Where house and planned load pass the import cap, for the
                # notification; on the whole house load, which a hold idles.
                self._controller._dp_planned_overruns = tuple(ceiling_overruns(
                    reserve_planned_import(
                        [
                            EnergyInterval(start, end, consumption[index], solar[index])
                            for index, (start, end) in enumerate(boundaries)
                        ],
                        planned,
                    ),
                    self._contracted_charge_ceiling() / 1000.0,
                ))
            if size_from_deadlines and not diagnostic_only:
                # The scalar balance nets later solar against tonight's gap and
                # stops at the room now; publish the need the plan actually found so should_charge,
                # the deficit and the notification agree with the schedule.
                planned = plan.total_required_kwh
                decision_data["planned_grid_charge_kwh"] = planned
                if planned > 1e-6:
                    decision_data["should_charge"] = True
                    decision_data["energy_deficit_kwh"] = max(
                        float(decision_data.get("energy_deficit_kwh", 0.0) or 0.0),
                        planned,
                    )
            diagnostics = evaluation.diagnostics
            decision_data.update({
                "chronological_planning_active": not diagnostic_only,
                # The discharge power the drain projection is capped at, and
                # the house load above it the grid carries instead.
                "battery_discharge_limit_w": (
                    None if discharge_limit_w is None else round(discharge_limit_w)
                ),
                "grid_carried_load_kwh": round(grid_carried_kwh, 3),
                # The charge power the slots are sized with: the fleet's
                # average over the charge, below its sum once a battery fills.
                "battery_charge_power_w": round(power_kw * 1000.0),
                "chronological_source": forecast.source,
                "solar_timeline_source": solar_source,
                "solar_forecast_original_source": solar_input.original_source,
                "solar_forecast_conversion": solar_input.conversion,
                "solar_remaining_raw_kwh": timeline.remaining_raw_kwh,
                # Keep these two meaning what their names say: the margin the
                # user configured, and raw minus that margin. The device claim
                # is published separately so raw - margin - claim reconciles.
                "solar_safety_margin_kwh": timeline.safety_margin_kwh,
                "solar_remaining_effective_kwh": timeline.remaining_effective_kwh,
                "excluded_demand_claim_kwh": excluded_claim_kwh,
                "solar_available_to_battery_kwh": max(
                    0.0, timeline.remaining_effective_kwh - excluded_claim_kwh
                ),
                "solar_timeline_effective_kwh": timeline.timeline_effective_kwh,
                "solar_timeline_energy_error_kwh": timeline.energy_error_kwh,
                "solar_timeline_fallback_reason": timeline.fallback_reason,
                # The panel's notice follows the curve it draws: no margin.
                "solar_shown_fallback_reason": shown_fallback_reason,
                "solar_profile_mature": bool(learned_snapshot and learned_snapshot.mature),
                "solar_profile_days": learned_snapshot.eligible_days if learned_snapshot else 0,
                "solar_profile_coverage_ratio": learned_snapshot.future_coverage_ratio if learned_snapshot else 0.0,
                "solar_profile_generation": learned_snapshot.generation if learned_snapshot else None,
                "solar_shadow_selected_source": timeline.shadow_selected_source,
                # The curtailment model follows the provider's periods too
                # (``_provider_solar_fraction``); only a learned profile
                # still gives the planner a curve it does not share.
                "curtailment_timeline_mismatch": bool(
                    solar_profile_mode == "active"
                    and solar_source not in ("sinusoidal", "provider")
                ),
                "earliest_projected_depletion": (
                    diagnostics.earliest_projected_depletion.isoformat()
                    if diagnostics.earliest_projected_depletion
                    else None
                ),
                "minimum_projected_energy_kwh": round(
                    diagnostics.minimum_projected_energy_kwh, 3
                ),
                "minimum_projected_soc": round(
                    weighted_min_soc
                    + diagnostics.minimum_projected_energy_kwh
                    / total_capacity
                    * 100.0,
                    2,
                )
                if total_capacity > 0
                else None,
                "deadline_required_kwh": round(diagnostics.deadline_required_kwh, 3),
                "flexible_required_kwh": round(diagnostics.flexible_required_kwh, 3),
                "deadline_shortfall_kwh": round(diagnostics.deadline_shortfall_kwh, 3),
                "total_shortfall_kwh": round(diagnostics.total_shortfall_kwh, 3),
                "chronological_plan_reason": diagnostics.reason,
                "cheaper_to_import_kwh": round(diagnostics.cheaper_to_import_kwh, 3),
                "awaiting_prices_kwh": round(
                    getattr(diagnostics, "awaiting_prices_kwh", 0.0), 3
                ),
                "cheapest_rejected_slot": (
                    None
                    if diagnostics.cheapest_rejected is None
                    else {
                        "start": diagnostics.cheapest_rejected[0].isoformat(),
                        "price": diagnostics.cheapest_rejected[1],
                        "ceiling": (
                            None
                            if diagnostics.cheapest_rejected[2] is None
                            else round(diagnostics.cheapest_rejected[2], 4)
                        ),
                    }
                ),
                "energy_deadlines": [
                    {
                        "deadline": item.deadline.isoformat(),
                        "required_kwh": round(item.required_cumulative_kwh, 3),
                        "kind": item.kind,
                    }
                    for item in diagnostics.energy_deadlines
                ],
            })
            # The dashboard's explicit cross-midnight simulation is a view,
            # not a new control decision. Retaining its expanded solar budget
            # would make the next refresh add tomorrow's periods a second time
            # and would leak a multi-day total into predictive diagnostics.
            # A control plan extended past sunrise (#710) is the decision
            # itself: kept, or the 00:05 run, which clears the snapshot, would
            # leave it empty all day once a balance check replaced the decision.
            if persist_diagnostics and (not is_extended_horizon or control_extension):
                self._store_chronological_diagnostics(decision_data)
            self._clear_planner_fallback_issue()
            return plan
        except (AttributeError, IndexError, TypeError, ValueError) as exc:
            if self._planner_fallback_logged:
                _LOGGER.debug(
                    "Dynamic pricing: chronological planning fallback: %s", exc
                )
            else:
                self._planner_fallback_logged = True
                _LOGGER.error(
                    "Dynamic pricing: chronological planning fallback: %s",
                    exc,
                    exc_info=True,
                )
            self._raise_planner_fallback_issue(exc)
            decision_data.update({
                "chronological_planning_active": False,
                "chronological_plan_reason": f"fallback: {exc}",
            })
            return None

    def _planner_fallback_issue_target(self) -> tuple[Any, str] | None:
        """Return ``(hass, issue_id)``, or None for stub controllers."""
        ctrl = self._controller
        hass = getattr(ctrl, "hass", None)
        entry = getattr(ctrl, "config_entry", None)
        entry_id = getattr(entry, "entry_id", None)
        if hass is None or entry_id is None:
            return None
        return hass, f"planner_fallback_{entry_id}"

    def _raise_planner_fallback_issue(self, exc: Exception) -> None:
        """Surface the silent cheapest-hour fallback in Repairs (idempotent)."""
        target = self._planner_fallback_issue_target()
        if target is None or self._planner_fallback_issue_created:
            return
        hass, issue_id = target
        self._planner_fallback_issue_created = True
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key="planner_fallback",
            translation_placeholders={
                "error": f"{type(exc).__name__}: {exc}"[:200],
            },
        )

    def _clear_planner_fallback_issue(self) -> None:
        """Delete the fallback issue once the planner works again."""
        if not self._planner_fallback_issue_created:
            return
        target = self._planner_fallback_issue_target()
        if target is None:
            return
        self._planner_fallback_issue_created = False
        ir.async_delete_issue(target[0], DOMAIN, target[1])

    def _time_slot_price_slots(self, now: datetime) -> list[PriceSlot]:
        """Materialize today's configured predictive windows as price slots.

        Time Slot has no price ranking, so every window receives the same
        synthetic price. Splitting overnight windows at midnight keeps the
        energy horizon strict while retaining the currently active portion.
        """
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        horizon_end = midnight + timedelta(days=1)
        return self._time_slot_price_slots_for_horizon(now, horizon_end)

    def _time_slot_price_slots_for_horizon(
        self,
        now: datetime,
        horizon_end: datetime,
    ) -> list[PriceSlot]:
        """Materialize configured Time Slot windows within a preview horizon.

        This is for diagnostic/dashboard projections only.  Runtime control
        must continue to call :meth:`_time_slot_price_slots`, whose horizon is
        strictly the current local day.  Each calendar date is evaluated with
        the same ``days`` semantics as the existing helper, so an overnight
        window is represented by its two local-day portions.
        """
        if horizon_end.tzinfo is None and now.tzinfo is not None:
            horizon_end = horizon_end.replace(tzinfo=now.tzinfo)
        elif now.tzinfo is None and horizon_end.tzinfo is not None:
            horizon_end = horizon_end.replace(tzinfo=None)
        elif now.tzinfo is not None:
            horizon_end = horizon_end.astimezone(now.tzinfo)
        if horizon_end <= now:
            return []

        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        result: list[PriceSlot] = []
        current_day = midnight
        while current_day < horizon_end:
            day_name = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][
                current_day.weekday()
            ]
            next_midnight = current_day + timedelta(days=1)
            for configured in getattr(self._controller, "charging_time_slots", []):
                if not isinstance(configured, dict):
                    continue
                if configured.get("enabled", True) is False:
                    continue
                # A window with no days selected never opens: the controller
                # (``_active_charging_slot``) and the consumption profile read
                # it that way. Treating it as every day booked charge in a
                # window that would never run.
                days = configured.get("days", []) or []
                if day_name not in days:
                    continue
                try:
                    # HA's TimeSelector stores "HH:MM:SS"; fromisoformat takes
                    # both. "%H:%M" rejected every configured window, so this
                    # mode never got a chronological plan at all (#447).
                    start_time = dt_time.fromisoformat(str(configured["start_time"]))
                    end_time = dt_time.fromisoformat(str(configured["end_time"]))
                except (KeyError, TypeError, ValueError):
                    continue
                start = datetime.combine(
                    current_day.date(), start_time, tzinfo=now.tzinfo
                )
                end = datetime.combine(
                    current_day.date(), end_time, tzinfo=now.tzinfo
                )
                pieces = (
                    [(start, end)]
                    if start_time <= end_time
                    else [(current_day, end), (start, next_midnight)]
                )
                result.extend(
                    PriceSlot(piece_start, min(piece_end, horizon_end), 0.0)
                    for piece_start, piece_end in pieces
                    if piece_end > now
                    and piece_start < horizon_end
                    and piece_end > piece_start
                )
            current_day = next_midnight
        return sorted(set(result), key=lambda slot: (slot.start, slot.end))

    @staticmethod
    def _record_deferred_grid_charge(
        decision_data: dict[str, Any],
        full_plan: ChronologicalPlan | None,
        plan: ChronologicalPlan | None,
    ) -> None:
        """Publish the energy the extended plan put in tomorrow's slots.

        The planned total spans the extended horizon while the overview lists
        only the executable slots; this is the difference, so they add up.
        """
        def total(item: ChronologicalPlan | None) -> float:
            return sum(
                allocation.planned_battery_kwh
                for allocation in (getattr(item, "allocations", None) or [])
            )

        decision_data["deferred_grid_charge_kwh"] = max(
            0.0, total(full_plan) - total(plan)
        )

    @staticmethod
    def _plan_within(
        plan: ChronologicalPlan | None, slots: Sequence[PriceSlot]
    ) -> ChronologicalPlan | None:
        """Drop allocations outside ``slots``: the part of an extended plan
        that is not executable yet and is re-planned at the next 00:05 run."""
        if plan is None:
            return None
        allowed = set(slots)
        kept = [item for item in plan.allocations if item.slot in allowed]
        if len(kept) == len(plan.allocations):
            return plan
        trimmed = replace(plan, allocations=kept)
        trimmed.projection_inputs = getattr(plan, "projection_inputs", None)
        trimmed.panel_anchor = getattr(plan, "panel_anchor", None)
        # What the panel draws from; ``replace`` copies the fields only.
        for name in ("house_forecast", "shown_intervals", "window_keeps"):
            if hasattr(plan, name):
                setattr(trimmed, name, getattr(plan, name))
        return trimmed

    def _apply_time_slot_chronological_plan(
        self,
        decision_data: dict[str, Any],
        *,
        now: datetime,
    ) -> dict[str, Any]:
        """Apply the active configured-window quota to a Time Slot decision."""
        controller = self._controller
        controller._active_time_slot_quota_kwh = None
        controller._time_slot_floor_kwh = None
        controller._time_slot_floor_weekly = False
        # The balance and the plan size the same horizon (#611).
        horizon_end, from_next_window = self._time_slot_horizon_end(now)
        if from_next_window:
            candidates = self._time_slot_price_slots_for_horizon(now, horizon_end)
        else:
            candidates = self._time_slot_price_slots(now)
        if not candidates:
            return decision_data
        plan = self._build_chronological_plan(
            now=now,
            slots=candidates,
            decision_data=decision_data,
            price_ceiling=None,
            horizon_end=horizon_end if from_next_window else None,
        )
        if plan is None:
            return decision_data

        controller._time_slot_chronological_plan = plan
        quota = sum(
            allocation.planned_battery_kwh
            for allocation in plan.allocations
            if allocation.slot.start <= now < allocation.slot.end
        )
        if any(slot.start <= now < slot.end for slot in candidates):
            # Stored energy the window must end with. A window that charges
            # holds at its target: discharging it again inside the same cheap
            # window only loses the round trip, on a weekly day too (#1006).
            # One that does not charge may spend what the plan's lowest point
            # (no grid) leaves spare.
            weekly_fn = getattr(controller, "_weekly_full_charge_pending", None)
            controller._time_slot_floor_weekly = bool(callable(weekly_fn) and weekly_fn())
            stored = self._fleet_stored_kwh()
            controller._time_slot_floor_kwh = (
                stored + quota
                if quota > 1e-6
                else stored - max(0.0, plan.minimum_projected_energy_kwh)
            )
            decision_data["time_slot_floor_kwh"] = round(
                controller._time_slot_floor_kwh, 3
            )
        aggregate_should_charge = bool(decision_data.get("should_charge", False))
        decision_data["aggregate_should_charge"] = aggregate_should_charge
        decision_data["time_slot_chronological_active"] = True
        decision_data["active_slot_energy_target_kwh"] = round(quota, 3)
        decision_data["should_charge"] = quota > 1e-6
        if quota > 1e-6:
            controller._active_time_slot_quota_kwh = quota
        elif aggregate_should_charge:
            decision_data["chronological_deferred"] = True
            decision_data["reason"] = (
                "Energy is assigned to another configured window or cannot be "
                "delivered before its deadline"
            )
        return decision_data

    async def _ensure_time_slot_chronological_preview(
        self, *, now: datetime
    ) -> None:
        """Build today's Time Slot balance and any remaining-window plan."""
        controller = self._controller
        if getattr(controller, "_time_slot_chronological_preview_date", None) == now.date():
            return
        evaluation_start = now.replace(
            hour=0, minute=5, second=0, microsecond=0
        )
        # The balance diagnostics remain useful after the final configured
        # window.  In particular, an integration reload must not leave the
        # predictive status entity with only timeline fields and ``unknown``
        # SOC/consumption/deficit attributes until tomorrow.  The planner below
        # already treats an empty candidate list as a balance-only evaluation.
        if now < evaluation_start:
            return
        forecast_configured = bool(
            get_configured_solar_forecast_sensor(controller, "remaining")
            or get_configured_solar_forecast_sensor(controller, "today")
        )
        if (
            forecast_configured
            and read_solar_forecast_kwh(self._hass, controller) is None
        ):
            return
        decision_data = await self._current_horizon_grid_charging_decision()
        decision_data = self._apply_time_slot_chronological_plan(
            decision_data,
            now=now,
        )
        controller._last_decision_data = decision_data
        controller._time_slot_chronological_preview_date = now.date()
        if float(decision_data.get("deadline_shortfall_kwh", 0.0) or 0.0) > 0:
            await self._send_predictive_charging_notification(
                decision_data=decision_data
            )

    def plan_times(self) -> tuple[frozenset, ...]:
        """When, from now on, the plan charges, holds, exports, sells and makes
        room: equal before and after a re-evaluation = no new plan. Without the
        kWh, which move a little with every SOC reading."""
        controller = self._controller
        now = self._now()
        quarters = getattr(controller, "_dp_plan_quarters", None)
        schedule = getattr(controller, "_dynamic_pricing_schedule", None)
        if quarters is not None:
            charges = [end for _start, end, kind, *_ in quarters if kind == "charge"]
        elif schedule is not None and schedule.charging_needed:
            charges = [slot.end for slot in schedule.selected_slots]
        else:
            charges = []
        orders = (
            getattr(controller, "_dp_plan_holds", None),
            getattr(controller, "_dp_plan_weekly_holds", None),
            getattr(controller, "_dp_plan_exports", None),
            getattr(controller, "_dp_plan_sales", None),
            getattr(self._plan_room(), "orders", None),
        )
        return tuple(
            frozenset(end for end in ends if _in_frame_of(end, now) > now)
            for ends in (charges, *([slot.end for slot in slots or ()] for slots in orders))
        )

    async def evaluate_dynamic_pricing_now(
        self,
        *,
        horizon: DynamicPricingEvaluationHorizon,
        extended_horizon: bool = False,
        reason: str | None = None,
    ) -> None:
        """Rebuild the calendar from outside the control cycle.

        The 00:05 timer, the startup task, the re-evaluate button and the
        feature switches used to call the evaluation without the control lock,
        so it could interleave with a control cycle reading the schedule it
        was replacing. Take the control lock first; a cycle that finds it held
        skips, as it does for any other locked operation.
        """
        if reason:
            _LOGGER.info("Dynamic pricing: %s — re-evaluating", reason)
        lock = getattr(self._controller, "_control_lock", None)
        if lock is None:
            await self._evaluate_dynamic_pricing(
                horizon=horizon, extended_horizon=extended_horizon
            )
            return
        async with lock:
            await self._evaluate_dynamic_pricing(
                horizon=horizon, extended_horizon=extended_horizon
            )

    async def _evaluate_dynamic_pricing(
        self,
        *,
        horizon: DynamicPricingEvaluationHorizon,
        extended_horizon: bool = False,
    ) -> None:
        """Serialize evaluations: one awaits the previous one's end.

        An evaluation awaits service refreshes, recorder reads and
        notifications, so a second one (e.g. a SOC-drop retry inside the cycle
        while a switch-triggered one runs) could interleave with it and the
        last writer won the schedule. Never hold this lock while waiting for
        the control lock.
        """
        lock = self.__dict__.get("_dp_eval_lock")
        if lock is None:
            lock = self.__dict__["_dp_eval_lock"] = asyncio.Lock()
        async with lock:
            await self._evaluate_dynamic_pricing_unlocked(
                horizon=horizon, extended_horizon=extended_horizon
            )

    async def _evaluate_dynamic_pricing_unlocked(
        self,
        *,
        horizon: DynamicPricingEvaluationHorizon,
        extended_horizon: bool = False,
    ) -> None:
        """Build a dynamic-pricing calendar for an explicit energy horizon.

        ``DAILY`` is reserved for the scheduled 00:05 evaluation. All later
        reconstructions pass ``REMAINING`` so the balance uses only consumption
        and solar still expected through the shared energy horizon.
        """
        if not isinstance(horizon, DynamicPricingEvaluationHorizon):
            raise ValueError("Dynamic pricing evaluation requires an explicit horizon")

        # Marked before the branches below: whichever path this evaluation takes,
        # the absorption plan was derived from the inputs it is about to replace.
        self._clear_plan_orders()
        self._mark_surplus_hold_stale(f"dp_evaluation_{horizon.value}")

        now = self._now()
        today = now.date()

        # Any evaluation that already sees tomorrow's prices (a rolling-window
        # provider at the 00:05 DAILY, or a later rebuild) has nothing left for
        # the publication trigger to add, so disarm it for today.
        if self._prices_reach_beyond_today(now):
            self._controller._dp_price_publication_reeval_date = today

        # A new full-day evaluation starts a fresh diagnostic snapshot.  Later
        # balance-only re-evaluations intentionally leave it intact.
        if horizon is DynamicPricingEvaluationHorizon.DAILY:
            self._controller._last_chronological_diagnostics = None

        # A day that never completed an evaluation leaves the retry counter
        # behind: the midnight reset in the control handler is gated on an
        # evaluated date. Clear it on the scheduled run so a stale count cannot
        # disable this morning's ladder.
        if (
            horizon is DynamicPricingEvaluationHorizon.DAILY
            and self._controller._dynamic_pricing_evaluated_date != today
        ):
            self._controller._dp_eval_retry_count = 0

        # A configured forecast sensor that reads zero minutes after midnight is
        # a provider that has not published the new day yet, not a day without
        # sun. Planning on it books a full day of grid charging the sun would
        # have covered, and nothing later in the day can withdraw those slots.
        # Reuse the price-data retry ladder instead: leave the evaluated date
        # unset so the control loop comes back every 15 minutes.
        #
        # Gated on the hour rather than on the DAILY horizon: the ladder itself
        # re-invokes this method with REMAINING, so a horizon test would defer
        # exactly once and then plan on the same zero. Every other REMAINING
        # caller runs against a day that already has a plan, and a manual
        # rebuild outside the first hour is never held back.
        if (
            now.hour == 0
            and self._controller._dynamic_pricing_evaluated_date != today
            and self._controller._dp_eval_retry_count < SOLAR_FORECAST_DAILY_RETRY_LIMIT
            and get_configured_solar_forecast_sensor(self._controller, "remaining")
        ):
            reading = self._read_remaining_solar_reading(now)
            # Only a reported zero is evidence of an unpublished provider day.
            # An unavailable sensor reads as None here and must not hold the
            # day: that zero is a planning input, not a measurement.
            if reading is not None and reading <= 0.0:
                self._controller._dp_eval_retry_count += 1
                self._controller._dp_eval_retry_at = now
                _LOGGER.warning(
                    "Dynamic pricing: solar forecast still reads zero at %s (attempt %d/%d)",
                    now.strftime("%H:%M"),
                    self._controller._dp_eval_retry_count,
                    SOLAR_FORECAST_DAILY_RETRY_LIMIT,
                )
                return

        _LOGGER.info(
            "Dynamic pricing: running %s-horizon evaluation at %s",
            horizon.value,
            now.strftime("%H:%M"),
        )

        # Cleared up front: the early returns below can still send a notification,
        # and a ceiling from a previous evaluation must not be reported as today's.
        self._controller._dp_arbitrage_ceiling = None
        self._controller._dp_eval_projection = None
        self._controller._dp_eval_rows = None  # the panel draws them
        self._controller._dp_planned_loads = ()  # and the planned loads it reserved
        self._controller._dp_planned_basis = None
        self._controller._dp_planned_overruns = ()
        # A failed or interrupted reevaluation must never leave yesterday's
        # negative setpoint/block active.  The new plan is rebuilt below.
        if self._smart_predischarge_enabled():
            self.clear_curtailment_runtime("reevaluation")

        # Ensure service-based provider slots are current before evaluating.
        await self._maybe_refresh_service_prices(force=True)
        self._solar_off_cache = None  # this plan's prices, not last minute's

        planning_end = None
        # Step 1: Energy balance.  The full-day forecast is valid only for the
        # scheduled 00:05 run.  Any later reconstruction starts from the live
        # remainder, including already-produced solar.
        if (
            horizon is DynamicPricingEvaluationHorizon.DAILY
            and not get_configured_solar_forecast_sensor(
                self._controller, "remaining"
            )
        ):
            decision_data = await self._controller._should_activate_grid_charging()
            decision_data["planning_horizon_reason"] = "daily_evaluation"
        else:
            # Tomorrow's prices known (and plannable): look past the sunrise
            # (#710). The 00:05 run too: a feed that already holds tomorrow
            # then (a fixed-tariff template) planned it to midnight, and the
            # first re-plan, on the extended horizon, dropped a slot mid-charge.
            planning_end = self._extended_planning_end(now)
            decision_data = await self._evaluate_remaining_grid_charging(
                now=now, **({"horizon_end": planning_end} if planning_end else {})
            )
            decision_data["planning_horizon_reason"] = getattr(
                self, "planning_horizon_reason", None
            )
        self._controller._dp_planning_end = planning_end

        # Keep the first full-day forecast separate from the live remaining
        # horizon used by later reevaluations. With a configured remaining-today
        # sensor, its value at 00:05 is the full-day forecast; the legacy today
        # path already returns that same full-day quantity.
        #
        # A deferred day (late prices, or a forecast that still read zero) is
        # replanned by the retry ladder with REMAINING, so the DAILY test alone
        # would leave the reference unset for the whole day. Within the first
        # hour nothing has been produced yet, which makes the remaining figure
        # the full-day figure; the capture itself only ever keeps the first
        # value of the day.
        #
        # remaining_solar_kwh, not solar_forecast_kwh: a rebuild planned past
        # midnight (#710) balances today + tomorrow's sun, and storing that
        # sum showed 14.62 kWh for a 5.48 kWh day. Without a remaining sensor
        # the DAILY path has no such key; _should_activate_grid_charging
        # already captured its full-day figure there.
        if horizon is DynamicPricingEvaluationHorizon.DAILY or now.hour == 0:
            tracker = getattr(self._controller, "_consumption_tracker", None)
            capture = getattr(tracker, "capture_daily_solar_forecast", None)
            if callable(capture):
                capture(decision_data.get("remaining_solar_kwh"))
        self._controller._last_decision_data = decision_data
        # Reference SOC for the SOC-drop re-evaluation (#411): this is read before
        # the overnight discharge, so a battery that drains far below it must be
        # able to re-plan upward in time for the cheap midday slots.
        self._controller._dp_last_eval_soc = decision_data.get("avg_soc")
        # Same debounce for the excluded-device claim (#341): the next claim
        # trigger is measured against the reading this plan was built on.
        self._refresh_excluded_demand_reference()
        self._refresh_solar_forecast_reference(now)
        deficit_charging_needed = bool(decision_data["should_charge"])

        # Step 2: Parse price data (always, even without deficit — for diagnostics)
        horizon_end = self.energy_horizon_end(now)
        price_horizon = (
            max(horizon_end, now + timedelta(hours=12))
            if extended_horizon
            else horizon_end
        )
        slots = self._parse_price_data(horizon_end=price_horizon)
        # The planner sees the extended slots (#710); everything that executes
        # or reports works on ``slots`` (the control horizon).
        plan_slots = (
            self._parse_price_data(
                horizon_end=max(planning_end, price_horizon), quiet=True
            )
            if planning_end
            else slots
        )
        if slots:
            # The whole local day, elapsed hours included: the reference must
            # not move with the hour of the evaluation (#569). A feed that no
            # longer holds the start of today keeps the remaining slots.
            day_average = self._whole_day_average_price(now)
            self._controller._dp_daily_avg_price = (
                day_average
                if day_average is not None
                else sum(s.price for s in slots) / len(slots)
            )
            _LOGGER.debug(
                "Dynamic pricing: daily average price %.4f (%s)",
                self._controller._dp_daily_avg_price,
                "whole day" if day_average is not None else f"{len(slots)} remaining slots",
            )
        if not slots:
            # Price data is not required to calculate the projected solar and
            # depletion diagnostics.  Preserve those diagnostics even when the
            # evaluation has no executable calendar to build.
            self._build_chronological_plan(
                now=now,
                slots=[],
                decision_data=decision_data,
                price_ceiling=None,
                diagnostic_only=True,
            )
            self._build_curtailment_plan([], [], now=now)
            opportunity_pending = bool(
                self._negative_price_feature_enabled()
                and self._opportunistic_target_pending()
            )
            if not deficit_charging_needed and not opportunity_pending:
                # No deficit + no price data: nothing to evaluate
                self._controller._dp_last_eval_at = dt_util.as_local(now)
                self._controller._dynamic_pricing_schedule = None
                self._controller._dynamic_pricing_evaluated_date = today
                self._controller._dp_eval_retry_count = 0
                _LOGGER.info("Dynamic pricing: no charging needed and no price data available")
                await self._send_dynamic_pricing_notification(decision_data=decision_data, schedule=None)
                return
            # A deficit or pending opportunistic target needs prices: retry.
            # The control loop retries every 15 min in the first hour, then
            # every 30 min for the rest of the day (a provider can publish
            # well after 01:00).
            self._controller._dp_eval_retry_count += 1
            self._controller._dp_eval_retry_at = now
            (_LOGGER.warning if self._controller._dp_eval_retry_count <= 4 else _LOGGER.debug)(
                "Dynamic pricing: no price data available at %s (attempt %d); "
                "retrying later today",
                now.strftime("%H:%M"),
                self._controller._dp_eval_retry_count,
            )
            return

        self._controller._dp_last_eval_at = dt_util.as_local(now)

        # Step 3: Build the two independent candidate calendars.  Deficit
        # selection keeps the established price ceiling/arbitrage behaviour.
        # Opportunistic selection only considers strictly negative import prices
        # and always takes the most-negative individual intervals first.
        deficit_kwh = decision_data["energy_deficit_kwh"]
        if deficit_charging_needed:
            planned_charge_kwh = decision_data.get("planned_grid_charge_kwh", deficit_kwh)
            deficit_hours_needed = calculations.calculate_charging_hours_needed(
                planned_charge_kwh,
                self._contracted_charge_ceiling(),
                self._planning_charge_capacity(),
            )
        else:
            # No deficit — use daily consumption as reference so the number of
            # selected hours is meaningful (same basis the algorithm uses to decide)
            deficit_hours_needed = calculations.calculate_charging_hours_needed(
                decision_data["avg_consumption_kwh"], self._contracted_charge_ceiling(), self._planning_charge_capacity()
            )
        # One instant, one computation. `ceiling` (static) and `slot_ceilings`
        # (per-slot arbitrage, #649) are what actually filter; `arb_ceiling`
        # (highest per-slot value) is kept only so the notification can name
        # the cause.
        eval_now = self._now()
        ceiling = self._controller.max_price_threshold
        slot_ceilings, arb_ceiling = calculations.effective_charge_ceilings(
            plan_slots,
            ceiling,
            self._controller.min_arbitrage_margin,
            effective_round_trip_efficiency(self._controller)[0],
            now=eval_now,
        )
        self._controller._dp_arbitrage_ceiling = arb_ceiling
        # Do not add the legacy informational cheap-hour calendar to an active
        # opportunity-only schedule: those slots are not a deficit and must not
        # make the calendar look combined or become executable by accident.
        negative_price_energy_kwh = (
            self._negative_price_energy_needed_kwh()
            if self._negative_price_feature_enabled()
            else 0.0
        )

        chronological_plan = None
        floor_enabled = getattr(
            self._controller, "_predictive_min_soc_floor_enabled", False
        )
        # The plan always decides: the scalar balance nets later solar (today's
        # or tomorrow's) against tonight's gap, so a "sufficient" balance
        # vetoed a plan that books a cheap top-up before the sun.
        chronological_plan = await self._async_build_dp_plan(
            now=eval_now,
            slots=plan_slots,
            decision_data=decision_data,
            price_ceiling=ceiling,
            slot_ceilings=slot_ceilings,
            planning_end=planning_end,
        )
        # After the plan: the planned loads (evcc) it reserved in the negative
        # hours take their share of the import cap.
        negative_slots = [
            slot for slot in slots if math.isfinite(slot.price) and slot.price < 0.0
        ]
        negative_price_hours_needed = calculations.calculate_exact_charging_hours_needed(
            negative_price_energy_kwh,
            self._ceiling_left_w((slot.start, slot.end) for slot in negative_slots),
            self._planning_charge_capacity(),
        )
        negative_price_selected = calculations.select_cheapest_slots_by_duration(
            negative_slots,
            negative_price_hours_needed,
            None,
            now=eval_now,
        )
        opportunity_selected = bool(negative_price_selected)
        self._publish_plan_holds(chronological_plan, decision_data)
        if planning_end:
            full_plan = chronological_plan
            chronological_plan = self._plan_within(full_plan, slots)
            self._record_deferred_grid_charge(
                decision_data, full_plan, chronological_plan
            )
            # All the energy sits in tomorrow's slots: nothing to charge
            # now, and the notification must not call that "no slots".
            decision_data["deferred_to_next_day"] = bool(
                full_plan is not None
                and full_plan.allocations
                and not chronological_plan.allocations
            )
        if not decision_data.get("should_charge", False) and not (
            deficit_charging_needed or floor_enabled
        ):
            # Nothing needed: keep the informational calendar below, with
            # the existing no-charge semantics.
            chronological_plan = None
            self._build_chronological_plan(
                now=eval_now,
                slots=plan_slots,
                decision_data=decision_data,
                price_ceiling=ceiling,
                diagnostic_only=True,
                slot_ceilings=slot_ceilings,
                planning_end=planning_end,
            )
        if decision_data.get("planner") == "optimizer":
            # The optimizer decides the negative-price charge too (switch on:
            # what pays; off: a negative price counts as 0, D3). The separate
            # opportunistic calendar would book slots it did not plan.
            negative_price_selected = []
            opportunity_selected = False
        deficit_charging_needed = bool(decision_data.get("should_charge", False))
        if deficit_charging_needed and chronological_plan is not None:
            deficit_kwh = float(
                decision_data.get("energy_deficit_kwh", deficit_kwh) or 0.0
            )
            deficit_hours_needed = calculations.calculate_exact_charging_hours_needed(
                chronological_plan.total_required_kwh,
                self._contracted_charge_ceiling(),
                self._planning_charge_capacity(),
            )
        weekly_pending = getattr(self._controller, "_weekly_full_charge_pending", None)
        if (
            deficit_charging_needed
            and chronological_plan is None
            and not (callable(weekly_pending) and weekly_pending())
        ):
            # No consumption profile, so no plan trims the load the grid
            # carries while the slots charge (#785). ponytail: the night load
            # is taken as the daily average / 24; the profile replaces this.
            night_load_kw = (
                float(decision_data.get("avg_consumption_kwh", 0.0) or 0.0) / 24.0
            )
            # Nor the load above the discharge power, which the battery never
            # covers: net it from the scalar total at the average rate.
            netted_kwh = self._net_scalar_grid_carried_load(
                decision_data, now=eval_now, fallback_kwh=deficit_kwh
            )
            deficit_charging_needed = bool(decision_data.get("should_charge", False))
            limit_w = self._fleet_discharge_limit_w(self._planning_coordinators())
            planned = calculations.net_of_load_carried_by_grid(
                netted_kwh,
                min(
                    self._contracted_charge_ceiling(),
                    self._planning_charge_capacity(),
                ) / 1000.0,
                # Only the drain the battery would have covered is avoided.
                night_load_kw
                if limit_w is None
                else min(night_load_kw, limit_w / 1000.0),
            )
            decision_data["planned_grid_charge_kwh"] = planned
            deficit_hours_needed = calculations.calculate_charging_hours_needed(
                planned,
                self._contracted_charge_ceiling(),
                self._planning_charge_capacity(),
            )
        if chronological_plan is not None:
            deficit_selected = [allocation.slot for allocation in chronological_plan.allocations]
        elif deficit_charging_needed or not opportunity_selected:
            deficit_selected = calculations.select_cheapest_hours(
                slots, deficit_hours_needed, ceiling, now=eval_now,
                slot_ceilings=slot_ceilings,
            )
        else:
            deficit_selected = []

        # The previous allocator's add-on for a pending weekly charge: the
        # optimizer plans the 100 % itself (step 4), so its reservation, the
        # slots put back around a risk and their cost estimate are skipped.
        weekly_reserve_kwh = (
            0.0
            if decision_data.get("planner") == "optimizer"
            else float(decision_data.get("weekly_reserve_kwh", 0.0) or 0.0)
        )
        try:
            weekly_reserve_not_before = datetime.fromisoformat(
                decision_data.get("weekly_reserve_not_before", "")
            )
        except (TypeError, ValueError):
            weekly_reserve_not_before = None
        try:
            weekly_reserve_not_after = datetime.fromisoformat(
                decision_data.get("weekly_reserve_not_after", "")
            )
        except (TypeError, ValueError):
            weekly_reserve_not_after = None
        weekly_selected: list[PriceSlot] = []
        weekly_only = False

        def _extend_with_weekly(base: list[PriceSlot]) -> list[PriceSlot]:
            if weekly_only:
                # Without a deficit, this is the informational cheap-hour
                # calendar.  Arming it would book the pre-dawn slots #489
                # exists to avoid.
                return list(weekly_selected)
            return base + [slot for slot in weekly_selected if slot not in base]

        if weekly_reserve_kwh > 0.0 and weekly_reserve_not_before is not None:
            # After the target day's sun, through the night after it: the run
            # ends at that sunrise, so a slot past it charges nothing to 100%.
            post_solar = [
                slot for slot in slots
                if slot.start >= weekly_reserve_not_before
                and (
                    weekly_reserve_not_after is None
                    or slot.end <= weekly_reserve_not_after
                )
            ]
            weekly_hours_needed = self._weekly_charge_hours_needed(weekly_reserve_kwh, post_solar)
            # ponytail: the price ceiling was computed from the pre-reservation
            # deficit_hours_needed and is deliberately not recomputed here.
            # A full charge is maintenance, not arbitrage: the arbitrage gate
            # would reject every slot on a day without spread and the run
            # would never charge, so only the user's static ceiling applies.
            weekly_selected = calculations.select_cheapest_hours(
                post_solar,
                weekly_hours_needed,
                ceiling,
                now=eval_now,
            )
            if weekly_selected:
                weekly_only = not deficit_charging_needed
                deficit_selected = _extend_with_weekly(deficit_selected)
                if weekly_only:
                    deficit_hours_needed = weekly_hours_needed
                    deficit_kwh = max(deficit_kwh, weekly_reserve_kwh)
                deficit_charging_needed = True
                first_weekly_slot = min(weekly_selected, key=lambda slot: slot.start)
                _LOGGER.info(
                    "Dynamic pricing: weekly reservation %.2f kWh (%.1f h) placed from %s at %.4f",
                    weekly_reserve_kwh,
                    weekly_hours_needed,
                    first_weekly_slot.start,
                    first_weekly_slot.price,
                )
            else:
                _LOGGER.warning(
                    "Dynamic pricing: weekly reservation %.2f kWh could not be placed after %s (no slots below ceiling)",
                    weekly_reserve_kwh,
                    weekly_reserve_not_before,
                )

        def _combine_selected() -> tuple[list[PriceSlot], dict[PriceSlot, str]]:
            purposes: dict[PriceSlot, str] = {}
            for slot in deficit_selected:
                purposes[slot] = self._merge_slot_purpose(
                    purposes.get(slot), SLOT_PURPOSE_DEFICIT
                )
            for slot in negative_price_selected:
                purposes[slot] = self._merge_slot_purpose(
                    purposes.get(slot), SLOT_PURPOSE_NEGATIVE_PRICE
                )
            return sorted(purposes, key=lambda slot: slot.start), purposes

        selected, slot_purposes = _combine_selected()

        if not selected:
            self._build_curtailment_plan(slots, [], now=now)
            self._controller._dynamic_pricing_schedule = None
            self._controller._dynamic_pricing_evaluated_date = today
            self._controller._dp_eval_retry_count = 0
            if decision_data.get("planner") == "optimizer":
                # The plan decided it (a weekly day the sun fills, say): no warning.
                _LOGGER.info(
                    "Dynamic pricing: the plan books no grid charge (%s)",
                    decision_data.get("chronological_plan_reason"),
                )
            else:
                _LOGGER.warning("Dynamic pricing: no slots selected (all above thresholds?)")
            await self._send_dynamic_pricing_notification(decision_data=decision_data, schedule=None)
            return

        # A negative-price solar-surplus slot remains protected from discharge,
        # but it is still a valid import opportunity when spare headroom exists.
        # Build once with the tentative schedule, remove ordinary deficit
        # conflicts, then build the final plan with charge slots reserved.
        # Risk detection is independent of reservations in the curtailment
        # planner. Pass the tentative charge calendar so its pre-discharge
        # candidates are coherent, then use the reported risk windows to remove
        # opportunistic overlap below.
        tentative_plan = self._build_curtailment_plan(slots, selected, now=now)
        # Guaranteed-minimum SOC is the safety exception: if that floor is the
        # reason for grid charging, keep its selected slot even when it overlaps
        # a risk window.  The risk guard still prevents battery discharge.
        if tentative_plan.risk_slots:
            def _safe(slot: PriceSlot) -> bool:
                return not any(
                    slot.start < risk.end and risk.start < slot.end
                    for risk in tentative_plan.risk_slots
                )

            safe_slots = [slot for slot in slots if _safe(slot)]
            old_selected_count = len(selected)

            # A real planner carries per-risk reserve accounting, so retain its
            # negative slots in the schedule and let the live SOC/reserve gate
            # decide how much can actually flow.  Legacy hand-built plans have
            # no accounting map; keep their old conservative filtering.
            retain_risk_opportunity = bool(
                getattr(tentative_plan, "solar_reserve_by_slot", {})
                or self._curtailment_opportunistic_space(tentative_plan) > 1e-6
            )
            negative_candidates = (
                [slot for slot in slots if math.isfinite(slot.price) and slot.price < 0.0]
                if retain_risk_opportunity
                else [
                    slot
                    for slot in safe_slots
                    if math.isfinite(slot.price) and slot.price < 0.0
                ]
            )
            # Opportunistic energy is never allowed to consume reserved solar
            # headroom.  In a guaranteed-floor slot only the necessary deficit
            # purpose keeps the protected interval.
            negative_price_selected = calculations.select_cheapest_slots_by_duration(
                negative_candidates
                if not decision_data.get("floor_active", False)
                else [slot for slot in negative_candidates if _safe(slot)],
                negative_price_hours_needed,
                None,
                now=eval_now,
            )
            if (
                deficit_charging_needed
                and not decision_data.get("floor_active", False)
            ):
                # Ordinary deficit charging also avoids the risk window, while
                # the existing guaranteed-floor safety exception may keep it.
                deficit_selected = calculations.select_cheapest_hours(
                    safe_slots, deficit_hours_needed, ceiling, now=eval_now,
                    slot_ceilings=slot_ceilings,
                )
                if (
                    chronological_plan is not None
                    and getattr(self._controller, "_dp_plan_room", None) is not None
                ):
                    # The plan decided the risk itself (its risk slots do not
                    # charge): no second evaluation without them.
                    deficit_selected = [
                        allocation.slot for allocation in chronological_plan.allocations
                    ]
                elif chronological_plan is not None:
                    chronological_plan = await self._async_build_dp_plan(
                        now=eval_now,
                        slots=(
                            [slot for slot in plan_slots if _safe(slot)]
                            if planning_end
                            else safe_slots
                        ),
                        # The risk window may not charge, but it is still priced.
                        price_curve=plan_slots,
                        decision_data=decision_data,
                        price_ceiling=ceiling,
                        slot_ceilings=slot_ceilings,
                        planning_end=planning_end,
                    )
                    self._publish_plan_holds(chronological_plan, decision_data)
                    if planning_end:
                        full_plan = chronological_plan
                        chronological_plan = self._plan_within(full_plan, slots)
                        self._record_deferred_grid_charge(
                            decision_data, full_plan, chronological_plan
                        )
                    if chronological_plan is not None:
                        deficit_selected = [
                            allocation.slot for allocation in chronological_plan.allocations
                        ]
                if weekly_selected:
                    # The re-selection above knows nothing about the weekly
                    # reservation: put its slots back, under the same rule.
                    weekly_selected = [slot for slot in weekly_selected if _safe(slot)]
                    deficit_selected = _extend_with_weekly(deficit_selected)
            elif not deficit_charging_needed and opportunity_selected:
                # The legacy no-deficit calendar is informational only.  Do not
                # resurrect it while relocating a real opportunity, or the safe
                # negative slot would be mislabeled ``combined`` and gain a
                # fictitious deficit purpose.
                deficit_selected = []
            selected, slot_purposes = _combine_selected()
            if len(selected) != old_selected_count:
                _LOGGER.info(
                    "Dynamic pricing: adjusted %d grid-charge slots around protected solar windows",
                    abs(old_selected_count - len(selected)),
                )
            if not selected:
                self._build_curtailment_plan(slots, [], now=now)
                self._controller._dynamic_pricing_schedule = None
                self._controller._dynamic_pricing_evaluated_date = today
                self._controller._dp_eval_retry_count = 0
                await self._send_dynamic_pricing_notification(
                    decision_data=decision_data, schedule=None
                )
                return
            self._build_curtailment_plan(
                slots,
                [slot for slot in selected if _safe(slot)],
                now=now,
            )
        else:
            # Rebuild with the final charge reservations so pre-discharge never
            # competes with a legitimate selected interval.
            self._build_curtailment_plan(slots, selected, now=now)

        # Step 4: Build schedule
        effective_power_kw = min(self._contracted_charge_ceiling(), self._planning_charge_capacity()) / 1000.0
        selected_hours = sum(
            max(0.0, (slot.end - slot.start).total_seconds() / 3600.0)
            for slot in selected
        )
        cost_energy_kwh: dict[PriceSlot, float] = {}
        if chronological_plan is not None:
            cost_energy_kwh = {
                allocation.slot: allocation.planned_battery_kwh
                for allocation in chronological_plan.allocations
            }
            # Weekly Full Charge slots are added after the plan and carry no
            # planned energy, but they do charge: spread the reserve over them
            # in charging order so the estimate counts them (#715).
            weekly_left = weekly_reserve_kwh
            for slot in sorted(weekly_selected, key=lambda item: item.start):
                if weekly_left <= 0.0 or slot in cost_energy_kwh:
                    continue
                capacity = effective_power_kw * max(
                    0.0, (slot.end - slot.start).total_seconds() / 3600.0
                ) * CHARGE_EFFICIENCY
                cost_energy_kwh[slot] = min(weekly_left, capacity)
                weekly_left -= cost_energy_kwh[slot]
        avg_price, estimated_cost = calculations.schedule_price_summary(
            selected, effective_power_kw, cost_energy_kwh
        )
        opportunity_selected = bool(negative_price_selected)
        charging_needed = deficit_charging_needed or opportunity_selected
        schedule_type = self._schedule_type_from_purposes(slot_purposes.values())

        schedule = DynamicPricingSchedule(
            hours_needed=selected_hours,
            selected_slots=selected,
            average_price=avg_price,
            estimated_cost=estimated_cost,
            total_available_slots=len(slots),
            evaluation_time=now,
            energy_deficit_kwh=deficit_kwh,
            charging_needed=charging_needed,
            slot_purposes=slot_purposes,
            schedule_type=schedule_type,
            deficit_charging_needed=deficit_charging_needed,
            negative_price_charging_needed=opportunity_selected,
            deficit_hours_needed=(deficit_hours_needed if deficit_charging_needed else 0.0),
            negative_price_hours_needed=(
                negative_price_hours_needed if opportunity_selected else 0.0
            ),
            negative_price_energy_kwh=(
                negative_price_energy_kwh if opportunity_selected else 0.0
            ),
            slot_energy_targets_kwh=(
                {
                    allocation.slot: allocation.planned_battery_kwh
                    for allocation in chronological_plan.allocations
                }
                if chronological_plan is not None
                else {}
            ),
            slot_cost_energy_kwh=cost_energy_kwh,
            slot_deadlines=(
                {
                    allocation.slot: allocation.deadline
                    for allocation in chronological_plan.allocations
                }
                if chronological_plan is not None
                else {}
            ),
            slot_plan_kinds=(
                {
                    allocation.slot: allocation.kind
                    for allocation in chronological_plan.allocations
                }
                if chronological_plan is not None
                else {}
            ),
            slot_charge_to_end=frozenset(
                allocation.slot
                for allocation in getattr(chronological_plan, "allocations", None) or ()
                if getattr(allocation, "to_slot_end", False)
            ),
            plan_charge_efficiency=getattr(chronological_plan, "charge_efficiency", None),
            chronological_planning_active=chronological_plan is not None,
            chronological_source=decision_data.get("chronological_source"),
            solar_timeline_source=decision_data.get("solar_timeline_source"),
            earliest_depletion_at=(
                chronological_plan.earliest_depletion_at
                if chronological_plan
                else None
            ),
            deadline_required_kwh=(
                chronological_plan.deadline_required_kwh
                if chronological_plan
                else 0.0
            ),
            flexible_required_kwh=(
                chronological_plan.flexible_required_kwh
                if chronological_plan
                else 0.0
            ),
            deadline_shortfall_kwh=(
                chronological_plan.deadline_shortfall_kwh
                if chronological_plan
                else 0.0
            ),
            cheaper_to_import_kwh=(
                chronological_plan.cheaper_to_import_kwh
                if chronological_plan
                else 0.0
            ),
            total_shortfall_kwh=(
                chronological_plan.total_shortfall_kwh
                if chronological_plan
                else 0.0
            ),
            energy_deadlines=(chronological_plan.deadlines if chronological_plan else []),
            chronological_plan_reason=(
                chronological_plan.reason
                if chronological_plan
                else decision_data.get("chronological_plan_reason")
            ),
        )
        self._controller._dynamic_pricing_schedule = schedule
        if chronological_plan is not None or decision_data.get("planner") != "optimizer":
            # An optimizer plan that charges nothing builds its calendar with no
            # plan; its projection is already stored and must survive.
            self._store_eval_projection(chronological_plan)
        self._controller._dp_pre_evaluated_slots = {}
        self._controller._dp_pre_evaluated_purposes = {}
        self._controller._dp_completed_slots = set()
        self._controller._active_dynamic_slot_purpose = None
        # Use the date of the selected slots (tomorrow at eval time) so the midnight
        # reset only fires the day AFTER the slots — not before they can be used.
        slots_date = max(s.start.date() for s in selected) if selected else (now.date() + timedelta(days=1))
        self._controller._dynamic_pricing_evaluated_date = slots_date
        self._controller._dp_eval_retry_count = 0

        _LOGGER.info(
            "Dynamic pricing: evaluation complete — %d slots selected, %.2fh, avg=%.3f %s, type=%s, charging_needed=%s",
            len(selected), selected_hours, avg_price, self._get_price_unit(), schedule_type, charging_needed
        )
        await self._send_dynamic_pricing_notification(decision_data=decision_data, schedule=schedule)

    async def _send_dynamic_pricing_notification(
        self,
        decision_data: dict,
        schedule: Optional[DynamicPricingSchedule]
    ) -> None:
        """Send persistent notification for dynamic pricing evaluation."""
        controller = self._controller
        # Kept for #955: re-evaluations overwrite _last_decision_data with
        # dicts the plan formatter cannot read (no planner, no holds).
        self._last_dp_plan_args = (decision_data, schedule)
        orders = {
            "holds": getattr(controller, "_dp_plan_holds", None),
            "exports": getattr(controller, "_dp_plan_exports", None),
            "sales": getattr(controller, "_dp_plan_sales", None),
            "solar_delay": bool(getattr(controller, "_dp_plan_solar_delay", False)),
            "quarters": getattr(controller, "_dp_plan_quarters", None) or (),
            "weekly_full_at": getattr(controller, "_dp_weekly_full_at", None),
            "room": {
                slot: kw for slot, (kw, _level) in getattr(self._plan_room(), "orders", {}).items()
            },
        }
        # The excluded devices' planned loads (evcc) the plan reserved, as
        # (name, its (start, end) stretches, kWh), and where they pass the import cap.
        planned = tuple(
            (
                load.name,
                tuple((piece.start, piece.end) for piece in grid),
                planned_kwh([load], grid[0].start, grid[-1].end, grid_only=True),
            )
            for load in getattr(controller, "_dp_planned_loads", None) or ()
            # The line counts grid kWh: not what the device takes from the sun.
            if (grid := tuple(piece for piece in load.pieces if not piece.sun))
        )
        overruns = tuple(getattr(controller, "_dp_planned_overruns", None) or ())
        title, message, category = notifications.format_dynamic_pricing_notification(
            decision_data,
            schedule,
            unit=self._get_price_unit(),
            max_price_threshold=self._controller.max_price_threshold,
            discharge_price_threshold=self._controller.discharge_price_threshold,
            arbitrage_ceiling=self._controller._dp_arbitrage_ceiling,
            max_contracted_power=self._controller.max_contracted_power,
            max_charge_capacity=self._planning_charge_capacity(),
            plan_orders=orders,
            arbitrage_margin=getattr(controller, "min_arbitrage_margin", None),
            plan_saving=getattr(controller, "_dp_plan_saving", None),
            planned_loads=planned,
            planned_overruns=overruns,
            # Not part of the key below: a check that leaves the plan as it was sends nothing.
            calculated_at=getattr(controller, "_dp_last_eval_at", None),
            now=self._now(),
            lang=language(self._hass),
        )
        targets = getattr(schedule, "slot_energy_targets_kwh", None) or {}
        slots = getattr(schedule, "selected_slots", None) or []
        plan = tuple(
            (s.start, s.end, None if targets.get(s) is None else round(targets[s], 2))
            for s in slots
        ) + ((decision_data.get("chronological_plan_reason"),) if slots else ())
        # A plan that only changes its holds, exports or sales is a new plan.
        shown = (
            tuple(sorted(s.start for s in orders["holds"] or ())),
            tuple(sorted(s.start for s in orders["exports"] or ())),
            tuple(sorted((s.start, round(float(kw), 1)) for s, kw in (orders["sales"] or {}).items())),
            orders["solar_delay"],
            tuple(sorted((s.start, round(float(kw), 1)) for s, kw in orders["room"].items())),
            # Which loads hold a reservation, not when: one that moves and
            # leaves what the battery buys and sells as it was is no new plan
            # (the card then shows the times last sent). A cap notice is:
            # there the battery ends up covering part of the device.
            tuple(name for name, _spans, _kwh in planned),
            tuple(end for _start, end in overruns),
        )
        key = (title, plan, shown)
        if key == self._last_dp_notification_key:
            _LOGGER.debug("Dynamic Pricing plan unchanged, notification not re-sent")
            return
        # ponytail: in memory only, so a restart sends the plan once more; a dismissed
        # notification stays dismissed while the plan does not change.
        # A muted send shows nothing, so it must not count as announced.
        if await self._async_create_predictive_notification(
            title, message, f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation", category
        ):
            self._last_dp_notification_key = key
            self._slot_start_shown = False

    async def _async_create_predictive_notification(
        self, title: str, message: str, notification_id: str, category: str
    ) -> bool:
        """Send a predictive-charging notification through the gateway.

        The gateway drops it when the category is muted (and returns False): the
        evaluation itself, its schedule and its diagnostics are unaffected and
        stay visible on the dashboard and sensors.
        """
        return await async_notify(self._hass, category, notification_id, title, message)

    def _contracted_charge_ceiling(self) -> float:
        """The configured grid import cap (#506), which also caps grid charging.

        Planners read the configured value, not the controller's real-time
        ``_grid_import_cap_w()``: in the 15-min window mode that one moves
        within the quarter.
        """
        return max(
            0.0, float(getattr(self._controller, "max_contracted_power", 0.0) or 0.0)
        )

    def _ceiling_left_w(self, spans: Iterable[tuple[datetime, datetime]]) -> float:
        """The import cap a grid charge has over ``spans`` ((start, end) pairs)
        once the planned loads (evcc) the last plan reserved there take their
        mean grid power over that time; the whole cap without any."""
        ceiling = self._contracted_charge_ceiling()
        loads = getattr(self._controller, "_dp_planned_loads", None) or ()
        spans = list(spans)
        hours = sum((end - start).total_seconds() for start, end in spans) / 3600.0
        if not loads or hours <= 0:
            return ceiling
        reserved = sum(planned_kwh(loads, start, end, grid_only=True) for start, end in spans)
        return max(0.0, ceiling - reserved / hours * 1000.0)

    def _planning_charge_capacity(self) -> float:
        """The fleet's configured charge power, for slots booked ahead; a
        battery that held less over its recent grid charges counts with that
        (#1021, ``ChargeDischargeController.planning_charge_power_w``).

        Not ``max_charge_capacity``: that is this cycle's limit, cut by the
        temperature derate and the top-of-charge taper of right now (a 2 x
        2.5 kW fleet planned the night at 1.6 kW), or 0 W from a driver's
        live telemetry, which booked no charge at all.
        """
        controller = self._controller
        return max(
            0.0,
            float(
                getattr(
                    controller,
                    "planning_charge_capacity",
                    getattr(controller, "max_charge_capacity", 0.0),
                )
                or 0.0
            ),
        )

    def _configured_charge_capacity(self) -> float:
        """The fleet's configured charge power, without learned power (#1021)."""
        value = getattr(self._controller, "configured_charge_capacity", None)
        if value is None:
            return self._planning_charge_capacity()
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return self._planning_charge_capacity()

    def _weekly_charge_hours_needed(
        self, energy_kwh: float, window: Sequence[PriceSlot] = ()
    ) -> float:
        """Hours to book for the weekly gap, with room to reach 100 % for sure.

        The fleet's combined power fills the batteries together only while all
        of them charge. A battery with a large gap keeps charging alone at its
        own limit after the others are full, and its last few percent charge
        slower (the 100 % voltage taper at 200 W, or the BMS derating near
        full). A margin on top covers a battery that warms up into the
        temperature limit and discharge between slot blocks. Booking too much
        costs nothing: a slot is cancelled before it starts once the battery
        is full. A planned load (evcc) in the ``window`` takes its share of
        the import cap.
        """
        contracted = self._ceiling_left_w((slot.start, slot.end) for slot in window)
        hours = calculations.calculate_exact_charging_hours_needed(
            energy_kwh, contracted, self._planning_charge_capacity()
        )
        for gap_kwh, tail_kwh, power_w, tail_power_w in self._weekly_tails():
            hours = max(
                hours,
                (gap_kwh - tail_kwh) / (power_w / 1000.0 * CHARGE_EFFICIENCY)
                + tail_kwh / (tail_power_w / 1000.0 * CHARGE_EFFICIENCY),
            )
        if hours <= 0.0:
            # No power figure at all: keep the planner's one-hour fallback.
            return calculations.calculate_charging_hours_needed(
                energy_kwh, contracted, self._planning_charge_capacity()
            )
        hours += max(WEEKLY_CHARGE_MARGIN_MIN_H, hours * WEEKLY_CHARGE_MARGIN_RATIO)
        return math.ceil(hours * 2) / 2

    def _weekly_tails(self):
        """Per automatic battery still short of 100 %: (gap kWh, top-band kWh,
        charge W, top-band W). The last WEEKLY_CHARGE_TAIL_PCT charge at the
        100 % voltage taper's power (200 W) or at half power (BMS derating).
        A battery under the temperature charge limit charges at what the limit
        lets through now, as the controller commands it, and never above the
        power it held over its recent grid charges (#1021)."""
        contracted = self._contracted_charge_ceiling()
        for coordinator in getattr(self._controller, "coordinators", ()) or ():
            if getattr(coordinator, "battery_manual_mode_enabled", False):
                continue
            if not _counts_towards_fleet_energy(self._controller, coordinator):
                continue
            if self._weekly_skips(coordinator):
                continue
            data = getattr(coordinator, "data", None) or {}
            try:
                capacity_kwh = float(data.get("battery_total_energy", 0.0) or 0.0)
                gap_kwh = max(
                    0.0,
                    (100.0 - float(data.get("battery_soc", 100.0) or 0.0))
                    / 100.0
                    * capacity_kwh,
                )
                rated_w = min(
                    contracted or math.inf,
                    float(
                        getattr(coordinator, "max_charge_power", None)
                        or data.get("max_charge_power")
                        or 0.0
                    ),
                )
                power_w = self._temperature_limited_w(coordinator, rated_w)
                try:
                    power_w = min(power_w, self._planning_battery_power_w(coordinator))
                except (TypeError, ValueError, AttributeError):
                    pass
            except (TypeError, ValueError):
                continue
            if gap_kwh <= 0.0 or power_w <= 0.0:
                continue
            tail_kwh = min(gap_kwh, capacity_kwh * WEEKLY_CHARGE_TAIL_PCT / 100.0)
            tail_power_w = (
                min(power_w, NORMAL_BALANCE_CHARGE_POWER_W)
                if getattr(coordinator, CONF_FULL_CHARGE_VOLTAGE_TAPER_ENABLED, False)
                else min(power_w, rated_w * WEEKLY_CHARGE_TAIL_POWER_RATIO)
            )
            yield gap_kwh, tail_kwh, power_w, tail_power_w

    def _weekly_skips(self, coordinator) -> bool:
        """A battery this week's full charge leaves out (full in the last days)."""
        skips = getattr(getattr(self._controller, "_weekly_charge_mgr", None), "skips", None)
        return callable(skips) and bool(skips(coordinator))

    def _temperature_limited_w(self, coordinator, power_w: float) -> float:
        """``power_w`` under the temperature charge limit at the battery's
        temperature now; unchanged without the limit or a reading."""
        apply = getattr(
            getattr(self._controller, "_temp_limit_mgr", None), "apply_temperature_limit", None
        )
        if not callable(apply) or power_w <= 0.0 or not math.isfinite(power_w):
            return power_w
        try:
            return min(power_w, float(apply(coordinator, int(round(power_w)))))
        except (TypeError, ValueError, AttributeError):
            return power_w

    def _weekly_full_by(self, now: datetime) -> datetime | None:
        """The weekly full charge's deadline (D-2): the window's end, or with
        the force button outside the target day tomorrow's sunrise (midnight
        without one). None when no weekly charge is pending."""
        pending = getattr(self._controller, "_weekly_full_charge_pending", None)
        if not (callable(pending) and pending()):
            return None
        end, _overnight = self._weekly_charge_window(now)
        if end is not None:
            return end
        tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        tracker = getattr(self._controller, "_consumption_tracker", None)
        calculate = getattr(tracker, "calculate_sunrise", None)
        try:
            hours = calculate(tomorrow.date()) if callable(calculate) else None
        except Exception:  # noqa: BLE001 - midnight, as the window without a sunrise
            hours = None
        return tomorrow + timedelta(hours=float(hours)) if hours is not None else tomorrow

    async def _send_dynamic_pricing_slot_start_notification(self, slot: PriceSlot) -> None:
        """Send notification when a cheap pricing slot starts."""
        schedule = self._controller._dynamic_pricing_schedule
        if not schedule:
            return

        title, message, category = notifications.format_slot_start_notification(
            slot,
            schedule,
            unit=self._get_price_unit(),
            max_contracted_power=self._controller.max_contracted_power,
            now=self._now(),
            lang=language(self._hass),
        )
        self._slot_start_shown = await self._async_create_predictive_notification(
            title, message, f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation", category
        )

    async def _check_dp_pre_slot_reevaluation(self) -> None:
        """Re-evaluate each typed purpose one hour before an upcoming slot.

        If the system already charged in an earlier slot and the battery is now
        sufficiently charged (solar + current SOC covers consumption), marks the
        next slot as skippable so it does not activate unnecessarily.
        Called every 2.5 s from the dynamic pricing control loop handler.
        """
        if not self._controller._dynamic_pricing_schedule or not self._controller._dynamic_pricing_schedule.charging_needed:
            return

        now = self._now()
        upcoming = [s for s in self._controller._dynamic_pricing_schedule.selected_slots if s.start > now]
        if not upcoming:
            return  # No future slots left

        next_slot = upcoming[0]

        # Only act during the ±5-minute window that is exactly 1 hour before the slot
        pre_eval_time = next_slot.start - timedelta(hours=1)
        if abs((now - pre_eval_time).total_seconds()) > 5 * 60:
            return

        # Already evaluated this slot → nothing to do
        if next_slot.start in self._controller._dp_pre_evaluated_slots:
            return

        # Skip re-evaluation while a slot is charging: the balance would be
        # taken mid-charge and be stale again by the time this slot starts.
        # This covers back-to-back slots where the pre-eval window of slot B
        # coincides with the active charging window of slot A. Such a slot is
        # re-evaluated when it is entered instead, once the energy delivered
        # before it is known (see _refresh_spent_decision).
        if self._controller._current_price_slot_active:
            return

        _LOGGER.info(
            "Dynamic pricing: running pre-slot re-evaluation for slot at %s",
            next_slot.start.strftime("%H:%M")
        )
        await self._reevaluate_slot_purpose(next_slot, now)

    async def _reevaluate_slot_purpose(
        self,
        next_slot: PriceSlot,
        now: datetime,
        *,
        notify: bool = True,
        rearm_triggers: bool = True,
    ) -> None:
        """Refresh the remaining balance and record what ``next_slot`` may do."""
        schedule = self._controller._dynamic_pricing_schedule
        purpose = (
            schedule.purpose_for(next_slot)
            if hasattr(schedule, "purpose_for")
            else SLOT_PURPOSE_DEFICIT
        )
        has_deficit = purpose in {SLOT_PURPOSE_DEFICIT, SLOT_PURPOSE_COMBINED}
        has_opportunity = purpose in {
            SLOT_PURPOSE_NEGATIVE_PRICE,
            SLOT_PURPOSE_COMBINED,
        }

        decision = None
        deficit_needed = False
        optimizer_plan = (
            (getattr(self._controller, "_last_decision_data", None) or {}).get("planner")
            == "optimizer"
        )
        if has_deficit and optimizer_plan:
            # The optimizer booked this charge against its own quarters; the
            # scalar balance below counts the whole day's sun and dropped a
            # night charge meant for the dear morning before it. A battery off
            # the plan's line re-plans through the SOC trigger instead. No
            # notification: no balance is taken, and the plan already listed it.
            deficit_needed = bool(
                getattr(schedule, "deficit_charging_needed", schedule.charging_needed)
            )
        elif has_deficit and bool(
            getattr(schedule, "deficit_charging_needed", schedule.charging_needed)
        ):
            # Same horizon the schedule was last planned on (#710), or its slots
            # sized for tomorrow would read as an old-horizon surplus.
            planning_end = getattr(self._controller, "_dp_planning_end", None)
            if planning_end is not None and planning_end <= now:
                planning_end = None
            decision = await self._evaluate_remaining_grid_charging(
                now=now, **({"horizon_end": planning_end} if planning_end else {})
            )
            self._controller._last_decision_data = decision
            if rearm_triggers:
                # This plan already accounts for the current claim (#341);
                # re-arm the trigger so it does not immediately ask for
                # another re-evaluation.
                self._refresh_excluded_demand_reference()
                self._refresh_solar_forecast_reference(now)
            deficit_needed = bool(decision["should_charge"])
            if (
                getattr(schedule, "chronological_planning_active", False)
                and getattr(schedule, "slot_deadlines", {}).get(next_slot)
                is not None
            ):
                # A positive aggregate balance can be caused by solar arriving
                # after this deadline. It is not evidence that the urgent slot
                # became unnecessary.
                deficit_needed = True

        # Do not turn a temporarily full solar reserve into a permanent
        # ``purpose=None`` decision.  A later under-production update may free
        # space during the risk slot, so the live gate must retain authority.
        # Only the deficit verdict is recorded: a combined slot still sizes its
        # deficit part from the balance above, and the record keeps this gate
        # from evaluating it again on every cycle of its window.
        curtailment_plan = getattr(self._controller, "_curtailment_plan", None)
        if (
            has_opportunity
            and curtailment_plan is not None
            and self._slot_overlaps_curtailment_risk(next_slot)
            and getattr(curtailment_plan, "solar_reserve_by_slot", {})
            and self._curtailment_opportunistic_space(curtailment_plan) <= 1e-6
        ):
            self._controller._dp_pre_evaluated_slots[next_slot.start] = deficit_needed
            # A stale typed purpose would shadow this verdict.
            getattr(self._controller, "_dp_pre_evaluated_purposes", {}).pop(
                next_slot.start, None
            )
            return

        opportunity_needed = False
        if has_opportunity and self._negative_price_feature_enabled():
            plan = getattr(self._controller, "_curtailment_plan", None)
            opportunity_needed = bool(
                math.isfinite(next_slot.price)
                and next_slot.price < 0.0
                and self._opportunistic_target_pending()
                and (
                    not self._slot_overlaps_curtailment_risk(next_slot)
                    or (
                        plan is not None
                        and self._curtailment_opportunistic_space(plan) > 1e-6
                    )
                )
            )

        if deficit_needed and opportunity_needed:
            effective_purpose = SLOT_PURPOSE_COMBINED
        elif opportunity_needed:
            effective_purpose = SLOT_PURPOSE_NEGATIVE_PRICE
        elif deficit_needed:
            effective_purpose = SLOT_PURPOSE_DEFICIT
        else:
            effective_purpose = None

        should_charge = effective_purpose is not None
        self._controller._dp_pre_evaluated_slots[next_slot.start] = should_charge
        if not hasattr(self._controller, "_dp_pre_evaluated_purposes"):
            self._controller._dp_pre_evaluated_purposes = {}
        self._controller._dp_pre_evaluated_purposes[next_slot.start] = effective_purpose

        # Reaching the opportunity target after an earlier slot removes every
        # remaining opportunity instead of allowing another slot to fill toward
        # max_soc. Combined slots retain only their deficit purpose.
        if has_opportunity and not self._opportunistic_target_pending():
            self._prune_completed_opportunities()

        if notify and deficit_needed and decision is not None:
            await self._send_dp_pre_slot_reevaluation_notification(next_slot, decision)

    async def _send_dp_pre_slot_reevaluation_notification(
        self, slot: PriceSlot, decision: dict
    ) -> None:
        """Send notification when a pre-slot re-evaluation confirms charging is still needed.

        Only called when should_charge=True. Skipped slots are logged silently.
        """
        title, message, category = notifications.format_dp_pre_slot_reevaluation_notification(
            slot,
            decision,
            unit=self._get_price_unit(),
            now=self._now(),
            lang=language(self._hass),
        )
        await self._async_create_predictive_notification(
            title, message, f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation", category
        )

    def _is_evening_reevaluation_time(self) -> bool:
        """Return True when it's time for the late-day battery re-evaluation.

        Triggers once per day either:
        - 1.5 h before estimated T_end (when solar T_start was detected), or
        - at EVENING_REEVAL_FALLBACK_HOUR (16:00) when no T_start was seen today.

        Does not trigger after 23:00 to avoid clashing with the 00:05 evaluation.
        """
        now = self._now()

        if self._controller._dp_evening_reevaluated_date == now.date():
            return False

        now_h = now.hour + now.minute / 60.0
        if now_h >= 23.0:
            return False

        if self._controller._solar_t_start is not None:
            trigger_h = self._controller._consumption_tracker.estimate_t_end() - EVENING_REEVAL_HOURS_BEFORE_TEND
        else:
            trigger_h = EVENING_REEVAL_FALLBACK_HOUR

        return now_h >= trigger_h

    def _fleet_capacity_kwh(self) -> float:
        """Total energy of the non-manual batteries with data (SOC-drop scope)."""
        return sum(
            float(c.data.get("battery_total_energy", 0) or 0)
            for c in self._controller.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and _counts_towards_fleet_energy(self._controller, c)
        )

    def _store_eval_projection(self, plan: ChronologicalPlan | None) -> None:
        """Keep the usable-energy trajectory the published plan projects.

        Stored as ``(time, delta_kwh)`` relative to the start, so the SOC-drop
        trigger can tell a discharge the plan expects from a real deviation.
        """
        controller = self._controller
        inputs = getattr(plan, "projection_inputs", None)
        controller._dp_eval_projection = None
        controller._dp_eval_rows = None
        if inputs is None:
            return
        usable, capacity = inputs
        # The optimizer projects with its own battery model (discharge losses,
        # slot targets); the allocator's plan is simulated here.
        trajectory = getattr(plan, "trajectory", None) or simulate_allocations(
            plan.intervals, usable, plan.allocations, usable_capacity_kwh=capacity
        ).trajectory
        controller._dp_eval_projection = tuple(
            (end, energy - usable) for end, energy in trajectory
        )
        controller._dp_eval_projection_capacity_kwh = self._fleet_capacity_kwh()
        from ..tracking.daily_projection import margin_sun_kwh

        # The panel draws the optimizer's own quarters (step 11), with the sun
        # the safety margin took off (the panel's sun) added back.
        ends = dict(controller._dp_eval_projection)
        house = getattr(plan, "house_forecast", None) or {}
        shown = {s.start: s for s in getattr(plan, "shown_intervals", None) or ()}
        eff = getattr(plan, "charge_efficiency", None) or 1.0
        rows = []
        previous = 0.0
        if getattr(plan, "trajectory", None):
            for i in plan.intervals:
                if i.end not in ends:
                    continue
                delta = ends[i.end]
                seen = shown.get(i.start)
                rows.append((
                    i.start,
                    i.end,
                    *house.get(i.start, (i.solar_kwh, i.grid_load_kwh)),
                    delta,
                    0.0 if seen is None else margin_sun_kwh(i, seen, delta - previous, eff),
                ))
                previous = delta
        controller._dp_eval_rows = tuple(rows) or None
        controller._dp_eval_efficiency = getattr(plan, "charge_efficiency", None)
        anchor = getattr(plan, "panel_anchor", None)
        controller._dp_eval_anchor = anchor
        # Stored kWh at the plan's floor and top, on the anchor's convention.
        controller._dp_eval_bounds = (
            None if anchor is None
            else (anchor[0] - usable, anchor[0] - usable + capacity)
        )

    def projected_soc_now(self, at: datetime | None = None) -> float | None:
        """Fleet SOC the published plan projects for now (or ``at``): the SOC at
        the last evaluation plus the projected change; None without a projection."""
        ref = self._controller._dp_last_eval_soc
        projection = getattr(self._controller, "_dp_eval_projection", None)
        capacity = getattr(self._controller, "_dp_eval_projection_capacity_kwh", 0.0)
        if ref is None or not projection or not capacity or capacity <= 0:
            return None
        now = at or self._now()
        if now.tzinfo != projection[0][0].tzinfo:
            now = now.replace(tzinfo=projection[0][0].tzinfo)
        delta = projection[-1][1]
        for index, (when, value) in enumerate(projection):
            if now <= when:
                if index == 0:
                    delta = 0.0
                else:
                    t0, v0 = projection[index - 1]
                    delta = v0 + (value - v0) * (now - t0) / (when - t0)
                break
        return ref + delta / capacity * 100.0

    def _is_weekly_overdue(self, now: datetime) -> bool:
        """The published plan touched 100 % ``WEEKLY_OVERDUE_GRACE`` ago and
        the weekly charge is still pending; consumes the plan's time."""
        controller = self._controller
        at = getattr(controller, "_dp_weekly_full_at", None)
        pending = getattr(controller, "_weekly_full_charge_pending", None)
        if at is None or not (callable(pending) and pending()):
            return False
        if (at.tzinfo is None) != (now.tzinfo is None):
            at = at.replace(tzinfo=now.tzinfo)
        if now < at + WEEKLY_OVERDUE_GRACE:
            return False
        controller._dp_weekly_full_at = None
        return True

    def _is_dp_soc_drop_reeval(self) -> bool:
        """Return True when live SOC has left the line the plan projected.

        The chronological plan already projects the evening/night discharge, so
        only a deviation from that line re-plans: below it (a battery that
        reaches the floor earlier than projected, or a projected charge that did
        not happen) or above it (a lighter house than the profile). Without a
        projection it falls back to the #411 rule, downward only: a drop of
        ``SOC_REEVALUATION_THRESHOLD`` (5 points with a chronological plan)
        below ``_dp_last_eval_soc``. ``None`` reference never triggers.
        """
        # ponytail: no maximum time without re-evaluation; the pre-slot,
        # evening, solar-revision and price-publication triggers bound how long
        # a plan lives.
        ref = self._controller._dp_last_eval_soc
        if ref is None:
            return False
        coords = [
            c for c in self._controller.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and _counts_towards_fleet_energy(self._controller, c)
        ]
        if not coords:
            return False
        current = sum(c.data.get("battery_soc", 0) for c in coords) / len(coords)
        projected = self.projected_soc_now()
        if projected is not None:
            # While the plan descends in the current quarter, compare with its
            # value at the quarter's end: a battery on the plan, only early (a
            # sale's tail; the first quarter after an evaluation, where the line
            # stays at the reference), must not re-plan.
            projection = self._controller._dp_eval_projection
            now = self._now()
            if now.tzinfo != projection[0][0].tzinfo:
                now = now.replace(tzinfo=projection[0][0].tzinfo)
            quarter_end = now.replace(second=0, microsecond=0) + timedelta(
                minutes=-(now.minute % 15) + 15
            ) if (now.minute % 15 or now.second or now.microsecond) else now
            nxt = next((when for when, _v in projection if when >= now), None)
            end = quarter_end if nxt is None else min(nxt, quarter_end)
            at_point = next((value for when, value in projection if when == end), None)
            capacity = self._controller._dp_eval_projection_capacity_kwh
            at_end = (
                self.projected_soc_now(end) if at_point is None
                else ref + at_point / capacity * 100.0
            )
            if min(projected, at_end) - current >= SOC_DROP_BELOW_PROJECTION:
                return True
            # Above the line: the plan spends energy it does not know about
            # (2026-11-20: it drew the battery empty at 15 % at 22:45 and left
            # the rest to the grid). Only an optimizer plan, whose rows carry
            # the sun its safety margin took off: a sunny day beats the
            # margined line by design, except within the hour before a grid
            # charge (below). Never mid-slot (a re-plan can cut a
            # running charge), and one per plan hour so a battery that cannot
            # follow the plan (held, excluded) re-plans at most hourly.
            rows = getattr(self._controller, "_dp_eval_rows", None)
            if (
                not rows
                or getattr(self._controller, "_current_price_slot_active", False)
                or now - projection[0][0] < SOC_RISE_MIN_PLAN_AGE
            ):
                return False
            # ponytail: plain mean SOC against a fleet-energy line, as the
            # downward check; a mixed-size fleet can drift off it on its own.
            margin_sun = sum(row[5] for row in rows if row[1] <= end)
            schedule = getattr(self._controller, "_dynamic_pricing_schedule", None)
            purpose_for = getattr(schedule, "purpose_for", None)
            clock = self._now()
            if any(
                clock < slot.start <= clock + SOC_RISE_PRE_SLOT
                and (
                    purpose_for is None
                    or purpose_for(slot) in {SLOT_PURPOSE_DEFICIT, SLOT_PURPOSE_COMBINED}
                )
                for slot in getattr(schedule, "selected_slots", ())
            ):
                # #958: except before a grid charge. The slot buys its quota
                # from the SOC it starts at, so the margin's sun already in the
                # battery would be bought again: re-plan first (at most once a
                # slot, the window being no longer than the plan-age guard).
                margin_sun = 0.0
            high = max(projected, at_end) + margin_sun / capacity * 100.0
            return current - high >= SOC_DROP_BELOW_PROJECTION
        schedule = getattr(self._controller, "_dynamic_pricing_schedule", None)
        threshold = (
            5.0
            if schedule is not None
            and getattr(schedule, "chronological_planning_active", False)
            else SOC_REEVALUATION_THRESHOLD
        )
        return (ref - current) >= threshold

    def _is_excluded_demand_reeval(self, now: datetime) -> bool:
        """Return True when an excluded device's claim on remaining solar moved.

        An EV session that starts after the 00:05 balance takes solar the
        battery was planned to receive; a session that ends hands it back. Both
        directions must re-plan, so unlike the SOC-drop predicate this one is
        bidirectional. Debounced the same way: the reference is refreshed on
        every evaluation, so it re-arms only after another material move.
        ``None`` reference (before the first evaluation of the day) never
        triggers, and an unavailable sensor never triggers either.

        Both readings are capped at the live remaining forecast before they are
        compared, because the plan never claims more than that. An overnight
        session draining from 39 to 29 kWh against 8 kWh of sun changes
        nothing and must not lengthen the wait. That wait grows with each
        growth in a row (REEVAL_BACKOFF_MIN). A move that lowers the claim
        hands solar back to the battery and waits only the first step: the
        caller moves the reference when it fires, so each such run needs a
        further real drop and their number stays bounded by the forecast.
        """
        controller = self._controller
        ref = getattr(controller, "_dp_last_eval_excluded_claim_kwh", None)
        if ref is None:
            return False
        if now.hour >= 23:
            # The 00:05 evaluation is close enough; don't clash with it.
            return False
        last_at = getattr(controller, "_dp_excluded_demand_reeval_at", None)
        if not _reeval_ready(last_at, 0, now):
            return False
        current = self._read_excluded_demand_claim_kwh()
        if current is None:
            return False
        # Capping never widens the gap, so a raw move below the threshold is
        # settled here without reading the forecast.
        if abs(current - ref) < EXCLUDED_DEMAND_REEVAL_KWH:
            return False
        # Capping keeps the direction of a move it lets through, so the raw
        # readings tell a growth, which waits its own step.
        step = int(getattr(controller, "_dp_excluded_demand_reeval_step", 0) or 0)
        if current > ref and not _reeval_ready(last_at, step, now):
            return False
        # Live remaining forecast, not the stored daily figure: once the sun is
        # down there is nothing left to reserve or release. Read without
        # touching the controller's forecast diagnostics: this is a predicate.
        solar_input = self._read_remaining_solar_input(
            now=now, update_controller=False
        )
        remaining_solar_kwh = solar_input.remaining_kwh if solar_input else 0.0
        if remaining_solar_kwh <= 0.0:
            return False
        capped_current = min(current, remaining_solar_kwh)
        capped_ref = min(ref, remaining_solar_kwh)
        return abs(capped_current - capped_ref) >= EXCLUDED_DEMAND_REEVAL_KWH

    def _planned_load_move(self, now: datetime) -> tuple[float, bool, tuple] | None:
        """(kWh moved, whether a quarter gained, the loads read now) since the
        last plan reserved the excluded devices' planned loads; None before one.

        Quarter by quarter from ``now`` to the plan's horizon, the reservation
        the readings give now against the plan's, both estimated on the plan's
        own price curve and solar surplus: quarters gone by are in neither (the
        charge's progress), seconds of evcc jitter move almost nothing, and a
        plan moved at the same total moves twice its energy. A device that
        still reads the plan's end and energy keeps the plan's reservation:
        estimated again from a later now, a car that had not started yet slid
        its unused cheap minutes into a new quarter and re-planned every 15
        minutes. Not while the plan still counts on sun for it: the same
        energy then means it did not take the sun gone by, which the grid owes.
        """
        controller = self._controller
        basis = getattr(controller, "_dp_planned_basis", None)
        external_loads = getattr(controller, "_external_loads", None)
        if basis is None or external_loads is None:
            return None
        horizon_end, price_slots, surplus = basis
        reference = getattr(controller, "_dp_planned_loads", None) or ()
        current = tuple(external_loads.planned_loads(
            now=now, horizon_end=horizon_end, price_slots=price_slots, surplus=surplus
        ))
        if len(current) == len(reference):
            current = tuple(
                ref
                if same_readings(load, ref) and not any(p.sun and p.end > now for p in ref.pieces)
                else load
                for load, ref in zip(current, reference)
            )
        moved, grew, start = 0.0, False, now
        if not any(load.pieces for load in (*reference, *current)):
            return moved, grew, current
        while start < horizon_end:
            end = min(
                start.replace(minute=start.minute // 15 * 15, second=0, microsecond=0)
                + timedelta(minutes=15),
                horizon_end,
            )
            gained = planned_kwh(current, start, end) - planned_kwh(reference, start, end)
            moved += abs(gained)
            grew = grew or gained > 0.01  # more than jitter: reserved anew
            start = end
        return moved, grew, current

    def _planned_load_reeval(self, now: datetime) -> tuple[tuple, bool] | None:
        """(the loads read now, whether a quarter gained) when an excluded
        device's planned load moved enough to re-plan; else None.

        The claim trigger's brakes, but at night too (the car charges then),
        never in the minutes before the 00:05 evaluation: a wait that grows
        with each growth in a row, and only its first step for a drop (no
        quarter gained).
        """
        if now.hour == 0 and now.minute <= 5:
            return None
        last_at = getattr(self._controller, "_dp_planned_load_reeval_at", None)
        if not _reeval_ready(last_at, 0, now):
            return None
        # Read twice a minute, not every 2 s cycle: its waits are a quarter
        # hour, and a device on solar surplus walks the day's sun at each read.
        checked = self._planned_load_checked_at
        if checked is not None and timedelta(0) < now - checked < timedelta(seconds=30):
            return None
        self._planned_load_checked_at = now
        move = self._planned_load_move(now)
        if move is None or move[0] < PLANNED_LOAD_REEVAL_KWH:
            return None
        _moved, grew, current = move
        step = int(getattr(self._controller, "_dp_planned_load_reeval_step", 0) or 0)
        if grew and not _reeval_ready(last_at, step, now):
            return None
        return current, grew

    def _spend_planned_load_reeval(self, now: datetime, move: tuple[tuple, bool]) -> None:
        """Book a planned-load re-evaluation: its wait (a growth lengthens the
        next one) and the reference moved to the readings, so a re-plan that
        fails or stamps nothing (Time Slot without a window) cannot fire again
        on the same move; the re-plan stamps its own."""
        current, grew = move
        controller = self._controller
        if grew:
            controller._dp_planned_load_reeval_step = _reeval_next_step(
                getattr(controller, "_dp_planned_load_reeval_at", None),
                int(getattr(controller, "_dp_planned_load_reeval_step", 0) or 0),
                now,
            )
        controller._dp_planned_load_reeval_at = now
        controller._dp_planned_loads = current

    def _read_remaining_solar_reading(self, now: datetime) -> float | None:
        """Remaining-solar reading, or None when the sensor said nothing usable.

        ``_remaining_solar_today_kwh`` deliberately reports 0.0 for an
        unavailable sensor and for a legacy scalar past the conversion cutoff
        (``conversion="unsafe_zero"``). That zero is the right *planning*
        input — better to book the slots than run dry — but it is not evidence
        of anything for a trigger that compares readings over time. Treating it
        as a real value makes a transient dropout read as the day collapsing.

        Only conversions that track the provider are comparable over time. A
        legacy whole-day scalar without dated periods is mapped through the
        solar curve (``temporal_fraction``), so it decays by the *clock* while
        the caller's projection carries it forward by *measured production* —
        an overcast morning would read as a revision nobody made. Worse,
        ``pre_solar`` hands back the untouched full-day figure, so crossing
        into the curve drops it by a step. Neither is evidence of a revision.
        """
        solar_input = self._read_remaining_solar_input(now=now, update_controller=False)
        if solar_input is None or solar_input.conversion not in (
            "none",
            "dated_periods",
            "dated_periods_zero_scalar",
        ):
            return None
        try:
            value = float(solar_input.remaining_kwh)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def _has_solar_production_source(self) -> bool:
        """True when production is actually measured, not merely accumulated.

        The daily accumulator is rolled over at midnight whether or not any
        source feeds it, so its date says nothing about whether a reading ever
        arrives. Without a source it stays at 0.0 all day, which would make the
        projection below read the ordinary forecast decline as a revision.
        """
        return has_solar_production_source(self._controller)

    def _read_solar_produced_today_kwh(self, now: datetime) -> float | None:
        """Solar produced so far today, or None when nothing measured it."""
        controller = self._controller
        actual_date = getattr(controller, "_daily_solar_energy_date", None)
        if actual_date is None or actual_date != now.date():
            return None
        if not self._has_solar_production_source():
            return None
        try:
            value = float(getattr(controller, "_daily_solar_energy_kwh", 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def _is_solar_forecast_reeval(self, now: datetime) -> bool:
        """Return True when the provider revised the remaining solar forecast.

        The whole plan is a balance between what the sun will deliver and what
        must be bought. A provider revising that forecast down leaves the
        battery short with no way back in: ``_check_dp_pre_slot_reevaluation``
        can only drop planned slots, never add them. An upward revision matters
        for the same reason in reverse, so this predicate is bidirectional like
        the excluded-device claim (#341).

        The comparison must be like-for-like. A remaining forecast falls all day
        by construction — that is the sun shining, not the provider changing its
        mind — so the stored reading is carried forward by the production seen
        since it was taken. Only the gap between that projection and the live
        reading is a revision. Without a same-day production accumulator there
        is no projection, and the trigger stays silent rather than firing on the
        ordinary decline.

        Debounced like its sibling: the reference is refreshed on every
        evaluation, so it re-arms only after another material move. A ``None``
        reference (before the first evaluation of the day) never triggers, and
        an unavailable sensor never triggers either.

        A forecast with dated periods is compared with itself instead
        (``_solar_forecast_period_revision_kwh``): the production-carried
        projection above also moves when the panels deliver more or less than
        forecast, which is why it needs a threshold of whole kWh, and a small
        revision in the last cheap hours never re-planned (2026-12-04).
        """
        controller = self._controller
        if now.hour >= 23 or (now.hour == 0 and now.minute <= 5):
            # The 00:05 evaluation is close enough; don't clash with it. After
            # midnight the sensor already reports the new day's total, which
            # would otherwise read as a revision of last evening's reference.
            return False
        last_at = getattr(controller, "_dp_solar_forecast_reeval_at", None)
        if last_at is not None and (now - last_at) < timedelta(
            minutes=SOLAR_FORECAST_REEVAL_COOLDOWN_MIN
        ):
            return False
        revision = self._solar_forecast_period_revision_kwh(now)
        if revision is not None:
            return revision >= SOLAR_FORECAST_PERIOD_REEVAL_KWH
        ref = getattr(controller, "_dp_last_eval_solar_remaining_kwh", None)
        ref_produced = getattr(controller, "_dp_last_eval_solar_produced_kwh", None)
        if ref is None or ref_produced is None:
            return False
        current = self._read_remaining_solar_reading(now)
        produced = self._read_solar_produced_today_kwh(now)
        if current is None or produced is None:
            return False
        harvested_since = max(0.0, produced - ref_produced)
        projected = max(0.0, ref - harvested_since)
        return abs(current - projected) >= SOLAR_FORECAST_REEVAL_KWH

    def _solar_forecast_period_revision_kwh(self, now: datetime) -> float | None:
        """kWh the dated forecast moved since the plan read it, or None.

        Hour by hour from now to the end of tomorrow, the old and the new
        forecast over the same hours: hours gone by are in neither, so the sun
        shining is not a revision, and neither is what the panels produced.
        None without dated periods on both sides (the caller's scalar rule).
        """
        reference = getattr(self._controller, "_dp_last_eval_solar_periods", None)
        solar_input = self._read_remaining_solar_input(now=now, update_controller=False)
        current = solar_input.periods if solar_input is not None else None
        if not reference or not current:
            return None
        if current == reference:
            return 0.0
        timezone = solar_forecast_local_timezone(self._hass, self._controller, now)
        local = now.replace(tzinfo=timezone) if now.tzinfo is None else now.astimezone(timezone)
        end = (
            local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
        ).timestamp()
        start = local.timestamp()
        moved = 0.0
        while start < end:
            hour_end = min(start + 3600.0, end)
            moved += abs(
                period_overlap_energy(current, start, hour_end)
                - period_overlap_energy(reference, start, hour_end)
            )
            start = hour_end
        return moved

    def _prices_reach_beyond_today(self, now: datetime) -> bool:
        """True once the known price slots extend past today into tomorrow.

        ``get_future_price_slots`` defaults to today-only semantics
        (``_filter_future_slots``), so an explicit horizon spanning tomorrow
        must be passed here or a provider's next-day publication would never
        be seen.
        """
        end_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        slots = self.get_future_price_slots(horizon_end=end_of_day + timedelta(days=1))
        if not slots:
            return False
        return max(slot.end for slot in slots) > end_of_day

    def _is_price_publication_reeval(self, now: datetime) -> bool:
        """Return True when tomorrow's prices just became known.

        The 00:05 balance can only see today's prices, so overnight energy
        gets assigned to today's slots even when tomorrow's small hours turn
        out cheaper. Once the provider publishes the next day (around 13:00
        CET), replanning lets that overnight energy move to the cheaper
        slots. Once per day, tracked by date like its siblings.

        Unlike its siblings, this one *is* guarded by
        ``_current_price_slot_active``: the new data does not invalidate a
        charge already running, so there is no reason to disturb it — wait
        for the slot to end before replanning.
        """
        controller = self._controller
        if getattr(controller, "_dp_price_publication_reeval_date", None) == now.date():
            return False
        # A re-plan of a day already planned: a feed that always holds
        # tomorrow (a fixed-tariff template) "published" it at midnight,
        # before the 00:05 evaluation, which disarms it when it sees tomorrow.
        if getattr(controller, "_dynamic_pricing_evaluated_date", None) != now.date():
            return False
        if getattr(controller, "_current_price_slot_active", False):
            return False
        return self._prices_reach_beyond_today(now)

    def _refresh_solar_forecast_reference(self, now: datetime) -> None:
        """Re-arm the forecast trigger against the values this plan was built on.

        Called from every path that rebuilds the plan, so a re-evaluation that
        already accounts for the current forecast does not immediately trigger
        another one. Both halves of the projection are stored together; an
        unusable reading keeps the previous pair rather than replacing it with a
        phantom zero the sensor's recovery would then read as a fresh jump.
        The dated periods are kept the same way, for the period comparison:
        the ones the plan was built on, else the last read's.
        """
        decision = getattr(self._controller, "_last_decision_data", None) or {}
        periods = decision.get("solar_forecast_periods") or getattr(
            self._controller, "solar_forecast_periods", None
        )
        if periods and "learned_profile_periods" in str(
            decision.get("solar_forecast_conversion")
        ):
            # Tomorrow's sun is the learned one, which no reading of the sensor
            # carries: left in, it is a revision every time it is compared.
            timezone = solar_forecast_local_timezone(self._hass, self._controller, now)
            local = now.replace(tzinfo=timezone) if now.tzinfo is None else now.astimezone(timezone)
            tomorrow = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            periods = tuple(period for period in periods if period.start < tomorrow)
        if periods:
            self._controller._dp_last_eval_solar_periods = periods
        current = self._read_remaining_solar_reading(now)
        produced = self._read_solar_produced_today_kwh(now)
        if current is None or produced is None:
            return
        self._controller._dp_last_eval_solar_remaining_kwh = current
        self._controller._dp_last_eval_solar_produced_kwh = produced

    def _read_excluded_demand_claim_kwh(self) -> float | None:
        """Raw excluded-device claim reading, or None when unavailable."""
        external_loads = getattr(self._controller, "_external_loads", None)
        if external_loads is None:
            return None
        value = external_loads.claimable_solar_demand_kwh()
        if value is None:
            return None
        return max(0.0, float(value))

    def _refresh_excluded_demand_reference(self) -> None:
        """Re-arm the claim trigger against the reading this plan was built on.

        Called from the paths that rebuild the plan on top of a claim, so a
        re-evaluation that already accounts for the current claim does not
        immediately trigger another one. The other ``_last_decision_data``
        assignments leave the reference alone. The trigger also moves it when
        it fires, so a rebuild that fails before reaching this call cannot make
        the same move fire again.

        An unavailable sensor keeps the previous reference instead of dropping
        it to zero: ``_is_excluded_demand_reeval`` already refuses to fire while
        the reading is ``None``, so nothing is missed, and a transient blip can
        no longer make the sensor's return read as a full-value jump.
        """
        current = self._read_excluded_demand_claim_kwh()
        if current is not None:
            self._controller._dp_last_eval_excluded_claim_kwh = current

    @staticmethod
    def _get_consumed_today_kwh(controller, now: datetime) -> tuple[float, bool, str]:
        """Return today's full-day home consumption for remaining forecasts.

        ``_daily_home_energy_kwh`` is the user-facing total since midnight and
        is the preferred value to subtract from the daily forecast. The adjusted
        ``_household_energy_accumulator`` now covers the same full day and remains
        the startup/reload fallback.
        """
        sources = (
            (
                "daily_home_energy",
                "_daily_home_energy_date",
                "_daily_home_energy_kwh",
            ),
            (
                "household_full_day",
                "_household_accumulator_date",
                "_household_energy_accumulator",
            ),
        )
        for source, date_attr, value_attr in sources:
            if getattr(controller, date_attr, None) != now.date():
                continue
            try:
                value = float(getattr(controller, value_attr, 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0.0:
                return value, True, source
        return 0.0, False, "none"

    def _profile_remaining_consumption(
        self,
        start: datetime,
        end: datetime,
    ):
        """Return the learned profile or its explicit daily fallback."""
        tracker = getattr(self._controller, "_consumption_tracker", None)
        profile = getattr(tracker, "consumption_profile", None)
        if profile is None or end <= start:
            return None
        try:
            if start.tzinfo is None:
                current = getattr(profile, "_timezone", lambda: None)()
                start = start.replace(tzinfo=current)
            if end.tzinfo is None:
                end = end.replace(tzinfo=start.tzinfo)
            forecast = tracker.forecast_consumption_between(
                start, end, fallback="legacy_daily"
            )
            if forecast.source in {"profile", "legacy_daily", "vacation_baseline"}:
                return forecast
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Pricing: profile forecast failed: %s", exc)
        return None

    async def _evaluate_remaining_grid_charging(
        self,
        *,
        now: datetime | None = None,
        horizon_end: datetime | None = None,
    ) -> dict:
        """Evaluate the energy still needed before the end of the horizon.

        The scheduled 00:05 evaluation intentionally uses the complete daily
        consumption and solar forecasts.  Every later calendar reconstruction
        and the live pre-slot gate call this path so energy already consumed or
        produced is never counted a second time.
        """
        controller = self._controller
        tracker = getattr(controller, "_consumption_tracker", None)
        get_average = getattr(tracker, "get_dynamic_base_consumption", None)
        if tracker is None or not callable(get_average):
            # A partially initialised entry cannot calculate a trustworthy
            # remaining horizon.  Use a zero-consumption, zero-solar override
            # rather than falling back to the full-day balance and silently
            # double-counting today's energy.
            return await controller._should_activate_grid_charging(
                consumption_override_kwh=0.0,
                solar_forecast_override_kwh=0.0,
            )

        now = now or self._now()
        horizon_end = horizon_end or self.energy_horizon_end(now)
        now_h =now.hour + now.minute / 60.0 + now.second / 3600.0
        end_of_day = now.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        ) + timedelta(days=1)
        hours_to_horizon_end = max(
            0.0, (horizon_end - now).total_seconds() / 3600.0
        )
        overnight_hours = max(
            0.0, (horizon_end - end_of_day).total_seconds() / 3600.0
        )
        avg_daily_kwh = await get_average()
        consumed_today_kwh, accumulator_ready, consumption_source = (
            self._get_consumed_today_kwh(controller, now)
        )
        get_window_hours = getattr(
            tracker, "get_consumption_window_hours_per_day", None
        )
        get_remaining_window_hours = getattr(
            tracker, "consumption_window_hours_in_range", None
        )
        if consumption_source == "daily_home_energy":
            # The live source is a full-day counter, so keep the projection on
            # the same 24-hour basis instead of applying a battery-window
            # profile to it.
            window_hours_per_day = 24.0
            today_remaining_window_hours = 24.0 - now_h
            overnight_window_hours = overnight_hours
        else:
            window_hours_per_day = (
                get_window_hours() if callable(get_window_hours) else 24.0
            )
            today_remaining_window_hours = (
                get_remaining_window_hours(now_h, 24.0)
                if callable(get_remaining_window_hours)
                else 24.0 - now_h
            )
            overnight_window_hours = (
                get_remaining_window_hours(0.0, overnight_hours)
                if callable(get_remaining_window_hours)
                else overnight_hours
            )
        remaining_window_hours = (
            today_remaining_window_hours + overnight_window_hours
        )
        overnight_consumption_kwh = 0.0
        profile_forecast = self._profile_remaining_consumption(now, horizon_end)
        if profile_forecast is not None:
            remaining_consumption_kwh = profile_forecast.energy_kwh
            fallback_correction_kwh = 0.0
            if profile_forecast.source == "legacy_daily" and accumulator_ready:
                historical_rate = (
                    avg_daily_kwh / window_hours_per_day
                    if window_hours_per_day > 0.0
                    else 0.0
                )
                overnight_consumption_kwh = (
                    historical_rate * overnight_window_hours
                )
                # The average the correction compares with knows nothing of the
                # announced extra: set it aside or it would be corrected away.
                extra_kwh = getattr(profile_forecast, "extra_kwh", 0.0)
                night_extra_kwh = getattr(
                    self._profile_remaining_consumption(end_of_day, horizon_end),
                    "extra_kwh",
                    0.0,
                )
                # The hours already gone had their part of it in today's meter.
                past_extra_kwh = getattr(
                    self._profile_remaining_consumption(
                        end_of_day - timedelta(days=1), now
                    ),
                    "extra_kwh",
                    0.0,
                )
                today_baseline_kwh = max(
                    0.0,
                    remaining_consumption_kwh - extra_kwh - overnight_consumption_kwh,
                )
                (
                    today_remaining_kwh,
                    fallback_correction_kwh,
                ) = adjust_remaining_fallback_energy(
                    today_baseline_kwh,
                    avg_daily_kwh + past_extra_kwh,
                    consumed_today_kwh,
                    now_h,
                )
                overnight_consumption_kwh = max(
                    0.0, overnight_consumption_kwh + night_extra_kwh
                )
                remaining_consumption_kwh = overnight_consumption_kwh + max(
                    0.0, today_remaining_kwh + extra_kwh - night_extra_kwh
                )
            else:
                # Every other source takes its total straight from the forecast
                # over the whole horizon, so slice the same call for the
                # overnight leg rather than re-deriving it from the average.
                overnight_forecast = self._profile_remaining_consumption(
                    end_of_day, horizon_end
                )
                overnight_consumption_kwh = (
                    overnight_forecast.energy_kwh
                    if overnight_forecast is not None
                    else 0.0
                )
            consumption_rate_kwh_h = (
                remaining_consumption_kwh / remaining_window_hours
                if remaining_window_hours > 0
                else 0.0
            )
            consumption_scope = (
                "remaining_profile"
                if profile_forecast.source == "profile"
                else "remaining_fallback"
            )
        else:
            fallback_correction_kwh = 0.0
            remaining_consumption_kwh, consumption_rate_kwh_h = (
                self._project_remaining_consumption(
                    now_h,
                    consumed_today_kwh,
                    avg_daily_kwh,
                    hours_to_horizon_end,
                    accumulator_ready=accumulator_ready,
                    window_hours_per_day=window_hours_per_day,
                    remaining_window_hours=remaining_window_hours,
                    today_remaining_window_hours=today_remaining_window_hours,
                )
            )
            # The rate the helper returns is its own historical rate, already
            # sanitised, and the overnight leg is priced at exactly that.
            overnight_consumption_kwh = (
                consumption_rate_kwh_h * overnight_window_hours
            )
            consumption_scope = "remaining"
        # Keep the scalar helper as the compatibility seam used by existing
        # callers/tests; read the richer contract separately for dated periods.
        remaining_solar_kwh = self._remaining_solar_today_kwh(now)
        solar_forecast_input = self._read_remaining_solar_input(now=now)
        # A planning horizon past the control one (#710) also covers tomorrow's
        # sun; the plan builder adds the same dated periods to the unextended
        # input kept in the decision, so the two stay equal.
        balance_solar_kwh = remaining_solar_kwh
        planning_extended = horizon_end > self.energy_horizon_end(now)
        if planning_extended:
            solar_forecast_input = self._with_learned_periods(solar_forecast_input, now)
        if (
            solar_forecast_input is not None
            and solar_forecast_input.periods
            and planning_extended
        ):
            balance_solar_kwh += solar_forecast_period_energy_between(
                solar_forecast_input.periods,
                end_of_day,
                horizon_end,
                timezone=solar_forecast_local_timezone(self._hass, controller, now),
            )

        if horizon_end < end_of_day:
            # Only the solar before the horizon can cover its demand: the
            # rest of today's forecast belongs to the next window's balance.
            in_horizon_kwh = None
            if solar_forecast_input is not None and solar_forecast_input.periods:
                in_horizon_kwh = solar_forecast_period_energy_between(
                    solar_forecast_input.periods,
                    now,
                    horizon_end,
                    timezone=solar_forecast_local_timezone(
                        self._hass, controller, now
                    ),
                )
            elif remaining_solar_kwh > 0:
                _forecast_kwh, fraction, _consumption = (
                    self._curtailment_forecast_model(now)
                )
                if fraction is not None:
                    end_h = (horizon_end - now.replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )).total_seconds() / 3600.0
                    done_now = fraction(now_h)
                    rest = 1.0 - done_now
                    if rest > 1e-6:
                        share = max(0.0, fraction(end_h) - done_now)
                        in_horizon_kwh = remaining_solar_kwh * min(1.0, share / rest)
            if in_horizon_kwh is not None:
                remaining_solar_kwh = balance_solar_kwh = in_horizon_kwh

        decision = await controller._should_activate_grid_charging(
            consumption_override_kwh=remaining_consumption_kwh,
            solar_forecast_override_kwh=balance_solar_kwh,
        )
        # Keep explicit diagnostics for the pre-slot notification and future
        # consumers while preserving the legacy avg_consumption_kwh field.
        decision["consumption_scope"] = consumption_scope
        decision["daily_avg_consumption_kwh"] = avg_daily_kwh
        decision["consumed_today_kwh"] = consumed_today_kwh
        decision["remaining_consumption_kwh"] = remaining_consumption_kwh
        decision["consumption_fallback_correction_kwh"] = fallback_correction_kwh
        decision["remaining_solar_kwh"] = remaining_solar_kwh
        if solar_forecast_input is not None and solar_forecast_input.source != "fallback":
            decision["solar_forecast_input"] = solar_forecast_input
            decision["solar_forecast_original_source"] = solar_forecast_input.original_source
            decision["solar_forecast_conversion"] = solar_forecast_input.conversion
            decision["solar_forecast_periods"] = solar_forecast_input.periods
        decision["consumption_rate_kwh_h"] = consumption_rate_kwh_h
        decision["consumption_accumulator_ready"] = accumulator_ready
        decision["consumption_accumulator_source"] = consumption_source
        decision["consumption_forecast_source"] = (
            profile_forecast.source if profile_forecast is not None else "legacy_daily"
        )
        decision["profile_coverage_ratio"] = (
            profile_forecast.coverage_ratio if profile_forecast is not None else 0.0
        )
        decision["profile_days"] = (
            profile_forecast.total_days if profile_forecast is not None else 0
        )
        decision["profile_fallback_reason"] = (
            profile_forecast.fallback_reason if profile_forecast is not None else "profile_not_mature"
        )
        decision["solar_forecast_source"] = getattr(
            controller,
            "solar_forecast_diagnostic_source",
            getattr(controller, "solar_forecast_source", None),
        )
        decision["energy_horizon_end"] = horizon_end
        decision["overnight_consumption_kwh"] = overnight_consumption_kwh
        # An extended planning horizon (#710) covers all of tomorrow, so a 00:00
        # end is tomorrow's midnight and the overnight leg is a whole day; the
        # notification needs this to label the figures (#721).
        decision["planning_horizon_extended"] = planning_extended
        decision["tomorrow_solar_kwh"] = max(
            0.0, balance_solar_kwh - remaining_solar_kwh
        )
        return decision

    async def _current_horizon_grid_charging_decision(
        self, *, now: datetime | None = None
    ) -> dict:
        """Evaluate direct Time Slot/Real-Time Price gates coherently.

        These paths run during the day rather than solely at 00:05. When a
        provider supplies ``remaining today``, pair it with remaining load too.
        """
        if (
            get_configured_solar_forecast_sensor(
                self._controller, "remaining"
            )
            or getattr(
                getattr(self._controller, "_consumption_tracker", None),
                "consumption_profile",
                None,
            ) is not None
        ):
            current = now or self._now()
            mode = getattr(self._controller, "predictive_charging_mode", None)
            if mode == PREDICTIVE_MODE_TIME_SLOT:
                horizon_end, _ = self._time_slot_horizon_end(current)
            elif mode == PREDICTIVE_MODE_REALTIME_PRICE:
                horizon_end = self.energy_horizon_end(current)
            else:
                horizon_end = current.replace(
                    hour=0, minute=0, second=0, microsecond=0
                ) + timedelta(days=1)
            return await self._evaluate_remaining_grid_charging(
                now=current,
                horizon_end=horizon_end,
            )
        return await self._controller._should_activate_grid_charging()

    @staticmethod
    def _project_remaining_consumption(
        now_h: float,
        consumed_today_kwh: float,
        avg_daily_kwh: float,
        hours_to_horizon_end: float,
        *,
        accumulator_ready: bool = True,
        window_hours_per_day: float = 24.0,
        remaining_window_hours: float | None = None,
        today_remaining_window_hours: float | None = None,
    ) -> tuple[float, float]:
        """Estimate consumption through the horizon end, plus the rate used.

        A warm same-day accumulator provides today's historical unspent energy.
        It is never allowed below today's normal time-prorated remainder, which
        avoids underestimating a day whose load was concentrated earlier. The
        overnight leg is always added at the historical rate, so consumption
        already observed today cannot reduce tomorrow's pre-sunrise demand.

        A cold, missing, or previous-day accumulator cannot say how much of the
        average has already elapsed. In that case use the historical hourly rate
        for the full remaining horizon. Returns ``(remaining_kwh,
        rate_kwh_per_h)``.
        """
        try:
            now_h = min(24.0, max(0.0, float(now_h)))
        except (TypeError, ValueError):
            now_h = 0.0
        try:
            avg_daily_kwh = max(0.0, float(avg_daily_kwh))
        except (TypeError, ValueError):
            avg_daily_kwh = 0.0
        if not math.isfinite(avg_daily_kwh):
            avg_daily_kwh = 0.0
        try:
            hours_to_horizon_end = max(0.0, float(hours_to_horizon_end))
        except (TypeError, ValueError):
            hours_to_horizon_end = 0.0
        if not math.isfinite(hours_to_horizon_end):
            hours_to_horizon_end = 0.0
        hours_to_midnight = 24.0 - now_h
        try:
            window_hours_per_day = min(
                24.0, max(0.0, float(window_hours_per_day))
            )
        except (TypeError, ValueError):
            window_hours_per_day = 24.0
        if not math.isfinite(window_hours_per_day):
            window_hours_per_day = 24.0
        if remaining_window_hours is None:
            remaining_window_hours = hours_to_horizon_end
        try:
            remaining_window_hours = max(0.0, float(remaining_window_hours))
        except (TypeError, ValueError):
            remaining_window_hours = hours_to_horizon_end
        if not math.isfinite(remaining_window_hours):
            remaining_window_hours = hours_to_horizon_end
        if today_remaining_window_hours is None:
            today_remaining_window_hours = min(
                remaining_window_hours, hours_to_midnight
            )
        try:
            today_remaining_window_hours = min(
                window_hours_per_day,
                max(0.0, float(today_remaining_window_hours)),
            )
        except (TypeError, ValueError):
            today_remaining_window_hours = min(
                remaining_window_hours, hours_to_midnight
            )
        if not math.isfinite(today_remaining_window_hours):
            today_remaining_window_hours = min(
                remaining_window_hours, hours_to_midnight
            )
        overnight_window_hours = max(
            0.0, remaining_window_hours - today_remaining_window_hours
        )

        historical_rate = (
            avg_daily_kwh / window_hours_per_day
            if window_hours_per_day > 0.0
            else 0.0
        )
        normal_today = historical_rate * today_remaining_window_hours
        overnight = historical_rate * overnight_window_hours

        if not accumulator_ready:
            return normal_today + overnight, historical_rate

        try:
            consumed_today_kwh = max(0.0, float(consumed_today_kwh))
        except (TypeError, ValueError):
            consumed_today_kwh = 0.0
        if not math.isfinite(consumed_today_kwh):
            consumed_today_kwh = 0.0
        historical_remainder = max(0.0, avg_daily_kwh - consumed_today_kwh)
        return max(historical_remainder, normal_today) + overnight, historical_rate

    def _read_remaining_solar_input(
        self,
        *,
        now: datetime | float | None = None,
        update_controller: bool = True,
    ) -> SolarForecastInput | None:
        """Read the normalized remaining forecast, retaining dated periods."""
        try:
            return read_remaining_solar_kwh(
                self._hass,
                self._controller,
                now=now,
                update_controller=update_controller,
            )
        except (AttributeError, TypeError, ValueError):
            return None

    def _remaining_solar_today_kwh(self, now_h: datetime | float) -> float:
        """Solar generation still expected today (kWh), from the forecast sensor.

        A native remaining sensor or dated provider periods are exact. A
        legacy whole-day scalar is mapped over the remaining solar curve rather
        than reduced by actual production, because missed morning forecast must
        not be moved into the evening. Before production could plausibly have
        started, the full forecast remains available for the SOC-drop
        re-evaluation (#411), which otherwise booked cheap grid slots for a
        "deficit" that solar covers.
        After the cutoff hour with no production seen, keep the conservative
        0 (solar sensor likely broken; better to book the slots than run dry).
        """
        solar_input = self._read_remaining_solar_input(now=now_h)
        return solar_input.remaining_kwh if solar_input is not None else 0.0

    # =========================================================================
    # DYNAMIC PRICING: Control loop handler
    # =========================================================================

    def _active_predictive_targets_pending(self) -> bool:
        """Return whether a live per-battery target still has charge headroom."""
        targets = getattr(self._controller, "_predictive_charge_target_soc", None)
        if not targets:
            return False
        for coordinator, target in targets.items():
            data = getattr(coordinator, "data", None)
            if not self._opportunistic_battery_eligible(coordinator):
                continue
            try:
                if float(data.get("battery_soc", 0.0) or 0.0) < float(target):
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _mark_decision_spent(self) -> None:
        """Record that a charge ran to the target sized from its decision.

        Compared by identity: every evaluation assigns a new decision dict, so
        one taken after the target was built never matches. That newer
        decision saw the delivered energy and is not spent, which is also why
        the marker needs no reset at midnight or on disable.
        """
        controller = self._controller
        controller._dp_spent_decision = getattr(
            controller, "_predictive_target_decision", None
        )

    def _decision_already_charged(self, slot: PriceSlot) -> bool:
        """Return whether a charge already spent the decision ``slot`` would use.

        A slot without its own quota targets the live SOC plus the decision's
        ``planned_grid_charge_kwh``, which was sized from the SOC at evaluation
        time. Once a charge has run to a target built from that decision,
        adding the same figure to the now higher SOC would buy it again.
        """
        controller = self._controller
        schedule = getattr(controller, "_dynamic_pricing_schedule", None)
        if schedule is None:
            return False
        if getattr(schedule, "chronological_planning_active", False) and (
            slot in getattr(schedule, "slot_energy_targets_kwh", {})
        ):
            return False
        decision = getattr(controller, "_last_decision_data", None)
        return decision is not None and decision is getattr(
            controller, "_dp_spent_decision", None
        )

    async def _refresh_spent_decision(self, slot: PriceSlot, now: datetime) -> None:
        """Re-run the pre-slot gate for a deficit slot whose decision is spent.

        The regular gate runs an hour ahead and skips while a slot charges, so
        a slot that follows another closely is otherwise entered on a balance
        taken before that energy was delivered.
        """
        schedule = getattr(self._controller, "_dynamic_pricing_schedule", None)
        if schedule is None or not getattr(schedule, "charging_needed", False):
            return
        if not getattr(schedule, "deficit_charging_needed", schedule.charging_needed):
            return
        if schedule.purpose_for(slot) not in {
            SLOT_PURPOSE_DEFICIT,
            SLOT_PURPOSE_COMBINED,
        }:
            return
        if not self._decision_already_charged(slot):
            return
        # ponytail: the #341 and solar-forecast triggers are not re-armed here.
        # This refresh never rebuilds the calendar, so leaving their references
        # alone keeps a slow drift during a long run able to trigger the
        # rebuild that can add or withdraw slots.
        await self._reevaluate_slot_purpose(
            slot, now, notify=False, rearm_triggers=False
        )
        _LOGGER.info(
            "Dynamic pricing: remaining balance re-evaluated for slot %s, "
            "%.2f kWh still planned",
            slot.start.strftime("%H:%M"),
            float(
                (self._controller._last_decision_data or {}).get(
                    "planned_grid_charge_kwh", 0.0
                )
                or 0.0
            ),
        )

    def _weekly_charge_window(self, now: datetime) -> tuple[datetime | None, bool]:
        """(end of the weekly full-charge window, whether it is the night after)."""
        manager = getattr(self._controller, "_weekly_charge_mgr", None)
        window_end = getattr(manager, "window_end", None)
        overnight = getattr(manager, "in_overnight_extension", None)
        if not callable(window_end) or not callable(overnight):
            return None, False
        try:
            return window_end(now), bool(overnight(now))
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Weekly full charge window unavailable: %s", err)
            return None, False

    def _deficit_slot_has_work(self) -> bool:
        """Return whether a battery is still below the active deficit target.

        A probe: the target is built quietly and discarded, so the handler
        still builds its own when the slot is taken. A slot sized from a
        balance that needs nothing would otherwise start, stop on its first
        cycle and write an idle command in between. Judged like
        ``_get_available_batteries``: on the least full pack, and toward the
        charge ceiling when there is no deficit target.
        """
        controller = self._controller
        compute = getattr(controller, "_compute_predictive_target_soc", None)
        if not callable(compute):
            # Lightweight controller stand-ins; the handler decides as before.
            return True
        sized_from = getattr(controller, "_predictive_target_decision", None)
        targets = compute(log=False)
        controller._predictive_deficit_target_soc = None
        controller._predictive_target_decision = sized_from
        # Called unbound on the lightweight stand-ins, like ``compute`` above.
        ceiling = getattr(controller, "_charge_ceiling_soc", None)
        for coordinator in getattr(controller, "coordinators", []):
            if not self._opportunistic_battery_eligible(coordinator):
                continue
            if targets is None:
                target = float(
                    ceiling(coordinator) if callable(ceiling) else coordinator.max_soc
                )
            elif coordinator in targets:
                target = float(targets[coordinator])
            else:
                continue
            if (
                target >= 100.0
                and coordinator.traits.bms_owns_top_cutoff
                and MaxSocChargeManager._taper_enabled(coordinator)
            ):
                # ponytail: at a 100% ceiling a Venus A/D may keep charging to
                # its BMS cutoff past a reported full SOC. That check prepares
                # retry state, so the probe cannot ask it; the handler decides.
                # Charge hysteresis, per-battery blockers and a detected BMS
                # cutoff are not mirrored either: each only makes the probe
                # take a slot the handler then stops, as before this check.
                return True
            try:
                soc = float(coordinator.data.get("battery_soc", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if soc_vs_ceiling(coordinator, soc) < target:
                return True
        return False

    def _room_below_ceiling_kwh(self) -> float:
        """Energy the eligible batteries can still take before their charge ceiling.

        Read straight from the live SOC, unlike ``_deficit_slot_has_work``,
        which judges the slot running now and rebuilds its deficit target.
        """
        controller = self._controller
        # Called unbound on the lightweight stand-ins, like the probe above.
        ceiling = getattr(controller, "_charge_ceiling_soc", None)
        room = 0.0
        for coordinator in getattr(controller, "coordinators", []):
            if not self._opportunistic_battery_eligible(coordinator):
                continue
            data = coordinator.data
            try:
                soc = float(data.get("battery_soc", 0.0) or 0.0)
                capacity = max(0.0, float(data.get("battery_total_energy", 0.0) or 0.0))
                target = float(
                    ceiling(coordinator) if callable(ceiling) else coordinator.max_soc
                )
            except (TypeError, ValueError, AttributeError):
                continue
            room += max(0.0, target - soc_vs_ceiling(coordinator, soc)) / 100.0 * capacity
        return room

    async def _hand_over_dynamic_price_slot(
        self, slot: PriceSlot, now: datetime
    ) -> None:
        """Move a running charge into the directly following selected slot.

        Only the per-slot runtime state is renewed: the charge keeps its
        physical ownership and controller state, so the boundary sends no idle
        command. When the new slot has nothing left to do, the slot stops the
        way it would at the end of a selected run.
        """
        controller = self._controller
        self._carry_over_slot_shortfall(
            getattr(controller, "_active_dynamic_price_slot", None),
            incoming=slot,
            now=now,
        )
        self._mark_decision_spent()
        completed = slot.start in getattr(controller, "_dp_completed_slots", set())
        if not completed:
            await self._refresh_spent_decision(slot, now)
        purpose = None if completed else self._effective_slot_purpose(slot)
        if purpose is not None:
            controller._active_dynamic_price_slot = slot
            controller._active_dynamic_slot_purpose = purpose
            controller._predictive_charge_target_soc = None
            controller._predictive_deficit_target_soc = None
            controller._curtailment_opportunistic_target_soc = None
            controller._curtailment_opportunity_limited = False
            if purpose == SLOT_PURPOSE_DEFICIT and not self._deficit_slot_has_work():
                controller._dp_completed_slots.add(slot.start)
                purpose = None
        if purpose is None:
            await self._stop_dynamic_price_slot("next_slot_not_needed", write_idle=False)
            return
        _LOGGER.info(
            "Dynamic pricing: continuing into %s slot %s",
            purpose,
            slot.start.strftime("%H:%M"),
        )

    def _carry_over_held_slots(self, now: datetime) -> None:
        """Carry the quota of booked slots a charge block held to their end.

        A deficit slot that a charge blocker (Solar Charge Delay, a user
        no-charge window, ...) holds for its whole length is never entered, so
        the end-of-slot carry-over never ran and its energy was silently lost.
        The planner cannot leave such slots out in advance: the delay is
        re-decided from the live solar balance every cycle. Once a held slot
        is over, its whole planned quota moves to later slots before its
        deadline, or is reported as a shortfall.

        The first cycle past a held slot's end usually falls inside the next
        slot already (contiguous cheap hours are the common case), so the
        running slot is passed on as ``incoming``: it can still take the
        energy for the time it has left.
        """
        controller = self._controller
        held = getattr(controller, "_dp_held_slots", None)
        if not held:
            return
        schedule = getattr(controller, "_dynamic_pricing_schedule", None)
        selected = getattr(schedule, "selected_slots", None) or []
        by_start = {slot.start: slot for slot in selected}
        completed = getattr(controller, "_dp_completed_slots", set())
        # A running slot that is already completed is not entered again, so
        # energy carried into it would never be charged.
        running = next(
            (
                slot
                for slot in selected
                if slot.start <= now < slot.end and slot.start not in completed
            ),
            None,
        )
        targets_kwh = getattr(schedule, "slot_energy_targets_kwh", {}) or {}
        room_kwh: float | None = None
        for start in sorted(held):
            slot = by_start.get(start)
            if slot is None:
                held.discard(start)  # re-planned away
                continue
            if now < slot.end:
                continue
            held.discard(start)
            if start in completed:
                continue
            quota = float(targets_kwh.get(slot, 0.0) or 0.0)
            if quota <= 0.01:
                continue
            completed.add(start)
            if room_kwh is None:
                # The battery may have filled during the hold (solar), or sat
                # at its ceiling all along: carry no more than it can take
                # right now, so no shortfall is reported for energy it has no
                # room for. What later slots already plan is not subtracted:
                # the house drains the battery before they run, so that room
                # comes back and the held energy is still needed.
                room_kwh = self._room_below_ceiling_kwh()
            quota = min(quota, room_kwh)
            room_kwh -= quota
            if quota <= 0.01:
                _LOGGER.debug(
                    "Dynamic pricing: held slot %s ended with no room left to "
                    "charge; nothing to carry",
                    slot.start.strftime("%H:%M"),
                )
                continue
            _LOGGER.info(
                "Dynamic pricing: slot %s was held by a charge block for its "
                "whole length; carrying %.2f kWh to later slots",
                slot.start.strftime("%H:%M"),
                quota,
            )
            self._carry_over_slot_shortfall(
                slot, incoming=running, shortfall_kwh=quota, now=now
            )

    def _carry_over_slot_shortfall(
        self,
        active_slot: PriceSlot | None,
        *,
        incoming: PriceSlot | None = None,
        shortfall_kwh: float | None = None,
        now: datetime | None = None,
    ) -> None:
        """Move a finished slot's undelivered quota to later slots before its deadline.

        ``incoming`` is the slot a running charge is handed to, or the slot
        already running when a held slot is settled: it has started, but can
        still take energy for the time it has left. ``shortfall_kwh`` overrides
        the shortfall read from the live per-battery targets (a slot that never
        started has none).
        """
        if now is None:
            now = self._now()
        controller = self._controller
        schedule = getattr(controller, "_dynamic_pricing_schedule", None)
        if (
            active_slot is not None
            and schedule is not None
            and getattr(schedule, "chronological_planning_active", False)
            and active_slot in schedule.slot_energy_targets_kwh
        ):
            targets = getattr(controller, "_predictive_deficit_target_soc", None) or {}
            # 2.0.0 optimizer plans carry only what the plan expected and the
            # battery did not store: not the step a "to the end" slot asks on
            # top, and not the last whole percent the truncated reading hides.
            plan_efficiency = getattr(schedule, "plan_charge_efficiency", None)
            to_end = active_slot in getattr(schedule, "slot_charge_to_end", ())
            shortfall = 0.0
            for coordinator, target_soc in targets.items():
                data = getattr(coordinator, "data", None) or {}
                capacity = max(0.0, float(data.get("battery_total_energy", 0.0) or 0.0))
                current_soc = float(data.get("battery_soc", 0.0) or 0.0)
                missing = max(0.0, float(target_soc) - current_soc)
                if plan_efficiency is not None:
                    missing = max(0.0, missing - (1.0 if to_end else 0.0) - 1.0)
                shortfall += missing / 100.0 * capacity
            weekly_pending = getattr(controller, "_weekly_full_charge_pending", None)
            if to_end and callable(weekly_pending) and weekly_pending():
                # A pending weekly charge's slot ran to its end aiming at 100 %
                # (``_compute_predictive_target_soc``): its targets are the
                # whole gap, not a shortfall. The re-plans size what is left.
                shortfall = 0.0
            if shortfall_kwh is not None:
                shortfall = max(0.0, float(shortfall_kwh))
            deadline = schedule.slot_deadlines.get(active_slot)
            remaining = shortfall
            if remaining > 0.01:
                charge_w = self._planning_charge_capacity()
                for slot in sorted(schedule.selected_slots, key=lambda item: item.start):
                    if (
                        (
                            slot.start < now
                            and (incoming is None or slot.start != incoming.start)
                        )
                        or slot == active_slot
                        or (deadline is not None and slot.end > deadline)
                    ):
                        continue
                    start = max(slot.start, now)
                    hours_left = (slot.end - start).total_seconds() / 3600.0
                    # A planned load (evcc) in the slot takes its share of the import cap.
                    power_kw = min(self._ceiling_left_w([(start, slot.end)]), charge_w) / 1000.0
                    capacity = power_kw * max(0.0, hours_left) * (
                        plan_efficiency or CHARGE_EFFICIENCY
                    )
                    current = float(schedule.slot_energy_targets_kwh.get(slot, 0.0) or 0.0)
                    take = min(remaining, max(0.0, capacity - current))
                    if take <= 0:
                        continue
                    schedule.slot_energy_targets_kwh[slot] = current + take
                    remaining -= take
                    if remaining <= 0.01:
                        break
            if remaining > 0.01:
                schedule.deadline_shortfall_kwh += remaining
                schedule.total_shortfall_kwh += remaining
                if isinstance(getattr(controller, "_last_decision_data", None), dict):
                    controller._last_decision_data["deadline_shortfall_kwh"] = round(
                        schedule.deadline_shortfall_kwh, 3
                    )
                    controller._last_decision_data["total_shortfall_kwh"] = round(
                        schedule.total_shortfall_kwh, 3
                    )
                _LOGGER.warning(
                    "Dynamic pricing: %.2f kWh not delivered before deadline %s",
                    remaining,
                    deadline.isoformat() if deadline is not None else "unknown",
                )

    async def _stop_dynamic_price_slot(
        self, reason: str, *, write_idle: bool = True
    ) -> None:
        """Stop a live price-slot charge and return battery ownership safely."""
        controller = self._controller
        if reason == "slot_ended":
            self._carry_over_slot_shortfall(
                getattr(controller, "_active_dynamic_price_slot", None)
            )
        self._mark_decision_spent()
        controller._current_price_slot_active = False
        controller._grid_charging_initialized = False
        controller.grid_charging_active = False
        controller._active_dynamic_slot_purpose = None
        controller._active_dynamic_price_slot = None
        controller._predictive_charge_target_soc = None
        controller._curtailment_opportunistic_target_soc = None
        controller._predictive_deficit_target_soc = None
        controller._curtailment_opportunity_limited = False
        self._reset_predictive_demand_runtime()
        controller.previous_power = 0
        controller.previous_error = 0
        controller.first_execution = True
        if write_idle:
            for coordinator in getattr(controller, "coordinators", []):
                if getattr(coordinator, "battery_manual_mode_enabled", False):
                    continue
                if not can_take_setpoint(coordinator):
                    continue
                await controller._set_battery_power(coordinator, 0, 0)
        _LOGGER.info("Dynamic pricing: stopped active slot (%s)", reason)
        if self._slot_start_shown:
            await self._release_slot_start_card()

    async def _release_slot_start_card(self) -> None:
        """#955: the start notice took the plan's card; give it back, or
        "STARTED" stays up through the hold that follows. Dismissed first, so
        a muted plan category leaves no card behind."""
        self._slot_start_shown = False
        await async_dismiss(
            self._hass, f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation"
        )
        self._last_dp_notification_key = None
        controller = self._controller
        if (
            not getattr(controller, "predictive_charging_enabled", True)
            or getattr(controller, "predictive_charging_overridden", False)
            or getattr(controller, "predictive_charging_mode", PREDICTIVE_MODE_DYNAMIC_PRICING)
            != PREDICTIVE_MODE_DYNAMIC_PRICING
        ):
            return  # the plan is not in force: no card
        if self._last_dp_plan_args is not None:
            decision, schedule = self._last_dp_plan_args
            try:
                await self._send_dynamic_pricing_notification(
                    decision_data=decision, schedule=schedule
                )
            except Exception:  # noqa: BLE001 - a notice must not stop the control
                _LOGGER.debug("Restoring the plan notification failed", exc_info=True)

    async def reconcile_slot_start_card(self) -> None:
        """Once per control cycle: a slot released without the stop (manual
        override, predictive off or failed, dead meter, negative-price
        cleanup) gives the plan's card back too (#955)."""
        if self._slot_start_shown and not getattr(
            self._controller, "_current_price_slot_active", False
        ):
            await self._release_slot_start_card()

    def _mark_surplus_hold_stale(self, reason: str) -> None:
        """Ask the surplus-absorption plan to rebuild on the next control cycle."""
        manager = getattr(self._controller, "_surplus_hold_mgr", None)
        if manager is not None:
            manager.mark_stale(reason)

    def _clear_surplus_hold(self, reason: str) -> None:
        """Drop any cached surplus-absorption plan and release its blocker."""
        manager = getattr(self._controller, "_surplus_hold_mgr", None)
        if manager is not None:
            manager.clear(reason)

    async def _refresh_surplus_hold_plan(
        self, reason: str, *, force: bool = False
    ) -> None:
        """Rebuild the surplus-absorption plan, tolerating a partial controller.

        Test doubles and early startup may not carry the manager; a missing plan
        simply means no hold, which is the safe direction.
        """
        manager = getattr(self._controller, "_surplus_hold_mgr", None)
        if manager is None:
            return
        try:
            await manager.async_rebuild_plan(reason, force=force)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Surplus price hold: rebuild failed (%s): %s", reason, err)
            manager.clear("rebuild_error")

    def _dp_eval_retry_due(self, now: datetime) -> bool:
        """True when a deferred daily evaluation should be retried now."""
        controller = self._controller
        if (
            controller._dynamic_pricing_evaluated_date == now.date()
            or controller._dp_eval_retry_count <= 0
        ):
            return False
        last = getattr(controller, "_dp_eval_retry_at", None)
        if not isinstance(last, datetime) or last.date() != now.date():
            # A count left from another day, or set by a caller that did not
            # stamp it: retry now and restart the cadence from here.
            return True
        interval = timedelta(minutes=15 if now.hour == 0 else 30)
        return now - last >= interval

    async def handle_dynamic_pricing_predictive_charging(self) -> None:
        """Handle predictive charging in dynamic pricing mode (called every 2.5s)."""
        self._roll_state_log()
        now = self._now()

        # Phase 0: Keep service-based provider caches fresh.
        await self._maybe_refresh_service_prices()
        self._carry_over_held_slots(now)

        # Phase 1: Daily reset at midnight, before any trigger: an evaluation
        # in the first cycle of the day stamps today's date and the reset
        # below never ran (2026-11-17, a price-publication re-plan at 00:00).
        # After the carry-over, which still needs yesterday's slots.
        today = now.date()
        if self._controller._dynamic_pricing_evaluated_date is not None:
            if today > self._controller._dynamic_pricing_evaluated_date:
                _LOGGER.info("Dynamic pricing: new day — resetting schedule")
                if self._controller._current_price_slot_active:
                    await self._stop_dynamic_price_slot("slot_ended", write_idle=False)
                midnight = now.replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                schedule = self._controller._dynamic_pricing_schedule
                if schedule is not None:
                    retained = [
                        slot
                        for slot in schedule.selected_slots
                        if slot.start >= midnight
                    ]
                    schedule.selected_slots = retained
                    for attribute in (
                        "slot_purposes",
                        "slot_energy_targets_kwh",
                        "slot_cost_energy_kwh",
                        "slot_deadlines",
                        "slot_plan_kinds",
                    ):
                        values = getattr(schedule, attribute, None)
                        if isinstance(values, dict):
                            setattr(
                                schedule,
                                attribute,
                                {slot: values[slot] for slot in retained if slot in values},
                            )
                    if not retained:
                        self._controller._dynamic_pricing_schedule = None
                self._controller._dynamic_pricing_evaluated_date = None
                self._controller._current_price_slot_active = False
                self._controller._dp_eval_retry_count = 0
                self._controller._dp_pre_evaluated_slots = {}
                self._controller._dp_pre_evaluated_purposes = {}
                self._controller._dp_completed_slots = set()
                self._controller._active_dynamic_slot_purpose = None
                self._controller._dp_daily_avg_price = None
                self._controller._dp_arbitrage_ceiling = None
                self._controller._dp_evening_reevaluated_date = None
                self._controller._dp_last_eval_soc = None
                if self._plan_reaches_past(midnight):
                    # The plan in force decided these hours too: its orders
                    # stay until the day's own evaluation (00:05), which
                    # starts by clearing them. Dropped here, the modules
                    # decided for those minutes (2026-11-19: a battery the
                    # plan held until 06:30 discharged from 00:00 to 00:05, in
                    # the night's cheapest quarter). Only the overdue
                    # trigger's reference goes, like the other triggers'.
                    self._controller._dp_weekly_full_at = None
                else:
                    self._clear_plan_orders()
                self._controller._dp_eval_projection = None
                self._controller._dp_last_eval_excluded_claim_kwh = None
                self._controller._dp_excluded_demand_reeval_at = None
                self._controller._dp_excluded_demand_reeval_step = 0
                self._controller._dp_planned_basis = None  # the loads stay: the panel draws them
                self._controller._dp_last_eval_solar_remaining_kwh = None
                self._controller._dp_last_eval_solar_produced_kwh = None
                self._controller._dp_last_eval_solar_periods = None
                self._controller._dp_solar_forecast_reeval_at = None
                self._reset_predictive_demand_runtime()
                self.clear_curtailment_runtime("new_day")
                self._clear_surplus_hold("new_day")

        # Phase 2: Retry if prices (or the solar forecast) weren't available at
        # 00:05. Every 15 min in the first hour, then every 30 min all day:
        # a provider publishing after 01:00 used to leave the day unplanned.
        if self._dp_eval_retry_due(now):
            _LOGGER.info("Dynamic pricing: retrying evaluation (attempt %d)", self._controller._dp_eval_retry_count + 1)
            self._controller._dp_eval_retry_at = now
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )
            return

        # Phase 2.5: Pre-slot re-evaluation (1h before each upcoming slot)
        await self._check_dp_pre_slot_reevaluation()

        # Phase 2.6: Re-evaluate when solar winds down (evening): the same
        # remaining-horizon rebuild as the SOC-drop trigger, not a second evaluator.
        if self._is_evening_reevaluation_time():
            self._controller._dp_evening_reevaluated_date = now.date()
            _LOGGER.info("Dynamic pricing: evening re-evaluation of the remaining horizon")
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 2.61: Re-plan when live SOC has left the level the last balance
        # assumed, below it (#411) or above it. A full remaining-horizon rebuild, not the
        # evening top-up: the rebuild can withdraw obsolete slots as well as add
        # deadline-aware energy, which avoids the stale-plan failure from #472.
        # The rebuild refreshes _dp_last_eval_soc itself.
        elif self._is_dp_soc_drop_reeval():
            _LOGGER.info("Dynamic pricing: SOC left the plan's projected line — re-evaluating")
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 2.62: the plan had the weekly full charge done by now and it is
        # still pending (a battery behind the plan): nothing else re-plans
        # before the window closes with the plan's slots spent. Once per plan.
        elif self._is_weekly_overdue(now):
            _LOGGER.info("Dynamic pricing: weekly full charge behind the plan — re-evaluating")
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 2.65: Re-plan when a knob the balance is built on moved — a max
        # or min SOC limit, a predictive margin, the guaranteed floor. The flag
        # is set once by the config-entry listener and consumed here, so no
        # daily cap is needed. It waits until the settings have been still for
        # CONFIG_REPLAN_SETTLE_S: one click can write twice (a manual threshold
        # switch stores its starting value too) and a slider writes as it moves,
        # and each re-plan used to be its own full evaluation. A cycle that
        # already ran one of the triggers above leaves the flag for the next one
        # rather than evaluating twice.
        elif getattr(self._controller, "_dp_config_dirty", False) and (
            monotonic() - getattr(self._controller, "_dp_config_dirty_at", 0.0)
            >= CONFIG_REPLAN_SETTLE_S
        ):
            self._controller._dp_config_dirty = False
            _LOGGER.info("Dynamic pricing: configuration changed — re-evaluating")
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
                extended_horizon=True,
            )

        # Phase 2.7: Re-plan when an excluded device's claim on the remaining
        # solar forecast moved materially (#341) — an EV session that starts
        # after 00:05 takes solar the battery was planned to receive.
        #
        # Deliberately unguarded by _current_price_slot_active, unlike the
        # pre-slot check: the claim moving is exactly the input the whole
        # schedule was built on, so a slot that is running was planned against
        # solar that no longer exists. Rebuilding may shrink or drop that slot,
        # and that is the intended outcome. The growing wait in
        # _is_excluded_demand_reeval bounds how often a live charge is
        # disturbed: once an hour at worst, for a claim that keeps growing.
        elif self._is_excluded_demand_reeval(now):
            claim_kwh = self._read_excluded_demand_claim_kwh()
            reference = self._controller._dp_last_eval_excluded_claim_kwh
            if claim_kwh is not None and reference is not None and claim_kwh > reference:
                # A growth lengthens the next wait; a release leaves it.
                self._controller._dp_excluded_demand_reeval_step = _reeval_next_step(
                    getattr(self._controller, "_dp_excluded_demand_reeval_at", None),
                    int(getattr(self._controller, "_dp_excluded_demand_reeval_step", 0) or 0),
                    now,
                )
            self._controller._dp_excluded_demand_reeval_at = now
            # Moved here as well as after the rebuild: an evaluation that fails
            # before it refreshes the reference must not re-fire on the same
            # move, since a release waits only the first step.
            if claim_kwh is not None:
                self._controller._dp_last_eval_excluded_claim_kwh = claim_kwh
            _LOGGER.info(
                "Dynamic pricing: excluded-device solar claim changed — re-evaluating"
            )
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 2.75: Re-plan when an excluded device's planned load moved
        # (evcc moved, grew or dropped its plan): the import the plan reserved
        # is no longer where the device draws. Unguarded by a running slot, as
        # the claim trigger: that slot was sized against the old reservation.
        elif (planned_move := self._planned_load_reeval(now)) is not None:
            self._spend_planned_load_reeval(now, planned_move)
            _LOGGER.info(
                "Dynamic pricing: an excluded device's planned load moved — re-evaluating"
            )
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 2.8: Re-plan when the provider revises the remaining solar
        # forecast. Left unguarded by _current_price_slot_active for the same
        # reason as the claim trigger above: the forecast is the input the whole
        # schedule was built on, so a running slot was planned against solar
        # that no longer exists. The cooldown bounds the disturbance. A settings
        # re-plan about to run (2.65) reads the same forecast: the switch that
        # takes the price-off hours out (D#719) would otherwise plan twice.
        elif not getattr(
            self._controller, "_dp_config_dirty", False
        ) and self._is_solar_forecast_reeval(now):
            self._controller._dp_solar_forecast_reeval_at = now
            _LOGGER.info(
                "Dynamic pricing: remaining solar forecast changed — re-evaluating"
            )
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 2.9: Re-plan once tomorrow's prices are published (~13:00 CET).
        # Guarded by _current_price_slot_active (unlike the triggers above): a
        # charge already running was not invalidated by this data, so it is
        # left alone until it ends.
        elif self._is_price_publication_reeval(now):
            self._controller._dp_price_publication_reeval_date = now.date()
            _LOGGER.info("Dynamic pricing: tomorrow's prices published — re-evaluating")
            await self._evaluate_dynamic_pricing(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
            )

        # Phase 3.5: keep the surplus-absorption plan current. The manager
        # throttles itself; between rebuilds it only refreshes the live target,
        # which is what lets an under-delivering cheap window release the hold.
        await self._refresh_surplus_hold_plan("control_cycle")

        # Reaching the opportunistic target outside the control handler (for
        # example through solar or a manual charge) invalidates every remaining
        # opportunity before the current/future calendar is considered.
        schedule = getattr(self._controller, "_dynamic_pricing_schedule", None)
        if (
            schedule is not None
            and bool(getattr(schedule, "negative_price_charging_needed", False))
            and not self._opportunistic_target_pending()
        ):
            self._prune_completed_opportunities()
            if self._controller._current_price_slot_active:
                if (
                    self._controller._active_dynamic_slot_purpose
                    == SLOT_PURPOSE_NEGATIVE_PRICE
                ):
                    await self._stop_dynamic_price_slot("soc_target_reached")
                elif (
                    self._controller._active_dynamic_slot_purpose
                    == SLOT_PURPOSE_COMBINED
                ):
                    self._controller._active_dynamic_slot_purpose = (
                        SLOT_PURPOSE_DEFICIT
                    )
                    deficit_target = getattr(
                        self._controller, "_predictive_deficit_target_soc", None
                    )
                    self._controller._predictive_charge_target_soc = deficit_target
                    if deficit_target is None:
                        self._controller._grid_charging_initialized = False

        # A re-plan that selects nothing clears the schedule while a slot may
        # still be running. Phase 4 below only looks at an existing schedule,
        # so release the slot here or grid charging stays active for good.
        if (
            self._controller._current_price_slot_active
            and not self._controller._dynamic_pricing_schedule
            and not self._controller.predictive_charging_overridden
        ):
            await self._stop_dynamic_price_slot("schedule_cleared", write_idle=False)

        # Phase 4: Check if we're in a selected typed price slot.
        if self._controller._dynamic_pricing_schedule and not self._controller.predictive_charging_overridden:
            in_slot = self.is_in_dynamic_pricing_slot()
            current_slot = next(
                (
                    slot
                    for slot in self._controller._dynamic_pricing_schedule.selected_slots
                    if slot.start <= now < slot.end
                ),
                None,
            )

            # Adjacent selected slots leave in_slot true across the boundary,
            # so neither branch below would notice it. Hand the charge over
            # explicitly, or the first slot's target and balance stay in
            # force for the whole run.
            active_slot = getattr(self._controller, "_active_dynamic_price_slot", None)
            if (
                self._controller._current_price_slot_active
                and current_slot is not None
                and active_slot is not None
                and current_slot.start != active_slot.start
            ):
                await self._hand_over_dynamic_price_slot(current_slot, now)

            if in_slot and not self._controller._current_price_slot_active:
                completed = (
                    current_slot is not None
                    and current_slot.start in getattr(self._controller, "_dp_completed_slots", set())
                )
                if current_slot is not None and not completed:
                    await self._refresh_spent_decision(current_slot, now)
                effective_purpose = (
                    self._effective_slot_purpose(current_slot)
                    if current_slot is not None
                    else None
                )
                if completed:
                    effective_purpose = None

                # Informational/completed schedule — no grid charging needed.
                if effective_purpose is None:
                    _LOGGER.debug(
                        "Dynamic pricing: inside selected slot but no typed purpose remains — skipping"
                    )
                    # Fall through to discharge control below (do not return early)

                # Respect any global charge blocker (charge delay, excluded device...): hold until it unlocks
                elif self._controller.is_charge_blocked():
                    self._log_state_once(
                        "dp_delay_hold",
                        "Dynamic pricing: inside cheap slot window but charge is blocked by %s — holding",
                        ", ".join(sorted(getattr(self._controller, "_global_charge_blockers", {}))) or "?",
                    )
                    if effective_purpose in (
                        SLOT_PURPOSE_DEFICIT,
                        SLOT_PURPOSE_COMBINED,
                    ):
                        held = getattr(self._controller, "_dp_held_slots", None)
                        if held is None:
                            held = self._controller._dp_held_slots = set()
                        if (
                            current_slot.start not in held
                            and self._room_below_ceiling_kwh() > 0.01
                        ):
                            # Only a slot with room left to charge is held: a
                            # battery already at its ceiling has nothing to
                            # carry over once the slot ends.
                            held.add(current_slot.start)
                    # Fall through to discharge control below (do not return early)

                else:
                    self._controller._active_dynamic_slot_purpose = effective_purpose
                    if (
                        effective_purpose == SLOT_PURPOSE_DEFICIT
                        and not self._deficit_slot_has_work()
                    ):
                        # Nothing left to buy: taking the slot would only stop
                        # it again on the first cycle, with an idle write and
                        # a start notification in between.
                        self._controller._active_dynamic_slot_purpose = None
                        self._controller._dp_completed_slots.add(current_slot.start)
                        _LOGGER.debug(
                            "Dynamic pricing: slot %s has no deficit left — skipping",
                            current_slot.start.strftime("%H:%M"),
                        )
                    else:
                        # Entering an authorised typed slot.
                        getattr(self._controller, "_dp_held_slots", set()).discard(
                            current_slot.start
                        )
                        self._controller._current_price_slot_active = True
                        self._controller._grid_charging_initialized = False
                        self._controller._active_dynamic_price_slot = current_slot
                        self._controller.grid_charging_active = True
                        if current_slot:
                            await self._send_dynamic_pricing_slot_start_notification(current_slot)
                        _LOGGER.info(
                            "Dynamic pricing: entering %s slot %s",
                            effective_purpose,
                            current_slot.start.strftime("%H:%M") if current_slot else "unknown",
                        )

            elif not in_slot and self._controller._current_price_slot_active:
                # Normal PD takes ownership later in this same cycle; avoid an
                # intermediate idle write that would conflict with that command.
                await self._stop_dynamic_price_slot("slot_ended", write_idle=False)

            if self._controller._current_price_slot_active:
                # Revalidate the live import price and curtailment window every
                # cycle. A combined slot may safely downgrade to deficit; a pure
                # opportunity stops immediately when its authorization vanishes.
                if (
                    self._controller._active_dynamic_slot_purpose
                    in {SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED}
                    and not self._opportunistic_target_pending()
                ):
                    self._prune_completed_opportunities()
                effective_purpose = (
                    self._effective_slot_purpose(current_slot)
                    if current_slot is not None
                    else None
                )
                if effective_purpose is None:
                    if not self._opportunistic_target_pending():
                        self._prune_completed_opportunities()
                    await self._stop_dynamic_price_slot("purpose_no_longer_valid")
                    return
                if effective_purpose != self._controller._active_dynamic_slot_purpose:
                    previous_purpose = self._controller._active_dynamic_slot_purpose
                    self._controller._active_dynamic_slot_purpose = effective_purpose
                    if (
                        previous_purpose == SLOT_PURPOSE_COMBINED
                        and effective_purpose == SLOT_PURPOSE_DEFICIT
                    ):
                        deficit_target = getattr(
                            self._controller,
                            "_predictive_deficit_target_soc",
                            None,
                        )
                        self._controller._predictive_charge_target_soc = deficit_target
                        if deficit_target is None:
                            self._controller._grid_charging_initialized = False
                    else:
                        self._controller._grid_charging_initialized = False
                        self._controller._predictive_charge_target_soc = None

                # Demand protection remains inside the predictive controller.
                # It owns the slot while it sends idle, waits for fresh meter
                # samples and, only if needed, shaves the measured excess.  Do
                # not hand the same stale charge-inclusive sample to normal PD.

                opportunity_limited = self._prepare_curtailment_opportunistic_charge(
                    getattr(self._controller, "_curtailment_plan", None)
                    or CurtailmentPlan(),
                    current_slot,
                    effective_purpose,
                )
                await self._controller._handle_predictive_grid_charging()
                if not self._controller.grid_charging_active:
                    # Reaching the temporary solar-space ceiling is not the
                    # same as reaching max_soc.  Keep the physical slot alive
                    # so a later forecast shortfall can release more space.
                    temporary_reserve_stop = bool(
                        opportunity_limited
                        and effective_purpose
                        in {SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED}
                    )
                    if temporary_reserve_stop:
                        await self._stop_dynamic_price_slot(
                            "solar_reserve_reached"
                        )
                        return
                    if not self._active_predictive_targets_pending():
                        if current_slot is not None:
                            self._controller._dp_completed_slots.add(current_slot.start)
                        if not self._opportunistic_target_pending():
                            self._prune_completed_opportunities()
                        await self._stop_dynamic_price_slot("soc_target_reached")
                return

        if (
            getattr(self._controller, "_predictive_charge_suspended_for_demand", False)
            and not getattr(self._controller, "_current_price_slot_active", False)
        ):
            self._reset_predictive_demand_runtime()

        # Phase 5: Override active — resume normal PD control
        if self._controller.predictive_charging_overridden:
            if (
                self._controller.grid_charging_active
                or self._controller._current_price_slot_active
                or getattr(
                    self._controller,
                    "_predictive_charge_suspended_for_demand",
                    False,
                )
            ):
                self._controller.grid_charging_active = False
                self._controller._grid_charging_initialized = False
                self._controller._current_price_slot_active = False
                self._reset_predictive_demand_runtime()
                self._controller.first_execution = True

        # Not in a cheap slot — fall through to normal PD control (no return here)
        # Note: ``_price_based_discharge_blocked`` is computed centrally in
        # ``async_update_charge_discharge`` via ``_apply_price_discharge_block``
        # before this handler runs, so the early ``return`` at the cheap-slot path
        # above does not leave it unset for downstream enforcement.

    # =========================================================================
    # REAL-TIME PRICE: reactive charging based on current price every cycle
    # =========================================================================

    async def _realtime_decision(self) -> dict:
        """Current-horizon decision, less the load the grid carries anyway.

        Real-Time Price has no interval plan, so without this it sized the
        charge for the whole house load even above the discharge power.
        """
        decision_data = await self._current_horizon_grid_charging_decision()
        if decision_data.get("should_charge"):
            self._net_scalar_grid_carried_load(decision_data, now=self._now())
        return decision_data

    def _stop_realtime_charge(self, *, record_shortfall: bool = True) -> None:
        """End a Real-Time Price charge and hand the batteries back to PD control."""
        if record_shortfall:
            self._record_predictive_shortfall("realtime_price")
        self._reset_predictive_demand_runtime()
        self._controller._realtime_price_charging = False
        self._controller.grid_charging_active = False
        self._controller._grid_charging_initialized = False
        self._controller.previous_power = 0
        self._controller.previous_error = 0

    async def handle_realtime_price_predictive_charging(self) -> None:
        """Handle predictive charging in real-time price mode (called every 2.5s).

        Reads the current price every cycle and activates/deactivates grid charging
        immediately when the price crosses the threshold, with no pre-scheduling.
        If an average_price_sensor is configured its value is used as the threshold
        instead of the fixed max_price_threshold.
        """
        self._roll_state_log()
        current_price = self._get_current_price()
        if current_price is None:
            _LOGGER.debug("Real-time price: price sensor %s unavailable", self._controller.price_sensor)
            if self._controller._realtime_price_charging:
                self._stop_realtime_charge()
            return

        # Determine threshold: average sensor if configured, else fixed threshold
        threshold = None
        if self._controller.average_price_sensor:
            avg_state = self._hass.states.get(self._controller.average_price_sensor)
            if avg_state is not None:
                try:
                    threshold = float(avg_state.state)
                except (ValueError, TypeError):
                    pass
        if threshold is None:
            threshold = self._controller.max_price_threshold

        if threshold is None:
            _LOGGER.debug("Real-time price: no threshold configured, skipping")
            if self._controller._realtime_price_charging:
                self._stop_realtime_charge()
            return

        # Override active — stop any active charging and do not start new
        if self._controller.predictive_charging_overridden:
            if self._controller._realtime_price_charging or self._controller.grid_charging_active:
                self._stop_realtime_charge()
            return

        price_is_cheap = current_price <= threshold
        _LOGGER.debug(
            "Real-time price: current=%.4f threshold=%.4f cheap=%s charging=%s",
            current_price, threshold, price_is_cheap, self._controller._realtime_price_charging,
        )

        # Note: ``_price_based_discharge_blocked`` is set in
        # ``async_update_charge_discharge`` via ``_apply_price_discharge_block``
        # before this handler runs, so any early ``return`` above does not skip it.

        if price_is_cheap and not self._controller._realtime_price_charging:
            if not self._controller._is_operation_allowed(is_charging=True):
                if self._controller.charge_delay_enabled and self._controller._charge_delay_mgr.is_charge_delayed():
                    reason = "charge delay active"
                else:
                    reason = "time slot configuration"
                _LOGGER.debug(
                    "Real-time price: cheap price but charging NOT ALLOWED by %s",
                    reason,
                )
            else:
                # Evaluate whether charging is actually needed before starting.
                # A "not needed" answer stands until something it was built on
                # moves: redoing the whole balance every cycle of a cheap
                # period only repeats it.
                now = self._now()
                automatic = [
                    c for c in self._controller.coordinators
                    if c.data
                    and not getattr(c, "battery_manual_mode_enabled", False)
                    and _counts_towards_fleet_energy(self._controller, c)
                ]
                avg_soc = (
                    sum(c.data.get("battery_soc", 0) or 0 for c in automatic)
                    / max(1, len(automatic))
                )
                # Stamped by controller.invalidate_predictive_plan().
                plan_stamp = getattr(self._controller, "_dp_config_dirty_at", None)
                cached = self._rt_not_needed
                if (
                    cached is not None
                    and abs((now - cached[0]).total_seconds()) < 300
                    and abs(avg_soc - cached[1]) < 1
                    and cached[2:] == (current_price, plan_stamp)
                ):
                    should_charge = False
                else:
                    decision_data = await self._realtime_decision()
                    self._controller._last_decision_data = decision_data
                    self._controller._realtime_eval_date = self._decision_day(now)
                    should_charge = decision_data["should_charge"]
                    self._rt_not_needed = (
                        None if should_charge
                        else (now, avg_soc, current_price, plan_stamp)
                    )
                if should_charge:
                    self._controller._realtime_price_charging = True
                    self._controller._grid_charging_initialized = False
                    self._controller.grid_charging_active = True
                    _LOGGER.info(
                        "Real-time price: charging STARTED (price=%.4f <= threshold=%.4f)",
                        current_price, threshold,
                    )
                else:
                    self._log_state_once(
                        "rt_not_needed",
                        "Real-time price: cheap price but charging NOT needed (sufficient energy)",
                    )

        elif not price_is_cheap and self._controller._realtime_price_charging:
            self._stop_realtime_charge()
            _LOGGER.info(
                "Real-time price: charging STOPPED (price=%.4f > threshold=%.4f)",
                current_price, threshold,
            )

        elif self._controller._realtime_price_charging:
            # The horizon now runs to sunrise; this only re-checks the
            # decision on a new day.
            now = self._now()
            if self._is_new_day_since(
                getattr(self._controller, "_realtime_eval_date", None), now
            ):
                decision_data = await self._realtime_decision()
                self._controller._last_decision_data = decision_data
                self._controller._realtime_eval_date = now.date()
                if decision_data["should_charge"]:
                    # Recompute the per-battery target from the new deficit.
                    self._controller._predictive_charge_target_soc = None
                    _LOGGER.info(
                        "Real-time price: new day while charging — target re-evaluated",
                    )
                else:
                    self._stop_realtime_charge(record_shortfall=False)
                    self._controller._predictive_charge_target_soc = None
                    _LOGGER.info(
                        "Real-time price: new day — charging no longer needed, STOPPED",
                    )

        if self._controller.grid_charging_active:
            if not self._controller._is_operation_allowed(is_charging=True):
                # Time slot ended while charging was active — stop immediately
                self._stop_realtime_charge()
                _LOGGER.debug(
                    "Real-time price: charging stopped — outside charge time slot",
                )
                return
            await self._controller._handle_predictive_grid_charging()
            if (
                not self._controller.grid_charging_active
                and self._controller._realtime_price_charging
            ):
                # Every battery reached its target: the charge is done, not
                # failed. Let the next cycle evaluate again in this cheap
                # period (the "not needed" cache keeps that cheap).
                self._controller._realtime_price_charging = False
                self._controller._predictive_charge_target_soc = None

    # =========================================================================
    # TIME SLOT: predictive charging handler
    # =========================================================================

    async def _run_time_slot_decision(self) -> None:
        """Carry out the Time Slot decision in force for this cycle."""
        if self._controller.grid_charging_active:
            self._log_state_once("ts_active", "Predictive Grid Charging ACTIVE - target power: %dW", self._contracted_charge_ceiling())
            await self._controller._handle_predictive_grid_charging()
        else:
            self._log_state_once("ts_not_needed", "In predictive charging slot but charging not needed - continuing normal operation")

    async def _retry_time_slot_evaluation(self, *, day_rolled: bool) -> None:
        """Wait for the solar forecast; keep running the decision in force.

        On slot entry there is no decision yet, so the cycle is skipped. On
        the new-day re-evaluation the previous night's decision may still be
        charging, and skipping the cycle would leave the batteries on their
        last command with no import-ceiling or SOC-target control.
        """
        if day_rolled:
            await self._run_time_slot_decision()
        elif getattr(self._controller, "_time_slot_floor_kwh", None) is None:
            # Hold what is stored until the plan sets the floor (#938):
            # without it the wait (up to 300 s) discharged energy the
            # window then bought back.
            self._controller._time_slot_floor_kwh = self._fleet_stored_kwh()

    async def handle_time_slot_predictive_charging(self) -> None:
        """Handle predictive charging in time slot mode (extracted from main loop)."""
        self._roll_state_log()
        # Check if we're in the actual time slot
        in_time_window = (
            bool(self._controller.charging_time_slots) and
            self._controller._check_time_window()
        )
        now = self._now()

        if in_time_window:
            if self._controller.predictive_charging_overridden:
                _LOGGER.debug("Predictive charging overridden by user - continuing normal operation")
                if self._controller.grid_charging_active:
                    self._reset_predictive_demand_runtime()
                    self._controller.grid_charging_active = False
                    self._controller._grid_charging_initialized = False
                    self._controller.first_execution = True
                return

            automatic = [
                c for c in self._controller.coordinators
                if c.data
                and not getattr(c, "battery_manual_mode_enabled", False)
                and _counts_towards_fleet_energy(self._controller, c)
            ]
            current_avg_soc = (
                sum(c.data.get("battery_soc", 0) for c in automatic)
                / max(1, len(automatic))
            )
            is_initial_eval = self._controller.last_evaluation_soc is None

            # Record entry for diagnostics and for the bounded retry grace below.
            # A valid forecast (or no configured forecast) is evaluated in this
            # same cycle; entering a second configured window must not impose a
            # fixed five-minute delay.
            if self._controller._slot_entry_time is None:
                self._controller._slot_entry_time = now
                _LOGGER.info(
                    "Time slot entered (SOC: %.1f%%) — evaluating predictive charging",
                    current_avg_soc,
                )

            # Guaranteed-minimum-SOC floor: the 30% re-eval threshold can't fire
            # once last_evaluation_soc drifts below (floor - margin), so the battery
            # would drain past the hysteresis band unprotected.
            # floor_crossed: force a re-eval when SOC drops below (floor - margin).
            # floor_recovered: force a re-eval when SOC climbs back to the floor while
            # grid charging is active — stops charging on solar-positive days where
            # floor_crossed was the only reason to charge.
            floor = (
                self._controller._predictive_min_soc_floor
                if self._controller._predictive_min_soc_floor_enabled
                else 0.0
            )
            # A floor above what the battery can hold (its max SOC) keeps the SOC
            # under the band for good: ask again now and then, not every cycle.
            eval_at = getattr(self._controller, "_time_slot_eval_at", None)
            floor_crossed = (
                not is_initial_eval and
                floor > 0 and
                not self._controller.grid_charging_active and
                current_avg_soc < floor - FLOOR_HYSTERESIS_PCT and
                (
                    self._controller.last_evaluation_soc >= floor - FLOOR_HYSTERESIS_PCT
                    or eval_at is None
                    or now - eval_at >= FLOOR_REEVAL_INTERVAL
                )
            )
            floor_recovered = (
                not is_initial_eval and
                floor > 0 and
                self._controller.grid_charging_active and
                current_avg_soc >= floor and
                self._controller.last_evaluation_soc < floor
            )

            # forecast_moved: the slot's evaluation decided against grid charging
            # on a forecast the provider has since revised down (or booked one it
            # revised up). Same production-carried predicate dynamic pricing uses,
            # so an ordinary declining remaining forecast is not a revision. Only
            # acts inside the window — this mode cannot charge outside one.
            forecast_moved = (
                not is_initial_eval and self._is_solar_forecast_reeval(now)
            )

            # peak_shaving_moved: the planner projects a peak-shaving hold as
            # no overnight drain, so releasing it (or engaging it) inside the
            # window changes what the battery must still cover before sunrise.
            held_check = getattr(
                self._controller, "_is_capacity_protection_soc_limited", None
            )
            peak_shaving_held = callable(held_check) and held_check() is True
            peak_shaving_moved = (
                not is_initial_eval
                and peak_shaving_held
                != getattr(self._controller, "_last_eval_peak_shaving_held", False)
            )

            # weekly_done: the floor was set for a weekly charge that has since
            # completed. Without a new floor an all-day window kept the
            # batteries at the weekly target until it closed (#1006).
            weekly_fn = getattr(self._controller, "_weekly_full_charge_pending", None)
            weekly_done = (
                not is_initial_eval
                and getattr(self._controller, "_time_slot_floor_weekly", False)
                and getattr(self._controller, "_time_slot_floor_kwh", None) is not None
                and not (callable(weekly_fn) and weekly_fn())
            )

            # day_rolled: this mode's horizon ends at local midnight and the
            # night is meant to be planned by "the next window". A window that
            # runs through midnight (22:00-07:00) never starts again, so
            # without this its after-midnight part kept the 22:00 decision,
            # which only covered the house until 00:00, and the battery ran
            # empty before sunrise. 00:00-00:05 is left alone, as in Dynamic
            # Pricing, so the solar provider has republished the new day.
            day_rolled = self._is_new_day_since(
                getattr(self._controller, "_time_slot_eval_date", None),
                now,
                is_initial_eval=is_initial_eval,
            )
            entry_time = getattr(self._controller, "_slot_entry_time", None)
            if day_rolled and (
                not isinstance(entry_time, datetime)
                or entry_time.date() != now.date()
            ):
                # Restart the forecast grace clock for the new day's read,
                # once: resetting it every cycle kept the grace from ever
                # running out while the forecast stayed unavailable.
                self._controller._slot_entry_time = now

            # planned_move: an excluded device's planned load moved (evcc), so
            # the import the window's plan left the battery is not there.
            planned_move = None if is_initial_eval else self._planned_load_reeval(now)

            should_reevaluate = (
                is_initial_eval or
                day_rolled or
                floor_crossed or
                floor_recovered or
                forecast_moved or
                peak_shaving_moved or
                weekly_done or
                planned_move is not None or
                abs(current_avg_soc - self._controller.last_evaluation_soc) >= SOC_REEVALUATION_THRESHOLD
            )

            if should_reevaluate:
                if forecast_moved:
                    self._controller._dp_solar_forecast_reeval_at = now
                if planned_move is not None:
                    self._spend_planned_load_reeval(now, planned_move)
                if is_initial_eval:
                    _LOGGER.info("INITIAL evaluation of predictive grid charging (SOC: %.1f%%)", current_avg_soc)
                elif day_rolled:
                    _LOGGER.info(
                        "RE-EVALUATING predictive grid charging: new day inside the window (SOC: %.1f%%)",
                        current_avg_soc,
                    )
                elif forecast_moved:
                    _LOGGER.info(
                        "RE-EVALUATING predictive grid charging: solar forecast revised (SOC: %.1f%%)",
                        current_avg_soc,
                    )
                elif peak_shaving_moved:
                    _LOGGER.info(
                        "RE-EVALUATING predictive grid charging: peak shaving %s (SOC: %.1f%%)",
                        "engaged" if peak_shaving_held else "released",
                        current_avg_soc,
                    )
                elif weekly_done:
                    _LOGGER.info(
                        "RE-EVALUATING predictive grid charging: weekly full charge completed (SOC: %.1f%%)",
                        current_avg_soc,
                    )
                elif planned_move is not None:
                    _LOGGER.info(
                        "RE-EVALUATING predictive grid charging: an excluded device's planned load moved (SOC: %.1f%%)",
                        current_avg_soc,
                    )
                elif floor_recovered:
                    _LOGGER.info("RE-EVALUATING predictive grid charging: SOC recovered to floor (%.1f%% -> %.1f%%)",
                                self._controller.last_evaluation_soc, current_avg_soc)
                else:
                    _LOGGER.info("RE-EVALUATING predictive grid charging due to SOC drop (%.1f%% -> %.1f%%)",
                                self._controller.last_evaluation_soc, current_avg_soc)

                forecast_configured = bool(
                    get_configured_solar_forecast_sensor(
                        self._controller, "remaining"
                    )
                    or get_configured_solar_forecast_sensor(
                        self._controller, "today"
                    )
                )
                forecast_unavailable = False
                forecast_unavailable_elapsed_s = 0.0
                forecast_grace_s = self._time_slot_forecast_grace_s()
                fresh_day_eval = is_initial_eval or day_rolled
                if fresh_day_eval and forecast_configured:
                    # ``_evaluate_remaining_grid_charging`` deliberately uses
                    # zero solar as its fail-safe when a forecast read fails.
                    # For the one-shot slot-entry evaluation, distinguish a
                    # transient failure before it is flattened to 0 kWh so the
                    # next cycle can retry instead of publishing a misleading
                    # safe-mode notification. Once the existing five-minute
                    # grace expires, the normal conservative fallback is safe.
                    # A slot that opens on the day boundary (00:00) reads the
                    # provider's exhausted previous-day remainder for the few
                    # hundred milliseconds before it republishes the new day, so
                    # a zero remaining forecast is treated as "not published
                    # yet" and retried within the same grace.
                    forecast = read_solar_forecast_kwh(self._hass, self._controller)
                    forecast_unavailable = (
                        forecast is None or forecast.remaining_kwh <= 0.0
                    )
                    if forecast_unavailable:
                        forecast_unavailable_elapsed_s = (
                            self._time_slot_forecast_unavailable_elapsed_s(now)
                        )
                        if forecast_unavailable_elapsed_s < forecast_grace_s:
                            _LOGGER.debug(
                                "Predictive charging: configured solar forecast is "
                                "unavailable (%.0f / %.0f s grace); retrying",
                                forecast_unavailable_elapsed_s,
                                forecast_grace_s,
                            )
                            await self._retry_time_slot_evaluation(
                                day_rolled=day_rolled
                            )
                            return
                        _LOGGER.warning(
                            "Predictive charging: configured solar forecast has been "
                            "unavailable for %.0f s; evaluating conservatively with solar=0",
                            forecast_unavailable_elapsed_s,
                        )

                decision_data = await self._current_horizon_grid_charging_decision()

                # A provider can change state between the pre-check above and
                # the actual balance decision. Apply the same bounded retry to
                # that race, while accepting the existing solar=0 fallback once
                # the grace has elapsed.
                decision_forecast_unavailable = (
                    fresh_day_eval
                    and forecast_configured
                    and not decision_data.get("solar_forecast_kwh")
                )
                if decision_forecast_unavailable:
                    if not forecast_unavailable:
                        forecast_unavailable_elapsed_s = (
                            self._time_slot_forecast_unavailable_elapsed_s(now)
                        )
                    if forecast_unavailable_elapsed_s < forecast_grace_s:
                        _LOGGER.debug(
                            "Predictive charging: configured solar forecast became "
                            "unavailable during evaluation (%.0f / %.0f s grace); retrying",
                            forecast_unavailable_elapsed_s,
                            forecast_grace_s,
                        )
                        await self._retry_time_slot_evaluation(
                            day_rolled=day_rolled
                        )
                        return
                    _LOGGER.warning(
                        "Predictive charging: forecast remained unavailable for %.0f s; "
                        "accepting the conservative solar=0 evaluation",
                        forecast_unavailable_elapsed_s,
                    )
                    forecast_unavailable = True

                if forecast_unavailable:
                    decision_data["solar_forecast_fallback"] = True
                    decision_data["solar_forecast_fallback_reason"] = (
                        "unavailable_after_time_slot_grace"
                    )

                decision_data = self._apply_time_slot_chronological_plan(
                    decision_data,
                    now=now,
                )
                # The per-battery target is only recomputed while it is None;
                # a re-evaluation's new quota otherwise never reached it and
                # the window kept charging to the slot-entry target.
                self._controller._predictive_charge_target_soc = None

                was_active = self._controller.grid_charging_active
                self._controller.grid_charging_active = decision_data["should_charge"]
                self._controller.last_evaluation_soc = current_avg_soc
                self._controller._time_slot_eval_date = self._decision_day(now)
                self._controller._time_slot_eval_at = now
                self._controller._last_eval_peak_shaving_held = peak_shaving_held
                self._controller._last_decision_data = decision_data
                # Arms the forecast trigger on the slot's first evaluation and
                # re-arms it after every later one, so a decision that already
                # accounts for the current forecast does not fire another.
                self._refresh_solar_forecast_reference(now)

                # A re-evaluation that reverses the slot's decision replaces the
                # notification: otherwise a "STARTED" notice stays on screen for
                # the rest of the slot while nothing is charging, and the
                # "Not required" result is never reported.
                if (
                    fresh_day_eval
                    or was_active != self._controller.grid_charging_active
                ):
                    await self._send_predictive_charging_notification(
                        decision_data=decision_data
                    )

            await self._run_time_slot_decision()
            return
        else:
            await self._ensure_time_slot_chronological_preview(
                now=now
            )
            # `last_evaluation_soc is not None` marks that we evaluated during a
            # slot (set on every slot's initial eval, charging or not). Including
            # it makes this a one-shot cleanup that also fires on solar-sufficient
            # days where charging never activated — otherwise last_evaluation_soc
            # kept yesterday's value, so the next day was not treated as an
            # initial eval and its notification was never sent.
            if (
                self._controller.last_evaluation_soc is not None
                or self._controller.grid_charging_active
                or self._controller._grid_charging_initialized
            ):
                _LOGGER.info("Exiting predictive grid charging slot - returning to normal mode")
                missing = self._record_predictive_shortfall("time_slot")
                if missing > 0.01:
                    # Rebuild from actual SOC so later configured windows can
                    # absorb the missed quota; an infeasible plan retains its
                    # explicit chronological shortfall in diagnostics.
                    replanned = await self._current_horizon_grid_charging_decision()
                    replanned = self._apply_time_slot_chronological_plan(
                        replanned, now=now
                    )
                    self._controller._last_decision_data = replanned
                self._reset_predictive_demand_runtime()
                self._controller.grid_charging_active = False
                self._controller.last_evaluation_soc = None
                self._controller._time_slot_eval_date = None
                self._controller._grid_charging_initialized = False
                self._controller.error_integral = 0.0
                self._controller.previous_error = 0.0
                self._controller.sign_changes = 0
                await async_dismiss(
                    self._hass, f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation"
                )

            self._controller._slot_entry_time = None
            self._controller._active_time_slot_quota_kwh = None
            self._controller._time_slot_floor_kwh = None
            self._controller._time_slot_floor_weekly = False

    async def _send_predictive_charging_notification(
        self,
        decision_data: dict,
        is_daily_evaluation: bool = False,
    ) -> None:
        """Send notification about predictive charging evaluation result.

        Args:
            decision_data: Dict from _should_activate_grid_charging() with decision factors
            is_daily_evaluation: True when called from daily evaluation in automation_slots mode
        """
        # Format the notification using the notifications.plan helper
        title, message, category = notifications.format_predictive_notification_message(
            decision_data,
            is_daily_evaluation,
            max_contracted_power=self._controller.max_contracted_power,
            max_charge_capacity=self._planning_charge_capacity(),
            charging_time_slot=self._controller._active_charging_slot(),
            now=self._now(),
            lang=language(self._hass),
        )

        # Send the notification
        await self._async_create_predictive_notification(
            title, message, f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation", category
        )

    # =========================================================================
    # Price-based discharge block
    # =========================================================================

    def _dp_price_discharge_threshold(self) -> float | None:
        """Return the DP discharge-block threshold, or None when inactive."""
        controller = self._controller
        if (
            getattr(controller, "predictive_charging_mode", None)
            != PREDICTIVE_MODE_DYNAMIC_PRICING
            or not getattr(controller, "dp_price_discharge_control", False)
        ):
            return None
        for threshold in (
            getattr(controller, "discharge_price_threshold", None),
            getattr(controller, "max_price_threshold", None),
            getattr(controller, "_dp_daily_avg_price", None),
        ):
            if threshold is not None:
                return threshold
        return None

    def apply_price_discharge_block(self) -> None:
        """Set ``_price_based_discharge_blocked`` from current price vs threshold.

        Centralised so the flag is set every cycle BEFORE mode dispatch — even when
        the mode handler returns early (override active, DP cheap-slot active,
        max_soc transition, etc.). Previously the flag was set inside each handler
        and any early ``return`` left it at the cycle-start ``False`` reset, letting
        PD discharge under cheap prices.
        """
        mode = self._controller.predictive_charging_mode

        # Tibber has no price sensor (service-based); treat it as a valid price source.
        has_price_source = bool(self._controller.price_sensor) or (
            self._controller.price_integration_type
            in (PRICE_INTEGRATION_TIBBER, PRICE_INTEGRATION_TD20, PRICE_INTEGRATION_FIXED_TARIFF)
        )

        if mode == PREDICTIVE_MODE_DYNAMIC_PRICING:
            if not self._controller.dp_price_discharge_control or not has_price_source:
                self._controller.remove_discharge_block("price_discharge")
                return
        elif mode == PREDICTIVE_MODE_REALTIME_PRICE:
            if not self._controller.rt_price_discharge_control or not self._controller.price_sensor:
                self._controller.remove_discharge_block("price_discharge")
                return
        else:
            self._controller.remove_discharge_block("price_discharge")
            return

        # Reactive per-cycle price check. DP uses the configured fixed threshold
        # when present, otherwise the daily slot average. RT keeps its explicit
        # average-sensor vs fixed-threshold behaviour.
        # DP no longer relies on selected_slots membership for the
        # discharge decision — the slot list governs grid-charging only.
        # This eliminates the post-restart and post-midnight blind windows
        # where _dynamic_pricing_schedule is None.
        threshold = None
        if mode == PREDICTIVE_MODE_DYNAMIC_PRICING:
            # Discharge uses its own floor when configured, opening an idle band
            # between the charge ceiling (max_price_threshold, used by
            # select_cheapest_hours) and this discharge floor: price <= floor
            # blocks discharge, price > ceiling selects no charge slot, so the
            # gap idles (PV-surplus charging via normal PD still allowed). Unset
            # → falls back to the charge ceiling, then the daily slot average, so
            # single-threshold installs are unchanged. #408
            # ponytail: a floor below the ceiling just collapses the band toward
            # current behavior — benign, not validated.
            threshold = self._dp_price_discharge_threshold()
        elif self._controller.average_price_sensor:
            avg_state = self._hass.states.get(self._controller.average_price_sensor)
            if avg_state is not None:
                try:
                    threshold = float(avg_state.state)
                except (ValueError, TypeError):
                    pass
        if threshold is None and mode == PREDICTIVE_MODE_REALTIME_PRICE:
            threshold = self._controller.max_price_threshold

        if threshold is None:
            self._controller.remove_discharge_block("price_discharge")
            return

        current_price = self._get_current_price()
        if current_price is None:
            self._controller.remove_discharge_block("price_discharge")
            return

        if current_price > threshold:
            self._controller.remove_discharge_block("price_discharge")
            self._controller._price_based_discharge_blocked = False
            return

        self._controller.set_discharge_block(
            "price_discharge",
            "price",
            {"current_price": current_price, "threshold": threshold, "mode": mode},
        )
        self._controller._price_based_discharge_blocked = True
        if self._controller._price_based_discharge_blocked:
            _LOGGER.debug(
                "Price-based discharge BLOCKED (current=%.4f <= threshold=%.4f, mode=%s)",
                current_price, threshold, mode,
            )

    # =========================================================================
    # Weekly Full Charge: hold between charge blocks
    # =========================================================================

    def _weekly_refill_slots(self, now: datetime) -> list:
        """Weekly charge slots not yet over, while the run has to reach 100 %."""
        ctrl = self._controller
        if getattr(ctrl, "predictive_charging_mode", None) != PREDICTIVE_MODE_DYNAMIC_PRICING:
            return []
        pending = getattr(ctrl, "_weekly_full_charge_pending", None)
        if not callable(pending) or not pending():
            return []
        schedule = getattr(ctrl, "_dynamic_pricing_schedule", None)
        if schedule is None or not getattr(schedule, "charging_needed", False):
            return []
        # A slot the pre-slot gate already dropped will not refill anything.
        decided = getattr(ctrl, "_dp_pre_evaluated_slots", None) or {}
        purpose_for = getattr(schedule, "purpose_for", None)
        return [
            slot
            for slot in getattr(schedule, "selected_slots", ()) or ()
            if slot.end > now
            and decided.get(slot.start, True)
            and (
                not callable(purpose_for)
                or purpose_for(slot) in {SLOT_PURPOSE_DEFICIT, SLOT_PURPOSE_COMBINED}
            )
        ]

    def _weekly_refill_threshold(self, refill_slots: list) -> float | None:
        """Price above which discharging before the refill still pays.

        A kWh used now is bought back in a later weekly slot, after the round
        trip; the dearest refill slot is the conservative reference.
        """
        if not refill_slots:
            return None
        efficiency = effective_round_trip_efficiency(self._controller)[0]
        if not efficiency or efficiency <= 0.0:
            return None
        margin = float(getattr(self._controller, "min_arbitrage_margin", 0.0) or 0.0)
        return max(slot.price for slot in refill_slots) / efficiency + margin

    def apply_weekly_refill_hold(self) -> None:
        """Hold the batteries during the weekly run unless discharging pays.

        Energy discharged before the run ends has to be charged again in a
        later weekly slot. That pays only when the current price beats the
        refill price after the round trip plus the arbitrage margin.

        - Between charge slots the gap then runs on the grid (global blocker).
        - A battery already full keeps still until the others are full, inside
          a slot too: the run completes only when every battery counts as full
          at the same moment, and one that covers the house drops out of its
          full state while another is still charging.

        Called every control cycle, after the price block.
        """
        ctrl = self._controller
        now = self._now()
        charging = getattr(ctrl, "_current_price_slot_active", False)
        planned = self._weekly_plan_holds()
        if planned is not None:
            # The optimizer planned the weekly day (step 4): the battery is
            # held in the slots it holds; a full battery keeps still there and
            # while a charge slot runs (the others are still filling).
            held = any(slot.start <= now < slot.end for slot in planned)
            details = {"origin": "plan"}
            self._set_weekly_refill_hold(bool(held and not charging), details)
            hold_full = held or bool(charging)
        else:
            run_slots = self._weekly_refill_slots(now)
            threshold = self._weekly_refill_threshold(
                [slot for slot in run_slots if slot.start > now]
            )
            current_price = self._get_current_price() if run_slots else None
            pays = (
                threshold is not None
                and current_price is not None
                and current_price >= threshold
            )
            details = {
                "current_price": current_price,
                "threshold": None if threshold is None else round(threshold, 4),
            }
            self._set_weekly_refill_hold(
                not (threshold is None or current_price is None or pays or charging), details
            )
            hold_full = bool(run_slots) and not pays
        manager = getattr(ctrl, "_weekly_charge_mgr", None)
        is_full = getattr(manager, "is_battery_full", None)
        for coordinator in getattr(ctrl, "coordinators", ()) or ():
            # A battery the run skips is not waited for, so it is not held.
            if (
                hold_full
                and callable(is_full)
                and is_full(coordinator)
                and not self._weekly_skips(coordinator)
            ):
                ctrl.set_discharge_block(
                    "weekly_full_hold",
                    "weekly_full",
                    details,
                    coordinator=coordinator,
                )
            else:
                ctrl.remove_discharge_block("weekly_full_hold", coordinator=coordinator)

    def _set_weekly_refill_hold(self, held: bool, details: dict) -> None:
        """The hold between the weekly charge's blocks: the whole fleet, or
        battery by battery when the run skips one (it is not refilled, so it
        goes on covering the house)."""
        ctrl = self._controller
        coordinators = list(getattr(ctrl, "coordinators", ()) or ())
        skipped = [c for c in coordinators if self._weekly_skips(c)]
        if held and not skipped:
            ctrl.set_discharge_block("weekly_refill_hold", "weekly_refill", details)
        else:
            ctrl.remove_discharge_block("weekly_refill_hold")
        for coordinator in coordinators:
            if held and skipped and coordinator not in skipped:
                ctrl.set_discharge_block(
                    "weekly_refill_hold", "weekly_refill", details, coordinator=coordinator
                )
            else:
                ctrl.remove_discharge_block("weekly_refill_hold", coordinator=coordinator)

    def _weekly_held_share(self) -> float:
        """Share of the fleet's usable energy the weekly hold keeps: all of
        it, less the batteries the run skips."""
        ctrl = self._controller
        total = kept = 0.0
        for c in getattr(ctrl, "coordinators", ()) or ():
            data = getattr(c, "data", None) or {}
            try:
                usable = max(
                    0.0,
                    (float(data.get("battery_soc", 0) or 0) - float(effective_min_soc(c)))
                    / 100.0 * float(data.get("battery_total_energy", 0) or 0),
                )
            except (AttributeError, TypeError, ValueError):
                continue
            total += usable
            kept += 0.0 if self._weekly_skips(c) else usable
        return kept / total if total > 0 and kept < total else 1.0

    def _fleet_stored_kwh(self) -> float:
        """Stored energy of the automatic batteries."""
        ctrl = self._controller
        owned = getattr(ctrl, "_is_battery_manual_owned", None)
        return sum(
            float(c.data.get("battery_soc", 0) or 0)
            / 100.0
            * float(c.data.get("battery_total_energy", 0) or 0)
            for c in getattr(ctrl, "coordinators", ()) or ()
            if c.data
            and not (callable(owned) and owned(c))
            and _counts_towards_fleet_energy(ctrl, c)
        )

    def apply_time_slot_floor_hold(self) -> None:
        """Time Slot: inside a window, discharge only above the window's floor.

        The floor (set by ``_apply_time_slot_chronological_plan``) is the
        energy needed after the window; below it the grid carries the house
        until the window ends, at the same cheap rate the battery was charged
        at. Called every control cycle, after the price block.
        """
        ctrl = self._controller
        floor = getattr(ctrl, "_time_slot_floor_kwh", None)
        in_slot = getattr(ctrl, "_is_in_predictive_charging_slot", None)
        stored = self._fleet_stored_kwh() if floor is not None else 0.0
        if (
            floor is None
            or getattr(ctrl, "predictive_charging_mode", None)
            != PREDICTIVE_MODE_TIME_SLOT
            or not (callable(in_slot) and in_slot())
            # 50 Wh fixed, not one SOC point: the charge stops up to a point
            # above the floor, so at most one point is let out (#938).
            or stored > floor + ENERGY_TOLERANCE_KWH
        ):
            ctrl.remove_discharge_block("time_slot_floor_hold")
            return
        ctrl.set_discharge_block(
            "time_slot_floor_hold",
            "time_slot_floor",
            {
                "floor_kwh": round(floor, 2),
                "stored_kwh": round(stored, 2),
                "release_above_kwh": round(floor + ENERGY_TOLERANCE_KWH, 2),
            },
        )

    def _weekly_plan_holds(self) -> frozenset | None:
        """The optimizer's weekly holds while the weekly charge is pending in
        Dynamic Pricing; None leaves the hold to its threshold."""
        ctrl = self._controller
        holds = getattr(ctrl, "_dp_plan_weekly_holds", None)
        pending = getattr(ctrl, "_weekly_full_charge_pending", None)
        if (
            holds is None
            or getattr(ctrl, "predictive_charging_mode", None) != PREDICTIVE_MODE_DYNAMIC_PRICING
            or not (callable(pending) and pending())
        ):
            return None
        return holds

    def weekly_refill_hold_fn(self):
        """The same hold for the projection, as a reserve floor, or None.

        Returns ``hold(start, usable_kwh, free_kwh)``: all usable energy at an
        interval the hold covers, None elsewhere. Inside a charge slot only a
        full battery could discharge, so holding everything is that battery
        keeping still; once the fleet has no free space left the run is
        complete. With the optimizer's plan, its weekly holds (the panel draws
        the reserve's own only with the reserve on). Side-effect free.
        """
        from homeassistant.util import dt as dt_util

        share = self._weekly_held_share()
        planned = self._weekly_plan_holds()
        if planned is not None:
            plan_tz = next((s.start.tzinfo for s in planned), None)

            def plan_hold(start: datetime, usable_kwh: float, free_kwh: float) -> float | None:
                if plan_tz is None and start.tzinfo is not None:
                    start = dt_util.as_local(start).replace(tzinfo=None)
                if free_kwh <= ENERGY_TOLERANCE_KWH:
                    return None
                return usable_kwh * share if any(s.start <= start < s.end for s in planned) else None

            return plan_hold if planned else None

        now = self._now()
        run_slots = self._weekly_refill_slots(now)
        if not run_slots:
            return None
        threshold = self._weekly_refill_threshold(
            [slot for slot in run_slots if slot.start > now]
        )
        last_end = max(slot.end for slot in run_slots)
        prices = self.price_slots_between(now, last_end)

        def hold(start: datetime, usable_kwh: float, free_kwh: float) -> float | None:
            if start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if start >= last_end or free_kwh <= ENERGY_TOLERANCE_KWH:
                return None
            price = next((s.price for s in prices if s.start <= start < s.end), None)
            if threshold is not None and price is not None and price >= threshold:
                return None
            return usable_kwh * share

        return hold
