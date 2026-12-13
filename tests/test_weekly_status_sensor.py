"""Weekly Full Charge status sensor: present whatever the switch said at setup.

The switch and the day select are created always and turn the feature on and
off live. The status sensor was created only when the feature was on at setup,
so turning it on afterwards left it missing until a reload.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.omnibattery import sensor as sensor_platform
from custom_components.omnibattery.const import DOMAIN
from custom_components.omnibattery.sensor import WeeklyFullChargeSensor


async def _sensors_for(controller, monkeypatch):
    monkeypatch.setattr(
        sensor_platform, "_remove_obsolete_solar_entities", lambda *args: None
    )
    entry = SimpleNamespace(entry_id="e", data={}, options={})
    hass = MagicMock()
    hass.data = {DOMAIN: {"e": {"coordinators": [], "controller": controller}}}
    added: list = []
    await sensor_platform.async_setup_entry(hass, entry, added.extend)
    return added


@pytest.mark.parametrize("enabled", [False, True])
async def test_the_status_sensor_exists_whether_the_feature_was_on_or_off(
    enabled, monkeypatch
):
    controller = MagicMock()
    controller.weekly_full_charge_enabled = enabled
    controller._weekly_charge_status = {"state": "Idle" if enabled else "Disabled"}

    sensors = await _sensors_for(controller, monkeypatch)

    weekly = [s for s in sensors if isinstance(s, WeeklyFullChargeSensor)]
    assert len(weekly) == 1
    assert weekly[0].unique_id.endswith("weekly_full_charge_status")


def _sensor(enabled: bool, state: str) -> WeeklyFullChargeSensor:
    controller = SimpleNamespace(
        weekly_full_charge_enabled=enabled,
        _weekly_charge_status={"state": state},
    )
    sensor = WeeklyFullChargeSensor.__new__(WeeklyFullChargeSensor)
    sensor._controller = controller
    return sensor


@pytest.mark.parametrize(
    ("enabled", "stored", "shown"),
    [
        # Turned off live: the stored state is whatever the last run left.
        (False, "Idle", "disabled"),
        (False, "Complete", "disabled"),
        (False, "Skipped", "disabled"),
        (False, "Disabled", "disabled"),
        # A Force Full Charge runs through the same manager while it is off.
        (False, "Charging to 100%", "charging"),
        # Turned on live after a setup with it off: "Disabled" is stale.
        (True, "Disabled", "idle"),
        (True, "Idle", "idle"),
        (True, "Charging to 100%", "charging"),
        (True, "Complete", "complete"),
        (True, "Skipped", "skipped"),
    ],
)
def test_the_switch_decides_whether_it_reads_disabled(enabled, stored, shown):
    assert _sensor(enabled, stored).native_value == shown


def test_turning_it_on_and_off_live_follows_the_switch():
    sensor = _sensor(False, "Disabled")
    assert sensor.native_value == "disabled"

    sensor._controller.weekly_full_charge_enabled = True
    assert sensor.native_value == "idle"

    sensor._controller._weekly_charge_status["state"] = "Complete"
    sensor._controller.weekly_full_charge_enabled = False
    assert sensor.native_value == "disabled"
