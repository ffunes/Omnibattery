"""Regression coverage for excluded-device control names (#187)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery.infra import entity_naming
from custom_components.omnibattery.infra.entity_naming import excluded_device_name


def _hass(states: dict) -> SimpleNamespace:
    return SimpleNamespace(states=SimpleNamespace(get=states.get))


def test_excluded_device_name_uses_home_assistant_friendly_name():
    state = SimpleNamespace(attributes={"friendly_name": "Wallbox garage"})

    assert excluded_device_name(
        _hass({"sensor.wallbox_power": state}),
        {"power_sensor": "sensor.wallbox_power"},
    ) == "Wallbox garage"


def test_excluded_device_name_falls_back_to_readable_entity_id():
    assert excluded_device_name(
        _hass({}),
        {"activity_sensor": "binary_sensor.ev_charging"},
    ) == "Ev Charging"


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        # What Home Assistant itself shows once the sensor has loaded.
        ({"name": "Wallbox garage"}, "Wallbox garage"),
        ({"original_name": "Power"}, "Trydan Power"),
        ({"original_name": None}, "Trydan"),
        ({"original_name": "Power", "has_entity_name": False}, "Power"),
        ({"original_name": None, "has_entity_name": False}, "Wallbox Power"),
    ],
)
def test_name_of_a_sensor_that_has_not_loaded_yet(monkeypatch, entry, expected):
    """At startup the source may load after Omnibattery: no state yet (D#636)."""
    entry = SimpleNamespace(**{
        "name": None, "original_name": None, "has_entity_name": True, "device_id": "d1",
    } | entry)
    device = SimpleNamespace(name_by_user=None, name="Trydan")
    monkeypatch.setattr(entity_naming.er, "async_get", lambda _hass: SimpleNamespace(
        async_get={"sensor.wallbox_power": entry}.get))
    monkeypatch.setattr(entity_naming.dr, "async_get", lambda _hass: SimpleNamespace(
        async_get={"d1": device}.get))

    assert excluded_device_name(
        _hass({}), {"power_sensor": "sensor.wallbox_power"}
    ) == expected
