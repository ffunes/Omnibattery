"""AlphaESS connection validation and power-limit defaults in the config flows."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery.config_flow import OptionsFlowHandler
from custom_components.omnibattery.drivers.alphaess_flow import (
    ALPHAESS_DEFAULT_POWER_W as _ALPHAESS_DEFAULT_POWER_W,
    ALPHAESS_MAX_POWER_W as _ALPHAESS_MAX_POWER_W,
    _alphaess_power_ceilings,
    _seed_power_defaults,
    _validate_alphaess_connection,
)
from custom_components.omnibattery.const import DOMAIN
from custom_components.omnibattery.drivers.alphaess import AlphaEssModbusDriver


def _hass_with_coordinator(coordinator) -> SimpleNamespace:
    return SimpleNamespace(data={DOMAIN: {"entry-1": {"coordinators": [coordinator]}}})


def _coordinator(**overrides) -> SimpleNamespace:
    values = {
        "brand": "alphaess",
        "host": "192.0.2.10",
        "port": 502,
        "slave_id": 85,
        "is_available": True,
        "data": {"max_charge_power": 2509, "max_discharge_power": 4191},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


async def test_active_matching_coordinator_avoids_second_modbus_client(monkeypatch):
    # The unit accepts a single Modbus TCP client: a probe would be refused.
    probe = AsyncMock()
    monkeypatch.setattr(AlphaEssModbusDriver, "probe", probe)

    result = await _validate_alphaess_connection(
        _hass_with_coordinator(_coordinator()), "entry-1", "192.0.2.10", 502, 85
    )

    assert result == (
        True,
        {"device_max_charge_power": 2509, "device_max_discharge_power": 4191},
    )
    probe.assert_not_awaited()


async def test_changed_endpoint_is_probed(monkeypatch):
    probe = AsyncMock(return_value=(True, {"device_max_charge_power": 3250}))
    monkeypatch.setattr(AlphaEssModbusDriver, "probe", probe)

    result = await _validate_alphaess_connection(
        _hass_with_coordinator(_coordinator()), "entry-1", "192.0.2.11", 502, 85
    )

    assert result == (True, {"device_max_charge_power": 3250})
    probe.assert_awaited_once_with("192.0.2.11", 502, 85)


async def test_unavailable_coordinator_is_probed(monkeypatch):
    probe = AsyncMock(return_value=(False, {}))
    monkeypatch.setattr(AlphaEssModbusDriver, "probe", probe)

    result = await _validate_alphaess_connection(
        _hass_with_coordinator(_coordinator(is_available=False)),
        "entry-1", "192.0.2.10", 502, 85,
    )

    assert result == (False, {})
    probe.assert_awaited_once_with("192.0.2.10", 502, 85)


async def test_other_brand_on_same_endpoint_is_not_reused(monkeypatch):
    probe = AsyncMock(return_value=(True, {}))
    monkeypatch.setattr(AlphaEssModbusDriver, "probe", probe)

    result = await _validate_alphaess_connection(
        _hass_with_coordinator(_coordinator(brand="anker")),
        "entry-1", "192.0.2.10", 502, 85,
    )

    assert result == (True, {})
    probe.assert_awaited_once_with("192.0.2.10", 502, 85)


def test_power_ceilings_ignore_soc_dependent_bms_limits():
    # BMS limits move with SOC; they must not become the slider bounds.
    data = {"device_max_charge_power": 2509, "device_max_discharge_power": 4191}
    assert _alphaess_power_ceilings(data) == (_ALPHAESS_MAX_POWER_W, _ALPHAESS_MAX_POWER_W)
    assert _alphaess_power_ceilings({}) == (_ALPHAESS_MAX_POWER_W, _ALPHAESS_MAX_POWER_W)


def test_default_power_limit_is_within_ceiling():
    assert 100 <= _ALPHAESS_DEFAULT_POWER_W <= _ALPHAESS_MAX_POWER_W
    assert _ALPHAESS_DEFAULT_POWER_W == 2000


def test_new_battery_starts_at_the_default_limit():
    data = {}
    _seed_power_defaults(data, None)
    assert data == {"max_charge_power": 2000, "max_discharge_power": 2000}


def test_stored_battery_keeps_its_own_limits():
    data = {}
    _seed_power_defaults(
        data, {"brand": "alphaess", "max_charge_power": 1500, "max_discharge_power": 1800}
    )
    assert data == {}


async def _limits_form(stored):
    """Connection step, then the limits form, as the options flow runs them."""
    entry = SimpleNamespace(
        entry_id="entry-1", data={"num_batteries": 1, "batteries": stored}, options={}
    )
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        data={}, config_entries=SimpleNamespace(async_get_known_entry=lambda _: entry)
    )
    flow.handler = entry.entry_id
    flow.config_data = {"num_batteries": 1}
    flow._current_battery_data = {"brand": "alphaess"}
    form = await flow.async_step_battery_connection_alphaess(
        {"name": "T10", "host": "192.0.2.10", "port": 502, "slave_id": 85}
    )
    assert form["step_id"] == "battery_limits"
    return {
        marker.schema: (marker.default(), selector.config["max"])
        for marker, selector in form["data_schema"].schema.items()
        if marker.schema in ("max_charge_power", "max_discharge_power")
    }


@pytest.mark.parametrize("stored, limit_w", [
    ([], 2000),
    ([{"brand": "alphaess", "max_charge_power": 1500, "max_discharge_power": 1500}], 1500),
    ([{"brand": "alphaess", "max_charge_power": 2000, "max_discharge_power": 2000,
       "user_max_charge_power": 5000, "user_max_discharge_power": 5000}], 5000),
    # An AlphaESS that takes the place of a bigger battery is a new battery.
    ([{"brand": "huawei", "max_charge_power": 10000, "max_discharge_power": 10000}], 2000),
    ([{"brand": "anker", "max_charge_power": 14000, "max_discharge_power": 14000,
       "user_max_charge_power": 10000, "user_max_discharge_power": 10000}], 2000),
])
async def test_limits_form_goes_to_20_kw_and_raises_nobody(monkeypatch, stored, limit_w):
    """#1092: the slider is longer; what it shows is the default or the saved limit."""
    caps = {"device_max_charge_power": 9900, "device_max_discharge_power": 10400}
    monkeypatch.setattr(AlphaEssModbusDriver, "probe", AsyncMock(return_value=(True, caps)))

    assert await _limits_form(stored) == {
        "max_charge_power": (limit_w, 20000), "max_discharge_power": (limit_w, 20000),
    }
