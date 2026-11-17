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
