"""Unit tests for the Anker Solarbank Max / Max AC / 4 E5000 Pro Modbus driver."""
from __future__ import annotations

from unittest.mock import AsyncMock, call

import pytest

from custom_components.omnibattery.drivers import AnkerModbusDriver, DriverCapabilities
from custom_components.omnibattery.drivers.anker_client import encode_int32
from custom_components.omnibattery.infra.modbus_helpers import decode_registers


def _fake_client():
    client = AsyncMock()
    client.connected = True
    client.unit_id = 1
    client.async_connect = AsyncMock(return_value=True)
    client.async_close = AsyncMock()
    client.set_shutting_down = AsyncMock()
    client.async_write_register = AsyncMock(return_value=True)
    client.async_write_registers_int32 = AsyncMock(return_value=True)
    client.async_read_holding_register = AsyncMock(return_value=3)
    client.async_read_input_register = AsyncMock(return_value=55)
    client.async_read_input_block = AsyncMock(return_value=None)
    client.async_read_holding_block = AsyncMock(return_value=None)
    return client


def _driver(client=None, **kw):
    return AnkerModbusDriver(
        "1.2.3.4",
        502,
        1,
        client=client or _fake_client(),
        **kw,
    )


def _ascii_registers(value: str, count: int) -> list[int]:
    raw = value.encode("ascii").ljust(count * 2, b"\x00")[: count * 2]
    return [
        int.from_bytes(raw[offset:offset + 2], "big")
        for offset in range(0, len(raw), 2)
    ]


# ----------------------------------------------------------------------
# capabilities / identity
# ----------------------------------------------------------------------
def test_capabilities():
    caps = _driver().capabilities
    assert isinstance(caps, DriverCapabilities)
    assert caps.hardware_soc_cutoff is True
    assert caps.has_force_mode is False
    assert caps.has_rs485_control is False
    assert caps.has_mppt_pv is False
    # Identity is unknown before connect; do not expose PV until the SKU is
    # positively classified as a Solarbank 4 E5000 Pro or a Solarbank Max.
    assert caps.has_solar_telemetry is False
    assert caps.has_energy_counters is True
    assert caps.has_daily_energy_counters is False
    assert caps.max_charge_power_w == 14000
    assert caps.max_discharge_power_w == 14000
    assert caps.min_charge_power_w == 0
    assert caps.min_discharge_power_w == 0
    assert caps.setpoint_confirm_reliable is False


@pytest.mark.parametrize("product_code", ("DMWH", "DMXU", "E25H"))
def test_max_ac_skus_disable_independent_pv(product_code):
    driver = _driver()
    driver._set_product_code(product_code)

    assert driver.is_solarbank_max_ac is True
    assert driver.is_solarbank_max is False
    assert driver.capabilities.has_mppt_pv is False
    assert driver.capabilities.has_solar_telemetry is False
    sensor_keys = {definition["key"] for definition in driver.sensor_definitions}
    assert "solar_power" not in sensor_keys
    read_keys = {key for group in driver.read_groups for key in group.keys}
    assert not read_keys & {"pv_power", "third_party_pv_power"}
    # This is a device lifetime counter, not an instantaneous source used by
    # the solar total, so retain it for diagnostics and energy history.
    assert "pv_total_generation" in sensor_keys


@pytest.mark.parametrize("product_code", ("DN7M", "DPM4", "DMY6", "DN9U", "DPTK"))
def test_independent_pv_skus_keep_aggregate_pv(product_code):
    driver = _driver()
    driver._set_product_code(product_code)

    assert driver.has_independent_pv is True
    assert driver.capabilities.has_solar_telemetry is True
    assert "solar_power" in {definition["key"] for definition in driver.sensor_definitions}
    read_keys = {key for group in driver.read_groups for key in group.keys}
    assert {"pv_power", "third_party_pv_power"} <= read_keys


@pytest.mark.parametrize("product_code", ("DMY6", "DN9U", "DPTK"))
def test_solarbank_max_skus_are_dc_coupled_with_pv(product_code):
    driver = _driver()
    driver._set_product_code(product_code)

    assert driver.is_solarbank_max is True
    assert driver.is_solarbank_max_ac is False
    assert driver.is_solarbank_xe_ac is False
    assert driver.model_label == "Solarbank Max"
    assert driver.has_independent_pv is True
    assert driver.allows_aggregate_solar is True


@pytest.mark.parametrize("product_code", ("DN7M", "DPM4"))
def test_e5000_skus_are_not_classified_as_solarbank_max(product_code):
    driver = _driver()
    driver._set_product_code(product_code)

    assert driver.is_solarbank_max is False
    assert driver.model_label == "Solarbank 4 E5000 Pro"


@pytest.mark.parametrize("product_code", ("DNMS", "DPP4", "DNN3", "ZZZZ"))
def test_xe_ac_and_unknown_product_codes_use_safe_external_only_path(product_code):
    driver = _driver()
    driver._set_product_code(product_code)

    assert driver.is_solarbank_max_ac is False
    assert driver.is_solarbank_max is False
    assert driver.is_solarbank_xe_ac is (product_code != "ZZZZ")
    assert driver.has_independent_pv is False
    assert driver.capabilities.has_solar_telemetry is False
    assert "solar_power" not in {definition["key"] for definition in driver.sensor_definitions}


def test_model_label():
    assert _driver().model_label == "Solarbank Max AC"


def test_label_for_product_code_maps_official_skus():
    from custom_components.omnibattery.drivers.anker import _label_for_product_code

    assert _label_for_product_code("DN7M") == "Solarbank 4 E5000 Pro"
    assert _label_for_product_code("dpm4") == "Solarbank 4 E5000 Pro"
    assert _label_for_product_code("DMWH") == "Solarbank Max AC"
    assert _label_for_product_code("DMY6") == "Solarbank Max"
    assert _label_for_product_code("dn9u") == "Solarbank Max"
    assert _label_for_product_code("DPTK") == "Solarbank Max"
    assert _label_for_product_code("DNMS") == "Solarbank XE AC"
    assert _label_for_product_code(None) == "Solarbank Max AC"
    assert _label_for_product_code("ZZZZ") == "Solarbank Max AC"


def test_label_for_product_code_extracts_sku_from_serial_number():
    from custom_components.omnibattery.drivers.anker import _label_for_product_code

    assert _label_for_product_code("AK7DN7M0G22") == "Solarbank 4 E5000 Pro"
    assert _label_for_product_code("AL3DMY60G37201077") == "Solarbank Max"


def test_power_caps_are_read_only_sensors():
    """Hardware max charge/discharge (10036/10038) are sensors only — not
    writable driver number definitions. Soft-max number entities are created
    separately by the coordinator (needs_software_max_*) under the hardware cap.
    """
    from custom_components.omnibattery.drivers import anker as anker_mod

    sensor_keys = {d["key"] for d in anker_mod.SENSOR_DEFINITIONS}
    number_keys = {d["key"] for d in anker_mod.NUMBER_DEFINITIONS}
    field_keys = {f["key"] for f in anker_mod._FIELD_SPECS}
    assert "max_charge_power" in sensor_keys
    assert "max_discharge_power" in sensor_keys
    assert "max_charge_power" not in number_keys
    assert "max_discharge_power" not in number_keys
    assert "max_charge_power" in field_keys
    assert "max_discharge_power" in field_keys
    assert "max_charge_power" in _driver().control_dependency_keys
    assert "max_discharge_power" in _driver().control_dependency_keys


def test_status_and_mode_sensors_have_state_maps():
    from custom_components.omnibattery.drivers import anker as anker_mod

    by_key = {d["key"]: d for d in anker_mod.SENSOR_DEFINITIONS}
    assert by_key["battery_status"]["states"][1] == "Charging"
    assert by_key["battery_status"]["states"][2] == "Discharging"
    assert by_key["operating_mode"]["states"][3] == "Third-Party Control"
    # Register 10156 reports tenths of a degree (340 → 34.0 °C).
    assert by_key["temperature"]["scale"] == 0.1


def test_shared_sensor_aliases_are_exposed():
    from custom_components.omnibattery.drivers import anker as anker_mod

    sensor_keys = {d["key"] for d in anker_mod.SENSOR_DEFINITIONS}
    assert {"ac_power", "internal_temperature", "inverter_state"} <= sensor_keys
    assert {"battery_power", "battery_status", "temperature"} <= (
        _driver().control_dependency_keys
    )


def test_official_aggregate_pv_fields_are_exposed():
    from custom_components.omnibattery.drivers import anker as anker_mod

    fields = {field["key"]: field for field in anker_mod._FIELD_SPECS}
    sensors = {definition["key"]: definition for definition in anker_mod.SENSOR_DEFINITIONS}

    assert fields["pv_power"] == {
        "key": "pv_power",
        "address": 10002,
        "register_type": "input",
        "data_type": "int32",
        "count": 2,
    }
    assert fields["third_party_pv_power"]["address"] == 10004
    assert fields["pv_total_generation"]["address"] == 10018
    assert sensors["solar_power"]["unit"] == "W"
    assert sensors["pv_total_generation"]["scale"] == 0.1


def test_encode_int32_roundtrip():
    for value in (0, 500, -800, 3500, -3500):
        words = encode_int32(value)
        assert decode_registers(words, "int32") == value


# ----------------------------------------------------------------------
# connect / mode
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_connect_does_not_force_third_party_mode():
    """Connect must not write operating mode — Manual Mode idle can leave Solix
    modes alone; Third-Party is ensured only on apply_setpoint."""
    client = _fake_client()
    client.async_read_holding_register = AsyncMock(return_value=0)
    client.async_read_input_block = AsyncMock(return_value=[0x444E, 0x374D, 0, 0, 0])  # DN7M
    drv = _driver(client=client)
    assert await drv.connect() is True
    client.async_write_register.assert_not_awaited()
    client.async_read_holding_register.assert_not_awaited()
    assert drv.model_label == "Solarbank 4 E5000 Pro"
    assert drv.capabilities.has_solar_telemetry is True
    assert "solar_power" in {d["key"] for d in drv.sensor_definitions}


@pytest.mark.asyncio
async def test_connect_maps_max_ac_product_code():
    client = _fake_client()
    # DMWH
    client.async_read_input_block = AsyncMock(return_value=[0x444D, 0x5748, 0, 0, 0])
    drv = _driver(client=client)
    assert await drv.connect() is True
    assert drv.model_label == "Solarbank Max AC"
    assert drv.capabilities.has_solar_telemetry is False
    assert "solar_power" not in {d["key"] for d in drv.sensor_definitions}
    assert "pv_total_generation" in {d["key"] for d in drv.sensor_definitions}


@pytest.mark.asyncio
async def test_connect_falls_back_to_serial_product_code():
    client = _fake_client()

    async def _input_block(start, count):
        if start == 32768:
            return _ascii_registers("GENERIC", count)
        if start == 10100:
            return _ascii_registers("AK7DN7M0G22", count)
        return None

    client.async_read_input_block = AsyncMock(side_effect=_input_block)
    drv = _driver(client=client)

    assert await drv.connect() is True
    assert drv.model_label == "Solarbank 4 E5000 Pro"
    client.async_read_input_block.assert_any_await(10100, 12)


@pytest.mark.asyncio
async def test_connect_maps_solarbank_max_from_model_register():
    client = _fake_client()
    # DMY6
    client.async_read_input_block = AsyncMock(return_value=[0x444D, 0x5936, 0, 0, 0])
    drv = _driver(client=client)

    assert await drv.connect() is True
    assert drv.model_label == "Solarbank Max"
    assert drv.is_solarbank_max is True
    assert drv.capabilities.has_solar_telemetry is True
    assert "solar_power" in {d["key"] for d in drv.sensor_definitions}


@pytest.mark.asyncio
async def test_connect_maps_solarbank_max_from_serial_when_model_is_generic():
    """Real Solarbank Max: model register 32768 answers 'AE111' (no product
    code); the code DMY6 is only found in the serial number (10100)."""
    client = _fake_client()

    async def _input_block(start, count):
        if start == 32768:
            return _ascii_registers("AE111", count)
        if start == 10100:
            return _ascii_registers("AL3DMY60G37201077", count)
        return None

    client.async_read_input_block = AsyncMock(side_effect=_input_block)
    drv = _driver(client=client)

    assert await drv.connect() is True
    assert drv.model_label == "Solarbank Max"
    assert drv.capabilities.has_solar_telemetry is True
    assert "solar_power" in {d["key"] for d in drv.sensor_definitions}
    read_keys = {key for group in drv.read_groups for key in group.keys}
    assert {"pv_power", "third_party_pv_power"} <= read_keys
    client.async_read_input_block.assert_any_await(10100, 12)


# ----------------------------------------------------------------------
# telemetry — FC03/FC04
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_read_telemetry_uses_fc04_for_input_and_inverts_battery_power():
    client = _fake_client()

    # Range 10000–10050: SOC at 10014, battery power at 10008 (+discharge on wire)
    # Build a buffer of zeros then poke the fields.
    buf = [0] * 51
    # int32 +612 discharge at 10008 → offsets 8,9
    buf[8], buf[9] = encode_int32(612)
    buf[14] = 47  # SOC
    client.async_read_input_block = AsyncMock(return_value=buf)
    client.async_read_holding_block = AsyncMock(return_value=None)

    drv = _driver(client=client)
    snap = await drv.read_telemetry(["battery_soc", "battery_power"])

    # Must use input (FC04), not holding
    client.async_read_input_block.assert_awaited()
    for c in client.async_read_input_block.await_args_list:
        assert c.args[0] == 10000
    client.async_read_holding_block.assert_not_awaited()

    assert snap["battery_soc"] == 47
    assert snap["battery_power"] == -612  # inverted to Omnibattery convention
    assert snap["ac_power"] == 612  # shared AC convention: +discharge


@pytest.mark.asyncio
async def test_read_telemetry_decodes_battery_soh_from_register_10015():
    client = _fake_client()
    buf = [0] * 51
    buf[15] = 92  # SoH at input register 10015
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    snap = await drv.read_telemetry(["battery_soh"])

    assert snap["battery_soh"] == 92


@pytest.mark.asyncio
async def test_read_telemetry_reports_battery_soh_unknown_when_register_10015_is_zero():
    client = _fake_client()
    buf = [0] * 51
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    snap = await drv.read_telemetry(["battery_soh"])

    # Explicit None, not a missing key: the coordinator only overwrites the keys a
    # snapshot carries, so omitting it would keep the previous reading on screen.
    assert snap["battery_soh"] is None


def test_battery_soh_in_sensor_definitions_for_e5000_and_max_ac():
    client = _fake_client()
    drv = _driver(client=client)

    drv._set_product_code("DN7M")
    assert "battery_soh" in {d["key"] for d in drv.sensor_definitions}

    drv._set_product_code("DMWH")
    assert "battery_soh" in {d["key"] for d in drv.sensor_definitions}


@pytest.mark.asyncio
async def test_read_telemetry_sums_official_aggregate_pv_registers():
    client = _fake_client()
    # Official range 10000–10050: pv_power at 10002, third-party PV at 10004,
    # and lifetime PV generation at 10018.
    buf = [0] * 51
    pv_words = encode_int32(1200)
    third_party_words = encode_int32(300)
    buf[2], buf[3] = pv_words
    buf[4], buf[5] = third_party_words
    buf[19] = 1234
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code("DN7M")
    snap = await drv.read_telemetry(
        ["solar_power", "pv_total_generation"]
    )

    client.async_read_input_block.assert_awaited_once_with(10000, 51)
    assert snap["pv_power"] == 1200
    assert snap["third_party_pv_power"] == 300
    assert snap["solar_power"] == 1500
    assert snap["pv_total_generation"] == 1234


@pytest.mark.asyncio
async def test_solarbank_max_sums_official_aggregate_pv_registers():
    client = _fake_client()
    buf = [0] * 51
    buf[2], buf[3] = encode_int32(1200)  # 10002 pv_power
    buf[4], buf[5] = encode_int32(300)   # 10004 third_party_pv_power
    buf[19] = 1234
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code("DMY6")
    snap = await drv.read_telemetry(["solar_power", "pv_total_generation"])

    assert snap["pv_power"] == 1200
    assert snap["third_party_pv_power"] == 300
    assert snap["solar_power"] == 1500
    assert snap["pv_total_generation"] == 1234


@pytest.mark.asyncio
async def test_max_ac_drops_derived_pv_source_but_keeps_device_counter():
    client = _fake_client()
    buf = [0] * 51
    pv_words = encode_int32(1200)
    third_party_words = encode_int32(300)
    buf[2], buf[3] = pv_words
    buf[4], buf[5] = third_party_words
    buf[19] = 1234
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code("DMWH")
    snap = await drv.read_telemetry(["solar_power", "pv_total_generation"])

    assert "solar_power" not in snap
    assert "pv_power" not in snap
    assert "third_party_pv_power" not in snap
    assert snap["pv_total_generation"] == 1234


@pytest.mark.asyncio
async def test_read_telemetry_decodes_signed_ac_port_power_from_10208():
    """#706: 10208 ("AC Output") is the AC port, +out / -in, read in the block
    that already holds the energy counters."""
    client = _fake_client()
    buf = [0] * 58  # 10208-10265
    buf[0], buf[1] = encode_int32(-1500)
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code("DMWH")
    snap = await drv.read_telemetry(["ac_port_power"])

    client.async_read_input_block.assert_awaited_once_with(10208, 58)
    assert snap["ac_port_power"] == -1500
    assert drv.capabilities.ac_port_metered is True
    assert "ac_port_power" not in {d["key"] for d in drv.sensor_definitions}


async def test_ac_port_power_reaches_coordinator_data_unscaled(monkeypatch):
    """#706: a key with no entity must still be polled and stored as read, or
    the efficiency sensor reads unknown forever."""
    from types import SimpleNamespace

    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from custom_components.omnibattery.infra.coordinator import (
        MarstekVenusDataUpdateCoordinator,
    )
    from tests.test_driver_construction_characterization import ANKER, _build_coordinator

    monkeypatch.setattr(DataUpdateCoordinator, "__init__", lambda *_a, **_k: None)
    coordinator = _build_coordinator(ANKER)
    coordinator._is_connected = True
    coordinator._is_shutting_down = False
    coordinator.data = {}
    coordinator._entity_registry = SimpleNamespace(
        async_get_entity_id=lambda *_a: None, entities={}
    )
    block = [0] * 58
    block[0], block[1] = encode_int32(-1500)

    async def read_input(start, count):
        return block if start == 10208 else [0] * count

    coordinator.driver._client.async_read_input_block = read_input
    coordinator.driver._client.async_read_holding_block = AsyncMock(return_value=None)
    data = await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert data["ac_port_power"] == -1500


@pytest.mark.asyncio
async def test_read_telemetry_normalizes_temperature_and_inverter_state():
    client = _fake_client()

    status_buf = [0] * 51  # 10000-10050
    status_buf[1] = 2  # Anker Discharging
    temp_buf = [0] * 67  # 10090-10156
    temp_buf[66] = 340  # raw tenths of a degree

    async def _input(start, count):
        if start == 10000:
            return status_buf
        if start == 10090:
            return temp_buf
        return None

    client.async_read_input_block = AsyncMock(side_effect=_input)
    drv = _driver(client=client)
    snap = await drv.read_telemetry(["battery_status", "temperature"])

    assert snap["battery_status"] == 2
    assert snap["inverter_state"] == 3  # shared Discharge
    assert snap["temperature"] == 340
    assert snap["internal_temperature"] == 340


@pytest.mark.parametrize(
    ("anker_status", "inverter_state"),
    ((0, 1), (1, 2), (2, 3), (3, 0)),
)
@pytest.mark.asyncio
async def test_all_battery_status_values_map_to_shared_inverter_state(
    anker_status, inverter_state
):
    client = _fake_client()
    buf = [0] * 51
    buf[1] = anker_status
    client.async_read_input_block = AsyncMock(return_value=buf)

    snap = await _driver(client=client).read_telemetry(["battery_status"])

    assert snap["inverter_state"] == inverter_state


@pytest.mark.asyncio
async def test_read_telemetry_reports_combined_units_7000_w():
    """Two combined units report 7000/7000 W in 10036/10038 (#646)."""
    client = _fake_client()
    buf = [0] * 51
    buf[36], buf[37] = encode_int32(7000)
    buf[38], buf[39] = encode_int32(7000)
    client.async_read_input_block = AsyncMock(return_value=buf)
    client.async_read_holding_block = AsyncMock(return_value=None)

    drv = _driver(client=client)
    snap = await drv.read_telemetry(["max_charge_power", "max_discharge_power"])

    assert snap["max_charge_power"] == 7000
    assert snap["max_discharge_power"] == 7000
    assert drv._clamp_net_power(7000) == 7000
    assert drv._clamp_net_power(-7000) == -7000


@pytest.mark.asyncio
async def test_read_telemetry_caps_readings_above_hw_max():
    client = _fake_client()
    buf = [0] * 51
    buf[36], buf[37] = encode_int32(20000)
    buf[38], buf[39] = encode_int32(3000)
    client.async_read_input_block = AsyncMock(return_value=buf)
    client.async_read_holding_block = AsyncMock(return_value=None)

    drv = _driver(client=client)
    snap = await drv.read_telemetry(["max_charge_power", "max_discharge_power"])

    assert snap["max_charge_power"] == 14000
    assert snap["max_discharge_power"] == 3000


def _cap_buffer(charge_w, discharge_w):
    buf = [0] * 51
    buf[36], buf[37] = encode_int32(charge_w)
    buf[38], buf[39] = encode_int32(discharge_w)
    return buf


@pytest.mark.asyncio
async def test_published_ceiling_is_highest_reading_clamp_is_live():
    """Three combined units read 10500 W, then a derated 5138/3608 (#646).

    The published ceiling keeps 10500 (sliders, planner); setpoints follow the
    live reading. A 0 is a missing answer and changes neither.
    """
    client = _fake_client()
    client.async_read_holding_block = AsyncMock(return_value=None)
    drv = _driver(client=client)
    keys = ["max_charge_power", "max_discharge_power"]

    client.async_read_input_block = AsyncMock(return_value=_cap_buffer(10500, 10500))
    snap = await drv.read_telemetry(keys)
    assert (snap["max_charge_power"], snap["max_discharge_power"]) == (10500, 10500)
    assert drv._clamp_net_power(10500) == 10500

    client.async_read_input_block = AsyncMock(return_value=_cap_buffer(5138, 3608))
    snap = await drv.read_telemetry(keys)
    assert (snap["max_charge_power"], snap["max_discharge_power"]) == (10500, 10500)
    assert drv._clamp_net_power(9000) == 5138
    assert drv._clamp_net_power(-9000) == -3608
    # The controller allocates against the live value, not the published ceiling.
    assert (drv.dynamic_charge_limit_w({}), drv.dynamic_discharge_limit_w({})) == (5138, 3608)

    client.async_read_input_block = AsyncMock(return_value=_cap_buffer(0, 0))
    snap = await drv.read_telemetry(keys)
    assert (snap["max_charge_power"], snap["max_discharge_power"]) == (10500, 10500)
    assert drv._clamp_net_power(9000) == 5138
    assert drv.dynamic_charge_limit_w({}) == 5138


@pytest.mark.asyncio
async def test_published_ceiling_seeds_from_persisted_device_cap():
    """A restart does not drop the ceiling to the first derated reading."""
    client = _fake_client()
    client.async_read_holding_block = AsyncMock(return_value=None)
    client.async_read_input_block = AsyncMock(return_value=_cap_buffer(5138, 3608))
    drv = _driver(client=client, rated_charge_w=10500, rated_discharge_w=10500)

    snap = await drv.read_telemetry(["max_charge_power", "max_discharge_power"])

    assert (snap["max_charge_power"], snap["max_discharge_power"]) == (10500, 10500)


@pytest.mark.asyncio
async def test_read_telemetry_uses_fc03_for_operating_mode_and_soc_limits():
    client = _fake_client()
    client.async_read_input_block = AsyncMock(return_value=None)

    holding_mode = [0] * 13  # 10060–10072
    holding_mode[4] = 3  # 10064
    holding_soc = [95, 12, 0, 0]  # 60000–60003; ignore 60002/60003

    async def _holding(start, count):
        if start == 10060:
            return holding_mode
        if start == 60000:
            return holding_soc
        return None

    client.async_read_holding_block = AsyncMock(side_effect=_holding)
    drv = _driver(client=client)
    snap = await drv.read_telemetry(
        ["operating_mode", "charging_cutoff_capacity", "discharging_cutoff_capacity"]
    )

    assert snap["operating_mode"] == 3
    assert snap["charging_cutoff_capacity"] == 95
    assert snap["discharging_cutoff_capacity"] == 12
    starts = [c.args[0] for c in client.async_read_holding_block.await_args_list]
    assert 10060 in starts
    assert 60000 in starts
    client.async_read_input_block.assert_not_awaited()


# ----------------------------------------------------------------------
# apply_setpoint
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_apply_setpoint_ensures_third_party_mode_when_needed():
    client = _fake_client()
    client.async_read_holding_register = AsyncMock(return_value=0)
    drv = _driver(client=client)
    result = await drv.apply_setpoint(500)
    assert result.ok is True
    client.async_write_register.assert_awaited_with(10064, 3)
    client.async_write_registers_int32.assert_awaited_with(10071, -500)


@pytest.mark.asyncio
async def test_apply_setpoint_charge_writes_negative_wire_value():
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(500)
    assert result.ok is True
    assert result.net_power_w == 500
    assert result.confirmed is True
    client.async_write_registers_int32.assert_awaited_with(10071, -500)


@pytest.mark.asyncio
async def test_apply_setpoint_discharge_writes_positive_wire_value():
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(-800)
    assert result.ok is True
    assert result.net_power_w == -800
    client.async_write_registers_int32.assert_awaited_with(10071, 800)


@pytest.mark.asyncio
async def test_apply_setpoint_idle_writes_zero():
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(0)
    assert result.ok is True
    assert result.net_power_w == 0
    client.async_write_registers_int32.assert_awaited_with(10071, 0)


@pytest.mark.asyncio
async def test_apply_setpoint_passes_sub_100w_target():
    """#734: 10071 accepts 1-99 W (official integration min 0, step 1)."""
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(50)
    assert result.ok is True
    assert result.net_power_w == 50
    client.async_write_registers_int32.assert_awaited_with(10071, -50)


@pytest.mark.asyncio
async def test_apply_setpoint_clamps_to_hw_max():
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(20000)
    assert result.net_power_w == 14000
    client.async_write_registers_int32.assert_awaited_with(10071, -14000)


@pytest.mark.asyncio
async def test_net_power_from_data_uses_applied_echo():
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(-400)
    assert drv.net_power_from_data(result.applied) == -400


@pytest.mark.asyncio
async def test_net_power_from_data_rejects_stale_echo_after_reconnect():
    client = _fake_client()
    drv = _driver(client=client)
    result = await drv.apply_setpoint(-400)

    assert await drv.connect() is True
    assert drv.net_power_from_data(result.applied) is None


@pytest.mark.asyncio
async def test_net_power_from_data_rejects_echo_outside_third_party_mode():
    drv = _driver()
    result = await drv.apply_setpoint(400)
    result.applied["operating_mode"] = 0

    assert drv.net_power_from_data(result.applied) is None


# ----------------------------------------------------------------------
# SOC limits
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_apply_config_writes_60000_and_60001_only():
    client = _fake_client()
    drv = _driver(client=client)
    ok = await drv.apply_config(
        max_soc_pct=95,
        min_soc_pct=10,
        max_charge_power_w=3500,
        max_discharge_power_w=3500,
    )
    assert ok is True
    assert client.async_write_register.await_args_list == [
        call(60000, 95),
        call(60001, 10),
    ]
    written_addrs = [c.args[0] for c in client.async_write_register.await_args_list]
    assert 60002 not in written_addrs
    assert 60003 not in written_addrs


@pytest.mark.asyncio
async def test_apply_config_clamps_to_device_ranges():
    client = _fake_client()
    drv = _driver(client=client)
    await drv.apply_config(
        max_soc_pct=70,  # below 80
        min_soc_pct=40,  # above 20
        max_charge_power_w=3500,
        max_discharge_power_w=3500,
    )
    assert client.async_write_register.await_args_list == [
        call(60000, 80),
        call(60001, 20),
    ]


@pytest.mark.asyncio
async def test_set_charge_cutoff_writes_60000_only():
    client = _fake_client()
    drv = _driver(client=client)
    assert await drv.set_charge_cutoff(100) is True
    client.async_write_register.assert_awaited_once_with(60000, 100)


@pytest.mark.asyncio
async def test_standby_writes_zero_setpoint():
    client = _fake_client()
    drv = _driver(client=client)
    assert await drv.standby() is True
    client.async_write_registers_int32.assert_awaited_with(10071, 0)


@pytest.mark.asyncio
async def test_standby_hands_the_battery_back_after_the_zero():
    """The Anker app cannot leave Third-Party Control itself (#1085)."""
    client = _fake_client()
    assert await _driver(client=client).standby() is True
    writes = [c for c in client.mock_calls if c[0].startswith("async_write")]
    assert writes == [
        call.async_write_registers_int32(10071, 0),
        call.async_write_register(10064, 0),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [0, 6])
async def test_standby_leaves_a_mode_that_is_not_ours(mode):
    client = _fake_client()
    client.async_read_holding_register = AsyncMock(return_value=mode)
    assert await _driver(client=client).standby() is True
    client.async_write_register.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, written", [(3, False), (None, True)])
async def test_standby_says_when_the_hand_back_failed(caplog, mode, written):
    client = _fake_client()
    client.async_read_holding_register = AsyncMock(return_value=mode)
    client.async_write_register = AsyncMock(return_value=written)
    assert await _driver(client=client).standby() is False
    assert "Third-Party Control" in caplog.text


@pytest.mark.asyncio
async def test_probe_reads_soc_and_power_caps(monkeypatch):
    created = {}

    class FakeClient:
        def __init__(self, host, port, slave_id=1, timeout=5.0):
            created["args"] = (host, port, slave_id)
            self.unit_id = slave_id
            self.connected = True
            self.async_connect = AsyncMock(return_value=True)
            self.async_close = AsyncMock()

            async def _read_input(address, data_type="uint16", count=None):
                if address == 10014:
                    return 55
                if address == 10036:
                    return 3000
                if address == 10038:
                    return 2800
                return None

            self.async_read_input_register = AsyncMock(side_effect=_read_input)

    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.anker.AnkerModbusClient",
        FakeClient,
    )
    ok, caps = await AnkerModbusDriver.probe("10.0.0.5", 502, 1)
    assert ok is True
    assert created["args"] == ("10.0.0.5", 502, 1)
    assert caps["device_max_charge_power"] == 3000
    assert caps["device_max_discharge_power"] == 2800


@pytest.mark.asyncio
async def test_read_telemetry_rejects_transient_zero_power_glitch():
    """A single decoded 0 W while charging must not overwrite HA's last reading."""
    from custom_components.omnibattery.drivers.anker_client import encode_int32

    client = _fake_client()
    regs = [0] * 51
    wire = encode_int32(-2000)  # Anker wire −charge → Omnibattery +2000
    regs[8] = wire[0]
    regs[9] = wire[1]
    client.async_read_input_block = AsyncMock(return_value=regs)
    drv = _driver(client=client)
    drv._last_net_power_w = 2000

    good = await drv.read_telemetry(["battery_power"])
    assert good.get("battery_power") == 2000
    assert drv._last_good_battery_power_w == 2000

    regs[8] = 0
    regs[9] = 0
    client.async_read_input_block = AsyncMock(return_value=regs)

    first = await drv.read_telemetry(["battery_power"])
    assert "battery_power" not in first
    assert drv._zero_power_streak == 1

    second = await drv.read_telemetry(["battery_power"])
    assert "battery_power" not in second
    assert drv._zero_power_streak == 2

    third = await drv.read_telemetry(["battery_power"])
    assert third.get("battery_power") == 0
    assert drv._zero_power_streak == 3


@pytest.mark.parametrize("product_code", ("DN7M", "DMY6"))
@pytest.mark.asyncio
async def test_dc_coupled_sku_publishes_its_ac_port_beside_pack_power(product_code):
    """Issue #366: on a DC-coupled Solarbank, 10008 is *pack* power — with the
    MPPTs producing it reads 0 (array passing straight through) while 10012
    exports the commanded discharge. Reported telemetry satisfies
    grid_power == battery_power - pv_power, so 10012 is this unit's own AC port
    and is published as the delivery signal."""
    client = _fake_client()
    buf = [0] * 51
    buf[2], buf[3] = encode_int32(1350)    # 10002 pv_power
    buf[8], buf[9] = encode_int32(0)       # 10008 pack power: array passes through
    buf[12], buf[13] = encode_int32(-1350) # 10012 AC port: exporting as commanded
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code(product_code)
    snap = await drv.read_telemetry(["battery_power", "grid_power", "solar_power"])

    assert snap["battery_power"] == 0        # pack idle — what excluded the battery
    assert snap["ac_delivered_power"] == -1350  # ...while the AC port delivers
    assert "pv_power" in drv.control_dependency_keys


@pytest.mark.parametrize("product_code", ("DN7M", "DMY6"))
@pytest.mark.asyncio
async def test_grid_passthrough_on_10012_is_not_delivery(product_code):
    """Issue #468: an E5000 with an Anker CT meter read 10012=+1550 W with pack and
    PV both at 0 and no backup load -- the house grid. Published as delivery it read as a
    1550 W charge and the fleet ceiling capped the discharge; the unit's own AC
    contribution is pack minus array, here 0."""
    client = _fake_client()
    buf = [0] * 51
    buf[12], buf[13] = encode_int32(1550)  # 10012: CT grid reading, not this battery
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code(product_code)
    snap = await drv.read_telemetry(["battery_power", "grid_power", "solar_power"])

    assert snap["grid_power"] == 1550
    assert snap["ac_delivered_power"] == 0


@pytest.mark.asyncio
async def test_ac_coupled_sku_publishes_no_ac_port_signal():
    """An AC family has no DC array, so 10008 is already the AC value and 10012
    buys the delivery check nothing. Leave the key unset rather than feed the
    check a value whose meaning is unverified on those SKUs."""
    client = _fake_client()
    buf = [0] * 51
    buf[8], buf[9] = encode_int32(-800)
    buf[12], buf[13] = encode_int32(-800)
    client.async_read_input_block = AsyncMock(return_value=buf)

    drv = _driver(client=client)
    drv._set_product_code("DMWH")
    snap = await drv.read_telemetry(["battery_power", "grid_power"])

    assert snap["battery_power"] == 800  # invert:True -> +charge convention
    assert "ac_delivered_power" not in snap


@pytest.mark.asyncio
async def test_a_read_only_battery_gets_none_of_the_drivers_own_writes():
    """Connect, polling, reconcile and close never write, not even Third-Party mode."""
    client = _fake_client()
    client.async_read_holding_register = AsyncMock(return_value=0)  # not Third-Party
    client.async_read_input_block = AsyncMock(side_effect=lambda start, count: [0] * count)
    client.async_read_holding_block = AsyncMock(side_effect=lambda start, count: [0] * count)
    driver = _driver(client=client)
    driver.read_only = True

    await driver.connect()
    for _ in range(3):
        for group in driver.read_groups:
            data = await driver.read_telemetry(list(group.keys))
            for reason in ("init", "connect", "read_group", "poll"):
                driver.reconcile(data, reason=reason)
    await driver.close()

    client.async_write_register.assert_not_called()
    client.async_write_registers_int32.assert_not_called()
