"""Unit tests for the AlphaESS (SMILE / Zinvolt) Modbus TCP driver.

Register values come from dumps of a real Zinvolt-branded SMILE unit.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery.drivers.alphaess import AlphaEssModbusDriver
from custom_components.omnibattery.drivers.base import DriverCapabilities
from custom_components.omnibattery.drivers.alphaess import (
    _DISPATCH_HOLD_S,
    _DISPATCH_REFRESH_S,
    _STOP_BLOCK,
    decode_dispatch,
    encode_dispatch,
)
from custom_components.omnibattery.drivers.base import DELIVERED_AC_POWER_KEY

# Battery block 0x0100-0x012D: unit 1, SOC 98.0 %, charging 26 W (DC).
BATTERY_FULL = [
    267, 65526, 980, 257, 3, 2, 1, 3348, 2, 1, 3348, 1, 1, 170, 2, 1, 190, 936, 1564,
    288, 240, 208, 0, 0, 2, 80, 148, 1000, 0, 0, 0, 0, 0, 7730, 0, 7363, 0, 8072,
    65510, 0, 0, 0, 0, 0, 2509, 4191,
]
# Battery block: unit 2, SOC 40.8 %, discharging 745 W (DC).
BATTERY_HALF = [
    260, 286, 408, 257, 3, 1, 1, 3259, 2, 1, 3263, 1, 1, 180, 2, 1, 200, 1247, 1566,
    288, 240, 208, 0, 0, 2, 80, 148, 1000, 0, 0, 0, 0, 0, 12070, 0, 12016, 0, 9243,
    745, 0, 0, 0, 0, 0, 3250, 4082,
]


def _inverter(ac_hi: int, ac_lo: int) -> list[int]:
    regs = [0] * 29
    regs[0x00] = 2290      # 229.0 V
    regs[0x03] = 43        # 4.3 A
    regs[0x0C] = ac_hi
    regs[0x0D] = ac_lo
    regs[0x1C] = 4995      # 49.95 Hz
    return regs


INVERTER_DISCHARGE = _inverter(0, 998)          # +998 W
INVERTER_CHARGE = _inverter(65535, 64534)       # -1002 W
FIRMWARE = [22065, 11824, 13358, 12339, 12288, 22065, 11824, 12334, 12337, 14336,
            12853, 12593, 12343, 12338, 13369]
SYSTEM = [6667, 5134, 11520, 23126, 18224, 12336, 12336, 12336, 12336, 12336, 12288]  # serial redacted
DISPATCH_IDLE = [0, 0, 32000, 0, 32000, 0, 0, 0, 90, 255, 0]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _fake_client(blocks: dict[int, list[int]] | None = None):
    blocks = dict(blocks or {})
    client = AsyncMock()
    client.connected = True
    client.unit_id = 85
    client.async_connect = AsyncMock(return_value=True)
    client.async_close = AsyncMock()
    client.set_shutting_down = lambda value: None
    written: list[tuple[int, list[int]]] = []

    async def read(addr, count):
        regs = blocks.get(addr)
        return list(regs[:count]) if regs is not None else None

    async def write(addr, values):
        written.append((addr, list(values)))
        blocks[addr] = list(values)          # the device echoes what was written
        return True

    client.async_read_holding_block = AsyncMock(side_effect=read)
    client.async_write_registers = AsyncMock(side_effect=write)
    client.written = written
    client.blocks = blocks
    return client


def _driver(client=None, clock=None):
    return AlphaEssModbusDriver("192.0.2.10", 502, 85, client=client or _fake_client(),
                                clock=clock or _Clock())


# ----------------------------------------------------------------------
# capabilities / encoding
# ----------------------------------------------------------------------
def test_capabilities():
    caps = _driver().capabilities
    assert isinstance(caps, DriverCapabilities)
    assert caps.hardware_soc_cutoff is False
    assert caps.has_force_mode is False
    assert caps.has_energy_counters is True
    assert caps.has_daily_energy_counters is False
    assert caps.setpoint_confirm_reliable is True
    assert caps.delivered_power_reliable is True
    assert caps.min_charge_power_w == 0
    assert caps.min_discharge_power_w == 0
    assert (caps.max_charge_power_w, caps.max_discharge_power_w) == (20000, 20000)


def test_encode_dispatch_matches_verified_wire_values():
    # Values written by hand during the field tests.
    assert encode_dispatch(1000, 20, 600) == [1, 0, 33000, 0, 32000, 2, 51, 0, 600, 255, 0]
    assert encode_dispatch(-1000, 100, 300) == [1, 0, 31000, 0, 32000, 2, 255, 0, 300, 255, 0]


@pytest.mark.parametrize("wire_w, word", [
    (10000, 42000), (-10000, 22000), (20000, 52000), (-20000, 12000),
])
def test_dispatch_round_trip_up_to_the_ceiling(wire_w, word):
    block = encode_dispatch(wire_w, 50, 120)
    assert block[1:3] == [0, word]
    assert decode_dispatch(block)["dispatch_power"] == wire_w


def test_decode_dispatch_of_vendor_command():
    # Captured from the vendor platform: load following, +675 W, floor 10 %.
    decoded = decode_dispatch([1, 0, 32675, 0, 0, 2, 25, 0, 180, 255, 0])
    assert decoded == {
        "dispatch_active": 1,
        "dispatch_power": 675,
        "dispatch_mode": 2,
        "dispatch_soc": 10,
        "dispatch_duration": 180,
    }


# ----------------------------------------------------------------------
# telemetry
# ----------------------------------------------------------------------
async def test_read_battery_block_full_unit():
    client = _fake_client({0x0100: BATTERY_FULL})
    snap = await _driver(client).read_telemetry(["battery_soc", "battery_power",
                                                 "max_cell_voltage", "min_cell_voltage",
                                                 "battery_soh", "battery_total_energy",
                                                 "total_charging_energy", "total_discharging_energy",
                                                 "max_charge_power", "max_discharge_power",
                                                 "battery_module_count",
                                                 "min_cell_temperature", "internal_temperature",
                                                 "bms_warning_code", "bms_fault_code"])
    assert snap["battery_soc"] == 980                  # scale 0.1 -> 98.0 %
    assert snap["battery_power"] == 26                 # wire -26 (charging) -> +26
    assert snap["max_cell_voltage"] == 3348
    assert snap["min_cell_voltage"] == 3348
    assert snap["battery_soh"] == 1000
    assert snap["battery_total_energy"] == 80          # 8.0 kWh
    assert snap["total_charging_energy"] == 7730       # 773.0 kWh
    assert snap["total_discharging_energy"] == 7363
    assert snap["max_charge_power"] == 2509
    assert snap["max_discharge_power"] == 4191
    assert snap["battery_module_count"] == 2
    assert snap["min_cell_temperature"] == 170
    assert snap["internal_temperature"] == 190         # hottest cell, 19.0 °C
    assert "max_cell_temperature" not in snap          # one key per register
    assert snap["bms_warning_code"] == 0
    assert snap["bms_fault_code"] == 0


async def test_read_battery_block_discharging_unit():
    client = _fake_client({0x0100: BATTERY_HALF})
    snap = await _driver(client).read_telemetry(["battery_soc", "battery_power", "battery_current"])
    assert snap["battery_soc"] == 408
    assert snap["battery_power"] == -745               # discharging
    assert snap["battery_current"] == 286              # wire +2.86 A discharge (raw)


async def test_inverter_block_discharge_and_charge():
    driver = _driver(_fake_client({0x0400: INVERTER_DISCHARGE}))
    snap = await driver.read_telemetry(["ac_power", DELIVERED_AC_POWER_KEY, "inverter_state",
                                        "grid_voltage", "grid_frequency"])
    assert snap["ac_power"] == 998
    assert snap[DELIVERED_AC_POWER_KEY] == -998
    assert snap["inverter_state"] == 3
    assert snap["grid_voltage"] == 2290
    assert snap["grid_frequency"] == 4995

    driver = _driver(_fake_client({0x0400: INVERTER_CHARGE}))
    snap = await driver.read_telemetry(["ac_power", DELIVERED_AC_POWER_KEY, "inverter_state"])
    assert snap["ac_power"] == -1002
    assert snap[DELIVERED_AC_POWER_KEY] == 1002
    assert snap["inverter_state"] == 2


async def test_small_ac_power_is_standby():
    driver = _driver(_fake_client({0x0400: _inverter(65535, 65521)}))   # -15 W idle draw
    snap = await driver.read_telemetry(["inverter_state"])
    assert snap["inverter_state"] == 1


def _battery_at(dc_power_w: int) -> list[int]:
    battery = list(BATTERY_HALF)
    battery[0x26] = dc_power_w & 0xFFFF             # +discharge on the wire
    return battery


@pytest.mark.parametrize(
    ("dc_w", "ac_w", "state"),
    [
        (0, 53, 1), (0, 80, 1),                     # idle SMILE-G3-T10 (#1102)
        (0, 2000, 1),                               # DC solar through the inverter
        (90, 64, 3), (1050, 998, 3),                # the battery does deliver
        (0, -64, 2),                                # drawing AC is still a charge
    ],
)
async def test_ac_output_with_an_idle_battery_is_standby(dc_w, ac_w, state):
    raw = ac_w & 0xFFFFFFFF
    driver = _driver(_fake_client({
        0x0100: _battery_at(dc_w), 0x0400: _inverter(raw >> 16, raw & 0xFFFF),
    }))
    snap = await driver.read_telemetry(["battery_power", "inverter_state"])
    assert snap["inverter_state"] == state


async def test_failed_battery_read_does_not_leave_it_idle():
    driver = _driver(_fake_client({0x0100: _battery_at(0), 0x0400: _inverter(0, 64)}))
    await driver.read_telemetry(["battery_power", "inverter_state"])
    driver._client = _fake_client({0x0400: INVERTER_DISCHARGE})    # battery block fails
    snap = await driver.read_telemetry(["battery_power", "inverter_state"])
    assert snap["inverter_state"] == 3


async def test_firmware_and_serial():
    client = _fake_client({0x0640: FIRMWARE, 0x0740: SYSTEM})
    driver = _driver(client)
    assert await driver.connect() is True
    assert driver.serial == "ZVG000000000000"
    snap = await driver.read_telemetry(["software_version", "inverter_software_version"])
    assert snap["software_version"] == "V1.04.030"
    assert snap["inverter_software_version"] == "V1.00.018"


async def test_failed_read_omits_keys():
    snap = await _driver(_fake_client({})).read_telemetry(["battery_soc", "ac_power"])
    assert snap == {}


def test_every_read_group_key_is_decodable_or_internal():
    driver = _driver()
    defined = {d["key"] for d in driver.sensor_definitions}
    internal = {DELIVERED_AC_POWER_KEY, "dispatch_active", "dispatch_power", "dispatch_mode",
                "dispatch_soc", "dispatch_duration"}
    for group in driver.read_groups:
        for key in group.keys:
            assert key in defined or key in internal, key


# ----------------------------------------------------------------------
# control
# ----------------------------------------------------------------------
async def test_apply_setpoint_charge_writes_dispatch_and_confirms():
    client = _fake_client({0x0100: BATTERY_HALF, 0x0400: INVERTER_CHARGE})
    driver = _driver(client)
    await driver.read_telemetry(["battery_soc"])         # learns BMS limits + SOC
    # The user's Max SOC never reaches the unit: software enforces it, the
    # dispatch targets 100 % so a Weekly Full Charge is not cut short.
    await driver.apply_config(max_soc_pct=90, min_soc_pct=20,
                              max_charge_power_w=3000, max_discharge_power_w=3000)
    await driver.set_charge_cutoff(90)
    result = await driver.apply_setpoint(1000)
    assert result.ok and result.confirmed
    assert result.net_power_w == 1000
    addr, block = client.written[-1]
    assert addr == 0x0880
    assert block == [1, 0, 31000, 0, 32000, 2, 255, 0, _DISPATCH_HOLD_S, 255, 0]
    assert result.battery_power_w == 1002               # measured AC, +charge


async def test_apply_setpoint_discharge_targets_the_driver_floor():
    client = _fake_client({0x0100: BATTERY_HALF, 0x0400: INVERTER_DISCHARGE})
    driver = _driver(client)
    await driver.read_telemetry(["battery_soc"])
    await driver.apply_config(max_soc_pct=95, min_soc_pct=20,
                              max_charge_power_w=3000, max_discharge_power_w=3000)
    result = await driver.apply_setpoint(-1500)
    _, block = client.written[-1]
    assert block[1:3] == [0, 33500]                      # +1500 W discharge on the wire
    assert block[6] == round(10 / 0.392)                 # 10 %, not the user's 20 %
    assert result.net_power_w == -1500


async def test_apply_setpoint_clamps_to_live_bms_limits():
    client = _fake_client({0x0100: BATTERY_FULL, 0x0400: INVERTER_CHARGE})
    driver = _driver(client)
    await driver.read_telemetry(["battery_soc"])         # max charge 2509 W
    result = await driver.apply_setpoint(3000)
    assert result.net_power_w == 2509
    assert client.written[-1][1][2] == 32000 - 2509


def _smile_g3_t10(*, charge_w, discharge_w, dc_w=0):
    """Battery block with the BMS limits and DC power (+discharge) of a 10 kW unit (#1092)."""
    regs = list(BATTERY_HALF)
    regs[0x26] = dc_w & 0xFFFF
    regs[0x2C], regs[0x2D] = charge_w, discharge_w
    return regs


@pytest.mark.parametrize("bms_charge, bms_discharge, asked, applied", [
    (10000, 10400, 9800, 9800),
    (10000, 10400, -10000, -10000),
    (2670, 5400, 10000, 2670),           # low SOC: the BMS limit wins
    (2670, 5400, -10000, -5400),
    (25000, 25000, 25000, 20000),        # never past the fixed ceiling
    (25000, 25000, -25000, -20000),
])
async def test_apply_setpoint_above_5_kw(bms_charge, bms_discharge, asked, applied):
    ac = -applied & 0xFFFFFFFF           # wire: +discharge, int32
    client = _fake_client({
        0x0100: _smile_g3_t10(charge_w=bms_charge, discharge_w=bms_discharge),
        0x0400: _inverter(ac >> 16, ac & 0xFFFF),
    })
    driver = _driver(client)
    await driver.read_telemetry(["battery_soc"])
    result = await driver.apply_setpoint(asked)
    assert result.ok and result.confirmed
    assert result.net_power_w == applied
    assert client.written[-1][1][1:3] == [0, 32000 - applied]
    assert result.battery_power_w == applied
    assert driver.net_power_from_data(result.applied) == applied


async def test_reads_above_5_kw():
    # Highest battery power the reporter recorded: 10,074 W out, 9,835 W in.
    for dc_w in (10074, -9835):
        regs = _smile_g3_t10(charge_w=9900, discharge_w=10400, dc_w=dc_w)
        snap = await _driver(_fake_client({0x0100: regs})).read_telemetry(
            ["battery_power", "max_charge_power", "max_discharge_power"])
        assert snap == {
            "battery_power": -dc_w, "max_charge_power": 9900, "max_discharge_power": 10400,
        }


async def test_apply_setpoint_zero_holds_at_current_soc():
    client = _fake_client({0x0100: BATTERY_HALF, 0x0400: INVERTER_DISCHARGE})
    driver = _driver(client)
    await driver.read_telemetry(["battery_soc"])         # SOC 40.8 %
    await driver.apply_setpoint(0)
    _, block = client.written[-1]
    assert block[0] == 1 and block[1:3] == [0, 32000]
    assert block[6] == round(40.8 / 0.392)


async def test_apply_setpoint_reports_readback_mismatch():
    client = _fake_client({0x0400: INVERTER_CHARGE})
    driver = _driver(client)

    async def stale_echo(addr, count):
        return list(DISPATCH_IDLE) if addr == 0x0880 else list(client.blocks.get(addr, [])) or None

    client.async_read_holding_block = AsyncMock(side_effect=stale_echo)
    result = await driver.apply_setpoint(500)
    assert result.ok is True
    assert result.confirmed is False


async def test_apply_setpoint_without_connection():
    client = _fake_client()
    client.connected = False
    result = await _driver(client).apply_setpoint(500)
    assert result.ok is False
    assert result.failure_reason == "not_connected"


async def test_apply_setpoint_write_failure():
    client = _fake_client()
    client.async_write_registers = AsyncMock(return_value=False)
    result = await _driver(client).apply_setpoint(500)
    assert result.ok is False
    assert result.failure_reason == "write_failed"


async def test_net_power_from_data_echo_and_keepalive():
    clock = _Clock()
    client = _fake_client({0x0400: INVERTER_CHARGE})
    driver = _driver(client, clock)
    assert driver.net_power_from_data({}) is None          # nothing written yet
    await driver.apply_setpoint(800)
    data = {"dispatch_active": 1, "dispatch_power": -800}
    assert driver.net_power_from_data(data) == 800
    assert driver.net_power_from_data({"dispatch_active": 0, "dispatch_power": 0}) is None
    clock.now += _DISPATCH_REFRESH_S                      # refresh due -> force a rewrite
    assert driver.net_power_from_data(data) is None
    assert _DISPATCH_REFRESH_S < _DISPATCH_HOLD_S


async def test_reconnect_drops_stale_echo():
    client = _fake_client({0x0400: INVERTER_CHARGE, 0x0740: SYSTEM})
    driver = _driver(client)
    await driver.apply_setpoint(800)
    await driver.connect()
    assert driver.net_power_from_data({"dispatch_active": 1, "dispatch_power": -800}) is None


async def test_standby_writes_stop_block():
    client = _fake_client()
    driver = _driver(client)
    assert await driver.standby() is True
    assert client.written[-1] == (0x0880, list(_STOP_BLOCK))


async def test_write_control_has_no_controls():
    assert await _driver().write_control("anything", 1) is False


async def test_probe_reads_live_bms_caps(monkeypatch):
    fake = _fake_client({0x0100: BATTERY_HALF})
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.alphaess.AlphaEssModbusClient",
        lambda *a, **k: fake,
    )
    ok, caps = await AlphaEssModbusDriver.probe("192.0.2.11", 502, 85)
    assert ok is True
    assert caps == {"device_max_charge_power": 3250, "device_max_discharge_power": 4082}
    fake.async_close.assert_awaited()


async def test_probe_reports_caps_above_5_kw(monkeypatch):
    fake = _fake_client({0x0100: _smile_g3_t10(charge_w=9900, discharge_w=25000)})
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.alphaess.AlphaEssModbusClient",
        lambda *a, **k: fake,
    )
    _, caps = await AlphaEssModbusDriver.probe("192.0.2.11", 502, 85)
    assert caps == {"device_max_charge_power": 9900, "device_max_discharge_power": 20000}


async def test_probe_fails_without_battery_block(monkeypatch):
    fake = _fake_client({})
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.alphaess.AlphaEssModbusClient",
        lambda *a, **k: fake,
    )
    ok, caps = await AlphaEssModbusDriver.probe("192.0.2.11", 502, 85)
    assert (ok, caps) == (False, {})


# ----------------------------------------------------------------------
# config flow helpers
# ----------------------------------------------------------------------
def test_config_flow_limits_for_alphaess():
    from custom_components.omnibattery.config_flow import _soc_selector_limits
    from custom_components.omnibattery.drivers.alphaess_flow import (
        ALPHAESS_SETUP,
        _alphaess_power_ceilings,
    )

    assert _soc_selector_limits("alphaess")[:3] == (10, 50, 10)
    assert _alphaess_power_ceilings({}) == (20000, 20000)
    # SOC-dependent BMS limits are applied at runtime, not as slider bounds.
    assert ALPHAESS_SETUP.power_ceilings(
        {"device_max_charge_power": 3250, "device_max_discharge_power": 4082}
    ) == (20000, 20000)


# ----------------------------------------------------------------------
# coordinator / platform integration
# ----------------------------------------------------------------------
def test_alphaess_gets_software_power_ceilings():
    """BMS limits are read-only sensors, so soft-max numbers must gate the PD."""
    from types import SimpleNamespace

    from custom_components.omnibattery.infra.coordinator import (
        MarstekVenusDataUpdateCoordinator,
    )

    driver = _driver()
    coordinator = SimpleNamespace(
        driver=driver,
        number_definitions=driver.number_definitions,
        sensor_definitions=driver.sensor_definitions,
        select_definitions=driver.select_definitions,
    )
    cls = MarstekVenusDataUpdateCoordinator
    assert cls.needs_software_max_charge.fget(coordinator) is True
    assert cls.needs_software_max_discharge.fget(coordinator) is True
    assert cls.needs_software_manual_control.fget(coordinator) is True


@pytest.mark.parametrize("saved_w, applied_w", [(2000, 2000), (5000, 5000), (10000, 9900)])
async def test_saved_limit_holds_when_the_bms_allows_10_kw(monkeypatch, saved_w, applied_w):
    """A battery set up under the old 5000 W ceiling keeps the power it had (#1092)."""
    from unittest.mock import MagicMock

    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from custom_components.omnibattery.infra.coordinator import (
        MarstekVenusDataUpdateCoordinator,
        _sync_device_reported_limits,
    )
    from custom_components.omnibattery.number import ManualSetPowerNumber, SoftMaxChargeNumber

    client = _fake_client({
        0x0100: _smile_g3_t10(charge_w=9900, discharge_w=9900), 0x0400: INVERTER_CHARGE,
    })
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.alphaess.AlphaEssModbusClient",
        lambda *a, **k: client,
    )
    monkeypatch.setattr(DataUpdateCoordinator, "__init__", lambda *_a, **_k: None)
    coordinator = MarstekVenusDataUpdateCoordinator(
        MagicMock(),
        {
            "brand": "alphaess", "name": "T10", "host": "192.0.2.10", "port": 502, "slave_id": 85,
            "max_charge_power": saved_w, "max_discharge_power": saved_w,
            "device_max_charge_power": 5000, "device_max_discharge_power": 5000,
            "max_soc": 100, "min_soc": 10,
        },
        "sensor.grid_power",
    )
    coordinator.persist_battery_config = MagicMock()
    coordinator.data = await coordinator.driver.read_telemetry()
    _sync_device_reported_limits(coordinator)

    # The slider may now reach what the BMS allows; the saved limit has not moved.
    slider = SoftMaxChargeNumber(coordinator)
    assert (slider.native_value, slider.native_max_value) == (saved_w, 9900)
    assert ManualSetPowerNumber(coordinator, "charge").native_max_value == applied_w
    for asked in (20000, -20000):
        await coordinator.apply_power(asked)
        sign = 1 if asked > 0 else -1
        assert client.written[-1][1][2] == 32000 - sign * applied_w


def test_alphaess_traits_no_taper_and_ip_addressed():
    from custom_components.omnibattery.drivers import registry

    assert registry.driver_class("alphaess") is AlphaEssModbusDriver
    traits = registry.traits_for_brand("alphaess", {"brand": "alphaess"})
    assert traits.supports_voltage_taper is False
    assert traits.ip_addressed is True
    assert traits.min_soc_range == (10, 50, 10)
    assert registry.is_ip_addressed({"brand": "alphaess", "host": "192.0.2.10"})
    assert AlphaEssModbusDriver.SETUP is not None
    assert AlphaEssModbusDriver.LABEL == "AlphaESS SMILE / Zinvolt"


def test_from_config_reads_the_stored_battery():
    from unittest.mock import MagicMock

    from custom_components.omnibattery.drivers.base import DriverContext

    context = DriverContext(
        hass=MagicMock(), name="AlphaESS 1", device_key="k",
        max_charge_power_w=2000, max_discharge_power_w=2000,
        persist=lambda k, v: None, stored=lambda k: None,
    )
    driver = AlphaEssModbusDriver.from_config(
        {"brand": "alphaess", "host": "192.0.2.10", "port": 502, "slave_id": 85}, context
    )
    assert (driver._host, driver._port, driver._slave_id) == ("192.0.2.10", 502, 85)


def test_restart_keeps_the_stored_ceiling():
    from unittest.mock import MagicMock

    from custom_components.omnibattery.drivers.base import DriverContext

    context = DriverContext(
        hass=MagicMock(), name="AlphaESS 1", device_key="k",
        max_charge_power_w=2000, max_discharge_power_w=2000,
        persist=lambda k, v: None, stored=lambda k: None,
    )
    driver = AlphaEssModbusDriver.from_config(
        {"brand": "alphaess", "host": "192.0.2.10", "device_max_charge_power": 3250,
         "device_max_discharge_power": 4082}, context
    )
    # First read after a restart with a full pack: live 2509 W must not become the ceiling.
    full = driver._decode_battery(BATTERY_FULL)
    assert (full["max_charge_power"], full["max_discharge_power"]) == (3250, 4191)
    assert driver.dynamic_charge_limit_w({}) == 2509


def test_published_ceiling_is_the_highest_reading_live_limit_follows():
    driver = _driver()
    half = driver._decode_battery(BATTERY_HALF)          # 3250 / 4082
    assert (half["max_charge_power"], half["max_discharge_power"]) == (3250, 4082)
    full = driver._decode_battery(BATTERY_FULL)          # live 2509 / 4191
    # Published: the highest seen, so the config entry is not rewritten per poll.
    assert (full["max_charge_power"], full["max_discharge_power"]) == (3250, 4191)
    # Live: what the BMS allows now.
    assert driver.dynamic_charge_limit_w({}) == 2509
    assert driver.dynamic_discharge_limit_w({}) == 4191


async def test_full_pack_reporting_zero_charge_limit():
    battery = list(BATTERY_FULL)
    battery[0x2C] = 0                                    # BMS: no more charge
    client = _fake_client({0x0100: battery, 0x0400: INVERTER_CHARGE})
    driver = _driver(client)
    first = driver._decode_battery(BATTERY_HALF)
    snap = await driver.read_telemetry(["max_charge_power", "battery_soc"])
    # The ceiling stays published (no "0 ceiling" warning), the live limit is 0.
    assert snap["max_charge_power"] == first["max_charge_power"] == 3250
    assert driver.dynamic_charge_limit_w({}) == 0
    result = await driver.apply_setpoint(1000)
    assert result.net_power_w == 0


def test_v2_hooks_report_live_limits_ac_power_and_firmware():
    driver = _driver()
    # Before the first battery read there is no live BMS limit to report.
    assert driver.dynamic_charge_limit_w({}) is None
    driver._decode_battery(BATTERY_HALF)
    assert driver.dynamic_charge_limit_w({}) == 3250
    assert driver.dynamic_discharge_limit_w({}) == 4082
    # ac_power is +discharge; the AC register hook speaks +charge.
    assert driver.ac_register_power_w({"ac_power": 998}) == -998.0
    assert driver.ac_register_power_w({}) is None
    assert driver.software_version({"software_version": "V1.04.030"}) == "V1.04.030"


def test_translations_cover_alphaess_steps_and_sensors():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "custom_components" / "omnibattery"
    keys = {d["key"] for d in _driver().sensor_definitions}
    for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert "battery_connection_alphaess" in data["config"]["step"], path.name
        assert "reconfigure_battery_alphaess" in data["config"]["step"], path.name
        assert "battery_connection_alphaess" in data["options"]["step"], path.name
        missing = keys - set(data["entity"]["sensor"])
        assert not missing, (path.name, missing)
        binary = {d["key"] for d in _driver().binary_sensor_definitions}
        missing = binary - set(data["entity"]["binary_sensor"])
        assert not missing, (path.name, missing)


# ----------------------------------------------------------------------
# extra diagnostics
# ----------------------------------------------------------------------
async def test_cell_spread_pack_ids_and_bms_limits():
    snap = await _driver(_fake_client({0x0100: BATTERY_HALF})).read_telemetry([
        "cell_voltage_delta", "min_cell_voltage_pack_id", "max_cell_voltage_pack_id",
        "min_cell_temperature_pack_id", "max_cell_temperature_pack_id",
        "bms_max_charge_current", "bms_max_discharge_current",
        "charge_cutoff_voltage", "discharge_cutoff_voltage",
    ])
    assert snap == {
        "cell_voltage_delta": 4,               # 3263 - 3259 mV
        "min_cell_voltage_pack_id": 1,
        "max_cell_voltage_pack_id": 2,
        "min_cell_temperature_pack_id": 1,
        "max_cell_temperature_pack_id": 2,
        "bms_max_charge_current": 1247,        # 12.47 A
        "bms_max_discharge_current": 1566,
        "charge_cutoff_voltage": 288,
        "discharge_cutoff_voltage": 240,
    }


_VOLTAGE_KEYS = ["battery_voltage", "charge_cutoff_voltage", "discharge_cutoff_voltage"]


async def _published(client, keys):
    """Entity values: the driver snapshot with each definition's scale and precision."""
    driver = _driver(client)
    defs = {d["key"]: d for d in driver.sensor_definitions}
    snap = await driver.read_telemetry(keys)
    return {k: round(v * defs[k]["scale"], defs[k]["precision"]) for k, v in snap.items()}


@pytest.mark.parametrize(
    ("raw", "volts"),
    [
        ((1999, 2160, 1740), (199.9, 216.0, 174.0)),   # SMILE-G3: 0.1 V (#1094)
        ((990, 1080, 870), (99.0, 108.0, 87.0)),       # 0.1 V, only one above 1000
        ((267, 288, 240), (267, 288, 240)),            # reference unit: whole volts
    ],
)
async def test_pack_voltages_follow_the_resolution_of_the_unit(raw, volts):
    battery = list(BATTERY_HALF)
    battery[0x00], battery[0x13], battery[0x14] = raw
    values = await _published(_fake_client({0x0100: battery}), _VOLTAGE_KEYS)
    assert values == dict(zip(_VOLTAGE_KEYS, volts))


@pytest.mark.parametrize(
    ("voltages", "raw", "amps"),
    [
        # SMILE-G3 (#1094), charging 5009 W at 203.6 V and discharging 5036 W at 196.7 V.
        ((2036, 2160, 1740), (65290, 338, 523), (-24.6, 33.8, 52.3)),
        ((1967, 2160, 1740), (256, 219, 523), (25.6, 21.9, 52.3)),
        ((260, 288, 240), (286, 1247, 1566), (2.86, 12.47, 15.66)),   # reference unit, 745 W
    ],
)
async def test_pack_currents_follow_the_resolution_of_the_unit(voltages, raw, amps):
    battery = list(BATTERY_HALF)
    battery[0x00], battery[0x13], battery[0x14] = voltages
    battery[0x01], battery[0x11], battery[0x12] = raw
    keys = ["battery_current", "bms_max_charge_current", "bms_max_discharge_current"]
    values = await _published(_fake_client({0x0100: battery}), keys)
    assert values == dict(zip(keys, amps))


@pytest.mark.parametrize(("raw", "amps"), [(65526, -1.0), (65467, -6.9), (43, 4.3)])
async def test_grid_current_is_signed(raw, amps):
    inverter = list(INVERTER_CHARGE)
    inverter[0x03] = raw
    values = await _published(_fake_client({0x0400: inverter}), ["grid_current"])
    assert values == {"grid_current": amps}


def _inverter_ac(ac_w: int) -> list[int]:
    regs = list(INVERTER_DISCHARGE)
    value = ac_w & 0xFFFFFFFF
    regs[0x0C], regs[0x0D] = value >> 16, value & 0xFFFF
    return regs


async def _feed(driver, client_blocks, clock, samples, step=2.5):
    """Read battery + inverter once per sample (dc_w, ac_w, both +discharge)."""
    snap = {}
    for dc_w, ac_w in samples:
        battery = list(BATTERY_HALF)
        battery[0x26] = dc_w & 0xFFFF
        client_blocks[0x0100] = battery
        client_blocks[0x0400] = _inverter_ac(ac_w)
        snap = await driver.read_telemetry(["battery_power", "inverter_efficiency", "grid_current"])
        clock.now += step
    return snap


def _eff_driver():
    blocks: dict[int, list[int]] = {}
    clock = _Clock()
    client = _fake_client(blocks)

    async def read(addr, count):
        return list(blocks[addr][:count]) if addr in blocks else None

    client.async_read_holding_block.side_effect = read
    return _driver(client, clock), blocks, clock


async def test_inverter_efficiency_over_a_steady_minute():
    # Discharging: DC 1130 W -> AC 998 W, unknown until the window spans 45 s.
    driver, blocks, clock = _eff_driver()
    snap = await _feed(driver, blocks, clock, [(1130, 998)] * 10)
    assert snap["inverter_efficiency"] is None
    snap = await _feed(driver, blocks, clock, [(1130, 998)] * 12)
    assert snap["inverter_efficiency"] == pytest.approx(998 / 1130 * 100)
    assert snap["grid_current"] == 43

    # Charging: AC -1002 W -> DC -940 W. The direction change starts a new window.
    snap = await _feed(driver, blocks, clock, [(-940, -1002)])
    assert snap["inverter_efficiency"] is None
    snap = await _feed(driver, blocks, clock, [(-940, -1002)] * 20)
    assert snap["inverter_efficiency"] == pytest.approx(940 / 1002 * 100)


async def test_inverter_efficiency_ignores_ramp_spikes():
    # One read pairs a ramped-down AC with a stale DC (as recorded at a step from
    # 1000 W to 500 W); the single ratio would be ~100 %, the window stays sane.
    driver, blocks, clock = _eff_driver()
    samples = [(1150, 1000)] * 20 + [(1150, 1149)] + [(600, 500)] * 4
    snap = await _feed(driver, blocks, clock, samples)
    assert 80.0 < snap["inverter_efficiency"] < 90.0


async def test_inverter_efficiency_unknown_at_low_power():
    driver, blocks, clock = _eff_driver()
    snap = await _feed(driver, blocks, clock, [(1130, 998)] * 22)
    assert snap["inverter_efficiency"] is not None
    snap = await _feed(driver, blocks, clock, [(21, -15)])
    assert snap["inverter_efficiency"] is None
    # A pause clears the window: after it the minute starts again.
    snap = await _feed(driver, blocks, clock, [(1130, 998)] * 5)
    assert snap["inverter_efficiency"] is None


def test_lifetime_counters_are_cell_side():
    assert _driver().capabilities.lifetime_counters_ac is False


async def test_clock_drift_against_home_assistant_time(monkeypatch):
    from datetime import datetime

    from custom_components.omnibattery.drivers import alphaess as mod

    # Unit clock reads 2026-11-20 14:45:00; HA says 14:44:53 -> unit is 7 s ahead.
    monkeypatch.setattr(mod.dt_util, "now", lambda: datetime(2026, 11, 20, 14, 44, 53))
    snap = await _driver(_fake_client({0x0740: SYSTEM})).read_telemetry(["clock_drift"])
    assert snap["clock_drift"] == 7


async def test_dispatch_keys_are_entities():
    driver = _driver()
    sensors = {d["key"] for d in driver.sensor_definitions}
    assert {"dispatch_power", "dispatch_soc", "dispatch_mode", "dispatch_duration"} <= sensors
    assert [d["key"] for d in driver.binary_sensor_definitions] == ["dispatch_active"]
    snap = await _driver(_fake_client({0x0880: [1, 0, 32675, 0, 0, 2, 25, 0, 180, 255, 0]})) \
        .read_telemetry(["dispatch_active", "dispatch_power"])
    assert snap == {"dispatch_active": 1, "dispatch_power": 675}


async def test_a_read_only_battery_gets_none_of_the_drivers_own_writes():
    """Connect, polling past the dispatch refresh window and close never write."""
    clock = _Clock()
    client = _fake_client({
        0x0100: BATTERY_HALF,
        0x0400: INVERTER_DISCHARGE,
        0x0880: [1, 0, 32675, 0, 0, 2, 25, 0, 180, 255, 0],  # another controller's dispatch
        0x0740: SYSTEM,
    })
    driver = _driver(client, clock)
    driver.read_only = True

    await driver.connect()
    for _ in range(3):
        for group in driver.read_groups:
            data = await driver.read_telemetry(list(group.keys))
            driver.net_power_from_data(data)
        clock.now += _DISPATCH_HOLD_S + 1
    await driver.close()

    assert client.written == []
