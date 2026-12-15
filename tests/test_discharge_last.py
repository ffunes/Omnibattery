"""Tests for «Discharge last»: one named battery goes behind the others.

The case it exists for: a backup battery that should reach an outage as full as
it can. Charge priority already fills it first and the primary battery already
picks who serves first; this puts it at the end of the discharge ladder. It is
an order, not a reserve: once the demand calls for it, it joins and takes its
proportional share like any other battery.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from custom_components.omnibattery.const import MULTI_BATTERY_LAST_JOIN_SECONDS
from custom_components.omnibattery.control import power_distribution
from custom_components.omnibattery.control.residual_load import primary_coordinator
from tests.test_power_distribution import _build, _coord


def _fleet(*, last="", primary=""):
    """Backup «a» the fullest, as it is after charging first."""
    a = _coord("a", 2500, soc=90)
    b = _coord("b", 2500, soc=50)
    c = _coord("c", 2500, soc=70)
    pd = _build([a, b, c])
    pd._controller.discharge_last_battery = last
    pd._controller.primary_battery = primary
    return pd, a, b, c


def _order(pd, batteries):
    return [x.name for x in pd._ordered_batteries_for_operation(batteries, False)]


def _clock(monkeypatch):
    """The selector's clock, as a one-item list the test moves forward."""
    now = [1000.0]
    monkeypatch.setattr(
        power_distribution, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    return now


def _sustained(pd, now, demand, batteries):
    """The selection once ``demand`` has been asked for long enough to count."""
    pd._select_batteries_for_operation(demand, batteries, False)
    now[0] += MULTI_BATTERY_LAST_JOIN_SECONDS
    return pd._select_batteries_for_operation(demand, batteries, False)


def test_the_named_battery_discharges_after_the_others():
    pd, a, b, c = _fleet(last="a")
    assert _order(pd, [a, b, c]) == ["c", "b", "a"]
    assert pd._select_batteries_for_operation(1000, [a, b, c], False) == [c]


def test_left_on_automatic_nothing_changes():
    for last in ("", "Gone"):  # a name no battery carries reads as automatic
        pd, a, b, c = _fleet(last=last)
        assert _order(pd, [a, b, c]) == ["a", "c", "b"]
        assert primary_coordinator(pd._controller) is a


def test_the_automatic_primary_is_the_head_of_the_ladder_not_the_last():
    """The feedforward is capped at the primary's rating, so the battery it
    addresses has to be the one that actually serves first."""
    pd, a, b, c = _fleet(last="a")
    head = pd._ordered_batteries_for_operation([a, b, c], False)[0]
    assert primary_coordinator(pd._controller) is head is c


def test_a_battery_named_both_primary_and_last_goes_first():
    """The primary wins: it is the explicit «first», and the feedforward
    addresses it. The last setting is then simply not applied."""
    pd, a, b, c = _fleet(last="a", primary="a")
    assert _order(pd, [a, b, c]) == ["a", "c", "b"]
    assert primary_coordinator(pd._controller) is a


def test_a_nominated_primary_is_untouched_by_the_last():
    pd, a, b, c = _fleet(last="a", primary="b")
    assert _order(pd, [a, b, c]) == ["b", "c", "a"]
    assert primary_coordinator(pd._controller) is b


def test_the_last_still_discharges_when_the_others_are_at_their_floor():
    """The others at minimum SOC drop out of the available list."""
    pd, a, b, c = _fleet(last="a")
    assert pd._select_batteries_for_operation(1000, [a], False) == [a]


def test_the_last_is_the_primary_when_no_other_can_discharge():
    pd, a, b, c = _fleet(last="a")
    b.max_discharge_power = c.max_discharge_power = 0
    assert primary_coordinator(pd._controller) is a
    assert pd._select_batteries_for_operation(1000, [a, b, c], False) == [a]


def test_it_is_an_order_not_a_reserve(monkeypatch):
    """Three 2500 W batteries: the last waits for the other two to reach 95 % of
    their power, past the 1500 W efficiency crossover the others follow, then
    takes its proportional share."""
    now = _clock(monkeypatch)
    for active in ([], ["c", "b"]):
        for demand, expected in ((4750, {"b", "c"}), (4755, {"a", "b", "c"})):
            pd, a, b, c = _fleet(last="a")
            pd._controller._active_discharge_batteries = [
                {"b": b, "c": c}[name] for name in active
            ]
            selected = _sustained(pd, now, demand, [a, b, c])
            assert {x.name for x in selected} == expected, (active, demand)
    assert pd._distribute_power_by_limits(4800, [a, b, c], False) == {a: 1600, b: 1600, c: 1600}


def test_the_others_still_share_at_the_efficiency_crossover():
    pd, a, b, c = _fleet(last="a")
    selected = pd._select_batteries_for_operation(3005, [a, b, c], False)
    assert {x.name for x in selected} == {"b", "c"}


def test_with_two_batteries_the_last_joins_above_2375_w_and_leaves_at_2125_w(monkeypatch):
    now = _clock(monkeypatch)
    a, b = _coord("a", 2500, soc=90), _coord("b", 2500, soc=50)
    for active, demand, expected in (
        ([b], 2375, {b}), ([b], 2380, {a, b}),
        ([b, a], 2130, {a, b}), ([b, a], 2125, {b}),
    ):
        pd = _build([a, b], active_discharge=active)
        pd._controller.discharge_last_battery = "a"
        assert set(_sustained(pd, now, demand, [a, b])) == expected, demand


def _live_fleet(monkeypatch):
    """The installation it failed on: 2400 W ahead of the 2500 W backup."""
    now = _clock(monkeypatch)
    z, v = _coord("z", 2400, soc=50), _coord("v", 2500, soc=90)
    pd = _build([z, v])
    pd._controller.discharge_last_battery = "v"
    return now, z, v, lambda w: pd._select_batteries_for_operation(w, [z, v], False)


def test_one_overshoot_of_the_request_does_not_bring_the_last_in(monkeypatch):
    """Live, 2026-12-15: a 1900 W house, 380 W under the join line. A load step,
    and then every hand-over when the split hold ran out, put a single request
    at 2350 W: the backup joined, the hold started again, and it never left."""
    now, z, v, select = _live_fleet(monkeypatch)
    assert select(1900) == [z]
    now[0] += 1
    assert select(2350) == [z]
    now[0] += 1
    assert select(1725) == [z]
    # A later overshoot starts counting afresh, however long ago the first was.
    now[0] += 60
    assert select(2350) == [z]


def test_the_last_joins_once_the_request_stays_above_the_line(monkeypatch):
    now, z, v, select = _live_fleet(monkeypatch)
    assert select(2350) == [z]
    now[0] += MULTI_BATTERY_LAST_JOIN_SECONDS - 1
    assert select(2400) == [z]
    now[0] += 1
    assert set(select(2400)) == {z, v}


def test_the_soc_edge_of_the_active_battery_does_not_bring_the_last_back_to_front():
    """«a» discharged alone while the others were empty. Its 5 % edge must not
    keep it at the head once another battery can serve again."""
    pd, a, b, c = _fleet(last="a")
    pd._controller._active_discharge_batteries = [a]
    assert _order(pd, [a, b, c]) == ["c", "b", "a"]
    assert pd._select_batteries_for_operation(1000, [a, b, c], False) == [c]


def test_the_last_does_not_stay_on_through_the_hysteresis_of_the_active_set():
    """«a» served alone while the others were out. Once they are back, the
    deactivation hysteresis must not keep it sharing the load while another
    battery sits idle, nor make the selection jump around with the demand."""
    for demand, expected in ((1300, ["c"]), (1505, ["c"]), (1755, ["c", "b"])):
        pd, a, b, c = _fleet(last="a")
        pd._controller._active_discharge_batteries = [a]
        selected = pd._select_batteries_for_operation(demand, [a, b, c], False)
        assert [x.name for x in selected] == expected, demand

    x, y = _coord("a", 2500, soc=90), _coord("b", 2500, soc=50)
    pd = _build([x, y], active_discharge=[x])
    pd._controller.discharge_last_battery = "a"
    assert pd._select_batteries_for_operation(1300, [x, y], False) == [y]


def test_after_a_real_split_the_last_keeps_its_deactivation_hysteresis():
    """Every battery was already running, so none sits idle: the usual band
    applies and the last does not switch on and off at the join line."""
    x, y = _coord("a", 2500, soc=90), _coord("b", 2500, soc=50)
    pd = _build([x, y], active_discharge=[y, x])
    pd._controller.discharge_last_battery = "a"
    assert set(pd._select_batteries_for_operation(2200, [x, y], False)) == {x, y}

    small = _coord("b", 800, soc=50)
    pd = _build([x, small], active_discharge=[small, x])
    pd._controller.discharge_last_battery = "a"
    assert set(pd._select_batteries_for_operation(700, [x, small], False)) == {x, small}


def test_a_battery_that_cannot_discharge_is_not_an_idle_one():
    """A battery whose limit reads 0 is never active. Counted as idle, it would
    take the band away from the last for good."""
    x, y = _coord("a", 2500, soc=90), _coord("b", 2500, soc=50)
    z = _coord("z", 0, soc=70)
    pd = _build([x, y, z], active_discharge=[y, x])
    pd._controller.discharge_last_battery = "a"
    assert set(pd._select_batteries_for_operation(2200, [x, y, z], False)) == {x, y}


def test_behind_a_small_battery_the_last_does_not_stay_on_while_another_is_idle():
    """800 W at the head: the last's band starts at 680 W, under what the head
    alone covers, so without the idle check it would keep sharing at 700 W."""
    pd, a, b, c = _fleet(last="a")
    c.max_discharge_power = 800
    pd._controller._active_discharge_batteries = [a]
    assert pd._select_batteries_for_operation(700, [a, b, c], False) == [c]


def test_any_other_battery_keeps_its_deactivation_hysteresis():
    pd, a, b, c = _fleet(last="b")
    pd._controller._active_discharge_batteries = [a, c]
    assert set(pd._select_batteries_for_operation(1300, [a, b, c], False)) == {a, c}


def test_once_its_hold_expires_the_last_leaves_the_split():
    pd, a, b, c = _fleet(last="a")
    pd._controller._active_discharge_batteries = [a, b, c]
    pd._discharge_selection_hold_until = {a: time.monotonic() - 1}
    assert pd._select_batteries_for_operation(1000, [a, b, c], False) == [c]


def test_a_battery_outside_the_distribution_changes_nothing():
    """Manual mode, an observed battery, or the grid former in off-grid mode are
    all removed before the sort: naming one of them last leaves the others'
    order as it was, and one of the others being out leaves the last alone."""
    pd, a, b, c = _fleet(last="a")
    pd._controller._is_battery_manual_owned = lambda x: x is a
    assert _order(pd, [a, b, c]) == ["c", "b"]
    # the former is never in the available list it is handed
    assert _order(pd, [b, c]) == ["c", "b"]

    pd, a, b, c = _fleet(last="a")
    pd._controller._is_battery_manual_owned = lambda x: x is not a
    assert _order(pd, [a, b, c]) == ["a"]


def test_the_priority_card_counts_the_new_setting():
    from custom_components.omnibattery.select import battery_priority_applies as applies

    battery = {"brand": "marstek", "battery_version": "v2",
               "max_charge_power": 2500, "max_discharge_power": 2500}
    data = {"batteries": [{**battery, "name": "A"}, {**battery, "name": "B"}]}
    assert not applies(data)
    assert applies({**data, "discharge_last_battery": "A"})
    assert not applies({**data, "discharge_last_battery": "Gone"})

