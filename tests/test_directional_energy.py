"""Unit tests for directional system battery energy and power flows (#994)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery.const import DOMAIN
from custom_components.omnibattery.no_battery import kept_without_batteries
from custom_components.omnibattery.sensors.aggregate_sensors import (
    DirectionalEnergySensor,
    DirectionalPowerSensor,
)
from custom_components.omnibattery.tracking import savings_tracker
from custom_components.omnibattery.tracking.savings_tracker import (
    DIRECTIONAL_FLOW_KEYS,
    DirectionalEnergyTracker,
    TradePrices,
    directional_battery_energy,
    directional_battery_power,
    interval_tally,
)
from tests.conftest import FakeCoordinator


# ----------------------------------------------------------------------
# Pure directional split
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "grid_w, battery_w, expected",
    [
        # Grid charge: 1 kW drawn from grid into battery.
        (1500, -1000, (1.0, 0.0, 0.0, 0.0)),
        # Solar charge: 1 kW solar surplus stored instead of exported.
        (-200, -1000, (0.0, 1.0, 0.0, 0.0)),
        # Mixed charge: 0.3 kW from grid + 0.7 kW from solar.
        (300, -1000, (0.3, 0.7, 0.0, 0.0)),
        # Discharge to home: 1 kW avoids grid import.
        (200, 1000, (0.0, 0.0, 1.0, 0.0)),
        # Discharge with export: 0.4 kW covers home, 0.6 kW exported to grid.
        (-600, 1000, (0.0, 0.0, 0.4, 0.6)),
        # Idle battery: all four flows are zero.
        (800, 0, (0.0, 0.0, 0.0, 0.0)),
    ],
)
def test_pure_directional_energy_split(grid_w, battery_w, expected):
    flows = directional_battery_energy(grid_w, grid_w, battery_w, battery_w, 1.0)
    assert flows == pytest.approx(expected)


def test_directional_split_with_sign_crossings_inside_one_interval():
    # Grid crosses from +500 W to -500 W while battery charges at 500 W:
    # first half (0.5h) imports linearly 500->0 W (0.125 kWh from grid) and stores 0.125 kWh solar;
    # second half (0.5h) exports linearly 0->-500 W (0.25 kWh from solar).
    flows = directional_battery_energy(500, -500, -500, -500, 1.0)
    assert flows == pytest.approx((0.125, 0.375, 0.0, 0.0))

    # Battery crosses from -1000 W (charge) to +1000 W (discharge) with grid held at 0 W:
    # first half absorbs 0.25 kWh solar, second half supplies 0.25 kWh to home.
    cross = directional_battery_energy(0, 0, -1000, 1000, 1.0)
    assert cross == pytest.approx((0.0, 0.25, 0.25, 0.0))


def test_interval_tally_and_directional_split_agree():
    tally, in_bat = interval_tally(
        300, -500, -1000, -1000, 1.0, TradePrices(0.30, 0.10, 0.10)
    )
    flows = directional_battery_energy(300, -500, -1000, -1000, 1.0)
    assert in_bat == pytest.approx(
        flows.grid_to_battery * 0.30 + flows.solar_to_battery * 0.10
    )
    assert tally.saving == 0.0


# ----------------------------------------------------------------------
# Instantaneous W split
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "grid_w, battery_w, expected",
    [
        (1500, -1000, (1000, 0, 0, 0)),
        (-200, -1000, (0, 1000, 0, 0)),
        (300, -1000, (300, 700, 0, 0)),
        (200, 1000, (0, 0, 1000, 0)),
        (-600, 1000, (0, 0, 400, 600)),
        (800, 0, (0, 0, 0, 0)),
    ],
)
def test_instantaneous_power_split_is_non_negative(grid_w, battery_w, expected):
    flows = directional_battery_power(grid_w, battery_w)
    assert flows == pytest.approx(expected)
    assert all(v >= 0.0 for v in flows)


# ----------------------------------------------------------------------
# Accumulator & Sensors
# ----------------------------------------------------------------------


class _Store:
    saved: dict | None = None
    writes = 0

    def __init__(self, *args):
        pass

    async def async_load(self):
        return _Store.saved

    async def async_save(self, data):
        _Store.saved = data

    def async_delay_save(self, data_func, delay):
        if delay == 0:
            _Store.saved = data_func()
            _Store.writes += 1


class _World:
    def __init__(self, monkeypatch):
        _Store.saved = None
        _Store.writes = 0
        self.mono = 1000.0
        self.grid_w = 0.0
        self.unmetered_w = 0.0
        self.offgrid = False
        self.batteries = [FakeCoordinator(data={"w": 0.0})]
        monkeypatch.setattr(savings_tracker, "Store", _Store)
        monkeypatch.setattr(savings_tracker, "monotonic", lambda: self.mono)
        monkeypatch.setattr(
            savings_tracker,
            "battery_ac_power_w",
            lambda c: c.data["w"] if c.is_available else None,
        )
        self.controller = self._make_controller()
        self.hass = SimpleNamespace(states=SimpleNamespace(get=lambda entity_id: None))

    def _make_controller(self):
        world = self

        class _Ctrl:
            consumption_sensor = "sensor.grid"
            hourly_balance_enabled = False

            @property
            def offgrid_mode_enabled(self):
                return world.offgrid

            @property
            def coordinators(self):
                return world.batteries

            @property
            def _external_loads(self):
                return SimpleNamespace(unmetered_power_w=lambda: world.unmetered_w)

            @staticmethod
            def _apply_meter_transform(_state):
                return world.grid_w

        return _Ctrl()

    def tracker(self) -> DirectionalEnergyTracker:
        return DirectionalEnergyTracker(self.hass, self.controller)

    def run(self, tracker: DirectionalEnergyTracker, seconds: float, step: float = 10.0) -> None:
        for _ in range(int(seconds / step)):
            self.mono += step
            tracker.sample()


@pytest.fixture
def world(monkeypatch):
    return _World(monkeypatch)


def test_accumulator_adds_up_without_prices_and_ignores_net_balance(world):
    world.controller.hourly_balance_enabled = True
    world.batteries[0].data["w"] = -1000.0
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)  # 0.5 kWh grid -> battery

    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 0.0
    tracker.sample()  # re-seed baseline at t=1800s without a step interval
    world.run(tracker, 1800)  # 0.5 kWh battery -> home

    # Even with Hourly Net Balance enabled, physical energy does NOT cancel out.
    assert tracker.totals["grid_to_battery"] == pytest.approx(0.5)
    assert tracker.totals["battery_to_home"] == pytest.approx(0.5)
    assert tracker.totals["solar_to_battery"] == pytest.approx(0.0)
    assert tracker.totals["battery_to_grid"] == pytest.approx(0.0)


def test_unmetered_external_loads_are_included(world):
    # Battery exports 1000 W to feed an unmetered load behind the billing meter:
    # the grid meter reads -1000 W, +1000 W unmetered -> 0 W real grid exchange.
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = -1000.0
    world.unmetered_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    assert tracker.totals["battery_to_home"] == pytest.approx(1.0)
    assert tracker.totals["battery_to_grid"] == pytest.approx(0.0)
    assert DirectionalPowerSensor(world.hass, world.controller, "battery_to_home").native_value == 1000
    assert DirectionalPowerSensor(world.hass, world.controller, "battery_to_grid").native_value == 0


def test_accumulator_skips_gaps_and_missing_grid_reading(world):
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 0.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 600)  # 1/6 kWh battery -> home
    before = tracker.totals["battery_to_home"]
    assert before == pytest.approx(1.0 / 6.0)

    # Gap longer than _MAX_INTERVAL_S (60 s) books nothing.
    world.mono += 120.0
    tracker.sample()
    assert tracker.totals["battery_to_home"] == pytest.approx(before)

    # Missing grid reading clears baseline and books nothing across the outage.
    world.mono += 10.0
    world.grid_w = None
    tracker.sample()
    world.mono += 10.0
    world.grid_w = 0.0
    tracker.sample()
    assert tracker.totals["battery_to_home"] == pytest.approx(before)


def test_accumulator_and_power_sensors_skip_offgrid_mode(world):
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 0.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 360)  # 0.1 kWh
    assert tracker.totals["battery_to_home"] == pytest.approx(0.1)

    power_sensor = DirectionalPowerSensor(world.hass, world.controller, "battery_to_home")
    assert power_sensor.native_value == 1000

    world.offgrid = True
    assert power_sensor.native_value is None
    world.run(tracker, 360)
    assert tracker.totals["battery_to_home"] == pytest.approx(0.1)

    # Returning from off-grid seeds a fresh baseline without inventing energy.
    world.offgrid = False
    world.mono += 10.0
    tracker.sample()
    assert tracker.totals["battery_to_home"] == pytest.approx(0.1)
    assert power_sensor.native_value == 1000


def test_observed_battery_is_included_and_unavailable_battery_is_left_out(world):
    world.batteries[0].data["w"] = 1000.0
    # Observed/read-only battery (supports_power_setpoint=False) discharging 500 W.
    world.batteries.append(
        SimpleNamespace(
            data={"w": 500.0},
            is_available=True,
            capabilities=SimpleNamespace(supports_power_setpoint=False),
        )
    )
    # Unavailable battery must be left out of the cycle.
    world.batteries.append(FakeCoordinator(data={"w": 2000.0}, is_available=False))
    world.grid_w = 0.0

    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    assert tracker.totals["battery_to_home"] == pytest.approx(1.5)

    power_sensor = DirectionalPowerSensor(world.hass, world.controller, "battery_to_home")
    assert power_sensor.native_value == 1500


async def test_restore_persists_totals_and_unavailable_payload_does_not_zero(world):
    world.batteries[0].data["w"] = -1000.0
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)  # 0.5 kWh grid -> battery
    await tracker.async_save()

    restored = world.tracker()
    await restored.async_load()
    assert restored.totals["grid_to_battery"] == pytest.approx(0.5)

    # First sample after restart seeds baseline without adding energy.
    world.mono += 10.0
    restored.sample()
    assert restored.totals["grid_to_battery"] == pytest.approx(0.5)

    # An unreadable / "unavailable" stored value must never wipe the running total to 0.
    _Store.saved = {
        "grid_to_battery": "unavailable",
        "solar_to_battery": None,
        "battery_to_home": -5.0,
    }
    await restored.async_load()
    assert restored.totals["grid_to_battery"] == pytest.approx(0.5)


def test_sensor_metadata_and_no_battery_filter(world):
    tracker = world.tracker()
    tracker.totals["solar_to_battery"] = 1.2346
    for flow in DIRECTIONAL_FLOW_KEYS:
        energy = DirectionalEnergySensor(tracker, flow)
        power = DirectionalPowerSensor(world.hass, world.controller, flow)
        assert energy.unique_id == f"marstek_venus_system_{flow}_energy"
        assert energy.entity_id == f"sensor.omnibattery_{flow}_energy"
        assert energy.device_class == "energy"
        assert energy.state_class == "total_increasing"
        assert energy.native_unit_of_measurement == "kWh"
        assert energy.device_info["identifiers"] == {(DOMAIN, "marstek_venus_system")}
        assert not kept_without_batteries(energy.unique_id)

        assert power.unique_id == f"marstek_venus_system_{flow}_power"
        assert power.entity_id == f"sensor.omnibattery_{flow}_power"
        assert power.device_class == "power"
        assert power.state_class == "measurement"
        assert power.native_unit_of_measurement == "W"
        assert power.device_info["identifiers"] == {(DOMAIN, "marstek_venus_system")}
        assert not kept_without_batteries(power.unique_id)

    assert DirectionalEnergySensor(tracker, "solar_to_battery").native_value == 1.235


async def test_power_sensor_publishes_on_every_battery_refresh():
    listeners = []
    coordinators = [
        SimpleNamespace(async_add_listener=lambda cb: listeners.append(cb) or (lambda: None))
        for _ in range(2)
    ]
    controller = SimpleNamespace(coordinators=coordinators)
    sensor = DirectionalPowerSensor(None, controller, "battery_to_home")
    assert sensor.should_poll is False
    await sensor.async_added_to_hass()
    assert listeners == [sensor.async_write_ha_state] * 2
