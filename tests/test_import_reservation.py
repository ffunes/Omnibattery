"""Import reservation (docs/plans/evcc-carga-planificada, phases 0 and 2).

A quarter's ``reserved_import_kwh`` is grid import somebody else booked (a
planned load): it narrows the ceiling left for the battery's grid charge and
is never house load. Each reader is tested directly: the engine falls back to
the allocator when the optimizer raises, so an engine-level test alone could
pass through the wrong one. The engine tests assert which planner ran.
"""
from __future__ import annotations

import dataclasses
import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.const import PREDICTIVE_MODE_TIME_SLOT
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.chronological import (
    ChronologicalEvaluationRequest,
    EnergyInterval,
    allocate_price_slots,
    build_energy_deadlines,
)
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.pricing.optimizer import _slot_groups, optimize_charge
from custom_components.omnibattery.pricing.planned_load import (
    STATUS_NO_PLAN,
    STATUS_VALID,
    PlannedLoad,
    PlannedPiece,
    reserve_planned_import,
    resolve_planned_load,
)
from custom_components.omnibattery.tracking.consumption_profile import (
    INTERVAL_COUNT,
    ConsumptionForecast,
)
from tests import test_predictive_scenarios as h

T0 = datetime(2026, 11, 10, 0, 0)
Q = timedelta(minutes=15)
CEILING_KW = 4.0


def _request(prices, reserved=None, *, house=0.1):
    """One quarter per price; ``reserved`` maps a quarter index to its kWh."""
    reserved = reserved or {}
    intervals = tuple(
        EnergyInterval(T0 + i * Q, T0 + (i + 1) * Q, house, 0.0,
                       reserved_import_kwh=reserved.get(i, 0.0))
        for i in range(len(prices))
    )
    slots = tuple(PriceSlot(T0 + i * Q, T0 + (i + 1) * Q, p) for i, p in enumerate(prices))
    return ChronologicalEvaluationRequest(
        now=T0, horizon_end=T0 + len(prices) * Q, intervals=intervals, price_slots=slots,
        total_required_kwh=0.0, effective_power_kw=2.5, headroom_kwh=8.5,
        usable_initial_kwh=0.5, max_price_threshold=None, import_value_efficiency=0.85,
        import_value_margin=0.0, grid_ceiling_kw=CEILING_KW, fleet_capacity_kwh=10.0,
        fleet_soc_pct=15.0, soc_resolution_pct=1.0, discharge_kw=0.8,
        negative_price_charging=True,
    )


@pytest.mark.parametrize("value", [-0.1, float("nan"), float("inf")])
def test_a_reservation_must_be_finite_and_not_negative(value):
    with pytest.raises(ValueError, match="reserved_import_kwh"):
        EnergyInterval(T0, T0 + Q, 0.1, 0.0, reserved_import_kwh=value)


def test_the_optimizer_takes_the_reservation_off_the_ceiling_not_the_house():
    plain = [q for _s, qs, _e in _slot_groups(_request([0.1, 0.1])) for q in qs]
    booked = [q for _s, qs, _e in _slot_groups(_request([0.1, 0.1], {0: 0.9})) for q in qs]
    assert plain[0].ceiling_kwh == pytest.approx(CEILING_KW * 0.25)
    assert booked[0].ceiling_kwh == pytest.approx(CEILING_KW * 0.25 - 0.9)
    assert booked[1].ceiling_kwh == plain[1].ceiling_kwh
    assert [q.house_kwh for q in booked] == [q.house_kwh for q in plain]


def test_a_reservation_past_the_ceiling_leaves_no_grid_charge_there():
    (quarter,) = [q for _s, qs, _e in _slot_groups(_request([0.1], {0: 5.0})) for q in qs]
    assert quarter.ceiling_kwh == 0.0


def _bought(plan):
    return {a.slot.start: a.planned_battery_kwh for a in plan.allocations}


def test_the_optimizer_buys_elsewhere_when_the_cheap_quarter_is_booked():
    # Quarter 0 is the cheap one. Booked whole, the plan must buy in the
    # dearer quarter 1 or not at all: never in quarter 0.
    prices = [0.01, 0.05] + [0.40] * 6
    free = _bought(optimize_charge(_request(prices)).plan)
    booked = _bought(optimize_charge(_request(prices, {0: CEILING_KW * 0.25})).plan)
    assert free.get(T0, 0.0) > 0.0
    assert booked.get(T0, 0.0) == 0.0


def test_a_zero_reservation_changes_nothing():
    # R3: reservation zero = today's plan, quarter by quarter.
    prices = [0.01, 0.05] + [0.40] * 6
    assert optimize_charge(_request(prices, {0: 0.0, 3: 0.0})) == optimize_charge(_request(prices))


def test_the_allocator_takes_the_reservation_off_the_ceiling():
    def stored(reserved):
        request = _request([0.1, 0.5], reserved, house=0.0)
        intervals = list(request.intervals) + [
            EnergyInterval(T0 + 2 * Q, T0 + 3 * Q, 3.0, 0.0)
        ]
        plan = allocate_price_slots(
            intervals,
            build_energy_deadlines(intervals, usable_initial_kwh=0.0),
            request.price_slots,
            total_required_kwh=3.0,
            effective_power_kw=CEILING_KW,
            charge_efficiency=1.0,
            now=T0,
            horizon_end=T0 + 3 * Q,
            grid_ceiling_kw=CEILING_KW,
        )
        return {a.slot.start: a.planned_battery_kwh for a in plan.allocations}

    assert stored(None)[T0] == pytest.approx(CEILING_KW * 0.25)
    # 0.6 kWh of the quarter's 1.0 kWh of import room is somebody else's.
    assert stored({0: 0.6})[T0] == pytest.approx(0.4)


def test_planned_pieces_book_the_part_that_overlaps_each_quarter():
    intervals = list(_request([0.1] * 4).intervals)
    load = PlannedLoad(
        name="Wallbox", status=STATUS_VALID,
        # 4 kW from 00:10 to 00:40: 5, 15 and 10 minutes of the first three quarters.
        pieces=(PlannedPiece(T0 + timedelta(minutes=10), T0 + timedelta(minutes=40), 4000.0),),
    )
    out = reserve_planned_import(intervals, [load, PlannedLoad("Idle", STATUS_NO_PLAN)])
    assert [i.reserved_import_kwh for i in out] == pytest.approx([4 * 5 / 60, 1.0, 4 * 10 / 60, 0.0])
    assert [i.consumption_kwh for i in out] == [i.consumption_kwh for i in intervals]


def test_planned_loads_add_to_a_reservation_already_there():
    (interval,) = _request([0.1], {0: 0.3}).intervals
    load = PlannedLoad("Wallbox", STATUS_VALID, pieces=(PlannedPiece(T0, T0 + Q, 2000.0),))
    assert reserve_planned_import([interval], [load])[0].reserved_import_kwh == pytest.approx(0.8)


def test_no_planned_load_returns_the_same_intervals():
    intervals = list(_request([0.1] * 2).intervals)
    assert reserve_planned_import(intervals, []) is intervals


def test_engine_reserves_after_the_drain_cap():
    # cap_battery_drain rebuilds the intervals: a reservation set before it
    # would have to survive that; set after, it cannot be lost.
    from custom_components.omnibattery.pricing import engine

    source = inspect.getsource(engine)
    cap = source.index("intervals = cap_battery_drain(intervals, discharge_limit_w / 1000.0)")
    assert cap < source.index("intervals = ev_mgr.reserve_import(intervals)")
    assert cap < source.index("intervals = reserve_planned_import(intervals, planned)")


def test_the_drain_cap_keeps_the_reservation():
    from custom_components.omnibattery.pricing.chronological import cap_battery_drain

    item = EnergyInterval(T0, T0 + Q, 1.0, 0.0, reserved_import_kwh=0.7)
    (capped,) = cap_battery_drain([item], 0.8)
    assert capped.consumption_kwh == pytest.approx(0.2)
    assert capped.reserved_import_kwh == 0.7
    assert dataclasses.replace(item).with_battery_idle().reserved_import_kwh == 0.7


# ----------------------------------------------------------------------
# Sun and grid (phase 2): a load that follows solar surplus eats it first
# ----------------------------------------------------------------------

def _sunny(solar=1.0, house=0.3):
    return EnergyInterval(T0, T0 + Q, house, solar)


def _car(kw, *, sun):
    return PlannedLoad("Car", STATUS_VALID, pieces=(PlannedPiece(T0, T0 + Q, kw * 1000.0),),
                       solar_surplus=sun)


def test_a_solar_surplus_load_takes_the_quarters_surplus_before_the_grid():
    # 1.0 kWh planned, 0.7 kWh of surplus (1.0 sun - 0.3 house): 0.3 on the grid.
    (out,) = reserve_planned_import([_sunny()], [_car(4.0, sun=True)])
    assert out.solar_kwh == pytest.approx(0.3)
    assert out.reserved_import_kwh == pytest.approx(0.3)
    assert out.consumption_kwh == 0.3


def test_a_solar_surplus_load_takes_no_more_sun_than_it_draws():
    (out,) = reserve_planned_import([_sunny()], [_car(0.8, sun=True)])
    assert out.solar_kwh == pytest.approx(0.8)
    assert out.reserved_import_kwh == 0.0


def test_a_load_without_solar_surplus_leaves_the_sun_to_the_battery():
    (out,) = reserve_planned_import([_sunny()], [_car(4.0, sun=False)])
    assert out.solar_kwh == 1.0
    assert out.reserved_import_kwh == pytest.approx(1.0)


def test_the_surplus_is_measured_against_the_whole_house_load():
    # The battery drains 0.1 kWh of a 0.9 kWh house: 0.1 kWh of surplus, not 0.9.
    capped = EnergyInterval(T0, T0 + Q, 0.1, 1.0, house_load_kwh=0.9)
    (out,) = reserve_planned_import([capped], [_car(4.0, sun=True)])
    assert out.solar_kwh == pytest.approx(0.9)
    assert out.reserved_import_kwh == pytest.approx(0.9)


# ----------------------------------------------------------------------
# Through the engine: one test per planner, asserting which one ran
# ----------------------------------------------------------------------

BANK = h.SCENARIO_DIR


def _engine(scenario, monkeypatch):
    box = {}
    real = h._controller

    def controller(s):
        box["c"] = real(s)
        return box["c"]

    monkeypatch.setattr(h, "_controller", controller)
    return h._run_engine(scenario, monkeypatch), box["c"]


def _with_load(scenario, **load):
    return dataclasses.replace(scenario, planned_loads=({"name": "Car", **load},))


def test_dynamic_pricing_reserves_through_the_optimizer(monkeypatch):
    # The 22:30-24:00 window books the battery's 2.05 kWh of room. A car
    # drawing 4 kW of the 5.75 kW ceiling there leaves 0.55 kW after the
    # 1.2 kW house; at 5.75 kW it leaves nothing.
    scenario = h.load_scenario(BANK / "000-carried-load-room-window.json")
    window = ["2026-11-10T22:30:00", "2026-11-11T00:00:00"]
    free, _ = _engine(scenario, monkeypatch)
    part, _ = _engine(_with_load(scenario, power_w=4000, window=window, energy_kwh=10), monkeypatch)
    full, _ = _engine(_with_load(scenario, power_w=5750, window=window, energy_kwh=10), monkeypatch)
    assert free.planner == part.planner == full.planner == "optimizer"
    assert max(k for _s, k in free.booked) > 0.5
    assert max(k for _s, k in part.booked) <= 0.55 * 0.25 * 0.85 ** 0.5 + 1e-6
    assert full.booked == ()
    assert h.grid_ceiling_violations(part) == []


def _time_slot_manager(planned):
    def forecast(start, end, **_kw):
        hours = (end - start).total_seconds() / 3600.0
        return ConsumptionForecast(0.3 * hours, [0.075] * INTERVAL_COUNT, "profile", True,
                                   intervals_by_date={start.date(): [0.075] * INTERVAL_COUNT})

    calls = []
    controller = SimpleNamespace(
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(), forecast_consumption_between=forecast,
        ),
        coordinators=[SimpleNamespace(data={"battery_soc": 30.0, "battery_total_energy": 10.0},
                                      min_soc=10, max_soc=100)],
        _is_battery_manual_owned=lambda _c: False,
        solar_profile_mode="active",
        _predictive_safety_margin_pct=0.0,
        max_contracted_power=3000,
        max_charge_capacity=3000,
        max_price_threshold=None,
        predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT,
        dp_price_discharge_control=False,
        price_sensor=None,
        charging_time_slots=[{"start_time": "00:00:00", "end_time": "08:00:00",
                              "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]}],
        _weekly_full_charge_pending=lambda: False,
        _external_loads=SimpleNamespace(
            planned_loads=lambda **kw: calls.append(kw) or list(planned)
        ),
    )
    manager = PricingManager(SimpleNamespace(config=SimpleNamespace(time_zone="UTC")), controller)
    manager._read_remaining_solar_input = lambda **_kw: None
    return manager, calls


NOW_TS = datetime(2026, 11, 10, 0, 30)
WHOLE_WINDOW = PlannedPiece(NOW_TS, datetime(2026, 11, 10, 8, 0), 3000.0)


def _time_slot_quota(planned):
    manager, calls = _time_slot_manager(planned)
    decision = manager._apply_time_slot_chronological_plan(
        {"avg_consumption_kwh": 7.05, "planned_grid_charge_kwh": 5.05, "should_charge": True},
        now=NOW_TS,
    )
    return decision, manager, calls


def test_time_slot_reserves_through_the_allocator():
    # Time Slot plans a whole window at once, and inside it the plan leaves the
    # house to the grid: the car takes the whole 3 kW ceiling for the quota to drop.
    free, _, _ = _time_slot_quota([])
    booked, manager, calls = _time_slot_quota(
        [PlannedLoad("Car", STATUS_VALID, pieces=(WHOLE_WINDOW,))]
    )
    assert free["planner"] == booked["planner"] == "allocator"
    assert free["active_slot_energy_target_kwh"] > 2.0
    assert booked["active_slot_energy_target_kwh"] == 0.0
    # Time Slot has no price curve: the estimate gets no prices (evcc's no-tariff block).
    assert calls[0]["price_slots"] == ()


def test_time_slot_estimates_a_window_without_prices():
    # Charging window 02:00-06:00, evcc window 22:00-06:00, 8 kWh at 4 kW. On the
    # windows' synthetic price as a curve the unpriced hours before 02:00 went
    # first and the car "drew" 00:30-02:00, where the battery never charges.
    def run(energy_kwh):
        manager, calls = _time_slot_manager([])
        controller = manager._controller
        controller.max_contracted_power = controller.max_charge_capacity = 2000
        controller.charging_time_slots = [dict(controller.charging_time_slots[0],
                                               start_time="02:00:00", end_time="06:00:00")]

        def planned_loads(*, now, horizon_end, price_slots):
            calls.append(price_slots)
            load = resolve_planned_load(
                "Car", window=(datetime(2026, 11, 9, 22, 0), datetime(2026, 11, 10, 6, 0)),
                energy_kwh=(energy_kwh,), power_w=4000.0, slots=None, present=True,
                solar_surplus=False, now=now.replace(tzinfo=UTC), horizon_end=horizon_end,
                price_slots=price_slots,
            )
            return [dataclasses.replace(load, pieces=tuple(
                dataclasses.replace(p, start=p.start.replace(tzinfo=None), end=p.end.replace(tzinfo=None))
                for p in load.pieces
            ))]

        controller._external_loads = SimpleNamespace(planned_loads=planned_loads)
        manager._apply_time_slot_chronological_plan(
            {"avg_consumption_kwh": 7.05, "planned_grid_charge_kwh": 9.0, "should_charge": True},
            now=NOW_TS,
        )
        plan = controller._time_slot_chronological_plan
        return controller._dp_planned_loads, sum(a.planned_battery_kwh for a in plan.allocations), calls

    loads, booked, calls = run(8.0)
    assert [(p.start, p.end) for p in loads[0].pieces] == [
        (datetime(2026, 11, 10, 4, 0), datetime(2026, 11, 10, 6, 0))
    ]
    assert calls == [()]
    _, free, _ = run(0.0)
    assert booked < free - 1.0


def test_only_a_control_plan_keeps_its_planned_loads_and_views_reuse_them():
    load = PlannedLoad("Car", STATUS_VALID, pieces=(WHOLE_WINDOW,))
    _, manager, calls = _time_slot_quota([load])
    controller = manager._controller
    assert controller._dp_planned_loads == (load,)

    # A view (the panel's, on Home Assistant's aware clock) asks nobody: it
    # reserves the control plan's list in its own frame and keeps no list.
    controller._external_loads = SimpleNamespace(planned_loads=lambda **_kw: pytest.fail("asked"))
    view = manager._build_chronological_plan_for_horizon(
        now=NOW_TS.replace(tzinfo=UTC), slots=[], decision_data={"avg_consumption_kwh": 7.05},
        price_ceiling=None, diagnostic_only=True,
        horizon_end=datetime(2026, 11, 10, 8, 0, tzinfo=UTC), persist_diagnostics=False,
    )
    assert view is not None
    assert sum(i.reserved_import_kwh for i in view.intervals) == pytest.approx(3.0 * 7.5)
    assert controller._dp_planned_loads == (load,)
    assert len(calls) == 1


def test_estimated_and_exact_slots_reserve_the_same_quarters(monkeypatch):
    # #620: start and end span ~20 h; the estimate must leave the middle free.
    def pieces(name):
        outcome, controller = _engine(h.load_scenario(BANK / name), monkeypatch)
        assert outcome.planner == "optimizer"
        return [(p.start, p.end) for load in controller._dp_planned_loads for p in load.pieces], outcome

    estimated, by_window = pieces("620-replica17-split-plan-window-only.json")
    exact, by_slots = pieces("620-replica17-split-plan-slots.json")
    assert estimated == exact == [
        (datetime(2026, 12, 9, 12, 0), datetime(2026, 12, 9, 15, 30)),
        (datetime(2026, 12, 10, 3, 45), datetime(2026, 12, 10, 7, 48)),
    ]
    assert by_window.booked == by_slots.booked
    # Burnd100: 2.5 h somewhere in 02:00-07:00, estimated on the curve's cheapest quarters.
    burnd, _ = pieces("976-burnd100-7dec-11kw-car-estimated.json")
    assert burnd == [(datetime(2026, 12, 7, 3, 0), datetime(2026, 12, 7, 5, 30))]


def test_the_panel_sees_the_sun_a_surplus_load_takes(monkeypatch):
    # With a safety margin the panel's intervals are rebuilt with the whole
    # sun; without the load's take they would hand its sun back to the battery.
    scenario = dataclasses.replace(
        h.load_scenario(BANK / "901-weekly-morning-sun-fills-flat.json"), weekly=None,
    )
    scenario = dataclasses.replace(scenario, settings=dict(scenario.settings, safety_margin_pct=20.0))
    window = ["2026-11-10T11:00:00", "2026-11-10T15:00:00"]
    plain, _ = _engine(scenario, monkeypatch)
    loaded, _ = _engine(
        _with_load(scenario, power_w=2000, window=window, energy_kwh=8.0, solar_surplus=True),
        monkeypatch,
    )
    before = {i.start: i for i in plain.plan.shown_intervals}
    taken = sum(before[i.start].solar_kwh - i.solar_kwh for i in loaded.plan.shown_intervals)
    reserved = sum(i.reserved_import_kwh for i in loaded.plan.shown_intervals)
    assert taken > 1.0
    assert taken + reserved == pytest.approx(8.0)
    assert h.grid_ceiling_violations(loaded) == []
