"""Solis Nexus driver contract, Modbus block reads and RC setpoint tests."""
from __future__ import annotations

import pytest

try:
    from pymodbus.pdu import ExceptionResponse
except ImportError:  # renamed in pymodbus 3.17, which also takes the device id first
    from pymodbus.pdu import PDUexception

    def ExceptionResponse(function_code, exception_code):
        return PDUexception(1, function_code, exception_code)

from custom_components.omnibattery.drivers.solis_nexus import (
    HOLDING_REGISTERS,
    SolisNexusDriver,
)


class _Response:
    def __init__(self, registers):
        self.registers = registers
    def isError(self):
        return False


class _FakeClient:
    def __init__(self):
        self.connected = True
        self.input_reads = []
        self.holding_reads = []
        self.writes = []
        self.holding = {
            HOLDING_REGISTERS["force_mode"]: 1,
            HOLDING_REGISTERS["set_charge_power"]: 105,
            HOLDING_REGISTERS["set_discharge_power"]: 0,
        }
    async def connect(self):
        self.connected = True
        return True
    def close(self):
        self.connected = False
    async def read_input_registers(self, address, count, slave=1):
        self.input_reads.append((address, count, slave))
        # Direction=0 (charging), SOC=87%, BMS voltage raw=5120 (51.20 V).
        values = {
            33133: [520, 15],
            33135: [0],
            33139: [87],
            33140: [95],
            33141: [5120, 100, 200, 150],
            33149: [0, 1200, 0, 500],
            33151: [0, 500],
            33079: [0, 1500],
        }
        return _Response(values[address][:count])
    async def read_holding_registers(self, address, count, slave=1):
        self.holding_reads.append((address, count, slave))
        return _Response([self.holding.get(address, 0)])
    async def write_register(self, address, value, slave=1):
        self.writes.append((address, value, slave))
        self.holding[address] = value
        return _Response([value])


def _driver(client=None):
    return SolisNexusDriver("192.0.2.10", client=client or _FakeClient())



def test_phase_protection_uses_signed_active_power_register():
    driver = _driver()

    # Register 33079 is positive for export/discharge and negative for
    # import/charge; the controller convention is the inverse.
    assert driver.phase_protection_power_w({"active_power": 3000}) == -3000
    assert driver.phase_protection_power_w({"active_power": -3000}) == 3000
    assert driver.phase_protection_power_w({}) is None


def test_active_power_is_polled_as_high_frequency_control_telemetry():
    driver = _driver()

    assert "active_power" in driver.control_dependency_keys
    assert any(
        group.scan_interval == "high" and "active_power" in group.keys
        for group in driver.read_groups
    )


def test_driver_implements_the_2_0_driver_contract():
    assert SolisNexusDriver.__abstractmethods__ == frozenset()
    assert SolisNexusDriver.BRAND == "solis_nexus"
    assert SolisNexusDriver.SETUP is not None


@pytest.mark.asyncio
async def test_soc_and_bms_reads_use_separate_verified_register_ranges():
    client = _FakeClient()
    driver = _driver(client)
    data = await driver.read_telemetry(["battery_soc", "battery_voltage_bms"])
    assert data == {"battery_soc": 87, "battery_voltage_bms": 5120}
    assert client.input_reads == [(33139, 1, 1), (33141, 1, 1)]


@pytest.mark.asyncio
async def test_battery_power_sign_uses_direction_register_without_publishing_it():
    client = _FakeClient()
    driver = _driver(client)
    data = await driver.read_telemetry(["battery_power"])
    assert data["battery_power"] == 1200
    assert "battery_current_direction" not in data
    assert client.input_reads == [(33135, 1, 1), (33149, 2, 1)]


@pytest.mark.asyncio
async def test_discharge_direction_makes_battery_power_negative():
    client = _FakeClient()
    async def read_input_registers(address, count, slave=1):
        client.input_reads.append((address, count, slave))
        values = {
            33135: [1],
            33149: [0, 1200],
        }
        return _Response(values[address][:count])
    client.read_input_registers = read_input_registers
    data = await _driver(client).read_telemetry(["battery_power"])
    assert data["battery_power"] == -1200

@pytest.mark.asyncio
async def test_all_ones_battery_power_register_is_rejected():
    client = _FakeClient()
    async def read_input_registers(address, count, slave=1):
        values = {33135: [0], 33149: [0xFFFF, 0xFFFF]}
        return _Response(values[address][:count])
    client.read_input_registers = read_input_registers

    data = await _driver(client).read_telemetry(["battery_power"])

    assert "battery_power" not in data


@pytest.mark.asyncio
async def test_invalid_battery_power_direction_is_rejected():
    client = _FakeClient()
    async def read_input_registers(address, count, slave=1):
        values = {33135: [2], 33149: [0, 1200]}
        return _Response(values[address][:count])
    client.read_input_registers = read_input_registers

    data = await _driver(client).read_telemetry(["battery_power"])

    assert "battery_power" not in data


@pytest.mark.asyncio
async def test_implausible_battery_power_is_rejected():
    client = _FakeClient()
    async def read_input_registers(address, count, slave=1):
        values = {33135: [1], 33149: [0, 20000]}
        return _Response(values[address][:count])
    client.read_input_registers = read_input_registers

    data = await _driver(client).read_telemetry(["battery_power"])

    assert "battery_power" not in data



def test_read_groups_partition_sensor_keys_without_duplicates():
    driver = _driver()
    sensor_keys = {definition["key"] for definition in driver.sensor_definitions}
    grouped_sensor_keys = [
        key for group in driver.read_groups for key in group.keys if key in sensor_keys
    ]
    assert sorted(grouped_sensor_keys) == sorted(sensor_keys)
    assert len(grouped_sensor_keys) == len(set(grouped_sensor_keys))
    intervals = {
        definition["key"]: definition["scan_interval"]
        for definition in driver.sensor_definitions
    }
    for group in driver.read_groups:
        for key in group.keys:
            if key in sensor_keys:
                assert intervals[key] == group.scan_interval


@pytest.mark.asyncio
async def test_power_and_grid_registers_share_one_block_only_when_both_requested():
    client = _FakeClient()
    data = await _driver(client).read_telemetry(["battery_power", "grid_power"])
    assert data["battery_power"] == 1200
    assert data["grid_power"] == 500
    assert client.input_reads == [(33135, 1, 1), (33149, 4, 1)]


@pytest.mark.asyncio
async def test_charge_setpoint_uses_10_w_steps_and_reads_back():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(1059)
    assert result.ok is True
    assert result.net_power_w == 1050
    assert result.confirmed is True
    assert client.writes == [
        (HOLDING_REGISTERS["force_mode"], 1, 1),
        (HOLDING_REGISTERS["set_charge_power"], 105, 1),
        (HOLDING_REGISTERS["set_discharge_power"], 0, 1),
        (HOLDING_REGISTERS["rc_timeout"], 1, 1),
    ]
    await driver.close()


@pytest.mark.asyncio
async def test_zero_setpoint_releases_force_mode_and_preserves_wattage_registers():
    client = _FakeClient()
    driver = _driver(client)
    original_charge = client.holding[HOLDING_REGISTERS["set_charge_power"]]
    original_discharge = client.holding[HOLDING_REGISTERS["set_discharge_power"]]
    result = await driver.apply_setpoint(0, read_back=False)
    assert result.ok is True
    assert result.net_power_w == 0
    assert client.writes == [(HOLDING_REGISTERS["force_mode"], 0, 1)]
    assert client.holding[HOLDING_REGISTERS["set_charge_power"]] == original_charge
    assert client.holding[HOLDING_REGISTERS["set_discharge_power"]] == original_discharge

@pytest.mark.asyncio
async def test_zero_setpoint_readback_confirms_only_force_mode():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(0)
    assert result.ok is True
    assert result.net_power_w == 0
    assert result.confirmed is True
    assert result.exact is True
    assert client.writes == [(HOLDING_REGISTERS["force_mode"], 0, 1)]
    assert client.holding_reads == [(HOLDING_REGISTERS["force_mode"], 1, 1)]


@pytest.mark.asyncio
async def test_driver_does_not_claim_hardware_soc_cutoff_support():
    driver = _driver()
    assert driver.capabilities.hardware_soc_cutoff is False
    assert await driver.set_charge_cutoff(100) is False
    assert await driver.apply_config(
        max_soc_pct=100, min_soc_pct=7,
        max_charge_power_w=8000, max_discharge_power_w=8000,
    ) is True


def test_overlapping_unverified_32_bit_load_registers_are_not_exposed():
    from custom_components.omnibattery.drivers.solis_nexus import INPUT_REGISTERS
    assert "household_load_power" not in INPUT_REGISTERS
    assert "backup_load_power" not in INPUT_REGISTERS
    assert "max_cell_temperature" not in INPUT_REGISTERS
    assert INPUT_REGISTERS["internal_temperature"][0] == 34351

@pytest.mark.asyncio
async def test_sub_step_target_becomes_idle_not_zero_watt_force_charge():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(5, read_back=False)
    assert result.ok is True
    assert result.net_power_w == 0
    assert client.writes == [(HOLDING_REGISTERS["force_mode"], 0, 1)]

def test_nexus_requires_nominal_capacity_in_the_2_0_setup_flow():
    import voluptuous as vol
    from custom_components.omnibattery.drivers.setup import FlowKind, SetupContext
    from custom_components.omnibattery.drivers.solis_nexus import SolisNexusDriver

    assert SolisNexusDriver.TRAITS.capacity_field == "required"
    context = SetupContext(kind=FlowKind.CONFIG, battery=None, entry=None, coordinator=None)
    fields = SolisNexusDriver.SETUP.limits_schema({}, {}, context)
    capacity = next(marker for marker in fields if marker.schema == "battery_capacity_kwh")
    assert isinstance(capacity, vol.Required)
    assert fields[capacity].config["min"] == 0.01


@pytest.mark.asyncio
async def test_discharge_setpoint_uses_10_w_steps_and_reads_back():
    client = _FakeClient()
    driver = _driver(client)
    result = await driver.apply_setpoint(-1239)
    assert result.ok is True
    assert result.net_power_w == -1230
    assert result.confirmed is True
    assert client.writes == [
        (HOLDING_REGISTERS["force_mode"], 2, 1),
        (HOLDING_REGISTERS["set_charge_power"], 0, 1),
        (HOLDING_REGISTERS["set_discharge_power"], 123, 1),
        (HOLDING_REGISTERS["rc_timeout"], 1, 1),
    ]
    await driver.close()


@pytest.mark.asyncio
async def test_partial_setpoint_write_failure_releases_force_mode(monkeypatch):
    client = _FakeClient()
    driver = _driver(client)
    attempted = []
    original_write = driver._write

    async def fail_discharge_register(address, value):
        attempted.append((address, value))
        if address == HOLDING_REGISTERS["set_discharge_power"]:
            return False
        return await original_write(address, value)

    monkeypatch.setattr(driver, "_write", fail_discharge_register)
    result = await driver.apply_setpoint(-900, read_back=False)
    assert result.ok is False
    assert result.failure_reason == "modbus_write_failed"
    assert attempted == [
        (HOLDING_REGISTERS["force_mode"], 2),
        (HOLDING_REGISTERS["set_charge_power"], 0),
        (HOLDING_REGISTERS["set_discharge_power"], 90),
        (HOLDING_REGISTERS["force_mode"], 0),
    ]
    assert client.holding[HOLDING_REGISTERS["force_mode"]] == 0


class _NoRcTimeoutClient(_FakeClient):
    """Firmware that answers a Modbus exception to the RC timeout write (#1050)."""
    def __init__(self, exception_code=2):
        super().__init__()
        self.exception_code = exception_code
    async def write_register(self, address, value, slave=1):
        if address == HOLDING_REGISTERS["rc_timeout"]:
            self.writes.append((address, value, slave))
            return ExceptionResponse(6, self.exception_code)
        return await super().write_register(address, value, slave)


@pytest.mark.asyncio
async def test_firmware_without_rc_timeout_register_still_takes_power_commands():
    client = _NoRcTimeoutClient()
    driver = _driver(client)
    assert (await driver.apply_setpoint(1000, read_back=False)).ok is True
    assert await driver._refresh_command() is True  # the keepalive refresh
    assert (await driver.apply_setpoint(-500, read_back=False)).ok is True
    assert client.holding[HOLDING_REGISTERS["force_mode"]] == 2
    # Asked once; later commands and refreshes skip the missing register.
    assert [w for w in client.writes if w[0] == HOLDING_REGISTERS["rc_timeout"]] == [
        (HOLDING_REGISTERS["rc_timeout"], 1, 1)
    ]
    await driver.close()


@pytest.mark.asyncio
async def test_other_rc_timeout_errors_still_fail_and_release_force_mode():
    client = _NoRcTimeoutClient(exception_code=4)
    result = await _driver(client).apply_setpoint(1000, read_back=False)
    assert result.ok is False
    assert result.failure_reason == "modbus_write_failed"
    assert client.holding[HOLDING_REGISTERS["force_mode"]] == 0


@pytest.mark.asyncio
async def test_probe_reads_soc_register_and_closes_client(monkeypatch):
    from custom_components.omnibattery.drivers import solis_nexus

    instances = []

    class _ProbeClient:
        def __init__(self, host, port, timeout, retries):
            self.args = (host, port, timeout, retries)
            self.closed = False
            self.reads = []
            instances.append(self)

        async def connect(self):
            return True

        async def read_input_registers(self, address, count, slave=1):
            self.reads.append((address, count, slave))
            return _Response([87])

        def close(self):
            self.closed = True

    monkeypatch.setattr(solis_nexus, "AsyncModbusTcpClient", _ProbeClient)
    assert await SolisNexusDriver.probe("192.0.2.10", 502, 7) is True
    assert instances[0].reads == [(33139, 1, 7)]
    assert instances[0].closed is True


@pytest.mark.asyncio
async def test_probe_returns_false_when_soc_read_is_a_modbus_error(monkeypatch):
    from custom_components.omnibattery.drivers import solis_nexus

    class _ErrorResponse:
        def isError(self):
            return True

    class _ProbeClient:
        def __init__(self, host, port, timeout, retries):
            self.closed = False

        async def connect(self):
            return True

        async def read_input_registers(self, address, count, slave=1):
            return _ErrorResponse()

        def close(self):
            self.closed = True

    instances = []

    def make_client(*args, **kwargs):
        client = _ProbeClient(*args, **kwargs)
        instances.append(client)
        return client

    monkeypatch.setattr(solis_nexus, "AsyncModbusTcpClient", make_client)
    assert await SolisNexusDriver.probe("192.0.2.10", 502, 1) is False
    assert instances[0].closed is True


 
@pytest.mark.asyncio
async def test_equivalent_10_w_targets_do_not_rewrite_the_registers():
    client = _FakeClient()
    driver = _driver(client)
    first = await driver.apply_setpoint(1059, read_back=False)
    writes_after_first = list(client.writes)
    second = await driver.apply_setpoint(1051, read_back=False)
    assert first.net_power_w == second.net_power_w == 1050
    assert client.writes == writes_after_first
    await driver.apply_setpoint(0, read_back=False)
    await driver.close()


@pytest.mark.asyncio
async def test_active_setpoint_is_refreshed_before_rc_timeout():
    import asyncio

    client = _FakeClient()
    driver = _driver(client)
    driver._keepalive_interval_s = 0.01
    result = await driver.apply_setpoint(1000, read_back=False)
    assert result.ok is True
    await asyncio.sleep(0.035)
    assert len(client.writes) >= 8
    await driver.apply_setpoint(0, read_back=False)
    stopped_at = len(client.writes)
    await asyncio.sleep(0.025)
    assert len(client.writes) == stopped_at
    await driver.close()


def test_sensor_definitions_include_statistics_metadata():
    definitions = {item["key"]: item for item in _driver().sensor_definitions}
    for key in ("battery_soc", "battery_power", "battery_voltage", "battery_current",
                "battery_voltage_bms", "battery_current_bms", "grid_power", "active_power"):
        assert definitions[key].get("device_class")
        assert definitions[key].get("state_class") == "measurement"
        assert "precision" in definitions[key]


@pytest.mark.asyncio
async def test_a_read_only_battery_gets_none_of_the_drivers_own_writes():
    """Connect, poll every read group and close without a command: nothing is written."""
    import asyncio

    client = _FakeClient()          # reports a standing force command (mode 1, 1050 W)
    client.connected = False
    known_read = client.read_input_registers
    async def read_input_registers(address, count, slave=1):
        if address == 34351:        # temperature: not in the shared fake
            return _Response([215])
        return await known_read(address, count, slave)
    client.read_input_registers = read_input_registers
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

    assert client.writes == []

@pytest.mark.asyncio
async def test_battery_power_recovers_with_new_value_after_invalid_reading():
    """A rejected Modbus sample must not prevent a later valid sample being read."""
    client = _FakeClient()
    driver = _driver(client)
    readings = iter([
        (0, 1200),          # charging
        (0, 0xFFFFFFFF),    # invalid unsigned 32-bit sentinel
        (1, 850),           # discharging
    ])

    async def read_input_registers(address, count, slave=1):
        direction, raw_power = current_reading
        values = {
            33135: [direction],
            33149: [(raw_power >> 16) & 0xFFFF, raw_power & 0xFFFF],
        }
        return _Response(values[address][:count])

    current_reading = next(readings)
    client.read_input_registers = read_input_registers

    first = await driver.read_telemetry(["battery_power"])
    assert first["battery_power"] == 1200

    current_reading = next(readings)
    invalid = await driver.read_telemetry(["battery_power"])
    assert "battery_power" not in invalid

    current_reading = next(readings)
    recovered = await driver.read_telemetry(["battery_power"])
    assert recovered["battery_power"] == -850

