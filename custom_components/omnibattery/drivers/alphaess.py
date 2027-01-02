"""AlphaESS (SMILE family, also sold as Zinvolt) Modbus TCP driver.

Implements :class:`BatteryDriver` for AlphaESS storage systems over Modbus TCP
(slave id 85 / 0x55 by default). Everything is a holding register (FC03).

Register map — every address below was verified on a Zinvolt-branded SMILE
unit (two packs, 8.0 kWh, firmware V1.04.030 / V1.00.018) by reading and,
for the dispatch block, by step-response tests:

  0x0100-0x012D  battery block (BMS)
      0x0100 voltage: whole volts on this unit, 0.1 V on a SMILE-G3 (#1094);
             see ``_volts_per_bit``
      0x0101 current, int16, 0.01 A (0.1 A on a SMILE-G3), +discharge
      0x0102 SOC, 0.1 %
      0x0105/0x0107 pack id / min cell voltage (mV)
      0x0108/0x010A pack id / max cell voltage (mV)
      0x010B/0x010D pack id / min cell temperature (int16, 0.1 °C)
      0x010E/0x0110 pack id / max cell temperature (int16, 0.1 °C)
      0x0111/0x0112 max charge / discharge current, same resolution as 0x0101
      0x0113/0x0114 charge / discharge cutoff voltage, same resolution as 0x0100
      0x0115 BMU firmware, 0x0118 module count
      0x0119 capacity, 0.1 kWh, 0x011B SOH, 0.1 %
      0x011C-1D warning bits, 0x011E-1F fault bits (uint32)
      0x0120-21 / 0x0122-23 lifetime charged / discharged, uint32, 0.1 kWh
      0x0126 battery (DC) power, int16, W, +discharge
      0x012C/0x012D BMS max charge / discharge power, W (live, SOC dependent)
  0x0400-0x041C  inverter block
      0x0400 grid voltage L1, 0.1 V
      0x0403 grid current L1, int16, 0.1 A
      0x040C-0D AC power total, int32, W, +discharge (matches setpoint ±2 W)
      0x041C grid frequency, 0.01 Hz
  0x0640-0x064E  firmware strings (ASCII)
  0x0740-0x0742  system clock, local time: YY MM / DD hh / mm ss (one byte each)
  0x0743-0x074A  serial number (ASCII)
  0x0880-0x088A  dispatch block (control)
      0x0880 start (1/0)
      0x0881-82 active power, uint32 with 32000 offset: <32000 charge, >32000 discharge
      0x0883-84 reactive power, same offset
      0x0885 dispatch mode (2 = SOC control)
      0x0886 SOC target, 0.392 %/bit (255 = 100 %)
      0x0887-88 duration, s (the command expires on its own afterwards)
      0x0889 energy flow (255 = both), 0x088A PV switch (0 = follow dispatch)

Measured behaviour (step tests, one unit):
  * AC power settles within ±2 W of the setpoint, both directions, down to 50 W.
  * Dead time ~1.5-3 s, then a ramp of ~90-100 W/s (a 1000 W step takes ~11 s).
  * A setpoint rewritten every 5 s for 5 minutes was accepted every time.
  * Conversion losses are ~90-100 W plus a few percent; idle draws ~15 W.

Sign conventions:
  Omnibattery net power: +charge / -discharge
  AlphaESS power registers and dispatch: +discharge / -charge
  Therefore wire_w = -net_power_w.

Control model: every setpoint is a mode-2 dispatch with a short duration
(``_DISPATCH_HOLD_S``) that the driver refreshes. If Home Assistant or this
integration stops, the dispatch expires and the unit falls back to its own EMS.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime
from typing import Optional

from homeassistant.util import dt as dt_util

from .alphaess_client import AlphaEssModbusClient
from .alphaess_flow import ALPHAESS_DEFAULT_SLAVE_ID, ALPHAESS_MAX_POWER_W, ALPHAESS_SETUP
from .base import (
    DELIVERED_AC_POWER_KEY,
    BatteryDriver,
    DriverCapabilities,
    DriverContext,
    DriverTraits,
    ReadGroup,
    SetpointResult,
    TelemetrySnapshot,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_SLAVE_ID = ALPHAESS_DEFAULT_SLAVE_ID

# --- register blocks ---------------------------------------------------------
_BATTERY_ADDR, _BATTERY_LEN = 0x0100, 46
_INVERTER_ADDR, _INVERTER_LEN = 0x0400, 29
_FIRMWARE_ADDR, _FIRMWARE_LEN = 0x0640, 15
_SYSTEM_ADDR, _SYSTEM_LEN = 0x0740, 11
_DISPATCH_ADDR, _DISPATCH_LEN = 0x0880, 11

# --- dispatch ----------------------------------------------------------------
_POWER_OFFSET = 32000
_DISPATCH_MODE_SOC_CONTROL = 2
_SOC_PER_BIT = 0.392
# Duration sent with every command, and how long the driver trusts its own echo
# before forcing a rewrite. The refresh is well inside the hold so a command is
# renewed long before it can expire; the hold itself is the dead-man's switch.
_DISPATCH_HOLD_S = 120
_DISPATCH_REFRESH_S = 45
# Written on teardown: start=0 hands the unit back to its own EMS.
_STOP_BLOCK = [0, 0, _POWER_OFFSET, 0, _POWER_OFFSET, 0, 0, 0, 90, 255, 0]

# --- envelope ----------------------------------------------------------------
# Static upper clamp; the live BMS limits (0x012C/0x012D) apply below it and are
# reported to the controller through ``dynamic_*_limit_w``. The inverter's AC
# rating is not readable over Modbus: the user sets it per unit in the config
# flow (2000 W default, the Zinvolt rating) and the controller enforces it
# upstream of this driver.
_HW_MAX_POWER_W = ALPHAESS_MAX_POWER_W
# Below this |AC power| the unit is reported as standby rather than (dis)charging.
_STANDBY_BAND_W = 25
# Below this |power| on either side the efficiency ratio is meaningless (unknown).
_EFFICIENCY_MIN_W = 200
# The efficiency is a ratio of energies over a sliding window, not of two single
# readings: AC and DC come from separate register blocks, so during a ramp
# (~100 W/s) one instant pairs a moved AC value with a stale DC value and the
# ratio jumps to 100 %. Averaging over the window removes those spikes.
_EFFICIENCY_WINDOW_S = 60.0
_EFFICIENCY_MIN_SPAN_S = 45.0
# SOC targets sent with a dispatch. Omnibattery enforces Max/Min SOC in software
# and the 120 s expiry is the real backstop, so the dispatch target only has to
# stay out of the way: the top when charging, the bottom of the driver's own SOC
# range when discharging. A user's Max SOC or a Weekly Full Charge therefore never
# has to reach the unit.
_CHARGE_TARGET_SOC = 100.0
_DISCHARGE_TARGET_SOC = 10.0

# No pack in this family gets near 1000 V, so a higher raw pack or cutoff voltage
# means that the unit reports tenths of a volt.
_MAX_WHOLE_VOLTS = 1000

# Shared inverter-state contract (see the Anker driver): 1 Standby, 2 Charge, 3 Discharge.
_STATE_STANDBY, _STATE_CHARGE, _STATE_DISCHARGE = 1, 2, 3

# Logical keys per register block. Derived aliases are listed with the block
# they come from so a ReadGroup request for them reads the right registers.
_BATTERY_KEYS = (
    "battery_voltage", "battery_current", "battery_soc", "min_cell_voltage", "max_cell_voltage",
    "cell_voltage_delta", "min_cell_voltage_pack_id", "max_cell_voltage_pack_id",
    "min_cell_temperature", "internal_temperature",
    "min_cell_temperature_pack_id", "max_cell_temperature_pack_id",
    "bms_max_charge_current", "bms_max_discharge_current",
    "charge_cutoff_voltage", "discharge_cutoff_voltage",
    "bms_version", "battery_module_count", "battery_total_energy", "battery_soh",
    "bms_warning_code", "bms_fault_code", "total_charging_energy",
    "total_discharging_energy", "battery_power", "max_charge_power",
    "max_discharge_power",
)
_INVERTER_KEYS = (
    "grid_voltage", "grid_current", "ac_power", "grid_frequency",
    "inverter_state", DELIVERED_AC_POWER_KEY, "inverter_efficiency",
)
_FIRMWARE_KEYS = ("software_version", "inverter_software_version")
_SYSTEM_KEYS = ("clock_drift",)
_DISPATCH_KEYS = (
    "dispatch_active", "dispatch_power", "dispatch_mode", "dispatch_soc",
    "dispatch_duration",
)

SENSOR_DEFINITIONS: list[dict] = [
    {"key": "battery_soc", "name": "Battery SOC", "unit": "%",
     "device_class": "battery", "state_class": "measurement", "scale": 0.1,
     "precision": 1, "scan_interval": "high", "enabled_by_default": True},
    {"key": "battery_soh", "name": "Battery State of Health (SoH)", "unit": "%",
     "device_class": None, "state_class": "measurement", "scale": 0.1, "precision": 1,
     "icon": "mdi:battery-heart", "scan_interval": "low", "enabled_by_default": True},
    # Cell side (DC), +charge / -discharge.
    {"key": "battery_power", "name": "Battery Power", "unit": "W",
     "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0,
     "scan_interval": "high", "enabled_by_default": True},
    # AC side, shared convention: negative charge / positive discharge.
    {"key": "ac_power", "name": "AC Power", "unit": "W",
     "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0,
     "scan_interval": "high", "enabled_by_default": True},
    # Pack and cutoff voltages leave the driver in volts: see _volts_per_bit.
    {"key": "battery_voltage", "name": "Battery Voltage", "unit": "V",
     "device_class": "voltage", "state_class": "measurement", "scale": 1, "precision": 1,
     "scan_interval": "medium", "enabled_by_default": True},
    {"key": "battery_current", "name": "Battery Current", "unit": "A",
     "device_class": "current", "state_class": "measurement", "scale": 0.01,
     "precision": 2, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "max_cell_voltage", "name": "Max Cell Voltage", "unit": "V",
     "device_class": "voltage", "state_class": "measurement", "scale": 0.001,
     "precision": 3, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "min_cell_voltage", "name": "Min Cell Voltage", "unit": "V",
     "device_class": "voltage", "state_class": "measurement", "scale": 0.001,
     "precision": 3, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "min_cell_temperature", "name": "Min Cell Temperature", "unit": "°C",
     "device_class": "temperature", "state_class": "measurement", "scale": 0.1,
     "precision": 1, "scan_interval": "low", "enabled_by_default": True},
    # The hottest cell (0x0110), under the common key temperature derating reads.
    {"key": "internal_temperature", "name": "Internal Temperature", "unit": "°C",
     "device_class": "temperature", "state_class": "measurement", "scale": 0.1,
     "precision": 1, "scan_interval": "low", "enabled_by_default": True},
    {"key": "inverter_state", "name": "Inverter State", "unit": None,
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:state-machine", "scan_interval": "high", "enabled_by_default": True,
     "states": {1: "Standby", 2: "Charge", 3: "Discharge"}},
    {"key": "max_charge_power", "name": "Max Charge Power", "unit": "W",
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:battery-charging-high", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "max_discharge_power", "name": "Max Discharge Power", "unit": "W",
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:battery-arrow-down-outline", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "battery_total_energy", "name": "Battery Total Energy", "unit": "kWh",
     "device_class": "energy_storage", "state_class": None, "scale": 0.1, "precision": 1,
     "scan_interval": "low", "enabled_by_default": True},
    {"key": "total_charging_energy", "name": "Total Charging Energy", "unit": "kWh",
     "device_class": "energy", "state_class": "total_increasing", "scale": 0.1,
     "precision": 1, "scan_interval": "low", "enabled_by_default": True},
    {"key": "total_discharging_energy", "name": "Total Discharging Energy", "unit": "kWh",
     "device_class": "energy", "state_class": "total_increasing", "scale": 0.1,
     "precision": 1, "scan_interval": "low", "enabled_by_default": True},
    {"key": "grid_voltage", "name": "Grid Voltage", "unit": "V",
     "device_class": "voltage", "state_class": "measurement", "scale": 0.1,
     "precision": 1, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "grid_frequency", "name": "Grid Frequency", "unit": "Hz",
     "device_class": "frequency", "state_class": "measurement", "scale": 0.01,
     "precision": 2, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "battery_module_count", "name": "Battery Module Count", "unit": None,
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:battery-plus-variant", "category": "diagnostic",
     "scan_interval": "low", "enabled_by_default": True},
    {"key": "bms_warning_code", "name": "BMS Warning Code", "unit": None,
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:alert-outline", "category": "diagnostic",
     "scan_interval": "medium", "enabled_by_default": True},
    {"key": "bms_fault_code", "name": "BMS Fault Code", "unit": None,
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:alert-octagon-outline", "category": "diagnostic",
     "scan_interval": "medium", "enabled_by_default": True},
    {"key": "bms_version", "name": "BMS Version", "unit": None,
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:chip", "category": "diagnostic",
     "scan_interval": "low", "enabled_by_default": True},
    {"key": "software_version", "name": "Software Version", "data_type": "char",
     "icon": "mdi:ticket-confirmation-outline", "category": "diagnostic",
     "scan_interval": "low", "enabled_by_default": True},
    {"key": "inverter_software_version", "name": "Inverter Software Version",
     "data_type": "char", "icon": "mdi:chip", "category": "diagnostic",
     "scan_interval": "low", "enabled_by_default": True},
    # --- cells: spread and which pack holds the extremes (1 = base, 2 = expansion)
    {"key": "cell_voltage_delta", "name": "Cell Voltage Delta", "unit": "V",
     "device_class": "voltage", "state_class": "measurement", "scale": 0.001,
     "precision": 3, "icon": "mdi:scale-unbalanced", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "max_cell_voltage_pack_id", "name": "Max Cell Voltage Pack",
     "unit": None, "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:numeric", "category": "diagnostic", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "min_cell_voltage_pack_id", "name": "Min Cell Voltage Pack",
     "unit": None, "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:numeric", "category": "diagnostic", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "max_cell_temperature_pack_id", "name": "Max Cell Temperature Pack",
     "unit": None, "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:numeric", "category": "diagnostic", "scan_interval": "low",
     "enabled_by_default": True},
    {"key": "min_cell_temperature_pack_id", "name": "Min Cell Temperature Pack",
     "unit": None, "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:numeric", "category": "diagnostic", "scan_interval": "low",
     "enabled_by_default": True},
    # --- BMS limits
    {"key": "bms_max_charge_current", "name": "BMS Max Charge Current", "unit": "A",
     "device_class": "current", "state_class": "measurement", "scale": 0.01,
     "precision": 2, "category": "diagnostic", "scan_interval": "low",
     "enabled_by_default": True},
    {"key": "bms_max_discharge_current", "name": "BMS Max Discharge Current", "unit": "A",
     "device_class": "current", "state_class": "measurement", "scale": 0.01,
     "precision": 2, "category": "diagnostic", "scan_interval": "low",
     "enabled_by_default": True},
    {"key": "charge_cutoff_voltage", "name": "Charge Cutoff Voltage", "unit": "V",
     "device_class": "voltage", "state_class": None, "scale": 1, "precision": 1,
     "category": "diagnostic", "scan_interval": "low", "enabled_by_default": True},
    {"key": "discharge_cutoff_voltage", "name": "Discharge Cutoff Voltage", "unit": "V",
     "device_class": "voltage", "state_class": None, "scale": 1, "precision": 1,
     "category": "diagnostic", "scan_interval": "low", "enabled_by_default": True},
    # --- inverter
    {"key": "grid_current", "name": "Grid Current", "unit": "A",
     "device_class": "current", "state_class": "measurement", "scale": 0.1,
     "precision": 1, "scan_interval": "medium", "enabled_by_default": True},
    # AC/DC when discharging, DC/AC when charging; unknown below 200 W.
    {"key": "inverter_efficiency", "name": "Inverter Efficiency", "unit": "%",
     "device_class": None, "state_class": "measurement", "scale": 1, "precision": 1,
     "icon": "mdi:percent", "scan_interval": "high", "enabled_by_default": True},
    # --- dispatch block as the unit reports it (power: +discharge, like ac_power)
    {"key": "dispatch_power", "name": "Dispatch Power", "unit": "W",
     "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0,
     "icon": "mdi:transfer", "scan_interval": "medium", "enabled_by_default": True},
    {"key": "dispatch_soc", "name": "Dispatch SOC Target", "unit": "%",
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:target", "category": "diagnostic", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "dispatch_mode", "name": "Dispatch Mode", "unit": None,
     "device_class": None, "state_class": None, "scale": 1, "precision": 0,
     "icon": "mdi:numeric", "category": "diagnostic", "scan_interval": "medium",
     "enabled_by_default": True},
    {"key": "dispatch_duration", "name": "Dispatch Duration", "unit": "s",
     "device_class": "duration", "state_class": None, "scale": 1, "precision": 0,
     "category": "diagnostic", "scan_interval": "medium", "enabled_by_default": True},
    # --- system clock vs Home Assistant (the unit has no internet time sync)
    {"key": "clock_drift", "name": "Clock Drift", "unit": "s",
     "device_class": "duration", "state_class": "measurement", "scale": 1, "precision": 0,
     "icon": "mdi:clock-alert-outline", "category": "diagnostic", "scan_interval": "low",
     "enabled_by_default": True},
]

BINARY_SENSOR_DEFINITIONS: list[dict] = [
    {"key": "dispatch_active", "name": "Dispatch Active", "device_class": "running",
     "icon": "mdi:transfer", "scan_interval": "medium", "enabled_by_default": True},
]

ALL_DEFINITIONS: list[dict] = [*SENSOR_DEFINITIONS, *BINARY_SENSOR_DEFINITIONS]


def _s16(value: int) -> int:
    return value - 0x10000 if value & 0x8000 else value


def _u32(regs: list[int], index: int) -> int:
    return (regs[index] << 16) | regs[index + 1]


def _s32(regs: list[int], index: int) -> int:
    value = _u32(regs, index)
    return value - 0x100000000 if value & 0x80000000 else value


def _volts_per_bit(regs: list[int]) -> float:
    """Resolution of the pack and cutoff voltages in the battery block.

    It depends on the model and no known register states it. The three values
    share it, so the highest one decides for all of them.
    """
    return 0.1 if max(regs[0x00], regs[0x13], regs[0x14]) > _MAX_WHOLE_VOLTS else 1


def _ascii(regs: list[int]) -> str:
    raw = b"".join(int(v).to_bytes(2, "big") for v in regs)
    return raw.replace(b"\x00", b"").decode("ascii", errors="ignore").strip()


def encode_dispatch(wire_power_w: int, soc_pct: float, duration_s: int) -> list[int]:
    """Build the 11-register mode-2 dispatch block (wire power: +discharge)."""
    power = _POWER_OFFSET + int(wire_power_w)
    soc_raw = max(0, min(255, int(round(float(soc_pct) / _SOC_PER_BIT))))
    return [
        1,
        (power >> 16) & 0xFFFF, power & 0xFFFF,
        0, _POWER_OFFSET,
        _DISPATCH_MODE_SOC_CONTROL,
        soc_raw,
        (duration_s >> 16) & 0xFFFF, duration_s & 0xFFFF,
        255,
        0,
    ]


def decode_dispatch(regs: list[int]) -> dict:
    """Decode the dispatch block into raw logical values (power: +discharge)."""
    return {
        "dispatch_active": int(regs[0]),
        "dispatch_power": _u32(regs, 1) - _POWER_OFFSET,
        "dispatch_mode": int(regs[5]),
        "dispatch_soc": round(regs[6] * _SOC_PER_BIT),
        "dispatch_duration": _u32(regs, 7),
    }


def _dispatch_matches(written: list[int], read: list[int]) -> bool:
    """Compare a readback with what was written, ignoring the duration words."""
    if len(read) != len(written):
        return False
    return all(w == r for i, (w, r) in enumerate(zip(written, read)) if i not in (7, 8))


class AlphaEssModbusDriver(BatteryDriver):
    """Modbus TCP driver for AlphaESS / Zinvolt storage systems."""

    BRAND = "alphaess"
    SETUP = ALPHAESS_SETUP
    # No per-cell voltage taper (the BMS reports only the extremes); addressed by
    # IP; the SOC floor matches the dispatch-target range (10-50 %).
    TRAITS = DriverTraits(
        supports_voltage_taper=False, ip_addressed=True, min_soc_range=(10, 50, 10)
    )
    LABEL = "AlphaESS SMILE / Zinvolt"
    MANUFACTURER = "AlphaESS"
    DEFAULT_MODEL = "SMILE"

    @classmethod
    def from_config(cls, battery_config, context: DriverContext) -> "AlphaEssModbusDriver":
        return cls(
            battery_config["host"],
            battery_config.get("port", 502),
            battery_config.get("slave_id", DEFAULT_SLAVE_ID),
            max_charge_power_w=context.max_charge_power_w,
            max_discharge_power_w=context.max_discharge_power_w,
            rated_charge_w=int(battery_config.get("device_max_charge_power") or 0),
            rated_discharge_w=int(battery_config.get("device_max_discharge_power") or 0),
        )

    def __init__(
        self,
        host: str,
        port: int = 502,
        slave_id: int = DEFAULT_SLAVE_ID,
        *,
        client: Optional[AlphaEssModbusClient] = None,
        max_charge_power_w: int = _HW_MAX_POWER_W,
        max_discharge_power_w: int = _HW_MAX_POWER_W,
        clock=time.monotonic,
        rated_charge_w: int = 0,
        rated_discharge_w: int = 0,
    ) -> None:
        self._host = host
        self._port = port
        self._slave_id = slave_id
        self._client = client or AlphaEssModbusClient(host, port, slave_id=slave_id)
        self._clock = clock
        # User limits are enforced upstream; the capability envelope is the hardware.
        _ = (max_charge_power_w, max_discharge_power_w)
        self._dynamic_max_charge_w = _HW_MAX_POWER_W
        self._dynamic_max_discharge_w = _HW_MAX_POWER_W
        # Highest BMS power limits seen, published as the device ceiling; seeded
        # from the stored one so a restart does not drop it to the first read.
        self._rated_charge_w = min(_HW_MAX_POWER_W, max(0, rated_charge_w))
        self._rated_discharge_w = min(_HW_MAX_POWER_W, max(0, rated_discharge_w))
        self._last_soc: Optional[float] = None
        self._last_dc_power_w: Optional[int] = None    # +discharge, from the battery block
        self._last_net_power_w: Optional[int] = None
        self._last_write_at: Optional[float] = None
        self._serial: Optional[str] = None
        self._software_version: Optional[str] = None
        # (time, ac_w, dc_w), one direction only, both +discharge.
        self._eff_window: deque[tuple[float, int, int]] = deque()
        self._read_groups = [
            ReadGroup(scan_interval="high", keys=_BATTERY_KEYS),
            ReadGroup(scan_interval="high", keys=_INVERTER_KEYS),
            ReadGroup(scan_interval="medium", keys=_DISPATCH_KEYS),
            ReadGroup(scan_interval="low", keys=_FIRMWARE_KEYS),
            ReadGroup(scan_interval="low", keys=_SYSTEM_KEYS),
        ]
        self._capabilities = DriverCapabilities(
            # SOC limits are enforced by Omnibattery in software.
            hardware_soc_cutoff=False,
            has_force_mode=False,
            push_telemetry=False,
            max_charge_power_w=_HW_MAX_POWER_W,
            max_discharge_power_w=_HW_MAX_POWER_W,
            has_mppt_pv=False,
            has_alarm_registers=False,
            has_rs485_control=False,
            has_energy_counters=True,
            # 0x0120/0x0122 are BMS counters on the cell side: their ratio is the
            # cell efficiency (~95 %), not the AC round trip the arbitrage needs.
            lifetime_counters_ac=False,
            has_daily_energy_counters=False,
            has_solar_telemetry=False,
            setpoint_confirm_reliable=True,
            delivered_power_reliable=True,
            independent_power_planes=True,
            dc_power_measured=True,
            # Dead time ~1.5-3 s before the AC power starts to move.
            actuator_latency_s=3.0,
            # ~90-100 W/s ramp: a typical correction is settled after ~6 s.
            readback_latency_s=6.0,
            # Direction change: power passes through zero for a few seconds.
            engage_grace_s=6.0,
            min_charge_power_w=0,
            min_discharge_power_w=0,
            charge_cutoff_range=(50.0, 100.0),
            discharge_cutoff_range=(10.0, 50.0),
        )

    # --- identity -----------------------------------------------------------

    @property
    def capabilities(self) -> DriverCapabilities:
        return self._capabilities

    @property
    def model_label(self) -> Optional[str]:
        return "SMILE"

    def software_version(self, data: dict) -> Optional[str]:
        return data.get("software_version") or self._software_version

    @property
    def serial(self) -> Optional[str]:
        return self._serial

    @property
    def sensor_definitions(self) -> list[dict]:
        return SENSOR_DEFINITIONS

    @property
    def number_definitions(self) -> list[dict]:
        return []

    @property
    def select_definitions(self) -> list[dict]:
        return []

    @property
    def switch_definitions(self) -> list[dict]:
        return []

    @property
    def binary_sensor_definitions(self) -> list[dict]:
        return BINARY_SENSOR_DEFINITIONS

    @property
    def button_definitions(self) -> list[dict]:
        return []

    @property
    def all_definitions(self) -> list[dict]:
        return ALL_DEFINITIONS

    # --- connection lifecycle ----------------------------------------------

    @property
    def connected(self) -> bool:
        return self._client.connected

    async def connect(self) -> bool:
        if not await self._client.async_connect():
            return False
        self._client.unit_id = self._slave_id
        # A reconnect may follow a device restart that dropped the dispatch, so
        # the in-memory echo can no longer be trusted.
        self._last_net_power_w = None
        self._last_write_at = None
        regs = await self._client.async_read_holding_block(_SYSTEM_ADDR, _SYSTEM_LEN)
        if regs:
            serial = _ascii(regs[3:11])
            if serial:
                self._serial = serial
        return True

    async def close(self) -> None:
        await self._client.async_close()

    def set_shutting_down(self, value: bool) -> None:
        self._client.set_shutting_down(value)

    # --- telemetry ----------------------------------------------------------

    @property
    def read_groups(self) -> list[ReadGroup]:
        return self._read_groups

    async def read_telemetry(self, keys: Optional[list[str]] = None) -> TelemetrySnapshot:
        self._client.unit_id = self._slave_id
        wanted = set(keys) if keys is not None else (
            set(_BATTERY_KEYS) | set(_INVERTER_KEYS) | set(_DISPATCH_KEYS)
            | set(_FIRMWARE_KEYS) | set(_SYSTEM_KEYS)
        )
        snapshot: TelemetrySnapshot = {}

        if wanted & set(_BATTERY_KEYS):
            regs = await self._client.async_read_holding_block(_BATTERY_ADDR, _BATTERY_LEN)
            if regs and len(regs) >= _BATTERY_LEN:
                battery = self._decode_battery(regs)
                snapshot.update({k: v for k, v in battery.items() if k in wanted})
            else:
                self._last_dc_power_w = None           # an old 0 W would read as standby

        if wanted & set(_INVERTER_KEYS):
            regs = await self._client.async_read_holding_block(_INVERTER_ADDR, _INVERTER_LEN)
            if regs and len(regs) >= _INVERTER_LEN:
                inverter = self._decode_inverter(regs)
                inverter["inverter_efficiency"] = self._windowed_efficiency(
                    inverter["ac_power"], self._last_dc_power_w
                )
                snapshot.update({k: v for k, v in inverter.items() if k in wanted})

        if wanted & set(_DISPATCH_KEYS):
            regs = await self._client.async_read_holding_block(_DISPATCH_ADDR, _DISPATCH_LEN)
            if regs and len(regs) >= _DISPATCH_LEN:
                snapshot.update({k: v for k, v in decode_dispatch(regs).items() if k in wanted})

        if wanted & set(_FIRMWARE_KEYS):
            regs = await self._client.async_read_holding_block(_FIRMWARE_ADDR, _FIRMWARE_LEN)
            if regs and len(regs) >= _FIRMWARE_LEN:
                firmware = {
                    "software_version": _ascii(regs[0:5]),
                    "inverter_software_version": _ascii(regs[5:10]),
                }
                for key, value in firmware.items():
                    if key in wanted and value:
                        snapshot[key] = value
                self._software_version = firmware["software_version"] or self._software_version

        if wanted & set(_SYSTEM_KEYS):
            regs = await self._client.async_read_holding_block(_SYSTEM_ADDR, _SYSTEM_LEN)
            if regs and len(regs) >= _SYSTEM_LEN:
                snapshot["clock_drift"] = self._clock_drift(regs)

        return snapshot

    @staticmethod
    def _clock_drift(regs: list[int]) -> Optional[int]:
        """Seconds the unit clock runs ahead (+) of Home Assistant's local time."""
        try:
            unit_time = datetime(
                2000 + (regs[0] >> 8), regs[0] & 0xFF, regs[1] >> 8,
                regs[1] & 0xFF, regs[2] >> 8, regs[2] & 0xFF,
            )
        except ValueError:
            return None
        now = dt_util.now().replace(tzinfo=None)
        return int(round((unit_time - now).total_seconds()))

    def _decode_battery(self, r: list[int]) -> dict:
        """Raw logical values from the battery block (coordinator applies scale)."""
        dc_power = _s16(r[0x26])                       # +discharge on the wire
        self._last_dc_power_w = dc_power
        soc_raw = r[0x02]
        self._last_soc = soc_raw * 0.1
        max_charge = self._track_power_cap("max_charge_power", int(r[0x2C]))
        max_discharge = self._track_power_cap("max_discharge_power", int(r[0x2D]))
        volts = _volts_per_bit(r)
        # A unit in tenths of a volt also reports its currents in 0.1 A, not 0.01 A (#1094).
        centiamps = 1 if volts == 1 else 10
        return {
            "battery_voltage": r[0x00] * volts,
            "battery_current": _s16(r[0x01]) * centiamps,
            "battery_soc": soc_raw,
            "min_cell_voltage": r[0x07],
            "max_cell_voltage": r[0x0A],
            "cell_voltage_delta": max(0, r[0x0A] - r[0x07]),
            "min_cell_voltage_pack_id": r[0x05],
            "max_cell_voltage_pack_id": r[0x08],
            "min_cell_temperature": _s16(r[0x0D]),
            "internal_temperature": _s16(r[0x10]),
            "min_cell_temperature_pack_id": r[0x0B],
            "max_cell_temperature_pack_id": r[0x0E],
            "bms_max_charge_current": r[0x11] * centiamps,
            "bms_max_discharge_current": r[0x12] * centiamps,
            "charge_cutoff_voltage": r[0x13] * volts,
            "discharge_cutoff_voltage": r[0x14] * volts,
            "bms_version": r[0x15],
            "battery_module_count": r[0x18],
            "battery_total_energy": r[0x19],
            "battery_soh": r[0x1B],
            "bms_warning_code": _u32(r, 0x1C),
            "bms_fault_code": _u32(r, 0x1E),
            "total_charging_energy": _u32(r, 0x20),
            "total_discharging_energy": _u32(r, 0x22),
            "battery_power": -dc_power,                # Omnibattery: +charge
            "max_charge_power": max_charge,
            "max_discharge_power": max_discharge,
        }

    def _decode_inverter(self, r: list[int]) -> dict:
        ac = _s32(r, 0x0C)                             # +discharge on the wire
        # With the battery at 0 W, AC output is not a discharge: an idle SMILE-G3-T10
        # reports 53-80 W (#1102), and DC solar goes out the same way.
        dc = self._last_dc_power_w
        battery_idle = dc is not None and abs(dc) <= _STANDBY_BAND_W
        if abs(ac) <= _STANDBY_BAND_W or (ac > 0 and battery_idle):
            state = _STATE_STANDBY
        elif ac < 0:
            state = _STATE_CHARGE
        else:
            state = _STATE_DISCHARGE
        return {
            "grid_voltage": r[0x00],
            "grid_current": _s16(r[0x03]),
            "ac_power": ac,                            # shared: +discharge / -charge
            DELIVERED_AC_POWER_KEY: -ac,               # same sign as battery_power
            "grid_frequency": r[0x1C],
            "inverter_state": state,
        }

    def _windowed_efficiency(self, ac_w: int, dc_w: Optional[int]) -> Optional[float]:
        """Conversion efficiency over the last minute of steady one-way flow.

        Discharging: AC out / DC in. Charging: DC in / AC drawn. Unknown below
        ``_EFFICIENCY_MIN_W`` on either side, when the two sides disagree on the
        direction, and until the window spans ``_EFFICIENCY_MIN_SPAN_S``. A change
        of direction or a pause starts a new window.
        """
        now = self._clock()
        if dc_w is None:
            self._eff_window.clear()
            return None
        if ac_w > _EFFICIENCY_MIN_W and dc_w > _EFFICIENCY_MIN_W:
            direction = 1
        elif ac_w < -_EFFICIENCY_MIN_W and dc_w < -_EFFICIENCY_MIN_W:
            direction = -1
        else:
            self._eff_window.clear()
            return None
        if self._eff_window and (self._eff_window[-1][1] > 0) != (direction > 0):
            self._eff_window.clear()
        self._eff_window.append((now, ac_w, dc_w))
        while self._eff_window and now - self._eff_window[0][0] > _EFFICIENCY_WINDOW_S:
            self._eff_window.popleft()
        if now - self._eff_window[0][0] < _EFFICIENCY_MIN_SPAN_S:
            return None
        ac_sum = sum(abs(s[1]) for s in self._eff_window)
        dc_sum = sum(abs(s[2]) for s in self._eff_window)
        ratio = ac_sum / dc_sum if direction > 0 else dc_sum / ac_sum
        return min(100.0, ratio * 100)

    # --- control ------------------------------------------------------------

    def _clamp_net_power(self, net_power_w: int) -> int:
        if net_power_w > 0:
            return min(net_power_w, _HW_MAX_POWER_W, self._dynamic_max_charge_w)
        if net_power_w < 0:
            return -min(-net_power_w, _HW_MAX_POWER_W, self._dynamic_max_discharge_w)
        return 0

    def _track_power_cap(self, key: str, value: int) -> int:
        """Clamp setpoints to the live BMS reading; publish the highest one seen.

        0x012C/0x012D follow the BMS current limit times the pack voltage, so they
        move on nearly every poll while the battery works (2509 W at 98 % SOC,
        3250 W at 41 %). Publishing each read would rewrite the config entry on
        every change; the published ceiling is the highest reading instead, as
        for Anker (#646). The live value, 0 included (a full or empty pack), is
        kept for ``dynamic_*_limit_w`` and the setpoint clamp.
        """
        live = max(0, min(_HW_MAX_POWER_W, value))
        if key == "max_charge_power":
            self._dynamic_max_charge_w = live
            self._rated_charge_w = max(self._rated_charge_w, live)
            return self._rated_charge_w or _HW_MAX_POWER_W
        self._dynamic_max_discharge_w = live
        self._rated_discharge_w = max(self._rated_discharge_w, live)
        return self._rated_discharge_w or _HW_MAX_POWER_W

    def _soc_target(self, net_power_w: int) -> float:
        """SOC target sent with the dispatch; see ``_CHARGE_TARGET_SOC``."""
        if net_power_w > 0:
            return _CHARGE_TARGET_SOC
        if net_power_w < 0:
            return _DISCHARGE_TARGET_SOC
        # Hold: target the current SOC so the unit neither charges nor discharges.
        return self._last_soc if self._last_soc is not None else _DISCHARGE_TARGET_SOC

    async def apply_setpoint(
        self,
        net_power_w: int,
        *,
        mode_hint: Optional[str] = None,
        read_back: bool = True,
    ) -> SetpointResult:
        _ = mode_hint  # sign of net_power_w is authoritative
        if not self.connected:
            return SetpointResult(ok=False, net_power_w=0, confirmed=False,
                                  failure_reason="not_connected")
        self._client.unit_id = self._slave_id

        net = self._clamp_net_power(int(net_power_w))
        wire_w = -net                                    # AlphaESS: +discharge
        block = encode_dispatch(wire_w, self._soc_target(net), _DISPATCH_HOLD_S)
        if not await self._client.async_write_registers(_DISPATCH_ADDR, block):
            return SetpointResult(ok=False, net_power_w=net, confirmed=False,
                                  failure_reason="write_failed")

        self._last_net_power_w = net
        self._last_write_at = self._clock()
        applied = {"commanded_net_power": net, **decode_dispatch(block)}

        if not read_back:
            return SetpointResult(ok=True, net_power_w=net, confirmed=False, applied=applied)

        echo = await self._client.async_read_holding_block(_DISPATCH_ADDR, _DISPATCH_LEN)
        confirmed = bool(echo) and _dispatch_matches(block, echo)
        if echo and not confirmed:
            _LOGGER.warning("AlphaESS dispatch readback mismatch: wrote %s, read %s", block, echo)
        battery_power_w: Optional[int] = None
        inverter = await self._client.async_read_holding_block(_INVERTER_ADDR, _INVERTER_LEN)
        if inverter and len(inverter) >= _INVERTER_LEN:
            battery_power_w = -_s32(inverter, 0x0C)      # delivered AC, +charge
            applied[DELIVERED_AC_POWER_KEY] = battery_power_w
            applied["ac_power"] = -battery_power_w
        return SetpointResult(
            ok=True,
            net_power_w=net,
            confirmed=confirmed,
            exact=confirmed,
            battery_power_w=battery_power_w,
            applied=applied,
        )

    async def write_control(self, key: str, value: int) -> bool:
        # No writable entities: the dispatch block is driven by apply_setpoint only.
        _ = (key, value)
        return False

    def dynamic_charge_limit_w(self, data: dict) -> Optional[int]:
        """The live BMS charge limit (0x012C), so allocation never exceeds what the cells take.

        Unlike the published ceiling this follows every read, 0 included.
        """
        return self._dynamic_max_charge_w if self._last_soc is not None else None

    def dynamic_discharge_limit_w(self, data: dict) -> Optional[int]:
        """The live BMS discharge limit (0x012D)."""
        return self._dynamic_max_discharge_w if self._last_soc is not None else None

    def ac_register_power_w(self, data: dict):
        # ``ac_power`` is +discharge / -charge; the query speaks +charge.
        value = data.get("ac_power")
        return None if value is None else -float(value)

    def net_power_from_data(self, data: dict) -> Optional[int]:
        """Echo of the active command, or None to force a (keep-alive) rewrite."""
        if self._last_net_power_w is None or self._last_write_at is None:
            return None
        if self._clock() - self._last_write_at >= _DISPATCH_REFRESH_S:
            # The dispatch expires after _DISPATCH_HOLD_S; report "unknown" well
            # before that so the control loop rewrites (and so renews) it.
            return None
        try:
            if not int(data["dispatch_active"]):
                return None
            return -int(round(float(data["dispatch_power"])))
        except (KeyError, TypeError, ValueError):
            return self._last_net_power_w

    @property
    def control_dependency_keys(self) -> frozenset:
        return frozenset({
            "battery_soc",
            "battery_power",
            "ac_power",
            DELIVERED_AC_POWER_KEY,
            "max_charge_power",
            "max_discharge_power",
            "internal_temperature",
            "inverter_state",
            "dispatch_active",
            "dispatch_power",
        })

    async def apply_config(
        self,
        *,
        max_soc_pct: float,
        min_soc_pct: float,
        max_charge_power_w: int,
        max_discharge_power_w: int,
    ) -> bool:
        """Nothing to write: SOC limits are enforced in software (``_soc_target``)."""
        _ = (max_soc_pct, min_soc_pct, max_charge_power_w, max_discharge_power_w)
        return True

    async def set_charge_cutoff(self, soc_pct: float) -> bool:
        """Nothing to write: the dispatch always targets 100 % while charging."""
        _ = soc_pct
        return True

    async def standby(self) -> bool:
        """Stop the dispatch: the unit returns to its own EMS."""
        self._client.unit_id = self._slave_id
        ok = await self._client.async_write_registers(_DISPATCH_ADDR, list(_STOP_BLOCK))
        if ok:
            self._last_net_power_w = None
            self._last_write_at = None
        return bool(ok)

    @classmethod
    async def probe(
        cls,
        host: str,
        port: int = 502,
        slave_id: int = DEFAULT_SLAVE_ID,
    ) -> tuple[bool, dict[str, int]]:
        """Check the unit answers and read its live BMS power limits.

        Note: the unit accepts a single Modbus client, so this fails while
        another client (e.g. a running integration) holds the connection.
        """
        client = AlphaEssModbusClient(host, port, slave_id=slave_id, timeout=5.0)
        try:
            if not await client.async_connect():
                return False, {}
            client.unit_id = slave_id
            regs = await client.async_read_holding_block(_BATTERY_ADDR, _BATTERY_LEN)
            if not regs or len(regs) < _BATTERY_LEN:
                return False, {}
            caps: dict[str, int] = {}
            if int(regs[0x2C]) > 0:
                caps["device_max_charge_power"] = max(100, min(_HW_MAX_POWER_W, int(regs[0x2C])))
            if int(regs[0x2D]) > 0:
                caps["device_max_discharge_power"] = max(100, min(_HW_MAX_POWER_W, int(regs[0x2D])))
            return True, caps
        finally:
            await client.async_close()
