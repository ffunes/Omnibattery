"""Registry cleanup for a battery the user switched to read-only."""
from __future__ import annotations

from homeassistant.helpers import device_registry as dr, entity_registry as er

from ..const import DOMAIN
from ..drivers.base import is_read_only

_CONTROL_DOMAINS = ("number", "select", "switch", "button")


def remove_read_only_controls(hass, entry, coordinators) -> list[str]:
    """Drop what is left from when a read-only battery was commanded.

    Its controls, and the hysteresis readout of a charge command it no longer
    receives. Runs at setup, before the platforms: none of them creates these
    for such a battery, so whatever the registry still holds would stay
    "unavailable". Returns the removed entity ids.
    """
    devices = dr.async_get(hass)
    registry = er.async_get(hass)
    removed = []
    for coordinator in coordinators:
        if not is_read_only(coordinator):
            continue
        device = devices.async_get_device(
            identifiers={(DOMAIN, coordinator.device_key)}
        )
        if device is None:
            continue
        hysteresis = f"{coordinator.device_key}_charge_hysteresis_active"
        removed += [
            entity.entity_id
            for entity in er.async_entries_for_device(
                registry, device.id, include_disabled_entities=True
            )
            if entity.config_entry_id == entry.entry_id
            and (entity.domain in _CONTROL_DOMAINS or entity.unique_id == hysteresis)
        ]
    for entity_id in removed:
        registry.async_remove(entity_id)
    return removed
