"""Unit tests for the Zendure local HTTP driver.

All HTTP calls are intercepted via an injected aiohttp.ClientSession fake,
so no network access or Home Assistant runtime is required.
"""
from __future__ import annotations

import re
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.omnibattery.drivers.zendure import (
    NUMBER_DEFINITIONS,
    SELECT_DEFINITIONS,
    SENSOR_DEFINITIONS,
    SWITCH_DEFINITIONS,
    ZendureLocalDriver,
    ZENDURE_MODEL_SOLARFLOW_800,
    ZENDURE_MODEL_SOLARFLOW_800_PLUS,
    ZENDURE_MODEL_SOLARFLOW_800_PRO,
    ZENDURE_MODEL_1600AC_PLUS,
    ZENDURE_MODEL_2400AC_PLUS,
    ZENDURE_MODEL_2400AC_PRO,
    ZENDURE_MODEL_3000MIX_AC_PLUS,
    ZENDURE_MODEL_4000MIX_AC_PLUS,
    ZENDURE_MODEL_4000MIX_PRO,
    detect_model,
)


# ---------------------------------------------------------------------------
# HTTP fakes
# ---------------------------------------------------------------------------

def _resp(status: int = 200, json_data: dict | None = None) -> MagicMock:
    r = MagicMock()
    r.status = status
    r.json = AsyncMock(return_value=json_data if json_data is not None else {})
    return r


def _cm(resp: MagicMock) -> MagicMock:
    """Wrap a fake response in an async context manager."""
    m = MagicMock()
    m.__aenter__ = AsyncMock(return_value=resp)
    m.__aexit__ = AsyncMock(return_value=False)
    return m


def _session(
    get_status: int = 200,
    get_data: dict | None = None,
    post_status: int = 200,
) -> MagicMock:
    s = MagicMock()
    s.closed = False
    s.get = MagicMock(return_value=_cm(_resp(get_status, get_data)))
    s.post = MagicMock(return_value=_cm(_resp(post_status)))
    return s


_REPORT = {
    "sn": "ZB123456",
    "product": "Solarflow 2400 AC",
    "properties": {
        "electricLevel": 80,
        "outputHomePower": 200,
        "solarInputPower": 150,
        "gridInputPower": 150,
        "packInputPower": 0,
        "outputPackPower": 50,
        "hyperTmp": 3035,         # deci-Kelvin → 30.4 °C
        "faultLevel": 0,
        "acStatus": 1,
        "remainOutTime": 120,
        "packNum": 1,
        "is_error": 0,
        "outputLimit": 0,
        "inputLimit": 0,
        "acMode": 1,
        "socSet": 100,
        "minSoc": 10,
        "inverseMaxPower": 2400,
        "solarPower1": 100,
        "solarPower2": 50,
        "solarPower3": 0,
        "solarPower4": 0,
        "BatVolt": 5010,          # centi-volt → 50.10 V
        "rssi": -58,
        "gridOffPower": 0,
        "gridOffMode": 1,         # off-grid port mode enum (1 = economy)
    },
    "packData": [
        {"maxVol": 334, "minVol": 333},
        {"maxVol": 330, "minVol": 320},
    ],
}


def _driver(
    host: str = "192.168.1.100",
    port: int = 80,
    max_charge: int = 2400,
    max_discharge: int = 2400,
    session: MagicMock | None = None,
    sn: str | None = "ZB123456",
) -> ZendureLocalDriver:
    drv = ZendureLocalDriver(
        host,
        port=port,
        max_charge_power_w=max_charge,
        max_discharge_power_w=max_discharge,
        session=session or _session(get_data=_REPORT),
    )
    if sn is not None:
        drv._sn = sn
    return drv


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch):
    """Skip the 0.5 s post-write settle so readback tests stay fast."""
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.asyncio.sleep",
        AsyncMock(return_value=None),
    )


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------

def test_capabilities_flags():
    caps = _driver().capabilities
    assert caps.hardware_soc_cutoff is True
    assert caps.has_force_mode is False
    assert caps.push_telemetry is False
    assert caps.has_rs485_control is False
    assert caps.has_mppt_pv is False
    assert caps.has_alarm_registers is True
    assert caps.has_energy_counters is False  # no kWh / capacity in the report
    assert caps.has_nominal_capacity is False


@pytest.mark.asyncio
async def test_capacity_detected_for_solarflow_800_plus_even_with_filtered_keys():
    report = {"properties": {"packNum": 1},
              "packData": [{"sn": "CO4ATEST000001", "packType": 70}]}
    drv = _driver(session=_session(get_data=report))
    snapshot = await drv.read_telemetry(["battery_soc"])
    assert snapshot["battery_total_energy"] == 1.92


@pytest.mark.parametrize(("serial", "pack_type", "capacity"), [
    ("AO00TEST", 0, 0.96), ("AO03TEST", 0, 2.4),
    ("BO00TEST", 0, 0.96), ("BO00TEST", 70, 8.0),
    ("CO4ATEST", 70, 1.92), ("FO00TEST", 0, 2.88),
    ("GO00TEST", 0, 2.88), ("JO4ATEST", 0, 2.4),
])
def test_report_capacity_recognizes_pack_families(serial, pack_type, capacity):
    snapshot = _driver()._snapshot_from_report({
        "properties": {"packNum": 1},
        "packData": [{"sn": serial, "packType": pack_type}],
    })
    assert snapshot["battery_total_energy"] == capacity


def test_report_capacity_sums_mixed_packs_and_tracks_removal():
    drv = _driver()
    packs = [{"sn": "CO4ATEST"}, {"sn": "FO00TEST"}]
    assert drv._snapshot_from_report({"packData": packs})["battery_total_energy"] == 4.8
    assert drv._snapshot_from_report({"packData": packs[:1]})["battery_total_energy"] == 1.92


@pytest.mark.parametrize("report", [
    {}, {"packData": []}, {"packData": [{}]},
    {"packData": [{"sn": ""}]}, {"packData": [{"sn": "C"}]},
    {"packData": [{"sn": "CO4ATEST"}, {"sn": "UNKNOWN"}]},
    {"packData": [{"sn": "CO4ATEST"}, {"sn": "CO4ATEST"}]},
    {"properties": {"packNum": 2}, "packData": [{"sn": "CO4ATEST"}]},
])
def test_unknown_or_incomplete_capacity_is_not_guessed(report):
    assert _driver()._snapshot_from_report(report)["battery_total_energy"] is None


def test_capabilities_power_envelope():
    caps = _driver(max_charge=1200, max_discharge=800).capabilities
    assert caps.max_charge_power_w == 1200
    assert caps.max_discharge_power_w == 800


@pytest.mark.parametrize(("product", "model"), [
    ("SolarFlow800", ZENDURE_MODEL_SOLARFLOW_800),
    ("SolarFlow 800 Plus", ZENDURE_MODEL_SOLARFLOW_800_PLUS),
    ("ZDSF800PRO", ZENDURE_MODEL_SOLARFLOW_800_PRO),
])
def test_detect_model_identifies_each_supported_solarflow_800(product, model):
    assert detect_model(product) == model


@pytest.mark.parametrize("model", [
    ZENDURE_MODEL_SOLARFLOW_800,
    ZENDURE_MODEL_SOLARFLOW_800_PLUS,
    ZENDURE_MODEL_SOLARFLOW_800_PRO,
])
def test_solarflow_800_models_use_their_ac_power_envelope(model):
    caps = ZendureLocalDriver("192.168.1.100", model=model).capabilities
    assert caps.max_charge_power_w == 1000
    assert caps.max_discharge_power_w == 800


def test_detect_model_identifies_solarflow_1600_ac_plus():
    assert detect_model("SolarFlow 1600 AC+") == ZENDURE_MODEL_1600AC_PLUS


def test_solarflow_1600_ac_plus_uses_its_power_envelope():
    caps = ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_1600AC_PLUS
    ).capabilities
    assert caps.max_charge_power_w == 1600
    assert caps.max_discharge_power_w == 1600


def test_solarflow_1600_ac_plus_excludes_dc_solar_entities():
    keys = {d["key"] for d in ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_1600AC_PLUS
    ).sensor_definitions}
    assert not keys & {"solar_power", "mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power"}


@pytest.mark.parametrize(("product", "model"), [
    ("SolarFlow 4000 Mix AC+", ZENDURE_MODEL_4000MIX_AC_PLUS),
    ("solarFlow4000MixAC+", ZENDURE_MODEL_4000MIX_AC_PLUS),
    ("ZDA2502", ZENDURE_MODEL_4000MIX_AC_PLUS),
    ("SolarFlow 4000 Mix Pro", ZENDURE_MODEL_4000MIX_PRO),
    ("solarFlow4000MixPro", ZENDURE_MODEL_4000MIX_PRO),
    ("ZDA2501", ZENDURE_MODEL_4000MIX_PRO),
])
def test_detect_model_identifies_solarflow_4000_mix_models(product, model):
    assert detect_model(product) == model


@pytest.mark.parametrize("model", [
    ZENDURE_MODEL_4000MIX_AC_PLUS,
    ZENDURE_MODEL_4000MIX_PRO,
])
def test_solarflow_4000_mix_models_use_their_power_envelope(model):
    driver = ZendureLocalDriver(
        "192.168.1.100", model=model
    )

    assert driver.capabilities.max_charge_power_w == 4000
    assert driver.capabilities.max_discharge_power_w == 4000
    assert next(
        d for d in driver.number_definitions if d["key"] == "inverse_max_power"
    )["max"] == 4000


def test_solarflow_4000_mix_ac_plus_excludes_dc_solar_entities():
    keys = {d["key"] for d in ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_4000MIX_AC_PLUS
    ).sensor_definitions}
    assert not keys & {"solar_power", "mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power"}


def test_solarflow_4000_mix_pro_exposes_dc_mppt_entities():
    driver = ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_4000MIX_PRO
    )
    keys = {d["key"] for d in driver.sensor_definitions}

    assert driver.capabilities.has_mppt_pv is True
    assert {"mppt1_power", "mppt2_power"} <= keys
    assert "solar_power" in keys


@pytest.mark.parametrize("model", [
    ZENDURE_MODEL_SOLARFLOW_800,
    ZENDURE_MODEL_SOLARFLOW_800_PLUS,
    ZENDURE_MODEL_SOLARFLOW_800_PRO,
])
def test_solarflow_800_reports_aggregate_pv(model):
    """#556: solarInputPower must count toward system solar production."""
    caps = ZendureLocalDriver("192.168.1.100", model=model).capabilities

    assert caps.has_solar_telemetry is True
    assert caps.has_mppt_pv is False


@pytest.mark.parametrize("model", [
    ZENDURE_MODEL_2400AC_PLUS,
    ZENDURE_MODEL_4000MIX_PRO,
])
def test_non_800_models_do_not_report_aggregate_pv(model):
    caps = ZendureLocalDriver("192.168.1.100", model=model).capabilities

    assert caps.has_solar_telemetry is False


def test_solarflow_2400_pro_reports_aggregate_pv():
    """#630: the 2400 Pro's solarInputPower counts toward system solar."""
    driver = ZendureLocalDriver("192.168.1.100", model=ZENDURE_MODEL_2400AC_PRO)
    caps = driver.capabilities

    assert caps.has_solar_telemetry is True
    assert caps.has_mppt_pv is False
    assert "solar_power" in {d["key"] for d in driver.sensor_definitions}


@pytest.mark.parametrize(("product", "model"), [
    ("solarFlow4000MixAC+", ZENDURE_MODEL_4000MIX_AC_PLUS),
    ("solarFlow4000MixPro", ZENDURE_MODEL_4000MIX_PRO),
])
async def test_legacy_zendure_profile_promotes_from_report_product(product, model):
    report = {**_REPORT, "product": product}
    driver = ZendureLocalDriver(
        "192.168.1.100",
        model=ZENDURE_MODEL_2400AC_PLUS,
        session=_session(get_data=report),
    )

    assert await driver.connect() is True
    assert driver.model_key == model
    assert driver.capabilities.max_charge_power_w == 4000
    assert driver.capabilities.max_discharge_power_w == 4000
    assert driver.capabilities.has_mppt_pv is (model == ZENDURE_MODEL_4000MIX_PRO)


@pytest.mark.parametrize("product", [
    "SolarFlow 3000 Mix AC+",
    "solarFlow3000MixAC+",
])
def test_detect_model_identifies_solarflow_3000_mix_ac_plus(product):
    assert detect_model(product) == ZENDURE_MODEL_3000MIX_AC_PLUS


def test_solarflow_3000_mix_ac_plus_profile():
    driver = ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_3000MIX_AC_PLUS
    )
    keys = {d["key"] for d in driver.sensor_definitions}

    assert driver.capabilities.max_charge_power_w == 3000
    assert driver.capabilities.max_discharge_power_w == 3000
    assert next(
        d for d in driver.number_definitions if d["key"] == "inverse_max_power"
    )["max"] == 3000
    assert driver.capabilities.has_mppt_pv is False
    assert not keys & {"solar_power", "mppt1_power", "mppt2_power"}


async def test_legacy_profile_promotes_to_3000_mix_ac_plus():
    """Entries added before the profile existed are stored as 2400 AC+."""
    report = {**_REPORT, "product": "solarFlow3000MixAC+"}
    driver = ZendureLocalDriver(
        "192.168.1.100",
        model=ZENDURE_MODEL_2400AC_PLUS,
        session=_session(get_data=report),
    )

    assert await driver.connect() is True
    assert driver.model_key == ZENDURE_MODEL_3000MIX_AC_PLUS
    assert driver.capabilities.max_charge_power_w == 3000
    assert driver.capabilities.max_discharge_power_w == 3000
    assert driver.capabilities.has_mppt_pv is False


# 4000 Mix AC+ with an AC PV inverter on PV-IN (#529, report from the thread):
# 986 W in, 630 W to the pack, 356 W out of the AC port to the house.
PV_IN_REPORT = {
    "sn": "ZB529",
    "product": "solarFlow4000MixAC+",
    "properties": {
        "packInputPower": 0, "outputPackPower": 630, "outputHomePower": 356,
        "gridInputPower": 0, "solarInputPower": 0, "solarPower1": 0,
        "solarPower2": 0, "gridOffPower": 0, "gridOffPower2": -986,
        "pvacSwitch": 1, "electricLevel": 45, "acMode": 2,
    },
}


def _pv_in_report(**props):
    return {**PV_IN_REPORT, "properties": {**PV_IN_REPORT["properties"], **props}}


async def test_pv_in_ac_counts_as_solar_on_the_mix_ac_plus():
    """#529: gridOffPower2 is solar; the AC port keeps only what crosses it."""
    driver = ZendureLocalDriver(
        "192.168.1.100",
        model=ZENDURE_MODEL_2400AC_PLUS,  # legacy entry, promoted by the report
        session=_session(get_data=PV_IN_REPORT),
    )
    assert await driver.connect() is True
    keys = {d["key"] for d in driver.sensor_definitions}
    assert driver.model_key == ZENDURE_MODEL_4000MIX_AC_PLUS
    assert driver.capabilities.has_solar_telemetry is True
    assert driver.capabilities.has_mppt_pv is False
    assert "solar_power" in keys
    assert not keys & {"mppt1_power", "mppt2_power"}

    snap = await driver.read_telemetry(list(driver.read_groups[0].keys))
    assert snap["solar_power"] == 986
    assert snap["battery_power"] == 630           # cells
    assert snap["ac_delivered_power"] == -356     # PV passed on to the house


async def test_pv_in_ac_with_grid_charging():
    # Case C from the thread: 749 W from the grid + 1379 W PV-IN = 2128 W.
    report = _pv_in_report(
        outputPackPower=2128, outputHomePower=0, gridInputPower=749,
        gridOffPower2=-1379, acMode=1,
    )
    driver = ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_3000MIX_AC_PLUS,
        session=_session(get_data=report),
    )
    snap = await driver.read_telemetry()
    assert snap["solar_power"] == 1379
    assert snap["battery_power"] == 2128
    assert snap["ac_delivered_power"] == 749


@pytest.mark.parametrize("props", [{"pvacSwitch": 0}, {"pvacSwitch": None}])
async def test_pv_in_ac_off_is_no_solar_source(props):
    # A Mix AC+ with PV-IN off must not become a permanent 0 W solar source.
    report = _pv_in_report(**props)
    driver = ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_4000MIX_AC_PLUS,
        session=_session(get_data=report),
    )
    assert await driver.connect() is True
    assert driver.capabilities.has_solar_telemetry is False
    assert "solar_power" not in {d["key"] for d in driver.sensor_definitions}
    snap = await driver.read_telemetry(list(driver.read_groups[0].keys))
    assert "solar_power" not in snap


async def test_pv_in_ac_switch_missing_from_report_keeps_profile():
    report = _pv_in_report()
    del report["properties"]["pvacSwitch"]
    driver = ZendureLocalDriver(
        "192.168.1.100", model=ZENDURE_MODEL_4000MIX_AC_PLUS,
        session=_session(get_data=report),
    )
    assert await driver.connect() is True
    assert driver.capabilities.has_solar_telemetry is False


def test_pv_in_switch_is_ignored_on_other_models():
    driver = ZendureLocalDriver("192.168.1.100", model=ZENDURE_MODEL_2400AC_PLUS)
    driver._update_pv_in({"pvacSwitch": 1})
    assert driver.capabilities.has_solar_telemetry is False
    assert "solar_power" not in {d["key"] for d in driver.sensor_definitions}


# ---------------------------------------------------------------------------
# entity definitions
# ---------------------------------------------------------------------------

def test_sensor_definitions_include_core_keys():
    keys = {d["key"] for d in _driver().sensor_definitions}
    assert {"battery_soc", "battery_power"} <= keys


def test_sensor_definitions_reuse_marstek_logical_keys():
    # Cross-brand homogeneity: shared concepts use the same logical keys as the
    # Marstek driver so they share translations and dashboard cards.
    keys = {d["key"] for d in _driver().sensor_definitions}
    assert {
        "internal_temperature", "solar_power",
        "mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power",
        "battery_voltage", "ac_offgrid_power",
        "max_cell_voltage", "min_cell_voltage", "wifi_signal_strength",
    } <= keys


def test_number_definitions_include_soc_and_power_controls():
    keys = {d["key"] for d in _driver().number_definitions}
    assert {"soc_set", "min_soc", "inverse_max_power"} <= keys


def test_switch_definitions_include_lamp_switch():
    by_key = {d["key"]: d for d in _driver().switch_definitions}
    assert "lamp_switch" in by_key
    assert by_key["lamp_switch"]["command_on"] == 1
    assert by_key["lamp_switch"]["command_off"] == 0


def test_binary_sensor_button_empty():
    drv = _driver()
    assert drv.binary_sensor_definitions == []
    assert drv.button_definitions == []


def test_select_definitions_include_grid_off_mode():
    by_key = {d["key"]: d for d in _driver().select_definitions}
    assert "grid_off_mode" in by_key
    # Confirmed on a 2400 AC+: 0=normal, 1=economy, 2=off.
    assert by_key["grid_off_mode"]["options"] == {"normal": 0, "economy": 1, "off": 2}
    # Confirmed on a 2400 Pro (#631): 0=disabled, 1=allowed, 2=forbidden.
    assert by_key["grid_reverse"]["options"] == {"disabled": 0, "allowed": 1, "forbidden": 2}


def test_all_definitions_is_sensor_plus_number_plus_select_plus_switch():
    assert _driver().all_definitions == (
        SENSOR_DEFINITIONS + NUMBER_DEFINITIONS + SELECT_DEFINITIONS + SWITCH_DEFINITIONS
    )


# ---------------------------------------------------------------------------
# read_groups
# ---------------------------------------------------------------------------

def test_single_read_group_covers_all_keys():
    drv = _driver()
    groups = drv.read_groups
    assert len(groups) == 1
    assert groups[0].scan_interval == "high"
    assert groups[0].keys == tuple(d["key"] for d in drv.all_definitions)


def test_control_dependency_keys_cover_net_power_inputs():
    # net_power_from_data reads these; they must stay polled though their
    # entities are disabled, so the skip-if-unchanged guard can fire.
    assert _driver().control_dependency_keys == frozenset(
        {"ac_mode", "input_limit", "output_limit", "solar_power", "battery_power", "min_soc"}
    )


@pytest.mark.parametrize(
    ("data", "expected"),
    [({"solar_power": 122}, 102), ({"solar_power": 0}, 0),
     ({"solar_power": None}, None), ({}, None)],
)
def test_floor_passthrough_is_panel_power_less_a_margin(data, expected):
    # #848: what a 2400 Pro at min SOC can send from its panels to the house.
    drv = ZendureLocalDriver("192.0.2.1", model=ZENDURE_MODEL_2400AC_PRO)
    assert drv.floor_passthrough_w(data) == expected


def test_floor_passthrough_only_on_the_2400_pro():
    drv = ZendureLocalDriver("192.0.2.1", model=ZENDURE_MODEL_SOLARFLOW_800_PRO)
    assert drv.floor_passthrough_w({"solar_power": 500}) is None


# ---------------------------------------------------------------------------
# read_telemetry
# ---------------------------------------------------------------------------

async def test_read_telemetry_maps_properties_to_keys():
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["battery_soc"] == 80         # electricLevel
    assert snap["solar_power"] == 150        # solarInputPower → Marstek key


async def test_read_telemetry_returns_raw_centi_units_for_coordinator_scaling():
    # BatVolt stays raw (coordinator applies ×0.01); hyperTmp is deci-Kelvin,
    # converted in the driver because the offset can't ride the scale (#566).
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["internal_temperature"] == 30.4  # (3035 - 2731) / 10
    assert snap["battery_voltage"] == 5010        # BatVolt raw (→50.10 V scaled)


def test_centi_scaled_keys_carry_scale_for_coordinator():
    by_key = {d["key"]: d for d in _driver().sensor_definitions}
    for k in ("battery_voltage", "max_cell_voltage", "min_cell_voltage"):
        assert by_key[k]["scale"] == 0.01
    assert by_key["internal_temperature"]["scale"] == 1  # pre-converted (#566)


async def test_read_telemetry_maps_grid_off_mode():
    # Off-grid port mode enum passes through unscaled (no "scale" on the select def);
    # the select entity matches the raw value back to its option.
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["grid_off_mode"] == 1


async def test_read_telemetry_maps_mppt_rssi_and_offgrid():
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["mppt1_power"] == 100
    assert snap["mppt2_power"] == 50
    assert snap["mppt3_power"] == 0
    assert snap["mppt4_power"] == 0
    assert snap["wifi_signal_strength"] == -58  # rssi (dBm, as-is)
    assert snap["ac_offgrid_power"] == 0        # gridOffPower


async def test_read_telemetry_cell_voltages_from_packdata():
    # Device-level extremes across packs, raw centi-volt (max of maxVol, min of
    # minVol); coordinator applies the ×0.01 scale.
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["max_cell_voltage"] == 334  # max(334, 330) → 3.34 V scaled
    assert snap["min_cell_voltage"] == 320  # min(333, 320) → 3.20 V scaled


async def test_read_telemetry_remain_time_sentinel_is_none():
    data = {"sn": "ZB1", "properties": {"remainOutTime": 59940}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["remain_discharge_time"] is None


async def test_read_telemetry_remain_time_real_value_passes_through():
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["remain_discharge_time"] == 120


async def test_read_telemetry_synthesises_battery_power_charging():
    data = {"sn": "ZB1", "properties": {"packInputPower": 0, "outputPackPower": 300}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry(["battery_power"])
    assert snap["battery_power"] == 300   # +charge


async def test_read_telemetry_synthesises_battery_power_discharging():
    data = {"sn": "ZB1", "properties": {"packInputPower": 450, "outputPackPower": 0}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry(["battery_power"])
    assert snap["battery_power"] == -450  # −discharge


async def test_read_telemetry_ac_delivered_power_excludes_direct_pv():
    # Issue #453: pack charging fed by the unit's own DC array crosses no AC port.
    # battery_power reads +385 (cells), but the AC exchange is 0 — a consumer that
    # falls back to cell power would bill the array to the house.
    data = {"sn": "ZB1", "properties": {
        "outputPackPower": 385, "packInputPower": 0, "solarInputPower": 385,
        "outputHomePower": 0, "gridInputPower": 0,
    }}
    snap = await _driver(session=_session(get_data=data)).read_telemetry(["battery_power"])
    assert snap["battery_power"] == 385
    assert snap["ac_delivered_power"] == 0


async def test_read_telemetry_ac_delivered_power_counts_only_the_ac_input():
    # Mixed: 594 W from the array, 300 W drawn from the house wiring. Only the
    # AC term is the house's business.
    data = {"sn": "ZB1", "properties": {
        "outputPackPower": 894, "packInputPower": 0, "solarInputPower": 594,
        "outputHomePower": 0, "gridInputPower": 300,
    }}
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["ac_delivered_power"] == 300   # +charge, battery_power convention


async def test_read_telemetry_ac_delivered_power_negative_on_discharge():
    data = {"sn": "ZB1", "properties": {
        "outputPackPower": 0, "packInputPower": 450,
        "outputHomePower": 430, "gridInputPower": 0,
    }}
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["ac_delivered_power"] == -430  # −discharge


async def test_read_telemetry_ac_delivered_power_covers_pv_bypass():
    # Full SOC: the array passes straight through to the house. Idle cells, real
    # AC supply — it counts as supply, not as a battery discharge of the pack.
    # Figures from a reported 800 Plus at SOC 100 (issue #453): 491 W in on the
    # MPPTs, 464 W out of the AC port, pack at a standstill.
    data = {"sn": "ZB1", "properties": {
        "outputPackPower": 0, "packInputPower": 0, "solarInputPower": 491,
        "outputHomePower": 464, "gridInputPower": 0,
    }}
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["battery_power"] == 0
    assert snap["ac_delivered_power"] == -464


async def test_read_telemetry_ac_delivered_power_none_on_incomplete_report():
    # coordinator.data is merged and never expires, so a partial report must clear
    # the reading explicitly instead of leaving the last one standing as fresh.
    data = {"sn": "ZB1", "properties": {"outputPackPower": 100, "packInputPower": 0}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["ac_delivered_power"] is None
    data = {"sn": "ZB1", "properties": {"outputHomePower": "n/a", "gridInputPower": 0}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["ac_delivered_power"] is None


async def test_read_telemetry_keeps_ac_delivered_power_through_the_key_filter():
    # It has no entity definition, so it is never in a requested key list — like
    # max_charge_power it must survive the filter or the control layer and the
    # home-consumption aggregate never see it.
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry(["battery_soc"])
    assert snap["ac_delivered_power"] == -50  # gridInputPower 150 − outputHomePower 200


async def test_read_telemetry_converts_soc_set_min_soc_from_deci_percent():
    # _REPORT has socSet=100, minSoc=10 (deci-percent) → 10 %, 1 %.
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry()
    assert snap["soc_set"] == 10
    assert snap["min_soc"] == 1


async def test_read_telemetry_key_filter():
    snap = await _driver(session=_session(get_data=_REPORT)).read_telemetry(["battery_soc", "battery_power"])
    # Requested keys are returned. Per-pack keys ride through the filter
    # regardless so the platform can size pack sensors, as do the entity-less
    # control values (max_charge_power, ac_delivered_power).
    assert {"battery_soc", "battery_power"} <= set(snap)
    extras = set(snap) - {
        "battery_soc", "battery_power", "max_charge_power", "ac_delivered_power",
        "battery_total_energy", "battery_dc_power",
    }
    assert all(re.match(r"pack\d+_", k) for k in extras)


async def test_read_telemetry_emits_per_pack_keys():
    data = {
        "sn": "ZB1",
        "properties": {"electricLevel": 77, "packNum": 1},
        "packData": [
            {"socLevel": 76, "totalVol": 5005, "maxVol": 334, "minVol": 333,
             "maxTemp": 3011, "power": 120, "sn": "PK1", "packType": 500, "state": 0},
        ],
    }
    snap = await _driver(session=_session(get_data=data)).read_telemetry()
    assert snap["pack1_soc"] == 76
    assert snap["pack1_voltage"] == 50.05          # totalVol / 100
    assert snap["pack1_max_cell_voltage"] == 3.34  # maxVol / 100
    assert snap["pack1_min_cell_voltage"] == 3.33
    assert snap["pack1_temperature"] == 28.0       # (maxTemp - 2731) / 10
    assert snap["pack1_power"] == 120
    assert snap["pack1_sn"] == "PK1"
    assert snap["pack1_model"] == 500              # packType
    assert snap["pack1_state"] == 0


async def test_model_label_from_report_product():
    drv = _driver(session=_session(get_data=_REPORT), sn=None)
    assert drv.model_label is None        # nothing read yet
    await drv.read_telemetry()
    assert drv.model_label == "Solarflow 2400 AC"


async def test_read_telemetry_keeps_max_charge_power_through_filter():
    # chargeMaxLimit → max_charge_power is a control attribute (drives PD
    # allocation), so it must survive the key filter even when not requested.
    data = {"sn": "ZB1", "properties": {"electricLevel": 50, "chargeMaxLimit": 800}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry(["battery_soc"])
    assert snap["max_charge_power"] == 800


async def test_read_telemetry_http_failure_returns_empty():
    assert await _driver(session=_session(get_status=503)).read_telemetry() == {}


async def test_read_telemetry_populates_sn():
    drv = _driver(session=_session(get_data=_REPORT), sn=None)
    await drv.read_telemetry()
    assert drv._sn == "ZB123456"


# ---------------------------------------------------------------------------
# apply_setpoint
# ---------------------------------------------------------------------------

async def test_apply_setpoint_charge_posts_ac_mode_1():
    sess = _session(get_data=_REPORT)
    res = await _driver(session=sess).apply_setpoint(600, read_back=False)

    assert res.ok is True
    assert res.net_power_w == 600
    assert res.confirmed is False
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props["acMode"] == 1
    assert props["inputLimit"] == 600
    assert props["smartMode"] == 1  # RAM write (off flash); obeys acMode with HEMS off
    assert "outputLimit" not in props


async def test_apply_setpoint_charge_uses_smartmode_0_while_offgrid_port_on():
    # #882: with the off-grid port on, a smartMode=1 charge goes to bypass and
    # never reaches the pack; smartMode=0 charges. Discharge keeps smartMode=1.
    for grid_off_mode, charge_sm in ((0, 0), (1, 0), (2, 1)):
        report = {**_REPORT, "properties": {**_REPORT["properties"], "gridOffMode": grid_off_mode}}
        sess = _session(get_data=report)
        drv = _driver(session=sess)
        await drv.read_telemetry()
        await drv.apply_setpoint(600, read_back=False)
        assert sess.post.call_args.kwargs["json"]["properties"]["smartMode"] == charge_sm
        await drv.apply_setpoint(-450, read_back=False)
        assert sess.post.call_args.kwargs["json"]["properties"]["smartMode"] == 1


async def test_apply_setpoint_discharge_posts_ac_mode_2():
    sess = _session(get_data=_REPORT)
    res = await _driver(session=sess).apply_setpoint(-450, read_back=False)

    assert res.ok is True
    assert res.net_power_w == -450
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props["acMode"] == 2
    assert props["outputLimit"] == 450
    assert props["smartMode"] == 1  # RAM write (off flash); obeys acMode with HEMS off
    assert "inputLimit" not in props


async def test_apply_setpoint_zero_posts_output_limit_0():
    sess = _session(get_data=_REPORT)
    res = await _driver(session=sess).apply_setpoint(0, read_back=False)

    assert res.ok is True
    assert res.net_power_w == 0
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props["acMode"] == 2
    assert props["outputLimit"] == 0
    assert props["smartMode"] == 1  # RAM write (off flash); obeys acMode with HEMS off


async def test_apply_setpoint_clamps_charge_to_max():
    res = await _driver(max_charge=800).apply_setpoint(5000, read_back=False)
    assert res.net_power_w == 800


async def test_apply_setpoint_clamps_discharge_to_max():
    res = await _driver(max_discharge=600).apply_setpoint(-5000, read_back=False)
    assert res.net_power_w == -600


async def test_apply_setpoint_http_failure_returns_not_ok():
    res = await _driver(session=_session(post_status=500)).apply_setpoint(300, read_back=False)
    assert res.ok is False
    assert res.failure_reason == "http_write_failed"


async def test_apply_setpoint_confirmed_on_matching_readback():
    readback = {
        "sn": "ZB123456",
        "properties": {
            "acMode": 1, "inputLimit": 600,
            "packInputPower": 0, "outputPackPower": 580,
        },
    }
    sess = MagicMock()
    sess.closed = False
    sess.post = MagicMock(return_value=_cm(_resp(200)))
    sess.get = MagicMock(return_value=_cm(_resp(200, readback)))

    res = await _driver(session=sess).apply_setpoint(600, read_back=True)

    assert res.ok is True
    assert res.confirmed is True
    assert res.battery_power_w == 580


@pytest.mark.parametrize("packs", [[], [{"sn": "CO4ATEST", "packType": 70}]])
async def test_setpoint_readback_does_not_replace_configured_capacity(packs):
    report = {"properties": {"acMode": 1, "inputLimit": 600}, "packData": packs}
    result = await _driver(session=_session(get_data=report)).apply_setpoint(600, read_back=True)
    assert result.confirmed is True
    # The coordinator merges applied telemetry into its existing cache.
    cached = {"battery_total_energy": 5.28}
    cached.update(result.applied)
    assert cached["battery_total_energy"] == 5.28


async def test_apply_setpoint_unconfirmed_on_mismatched_readback():
    readback = {
        "sn": "ZB123456",
        "properties": {
            "acMode": 1, "inputLimit": 500,  # commanded 600, readback shows 500
            "packInputPower": 0, "outputPackPower": 480,
        },
    }
    sess = MagicMock()
    sess.closed = False
    sess.post = MagicMock(return_value=_cm(_resp(200)))
    sess.get = MagicMock(return_value=_cm(_resp(200, readback)))

    res = await _driver(session=sess).apply_setpoint(600, read_back=True)

    assert res.ok is True
    assert res.confirmed is False


async def test_apply_setpoint_confirmed_when_charge_clamped_to_device_cap():
    # Device clamps inputLimit to chargeMaxLimit below the commanded power.
    # Confirmation must accept the clamped value, not flag ack_mismatch.
    readback = {
        "sn": "ZB123456",
        "properties": {
            "acMode": 1, "inputLimit": 800, "chargeMaxLimit": 800,
            "packInputPower": 0, "outputPackPower": 790,
        },
    }
    sess = MagicMock()
    sess.closed = False
    sess.post = MagicMock(return_value=_cm(_resp(200)))
    sess.get = MagicMock(return_value=_cm(_resp(200, readback)))

    res = await _driver(session=sess).apply_setpoint(1500, read_back=True)

    assert res.confirmed is True


async def test_apply_setpoint_confirmed_when_discharge_clamped_to_device_cap():
    readback = {
        "sn": "ZB123456",
        "properties": {
            "acMode": 2, "outputLimit": 800, "inverseMaxPower": 800,
            "packInputPower": 790, "outputPackPower": 0,
        },
    }
    sess = MagicMock()
    sess.closed = False
    sess.post = MagicMock(return_value=_cm(_resp(200)))
    sess.get = MagicMock(return_value=_cm(_resp(200, readback)))

    res = await _driver(session=sess).apply_setpoint(-1500, read_back=True)

    assert res.confirmed is True


async def test_apply_setpoint_feedback_timeout_when_readback_fails():
    sess = MagicMock()
    sess.closed = False
    sess.post = MagicMock(return_value=_cm(_resp(200)))
    sess.get = MagicMock(return_value=_cm(_resp(503)))

    res = await _driver(session=sess).apply_setpoint(300, read_back=True)

    assert res.ok is True
    assert res.confirmed is False
    assert res.failure_reason == "feedback_timeout"


# ---------------------------------------------------------------------------
# write_control
# ---------------------------------------------------------------------------

async def test_write_control_maps_key_to_property():
    sess = _session()
    ok = await _driver(session=sess).write_control("soc_set", 90)

    assert ok is True
    # config write: smartMode=0 forces a flash write so the value survives a
    # reboot. smartMode is sticky and the power loop holds it at 1 (RAM), so
    # omitting it would land the config in RAM. soc_set is deci-percent → 90 % → 900.
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props == {"socSet": 900, "smartMode": 0}


async def test_set_charge_cutoff_scales_restore_value():
    sess = _session()

    ok = await _driver(session=sess).set_charge_cutoff(95)

    assert ok is True
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props == {"socSet": 950, "smartMode": 0}


async def test_write_control_grid_off_mode_posts_raw_enum():
    sess = _session()
    ok = await _driver(session=sess).write_control("grid_off_mode", 2)

    assert ok is True
    # Raw enum value, no deci-percent scaling, and smartMode=0 so the off-grid
    # port mode persists to flash across reboots.
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props == {"gridOffMode": 2, "smartMode": 0}


async def test_write_control_grid_reverse_posts_raw_enum():
    # #631: "Energy Export" must be "allowed" (1) for PV bypass at target SOC.
    sess = _session()
    ok = await _driver(session=sess).write_control("grid_reverse", 1)

    assert ok is True
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props == {"gridReverse": 1, "smartMode": 0}


async def test_write_control_unknown_key_returns_false():
    sess = _session()
    ok = await _driver(session=sess).write_control("not_a_real_key", 1)

    assert ok is False
    sess.post.assert_not_called()


async def test_write_control_http_failure_returns_false():
    assert await _driver(session=_session(post_status=500)).write_control("min_soc", 10) is False


# ---------------------------------------------------------------------------
# apply_config
# ---------------------------------------------------------------------------

async def test_apply_config_writes_soc_set_and_min_soc():
    sess = _session()
    ok = await _driver(session=sess).apply_config(
        max_soc_pct=90, min_soc_pct=20,
        max_charge_power_w=2400, max_discharge_power_w=2400,
    )

    assert ok is True
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props["socSet"] == 900   # 90 % in deci-percent
    assert props["minSoc"] == 200   # 20 % in deci-percent
    assert props["smartMode"] == 0  # flash write so config persists across reboots


@pytest.mark.parametrize("raw,expected", [
    (110, 1000),  # clamped to max 100 % → 1000 deci-percent
    (60,  700),   # clamped to min 70 % → 700
    (85,  850),   # in range → 850
])
async def test_apply_config_clamps_soc_set(raw, expected):
    sess = _session()
    await _driver(session=sess).apply_config(
        max_soc_pct=raw, min_soc_pct=10,
        max_charge_power_w=2400, max_discharge_power_w=2400,
    )
    assert sess.post.call_args.kwargs["json"]["properties"]["socSet"] == expected


@pytest.mark.parametrize("raw,expected", [
    (-5, 0),    # clamped to min 0 % → 0
    (60, 500),  # clamped to max 50 % → 500
    (30, 300),  # in range → 300
])
async def test_apply_config_clamps_min_soc(raw, expected):
    sess = _session()
    await _driver(session=sess).apply_config(
        max_soc_pct=100, min_soc_pct=raw,
        max_charge_power_w=2400, max_discharge_power_w=2400,
    )
    assert sess.post.call_args.kwargs["json"]["properties"]["minSoc"] == expected


async def test_apply_config_http_failure_returns_false():
    ok = await _driver(session=_session(post_status=500)).apply_config(
        max_soc_pct=90, min_soc_pct=20,
        max_charge_power_w=2400, max_discharge_power_w=2400,
    )
    assert ok is False


# ---------------------------------------------------------------------------
# standby
# ---------------------------------------------------------------------------

async def test_standby_posts_output_limit_0_with_smart_mode():
    sess = _session()
    ok = await _driver(session=sess).standby()

    assert ok is True
    props = sess.post.call_args.kwargs["json"]["properties"]
    assert props["acMode"] == 2
    assert props["outputLimit"] == 0
    assert props["smartMode"] == 1  # transient; must not wear flash


async def test_standby_http_failure_returns_false():
    assert await _driver(session=_session(post_status=500)).standby() is False


# ---------------------------------------------------------------------------
# set_rs485_control
# ---------------------------------------------------------------------------

async def test_set_rs485_control_always_returns_false_with_no_http_call():
    sess = _session()
    drv = _driver(session=sess)

    assert await drv.set_rs485_control(True) is False
    assert await drv.set_rs485_control(False) is False
    sess.post.assert_not_called()


# ---------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------

def _probe_session(status: int = 200, data: dict | None = None) -> MagicMock:
    """Build a fake aiohttp.ClientSession suitable for probe() (used as async CM)."""
    sess = MagicMock()
    sess.__aenter__ = AsyncMock(return_value=sess)
    sess.__aexit__ = AsyncMock(return_value=False)
    sess.get = MagicMock(return_value=_cm(_resp(status, data)))
    return sess


async def test_probe_returns_true_when_properties_present(monkeypatch):
    fake = _probe_session(200, {"properties": {"electricLevel": 80}})
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.aiohttp.ClientSession",
        MagicMock(return_value=fake),
    )
    # probe returns (reachable, product_string); no "product" in payload → None.
    assert await ZendureLocalDriver.probe("192.168.1.100") == (True, None)


async def test_probe_returns_false_on_http_error(monkeypatch):
    fake = _probe_session(404)
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.aiohttp.ClientSession",
        MagicMock(return_value=fake),
    )
    assert await ZendureLocalDriver.probe("192.168.1.100") == (False, None)


async def test_probe_returns_false_when_properties_key_missing(monkeypatch):
    fake = _probe_session(200, {"sn": "ZB1", "status": "ok"})
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.aiohttp.ClientSession",
        MagicMock(return_value=fake),
    )
    assert await ZendureLocalDriver.probe("192.168.1.100") == (False, None)


async def test_probe_returns_false_on_exception(monkeypatch):
    import asyncio

    fake = MagicMock()
    fake.__aenter__ = AsyncMock(return_value=fake)
    fake.__aexit__ = AsyncMock(return_value=False)
    fake.get = MagicMock(side_effect=asyncio.TimeoutError)
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.aiohttp.ClientSession",
        MagicMock(return_value=fake),
    )
    assert await ZendureLocalDriver.probe("192.168.1.100") == (False, None)


# ---------------------------------------------------------------------------
# One retry when the device drops the connection
# ---------------------------------------------------------------------------

import aiohttp  # noqa: E402


def _flaky_session(first, then_status: int = 200, then_data: dict | None = None) -> MagicMock:
    """A session whose first GET and POST fail with ``first``, then succeed.

    ``first`` is an exception to raise or an HTTP status to answer with.
    """
    s = MagicMock()
    s.closed = False

    def calls():
        if isinstance(first, int):
            yield _cm(_resp(first))
        else:
            failing = MagicMock()
            failing.__aenter__ = AsyncMock(side_effect=first)
            failing.__aexit__ = AsyncMock(return_value=False)
            yield failing
        while True:
            yield _cm(_resp(then_status, then_data if then_data is not None else _REPORT))

    gets, posts = calls(), calls()
    s.get = MagicMock(side_effect=lambda *a, **k: next(gets))
    s.post = MagicMock(side_effect=lambda *a, **k: next(posts))
    return s


@pytest.mark.parametrize(
    "first",
    [aiohttp.ServerDisconnectedError(), aiohttp.ClientOSError(104, "Connection reset by peer"), 431],
)
async def test_a_dropped_read_is_tried_once_more(first):
    """6 Nov: 'Server disconnected' and one HTTP 431 each marked the
    SolarFlow unavailable for a cycle, although the next request worked."""
    sess = _flaky_session(first)
    snap = await _driver(session=sess).read_telemetry()

    assert snap["battery_soc"] is not None
    assert sess.get.call_count == 2


@pytest.mark.parametrize(
    "first",
    [aiohttp.ServerDisconnectedError(), aiohttp.ClientOSError(104, "Connection reset by peer"), 431],
)
async def test_a_dropped_write_is_sent_once_more(first):
    sess = _flaky_session(first)
    res = await _driver(session=sess).apply_setpoint(600, read_back=False)

    assert res.ok is True
    assert sess.post.call_count == 2


async def test_the_retry_waits_before_trying_again():
    """7 Nov 17:14: the retry went out 33 ms after 'Server disconnected' and
    met the same drop; a short pause lets the device's server recover."""
    import asyncio

    sleep = asyncio.sleep  # the autouse fixture's AsyncMock
    sess = _flaky_session(aiohttp.ServerDisconnectedError())
    await _driver(session=sess).read_telemetry()
    sleep.assert_awaited_once_with(0.5)

    sleep.reset_mock()
    sess = _flaky_session(431)
    res = await _driver(session=sess).apply_setpoint(600, read_back=False)
    assert res.ok is True
    sleep.assert_awaited_once_with(0.5)


async def test_a_read_that_works_first_time_does_not_wait():
    import asyncio

    await _driver().read_telemetry()
    asyncio.sleep.assert_not_awaited()


async def test_a_second_drop_still_fails_without_a_third_try():
    sess = _flaky_session(aiohttp.ServerDisconnectedError(), then_status=431)
    assert await _driver(session=sess).read_telemetry() == {}
    assert sess.get.call_count == 2


async def test_other_errors_are_not_retried():
    sess = _flaky_session(503)
    assert await _driver(session=sess).read_telemetry() == {}
    assert sess.get.call_count == 1


async def test_read_telemetry_keeps_soc_status_for_control():
    # #799: socStatus is a control-only key (no entity), kept past the filter.
    data = {**_REPORT, "properties": {**_REPORT["properties"], "socStatus": 1}}
    snap = await _driver(session=_session(get_data=data)).read_telemetry(["battery_soc"])
    assert snap["soc_status"] == 1
    assert (await _driver(session=_session(get_data=data)).read_telemetry(
        ["control_status"]))["control_status"] == "soc_calibration"
    assert (await _driver(session=_session(get_data=_REPORT)).read_telemetry(
        ["control_status"]))["control_status"] == "active"


# ---------------------------------------------------------------------------
# full standby after 15 min held idle (#633)
# ---------------------------------------------------------------------------

def _idle_report(**props):
    report = {**_REPORT, "properties": {
        **_REPORT["properties"],
        "acMode": 2, "outputLimit": 0, "inputLimit": 1920, "smartMode": 1,
        "packInputPower": 0, "outputPackPower": 0, "solarInputPower": 0,
        "gridOffMode": 2, "socStatus": 0,
    }}
    report["properties"].update(props)
    return report


def _standby_posts(session):
    return [
        c for c in session.post.call_args_list
        if c.kwargs["json"]["properties"] == {"smartMode": 0, "outputLimit": 0, "inputLimit": 0}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("props", "fires"), [
    ({}, True),
    ({"outputPackPower": 30}, False),     # solar still charging the pack
    ({"solarInputPower": 30}, False),     # PV input active
    ({"gridOffMode": 1}, False),          # off-grid port on (#882)
    ({"socStatus": 1}, False),            # calibrating
    ({"smartMode": 0, "inputLimit": 0}, False),  # already in full standby
    ({"model": "2400ac_pro"}, True),      # PV models qualify once idle (#633)
    ({"model": "solarflow_800_pro"}, True),
    ({"pv_in": True}, True),
])
async def test_full_standby_after_15_min_idle(monkeypatch, props, fires):
    model = props.pop("model", "2400ac_plus")
    pv_in = props.pop("pv_in", False)
    clock = [1000.0]
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.time.monotonic", lambda: clock[0]
    )
    session = _session(get_data=_idle_report(**props))
    drv = _driver(session=session)
    drv._model = model
    drv._pv_in = pv_in

    await drv.read_telemetry()          # starts the idle count
    clock[0] += 14 * 60
    await drv.read_telemetry()
    assert not _standby_posts(session)
    clock[0] += 60
    await drv.read_telemetry()
    assert len(_standby_posts(session)) == (1 if fires else 0)


@pytest.mark.asyncio
async def test_new_setpoint_restarts_idle_count(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.time.monotonic", lambda: clock[0]
    )
    session = _session(get_data=_idle_report())
    drv = _driver(session=session)
    drv._model = "2400ac_plus"

    await drv.read_telemetry()
    clock[0] += 14 * 60
    await drv.apply_setpoint(-300, read_back=False)
    clock[0] += 60
    await drv.read_telemetry()          # stale idle echo: count restarts, no standby
    assert not _standby_posts(session)


# ---------------------------------------------------------------------------
# status LED refresh (firmware turns the LEDs off, report keeps lampSwitch=1)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize(("props", "fires"), [
    ({}, True),
    ({"lampSwitch": 0}, False),           # user turned them off
    ({"smartMode": 0}, False),            # full standby / #882 charge
    ({"gridOffMode": 1}, False),          # off-grid port on (#882)
])
async def test_lamp_refresh_every_20_min(monkeypatch, props, fires):
    clock = [1000.0]
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.time.monotonic", lambda: clock[0]
    )
    report = {**_REPORT, "properties": {
        **_REPORT["properties"], "lampSwitch": 1, "smartMode": 1, "gridOffMode": 2, **props,
    }}
    session = _session(get_data=report)
    drv = _driver(session=session)

    def lamp_posts():
        return [c for c in session.post.call_args_list
                if c.kwargs["json"]["properties"] == {"lampSwitch": 1, "smartMode": 1}]

    await drv.read_telemetry()          # first poll only starts the count
    clock[0] += 19 * 60
    await drv.read_telemetry()
    assert not lamp_posts()
    clock[0] += 60
    await drv.read_telemetry()
    assert len(lamp_posts()) == (1 if fires else 0)


# ---------------------------------------------------------------------------
# read-only battery: the driver's own writes stay off too
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False])
async def test_a_read_only_battery_gets_none_of_the_drivers_own_writes(monkeypatch, read_only):
    """Half an hour held idle with the LEDs on: both of the poll's writes are due."""
    clock = [1000.0]
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.zendure.time.monotonic", lambda: clock[0]
    )
    session = _session(get_data=_idle_report(lampSwitch=1))
    drv = _driver(session=session)
    drv._model = "2400ac_plus"
    drv.read_only = read_only

    assert await drv.connect()
    for _ in range(30):
        await drv.read_telemetry()
        clock[0] += 60
    await drv.close()

    assert bool(session.post.call_args_list) is (not read_only)
