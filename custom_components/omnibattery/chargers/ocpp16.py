"""OCPP 1.6J: message handling per station and the ChargerDriver on top.

Only the normalized model leaves this module (plan §2.2): the manager never
sees a payload. Dynamic limits go in a TxProfile owned by Omnibattery (fixed id
and stack level, bounded validity, renewed); the safe current is a
TxDefaultProfile written once per boot (D11), never the ChargePointMaxProfile.

Our profiles are never cleared: a V2C Trydan reads any ClearChargingProfile as
0 A and ends the session. Giving the charger back writes its maximum instead.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util
from ocpp.routing import after, on
from ocpp.v16 import ChargePoint, call, call_result
from ocpp.v16.datatypes import (
    ChargingProfile,
    ChargingSchedule,
    ChargingSchedulePeriod,
    IdTagInfo,
)
from ocpp.v16.enums import (
    Action,
    AuthorizationStatus,
    ChargingProfileKindType,
    ChargingProfilePurposeType,
    ChargingProfileStatus,
    ChargingRateUnitType,
    MessageTrigger,
    RegistrationStatus,
)

from .base import (
    CHARGING_POWER_W,
    STATUS_CHARGING,
    STATUS_FAULT,
    STATUS_IDLE,
    STATUS_PLUGGED,
    STATUS_UNAVAILABLE,
    ChargerCapabilities,
    ChargerCommandResult,
    ChargerDriver,
    ChargerTelemetry,
)

_LOGGER = logging.getLogger(__name__)

# Omnibattery's own profiles, rewritten by these ids: the manufacturer's and
# the user's profiles are never touched.
TX_PROFILE_ID = 7301
DEFAULT_PROFILE_ID = 7302
STACK_LEVEL = 7
PROFILE_VALIDITY = timedelta(minutes=15)
HEARTBEAT_S = 60
ID_TAG = "omnibattery"  # the idTag of the sessions we start
METER_INTERVAL_S = 10
STALE_METER_S = 6 * METER_INTERVAL_S
START_RETRY_S = 30  # one RemoteStartTransaction at a time
# Plugged with no transaction: where a session can be started.
_STARTABLE = ("Preparing", "Finishing")
MEASURANDS = "Power.Active.Import,Current.Import,Energy.Active.Import.Register"

_STATUS_MAP = {
    "Available": STATUS_IDLE,
    "Preparing": STATUS_PLUGGED,
    "Charging": STATUS_CHARGING,
    "SuspendedEV": STATUS_PLUGGED,
    "SuspendedEVSE": STATUS_PLUGGED,
    "Finishing": STATUS_PLUGGED,
    "Reserved": STATUS_IDLE,
    "Unavailable": STATUS_UNAVAILABLE,
    "Faulted": STATUS_FAULT,
}
_tx_ids = itertools.count(int(dt_util.utcnow().timestamp()) % 1_000_000)


@dataclass
class ConnectorState:
    status: str = STATUS_UNAVAILABLE
    ocpp_status: str | None = None     # as the charger sent it (diagnostics)
    stop_reason: str | None = None     # of the last StopTransaction
    start_sent_at: datetime | None = None
    carried_wh: float = 0.0            # earlier transactions of this plug-in
    power_w: float | None = None
    current_a: float | None = None
    energy_wh: float | None = None
    meter_start_wh: float | None = None
    transaction_id: int | None = None
    sampled_at: datetime | None = None


@dataclass
class StationState:
    connected: bool = False
    boot: dict = field(default_factory=dict)
    last_heartbeat: datetime | None = None
    connectors: dict[int, ConnectorState] = field(default_factory=dict)
    # Our TxDefault on the charger, in amps; None = unknown (new server or
    # charger reboot).
    default_profile: float | None = None

    def connector(self, connector_id: int) -> ConnectorState:
        return self.connectors.setdefault(connector_id, ConnectorState())


def _iso(moment: datetime) -> str:
    return moment.astimezone(dt_util.UTC).isoformat().replace("+00:00", "Z")


def _to_w(value: float, unit: str | None) -> float:
    return value * 1000.0 if (unit or "W").lower() == "kw" else value


def _to_wh(value: float, unit: str | None) -> float:
    return value * 1000.0 if (unit or "Wh").lower() == "kwh" else value


class Ocpp16Station(ChargePoint):
    """One connected charge point. Handlers only update ``state``."""

    def __init__(self, cp_id: str, connection, state: StationState, safe_current_a: float,
                 controlled=lambda: False, max_current_a: float = 16.0) -> None:
        super().__init__(cp_id, connection, response_timeout=10)
        self.state = state
        self.safe_current_a = safe_current_a
        self.max_current_a = max_current_a
        # Monitor mode must not cap the charger: its default is the maximum.
        self.controlled = controlled
        self.pending_limits: dict[int, float] = {}
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @on(Action.boot_notification)
    def on_boot(self, charge_point_vendor, charge_point_model, **kwargs):
        self.state.boot = {"vendor": charge_point_vendor, "model": charge_point_model,
                           "firmware": kwargs.get("firmware_version")}
        return call_result.BootNotification(
            current_time=_iso(dt_util.utcnow()), interval=HEARTBEAT_S,
            status=RegistrationStatus.accepted,
        )

    @after(Action.boot_notification)
    def after_boot(self, **_):
        self._spawn(self.configure())

    async def request_status(self) -> None:
        """Ask every connector's state (a reconnect after an HA restart sends
        no BootNotification, and a steady session no StatusNotification)."""
        try:
            await self.call(call.TriggerMessage(requested_message=MessageTrigger.status_notification))
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("%s: status trigger not accepted: %s", self.id, err)

    async def configure(self) -> None:
        """Meter cadence, and our default once per boot: the safe current
        (D11) while Omnibattery controls the charger, its maximum otherwise."""
        for key, value in (("MeterValueSampleInterval", str(METER_INTERVAL_S)),
                           ("MeterValuesSampledData", MEASURANDS)):
            try:
                await self.call(call.ChangeConfiguration(key=key, value=value))
            except Exception as err:  # noqa: BLE001 - optional on many firmwares
                _LOGGER.debug("%s: %s not set: %s", self.id, key, err)
        try:  # the connector states, without waiting for the next change
            await self.call(call.TriggerMessage(requested_message=MessageTrigger.status_notification))
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("%s: status trigger not accepted: %s", self.id, err)
        self.state.default_profile = None  # a boot may have reset it
        await self.sync_default()

    async def sync_default(self) -> None:
        """Our TxDefault as control wants it: the safe current while
        controlled, the maximum in monitor mode; nothing sent when it already is."""
        wanted = self.safe_current_a if self.controlled() else self.max_current_a
        if self.state.default_profile == wanted:
            return
        try:
            await self.write_default(wanted)
            self.state.default_profile = wanted
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: default profile not written: %s", self.id, err)

    async def write_default(self, amps: float) -> None:
        await self.call(call.SetChargingProfile(
            connector_id=0,
            cs_charging_profiles=ChargingProfile(
                charging_profile_id=DEFAULT_PROFILE_ID,
                stack_level=STACK_LEVEL,
                charging_profile_purpose=ChargingProfilePurposeType.tx_default_profile,
                charging_profile_kind=ChargingProfileKindType.relative,
                charging_schedule=ChargingSchedule(
                    charging_rate_unit=ChargingRateUnitType.amps,
                    charging_schedule_period=[ChargingSchedulePeriod(0, amps)],
                ),
            ),
        ))

    @on(Action.heartbeat)
    def on_heartbeat(self, **_):
        self.state.last_heartbeat = dt_util.utcnow()
        return call_result.Heartbeat(current_time=_iso(dt_util.utcnow()))

    @on(Action.authorize)
    def on_authorize(self, id_tag, **_):
        # Domestic profile: any tag is accepted (never logged).
        return call_result.Authorize(id_tag_info=IdTagInfo(status=AuthorizationStatus.accepted))

    @on(Action.status_notification)
    def on_status(self, connector_id, error_code, status, **_):
        raw, status = status, _STATUS_MAP.get(status, STATUS_UNAVAILABLE)
        if connector_id == 0:
            if status in (STATUS_FAULT, STATUS_UNAVAILABLE):
                for connector in self.state.connectors.values():
                    connector.status = status
        else:
            connector = self.state.connector(connector_id)
            connector.status, connector.ocpp_status = status, raw
            if raw == "Available":  # unplugged: the next car starts from 0
                self.pending_limits.pop(connector_id, None)
                connector.carried_wh = 0.0
                connector.energy_wh = connector.meter_start_wh = None
        return call_result.StatusNotification()

    @after(Action.status_notification)
    def after_status(self, connector_id, status, **_):
        # Chargers that authorise each session (V2C Trydan) wait in Preparing
        # for the CSMS: start it, or a plugged car never charges. Our limits
        # still apply to the session (pending_limits on StartTransaction).
        # Under control a paused car waits: there 0 A would end the session
        # at once, and apply_limit starts it when there is current to give.
        if connector_id and status == "Preparing" and (
            not self.controlled() or self.pending_limits.get(connector_id, 0) > 0
        ):
            self._spawn(self.remote_start(connector_id))

    async def remote_start(self, connector_id: int) -> None:
        connector = self.state.connector(connector_id)
        now = dt_util.utcnow()
        if connector.transaction_id is not None or (
            connector.start_sent_at is not None
            and (now - connector.start_sent_at).total_seconds() < START_RETRY_S
        ):
            return
        connector.start_sent_at = now
        try:
            result = await self.call(call.RemoteStartTransaction(id_tag=ID_TAG, connector_id=connector_id))
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: remote start not sent: %s", self.id, err)
            return
        # Not a warning: a V2C Trydan answers Rejected and starts all the same.
        _LOGGER.debug("%s: remote start %s", self.id, result.status)

    @on(Action.start_transaction)
    def on_start(self, connector_id, id_tag, meter_start, timestamp, **_):
        connector = self.state.connector(connector_id)
        connector.transaction_id = next(_tx_ids)
        connector.meter_start_wh = float(meter_start)
        connector.energy_wh = float(meter_start)
        pending = self.pending_limits.pop(connector_id, None)
        if pending is not None:
            self._spawn(self.apply_limit(connector_id, pending))
        return call_result.StartTransaction(
            transaction_id=connector.transaction_id,
            id_tag_info=IdTagInfo(status=AuthorizationStatus.accepted),
        )

    @on(Action.stop_transaction)
    def on_stop(self, meter_stop, timestamp, transaction_id, **kwargs):
        for connector in self.state.connectors.values():
            if connector.transaction_id == transaction_id:
                connector.transaction_id = None
                connector.stop_reason = kwargs.get("reason")
                # A pause may end the transaction (V2C Trydan): the energy of
                # this plug-in goes on counting across the next one.
                stop, start = float(meter_stop), connector.meter_start_wh or 0.0
                connector.carried_wh += stop - start if stop >= start else stop
                connector.energy_wh = connector.meter_start_wh = None
                connector.power_w = 0.0
        return call_result.StopTransaction()

    @on(Action.meter_values)
    def on_meter_values(self, connector_id, meter_value, transaction_id=None, **_):
        connector = self.state.connector(connector_id)
        adopted = transaction_id is not None and connector.transaction_id is None
        if adopted:
            # A session started before HA (re)started: adopt it, so our limit
            # reaches it instead of waiting for a StartTransaction that will
            # never come. Session energy counts from here.
            connector.transaction_id = transaction_id
            connector.meter_start_wh = None
        for sample in meter_value:
            currents, phase_powers, total_power = [], [], False
            for value in sample.get("sampled_value", []):
                measurand = value.get("measurand", "Energy.Active.Import.Register")
                try:
                    number = float(value["value"])
                except (KeyError, TypeError, ValueError):
                    continue
                if number != number or number in (float("inf"), float("-inf")):
                    continue
                unit = value.get("unit")
                if measurand == "Power.Active.Import" and not value.get("phase"):
                    connector.power_w, total_power = _to_w(number, unit), True
                elif measurand == "Power.Active.Import" and (
                    value.get("phase") in ("L1", "L2", "L3", "L1-N", "L2-N", "L3-N")
                ):  # per-phase line-to-neutral power; never L1-L2
                    phase_powers.append(_to_w(number, unit))
                elif measurand == "Current.Import":
                    currents.append(number)
                elif measurand == "Energy.Active.Import.Register" and not value.get("phase"):
                    connector.energy_wh = _to_wh(number, unit)
            if currents:
                connector.current_a = max(currents)
            if phase_powers and not total_power:
                connector.power_w = sum(phase_powers)
        connector.sampled_at = dt_util.utcnow()
        if connector.meter_start_wh is None and connector.energy_wh is not None:
            connector.meter_start_wh = connector.energy_wh
        elif connector.energy_wh is not None and connector.energy_wh < connector.meter_start_wh:
            # A register that restarts with each session (V2C Trydan: a few Wh
            # in meterStart, then samples from 0).
            connector.meter_start_wh = 0.0
        if connector.transaction_id is not None and connector.status in (
            STATUS_UNAVAILABLE, STATUS_IDLE
        ):
            # Reconnected without a StatusNotification: a running session
            # means a car is there.
            connector.status = (
                STATUS_CHARGING if (connector.power_w or 0) > CHARGING_POWER_W else STATUS_PLUGGED
            )
        if adopted:
            pending = self.pending_limits.pop(connector_id, None)
            if pending is not None:
                self._spawn(self.apply_limit(connector_id, pending))
        return call_result.MeterValues()

    async def apply_limit(
        self, connector_id: int, amps: float, *, bounded: bool = True
    ) -> ChargerCommandResult:
        """Omnibattery's TxProfile on the running transaction. ``bounded``:
        it lapses unless renewed; False for the last word before letting go."""
        connector = self.state.connector(connector_id)
        if connector.transaction_id is None:
            # No session yet: the TxDefault safe current applies; ours follows
            # as soon as StartTransaction arrives.
            self.pending_limits[connector_id] = amps
            if amps > 0 and connector.ocpp_status in _STARTABLE:
                # Current to give and no session (never authorised, or ended
                # by a pause): start one.
                self._spawn(self.remote_start(connector_id))
            return ChargerCommandResult(True, "pending_transaction")
        now = dt_util.utcnow()
        response = await self.call(call.SetChargingProfile(
            connector_id=connector_id,
            cs_charging_profiles=ChargingProfile(
                charging_profile_id=TX_PROFILE_ID,
                stack_level=STACK_LEVEL,
                charging_profile_purpose=ChargingProfilePurposeType.tx_profile,
                charging_profile_kind=ChargingProfileKindType.absolute,
                transaction_id=connector.transaction_id,
                valid_to=_iso(now + PROFILE_VALIDITY) if bounded else None,
                charging_schedule=ChargingSchedule(
                    charging_rate_unit=ChargingRateUnitType.amps,
                    start_schedule=_iso(now),
                    charging_schedule_period=[ChargingSchedulePeriod(0, amps)],
                ),
            ),
        ))
        accepted = getattr(response, "status", None) == ChargingProfileStatus.accepted
        return ChargerCommandResult(accepted, str(getattr(response, "status", "")))

    async def hand_back(self, connector_id: int) -> None:
        """Monitor mode: the running session at the maximum, with no expiry;
        a car left waiting without one gets its session."""
        connector = self.state.connector(connector_id)
        if connector.transaction_id is not None:
            await self.apply_limit(connector_id, self.max_current_a, bounded=False)
        elif connector.ocpp_status in _STARTABLE:
            await self.remote_start(connector_id)


class Ocpp16ChargerDriver(ChargerDriver):
    """A connector of a station served by ``OcppServer``."""

    def __init__(self, server, cfg: dict) -> None:
        self.server = server
        self.cfg = cfg
        self.cp_id = str(cfg["charge_point_id"])
        self.connector_id = int(cfg.get("connector_id", 1))
        self.last_limit_a: float | None = None

    @property
    def station(self) -> Ocpp16Station | None:
        return self.server.stations.get(self.cp_id)

    def capabilities(self) -> ChargerCapabilities:
        cfg = self.cfg
        return ChargerCapabilities(
            min_current_a=float(cfg.get("min_current_a", 6)),
            max_current_a=float(cfg.get("max_current_a", 16)),
            current_step_a=1.0,
            phases=int(cfg.get("phases", 1)),
            nominal_voltage_v=float(cfg.get("nominal_voltage_v", 230)),
            # 0 A in a TxProfile = SuspendedEVSE, session kept. A V2C Trydan
            # ends the session instead; the next limit above 0 starts another.
            zero_is_pause=True,
            confirms_commands=True,
            latency_s=float(cfg.get("latency_s", 10)),
            has_session_energy=True,
        )

    def telemetry(self) -> ChargerTelemetry:
        state = self.server.state(self.cp_id)
        if not state.connected:
            return ChargerTelemetry(status=STATUS_UNAVAILABLE)
        connector = state.connector(self.connector_id)
        status = connector.status
        if status == STATUS_CHARGING and (connector.power_w or 0) <= CHARGING_POWER_W:
            status = STATUS_PLUGGED
        power_w = connector.power_w
        stale = connector.sampled_at is None or (
            dt_util.utcnow() - connector.sampled_at
        ).total_seconds() > STALE_METER_S
        if connector.transaction_id is None:
            # No session, no consumption: chargers send no MeterValues then.
            power_w = (power_w or 0.0) if not stale else 0.0
        elif stale:
            power_w = None  # a session without fresh samples: unknown, not 0 W
        session = None
        if connector.energy_wh is not None and connector.meter_start_wh is not None:
            session = max(0.0, connector.energy_wh - connector.meter_start_wh)
        if session is not None or connector.carried_wh:
            session = (connector.carried_wh + (session or 0.0)) / 1000.0
        return ChargerTelemetry(
            status=status,
            power_w=power_w,
            current_a=connector.current_a,
            session_energy_kwh=session,
            limit_a=self.last_limit_a,
            sampled_at=connector.sampled_at,
        )

    async def set_limit(self, current_a: float | None) -> ChargerCommandResult:
        station = self.station
        if station is None:
            return ChargerCommandResult(False, "offline")
        amps = float(self.cfg.get("max_current_a", 16)) if current_a is None else float(current_a)
        result = await station.apply_limit(self.connector_id, amps)
        if result.accepted:
            self.last_limit_a = amps
        return result

    async def pause(self) -> ChargerCommandResult:
        return await self.set_limit(0.0)

    async def resume(self) -> ChargerCommandResult:
        return ChargerCommandResult(True, "limit_resumes")

    async def take_control(self) -> None:
        self.server.controlled[self.cp_id] = True
        if self.station is not None:
            await self.station.sync_default()

    async def release(self) -> None:
        """Give the charger back: our TxProfile and our default at its maximum."""
        self.server.controlled[self.cp_id] = False
        self.last_limit_a = None
        station = self.station
        if station is not None:
            station.pending_limits.pop(self.connector_id, None)
            await station.hand_back(self.connector_id)
            await station.sync_default()

    release_on_start = release

    async def async_close(self, safe_current_a: float | None = None) -> None:
        station = self.station
        running = station is not None and (
            station.state.connector(self.connector_id).transaction_id is not None
        )
        if running and safe_current_a is not None:
            try:
                # D11: the session goes on at the safe current, with no expiry.
                await asyncio.wait_for(
                    station.apply_limit(self.connector_id, float(safe_current_a), bounded=False), 5
                )
            except Exception:  # noqa: BLE001 - best effort on shutdown
                pass
        await self.server.release(self)

    def diagnostics(self) -> dict[str, Any]:
        return {"cp_id": self.cp_id, "connector_id": self.connector_id, "last_limit_a": self.last_limit_a}
