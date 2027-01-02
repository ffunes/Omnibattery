"""Marstek Modbus-TCP driver.

Implements :class:`base.BatteryDriver` for the Marstek Venus family (v2/v3/vA/vD).
Owns the brand-specific knowledge that is currently spread across the coordinator
and control loop:

* which pymodbus timing/timeout/packet-correction a given firmware needs,
* the logical-key -> register/data-type mapping (``REGISTER_MAP`` + the per-model
  entity definitions),
* how a signed net power becomes ``force_mode`` + charge/discharge set-points.

This phase builds and unit-tests the driver in isolation; it is **not yet wired
into the coordinator** (no live behaviour change). Later phases route the
coordinator's connection, read and write paths through it and delete the
duplicated logic.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
import logging
import math
import time
from typing import Optional

from ..const import (
    CELL_VOLTAGE_KEYS_V3,
    CONF_BATTERY_VERSION,
    CONF_DC_PV_CONNECTED,
    CONF_RS485_GATEWAY,
    CONF_SERIAL_PORT,
    CONF_SLAVE_ID,
    DEFAULT_SLAVE_ID,
    DEFAULT_VERSION,
    NORMAL_BALANCE_BMS_CUTOFF_VERSIONS,
    SUPPORTED_VERSIONS,
    MESSAGE_WAIT_MS,
    MESSAGE_WAIT_MS_RS485_GATEWAY,
    PACK_DC_POWER_DEFINITIONS,
    PACK_DC_POWER_KEYS,
    PACK_MAX_CELL_KEYS,
    PACK_MIN_CELL_KEYS,
    PACK_ONLINE_MASK_DEFINITION,
    PACK_ONLINE_MASK_KEY,
    PACK_SOC_KEYS,
    READ_TIMEOUT_S,
    MAX_POWER_BY_VERSION,
    REGISTER_MAP,
)
from ..infra.modbus_helpers import decode_registers
from .marstek_alarms import decode_alarms, with_alarm_registers
from .marstek_client import BLOCK_REFUSED, MarstekModbusClient
from .marstek_flow import MARSTEK_SETUP
from .base import (
    BatteryDriver,
    DriverAlarm,
    DriverCapabilities,
    DriverContext,
    DriverReconciliation,
    DriverTraits,
    LFP_CELL_VOLTAGE_PROFILE,
    ReadGroup,
    ReconcileState,
    SetpointResult,
    TelemetrySnapshot,
)

_LOGGER = logging.getLogger(__name__)

VENUS_D_2500W_MIN_EMS_VERSION = 149
VENUS_D_LEGACY_MAX_POWER_W = 2200


def max_power_for_battery_version(
    battery_version: str,
    ems_version: object = None,
) -> int:
    """Return the safe per-battery power ceiling for a Marstek model/FW.

    Venus D accepts 2500 W only from EMS firmware 149 onward.  Unknown Venus D
    firmware is treated conservatively until register 30200 has been read.
    """
    default = int(MAX_POWER_BY_VERSION.get(battery_version, 2500))
    if battery_version != "vD":
        return default
    try:
        firmware = int(float(ems_version))
    except (TypeError, ValueError):
        return VENUS_D_LEGACY_MAX_POWER_W
    return (
        default
        if firmware >= VENUS_D_2500W_MIN_EMS_VERSION
        else VENUS_D_LEGACY_MAX_POWER_W
    )


def slot_power_ceiling_by_version(battery_config) -> Optional[int]:
    """Time-slot power ceiling of a stored Marstek version (None = unknown version)."""
    version = battery_config.get(CONF_BATTERY_VERSION)
    if version in MAX_POWER_BY_VERSION:
        return max_power_for_battery_version(version, battery_config.get("ems_version"))
    return None


# Firmware families that share the v3 quirks: single TCP slot, int16 power, no
# hardware SOC cut-off registers, packet correction.
_V3_FAMILY = ("v3", "vEMax", "vA", "vD")

# The Venus E Max is a v3 with 3600 W and 10 cells: same register map.
_VENUS_E_V3_MAP = ("v3", "vEMax")

# Venus E v3 BMS telemetry keys that cannot legitimately be 0 while the BMS
# answers over CAN. On firmware 151, a BMS CAN timeout clears both the
# aggregate and pack BMS structs in RAM while Modbus TCP keeps serving 0.
# Silence state toggles solely on the atomic 2 s cell-extrema block (37007/37008)
# so 5 s / 30 s groups cannot oscillate it during staged recovery. Live BMS
# values are held for at most _MAX_BMS_SILENCE_HOLD_S so lasting BMS outages
# surface rather than freezing stale SOC forever. Scoped to the v3 map because
# multi-pack Venus A/D map 37007/37008 to pack 1 only and probe absent slots as 0.
_BMS_LIVENESS_KEYS = frozenset({"max_cell_voltage", "min_cell_voltage"})
_NONZERO_BMS_KEYS = (
    _BMS_LIVENESS_KEYS
    | frozenset({"battery_total_energy", "battery_voltage"})
    | frozenset(CELL_VOLTAGE_KEYS_V3)
)
# Cleared to 0 the same way, but 0 °C is also a real reading: only held back
# while the BMS is known to be silent.
_BMS_TEMPERATURE_KEYS = frozenset({"max_cell_temperature", "min_cell_temperature"})
_MAX_BMS_SILENCE_HOLD_S = 300.0
# Minimum prior SOC (%) for treating a sudden single-poll drop to 0 % as a
# CAN-silence onset race before the 2 s 37007/37008 block notices.
_BMS_SILENCE_MIN_PRIOR_SOC = 5
# Grace window (s) after 37007/37008 recover during which battery_soc = 0 is
# still treated as a staged-recovery placeholder before accepting 0 %.
_BMS_RECOVERY_SOC_GRACE_S = 30.0


def _message_wait_ms(version: str, rs485_gateway: bool = False) -> int:
    """Inter-message spacing for this version and transport.

    The per-version wait is a delay inside the battery's Modbus *TCP* server
    task; the RS485 task has no equivalent (issue #411, disassembled on v3), so
    a battery reached through an RS485 gateway only needs ordinary RTU spacing,
    whatever its firmware.
    """
    if rs485_gateway:
        return MESSAGE_WAIT_MS_RS485_GATEWAY
    return MESSAGE_WAIT_MS.get(version, 50)

# Venus A/D pack-SOC discovery (issue #350). How many packs a Venus A/D has is
# not readable anywhere, so the populated slots are learned from which of them
# answers. Give each slot this many poll cycles ("low" = 30 s) before deciding it
# is absent, so one transient read failure cannot hide a real pack. An empty slot
# may answer 0 rather than failing, so a 0 only disqualifies a slot when the
# aggregate SOC says the battery holds real charge.
_PACK_PROBE_CYCLES = 3
_EMPTY_SLOT_AGGREGATE_SOC = 5

# Everything read per physical pack slot: its SOC and, since #439, its own max
# and min cell voltage. All of it goes through the same start-up probe — three
# tries, then off the schedule for good — so a register that is not there stops
# being asked for instead of costing a frame per cycle forever on a battery with
# one TCP slot.
_PACK_CELL_KEYS = frozenset(PACK_MAX_CELL_KEYS + PACK_MIN_CELL_KEYS)
_PACK_POWER_KEYS = frozenset(PACK_DC_POWER_KEYS)
_SLOT_KEYS = frozenset(PACK_SOC_KEYS) | _PACK_CELL_KEYS | _PACK_POWER_KEYS

# Marstek force_mode register values.
_FORCE_NONE = 0
_FORCE_CHARGE = 1
_FORCE_DISCHARGE = 2

# The Venus E models expose the max-power register in the Marstek app as a
# two-value hardware selector: 800 W or the model's maximum. The integration may
# still keep a lower user software cap.
_POWER_CAP_SELECTOR_VERSIONS = ("v2", "v3", "vEMax")
_VENUS_E_POWER_CAP_LOW_W = 800

# RS485 control-mode toggle. The rs485_control register is a write-command
# register, not a plain bool: 0x55AA enables external (Modbus) control, 0x55BB
# disables it. v3 firmware rejects a plain 0/1 with Modbus exception 3.
_RS485_ENABLE = 21930   # 0x55AA
_RS485_DISABLE = 21947  # 0x55BB

# Set-point echo tolerance for the post-write readback. The battery applies
# writes asynchronously and an RS485-ETH bridge adds latency, so the readback
# 0.2 s after the write can still catch the previous/ramping value. Exact
# equality here produced false ack_mismatch failures (and 5-min pool
# exclusions) on batteries that were delivering the requested power — issue
# #77. Mirrors the non-responsive tracker's 10% delivery tolerance, with a
# floor for small set-points. force_mode is always compared exactly.
_ACK_TOLERANCE_PCT = 0.10
_ACK_TOLERANCE_FLOOR_W = 100


def _load_definitions(version: str) -> dict[str, list[dict]]:
    """Return this Marstek version's per-platform entity definitions.

    Owns the version branch that used to live in the coordinator: each Marstek
    firmware family exposes a different register/entity set. The keys are the HA
    platforms plus ``all`` (the polled union — everything except buttons, which
    are stateless commands and never read). Which registers a version has is
    brand detail, so it belongs in the driver; the coordinator and platform
    setups read these back instead of branching on the version string.
    """
    from ..const import (
        SENSOR_DEFINITIONS,
        NUMBER_DEFINITIONS,
        SELECT_DEFINITIONS,
        SWITCH_DEFINITIONS,
        BINARY_SENSOR_DEFINITIONS,
        BUTTON_DEFINITIONS,
    )

    if version in _VENUS_E_V3_MAP:
        from ..const import (
            SENSOR_DEFINITIONS_V3,
            SENSOR_DEFINITIONS_VEMAX,
            NUMBER_DEFINITIONS_V3,
            NUMBER_DEFINITIONS_VEMAX,
            SELECT_DEFINITIONS_V3,
            SWITCH_DEFINITIONS_V3,
            BINARY_SENSOR_DEFINITIONS_V3,
            BUTTON_DEFINITIONS_V3,
        )
        sensor = SENSOR_DEFINITIONS_V3 if version == "v3" else SENSOR_DEFINITIONS_VEMAX
        number = NUMBER_DEFINITIONS_V3 if version == "v3" else NUMBER_DEFINITIONS_VEMAX
        select = SELECT_DEFINITIONS_V3
        switch = SWITCH_DEFINITIONS_V3
        binary_sensor = BINARY_SENSOR_DEFINITIONS_V3
        button = BUTTON_DEFINITIONS_V3
    elif version in ("vA", "vD"):
        from ..const import (
            SENSOR_DEFINITIONS_VA,
            NUMBER_DEFINITIONS_VA,
            NUMBER_DEFINITIONS_VD,
            SELECT_DEFINITIONS_VA,
            SELECT_DEFINITIONS_VD,
            SWITCH_DEFINITIONS_V3,
            BINARY_SENSOR_DEFINITIONS_V3,
            BUTTON_DEFINITIONS_V3,
        )
        sensor = SENSOR_DEFINITIONS_VA  # identical for vA and vD
        number = NUMBER_DEFINITIONS_VA if version == "vA" else NUMBER_DEFINITIONS_VD
        select = SELECT_DEFINITIONS_VA if version == "vA" else SELECT_DEFINITIONS_VD
        switch = SWITCH_DEFINITIONS_V3
        binary_sensor = BINARY_SENSOR_DEFINITIONS_V3
        button = BUTTON_DEFINITIONS_V3
    else:  # v2 (default)
        sensor = with_alarm_registers(SENSOR_DEFINITIONS)
        number = NUMBER_DEFINITIONS
        select = SELECT_DEFINITIONS
        switch = SWITCH_DEFINITIONS
        binary_sensor = BINARY_SENSOR_DEFINITIONS
        button = BUTTON_DEFINITIONS
    # Polled but entity-less: read only by the driver itself.
    internal = (
        [PACK_ONLINE_MASK_DEFINITION, *PACK_DC_POWER_DEFINITIONS]
        if version in ("vA", "vD") else []
    )

    # Venus D number definitions contain mutable slider metadata.  Each Venus D
    # driver needs its own copy because its maxima can change after EMS firmware
    # detection.  Preserve the established shared-list identity for other models.
    if version == "vD":
        number = deepcopy(number)
    definitions = {
        "sensor": sensor,
        "number": number,
        "select": select,
        "switch": switch,
        "binary_sensor": binary_sensor,
        "button": button,
    }
    definitions["all"] = (
        definitions["sensor"]
        + definitions["number"]
        + definitions["select"]
        + definitions["switch"]
        + definitions["binary_sensor"]
        + internal
    )
    return definitions


_MAX_BLOCK_REGISTERS = 125  # Modbus caps one read at 125 holding registers.


def _register_width(defn: dict) -> int:
    """Registers a definition occupies, matching MarstekModbusClient's default."""
    count = defn.get("count")
    if isinstance(count, int) and count > 0:
        return count
    return 2 if defn.get("data_type") in ("int32", "uint32") else 1


def _probe_family(key: str) -> str:
    """Which probe decides whether a key is polled at all.

    A pack slot that never answers leaves the read groups, and a group goes as
    a whole (see :meth:`MarstekModbusDriver._learn_pack`). Grouping a probed
    key with an unprobed neighbour would therefore let an absent pack take an
    unrelated register out of the poll with it, so they are kept apart - the
    same way a differing scan interval keeps two neighbours apart.
    """
    if key in PACK_SOC_KEYS:
        return "pack-soc"
    if key in _PACK_CELL_KEYS:
        return "pack-cell"
    if key in _PACK_POWER_KEYS:
        return "pack-power"
    return ""


def _pack_power_w(raw: int) -> float:
    """Watts of one pack, + charge, from its voltage and current words."""
    volts, amps = raw >> 16, raw & 0xFFFF
    return round(volts * (amps - 0x10000 if amps & 0x8000 else amps) / 1000.0, 1)


def _derive_register_blocks(definitions: list[dict]) -> list[dict]:
    """Build the contiguous-block table from the entity definitions.

    Same output shape and the same rule as the hand-maintained tables this
    replaces (issue #361): only registers that are already adjacent are grouped,
    never padding across a gap, so an unmapped address can never be pulled into
    a block. What changes is that the rule is applied to every polled register
    instead of the handful somebody noticed, which is where most of the saving
    was still sitting: on a Venus D the per-poll request count drops by about a
    fifth, and it is the two-second group that shrinks most.

    Members of a block must share a scan interval, because a block is scheduled
    as one unit and is fetched whenever it comes due, and must belong to the
    same probe family (see :func:`_probe_family`), because a group that is
    dropped is dropped whole.

    Deriving also settles by itself what the table had to state by hand: only
    vA/vD get the per-pack 34000 block (#439). A v3 shares the entity map but
    not those registers, and its definitions do not carry them, so nothing to
    group is there — where the table had to be told, and giving a v3 the block
    would have burnt a failing read every cycle on the model that can least
    afford one.

    A span of one register is left out: it would be a block with a single
    member, which reads exactly like the per-register path it replaced while
    costing an extra layer to follow when reading a log.
    """
    partitions: dict[tuple, list[dict]] = {}
    for defn in definitions:
        if defn.get("register") is None:
            continue
        partitions.setdefault(
            (defn.get("scan_interval"), _probe_family(defn["key"])), []
        ).append(defn)

    blocks: list[dict] = []
    for (scan_interval, _family), entries in partitions.items():
        entries.sort(key=lambda d: d["register"])
        run: list[dict] = []

        def flush(run: list[dict]) -> None:
            if len(run) < 2:
                return
            start = run[0]["register"]
            end = max(d["register"] + _register_width(d) - 1 for d in run)
            blocks.append({
                "start": start,
                "count": end - start + 1,
                "scan_interval": scan_interval,
                "members": [
                    {
                        "key": d["key"],
                        "offset": d["register"] - start,
                        "count": _register_width(d),
                        "data_type": d.get("data_type", "uint16"),
                    }
                    for d in run
                ],
            })

        end = None
        for defn in entries:
            register = defn["register"]
            last = register + _register_width(defn) - 1
            if run and register <= end + 1 and last - run[0]["register"] + 1 <= _MAX_BLOCK_REGISTERS:
                run.append(defn)
                end = max(end, last)
                continue
            flush(run)
            run = [defn]
            end = last
        flush(run)

    blocks.sort(key=lambda b: b["start"])
    return blocks


def resolve_battery_version(battery_config, name: str | None = None) -> str:
    """The stored ``battery_version``, or the default when absent or unsupported.

    Logs an unsupported value when ``name`` is given (the coordinator passes it, so
    the error is reported once per battery whichever driver is built).
    """
    version = battery_config.get(CONF_BATTERY_VERSION, DEFAULT_VERSION)
    if version not in SUPPORTED_VERSIONS:
        if name is not None:
            _LOGGER.error(
                "[%s] Unsupported battery version: %s. Defaulting to %s",
                name, version, DEFAULT_VERSION,
            )
        return DEFAULT_VERSION
    return version


class MarstekModbusDriver(BatteryDriver):
    """Modbus-TCP driver for a single Marstek battery."""

    BRAND = "marstek"
    SETUP = MARSTEK_SETUP
    TRAITS = DriverTraits(ip_addressed=True)
    LABEL = "Marstek Venus"
    MANUFACTURER = "Marstek"
    DEFAULT_MODEL = "Venus"
    REDACT_KEYS = frozenset({"serial_port", "sn_code"})

    @classmethod
    def traits_for(cls, battery_config) -> DriverTraits:
        version = resolve_battery_version(battery_config)
        # The same stored versions couple their packs and let the BMS own the
        # cutoff; two traits because a driver may have one without the other.
        coupled_packs = version in NORMAL_BALANCE_BMS_CUTOFF_VERSIONS
        traits = replace(
            cls.TRAITS,
            optional_dc_pv_input=version in ("vA", "vD"),
            bms_owns_top_cutoff=coupled_packs,
            sequential_pack_fill=coupled_packs,
            soc_decimals=1 if version in _V3_FAMILY else None,
            # A stored serial port is a serial link, not an IP address.
            ip_addressed=cls.TRAITS.ip_addressed
            and not (battery_config.get("serial_port") or "").strip(),
            hardware_power_cap_choices=version in _POWER_CAP_SELECTOR_VERSIONS,
        )
        # v3/vA/vD enforce the SOC limits in software, so the 30 % of the v2
        # register doesn't apply: the config flow offers what the SOC limit
        # entities offer. Read from the raw stored version, as the form always
        # has (an unsupported one has no cutoff register either).
        version = battery_config.get(CONF_BATTERY_VERSION, DEFAULT_VERSION)
        if REGISTER_MAP.get(version, {}).get("discharging_cutoff_capacity") is None:
            traits = replace(
                traits,
                min_soc_range=(
                    traits.min_soc_range[0],
                    int(DriverCapabilities.discharge_cutoff_range[1]),
                    traits.min_soc_range[2],
                ),
                max_soc_low=int(DriverCapabilities.charge_cutoff_range[0]),
            )
        return traits

    @classmethod
    def slot_power_ceiling(cls, battery_config) -> Optional[int]:
        return slot_power_ceiling_by_version(battery_config)

    @classmethod
    def link_key(cls, battery_config) -> tuple:
        return (
            battery_config.get("host"),
            battery_config.get("port"),
            battery_config.get("serial_port"),
        )

    @classmethod
    def model_version(cls, battery_config, name: str | None = None) -> str:
        return resolve_battery_version(battery_config, name)

    @classmethod
    def from_config(cls, battery_config, context: DriverContext) -> "MarstekModbusDriver":
        return cls(
            battery_config["host"],
            battery_config["port"],
            resolve_battery_version(battery_config),
            battery_config.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID),
            max_charge_power_w=context.max_charge_power_w,
            max_discharge_power_w=context.max_discharge_power_w,
            serial_port=battery_config.get(CONF_SERIAL_PORT) or None,
            ems_version=battery_config.get("ems_version"),
            rs485_gateway=battery_config.get(CONF_RS485_GATEWAY, False),
            dc_pv_connected=bool(
                battery_config.get(CONF_DC_PV_CONNECTED, True)
                and cls.traits_for(battery_config).optional_dc_pv_input
            ),
        )

    def obsolete_entity_suffixes(self) -> tuple[str, ...]:
        """Venus A/D whose MPPT inputs are declared unused own no PV entities."""
        if self.capabilities.has_mppt_pv and not self._dc_pv_connected:
            return ("solar_power", "battery_cell_power")
        return ()

    def coordinator_attributes(self) -> dict:
        return {
            "serial_port": self._serial_port,
            "rs485_gateway": self._rs485_gateway,
            "ems_version": self._ems_version,
        }

    def __init__(
        self,
        host: str,
        port: int,
        version: str,
        slave_id: int = 1,
        *,
        max_charge_power_w: int = 2500,
        max_discharge_power_w: int = 2500,
        definitions: Optional[list[dict]] = None,
        client: Optional[MarstekModbusClient] = None,
        serial_port: Optional[str] = None,
        ems_version: object = None,
        rs485_gateway: bool = False,
        dc_pv_connected: bool = True,
    ) -> None:
        """Build the driver.

        ``definitions`` overrides the entity definition list (each item a dict
        with ``key``/``register``/``data_type``/``count``); it seeds the
        telemetry index used by :meth:`read_telemetry`. Production passes None
        and the driver loads this version's real per-platform definitions
        itself; tests inject a flat list to drive telemetry/capabilities in
        isolation. ``client`` is injectable so unit tests can supply a fake;
        production passes None and a real :class:`MarstekModbusClient` is built
        with version-correct timing. ``rs485_gateway`` says the link reaches the
        battery over RS485 rather than its own Modbus TCP server, which is where
        the v3-family 150 ms inter-message wait lives (issue #411).
        """
        self._version = version
        self._ems_version = ems_version
        self._serial_port = serial_port
        self._rs485_gateway = bool(rs485_gateway)
        self._dc_pv_connected = bool(dc_pv_connected)
        self._is_v3_family = version in _V3_FAMILY
        self._slave_id = slave_id

        if client is None:
            client = MarstekModbusClient(
                host,
                port,
                message_wait_ms=_message_wait_ms(version, rs485_gateway),
                timeout=READ_TIMEOUT_S.get(version, 10),
                is_v3=self._is_v3_family,
                slave_id=slave_id,
                serial_port=serial_port,
            )
        self._client = client

        # Per-platform entity definitions. Production passes ``definitions=None``
        # and the driver loads this version's real register/entity set (the
        # version branch that used to live in the coordinator); the coordinator
        # and platform setups read them back instead of branching on the version
        # string. Tests inject a flat list to exercise telemetry/capabilities in
        # isolation, in which case the per-platform lists stay empty.
        if definitions is None:
            self._definitions = _load_definitions(version)
        else:
            self._definitions = {
                "sensor": [], "number": [], "select": [],
                "switch": [], "binary_sensor": [], "button": [],
                "all": list(definitions),
            }

        # logical key -> (register, data_type, count) for telemetry reads.
        self._telemetry_index: dict[str, tuple[int, str, Optional[int]]] = {}
        for defn in self._definitions["all"]:
            register = defn.get("register")
            if register is None:
                continue
            self._telemetry_index[defn["key"]] = (
                register,
                defn.get("data_type", "uint16"),
                defn.get("count"),
            )

        # Contiguous register-block table for the production path; the injected-
        # definition test path polls every key individually (no blocks). Block
        # batching is an internal read optimisation — see :meth:`read_telemetry`.
        # Derived from the definitions rather than read from a hand-maintained
        # table: same adjacency rule, applied to everything that is polled.
        # The injected-definition test path keeps polling key by key.
        self._register_blocks = (
            _derive_register_blocks(self._definitions["all"]) if definitions is None else []
        )
        self._refused_register_blocks: set[tuple[int, int]] = set()

        # Telemetry grouped into schedulable poll units (see :class:`ReadGroup`):
        # one group per block (read in a single request) plus a singleton group per
        # remaining indexed key. The coordinator iterates these to schedule, gate
        # and lock per group without seeing the register layout.
        self._read_groups = self._build_read_groups()

        # Which pack slots this Venus A/D actually has, learned from the ones
        # that answer (see _learn_pack). Every indexed slot is polled while
        # probing; once the set is frozen the absent ones leave the schedule for
        # good, because re-probing them forever would cost a read timeout per
        # poll on the single-slot v3-family MCU. Keyed per slot: a slot drops out
        # of this dict when it is confirmed or when its attempts run out, and an
        # empty dict means the set is final.
        self._pack_soc_capable = any(k in self._telemetry_index for k in PACK_SOC_KEYS)
        self._packs: set[str] = set()
        self._pack_probes_left: dict[str, int] = {
            key: _PACK_PROBE_CYCLES for key in _SLOT_KEYS if key in self._telemetry_index
        }
        # Last aggregate SOC seen, so the probe can tell an empty slot reading 0
        # from a real pack that is genuinely flat. It arrives in a different read
        # group, hence the cache.
        self._last_aggregate_soc: Optional[float] = None
        # Tracks BMS CAN-silence duration (started on zeroed 37007/37008),
        # hold expiry, and last healthy SOC for v3 firmware 151 placeholder filtering.
        self._bms_silent_since: Optional[float] = None
        self._bms_hold_expired_logged = False
        self._bms_recovered_at: Optional[float] = None
        self._last_good_soc: Optional[float] = None
        self._pending_zero_soc = False

        # The apply-path clamp (apply_setpoint) must be this model's *hardware*
        # ceiling — the writable power register's max — not the user's per-battery
        # limit. The user limit is enforced live via coordinator.max_charge_power,
        # which every apply caller (PD, slots, balance) clamps to first; freezing
        # the user value here trapped charging at whatever was configured at setup
        # even after the user raised the limit. (Same rule the coordinator already
        # documents for Zendure.) Tests inject a flat definition list with no
        # number defs, so fall back to the constructor arg there.
        number_defs = {d.get("key"): d for d in self._definitions["number"]}
        hw_charge_ceiling = int(number_defs.get("max_charge_power", {}).get("max", max_charge_power_w))
        hw_discharge_ceiling = int(number_defs.get("max_discharge_power", {}).get("max", max_discharge_power_w))
        if version == "vD":
            firmware_ceiling = max_power_for_battery_version(version, ems_version)
            hw_charge_ceiling = min(hw_charge_ceiling, firmware_ceiling)
            hw_discharge_ceiling = min(hw_discharge_ceiling, firmware_ceiling)
            self._set_power_definition_ceiling(firmware_ceiling)
        # Minimum operating power = the *setpoint* register floor (0 on every
        # Marstek model). NOT max_charge_power's min (800 W on v2/v3): that is
        # only the lowest ceiling the user may configure, not a power the
        # hardware refuses to deliver, and reading it as a floor pinned
        # predictive charging at 800 W of grid import.
        hw_charge_floor = int(number_defs.get("set_charge_power", {}).get("min", 0))
        hw_discharge_floor = int(number_defs.get("set_discharge_power", {}).get("min", 0))

        # Static capabilities, derived from the register map + the seeded entity
        # definitions so the control layer never branches on the version string.
        # Hardware SOC cut-off registers only exist on v2 (v3/vA/vD enforce in
        # software — REGISTER_MAP carries None). MPPT/PV and alarm registers exist
        # only when their logical keys are present in this model's definitions.
        self._capabilities = DriverCapabilities(
            hardware_soc_cutoff=REGISTER_MAP.get(version, {}).get("charging_cutoff_capacity") is not None,
            has_force_mode=REGISTER_MAP.get(version, {}).get("force_mode") is not None,
            push_telemetry=False,
            max_charge_power_w=hw_charge_ceiling,
            max_discharge_power_w=hw_discharge_ceiling,
            min_charge_power_w=hw_charge_floor,
            min_discharge_power_w=hw_discharge_floor,
            has_mppt_pv="mppt1_power" in self._telemetry_index,
            mppt_power_keys=tuple(
                f"mppt{channel}_power"
                for channel in range(1, 5)
                if f"mppt{channel}_power" in self._telemetry_index
            ),
            has_alarm_registers="alarm_status" in self._telemetry_index,
            has_rs485_control=REGISTER_MAP.get(version, {}).get("rs485_control") is not None,
            has_energy_counters=True,  # battery_total_energy + total_*_energy registers
            # All Marstek models use software-derived daily counters so their
            # reset and same-day migration behaviour stays consistent.
            has_daily_energy_counters=False,
            # v3/vA/vD pace at 150 ms/frame through a single TCP slot, so a setpoint
            # write + the inverter engaging settles slower than v2's 50 ms/frame.
            actuator_latency_s=0.8 if self._is_v3_family else 0.3,
            # vA/vD mirror the AC side in battery_power (#625): their cells are
            # the sum of the packs, dc_power_pack_n.
            dc_power_measured=True,
            cell_voltage_profile=(
                LFP_CELL_VOLTAGE_PROFILE
                if "max_cell_voltage" in self._telemetry_index
                else None
            ),
        )

    def _set_power_definition_ceiling(self, ceiling: int) -> None:
        """Update the four Venus D power-number bounds in this driver instance."""
        for definition in self._definitions["number"]:
            if definition.get("key") in {
                "set_charge_power",
                "set_discharge_power",
                "max_charge_power",
                "max_discharge_power",
            }:
                definition["max"] = int(ceiling)

    def update_ems_version(self, ems_version: object) -> bool:
        """Apply a newly detected Venus D EMS firmware power envelope.

        Returns True when the effective hardware ceiling changed.
        """
        if self._version != "vD":
            return False
        ceiling = max_power_for_battery_version(self._version, ems_version)
        self._ems_version = ems_version
        changed = (
            self._capabilities.max_charge_power_w != ceiling
            or self._capabilities.max_discharge_power_w != ceiling
        )
        self._set_power_definition_ceiling(ceiling)
        if changed:
            self._capabilities = replace(
                self._capabilities,
                max_charge_power_w=ceiling,
                max_discharge_power_w=ceiling,
            )
        return changed

    def reconcile(
        self, data, *, reason, state: ReconcileState | None = None
    ) -> DriverReconciliation | None:
        """Venus D: clamp the device cap at init, follow the EMS firmware on poll."""
        if self._version != "vD" or state is None:
            return None
        if reason == "init":
            # A stale config entry may still carry the former unconditional
            # 2500 W device cap.  The firmware-aware driver is authoritative.
            return DriverReconciliation(
                device_max_charge_power=min(
                    state.device_max_charge_power,
                    self._capabilities.max_charge_power_w,
                ),
                device_max_discharge_power=min(
                    state.device_max_discharge_power,
                    self._capabilities.max_discharge_power_w,
                ),
            )
        if reason != "poll" or not data:
            return None
        ems_version = data.get("ems_version")
        if ems_version is None:
            return None

        firmware_changed = str(state.attributes.get("ems_version")) != str(ems_version)
        changed = self.update_ems_version(ems_version)
        ceiling = self._capabilities.max_charge_power_w
        device_changed = (
            state.device_max_charge_power != ceiling
            or state.device_max_discharge_power != ceiling
        )
        configured_charge = state.configured_max_charge_power
        configured_discharge = state.configured_max_discharge_power
        configured_changed = False
        if configured_charge > ceiling:
            configured_charge = ceiling
            configured_changed = True
        if configured_discharge > ceiling:
            configured_discharge = ceiling
            configured_changed = True

        persist: dict = {}
        message = None
        if firmware_changed or changed or device_changed or configured_changed:
            persist = {
                "ems_version": int(ems_version),
                "device_max_charge_power": ceiling,
                "device_max_discharge_power": ceiling,
            }
            if configured_changed:
                persist["max_charge_power"] = configured_charge
                persist["max_discharge_power"] = configured_discharge
            if changed or configured_changed or device_changed:
                message = "Applied Venus D EMS %s power ceiling: %d W" % (
                    ems_version,
                    ceiling,
                )
        return DriverReconciliation(
            device_max_charge_power=ceiling,
            device_max_discharge_power=ceiling,
            configured_max_charge_power=configured_charge if configured_changed else None,
            configured_max_discharge_power=(
                configured_discharge if configured_changed else None
            ),
            attributes={"ems_version": ems_version},
            persist=persist,
            message=message,
        )

    # --- identity -----------------------------------------------------------

    @property
    def capabilities(self) -> DriverCapabilities:
        return self._capabilities

    def active_alarms(self, data: dict) -> list[DriverAlarm]:
        return decode_alarms(data)

    _MODEL_LABELS: dict[str, str] = {
        "v2": "Venus E v2",
        "v3": "Venus E v3",
        "vEMax": "Venus E Max",
        "vA": "Venus A",
        "vD": "Venus D",
    }

    @property
    def model_label(self) -> str:
        return self._MODEL_LABELS.get(self._version, f"Venus {self._version}")

    # --- entity definitions -------------------------------------------------
    # The driver owns this version's register/entity set; the coordinator and
    # platform setups read these back instead of branching on the version
    # string. ``all_definitions`` is the polled union (buttons excluded).

    @property
    def sensor_definitions(self) -> list[dict]:
        if not self._pack_soc_capable:
            return self._definitions["sensor"]
        # A family still being probed hides nothing, since "has not answered yet"
        # is not "is not there". Each settles on its own, so the SOC entities are
        # not held back by a cell register that may never answer.
        settled = set().union(
            *(
                family
                for family in (frozenset(PACK_SOC_KEYS), _PACK_CELL_KEYS)
                if family.isdisjoint(self._pack_probes_left)
            ),
            set(),
        )
        return [
            d for d in self._definitions["sensor"]
            if d["key"] not in settled or d["key"] in self._packs
        ]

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

    def get_register(self, key: str) -> Optional[int]:
        """Resolve a logical control-register name for this version, or None."""
        return REGISTER_MAP.get(self._version, {}).get(key)

    @property
    def supplemental_discharge_dependency_keys(self) -> frozenset[str]:
        """Telemetry needed to supplement Venus E v3's discharge counter."""
        if self._version not in _VENUS_E_V3_MAP:
            return frozenset()
        return frozenset({"ac_offgrid_power", "inverter_state"})

    def supplemental_discharge_power_w(
        self,
        data: dict,
        updated_keys: frozenset[str],
    ) -> Optional[float]:
        """Return backup output omitted by the Venus E v3 lifetime counter."""
        if (
            not self.supplemental_discharge_dependency_keys
            or "ac_offgrid_power" not in updated_keys
        ):
            return None
        try:
            in_backup_mode = int(data.get("inverter_state")) == 4
            power_w = float(data.get("ac_offgrid_power"))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not in_backup_mode or not math.isfinite(power_w) or power_w <= 0:
            return 0.0
        return power_w

    def supplemental_charge_power_w(
        self,
        data: dict,
        updated_keys: frozenset[str],
    ) -> Optional[float]:
        """Return backup-port charge omitted by the Venus E v3 lifetime counter.

        A grid former charging from its island: power enters the backup port
        (negative) while the state alternates Charge / Backup Mode.
        """
        if (
            not self.supplemental_discharge_dependency_keys
            or "ac_offgrid_power" not in updated_keys
        ):
            return None
        try:
            state = int(data.get("inverter_state"))
            power_w = float(data.get("ac_offgrid_power"))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        # shortcut: inflow only seen with the grid down (island); a grid-present
        # source on the backup port would read as charge. Check if one appears.
        if state not in (2, 4) or not math.isfinite(power_w) or power_w >= 0:
            return 0.0
        return -power_w

    @property
    def _power_dtype(self) -> str:
        return "int16" if self._is_v3_family else "int32"

    # --- connection lifecycle ----------------------------------------------

    @property
    def connected(self) -> bool:
        return self._client.connected

    async def connect(self) -> bool:
        self._bms_silent_since = None
        self._bms_hold_expired_logged = False
        self._bms_recovered_at = None
        self._last_good_soc = None
        self._pending_zero_soc = False
        return await self._client.async_connect()

    async def close(self) -> None:
        await self._client.async_close()

    def set_shutting_down(self, value: bool) -> None:
        self._client.set_shutting_down(value)

    # --- telemetry (read) ---------------------------------------------------

    def _build_read_groups(self) -> list[ReadGroup]:
        """Group the polled keys into schedulable read units (see :class:`ReadGroup`).

        Each contiguous register block becomes one group (collapsed to a single
        request by :meth:`read_telemetry`); every other indexed key becomes its own
        singleton group, in definition order. The group's ``scan_interval`` comes
        from the block table or, for singletons, the entity definition.
        """
        groups: list[ReadGroup] = []
        grouped: set[str] = set()
        for block in self._register_blocks:
            member_keys = tuple(m["key"] for m in block["members"])
            groups.append(ReadGroup(scan_interval=block.get("scan_interval"), keys=member_keys))
            grouped.update(member_keys)
        for defn in self._definitions["all"]:
            key = defn["key"]
            if key in grouped or key not in self._telemetry_index:
                continue
            groups.append(ReadGroup(scan_interval=defn.get("scan_interval"), keys=(key,)))
        return groups

    @property
    def balance_dependency_keys(self) -> frozenset[str]:
        """Per-pack cell voltages, which poll with their entities disabled (#439).

        The balance monitor judges the battery on its worst pack, so it needs
        these whether or not the owner wants fourteen more rows in Home Assistant
        — the same split 37007/37008 and the pack SOCs already have. Every slot
        while the probe is still running, the confirmed ones after; an absent slot
        has left the read groups by then anyway.
        """
        if not self._pack_soc_capable:
            return frozenset()
        indexed = frozenset(
            k for k in PACK_MAX_CELL_KEYS + PACK_MIN_CELL_KEYS
            if k in self._telemetry_index
        )
        if not _PACK_CELL_KEYS.isdisjoint(self._pack_probes_left):
            return indexed
        return indexed & frozenset(self._packs)

    @property
    def _active_pack_keys(self) -> frozenset[str]:
        """Pack-SOC keys worth polling: every slot while probing, the found ones after."""
        if not self._pack_soc_capable:
            return frozenset()
        soc_keys = frozenset(PACK_SOC_KEYS)
        if not soc_keys.isdisjoint(self._pack_probes_left):
            return frozenset(k for k in PACK_SOC_KEYS if k in self._telemetry_index)
        return frozenset(self._packs) & soc_keys

    def _learn_pack(self, key: str, raw: object, snapshot: dict) -> None:
        """Fold one pack-SOC read into the populated-slot set (issue #350).

        A slot the hardware does not have either fails to answer — its key is
        missing from the snapshot — or reads a flat 0. Neither is conclusive on
        its own: a read fails transiently too, and a real pack can sit at 0 %. So
        a 0 disqualifies a slot only while the aggregate SOC says the battery
        holds meaningful charge, and each slot gets _PACK_PROBE_CYCLES attempts
        before it is written off.

        The zeros a written-off slot produced have to be purged, not merely
        stopped. They were stored on every probe cycle, and the coordinator keeps
        what it was last given: dropping the slot from the read groups leaves the
        last 0 behind for good. That is fatal to a verdict taken on the least
        full pack, which is what the charge ceiling is — a battery whose real
        packs sit at 100 % would read 0 and never be judged full. So the slot's key is
        overwritten with None on the cycle it is written off; the coordinator
        stores None as given and the control layer filters it out.
        """
        confirmed = raw is not None and (
            raw != 0
            or (
                key in PACK_SOC_KEYS
                and self._last_aggregate_soc is not None
                and self._last_aggregate_soc <= _EMPTY_SLOT_AGGREGATE_SOC
            )
        )
        if confirmed:
            self._packs.add(key)
            self._pack_probes_left.pop(key, None)
        else:
            self._pack_probes_left[key] -= 1
            if self._pack_probes_left[key] <= 0:
                del self._pack_probes_left[key]
        # SOC and cell voltage are written off separately. The SOC verdict is what
        # the charge ceiling and the discharge floor stand on (#350, #415); the
        # cell registers are a diagnostic (#439), and making the first wait on the
        # second would strand the control layer on a battery that never answers a
        # cell read at all.
        family, label = next(
            (f, name) for f, name in (
                (frozenset(PACK_SOC_KEYS), "SOC"),
                (_PACK_CELL_KEYS, "cell voltage"),
                (_PACK_POWER_KEYS, "power"),
            ) if key in f
        )
        if not family.isdisjoint(self._pack_probes_left):
            return
        absent = family - self._packs
        self._read_groups = [
            g for g in self._read_groups if absent.isdisjoint(g.keys)
        ]
        for gone in absent:
            snapshot[gone] = None
        found = sorted(self._packs & family)
        _LOGGER.info(
            "[%s] Pack %s probe finished: %d present (%s)",
            getattr(self._client, "host", "?"),
            label,
            len(found), ", ".join(found) or "none",
        )

    def _apply_pack_mask(self, mask: int, snapshot: dict) -> None:
        """Let the BMS online mask (32110) decide which slots exist (issue #526).

        The probe decides once, at start-up, and a pack removed after that kept
        its slot in the poll reading a flat 0 — min(pack_soc) then judged a
        battery at 72 % to be empty and it was never given a discharge setpoint
        again until a reload. The mask follows the hardware both ways, so once
        it answers it replaces the probe: an offline slot leaves the read
        groups with its stale value purged to None (the same purge _learn_pack
        does), a slot that comes back is polled again.
        """
        # ponytail: a slot back online also resumes its cell-voltage reads, even
        # if the probe had written those registers off; matters only on a Venus A
        # whose 34005/34006 do not answer, which nobody has reported.
        online = frozenset(
            k for k in _SLOT_KEYS
            if k in self._telemetry_index
            and mask >> (int(k.rsplit("_", 1)[1]) - 1) & 1
        )
        if online == self._packs and not self._pack_probes_left:
            return
        offline = _SLOT_KEYS - online
        for gone in offline & self._telemetry_index.keys():
            snapshot[gone] = None
        self._packs = set(online)
        self._pack_probes_left.clear()
        self._read_groups = [
            g for g in self._build_read_groups() if offline.isdisjoint(g.keys)
        ]
        found = sorted(online & frozenset(PACK_SOC_KEYS))
        _LOGGER.info(
            "[%s] BMS online pack mask %d: %d present (%s)",
            getattr(self._client, "host", "?"), mask,
            len(found), ", ".join(found) or "none",
        )

    @property
    def read_groups(self) -> list[ReadGroup]:
        return self._read_groups

    def untrusted_telemetry_keys(self, snapshot: TelemetrySnapshot) -> frozenset[str]:
        """Flag Venus E v3 zero placeholders emitted during BMS CAN silence.

        On firmware 151, a BMS CAN timeout clears the aggregate and pack BMS
        structs in RAM while Modbus TCP keeps answering 0. Only 37007/37008
        (always polled together every 2 s) toggle silence state so separate
        5 s / 30 s groups cannot oscillate it. Live BMS values are held for
        at most ``_MAX_BMS_SILENCE_HOLD_S`` so a lasting BMS fault surfaces;
        nominal capacity (``battery_total_energy``) stays protected from 0.
        Scoped to the v3 map because Venus A/D map 37007/37008 to pack 1 only.
        """
        if self._version not in _VENUS_E_V3_MAP:
            return frozenset()

        now = time.monotonic()
        was_silent = self._bms_silent_since is not None
        saw_silent = False
        saw_live = False

        for key in _BMS_LIVENESS_KEYS.intersection(snapshot):
            value = snapshot[key]
            if not isinstance(value, (int, float)):
                continue
            if value <= 0:
                saw_silent = True
            else:
                saw_live = True

        if saw_silent and not saw_live:
            self._pending_zero_soc = False
            self._bms_recovered_at = None
            if self._bms_silent_since is None:
                self._bms_silent_since = now
                self._bms_hold_expired_logged = False
                _LOGGER.warning(
                    "Marstek %s BMS reports zeroed telemetry (likely BMS CAN "
                    "timeout); holding last known BMS values for up to %d s.",
                    self.model_label,
                    int(_MAX_BMS_SILENCE_HOLD_S),
                )
        elif saw_live and not saw_silent:
            if was_silent:
                _LOGGER.info("Marstek %s BMS telemetry recovered.", self.model_label)
                self._bms_recovered_at = now
            self._bms_silent_since = None
            self._bms_hold_expired_logged = False

        hold_expired = (
            self._bms_silent_since is not None
            and (now - self._bms_silent_since) >= _MAX_BMS_SILENCE_HOLD_S
        )
        if hold_expired and not self._bms_hold_expired_logged:
            self._bms_hold_expired_logged = True
            _LOGGER.warning(
                "Marstek %s BMS has remained silent for over %d s; "
                "stopping placeholder hold for live BMS telemetry.",
                self.model_label,
                int(_MAX_BMS_SILENCE_HOLD_S),
            )

        discarded: set[str] = set()
        for key in _NONZERO_BMS_KEYS.intersection(snapshot):
            value = snapshot[key]
            if not isinstance(value, (int, float)) or value > 0:
                continue
            if key == "battery_total_energy" or not hold_expired:
                discarded.add(key)
        if self._bms_silent_since is not None and not hold_expired:
            discarded.update(
                k for k in _BMS_TEMPERATURE_KEYS.intersection(snapshot) if snapshot[k] == 0
            )

        soc = snapshot.get("battery_soc")
        if isinstance(soc, (int, float)):
            if soc < 0 or soc > 100:
                discarded.add("battery_soc")
            elif soc > 0:
                self._last_good_soc = soc
                self._pending_zero_soc = False
                self._bms_recovered_at = None
            elif self._bms_silent_since is not None:
                if not hold_expired:
                    discarded.add("battery_soc")
                else:
                    self._last_good_soc = 0
                    self._pending_zero_soc = False
            elif self._bms_recovered_at is not None:
                if (now - self._bms_recovered_at) < _BMS_RECOVERY_SOC_GRACE_S:
                    discarded.add("battery_soc")
                else:
                    self._bms_recovered_at = None
                    self._last_good_soc = 0
                    self._pending_zero_soc = False
            elif (
                self._last_good_soc is not None
                and self._last_good_soc > _BMS_SILENCE_MIN_PRIOR_SOC
                and not self._pending_zero_soc
            ):
                # Guard the gap where battery_soc (5 s) polls just after CAN
                # silence starts and before the 2 s 37007/37008 block notices.
                self._pending_zero_soc = True
                discarded.add("battery_soc")
            else:
                self._last_good_soc = 0
                self._pending_zero_soc = False

        return frozenset(discarded)

    async def read_telemetry(self, keys: Optional[list[str]] = None) -> TelemetrySnapshot:
        """Read the requested logical keys and return raw decoded values.

        Values are *unscaled* — the coordinator applies scale/precision and the
        backward-jump guard, exactly as it does today. Keys not in this version's
        index, or whose read fails, are omitted.

        When the requested keys fully cover a contiguous register block, that block
        is fetched in a single Modbus request (issue #361) and the members decoded
        from the response; the rest are read one register at a time. The coordinator
        passes one :class:`ReadGroup`'s keys per call, so a block group resolves to
        a single block read and a singleton group to one register read.
        """
        self._client.unit_id = self._slave_id
        wanted = list(keys) if keys is not None else list(self._telemetry_index)
        pending = set(wanted)
        snapshot: TelemetrySnapshot = {}

        # Collapse any fully-requested contiguous block into one request.
        for block in self._register_blocks:
            member_keys = [m["key"] for m in block["members"]]
            block_span = (block["start"], block["count"])
            if block_span in self._refused_register_blocks:
                continue
            if not all(k in pending for k in member_keys):
                continue
            pending.difference_update(member_keys)
            regs = await self._client.async_read_block(
                block["start"], block["count"], block_key=f"block_{block['start']}",
            )
            if regs is BLOCK_REFUSED:
                pending.update(member_keys)
                self._refused_register_blocks.add(block_span)
                _LOGGER.warning(
                    "Block read at register %s (%s registers) was refused; "
                    "falling back to individual reads for keys: %s",
                    block["start"], block["count"], ", ".join(member_keys),
                )
                continue
            if regs is None:
                _LOGGER.debug(
                    "Block read at register %s (%s registers) failed; "
                    "dropped keys this cycle: %s",
                    block["start"], block["count"], ", ".join(member_keys),
                )
                continue
            for member in block["members"]:
                words = regs[member["offset"]:member["offset"] + member["count"]]
                value = decode_registers(words, member["data_type"])
                if value is not None:
                    snapshot[member["key"]] = value

        # Per-register reads for everything not served by a block (preserve order).
        for key in wanted:
            if key not in pending:
                continue
            spec = self._telemetry_index.get(key)
            if spec is None:
                continue
            register, data_type, count = spec
            value = await self._client.async_read_register(
                register=register,
                data_type=data_type,
                count=count,
                sensor_key=key,
            )
            if value is not None:
                snapshot[key] = value
            else:
                _LOGGER.debug("Individual read failed for key %s", key)

        if "battery_soc" in snapshot:
            self._last_aggregate_soc = snapshot["battery_soc"]
        # 0 is no reading: a battery that answers has at least one pack. A failed
        # read leaves the key out, so the last known set stands.
        if snapshot.get(PACK_ONLINE_MASK_KEY):
            self._apply_pack_mask(int(snapshot[PACK_ONLINE_MASK_KEY]), snapshot)
        for key in wanted:
            if key in self._pack_probes_left:
                self._learn_pack(key, snapshot.get(key), snapshot)
        # After the probe, which needs the voltage: an idle pack is at 0 W.
        for key in _PACK_POWER_KEYS & snapshot.keys():
            if snapshot[key] is not None:
                snapshot[key] = _pack_power_w(snapshot[key])
        return snapshot

    # --- control (write) ----------------------------------------------------

    async def apply_setpoint(
        self,
        net_power_w: int,
        *,
        mode_hint: Optional[str] = None,
        read_back: bool = True,
    ) -> SetpointResult:
        """Translate a signed net power into Marstek's force_mode + set-points.

        +net = charge, -net = discharge, 0 = idle. Magnitude is clamped to the
        capability envelope. Writes all three registers, then optionally reads
        them back (after a settle delay) to confirm and to capture delivered
        power. The three writes happen back-to-back; the coordinator holds its
        lock around this call so a poll read cannot interleave (v3 atomicity).
        """
        self._client.unit_id = self._slave_id

        if net_power_w > 0:
            charge = min(net_power_w, self._capabilities.max_charge_power_w)
            discharge = 0
            force_mode = _FORCE_CHARGE
            applied_net = charge
        elif net_power_w < 0:
            charge = 0
            discharge = min(-net_power_w, self._capabilities.max_discharge_power_w)
            force_mode = _FORCE_DISCHARGE
            applied_net = -discharge
        else:
            charge = discharge = 0
            force_mode = _FORCE_NONE
            applied_net = 0

        charge_reg = self.get_register("set_charge_power")
        discharge_reg = self.get_register("set_discharge_power")
        force_reg = self.get_register("force_mode")
        if None in (charge_reg, discharge_reg, force_reg):
            return SetpointResult(ok=False, net_power_w=0, confirmed=False, failure_reason="missing_registers")

        ok1 = await self._client.async_write_register(discharge_reg, discharge)
        ok2 = await self._client.async_write_register(charge_reg, charge)
        ok3 = await self._client.async_write_register(force_reg, force_mode)
        if not (ok1 and ok2 and ok3):
            return SetpointResult(
                ok=False, net_power_w=applied_net, confirmed=False,
                failure_reason="modbus_write_failed",
            )

        # Brand-native echo for the coordinator's telemetry cache. On a write-only
        # cycle the regular poll refreshes battery_power, so only the set-points
        # are reported (optimistic).
        if not read_back:
            applied = {
                "force_mode": force_mode,
                "set_charge_power": charge,
                "set_discharge_power": discharge,
            }
            return SetpointResult(ok=True, net_power_w=applied_net, confirmed=False, applied=applied)

        # Let the battery process the commands before reading them back.
        await asyncio.sleep(0.2)

        force_fb = await self._client.async_read_register(force_reg, "uint16")
        charge_fb = await self._client.async_read_register(charge_reg, "uint16")
        discharge_fb = await self._client.async_read_register(discharge_reg, "uint16")
        power_reg = self.get_register("battery_power")
        power_fb = (
            await self._client.async_read_register(power_reg, self._power_dtype)
            if power_reg is not None else None
        )
        if None in (force_fb, charge_fb, discharge_fb, power_fb):
            # Writes were accepted but the readback never followed. No telemetry
            # echo — the coordinator leaves coordinator.data to the next poll.
            return SetpointResult(
                ok=True, net_power_w=applied_net, confirmed=False, failure_reason="feedback_timeout",
            )

        tolerance = max(
            _ACK_TOLERANCE_FLOOR_W, int(_ACK_TOLERANCE_PCT * max(charge, discharge))
        )
        exact = force_fb == force_mode and charge_fb == charge and discharge_fb == discharge
        confirmed = (
            force_fb == force_mode
            and abs(charge_fb - charge) <= tolerance
            and abs(discharge_fb - discharge) <= tolerance
        )
        applied = {
            "force_mode": force_fb,
            "set_charge_power": charge_fb,
            "set_discharge_power": discharge_fb,
            "battery_power": power_fb,
        }
        return SetpointResult(
            ok=True, net_power_w=applied_net, confirmed=confirmed, exact=exact,
            battery_power_w=power_fb, applied=applied,
        )

    async def write_control(self, key: str, value: int) -> bool:
        """Write a single logical control register by key (entity-write path).

        Resolves the logical key to its register for this version and writes the
        already-encoded ``value`` (scaling/command-value choice stays in the entity,
        which owns the user-facing units). Used by the number/select/switch/button
        platforms so they never touch a register address. Returns True if the write
        was accepted, False if this version has no register for the key or the write
        failed.
        """
        reg = self.get_register(key)
        if reg is None:
            return False
        self._client.unit_id = self._slave_id
        value = self._normalize_power_cap(key, value)
        return bool(await self._client.async_write_register(reg, value))

    def _normalize_power_cap(self, key: str, value: int) -> int:
        """Map a requested Venus E max-power cap to the app's register values.

        The Venus E models accept only 800 W or their maximum (2500 W, E Max
        3600 W) in these hardware registers.
        The requested value remains the integration's software limit; this
        conversion only changes what is sent to the battery.
        """
        value = int(value)
        if self._version == "vD" and key in (
            "max_charge_power",
            "max_discharge_power",
        ):
            return min(value, self._capabilities.max_charge_power_w)
        if self._version not in _POWER_CAP_SELECTOR_VERSIONS:
            return value
        if key not in ("max_charge_power", "max_discharge_power"):
            return value
        return (
            _VENUS_E_POWER_CAP_LOW_W
            if value <= _VENUS_E_POWER_CAP_LOW_W
            else MAX_POWER_BY_VERSION[self._version]
        )

    def ac_register_power_w(self, data: dict):
        # ``ac_power`` is +discharge / -charge; the query speaks +charge.
        value = data.get("ac_power")
        return None if value is None else -float(value)

    def net_power_from_data(self, data: dict):
        force = data.get("force_mode")
        charge = data.get("set_charge_power")
        discharge = data.get("set_discharge_power")
        if force is None or charge is None or discharge is None:
            return None
        force = int(round(float(force)))
        if force == _FORCE_CHARGE:
            return int(round(float(charge)))
        if force == _FORCE_DISCHARGE:
            return -int(round(float(discharge)))
        return 0

    @property
    def control_dependency_keys(self) -> frozenset:
        # The pack SOCs ship disabled by default but the discharge floor reads
        # them (issue #350), so they must keep polling regardless.
        return frozenset({
            "set_charge_power", "set_discharge_power",
            "max_charge_power", "max_discharge_power",
            "force_mode",
            "charging_cutoff_capacity", "discharging_cutoff_capacity",
        }) | self._active_pack_keys

    async def apply_config(
        self,
        *,
        max_soc_pct: float,
        min_soc_pct: float,
        max_charge_power_w: int,
        max_discharge_power_w: int,
    ) -> bool:
        """Write the one-time per-battery configuration to the hardware.

        Hardware SOC cut-offs (``charging``/``discharging_cutoff_capacity``) exist
        only on v2; on v3/vA/vD those registers are absent and SOC is enforced in
        software, so the cut-off writes are skipped. Max charge/discharge power
        caps exist on every version. The SOC percentages are converted to the
        cut-off register's deci-percent units here — register detail that belongs
        in the driver. Registers absent for this version are skipped silently.
        Returns True if every applicable write was accepted.

        Concrete to this driver (not on :class:`BatteryDriver`): the exact set of
        config registers is Marstek-specific. Hoist with a semantic name only when
        a second brand needs it.
        """
        self._client.unit_id = self._slave_id
        ok = True
        cutoff_charge_reg = self.get_register("charging_cutoff_capacity")
        if cutoff_charge_reg is not None:
            ok &= await self._write_config_register(cutoff_charge_reg, int(max_soc_pct / 0.1))
        cutoff_discharge_reg = self.get_register("discharging_cutoff_capacity")
        if cutoff_discharge_reg is not None:
            ok &= await self._write_config_register(cutoff_discharge_reg, int(min_soc_pct / 0.1))
        max_charge_reg = self.get_register("max_charge_power")
        if max_charge_reg is not None:
            ok &= await self._write_config_register(
                max_charge_reg,
                self._normalize_power_cap("max_charge_power", max_charge_power_w),
            )
        max_discharge_reg = self.get_register("max_discharge_power")
        if max_discharge_reg is not None:
            ok &= await self._write_config_register(
                max_discharge_reg,
                self._normalize_power_cap("max_discharge_power", max_discharge_power_w),
            )
        return bool(ok)

    async def _write_config_register(self, register: int, value: int) -> bool:
        """Write a setting register only when it does not hold ``value`` already.

        These are the battery's own settings (charge cut-offs, power caps),
        presumably kept in its non-volatile memory, and setup wrote them on every
        Home Assistant start although they rarely change. A register that cannot
        be read is written as before.
        """
        current = await self._client.async_read_register(register, "uint16")
        if current is not None:
            try:
                if int(current) == int(value):
                    return True
            except (TypeError, ValueError):
                pass
        return bool(await self._client.async_write_register(register, value))

    async def set_charge_cutoff(self, soc_pct: float) -> bool:
        """Write only the hardware charge-cutoff register to a SOC percentage.

        Used by the weekly-full-charge and active-balance flows to temporarily
        raise the BMS charge ceiling to 100% and later restore the configured
        max_soc, *without* disturbing the discharge cut-off or the power caps
        that :meth:`apply_config` writes together. The register exists only on
        v2; on v3/vA/vD it is absent (SOC is enforced in software) and this
        returns False so the caller can fall back to software enforcement. The
        deci-percent scaling and the post-write settle are register detail kept
        here, not in the control layer. Returns True only when the write was
        accepted.

        Concrete to this driver (not on :class:`BatteryDriver`): a hardware SOC
        cut-off register is Marstek-specific. Hoist with a semantic name only
        when a second brand needs it.
        """
        reg = self.get_register("charging_cutoff_capacity")
        if reg is None:
            return False
        self._client.unit_id = self._slave_id
        ok = await self._client.async_write_register(reg, int(soc_pct / 0.1))
        await asyncio.sleep(0.1)
        return bool(ok)

    async def standby(self) -> bool:
        """Idle the battery (zero set-points, no force mode) for teardown.

        Distinct from ``apply_setpoint(0)``: this runs during integration unload,
        when the client's inter-message pacing is suppressed (so the connection
        can be released quickly). It therefore paces the three writes itself —
        the same ~50 ms gap the shutdown path used before the driver move — to
        keep the v3 single TCP slot from being hit back-to-back. No readback and
        no telemetry echo: the connection closes immediately after. Returns True
        if every write was accepted, False if a required register is missing.
        """
        discharge_reg = self.get_register("set_discharge_power")
        charge_reg = self.get_register("set_charge_power")
        force_reg = self.get_register("force_mode")
        if None in (discharge_reg, charge_reg, force_reg):
            return False
        self._client.unit_id = self._slave_id
        ok = True
        ok &= await self._client.async_write_register(discharge_reg, 0)
        await asyncio.sleep(0.05)
        ok &= await self._client.async_write_register(charge_reg, 0)
        await asyncio.sleep(0.05)
        ok &= await self._client.async_write_register(force_reg, _FORCE_NONE)
        await asyncio.sleep(0.05)
        return bool(ok)

    async def set_rs485_control(self, enable: bool) -> bool:
        """Enable or disable RS485 (external Modbus) control mode.

        RS485 control mode must be on for the battery to accept power commands;
        a new TCP connection or a standby slip can drop it. ``enable=True`` writes
        the enable command, ``False`` returns control to the battery's internal
        logic. The 0x55AA / 0x55BB toggle values are Marstek transport detail and
        live here, not in the control layer. Returns True if the write was
        accepted, False if this version has no rs485_control register or the write
        failed.

        Concrete to this driver (not on :class:`BatteryDriver`): RS485 is a
        Marstek-specific control gate. A push/MQTT brand has no equivalent; hoist
        with a semantic name only when a second brand needs it.
        """
        reg = self.get_register("rs485_control")
        if reg is None:
            return False
        self._client.unit_id = self._slave_id
        return await self._client.async_write_register(
            reg, _RS485_ENABLE if enable else _RS485_DISABLE
        )

    async def get_rs485_control(self) -> Optional[bool]:
        """Read back RS485 control mode. True=enabled, False=disabled, None on error.

        Used to verify a ``set_rs485_control(True)`` actually took: a v3 that dropped
        forced mode at the BMS full-charge cutoff ACKs the enable write over the
        existing socket but still reads back disabled — only a fresh TCP connection
        makes it stick (which is why an HA restart recovers control).
        """
        reg = self.get_register("rs485_control")
        if reg is None:
            return None
        self._client.unit_id = self._slave_id
        value = await self._client.async_read_register(reg, "uint16")
        if value is None:
            return None
        return value == _RS485_ENABLE

    @classmethod
    async def probe_details(
        cls,
        host: str,
        port: int,
        version: str,
        slave_id: int = 1,
        serial_port: Optional[str] = None,
    ) -> tuple[bool, int | None]:
        """Probe a Marstek and also return its EMS firmware when available."""
        soc_register = REGISTER_MAP.get(version, {}).get("battery_soc")
        if soc_register is None:
            return False, None
        client = MarstekModbusClient(
            host, port,
            message_wait_ms=MESSAGE_WAIT_MS.get(version, 50),
            timeout=READ_TIMEOUT_S.get(version, 10),
            is_v3=version in _V3_FAMILY,
            slave_id=slave_id,
            serial_port=serial_port,
        )
        try:
            if not await client.async_connect():
                return False, None
            value = await client.async_read_register(soc_register, "uint16")
            if value is None:
                return False, None
            ems_version = (
                await client.async_read_register(30200, "uint16")
                if version == "vD"
                else None
            )
            return True, int(ems_version) if ems_version is not None else None
        except Exception as e:
            _LOGGER.debug("Probe of %s:%s (%s) failed: %s", host, port, version, e)
            return False, None
        finally:
            try:
                await client.async_close()
            except Exception:
                pass

    @classmethod
    async def probe(cls, host: str, port: int, version: str, slave_id: int = 1, serial_port: Optional[str] = None) -> bool:
        """Test whether a Marstek battery responds for this version.

        Creates a temporary client, reads the SOC register, then tears it down.
        Returns True if a value was read, False on any failure (bad version,
        connection refused, read timeout, etc.). Used by the config / options flow
        to validate host/port/version before committing them. ``serial_port``, when
        set, probes over Modbus RTU instead of TCP (discussion #350).
        """
        ok, _ems_version = await cls.probe_details(
            host, port, version, slave_id, serial_port
        )
        return ok
