"""Setup wizard and Options with zero batteries (plan uso-sin-baterias-ocpp, cut 1).

The real flows on a real Home Assistant; the integration's own setup is
patched out here (tests/test_no_battery_acceptance.py runs the real one).
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omnibattery.no_battery import settings_without_batteries
from tests.flow_harness import CASES, ENTRY_VERSION, Probes, drive
from tests.real_hass import DOMAIN, GRID, real_hass  # noqa: F401  (fixture used by name)

SYSTEM = {"consumption_sensor": GRID, "max_contracted_power": 5000}
FIXED_TARIFF = {
    "start_time": "00:00:00", "end_time": "08:00:00", "price": 0.08,
    "fixed_tariff_base_price": 0.20,
}
BATTERY = dict(CASES["marstek"].existing)


@pytest.fixture
def flow_hass(real_hass, monkeypatch):  # noqa: F811
    """The real flows with every battery probe scripted and no integration setup."""
    Probes().install(monkeypatch)
    with patch("custom_components.omnibattery.async_setup_entry", return_value=True), patch(
        "custom_components.omnibattery.async_unload_entry", return_value=True
    ):
        yield real_hass


def _entry(hass, batteries: list[dict], **extra) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title="Omnibattery", version=ENTRY_VERSION,
        data={**SYSTEM, "num_batteries": len(batteries), "batteries": batteries, **extra},
    )
    entry.add_to_hass(hass)
    return entry


async def _install(hass, inputs: dict):
    manager = hass.config_entries.flow
    result = await manager.async_init(DOMAIN, context={"source": SOURCE_USER})
    result, steps = await drive(hass, manager, result, {
        "user": dict(SYSTEM), "batteries": {"num_batteries": 0}, **inputs,
    })
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    return result, steps


async def _options(hass, entry, inputs: dict, **kwargs):
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    result, steps = await drive(hass, manager, result, inputs, **kwargs)
    await hass.async_block_till_done()
    return result, steps


# ------------------------------------------------------------------ install


async def test_install_with_zero_batteries_and_a_fixed_tariff(flow_hass):
    hass = flow_hass
    result, steps = await _install(hass, {
        "prices": {"configure_prices": True},
        "dynamic_pricing_config": {"price_integration_type": "fixed_tariff"},
        "fixed_tariff_config": FIXED_TARIFF,
    })

    # Three screens of its own, then the provider's.
    assert steps == ["user", "batteries", "prices", "dynamic_pricing_config", "fixed_tariff_config"]
    data = result["data"]
    assert data["batteries"] == [] and data["num_batteries"] == 0
    assert data["enable_predictive_charging"] is True
    assert data["predictive_charging_mode"] == "dynamic_pricing"
    assert data["price_integration_type"] == "fixed_tariff"
    assert data["fixed_tariff_base_price"] == 0.20
    # The closing dialog sends the user on to the charger.
    assert result["description"] == "no_batteries"


async def test_install_with_zero_batteries_and_no_prices(flow_hass):
    hass = flow_hass
    result, steps = await _install(hass, {"prices": {"configure_prices": False}})

    assert steps == ["user", "batteries", "prices"]
    data = result["data"]
    assert data["batteries"] == []
    assert data["enable_predictive_charging"] is False
    assert data["no_discharge_time_slots"] == [] and data["excluded_devices"] == []


async def test_install_with_a_battery_is_not_sent_to_the_charger(flow_hass):
    """Who has batteries notices nothing: the same screens, the plain closing dialog."""
    hass = flow_hass
    case = CASES["marstek"]
    manager = hass.config_entries.flow
    result = await manager.async_init(DOMAIN, context={"source": SOURCE_USER})
    result, steps = await drive(hass, manager, result, {
        "user": dict(SYSTEM), "batteries": {"num_batteries": 1},
        "battery_brand": {"brand": "marstek"}, case.connection_step: case.add_input,
    })

    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    assert "prices" not in steps and "time_slots" in steps and "predictive_charging" in steps
    assert result["description"] is None
    assert len(result["data"]["batteries"]) == 1


# ------------------------------------------------------------------ options


async def test_options_menu_without_batteries_offers_prices_instead(flow_hass):
    hass = flow_hass
    result = await hass.config_entries.options.async_init(_entry(hass, []).entry_id)

    assert result["menu_options"] == [
        "sensors", "batteries", "excluded_devices", "chargers", "prices",
    ]


async def test_options_menu_with_a_battery_is_unchanged(flow_hass):
    hass = flow_hass
    result = await hass.config_entries.options.async_init(_entry(hass, [BATTERY]).entry_id)

    assert result["menu_options"] == [
        "sensors", "batteries", "time_slots", "excluded_devices", "chargers",
        "predictive_charging",
    ]


async def test_options_one_to_zero_removes_the_battery_and_its_device(flow_hass):
    hass = flow_hass
    entry = _entry(
        hass, [BATTERY], primary_battery=BATTERY["name"], manual_mode_enabled=True,
        offgrid_power_sensor="sensor.backup", offgrid_mode_enabled=True,
        offgrid_grid_former="192.0.2.10_502",
    )
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "192.0.2.10_502")}
    )

    result, steps = await _options(
        hass, entry, {"init": "batteries", "batteries": "battery_count", "battery_count": {"num_batteries": 0}}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    assert steps == ["init", "batteries", "battery_count"]
    assert entry.data["batteries"] == [] and entry.data["num_batteries"] == 0
    assert entry.data["manual_mode_enabled"] is False
    assert entry.data["primary_battery"] == ""
    assert entry.data["offgrid_mode_enabled"] is False
    assert not entry.data.get("offgrid_grid_former")
    assert dr.async_get(hass).async_get(device.id) is None


async def test_options_zero_to_one_adds_a_battery(flow_hass):
    hass = flow_hass
    case = CASES["marstek"]
    entry = _entry(hass, [])

    count, _ = await _options(hass, entry, {"init": "batteries", "batteries": "battery_count"}, stop_at="battery_count")
    assert count["data_schema"]({})["num_batteries"] == 0  # the selector shows what there is

    result, steps = await drive(hass, hass.config_entries.options, count, {
        "battery_count": {"num_batteries": 1}, "battery_brand": {"brand": "marstek"},
        case.connection_step: case.add_input, "battery_limits": {},
    })
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    assert [b["name"] for b in entry.data["batteries"]] == ["Venus 1"]
    assert entry.data["num_batteries"] == 1


@pytest.mark.parametrize("answer,expected_mode", [(True, "dynamic_pricing"), (False, "time_slot")])
async def test_options_prices_without_batteries(flow_hass, answer, expected_mode):
    hass = flow_hass
    entry = _entry(hass, [])

    result, steps = await _options(hass, entry, {
        "init": "prices", "prices": {"configure_prices": answer},
        "dynamic_pricing_config": {"price_integration_type": "fixed_tariff"},
        "fixed_tariff_config": FIXED_TARIFF,
    })

    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    assert steps[:2] == ["init", "prices"]
    assert entry.data["enable_predictive_charging"] is answer
    assert entry.data["predictive_charging_mode"] == expected_mode


async def test_options_prices_shows_what_is_configured(flow_hass):
    """Ticked whenever the car gets prices, also from a source a battery left behind."""
    hass = flow_hass
    entry = _entry(
        hass, [], enable_predictive_charging=False, predictive_charging_mode="time_slot",
        price_integration_type="fixed_tariff",
    )

    form, _ = await _options(hass, entry, {"init": "prices"}, stop_at="prices")

    assert form["data_schema"]({})["configure_prices"] is True
    assert (await _options(hass, _entry(hass, []), {"init": "prices"}, stop_at="prices"))[0][
        "data_schema"
    ]({})["configure_prices"] is False


async def test_unticking_prices_leaves_the_car_without_a_source(flow_hass):
    hass = flow_hass
    entry = _entry(
        hass, [], enable_predictive_charging=True, predictive_charging_mode="dynamic_pricing",
        price_integration_type="fixed_tariff", price_sensor="sensor.old_price",
    )

    await _options(hass, entry, {"init": "prices", "prices": {"configure_prices": False}})

    assert entry.data["enable_predictive_charging"] is False
    assert entry.data["price_sensor"] is None
    assert entry.data["price_integration_type"] == "nordpool"  # the default: no sensor, no prices


# ------------------------------------------------------------------ reconfigure


async def test_reconfigure_without_batteries_aborts(flow_hass):
    hass = flow_hass
    entry = _entry(hass, [])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_batteries"


# ------------------------------------------------------------------ what is switched off


def test_settings_switched_off_with_the_last_battery():
    """Only what still acts on an empty fleet; an absent feature key is never added."""
    data = {
        "manual_mode_enabled": True, "no_pd_mode_enabled": True, "vacation_mode_enabled": True,
        "enable_weekly_full_charge": True, "enable_charge_delay": True,
        "capacity_protection_enabled": True, "enable_hourly_balance": True,
        "offgrid_mode_enabled": True, "offgrid_grid_former": "192.0.2.10_502",
        "primary_battery": "Venus", "max_price_threshold": 0.05,
        "enable_predictive_charging": True, "predictive_charging_mode": "realtime_price",
        "enable_temp_charge_limit": True,
    }

    off = settings_without_batteries(data)

    assert off == {
        "manual_mode_enabled": False, "no_pd_mode_enabled": False,
        "vacation_mode_enabled": False, "enable_weekly_full_charge": False,
        "enable_charge_delay": False, "capacity_protection_enabled": False,
        "enable_hourly_balance": False, "offgrid_mode_enabled": False,
        "offgrid_grid_former": None, "primary_battery": "",
        "max_price_threshold_enabled": False,
        "enable_predictive_charging": False, "predictive_charging_mode": "time_slot",
        "charging_time_slot": None,
    }


def test_dynamic_pricing_survives_the_last_battery():
    """It is where the car's price slots come from."""
    data = {"enable_predictive_charging": True, "predictive_charging_mode": "dynamic_pricing"}

    assert settings_without_batteries(data) == {}


# ------------------------------------------------------------------ texts


def test_every_new_text_exists_in_all_languages():
    import json
    from pathlib import Path

    base = Path("custom_components/omnibattery")
    files = [base / "strings.json", *sorted((base / "translations").glob("*.json"))]
    assert len(files) == 7
    for path in files:
        texts = json.loads(path.read_text(encoding="utf-8"))
        config, options = texts["config"], texts["options"]
        for flow in (config, options):
            step = flow["step"]["prices"]
            assert step["title"] and step["description"], path.name
            assert step["data"]["configure_prices"], path.name
            assert step["data_description"]["configure_prices"], path.name
        assert options["step"]["init"]["menu_options"]["prices"], path.name
        assert config["abort"]["no_batteries"], path.name
        assert config["create_entry"]["no_batteries"], path.name
        # the selector says what 0 means, on both screens that show it
        assert "0" in config["step"]["batteries"]["description"], path.name
        assert "0" in options["step"]["battery_count"]["description"], path.name
