"""Additional mixed-load and edge-case scenarios for phase protection."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from custom_components.omnibattery.const import PHASE_L1, PHASE_L2, PHASE_L3, PHASE_THREE_PHASE
from tests.test_phase_power_limit import FakeCoordinator, _limiter, _state


@pytest.mark.parametrize("is_charging", [True, False])
def test_three_phase_and_single_phase_batteries_share_the_tightest_phase_budget(is_charging):
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    l1 = FakeCoordinator("L1 battery", PHASE_L1, max_power=4000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus, l1],
    )

    result = limiter.limit_allocation(
        {l1: 3000, nexus: 9000}, is_charging, [l1, nexus]
    )

    # L1's 3 kW single-phase request leaves 2.175 kW for the shared
    # three-phase setpoint; that setpoint contributes 725 W to each phase.
    assert result[l1] == 3000
    assert result[nexus] == 6525
    assert result[l1] + result[nexus] / 3 <= 5175
    assert result[nexus] / 3 <= 5175


@pytest.mark.parametrize(
    ("currents", "charging", "expected"),
    [
        ((26, 0, 0), True, 0),
        # Discharging counteracts the 26 A import, so the 9 kW battery
        # request is safe and remains bounded by its own power limit.
        ((26, 0, 0), False, 9000),
        # Charging counteracts the 26 A export, so the 9 kW request is safe.
        ((-26, 0, 0), True, 9000),
        ((-26, 0, 0), False, 0),
    ],
)
def test_three_phase_allocation_respects_import_and_export_on_each_phase(
    currents, charging, expected
):
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            f"sensor.l{i + 1}": _state(current, now=now)
            for i, current in enumerate(currents)
        },
        [nexus],
    )

    result = limiter.limit_allocation({nexus: 9000}, charging, [nexus])

    assert result[nexus] == expected


def test_three_phase_direct_command_accounts_for_existing_single_phase_command():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=20000)
    l1 = FakeCoordinator("L1 battery", PHASE_L1, max_power=6000)
    l1.commanded_charge_power = 3000
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus, l1],
    )

    assert limiter.limit_single_command(nexus, 20000, 0) == (6525, 0)


@pytest.mark.parametrize(
    ("is_charging", "expected"),
    [(True, (4175, 0)), (False, (0, 4175))],
)
def test_single_phase_direct_command_accounts_for_one_third_of_three_phase_command(
    is_charging, expected
):
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    l1 = FakeCoordinator("L1 battery", PHASE_L1, max_power=6000)
    if is_charging:
        nexus.commanded_charge_power = 3000
    else:
        nexus.commanded_discharge_power = 3000
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus, l1],
    )

    # The existing 3 kW three-phase command occupies 1 kW of L1's
    # 5.175 kW phase budget, leaving 4.175 kW for the single-phase battery.
    command = limiter.limit_single_command(
        l1, 6000 if is_charging else 0, 0 if is_charging else 6000
    )
    assert command == expected


def test_three_phase_battery_uses_only_configured_phase_budgets():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(24, now=now),
        },
        [nexus],
        configured_phases={PHASE_L1, PHASE_L2},
    )

    # L3 is intentionally unconfigured and imposes no cap. L2 is the
    # tightest configured phase and leaves 205 W, or 615 W aggregate.
    assert limiter.limit_allocation({nexus: 9000}, True, [nexus]) == {nexus: 615}


def test_three_phase_battery_is_unlimited_when_no_phase_is_configured():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {},
        [nexus],
        configured_phases=set(),
    )

    assert limiter.limit_allocation({nexus: 9000}, True, [nexus]) == {nexus: 9000}



def test_three_phase_direct_command_uses_only_configured_phase_budgets():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(24, now=now),
        },
        [nexus],
        configured_phases={PHASE_L1, PHASE_L2},
    )

    assert limiter.limit_single_command(nexus, 9000, 0) == (615, 0)


def test_three_phase_direct_command_is_unlimited_when_no_phase_is_configured():
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter({}, [nexus], configured_phases=set())

    assert limiter.limit_single_command(nexus, 9000, 0) == (9000, 0)


def test_three_phase_direct_command_fails_safe_on_incomplete_phase_configuration():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus],
    )
    limiter.config_entry.data["phase_3_fuse_size"] = None
    limiter.refresh_config()

    assert limiter.limit_single_command(nexus, 9000, 0) == (0, 0)


def test_three_phase_sensor_failure_does_not_allow_a_larger_discharge_than_last_known():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    # A 3 kW discharge is 1 kW per phase. Establish the safe hold on all phases.
    nexus.data["battery_power"] = -3000
    limiter = _limiter(
        {
            "sensor.l1": _state(-4.83, now=now),
            "sensor.l2": _state(-4.83, now=now),
            "sensor.l3": _state(-4.83, now=now),
        },
        [nexus],
    )
    for phase in (PHASE_L1, PHASE_L2, PHASE_L3):
        limiter.phase_snapshot(phase)

    limiter.hass.states._states["sensor.l2"] = _state("unavailable", now=now)
    limiter.begin_cycle()

    assert limiter.limit_allocation({nexus: 9000}, False, [nexus]) == {nexus: 3000}


def test_three_phase_allocation_never_exceeds_any_individual_battery_limit():
    now = datetime.now(timezone.utc)
    first = FakeCoordinator("Nexus A", PHASE_THREE_PHASE, max_power=2500)
    second = FakeCoordinator("Nexus B", PHASE_THREE_PHASE, max_power=3500)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [first, second],
    )

    result = limiter.limit_allocation(
        {first: 2500, second: 3500}, True, [first, second]
    )

    assert result[first] <= 2500
    assert result[second] <= 3500
    assert sum(result.values()) <= 3 * 5175
