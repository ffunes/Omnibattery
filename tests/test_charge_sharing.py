"""How a charge is shared: who leads, who joins, and how much each one takes.

The batteries charge inside the powers where they lose least
(tracking/power_profile.py), the emptiest first and in turns, and no surplus is
ever left unused for the sake of efficiency.
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.control import charge_order, power_distribution
from custom_components.omnibattery.control.charge_order import ChargeTurns
from custom_components.omnibattery.control.power_distribution import PowerDistribution
from custom_components.omnibattery.tracking import power_profile
from custom_components.omnibattery.tracking.power_profile import PowerProfile
from tests.conftest import FakeCoordinator
from tests.test_power_profile import DISCHARGE, VENUS, ZENDURE, _Store, _totals


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1_000_000.0)
    monkeypatch.setattr(power_distribution, "time", SimpleNamespace(monotonic=lambda: now.t))
    monkeypatch.setattr(charge_order, "time", SimpleNamespace(time=lambda: now.t))
    return now


class _Measured(FakeCoordinator):
    capabilities = SimpleNamespace(dc_power_measured=True)


def _battery(name, soc, rated=2500, *, live=None, capacity=5.12):
    """``live`` is what it takes now, when temperature or the taper cut it."""
    battery = _Measured(
        name=name, device_key=name, max_charge_power=rated, max_soc=100,
        data={
            "battery_soc": soc, "battery_total_energy": capacity,
            # 86 % lifetime round trip, enough cycles to be trusted
            "total_charging_energy": 200 * capacity, "total_discharging_energy": 172 * capacity,
        },
    )
    battery.live = rated if live is None else live
    return battery


class _Bands:
    """A profile with these band starts and, when given, a flat efficiency."""

    def __init__(self, starts, efficiency=None) -> None:
        self.starts, self.efficiency = starts, efficiency or {}

    def efficient_band(self, battery, is_charging):
        return self.starts[battery.name], battery.max_charge_power

    def efficiency_at(self, battery, is_charging, power_w):
        return self.efficiency.get(battery.name)


class _Fleet:
    def __init__(self, monkeypatch, clock, batteries, *, curves=None, profile=None,
                 priority="", saved=None) -> None:
        self.batteries, self.clock = batteries, clock
        self.store = _Store(saved)
        monkeypatch.setattr(charge_order, "Store", lambda *a, **k: self.store)
        monkeypatch.setattr(power_profile, "Store", lambda *a, **k: _Store())
        if curves is not None:
            profile = PowerProfile(None, "entry")
            for name, curve in curves.items():
                profile._data[name] = {
                    "charge": _totals("charge", curve),
                    "discharge": _totals("discharge", DISCHARGE),
                }
        self.controller = SimpleNamespace(
            coordinators=batteries, charge_priority=priority,
            _active_charge_batteries=[], _active_discharge_batteries=[],
            _battery_power_limit=self._limit,
            _clamp_to_system_capacity=lambda power, group, _way: min(
                power, sum(self._limit(b, True) for b in group)
            ),
            _charge_turns=ChargeTurns(None, "entry"),
        )
        if profile is not None:
            self.controller._power_profile = profile
        self.distribution = PowerDistribution(None, SimpleNamespace(data={}), self.controller)

    @staticmethod
    def _limit(battery, _is_charging):
        return 0 if battery.data["battery_soc"] >= battery.max_soc else battery.live

    def available(self):
        return [b for b in self.batteries if b.is_available and self._limit(b, True) > 0]

    def step(self, watts, seconds=2.0):
        """One control cycle: watts per selected battery, in charge order."""
        self.clock.t += seconds
        selected = self.distribution._select_batteries_for_operation(
            watts, self.available(), is_charging=True
        )
        split = self.distribution._distribute_power_by_limits(
            watts, selected, is_charging=True
        )
        for battery, power in split.items():
            stored = power * seconds / 3_600_000 * 0.93
            battery.data["battery_soc"] = min(
                100, battery.data["battery_soc"]
                + 100 * stored / battery.data["battery_total_energy"],
            )
        return {b.name: power for b, power in split.items()}


# ----------------------------------------------------------------------
# the two cases seen on 2026-12-28
# ----------------------------------------------------------------------
def test_the_named_battery_takes_most_of_the_surplus(monkeypatch, clock):
    """2155 W went 745 to the Venus named to charge first, and 1410 to the other."""
    fleet = _Fleet(
        monkeypatch, clock,
        [_battery("Zendure", 52, 2400), _battery("Venus 2", 74)],
        curves={"Venus 2": VENUS, "Zendure": ZENDURE}, priority="Venus 2",
    )
    split = fleet.step(2155)
    assert list(split) == ["Venus 2", "Zendure"]
    assert split["Venus 2"] == pytest.approx(1135, abs=5)
    assert split["Zendure"] == pytest.approx(1020, abs=5)


def test_a_battery_cut_by_temperature_does_not_pass_an_emptier_one(monkeypatch, clock):
    """At 59 % and cut to 1440 W it needed more hours, so the one at 41 % got 0 W."""
    fleet = _Fleet(
        monkeypatch, clock,
        [_battery("Zendure", 59, 2400, live=1440), _battery("Venus 1", 41)],
        curves={"Venus 1": VENUS, "Zendure": ZENDURE},
    )
    assert fleet.step(900) == {"Venus 1": 900}


# ----------------------------------------------------------------------
# how much each one takes
# ----------------------------------------------------------------------
@pytest.mark.parametrize("buying", [False, True])
@pytest.mark.parametrize("third_start, watts, expected", [
    (1000, 6000, [2500, 2500, 1000]),
    (1200, 6000, [2500, 2300, 1200]),
    (1000, 5500, [2500, 2000, 1000]),  # less room: the second comes down, not the first
    (1000, 7300, [2500, 2500, 2300]),
])
def test_a_purchase_fills_the_first_ones_and_keeps_the_last_in_its_band(
    monkeypatch, clock, third_start, watts, expected, buying
):
    fleet = _Fleet(
        monkeypatch, clock,
        [_battery("A", 20), _battery("B", 30), _battery("C", 40, 2400)],
        profile=_Bands({"A": 850, "B": 850, "C": third_start}),
    )
    fleet.controller.grid_charging_active = buying
    assert fleet.step(watts) == dict(zip("ABC", expected))


@pytest.mark.parametrize("buying, watts, expected", [
    (False, 5000, {"Zendure": 1955, "Venus 1": 2205, "Venus 2": 840}),
    (True, 5000, {"Zendure": 2400, "Venus 1": 1760, "Venus 2": 840}),
    # It fits in the ranges of two: a purchase takes the same two.
    (False, 2400, {"Zendure": 1560, "Venus 1": 840}),
    (True, 2400, {"Zendure": 1560, "Venus 1": 840}),
])
def test_a_purchase_lets_the_emptiest_go_up_to_its_limit(
    monkeypatch, clock, buying, watts, expected
):
    """The plan books the hours with the limits: held at the end of its range,
    ~1950 W, the emptiest one was still filling when they were over."""
    fleet = _Fleet(
        monkeypatch, clock,
        [_battery("Venus 2", 70), _battery("Venus 1", 40), _battery("Zendure", 10, 2400)],
        curves={"Venus 1": VENUS, "Venus 2": VENUS, "Zendure": ZENDURE},
    )
    fleet.controller.grid_charging_active = buying
    assert fleet.step(watts) == expected


def test_a_purchase_never_passes_the_cap_as_the_house_load_rises(monkeypatch, clock):
    fleet = _Fleet(
        monkeypatch, clock,
        [_battery("A", 20), _battery("B", 30), _battery("C", 40, 2400)],
        profile=_Bands({"A": 850, "B": 850, "C": 1000}), priority="A",
    )
    least = {"B": 850, "C": 1000}
    for house in range(0, 5900, 50):
        split = fleet.step(6000 - house)
        # Exact, but for the rounding of each share to 5 W.
        assert sum(split.values()) == pytest.approx(6000 - house, abs=5)
        # The one going first only comes down once the others are at their least.
        assert split["A"] == 2500 or all(
            power <= least[name] for name, power in split.items() if name != "A"
        )


def test_the_first_takes_a_small_surplus_alone(monkeypatch, clock):
    fleet = _Fleet(monkeypatch, clock, [_battery("A", 30), _battery("B", 50)],
                   profile=_Bands({"A": 850, "B": 850}))
    assert fleet.step(300) == {"A": 300}


def test_a_surplus_above_the_limit_of_the_first_is_not_left_unused(monkeypatch, clock):
    """The other one starts at 1800 W, and the two bands do not fit: limits rule."""
    fleet = _Fleet(monkeypatch, clock, [_battery("A", 30), _battery("B", 50)],
                   profile=_Bands({"A": 850, "B": 1800}))
    split = fleet.step(2560)
    assert sum(split.values()) == pytest.approx(2560, abs=5)
    assert split["B"] >= 200


def test_a_first_battery_near_full_takes_its_limit_and_the_rest_goes_on(monkeypatch, clock):
    fleet = _Fleet(
        monkeypatch, clock, [_battery("A", 96, live=300), _battery("B", 50)],
        curves={"A": VENUS, "B": VENUS}, priority="A",
    )
    assert fleet.step(1500) == {"A": 300, "B": 1200}


def test_the_band_ends_give_way_when_the_power_does_not_fit(monkeypatch, clock):
    """The Zendure loses more above ~1950 W, but the sun is not thrown away."""
    fleet = _Fleet(monkeypatch, clock, [_battery("Zendure", 20, 2400)],
                   curves={"Zendure": ZENDURE})
    assert fleet.step(2300) == {"Zendure": 2300}
    pair = _Fleet(
        monkeypatch, clock, [_battery("Venus", 20), _battery("Zendure", 30, 2400)],
        curves={"Venus": VENUS, "Zendure": ZENDURE},
    )
    assert pair.step(4900) == {"Venus": 2500, "Zendure": 2400}


# ----------------------------------------------------------------------
# how many take part
# ----------------------------------------------------------------------
@pytest.mark.parametrize("second, expected", [
    (0.95, {"A": 1000, "B": 1000}),  # the pair loses half a point
    (0.93, {"A": 2000}),             # one and a half
])
def test_another_battery_joins_if_the_fleet_loses_at_most_one_point(
    monkeypatch, clock, second, expected
):
    fleet = _Fleet(
        monkeypatch, clock, [_battery("A", 30), _battery("B", 50)],
        profile=_Bands({"A": 1000, "B": 1000}, {"A": 0.96, "B": second}),
    )
    fleet.controller._active_charge_batteries = list(fleet.batteries)
    assert fleet.step(2000) == expected


def test_one_battery_without_a_curve_leaves_the_efficiency_out(monkeypatch, clock):
    fleet = _Fleet(monkeypatch, clock, [_battery("A", 30), _battery("New", 50)],
                   curves={"A": VENUS})
    # 840 W for the measured one, and the fixed 875 W for the other.
    assert fleet.step(2200) == {"A": 1325, "New": 875}


@pytest.mark.parametrize("with_profile", [True, False])
def test_without_curves_a_second_battery_joins_around_1750_w(
    monkeypatch, clock, with_profile
):
    fleet = _Fleet(monkeypatch, clock, [_battery("A", 30), _battery("B", 50)],
                   curves={} if with_profile else None)
    assert set(fleet.step(1700)) == {"A"}
    assert set(fleet.step(1740)) == {"A"}
    assert set(fleet.step(1760)) == {"A", "B"}
    clock.t += 200  # past the hold
    assert set(fleet.step(1600)) == {"A", "B"}
    clock.t += 200
    assert set(fleet.step(1560)) == {"A"}


@pytest.mark.parametrize("first, second, joins_at", [
    ("Venus", "Zendure", 1880),
    ("Venus", "Venus 2", 1680),  # the efficiency decides, not the bands
    ("Zendure", "Venus", 1950),  # where the Zendure alone leaves its band
])
def test_a_surplus_wandering_around_the_join_point_does_not_flip_it(
    monkeypatch, clock, first, second, joins_at
):
    curves = {"Venus": VENUS, "Venus 2": VENUS, "Zendure": ZENDURE}
    fleet = _Fleet(
        monkeypatch, clock,
        [_battery(name, 30, 2400 if name == "Zendure" else 2500, capacity=1000)
         for name in (first, second)],
        curves=curves, priority=first,
    )
    seen = []
    for step in range(600):
        names = set(fleet.step(joins_at + 100 * math.sin(step / 7), seconds=20))
        if not seen or seen[-1] != names:
            seen.append(names)
    assert seen in ([{first}, {first, second}], [{first, second}])


def test_a_battery_that_joined_stays_two_minutes(monkeypatch, clock):
    fleet = _Fleet(monkeypatch, clock, [_battery("A", 30), _battery("B", 50)],
                   profile=_Bands({"A": 850, "B": 850}))
    assert set(fleet.step(3000)) == {"A", "B"}
    joined = clock.t
    while clock.t < joined + 118:
        assert fleet.step(700) == {"A": 500, "B": 200}
    assert set(fleet.step(700, seconds=4)) == {"A"}


# ----------------------------------------------------------------------
# days
# ----------------------------------------------------------------------
async def test_no_battery_is_always_the_last_on_low_sun_days(monkeypatch, clock):
    """1 kWh of surplus a day and the fleet level again every morning. With a
    restart in the middle: the turn has to come back from what was saved."""
    names = ("Venus 2", "Venus 1", "Zendure")
    saved, leaders, energy = None, [], dict.fromkeys(names, 0.0)
    for day in range(12):
        if day in (0, 6):
            fleet = _Fleet(monkeypatch, clock, [_battery(n, 10) for n in names], saved=saved)
            await fleet.controller._charge_turns.async_load()
        for battery in fleet.batteries:
            battery.data["battery_soc"] = 10
        for step in range(420):  # 7 h of sun, a minute at a time
            watts = 1000 / 7 * math.pi / 2 * math.sin(math.pi * (step + 0.5) / 420)
            split = fleet.step(watts, seconds=60)
            if step == 0:
                leaders.append(next(iter(split)))
            for name, power in split.items():
                energy[name] += power / 60_000
        clock.t += 17 * 3600
        await fleet.controller._charge_turns.async_save()
        saved = fleet.store.saved
    assert set(leaders) == set(names)
    assert min(energy.values()) > 3.0  # of the 12 kWh


@pytest.mark.parametrize("surplus_kwh, spilled_before", [(18, 4.16), (25, 11.15), (35, 21.14)])
def test_a_7_kw_and_a_2500_w_battery_both_fill(monkeypatch, clock, surplus_kwh, spilled_before):
    """#335. ``spilled_before`` is what the split by room left let go (2.1.0)."""
    fleet = _Fleet(monkeypatch, clock, [
        _battery("LUNA", 15, 7000, capacity=10), _battery("Venus", 15, capacity=5.12),
    ])
    steps = 7 * 120
    spilled = 0.0
    for step in range(steps):
        watts = surplus_kwh * 1000 / 7 * math.pi / 2 * math.sin(math.pi * (step + 0.5) / steps)
        split = fleet.step(watts, seconds=30) if fleet.available() else {}
        spilled += max(0, watts - sum(split.values())) * 30 / 3_600_000
    assert [b.data["battery_soc"] for b in fleet.batteries] == [100, 100]
    assert spilled <= spilled_before + 0.1


# ----------------------------------------------------------------------
# surplus beside a grid purchase (#470)
# ----------------------------------------------------------------------
def _surplus(fleet, watts, batteries):
    fleet.clock.t += 2.0
    chosen = fleet.distribution.select_for_surplus(watts, batteries)
    split = fleet.distribution._distribute_power_by_limits(watts, chosen, is_charging=True)
    return {b.name: power for b, power in split.items()}


def test_a_small_surplus_beside_a_purchase_goes_to_one_battery(monkeypatch, clock):
    """100 W used to be 50 + 50 W, and the purchase's turn must not move."""
    batteries = [_battery("buying", 40), _battery("a", 60), _battery("b", 60)]
    fleet = _Fleet(monkeypatch, clock, batteries)
    fleet.distribution._select_batteries_for_operation(2000, batteries[:1], is_charging=True)
    assert fleet.controller._charge_turns.holder == "buying"

    taken = [_surplus(fleet, watts, batteries[1:]) for watts in (100, 600, 100, 600, 100)]

    assert taken == [{"a": 100}, {"a": 600}, {"a": 100}, {"a": 600}, {"a": 100}]
    assert fleet.controller._charge_turns.holder == "buying"
    assert fleet.controller._active_charge_batteries == batteries[:1]


def test_a_large_surplus_beside_a_purchase_is_all_taken(monkeypatch, clock):
    batteries = [_battery("a", 60), _battery("b", 50)]
    fleet = _Fleet(monkeypatch, clock, batteries)
    assert sum(_surplus(fleet, 4000, batteries).values()) == 4000
    assert _surplus(fleet, 0, batteries) == {}
    assert _surplus(fleet, 300, batteries) == {"b": 300}  # the emptiest starts again
