"""Running with no batteries: the meter, the prices and the car's charger.

Every condition reads the configured battery list, never whether the
batteries answer: a battery that is switched off is still a battery.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_CAPACITY_PROTECTION_ENABLED,
    CONF_DELAY_SOC_SETPOINT_ENABLED,
    CONF_ENABLE_CHARGE_DELAY,
    CONF_ENABLE_HOURLY_BALANCE,
    CONF_ENABLE_PREDICTIVE_CHARGING,
    CONF_ENABLE_WEEKLY_FULL_CHARGE,
    CONF_ENABLE_WEEKLY_FULL_CHARGE_DELAY,
    CONF_MANUAL_MODE_ENABLED,
    CONF_MAX_PRICE_THRESHOLD,
    CONF_MAX_PRICE_THRESHOLD_ENABLED,
    CONF_NO_PD_MODE_ENABLED,
    CONF_OFFGRID_GRID_FORMER,
    CONF_OFFGRID_MODE_ENABLED,
    CONF_PREDICTIVE_CHARGING_MODE,
    CONF_PRIMARY_BATTERY,
    CONF_VACATION_MODE_ENABLED,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PREDICTIVE_MODE_TIME_SLOT,
)
from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

_CHARGER_UNIQUE_ID_PREFIX = "omnibattery_charger_"

# System entities that say something without a battery: the grid, the house,
# the sun, the prices, the phases and the car. Everything else describes or
# commands a battery.
_KEPT_SYSTEM = frozenset({
    "home_consumption",
    "daily_home_energy",
    "daily_ev_charger_energy",
    "daily_grid_import_energy",
    "daily_grid_export_energy",
    "daily_solar_energy",
    "daily_cost",
    "daily_cost_without_solar",
    "daily_solar_savings",
    "total_solar_savings",
    "three_phase_protection_status",
    "three_phase_protection",
    "daily_operation_timeline",  # draws the car's plan and its energy
    "consumption_profile_capture",
    "expected_home_consumption_profile",
    "max_contracted_power",  # the car's import limit
    "grid_import_window_15min",
    "notify_ev_plan",
})
# Per excluded device (index at the end): the device itself, not what a
# battery does around it.
_KEPT_PER_DEVICE = ("excluded_device_enabled_", "exclusion_pct_", "excluded_device_status_")
# The charger's controls that only place the car against a battery.
_CHARGER_BATTERY_CONTROLS = (
    "_priority", "_battery_until_pct", "_home_reserve_soc", "_battery_supply",
)


def has_batteries(data: Mapping[str, Any]) -> bool:
    """Whether the entry has a battery configured.

    "No batteries" is only an entry saved with an empty list; a missing key
    says nothing (setup itself requires it).
    """
    return data.get("batteries") != []


def kept_without_batteries(unique_id: str | None) -> bool:
    """Whether an entity of this integration exists in a home without batteries."""
    unique_id = unique_id or ""
    if unique_id.startswith(_CHARGER_UNIQUE_ID_PREFIX):
        return not unique_id.endswith(_CHARGER_BATTERY_CONTROLS)
    if not unique_id.startswith(SYSTEM_UNIQUE_ID_PREFIX):
        return False
    key = unique_id[len(SYSTEM_UNIQUE_ID_PREFIX):]
    return key in _KEPT_SYSTEM or (
        key.startswith(_KEPT_PER_DEVICE) and key.rsplit("_", 1)[-1].isdigit()
    )


def entities_for(data: Mapping[str, Any], entities: list) -> list:
    """The entities a platform adds: all of them, unless there are no batteries."""
    if has_batteries(data):
        return entities
    return [entity for entity in entities if kept_without_batteries(entity.unique_id)]


def remove_battery_entities(hass, entry) -> list[str]:
    """Drop from the registry what a home without batteries does not have.

    Runs at setup, so removing the last battery leaves nothing "unavailable"
    behind whichever way it was removed. Returns the removed entity ids.
    """
    if has_batteries(entry.data):
        return []
    registry = er.async_get(hass)
    removed = [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        if not kept_without_batteries(entity.unique_id)
    ]
    for entity_id in removed:
        registry.async_remove(entity_id)
    return removed


def settings_without_batteries(data: Mapping[str, Any]) -> dict[str, Any]:
    """What to switch off when the last battery goes.

    Only settings that still act on an empty fleet, and whose switch is gone
    with the batteries. Someone who adds a battery again turns them back on.
    """
    off: dict[str, Any] = {
        # the cycle returns before anything else while it is on
        CONF_MANUAL_MODE_ENABLED: False,
        # its command delay would hold back every cycle the meter starts
        CONF_NO_PD_MODE_ENABLED: False,
        # "no grid": the import would stop counting
        CONF_OFFGRID_MODE_ENABLED: False,
        CONF_OFFGRID_GRID_FORMER: None,
        CONF_PRIMARY_BATTERY: "",
        # on its day the car's surplus goes "battery first"
        CONF_ENABLE_WEEKLY_FULL_CHARGE: False,
        CONF_ENABLE_WEEKLY_FULL_CHARGE_DELAY: False,
        CONF_ENABLE_CHARGE_DELAY: False,
        CONF_DELAY_SOC_SETPOINT_ENABLED: False,
        # while it shaves a peak the car is told the battery is busy
        CONF_CAPACITY_PROTECTION_ENABLED: False,
        CONF_ENABLE_HOURLY_BALANCE: False,
        # would pause the learning of the house's consumption for ever
        CONF_VACATION_MODE_ENABLED: False,
    }
    # Feature keys are presence-gated: never add one the entry did not have.
    off = {key: value for key, value in off.items() if key in data}
    if data.get(CONF_MAX_PRICE_THRESHOLD) is not None:
        # a ceiling set by hand would cap what the car may pay, unseen
        off[CONF_MAX_PRICE_THRESHOLD_ENABLED] = False
    if (
        data.get(CONF_ENABLE_PREDICTIVE_CHARGING)
        and data.get(CONF_PREDICTIVE_CHARGING_MODE) != PREDICTIVE_MODE_DYNAMIC_PRICING
    ):
        # Time Slot and Real-Time Price are ways to charge a battery; only
        # Dynamic Pricing gives the car its price slots.
        off.update({
            CONF_ENABLE_PREDICTIVE_CHARGING: False,
            CONF_PREDICTIVE_CHARGING_MODE: PREDICTIVE_MODE_TIME_SLOT,
            "charging_time_slot": None,
        })
    return off
