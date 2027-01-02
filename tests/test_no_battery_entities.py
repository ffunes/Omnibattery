"""Entities of a home without batteries (plan uso-sin-baterias-ocpp, cut 3).

The real setup of every platform with an empty battery list: only what talks
about the grid, the house, the sun, the prices, the phases or the car is
created, and home consumption works from the meter alone.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omnibattery.no_battery import entities_for, kept_without_batteries
from tests.charger_sim import SimCharger
from tests.real_hass import (  # noqa: F401  (fixture used by name)
    DOMAIN,
    GRID,
    LOGGER,
    integration_problems,
    real_hass,
)
from tests.test_no_battery_acceptance import CHARGER, KEY

SOLAR = "sensor.solar_power"
# Everything a battery owner may have configured, left behind in the entry.
RICH = {
    "consumption_sensor": GRID, "solar_production_sensor": SOLAR,
    "max_contracted_power": 5000, "num_batteries": 0, "batteries": [],
    "enable_predictive_charging": True, "predictive_charging_mode": "dynamic_pricing",
    "price_integration_type": "fixed_tariff", "fixed_tariff_base_price": 0.20,
    "fixed_tariff_slots": [{"start_time": "00:00:00", "end_time": "08:00:00", "price": 0.08}],
    "no_discharge_time_slots": [
        {"start_time": "10:00:00", "end_time": "12:00:00", "days": ["mon"], "enabled": True}
    ],
    "excluded_devices": [
        {"power_sensor": "sensor.heater_power", "included_in_consumption": True,
         "allow_solar_surplus": True},
        {"power_sensor": "sensor.pool_power", "included_in_consumption": False},
    ],
    "chargers": [dict(CHARGER)],
    # every optional part of the first screens, and every feature key present
    "solar_forecast_sensor": "sensor.forecast_day",
    "solar_forecast_remaining_sensor": "sensor.forecast_remaining",
    "offgrid_power_sensor": "sensor.offgrid_power", "offgrid_mode_enabled": False,
    "three_phase_enabled": True,
    "phase_1_current_sensor": "sensor.l1", "phase_2_current_sensor": "sensor.l2",
    "phase_3_current_sensor": "sensor.l3",
    "phase_1_fuse_size": 25, "phase_2_fuse_size": 25, "phase_3_fuse_size": 25,
    "export_price_integration_type": "fixed_tariff",
    "enable_weekly_full_charge": True, "enable_charge_delay": True,
    "capacity_protection_enabled": True, "enable_hourly_balance": True,
    "enable_temp_charge_limit": True, "high_price_discharge_enabled": True,
    "high_price_surplus_export_enabled": True, "surplus_price_hold_enabled": True,
    "enable_system_power_limits": True, "negative_price_charging_enabled": True,
    "dp_price_discharge_control": True, "vacation_mode_enabled": False,
    "manual_mode_enabled": False, "no_pd_mode_enabled": False,
}
PREFIX = "marstek_venus_system_"
CHARGER_PREFIX = f"omnibattery_charger_{KEY}_"


async def _setup(hass, data: dict) -> MockConfigEntry:
    hass.states.async_set(SOLAR, "0", {"unit_of_measurement": "W"})
    for phase in ("sensor.l1", "sensor.l2", "sensor.l3"):
        hass.states.async_set(phase, "4", {"unit_of_measurement": "A"})
    entry = MockConfigEntry(domain=DOMAIN, title="Omnibattery", version=22, data=data)
    entry.add_to_hass(hass)
    with patch(
        f"{LOGGER}.chargers.setup.async_build_charger_drivers",
        return_value={KEY: SimCharger()} if data.get("chargers") else {},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _by_platform(hass, entry) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        out.setdefault(item.domain, set()).add(item.unique_id)
    return out


async def test_every_platform_with_an_empty_battery_list(real_hass, caplog):
    caplog.set_level(logging.DEBUG)
    entry = await _setup(real_hass, RICH)

    created = _by_platform(real_hass, entry)
    system = {
        platform: {uid[len(PREFIX):] for uid in ids if uid.startswith(PREFIX)}
        for platform, ids in created.items()
    }
    charger = {
        platform: {uid[len(CHARGER_PREFIX):] for uid in ids if uid.startswith(CHARGER_PREFIX)}
        for platform, ids in created.items()
    }
    # No button at all: the only one re-evaluates the battery's plan.
    assert set(created) == {"binary_sensor", "datetime", "number", "select", "sensor", "switch"}
    assert system == {
        "binary_sensor": set(), "datetime": set(), "select": set(),
        "number": {"exclusion_pct_0", "exclusion_pct_1", "max_contracted_power"},
        "sensor": {
            "home_consumption", "daily_home_energy", "daily_ev_charger_energy",
            "daily_grid_import_energy",
            "daily_grid_export_energy", "daily_solar_energy", "daily_cost",
            "daily_cost_without_solar", "daily_solar_savings", "total_solar_savings",
            "three_phase_protection_status", "daily_operation_timeline",
            "consumption_profile_capture", "expected_home_consumption_profile",
            "excluded_device_status_0", "excluded_device_status_1",
        },
        "switch": {
            "excluded_device_enabled_0", "excluded_device_enabled_1",
            "grid_import_window_15min", "notify_ev_plan", "three_phase_protection",
        },
    }
    assert charger == {
        "binary_sensor": {"fault", "online", "vehicle_plugged"},
        "datetime": {"next_departure"},
        "number": {"limit_a", "target_kwh"},
        "select": {"mode"},
        "sensor": {
            "control_status", "current", "effective_limit", "power", "session_energy", "status",
        },
        "switch": {"control_enabled", "guarantee_departure", "keep_on_after_target"},
    }
    # Nothing else: every id is one of the two families above.
    assert sum(len(ids) for ids in created.values()) == sum(
        len(ids) for group in (system, charger) for ids in group.values()
    )

    # Each of them works: it wrote a state, also after a poll, and nothing
    # raised on the way (Home Assistant logs an entity's failure itself).
    for platform in entity_platform.async_get_platforms(real_hass, DOMAIN):
        for entity in list(platform.entities.values()):
            if entity.should_poll:
                await entity.async_update_ha_state(force_refresh=True)
    await real_hass.async_block_till_done()
    registry = er.async_get(real_hass)
    stateless = [
        item.entity_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        if not item.disabled and real_hass.states.get(item.entity_id) is None
    ]
    assert stateless == []
    problems = integration_problems(caplog)
    assert not problems, " | ".join(problems)


async def test_home_consumption_follows_the_meter(real_hass):
    hass = real_hass
    await _setup(hass, {**RICH, "chargers": []})

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{PREFIX}home_consumption"
    )

    def home() -> str:
        return hass.states.get(entity_id).state

    # Grid + sun, with no battery refresh to wait for.
    hass.states.async_set(GRID, "1500", {"unit_of_measurement": "W"})
    await hass.async_block_till_done()
    assert float(home()) == 1500
    hass.states.async_set(SOLAR, "700", {"unit_of_measurement": "W"})
    await hass.async_block_till_done()
    assert float(home()) == 2200
    hass.states.async_set(GRID, "-300", {"unit_of_measurement": "W"})
    await hass.async_block_till_done()
    assert float(home()) == 400


@pytest.mark.parametrize("device, exists", [
    ({"power_sensor": "sensor.car_power", "is_ev_charger": True}, True),
    ({"power_sensor": "sensor.car_power"}, False),
    ({"power_sensor": "sensor.car_state", "is_ev_charger": True,
      "ev_charger_no_telemetry": True}, False),
])
async def test_the_car_energy_needs_a_charger_with_a_power_reading(real_hass, device, exists):
    """#688: created for a marked excluded device too, and fed by the control cycle."""
    hass = real_hass
    hass.states.async_set("sensor.car_power", "7000", {"unit_of_measurement": "W"})
    entry = await _setup(hass, {**RICH, "chargers": [], "excluded_devices": [device]})

    assert (f"{PREFIX}daily_ev_charger_energy" in _by_platform(hass, entry)["sensor"]) is exists
    controller = hass.data[DOMAIN][entry.entry_id]["controller"]
    hass.states.async_set(GRID, "1500", {"unit_of_measurement": "W"})
    await controller.async_update_charge_discharge(dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ("sensor.car_power" in controller._consumption_tracker._daily_ev_last) is exists


def test_with_batteries_every_entity_is_added():
    """Who has batteries notices nothing: the list goes through untouched."""
    entities = [SimpleNamespace(unique_id="192.0.2.10_502_battery_soc"),
                SimpleNamespace(unique_id=f"{PREFIX}manual_mode")]

    assert entities_for({"batteries": [{"name": "Venus"}]}, entities) is entities
    assert entities_for({}, entities) is entities  # a stub with no list is not "no batteries"
    assert entities_for({"batteries": []}, entities) == []


def test_what_is_kept_is_matched_by_whole_key():
    assert kept_without_batteries(f"{PREFIX}home_consumption")
    assert kept_without_batteries(f"{PREFIX}excluded_device_enabled_3")
    assert not kept_without_batteries(f"{PREFIX}solar_surplus_3")  # battery behaviour around it
    assert not kept_without_batteries(f"{PREFIX}home_consumption_extra")
    assert not kept_without_batteries("192.0.2.10_502_battery_soc")
    assert kept_without_batteries("omnibattery_charger_wallbox_mode")
    assert not kept_without_batteries("omnibattery_charger_wallbox_priority")
    assert not kept_without_batteries(None)
