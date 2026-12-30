"""Price functions that assumed the whole import cap, with a planned load
(docs/plans/evcc-carga-planificada, phase 3): each discounts the share the
last plan reserved for the load; the ceiling notice's data; and the hold
case of Varashi's night, measured.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.battery_model import BatteryModel
from custom_components.omnibattery.pricing.chronological import EnergyInterval
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.pricing.optimizer import _run_margin
from custom_components.omnibattery.pricing.planned_load import (
    STATUS_VALID,
    PlannedLoad,
    PlannedPiece,
    ceiling_overruns,
)
from tests import test_held_slot_carry_over as carry
from tests import test_predictive_scenarios as h
from tests.test_import_reservation import _request

DAY = datetime(2026, 11, 10)


def _car(start, end, kw):
    return PlannedLoad("Car", STATUS_VALID, pieces=(PlannedPiece(start, end, kw * 1000.0),))


def _engine(scenario, monkeypatch, **controller_attrs):
    box = {}
    real = h._controller

    def controller(s):
        c = box["c"] = real(s)
        for name, value in controller_attrs.items():
            setattr(c, name, value)
        return c

    monkeypatch.setattr(h, "_controller", controller)
    return h._run_engine(scenario, monkeypatch), box["c"]


def _with_load(scenario, **load):
    return dataclasses.replace(scenario, planned_loads=({"name": "Car", **load},))


# ----------------------------------------------------------------------
# Weekly full charge
# ----------------------------------------------------------------------

def _weekly_manager(ceiling_w, loads=()):
    controller = SimpleNamespace(
        max_contracted_power=ceiling_w, planning_charge_capacity=7500.0, coordinators=[],
        _dp_planned_loads=tuple(loads),
    )
    return PricingManager(SimpleNamespace(), controller)


def test_the_weekly_hours_discount_the_reservation_in_their_window():
    # A 3.6 kW car through the whole 02:00-06:00 window of a 4.6 kW cap
    # books the hours a 1.0 kW cap would.
    window = [PriceSlot(DAY + timedelta(hours=hr), DAY + timedelta(hours=hr + 1), 0.1) for hr in range(2, 6)]
    car = _car(window[0].start, window[-1].end, 3.6)
    free = _weekly_manager(4600.0)._weekly_charge_hours_needed(6.0, window)
    booked = _weekly_manager(4600.0, [car])._weekly_charge_hours_needed(6.0, window)
    assert booked == _weekly_manager(1000.0)._weekly_charge_hours_needed(6.0, window)
    assert booked > free
    # What it takes from the sun there is no import: the whole cap stays.
    sun = dataclasses.replace(car, pieces=(dataclasses.replace(car.pieces[0], sun=True),))
    assert _weekly_manager(4600.0, [sun])._weekly_charge_hours_needed(6.0, window) == free
    # Outside its window the car changes nothing.
    later = [PriceSlot(s.start + timedelta(hours=6), s.end + timedelta(hours=6), s.price) for s in window]
    assert _weekly_manager(4600.0, [car])._weekly_charge_hours_needed(6.0, later) == free


def test_the_weekly_run_margin_discounts_the_reservation_up_to_the_window_s_end():
    # The run's margin is a share of its time to the top: slower beside a car.
    request = dataclasses.replace(_request([0.1] * 16), full_by=_request([0.1] * 16).now + timedelta(hours=4),
                                  full_by_power_kw=2.5)
    model = BatteryModel(capacity_kwh=10.0, round_trip_efficiency=0.85, usable_kwh=9.0)
    free = _run_margin(request, model, 0.5, 9.0)
    booked = dataclasses.replace(request, intervals=tuple(
        dataclasses.replace(i, reserved_import_kwh=0.75) for i in request.intervals  # 3 of the 4 kW
    ))
    assert _run_margin(booked, model, 0.5, 9.0) == _run_margin(
        dataclasses.replace(request, full_by_power_kw=1.0), model, 0.5, 9.0
    )
    assert _run_margin(booked, model, 0.5, 9.0) > free


# ----------------------------------------------------------------------
# Deficit carry-over
# ----------------------------------------------------------------------

def test_the_carry_over_discounts_the_later_slot_s_reservation():
    # 2 kWh held over from 09:00; the 14:00 slot has 0.5 kWh planned. A 3.6 kW
    # car there leaves 1.0 of the 4.6 kW cap: 0.85 kWh, so 0.35 more fits.
    held, later = carry._slot(9), carry._slot(14)
    manager, controller, schedule = carry._setup(held, later, power_w=4600)
    controller._dp_planned_loads = (_car(later.start, later.end, 3.6),)
    manager._carry_over_held_slots(DAY + timedelta(hours=10, minutes=1))
    assert schedule.slot_energy_targets_kwh[later] == pytest.approx(1.0 * carry.CHARGE_EFFICIENCY)
    assert schedule.deadline_shortfall_kwh == pytest.approx(2.0 - (1.0 * carry.CHARGE_EFFICIENCY - 0.5))
    # Without it the whole 2 kWh moves (test_a_slot_held_for_its_whole_length_carries_its_quota).


# ----------------------------------------------------------------------
# Negative-price hours
# ----------------------------------------------------------------------

def test_the_negative_price_hours_discount_the_reservation(monkeypatch):
    # The risk path books the negative quarters by a separate hours count. At
    # 60 % 8 of the 16 negative quarters fill the battery; a 5 kW car there
    # leaves 0.75 of the 5.75 kW cap, so all 16 are booked.
    from tests import test_optimizer_engine as engine_tests
    from tests import test_predictive_sweep as sw
    from custom_components.omnibattery.pricing import SLOT_PURPOSE_COMBINED, SLOT_PURPOSE_NEGATIVE_PRICE

    case = ("1x10k-800", 60, "flat0.4", "neg-noon", False, "sunny", "00:05")
    scenario = sw.scenario

    def negative_quarters(load):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sw, "scenario", lambda c: _with_load(scenario(c), **load) if load else scenario(c))
            _outcome, c = engine_tests._room_engine(mp, negative=True, case=case)
        purposes = c._dynamic_pricing_schedule.slot_purposes
        return sorted(s.start for s, p in purposes.items()
                      if p in (SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED))

    free = negative_quarters(None)
    window = [(sw.DAY + timedelta(hours=11)).isoformat(), (sw.DAY + timedelta(hours=15)).isoformat()]
    booked = negative_quarters(dict(power_w=5000, end=window[1], energy_kwh=20.0))
    assert len(free) == 8
    assert len(booked) == 16


# ----------------------------------------------------------------------
# Guaranteed minimum SOC at sunrise: automatic through the charge formula
# ----------------------------------------------------------------------

def test_the_floor_charge_starts_earlier_when_the_car_takes_the_small_hours(monkeypatch):
    scenario = h.load_scenario(h.SCENARIO_DIR / "000-floor-at-sunrise-evening.json")
    free, _ = _engine(scenario, monkeypatch)
    window = ["2026-11-11T02:00:00", "2026-11-11T07:00:00"]
    booked, _ = _engine(_with_load(scenario, power_w=3500, end=window[1], energy_kwh=17.5), monkeypatch)
    small_hours = datetime(2026, 11, 11, 2, 0)
    assert free.booked and min(s.start for s, _k in free.booked) >= small_hours
    assert booked.booked and min(s.start for s, _k in booked.booked) < small_hours
    assert not [s for s, k in booked.booked if s.start >= small_hours and k > 1e-6]
    assert h.grid_ceiling_violations(booked) == []


# ----------------------------------------------------------------------
# Ceiling notice data
# ----------------------------------------------------------------------

def _quarter(k, house, reserved, solar=0.0):
    start = DAY + timedelta(minutes=15 * k)
    return EnergyInterval(start, start + timedelta(minutes=15), house, solar, reserved_import_kwh=reserved)


def test_the_overruns_are_the_runs_where_house_and_planned_load_pass_the_ceiling():
    # 4.6 kW cap = 1.15 kWh a quarter; the car 0.9 kWh, the house 0.3 then 0.1.
    intervals = [_quarter(0, 0.3, 0.9), _quarter(1, 0.3, 0.9), _quarter(2, 0.1, 0.9),
                 _quarter(3, 0.3, 0.9), _quarter(4, 2.0, 0.0), _quarter(5, 0.3, 0.9, solar=0.2)]
    assert ceiling_overruns(intervals, 4.6) == [
        (DAY, DAY + timedelta(minutes=30)),
        (DAY + timedelta(minutes=45), DAY + timedelta(hours=1)),
    ]
    assert ceiling_overruns(intervals, 0.0) == []


def test_the_plan_keeps_the_overruns_for_the_notification(monkeypatch):
    # Varashi: 21:00-22:00 the house's 1.2 kW and the car's 3.6 kW pass 4.6 kW.
    scenario = h.load_scenario(h.SCENARIO_DIR / "976-varashi-26nov-car-fills-the-night.json")
    _outcome, c = _engine(scenario, monkeypatch)
    assert c._dp_planned_overruns == ((datetime(2026, 11, 26, 21, 0), datetime(2026, 11, 26, 22, 0)),)
    # In a no-discharge window the plan's intervals keep only the load over
    # the cap (none): the notice reads the whole house load instead.
    window = {"start_time": "22:00:00", "end_time": "21:00:00", "battery_scope": "all",
              "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "allow_discharge": True}
    outcome, c = _engine(scenario, monkeypatch, config_entry=SimpleNamespace(
        data={"no_discharge_time_slots": [window]}, options={},
    ))
    assert ceiling_overruns(outcome.request.intervals, 4.6) == []
    assert c._dp_planned_overruns == ((datetime(2026, 11, 26, 21, 0), datetime(2026, 11, 26, 22, 0)),)


# ----------------------------------------------------------------------
# The hold case, measured (Varashi 26-Nov)
# ----------------------------------------------------------------------

def test_varashi_s_held_quarters_need_little_more_than_one_soc_point(monkeypatch):
    # Real time cuts house + car above the cap from the battery even while the
    # plan holds it. Over the held quarters that is 0.2 kWh (21:00-22:00, 0.2 kW
    # over), 1.3 points of the 15.36 kWh fleet: under the plan's 3 points, so
    # the hold model is left as it is.
    scenario = h.load_scenario(h.SCENARIO_DIR / "976-varashi-26nov-car-fills-the-night.json")
    outcome, _c = _engine(scenario, monkeypatch)
    request, plan = outcome.request, outcome.plan
    held = [i for i in request.intervals
            if any(s.start <= i.start < s.end for s in plan.holds)]
    over = sum(
        max(0.0, i.grid_load_kwh - i.solar_kwh + i.reserved_import_kwh
            - request.grid_ceiling_kw * (i.end - i.start).total_seconds() / 3600.0)
        for i in held
    )
    points = over / request.fleet_capacity_kwh * 100.0
    assert held
    assert points == pytest.approx(0.2 / 15.36 * 100.0, abs=0.01)
    assert points < 3.0
