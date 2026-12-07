"""Guaranteed Minimum SOC without a charge ceiling: a level to have at the sun.

The floor is due once, at the last quarter ending by the sun (or the last
published price): the gap is bought in the cheapest hours before it, and a
dear hour may go under it when the night buys it back.
"""
import pytest

from custom_components.omnibattery.pricing.optimizer import optimize_charge
from tests.test_optimizer import Q, T0, _replay_hold, _request, _with_floor, _with_hold, _with_sale


def _night(prices, *, usable, floor=5.0, until_h=None, power=2.5, house=0.075, slot_quarters=4, **kw):
    until = (len(prices) if until_h is None else until_h) * slot_quarters
    return _with_hold(_with_floor(_request(
        prices, slot_quarters=slot_quarters, house=house, cap=10.0, soc=10.0 + usable * 10.0,
        usable=usable, room=9.0, power=power, discharge=2.5, **kw), floor, until))


def _at(plan, quarter):
    return dict(plan.trajectory)[T0 + quarter * Q]


def test_under_the_floor_in_a_dear_hour_the_gap_is_bought_in_the_cheapest_hour_before_the_sun():
    # 20:00, emptied by a party (20 %, floor 60 %): 0.35 now, 0.08 at 02:00, the sun at 08:00.
    prices = [0.35, 0.30, 0.25, 0.20, 0.15, 0.12, 0.08, 0.10, 0.12, 0.14, 0.16, 0.18]
    request = _night(prices, usable=1.0)
    plan = optimize_charge(request).plan
    bought = sorted(a.slot.price for a in plan.allocations)
    assert bought and bought[0] == 0.08 and max(bought) <= 0.12, bought
    assert _at(plan, 48) >= 5.0 - 0.11
    assert _replay_hold(request, plan) == pytest.approx(plan.optimizer_cost, abs=1e-4)


def test_above_the_floor_a_dear_hour_discharges_under_it_when_the_rebuy_is_cheaper():
    prices = [0.40] * 4 + [0.08] * 2 + [0.15] * 4
    request = _night(prices, usable=5.5, house=0.25)
    plan = optimize_charge(request).plan
    assert min(e for t, e in plan.trajectory if t <= T0 + 16 * Q) < 5.0 - 0.5
    assert not {s.price for s in plan.holds} & {0.40}
    assert _at(plan, 40) >= 5.0 - 0.11
    assert _replay_hold(request, plan) == pytest.approx(plan.optimizer_cost, abs=1e-4)


def test_a_gap_that_does_not_fit_the_cheap_hours_starts_earlier_not_now():
    # 3.5 kWh short at 1 kW (0.92 kWh stored an hour): the 0.08 hour and the next cheapest.
    prices = [0.40, 0.35, 0.30, 0.22, 0.20, 0.08, 0.21, 0.23]
    request = _night(prices, usable=1.5, power=1.0, house=0.0)
    plan = optimize_charge(request).plan
    bought = {a.slot.price for a in plan.allocations}
    assert bought == {0.08, 0.20, 0.21, 0.22}, bought
    assert _at(plan, 32) >= 5.0 - 0.11
    assert _replay_hold(request, plan) == pytest.approx(plan.optimizer_cost, abs=1e-4)


def test_an_unreachable_floor_still_gets_as_close_as_it_can():
    request = _night([0.40, 0.30, 0.20], usable=0.5, power=1.0, house=0.0)
    plan = optimize_charge(request).plan
    assert len(plan.allocations) == 3 and all(a.to_slot_end for a in plan.allocations)


def test_prices_that_end_before_the_sun_keep_the_floor_at_their_end():
    # The night after the last published price is unknown: the floor is due there.
    prices = [0.35, 0.30, 0.12, 0.25]
    request = _night(prices, usable=1.0, until_h=12)
    plan = optimize_charge(request).plan
    assert {a.slot.price for a in plan.allocations} <= {0.12, 0.25}
    assert _at(plan, 16) >= 5.0 - 0.11


def test_the_floor_is_not_kept_after_the_sun():
    prices = [0.10] * 2 + [0.40] * 4
    request = _night(prices, usable=5.0, house=0.25, until_h=2)
    plan = optimize_charge(request).plan
    assert _at(plan, 8) >= 5.0 - 0.11 and _at(plan, 24) < 4.0


def test_a_sale_may_go_under_the_floor_when_the_night_buys_it_back():
    prices = [0.30] * 2 + [0.08] * 3 + [0.15] * 2
    request = _with_sale(_night(prices, usable=5.0, house=0.05), [0.45, 0.45, 0.0, 0.0, 0.0, 0.0, 0.0])
    plan = optimize_charge(request).plan
    assert plan.sales
    assert min(e for _t, e in plan.trajectory) < 5.0 - 1.0
    assert _at(plan, 28) >= 5.0 - 0.11


def test_a_sale_does_not_go_under_a_floor_the_night_cannot_buy_back():
    prices = [0.30] * 2 + [0.50] * 2
    request = _with_sale(_night(prices, usable=5.0, house=0.05, power=0.0), [0.45, 0.45, 0.0, 0.0])
    plan = optimize_charge(request).plan
    assert _at(plan, 16) >= 5.0 - 0.3  # ponytail: the house's own drain is held or bought
