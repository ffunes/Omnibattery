"""Scenario bank for the predictive (Dynamic Pricing) charge planner.

Every ``tests/scenarios/*.json`` file is one reported night: the prices, the
fleet, the forecasts and the settings, plus what the plan should look like.
See ``tests/scenarios/README.md`` for the format.

Two levels, chosen by the file:

* ``allocator`` builds a ``ChronologicalEvaluationRequest`` from the file and
  calls the pure ``evaluate_chronological_request``.
* ``engine`` runs the real ``PricingManager._evaluate_dynamic_pricing`` on a
  stub controller, so the horizon, the fleet power, the arbitrage gating and
  the scalar balance are the production ones.

Same conventions as ``test_pricing_engine.py``: no hardware, no running Home
Assistant, naive local wall clock, the clock pinned to the file's ``now``.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import (
    CHARGE_EFFICIENCY,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PRICE_INTEGRATION_NORDPOOL,
)
from custom_components.omnibattery.pricing import (
    SLOT_PURPOSE_COMBINED,
    SLOT_PURPOSE_DEFICIT,
    SLOT_PURPOSE_NEGATIVE_PRICE,
    PriceSlot,
    calculations,
)
from custom_components.omnibattery.pricing import engine as pricing_engine
from custom_components.omnibattery.pricing.chronological import (
    ChronologicalEvaluationRequest,
    EnergyInterval,
    cap_battery_drain,
    evaluate_chronological_request,
)
from custom_components.omnibattery.pricing.engine import (
    DynamicPricingEvaluationHorizon,
    PricingManager,
)
from custom_components.omnibattery.pricing.planned_load import planned_kwh, resolve_planned_load
from custom_components.omnibattery.pricing.solar_timeline import build_boundaries
from custom_components.omnibattery.solar_forecast import (
    SolarForecastInput,
    SolarForecastPeriod,
    solar_forecast_period_energy_between,
)
from custom_components.omnibattery.tracking.consumption_profile import (
    INTERVAL_COUNT,
    ConsumptionForecast,
)
from tests.conftest import FakeCoordinator

SCENARIO_DIR = Path(__file__).parent / "scenarios"
QUARTER = timedelta(minutes=15)
_EPS = 1e-6

_TOP_KEYS = {
    "source", "note", "level", "xfail", "now", "time_zone", "sun", "prices",
    "consumption", "solar", "fleet", "settings", "expected", "weekly",
    "planned_loads",
}
_OPTIONAL_TOP_KEYS = {"xfail", "weekly", "planned_loads"}
_PLANNED_KEYS = {"name", "power_w", "end", "energy_kwh", "solar_surplus"}
_SETTINGS_KEYS = {
    "max_price_threshold", "min_arbitrage_margin", "round_trip_efficiency",
    "peak_shaving", "contracted_power_w",
    "guaranteed_floor_soc", "safety_margin_pct",
}
_EXPECTED_KEYS = {
    "reason", "total_kwh", "windows", "no_slot_before", "no_slot_after",
    "horizon_reaches", "no_charge_above_use_value",
}
_BATTERY_KEYS = {
    "capacity_kwh", "soc", "min_soc", "max_soc", "max_charge_w", "max_discharge_w",
}


class ScenarioError(Exception):
    """A bad scenario file or a harness defect. Never an expected failure."""


class ScenarioMismatch(AssertionError):
    """The plan differs from the file's ``expected``: the only thing ``xfail`` covers."""


# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class Scenario:
    name: str
    level: str
    now: datetime
    time_zone: str
    sunrise_h: float
    solar_noon_h: float
    slots: tuple[PriceSlot, ...]
    bins_kwh: tuple[float, ...]
    solar_remaining_kwh: float
    solar_periods: tuple[SolarForecastPeriod, ...]
    fleet: tuple[dict, ...]
    settings: dict
    expected: dict
    # Weekly Full Charge: {"target_day": "tue", "pending": bool}, or None.
    weekly: dict | None = None
    # ``"solar": null``: no panels and no forecast sensor (#1038).
    no_solar: bool = False
    # Excluded devices with a planned window or slots (README).
    planned_loads: tuple[dict, ...] = ()

    @property
    def horizon_end(self) -> datetime:
        """The control horizon: the next local day's sunrise."""
        midnight = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight + timedelta(days=1, hours=self.sunrise_h)

    @property
    def valued(self) -> bool:
        # The engine level runs Dynamic Pricing, where deadlines are always
        # valued (margin 0 = round-trip losses only); the allocator level
        # values them only when the file asks for a margin.
        margin = self.settings["min_arbitrage_margin"]
        return self.level == "engine" or bool(margin and margin > 0)


def _keys(where: str, given, allowed: set, optional: set = frozenset()) -> None:
    unknown, missing = set(given) - allowed, allowed - optional - set(given)
    if unknown or missing:
        raise ScenarioError(
            f"{where}: unknown keys {sorted(unknown)}, missing keys {sorted(missing)}"
        )


def _hours(value: str) -> float:
    hour, minute = value.split(":")
    return int(hour) + int(minute) / 60.0


def _price_slots(spec: dict) -> tuple[PriceSlot, ...]:
    _keys("prices", spec, {"slot_minutes", "blocks"})
    step = timedelta(minutes=spec["slot_minutes"])
    slots: list[PriceSlot] = []
    for block in spec["blocks"]:
        _keys("prices.blocks[]", block, {"start", "end", "price"})
        start = datetime.fromisoformat(block["start"])
        end = datetime.fromisoformat(block["end"])
        if (end - start) % step or end <= start:
            raise ScenarioError(f"price block {block} is not a multiple of slot_minutes")
        if slots and start < slots[-1].end:
            raise ScenarioError(f"price block {block} overlaps the previous one")
        while start < end:
            slots.append(PriceSlot(start, start + step, float(block["price"])))
            start += step
    return tuple(slots)


def _consumption_bins(spec: dict) -> tuple[float, ...]:
    """The household's daily shape as 96 quarter-hour kWh values."""
    _keys(
        "consumption", spec, {"intervals_kwh", "profile_kw", "daily_total_kwh"},
        {"intervals_kwh", "profile_kw", "daily_total_kwh"},
    )
    if ("intervals_kwh" in spec) == ("profile_kw" in spec):
        raise ScenarioError("consumption needs exactly one of intervals_kwh / profile_kw")
    if "intervals_kwh" in spec:
        bins = [float(value) for value in spec["intervals_kwh"]]
        if len(bins) != INTERVAL_COUNT:
            raise ScenarioError(f"intervals_kwh needs {INTERVAL_COUNT} values")
    else:
        steps = [(_hours(step["from"]), float(step["kw"])) for step in spec["profile_kw"]]
        if not steps or steps[0][0] != 0.0 or steps != sorted(steps, key=lambda s: s[0]):
            raise ScenarioError("profile_kw must start at 00:00 and be in time order")
        bins = [
            [kw for start, kw in steps if start <= index / 4.0][-1] * 0.25
            for index in range(INTERVAL_COUNT)
        ]
    total = spec.get("daily_total_kwh")
    if total is not None:
        bins = [value * float(total) / sum(bins) for value in bins]
    return tuple(bins)


def load_scenario(path: Path) -> Scenario:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    _keys(path.name, raw, _TOP_KEYS, _OPTIONAL_TOP_KEYS)
    _keys("source", raw["source"], {"issue", "kind", "reporter", "date", "url"})
    if raw["source"]["kind"] not in ("issue", "discussion", "derived", "synthetic"):
        raise ScenarioError(f"unknown source kind {raw['source']['kind']!r}")
    _keys("settings", raw["settings"], _SETTINGS_KEYS)
    _keys("expected", raw["expected"], _EXPECTED_KEYS, _EXPECTED_KEYS)
    _keys("sun", raw["sun"], {"sunrise", "solar_noon"})
    solar = raw["solar"] or {"remaining_kwh": 0.0, "periods": []}
    _keys("solar", solar, {"remaining_kwh", "periods"})
    if not raw["expected"]:
        raise ScenarioError("expected is empty: the scenario asserts nothing")
    if "weekly" in raw:
        _keys("weekly", raw["weekly"], {"target_day", "pending"})
    if raw["level"] not in ("allocator", "engine"):
        raise ScenarioError(f"unknown level {raw['level']!r}")
    peak = raw["settings"]["peak_shaving"]
    if peak is not None:
        _keys("settings.peak_shaving", peak, {"limit_w", "soc_threshold"})
    for battery in raw["fleet"]:
        _keys("fleet[]", battery, _BATTERY_KEYS)
    for load in raw.get("planned_loads", ()):
        _keys("planned_loads[]", load, _PLANNED_KEYS, {"solar_surplus"})
    if raw.get("planned_loads") and raw["level"] != "engine":
        raise ScenarioError("planned loads need the engine level")
    zone = ZoneInfo(raw["time_zone"])
    periods = []
    for period in solar["periods"]:
        _keys("solar.periods[]", period, {"start", "end", "kwh"})
        periods.append(
            SolarForecastPeriod(
                datetime.fromisoformat(period["start"]).replace(tzinfo=zone),
                datetime.fromisoformat(period["end"]).replace(tzinfo=zone),
                period["kwh"],
            )
        )
    return Scenario(
        name=path.stem,
        level=raw["level"],
        now=datetime.fromisoformat(raw["now"]),
        time_zone=raw["time_zone"],
        sunrise_h=_hours(raw["sun"]["sunrise"]),
        solar_noon_h=_hours(raw["sun"]["solar_noon"]),
        slots=_price_slots(raw["prices"]),
        bins_kwh=_consumption_bins(raw["consumption"]),
        solar_remaining_kwh=float(solar["remaining_kwh"]),
        solar_periods=tuple(periods),
        fleet=tuple(raw["fleet"]),
        settings=raw["settings"],
        expected=raw["expected"],
        weekly=raw.get("weekly"),
        no_solar=raw["solar"] is None,
        planned_loads=tuple(raw.get("planned_loads", ())),
    )


# ----------------------------------------------------------------------
# Outcome shared by both levels
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class Outcome:
    reason: str
    # (slot, battery-side kWh) the plan books, in time order.
    booked: tuple[tuple[PriceSlot, float], ...]
    # The request the allocator received (the engine's first build).
    request: ChronologicalEvaluationRequest
    # The plan that build produced (2.0.0: the optimizer's, or the allocator's
    # for what it does not model yet) and the slots it charges to their end.
    plan: object = None
    to_end: frozenset = frozenset()
    planner: str | None = None
    # Slots the negative-price module charges to the top (no quota).
    to_top: frozenset = frozenset()
    # Slots the optimizer holds the battery in (Discharge Reserve on).
    holds: frozenset = frozenset()
    # Slots whose solar surplus the optimizer exports (Surplus Price Hold on).
    exported: frozenset = frozenset()
    # {slot: kW} the optimizer sells at (High-Price Sale on), None otherwise.
    sales: dict | None = None

    def describe(self) -> str:
        request = self.request
        lines = [
            f"reason={self.reason}  total={sum(k for _s, k in self.booked):.3f} kWh"
            f"  horizon_end={request.horizon_end:%Y-%m-%d %H:%M}",
            f"request: usable={request.usable_initial_kwh:.3f} kWh"
            f" headroom={request.headroom_kwh:.3f} kWh"
            f" required={request.total_required_kwh:.3f} kWh"
            f" power={request.effective_power_kw:.3f} kW"
            f" value_efficiency={request.import_value_efficiency}"
            f" margin={request.import_value_margin}"
            f" hold_allowed={request.hold_allowed}"
            f" from_deadlines={request.required_from_deadlines}",
        ]
        lines += [
            f"  {slot.start:%d %H:%M}-{slot.end:%H:%M} @{slot.price:.3f}: {kwh:.3f} kWh"
            for slot, kwh in self.booked
        ] or ["  (no slot booked)"]
        return "\n".join(lines)


# ----------------------------------------------------------------------
# Level "allocator"
# ----------------------------------------------------------------------

def _run_allocator(scenario: Scenario) -> Outcome:
    """Adapt the file the simplest way the engine would, with pure functions only."""
    settings = scenario.settings
    if (
        settings["peak_shaving"] is not None
        or settings["guaranteed_floor_soc"] is not None
        or settings["safety_margin_pct"]
        or (scenario.solar_remaining_kwh > 0 and not scenario.solar_periods)
    ):
        raise ScenarioError(
            "the allocator level has no peak shaving, guaranteed floor, safety "
            "margin or undated solar: use the engine level"
        )
    now, horizon_end = scenario.now, scenario.horizon_end
    zone = ZoneInfo(scenario.time_zone)
    intervals = []
    for start, end in build_boundaries(now, horizon_end):
        intervals.append(
            EnergyInterval(
                start,
                end,
                scenario.bins_kwh[start.hour * 4 + start.minute // 15]
                * ((end - start) / QUARTER),
                solar_forecast_period_energy_between(
                    scenario.solar_periods, start, end, timezone=zone
                ),
            )
        )
    intervals = cap_battery_drain(
        intervals, sum(b["max_discharge_w"] for b in scenario.fleet) / 1000.0
    )

    def energy(low: str, high: str) -> float:
        return sum(
            max(0.0, b[high] - b[low]) / 100.0 * b["capacity_kwh"]
            for b in scenario.fleet
        )

    usable, headroom = energy("min_soc", "soc"), energy("soc", "max_soc")
    balance = (
        sum(item.consumption_kwh for item in intervals)
        - usable
        - sum(item.solar_kwh for item in intervals)
    )
    margin = max(0.0, float(settings["min_arbitrage_margin"] or 0.0))
    efficiency = settings["round_trip_efficiency"]
    slots = [s for s in scenario.slots if s.end > now and s.start <= horizon_end]
    slot_ceilings, _reported = calculations.effective_charge_ceilings(
        slots, settings["max_price_threshold"], margin, efficiency, now=now
    )
    contracted_kw = settings["contracted_power_w"] / 1000.0
    request = ChronologicalEvaluationRequest(
        now=now,
        horizon_end=horizon_end,
        intervals=tuple(intervals),
        price_slots=tuple(slots),
        total_required_kwh=min(headroom, max(0.0, balance)),
        effective_power_kw=min(
            contracted_kw, sum(b["max_charge_w"] for b in scenario.fleet) / 1000.0
        ),
        headroom_kwh=headroom,
        usable_initial_kwh=usable,
        max_price_threshold=settings["max_price_threshold"],
        premium_price_threshold=settings["max_price_threshold"],
        slot_ceilings=slot_ceilings,
        import_value_efficiency=efficiency if scenario.valued else None,
        import_value_margin=margin if scenario.valued else 0.0,
        grid_carries_load_while_charging=True,
        grid_ceiling_kw=contracted_kw,
    )
    plan = evaluate_chronological_request(request).plan
    return Outcome(
        plan.reason,
        tuple((a.slot, a.planned_battery_kwh) for a in plan.allocations),
        request,
    )


# ----------------------------------------------------------------------
# Level "engine"
# ----------------------------------------------------------------------

class _Tracker:
    """Consumption tracker stand-in: a learned profile equal to the file's shape."""

    solar_profile = None

    def __init__(self, scenario: Scenario) -> None:
        self._scenario = scenario
        zone = ZoneInfo(scenario.time_zone)
        self.consumption_profile = SimpleNamespace(_timezone=lambda: zone)

    async def get_dynamic_base_consumption(self) -> float:
        return sum(self._scenario.bins_kwh)

    def calculate_sunrise(self, for_date=None) -> float:
        return self._scenario.sunrise_h

    def calculate_solar_noon(self, for_date=None) -> float:
        return self._scenario.solar_noon_h

    def forecast_consumption_between(self, start, end, *, fallback="legacy_daily"):
        """Mirror ``ConsumptionProfile.forecast_energy_between`` for a mature profile."""
        zone = ZoneInfo(self._scenario.time_zone)
        cursor, end = (
            value if value.tzinfo is None
            else value.astimezone(zone).replace(tzinfo=None)
            for value in (start, end)
        )
        bins = self._scenario.bins_kwh
        aggregate = [0.0] * INTERVAL_COUNT
        by_date: dict = {}
        while cursor < end:
            index = cursor.hour * 4 + cursor.minute // 15
            boundary = cursor.replace(
                minute=cursor.minute // 15 * 15, second=0, microsecond=0
            ) + QUARTER
            segment_end = min(end, boundary)
            aggregate[index] += bins[index] * ((segment_end - cursor) / QUARTER)
            by_date.setdefault(cursor.date(), list(bins))
            cursor = segment_end
        return ConsumptionForecast(
            sum(aggregate), aggregate, "profile", True,
            coverage_ratio=1.0, total_days=28, intervals_by_date=by_date,
        )


class _PlannedLoads:
    """``ExternalLoads`` for the file's planned loads: the real resolver on
    the file's values and the prices the engine passes, framed as
    ``planned_loads`` frames them (naive local). No solar claim is modelled."""

    def __init__(self, scenario: Scenario) -> None:
        self._specs = scenario.planned_loads
        self._zone = ZoneInfo(scenario.time_zone)
        self.calls: list[list] = []  # what each control build got

    def claimable_solar_demand_kwh(self):
        return None

    def planned_loads(self, *, now, horizon_end, price_slots, surplus=()):
        loads = []
        for spec in self._specs:
            load = resolve_planned_load(
                spec["name"],
                end=datetime.fromisoformat(spec["end"]),
                energy_kwh=spec["energy_kwh"],
                power_w=float(spec["power_w"]),
                present=True,
                solar_surplus=spec.get("solar_surplus", False),
                now=now.replace(tzinfo=self._zone),
                horizon_end=horizon_end,
                price_slots=price_slots,
                surplus=surplus,
            )
            loads.append(dataclasses.replace(load, pieces=tuple(
                dataclasses.replace(p, start=p.start.replace(tzinfo=None), end=p.end.replace(tzinfo=None))
                for p in load.pieces
            )))
        self.calls.append(loads)
        return loads


def _pin_clock(monkeypatch, manager: PricingManager, scenario: Scenario) -> None:
    """Pin every clock the evaluation reads to the scenario's ``now``.

    ``_now`` is the manager's own seam; the module ``datetime`` is patched the
    way the existing pricing tests do, for the reads that still bypass it.
    """
    zone = ZoneInfo(scenario.time_zone)

    class _ClockMeta(type):
        # The engine tests values with ``isinstance(x, datetime)`` against its
        # module-level name; a plain subclass would reject real datetimes.
        def __instancecheck__(cls, instance) -> bool:
            return isinstance(instance, datetime)

    class _Clock(datetime, metaclass=_ClockMeta):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return scenario.now
            return scenario.now.replace(tzinfo=zone).astimezone(tz)

    manager._now = lambda: scenario.now
    monkeypatch.setattr(pricing_engine, "datetime", _Clock, raising=False)
    monkeypatch.setattr(pricing_engine, "local_now", _Clock.now, raising=False)
    monkeypatch.setattr(calculations, "datetime", _Clock, raising=False)
    monkeypatch.setattr(calculations, "local_now", _Clock.now, raising=False)


def _controller(scenario: Scenario) -> SimpleNamespace:
    settings = scenario.settings
    peak = settings["peak_shaving"]
    floor = settings["guaranteed_floor_soc"]
    coordinators = [
        FakeCoordinator(
            name=f"battery_{index}",
            device_key=f"scenario_{index}",
            data={
                "battery_soc": float(battery["soc"]),
                "battery_total_energy": float(battery["capacity_kwh"]),
            },
            min_soc=battery["min_soc"],
            max_soc=battery["max_soc"],
            max_charge_power=battery["max_charge_w"],
            max_discharge_power=battery["max_discharge_w"],
        )
        for index, battery in enumerate(scenario.fleet, start=1)
    ]
    controller = SimpleNamespace(
        config_entry=SimpleNamespace(data={}, options={}),
        coordinators=coordinators,
        _consumption_tracker=_Tracker(scenario),
        # A house with panels, unless the file says ``"solar": null`` (#1038).
        solar_production_sensor=None if scenario.no_solar else "sensor.scenario_solar",
        # Settings from the file.
        predictive_charging_enabled=True,
        predictive_charging_overridden=False,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        max_price_threshold=settings["max_price_threshold"],
        min_arbitrage_margin=settings["min_arbitrage_margin"],
        round_trip_efficiency=settings["round_trip_efficiency"],
        # A scenario's peak_shaving.limit_w is what the v17 migration makes of it (#506):
        # the one grid import cap is the lower of the two numbers.
        max_contracted_power=(
            min(settings["contracted_power_w"], peak["limit_w"])
            if peak else settings["contracted_power_w"]
        ),
        max_charge_capacity=sum(b["max_charge_w"] for b in scenario.fleet),
        capacity_protection_enabled=peak is not None,
        capacity_protection_soc_threshold=peak["soc_threshold"] if peak else 0,
        _predictive_min_soc_floor_enabled=floor is not None,
        _predictive_min_soc_floor=floor or 0.0,
        _predictive_safety_margin_pct=settings["safety_margin_pct"],
        _discharge_reserve_mgr=SimpleNamespace(mark_stale=lambda _reason: None),
        # Features the bank does not model: off.
        dp_price_discharge_control=False,
        discharge_price_threshold=None,
        negative_price_charging_enabled=False,
        smart_predischarge_enabled=False,
        charge_delay_enabled=False,
        solar_profile_mode="active",
        price_sensor="sensor.scenario_prices",
        price_integration_type=PRICE_INTEGRATION_NORDPOOL,
        _solar_t_start=None,
        _external_loads=_PlannedLoads(scenario) if scenario.planned_loads else None,
        _daily_consumption_history=[],
        # Runtime state the evaluation reads and writes.
        _dynamic_pricing_schedule=None,
        _dynamic_pricing_evaluated_date=None,
        _dp_eval_retry_count=0,
        _dp_price_publication_reeval_date=None,
        _dp_arbitrage_ceiling=None,
        _dp_daily_avg_price=None,
        _dp_last_eval_soc=None,
        _last_decision_data=None,
        _last_chronological_diagnostics=None,
    )
    # The controller's own balance and planning helpers, unbound on the stub
    # (the idiom of test_weekly_predictive_charge.py).
    for name in (
        "_should_activate_grid_charging",
        "_planning_floor_soc",
        "_charge_ceiling_soc",
        "_is_capacity_protection_soc_limited",
        "_capacity_protection_coordinators",
    ):
        method = getattr(ChargeDischargeController, name)
        setattr(
            controller, name,
            lambda *args, _method=method, **kwargs: _method(controller, *args, **kwargs),
        )
    controller._is_battery_manual_owned = ChargeDischargeController._is_battery_manual_owned
    if scenario.weekly:
        _wire_weekly(controller, scenario.weekly)
    # Nameplate power: no temperature, taper or slot derating in a scenario.
    controller._battery_power_limit = lambda coordinator, is_charging: (
        coordinator.max_charge_power if is_charging else coordinator.max_discharge_power
    )
    return controller


def _wire_weekly(controller, weekly: dict) -> None:
    """A Weekly Full Charge day: the real manager for the window (its sunrise
    from the stub tracker), ``is_active`` replaced by the file's ``pending``
    (the real one reads an unpinned ``datetime.now()``)."""
    from custom_components.omnibattery.control.weekly_full_charge import (
        WeeklyFullChargeManager,
    )

    controller.weekly_full_charge_enabled = True
    controller.weekly_full_charge_day = weekly["target_day"]
    controller._weekly_full_charge_skip_delay = True
    manager = WeeklyFullChargeManager.__new__(WeeklyFullChargeManager)
    manager._controller = controller
    manager.is_active = lambda: bool(weekly["pending"])
    controller._weekly_charge_mgr = manager
    controller._weekly_full_charge_pending = lambda: (
        ChargeDischargeController._weekly_full_charge_pending(controller)
    )


def _run_engine(scenario: Scenario, monkeypatch, *, executor: bool = False) -> Outcome:
    controller = _controller(scenario)
    hass = SimpleNamespace(
        config=SimpleNamespace(time_zone=scenario.time_zone, currency="EUR"),
        states=SimpleNamespace(get=lambda _entity_id: None),
    )
    if executor:  # Home Assistant's: a worker thread, the loop stays free
        hass.async_add_executor_job = lambda fn, *args: (
            asyncio.get_running_loop().run_in_executor(None, fn, *args)
        )
    controller.hass = hass
    manager = PricingManager(hass, controller)
    controller._pricing_mgr = manager
    _pin_clock(monkeypatch, manager, scenario)

    async def _no_io(*_args, **_kwargs):
        return None

    solar_input = SolarForecastInput(
        scenario.solar_remaining_kwh,
        "remaining_sensor",
        periods=scenario.solar_periods or None,
        original_source="remaining",
    )
    # The only replaced collaborators are the ones that would do I/O: the
    # price feed, the forecast sensor, the service refresh and the notification.
    if controller.price_sensor:  # a tariff typed by hand is its own feed
        manager._raw_price_slots = lambda *, quiet=False: (list(scenario.slots), "no_slots")
    if not scenario.no_solar:  # without a forecast sensor the real reader runs
        manager._read_remaining_solar_input = lambda **_kwargs: solar_input
    manager._maybe_refresh_service_prices = _no_io
    manager._send_dynamic_pricing_notification = _no_io

    requests: list[ChronologicalEvaluationRequest] = []
    plans: list = []
    evaluate = manager.evaluate_chronological_projection
    evaluate_dp = manager.evaluate_dynamic_pricing_plan

    def _recording(request):
        requests.append(request)
        result = evaluate(request)
        plans.append(result.plan)
        return result

    def _recording_dp(request):
        requests.append(request)
        result = evaluate_dp(request)
        plans.append(result.plan)
        return result

    manager.evaluate_chronological_projection = _recording
    manager.evaluate_dynamic_pricing_plan = _recording_dp

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.REMAINING
        )
    )

    decision = controller._last_decision_data or {}
    reason = decision.get("chronological_plan_reason")
    # Not a ScenarioMismatch: an xfail must never hide a planner fallback.
    assert reason is not None, "the chronological planner did not run"
    assert not str(reason).startswith("fallback"), f"planner fell back: {reason}"
    assert "optimizer_error" not in str(decision.get("planner")), "the optimizer failed"
    if not requests:
        raise ScenarioError("no chronological request reached the allocator")
    request = requests[0]
    _check_wiring(scenario, request, decision)
    if scenario.planned_loads:
        calls = controller._external_loads.calls
        assert calls, "no control build asked for the planned loads"
        _check_reservation(request, calls[0])
        assert controller._dp_planned_loads == tuple(calls[-1]), "the control plan's loads are not kept"

    schedule = controller._dynamic_pricing_schedule
    booked: dict[PriceSlot, float] = {}
    if schedule is not None and schedule.deficit_charging_needed:
        if not schedule.chronological_planning_active:
            raise ScenarioError("the schedule was not built by the chronological planner")
        booked = dict(schedule.slot_energy_targets_kwh)
    return Outcome(
        str(reason),
        tuple(sorted(booked.items(), key=lambda item: item[0].start)),
        request,
        plans[0],
        frozenset(getattr(schedule, "slot_charge_to_end", ()) or ()),
        decision.get("planner"),
        frozenset(
            slot
            for slot, purpose in (getattr(schedule, "slot_purposes", None) or {}).items()
            if purpose in (SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED)
        ),
        frozenset(getattr(controller, "_dp_plan_holds", None) or ()),
        frozenset(getattr(controller, "_dp_plan_exports", None) or ()),
        getattr(controller, "_dp_plan_sales", None),
    )


def _check_wiring(scenario: Scenario, request, decision: dict) -> None:
    """The stub reached the planner with the file's settings, not a silent default."""
    settings = scenario.settings
    expected = {
        "now": scenario.now,
        "max_price_threshold": settings["max_price_threshold"],
        "import_value_efficiency": (
            settings["round_trip_efficiency"] if scenario.valued else None
        ),
        "import_value_margin": (
            max(0.0, float(settings["min_arbitrage_margin"] or 0.0))
            if scenario.valued
            else 0.0
        ),
        "hold_allowed": True,
    }
    wrong = {
        name: (getattr(request, name), value)
        for name, value in expected.items()
        if getattr(request, name) != value
    }
    if decision.get("chronological_source") != "profile":
        wrong["chronological_source"] = (decision.get("chronological_source"), "profile")
    if request.effective_power_kw <= 0:
        wrong["effective_power_kw"] = (request.effective_power_kw, "> 0")
    if wrong:
        raise ScenarioError(f"harness wiring (got, wanted): {wrong}")


def _check_reservation(request, loads) -> None:
    """The plan's quarters carry the loads' grid part: without it R2 would
    hold vacuously. A solar-surplus load reserves only what the sun leaves."""
    span = (request.now, request.horizon_end)
    grid = planned_kwh([x for x in loads if not x.solar_surplus], *span)
    sun = planned_kwh([x for x in loads if x.solar_surplus], *span)
    reserved = sum(i.reserved_import_kwh for i in request.intervals)
    assert grid - _EPS <= reserved <= grid + sun + _EPS, (
        f"reserved {reserved:.3f} kWh, the loads plan {grid:.3f} on the grid + {sun:.3f} on the sun"
    )


def grid_ceiling_violations(outcome: Outcome) -> list[str]:
    """R2: in no quarter do the plan's grid charge, the house import it sees
    and the reservation pass the import ceiling; where house + reservation
    already reach it, no grid charge. Per quarter from the optimizer's own
    actions (the booked slots are per slot and SOC-rounded)."""
    request, plan = outcome.request, outcome.plan
    actions = getattr(plan, "quarter_actions", None)
    if actions is None:
        raise ScenarioError(f"R2 reads the optimizer's quarters; this plan is {outcome.planner}")
    if request.grid_ceiling_kw is None:
        return []
    by_start = {i.start: i for i in request.intervals}
    found = []
    for begin, end, kind, _price, stored in actions:
        if kind != "charge":
            continue
        i = by_start[begin]
        room = request.grid_ceiling_kw * (end - begin).total_seconds() / 3600.0
        house = max(0.0, i.grid_load_kwh - i.solar_kwh)
        grid = stored / plan.charge_efficiency
        if (house + i.reserved_import_kwh >= room - _EPS and stored > _EPS) or (
            grid + house + i.reserved_import_kwh > room + _EPS
        ):
            found.append(
                f"{begin:%d %H:%M}: charge {grid:.3f} + house {house:.3f}"
                f" + reserved {i.reserved_import_kwh:.3f} kWh, ceiling {room:.3f}"
            )
    return found


# ----------------------------------------------------------------------
# Assertions
# ----------------------------------------------------------------------

def use_value_violations(
    outcome: Outcome, prices: tuple[PriceSlot, ...], efficiency: float
) -> list[str]:
    """Booked slots that cost more than the import their energy displaces.

    The plan is replayed first in, first out: the battery covers the house
    (load less solar) with the oldest stored energy, a slot charges from its
    start at the planned power until its energy is stored and the grid carries
    the house meanwhile. A slot's use price is the average import price of
    the quarter-hours that drain its energy; energy still stored at the end of
    the horizon is not valued. A slot fails when
    ``price > use price x round-trip efficiency``.
    """
    request = outcome.request
    rate = request.effective_power_kw * CHARGE_EFFICIENCY
    capacity = request.usable_initial_kwh + request.headroom_kwh
    # FIFO batches: [kWh left, booked slot or None for free energy].
    stored: list[list] = [[request.usable_initial_kwh, None]]
    pending = {slot: kwh for slot, kwh in outcome.booked}
    drained: dict[PriceSlot, list[float]] = {slot: [0.0, 0.0] for slot in pending}
    for interval in sorted(request.intervals, key=lambda item: item.start):
        hours = (interval.end - interval.start).total_seconds() / 3600.0
        charging_hours = 0.0
        for slot, left in pending.items():
            if left <= _EPS or not (slot.start <= interval.start < slot.end):
                continue
            charging_hours = min(hours, left / rate) if rate > 0 else 0.0
            energy = min(left, rate * charging_hours)
            pending[slot] = left - energy
            stored.append([energy, slot])
        flow = (interval.solar_kwh - interval.consumption_kwh) * (
            1.0 - charging_hours / hours
        )
        if flow > 0:
            room = capacity - sum(batch[0] for batch in stored)
            stored.append([max(0.0, min(flow, room)), None])
            continue
        price = next(
            (s.price for s in prices if s.start <= interval.start < s.end), None
        )
        need = -flow
        for batch in stored:
            take = min(need, batch[0])
            batch[0] -= take
            need -= take
            if take > 0 and batch[1] is not None and price is not None:
                drained[batch[1]][0] += take
                drained[batch[1]][1] += take * price
    violations = []
    for slot, (kwh, cost) in sorted(drained.items(), key=lambda item: item[0].start):
        if kwh <= _EPS:
            continue
        use_price = cost / kwh
        if slot.price > use_price * efficiency + _EPS:
            violations.append(
                f"{slot.start:%d %H:%M} @{slot.price:.3f} > {use_price * efficiency:.3f}"
                f" (use price {use_price:.3f} x efficiency {efficiency:.2f},"
                f" {kwh:.2f} kWh used)"
            )
    return violations


def check_expected(scenario: Scenario, outcome: Outcome) -> None:
    expected = scenario.expected
    failures: list[str] = []

    def kwh_between(start: datetime, end: datetime) -> float:
        return sum(k for slot, k in outcome.booked if start <= slot.start < end)

    def in_range(label: str, value: float, spec: dict) -> None:
        low, high = spec.get("min_kwh"), spec.get("max_kwh")
        if (low is not None and value < low - _EPS) or (
            high is not None and value > high + _EPS
        ):
            failures.append(f"{label}: {value:.3f} kWh, expected {low} .. {high}")

    if "reason" in expected and outcome.reason != expected["reason"]:
        failures.append(f"reason {outcome.reason!r}, expected {expected['reason']!r}")
    if "total_kwh" in expected:
        _keys("expected.total_kwh", expected["total_kwh"], {"min_kwh", "max_kwh"}, {"min_kwh", "max_kwh"})
        in_range("total", sum(k for _s, k in outcome.booked), expected["total_kwh"])
    for window in expected.get("windows", ()):
        _keys("expected.windows[]", window, {"start", "end", "min_kwh", "max_kwh"}, {"min_kwh", "max_kwh"})
        in_range(
            f"window {window['start']} .. {window['end']}",
            kwh_between(
                datetime.fromisoformat(window["start"]),
                datetime.fromisoformat(window["end"]),
            ),
            window,
        )
    if "no_slot_before" in expected:
        limit = datetime.fromisoformat(expected["no_slot_before"])
        early = [s for s, k in outcome.booked if k > _EPS and s.start < limit]
        if early:
            failures.append(f"{len(early)} slot(s) booked before {limit:%d %H:%M}")
    if "no_slot_after" in expected:
        limit = datetime.fromisoformat(expected["no_slot_after"])
        late = [s for s, k in outcome.booked if k > _EPS and s.end > limit]
        if late:
            failures.append(f"{len(late)} slot(s) booked after {limit:%d %H:%M}")
    if "horizon_reaches" in expected:
        limit = datetime.fromisoformat(expected["horizon_reaches"])
        if outcome.request.horizon_end < limit:
            failures.append(
                f"horizon ends {outcome.request.horizon_end:%d %H:%M}, "
                f"expected to reach {limit:%d %H:%M}"
            )
    if expected.get("no_charge_above_use_value"):
        failures += [
            f"charged above its use value: {line}"
            for line in use_value_violations(
                outcome, scenario.slots, scenario.settings["round_trip_efficiency"]
            )
        ]
    if failures:
        raise ScenarioMismatch(
            f"{scenario.name}:\n- " + "\n- ".join(failures) + "\n" + outcome.describe()
        )


def run_scenario(scenario: Scenario, monkeypatch) -> Outcome:
    if scenario.level == "allocator":
        return _run_allocator(scenario)
    return _run_engine(scenario, monkeypatch)


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------

def _params():
    for path in sorted(SCENARIO_DIR.glob("*.json")):
        reason = json.loads(path.read_text(encoding="utf-8")).get("xfail")
        marks = (
            [pytest.mark.xfail(strict=True, reason=reason, raises=ScenarioMismatch)]
            if reason
            else []
        )
        yield pytest.param(path, id=path.stem, marks=marks)


@pytest.mark.parametrize("path", list(_params()))
def test_scenario(path, monkeypatch):
    scenario = load_scenario(path)
    outcome = run_scenario(scenario, monkeypatch)
    if scenario.planned_loads:  # R2 is a rule, not an expectation: never under xfail
        assert grid_ceiling_violations(outcome) == [], outcome.describe()
    check_expected(scenario, outcome)


def _sales(scenario: Scenario, monkeypatch, export) -> tuple[Outcome, tuple]:
    """The file's night with High-Price Sale on ("surplus + arbitrage") and the
    battery's export price ``export(slot)``: (outcome, planned loads kept)."""
    box = {}
    real = _controller

    def controller(s):
        c = box["c"] = real(s)
        c.export_price_sensor = "sensor.scenario_export"
        c.high_price_discharge_enabled = True
        c.high_price_discharge_max_power_w = 2500.0
        c._high_price_discharge_mgr = SimpleNamespace(feature_enabled=lambda: True)
        return c

    monkeypatch.setattr(sys.modules[__name__], "_controller", controller)
    monkeypatch.setattr(
        PricingManager, "get_future_export_price_slots",
        lambda self, horizon_end=None, **_kw: [
            PriceSlot(s.start, s.end, export(s)) for s in self._raw_price_slots(quiet=True)[0]
        ],
    )
    outcome = _run_engine(scenario, monkeypatch)
    return outcome, box["c"]._dp_planned_loads


PLANNED_FILES = sorted(
    path for path in SCENARIO_DIR.glob("*.json")
    if json.loads(path.read_text(encoding="utf-8")).get("planned_loads")
)


@pytest.mark.parametrize("path", PLANNED_FILES, ids=lambda p: p.stem)
def test_r4_no_sale_in_a_reserved_quarter(path, monkeypatch):
    """R4: High-Price Sale never sells where a planned load reserved import
    (it would end in the car). The sale pays only inside the reservation, so
    without the load the plan sells there; with it, nowhere it reserved."""
    scenario = load_scenario(path)
    _plain, loads = _sales(scenario, monkeypatch, lambda s: 0.0)

    def reserved(slot):
        return planned_kwh(loads, slot.start, slot.end) > _EPS

    export = lambda s: 0.9 if reserved(s) else 0.0  # noqa: E731
    free, _ = _sales(dataclasses.replace(scenario, planned_loads=()), monkeypatch, export)
    assert any(reserved(slot) for slot in free.sales or ()), "the sale is not tested here"
    loaded, _ = _sales(scenario, monkeypatch, export)
    assert loaded.sales is not None
    assert [slot for slot in loaded.sales if reserved(slot)] == []


def test_the_bank_has_scenarios_at_both_levels():
    levels = {load_scenario(path).level for path in SCENARIO_DIR.glob("*.json")}
    assert levels == {"allocator", "engine"}


def test_an_unknown_key_is_rejected(tmp_path):
    raw = json.loads(next(SCENARIO_DIR.glob("*.json")).read_text(encoding="utf-8"))
    raw["settings"]["min_arbitrage_margn"] = 0.05
    path = tmp_path / "typo.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ScenarioError, match="min_arbitrage_margn"):
        load_scenario(path)


def test_use_value_replay_flags_a_charge_used_at_its_own_price():
    """1 kWh bought at 0.40 and used in the same 0.40 hour loses the round trip;
    the same kWh used in a 0.60 hour does not."""
    base = datetime(2026, 1, 1)

    def outcome(use_hour: int) -> Outcome:
        intervals = tuple(
            EnergyInterval(
                base + index * QUARTER,
                base + (index + 1) * QUARTER,
                0.25 if index // 4 == use_hour else 0.0,
                0.0,
            )
            for index in range(12)
        )
        request = ChronologicalEvaluationRequest(
            now=base,
            horizon_end=base + timedelta(hours=3),
            intervals=intervals,
            price_slots=prices,
            total_required_kwh=1.0,
            effective_power_kw=4.0 / CHARGE_EFFICIENCY,
            headroom_kwh=5.0,
        )
        return Outcome("ok", ((prices[0], 0.75),), request)

    prices = (
        PriceSlot(base, base + timedelta(hours=1), 0.40),
        PriceSlot(base + timedelta(hours=1), base + timedelta(hours=2), 0.60),
        PriceSlot(base + timedelta(hours=2), base + timedelta(hours=3), 0.40),
    )

    # Hour 0: charged in the first quarter (the grid carries the house), used
    # in the other three at 0.40 -> 0.40 > 0.40 x 0.85.
    assert len(use_value_violations(outcome(0), prices, 0.85)) == 1
    # Hour 1 at 0.60 -> 0.40 <= 0.51.
    assert use_value_violations(outcome(1), prices, 0.85) == []


def test_more_consumption_never_drops_the_guaranteed_floor(tmp_path, monkeypatch):
    """#834: a battery under the guaranteed floor keeps it whatever the
    forecast consumption; v2.0.0b1 booked 3.99 -> 2.05 -> 2.28 kWh."""
    raw = json.loads(
        (SCENARIO_DIR / "834-floor-kept-with-larger-deficit.json").read_text(encoding="utf-8")
    )
    totals = []
    for daily_kwh in (5.0, 12.0, 16.0):
        raw["consumption"]["daily_total_kwh"] = daily_kwh
        path = tmp_path / f"floor-{daily_kwh:g}.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        outcome = run_scenario(load_scenario(path), monkeypatch)
        assert outcome.request.floor_kwh > 0, daily_kwh
        totals.append(sum(k for _s, k in outcome.booked))
    assert all(b >= a - _EPS for a, b in zip(totals, totals[1:])), totals


def test_no_solar_plan_reaches_the_evening_peak_with_price_discharge_control(monkeypatch):
    """#1038 as reported: Price Discharge Control idles the battery under its
    threshold, so up to solar noon only the morning peak drained and the plan
    booked 1.69 kWh, leaving tomorrow's evening peak to the grid."""
    scenario = load_scenario(SCENARIO_DIR / "1038-no-solar-horizon-stops-at-noon.json")
    make = _controller

    def _with_price_discharge_control(s):
        controller = make(s)
        controller.dp_price_discharge_control = True
        controller.discharge_price_threshold = 0.2363
        return controller

    monkeypatch.setattr(sys.modules[__name__], "_controller", _with_price_discharge_control)
    outcome = _run_engine(scenario, monkeypatch)
    assert outcome.request.horizon_end == datetime(2026, 12, 5, 0, 0)
    assert sum(k for _s, k in outcome.booked) == pytest.approx(4.096, abs=0.01)


def test_pre_slot_gate_keeps_the_optimizer_charge(monkeypatch):
    """The gate an hour before a slot decided on the old scalar balance, which
    counts the whole day's sun: it dropped the night charge the optimizer
    booked for the dear morning before the sun, and replaced the decision
    (``planner`` lost, so the panel fell back to the old projection)."""
    scenario = load_scenario(SCENARIO_DIR / "000-pre-slot-gate-sunny-morning.json")
    built = {}
    make = _controller
    monkeypatch.setattr(
        sys.modules[__name__], "_controller",
        lambda s: built.setdefault("controller", make(s)),
    )
    outcome = _run_engine(scenario, monkeypatch)
    controller = built["controller"]
    manager = controller._pricing_mgr
    first = min(slot for slot, _kwh in outcome.booked)
    assert outcome.planner == "optimizer"

    # An hour before the slot: the battery on the plan's line, and the
    # remaining-today sensor now reporting the whole day's sun.
    gate_at = first.start.replace(tzinfo=None) - timedelta(hours=1)
    _pin_clock(monkeypatch, manager, dataclasses.replace(scenario, now=gate_at))
    for coordinator in controller.coordinators:
        coordinator.data["battery_soc"] = int(manager.projected_soc_now() + 1e-6)
    sun_today = SolarForecastInput(
        sum(period.energy_kwh for period in scenario.solar_periods),
        "remaining_sensor",
        periods=scenario.solar_periods,
        original_source="remaining",
    )
    manager._read_remaining_solar_input = lambda **_kwargs: sun_today
    sent = []

    async def _record(slot, _decision):
        sent.append(slot)

    manager._send_dp_pre_slot_reevaluation_notification = _record
    # The old balance really sees no deficit here; otherwise this proves nothing.
    scalar = asyncio.run(
        manager._evaluate_remaining_grid_charging(
            now=gate_at, horizon_end=controller._dp_planning_end
        )
    )
    assert scalar["should_charge"] is False

    controller._current_price_slot_active = False  # no slot charging yet
    asyncio.run(manager._check_dp_pre_slot_reevaluation())

    assert manager._effective_slot_purpose(first) == SLOT_PURPOSE_DEFICIT
    assert controller._last_decision_data["planner"] == "optimizer"
    assert sent == []  # no balance was taken: nothing to announce


def _on_a_day_night_tariff(monkeypatch, *, night_price: float) -> Outcome:
    """#1038's house (no panels, 5.12 kWh at its minimum, a Thursday at 17:21)
    on a day/night tariff typed by hand: 0.25 by day, ``night_price`` from
    23:00 to 07:00. The provider is the price feed; no slot is stubbed."""
    scenario = load_scenario(SCENARIO_DIR / "1038-no-solar-horizon-stops-at-noon.json")
    scenario = dataclasses.replace(
        scenario, settings={**scenario.settings, "max_price_threshold": None}
    )
    make = _controller

    def _with_the_fixed_tariff(s):
        controller = make(s)
        controller.price_sensor = None
        controller.price_integration_type = "fixed_tariff"
        controller.fixed_tariff_bands = [{
            "start_time": "23:00:00", "end_time": "07:00:00", "price": night_price,
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        }]
        controller.fixed_tariff_base_price = 0.25
        controller._td20_workdays = {}
        return controller

    monkeypatch.setattr(sys.modules[__name__], "_controller", _with_the_fixed_tariff)
    return _run_engine(scenario, monkeypatch)


def test_fixed_tariff_plans_to_the_end_of_tomorrow_and_charges_in_the_cheap_band(monkeypatch):
    outcome = _on_a_day_night_tariff(monkeypatch, night_price=0.08)
    assert outcome.planner == "optimizer"
    assert outcome.request.horizon_end == datetime(2026, 12, 5, 0, 0)
    assert sum(kwh for _slot, kwh in outcome.booked) > 1.0
    assert {slot.price for slot, _kwh in outcome.booked} == {0.08}
    night = (datetime(2026, 12, 3, 23, 0), datetime(2026, 12, 4, 7, 0))
    late = datetime(2026, 12, 4, 23, 0)
    assert all(
        night[0] <= slot.start < night[1] or slot.start >= late
        for slot, _kwh in outcome.booked
    )


def test_fixed_tariff_with_one_price_all_day_does_not_charge(monkeypatch):
    outcome = _on_a_day_night_tariff(monkeypatch, night_price=0.25)
    assert outcome.request.horizon_end == datetime(2026, 12, 5, 0, 0)
    assert outcome.booked == ()


def _entsoe_sensor(slots) -> SimpleNamespace:
    """The price sensor as ENTSO-e writes it: a new state object per change."""
    midnight = slots[0].start.replace(hour=0, minute=0) + timedelta(days=1)
    entries = [
        (s.start, {"time": s.start.isoformat(sep=" "), "price": s.price}) for s in slots
    ]
    return SimpleNamespace(
        state=str(slots[0].price),
        attributes={
            "prices_today": [e for start, e in entries if start < midnight],
            "prices_tomorrow": [e for start, e in entries if start >= midnight],
        },
        last_updated=object(),
    )


def test_re_evaluate_button_plans_tomorrow_once_its_prices_arrive(monkeypatch):
    """#1025: the evening plan ran without tomorrow's prices (ENTSO-e late);
    they reach the price sensor at 19:00 and the user presses Re-evaluate.
    The button must plan across tomorrow and announce it, as a reload does."""
    scenario = load_scenario(SCENARIO_DIR / "834-horizon-extends-with-solar-periods.json")
    midnight = scenario.now.replace(hour=0, minute=0) + timedelta(days=1)
    sensor = {"state": _entsoe_sensor([s for s in scenario.slots if s.start < midnight])}

    def _loaded():
        """A manager as the integration sets it up: what a reload builds."""
        from custom_components.omnibattery.const import PRICE_INTEGRATION_ENTSOE

        controller = _controller(scenario)
        controller.price_integration_type = PRICE_INTEGRATION_ENTSOE
        hass = SimpleNamespace(
            config=SimpleNamespace(time_zone=scenario.time_zone, language="en"),
            states=SimpleNamespace(get=lambda _entity_id: sensor["state"]),
        )
        controller.hass = hass
        manager = PricingManager(hass, controller)
        controller._pricing_mgr = manager
        _pin_clock(monkeypatch, manager, scenario)
        solar_input = SolarForecastInput(
            scenario.solar_remaining_kwh,
            "remaining_sensor",
            periods=scenario.solar_periods or None,
            original_source="remaining",
        )
        manager._read_remaining_solar_input = lambda **_kwargs: solar_input

        async def _no_io(*_args, **_kwargs):
            return None

        manager._maybe_refresh_service_prices = _no_io
        manager.sent = []

        async def _shown(title, message, *_args):
            manager.sent.append(message)
            return True

        manager._async_create_predictive_notification = _shown
        return manager

    def _press(manager):  # button.py, ReevaluateDynamicPricingButton.async_press
        asyncio.run(
            manager.evaluate_dynamic_pricing_now(
                horizon=DynamicPricingEvaluationHorizon.REMAINING,
                extended_horizon=True,
            )
        )

    running = _loaded()
    _press(running)
    assert running._controller._dp_planning_end is None
    assert len(running.sent) == 1

    sensor["state"] = _entsoe_sensor(scenario.slots)
    _press(running)
    reloaded = _loaded()
    _press(reloaded)

    assert reloaded._controller._dp_planning_end is not None  # the reload extends
    assert running.planning_horizon_reason == reloaded.planning_horizon_reason
    assert running._controller._dp_planning_end == reloaded._controller._dp_planning_end
    assert len(running.sent) == 2  # a new plan is announced
    assert running.sent[-1] == reloaded.sent[-1]


@pytest.mark.parametrize(
    "no_solar, end",
    [(True, "2026-12-05T00:00"), (False, "2026-12-04T12:14")],
    ids=["whole-day", "noon"],
)
def test_price_discharge_judges_tomorrow_by_its_own_average(monkeypatch, no_solar, end):
    """PR #1091: after an expensive day, a cheaper tomorrow still discharges in
    its own dear hours, so the plan charges for them."""
    today, hour = datetime(2026, 12, 3), timedelta(hours=1)
    prices = [0.33] * 24 + [0.14] * 7 + [0.31] * 2 + [0.20] * 8 + [0.31] * 4 + [0.20] * 3
    scenario = load_scenario(SCENARIO_DIR / "1038-no-solar-horizon-stops-at-noon.json")
    scenario = dataclasses.replace(
        scenario,
        no_solar=no_solar,
        now=today + 16 * hour,
        slots=tuple(
            PriceSlot(today + i * hour, today + (i + 1) * hour, price)
            for i, price in enumerate(prices)
        ),
        settings=dict(scenario.settings, max_price_threshold=None),
    )
    make = _controller

    def controller(s):
        c = make(s)
        c.dp_price_discharge_control = True
        return c

    monkeypatch.setattr(sys.modules[__name__], "_controller", controller)
    outcome = _run_engine(scenario, monkeypatch)
    assert outcome.request.horizon_end == datetime.fromisoformat(end)
    assert sum(kwh for _slot, kwh in outcome.booked) > 0.5
