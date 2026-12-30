"""Fix flows for the Repairs issues a battery driver resolves itself.

An issue raised with ``is_fixable=True`` and ``data={"device_key": ...}`` gets a
confirm step. On Submit the flow asks the driver of the battery with that device
key to fix it (``BatteryDriver.async_fix_issue``); Home Assistant then removes
the issue. Issues without such a driver are not changed: the flow aborts.

Today only the Indevolt driver raises one: setting writes that stopped at its
yearly flash allowance. See docs/indevolt-core-changes.md.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import DOMAIN, PHASE_VALUES


def _driver_for(hass: HomeAssistant, device_key: str) -> Any:
    """The driver of the loaded battery with ``device_key``, if any."""
    for entry_data in (hass.data.get(DOMAIN) or {}).values():
        if not isinstance(entry_data, dict):
            continue
        for coordinator in entry_data.get("coordinators") or ():
            if getattr(coordinator, "device_key", None) == device_key:
                return getattr(coordinator, "driver", None)
    return None


class DriverIssueRepairFlow(ConfirmRepairFlow):
    """Confirm, then let the battery's driver fix the issue."""

    def __init__(self, device_key: str) -> None:
        self._device_key = device_key

    async def async_step_confirm(self, user_input: dict[str, str] | None = None):
        if user_input is not None:
            fix = getattr(_driver_for(self.hass, self._device_key), "async_fix_issue", None)
            if fix is None or not await fix(self.issue_id):
                # The battery is not loaded (or no longer raises this issue):
                # keep the issue, so nothing is turned back on unseen.
                return self.async_abort(reason="battery_unavailable")
        return await super().async_step_confirm(user_input)


class ExcludedTwinRepairFlow(ConfirmRepairFlow):
    """D10: drop the excluded device that duplicates the managed charger."""

    def __init__(self, entry_id: str, sensor: str) -> None:
        self._entry_id = entry_id
        self._sensor = sensor

    async def async_step_confirm(self, user_input: dict[str, str] | None = None):
        if user_input is not None:
            entry = self.hass.config_entries.async_get_entry(self._entry_id)
            if entry is None:
                return self.async_abort(reason="battery_unavailable")
            devices = [
                d for d in entry.data.get("excluded_devices", [])
                if d.get("power_sensor") != self._sensor
            ]
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, "excluded_devices": devices}
            )
            # Excluded-device entities are built at setup: reload to drop them.
            self.hass.async_create_task(self.hass.config_entries.async_reload(self._entry_id))
        return await super().async_step_confirm(user_input)


class ChargerPhaseRepairFlow(ConfirmRepairFlow):
    """Ask for the phase of a single-phase charger and save it there."""

    def __init__(self, entry_id: str, charger_key: str) -> None:
        self._entry_id = entry_id
        self._charger_key = charger_key

    async def async_step_confirm(self, user_input: dict[str, str] | None = None):
        result = await super().async_step_confirm(user_input)
        if user_input is None:
            result["data_schema"] = vol.Schema({vol.Required("phase"): SelectSelector(
                SelectSelectorConfig(
                    options=[SelectOptionDict(value=p, label=p.upper()) for p in PHASE_VALUES],
                    mode=SelectSelectorMode.DROPDOWN,
                ))})
        elif (entry := self.hass.config_entries.async_get_entry(self._entry_id)) is not None:
            chargers = [
                {**c, "phase": user_input["phase"]}
                if c.get("charger_key") == self._charger_key else c
                for c in entry.data.get("chargers", [])
            ]
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, "chargers": chargers}
            )
        return result


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    data = data or {}
    if issue_id.startswith("charger_duplicate_excluded_"):
        return ExcludedTwinRepairFlow(str(data.get("entry_id") or ""), str(data.get("sensor") or ""))
    if issue_id.startswith("charger_phase_missing_"):
        return ChargerPhaseRepairFlow(
            str(data.get("entry_id") or ""), str(data.get("charger_key") or ""))
    return DriverIssueRepairFlow(str(data.get("device_key") or ""))
