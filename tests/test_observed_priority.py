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
from tests.nom_house import MANUAL, NOM, House, regulate


def _shift(state, now, lead, error, fleet, observed, min_charge=0.0, deadband=40.0,
           imported=None):
    # As the control cycle does: the state keeps the shift it was handed.
    state.shift_w = rule.shift(
        state, now, lead, error, error if imported is None else imported, fleet, observed,
        deadband_w=deadband, min_charge_w=min_charge,
    )
    return state.shift_w


# ------------------------------------------------------------------ the rule

def test_nobody_leading_changes_nothing():
    assert _shift(PriorityState(), 0, None, -500.0, 800.0, 600.0) == 0.0


def test_observed_first_the_fleet_hands_over_a_step_and_never_more_than_it_charges():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, 800.0, 600.0) == 100.0
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, 30.0, 600.0) == 30.0


def test_the_step_clears_a_wide_deadband():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, 800.0, 600.0, deadband=150.0) == 200.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 600.0, deadband=150.0) == -200.0


def test_observed_first_an_idle_fleet_does_not_start_on_a_new_surplus():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, -700.0, 0.0, 0.0) == 700.0


def test_observed_first_never_asks_a_discharge_of_an_idle_or_discharging_fleet():
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 300.0, 0.0, 0.0) == 0.0
    assert _shift(PriorityState(), 0, OBSERVED_FIRST, 0.0, -500.0, 0.0) == 0.0


def test_fleet_first_takes_a_step_of_the_observed_charge():
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 600.0) == -100.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 60.0) == -60.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 800.0, 0.0) == 0.0


def test_fleet_first_at_or_under_its_minimum_the_step_is_that_minimum():
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 0.0, 900.0, min_charge=400.0) == -400.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 400.0, 900.0, min_charge=400.0) == -400.0
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 900.0, 900.0, min_charge=400.0) == -100.0
    # Idle, and less than a whole step to take: it would end as a trickle.
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 0.0, 300.0, min_charge=400.0) == 0.0


def test_fleet_first_takes_nothing_under_an_import_it_did_not_cause():
    # The other one charges from the grid, or the house needs covering.
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, 0.0, 800.0, imported=800.0) == 0.0
    state = PriorityState()
    assert _shift(state, 0, FLEET_FIRST, 0.0, 300.0, 800.0) == -100.0
    assert _shift(state, 2, FLEET_FIRST, 100.0, 400.0, 800.0) == -100.0   # its own doing


def test_fleet_first_leaves_a_discharging_fleet_alone():
    assert _shift(PriorityState(), 0, FLEET_FIRST, 0.0, -500.0, 600.0) == 0.0


def test_an_offer_left_on_the_meter_is_withdrawn_and_retried_later_each_time_later():
    state = PriorityState()
    # The meter carries it: the reading sits 100 W under the target.
    for now in range(0, 30, 2):
        assert _shift(state, now, OBSERVED_FIRST, -100.0, 800.0, 600.0) == 100.0
    assert _shift(state, 30, OBSERVED_FIRST, -100.0, 800.0, 600.0) == 0.0
    assert _shift(state, 329, OBSERVED_FIRST, 0.0, 900.0, 600.0) == 0.0
    for now in range(330, 360, 2):
        assert _shift(state, now, OBSERVED_FIRST, -100.0, 900.0, 600.0) == 100.0
    assert _shift(state, 360, OBSERVED_FIRST, -100.0, 900.0, 600.0) == 0.0
    assert state.retry_at == 360 + 600


def test_an_offer_being_taken_is_never_withdrawn():
    state = PriorityState()
    for step in range(300):
        # The other one takes 20 W more every 2 s, with the meter carrying it.
        assert _shift(state, 2 * step, OBSERVED_FIRST, -100.0, 800.0, 20.0 * step) == 100.0
    state = PriorityState()
    _shift(state, 0, FLEET_FIRST, 0.0, 800.0, 6100.0)
    for step in range(1, 300):
        assert _shift(state, 2 * step, FLEET_FIRST, 100.0, 800.0, 6100.0 - 20.0 * step) == -100.0


def test_an_offer_the_fleet_cannot_act_on_costs_nothing_and_is_never_a_failure():
    # Fleet first with the fleet at its power limit: no import ever appears.
    state = PriorityState()
    for now in range(0, 600, 2):
        assert _shift(state, now, FLEET_FIRST, 0.0, 2500.0, 600.0) == -100.0
    assert state.failures == 0


def test_a_meter_that_moves_is_no_answer_if_the_observed_charge_does_not():
    state = PriorityState()
    _shift(state, 0, FLEET_FIRST, 0.0, 800.0, 600.0)
    offers = [
        # Every other cycle the import is gone, as if someone had let go.
        _shift(state, now, FLEET_FIRST, 100.0 if now % 4 else -50.0, 800.0, 600.0)
        for now in range(2, 80, 2)
    ]
    assert offers[0] == -100.0 and offers[-1] == 0.0
    assert not state.steady


def test_an_offer_that_ends_on_its_own_forgets_the_failures():
    state = PriorityState()
    _shift(state, 0, FLEET_FIRST, 0.0, 800.0, 600.0)
    for now in range(2, 34, 2):
        _shift(state, now, FLEET_FIRST, 100.0, 900.0, 600.0)     # the import it asked for
    assert state.shift_w == 0.0 and state.failures == 1
    assert _shift(state, 334, FLEET_FIRST, 0.0, 800.0, 600.0) == -100.0
    assert _shift(state, 336, FLEET_FIRST, 0.0, 1400.0, 0.0) == 0.0     # it let go of it all
    assert state.failures == 0


def test_fleet_first_a_fleet_that_stops_under_the_offer_is_not_started_again():
    state = PriorityState()
    assert _shift(state, 0, FLEET_FIRST, 0.0, 0.0, 800.0, min_charge=400.0) == -400.0
    assert _shift(state, 2, FLEET_FIRST, 150.0, 400.0, 800.0, min_charge=400.0) == -400.0
    assert _shift(state, 4, FLEET_FIRST, 0.0, 0.0, 800.0, min_charge=400.0) == 0.0
    assert state.retry_at == 4 + 300


def _fail_steadily(state, observed):
    for now in range(0, 32, 2):
        _shift(state, now, OBSERVED_FIRST, -100.0, 800.0, observed)
    assert state.shift_w == 0.0 and state.steady


def test_a_battery_at_its_limit_that_loses_charge_is_offered_again_at_once():
    state = PriorityState()
    _fail_steadily(state, 1500.0)
    assert _shift(state, 40, OBSERVED_FIRST, 0.0, 800.0, 1450.0) == 0.0
    assert _shift(state, 42, OBSERVED_FIRST, 0.0, 800.0, 900.0) == 100.0


def test_one_whose_meter_flickered_is_not_offered_again_for_moving():
    state = PriorityState()
    for now in range(0, 200, 2):
        _shift(state, now, OBSERVED_FIRST, -100.0 if now % 4 else 50.0, 800.0, 600.0)
    assert state.failures == 1 and not state.steady
    assert _shift(state, 200, OBSERVED_FIRST, 0.0, 800.0, 300.0) == 0.0


def test_a_change_of_leader_forgets_what_the_other_direction_learnt():
    state = PriorityState()
    _fail_steadily(state, 1500.0)
    assert _shift(state, 34, FLEET_FIRST, 0.0, 800.0, 1500.0) == -100.0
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
    monkeypatch.setattr(Controller, "_observed_priority_shift", lambda *_a, **_k: 0.0)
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
    from tests.test_autonomous_nom_mode import Battery
    from tests.test_offgrid_former import _island

    rig = _island(-2200.0)
    rig.ctrl.coordinators.append(Battery(mode=NOM, requested="nom", power=600.0))
    rig.ctrl.observed_charge_priority = FLEET_FIRST
    rig.cycle()
    assert rig.ctrl._observed_priority_state.lead is None

    house = _house(FLEET_FIRST, solar=1000, nom=regulate(1500)).run(4)
    assert house.controller._observed_priority_state.lead == FLEET_FIRST

    # Off-grid mode without a former: the meter is still not the one the
    # observed battery follows, so there is nobody to make an offer to.
    house = _house(FLEET_FIRST, solar=1000, nom=regulate(1500))
    house.controller.offgrid_mode_enabled = True
    house.run(4)
    assert house.controller._observed_priority_state.lead is None


# ------------------------------------- what could fool it, and the settings

def _energy(house):
    """(exported, imported) Wh over the whole run."""
    return (
        -sum(min(0.0, sample[0]) for sample in house.history) * 2 / 3600,
        sum(max(0.0, sample[0]) for sample in house.history) * 2 / 3600,
    )


def _starts(house):
    fleet = [sample[1] for sample in house.history]
    return sum(1 for before, after in zip(fleet, fleet[1:]) if before <= 0 < after)


def swinging(mean, swing, period_s=40):
    """Ignores the meter; its charge swings on its own."""
    import math

    clock = [0]

    def nom(_residual):
        clock[0] += 2
        return mean + swing * math.sin(2 * math.pi * clock[0] / period_s)

    return nom


def fading(start, per_s):
    """Ignores the meter; its charge falls on its own."""
    clock = [0]

    def nom(_residual):
        clock[0] += 2
        return max(0.0, start - per_s * clock[0])

    return nom


IGNORING = {"swinging": lambda: swinging(800, 150), "fading": lambda: fading(800, 2)}


@pytest.mark.parametrize("priority", [OBSERVED_FIRST, FLEET_FIRST])
@pytest.mark.parametrize("nom", IGNORING)
def test_a_battery_whose_charge_moves_on_its_own_is_not_taken_for_an_answer(priority, nom):
    """A coincidence looks like an answer for a while, never for good."""
    plain = House(solar=2000, nom=IGNORING[nom]()).run(3600)
    house = _house(priority, solar=2000, nom=IGNORING[nom]()).run(3600)
    exported, imported = _energy(house)
    # Under 30 W of average loss over the hour, and offers ever further apart.
    assert exported - _energy(plain)[0] < 30 and imported - _energy(plain)[1] < 30
    if nom == "swinging":   # the fading one ends by stopping, which is an answer
        assert house.controller._observed_priority_state.failures >= 2


@pytest.mark.parametrize("nom", [lambda: 800.0, lambda: swinging(800, 150), lambda: fading(800, 2)])
def test_fleet_first_never_joins_a_charge_from_the_grid(nom):
    house = _house(FLEET_FIRST, nom=nom())
    house.controller.min_charge_power = 400
    house.run(1800)
    assert max(sample[1] for sample in house.history) == 0


@pytest.mark.parametrize("priority", [OBSERVED_FIRST, FLEET_FIRST])
def test_a_minimum_charge_power_does_not_turn_into_starts_and_stops(priority):
    for nom in (lambda: swinging(800, 150), lambda: 800.0, lambda: regulate(1500)):
        house = _house(priority, solar=800, nom=nom())
        house.controller.min_charge_power = 400
        house.run(1800)
        assert _starts(house) <= 3


@pytest.mark.parametrize("change", [
    {"deadband": 150.0}, {"kd": 0.45}, {"min_charge_power": 400},
])
def test_the_hand_over_works_with_other_settings(change):
    for priority, fleet, observed in ((OBSERVED_FIRST, 0, 1000), (FLEET_FIRST, 1000, 0)):
        house = _house(priority, solar=1000, nom=lagged(1500))
        house.controller.__dict__.update(change)
        house.run(600)
        tolerance = change.get("deadband", 40.0) + 20
        assert _last(house)[1] == pytest.approx(fleet, abs=tolerance)
        assert _last(house)[2] == pytest.approx(observed, abs=tolerance)


def test_the_priority_works_with_an_import_cap_configured():
    house = _house(FLEET_FIRST, solar=1000, nom=regulate(1500), cap=3000.0, has_mode=False)
    for name in ("_release_grid_import_cap", "_discharge_held_by_policy"):
        setattr(house.controller, name, getattr(Controller, name).__get__(house.controller, Controller))
    house.run(300)
    assert _last(house)[1] == pytest.approx(1000, abs=60)


def test_switching_the_leader_acts_at_once():
    house = _house(OBSERVED_FIRST, solar=3000, nom=regulate(1500)).run(600)
    assert house.controller._observed_priority_state.failures >= 1   # at its limit
    house.controller.observed_charge_priority = FLEET_FIRST
    house.run(120)
    assert _last(house) == (0, 2500, 500)


@pytest.mark.parametrize("nom", NOMS)
def test_time_spent_with_both_at_their_limit_delays_nothing_afterwards(nom):
    house = _house(FLEET_FIRST, solar=4500, nom=NOMS[nom]()).run(900)
    house.solar = 2000
    house.run(120)
    house.solar = 3000
    house.run(240)
    assert _last(house)[1:] == (2500, 500)

    house = _house(OBSERVED_FIRST, solar=4500, nom=NOMS[nom]()).run(900)
    house.solar = 3000
    house.run(240)
    grid, fleet, observed = _last(house)
    assert observed == pytest.approx(1500, abs=10) and fleet == pytest.approx(1500, abs=60)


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
