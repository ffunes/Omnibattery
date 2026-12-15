"""Who charges first, an observed battery or the fleet (control/observed_priority.py).

The rule on its own first, then closed loop around the real control cycle.
"""
from __future__ import annotations

import pytest

from custom_components.omnibattery import ChargeDischargeController as Controller
from custom_components.omnibattery.control import observed_priority as rule
from custom_components.omnibattery.control.observed_priority import (
    BY_SOC, FLEET_FIRST, NONE, OBSERVED_FIRST, PriorityState,
)
from tests.nom_house import MANUAL, House, regulate


def _shift(state, now, lead, error, fleet, observed, min_charge=0.0):
    return rule.shift(
        state, now, lead, error, fleet, observed, deadband_w=40.0, min_charge_w=min_charge
    )


# ------------------------------------------------------------------ the rule

def test_nobody_leading_changes_nothing():
    assert _shift(PriorityState(), 0, None, -500.0, 800.0, 600.0) == 0.0


def test_observed_first_the_fleet_hands_over_a_step_and_never_more_than_it_charges():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, 800.0, 600.0) == 100.0
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, 30.0, 600.0) == 30.0


def test_observed_first_an_idle_fleet_does_not_start_on_a_new_surplus():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, -700.0, 0.0, 0.0) == 700.0


def test_observed_first_never_asks_a_discharge_of_an_idle_or_discharging_fleet():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 300.0, 0.0, 0.0) == 0.0
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, -500.0, 0.0) == 0.0


def test_fleet_first_takes_a_step_of_the_observed_charge():
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 600.0) == -100.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 60.0) == -60.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 0.0) == 0.0


def test_fleet_first_the_step_reaches_the_minimum_charge():
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 0.0, 900.0, min_charge=400.0) == -400.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 400.0, 900.0, min_charge=400.0) == -400.0


def test_fleet_first_leaves_a_discharging_fleet_alone():
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, -500.0, 600.0) == 0.0


def test_an_offer_nobody_takes_is_withdrawn_and_retried_later_each_time_later():
    state = PriorityState()
    assert _shift(state, 0, OBSERVED_FIRST, -100.0, 800.0, 600.0) == 100.0
    assert _shift(state, 28, OBSERVED_FIRST, -100.0, 800.0, 600.0) == 100.0
    assert _shift(state, 30, OBSERVED_FIRST, -100.0, 800.0, 600.0) == 0.0
    assert _shift(state, 329, OBSERVED_FIRST, 0.0, 900.0, 600.0) == 0.0
    assert _shift(state, 330, OBSERVED_FIRST, -100.0, 900.0, 600.0) == 100.0
    assert _shift(state, 360, OBSERVED_FIRST, -100.0, 900.0, 600.0) == 0.0
    assert state.retry_at == 360 + 600


def test_an_offer_being_taken_is_never_withdrawn():
    state = PriorityState()
    for step in range(150):
        # The other one takes 20 W more every 2 s.
        assert _shift(state, 2 * step, OBSERVED_FIRST, 0.0, 800.0, 20.0 * step) == 100.0
    state = PriorityState()
    for step in range(150):
        assert _shift(state, 2 * step, FLEET_FIRST, 0.0, 800.0, 3100.0 - 20.0 * step) == -100.0


def test_a_withdrawn_offer_comes_back_when_the_observed_charge_moves():
    state = PriorityState()
    _shift(state, 0, OBSERVED_FIRST, -100.0, 800.0, 600.0)
    assert _shift(state, 30, OBSERVED_FIRST, -100.0, 800.0, 600.0) == 0.0
    assert _shift(state, 40, OBSERVED_FIRST, 0.0, 900.0, 450.0) == 100.0
    assert state.failures == 0


def test_by_soc_the_emptier_one_leads_and_keeps_the_lead_for_five_points():
    state = PriorityState()
    assert rule.leader(state, BY_SOC, 40, 60) == OBSERVED_FIRST
    assert rule.leader(state, BY_SOC, 64, 60) == OBSERVED_FIRST
    assert rule.leader(state, BY_SOC, 66, 60) == FLEET_FIRST
    assert rule.leader(state, BY_SOC, 62, 66) == FLEET_FIRST
    assert rule.leader(state, BY_SOC, 60, 66) == OBSERVED_FIRST
    assert rule.leader(state, BY_SOC, None, 66) is None
    assert rule.leader(state, NONE, 10, 90) is None


# ------------------------------------------------- the real control cycle

def _house(priority, **kwargs):
    house = House(**kwargs)
    house.controller.observed_charge_priority = priority
    return house


def lagged(limit, gain=0.15):
    """A NOM battery that closes only part of the gap in each 2 s step."""
    power = [0.0]

    def nom(residual):
        power[0] += gain * (max(-limit, min(limit, -residual)) - power[0])
        return power[0]

    return nom


NOMS = {"fast": lambda: regulate(1500), "slow": lambda: lagged(1500)}


def _last(house):
    grid, fleet, nom = house.history[-1]
    return round(grid), round(fleet), round(nom)


@pytest.mark.parametrize("nom", NOMS)
def test_observed_first_gets_the_surplus_and_the_fleet_the_rest(nom):
    house = _house(OBSERVED_FIRST, solar=1000, nom=NOMS[nom]()).run(240)
    grid, fleet, observed = _last(house)
    assert observed == pytest.approx(1000, abs=60) and fleet == pytest.approx(0, abs=60)

    house.solar = 3000
    house.run(240)
    grid, fleet, observed = _last(house)
    # Nothing left standing on the meter once the other one is at its limit.
    assert observed == pytest.approx(1500, abs=10)
    assert fleet == pytest.approx(1500, abs=60) and abs(grid) < 60


@pytest.mark.parametrize("nom", NOMS)
def test_observed_first_when_the_sun_drops_the_fleet_is_the_one_that_gives_way(nom):
    house = _house(OBSERVED_FIRST, solar=3000, nom=NOMS[nom]()).run(240)
    house.solar = 2000
    house.run(300)
    grid, fleet, observed = _last(house)
    assert observed == pytest.approx(1500, abs=10)
    assert fleet == pytest.approx(500, abs=60) and abs(grid) < 60


@pytest.mark.parametrize("nom", NOMS)
def test_fleet_first_takes_what_the_observed_one_already_had(nom):
    house = _house(NONE, solar=1000, nom=NOMS[nom]()).run(120)
    house.controller.observed_charge_priority = FLEET_FIRST
    house.run(240)
    grid, fleet, observed = _last(house)
    assert fleet == pytest.approx(1000, abs=60) and observed == pytest.approx(0, abs=60)
    assert max(sample[0] for sample in house.history[-30:]) < 60

    house.solar = 4000
    house.run(240)
    grid, fleet, observed = _last(house)
    assert fleet == 2500 and observed == pytest.approx(1500, abs=10)


@pytest.mark.parametrize("mode", [OBSERVED_FIRST, FLEET_FIRST])
def test_a_battery_that_ignores_the_meter_costs_nothing_once_the_offer_is_withdrawn(mode):
    # It charges 800 W whatever the meter says, with the sun and without it.
    house = _house(mode, solar=2000, nom=800.0).run(240)
    grid, fleet, observed = _last(house)
    assert fleet == pytest.approx(1200, abs=45) and abs(grid) < 45

    house = _house(mode, house=300, nom=800.0).run(240)
    grid, fleet, observed = _last(house)
    # Its charge comes from the grid; the fleet neither feeds it nor joins it.
    assert grid == pytest.approx(800, abs=45) and fleet == pytest.approx(-300, abs=45)


def test_fleet_first_with_a_battery_that_ignores_the_meter_never_imports_past_the_step():
    house = _house(FLEET_FIRST, nom=800.0).run(600)
    assert max(sample[0] for sample in house.history) <= 800 + 100 + 1
    assert max(sample[1] for sample in house.history) <= 100 + 1


@pytest.mark.parametrize("mode", [OBSERVED_FIRST, FLEET_FIRST, BY_SOC])
def test_no_priority_moves_a_discharge(mode):
    plain = House(house=3000, nom=regulate(1200)).run(120)
    house = _house(mode, house=3000, nom=regulate(1200)).run(120)
    assert house.history == plain.history


def test_none_is_the_race_of_before(monkeypatch):
    def _run(house):
        house.run(120)
        house.solar = 1500
        return house.run(120).history

    with_rule = _run(_house(NONE, solar=3000, nom=regulate(1500)))
    monkeypatch.setattr(Controller, "_observed_priority_shift", lambda *_args: 0.0)
    assert with_rule == _run(House(solar=3000, nom=regulate(1500)))


def test_by_soc_follows_the_emptier_side():
    house = _house(BY_SOC, solar=1000, nom=regulate(1500))
    house.battery.data["battery_soc"] = 80
    house.run(240)
    assert _last(house)[1] == pytest.approx(1000, abs=60)   # fleet at 50 %
    house.battery.data["battery_soc"] = 20
    house.run(240)
    assert _last(house)[2] == pytest.approx(1000, abs=60)


def test_a_battery_resting_in_manual_is_offered_nothing():
    house = _house(OBSERVED_FIRST, solar=1000, nom=regulate(1500), mode=MANUAL,
                   requested="manual").run(20)
    # No 30 s wait for a battery that cannot answer.
    assert _last(house)[1] == pytest.approx(1000, abs=60)


def test_a_deliberate_grid_target_switches_the_priority_off():
    house = _house(FLEET_FIRST, solar=1000, nom=800.0, has_mode=False)
    house.controller._setpoint_offsets["user_target"] = -500.0
    house.run(120)
    assert house.controller._observed_priority_state.shift_w == 0.0


def test_back_to_no_priority_takes_the_offer_off_the_reading():
    house = _house(OBSERVED_FIRST, solar=3000, nom=regulate(1500)).run(10)
    assert house.controller._observed_priority_state.shift_w > 0
    house.controller.observed_charge_priority = NONE
    house.run(4)
    assert house.controller._observed_priority_state.shift_w == 0.0


def test_in_island_the_grid_former_leads_and_this_rule_stays_out():
    from tests.test_offgrid_former import _island

    rig = _island(-2200.0)
    rig.ctrl.observed_charge_priority = FLEET_FIRST
    rig.cycle()
    assert not hasattr(rig.ctrl, "_observed_priority_state")

    house = _house(FLEET_FIRST, solar=1000, nom=regulate(1500)).run(4)
    assert hasattr(house.controller, "_observed_priority_state")   # the check can fail


# ----------------------------------------------------------- the selector

def test_the_selector_is_named_in_every_language_and_offered_in_the_panel():
    import glob
    import json
    import re

    for path in ["custom_components/omnibattery/strings.json"] + sorted(
        glob.glob("custom_components/omnibattery/translations/*.json")
    ):
        select = json.load(open(path, encoding="utf-8"))["entity"]["select"]
        assert select["observed_charge_priority"]["name"], path
        assert set(select["observed_charge_priority"]["state"]) == set(rule.MODES), path

    panel = open(
        "custom_components/omnibattery/frontend/marstek-panel.js", encoding="utf-8"
    ).read()
    assert '{ key: "observed_charge_priority", domain: "select"' in panel
    assert len(re.findall(r"\bitemObservedChargePriority:", panel)) == 6
    assert len(re.findall(r'^    observed_charge_priority: "', panel, re.M)) == 6
