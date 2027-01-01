"""Build one ChargerDriver per configured charger."""
from __future__ import annotations

from homeassistant.helpers.importlib import async_import_module

from .base import ChargerDriver
from .brands import installed_brand
from .entity_driver import EntityChargerDriver

BACKEND_ENTITY = "entity"
BACKEND_OCPP16 = "ocpp16"


async def async_build_charger_drivers(hass, entry) -> dict[str, ChargerDriver]:
    drivers: dict[str, ChargerDriver] = {}
    for cfg in entry.data.get("chargers", []):
        key = cfg["charger_key"]
        if cfg.get("backend", BACKEND_ENTITY) == BACKEND_OCPP16:
            # The ocpp library reads its JSON schemas from disk on import.
            server = await async_import_module(hass, f"{__package__}.ocpp_server")
            drivers[key] = await server.async_get_ocpp_driver(hass, entry, cfg)
        else:
            drivers[key] = EntityChargerDriver(hass, cfg, installed_brand(hass, cfg))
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
                hass, "omnibattery", issue_id, is_fixable=True,
                data={"entry_id": entry.entry_id, "sensor": sensor},
                severity=ir.IssueSeverity.WARNING,
                translation_key="charger_duplicate_excluded",
                translation_placeholders={"charger": cfg.get("name", cfg["charger_key"]),
                                          "sensor": sensor},
            )
        else:
            ir.async_delete_issue(hass, "omnibattery", issue_id)


def history_load_devices(data: dict, hass=None) -> list[dict]:
    """Excluded devices plus the managed chargers, for consumption history (EV-7).

    A managed charger reads as an in-home excluded device at 100 %; its
    excluded twin (same power sensor, D10) is dropped so it counts once.
    A charger outside the grid meter was never in the home sensor: left out.
    Without a configured sensor (OCPP backend) the charger's own power entity
    is looked up, when ``hass`` is given.
    """
    chargers, managed = [], set()
    for cfg in data.get("chargers", []) or []:
        sensor = cfg.get("power_sensor")
        if not sensor and hass is not None:
            from homeassistant.helpers import entity_registry as er

            sensor = er.async_get(hass).async_get_entity_id(
                "sensor", "omnibattery", f"omnibattery_charger_{cfg['charger_key']}_power"
            )
        if sensor:
            managed.add(sensor)
        if sensor and not cfg.get("outside_grid_meter"):
            chargers.append({"enabled": True, "power_sensor": sensor,
                             "included_in_consumption": True, "managed_charger": True})
    excluded = [
        d for d in data.get("excluded_devices", []) or []
        if not isinstance(d, dict) or d.get("power_sensor") not in managed
    ]
    return excluded + chargers
