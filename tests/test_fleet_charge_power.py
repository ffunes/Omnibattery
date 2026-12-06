"""Slots are sized with the power the fleet averages over the charge.

A battery that is full stops charging. Two batteries of 2.4 kW with 4.25 and
7.18 kWh of room (11 Nov 2026: a 5.12 kWh and an 8.16 kWh battery, both to
95 %) charge at 4.8 kW only until the smaller one is full. The planner sized
every slot at 4.8 kW: 12 slots for 11.43 kWh, of which the larger battery,
needing 14, can store all but about 1 kWh.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.const import CHARGE_EFFICIENCY
from custom_components.omnibattery.pricing import PriceSlot, calculations
from custom_components.omnibattery.pricing.chronological import (
    ChronologicalEvaluationRequest,
    EnergyInterval,
    build_energy_deadlines,
    evaluate_chronological_request,
)
from custom_components.omnibattery.pricing.engine import PricingManager

SMALL = (4.25, 2.4)
LARGE = (7.18, 2.4)
BASE = datetime(2026, 11, 11)
QUARTER = timedelta(minutes=15)


def test_filling_unequal_batteries_takes_as_long_as_the_slower_one():
    power = calculations.fleet_charge_power_kw([SMALL, LARGE], 11.43)
    assert power == pytest.approx(11.43 / (7.18 / 2.4))
    assert power == pytest.approx(3.82, abs=0.01)


def test_a_charge_that_ends_before_a_battery_is_full_keeps_the_summed_power():
    # 4.25 kWh of room at 2.4 kW is full after 1.77 h; 4.8 kW x 1.77 h = 8.5 kWh.
    assert calculations.fleet_charge_power_kw([SMALL, LARGE], 5.0) == pytest.approx(4.8)
    assert calculations.fleet_charge_power_kw([SMALL, LARGE], 8.5) == pytest.approx(4.8)


def test_a_charge_past_the_first_full_battery_averages_both_rates():
    # 8.5 kWh at 4.8 kW, then 1.5 kWh at 2.4 kW.
    hours = 8.5 / 4.8 + 1.5 / 2.4
    assert calculations.fleet_charge_power_kw([SMALL, LARGE], 10.0) == pytest.approx(
        10.0 / hours
    )


def test_equal_batteries_keep_the_summed_power():
    assert calculations.fleet_charge_power_kw([(5.0, 2.4), (5.0, 2.4)], 10.0) == pytest.approx(4.8)


def test_a_full_battery_adds_no_power():
    assert calculations.fleet_charge_power_kw([(0.0, 2.4), LARGE], 5.0) == pytest.approx(2.4)


def test_more_than_the_room_is_sized_as_the_room():
    assert calculations.fleet_charge_power_kw([SMALL, LARGE], 50.0) == pytest.approx(
        calculations.fleet_charge_power_kw([SMALL, LARGE], 11.43)
    )


def test_no_energy_or_no_room_has_no_average():
    assert calculations.fleet_charge_power_kw([SMALL, LARGE], 0.0) == pytest.approx(4.8)
    assert calculations.fleet_charge_power_kw([(0.0, 2.4)], 5.0) is None
    assert calculations.fleet_charge_power_kw([(5.0, 0.0)], 5.0) is None
    assert calculations.fleet_charge_power_kw([], 5.0) is None


# ----------------------------------------------------------------------
# The room the slots open with (#984)
# ----------------------------------------------------------------------


def test_energy_that_fits_now_keeps_the_room_of_now():
    rooms = calculations.room_after_drain_kwh([(4.1, 4.5, 5.12), (1.0, 4.5, 5.12)], 5.1)
    assert rooms == pytest.approx([4.1, 1.0])


def test_energy_beyond_the_room_drains_every_battery_the_same_soc_points():
    rooms = calculations.room_after_drain_kwh([(0.1, 4.5, 5.12), (0.0, 4.5, 2.56)], 3.1)
    assert sum(rooms) == pytest.approx(3.1)
    assert (rooms[0] - 0.1) / 5.12 == pytest.approx(rooms[1] / 2.56)


def test_a_battery_drained_to_its_floor_passes_the_rest_on():
    rooms = calculations.room_after_drain_kwh([(4.0, 4.1, 5.12), (1.0, 4.1, 5.12)], 6.0)
    assert rooms == pytest.approx([4.1, 1.9])


def test_no_more_than_floor_to_ceiling_is_ever_room():
    rooms = calculations.room_after_drain_kwh([(0.1, 4.5, 5.12), (0.0, 4.5, 5.12)], 50.0)
    assert rooms == pytest.approx([4.5, 4.5])


# ----------------------------------------------------------------------
# The plan
# ----------------------------------------------------------------------


def _night_plan(power_kw: float):
    """A night of 0.44 slots before a day at 0.68; the day needs the whole room."""
    intervals = [
        EnergyInterval(BASE + i * QUARTER, BASE + (i + 1) * QUARTER, 0.25, 0.0)
        for i in range(96)
    ]
    slots = tuple(
        PriceSlot(BASE + i * QUARTER, BASE + (i + 1) * QUARTER, 0.44 if i < 24 else 0.68)
        for i in range(96)
    )
    room = SMALL[0] + LARGE[0]
    return evaluate_chronological_request(
        ChronologicalEvaluationRequest(
            now=BASE,
            horizon_end=BASE + timedelta(days=1),
            intervals=tuple(intervals),
            price_slots=slots,
            total_required_kwh=room,
            effective_power_kw=power_kw,
            headroom_kwh=room,
            usable_initial_kwh=0.0,
            deadlines=tuple(build_energy_deadlines(intervals, 0.0)),
            import_value_efficiency=0.8146,
            import_value_margin=0.05,
        )
    ).plan


def _stored(plan) -> float:
    """What the two batteries store in the plan's slots, each at its own power.

    As the runtime does: a slot's energy goes to the batteries with room, each
    up to what it charges in the slot, and what neither can take is lost.
    """
    room = [SMALL[0], LARGE[0]]
    per_slot = [power * 0.25 * CHARGE_EFFICIENCY for _room, power in (SMALL, LARGE)]
    stored = 0.0
    for allocation in plan.allocations:
        left = allocation.planned_battery_kwh
        for index in (1, 0):
            take = min(left, room[index], per_slot[index])
            room[index] -= take
            left -= take
            stored += take
    return stored


def test_slots_sized_at_the_summed_power_leave_the_larger_battery_short():
    plan = _night_plan(4.8)
    assert len(plan.allocations) == 12
    assert plan.allocated_kwh == pytest.approx(11.43)
    assert _stored(plan) < 11.43 - 1.0


def test_slots_sized_at_the_fleet_average_fill_both_batteries():
    power = calculations.fleet_charge_power_kw([SMALL, LARGE], 11.43)
    plan = _night_plan(power)
    assert len(plan.allocations) == 15
    assert plan.allocated_kwh == pytest.approx(11.43)
    assert _stored(plan) == pytest.approx(11.43, abs=0.01)


# ----------------------------------------------------------------------
# The engine
# ----------------------------------------------------------------------


def _manager():
    controller = SimpleNamespace(
        # This cycle's limit: the taper of now, which the plan must not read.
        _battery_power_limit=lambda _coordinator, _charging: 200,
    )
    return PricingManager(SimpleNamespace(), controller)


def test_the_engine_reads_each_battery_s_configured_charge_power():
    small = SimpleNamespace(effective_max_charge_power=2400)
    large = SimpleNamespace(effective_max_charge_power=1800)
    power = _manager()._fleet_charge_power_kw([small, large], [4.25, 7.18], 11.43)
    assert power == pytest.approx(11.43 / (7.18 / 1.8))


def test_without_a_per_battery_power_the_summed_power_stays():
    assert _manager()._fleet_charge_power_kw([SimpleNamespace()], [4.25], 4.0) is None




@pytest.mark.parametrize("socs", [(98.0, 100.0), (98.0, 99.0)])
def test_a_fleet_near_full_now_sizes_tonight_s_slots_at_its_full_power(socs):
    """#984: the plan was made with both batteries near the top, one charging
    its last percent at the 200 W taper. The fleet average read that live
    200 W and the room of that moment, so every night slot was sized at
    0.2 kW x 0.875 = 0.175 kWh and the 2.5 kW fleet booked 12 hours for under
    3 kWh. By the night the taper is gone and both batteries have drained."""
    from custom_components.omnibattery.const import PREDICTIVE_MODE_DYNAMIC_PRICING
    from custom_components.omnibattery.tracking.consumption_profile import (
        ConsumptionForecast,
    )
    from tests.test_min_soc_floor import _FLOOR_TZ, _floor_manager

    manager = _floor_manager(*socs)
    controller = manager._controller
    controller._predictive_min_soc_floor_enabled = False
    controller.max_contracted_power = 2500.0
    controller.planning_charge_capacity = 2500.0
    controller.predictive_charging_mode = PREDICTIVE_MODE_DYNAMIC_PRICING
    controller.min_arbitrage_margin = 0.0
    controller.round_trip_efficiency = 0.76
    tapering = controller.coordinators[0]
    for coordinator in controller.coordinators:
        coordinator.effective_max_charge_power = 1250
    # What the controller reports this cycle: the taper on the one charging.
    controller._battery_power_limit = lambda c, _charging: 200 if c is tapering else 1250
    # 1 kW of load and no sun left: the batteries are empty before the night.
    controller._consumption_tracker.forecast_consumption_between = (
        lambda start, end, *, fallback="legacy_daily": ConsumptionForecast(
            (end - start).total_seconds() / 3600.0, [0.25] * 96, "profile", True
        )
    )
    manager._solar_timeline_input = lambda now, data, *, horizon_end: SimpleNamespace(
        remaining_kwh=0.0,
        periods=None,
        temporal_shape=None,
        original_source="remaining_sensor",
        conversion="none",
        source="remaining",
    )

    now = datetime(2026, 12, 2, 13, 0, tzinfo=_FLOOR_TZ)
    slots = [
        PriceSlot(
            now + timedelta(hours=h),
            now + timedelta(hours=h + 1),
            0.079 if 11 <= h < 19 else 0.116,
        )
        for h in range(30)
    ]
    decision = {
        "should_charge": True,
        "avg_consumption_kwh": 20.0,
        "energy_deficit_kwh": 10.0,
        "planned_grid_charge_kwh": 10.0,
        "excluded_demand_claim_kwh": 0.0,
    }
    plan = manager._build_chronological_plan(
        now=now,
        slots=slots,
        decision_data=decision,
        price_ceiling=None,
        planning_end=now + timedelta(hours=30),
    )

    assert decision["battery_charge_power_w"] == 2500
    assert max(a.planned_battery_kwh for a in plan.allocations) > 0.2 * CHARGE_EFFICIENCY
    # All of it in the cheap night, none at 0.116 before or after it.
    assert {a.slot.price for a in plan.allocations} == {0.079}
