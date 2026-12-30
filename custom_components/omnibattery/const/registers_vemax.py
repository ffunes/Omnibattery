"""Modbus register and entity definitions for Marstek Venus E Max hardware.

Same register map as the Venus E v3 (public dump of an EMS 159 unit,
ViperRNMC/marstek_venus_modbus#315). Two differences: 3600 W, and a pack of 10
cells, so the last six cell registers of the v3 always read 0 and are left out.
"""

from .integration_const import MAX_POWER_BY_VERSION
from .registers_v3 import (
    CELL_VOLTAGE_KEYS_V3,
    NUMBER_DEFINITIONS_V3,
    SENSOR_DEFINITIONS_V3,
)

SENSOR_DEFINITIONS_VEMAX = [
    d for d in SENSOR_DEFINITIONS_V3 if d["key"] not in CELL_VOLTAGE_KEYS_V3[10:]
]

NUMBER_DEFINITIONS_VEMAX = [
    {**d, "max": MAX_POWER_BY_VERSION["vEMax"]} for d in NUMBER_DEFINITIONS_V3
]
