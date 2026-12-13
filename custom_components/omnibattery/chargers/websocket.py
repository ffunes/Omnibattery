"""WebSocket API for live EV charger scheduled-slots updates."""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ..const import DOMAIN
from .flow import validate_charger_slots

WS_SET_CHARGER_SLOTS = "omnibattery/set_charger_slots"

_ERROR_MESSAGES = {
    "charger_not_found": "EV charger not found.",
    "incomplete_window": "Start and end times must be valid and different.",
    "overlapping_slots": "Time slot overlaps with an existing slot.",
    "charger_too_many_slots": "Too many scheduled slots.",
    "charger_limits_invalid": "Charger current limits are invalid.",
    "charger_slot_days_required": "Select at least one weekday.",
    "charger_slot_mode_invalid": "Invalid charging mode for scheduled slot.",
    "charger_slot_limit_invalid": "Current limit must stay within the charger limits.",
}


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SET_CHARGER_SLOTS,
        vol.Required("charger_key"): str,
        vol.Required("time_slots"): list,
    }
)
@callback
def ws_set_charger_slots(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Validate and persist weekly ``time_slots`` for a managed charger."""
    charger_key = msg["charger_key"]
    target_entry = None
    target_charger = None
    for entry in hass.config_entries.async_entries(DOMAIN):
        for charger in entry.data.get("chargers", []):
            if charger.get("charger_key") == charger_key:
                target_entry = entry
                target_charger = charger
                break
        if target_entry is not None:
            break

    if target_entry is None or target_charger is None:
        connection.send_error(
            msg["id"], "charger_not_found", _ERROR_MESSAGES["charger_not_found"]
        )
        return

    normalized, error = validate_charger_slots(msg["time_slots"], target_charger)
    if error is not None:
        connection.send_error(msg["id"], error, _ERROR_MESSAGES.get(error, error))
        return

    chargers = [
        {**c, "time_slots": normalized}
        if c.get("charger_key") == charger_key
        else dict(c)
        for c in target_entry.data.get("chargers", [])
    ]
    hass.config_entries.async_update_entry(
        target_entry, data={**target_entry.data, "chargers": chargers}
    )

    controller = (
        hass.data.get(DOMAIN, {}).get(target_entry.entry_id, {}).get("controller")
    )
    manager = getattr(controller, "_ev_charging_mgr", None)
    if manager is not None:
        manager.on_config_changed(charger_key)

    connection.send_result(
        msg["id"],
        {"charger_key": charger_key, "time_slots": normalized},
    )


def async_register_charger_websocket(hass: HomeAssistant) -> None:
    """Register the charger WebSocket commands once per Home Assistant instance."""
    if isinstance(getattr(hass, "data", None), dict):
        websocket_api.async_register_command(hass, ws_set_charger_slots)
