"""Zendure SolarFlow local HTTP driver.

Implements BatteryDriver for Zendure SolarFlow devices (4000 Mix Pro, 4000 Mix
AC+, 2400 AC+, 1600 AC+, etc.)
via the local REST API.

One-time device prerequisite:
  Keep HEMS disabled in the Zendure app while Omnibattery is in control.
  With HEMS enabled, the device's smart-matching loop overrides manual power
  setpoints after a few seconds.

Transport: aiohttp polling.
  - Read:  GET  /properties/report  → full property snapshot every poll
  - Write: POST /properties/write   → property dict + optional smartMode

Control mapping (net_power_w sign: +charge / -discharge, same as Marstek convention):
  net > 0  → acMode=1 (charge from grid), inputLimit=power,  smartMode=1
             (smartMode=0 while the off-grid port is on, see apply_setpoint)
  net < 0  → acMode=2 (discharge to home), outputLimit=|power|, smartMode=1
  net == 0 → acMode=2, outputLimit=0, smartMode=1
             (after 15 min held idle: full standby, see _DEEP_STANDBY_AFTER_S)

smartMode=1 on a write keeps the setpoint in RAM instead of flash, so the per-cycle
real-time PD writes don't wear the flash. It obeys the commanded acMode and holds the
setpoint as long as HEMS is DISABLED (required for this integration). With HEMS enabled
the device's smart-matching loop ignores acMode and reverts manual control after ~10-14 s
(the "charge 2 s then back to 0" symptom). smartMode is a sticky device property, so
the per-cycle power loop holds it at 1; config writes (apply_config, write_control)
must send smartMode=0 explicitly to commit to flash and survive reboots.

battery_power is synthesised: outputPackPower − packInputPower
  (+charge: outputPackPower > 0; −discharge: packInputPower > 0)

ac_delivered_power is synthesised: gridInputPower − outputHomePower
  (same sign convention; the exchange at the device's own AC port, which on a
  DC-coupled unit is not battery_power — see _snapshot_from_report)
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import replace
from typing import Any, Optional

import aiohttp

from .base import (
    KEY_MAX_DISCHARGE_POWER,
    BatteryDriver,
    DriverCapabilities,
    DriverContext,
    DriverReconciliation,
    DriverTraits,
    BATTERY_DC_POWER_KEY,
    DELIVERED_AC_POWER_KEY,
    LFP_CELL_VOLTAGE_PROFILE,
    ReadGroup,
    ReconcileState,
    SetpointResult,
    TelemetrySnapshot,
)
from .zendure_flow import ZENDURE_SETUP

_LOGGER = logging.getLogger(__name__)

_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)
# The device's small web server closes idle keep-alive connections and now and
# then rejects a request with 431. Both pass on a second try, so one
# retry keeps a single dropped request from marking the battery unavailable.
# The retry waits a moment first: one sent right after a drop (33 ms) can find
# the server still resetting and fail the same way.
_RETRY_STATUSES = frozenset({431})
_RETRY_EXCEPTIONS = (aiohttp.ServerDisconnectedError, aiohttp.ClientOSError)
_RETRY_DELAY_S = 0.5
_PROBE_TIMEOUT = aiohttp.ClientTimeout(total=5)

# Supported device model identifiers.  The product field of /properties/report
# selects one of these automatically during the config flow; users never need
# to select a Zendure model themselves.
ZENDURE_MODEL_SOLARFLOW_800 = "solarflow_800"
ZENDURE_MODEL_SOLARFLOW_800_PLUS = "solarflow_800_plus"
ZENDURE_MODEL_SOLARFLOW_800_PRO = "solarflow_800_pro"
ZENDURE_MODEL_1600AC_PLUS = "1600ac_plus"
ZENDURE_MODEL_2400AC_PRO = "2400ac_pro"
ZENDURE_MODEL_2400AC_PLUS = "2400ac_plus"
ZENDURE_MODEL_3000MIX_AC_PLUS = "3000mix_ac_plus"
ZENDURE_MODEL_4000MIX_AC_PLUS = "4000mix_ac_plus"
ZENDURE_MODEL_4000MIX_PRO = "4000mix_pro"

# Grid-connected AC limits.  The SolarFlow 800, 800 Plus and 800 Pro all have
# an 800 W grid output; their AC charging input is limited to 1000 W.  The
# report's chargeMaxLimit remains authoritative if it announces a lower cap.
_MODEL_POWER_LIMITS: dict[str, tuple[int, int]] = {
    ZENDURE_MODEL_SOLARFLOW_800: (1000, 800),
    ZENDURE_MODEL_SOLARFLOW_800_PLUS: (1000, 800),
    ZENDURE_MODEL_SOLARFLOW_800_PRO: (1000, 800),
    ZENDURE_MODEL_1600AC_PLUS: (1600, 1600),
    ZENDURE_MODEL_2400AC_PRO: (2400, 2400),
    ZENDURE_MODEL_2400AC_PLUS: (2400, 2400),
    # The 3000 Mix AC+ is AC-coupled only and supports 3 kW in both
    # directions; its report announces chargeMaxLimit 3000.
    ZENDURE_MODEL_3000MIX_AC_PLUS: (3000, 3000),
    # The 4000 Mix AC+ battery/inverter supports 4 kW in both directions.
    # Installation-specific grid limits remain separate system-level settings.
    ZENDURE_MODEL_4000MIX_AC_PLUS: (4000, 4000),
    # The 4000 Mix Pro has the same bidirectional AC envelope as the AC+ model.
    ZENDURE_MODEL_4000MIX_PRO: (4000, 4000),
}

# Keys absent on AC-coupled models (no DC-coupled MPPT, no dedicated
# solar-input port).
_SOLAR_MPPT_KEYS: frozenset[str] = frozenset({
    "solar_power", "mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power",
})
_MPPT_POWER_KEYS: tuple[str, ...] = (
    "mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power",
)
_AC_COUPLED_MODELS: frozenset[str] = frozenset({
    ZENDURE_MODEL_1600AC_PLUS,
    ZENDURE_MODEL_2400AC_PLUS,
    ZENDURE_MODEL_3000MIX_AC_PLUS,
    ZENDURE_MODEL_4000MIX_AC_PLUS,
})
_MPPT_MODELS: frozenset[str] = frozenset({ZENDURE_MODEL_4000MIX_PRO})
# PV-input models whose solarInputPower is independent DC production (issue #556).
_AGGREGATE_PV_MODELS: frozenset[str] = frozenset({
    ZENDURE_MODEL_SOLARFLOW_800,
    ZENDURE_MODEL_SOLARFLOW_800_PLUS,
    ZENDURE_MODEL_SOLARFLOW_800_PRO,
    # SolarFlow 2400 Pro has DC PV inputs reported as solarInputPower (#630).
    ZENDURE_MODEL_2400AC_PRO,
})
# Models proven on hardware to send panel power straight to the house when
# commanded to discharge at min SOC (#848).
_FLOOR_PASSTHROUGH_MODELS: frozenset[str] = frozenset({ZENDURE_MODEL_2400AC_PRO})
# Estimate of the panel power the unit itself keeps while passing through.
_FLOOR_PASSTHROUGH_MARGIN_W = 20
# Panel power this close to the output setpoint may be throttled to it (#1087).
_FLOOR_THROTTLED_RATIO = 0.9
# Lowest setpoint the unit holds at the floor: at 20 W or less it cut its output
# and read 0 W of panels within 7 s, 25 W ran for a minute (#1087).
_FLOOR_PASSTHROUGH_MIN_W = 25
# How long a 0 W panel reading, or the pack helping, is taken as passing (#1087).
_FLOOR_DOUBT_HOLD_S = 120
# AC-coupled models with a PV-IN AC port (#529): an AC PV inverter feeds the
# unit, reported as negative gridOffPower2 while pvacSwitch=1. Same flow as the
# 800's DC PV: into the pack first, the rest out of the AC port.
_PV_IN_AC_MODELS: frozenset[str] = frozenset({
    ZENDURE_MODEL_3000MIX_AC_PLUS,
    ZENDURE_MODEL_4000MIX_AC_PLUS,
})


def _has_solar(model: str, pv_in: bool) -> bool:
    return model in _AGGREGATE_PV_MODELS or (pv_in and model in _PV_IN_AC_MODELS)


def _excluded_sensor_keys(model: str, pv_in: bool) -> frozenset[str]:
    if model not in _AC_COUPLED_MODELS:
        return frozenset()
    if pv_in and model in _PV_IN_AC_MODELS:
        return frozenset(_MPPT_POWER_KEYS)
    return _SOLAR_MPPT_KEYS

# Zendure API property name → logical coordinator key.
_PROP_TO_KEY: dict[str, str] = {
    "electricLevel":    "battery_soc",
    "solarInputPower":  "solar_power",
    "hyperTmp":         "internal_temperature",
    "faultLevel":       "fault_level",
    "acStatus":         "ac_status",
    "remainOutTime":    "remain_discharge_time",
    "packNum":          "pack_count",
    "is_error":         "is_error",
    "outputLimit":      "output_limit",
    "inputLimit":       "input_limit",
    "acMode":           "ac_mode",
    "socSet":           "soc_set",
    "minSoc":           "min_soc",
    "inverseMaxPower":  "inverse_max_power",
    # Off-grid output port mode (3-state enum, confirmed on a 2400 AC+):
    # 0=normal, 1=economy, 2=off. Exposed as a select; write_control sends
    # smartMode=0 so the flash write survives reboots.
    "gridOffMode":      "grid_off_mode",
    # Grid feed-in ("Energy Export" in the Zendure app), 3-state enum confirmed
    # on a 2400 Pro: 0=disabled, 1=allowed, 2=forbidden. Only "allowed" lets PV
    # bypass to the grid once the target SOC is reached (#631).
    "gridReverse":      "grid_reverse",
    # Device's real AC charge ceiling (distinct from inverseMaxPower, which caps
    # discharge/inverter output). Mapped to the control-layer max_charge_power so
    # the coordinator syncs it and PD stops allocating charge the device cannot
    # accept (it hard-clamps charge to this, e.g. 800 W on a 2400 AC+).
    "chargeMaxLimit":   "max_charge_power",
    # Per-MPPT solar inputs, battery voltage, WiFi RSSI and off-grid output are
    # exposed via the same logical keys as the Marstek driver for cross-brand
    # homogeneity (shared translations + dashboard cards). Cell voltages come
    # from packData[], not properties, so they are not mapped here.
    "solarPower1":      "mppt1_power",
    "solarPower2":      "mppt2_power",
    "solarPower3":      "mppt3_power",
    "solarPower4":      "mppt4_power",
    "BatVolt":          "battery_voltage",
    "rssi":             "wifi_signal_strength",
    "gridOffPower":     "ac_offgrid_power",
    # Status LED ring on/off (0/1). The API spec marks it read-only, but the
    # device accepts a write and persists it — exposed as a switch.
    "lampSwitch":       "lamp_switch",
    # 1 = SOC calibration running (zenSDK): the device ignores setpoints and
    # charges itself. Control-only key, no entity (#799).
    "socStatus":        "soc_status",
}

# Reverse map for write_control: logical key → API property name.
_KEY_TO_PROP: dict[str, str] = {v: k for k, v in _PROP_TO_KEY.items()}

_AC_MODE_CHARGE = 1
_AC_MODE_DISCHARGE = 2

# #633: holding a 0 W setpoint keeps the inverter awake (~19 W). After this long
# held idle, write the Gielz1986 zenSDK "full standby" (smartMode=0, both limits
# 0); the next setpoint wakes it, since it carries smartMode=1. Measured on a
# 2400 AC+: state held, bundled 200 W discharge echoed in ~1 s, power at ~7 s.
# ponytail: fixed delay, no option; add one if someone needs another value.
_DEEP_STANDBY_AFTER_S = 15 * 60
_DEEP_STANDBY_PAYLOAD = {"smartMode": 0, "outputLimit": 0, "inputLimit": 0}

# The firmware turns the status LEDs off after a while (seen on hw: on at 30 min,
# off by ~78) while the report keeps lampSwitch=1. Re-writing lampSwitch=1 with
# smartMode=1 lights them again without a flash write (hw 2026-11-24).
# ponytail: fixed period under the shortest seen on-time; tune if LEDs still drop.
_LAMP_REFRESH_S = 20 * 60

# socSet / minSoc are deci-percent on the device (1000 = 100.0%), unlike the
# whole-percent entity definitions and the rest of the integration. Converted on
# read (÷10) and write (×10). Confirmed on a 2400 AC+: writing socSet=100 set the
# device target to 10%, so it refused to charge a battery already above 10%.
_DECIPERCENT_KEYS = frozenset({"soc_set", "min_soc"})

# remainOutTime reports 59940 (999 h, expressed in minutes) when the device is
# idle / not discharging. Surface that as unknown rather than a bogus ~41-day
# duration.
_REMAIN_TIME_SENTINEL = 59940


def _decikelvin_to_c(raw: float) -> float:
    """zenSDK temperatures (hyperTmp, packData[].maxTemp) are deci-Kelvin (#566)."""
    return round((raw - 2731) / 10, 1)

# Per-pack telemetry from packData[] is exposed as `pack{N}_{suffix}` logical
# keys (N is 1-based). They are not in SENSOR_DEFINITIONS — the platform builds
# one PackFieldSensor per (pack, spec) from PACK_FIELD_SPECS at setup, sized to
# the real pack count — so the driver pre-scales the values here (the coordinator
# only scales keys that have a definition). Matches this regex; preserved through
# the read_telemetry key filter even though no definition lists them.
_PACK_KEY_RE = re.compile(r"^pack\d+_")


def _pack_capacity_kwh(pack: dict) -> float | None:
    """Identify nominal pack capacity using Zendure's serial families.

    Reference: Zendure/Zendure-HA, ZendureBattery.get_battery_type in
    custom_components/zendure_ha/device.py. packType alone is ambiguous:
    both a CO4A 1.92 kWh pack and a B-family 8 kWh pack can report 70.
    """
    serial = pack.get("sn")
    if not isinstance(serial, str) or len(serial) < 4:
        return None
    family = serial[0]
    if family == "A":
        return 2.4 if serial[3] == "3" else 0.96
    if family == "B":
        return 8.0 if pack.get("packType") in (70, "70") else 0.96
    return {"C": 1.92, "F": 2.88, "G": 2.88, "J": 2.4}.get(family)


def _reported_capacity_kwh(packs: list[dict], pack_count: int | None) -> float | None:
    """Return a total only when every reported pack can be identified."""
    if not packs or (pack_count is not None and pack_count != len(packs)):
        return None
    capacities = [_pack_capacity_kwh(pack) for pack in packs]
    if any(capacity is None for capacity in capacities):
        return None
    serials = [pack["sn"] for pack in packs]
    if len(set(serials)) != len(serials):
        return None
    return round(sum(capacities), 2)


def _pack_power_w(
    packs: list[dict], pack_count: int | None, battery_power: float
) -> float | None:
    """Return the power at the cells, + charge / - discharge, or None if incomplete.

    ``battery_power`` reads the same as the AC port (#556). The packs meter the
    cells, but without a sign: it comes from each pack's own current, because
    near full one pack can discharge into another, else from ``battery_power``.
    """
    if not packs or (pack_count is not None and pack_count != len(packs)):
        return None
    total = 0
    for pack in packs:
        power = pack.get("power")
        if power is None:
            return None
        # int16, sent as signed or as its unsigned two's complement.
        current = pack.get("batcur") or 0
        sign = (current - 65536 if current > 32767 else current) or battery_power
        if power and not sign:
            return None
        total += abs(power) if sign > 0 else -abs(power)
    return total


# Numeric per-pack sensor fields. Each becomes a sensor entity per pack; sn /
# model / state ride along as attributes on the SoC sensor (see PackFieldSensor).
PACK_FIELD_SPECS: list[dict] = [
    {"suffix": "soc",              "name": "SOC",              "unit": "%",  "device_class": "battery",     "precision": 0, "icon": "mdi:battery"},
    {"suffix": "voltage",          "name": "Voltage",          "unit": "V",  "device_class": "voltage",     "precision": 2},
    {"suffix": "max_cell_voltage", "name": "Max Cell Voltage", "unit": "V",  "device_class": "voltage",     "precision": 3},
    {"suffix": "min_cell_voltage", "name": "Min Cell Voltage", "unit": "V",  "device_class": "voltage",     "precision": 3},
    {"suffix": "temperature",      "name": "Temperature",      "unit": "°C", "device_class": "temperature", "precision": 1},
    {"suffix": "power",            "name": "Power",            "unit": "W",  "device_class": "power",       "precision": 0},
]


# ---------------------------------------------------------------------------
# Entity definitions
# ---------------------------------------------------------------------------
# No "register" or "data_type" fields — the driver maps properties → keys
# directly.  "scale": 1 means the API value is used as-is.

SENSOR_DEFINITIONS: list[dict] = [
    {"key": "battery_soc",          "name": "Battery SOC",              "unit": "%",
     "device_class": "battery",     "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "medium",     "enabled_by_default": True},
    {"key": "solar_power",          "name": "Solar Power",              "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "icon": "mdi:solar-power",     "scan_interval": "high",            "enabled_by_default": True},
    {"key": "battery_power",        "name": "Battery Power",            "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "internal_temperature", "name": "Internal Temperature",     "unit": "°C",
     "device_class": "temperature", "state_class": "measurement",       "scale": 1, "precision": 1,
     "scan_interval": "low",        "enabled_by_default": True},
    {"key": "remain_discharge_time","name": "Remaining Discharge Time", "unit": "min",
     "device_class": "duration",    "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "medium",     "enabled_by_default": False},
    {"key": "fault_level",          "name": "Fault Level",              "unit": None,
     "device_class": None,          "state_class": None,                "scale": 1, "precision": 0,
     "category": "diagnostic",      "scan_interval": "low",             "enabled_by_default": False},
    {"key": "pack_count",           "name": "Battery Pack Count",       "unit": None,
     "device_class": None,          "state_class": None,                "scale": 1, "precision": 0,
     "scan_interval": "low",        "enabled_by_default": False},
    {"key": "output_limit",         "name": "Output Limit",             "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "medium",     "enabled_by_default": False},
    {"key": "input_limit",          "name": "Input Limit",              "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "medium",     "enabled_by_default": False},
    {"key": "ac_mode",              "name": "AC Mode",                  "unit": None,
     "device_class": None,          "state_class": None,                "scale": 1, "precision": 0,
     "scan_interval": "medium",     "enabled_by_default": False},
    # Reused Marstek logical keys (shared translations + dashboard cards).
    {"key": "mppt1_power",          "name": "MPPT1 Power",              "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "mppt2_power",          "name": "MPPT2 Power",              "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "mppt3_power",          "name": "MPPT3 Power",              "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "mppt4_power",          "name": "MPPT4 Power",              "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "battery_voltage",      "name": "Battery Voltage",          "unit": "V",
     "device_class": "voltage",     "state_class": "measurement",       "scale": 0.01, "precision": 1,
     "scan_interval": "medium",     "enabled_by_default": True},
    {"key": "ac_offgrid_power",     "name": "AC Offgrid Power",         "unit": "W",
     "device_class": "power",       "state_class": "measurement",       "scale": 1, "precision": 0,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "max_cell_voltage",     "name": "Max Cell Voltage",         "unit": "V",
     "device_class": "voltage",     "state_class": "measurement",       "scale": 0.01, "precision": 3,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "min_cell_voltage",     "name": "Min Cell Voltage",         "unit": "V",
     "device_class": "voltage",     "state_class": "measurement",       "scale": 0.01, "precision": 3,
     "scan_interval": "high",       "enabled_by_default": True},
    {"key": "wifi_signal_strength", "name": "WiFi Signal Strength",     "unit": "dBm",
     "device_class": "signal_strength", "state_class": "measurement",   "scale": 1, "precision": 0,
     "category": "diagnostic",      "scan_interval": "low",             "enabled_by_default": True},
    # Shared with Indevolt: the panel card shows a chip while not "active" (#799).
    {"key": "control_status",       "name": "Control Status",           "data_type": "char",
     "icon": "mdi:remote",          "category": "diagnostic",           "scan_interval": "high",
     "enabled_by_default": True},
]

NUMBER_DEFINITIONS: list[dict] = [
    {"key": "soc_set",          "name": "Target SOC",           "unit": "%",
     "device_class": "battery", "min": 70,   "max": 100, "step": 1,
     "scale": 1, "precision": 0, "scan_interval": "low",  "enabled_by_default": True},
    {"key": "min_soc",          "name": "Minimum SOC",          "unit": "%",
     "device_class": "battery", "min": 5,    "max": 50,  "step": 1,
     "scale": 1, "precision": 0, "scan_interval": "low",  "enabled_by_default": True},
    {"key": "inverse_max_power","name": "Max Inverter Output",  "unit": "W",
     "canonical_key": KEY_MAX_DISCHARGE_POWER,
     "device_class": "power",   "min": 100,  "max": 2400,"step": 10,
     "scale": 1, "precision": 0, "scan_interval": "low",  "enabled_by_default": True},
]

SELECT_DEFINITIONS: list[dict] = [
    # Off-grid output port mode. "options" maps the canonical option key (localised
    # via translations) to the device's gridOffMode wire value. No "scale" — the
    # coordinator stores the raw enum value, which current_option matches back.
    {"key": "grid_off_mode", "name": "Off-Grid Mode",
     "options": {"normal": 0, "economy": 1, "off": 2},
     "scan_interval": "low", "enabled_by_default": True},
    {"key": "grid_reverse", "name": "Energy Export",
     "options": {"disabled": 0, "allowed": 1, "forbidden": 2},
     "scan_interval": "low", "enabled_by_default": True},
]

SWITCH_DEFINITIONS: list[dict] = [
    # Status LED ring. lampSwitch=1 on / 0 off. write_control sends smartMode=0
    # so the flash write survives reboots (same as the config writes).
    {"key": "lamp_switch", "name": "Status LEDs", "command_on": 1, "command_off": 0,
     "icon": "mdi:led-on", "scan_interval": "low", "enabled_by_default": True},
]


def _number_definitions_for_model(model: str) -> list[dict]:
    """Return model-specific Zendure number limits without mutating globals."""
    max_discharge_power = zendure_power_limits(model)[1]
    return [
        (
            {**definition, "max": max_discharge_power}
            if definition["key"] == "inverse_max_power"
            else definition
        )
        for definition in NUMBER_DEFINITIONS
    ]


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

class ZendureLocalDriver(BatteryDriver):
    """Local HTTP driver for a single Zendure SolarFlow device."""

    BRAND = "zendure"
    SETUP = ZENDURE_SETUP
    TRAITS = DriverTraits(
        supports_voltage_taper=False,
        device_owns_initial_config=True,
        ip_addressed=True,
        cutoff_without_inverter_state=True,
        capacity_field="optional",
        min_soc_range=(5, 50, 12),
    )
    LABEL = "Zendure SolarFlow"
    MANUFACTURER = "Zendure"
    DEFAULT_MODEL = "Zendure"

    @classmethod
    def from_config(cls, battery_config, context: DriverContext) -> "ZendureLocalDriver":
        # Zendure's caps are read-only device traits, not writable registers. The
        # capability must stay the hardware ceiling (driver default) - feeding the
        # user-tunable max_charge_power here would trap the soft-max slider's
        # native_max at the saved value and re-clamp the apply path below it. The
        # user's runtime ceiling is enforced via coordinator.max_charge_power
        # instead (soft-max entity + device chargeMaxLimit sync).
        return cls(
            battery_config["host"],
            port=battery_config["port"],
            model=battery_config.get("zendure_model", ZENDURE_MODEL_2400AC_PRO),
        )

    def coordinator_attributes(self) -> dict:
        return {"zendure_model": self._model}

    def reconcile(
        self, data, *, reason, state: ReconcileState | None = None
    ) -> DriverReconciliation | None:
        """Promote a legacy entry to the detected model; follow the device's values."""
        if state is None:
            return None
        if reason == "connect":
            return self._reconcile_detected_model(state)
        if reason == "poll":
            return self._reconcile_reported_limits(data, state)
        return None

    def _reconcile_detected_model(
        self, state: ReconcileState
    ) -> DriverReconciliation | None:
        detected_model = self.model_key
        if not detected_model:
            return None
        caps = self._capabilities
        model_changed = detected_model != state.attributes.get("zendure_model")
        charge_cap_changed = state.device_max_charge_power != caps.max_charge_power_w
        discharge_cap_changed = (
            state.device_max_discharge_power != caps.max_discharge_power_w
        )
        if not (model_changed or charge_cap_changed or discharge_cap_changed):
            return None
        persist: dict = {}
        if model_changed:
            persist["zendure_model"] = detected_model
        if charge_cap_changed:
            persist["device_max_charge_power"] = caps.max_charge_power_w
        if discharge_cap_changed:
            persist["device_max_discharge_power"] = caps.max_discharge_power_w
        return DriverReconciliation(
            device_max_charge_power=(
                caps.max_charge_power_w if charge_cap_changed else None
            ),
            device_max_discharge_power=(
                caps.max_discharge_power_w if discharge_cap_changed else None
            ),
            attributes={"zendure_model": detected_model} if model_changed else {},
            persist=persist,
            definitions_changed=model_changed,
            message=(
                "Synchronized Zendure device profile %s (%d W charge / %d W discharge)"
                % (detected_model, caps.max_charge_power_w, caps.max_discharge_power_w)
            ),
        )

    def _reconcile_reported_limits(
        self, data, state: ReconcileState
    ) -> DriverReconciliation | None:
        """Adopt inverseMaxPower as the discharge cap, soc_set/min_soc as SOC limits."""
        if not data:
            return None
        configured_discharge = None
        persist: dict = {}
        message = None
        reported_limit = data.get("inverse_max_power")
        if reported_limit is not None:
            try:
                reported_limit = int(reported_limit)
            except (TypeError, ValueError):
                reported_limit = 0
            if (
                reported_limit > 0
                and reported_limit != state.configured_max_discharge_power
            ):
                configured_discharge = reported_limit
                persist["max_discharge_power"] = reported_limit
                message = "Synchronized Zendure inverseMaxPower %d W → %d W" % (
                    min(
                        state.device_max_discharge_power,
                        state.configured_max_discharge_power,
                    ),
                    min(state.device_max_discharge_power, reported_limit),
                )
        # Registerless: the device SOC ceiling/floor are soc_set / min_soc, not
        # charging_/discharging_cutoff_capacity, so adopt them as max_soc/min_soc.
        max_soc = int(data["soc_set"]) if "soc_set" in data else None
        min_soc = int(data["min_soc"]) if "min_soc" in data else None
        if configured_discharge is None and max_soc is None and min_soc is None:
            return None
        return DriverReconciliation(
            configured_max_discharge_power=configured_discharge,
            max_soc=max_soc,
            min_soc=min_soc,
            persist=persist,
            message=message,
        )

    def __init__(
        self,
        host: str,
        *,
        port: int = 80,
        model: str = ZENDURE_MODEL_2400AC_PRO,
        max_charge_power_w: int | None = None,
        max_discharge_power_w: int | None = None,
        session: Optional[aiohttp.ClientSession] = None,
    ) -> None:
        """Build the driver.

        ``session`` is injectable so unit tests can supply a fake; production
        passes None and the driver creates its own aiohttp.ClientSession on
        the first connect() call.
        """
        self._host = host
        self._port = port
        self._base_url = f"http://{host}" if port == 80 else f"http://{host}:{port}"
        self._owns_session = session is None
        self._session: Optional[aiohttp.ClientSession] = session
        self._connected = False
        self._shutting_down = False
        # gridOffMode normal (0) or economy (1); refreshed on every poll (#882).
        self._offgrid_port_on = False
        # PV-IN AC switched on (pvacSwitch=1, #529); refreshed on every report.
        self._pv_in = False
        # Monotonic start of the current held-idle stretch (#633), None if not idle.
        self._idle_since: float | None = None
        # Monotonic start of the doubtful panel readings at min SOC (#1087).
        self._floor_doubt_since: float | None = None
        # Monotonic time of the last status-LED refresh, None until the first poll.
        self._lamp_refreshed_at: float | None = None
        self._sn: Optional[str] = None  # populated from first GET response
        self._product: Optional[str] = None  # device model from the report root
        self._model = model
        self._max_charge_power_override = max_charge_power_w is not None
        self._max_discharge_power_override = max_discharge_power_w is not None

        default_charge_power, default_discharge_power = zendure_power_limits(model)
        self._capabilities = DriverCapabilities(
            hardware_soc_cutoff=True,    # minSoc + socSet exist on the device
            has_force_mode=False,        # no explicit force_mode register; control via limits
            push_telemetry=False,        # HTTP poll, not MQTT push
            max_charge_power_w=(
                default_charge_power if max_charge_power_w is None else max_charge_power_w
            ),
            max_discharge_power_w=(
                default_discharge_power if max_discharge_power_w is None else max_discharge_power_w
            ),
            has_mppt_pv=model in _MPPT_MODELS,
            mppt_power_keys=(
                () if model in _AC_COUPLED_MODELS else _MPPT_POWER_KEYS
            ),
            has_solar_telemetry=_has_solar(model, self._pv_in),
            has_alarm_registers=True,    # faultLevel + is_error
            has_rs485_control=False,
            has_energy_counters=False,   # no kWh / capacity in the report; synthesised
            has_nominal_capacity=False,  # derived from packs; allow a configured override
            has_daily_energy_counters=False,
            setpoint_confirm_reliable=False,  # HTTP report echoes the previous limit for ~2 s
            independent_power_planes=False,  # AC and cell power read identical (#556)
            dc_power_measured=True,      # sum of the packs, battery_dc_power
            actuator_latency_s=3.0,      # HTTP write + ~2-3 s engage/echo latency
            cell_voltage_profile=LFP_CELL_VOLTAGE_PROFILE,  # publishes max_cell_voltage
        )

        _excluded = _excluded_sensor_keys(model, self._pv_in)
        _sensor_defs = [d for d in SENSOR_DEFINITIONS if d["key"] not in _excluded]
        _number_defs = _number_definitions_for_model(model)

        self._definitions: dict[str, list[dict]] = {
            "sensor":        _sensor_defs,
            "number":        _number_defs,
            "select":        SELECT_DEFINITIONS,
            "switch":        SWITCH_DEFINITIONS,
            "binary_sensor": [],
            "button":        [],
            "all":           _sensor_defs + _number_defs + SELECT_DEFINITIONS + SWITCH_DEFINITIONS,
        }

        # Single read group: one HTTP GET returns all properties, so there is
        # no benefit to splitting by scan_interval (that would cause multiple
        # round-trips per poll cycle).  The coordinator gates per-key by its
        # own scan_interval schedule, but we return all keys every call.
        self._read_groups: list[ReadGroup] = [
            ReadGroup(
                scan_interval="high",
                keys=tuple(d["key"] for d in self._definitions["all"]),
            )
        ]

    # --- entity definitions -------------------------------------------------
    # Same pattern as MarstekModbusDriver; coordinator and platforms read these
    # back instead of branching on a version string.

    @property
    def sensor_definitions(self) -> list[dict]:
        return self._definitions["sensor"]

    @property
    def number_definitions(self) -> list[dict]:
        return self._definitions["number"]

    @property
    def select_definitions(self) -> list[dict]:
        return self._definitions["select"]

    @property
    def switch_definitions(self) -> list[dict]:
        return self._definitions["switch"]

    @property
    def binary_sensor_definitions(self) -> list[dict]:
        return self._definitions["binary_sensor"]

    @property
    def button_definitions(self) -> list[dict]:
        return self._definitions["button"]

    @property
    def all_definitions(self) -> list[dict]:
        return self._definitions["all"]

    @property
    def pack_field_specs(self) -> list[dict]:
        """Numeric per-pack sensor fields (see PACK_FIELD_SPECS).

        The sensor platform reads this back to build one entity per (pack, field),
        sized to the live pack count. Empty on the base class, so brands that
        don't expose packs get no per-pack entities.
        """
        return PACK_FIELD_SPECS

    # --- identity -----------------------------------------------------------

    @property
    def capabilities(self) -> DriverCapabilities:
        return self._capabilities

    @property
    def model_label(self) -> Optional[str]:
        return self._product

    @property
    def serial(self) -> Optional[str]:
        return self._sn

    @property
    def model_key(self) -> str:
        """Return the normalized model profile used by the driver."""
        return self._model

    # --- connection lifecycle -----------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> bool:
        """Open an HTTP session and verify the device responds."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            self._owns_session = True

        data = await self._get_report()
        if data is None:
            self._connected = False
            return False

        self._sn = data.get("sn")
        self._product = data.get("product")
        self._update_model_from_product(self._product)
        self._update_pv_in(data.get("properties", {}))
        self._connected = True
        _LOGGER.info("Connected to Zendure device at %s (sn=%s)", self._base_url, self._sn)
        return True

    async def close(self) -> None:
        """Close the HTTP session."""
        self._connected = False
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def set_shutting_down(self, value: bool) -> None:
        self._shutting_down = value

    # --- telemetry (read) ---------------------------------------------------

    @property
    def read_groups(self) -> list[ReadGroup]:
        return self._read_groups

    async def read_telemetry(self, keys: Optional[list[str]] = None) -> TelemetrySnapshot:
        """Fetch /properties/report and return a logical-key snapshot.

        One HTTP GET always returns all properties, so the ``keys`` filter is
        applied after mapping rather than before the request.  battery_power is
        synthesised from outputPackPower and packInputPower so the coordinator
        and control loop see the same signed convention as Marstek
        (+charge / −discharge).
        """
        data = await self._get_report()
        if data is None:
            return {}

        if self._sn is None:
            self._sn = data.get("sn")
        if self._product is None:
            self._product = data.get("product")
        self._update_model_from_product(self._product)
        self._update_pv_in(data.get("properties", {}))

        snapshot = self._snapshot_from_report(data)
        await self._maybe_deep_standby(data.get("properties", {}))
        await self._maybe_refresh_lamp(data.get("properties", {}))

        if keys is not None:
            # max_charge_power is a control attribute (it drives PD allocation),
            # not an entity, so it is never in the requested key list — keep it
            # regardless so the coordinator syncs the device's real charge cap.
            snapshot = {
                k: v for k, v in snapshot.items()
                if k in keys
                or k in ("max_charge_power", "battery_total_energy", DELIVERED_AC_POWER_KEY, BATTERY_DC_POWER_KEY, "soc_status")
                or _PACK_KEY_RE.match(k)
            }

        return snapshot

    async def _maybe_deep_standby(self, props: dict) -> None:
        """Full standby once the device has held a 0 W setpoint for 15 min (#633).

        Judged on the fresh report, so it also arms after a restart. Any plain
        idle hold qualifies: no pack or solar power, off-grid port off (#882 loads),
        not calibrating. PV units wake their MPPT on their own at dawn while still
        in smartMode=0. Once written the report shows smartMode=0, which ends the
        stretch, so it fires once per idle period.
        """
        held_idle = (
            not self._shutting_down
            and props.get("acMode") == _AC_MODE_DISCHARGE
            and props.get("outputLimit") == 0
            and props.get("smartMode") == 1
            and not props.get("packInputPower")
            and not props.get("outputPackPower")
            and not props.get("solarInputPower")
            and not self._offgrid_port_on
            and props.get("socStatus") != 1
        )
        if not held_idle:
            self._idle_since = None
            return
        now = time.monotonic()
        if self._idle_since is None:
            self._idle_since = now
            return
        if now - self._idle_since < _DEEP_STANDBY_AFTER_S:
            return
        self._idle_since = None
        if await self._post_write(dict(_DEEP_STANDBY_PAYLOAD)):
            _LOGGER.info("Zendure %s: idle 15 min, full standby", self._base_url)

    async def _maybe_refresh_lamp(self, props: dict) -> None:
        """Re-assert lampSwitch=1 every 20 min so the firmware keeps the LEDs lit.

        Skipped while the user has them off, in smartMode=0 (full standby or a
        #882 off-grid charge: a smartMode=1 write would undo either) and with
        the off-grid port on.
        """
        if (
            self._shutting_down
            or props.get("lampSwitch") != 1
            or props.get("smartMode") != 1
            or self._offgrid_port_on
        ):
            return
        now = time.monotonic()
        if self._lamp_refreshed_at is None:
            self._lamp_refreshed_at = now
            return
        if now - self._lamp_refreshed_at < _LAMP_REFRESH_S:
            return
        self._lamp_refreshed_at = now
        await self._post_write({"lampSwitch": 1, "smartMode": 1})

    def _snapshot_from_report(self, data: dict) -> TelemetrySnapshot:
        """Map a /properties/report payload to a logical-key snapshot.

        Shared by read_telemetry and the apply_setpoint readback echo so the
        property→key mapping, unit scaling, packData cell voltages and the
        synthesised battery_power stay in one place.
        """
        props = data.get("properties", {})
        self._offgrid_port_on = props.get("gridOffMode") in (0, 1)
        snapshot: TelemetrySnapshot = {}
        for prop, key in _PROP_TO_KEY.items():
            if prop in props:
                snapshot[key] = props[prop]

        snapshot["control_status"] = (
            "soc_calibration" if props.get("socStatus") == 1 else "active"
        )

        # socSet/minSoc arrive in deci-percent; expose as whole percent.
        for key in _DECIPERCENT_KEYS:
            if snapshot.get(key) is not None:
                snapshot[key] = snapshot[key] / 10

        # PV-IN AC (#529): the inverter on that port is gridOffPower2, negative
        # while it delivers. solarInputPower is the DC input, always 0 here.
        if self._pv_in and self._model in _PV_IN_AC_MODELS:
            pv_in_w = props.get("gridOffPower2")
            snapshot["solar_power"] = (
                max(0, -pv_in_w)
                if isinstance(pv_in_w, (int, float)) and not isinstance(pv_in_w, bool)
                else None
            )

        # hyperTmp is deci-Kelvin (zenSDK); the offset can't ride the entity
        # scale, so convert here (entity scale is 1).
        if snapshot.get("internal_temperature") is not None:
            snapshot["internal_temperature"] = _decikelvin_to_c(snapshot["internal_temperature"])

        # BatVolt (centi-volt) is returned raw; the coordinator applies the
        # ×0.01 scale from the entity definition. Scaling here would double it.

        # remainOutTime reports a 999 h sentinel when idle / not discharging;
        # surface as unknown (None) rather than a bogus ~41-day duration.
        remain = snapshot.get("remain_discharge_time")
        if remain is not None and remain >= _REMAIN_TIME_SENTINEL:
            snapshot["remain_discharge_time"] = None

        # Device-level cell-voltage extremes from packData[] (raw centi-volt;
        # the coordinator applies the ×0.01 scale from the entity definition).
        packs = data.get("packData") or []
        # Publish None for an incomplete/unknown pack list rather than retaining
        # a stale total after packs change. A manual capacity still overrides it.
        snapshot["battery_total_energy"] = _reported_capacity_kwh(
            packs, props.get("packNum")
        )
        max_vols = [p["maxVol"] for p in packs if p.get("maxVol")]
        min_vols = [p["minVol"] for p in packs if p.get("minVol")]
        if max_vols:
            snapshot["max_cell_voltage"] = max(max_vols)
        if min_vols:
            snapshot["min_cell_voltage"] = min(min_vols)

        # Per-pack telemetry → pack{N}_* logical keys (1-based). Pre-scaled here
        # because these keys have no entity definition for the coordinator to
        # scale (voltages/temps are centi-units; soc/power are already correct).
        # sn / model / state ride along for the SoC sensor's attributes.
        for idx, pack in enumerate(packs, start=1):
            prefix = f"pack{idx}_"
            if pack.get("socLevel") is not None:
                snapshot[prefix + "soc"] = pack["socLevel"]
            if pack.get("totalVol") is not None:
                snapshot[prefix + "voltage"] = round(pack["totalVol"] / 100, 2)
            if pack.get("maxVol") is not None:
                snapshot[prefix + "max_cell_voltage"] = round(pack["maxVol"] / 100, 3)
            if pack.get("minVol") is not None:
                snapshot[prefix + "min_cell_voltage"] = round(pack["minVol"] / 100, 3)
            if pack.get("maxTemp") is not None:
                snapshot[prefix + "temperature"] = _decikelvin_to_c(pack["maxTemp"])
            if pack.get("power") is not None:
                snapshot[prefix + "power"] = pack["power"]
            if pack.get("sn") is not None:
                snapshot[prefix + "sn"] = pack["sn"]
            if pack.get("packType") is not None:
                snapshot[prefix + "model"] = pack["packType"]
            if pack.get("state") is not None:
                snapshot[prefix + "state"] = pack["state"]

        # Synthesise signed battery_power: +charge / −discharge.
        pack_in = props.get("packInputPower", 0)
        out_pack = props.get("outputPackPower", 0)
        snapshot["battery_power"] = out_pack - pack_in
        snapshot[BATTERY_DC_POWER_KEY] = _pack_power_w(
            packs, props.get("packNum"), out_pack - pack_in
        )

        # battery_power is cell-side: on a unit with PV on its own DC bus it reads
        # "charging" from the sun with nothing crossing the AC port, so consumers
        # that fall back to it bill the array to the house (issue #453). The AC
        # port is measured separately, so publish it under the contract key.
        # Both terms are required: a limit is a command, not a measurement. None
        # on an incomplete report, because coordinator.data is merged and never
        # expires — omitting would leave the previous reading standing as fresh.
        ac_out = props.get("outputHomePower")
        ac_in = props.get("gridInputPower")
        if all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
            for v in (ac_out, ac_in)
        ):
            snapshot[DELIVERED_AC_POWER_KEY] = ac_in - ac_out
        else:
            snapshot[DELIVERED_AC_POWER_KEY] = None
        return snapshot

    def _update_model_from_product(self, product: str | None) -> None:
        """Adopt an explicitly recognised product profile from the report.

        Older entries may have been created before a product had a dedicated
        profile and therefore start as ``2400ac_plus``. The 3000 Mix and
        4000 Mix models are already reachable through the same API, so promote
        that legacy entry as soon as its product identifier is observed.
        Explicit constructor limits remain authoritative for tests and callers
        that deliberately supplied an envelope.
        """
        if not product:
            return
        detected = detect_model(product)
        if detected == self._model:
            return
        if detected not in {
            ZENDURE_MODEL_3000MIX_AC_PLUS,
            ZENDURE_MODEL_4000MIX_AC_PLUS,
            ZENDURE_MODEL_4000MIX_PRO,
        }:
            return

        self._model = detected
        default_charge_power, default_discharge_power = zendure_power_limits(detected)
        self._capabilities = replace(
            self._capabilities,
            max_charge_power_w=(
                self._capabilities.max_charge_power_w
                if self._max_charge_power_override
                else default_charge_power
            ),
            max_discharge_power_w=(
                self._capabilities.max_discharge_power_w
                if self._max_discharge_power_override
                else default_discharge_power
            ),
            has_mppt_pv=detected in _MPPT_MODELS,
            mppt_power_keys=(
                () if detected in _AC_COUPLED_MODELS else _MPPT_POWER_KEYS
            ),
            has_solar_telemetry=_has_solar(detected, self._pv_in),
        )

        # The AC+ profile omits DC MPPT entities; the Pro profile exposes them.
        # Rebuild the definitions/read group so promotion remains correct if an
        # entry was instantiated with the old generic profile.
        self._rebuild_definitions()

    def _update_pv_in(self, props: dict) -> None:
        """Follow pvacSwitch: PV-IN AC counts as solar only while it is on (#529).

        A Mix AC+ with nothing on PV-IN must not become a permanent 0 W solar
        source. Entities are created at setup (connect() runs first), so a later
        switch change shows its solar entity after a reload.
        """
        if "pvacSwitch" not in props:
            return
        pv_in = props["pvacSwitch"] == 1
        if pv_in == self._pv_in:
            return
        self._pv_in = pv_in
        self._capabilities = replace(
            self._capabilities,
            has_solar_telemetry=_has_solar(self._model, pv_in),
        )
        self._rebuild_definitions()

    def _rebuild_definitions(self) -> None:
        excluded = _excluded_sensor_keys(self._model, self._pv_in)
        sensor_defs = [d for d in SENSOR_DEFINITIONS if d["key"] not in excluded]
        self._definitions["sensor"] = sensor_defs
        number_defs = _number_definitions_for_model(self._model)
        self._definitions["number"] = number_defs
        self._definitions["all"] = (
            sensor_defs
            + number_defs
            + SELECT_DEFINITIONS
            + SWITCH_DEFINITIONS
        )
        self._read_groups = [
            ReadGroup(
                scan_interval="high",
                keys=tuple(d["key"] for d in self._definitions["all"]),
            )
        ]

    # --- control (write) ----------------------------------------------------

    async def apply_setpoint(
        self,
        net_power_w: int,
        *,
        mode_hint: Optional[str] = None,
        read_back: bool = True,
    ) -> SetpointResult:
        """Translate a signed net power into Zendure's acMode + limit properties.

        smartMode=1 is included in every setpoint write so the real-time PD
        writes land in RAM rather than flash — the controller rewrites the
        setpoint frequently, and wearing the flash on every cycle would shorten
        device life. With HEMS DISABLED (a prerequisite for this integration)
        smartMode=1 still obeys the commanded acMode and holds the setpoint
        indefinitely (verified on a 2400 AC+). The acMode-ignoring "auto /
        smart-matching" behavior only appears when HEMS is enabled, where its
        loop reverts manual control after ~10-14 s. Config writes (apply_config,
        write_control) send smartMode=0 so they commit to flash and survive
        reboots — smartMode is sticky, so they can't rely on omitting it (the
        power loop leaves the device in smartMode=1).

        Exception (#882, verified on a 2400 AC+): with the off-grid port in
        normal or economy mode and a load on it, a smartMode=1 charge goes to
        bypass (pass=3): the grid feeds only the off-grid load and the pack
        gets 0 W. The same write with smartMode=0 charges. So a charge sends
        smartMode=0 while the port is on, at the cost of a likely flash write
        per charge setpoint change (RAM vs flash is not observable through the
        API). Discharge with smartMode=1 is unaffected.
        """
        # A new command restarts the idle count: the report still echoes the
        # previous setpoint for ~2 s, so a poll in between must not look idle.
        self._idle_since = None
        if net_power_w > 0:
            power = min(net_power_w, self._capabilities.max_charge_power_w)
            payload: dict[str, Any] = {
                "acMode": _AC_MODE_CHARGE, "inputLimit": power,
                "smartMode": 0 if self._offgrid_port_on else 1,
            }
            applied_net = power
        elif net_power_w < 0:
            power = min(-net_power_w, self._capabilities.max_discharge_power_w)
            payload = {"acMode": _AC_MODE_DISCHARGE, "outputLimit": power, "smartMode": 1}
            applied_net = -power
        else:
            power = 0
            payload = {"acMode": _AC_MODE_DISCHARGE, "outputLimit": 0, "smartMode": 1}
            applied_net = 0

        ok = await self._post_write(payload)
        if not ok:
            return SetpointResult(
                ok=False, net_power_w=applied_net, confirmed=False,
                failure_reason="http_write_failed",
            )

        # Echo the written state (minus smartMode) for the coordinator's cache.
        applied: dict[str, Any] = {k: v for k, v in payload.items() if k != "smartMode"}

        if not read_back:
            return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False, applied=applied)

        # The device does not apply a write to its reported properties
        # immediately: measured on a 2400 AC+, acMode/inputLimit/outputLimit
        # still echo the *previous* command at 0.5–1.0 s and only reflect the
        # new one at ~2 s. Reading back too early compares the just-sent
        # setpoint against stale values and falsely reports ack_mismatch every
        # cycle. Settle past the observed apply latency before reading back.
        await asyncio.sleep(2.5)

        data = await self._get_report()
        if data is None:
            return SetpointResult(
                ok=True, net_power_w=applied_net, confirmed=False,
                failure_reason="feedback_timeout", applied=applied,
            )

        props = data.get("properties", {})

        # The device clamps inputLimit/outputLimit to its own charge/discharge
        # caps (chargeMaxLimit / inverseMaxPower), so an exact == against the
        # commanded power reports ack_mismatch whenever the setpoint exceeds the
        # cap — even though the write was accepted. Confirm against the clamped
        # value the device will actually honour.
        if net_power_w > 0:
            cap = props.get("chargeMaxLimit", power)
            confirmed = props.get("inputLimit") == min(power, cap)
        elif net_power_w < 0:
            cap = props.get("inverseMaxPower", power)
            confirmed = props.get("outputLimit") == min(power, cap)
        else:
            confirmed = props.get("outputLimit") == 0

        # Full snapshot echo so the coordinator cache reflects the readback.
        echo = self._snapshot_from_report(data)
        # Capacity is merged during polling, where the configured override is
        # applied. A setpoint echo must not bypass that override.
        echo.pop("battery_total_energy", None)
        battery_power = echo["battery_power"]

        return SetpointResult(
            ok=True,
            net_power_w=applied_net,
            confirmed=confirmed,
            battery_power_w=battery_power,
            applied=echo,
        )

    async def write_control(self, key: str, value: int) -> bool:
        """Write a single logical control property by key (entity-write path).

        smartMode=0: user-facing configuration writes (soc_set, min_soc,
        inverse_max_power, grid_off_mode, grid_reverse) must persist across reboots. smartMode
        is a sticky device property and the per-cycle power loop holds it at 1
        (RAM), so omitting it here would inherit that 1 and land the config in
        RAM, lost on the next reboot. Set it to 0 explicitly to commit to flash.
        """
        prop = _KEY_TO_PROP.get(key)
        if prop is None:
            _LOGGER.debug("ZendureLocalDriver: no property mapping for key %r", key)
            return False
        if key in _DECIPERCENT_KEYS:
            value = int(round(value * 10))  # whole percent → device deci-percent
        return await self._post_write({prop: value, "smartMode": 0})

    def net_power_from_data(self, data: dict):
        ac_mode = data.get("ac_mode")
        if ac_mode is None:
            return None
        if int(ac_mode) == _AC_MODE_CHARGE:
            limit = data.get("input_limit")
            return int(limit) if limit is not None else None
        # _AC_MODE_DISCHARGE or idle: output_limit (0 = idle/hold)
        limit = data.get("output_limit")
        return -int(limit) if limit is not None else None

    def is_self_managed(self, data: dict) -> bool:
        # socStatus 1 = the device is calibrating its SOC and ignores setpoints.
        return data.get("soc_status") == 1

    def device_max_soc(self, data: dict) -> float | None:
        if "soc_set" not in data:
            return None
        value = data["soc_set"]
        # A published-but-unknown Target SOC (None) still counts as "the device
        # keeps its own ceiling"; 0.0 is the placeholder for that case.
        return 0.0 if value is None else float(value)

    def floor_passthrough_w(self, data: dict) -> Optional[int]:
        if self._model not in _FLOOR_PASSTHROUGH_MODELS:
            return None
        solar = data.get("solar_power")
        if not isinstance(solar, (int, float)) or isinstance(solar, bool):
            return None
        passthrough = max(0, int(solar) - _FLOOR_PASSTHROUGH_MARGIN_W)
        # After a setpoint change the unit throttles its panels to the setpoint for
        # about a minute (#1087). Such a reading is no measure of the sun, so keep
        # the current output while the pack adds nothing to it.
        output = -(self.net_power_from_data(data) or 0)
        battery = data.get("battery_power")
        pack_idle = battery is not None and battery >= 0
        soc, own_floor = data.get("battery_soc"), data.get("min_soc")
        if output > 0 and soc is not None and own_floor is not None and soc <= own_floor:
            # At its own min SOC the unit gives what its panels give and leaves the
            # pack alone, so ask for more than the sun: asking for less throttles
            # the panels, and the reading then hides the sun that is lost (#1087).
            if solar > 0 and pack_idle:
                self._floor_doubt_since = None
            elif self._floor_doubt_since is None:
                self._floor_doubt_since = time.monotonic()
            doubt = self._floor_doubt_since
            if doubt is None or time.monotonic() - doubt < _FLOOR_DOUBT_HOLD_S:
                return max(0, int(solar)) + _FLOOR_PASSTHROUGH_MIN_W
        else:
            self._floor_doubt_since = None
        if output > 0 and pack_idle and solar >= _FLOOR_THROTTLED_RATIO * output:
            passthrough = max(passthrough, output)
        # While running, a dip in the sun lowers the output no further than the unit
        # can hold: it follows the panels below the setpoint without using the pack.
        if output > 0 and (
            solar >= _FLOOR_PASSTHROUGH_MIN_W or (solar > 0 and pack_idle)
        ):
            passthrough = max(passthrough, _FLOOR_PASSTHROUGH_MIN_W)
        return passthrough if passthrough >= _FLOOR_PASSTHROUGH_MIN_W else 0

    @property
    def control_dependency_keys(self) -> frozenset:
        # ac_mode + input/output_limit feed net_power_from_data, which the
        # skip-if-unchanged guard uses to avoid rewriting an unchanged setpoint.
        # Their entities are disabled by default, so without declaring them as
        # control dependencies they would never be polled, net_power_from_data
        # would always return None, the skip would never fire, and the device
        # would be rewritten every PD cycle for nothing.
        # solar_power, battery_power and min_soc feed floor_passthrough_w even if
        # disabled.
        return frozenset({
            "ac_mode", "input_limit", "output_limit", "solar_power", "battery_power",
            "min_soc",
        })

    # --- concrete methods (not on BatteryDriver ABC) ------------------------
    # These mirror the Marstek-side concrete API so the coordinator can call
    # them without isinstance guards.

    async def apply_config(
        self,
        *,
        max_soc_pct: float,
        min_soc_pct: float,
        max_charge_power_w: int,
        max_discharge_power_w: int,
    ) -> bool:
        """Write SOC limits to the device (smartMode=0 → persists to flash).

        Zendure uses socSet (70-100 %) and minSoc (0-50 %).  The power caps
        are not written here; use the inverseMaxPower number entity instead.
        The device stores both in deci-percent (1000 = 100.0%), so values are
        scaled ×10 on the wire.
        """
        soc_set = max(70, min(100, int(max_soc_pct)))
        min_soc = max(0, min(50, int(min_soc_pct)))
        return await self._post_write({"socSet": soc_set * 10, "minSoc": min_soc * 10, "smartMode": 0})

    async def set_charge_cutoff(self, soc_pct: float) -> bool:
        """Write socSet only (weekly-full-charge / active-balance ceiling)."""
        soc_set = max(70, min(100, int(soc_pct)))
        return await self._post_write({"socSet": soc_set * 10, "smartMode": 0})

    async def standby(self) -> bool:
        """Stop discharge for teardown (smartMode=1, does not persist)."""
        return await self._post_write(
            {"acMode": _AC_MODE_DISCHARGE, "outputLimit": 0, "smartMode": 1}
        )

    # --- internal HTTP helpers ----------------------------------------------

    def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def _get_report(self) -> Optional[dict]:
        """GET /properties/report, return the parsed JSON or None on failure."""
        url = f"{self._base_url}/properties/report"
        for attempt in range(2):
            retry = attempt == 0
            if not retry:
                await asyncio.sleep(_RETRY_DELAY_S)
            try:
                session = self._ensure_session()
                async with session.get(url, timeout=_HTTP_TIMEOUT) as resp:
                    if resp.status != 200:
                        if retry and resp.status in _RETRY_STATUSES:
                            _LOGGER.debug("Zendure GET %s → HTTP %s, retrying", url, resp.status)
                            continue
                        if not self._shutting_down:
                            _LOGGER.warning("Zendure GET %s → HTTP %s", url, resp.status)
                        return None
                    return await resp.json(content_type=None)
            except asyncio.TimeoutError:
                if not self._shutting_down:
                    _LOGGER.warning("Zendure GET %s timed out", url)
                return None
            except _RETRY_EXCEPTIONS as exc:
                if retry and not self._shutting_down:
                    _LOGGER.debug("Zendure GET %s failed: %s, retrying", url, exc)
                    continue
                if not self._shutting_down:
                    _LOGGER.warning("Zendure GET %s failed: %s", url, exc)
                return None
            except Exception as exc:
                if not self._shutting_down:
                    _LOGGER.warning("Zendure GET %s failed: %s", url, exc)
                return None
        return None

    async def _post_write(self, properties: dict) -> bool:
        """POST /properties/write with the given property dict."""
        if self.read_only:
            # Also the poll's own writes: status LED refresh, full standby.
            return False
        if not self._sn:
            _LOGGER.warning(
                "Zendure POST /properties/write: device SN unknown — call connect() first"
            )
            return False
        url = f"{self._base_url}/properties/write"
        body = {"sn": self._sn, "properties": properties}
        # Every write sets absolute values, so sending it again is safe even
        # when the dropped connection had already delivered the first one.
        for attempt in range(2):
            retry = attempt == 0
            if not retry:
                await asyncio.sleep(_RETRY_DELAY_S)
            try:
                session = self._ensure_session()
                async with session.post(url, json=body, timeout=_HTTP_TIMEOUT) as resp:
                    if resp.status != 200:
                        if retry and resp.status in _RETRY_STATUSES:
                            _LOGGER.debug("Zendure POST %s → HTTP %s, retrying", url, resp.status)
                            continue
                        if not self._shutting_down:
                            _LOGGER.warning("Zendure POST %s → HTTP %s", url, resp.status)
                        return False
                    return True
            except asyncio.TimeoutError:
                if not self._shutting_down:
                    _LOGGER.warning("Zendure POST %s timed out", url)
                return False
            except _RETRY_EXCEPTIONS as exc:
                if retry and not self._shutting_down:
                    _LOGGER.debug("Zendure POST %s failed: %s, retrying", url, exc)
                    continue
                if not self._shutting_down:
                    _LOGGER.warning("Zendure POST %s failed: %s", url, exc)
                return False
            except Exception as exc:
                if not self._shutting_down:
                    _LOGGER.warning("Zendure POST %s failed: %s", url, exc)
                return False
        return False

    @classmethod
    async def probe(cls, host: str, port: int = 80) -> tuple[bool, str | None]:
        """Test whether a Zendure device responds at host:port.

        Returns (reachable, product_string). ``product_string`` is the raw
        ``product`` field from the report root; None if absent or on failure.
        Used by the config/options flow to validate the IP and auto-detect the
        device model without requiring user input.
        """
        port_suffix = f":{port}" if port != 80 else ""
        url = f"http://{host}{port_suffix}/properties/report"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=_PROBE_TIMEOUT) as resp:
                    if resp.status != 200:
                        return False, None
                    data = await resp.json(content_type=None)
                    if "properties" not in data:
                        return False, None
                    return True, data.get("product")
        except Exception as exc:
            _LOGGER.debug("Zendure probe of %s failed: %s", host, exc)
            return False, None


def detect_model(product: str | None) -> str:
    """Map a raw device product string to a ZENDURE_MODEL_* constant.

    Matching tolerates spacing, hyphens and Zendure's product model codes.  The
    documented SolarFlow variants have their own hardware power envelope;
    unknown products retain the historical 2400 AC Pro fallback.
    """
    normalized = re.sub(r"[^a-z0-9]", "", (product or "").lower())
    if "4000mixpro" in normalized or normalized.startswith("zda2501"):
        return ZENDURE_MODEL_4000MIX_PRO
    if "4000mixac" in normalized or normalized.startswith("zda2502"):
        return ZENDURE_MODEL_4000MIX_AC_PLUS
    if "3000mixac" in normalized:
        return ZENDURE_MODEL_3000MIX_AC_PLUS
    if "800pro" in normalized:
        return ZENDURE_MODEL_SOLARFLOW_800_PRO
    if "800plus" in normalized or "800pls" in normalized:
        return ZENDURE_MODEL_SOLARFLOW_800_PLUS
    if "solarflow800" in normalized or normalized.startswith("zdsf800"):
        return ZENDURE_MODEL_SOLARFLOW_800
    if "1600ac" in normalized or normalized.startswith("zdsf1600"):
        return ZENDURE_MODEL_1600AC_PLUS
    if "pro" in normalized:
        return ZENDURE_MODEL_2400AC_PRO
    if normalized:
        return ZENDURE_MODEL_2400AC_PLUS
    _LOGGER.warning(
        "Zendure device reported no product string; defaulting to %s",
        ZENDURE_MODEL_2400AC_PRO,
    )
    return ZENDURE_MODEL_2400AC_PRO


def zendure_power_limits(model: str) -> tuple[int, int]:
    """Return conservative (AC charge, AC discharge) limits for ``model``."""
    return _MODEL_POWER_LIMITS.get(model, _MODEL_POWER_LIMITS[ZENDURE_MODEL_2400AC_PRO])
