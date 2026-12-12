"""OCPP 1.6J server + driver against a simulated charge point (plan phase 7)."""
from __future__ import annotations

import asyncio
import base64
import socket

import aiohttp
import pytest
from ocpp.routing import on
from ocpp.v16 import ChargePoint, call, call_result
from ocpp.v16.enums import (
    Action,
    ChargePointErrorCode,
    ChargePointStatus,
    ChargingProfileStatus,
    ClearChargingProfileStatus,
    ConfigurationStatus,
    RemoteStartStopStatus,
)

from custom_components.omnibattery.chargers import ocpp16
from custom_components.omnibattery.chargers.base import STATUS_CHARGING, STATUS_UNAVAILABLE
from custom_components.omnibattery.chargers.ocpp_server import OcppServer

CFG = {"charge_point_id": "WB1", "connector_id": 1, "min_current_a": 6, "max_current_a": 16,
       "safe_current_a": 6, "phases": 1}


class _ClientWs:
    def __init__(self, ws):
        self._ws = ws

    async def send(self, message):
        await self._ws.send_str(message)

    async def recv(self):
        msg = await self._ws.receive()
        if msg.type != aiohttp.WSMsgType.TEXT:
            raise ConnectionError("closed")
        return msg.data


class SimChargePoint(ChargePoint):
    def __init__(self, cp_id, ws):
        super().__init__(cp_id, _ClientWs(ws), response_timeout=5)
        self.accept_profiles = True
        self.profiles = []
        self.config = []
        self.cleared = []
        self.remote_starts = []

    @on(Action.remote_start_transaction)
    def on_remote_start(self, id_tag, connector_id=None, **_):
        self.remote_starts.append((connector_id, id_tag))
        return call_result.RemoteStartTransaction(status=RemoteStartStopStatus.accepted)

    @on(Action.set_charging_profile)
    def on_profile(self, connector_id, cs_charging_profiles, **_):
        self.profiles.append((connector_id, cs_charging_profiles))
        status = ChargingProfileStatus.accepted if self.accept_profiles else ChargingProfileStatus.rejected
        return call_result.SetChargingProfile(status=status)

    @on(Action.change_configuration)
    def on_config(self, key, value, **_):
        self.config.append((key, value))
        return call_result.ChangeConfiguration(status=ConfigurationStatus.accepted)

    @on(Action.clear_charging_profile)
    def on_clear(self, **kwargs):
        self.cleared.append(kwargs)
        return call_result.ClearChargingProfile(status=ClearChargingProfileStatus.accepted)


def _session():
    # ThreadedResolver: aiodns needs a selector loop on Windows.
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver()))


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def server():
    srv = OcppServer(hass=None, port=_free_port(), host="127.0.0.1")
    assert await srv.async_start()
    yield srv
    await srv.async_stop()


async def _connect(srv, cp_id="WB1", protocols=("ocpp1.6",), headers=None):
    session = _session()
    ws = await session.ws_connect(
        f"http://127.0.0.1:{srv.port}/{cp_id}", protocols=protocols, headers=headers
    )
    cp = SimChargePoint(cp_id, ws)
    task = asyncio.create_task(cp.start())
    return session, ws, cp, task


async def _close(session, ws, task):
    await ws.close()
    task.cancel()
    await session.close()


async def _until(predicate, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_unknown_station_and_missing_subprotocol_are_refused(server):
    server.driver(CFG)
    async with _session() as session:
        with pytest.raises(aiohttp.WSServerHandshakeError) as err:
            await session.ws_connect(f"http://127.0.0.1:{server.port}/OTHER", protocols=("ocpp1.6",))
        assert err.value.status == 404
        with pytest.raises(aiohttp.WSServerHandshakeError) as err:
            await session.ws_connect(f"http://127.0.0.1:{server.port}/WB1", protocols=("ocpp2.0.1",))
        assert err.value.status == 400


@pytest.mark.parametrize("target", ["//WB1", "/ocpp/WB1/"])
async def test_station_id_is_the_last_path_segment(server, target):
    # Raw request: a V2C Trydan forces a trailing "/" on its URL and sends GET //<id>.
    server.driver(CFG)
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    writer.write(
        f"GET {target} HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: q8cfQ5wu6irSPyJ4WiP3rw==\r\n"
        "Sec-WebSocket-Protocol: ocpp1.6\r\n\r\n".encode()
    )
    await writer.drain()
    assert b" 101 " in await reader.readline()
    await _until(lambda: "WB1" in server.stations)
    writer.close()


async def test_basic_auth_when_a_secret_is_set(server):
    server.driver({**CFG, "auth_secret": "s3cret"})
    async with _session() as session:
        bad = {"Authorization": "Basic " + base64.b64encode(b"WB1:nope").decode()}
        with pytest.raises(aiohttp.WSServerHandshakeError) as err:
            await session.ws_connect(f"http://127.0.0.1:{server.port}/WB1", protocols=("ocpp1.6",), headers=bad)
        assert err.value.status == 401
    good = {"Authorization": "Basic " + base64.b64encode(b"WB1:s3cret").decode()}
    session, ws, cp, task = await _connect(server, headers=good)
    await _until(lambda: "WB1" in server.stations)
    await _close(session, ws, task)


async def test_monitor_mode_boot_leaves_no_profile_of_ours(server):
    server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await cp.call(call.BootNotification(charge_point_model="M", charge_point_vendor="V"))
    await _until(lambda: cp.cleared)
    assert cp.profiles == []  # never capped while Omnibattery only watches
    assert cp.cleared[-1]["id"] == ocpp16.DEFAULT_PROFILE_ID
    await _close(session, ws, task)


async def test_a_car_waiting_in_preparing_gets_its_session_started(server):
    # V2C Trydan: plugged and waiting for the CSMS, 0 A until a session starts.
    server.driver(CFG)  # monitor mode: a plugged car must still charge
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)
    for status in (ChargePointStatus.finishing, ChargePointStatus.preparing):
        await cp.call(call.StatusNotification(connector_id=1, error_code=ChargePointErrorCode.no_error,
                                              status=status))
    await _until(lambda: cp.remote_starts)
    assert cp.remote_starts == [(1, ocpp16.ID_TAG)]  # Finishing (session ended) starts nothing
    await _close(session, ws, task)


async def test_boot_configures_meter_and_writes_the_safe_default_once(server):
    driver = server.driver(CFG)
    server.controlled["WB1"] = True
    session, ws, cp, task = await _connect(server)
    result = await cp.call(call.BootNotification(charge_point_model="M", charge_point_vendor="V"))
    assert result.status == "Accepted"
    await _until(lambda: len(cp.config) == 2 and len(cp.profiles) == 2)
    assert [k for k, _ in cp.config] == ["MeterValueSampleInterval", "MeterValuesSampledData"]
    # Written on connection and again after the boot (a reboot may reset it).
    assert {p["charging_profile_id"] for _, p in cp.profiles} == {ocpp16.DEFAULT_PROFILE_ID}
    connector, profile = cp.profiles[-1]
    assert connector == 0
    assert profile["charging_profile_purpose"] == "TxDefaultProfile"
    assert profile["charging_profile_id"] == ocpp16.DEFAULT_PROFILE_ID
    assert profile["charging_schedule"]["charging_schedule_period"][0]["limit"] == 6
    assert server.state("WB1").boot["vendor"] == "V"
    await cp.call(call.StatusNotification(connector_id=1, error_code=ChargePointErrorCode.no_error,
                                          status=ChargePointStatus.available))
    assert driver.telemetry().status == "idle"
    await _close(session, ws, task)


async def test_session_telemetry_and_own_tx_profile(server):
    driver = server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)
    # A limit before the session waits for StartTransaction.
    result = await driver.set_limit(10)
    assert result.accepted and result.detail == "pending_transaction"
    await cp.call(call.StatusNotification(connector_id=1, error_code=ChargePointErrorCode.no_error,
                                          status=ChargePointStatus.charging))
    started = await cp.call(call.StartTransaction(connector_id=1, id_tag="tag", meter_start=1000,
                                                  timestamp="2026-11-17T10:00:00Z"))
    await _until(lambda: cp.profiles)
    _, profile = cp.profiles[-1]
    assert profile["charging_profile_purpose"] == "TxProfile"
    assert profile["charging_profile_id"] == ocpp16.TX_PROFILE_ID
    assert profile["stack_level"] == ocpp16.STACK_LEVEL
    assert profile["transaction_id"] == started.transaction_id
    assert profile["valid_to"]
    assert profile["charging_schedule"]["charging_schedule_period"][0]["limit"] == 10

    await cp.call(call.MeterValues(connector_id=1, meter_value=[{
        "timestamp": "2026-11-17T10:00:10Z",
        "sampled_value": [
            {"value": "2.3", "measurand": "Power.Active.Import", "unit": "kW"},
            {"value": "10.1", "measurand": "Current.Import", "phase": "L1", "unit": "A"},
            {"value": "nan", "measurand": "Current.Import", "phase": "L2", "unit": "A"},
            {"value": "3500", "measurand": "Energy.Active.Import.Register", "unit": "Wh"},
        ],
    }]))
    tel = driver.telemetry()
    assert tel.status == STATUS_CHARGING and tel.power_w == 2300 and tel.current_a == 10.1
    assert tel.session_energy_kwh == pytest.approx(2.5)

    result = await driver.set_limit(12)
    assert result.accepted and driver.telemetry().limit_a == 12
    cp.accept_profiles = False
    result = await driver.set_limit(14)
    assert not result.accepted and driver.telemetry().limit_a == 12  # never fake success
    assert (await driver.pause()).accepted is False
    cp.accept_profiles = True
    assert (await driver.pause()).accepted
    assert cp.profiles[-1][1]["charging_schedule"]["charging_schedule_period"][0]["limit"] == 0

    await driver.release()  # control switched off: our TxProfile goes
    assert cp.cleared[-1]["id"] == ocpp16.TX_PROFILE_ID
    # The default was already cleared at connection (monitor mode): not resent.
    assert server.state("WB1").default_profile is False
    assert driver.telemetry().limit_a is None and not server.controlled["WB1"]

    await driver.async_close()
    assert cp.cleared and cp.cleared[-1]["id"] == ocpp16.TX_PROFILE_ID  # only our own profile
    assert server._runner is None  # last driver gone -> listener closed
    await _close(session, ws, task)


async def test_disconnect_reads_offline_and_reconnect_replaces_the_session(server):
    driver = server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)
    first = server.stations["WB1"]
    session2, ws2, cp2, task2 = await _connect(server)
    await _until(lambda: server.stations.get("WB1") not in (None, first))
    await _close(session2, ws2, task2)
    await _until(lambda: "WB1" not in server.stations)
    assert driver.telemetry().status == STATUS_UNAVAILABLE
    assert (await driver.set_limit(8)).detail == "offline"
    await _close(session, ws, task)


async def test_busy_port_disables_only_ocpp(server):
    other = OcppServer(hass=None, port=server.port, host="127.0.0.1")
    assert not await other.async_start()
    assert other.error and other.diagnostics()["listening"] is False


async def test_setup_raises_a_repair_on_a_busy_port_and_keeps_the_driver(monkeypatch):
    from types import SimpleNamespace

    from homeassistant.helpers import issue_registry as ir

    from custom_components.omnibattery.chargers.ocpp_server import async_get_ocpp_driver

    created, deleted = [], []
    monkeypatch.setattr(ir, "async_create_issue", lambda hass, domain, issue_id, **kw: created.append(issue_id))
    monkeypatch.setattr(ir, "async_delete_issue", lambda hass, domain, issue_id: deleted.append(issue_id))
    hass = SimpleNamespace(data={})
    with socket.socket() as busy:  # bound, never listening: no firewall prompt
        busy.bind(("0.0.0.0", 0))
        port = busy.getsockname()[1]
        driver = await async_get_ocpp_driver(hass, SimpleNamespace(entry_id="e"), {**CFG, "ocpp_port": port})
    assert created == ["ocpp_port_unavailable"]
    assert driver.telemetry().status == STATUS_UNAVAILABLE  # batteries unaffected, charger offline


async def test_manager_drives_an_ocpp_charger_end_to_end(server):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from custom_components.omnibattery.control import ev_charging as ev

    driver = server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)
    await cp.call(call.StatusNotification(connector_id=1, error_code=ChargePointErrorCode.no_error,
                                          status=ChargePointStatus.preparing))
    await cp.call(call.StartTransaction(connector_id=1, id_tag="t", meter_start=0,
                                        timestamp="2026-11-17T10:00:00Z"))
    # Without a meter reading the car's power is unknown and nothing is raised.
    await cp.call(call.MeterValues(connector_id=1, meter_value=[{
        "timestamp": "2026-11-17T10:00:05Z",
        "sampled_value": [{"value": "0", "measurand": "Power.Active.Import", "unit": "W"}]}]))
    loop = asyncio.get_running_loop()
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None),
                           async_create_task=lambda coro, *_: loop.create_task(coro))
    entry = SimpleNamespace(data={"chargers": [{"charger_key": "k", "control_enabled": True,
                                                "mode": "fast", "priority": "car_first", **CFG}]})
    manager = ev.EVChargingManager(hass, entry, SimpleNamespace(), {"k": driver})
    manager._grid_w = lambda: 500.0
    manager._battery_w = lambda: 0.0
    manager._system_soc = lambda: 50.0
    manager._clear_repair = manager._raise_repair = lambda *_: None
    manager.prepare_cycle(datetime.now(timezone.utc))  # takes control: safe default
    await _until(lambda: any(p[1]["charging_profile_purpose"] == "TxDefaultProfile" for p in cp.profiles))
    await _until(lambda: not manager._tasks)
    manager.prepare_cycle(datetime.now(timezone.utc))
    await _until(lambda: any(p[1]["charging_profile_purpose"] == "TxProfile" for p in cp.profiles))
    await _until(lambda: manager.states["k"].sent_a == 8)
    assert cp.profiles[-1][1]["charging_schedule"]["charging_schedule_period"][0]["limit"] == 8
    await _close(session, ws, task)


async def test_session_started_before_a_restart_is_adopted_from_meter_values(server):
    driver = server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)
    # Reconnected after an HA restart: no BootNotification, no StatusNotification.
    assert (await driver.set_limit(9)).detail == "pending_transaction"
    await cp.call(call.MeterValues(connector_id=1, transaction_id=4242, meter_value=[{
        "timestamp": "2026-11-17T10:00:10Z",
        "sampled_value": [
            {"value": "1200", "measurand": "Power.Active.Import", "phase": "L1-N", "unit": "W"},
            {"value": "1100", "measurand": "Power.Active.Import", "phase": "L2-N", "unit": "W"},
            {"value": "400", "measurand": "Voltage", "phase": "L1-L2", "unit": "V"},
            {"value": "9000", "measurand": "Energy.Active.Import.Register", "unit": "Wh"},
        ]}]))
    await _until(lambda: cp.profiles and cp.profiles[-1][1].get("transaction_id") == 4242)
    assert cp.profiles[-1][1]["charging_schedule"]["charging_schedule_period"][0]["limit"] == 9
    tel = driver.telemetry()
    assert tel.power_w == 2300 and tel.session_energy_kwh == 0  # counted from adoption
    assert tel.status == STATUS_CHARGING  # inferred from the running session
    await _close(session, ws, task)


async def test_silent_meter_reads_unknown_power_only_in_a_session(server):
    from datetime import timedelta

    driver = server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)
    # No session: chargers send no MeterValues, and nothing is drawing.
    assert driver.telemetry().power_w == 0.0
    await cp.call(call.StartTransaction(connector_id=1, id_tag="t", meter_start=0,
                                        timestamp="2026-11-17T10:00:00Z"))
    assert driver.telemetry().power_w is None  # session, no sample yet
    await cp.call(call.MeterValues(connector_id=1, meter_value=[{
        "timestamp": "2026-11-17T10:00:10Z",
        "sampled_value": [{"value": "2300", "measurand": "Power.Active.Import", "unit": "W"}]}]))
    assert driver.telemetry().power_w == 2300
    server.state("WB1").connector(1).sampled_at -= timedelta(seconds=ocpp16.STALE_METER_S + 1)
    assert driver.telemetry().power_w is None
    await _close(session, ws, task)


async def test_reconnect_without_boot_syncs_the_default_once(server):
    driver = server.driver(CFG)
    server.controlled["WB1"] = True
    session, ws, cp, task = await _connect(server)
    await _until(lambda: cp.profiles)
    assert cp.profiles[-1][1]["charging_profile_id"] == ocpp16.DEFAULT_PROFILE_ID
    await _close(session, ws, task)
    await _until(lambda: "WB1" not in server.stations)
    session, ws, cp2, task = await _connect(server)   # HA kept running: state known
    await _until(lambda: "WB1" in server.stations)
    await asyncio.sleep(0.1)
    assert cp2.profiles == []                         # unchanged: not rewritten
    await driver.release()
    await _until(lambda: cp2.cleared and cp2.cleared[-1]["id"] == ocpp16.DEFAULT_PROFILE_ID)
    await _close(session, ws, task)


async def test_a_new_session_gets_our_pause_again(server):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from custom_components.omnibattery.control import ev_charging as ev

    driver = server.driver(CFG)
    session, ws, cp, task = await _connect(server)
    await _until(lambda: "WB1" in server.stations)

    async def plug(tx_meter):
        await cp.call(call.StatusNotification(connector_id=1, error_code=ChargePointErrorCode.no_error,
                                              status=ChargePointStatus.preparing))
        started = await cp.call(call.StartTransaction(connector_id=1, id_tag="t", meter_start=tx_meter,
                                                      timestamp="2026-11-17T10:00:00Z"))
        await cp.call(call.MeterValues(connector_id=1, meter_value=[{
            "timestamp": "2026-11-17T10:00:05Z",
            "sampled_value": [{"value": "0", "measurand": "Power.Active.Import", "unit": "W"}]}]))
        return started.transaction_id

    first = await plug(0)
    loop = asyncio.get_running_loop()
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None),
                           async_create_task=lambda coro, *_: loop.create_task(coro))
    entry = SimpleNamespace(data={"chargers": [{"charger_key": "k", "control_enabled": True,
                                                "mode": "off", "priority": "car_first", **CFG}]})
    manager = ev.EVChargingManager(hass, entry, SimpleNamespace(), {"k": driver})
    manager._grid_w = lambda: 500.0
    manager._battery_w = manager._battery_ac_w = lambda: 0.0
    manager._system_soc = lambda: 50.0
    manager._clear_repair = manager._raise_repair = lambda *_: None
    now = datetime.now(timezone.utc)
    manager.prepare_cycle(now)                         # take control
    await _until(lambda: not manager._tasks)
    manager.prepare_cycle(now)                         # pause
    await _until(lambda: manager.states["k"].sent_a == 0)
    assert cp.profiles[-1][1]["transaction_id"] == first

    await cp.call(call.StopTransaction(meter_stop=10, timestamp="2026-11-17T11:00:00Z",
                                       transaction_id=first))
    await cp.call(call.StatusNotification(connector_id=1, error_code=ChargePointErrorCode.no_error,
                                          status=ChargePointStatus.available))
    manager.prepare_cycle(now)                         # unplugged
    second = await plug(10)
    manager.prepare_cycle(now)                         # plugged again: forget, re-pause
    await _until(lambda: cp.profiles[-1][1].get("transaction_id") == second)
    assert cp.profiles[-1][1]["charging_schedule"]["charging_schedule_period"][0]["limit"] == 0
    await _close(session, ws, task)
