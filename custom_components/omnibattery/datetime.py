"""Datetime platform: the managed charger's one-shot next departure."""
from __future__ import annotations

from .chargers.entities import charger_entities


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up the datetime platform."""
    async_add_entities(charger_entities(hass, entry, "datetime"))
