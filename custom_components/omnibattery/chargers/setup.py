"""Build one ChargerDriver per configured charger."""
from __future__ import annotations

from .base import ChargerDriver
from .entity_driver import EntityChargerDriver

BACKEND_ENTITY = "entity"
BACKEND_OCPP16 = "ocpp16"


async def async_build_charger_drivers(hass, entry) -> dict[str, ChargerDriver]:
    drivers: dict[str, ChargerDriver] = {}
    for cfg in entry.data.get("chargers", []):
        key = cfg["charger_key"]
        if cfg.get("backend", BACKEND_ENTITY) == BACKEND_OCPP16:
            from .ocpp_server import async_get_ocpp_driver

            drivers[key] = await async_get_ocpp_driver(hass, entry, cfg)
        else:
            drivers[key] = EntityChargerDriver(hass, cfg)
    return drivers


def check_duplicate_excluded(hass, entry) -> None:
    """D10: Repair when the managed charger is also an excluded device."""
    from homeassistant.helpers import issue_registry as ir

    excluded = {d.get("power_sensor") for d in entry.data.get("excluded_devices", [])}
    for cfg in entry.data.get("chargers", []):
        issue_id = f"charger_duplicate_excluded_{cfg['charger_key']}"
        sensor = cfg.get("power_sensor")
        if sensor and sensor in excluded:
            ir.async_create_issue(
                hass, "omnibattery", issue_id, is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="charger_duplicate_excluded",
                translation_placeholders={"charger": cfg.get("name", cfg["charger_key"]),
                                          "sensor": sensor},
            )
        else:
            ir.async_delete_issue(hass, "omnibattery", issue_id)
