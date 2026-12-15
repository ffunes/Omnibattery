"""Native Modbus TCP driver for the Dyness AquaVolt (D#1061).

The battery is reached through an RS485 to Modbus TCP gateway on its EMS port.
Registers follow the Dyness Hybrid protocol V1.15 and the notes of
maarteng70/dyness-aquavolt-modbus (firmware 17.0.269-10.238). Addresses are
decimal. Every read is function 03 (the protocol has no function 04) and every
write is a single function 06. All Modbus I/O is serialized.

Nobody in the project owns this hardware: every value marked "unverified on
hardware" below is provisional until the requester answers D#1061.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Mapping
from typing import Optional

from pymodbus.client import AsyncModbusTcpClient

from .base import BatteryDriver, DriverCapabilities, DriverContext, DriverTraits, ReadGroup, SetpointResult
from .dyness_flow import DYNESS_SETUP, RATED_POWER_MAX_W

_LOGGER = logging.getLogger(__name__)

REG_RATED_POWER = 1
REG_EMS_MODE = 27511            # EMSPowerMode
REG_EMS_POWER = 27512           # EMSPowerSet: unsigned W, the mode gives the direction
REG_EMS_EFFECTIVE_TIME = 27547  # seconds until the mode expires; 0 = permanent
REG_EMS_EXIT_MODE = 27548       # mode taken on expiry

EMS_MODE_CHARGE = 11            # Charge-BAT
EMS_MODE_DISCHARGE = 12         # Discharge-BAT
EMS_MODE_IDLE = 8               # Battery standby. unverified on hardware (D#1061 H1)
# 255 (Stopped) on 27511 leaves the battery in the EmsForceToWait fault: it has
# to be unplugged for five minutes. _write_command is the only writer of 27511.
_COMMAND_MODES = frozenset({EMS_MODE_CHARGE, EMS_MODE_DISCHARGE, EMS_MODE_IDLE})

EMS_EFFECTIVE_TIME_S = 60       # unverified on hardware (D#1061 H3)
EMS_EXIT_MODE = 255             # restore the previous mode. unverified on hardware (D#1061 H3)
KEEPALIVE_INTERVAL_S = 20.0     # unverified on hardware (D#1061 H3)
KEEPALIVE_RETRY_S = 5.0         # unverified on hardware (D#1061 H3)
ACTUATOR_LATENCY_S = 2.0        # unverified on hardware (D#1061 H9)
READBACK_LATENCY_S = 4.0        # unverified on hardware (D#1061 H9)

# Read blocks: (first register, count). They must not cross 2025, 2026 or
# 25000-25132, which time out on this firmware, nor 27513-27546 (TOU schedule).
_BLOCK_BATTERY = (170, 4)       # 170 voltage, 172 power, 173 battery mode
_BLOCK_BMS = (2003, 9)          # 2003 pack temperature, 2010 SOC, 2011 SOH
_BLOCK_EMS = (REG_EMS_MODE, 2)  # 27511 mode, 27512 power
_BATTERY_KEYS = frozenset({"battery_voltage", "battery_power"})
_BMS_KEYS = frozenset({"battery_soc", "internal_temperature", "battery_soh"})

SENSOR_DEFINITIONS = [
    {"key": "battery_soc", "name": "Battery SOC", "unit": "%", "device_class": "battery", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "high", "enabled_by_default": True},
    {"key": "battery_power", "name": "Battery Power", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "high", "enabled_by_default": True},
    {"key": "battery_voltage", "name": "Battery Voltage", "unit": "V", "device_class": "voltage", "state_class": "measurement", "scale": 0.1, "precision": 1, "scan_interval": "high", "enabled_by_default": True},
    {"key": "internal_temperature", "name": "Internal Temperature", "unit": "°C", "device_class": "temperature", "state_class": "measurement", "scale": 0.1, "precision": 1, "scan_interval": "medium", "enabled_by_default": True},
    {"key": "battery_soh", "name": "Battery SOH", "unit": "%", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "low", "enabled_by_default": True},
    # The command read back from the device, in net W: + charge, - discharge.
    {"key": "power_setpoint", "name": "Power Setpoint", "unit": "W", "device_class": "power", "state_class": "measurement", "scale": 1, "precision": 0, "scan_interval": "high", "enabled_by_default": False},
]


def _s16(word: int) -> int:
    return word - 0x10000 if word & 0x8000 else word


def _net_power(mode: int, power: int) -> int:
    """Net W (+ charge, - discharge) of an EMS mode and its unsigned power."""
    if mode == EMS_MODE_CHARGE:
        return power
    if mode == EMS_MODE_DISCHARGE:
        return -power
    return 0


def _unit_kwarg(client) -> str:
    try:
        params = inspect.signature(client.read_holding_registers).parameters
        return "device_id" if "device_id" in params else "slave"
    except (TypeError, ValueError):
        return "slave"


class DynessModbusDriver(BatteryDriver):
    """Dyness AquaVolt driven through its EMS power mode registers."""

    BRAND = "dyness"
    LABEL = "Dyness AquaVolt"
    MANUFACTURER = "Dyness"
    DEFAULT_MODEL = "AquaVolt"
    SETUP = DYNESS_SETUP
    TRAITS = DriverTraits(
        supports_voltage_taper=False, fixed_power_envelope=True, ip_addressed=True,
        min_soc_range=(5, 50, 20), capacity_field="required",
    )

    @classmethod
    def from_config(cls, battery_config: Mapping, context: DriverContext):
        return cls(
            battery_config["host"], port=int(battery_config.get("port", 502)),
            slave_id=int(battery_config.get("slave_id", 1)),
            max_charge_power_w=context.max_charge_power_w,
            max_discharge_power_w=context.max_discharge_power_w,
            rated_charge_w=int(battery_config.get("device_max_charge_power") or RATED_POWER_MAX_W),
            rated_discharge_w=int(battery_config.get("device_max_discharge_power") or RATED_POWER_MAX_W),
        )

    def __init__(
        self, host: str, port: int = 502, slave_id: int = 1, *,
        max_charge_power_w: int = RATED_POWER_MAX_W, max_discharge_power_w: int = RATED_POWER_MAX_W,
        rated_charge_w: int = RATED_POWER_MAX_W, rated_discharge_w: int = RATED_POWER_MAX_W,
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
        # (EMS mode, W) the device was last told, idle included. It outlives
        # close(): the shared code does not resend an unchanged command after a
        # reconnect, so connect() resumes refreshing it.
        self._active_command: Optional[tuple[int, int]] = None
        self._exit_mode_pending = True   # 27548 is written once per connection
        self._keepalive_task = None
        self._keepalive_interval_s = KEEPALIVE_INTERVAL_S
        self._keepalive_retry_s = KEEPALIVE_RETRY_S
        self._rated_charge_w = int(rated_charge_w)
        self._rated_discharge_w = int(rated_discharge_w)
        self._max_charge_w = min(int(max_charge_power_w), self._rated_charge_w)
        self._max_discharge_w = min(int(max_discharge_power_w), self._rated_discharge_w)
        self._unit_kwarg = _unit_kwarg(self._client)

    @property
    def capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            # SOC limits are enforced in software. Whether the device's own
            # limits still cut in modes 11/12 is unverified (D#1061 H7).
            hardware_soc_cutoff=False, has_force_mode=False, push_telemetry=False,
            discharge_cutoff_range=(5.0, 50.0),
            max_charge_power_w=self._max_charge_w,
            max_discharge_power_w=self._max_discharge_w,
            # No solar: unverified on hardware (D#1061 H10).
            has_mppt_pv=False, has_alarm_registers=False, has_rs485_control=False,
            has_energy_counters=False, has_nominal_capacity=False,
            has_daily_energy_counters=False, has_solar_telemetry=False,
            actuator_latency_s=ACTUATOR_LATENCY_S, readback_latency_s=READBACK_LATENCY_S,
        )

    @property
    def model_label(self) -> str:
        return "Dyness AquaVolt"

    @property
    def connected(self) -> bool:
        return bool(getattr(self._client, "connected", False))

    @property
    def sensor_definitions(self) -> list[dict]:
        return SENSOR_DEFINITIONS

    # No force_mode select nor set_*_power numbers: the hardware has no such
    # registers, so the shared code adds the software manual controls and sends
    # them through apply_setpoint, where the keepalive refreshes them too.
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
        return []

    @property
    def button_definitions(self) -> list[dict]:
        return []

    @property
    def all_definitions(self) -> list[dict]:
        return SENSOR_DEFINITIONS

    @property
    def read_groups(self) -> list[ReadGroup]:
        return [
            ReadGroup("high", ("battery_soc", "battery_power", "battery_voltage")),
            ReadGroup("high", ("power_setpoint",)),
            ReadGroup("medium", ("internal_temperature",)),
            ReadGroup("low", ("battery_soh",)),
        ]

    async def connect(self) -> bool:
        """Open the link. Called with ``_lock`` held too: it must not write."""
        if self.connected:
            return True
        try:
            connected = bool(await self._client.connect())
        except Exception as err:
            if not self._shutting_down:
                _LOGGER.warning("Dyness connection failed: %s", err)
            return False
        if connected:
            self._exit_mode_pending = True
            if self._active_command is not None and not self._shutting_down:
                self._ensure_keepalive(immediate=True)
        return connected

    async def close(self) -> None:
        # Writes nothing and keeps the active command for connect(). After the
        # final standby() nobody reconnects and the device's own expiry
        # restores its previous mode.
        await self._stop_keepalive()
        try:
            self._client.close()
        except Exception:
            pass

    def set_shutting_down(self, value: bool) -> None:
        self._shutting_down = bool(value)

    async def _read(self, block: tuple[int, int]) -> Optional[list[int]]:
        address, count = block
        response = await self._client.read_holding_registers(
            address=address, count=count, **{self._unit_kwarg: self._slave_id}
        )
        if response is None or response.isError():
            return None
        regs = getattr(response, "registers", None)
        return list(regs[:count]) if regs and len(regs) >= count else None

    async def _write(self, address: int, value: int) -> bool:
        try:
            response = await self._client.write_register(
                address=address, value=int(value), **{self._unit_kwarg: self._slave_id}
            )
            ok = response is not None and not response.isError()
        except Exception as err:
            _LOGGER.debug("Dyness write to register %s raised: %s", address, err)
            ok = False
        if not ok and not self._shutting_down:
            _LOGGER.warning("Dyness write failed at register %s", address)
        return ok

    async def read_telemetry(self, keys: Optional[list[str]] = None) -> dict:
        requested = set(keys) if keys is not None else {d["key"] for d in SENSOR_DEFINITIONS}
        snapshot = {}
        # A failed block publishes none of its keys; nothing is replaced by zero.
        async with self._lock:
            if requested & _BATTERY_KEYS:
                words = await self._read(_BLOCK_BATTERY)
                if words is not None:
                    snapshot["battery_voltage"] = words[0]
                    # The sign of 172 is unverified (D#1061 H2): the direction
                    # comes from the battery mode in 173.
                    battery_mode = words[3]
                    if battery_mode == 3:
                        snapshot["battery_power"] = abs(_s16(words[2]))
                    elif battery_mode == 2:
                        snapshot["battery_power"] = -abs(_s16(words[2]))
                    elif battery_mode in (1, 4, 5):
                        snapshot["battery_power"] = 0
            if requested & _BMS_KEYS:
                words = await self._read(_BLOCK_BMS)
                if words is not None:
                    snapshot["internal_temperature"] = _s16(words[0])
                    if 0 <= words[7] <= 100:
                        snapshot["battery_soc"] = words[7]
                    snapshot["battery_soh"] = words[8]
            if "power_setpoint" in requested:
                words = await self._read(_BLOCK_EMS)
                if words is not None:
                    snapshot["power_setpoint"] = _net_power(words[0], words[1])
        return {key: value for key, value in snapshot.items() if key in requested}

    def _ensure_keepalive(self, *, immediate: bool = False) -> None:
        if self._keepalive_task is None or self._keepalive_task.done():
            self._keepalive_task = asyncio.create_task(
                self._keepalive_loop(0.0 if immediate else self._keepalive_interval_s),
                name="omnibattery_dyness_keepalive",
            )

    async def _stop_keepalive(self) -> None:
        task, self._keepalive_task = self._keepalive_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _keepalive_loop(self, delay_s: float) -> None:
        # One loop for as long as a command is active. A new command does not
        # restart it: a power-only change does not rewrite the effective time,
        # so the loop has to reach its tick under a busy controller.
        while self._active_command is not None:
            await asyncio.sleep(delay_s)
            refreshed = await self._refresh_command()
            delay_s = self._keepalive_interval_s if refreshed else self._keepalive_retry_s

    async def _refresh_command(self) -> bool:
        try:
            async with self._lock:
                command = self._active_command
                if command is None:
                    return False
                if not self.connected and not await self.connect():
                    return False
                return await self._send(command, full=True)
        except Exception as err:
            if not self._shutting_down:
                _LOGGER.warning("Dyness keepalive failed: %s", err)
            return False

    async def _send(self, command: tuple[int, int], *, full: bool) -> bool:
        """Write a command and stop at the first failed write."""
        mode, power = command
        if not full:
            return await self._write(REG_EMS_POWER, power)
        if self._exit_mode_pending:
            if not await self._write(REG_EMS_EXIT_MODE, EMS_EXIT_MODE):
                return False
            self._exit_mode_pending = False
        # Before the mode: right whether the device arms the countdown on the
        # mode write or the register is the countdown itself (D#1061 H3).
        if not await self._write(REG_EMS_EFFECTIVE_TIME, EMS_EFFECTIVE_TIME_S):
            return False
        return await self._write_command(mode, power)

    async def _write_command(self, mode: int, power: int) -> bool:
        """The one place the EMS mode is written. Power first, then mode.

        Two function 06 writes: the only form proven on this hardware. One
        function 10 write of 27511-27512 is unverified (D#1061 H5).
        """
        if mode not in _COMMAND_MODES:
            _LOGGER.error("Dyness: refusing to write EMS mode %s", mode)
            return False
        return (await self._write(REG_EMS_POWER, power)
                and await self._write(REG_EMS_MODE, mode))

    async def apply_setpoint(
        self, net_power_w: int, *, mode_hint: Optional[str] = None, read_back: bool = True
    ) -> SetpointResult:
        net = int(net_power_w)
        if net > 0:
            command = (EMS_MODE_CHARGE, min(self._max_charge_w, net))
        elif net < 0:
            command = (EMS_MODE_DISCHARGE, min(self._max_discharge_w, -net))
        else:
            command = (EMS_MODE_IDLE, 0)
        if command[1] <= 0:   # a maximum of 0 W: idle, not a 0 W charge
            command = (EMS_MODE_IDLE, 0)
        applied_net = _net_power(*command)

        async with self._lock:
            active = self._active_command
            if not self.connected and not await self.connect():
                if active != command:
                    self._active_command = None   # never resume a superseded command
                return SetpointResult(ok=False, net_power_w=0, confirmed=False, failure_reason="not_connected")
            if active != command:
                # Same mode, other power: one write. The keepalive covers the rest.
                if not await self._send(command, full=active is None or active[0] != command[0]):
                    # No rollback write: the safe state is the device's own expiry.
                    self._active_command = None
                    return SetpointResult(ok=False, net_power_w=0, confirmed=False,
                                          failure_reason="modbus_write_failed")
                self._active_command = command
            self._ensure_keepalive()

            applied = {"power_setpoint": applied_net}
            if not read_back:
                return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False, applied=applied)
            words = await self._read(_BLOCK_EMS)
            if words is None:
                return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False,
                                      failure_reason="feedback_timeout", applied=applied)
            confirmed = (words[0], words[1]) == command
            return SetpointResult(
                ok=True, net_power_w=applied_net, confirmed=confirmed, exact=confirmed,
                applied={"power_setpoint": _net_power(words[0], words[1])},
            )

    async def write_control(self, key: str, value: int) -> bool:
        return False

    def net_power_from_data(self, data: dict) -> Optional[int]:
        # With no command of its own in force (first start, a failed write) the
        # echo is not Omnibattery's: a battery in its own mode reads 0 W, and
        # the shared code skips a write whose target equals the echo, so an
        # idle target would never be sent and never refreshed.
        value = data.get("power_setpoint")
        if value is None or self._active_command is None:
            return None
        return int(value)

    @property
    def control_dependency_keys(self) -> frozenset:
        return frozenset({"battery_soc", "battery_power", "power_setpoint", "internal_temperature"})

    async def apply_config(self, *, max_soc_pct: float, min_soc_pct: float,
                           max_charge_power_w: int, max_discharge_power_w: int) -> bool:
        # In-memory maxima only. The device's own SOC limits (25356, 25362) and
        # operation mode (25243) are never written (D#1061 H6, H7).
        self._max_charge_w = min(int(max_charge_power_w), self._rated_charge_w)
        self._max_discharge_w = min(int(max_discharge_power_w), self._rated_discharge_w)
        return True

    async def set_charge_cutoff(self, soc_pct: float) -> bool:
        return False

    async def standby(self) -> bool:
        return (await self.apply_setpoint(0, read_back=False)).ok

    @classmethod
    async def probe(cls, host: str, port: int = 502, slave_id: int = 1) -> Optional[int]:
        """Rated power in W (register 1), or None when the battery does not answer."""
        client = AsyncModbusTcpClient(host=host, port=port, timeout=3, retries=0)
        try:
            if not await client.connect():
                return None
            response = await client.read_holding_registers(
                address=REG_RATED_POWER, count=1, **{_unit_kwarg(client): int(slave_id)}
            )
            if response is None or response.isError() or not response.registers:
                return None
            rated_w = int(response.registers[0])
            return rated_w if 1 <= rated_w <= RATED_POWER_MAX_W else None
        except Exception:
            return None
        finally:
            client.close()
