"""#1083: one reading of a slow meter must not be taken off the discharge twice.

A Zendure SolarFlow behind a HomeWizard P1 on DSMR 4, no sun: the meter gives a
new value every ~10 s, the control cycle runs every 2 s, and the battery's own
power is read fresh in between. The discharge ceiling is "meter + battery
power", so on a cycle between two meter readings it adds the *old* reading to
the battery's *new* power and finds the same export all over again. Measured:
the P1 read -421 W once and the battery went 1425 -> 1004 -> 726 W on it, 585 W
after the next reading and on to 0, and the house imported what the battery had
dropped -- 0 to 2000 W and back every minute.

Through the real control cycle (``tests.nom_house.House``, one battery), because
"the same reading again" only exists there: ``apply_guards`` is handed a number
and cannot tell whether the meter has said it once or twice.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from tests.nom_house import STEP_S, T0, House, regulate
from tests.test_control_sample_scheduling import _state


def _discharging(watts, **fleet):
    """One battery covering a house of ``watts``, the meter at rest."""
    house = House(house=watts, **{"with_nom": False, **fleet}).run(60)
    # The loop rests anywhere inside its 40 W deadband: start on the figure.
    house.controller.previous_power = -float(watts)
    house.marstek.data["ac_power"] = float(watts)
    return house


def _cycle(house, reading=None):
    """One 2 s cycle; the meter publishes only when ``reading`` is given.

    Returns the battery's discharge afterwards. It follows its command at once,
    which the Zendure does within a poll or two: that is the fresh half of the
    sum.
    """
    house.now += STEP_S
    at = T0 + timedelta(seconds=house.now)
    if reading is not None:
        house.holder["state"] = _state(reading, at)
    asyncio.run(house.controller._run_control_cycle(now=at))
    return -house.command


def test_a_reading_the_meter_has_not_renewed_trims_the_discharge_only_once():
    """The house drops from 1425 W to 1004 W; the P1 says -421 W, then nothing
    for 10 s.

    The first cycle takes those 421 W off, and that is all the reading is worth.
    The four cycles before the next one have nothing new from the meter, only
    the battery's power catching up with the command.
    """
    house = _discharging(1425)
    house.house = 1004.0
    reading = house.house + house.command            # -421 W, as the P1 gave it

    discharge = [_cycle(house, reading)] + [_cycle(house) for _ in range(4)]

    assert discharge[0] == pytest.approx(1004)
    assert discharge[1:] == [pytest.approx(1004)] * 4, (
        f"one {reading:.0f} W reading was taken off the discharge more than once: "
        f"{discharge}"
    )


def test_the_same_reading_reported_again_is_still_one_reading():
    """Home Assistant polls the HomeWizard every 5 s and the DSMR 4 meter behind
    it has a telegram every 10 s: half of what the sensor reports is the last
    value again, under a newer ``last_reported``. That is not a second reading.
    """
    house = _discharging(1425)
    house.house = 1004.0
    reading = house.house + house.command

    discharge = [_cycle(house, reading) for _ in range(5)]

    assert discharge == [pytest.approx(1004)] * 5


def test_a_meter_that_renews_every_cycle_is_trimmed_on_every_reading():
    """The same cuts are right when there is a reading behind each of them.

    The load falls 421 W a cycle and a fast meter reports every step: each
    reading is a new -421 W over a battery that already followed the last
    command, so the ceiling takes it off each time. Same figures as above,
    1425 -> 1004 -> 583 -> 162 W; the difference is that the meter said so.
    """
    house = _discharging(1425)
    discharge = []
    for load in (1004.0, 583.0, 162.0):
        house.house = load
        house.run(STEP_S)               # a new reading: the house never repeats one
        discharge.append(-house.command)

    assert discharge == [pytest.approx(watts, abs=1) for watts in (1004, 583, 162)]


# ---------------------------------------------------------------------------
# What the fix must leave alone: a meter that is quiet because another
# regulator holds it there. Its reading stays true between two publications
# while the batteries trade load under it, so their live power still belongs
# in the sum.
# ---------------------------------------------------------------------------
def _pinned_cycle(house):
    """A cycle with no reading: the other regulator has put the meter back at 0."""
    house.battery.data["battery_power"] = house.nom(
        house.house - house.solar + house.command
    )
    return _cycle(house)


@pytest.mark.parametrize("feedforward", [False, True])
def test_a_battery_we_do_not_command_moves_the_guards_under_a_quiet_meter(feedforward):
    """Our battery covers a 1000 W house; the meter reads 0 and says nothing new.

    The house drops to 600 W and the observed battery, regulating on the same
    meter, charges the 400 W left over: the meter stays at 0 and has no reason
    to publish. Those 400 W leave our battery for the other one, so the
    discharge has to come down on that cycle, not on a reading that will say 0
    again. And it stays down once the other battery stops charging, with the
    primary feedforward on too.
    """
    house = _discharging(1000, with_nom=True, has_mode=False)
    house.nom = regulate(2500)
    house.controller.primary_feedforward_enabled = feedforward
    _cycle(house, 0.0)
    house.house = 600.0

    discharge = [_pinned_cycle(house) for _ in range(4)]

    assert discharge == [pytest.approx(600)] * 4


def test_load_taken_from_another_regulator_is_not_handed_back_under_a_quiet_meter():
    """The primary feedforward moves a 1000 W house from the observed battery
    to ours, up to its 800 W. The other one drops to 200 W and the meter reads
    0 throughout, truthfully.

    Between two readings our battery's rise is matched by the other one's fall.
    Counting only the fall would leave 200 W of house and trim our battery back
    to it, and the other regulator would take the load again.
    """
    house = House(
        house=1000.0, nom=regulate(2500), has_mode=False, max_w=800.0
    ).run(60)
    assert house.command == pytest.approx(0, abs=1)     # the other one carries it
    house.controller.primary_feedforward_enabled = True

    discharge = [_cycle(house, 0.0)] + [_pinned_cycle(house) for _ in range(4)]

    assert discharge == [pytest.approx(800)] * 5
