"""Dyness AquaVolt driver: contract, function-03 block reads and EMS command tests (D#1061)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.omnibattery.drivers import dyness
from custom_components.omnibattery.drivers.base import DriverContext, DriverTraits
from custom_components.omnibattery.drivers.dyness import (
    EMS_MODE_CHARGE,
    EMS_MODE_DISCHARGE,
    EMS_MODE_IDLE,
    DynessModbusDriver,
)
from custom_components.omnibattery.drivers.setup import FlowKind, SetupContext

MODE, POWER, TIME, EXIT = 27511, 27512, 27547, 27548


def _s16(value: int) -> int:
    return value & 0xFFFF


class _Response:
    def __init__(self, registers):
        self.registers = registers
    def isError(self):
        return False


class _Error:
    def isError(self):
        return True


class _FakeClient:
    """Function 03 reads and function 06 writes only; anything else is a bug."""

    def __init__(self):
        self.connected = True
        self.reads = []
        self.writes = []
        self.fail_reads = set()    # block start addresses that answer an error
        self.fail_writes = set()   # registers whose write answers an error
        self.raise_writes = set()  # registers whose write raises
        self.holding = {
            1: 800,
            170: 512, 172: 500, 173: 3,     # 51.2 V, 500 W, charging
            2003: 215, 2010: 87, 2011: 98,  # 21.5 °C, SOC 87 %, SOH 98 %
            MODE: 1, POWER: 0,              # Auto: the vendor's own mode
        }

    async def connect(self):
        self.connected = True
        return True

    def close(self):
        self.connected = False

    async def read_input_registers(self, *args, **kwargs):
        raise AssertionError("the Dyness protocol has no function 04")

    async def write_registers(self, *args, **kwargs):
        raise AssertionError("the driver writes with function 06 only")

    async def read_holding_registers(self, address, count, slave=1):
        for register in range(address, address + count):
            assert register not in (2025, 2026) and not 25000 <= register <= 25132, (
                f"register {register} does not answer on this firmware"
            )
        self.reads.append((address, count, slave))
        if address in self.fail_reads:
            return _Error()
        return _Response([self.holding.get(r, 0) for r in range(address, address + count)])

    async def write_register(self, address, value, slave=1):
        self.writes.append((address, value, slave))
        if address in self.raise_writes:
            raise ConnectionError("gateway gone")
        if address in self.fail_writes:
            return _Error()
        self.holding[address] = value
        return _Response([value])


def _driver(client=None, **kwargs):
    kwargs.setdefault("max_charge_power_w", 800)
    kwargs.setdefault("max_discharge_power_w", 800)
    return DynessModbusDriver("192.0.2.10", client=client or _FakeClient(), **kwargs)


def _context(max_w=2000):
    return DriverContext(
        hass=MagicMock(), name="t", device_key="k", max_charge_power_w=max_w,
        max_discharge_power_w=max_w, persist=lambda k, v: None, stored=lambda k: None,
    )


# --------------------------------------------------------------------------- contract


def test_driver_implements_the_driver_contract():
    assert DynessModbusDriver.__abstractmethods__ == frozenset()
    assert DynessModbusDriver.BRAND == "dyness"
    assert DynessModbusDriver.LABEL == "Dyness AquaVolt"
    assert DynessModbusDriver.SETUP is not None


def test_traits_and_capabilities():
    assert DynessModbusDriver.TRAITS == DriverTraits(
        supports_voltage_taper=False, fixed_power_envelope=True, ip_addressed=True,
        min_soc_range=(5, 50, 20), capacity_field="required",
    )
    caps = _driver(max_charge_power_w=700, max_discharge_power_w=600).capabilities
    assert (caps.max_charge_power_w, caps.max_discharge_power_w) == (700, 600)
    assert caps.has_force_mode is False
    assert caps.push_telemetry is False
    assert caps.discharge_cutoff_range == (5.0, 50.0)
    assert (caps.actuator_latency_s, caps.readback_latency_s) == (2.0, 4.0)
    for absent in ("has_mppt_pv", "has_alarm_registers", "has_rs485_control",
                   "has_energy_counters", "has_nominal_capacity",
                   "has_daily_energy_counters", "has_solar_telemetry"):
        assert getattr(caps, absent) is False, absent


@pytest.mark.asyncio
async def test_no_hardware_soc_cutoff():
    driver = _driver(rated_charge_w=800, rated_discharge_w=800)
    assert driver.capabilities.hardware_soc_cutoff is False
    assert await driver.set_charge_cutoff(100) is False
    assert await driver.apply_config(
        max_soc_pct=100, min_soc_pct=20,
        max_charge_power_w=5000, max_discharge_power_w=300,
    ) is True
    # Only the in-memory maxima move, capped by the stored rated power.
    assert driver.capabilities.max_charge_power_w == 800
    assert driver.capabilities.max_discharge_power_w == 300
    assert driver._client.writes == []


def test_no_native_controls():
    driver = _driver()
    assert driver.number_definitions == []
    assert driver.select_definitions == []
    keys = {d["key"] for d in driver.all_definitions}
    assert not keys & {"force_mode", "set_charge_power", "set_discharge_power", "battery_current"}
    assert driver.manual_control_by_registers is False


@pytest.mark.asyncio
async def test_write_control_is_unsupported():
    client = _FakeClient()
    driver = _driver(client)
    for key in ("force_mode", "set_charge_power", "set_discharge_power", "power_setpoint"):
        assert await driver.write_control(key, 1) is False
    assert client.writes == []


def test_read_groups_partition_keys():
    driver = _driver()
    sensor_keys = {d["key"] for d in driver.sensor_definitions}
    grouped = [key for group in driver.read_groups for key in group.keys]
    assert sorted(grouped) == sorted(sensor_keys)
    assert len(grouped) == len(set(grouped))
    intervals = {d["key"]: d["scan_interval"] for d in driver.sensor_definitions}
    for group in driver.read_groups:
        for key in group.keys:
            assert intervals[key] == group.scan_interval


def test_sensor_definitions_statistics_metadata():
    definitions = {d["key"]: d for d in _driver().sensor_definitions}
    assert set(definitions) == {"battery_soc", "battery_power", "battery_voltage",
                                "internal_temperature", "battery_soh", "power_setpoint"}
    for key, definition in definitions.items():
        assert definition.get("state_class") == "measurement", key
        assert "precision" in definition, key
    for key in ("battery_soc", "battery_power", "battery_voltage", "internal_temperature"):
        assert definitions[key].get("device_class"), key
    assert definitions["battery_voltage"]["scale"] == 0.1
    assert definitions["internal_temperature"]["scale"] == 0.1
    assert definitions["power_setpoint"]["enabled_by_default"] is False


# --------------------------------------------------------------------------- reads


@pytest.mark.asyncio
async def test_reads_use_holding_registers_in_three_blocks():
    client = _FakeClient()
    data = await _driver(client).read_telemetry()
    assert client.reads == [(170, 4, 1), (2003, 9, 1), (MODE, 2, 1)]
    # Raw decoded values: the coordinator applies the definitions' scale.
    assert data == {
        "battery_voltage": 512, "battery_power": 500, "battery_soc": 87,
        "internal_temperature": 215, "battery_soh": 98, "power_setpoint": 0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("keys", "reads"), [
    (["battery_soc"], [(2003, 9, 1)]),
    (["battery_soh"], [(2003, 9, 1)]),
    (["internal_temperature"], [(2003, 9, 1)]),
    (["battery_power"], [(170, 4, 1)]),
    (["power_setpoint"], [(MODE, 2, 1)]),
    (["battery_soc", "battery_power", "battery_voltage"], [(170, 4, 1), (2003, 9, 1)]),
    ([], []),
])
async def test_key_filtered_read_reads_only_needed_blocks(keys, reads):
    client = _FakeClient()
    data = await _driver(client).read_telemetry(keys)
    assert client.reads == reads
    assert set(data) == set(keys)


@pytest.mark.asyncio
@pytest.mark.parametrize(("battery_mode", "raw_power", "expected"), [
    (3, 500, 500),            # charging
    (2, 500, -500),           # discharging
    (3, _s16(-500), 500),     # the sign of 172 is not trusted (H2), only 173
    (2, _s16(-500), -500),
    (1, 500, 0),              # idle
    (4, 7, 0),                # standby
    (5, 7, 0),
    (0, 500, None),           # no battery: no sample
    (9, 500, None),           # unknown mode: no sample
])
async def test_battery_power_sign_follows_battery_mode(battery_mode, raw_power, expected):
    client = _FakeClient()
    client.holding.update({172: raw_power, 173: battery_mode})
    data = await _driver(client).read_telemetry(["battery_power", "battery_voltage"])
    assert data.get("battery_power") == expected
    assert data["battery_voltage"] == 512


@pytest.mark.asyncio
@pytest.mark.parametrize("soc", [101, 65535])
async def test_out_of_range_soc_is_omitted(soc):
    client = _FakeClient()
    client.holding[2010] = soc
    data = await _driver(client).read_telemetry(["battery_soc", "battery_soh"])
    assert data == {"battery_soh": 98}


@pytest.mark.asyncio
async def test_negative_pack_temperature():
    client = _FakeClient()
    client.holding[2003] = _s16(-55)
    data = await _driver(client).read_telemetry(["internal_temperature"])
    assert data == {"internal_temperature": -55}


@pytest.mark.asyncio
@pytest.mark.parametrize(("failed_block", "missing"), [
    (170, {"battery_voltage", "battery_power"}),
    (2003, {"battery_soc", "internal_temperature", "battery_soh"}),
    (MODE, {"power_setpoint"}),
])
async def test_failed_block_read_omits_its_keys(failed_block, missing):
    client = _FakeClient()
    client.fail_reads.add(failed_block)
    driver = _driver(client)
    data = await driver.read_telemetry()
    everything = {d["key"] for d in driver.sensor_definitions}
    assert set(data) == everything - missing   # omitted, never zero


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "power", "expected"), [
    (EMS_MODE_CHARGE, 400, 400),
    (EMS_MODE_DISCHARGE, 400, -400),
    (EMS_MODE_IDLE, 0, 0),
    (1, 400, 0),     # a foreign mode (vendor Auto) is not an Omnibattery command
    (255, 400, 0),
])
async def test_power_setpoint_echo(mode, power, expected):
    client = _FakeClient()
    client.holding.update({MODE: mode, POWER: power})
    data = await _driver(client).read_telemetry(["power_setpoint"])
    assert data == {"power_setpoint": expected}


@pytest.mark.asyncio
async def test_net_power_from_data():
    driver = _driver()
    await driver.apply_setpoint(-250, read_back=False)
    assert driver.net_power_from_data({"power_setpoint": -250}) == -250
    assert driver.net_power_from_data({"power_setpoint": 0}) == 0
    assert driver.net_power_from_data({"battery_power": 100}) is None
    assert driver.control_dependency_keys == frozenset(
        {"battery_soc", "battery_power", "power_setpoint", "internal_temperature"}
    )
    await driver.close()


@pytest.mark.asyncio
async def test_no_echo_until_a_command_is_in_force():
    """The shared code skips a write whose target equals the echo. A battery in
    its own mode reads 0 W, so an idle target would never reach it."""
    client = _FakeClient()   # vendor Auto
    driver = _driver(client)
    data = await driver.read_telemetry(["power_setpoint"])
    assert data == {"power_setpoint": 0}                  # the sensor still reads 0
    assert driver.net_power_from_data(data) is None       # but it is not our command

    await driver.apply_setpoint(0, read_back=False)       # idle held: the echo counts
    assert driver.net_power_from_data(await driver.read_telemetry(["power_setpoint"])) == 0
    await driver.apply_setpoint(-300, read_back=False)
    assert driver.net_power_from_data(await driver.read_telemetry(["power_setpoint"])) == -300

    await driver.close()                                  # the kept command still stands
    assert driver.net_power_from_data({"power_setpoint": -300}) == -300

    await driver.connect()
    client.fail_writes = {POWER}                          # a failed write drops the command
    assert (await driver.apply_setpoint(-400, read_back=False)).ok is False
    assert driver.net_power_from_data({"power_setpoint": -300}) is None
    await driver.close()


# --------------------------------------------------------------------------- commands


@pytest.mark.asyncio
async def test_charge_setpoint_sequence_and_readback():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(500)
    assert client.writes == [(POWER, 500, 1), (MODE, EMS_MODE_CHARGE, 1)]
    assert (result.ok, result.net_power_w, result.confirmed, result.exact) == (True, 500, True, True)
    assert result.applied == {"power_setpoint": 500}
    assert client.reads == [(MODE, 2, 1)]

    clamped = await driver.apply_setpoint(2000, read_back=False)   # above the 800 W maximum
    assert (clamped.ok, clamped.net_power_w, clamped.confirmed) == (True, 800, False)
    assert client.holding[POWER] == 800
    await driver.close()


@pytest.mark.asyncio
async def test_discharge_setpoint_sequence_and_readback():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(-300)
    assert client.writes == [(POWER, 300, 1), (MODE, EMS_MODE_DISCHARGE, 1)]
    assert (result.ok, result.net_power_w, result.confirmed, result.exact) == (True, -300, True, True)
    assert result.applied == {"power_setpoint": -300}

    clamped = await driver.apply_setpoint(-2000, read_back=False)
    assert clamped.net_power_w == -800
    await driver.close()


@pytest.mark.asyncio
async def test_zero_setpoint_writes_idle_mode():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(0)
    assert client.writes == [(POWER, 0, 1), (MODE, EMS_MODE_IDLE, 1)]
    assert (result.ok, result.net_power_w, result.confirmed) == (True, 0, True)
    await driver.close()


@pytest.mark.asyncio
async def test_readback_mismatch_and_timeout_are_not_confirmed():
    client = _FakeClient()
    driver = _driver(client)

    async def ignore_power(address, value, slave=1):   # the device keeps its old power
        client.writes.append((address, value, slave))
        if address != POWER:
            client.holding[address] = value
        return _Response([value])

    client.write_register = ignore_power
    result = await driver.apply_setpoint(500)
    assert (result.ok, result.net_power_w, result.confirmed, result.exact) == (True, 500, False, False)

    client.fail_reads.add(MODE)
    result = await driver.apply_setpoint(-200)
    assert (result.ok, result.confirmed, result.failure_reason) == (True, False, "feedback_timeout")
    await driver.close()


@pytest.mark.asyncio
async def test_same_mode_power_change_writes_only_power():
    client = _FakeClient()
    driver = _driver(client)
    await driver.apply_setpoint(500, read_back=False)
    keepalive = driver._keepalive_task
    client.writes.clear()

    result = await driver.apply_setpoint(600, read_back=False)
    assert client.writes == [(POWER, 600, 1)]
    assert (result.ok, result.net_power_w) == (True, 600)
    # A power change must not restart the refresh timer: that path does not
    # rewrite the mode, so the running loop has to reach its tick.
    assert driver._keepalive_task is keepalive and not keepalive.done()

    client.writes.clear()
    assert await driver._refresh_command() is True
    assert client.writes == [(POWER, 600, 1), (MODE, EMS_MODE_CHARGE, 1)]

    client.writes.clear()   # a mode change is a full sequence again, exit mode aside
    await driver.apply_setpoint(-600, read_back=False)
    assert client.writes == [(POWER, 600, 1), (MODE, EMS_MODE_DISCHARGE, 1)]
    await driver.close()


@pytest.mark.asyncio
async def test_unchanged_command_is_not_rewritten():
    client = _FakeClient()
    driver = _driver(client)
    first = await driver.apply_setpoint(500, read_back=False)
    writes = list(client.writes)
    second = await driver.apply_setpoint(500, read_back=False)
    third = await driver.apply_setpoint(0, read_back=False)
    idle_writes = list(client.writes)
    fourth = await driver.apply_setpoint(0, read_back=False)
    assert first.net_power_w == second.net_power_w == 500
    assert third.ok and fourth.ok
    assert idle_writes[:len(writes)] == writes and client.writes == idle_writes
    await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [255, 1, 6, 16, 0])
async def test_write_command_rejects_unknown_modes(mode):
    client = _FakeClient()
    assert await _driver(client)._write_command(mode, 100) is False
    assert client.writes == []


@pytest.mark.asyncio
async def test_mode_255_is_never_written():
    """255 on 27511 leaves the battery in the EmsForceToWait fault (unplug + 5 min)."""
    client = _FakeClient()
    driver = _driver(client)
    for net in (500, 255, -255, 0, -800):
        await driver.apply_setpoint(net)
        await driver._refresh_command()
    await driver.standby()
    await driver.close()
    await driver.connect()
    await driver._refresh_command()
    client.connected = False   # dropped link: reconnect inside the refresh
    await driver._refresh_command()
    for register in (POWER, MODE):
        client.fail_writes = {register}
        await driver.apply_setpoint(300)
        await driver.apply_setpoint(-300)
        await driver._refresh_command()
    client.fail_writes = set()
    await driver.standby()
    await driver.close()
    assert any(address == MODE for address, _value, _slave in client.writes)
    assert {value for address, value, _slave in client.writes if address == MODE} <= {
        EMS_MODE_CHARGE, EMS_MODE_DISCHARGE, EMS_MODE_IDLE,
    }


@pytest.mark.asyncio
async def test_keepalive_refreshes_active_command():
    client = _FakeClient()
    driver = _driver(client)
    assert await driver._refresh_command() is False   # nothing to refresh yet
    await driver.apply_setpoint(-400, read_back=False)
    assert driver._keepalive_task is not None and not driver._keepalive_task.done()
    client.writes.clear()
    assert await driver._refresh_command() is True
    assert client.writes == [(POWER, 400, 1), (MODE, EMS_MODE_DISCHARGE, 1)]
    await driver.close()


@pytest.mark.asyncio
async def test_keepalive_also_refreshes_idle():
    """Idle is an EMS mode like the others: a power cycle loses it too."""
    client = _FakeClient()
    driver = _driver(client)
    await driver.apply_setpoint(0, read_back=False)
    assert driver._keepalive_task is not None and not driver._keepalive_task.done()
    client.writes.clear()
    assert await driver._refresh_command() is True
    assert client.writes == [(POWER, 0, 1), (MODE, EMS_MODE_IDLE, 1)]
    await driver.close()


@pytest.mark.asyncio
async def test_keepalive_refresh_failure_keeps_the_command_for_the_retry():
    client = _FakeClient()
    driver = _driver(client)
    await driver.apply_setpoint(500, read_back=False)
    client.fail_writes = {POWER}
    assert await driver._refresh_command() is False
    client.fail_writes = set()
    client.writes.clear()
    assert await driver._refresh_command() is True
    assert client.writes[-1] == (MODE, EMS_MODE_CHARGE, 1)
    await driver.close()


@pytest.mark.asyncio
async def test_expiry_registers_are_never_written():
    """27547 and 27548 do nothing on this firmware (D#1061 H3)."""
    client = _FakeClient()
    driver = _driver(client)
    for net in (500, 600, -300, 0, 200):
        await driver.apply_setpoint(net, read_back=False)
        await driver._refresh_command()
    client.connected = False   # the link drops and the refresh reconnects
    assert await driver._refresh_command() is True
    assert not [w for w in client.writes if w[0] in (TIME, EXIT)]
    await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("register", [POWER, MODE])
async def test_write_failure_at_each_step(register, raises):
    client = _FakeClient()
    driver = _driver(client)
    (client.raise_writes if raises else client.fail_writes).add(register)
    result = await driver.apply_setpoint(500)
    assert (result.ok, result.net_power_w, result.confirmed) == (False, 0, False)
    assert result.failure_reason == "modbus_write_failed"
    assert driver._active_command is None
    assert client.writes[-1][0] == register   # nothing after the failed write
    assert client.reads == []

    # Nothing is refreshed: the controller's next cycle sends it again.
    writes = list(client.writes)
    assert await driver._refresh_command() is False
    assert client.writes == writes

    client.fail_writes, client.raise_writes = set(), set()
    client.writes.clear()
    retry = await driver.apply_setpoint(500, read_back=False)
    assert retry.ok is True
    assert client.writes == [(POWER, 500, 1), (MODE, EMS_MODE_CHARGE, 1)]
    await driver.close()


@pytest.mark.asyncio
async def test_power_only_write_failure():
    client = _FakeClient()
    driver = _driver(client)
    await driver.apply_setpoint(500, read_back=False)
    client.writes.clear()
    client.fail_writes = {POWER}
    result = await driver.apply_setpoint(600, read_back=False)
    assert (result.ok, result.failure_reason) == (False, "modbus_write_failed")
    assert client.writes == [(POWER, 600, 1)]
    assert driver._active_command is None
    await driver.close()


@pytest.mark.asyncio
async def test_not_connected_setpoint_fails_without_writing():
    client = _FakeClient()
    driver = _driver(client)
    client.connected = False

    async def refuse():
        return False

    client.connect = refuse
    result = await driver.apply_setpoint(500)
    assert (result.ok, result.net_power_w, result.failure_reason) == (False, 0, "not_connected")
    assert client.writes == []


@pytest.mark.asyncio
async def test_reconnect_keeps_the_command_alive():
    """The shared code does not resend an unchanged command after a reconnect."""
    client = _FakeClient()
    driver = _driver(client)
    await driver.apply_setpoint(500, read_back=False)
    client.writes.clear()

    await driver.close()
    assert client.writes == []                     # close() releases nothing itself
    assert client.connected is False
    assert driver._keepalive_task is None
    assert driver._active_command == (EMS_MODE_CHARGE, 500)

    assert await driver.connect() is True
    for _ in range(20):                            # the first refresh is immediate
        if len(client.writes) >= 2:
            break
        await asyncio.sleep(0)
    assert client.writes == [(POWER, 500, 1), (MODE, EMS_MODE_CHARGE, 1)]
    assert driver._keepalive_task is not None and not driver._keepalive_task.done()

    # A reconnect with the loop still running (no close first) keeps that loop.
    keepalive = driver._keepalive_task
    client.connected = False
    assert await driver.connect() is True
    assert driver._keepalive_task is keepalive
    await driver.close()


@pytest.mark.asyncio
async def test_connect_without_a_command_starts_no_keepalive():
    client = _FakeClient()
    client.connected = False
    driver = _driver(client)
    assert await driver.connect() is True
    assert driver._keepalive_task is None
    assert client.writes == []


@pytest.mark.asyncio
async def test_standby_writes_idle():
    client = _FakeClient()
    driver = _driver(client)
    await driver.apply_setpoint(500, read_back=False)
    assert await driver.standby() is True
    assert (client.holding[MODE], client.holding[POWER]) == (EMS_MODE_IDLE, 0)
    assert client.reads == []
    await driver.close()


# --------------------------------------------------------------------------- probe and flow


class _ProbeClient:
    instances: list = []
    registers = [800]
    connects = True

    def __init__(self, host, port, timeout, retries):
        self.reads = []
        self.closed = False
        type(self).instances.append(self)

    async def connect(self):
        return type(self).connects

    async def read_input_registers(self, *args, **kwargs):
        raise AssertionError("the Dyness protocol has no function 04")

    async def read_holding_registers(self, address, count, slave=1):
        self.reads.append((address, count, slave))
        registers = type(self).registers
        return _Error() if registers is None else _Response(registers)

    def close(self):
        self.closed = True


@pytest.fixture
def probe_client(monkeypatch):
    _ProbeClient.instances, _ProbeClient.registers, _ProbeClient.connects = [], [800], True
    monkeypatch.setattr(dyness, "AsyncModbusTcpClient", _ProbeClient)
    return _ProbeClient


@pytest.mark.asyncio
async def test_probe_reads_rated_power(probe_client):
    assert await DynessModbusDriver.probe("192.0.2.10", 502, 7) == 800
    assert probe_client.instances[0].reads == [(1, 1, 7)]
    assert probe_client.instances[0].closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("registers", "connects"), [
    (None, True),       # Modbus error
    ([0], True),        # not a rated power
    ([60001], True),
    ([800], False),     # no TCP connection
])
async def test_probe_failure(probe_client, registers, connects):
    probe_client.registers, probe_client.connects = registers, connects
    assert await DynessModbusDriver.probe("192.0.2.10", 502, 1) is None
    assert probe_client.instances[0].closed is True


def test_flow_requires_capacity():
    import voluptuous as vol

    context = SetupContext(kind=FlowKind.CONFIG, battery=None, entry=None, coordinator=None)
    fields = DynessModbusDriver.SETUP.limits_schema({}, {}, context)
    capacity = next(marker for marker in fields if marker.schema == "battery_capacity_kwh")
    assert isinstance(capacity, vol.Required)
    assert fields[capacity].config["min"] == 0.01
    assert len(fields) == 1   # one limits field on top of the shared ones, no more


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["battery_connection_dyness", "reconfigure_battery_dyness"])
async def test_connection_steps_store_the_rated_power(probe_client, step):
    setup = DynessModbusDriver.SETUP
    assert (setup.entry_step, setup.reconfigure_entry_step) == (
        "battery_connection_dyness", "reconfigure_battery_dyness",
    )
    shown = []
    flow = SimpleNamespace(
        battery_index=0,
        async_show_form=lambda **kwargs: shown.append(kwargs) or kwargs,
        _migrate_battery_registry_ids=lambda *args: None,
    )
    context = SetupContext(kind=FlowKind.CONFIG, battery=None, entry=None, coordinator=None)
    user_input = {"name": "Dyness AquaVolt 1", "host": "192.0.2.10", "port": 502, "slave_id": 1}

    form = await setup.steps[step](flow, None, context)
    assert form["step_id"] == step
    assert len(form["data_schema"].schema) == 4   # name, gateway IP, port, slave id

    assert await setup.steps[step](flow, dict(user_input), context) == {
        **user_input, "brand": "dyness",
        "device_max_charge_power": 800, "device_max_discharge_power": 800,
    }

    probe_client.registers = None
    failed = await setup.steps[step](flow, dict(user_input), context)
    assert failed["errors"] == {"base": "cannot_connect"}


@pytest.mark.asyncio   # the real pymodbus client needs a running loop
async def test_power_ceilings_from_rated_power():
    stored = {"host": "192.0.2.10", "device_max_charge_power": 800, "device_max_discharge_power": 750}
    assert DynessModbusDriver.SETUP.power_ceilings(stored) == (800, 750)

    # The stored rated power also caps what the coordinator hands the driver.
    caps = DynessModbusDriver.from_config(stored, _context(max_w=2000)).capabilities
    assert (caps.max_charge_power_w, caps.max_discharge_power_w) == (800, 750)
    caps = DynessModbusDriver.from_config(stored, _context(max_w=500)).capabilities
    assert (caps.max_charge_power_w, caps.max_discharge_power_w) == (500, 500)


# --------------------------------------------------------------------------- read-only battery


@pytest.mark.asyncio
async def test_a_read_only_battery_gets_none_of_the_drivers_own_writes():
    """Connect, poll every read group and close without a command: nothing is written."""
    client = _FakeClient()
    client.connected = False
    driver = _driver(client)
    driver.read_only = True
    driver._keepalive_interval_s = driver._keepalive_retry_s = 0.01

    assert await driver.connect()
    for _ in range(3):
        for group in driver.read_groups:
            await driver.read_telemetry(list(group.keys))
        await driver.read_telemetry()
        await asyncio.sleep(0.02)
    await driver.close()
    assert await driver.connect()          # a reconnect must not resume anything
    await asyncio.sleep(0.02)
    await driver.close()

    assert client.writes == []
