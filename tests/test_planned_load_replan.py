"""Re-plan when an excluded device's planned load moves (docs/plans/
evcc-carga-planificada, phase 3).

The trigger compares, quarter by quarter from now, the reservation the
readings give against the one the last plan used, estimated on that plan's
price curve and horizon (``_dp_planned_basis``).
"""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.pricing.planned_load import planned_kwh, resolve_planned_load
from tests import test_predictive_scenarios as h
from tests.test_overnight_window_new_day import _time_slot_engine

DAY = datetime(2026, 11, 10)
HORIZON = DAY + timedelta(days=1, hours=8)
# Evening dear, the small hours cheapest at 02:00-04:00.
PRICES = tuple(
    PriceSlot(DAY + timedelta(hours=hr), DAY + timedelta(hours=hr + 1),
              0.30 if hr < 24 else (0.10 if 26 <= hr < 28 else 0.20))
    for hr in range(18, 32)
)


class _Device:
    """An excluded device with a planned end: the real resolver on its
    readings, framed as ``ExternalLoads.planned_loads`` frames them (naive)."""

    def __init__(self, end, energy_kwh, power_w=3600.0, solar_surplus=False):
        self.end, self.energy_kwh, self.power_w = end, energy_kwh, power_w
        self.solar_surplus = solar_surplus
        self.calls = []

    def planned_loads(self, *, now, horizon_end, price_slots, surplus=()):
        self.calls.append(dict(now=now, horizon_end=horizon_end, price_slots=price_slots))
        load = resolve_planned_load(
            "Car", end=self.end, energy_kwh=self.energy_kwh, power_w=self.power_w,
            present=True, solar_surplus=self.solar_surplus, now=now.replace(tzinfo=UTC),
            horizon_end=horizon_end, price_slots=price_slots, surplus=surplus,
        )
        return [dataclasses.replace(load, pieces=tuple(
            dataclasses.replace(p, start=p.start.replace(tzinfo=None), end=p.end.replace(tzinfo=None))
            for p in load.pieces
        ))]


def _planned(device, at, surplus=(), **state):
    """A manager whose last plan, built at ``at``, reserved ``device``'s load."""
    controller = SimpleNamespace(
        _external_loads=device,
        _dp_planned_loads=tuple(
            device.planned_loads(now=at, horizon_end=HORIZON, price_slots=PRICES, surplus=surplus)
        ),
        _dp_planned_basis=(HORIZON, PRICES, surplus),
        _dp_planned_load_reeval_at=None,
        _dp_planned_load_reeval_step=0,
        **state,
    )
    return PricingManager(SimpleNamespace(config=SimpleNamespace(time_zone="UTC")), controller)


def _at(hour, minute=0, second=0):
    return (DAY + timedelta(days=hour // 24)).replace(hour=hour % 24, minute=minute, second=second)


def test_no_plan_yet_never_fires():
    manager = _planned(_Device(_at(28), 10.8), _at(22))
    manager._controller._dp_planned_basis = None
    assert manager._planned_load_move(_at(22, 5)) is None
    assert manager._planned_load_reeval(_at(22, 5)) is None


def test_a_plan_moved_at_the_same_total_fires():
    # Due by 04:00 (01:00-04:00), then by 06:00 (02:00-04:00 and 05:00-06:00):
    # 10.8 kWh either way, a total says nothing.
    device = _Device(_at(28), 10.8)
    manager = _planned(device, _at(22))
    reference = manager._controller._dp_planned_loads
    device.end = _at(30)
    moved, grew, current = manager._planned_load_move(_at(22, 5))
    assert planned_kwh(current, _at(22), HORIZON) == pytest.approx(planned_kwh(reference, _at(22), HORIZON))
    assert moved == pytest.approx(7.2)  # 01-02 left, 05-06 taken
    assert grew is True
    assert manager._planned_load_reeval(_at(22, 5)) == (current, True)


def test_the_charge_s_progress_does_not_fire():
    # 7.2 kWh (2 h) due by 05:00, placed on the cheapest 02:00-04:00; at
    # 02:30 the car has drawn its 1.8 kWh and evcc reports 5.4 left.
    device = _Device(_at(29), 7.2)
    manager = _planned(device, _at(0, 30) + timedelta(days=1))
    device.energy_kwh = 5.4
    moved, _grew, _current = manager._planned_load_move(_at(26, 30))
    assert moved == pytest.approx(0.0, abs=1e-6)
    assert manager._planned_load_reeval(_at(26, 30)) is None


@pytest.mark.parametrize("seconds", [3, -3])
def test_seconds_of_jitter_do_not_fire(seconds):
    # Varashi's night: 28.8 kWh is 8 h at 3.6 kW, 21:00-05:00 on these prices;
    # evcc recalculates its plan every cycle and the end dances a few seconds.
    device = _Device(_at(29), 28.8)
    manager = _planned(device, _at(19, 30))
    device.end = _at(29) + timedelta(seconds=seconds)
    moved, _grew, _current = manager._planned_load_move(_at(19, 30, 10))
    assert moved < 0.02
    assert manager._planned_load_reeval(_at(19, 30, 10)) is None


def test_a_drop_waits_only_the_first_step():
    device = _Device(_at(28), 10.8)
    manager = _planned(device, _at(22))
    controller = manager._controller
    controller._dp_planned_load_reeval_step = 2  # growths wait an hour
    controller._dp_planned_load_reeval_at = _at(21, 45)
    device.end = None  # evcc: no plan any more
    move = manager._planned_load_reeval(_at(22, 5))
    assert move is not None and move[1] is False
    manager._spend_planned_load_reeval(_at(22, 5), move)
    assert controller._dp_planned_load_reeval_step == 2
    assert controller._dp_planned_load_reeval_at == _at(22, 5)
    # The reference moved with it: the same readings do not fire again.
    assert manager._planned_load_reeval(_at(22, 30)) is None


def test_each_growth_in_a_row_waits_longer_and_none_is_refused():
    device = _Device(_at(28), 10.8)
    manager = _planned(device, _at(22))
    controller = manager._controller

    def grow(end, at):
        device.end = end
        move = manager._planned_load_reeval(at)
        if move is not None:
            manager._spend_planned_load_reeval(at, move)
        return move is not None

    assert grow(_at(30), _at(22, 5)) and controller._dp_planned_load_reeval_step == 0
    assert not grow(_at(28), _at(22, 19))  # 15 minutes after the first
    assert grow(_at(28), _at(22, 20)) and controller._dp_planned_load_reeval_step == 1
    assert not grow(_at(30), _at(22, 49))  # 30 after the second
    assert grow(_at(30), _at(22, 50)) and controller._dp_planned_load_reeval_step == 2
    assert not grow(_at(28), _at(23, 49))  # an hour from then on
    assert grow(_at(28), _at(23, 50)) and controller._dp_planned_load_reeval_step == 2
    # A calm hour after that wait ended: the next growth starts the row over.
    assert grow(_at(30), _at(25, 50)) and controller._dp_planned_load_reeval_step == 0


def test_the_15_minute_wait():
    device = _Device(_at(28), 10.8)
    manager = _planned(device, _at(22))
    device.end = _at(30)
    manager._controller._dp_planned_load_reeval_at = _at(22, 0)
    assert manager._planned_load_reeval(_at(22, 5)) is None
    assert manager._planned_load_reeval(_at(22, 15)) is not None


def test_the_trigger_reads_the_loads_twice_a_minute_not_every_cycle():
    device = _Device(_at(28), 10.8)
    manager = _planned(device, _at(22))
    manager._planned_load_reeval(_at(22, 5))
    read = len(device.calls)
    for seconds in range(2, 30, 2):
        manager._planned_load_reeval(_at(22, 5, seconds))
    assert len(device.calls) == read
    manager._planned_load_reeval(_at(22, 5, 30))
    assert len(device.calls) == read + 1


def test_nothing_between_midnight_and_0005():
    device = _Device(_at(28), 10.8)
    manager = _planned(device, _at(22))
    device.end = _at(30)
    assert manager._planned_load_reeval(_at(24, 3)) is None
    assert manager._planned_load_reeval(_at(24, 6)) is not None


@pytest.mark.parametrize("name", [
    "976-varashi-26nov-car-fills-the-night",  # the whole window
    "976-burnd100-7dec-11kw-car-estimated",  # 2.5 h placed by price
])
def test_the_same_readings_on_the_plan_s_curve_move_nothing(monkeypatch, name):
    # The trigger reads the loads again on what the control build estimated
    # them on, not on a curve of its own: a tick later nothing has moved.
    scenario = h.load_scenario(h.SCENARIO_DIR / f"{name}.json")
    box = {}
    real = h._controller

    def controller(s):
        box["c"] = c = real(s)
        seen = box["seen"] = []
        read = c._external_loads.planned_loads
        c._external_loads.planned_loads = lambda **kw: seen.append(kw) or read(**kw)
        return c

    monkeypatch.setattr(h, "_controller", controller)
    h._run_engine(scenario, monkeypatch)
    c, seen = box["c"], box["seen"]
    horizon_end, price_slots, _surplus = c._dp_planned_basis
    assert (seen[-1]["horizon_end"], seen[-1]["price_slots"]) == (horizon_end, price_slots)
    assert any(p for load in c._dp_planned_loads for p in load.pieces)
    moved, grew, _current = c._pricing_mgr._planned_load_move(scenario.now + timedelta(seconds=2.5))
    assert (seen[-1]["horizon_end"], seen[-1]["price_slots"]) == (horizon_end, price_slots)
    assert moved == pytest.approx(0.0, abs=1e-9) and grew is False


def _no_io(*_args, **_kwargs):
    async def _none():
        return None

    return _none()


def test_dynamic_pricing_re_plans_when_the_planned_load_moves():
    device = _Device(_at(28), 10.8)
    manager = _planned(
        device, _at(22),
        _dynamic_pricing_schedule=None, _dynamic_pricing_evaluated_date=DAY.date(),
        _dp_eval_retry_count=0, _dp_config_dirty=False, _current_price_slot_active=False,
    )
    device.end = _at(30)
    manager._now = lambda: _at(22, 5)
    manager._maybe_refresh_service_prices = _no_io
    manager._check_dp_pre_slot_reevaluation = _no_io
    manager._carry_over_held_slots = lambda _now: None
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._is_weekly_overdue = lambda _now: False
    manager._is_excluded_demand_reeval = lambda _now: False
    evaluations = []

    async def evaluate(**kwargs):
        evaluations.append(kwargs)
        raise RuntimeError("stop after the trigger")

    manager._evaluate_dynamic_pricing = evaluate
    with pytest.raises(RuntimeError, match="stop after the trigger"):
        asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert len(evaluations) == 1
    assert manager._controller._dp_planned_load_reeval_step == 0
    assert manager._controller._dp_planned_load_reeval_at == _at(22, 5)


def test_the_day_reset_waits_for_the_day_s_own_evaluation():
    # Like the other triggers' references: from 00:06 until the day's plan is
    # built a moved window must not re-plan (an hour-0 deferral would spend a
    # retry of the ladder).
    device = _Device(_at(28), 10.8)
    manager = _planned(
        device, _at(22),
        _dynamic_pricing_schedule=None, _dynamic_pricing_evaluated_date=DAY.date(),
        _dp_eval_retry_count=0, _dp_config_dirty=False, _current_price_slot_active=False,
        _dp_eval_projection=None,
    )
    device.end = _at(30)
    manager._now = lambda: _at(24, 6)
    for name in ("_maybe_refresh_service_prices", "_check_dp_pre_slot_reevaluation"):
        setattr(manager, name, _no_io)
    manager._carry_over_held_slots = lambda _now: None
    manager._clear_plan_orders = lambda: None
    manager._reset_predictive_demand_runtime = lambda: None
    manager.clear_curtailment_runtime = lambda _reason: None
    manager._clear_surplus_hold = lambda _reason: None
    manager._dp_eval_retry_due = lambda _now: False
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._is_weekly_overdue = lambda _now: False
    manager._is_excluded_demand_reeval = lambda _now: False
    manager._is_solar_forecast_reeval = lambda _now: False
    manager._is_price_publication_reeval = lambda _now: False

    async def evaluate(**_kwargs):
        raise RuntimeError("re-planned")

    async def end_of_triggers(_reason):
        raise RuntimeError("no trigger fired")

    manager._evaluate_dynamic_pricing = evaluate
    manager._refresh_surplus_hold_plan = end_of_triggers
    with pytest.raises(RuntimeError, match="no trigger fired"):
        asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert manager._controller._dp_planned_basis is None
    assert manager._controller._dp_planned_loads  # the plan in force keeps its loads


def test_time_slot_re_evaluates_when_the_planned_load_moves():
    now = datetime(2026, 11, 9, 23, 30)  # inside the window, SOC unchanged
    engine, controller, calls = _time_slot_engine(now)
    device = _Device(now + timedelta(hours=4), 10.8)
    controller._external_loads = device
    controller._dp_planned_loads = tuple(
        device.planned_loads(now=now - timedelta(hours=1), horizon_end=now + timedelta(hours=8), price_slots=())
    )
    controller._dp_planned_basis = (now + timedelta(hours=8), (), ())
    controller._dp_planned_load_reeval_at = None
    controller._dp_planned_load_reeval_step = 0

    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls == []  # nothing moved

    device.end = now + timedelta(hours=6)
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls == [now]
    assert controller._dp_planned_load_reeval_step == 0
    assert controller._dp_planned_load_reeval_at == now


# ----------------------------------------------------------------------
# A whole charge through the real reader: entities -> ExternalLoads -> trigger
# ----------------------------------------------------------------------

def _fires_during_a_charge(wallbox_w, car_start=None, prices=PRICES, surplus=()):
    """Re-plans from the plan (00:30) until a car has drawn its 20 kWh from
    ``car_start`` (default: where the plan estimated it), read through the real
    ``ExternalLoads`` with an energy reading 60 s behind. The wallbox reads
    ``wallbox_w`` once the car draws. Each re-plan stamps what it read, as a
    plan does. With ``surplus`` the device follows solar surplus."""
    from custom_components.omnibattery.infra.external_loads import ExternalLoads

    def st(value, **attributes):
        return SimpleNamespace(state=str(value), attributes=attributes)

    states = {
        "sensor.end": st(_at(29).isoformat()),
        "sensor.energy": st(20.0, unit_of_measurement="kWh"),
        "sensor.wallbox": st(0.0, unit_of_measurement="W"),
    }
    device = {
        "power_sensor": "sensor.wallbox", "planned_end_sensor": "sensor.end",
        "remaining_demand_sensor": "sensor.energy", "planned_power_w": 11000.0,
        "allow_solar_surplus": bool(surplus),
    }
    loads = ExternalLoads(
        SimpleNamespace(states=SimpleNamespace(get=states.get)),
        SimpleNamespace(data={"excluded_devices": [device]}),
        SimpleNamespace(solar_production_sensor=None, home_consumption_sensor=None),
    )
    manager = _planned(loads, _at(24, 30))
    controller = manager._controller
    controller._dp_planned_basis = (HORIZON, prices, surplus)
    controller._dp_planned_loads = tuple(
        loads.planned_loads(now=_at(24, 30), horizon_end=HORIZON, price_slots=prices, surplus=surplus)
    )
    (piece,) = (p for p in controller._dp_planned_loads[0].pieces if not p.sun)
    if car_start is None:
        car_start = piece.start  # 02:10:55, the cheap block's 109 minutes against 04:00
        assert (_at(26, 10), _at(28)) == (car_start.replace(second=0, microsecond=0), piece.end)
    car_end = car_start + timedelta(hours=20.0 / 11.0)

    fires, now = 0, _at(24, 30) + timedelta(seconds=30)
    while now < car_end:
        states["sensor.wallbox"] = st(wallbox_w if now >= car_start else 0.0, unit_of_measurement="W")
        drawn = 11.0 * max(0.0, (now - car_start).total_seconds() - 60.0) / 3600.0
        states["sensor.energy"] = st(max(0.0, 20.0 - drawn), unit_of_measurement="kWh")
        move = manager._planned_load_reeval(now)
        if move is not None:
            manager._spend_planned_load_reeval(now, move)
            controller._dp_planned_loads = tuple(move[0])
            fires += 1
        now += timedelta(seconds=30)
    return fires


def test_a_charging_car_does_not_re_plan_through_its_charge():
    assert _fires_during_a_charge(wallbox_w=11000.0) == 0


def test_it_is_the_power_reading_that_keeps_the_estimate_still():
    # The same charge with the wallbox reading 0 W: every re-read trims the
    # quarter the car is in, and the trigger fires at each cooldown.
    assert _fires_during_a_charge(wallbox_w=0.0) >= 3


def test_a_car_that_starts_before_its_estimate_re_plans_once():
    # evcc priced the night differently and starts at 01:00, not in the cheap
    # block: one re-plan moves the reservation under the car, then it holds.
    assert _fires_during_a_charge(wallbox_w=11000.0, car_start=_at(25)) == 1


def test_a_car_that_starts_after_its_estimate_re_plans_once():
    # 50 minutes late (03:00): the wait re-plans nothing, the start once. Each
    # re-read from a later now slid the unused cheap minutes into a new
    # quarter and re-planned four times within the hour.
    assert _fires_during_a_charge(wallbox_w=11000.0, car_start=_at(27)) == 1


def test_a_car_a_few_minutes_late_does_not_re_plan():
    assert _fires_during_a_charge(wallbox_w=11000.0, car_start=_at(26, 16)) == 0


def test_a_car_charging_early_in_time_slot_mode_re_plans_once():
    # No prices: the estimate is a block against the end (03:10-05:00).
    assert _fires_during_a_charge(wallbox_w=11000.0, car_start=_at(26), prices=()) == 1


# ----------------------------------------------------------------------
# A device on solar surplus: the plan counts on today's sun for it
# ----------------------------------------------------------------------

# 20 kWh by 07:00 at 11 kW; 2 kWh of surplus in each hour from 10:00 to 14:00.
SUN = tuple((DAY + timedelta(hours=hr), DAY + timedelta(hours=hr + 1), 2.0) for hr in range(10, 14))
DAY_PRICES = tuple(
    PriceSlot(DAY + timedelta(hours=hr), DAY + timedelta(hours=hr + 1),
              0.10 if 26 <= hr < 28 else 0.30)
    for hr in range(9, 32)
)


def _sun_day(taken_share):
    """Re-plans from the plan (09:30) to 20:00 for a car that takes
    ``taken_share`` of the surplus the plan counted on, and the grid kWh the
    last reference keeps for the night."""
    device = _Device(_at(31), 20.0, power_w=11000.0, solar_surplus=True)
    controller = SimpleNamespace(
        _external_loads=device,
        _dp_planned_loads=tuple(
            device.planned_loads(now=_at(9, 30), horizon_end=HORIZON, price_slots=DAY_PRICES, surplus=SUN)
        ),
        _dp_planned_basis=(HORIZON, DAY_PRICES, SUN),
        _dp_planned_load_reeval_at=None,
        _dp_planned_load_reeval_step=0,
    )
    manager = PricingManager(SimpleNamespace(config=SimpleNamespace(time_zone="UTC")), controller)
    (load,) = controller._dp_planned_loads
    assert sum(p.power_w for p in load.pieces if p.sun) == pytest.approx(8000.0)  # 4 h at 2 kW
    assert planned_kwh([load], _at(18), HORIZON) == pytest.approx(12.0)

    fires, now = 0, _at(9, 30)
    while now < _at(20):
        now += timedelta(minutes=1)
        sun_so_far = sum(
            kwh * max(0.0, (min(end, now) - start).total_seconds()) / 3600.0 for start, end, kwh in SUN
        )
        device.energy_kwh = 20.0 - taken_share * sun_so_far
        move = manager._planned_load_reeval(now)
        if move is not None:
            manager._spend_planned_load_reeval(now, move)
            fires += 1
    return fires, planned_kwh(controller._dp_planned_loads, _at(18), HORIZON)


def test_a_car_that_takes_the_sun_as_forecast_does_not_re_plan():
    assert _sun_day(1.0) == (0, pytest.approx(12.0))


def test_a_car_that_takes_no_sun_gets_it_back_from_the_grid():
    # The sun gone by untaken is owed by the grid: the night reservation grows
    # back towards the whole 20 kWh, one re-plan for each 2 kWh the wait lets
    # through; less than those 2 kWh may stay owed.
    assert _sun_day(0.0) == (3, pytest.approx(18.0))
    assert _sun_day(0.5) == (2, pytest.approx(16.0))


def test_after_the_sun_the_same_readings_keep_the_plan():
    device = _Device(_at(31), 20.0, power_w=11000.0, solar_surplus=True)
    manager = _planned(device, _at(15), surplus=SUN)  # planned after the sun: all 20 from the grid
    assert manager._planned_load_move(_at(25, 30))[0] == pytest.approx(0.0, abs=1e-6)


def test_a_little_sun_in_its_cheap_block_does_not_bring_the_re_plans_back():
    # Forecast surplus in every quarter of the night's charge (a midday block
    # on a sunny day): at full power it is on its plan, not on the sun.
    sun = tuple((_at(25) + i * timedelta(minutes=15), _at(25) + (i + 1) * timedelta(minutes=15), 0.05)
                for i in range(4, 12))  # 02:00-04:00
    assert _fires_during_a_charge(wallbox_w=11000.0, surplus=sun) == 0
    assert _fires_during_a_charge(wallbox_w=11000.0, car_start=_at(25), surplus=sun) == 1
