"""No High-Price Sale where a planned load reserved import (docs/plans/
evcc-carga-planificada, phase 3, rule R4): that energy would end in the car.
The sale that counts on buying back later only links a buy-back that fits
under the import ceiling beside the reservation. Smart Pre-Discharge keeps
making room there: without it the sun spilled more (measured in phase 3).
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.omnibattery.pricing.high_price_discharge import (
    HorizonSlot,
    plan_high_price_discharge,
)
from custom_components.omnibattery.pricing.optimizer import optimize_charge
from custom_components.omnibattery.pricing.planned_load import (
    STATUS_VALID,
    PlannedLoad,
    PlannedPiece,
)
from tests import test_high_price_discharge_runtime as runtime
from tests.test_high_price_discharge_trigger1 import _battery, _plan, _slot
from tests.test_optimizer import _request, _with_sale

UTC = ZoneInfo("UTC")
DAY = datetime(2026, 6, 1, tzinfo=UTC)


def _reserve(request, quarters, kwh=0.5):
    return dataclasses.replace(request, intervals=tuple(
        dataclasses.replace(i, reserved_import_kwh=kwh) if k in quarters else i
        for k, i in enumerate(request.intervals)
    ))


def test_the_optimizer_sells_nowhere_a_planned_load_reserved():
    prices = [0.20] * 4 + [0.10] * 4
    request = _with_sale(_request(prices, house=0.05, usable=4.0, threshold=0.0), [0.50] * 4 + [0.0] * 4)
    slots = request.price_slots
    assert {s.start for s, _kw in optimize_charge(request).plan.sales} == {s.start for s in slots[:4]}
    sold = {s.start for s, _kw in optimize_charge(_reserve(request, {1, 2})).plan.sales}
    assert sold and sold.isdisjoint({slots[1].start, slots[2].start})


def _reserved(slot, kwh):
    return dataclasses.replace(slot, reserved_import_kwh=kwh)


def test_the_surplus_sale_sells_nowhere_a_planned_load_reserved():
    # Trigger 1 (and its partial sale, #943): the best slot is reserved.
    slots = [_slot(0, price=0.6), _slot(1, price=0.5)]
    assert slots[0].start in {a.start for a in _plan(slots, trigger_1_enabled=True).allocations}
    plan = _plan([_reserved(slots[0], 0.5), slots[1]], trigger_1_enabled=True)
    assert {a.start for a in plan.allocations} == {slots[1].start}


@pytest.mark.parametrize("chronological", [True, False])
def test_the_arbitrage_sale_sells_nowhere_a_planned_load_reserved(chronological):
    slots = [_slot(0, price=0.6), _slot(1, price=0.5, buy=0.1), _slot(2, buy=0.1, consumption=2.0)]
    kwargs = dict(enabled=True, chronological_coverage=chronological, horizon=3)
    assert {a.start for a in _plan(slots, **kwargs).allocations} == {slots[0].start}
    plan = _plan([_reserved(slots[0], 0.5), *slots[1:]], **kwargs)
    assert {a.start for a in plan.allocations} == {slots[1].start}


@pytest.mark.parametrize(("soc", "free"), [(80.0, 2.0), (35.0, 1.5)])
def test_a_buy_back_fits_under_the_ceiling_less_the_reservation(soc, free):
    # 2 kWh of later demand, bought back where a car took 3 of the 4 kWh the
    # 4 kW ceiling lets in: only 1 kWh of it can be bought back. At 35 % the
    # battery runs out first (1.5 kWh, tail coverage), at 80 % it does not.
    def sold(reserved_kwh):
        demand = _reserved(_slot(1, buy=0.1, consumption=2.0), reserved_kwh)
        plan = _plan([_slot(0, price=0.5), demand], enabled=True, horizon=2,
                     batteries=[_battery(soc=soc)], max_import_power_w=4000.0)
        return plan.total_allocated_kwh

    assert sold(0.0) == pytest.approx(free)
    assert sold(3.0) == pytest.approx(1.0)


def test_without_a_ceiling_the_reservation_does_not_limit_the_buy_back():
    demand = _reserved(_slot(1, buy=0.1, consumption=2.0), 3.0)
    plan = _plan([_slot(0, price=0.5), demand], enabled=True, horizon=2)
    assert plan.total_allocated_kwh == pytest.approx(2.0)


def test_the_runtime_marks_the_plan_s_reservation_and_rebuilds_when_it_moves():
    # The 18:00 peak sells (test_naive_price_slots_still_produce_a_plan); a car
    # the plan reserved there stops it, and the next cycle rebuilds on it.
    manager, controller, setpoints = runtime._manager()
    manager.refresh_override()
    assert manager.plan.allocations and setpoints
    peak = runtime.DAY + timedelta(hours=18)
    controller._dp_planned_loads = (
        PlannedLoad("Car", STATUS_VALID, pieces=(PlannedPiece(peak, peak + timedelta(hours=1), 3000.0),)),
    )
    manager.refresh_override()
    horizon = manager._build_horizon(controller._pricing_mgr, runtime.NOW, runtime.HORIZON_END)
    assert horizon[0].reserved_import_kwh == pytest.approx(3.0)
    assert not [a for a in manager.plan.allocations if a.start.hour == 18]
    assert not setpoints


def test_a_reservation_is_kept_on_the_trimmed_current_slot():
    # The current slot is cut at now: its reservation keeps the remaining share.
    slot = HorizonSlot(DAY, DAY + timedelta(hours=1), 0.5, 0.1, 0.0, 0.0, reserved_import_kwh=1.0)
    plan = plan_high_price_discharge(
        [slot, _slot(1, buy=0.1, consumption=2.0)], [_battery()],
        now=DAY + timedelta(minutes=30), horizon_end=DAY + timedelta(hours=2),
        enabled=True, trigger_1_enabled=True, fill_slots=[_slot(2, price=0.1, solar=10.0)],
    )
    assert plan.allocations == ()
