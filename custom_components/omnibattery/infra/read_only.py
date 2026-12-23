"""The read-only choice of a battery: storing it and cleaning up after it."""
from __future__ import annotations

from homeassistant.helpers import device_registry as dr, entity_registry as er

from ..const import CONF_BATTERY_READ_ONLY, DOMAIN
from ..drivers.base import has_observed_and_commanded, is_read_only
from .device_lookup import get_entry_device
from .entity_naming import SYSTEM_UNIQUE_ID_PREFIX
from .lifecycle import clear_reload_pending, mark_reload_pending

_CONTROL_DOMAINS = ("number", "select", "switch", "button")
PRIORITY_SELECT_UNIQUE_ID = f"{SYSTEM_UNIQUE_ID_PREFIX}observed_charge_priority"


def read_only_switch_unique_id(coordinator) -> str:
    """The one control a read-only battery keeps: the way back."""
    return f"{coordinator.device_key}_battery_read_only"


def set_read_only(hass, entry, coordinator, read_only: bool) -> None:
    """Store the choice on the battery and reload the entry so it applies.

    The mark decides which entities exist and what setup and unload write, so
    it takes effect through a reload, as from the options flow.
    """
    mark_reload_pending(hass, entry.entry_id)
    try:
        coordinator.persist_battery_config(CONF_BATTERY_READ_ONLY, read_only)
    except BaseException:
        clear_reload_pending(hass, entry.entry_id)
        raise

    async def _reload() -> None:
        try:
            await hass.config_entries.async_reload(entry.entry_id)
        finally:
            clear_reload_pending(hass, entry.entry_id)

    # Its own task: the reload removes the entity whose service call asked for it.
    hass.async_create_task(_reload(), f"{DOMAIN} read-only reload")


def remove_read_only_controls(hass, entry, coordinators) -> list[str]:
    """Drop what is left from when a read-only battery was commanded.

    Its controls (all but the read-only switch itself), and the hysteresis
    readout of a charge command it no longer receives. Runs at setup, before
    the platforms: none of them creates these for such a battery, so whatever
    the registry still holds would stay "unavailable". Returns the removed
    entity ids.
    """
    devices = dr.async_get(hass)
    registry = er.async_get(hass)
    removed = []
    for coordinator in coordinators:
        if not is_read_only(coordinator):
            continue
        device = get_entry_device(devices, (DOMAIN, coordinator.device_key), entry.entry_id)
        if device is None:
            continue
        hysteresis = f"{coordinator.device_key}_charge_hysteresis_active"
        removed += [
            entity.entity_id
            for entity in er.async_entries_for_device(
                registry, device.id, include_disabled_entities=True
            )
            if entity.config_entry_id == entry.entry_id
            and entity.unique_id != read_only_switch_unique_id(coordinator)
            and (entity.domain in _CONTROL_DOMAINS or entity.unique_id == hysteresis)
        ]
    for entity_id in removed:
        registry.async_remove(entity_id)
    return removed


def remove_unused_priority_select(hass, coordinators) -> list[str]:
    """Drop the charge-priority select once the fleet has only one side again.

    The select platform stops creating it (a read-only battery back under
    command, an observed one removed) and the registry would keep it,
    "unavailable". Its value lives in the config entry and returns with it.
    """
    if has_observed_and_commanded(coordinators):
        return []
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("select", DOMAIN, PRIORITY_SELECT_UNIQUE_ID)
    if entity_id is None:
        return []
    registry.async_remove(entity_id)
    return [entity_id]
