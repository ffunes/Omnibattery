"""Tests for which battery is filled first, and the limits its share respects.

Charge power differs by an order of magnitude between an AC battery and a hybrid
inverter, so a surplus shared by power limit leaves the slow one behind. How much
each one takes is in test_charge_sharing.py.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery.control import charge_order as mod
from custom_components.omnibattery.control.charge_order import (
    ChargeTurns,
    charge_ceiling_soc,
    charge_order,
    take_turn,
)
from tests.test_power_profile import _Store


class _Battery:
    """A stand-in coordinator.

    A class rather than a namespace: the distributor keys its allocation
    dictionaries by coordinator.
    """

    def __init__(self, name, *, capacity, soc, limit_w, max_soc=100):
        self.name = self.device_key = name
        self.battery_capacity_kwh = capacity
        self.max_soc = max_soc
        self.data = {"battery_soc": soc}
        self.is_available = True
        self.driver = SimpleNamespace()
        self._limit_w = limit_w


def _battery(name, **kwargs):
    return _Battery(name, **kwargs)


def _controller(batteries, *, priority=""):
    return SimpleNamespace(
        coordinators=batteries,
        charge_priority=priority,
        _active_charge_batteries=[],
        _battery_power_limit=lambda coordinator, is_charging: coordinator._limit_w,
    )


def _reference():
    """The reference installation mid-afternoon: hybrid full, AC battery half."""
    return [
        _battery("Marstek", capacity=15.36, soc=52, limit_w=2500),
        _battery("Huawei", capacity=13.8, soc=100, limit_w=7000),
    ]


# ----------------------------------------------------------------------
# the order
# ----------------------------------------------------------------------
def test_the_emptiest_goes_first():
    batteries = [
        _battery("Huawei", capacity=13.8, soc=40, limit_w=7000),
        _battery("Marstek", capacity=15.36, soc=20, limit_w=2500),
    ]
    controller = _controller(batteries)
    assert [c.name for c in charge_order(controller, batteries)] == ["Marstek", "Huawei"]


def test_a_nominated_battery_goes_first_even_when_fuller():
    batteries = _reference()
    controller = _controller(batteries, priority="Huawei")
    assert charge_order(controller, batteries)[0].name == "Huawei"


# ----------------------------------------------------------------------
# the turns
# ----------------------------------------------------------------------
@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1_700_000_000.0)
    monkeypatch.setattr(mod, "time", SimpleNamespace(time=lambda: now.t))
    monkeypatch.setattr(mod, "Store", lambda *a, **k: _Store())
    return now


def _fleet(*socs, **kwargs):
    """Batteries A, B, C... at these states of charge, taking turns."""
    batteries = [
        _battery(name, capacity=5.12, soc=soc, limit_w=2500)
        for name, soc in zip("ABC", socs)
    ]
    controller = _controller(batteries, **kwargs)
    controller._charge_turns = ChargeTurns(None, "entry")
    return controller, batteries


def _charge(controller, batteries):
    """One cycle with only the leader charging; returns the whole order."""
    take_turn(controller, batteries)
    order = charge_order(controller, batteries)
    controller._charge_turns.charged(order[:1])
    return "".join(c.name for c in order)


def test_the_leader_keeps_its_turn_until_it_is_10_points_ahead(clock):
    controller, batteries = _fleet(20, 27)
    assert _charge(controller, batteries) == "AB"
    batteries[0].data["battery_soc"] = 36
    assert _charge(controller, batteries) == "AB"
    batteries[0].data["battery_soc"] = 37
    assert _charge(controller, batteries) == "BA"
    # And the new one keeps it in its turn.
    batteries[1].data["battery_soc"] = 46
    assert _charge(controller, batteries) == "BA"


def test_a_tie_goes_to_the_one_longest_without_charging(clock):
    controller, batteries = _fleet(20, 24, 25)
    turns = controller._charge_turns
    turns.last_charged = {"A": clock.t - 86400, "B": clock.t - 2 * 86400, "C": 0.0}
    assert _charge(controller, batteries) == "BAC"  # C is 5 points away: no tie


def test_one_that_never_charged_is_the_longest_without_charging(clock):
    controller, batteries = _fleet(20, 24)
    controller._charge_turns.last_charged = {"A": clock.t - 30 * 86400}
    assert _charge(controller, batteries) == "BA"


def test_the_named_battery_never_hands_over(clock):
    controller, batteries = _fleet(95, 10, 30, priority="A")
    assert _charge(controller, batteries) == "ABC"
    # The others take turns behind it.
    batteries[1].data["battery_soc"] = 39
    assert _charge(controller, batteries) == "ABC"
    batteries[1].data["battery_soc"] = 40
    assert _charge(controller, batteries) == "ACB"


def test_the_turn_passes_when_the_leader_cannot_charge(clock):
    controller, batteries = _fleet(20, 30, 25)
    assert _charge(controller, batteries) == "ACB"
    assert _charge(controller, batteries[1:]) == "CB"
    # Back again, it waits: the turn is C's now.
    assert _charge(controller, batteries) == "CAB"


@pytest.mark.parametrize("hours, expected", [(3.9, "AB"), (4, "BA")])
def test_a_charge_after_four_hours_without_one_starts_a_new_turn(clock, hours, expected):
    controller, batteries = _fleet(20, 24)
    controller._charge_turns.last_charged = {"B": clock.t - 86400, "A": clock.t}
    controller._charge_turns.holder = "A"
    clock.t += hours * 3600
    assert _charge(controller, batteries) == expected


def test_a_follower_that_is_charging_keeps_its_place(clock):
    """Followers 1 point apart swapped every 1 %, 29 to 42 starts a day."""
    controller, batteries = _fleet(20, 31, 30)
    assert _charge(controller, batteries) == "ACB"  # nobody charging: plain SOC
    controller._active_charge_batteries = batteries[:2]
    assert _charge(controller, batteries) == "ABC"
    batteries[1].data["battery_soc"] = 34
    assert _charge(controller, batteries) == "ABC"
    batteries[1].data["battery_soc"] = 36
    assert _charge(controller, batteries) == "ACB"


def test_asking_for_the_order_moves_no_turn(clock):
    """The selector entity asks for it at any time, about all the batteries."""
    controller, batteries = _fleet(20, 24)
    assert _charge(controller, batteries) == "AB"
    batteries[0].data["battery_soc"] = 60
    assert [c.name for c in charge_order(controller, batteries)] == ["B", "A"]
    assert controller._charge_turns.holder == "A"


async def test_a_bad_file_does_not_stop_the_setup(monkeypatch):
    monkeypatch.setattr(mod, "Store", lambda *a, **k: _Store({"holder": "A"}))
    turns = ChargeTurns(None, "entry")
    await turns.async_load()
    assert turns.holder is None and turns.last_charged == {}


# ----------------------------------------------------------------------
# what a share respects
# ----------------------------------------------------------------------
def _distributor(batteries):
    from custom_components.omnibattery.control.power_distribution import PowerDistribution

    controller = _controller(batteries)
    controller._clamp_to_system_capacity = lambda power, _b, _c: power
    selector = PowerDistribution.__new__(PowerDistribution)
    selector._controller = controller
    selector._is_battery_manual_owned = lambda _c: False
    return selector


def _split(batteries, watts):
    allocation = _distributor(batteries)._distribute_power_by_limits(
        watts, batteries, is_charging=True
    )
    return {c.name: allocation[c] for c in batteries}


def test_the_split_fills_the_emptiest_first_whatever_its_power_rating():
    """4 kW across a 2.5 kW battery with room and a 7 kW one nearly full.

    By power rating the slow one was offered 1053 W of this while the inverter
    took 2947 W -- and was still at 52 % at sunset with a kilowatt exported.
    """
    batteries = [
        _battery("Marstek", capacity=15.36, soc=20, limit_w=2500),
        _battery("Huawei", capacity=13.8, soc=90, limit_w=7000),
    ]
    split = _split(batteries, 4000)
    assert split["Marstek"] == 2500
    assert split["Huawei"] == 1500


def test_a_full_battery_is_passed_over():
    assert _split(_reference(), 2000) == {"Marstek": 2000, "Huawei": 0}


def test_nothing_is_left_on_the_table():
    """Surplus stops flowing only once every battery is at its limit."""
    batteries = [
        _battery("Marstek", capacity=15.36, soc=0, limit_w=2500),
        _battery("Huawei", capacity=13.8, soc=0, limit_w=7000),
    ]
    assert sum(_split(batteries, 6000).values()) == 6000


def test_a_battery_that_reports_nothing_still_takes_its_share():
    known = _battery("A", capacity=10.0, soc=50, limit_w=1000)
    unknown = _battery("B", capacity=0, soc=50, limit_w=3000)
    unknown.data = {}
    assert _split([known, unknown], 3500) == {"A": 1000, "B": 2500}


def test_discharge_still_shares_by_power():
    """Only charging changed; discharge is a question of who can deliver now."""
    batteries = [
        _battery("Marstek", capacity=15.36, soc=50, limit_w=2500),
        _battery("Huawei", capacity=13.8, soc=50, limit_w=7000),
    ]
    allocation = _distributor(batteries)._distribute_power_by_limits(
        4750, batteries, is_charging=False
    )
    assert {c.name: allocation[c] for c in batteries} == {"Marstek": 1250, "Huawei": 3500}


def test_the_head_battery_reaches_its_own_rating():
    """What the surplus feedforward is for. Mid-morning on the reference
    installation: the hybrid at 97 %, the AC battery at 21 %. A system figure
    capped at 2500 W left the AC battery short of its own rating while 6.8 kW of
    surplus went past."""
    batteries = [
        _battery("Marstek", capacity=15.36, soc=21, limit_w=2500),
        _battery("Huawei", capacity=13.8, soc=97, limit_w=7000),
    ]
    # The old, capped figure: 2500 less the start of the hybrid's range.
    assert _split(batteries, 2500)["Marstek"] == 1625
    assert _split(batteries, 6828)["Marstek"] == 2500    # the whole surplus


# ----------------------------------------------------------------------
# no battery is left charging on a trickle
# ----------------------------------------------------------------------
def test_a_nearly_full_battery_is_not_left_on_a_trickle():
    """Seen live on 2026-12-27: a Venus at 96 %, held to 200 W by its voltage
    taper, got 4 % of the surplus. Of those 55 W about 20 reached the cells."""
    batteries = [
        _battery("Venus", capacity=5.12, soc=96, limit_w=200),
        _battery("Zendure", capacity=5.28, soc=16, limit_w=2400),
    ]
    assert _split(batteries, 1250) == {"Venus": 200, "Zendure": 1050}


def test_a_battery_that_takes_less_than_the_minimum_gets_all_it_takes():
    batteries = [
        _battery("Venus", capacity=5.12, soc=96, limit_w=100),
        _battery("Zendure", capacity=5.28, soc=16, limit_w=2400),
    ]
    assert _split(batteries, 1250) == {"Venus": 100, "Zendure": 1150}


def test_the_minimum_comes_out_of_what_the_others_have_above_theirs():
    batteries = [_battery(n, capacity=10.0, soc=s, limit_w=2500)
                 for n, s in (("A", 98), ("B", 80), ("C", 20))]
    # C and B had 875 and 225 W, and A nothing.
    assert _split(batteries, 1100) == {"A": 200, "B": 220, "C": 680}


@pytest.mark.parametrize("watts", [100, 200, 300, 395, 400, 405, 600, 1250, 2590, 2600])
def test_the_minimum_never_changes_the_total(watts):
    batteries = [
        _battery("Venus", capacity=5.12, soc=96, limit_w=200),
        _battery("Zendure", capacity=5.28, soc=16, limit_w=2400),
    ]
    split = _split(batteries, watts)
    assert sum(split.values()) == pytest.approx(watts, abs=5)
    assert split["Venus"] <= 200 and split["Zendure"] <= 2400


def test_the_shares_do_not_jump_around_the_point_where_everyone_has_the_minimum():
    """A jump there would swap power between two batteries that answer at
    different speeds each time the surplus wobbles across it."""
    batteries = [
        _battery("Venus", capacity=5.12, soc=96, limit_w=200),
        _battery("Zendure", capacity=5.28, soc=16, limit_w=2400),
    ]
    shares = [_split(batteries, watts)["Venus"] for watts in range(200, 700, 10)]
    assert max(abs(b - a) for a, b in zip(shares, shares[1:])) <= 10


def test_a_charge_too_small_for_every_minimum_is_shared_evenly():
    batteries = [_battery(n, capacity=10.0, soc=50, limit_w=2500) for n in "ABC"]
    for watts in range(5, 605, 5):
        assert len(set(_split(batteries, watts).values())) == 1


def test_the_minimum_is_for_charging_only():
    batteries = [
        _battery("Venus", capacity=5.12, soc=50, limit_w=2500),
        _battery("Zendure", capacity=5.28, soc=50, limit_w=100),
    ]
    allocation = _distributor(batteries)._distribute_power_by_limits(
        1300, batteries, is_charging=False
    )
    assert {c.name: allocation[c] for c in batteries} == {"Venus": 1250, "Zendure": 50}


# ----------------------------------------------------------------------
# full means the ceiling the controller charges to
# ----------------------------------------------------------------------
def _weekly_night():
    """A weekly grid charge on the night it was observed: the 2.5 kW battery
    has reached its 95 % max_soc, the other is still filling and derated by its
    temperature limit to 1900 W. The plan had the first one charging alongside."""
    return [
        _battery("Venus", capacity=5.12, soc=95, limit_w=2500, max_soc=95),
        _battery("Zendure", capacity=7.68, soc=60, limit_w=1900, max_soc=95),
    ]


def _split_with_ceiling(batteries, watts, ceiling):
    distributor = _distributor(batteries)
    distributor._controller._charge_ceiling_soc = ceiling
    allocation = distributor._distribute_power_by_limits(watts, batteries, is_charging=True)
    return {c.name: allocation[c] for c in batteries}


def test_a_weekly_charge_fills_to_100_percent():
    """Full at its max_soc the battery at 95 % took 0 W, and the 700 W its
    partner could not take were not drawn at all."""
    split = _split_with_ceiling(_weekly_night(), 2600, lambda _c: 100.0)
    assert split == {"Venus": 875, "Zendure": 1725}


def test_outside_a_weekly_charge_max_soc_still_means_full():
    split = _split_with_ceiling(_weekly_night(), 2600, lambda c: float(c.max_soc))
    assert split == {"Venus": 0, "Zendure": 1900}


@pytest.mark.parametrize(("weekly", "expected"), [
    (True, {"Venus": 875, "Zendure": 1725}),
    (False, {"Venus": 0, "Zendure": 1900}),
])
def test_the_controllers_own_ceiling_drives_the_split(weekly, expected):
    """The controller's real ``_charge_ceiling_soc``, with the weekly run
    pending and without it."""
    from custom_components.omnibattery import ChargeDischargeController

    state = SimpleNamespace(_weekly_charge_mgr=SimpleNamespace(
        is_active=lambda: weekly, skips=lambda _c: False,
    ))
    split = _split_with_ceiling(
        _weekly_night(), 2600,
        lambda c: ChargeDischargeController._charge_ceiling_soc(state, c),
    )
    assert split == expected


def test_a_ceiling_that_is_not_a_number_falls_back_to_max_soc():
    """A stub controller answers anything; only a real figure is taken."""
    battery = _battery("Venus", capacity=5.12, soc=90, limit_w=2500, max_soc=95)
    controller = SimpleNamespace(_charge_ceiling_soc=lambda _c: object())
    assert charge_ceiling_soc(battery, controller) == 95.0
    controller._charge_ceiling_soc = lambda _c: True
    assert charge_ceiling_soc(battery, controller) == 95.0
    assert charge_ceiling_soc(battery) == 95.0


# ----------------------------------------------------------------------
# the discharge ladder is untouched apart from the primary
# ----------------------------------------------------------------------
def _ladder(batteries, primary="", is_charging=False):
    from custom_components.omnibattery.control.power_distribution import PowerDistribution

    controller = _controller(batteries)
    controller.primary_battery = primary
    controller._active_discharge_batteries = []
    selector = PowerDistribution.__new__(PowerDistribution)
    selector._controller = controller
    selector._is_battery_manual_owned = lambda _c: False
    return [
        c.name
        for c in selector._ordered_batteries_for_operation(batteries, is_charging)
    ]


def test_the_selector_brings_batteries_in_by_the_charge_order():
    """The ordering reaches the selector, not just the helper."""
    batteries = [
        _battery("Marstek", capacity=15.36, soc=30, limit_w=2500),
        _battery("Huawei", capacity=13.8, soc=10, limit_w=7000),
    ]
    assert _ladder(batteries, is_charging=True) == [
        "Huawei", "Marstek",
    ]


def test_discharge_normally_starts_with_the_fullest():
    batteries = [
        _battery("Huawei", capacity=13.8, soc=40, limit_w=7000),
        _battery("Marstek", capacity=15.36, soc=55, limit_w=2500),
    ]
    assert _ladder(batteries) == ["Marstek", "Huawei"]


def test_a_nominated_primary_goes_first_even_when_emptier():
    batteries = [
        _battery("Huawei", capacity=13.8, soc=90, limit_w=7000),
        _battery("Marstek", capacity=15.36, soc=20, limit_w=2500),
    ]
    assert _ladder(batteries, primary="Marstek") == ["Marstek", "Huawei"]
