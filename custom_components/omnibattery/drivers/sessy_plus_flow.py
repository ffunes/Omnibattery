"""Sessy Plus config flow: the Sessy forms with their own step ids and ceilings.

Imports only ``drivers.setup`` (through ``sessy_flow``), ``const`` and Home
Assistant. ``sessy_plus.py`` imports ``SESSY_PLUS_SETUP`` from here, so the
driver class is imported inside the functions (cycle), as in ``sessy_flow``.
"""
from __future__ import annotations

import logging

from .sessy_flow import _SessySetup

_LOGGER = logging.getLogger(__name__)

STEP_CONNECTION = "battery_connection_sessy_plus"
STEP_RECONFIGURE = "reconfigure_battery_sessy_plus"

# Three inverters of 2,500 W each (one per phase).
_SESSY_PLUS_MAX_CHARGE_POWER_W = 7500
_SESSY_PLUS_MAX_DISCHARGE_POWER_W = 7500


async def _probe(host: str, port: int, username: str, password: str) -> bool:
    from .sessy_plus import SessyPlusDriver  # local: sessy_plus.py imports this module

    _LOGGER.info("Probing Sessy Plus device at %s:%s", host, port)
    return await SessyPlusDriver.probe(host, port, username, password)


def _driver_class():
    from .sessy_plus import SessyPlusDriver  # local: sessy_plus.py imports this module

    return SessyPlusDriver


SESSY_PLUS_SETUP = _SessySetup(
    brand="sessy_plus",
    label="Sessy Plus",
    connection_step=STEP_CONNECTION,
    reconfigure_step=STEP_RECONFIGURE,
    probe=lambda *args: _probe(*args),  # late-bound so tests can patch _probe
    driver_class=_driver_class,
    max_charge_power_w=_SESSY_PLUS_MAX_CHARGE_POWER_W,
    max_discharge_power_w=_SESSY_PLUS_MAX_DISCHARGE_POWER_W,
)
