"""Local HTTP driver for a Sessy Plus home battery (local API V2).

The Sessy Plus (serial numbers starting with ``S``) has three integrated
inverters, one per phase, of 2,500 W peak each. It speaks the same local JSON
API as the Sessy dongle for the power strategy and the setpoint, but reads its
telemetry from ``/api/v2/power/status``.

Differences from the dongle that matter here:

* ``sessy.state_of_charge`` is a percentage in V2 (V1: a 0..1 fraction).
* ``sessy.total_power`` replaces ``sessy.power`` (same sign: positive =
  discharge). ``total_setpoint_power`` can be ``null`` under the API strategy;
  the applied setpoint is then the sum of ``inverters[].actual_setpoint_power``.
* ``solar.pv_power`` is a list with one value per phase.
* ``operating_state`` is a set of booleans instead of a ``system_state`` enum.
* ``total_power_range_start``/``_end`` give the live envelope (for example
  -6000..0 W with a nearly empty battery).

Setpoint: a plain ``{"setpoint": N}`` lets the firmware choose the inverters,
and it does not always use all three. Three-phase current protection counts a
third of a three-phase battery's power on every phase, so a non-zero command is
sent as ``{"distributed": [{"inverter_index", "setpoint"}]}`` with an equal
share per inverter.

Energy: newer firmware serves ``/api/v2/energy/status`` with lifetime
``import_wh`` (charge) and ``export_wh`` (discharge) per inverter and the PV
energy per phase. When the driver finds it on connect it reports
``has_energy_counters`` and reads those totals. Older firmware answers HTTP 404
and Omnibattery integrates battery power instead.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any, Optional

from .base import (
    DriverCapabilities,
    DriverTraits,
    ReadGroup,
    SetpointResult,
    TelemetrySnapshot,
)
import aiohttp

from .sessy import _API_STRATEGY, _HTTP_TIMEOUT, SessyLocalDriver
from .sessy_plus_flow import SESSY_PLUS_SETUP

_LOGGER = logging.getLogger(__name__)

_STATUS_PATH = "/api/v2/power/status"
_ENERGY_PATH = "/api/v2/energy/status"
_SYSTEM_INFO_PATH = "/api/v1/system/info"
_SERIAL_PREFIX = "S"
_INVERTER_COUNT = 3
_INVERTER_MAX_POWER_W = 2500
_MAX_CHARGE_POWER_W = _INVERTER_COUNT * _INVERTER_MAX_POWER_W
_MAX_DISCHARGE_POWER_W = _INVERTER_COUNT * _INVERTER_MAX_POWER_W

# operating_state flag -> Omnibattery key
_OPERATING_FLAGS = {
    "full": "plus_battery_full",
    "empty": "plus_battery_empty",
    "standby": "plus_standby",
    "error": "plus_error",
    "grid_directives_active": "plus_grid_directives_active",
}

SENSOR_DEFINITIONS = [
    {"key": "battery_soc", "name": "Battery SOC", "unit": "%", "device_class": "battery", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "battery_power", "name": "Battery Power", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "high", "enabled_by_default": True},
    {"key": "battery_voltage", "name": "Battery Voltage", "unit": "V", "device_class": "voltage", "state_class": "measurement", "scale": 0.001, "precision": 1, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "power_setpoint", "name": "Power Setpoint", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "medium", "enabled_by_default": False},
    {"key": "pv_power", "name": "PV Power", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "high", "enabled_by_default": False},
    {"key": "plus_power_range_start", "name": "Power Range Start", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "category": "diagnostic", "scan_interval": "high", "enabled_by_default": False},
    {"key": "plus_power_range_end", "name": "Power Range End", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "category": "diagnostic", "scan_interval": "high", "enabled_by_default": False},
    *[
        {"key": f"plus_inverter{i}_power", "name": f"Inverter {i} Power", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "high", "enabled_by_default": False}
        for i in range(1, _INVERTER_COUNT + 1)
    ],
    *[
        {"key": f"plus_inverter{i}_setpoint", "name": f"Inverter {i} Setpoint", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "category": "diagnostic", "scan_interval": "high", "enabled_by_default": False}
        for i in range(1, _INVERTER_COUNT + 1)
    ],
    {"key": "wifi_signal_strength", "name": "WiFi Signal Strength", "unit": "dBm", "device_class": "signal_strength", "state_class": "measurement", "scale": 1, "precision": 0, "icon": "mdi:wifi", "category": "diagnostic", "scan_interval": "low", "enabled_by_default": True},
    {"key": "software_version", "name": "Software Version", "data_type": "char", "icon": "mdi:ticket-confirmation-outline", "category": "diagnostic", "scan_interval": "low", "enabled_by_default": True},
]

BINARY_SENSOR_DEFINITIONS = [
    {"key": "plus_battery_full", "name": "Battery Full", "icon": "mdi:battery", "scan_interval": "high", "enabled_by_default": True},
    {"key": "plus_battery_empty", "name": "Battery Empty", "icon": "mdi:battery-outline", "scan_interval": "high", "enabled_by_default": True},
    {"key": "plus_standby", "name": "Standby", "icon": "mdi:sleep", "category": "diagnostic", "scan_interval": "high", "enabled_by_default": False},
    {"key": "plus_error", "name": "Error", "device_class": "problem", "category": "diagnostic", "scan_interval": "high", "enabled_by_default": True},
    {"key": "plus_grid_directives_active", "name": "Grid Directives Active", "category": "diagnostic", "scan_interval": "high", "enabled_by_default": False},
]

_POWER_KEYS = frozenset({
    "battery_soc",
    "battery_power",
    "battery_voltage",
    "power_setpoint",
    "pv_power",
    "plus_power_range_start",
    "plus_power_range_end",
    *(f"plus_inverter{i}_power" for i in range(1, _INVERTER_COUNT + 1)),
    *(f"plus_inverter{i}_setpoint" for i in range(1, _INVERTER_COUNT + 1)),
    *_OPERATING_FLAGS.values(),
})
_DEVICE_INFO_KEYS = frozenset({"wifi_signal_strength", "software_version"})

_ENERGY_SENSOR = {"unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
                  "scale": 0.001, "precision": 3, "scan_interval": "low"}
# Only defined once the firmware is found to serve /api/v2/energy/status.
ENERGY_SENSOR_DEFINITIONS = [
    {"key": "total_charging_energy", "name": "Total Charging Energy", **_ENERGY_SENSOR, "enabled_by_default": True},
    {"key": "total_discharging_energy", "name": "Total Discharging Energy", **_ENERGY_SENSOR, "enabled_by_default": True},
    *[
        {"key": f"inverter_{i}_{direction}_energy", "name": f"Inverter {i} {label} Energy",
         **_ENERGY_SENSOR, "category": "diagnostic", "enabled_by_default": False}
        for i in range(1, _INVERTER_COUNT + 1)
        for direction, label in (("charging", "Charging"), ("discharging", "Discharging"))
    ],
    *[
        {"key": f"pv_energy_l{p}", "name": f"PV Energy L{p}", **_ENERGY_SENSOR, "enabled_by_default": False}
        for p in range(1, _INVERTER_COUNT + 1)
    ],
]
_ENERGY_KEYS = frozenset(d["key"] for d in ENERGY_SENSOR_DEFINITIONS)


def _number(value: Any) -> Optional[float]:
    """A JSON number, or None for null/missing/non-numeric values (not bools)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _sum_numbers(values: Any) -> Optional[float]:
    """Sum of the numeric entries of a list; None when there are none."""
    if not isinstance(values, list):
        return None
    numbers = [n for n in (_number(v) for v in values) if n is not None]
    return sum(numbers) if numbers else None


def _applied_setpoint(sessy: dict) -> Optional[float]:
    """Setpoint the Plus is applying, in Sessy sign (positive = discharge).

    ``total_setpoint_power`` is null under the API strategy, so fall back to
    the sum of the per-inverter ``actual_setpoint_power`` values.
    """
    total = _number(sessy.get("total_setpoint_power"))
    if total is not None:
        return total
    inverters = sessy.get("inverters")
    if not isinstance(inverters, list):
        return None
    return _sum_numbers([
        inv.get("actual_setpoint_power") for inv in inverters if isinstance(inv, dict)
    ])


def _even_split(total: int, parts: int) -> list[int]:
    """``total`` in ``parts`` whole watts that differ by at most 1 W."""
    quotient, remainder = divmod(abs(int(total)), parts)
    sign = -1 if total < 0 else 1
    return [sign * (quotient + (1 if i < remainder else 0)) for i in range(parts)]


def parse_power_status(status: dict) -> dict:
    """Map a ``/api/v2/power/status`` body to Omnibattery keys (raw units)."""
    sessy = status.get("sessy") or {}
    snapshot: dict[str, Any] = {
        "battery_soc": _number(sessy.get("state_of_charge")),
        "battery_voltage": _number(sessy.get("pack_voltage")),
        "power_setpoint": _applied_setpoint(sessy),
        "pv_power": _sum_numbers((status.get("solar") or {}).get("pv_power")),
        "plus_power_range_start": _number(sessy.get("total_power_range_start")),
        "plus_power_range_end": _number(sessy.get("total_power_range_end")),
    }
    total_power = _number(sessy.get("total_power"))
    # Sessy positive = discharge; Omnibattery positive = charge.
    snapshot["battery_power"] = -total_power if total_power is not None else None

    inverters = sessy.get("inverters")
    if isinstance(inverters, list):
        for inv in inverters:
            if not isinstance(inv, dict):
                continue
            index = inv.get("index")
            if not (isinstance(index, int) and 0 <= index < _INVERTER_COUNT):
                continue
            power = _number(inv.get("power"))
            if power is not None:
                snapshot[f"plus_inverter{index + 1}_power"] = power
            setpoint = _number(inv.get("actual_setpoint_power"))
            if setpoint is not None:
                snapshot[f"plus_inverter{index + 1}_setpoint"] = setpoint

    operating = sessy.get("operating_state")
    if isinstance(operating, dict):
        for flag, key in _OPERATING_FLAGS.items():
            if isinstance(operating.get(flag), bool):
                snapshot[key] = operating[flag]
    return snapshot


def parse_energy_status(body: dict) -> dict:
    """Map a ``/api/v2/energy/status`` body to Omnibattery keys (Wh).

    ``sessy_energy.inverterN`` counts what inverter N took from the grid
    (``import_wh``, charging) and fed back (``export_wh``, discharging), like
    the dongle's ``sessy_energy`` meter; the totals are their sums.
    """
    snapshot: dict[str, Any] = {}
    sessy = body.get("sessy_energy")
    if isinstance(sessy, dict):
        charged, discharged = [], []
        for i in range(1, _INVERTER_COUNT + 1):
            meter = sessy.get(f"inverter{i}")
            if not isinstance(meter, dict):
                continue
            imported, exported = _number(meter.get("import_wh")), _number(meter.get("export_wh"))
            if imported is not None:
                snapshot[f"inverter_{i}_charging_energy"] = imported
                charged.append(imported)
            if exported is not None:
                snapshot[f"inverter_{i}_discharging_energy"] = exported
                discharged.append(exported)
        # Only a complete set: a missing inverter must not make the total drop.
        if len(charged) == _INVERTER_COUNT:
            snapshot["total_charging_energy"] = sum(charged)
        if len(discharged) == _INVERTER_COUNT:
            snapshot["total_discharging_energy"] = sum(discharged)
    solar = body.get("solar_energy")
    if isinstance(solar, dict):
        for p in range(1, _INVERTER_COUNT + 1):
            phase = solar.get(f"phase{p}")
            value = _number(phase.get("export_wh")) if isinstance(phase, dict) else None
            if value is not None:
                snapshot[f"pv_energy_l{p}"] = value
    return snapshot


class SessyPlusDriver(SessyLocalDriver):
    """Poll and control one Sessy Plus using its local API V2."""

    BRAND = "sessy_plus"
    SETUP = SESSY_PLUS_SETUP
    TRAITS = DriverTraits(supports_voltage_taper=False, fixed_power_envelope=True, ip_addressed=True,
                          capacity_field="required", min_soc_range=(0, 30, 5))
    LABEL = "Sessy Plus"
    MANUFACTURER = "Sessy"
    DEFAULT_MODEL = "Sessy Plus"

    def __init__(
        self,
        host: str,
        *,
        max_charge_power_w: int = _MAX_CHARGE_POWER_W,
        max_discharge_power_w: int = _MAX_DISCHARGE_POWER_W,
        **kwargs,
    ) -> None:
        super().__init__(host, **kwargs)
        max_charge_power_w = max(0, min(int(max_charge_power_w), _MAX_CHARGE_POWER_W))
        max_discharge_power_w = max(0, min(int(max_discharge_power_w), _MAX_DISCHARGE_POWER_W))
        self._capabilities = DriverCapabilities(False, False, False, max_charge_power_w,
            max_discharge_power_w, False, False, False,
            # Until connect() finds the V2 energy counters, the integration
            # integrates battery power into charge/discharge totals.
            has_energy_counters=False,
            has_daily_energy_counters=False,
            has_nominal_capacity=False,
            cycles_from_discharge_only=True,
            # Same standby transition timing as the dongle until measured.
            actuator_latency_s=1.5,
            readback_latency_s=65.0,
            engage_grace_s=65.0)
        self._energy_counters = False
        self._read_groups = [
            ReadGroup("high", tuple(sorted(_POWER_KEYS))),
            ReadGroup("low", tuple(sorted(_DEVICE_INFO_KEYS))),
        ]

    @property
    def model_label(self) -> Optional[str]: return "Sessy Plus"
    @property
    def sensor_definitions(self) -> list[dict]:
        return SENSOR_DEFINITIONS + (ENERGY_SENSOR_DEFINITIONS if self._energy_counters else [])
    @property
    def binary_sensor_definitions(self) -> list[dict]: return BINARY_SENSOR_DEFINITIONS
    @property
    def all_definitions(self) -> list[dict]: return self.sensor_definitions + BINARY_SENSOR_DEFINITIONS

    async def connect(self) -> bool:
        connected = await super().connect()
        if connected and not self._energy_counters:
            energy = await self._probe_energy()
            if isinstance(energy, dict) and parse_energy_status(energy).keys() >= {
                "total_charging_energy", "total_discharging_energy"
            }:
                self._enable_energy_counters()
        return connected

    async def _probe_energy(self) -> Optional[dict]:
        """GET the energy endpoint once, quietly: older firmware answers 404."""
        try:
            async with self._ensure_session().get(
                self._base_url + _ENERGY_PATH, timeout=_HTTP_TIMEOUT
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("Sessy Plus %s returned HTTP %s", _ENERGY_PATH, response.status)
                    return None
                body = await response.json(content_type=None)
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
            _LOGGER.debug("Sessy Plus %s failed: %s", _ENERGY_PATH, exc)
            return None
        return body if isinstance(body, dict) else None

    def _enable_energy_counters(self) -> None:
        """Switch from integrated power to the firmware's energy counters.

        Sticky for the driver's lifetime: the sensor platform creates its
        energy entities once, so a later reconnect must not flip it back.
        """
        self._energy_counters = True
        self._capabilities = dataclasses.replace(self._capabilities, has_energy_counters=True)
        self._read_groups = [*self._read_groups, ReadGroup("low", tuple(sorted(_ENERGY_KEYS)))]
        _LOGGER.info("Sessy Plus at %s reports energy counters; using them", self._base_url)

    async def _get_status(self) -> Optional[dict]: return await self._get_json(_STATUS_PATH)

    async def read_telemetry(self, keys: Optional[list[str]] = None) -> TelemetrySnapshot:
        requested = set(keys) if keys is not None else set(_POWER_KEYS | _DEVICE_INFO_KEYS | (_ENERGY_KEYS if self._energy_counters else set()))
        snapshot: dict[str, Any] = {}

        if requested & _POWER_KEYS:
            status = await self._get_status()
            if status:
                snapshot.update(parse_power_status(status))

        if self._energy_counters and requested & _ENERGY_KEYS:
            energy = await self._get_json(_ENERGY_PATH)
            if energy:
                snapshot.update(parse_energy_status(energy))

        if "wifi_signal_strength" in requested:
            network = await self._get_json("/api/v1/network/status")
            wifi = network.get("wifi_sta", {}) if network else {}
            snapshot["wifi_signal_strength"] = wifi.get("rssi")

        if "software_version" in requested:
            ota = await self._get_json("/api/v1/ota/status")
            ota_self = ota.get("self", {}) if ota else {}
            installed = ota_self.get("installed_firmware", {})
            snapshot["software_version"] = installed.get("version")

        snapshot = {key: value for key, value in snapshot.items() if value is not None}
        return snapshot if keys is None else {key: value for key, value in snapshot.items() if key in keys}

    async def apply_setpoint(self, net_power_w: int, *, mode_hint: Optional[str] = None,
                             read_back: bool = True) -> SetpointResult:
        applied = max(-self._capabilities.max_discharge_power_w,
                      min(self._capabilities.max_charge_power_w, int(net_power_w)))
        # Sessy positive = generation (discharge); Omnibattery positive = charge.
        body: dict[str, Any] = {"setpoint": 0}
        if applied:
            body = {"distributed": [
                {"inverter_index": index, "setpoint": share}
                for index, share in enumerate(_even_split(-applied, _INVERTER_COUNT))
            ]}
        if not await self._post_json("/api/v1/power/active_strategy", {"strategy": _API_STRATEGY}):
            return SetpointResult(False, applied, False, failure_reason="strategy_write_failed")
        if not await self._post_json("/api/v1/power/setpoint", body):
            return SetpointResult(False, applied, False, failure_reason="setpoint_write_failed")
        if not read_back:
            return SetpointResult(True, applied, False, applied={"power_setpoint": -applied})
        status = await self._get_status()
        parsed = parse_power_status(status) if status else {}
        setpoint, measured = parsed.get("power_setpoint"), parsed.get("battery_power")
        # The per-inverter setpoints are whole watts; allow 1 W of rounding each.
        confirmed = setpoint is not None and abs(setpoint + applied) <= _INVERTER_COUNT
        return SetpointResult(True, applied, confirmed, battery_power_w=measured,
            applied={"power_setpoint": -applied, **({"battery_power": measured} if measured is not None else {})})

    async def is_sessy_plus(self) -> bool:
        """True when ``/api/v1/system/info`` reports a Sessy Plus serial (``S...``)."""
        info = await self._get_json(_SYSTEM_INFO_PATH)
        serial = str((info or {}).get("self_serial") or "").strip().upper()
        if not serial.startswith(_SERIAL_PREFIX):
            if info is not None and not self._shutting_down:
                _LOGGER.warning(
                    "Device at %s is not a Sessy Plus (its serial does not start with S); "
                    "use the Sessy brand for a Sessy dongle",
                    self._base_url,
                )
            return False
        return True

    @classmethod
    async def probe(
        cls, host: str, port: int = 80, username: str = "", password: str = ""
    ) -> bool:
        driver = cls(host, port=port, username=username, password=password)
        try:
            return await driver.connect() and await driver.is_sessy_plus()
        finally:
            await driver.close()
