"""'Energy to add' without a session-energy sensor: our own count of the measured power."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.omnibattery.chargers.base import (
    STATUS_CHARGING,
    STATUS_IDLE,
    STATUS_PLUGGED,
    STATUS_UNAVAILABLE,
    ChargerCapabilities,
    ChargerTelemetry,
)
from custom_components.omnibattery.chargers.entities import charger_entities
from custom_components.omnibattery.control import ev_charging as ev
from custom_components.omnibattery.diagnostics import _ev_chargers_info

from .charger_sim import SimCharger

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
IDLE = ChargerTelemetry(status=STATUS_IDLE, power_w=0.0)
PLUGGED = ChargerTelemetry(status=STATUS_PLUGGED, power_w=0.0)
CHARGING = ChargerTelemetry(status=STATUS_CHARGING, power_w=6000.0)  # 0.1 kWh a minute
OFFLINE = ChargerTelemetry(status=STATUS_UNAVAILABLE)


class _Home:
    """One charger with a 10 kWh target, its manager and a clock of one-minute cycles."""

    def __init__(self, monkeypatch, *, caps=None, **cfg):
        self.sim = SimCharger(caps)
        self.entry = SimpleNamespace(entry_id="e1", data={"chargers": [
            {"charger_key": "k", "mode": ev.MODE_FAST, "priority": ev.PRIORITY_CAR,
             "target_kwh": 10, **cfg}]})
        self.controller = SimpleNamespace(schedule_control_cycle=lambda: None)
        self.hass = SimpleNamespace(
            states=SimpleNamespace(get=lambda _e: None),
            async_create_task=lambda coro: (coro.close(), MagicMock())[1],  # monitor only
            data={"omnibattery": {"e1": {"controller": self.controller}}},
        )
        self.at = NOW
        self._monkeypatch = monkeypatch
        self.restart()

    def restart(self):
        """A new manager, as after a restart: it remembers nothing."""
        self.manager = ev.EVChargingManager(
            self.hass, self.entry, self.controller, {"k": self.sim})
        self.controller._ev_charging_mgr = self.manager
        for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_battery_ac_w", 0.0),
                            ("_system_soc", 50.0), ("_phase_headroom_a", None),
                            ("_clear_repair", None)):  # the fake hass has no issue registry
            self._monkeypatch.setattr(self.manager, name, lambda *_, v=value: v)

    def run(self, tel, cycles=1, seconds=60):
        self.sim.telemetry = lambda: tel
        for _ in range(cycles):
            self.at += timedelta(seconds=seconds)
            self.manager.prepare_cycle(self.at)

    @property
    def need(self):
        return self.manager.energy_needed_kwh(self.manager.config("k"), "k")

    def sensor(self):
        return next(e for e in charger_entities(self.hass, self.entry, "sensor")
                    if e.translation_key == "charger_session_energy")

    async def restore(self, native_value, stored=True):
        """The Session energy sensor is added, with this last value in store."""
        sensor = self.sensor()

        async def last():
            return SimpleNamespace(native_value=native_value) if stored else None

        sensor.async_get_last_sensor_data = last
        sensor.async_on_remove = lambda _cb: None
        sensor.async_write_ha_state = lambda: None
        await sensor.async_added_to_hass()
        return sensor


def test_the_target_counts_down_with_the_measured_power(monkeypatch):
    home = _Home(monkeypatch)
    home.run(IDLE)
    home.run(PLUGGED)
    assert home.need == 10
    home.run(CHARGING, cycles=40)
    assert home.need == pytest.approx(6)
    home.run(CHARGING, cycles=70)
    assert home.need == 0
    assert home.manager.states["k"].reason == "target_reached"


def test_the_count_ends_with_the_car_not_on_a_blip(monkeypatch):
    home = _Home(monkeypatch)
    home.run(IDLE)
    home.run(CHARGING, cycles=40)
    home.run(IDLE, cycles=5, seconds=10)       # a Trydan says "Available" for seconds
    home.run(OFFLINE, cycles=1, seconds=5)
    home.run(PLUGGED, seconds=1)
    assert home.need == pytest.approx(6)
    home.run(IDLE, cycles=2, seconds=60)       # gone
    assert home.manager.session_energy_kwh("k") == 0
    home.run(CHARGING, cycles=20)
    assert home.need == pytest.approx(8)


def test_a_car_plugged_in_again_starts_from_zero(monkeypatch):
    """The cycles stood still while the first one left."""
    home = _Home(monkeypatch)
    home.run(IDLE)
    home.run(CHARGING, cycles=40)
    home.run(IDLE)
    home.run(PLUGGED, seconds=600)
    assert home.need == 10


def test_a_charger_offline_keeps_the_count(monkeypatch):
    home = _Home(monkeypatch)
    home.run(IDLE)
    home.run(CHARGING, cycles=40)
    home.run(OFFLINE, cycles=10)
    home.run(PLUGGED)
    assert home.need == pytest.approx(6)


@pytest.mark.parametrize("sensor_first", [True, False])
async def test_the_count_is_kept_after_a_restart(monkeypatch, sensor_first):
    home = _Home(monkeypatch)
    home.run(IDLE)
    home.run(CHARGING, cycles=40)
    last = home.sensor().native_value
    home.restart()
    if sensor_first:
        sensor = await home.restore(last)
        assert sensor.native_value == pytest.approx(4)  # before the first cycle too
        home.run(OFFLINE)                               # the charger's own integration loads later
        home.run(PLUGGED)
    else:
        home.run(PLUGGED, cycles=2, seconds=2)
        assert home.need == 10
        await home.restore(last)
    assert home.need == pytest.approx(6)
    home.run(CHARGING, cycles=10)
    assert home.need == pytest.approx(5)


async def test_the_plan_is_rebuilt_when_the_count_comes_late(monkeypatch):
    home = _Home(monkeypatch, mode=ev.MODE_CHEAP)
    planned = []
    monkeypatch.setattr(home.manager, "replan", lambda *_: planned.append(home.need))
    home.run(PLUGGED, cycles=2, seconds=2)
    await home.restore(4.0)
    home.run(PLUGGED, cycles=2, seconds=2)
    assert planned == [10, pytest.approx(6)]


async def test_a_car_that_left_while_home_assistant_was_off(monkeypatch):
    home = _Home(monkeypatch)
    await home.restore(4.0)
    home.run(IDLE, cycles=3, seconds=30)
    home.run(PLUGGED)
    assert home.need == 10


async def test_a_sensor_with_no_last_value_restores_nothing(monkeypatch):
    home = _Home(monkeypatch)
    await home.restore(None)                # it was unknown
    await home.restore(None, stored=False)  # or from before it was stored
    home.run(PLUGGED)
    assert home.manager.session_energy_kwh("k") is None and home.need == 10


def test_the_chargers_own_reading_wins(monkeypatch):
    home = _Home(monkeypatch, caps=ChargerCapabilities(has_session_energy=True))
    home.run(IDLE)
    home.run(replace(CHARGING, session_energy_kwh=3.0), cycles=40)
    assert home.need == 7 and home.sensor().native_value == 3.0
    # With no reading for now it is unknown, as before: never a mix of the two.
    home.run(CHARGING)
    assert home.need == 10 and home.sensor().native_value is None


def test_no_measured_power_no_count(monkeypatch):
    home = _Home(monkeypatch)
    home.run(ChargerTelemetry(status=STATUS_IDLE))
    home.run(ChargerTelemetry(status=STATUS_CHARGING), cycles=40)
    assert home.need == 10 and home.sensor().native_value is None


async def test_a_charger_that_never_says_no_car_has_no_count(monkeypatch):
    """A car is always assumed, so the count would never end and a reached
    target would stop every later charge."""
    home = _Home(monkeypatch)
    home.run(PLUGGED)
    home.run(CHARGING, cycles=200)
    assert home.need == 10 and home.sensor().native_value is None
    # The status sensor was taken out of the setup: nor does an old count go on.
    home = _Home(monkeypatch, caps=ChargerCapabilities(reports_presence=False))
    await home.restore(10.0)
    home.run(PLUGGED)
    assert home.need == 10 and home.sensor().native_value is None


def test_only_a_status_sensor_says_whether_there_is_a_car():
    from custom_components.omnibattery.chargers.entity_driver import EntityChargerDriver

    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None))
    cfg = {"current_entity": "number.i", "power_sensor": "sensor.p"}
    assert not EntityChargerDriver(hass, cfg).capabilities().reports_presence
    cfg["status_sensor"] = "sensor.s"
    assert EntityChargerDriver(hass, cfg).capabilities().reports_presence


def test_sensor_and_diagnostics_show_the_same_count(monkeypatch):
    home = _Home(monkeypatch)
    assert home.sensor().native_value is None
    home.run(IDLE)
    assert home.sensor().native_value == 0
    home.run(CHARGING, cycles=40)
    assert home.sensor().native_value == pytest.approx(4)
    info = _ev_chargers_info(home.controller)["k"]
    assert info["telemetry"]["session_energy_kwh"] == pytest.approx(4)
