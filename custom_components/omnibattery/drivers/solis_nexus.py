"""Native Modbus TCP driver for the Zonneplan Nexus / Solis S6-EH3P10K-H-ZP.

Register addresses and semantics follow Pho3niX90/solis_modbus. The RC force
sequence follows that project's current implementation: enable force mode first,
then write the selected power and a finite timeout. All Modbus I/O is serialized.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Optional

from pymodbus.client import AsyncModbusTcpClient

from collections.abc import Mapping
from .base import BatteryDriver, DriverCapabilities, DriverContext, DriverTraits, ReadGroup, SetpointResult
from .solis_nexus_flow import SOLIS_NEXUS_SETUP

_LOGGER = logging.getLogger(__name__)

# Register mapping: Pho3niX90/solis_modbus, hybrid_sensors.py and __init__.py.
# Values returned by read_telemetry are raw decoded values; coordinator scales
# them using the entity definitions below.
INPUT_REGISTERS = {
    "battery_voltage": (33133, "uint16", 0.1),
    "battery_current": (33134, "int16", 0.1),
    "battery_current_direction": (33135, "uint16", 1),
    "battery_soc": (33139, "uint16", 1),
    "battery_soh": (33140, "uint16", 1),
    "battery_voltage_bms": (33141, "uint16", 0.01),
    "battery_current_bms": (33142, "int16", 0.1),
    "battery_charge_limit_bms": (33143, "uint16", 0.1),
    "battery_discharge_limit_bms": (33144, "uint16", 0.1),
    "battery_power": (33149, "uint32", 1),
    "grid_power": (33151, "int32", 1),
    "active_power": (33079, "int32", 1),
    "internal_temperature": (34351, "int16", 0.1),
}
HOLDING_REGISTERS = {
    "force_mode": 43135,
    "set_charge_power": 43136,       # 10 W per raw unit
    "set_discharge_power": 43129,    # 10 W per raw unit
    "rc_timeout": 43282,             # minutes, 1..30
}
RC_FORCE_NONE = 0
RC_FORCE_CHARGE = 1
RC_FORCE_DISCHARGE = 2
RC_POWER_STEP_W = 10
RC_TIMEOUT_MINUTES = 1
RC_KEEPALIVE_INTERVAL_S = 30.0
RC_KEEPALIVE_RETRY_S = 5.0
MODBUS_ILLEGAL_DATA_ADDRESS = 0x02


def _decode(words: list[int], kind: str) -> int:
    if kind == "uint16":
        return words[0]
    if kind == "int16":
        return words[0] - 0x10000 if words[0] & 0x8000 else words[0]
    value = (words[0] << 16) | words[1]
    if kind == "int32" and value & 0x80000000:
        value -= 0x100000000
    return value


class SolisNexusDriver(BatteryDriver):
    """Solis S6-EH3P10K-H-ZP driver for Zonneplan Nexus."""

    BRAND = "solis_nexus"
    SETUP = SOLIS_NEXUS_SETUP
    TRAITS = DriverTraits(
        supports_voltage_taper=False,
        fixed_power_envelope=True, ip_addressed=True,
        min_soc_range=(7, 50, 7), capacity_field="required",
    )
    LABEL = "Zonneplan Nexus (Solis)"
    MANUFACTURER = "Solis / Zonneplan"
    DEFAULT_MODEL = "Solis S6-EH3P10K-H-ZP"

    @classmethod
    def from_config(cls, battery_config: Mapping, context: DriverContext):
        return cls(
            battery_config["host"], port=int(battery_config.get("port", 502)),
            slave_id=int(battery_config.get("slave_id", 1)),
            max_charge_power_w=context.max_charge_power_w,
            max_discharge_power_w=context.max_discharge_power_w,
        )

    def __init__(
        self, host: str, port: int = 502, slave_id: int = 1, *,
        max_charge_power_w: int = 10000, max_discharge_power_w: int = 10000,
        client=None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._slave_id = int(slave_id)
        self._client = client or AsyncModbusTcpClient(
            host=host, port=self.port, timeout=3, retries=0,
            reconnect_delay=0, reconnect_delay_max=0,
        )
        self._lock = asyncio.Lock()
        self._shutting_down = False
        self._active_setpoint = None
        self._keepalive_task = None
        self._keepalive_interval_s = RC_KEEPALIVE_INTERVAL_S
        self._keepalive_retry_s = RC_KEEPALIVE_RETRY_S
        self._rc_timeout_supported = True
        self._max_charge_w = int(max_charge_power_w)
        self._max_discharge_w = int(max_discharge_power_w)
        self._unit_kwarg = self._detect_unit_kwarg()
        self._capabilities = None
        self._sensor_definitions = [
            {"key": "battery_soc", "name": "Battery SOC", "register": 33139,
             "data_type": "uint16", "scale": 1, "unit": "%", "device_class": "battery", "state_class": "measurement", "precision": 0, "scan_interval": "high"},
            {"key": "battery_power", "name": "Battery Power", "register": 33149,
             "data_type": "uint32", "scale": 1, "unit": "W", "device_class": "power", "state_class": "measurement", "precision": 0, "scan_interval": "high"},
            {"key": "battery_voltage", "name": "Battery Voltage", "register": 33133,
             "data_type": "uint16", "scale": 0.1, "unit": "V", "device_class": "voltage", "state_class": "measurement", "precision": 1, "scan_interval": "medium"},
            {"key": "battery_current", "name": "Battery Current", "register": 33134,
             "data_type": "int16", "scale": 0.1, "unit": "A", "device_class": "current", "state_class": "measurement", "precision": 1, "scan_interval": "medium"},
            {"key": "battery_soh", "name": "Battery SOH", "register": 33140,
             "data_type": "uint16", "scale": 1, "unit": "%", "state_class": "measurement", "precision": 0, "scan_interval": "low"},
            {"key": "battery_voltage_bms", "name": "Battery Voltage BMS", "register": 33141,
             "data_type": "uint16", "scale": 0.01, "unit": "V", "device_class": "voltage", "state_class": "measurement", "precision": 2, "scan_interval": "medium"},
            {"key": "battery_current_bms", "name": "Battery Current BMS", "register": 33142,
             "data_type": "int16", "scale": 0.1, "unit": "A", "device_class": "current", "state_class": "measurement", "precision": 1, "scan_interval": "medium"},
            {"key": "battery_charge_limit_bms", "name": "Battery Charge Limit BMS", "register": 33143,
             "data_type": "uint16", "scale": 0.1, "unit": "A", "device_class": "current", "state_class": "measurement", "precision": 1, "scan_interval": "medium"},
            {"key": "battery_discharge_limit_bms", "name": "Battery Discharge Limit BMS", "register": 33144,
             "data_type": "uint16", "scale": 0.1, "unit": "A", "device_class": "current", "state_class": "measurement", "precision": 1, "scan_interval": "medium"},
            {"key": "grid_power", "name": "Grid Power", "register": 33151,
             "data_type": "int32", "scale": 1, "unit": "W", "device_class": "power", "state_class": "measurement", "precision": 0, "scan_interval": "medium"},
            {"key": "active_power", "name": "Active Power", "register": 33079,
             "data_type": "int32", "scale": 1, "unit": "W", "device_class": "power", "state_class": "measurement", "precision": 0, "scan_interval": "high"},
            {"key": "internal_temperature", "name": "Internal Temperature",
             "register": 34351, "data_type": "int16", "scale": 0.1, "unit": "°C",
             "device_class": "temperature", "state_class": "measurement",
             "precision": 1, "scan_interval": "medium"},
        ]
        self._number_definitions = [
            {"key": "set_charge_power", "name": "Force Charge Power", "min": 0,
             "max": self._max_charge_w, "step": 10, "unit": "W"},
            {"key": "set_discharge_power", "name": "Force Discharge Power", "min": 0,
             "max": self._max_discharge_w, "step": 10, "unit": "W"},
        ]
        self._select_definitions = [
            {"key": "force_mode", "name": "Force Mode",
             "options": {"None": 0, "Charge": 1, "Discharge": 2}},
        ]
        # The existing battery overview resolves its temperature metric through
        # the internal_temperature entity, so expose it as a regular sensor.
        self._all_definitions = self._sensor_definitions + self._number_definitions + self._select_definitions

    def _detect_unit_kwarg(self) -> str:
        try:
            params = inspect.signature(self._client.read_input_registers).parameters
            return "device_id" if "device_id" in params else "slave"
        except (TypeError, ValueError):
            return "slave"

    @property
    def capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            hardware_soc_cutoff=False, has_force_mode=True, push_telemetry=False,
            discharge_cutoff_range=(7.0, 50.0),
            max_charge_power_w=self._max_charge_w,
            max_discharge_power_w=self._max_discharge_w,
            has_mppt_pv=False, has_alarm_registers=False, has_rs485_control=False,
            has_energy_counters=False, has_nominal_capacity=False,
            has_daily_energy_counters=False, has_solar_telemetry=False,
            actuator_latency_s=1.0, readback_latency_s=2.0,
        )

    @property
    def model_label(self) -> str:
        return "Zonneplan Nexus (Solis S6-EH3P10K-H-ZP)"

    @property
    def connected(self) -> bool:
        return bool(getattr(self._client, "connected", False))

    @property
    def sensor_definitions(self) -> list[dict]:
        return self._sensor_definitions

    @property
    def number_definitions(self) -> list[dict]:
        return self._number_definitions

    @property
    def select_definitions(self) -> list[dict]:
        return self._select_definitions

    @property
    def switch_definitions(self) -> list[dict]:
        return []

    @property
    def binary_sensor_definitions(self) -> list[dict]:
        return []

    @property
    def button_definitions(self) -> list[dict]:
        return []

    @property
    def all_definitions(self) -> list[dict]:
        return self._all_definitions

    @property
    def read_groups(self) -> list[ReadGroup]:
        # Each telemetry key belongs to exactly one scan interval. The driver
        # reads only the contiguous register ranges needed by that group; no
        # sensor is repeated in a faster group merely to share a wider block.
        groups = [
            ReadGroup("high", ("battery_soc", "battery_power", "active_power")),
            ReadGroup("medium", tuple(
                d["key"] for d in self._sensor_definitions
                if d.get("scan_interval") == "medium"
            )),
            ReadGroup("low", ("battery_soh",)),
            # Control feedback is deliberately read as its own high-frequency
            # group; these are holding registers, not telemetry input registers.
            ReadGroup("high", ("force_mode", "set_charge_power", "set_discharge_power")),
        ]
        return groups

    async def connect(self) -> bool:
        if self.connected:
            return True
        try:
            return bool(await self._client.connect())
        except Exception as err:
            if not self._shutting_down:
                _LOGGER.warning("Solis Nexus connection failed: %s", err)
            return False

    async def close(self) -> None:
        await self._stop_keepalive()
        try:
            self._client.close()
        except Exception:
            pass

    def set_shutting_down(self, value: bool) -> None:
        self._shutting_down = bool(value)

    async def _read(self, address: int, count: int, *, holding: bool = False):
        method = self._client.read_holding_registers if holding else self._client.read_input_registers
        response = await method(address=address, count=count, **{self._unit_kwarg: self._slave_id})
        if response is None or response.isError():
            return None
        regs = getattr(response, "registers", None)
        return list(regs[:count]) if regs and len(regs) >= count else None

    async def _write(self, address: int, value: int) -> bool:
        rc_timeout = address == HOLDING_REGISTERS["rc_timeout"]
        if rc_timeout and not self._rc_timeout_supported:
            return True
        response = await self._client.write_register(
            address=address, value=int(value), **{self._unit_kwarg: self._slave_id}
        )
        if rc_timeout and getattr(response, "exception_code", None) == MODBUS_ILLEGAL_DATA_ADDRESS:
            # Some Nexus firmware has no RC timeout register (#1050): force
            # commands still work, they just lose the inverter-side expiry.
            self._rc_timeout_supported = False
            _LOGGER.warning(
                "Solis Nexus: this firmware has no RC timeout register (%s). A force "
                "command will not expire on its own if Omnibattery stops sending "
                "commands (Home Assistant restart or crash, lost connection)",
                address,
            )
            return True
        return response is not None and not response.isError()

    async def read_telemetry(self, keys: Optional[list[str]] = None) -> dict:
        requested = set(keys) if keys is not None else {
            d["key"] for d in self._sensor_definitions
        } | set(HOLDING_REGISTERS)
        snapshot = {}

        async with self._lock:
            # Read only verified, contiguous ranges. In particular, do not span
            # 33136-33138: those addresses are not part of the confirmed mapping.
            # Voltage/current (33133-33134).
            voltage_current = requested & {"battery_voltage", "battery_current"}
            if voltage_current:
                start = min(INPUT_REGISTERS[key][0] for key in voltage_current)
                end = max(INPUT_REGISTERS[key][0] for key in voltage_current)
                words = await self._read(start, end - start + 1)
                if words is not None:
                    for key in voltage_current:
                        address, dtype, _scale = INPUT_REGISTERS[key]
                        snapshot[key] = _decode([words[address - start]], dtype)

            # The direction flag is a separate verified register. Do not include
            # the unverified gap between 33135 and the SOC register at 33139.
            direction = None
            if "battery_power" in requested:
                words = await self._read(33135, 1)
                if words is not None:
                    direction = words[0]

            # SOC and SOH are adjacent but independently scheduled. Combine them
            # only when this poll explicitly requests both.
            soc_soh = requested & {"battery_soc", "battery_soh"}
            if soc_soh:
                start = min(INPUT_REGISTERS[key][0] for key in soc_soh)
                end = max(INPUT_REGISTERS[key][0] for key in soc_soh)
                words = await self._read(start, end - start + 1)
                if words is not None:
                    for key in soc_soh:
                        address, dtype, _scale = INPUT_REGISTERS[key]
                        snapshot[key] = _decode([words[address - start]], dtype)

            # BMS values occupy the verified contiguous range 33141-33144.
            bms_keys = requested & {
                "battery_voltage_bms", "battery_current_bms",
                "battery_charge_limit_bms", "battery_discharge_limit_bms",
            }
            if bms_keys:
                start = min(INPUT_REGISTERS[key][0] for key in bms_keys)
                end = max(INPUT_REGISTERS[key][0] for key in bms_keys)
                words = await self._read(start, end - start + 1)
                if words is not None:
                    for key in bms_keys:
                        address, dtype, _scale = INPUT_REGISTERS[key]
                        snapshot[key] = _decode([words[address - start]], dtype)

            # Battery power (33149-33150) and grid power (33151-33152) are
            # adjacent. Read one combined block only when both belong to this
            # request; otherwise read the smallest verified range.
            power_keys = requested & {"battery_power", "grid_power"}
            if power_keys:
                start = min(INPUT_REGISTERS[key][0] for key in power_keys)
                end = max(
                    INPUT_REGISTERS[key][0]
                    + (1 if INPUT_REGISTERS[key][1] in ("int32", "uint32") else 0)
                    for key in power_keys
                )
                words = await self._read(start, end - start + 1)
                if words is not None:
                    for key in power_keys:
                        address, dtype, _scale = INPUT_REGISTERS[key]
                        offset = address - start
                        width = 2 if dtype in ("int32", "uint32") else 1
                        snapshot[key] = _decode(words[offset:offset + width], dtype)

            if "active_power" in requested:
                words = await self._read(33079, 2)
                if words is not None:
                    snapshot["active_power"] = _decode(words, "int32")

            # Internal temperature is the only temperature register exposed
            # by this driver; the minimum cell temperature is not used.
            if "internal_temperature" in requested:
                words = await self._read(34351, 1)
                if words is not None:
                    snapshot["internal_temperature"] = _decode(words, "int16")

            for key in requested & set(HOLDING_REGISTERS):
                words = await self._read(HOLDING_REGISTERS[key], 1, holding=True)
                if words is not None:
                    raw = words[0]
                    if key in ("set_charge_power", "set_discharge_power"):
                        raw *= RC_POWER_STEP_W
                    snapshot[key] = raw

            if "battery_power" in snapshot:
                raw_power = snapshot["battery_power"]
                # Solis returns 0xFFFFFFFF when this unsigned register is
                # unavailable. Reject it before applying the direction flag.
                if raw_power == 0xFFFFFFFF:
                    _LOGGER.warning(
                        "Solis Nexus: rejecting unavailable battery_power register "
                        "(33149-33150 returned 0xFFFFFFFF)"
                    )
                    snapshot.pop("battery_power", None)
                elif direction not in (0, 1):
                    # An unsigned magnitude without a valid direction is not a
                    # safe signed-power sample for the controller.
                    _LOGGER.warning(
                        "Solis Nexus: rejecting battery_power sample; invalid "
                        "direction register 33135=%r", direction
                    )
                    snapshot.pop("battery_power", None)
                elif raw_power > max(
                    15000, self._max_charge_w * 1.5, self._max_discharge_w * 1.5
                ):
                    # The Nexus inverter is rated at 10 kW. Keep a generous
                    # margin for transient readings, but never let a corrupt
                    # 32-bit value enter the shared power/financial trackers.
                    _LOGGER.warning(
                        "Solis Nexus: rejecting implausible battery_power=%s W "
                        "(direction=%s; configured limits charge=%s W, "
                        "discharge=%s W)",
                        raw_power, direction, self._max_charge_w,
                        self._max_discharge_w,
                    )
                    snapshot.pop("battery_power", None)
                elif direction == 1:
                    snapshot["battery_power"] = -abs(raw_power)
                else:
                    snapshot["battery_power"] = abs(raw_power)
        return snapshot

    def _ensure_keepalive(self) -> None:
        if self._keepalive_task is None or self._keepalive_task.done():
            self._keepalive_task = asyncio.create_task(
                self._keepalive_loop(), name="omnibattery_solis_nexus_keepalive"
            )

    async def _stop_keepalive(self) -> None:
        self._active_setpoint = None
        task, self._keepalive_task = self._keepalive_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _keepalive_loop(self) -> None:
        delay_s = self._keepalive_interval_s
        try:
            while self._active_setpoint is not None:
                await asyncio.sleep(delay_s)
                if self._active_setpoint is None:
                    return
                refreshed = await self._refresh_command()
                delay_s = self._keepalive_interval_s if refreshed else self._keepalive_retry_s
        except asyncio.CancelledError:
            raise

    async def _refresh_command(self) -> bool:
        command = self._active_setpoint
        if command is None:
            return False
        mode, charge_raw, discharge_raw = command
        try:
            async with self._lock:
                if self._active_setpoint != command:
                    return True
                if not self.connected and not await self.connect():
                    return False
                sequence = (
                    (HOLDING_REGISTERS["force_mode"], mode),
                    (HOLDING_REGISTERS["set_charge_power"], charge_raw),
                    (HOLDING_REGISTERS["set_discharge_power"], discharge_raw),
                    (HOLDING_REGISTERS["rc_timeout"], RC_TIMEOUT_MINUTES),
                )
                for address, value in sequence:
                    if not await self._write(address, value):
                        _LOGGER.warning("Solis Nexus RC keepalive write failed at register %s", address)
                        return False
            return True
        except Exception as err:
            if not self._shutting_down:
                _LOGGER.warning("Solis Nexus RC keepalive failed: %s", err)
            return False

    async def apply_setpoint(
        self, net_power_w: int, *, mode_hint: Optional[str] = None, read_back: bool = True
    ) -> SetpointResult:
        if net_power_w > 0:
            charge = min(self._max_charge_w, int(net_power_w))
            discharge = 0
            mode = RC_FORCE_CHARGE
        elif net_power_w < 0:
            charge = 0
            discharge = min(self._max_discharge_w, int(-net_power_w))
            mode = RC_FORCE_DISCHARGE
        else:
            charge = discharge = 0
            mode = RC_FORCE_NONE

        # The inverter accepts 10 W units. Normalize before comparing commands,
        # so a target such as 1059 W is treated as the applied 1050 W setpoint.
        charge_raw = charge // RC_POWER_STEP_W
        discharge_raw = discharge // RC_POWER_STEP_W
        charge = charge_raw * RC_POWER_STEP_W
        discharge = discharge_raw * RC_POWER_STEP_W
        if mode == RC_FORCE_CHARGE and charge == 0:
            mode = RC_FORCE_NONE
        elif mode == RC_FORCE_DISCHARGE and discharge == 0:
            mode = RC_FORCE_NONE
        applied_net = charge if mode == RC_FORCE_CHARGE else -discharge if mode == RC_FORCE_DISCHARGE else 0
        command = (mode, charge_raw, discharge_raw)

        if mode == RC_FORCE_NONE or self._active_setpoint != command:
            await self._stop_keepalive()
        async with self._lock:
            if not self.connected and not await self.connect():
                return SetpointResult(ok=False, net_power_w=0, confirmed=False, failure_reason="not_connected")

            already_active = mode != RC_FORCE_NONE and self._active_setpoint == command
            if not already_active:
                sequence = [(HOLDING_REGISTERS["force_mode"], mode)]
                if mode != RC_FORCE_NONE:
                    sequence.extend([
                        (HOLDING_REGISTERS["set_charge_power"], charge_raw),
                        (HOLDING_REGISTERS["set_discharge_power"], discharge_raw),
                        (HOLDING_REGISTERS["rc_timeout"], RC_TIMEOUT_MINUTES),
                    ])
                for address, value in sequence:
                    if not await self._write(address, value):
                        self._active_setpoint = None
                        await self._write(HOLDING_REGISTERS["force_mode"], RC_FORCE_NONE)
                        return SetpointResult(
                            ok=False, net_power_w=0, confirmed=False,
                            failure_reason="modbus_write_failed",
                        )
                if mode != RC_FORCE_NONE:
                    self._active_setpoint = command
                    self._ensure_keepalive()
                else:
                    self._active_setpoint = None

            applied = {"force_mode": mode}
            if mode != RC_FORCE_NONE:
                applied.update({
                    "set_charge_power": charge, "set_discharge_power": discharge,
                })
            if not read_back:
                return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False, applied=applied)
            await asyncio.sleep(0.2)
            mode_fb = await self._read(HOLDING_REGISTERS["force_mode"], 1, holding=True)
            if not mode_fb:
                return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False,
                                      failure_reason="feedback_timeout", applied=applied)
            if mode == RC_FORCE_NONE:
                confirmed = mode_fb[0] == RC_FORCE_NONE
                return SetpointResult(
                    ok=True, net_power_w=0, confirmed=confirmed, exact=confirmed,
                    applied={"force_mode": mode_fb[0]},
                )
            charge_fb = await self._read(HOLDING_REGISTERS["set_charge_power"], 1, holding=True)
            discharge_fb = await self._read(HOLDING_REGISTERS["set_discharge_power"], 1, holding=True)
            if not charge_fb or not discharge_fb:
                return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False,
                                      failure_reason="feedback_timeout", applied=applied)
            charge_fb_w = charge_fb[0] * RC_POWER_STEP_W
            discharge_fb_w = discharge_fb[0] * RC_POWER_STEP_W
            confirmed = (
                mode_fb[0] == mode
                and abs(charge_fb_w - charge) <= 100
                and abs(discharge_fb_w - discharge) <= 100
            )
            return SetpointResult(
                ok=True, net_power_w=applied_net, confirmed=confirmed,
                exact=(mode_fb[0] == mode and charge_fb_w == charge and discharge_fb_w == discharge),
                applied={"force_mode": mode_fb[0], "set_charge_power": charge_fb_w,
                         "set_discharge_power": discharge_fb_w},
            )

    async def write_control(self, key: str, value: int) -> bool:
        if key not in {"force_mode", "set_charge_power", "set_discharge_power"}:
            return False
        await self._stop_keepalive()
        if key == "force_mode":
            address = HOLDING_REGISTERS["force_mode"]
        elif key == "set_charge_power":
            address, value = HOLDING_REGISTERS[key], int(value) // RC_POWER_STEP_W
        elif key == "set_discharge_power":
            address, value = HOLDING_REGISTERS[key], int(value) // RC_POWER_STEP_W
        else:
            return False
        async with self._lock:
            return await self._write(address, value)

    def phase_protection_power_w(self, data: dict) -> Optional[float]:
        """Return inverter AC active power in controller convention.

        Solis register 33079 is positive for inverter export/discharge and
        negative for import/charge. Omnibattery uses the opposite convention:
        positive means charging and negative means discharging. None until the
        register is read: the caller then uses the signed battery_power.
        """
        value = data.get("active_power")
        if value is None:
            return None
        return -float(value)

    def net_power_from_data(self, data: dict) -> Optional[int]:
        mode = data.get("force_mode")
        charge = data.get("set_charge_power")
        discharge = data.get("set_discharge_power")
        if mode is None or charge is None or discharge is None:
            return None
        if int(mode) == RC_FORCE_CHARGE:
            return int(charge)
        if int(mode) == RC_FORCE_DISCHARGE:
            return -int(discharge)
        return 0

    @property
    def control_dependency_keys(self) -> frozenset:
        return frozenset({"battery_soc", "battery_power", "active_power", "force_mode",
                          "set_charge_power", "set_discharge_power",
                          "battery_voltage_bms", "battery_charge_limit_bms",
                          "battery_discharge_limit_bms", "internal_temperature"})

    def dynamic_charge_limit_w(self, data: dict) -> Optional[int]:
        try:
            return max(0, min(self._max_charge_w,
                int(float(data["battery_voltage_bms"]) * float(data["battery_charge_limit_bms"]))))
        except (KeyError, TypeError, ValueError):
            return None

    def dynamic_discharge_limit_w(self, data: dict) -> Optional[int]:
        try:
            return max(0, min(self._max_discharge_w,
                int(float(data["battery_voltage_bms"]) * float(data["battery_discharge_limit_bms"]))))
        except (KeyError, TypeError, ValueError):
            return None

    async def apply_config(self, *, max_soc_pct: float, min_soc_pct: float,
                           max_charge_power_w: int, max_discharge_power_w: int) -> bool:
        # SOC limits are enforced in software; Nexus hardware cutoff writes are
        # deliberately not assumed without a verified register contract.
        self._max_charge_w = min(int(max_charge_power_w), 10000)
        self._max_discharge_w = min(int(max_discharge_power_w), 10000)
        return True

    async def set_charge_cutoff(self, soc_pct: float) -> bool:
        return False

    async def standby(self) -> bool:
        # RC force mode 0 releases external force control. Checked on Nexus units
        # with the dongle removed: the battery then holds at 0 W.
        return (await self.apply_setpoint(0, read_back=False)).ok

    @classmethod
    async def probe(cls, host: str, port: int = 502, slave_id: int = 1) -> bool:
        client = AsyncModbusTcpClient(host=host, port=port, timeout=3, retries=0)
        try:
            if not await client.connect():
                return False
            try:
                params = inspect.signature(client.read_input_registers).parameters
                unit_kwarg = "device_id" if "device_id" in params else "slave"
            except (TypeError, ValueError):
                unit_kwarg = "slave"
            response = await client.read_input_registers(
                address=33139, count=1, **{unit_kwarg: int(slave_id)}
            )
            return response is not None and not response.isError()
        except Exception:
            return False
        finally:
            client.close()
