"""Import reservation (docs/plans/evcc-carga-planificada, phase 0).

A quarter's ``reserved_import_kwh`` is grid import somebody else booked (a
planned load): it narrows the ceiling left for the battery's grid charge and
is never house load. Each reader is tested directly: the engine falls back to
the allocator when the optimizer raises, so an engine-level test alone could
pass through the wrong one.
"""
from __future__ import annotations

import dataclasses
import inspect
from datetime import datetime, timedelta

import pytest

from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.chronological import (
    ChronologicalEvaluationRequest,
    EnergyInterval,
    allocate_price_slots,
    build_energy_deadlines,
)
from custom_components.omnibattery.pricing.optimizer import _slot_groups, optimize_charge
from custom_components.omnibattery.pricing.planned_load import (
    STATUS_NO_PLAN,
    STATUS_VALID,
    PlannedLoad,
    PlannedPiece,
    reserve_planned_import,
)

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


def test_the_drain_cap_keeps_the_reservation():
    from custom_components.omnibattery.pricing.chronological import cap_battery_drain

    item = EnergyInterval(T0, T0 + Q, 1.0, 0.0, reserved_import_kwh=0.7)
    (capped,) = cap_battery_drain([item], 0.8)
    assert capped.consumption_kwh == pytest.approx(0.2)
    assert capped.reserved_import_kwh == 0.7
    assert dataclasses.replace(item).with_battery_idle().reserved_import_kwh == 0.7
