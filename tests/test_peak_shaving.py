"""Regression tests for peak-shaving conservation decisions."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import (
    CONFIG_NUMBER_DEFINITIONS,
    CONF_MAX_CONTRACTED_POWER,
)
from tests.conftest import FakeCoordinator, _FakeMarstekDriver


def test_grid_import_cap_supports_20_kw():
    definition = next(
        item for item in CONFIG_NUMBER_DEFINITIONS
        if item["key"] == CONF_MAX_CONTRACTED_POWER
    )

    assert definition["max"] == 20000
    assert definition["step"] == 100


def _controller(*, previous_power: float):
    ctrl = object.__new__(ChargeDischargeController)
    ctrl.capacity_protection_enabled = True
    ctrl.capacity_protection_soc_threshold = 25
    ctrl.max_contracted_power = 3000
    ctrl.coordinators = [SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 24})]
    ctrl._non_responsive = SimpleNamespace(is_excluded=lambda _c: False)
    ctrl.previous_power = previous_power
    ctrl._excluded_included_adjustment = 0.0
    ctrl._setpoint_offsets = {"user_target": 0.0}
    ctrl._setpoint_overrides = {}
    ctrl._capacity_protection_active = False
    ctrl._capacity_protection_force_idle = False
    ctrl._capacity_protection_status = {}
    return ctrl


def _non_responsive(*excluded):
    """Tracker stub reporting exactly ``excluded`` as non-responsive."""
    return SimpleNamespace(is_excluded=lambda coordinator: coordinator in excluded)


@pytest.mark.parametrize("previous_power", [10.1, -500.0])
def test_conserving_stops_any_existing_battery_command(previous_power):
    ctrl = _controller(previous_power=previous_power)
    grid_power = 321.4 + previous_power

    target, sensor = ctrl._apply_capacity_protection(grid_power, active_target=0.0)

    assert sensor == pytest.approx(grid_power)
    assert target == pytest.approx(grid_power)
    assert ctrl._capacity_protection_force_idle is True
    assert ctrl._capacity_protection_status["action"] == "conserving"


def test_conserving_idle_does_not_request_redundant_stop():
    ctrl = _controller(previous_power=0.0)

    ctrl._apply_capacity_protection(321.4, active_target=0.0)

    assert ctrl._capacity_protection_force_idle is False
    assert ctrl._capacity_protection_status["action"] == "conserving"


def _still_discharging(**battery):
    """Conserving after a stop that did not land: the controller already reset
    its command to 0 W while the battery still delivers 264 W (#1030)."""
    ctrl = _controller(previous_power=0.0)
    ctrl._manual_slot_owned = set()
    ctrl._backup_cooldown_until = {}
    ctrl.coordinators = [FakeCoordinator(
        max_soc=100, data={"battery_soc": 24, "ac_power": 264}, **battery
    )]
    return ctrl


def test_conserving_stops_a_battery_still_discharging():
    ctrl = _still_discharging()

    target, _ = ctrl._apply_capacity_protection(247.6, active_target=0.0)

    assert target == pytest.approx(247.6)
    assert ctrl._capacity_protection_status["action"] == "conserving"
    assert ctrl._capacity_protection_force_idle is True


@pytest.mark.parametrize(
    "battery", [{"is_available": False}, {"rs485_user_disabled": True}]
)
def test_conserving_leaves_a_battery_the_stop_cannot_reach(battery):
    # Its stop write is refused, so asking again every cycle changes nothing.
    ctrl = _still_discharging(**battery)

    ctrl._apply_capacity_protection(247.6, active_target=0.0)

    assert ctrl._capacity_protection_force_idle is False


@pytest.mark.parametrize(
    "grid, charging_w, stops",
    [
        # Started, but still read at 0 W: the meter is past the target because of
        # our own charge, not of the house (1450 W).
        (3060.0, 0.0, False),
        # Read at last, and the house alone is above the target: stop.
        (4700.0, 1600.0, True),
    ],
)
def test_conserving_does_not_take_an_unread_charge_for_house_load(grid, charging_w, stops):
    """#1157: a Venus v3 is read every 4-5 s, and each start was stopped again."""
    ctrl = _controller(previous_power=1600.0)
    ctrl.max_contracted_power = 6000
    ctrl._setpoint_offsets = {"user_target": 3050.0}
    ctrl.coordinators[0].data["ac_power"] = -charging_w

    ctrl._apply_capacity_protection(grid, active_target=3050.0)

    assert ctrl._capacity_protection_force_idle is stops
    assert ctrl._reserve_blocks_discharge is True


def test_solar_surplus_charge_remains_allowed():
    ctrl = _controller(previous_power=10.1)
    grid_power = -89.9

    target, sensor = ctrl._apply_capacity_protection(grid_power, active_target=0.0)

    assert sensor == pytest.approx(grid_power)
    assert target == 0.0
    assert ctrl._capacity_protection_force_idle is False
    assert ctrl._capacity_protection_status["action"] == "charging"


def test_excluded_devices_cover_only_demand_above_the_cap():
    # The grid import cap covers excluded devices (#506, #949).
    ctrl = _controller(previous_power=0.0)
    ctrl.coordinators = [SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 80})]
    ctrl._excluded_included_adjustment = 4000.0

    target, sensor = ctrl._apply_capacity_protection(
        1000.0, active_target=0.0
    )

    assert target == 0.0
    assert sensor == 2000.0
    assert ctrl._capacity_protection_active is True
    assert ctrl._capacity_protection_status["action"] == "shaving"
    assert ctrl._capacity_protection_status["excluded_peak_excess"] == 1000


def test_excluded_devices_cap_preserves_normal_home_coverage():
    ctrl = _controller(previous_power=-2000.0)
    ctrl.coordinators = [SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 80})]
    ctrl._excluded_included_adjustment = 4000.0

    target, sensor = ctrl._apply_capacity_protection(
        -1000.0, active_target=0.0
    )

    assert target == 0.0
    assert sensor == 0.0
    assert ctrl._capacity_protection_status["action"] == "shaving"


def test_excluded_devices_below_the_cap_keep_normal_exclusion():
    ctrl = _controller(previous_power=0.0)
    ctrl.coordinators = [SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 80})]
    ctrl._excluded_included_adjustment = 2500.0

    target, sensor = ctrl._apply_capacity_protection(
        1000.0, active_target=0.0
    )

    assert target == 0.0
    assert sensor == 1000.0
    assert ctrl._capacity_protection_active is False


@pytest.mark.parametrize("soc", [24, 80])  # reserve held, and above its threshold
@pytest.mark.parametrize(
    "grid, charging_w, target_w, excluded_w, error_w",
    [
        # House 1650 W, 1000 W of it excluded: 2487 + 1000 W would pass the cap.
        (2700.0, 1050.0, 2487.0, 1000.0, 200.0),
        (2300.0, 650.0, 2487.0, 1000.0, -200.0),
        # A target above the cap is held at the cap with nothing excluded too.
        (2700.0, 1050.0, 3050.0, 0.0, 200.0),
        # Under the cap nothing changes, with or without an excluded device.
        (2700.0, 1050.0, 2487.0, 0.0, 213.0),
        (1450.0, 250.0, 1300.0, 1000.0, -850.0),
    ],
)
def test_charge_aims_at_the_cap_not_past_it(
    soc, grid, charging_w, target_w, excluded_w, error_w
):
    """#1157: aiming past the cap left the contracted-power clamp to regulate alone."""
    ctrl = _controller(previous_power=charging_w)
    ctrl.max_contracted_power = 2500
    ctrl._setpoint_offsets = {"user_target": target_w}
    ctrl.coordinators[0].data.update(battery_soc=soc, ac_power=-charging_w)
    ctrl._excluded_included_adjustment = excluded_w

    target, sensor = ctrl._apply_capacity_protection(grid - excluded_w, target_w)

    assert sensor - target == pytest.approx(error_w)
    assert ctrl._capacity_protection_force_idle is False


@pytest.mark.parametrize(
    "house_w, error_w",
    [
        (1650.0, -850.0),  # charge: up to the configured maximum, as the clamp does
        (2600.0, -887.0),  # the quarter still allows it: nothing to discharge for
    ],
)
def test_charge_aims_at_the_configured_cap_with_quarter_budget_left(
    monkeypatch, house_w, error_w
):
    ctrl = _controller(previous_power=0.0)
    ctrl.max_contracted_power = 2500
    monkeypatch.setattr(ChargeDischargeController, "_grid_import_cap_w", lambda _self: 5000.0)
    ctrl._setpoint_offsets = {"user_target": 2487.0}
    ctrl.coordinators[0].data.update(battery_soc=80, ac_power=0)
    ctrl._excluded_included_adjustment = 1000.0

    target, sensor = ctrl._apply_capacity_protection(house_w - 1000.0, 2487.0)

    assert sensor - target == pytest.approx(error_w)


# --- Issue #803: a non-responsive battery's stale SOC must not be averaged in ---

# House load of 321.4 W with a battery discharging 500 W: below the grid import cap
# but above the normal target, so peak shaving holds the fleet instead of
# discharging it (the "conserving" action).
STALE_SOC_HOUSE_LOAD = -178.6
STALE_SOC_PREVIOUS_POWER = -500.0


def _stale_soc_fleet(*, threshold: float = 35):
    """Two batteries: one unreachable at 89%, one live at 12% (#803)."""
    ctrl = _controller(previous_power=STALE_SOC_PREVIOUS_POWER)
    ctrl.capacity_protection_soc_threshold = threshold
    dead = SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 89})
    live = SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 12})
    ctrl.coordinators = [dead, live]
    return ctrl, dead, live


def test_nonresponsive_battery_stale_soc_is_left_out_of_the_average():
    # Before the fix avg = (89 + 12) / 2 = 50.5 >= 35, so peak shaving stayed
    # idle while the remaining battery discharged to its 12% minimum.
    ctrl, dead, _live = _stale_soc_fleet()
    ctrl._non_responsive = _non_responsive(dead)

    ctrl._apply_capacity_protection(
        STALE_SOC_HOUSE_LOAD, active_target=0.0
    )

    assert ctrl._capacity_protection_status["avg_soc"] == 12.0
    assert ctrl._capacity_protection_status["action"] == "conserving"
    assert ctrl._capacity_protection_active is True


def test_counting_the_stale_soc_keeps_peak_shaving_idle():
    # Control for the test above: with the dead battery still in the average
    # (the pre-#803 behaviour) nothing holds the remaining battery.
    ctrl, _dead, _live = _stale_soc_fleet()

    ctrl._apply_capacity_protection(
        STALE_SOC_HOUSE_LOAD, active_target=0.0
    )

    assert ctrl._capacity_protection_status["avg_soc"] == 50.5
    assert ctrl._capacity_protection_status["action"] == "idle"
    assert ctrl._capacity_protection_active is False


def test_soc_limited_check_ignores_nonresponsive_stale_soc():
    ctrl, dead, _live = _stale_soc_fleet()
    ctrl._non_responsive = _non_responsive(dead)

    assert ctrl._is_capacity_protection_soc_limited() is True

    # Same fleet without the exclusion: the stale 89% hides the 12% SOC.
    ctrl._non_responsive = _non_responsive()
    assert ctrl._is_capacity_protection_soc_limited() is False


def test_unavailable_battery_stale_soc_is_left_out_of_the_average():
    # An unreachable battery that never entered non-responsive cooldown still
    # keeps its last SOC; availability alone excludes it, as in the control path.
    ctrl = _controller(previous_power=STALE_SOC_PREVIOUS_POWER)
    ctrl.capacity_protection_soc_threshold = 35
    ctrl.coordinators = [
        SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 89}, is_available=False),
        SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 12}),
    ]

    ctrl._apply_capacity_protection(
        STALE_SOC_HOUSE_LOAD, active_target=0.0
    )

    assert ctrl._capacity_protection_status["avg_soc"] == 12.0
    assert ctrl._capacity_protection_status["action"] == "conserving"


def test_peak_shaving_stays_idle_when_no_battery_can_respond():
    ctrl, dead, live = _stale_soc_fleet()
    ctrl._non_responsive = _non_responsive(dead, live)

    ctrl._apply_capacity_protection(
        STALE_SOC_HOUSE_LOAD, active_target=0.0
    )

    assert ctrl._capacity_protection_status["avg_soc"] == 100
    assert ctrl._capacity_protection_status["action"] == "idle"
    assert ctrl._capacity_protection_active is False
    assert ctrl._is_capacity_protection_soc_limited() is False


def test_responsive_fleet_still_averages_every_battery():
    # Guard against over-exclusion: two reachable batteries keep averaging to
    # the simple mean, so a high-SOC partner still lifts the fleet average.
    ctrl = _controller(previous_power=STALE_SOC_PREVIOUS_POWER)
    ctrl.capacity_protection_soc_threshold = 35
    ctrl.coordinators = [
        SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 89}),
        SimpleNamespace(driver=_FakeMarstekDriver(), max_soc=100, data={"battery_soc": 12}),
    ]

    ctrl._apply_capacity_protection(
        STALE_SOC_HOUSE_LOAD, active_target=0.0
    )

    assert ctrl._capacity_protection_status["avg_soc"] == 50.5
    assert ctrl._capacity_protection_status["action"] == "idle"
    assert ctrl._is_capacity_protection_soc_limited() is False



# --- Issue #913: a threshold at max SOC is "peaks only" at full SOC too ---


def _fleet(*socs_and_max, threshold, previous_power=0.0):
    ctrl = _controller(previous_power=previous_power)
    ctrl.capacity_protection_soc_threshold = threshold
    ctrl.coordinators = [
        SimpleNamespace(driver=_FakeMarstekDriver(), data={"battery_soc": soc}, max_soc=top)
        for soc, top in socs_and_max
    ]
    return ctrl


@pytest.mark.parametrize("grid,target,action", [
    (450, 450, "conserving"), (4600, 3000, "shaving"), (-300, 0, "charging"),
])
@pytest.mark.parametrize("soc,top,threshold", [
    (65, 100, 100), (99, 100, 100), (100, 100, 100), (95, 95, 95), (100, 95, 95),
])
def test_peaks_only_holds_at_full_soc(soc, top, threshold, grid, target, action):
    ctrl = _fleet((soc, top), threshold=threshold)
    actual, sensor = ctrl._apply_capacity_protection(grid, active_target=0)
    assert (actual, sensor) == (target, grid)
    assert ctrl._capacity_protection_status["action"] == action
    assert ctrl._is_capacity_protection_soc_limited() is True


@pytest.mark.parametrize("threshold,held", [(95, True), (94, False)])
def test_peaks_only_mixed_max_soc(threshold, held):
    ctrl = _fleet((90, 90), (100, 100), threshold=threshold)
    ctrl._apply_capacity_protection(450, active_target=0)
    assert (ctrl._capacity_protection_status["action"] == "conserving") is held
    assert ctrl._is_capacity_protection_soc_limited() is held


@pytest.mark.parametrize("reason", ["empty", "unavailable", "manual", "nonresponsive", "calibrating"])
def test_peaks_only_stays_idle_without_a_controllable_battery(reason):
    ctrl = _fleet((100, 100), threshold=100)
    battery = ctrl.coordinators[0]
    if reason == "empty":
        ctrl.coordinators = []
    elif reason == "unavailable":
        battery.is_available = False
    elif reason == "manual":
        battery.battery_manual_mode_enabled = True
    elif reason == "nonresponsive":
        ctrl._non_responsive = _non_responsive(battery)
    else:
        battery.driver.is_self_managed = lambda _data: True
    target, _ = ctrl._apply_capacity_protection(450, active_target=0)
    assert target == 0
    assert ctrl._capacity_protection_active is False
    assert ctrl._is_capacity_protection_soc_limited() is False


def test_ordinary_threshold_still_releases_at_equality():
    ctrl = _fleet((25, 100), threshold=25)
    assert ctrl._apply_capacity_protection(450, active_target=0)[0] == 0
    assert ctrl._is_capacity_protection_soc_limited() is False


async def test_v22_removes_the_excluded_devices_switch():
    # #949: the switch did nothing outside a planned grid charge; its key and
    # entity go, so no dead control stays on the panel.
    from unittest.mock import patch

    from custom_components.omnibattery import async_migrate_entry

    removed = []
    registry = SimpleNamespace(
        async_get_entity_id=lambda domain, _d, uid: (
            "switch.old" if (domain, uid) == (
                "switch", "marstek_venus_system_capacity_protection_excluded_devices"
            ) else None
        ),
        async_remove=removed.append,
    )
    entry = SimpleNamespace(
        version=21, entry_id="entry", options={},
        data={"capacity_protection_excluded_devices": True},
    )

    def update(entry_, *, data, version=None, **_):
        entry_.data, entry_.version = data, version

    hass = SimpleNamespace(config_entries=SimpleNamespace(
        async_entries=lambda _d: [], async_update_entry=update,
    ))
    with patch.multiple(
        "homeassistant.helpers.entity_registry",
        async_get=lambda _h: registry,
        async_entries_for_config_entry=lambda _r, _e: [],
    ):
        assert await async_migrate_entry(hass, entry) is True

    assert entry.version == 22
    assert "capacity_protection_excluded_devices" not in entry.data
    assert removed == ["switch.old"]


def test_planned_grid_charge_counts_excluded_load_for_peak_shaving():
    # #949: an excluded 2000 W load with the house at 150 W is 2150 W, over the
    # 2000 W cap, so the planned charge hands over. The switch used to leave
    # the excluded part out (150 W: keep charging).
    ctrl = object.__new__(ChargeDischargeController)
    ctrl.capacity_protection_enabled = True
    ctrl.max_contracted_power = 2000.0
    ctrl.deadband = 0.0
    ctrl._excluded_included_adjustment = 2000.0
    ctrl._measured_battery_power = lambda: 0.0
    ctrl._predictive_hard_limit_samples = 0

    def confirmed():
        return ctrl._predictive_hard_limit_confirmed(
            sensor_filtered=2150.0, target_power=2000.0,
            has_fresh_publication=True, sensor_within_stale_tolerance=True,
        )

    assert confirmed() is False  # first sample
    assert confirmed() is True


@pytest.mark.parametrize(
    "grid, soc, blocks",
    [
        (321.4, 24, True),    # conserving
        (-89.9, 24, True),    # solar surplus: charge yes, discharge no
        (3500.0, 24, False),  # above the cap: the shave discharges
        (321.4, 60, False),   # above the threshold: normal control
    ],
)
def test_reserve_blocks_discharge_unless_it_shaves(grid, soc, blocks):
    # #1030: the control cycle clamps a discharge while this is set.
    ctrl = _controller(previous_power=0.0)
    ctrl.coordinators[0].data["battery_soc"] = soc

    ctrl._apply_capacity_protection(grid, active_target=0.0)

    assert ctrl._reserve_blocks_discharge is blocks
