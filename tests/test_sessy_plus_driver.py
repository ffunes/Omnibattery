"""Tests for the Sessy Plus local HTTP driver (local API V2)."""

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from custom_components.omnibattery.config_flow import (
    MarstekVenusConfigFlow,
    OptionsFlowHandler,
)
from custom_components.omnibattery.drivers.sessy import SessyLocalDriver
from custom_components.omnibattery.drivers.base import DriverContext
from custom_components.omnibattery.drivers.sessy_plus import (
    BINARY_SENSOR_DEFINITIONS,
    ENERGY_SENSOR_DEFINITIONS,
    SENSOR_DEFINITIONS,
    SessyPlusDriver,
    parse_energy_status,
    parse_power_status,
)
from custom_components.omnibattery.infra.coordinator import (
    MarstekVenusDataUpdateCoordinator,
)

# /api/v2/power/status as read from a Sessy Plus charging at 3 kW.
V2_STATUS = {
    "status": "ok",
    "sessy": {
        "state_of_charge": 4,
        "pack_voltage": 160463,
        "operating_state": {
            "initialising": False, "error": False, "standby": False, "empty": False,
            "full": False, "grid_directives_active": False, "battery_recovery": False,
            "battery_dead": False,
        },
        "total_power": -3013,
        "external_power": 0,
        "total_power_range_start": -6000,
        "total_power_range_end": 0,
        "total_setpoint_power": None,
        "override_setpoint": None,
        "inverters": [
            {"index": 0, "power": -1003, "current": -4286, "phase": 1, "actual_setpoint_power": -1000,
             "strategy_setpoint_power": -1000, "power_range_start": -2500, "power_range_end": 2500},
            {"index": 1, "power": -1005, "current": -4271, "phase": 2, "actual_setpoint_power": -1000,
             "strategy_setpoint_power": -1000, "power_range_start": -2500, "power_range_end": 2500},
            {"index": 2, "power": -1005, "current": -4201, "phase": 3, "actual_setpoint_power": -1000,
             "strategy_setpoint_power": -1000, "power_range_start": -2500, "power_range_end": 2500},
        ],
    },
    "grid": {"phase_voltage": [233234, 229440, 229801], "frequency": 50014},
    "solar": {"pv_power": [120, 0, 30], "pv_current": [0, 0, 0]},
}


class _Response:
    def __init__(self, status=200, data=None):
        self.status = status
        self._data = data if data is not None else {}

    async def json(self, content_type=None):
        return self._data

    async def read(self):
        return b"{}"


class _Context:
    def __init__(self, response): self.response = response
    async def __aenter__(self): return self.response
    async def __aexit__(self, *args): return False


def _session(*responses):
    session = MagicMock()
    session.closed = False
    session.get.side_effect = [_Context(_Response(status, data)) for status, data in responses]
    session.post.return_value = _Context(_Response(200))
    return session


def _with_setpoints(*values):
    status = copy.deepcopy(V2_STATUS)
    for inverter, value in zip(status["sessy"]["inverters"], values):
        inverter["actual_setpoint_power"] = value
    return status


def test_parse_maps_v2_status_to_omnibattery_keys_and_sign():
    parsed = parse_power_status(V2_STATUS)
    assert parsed["battery_soc"] == 4  # V2 reports percent, not a fraction
    assert parsed["battery_power"] == 3013  # Omnibattery positive = charging
    assert parsed["battery_voltage"] == 160463
    assert parsed["power_setpoint"] == -3000  # sum of the inverter setpoints
    assert parsed["pv_power"] == 150
    assert parsed["plus_power_range_start"] == -6000
    assert parsed["plus_power_range_end"] == 0
    assert parsed["plus_inverter1_power"] == -1003
    assert parsed["plus_inverter3_power"] == -1005
    assert parsed["plus_battery_full"] is False
    assert parsed["plus_error"] is False


def test_parse_prefers_total_setpoint_and_tolerates_missing_fields():
    assert parse_power_status({"sessy": {"total_setpoint_power": 500}})["power_setpoint"] == 500
    parsed = parse_power_status({"sessy": {}})
    assert all(value is None for value in parsed.values())
    assert parse_power_status({})["battery_power"] is None


@pytest.mark.asyncio
async def test_telemetry_reads_v2_status_and_skips_energy_endpoint():
    session = _session(
        (200, V2_STATUS),
        (200, {"wifi_sta": {"rssi": -58}}),
        (200, {"self": {"installed_firmware": {"version": "1.2.3"}}}),
    )
    snapshot = await SessyPlusDriver("plus.local", session=session).read_telemetry()

    urls = [call.args[0] for call in session.get.call_args_list]
    assert urls == [
        "http://plus.local/api/v2/power/status",
        "http://plus.local/api/v1/network/status",
        "http://plus.local/api/v1/ota/status",
    ]
    assert not any("energy" in url for url in urls)
    assert snapshot["battery_soc"] == 4
    assert snapshot["battery_power"] == 3013
    assert snapshot["plus_battery_empty"] is False
    assert snapshot["wifi_signal_strength"] == -58
    assert snapshot["software_version"] == "1.2.3"
    assert "total_charging_energy" not in snapshot


def test_capabilities_use_synthetic_energy_and_plus_envelope():
    caps = SessyPlusDriver("plus.local").capabilities
    assert caps.has_energy_counters is False
    assert caps.has_daily_energy_counters is False
    assert caps.has_nominal_capacity is False
    assert caps.cycles_from_discharge_only is True
    assert caps.max_charge_power_w == 6000
    assert caps.max_discharge_power_w == 6000

    clamped = SessyPlusDriver("plus.local", max_charge_power_w=9000, max_discharge_power_w=4000)
    assert clamped.capabilities.max_charge_power_w == 6000
    assert clamped.capabilities.max_discharge_power_w == 4000


def test_dongle_driver_is_unchanged():
    caps = SessyLocalDriver("sessy.local").capabilities
    assert caps.has_energy_counters is True
    assert caps.max_charge_power_w == 2200
    assert caps.max_discharge_power_w == 1700


@pytest.mark.asyncio
async def test_setpoint_selects_api_strategy_and_inverts_sign_above_dongle_limit():
    session = _session()
    result = await SessyPlusDriver("plus.local", session=session).apply_setpoint(4500, read_back=False)
    assert result.ok and result.net_power_w == 4500
    assert session.post.call_args_list[0].kwargs["json"] == {"strategy": "POWER_STRATEGY_API"}
    assert _sent(session) == [-1500, -1500, -1500]


def _sent(session):
    """Setpoints per inverter of the last command, in Sessy sign."""
    entries = session.post.call_args.kwargs["json"]["distributed"]
    assert [entry["inverter_index"] for entry in entries] == [0, 1, 2]
    return [entry["setpoint"] for entry in entries]


@pytest.mark.asyncio
@pytest.mark.parametrize("net_w, sent", [
    (1000, [-334, -333, -333]),
    (-740, [247, 247, 246]),  # small commands use all three inverters too
    (20000, [-2000, -2000, -2000]),
])
async def test_setpoint_is_split_evenly_over_the_inverters(net_w, sent):
    session = _session()
    result = await SessyPlusDriver("plus.local", session=session).apply_setpoint(net_w, read_back=False)
    assert result.ok and result.net_power_w == -sum(sent)
    assert _sent(session) == sent


@pytest.mark.asyncio
async def test_idle_is_sent_as_a_plain_total():
    session = _session()
    assert await SessyPlusDriver("plus.local", session=session).standby() is True
    assert session.post.call_args.kwargs["json"] == {"setpoint": 0}


@pytest.mark.asyncio
async def test_setpoint_confirms_against_sum_of_inverter_setpoints():
    session = _session((200, V2_STATUS))
    result = await SessyPlusDriver("plus.local", session=session).apply_setpoint(3000)
    assert result.confirmed is True
    assert result.battery_power_w == 3013
    assert session.get.call_args_list[0].args[0] == "http://plus.local/api/v2/power/status"


@pytest.mark.asyncio
async def test_setpoint_confirmation_tolerates_per_inverter_rounding():
    session = _session((200, _with_setpoints(-333, -333, -333)))
    result = await SessyPlusDriver("plus.local", session=session).apply_setpoint(1000)
    assert result.confirmed is True

    session = _session((200, _with_setpoints(0, 0, 0)))
    result = await SessyPlusDriver("plus.local", session=session).apply_setpoint(1000)
    assert result.ok is True and result.confirmed is False


def test_control_readback_uses_inverse_sessy_sign():
    driver = SessyPlusDriver("plus.local", session=MagicMock(closed=False))
    assert driver.net_power_from_data({"power_setpoint": -3000}) == 3000


def _probing(monkeypatch, *responses):
    """Answer the requests of every driver probe() creates, in order."""
    session = _session()
    session.get.side_effect = [
        response if isinstance(response, Exception) else _Context(_Response(*response))
        for response in responses
    ]
    monkeypatch.setattr(SessyLocalDriver, "_ensure_session", lambda self: session)
    return session


STRATEGY = (200, {"strategy": "POWER_STRATEGY_API"})
V1_STATUS = (200, {"sessy": {"state_of_charge": 0.5, "power": 0}})


async def _probe():
    return await SessyLocalDriver.probe("sessy.local", 80, "user", "pw")


@pytest.mark.asyncio
@pytest.mark.parametrize("serial", ["S0123456", "s0123456"])
async def test_probe_detects_a_plus_by_its_serial(monkeypatch, serial):
    session = _probing(monkeypatch, (200, {"self_serial": serial}), STRATEGY, (200, V2_STATUS), (404, None))
    assert await _probe() == "sessy_plus"
    urls = [call.args[0] for call in session.get.call_args_list]
    assert not any(url.endswith("/api/v1/power/status") for url in urls)


@pytest.mark.asyncio
@pytest.mark.parametrize("info", [(200, {"self_serial": "A0123456"}), (200, {}), (404, None)])
async def test_probe_takes_a_v1_answer_as_the_original_sessy(monkeypatch, info):
    session = _probing(monkeypatch, info, STRATEGY, V1_STATUS)
    assert await _probe() == "sessy"
    assert session.get.call_args_list[-1].args[0] == "http://sessy.local/api/v1/power/status"


@pytest.mark.asyncio
async def test_probe_rejects_another_device(monkeypatch):
    _probing(monkeypatch, (200, {"self_serial": "A0123456"}), STRATEGY, (404, None))
    assert await _probe() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [
    [asyncio.TimeoutError(), asyncio.TimeoutError()],
    [(500, None)],
    [(401, None)],
])
async def test_probe_does_not_guess_the_model_without_an_answer(monkeypatch, responses):
    """A Plus whose serial could not be read must not be added as the original."""
    session = _probing(monkeypatch, *responses, STRATEGY, V1_STATUS)
    assert await _probe() is None
    assert session.get.call_count == len(responses)


PLUS_CONFIG = {
    "name": "Sessy", "host": "plus.local", "port": 80, "brand": "sessy",
    "sessy_model": "sessy_plus", "username": "user", "password": "pw",
    "max_charge_power": 9000, "max_discharge_power": 5000, "max_soc": 100, "min_soc": 5,
}


def _from_config(config):
    return SessyLocalDriver.from_config(
        config, DriverContext(
            hass=None, name="Sessy", device_key="key", persist=None, stored=None,
            max_charge_power_w=6000, max_discharge_power_w=6000))


def test_the_stored_model_selects_the_driver_and_the_limits():
    original = {k: v for k, v in PLUS_CONFIG.items() if k != "sessy_model"}
    assert type(_from_config(PLUS_CONFIG)) is SessyPlusDriver
    assert type(_from_config(original)) is SessyLocalDriver
    assert type(_from_config({**original, "sessy_model": "sessy"})) is SessyLocalDriver
    assert SessyLocalDriver.SETUP.power_ceilings(PLUS_CONFIG) == (6000, 6000)
    assert SessyLocalDriver.SETUP.power_ceilings(original) == (2200, 1700)


@pytest.mark.parametrize("locale", ["strings", "ca", "de", "en", "es", "fr", "nl"])
def test_every_entity_has_a_translated_name(locale):
    base = Path(__file__).parents[1] / "custom_components" / "omnibattery"
    path = base / "strings.json" if locale == "strings" else base / "translations" / f"{locale}.json"
    names = json.loads(path.read_text(encoding="utf-8"))["entity"]
    for platform, definitions in (
        ("sensor", SENSOR_DEFINITIONS + ENERGY_SENSOR_DEFINITIONS),
        ("binary_sensor", BINARY_SENSOR_DEFINITIONS),
    ):
        for definition in definitions:
            name = names[platform][definition["key"]]["name"]
            if locale in ("strings", "en"):
                assert name == definition["name"]


def test_coordinator_builds_with_plus_envelope(monkeypatch):
    monkeypatch.setattr(DataUpdateCoordinator, "__init__", lambda *_args, **_kwargs: None)
    coordinator = MarstekVenusDataUpdateCoordinator(MagicMock(), PLUS_CONFIG, "sensor.grid_power")
    assert isinstance(coordinator.driver, SessyPlusDriver)
    assert coordinator.max_charge_power == 6000
    assert coordinator.max_discharge_power == 5000
    assert coordinator.battery_device_info["model"] == "Sessy Plus"


@pytest.mark.asyncio
async def test_limits_step_offers_the_plus_ceilings():
    flow = MarstekVenusConfigFlow()
    flow.config_data = {"num_batteries": 1}
    flow._current_battery_data = {"brand": "sessy", "sessy_model": "sessy_plus"}
    form = await flow.async_step_battery_limits()
    fields = {marker.schema: selector for marker, selector in form["data_schema"].schema.items()}
    assert "battery_capacity_kwh" in fields
    assert fields["max_charge_power"].config["max"] == 6000
    assert fields["max_discharge_power"].config["max"] == 6000


CONNECTION = {"name": "Sessy", "host": "10.0.0.2", "port": 80, CONF_USERNAME: "user", CONF_PASSWORD: "secret"}


async def _submit_connection(monkeypatch, model, stored=None):
    entry = SimpleNamespace(entry_id="test-entry", data={"batteries": [stored] if stored else []})
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda entry_id: entry if entry_id == entry.entry_id else None
        )
    )
    flow.handler = entry.entry_id
    await flow.async_step_battery_brand({"brand": "sessy"})
    monkeypatch.setattr(SessyLocalDriver, "probe", AsyncMock(return_value=model))
    flow.async_step_battery_limits = AsyncMock(return_value={"type": "form"})
    return flow, await flow.async_step_battery_connection_sessy(dict(CONNECTION))


@pytest.mark.asyncio
async def test_connection_step_stores_the_detected_model(monkeypatch):
    flow, _ = await _submit_connection(monkeypatch, "sessy_plus")
    assert flow._current_battery_data["brand"] == "sessy"
    assert flow._current_battery_data["sessy_model"] == "sessy_plus"

    flow, _ = await _submit_connection(monkeypatch, "sessy")
    assert "sessy_model" not in flow._current_battery_data

    # An original Sessy that replaces a Plus must not keep the stored model.
    flow, _ = await _submit_connection(monkeypatch, "sessy", stored=dict(PLUS_CONFIG))
    assert flow._current_battery_data["sessy_model"] == "sessy"

    flow, form = await _submit_connection(monkeypatch, None)
    assert form["errors"] == {"base": "cannot_connect"}


@pytest.mark.asyncio
async def test_a_new_address_must_have_the_same_model(monkeypatch):
    original = {k: v for k, v in PLUS_CONFIG.items() if k != "sessy_model"}
    reprobe = SessyLocalDriver.SETUP.reprobe
    for model, plus_ok, original_ok in (("sessy_plus", True, False), ("sessy", False, True), (None, False, False)):
        monkeypatch.setattr(SessyLocalDriver, "probe", AsyncMock(return_value=model))
        assert await reprobe(None, PLUS_CONFIG, "10.0.0.3") is plus_ok
        assert await reprobe(None, original, "10.0.0.3") is original_ok


# --------------------------------------------------------------------------- #
# Energy counters (/api/v2/energy/status, newer firmware)
# --------------------------------------------------------------------------- #

V2_ENERGY = {
    "status": "ok",
    "solar_energy": {
        "phase1": {"import_wh": 0, "export_wh": 6486},
        "phase2": {"import_wh": 0, "export_wh": 0},
        "phase3": {"import_wh": 0, "export_wh": 0},
    },
    "backup_energy": {f"phase{p}": {"import_wh": 0, "export_wh": 0} for p in (1, 2, 3)},
    "sessy_energy": {
        "inverter1": {"import_wh": 13053, "export_wh": 9333},
        "inverter2": {"import_wh": 8822, "export_wh": 8053},
        "inverter3": {"import_wh": 18246, "export_wh": 9922},
    },
}


def test_energy_status_sums_the_inverter_meters():
    parsed = parse_energy_status(V2_ENERGY)
    assert parsed["total_charging_energy"] == 13053 + 8822 + 18246
    assert parsed["total_discharging_energy"] == 9333 + 8053 + 9922
    assert parsed["inverter_2_charging_energy"] == 8822
    assert parsed["inverter_3_discharging_energy"] == 9922
    assert parsed["pv_energy_l1"] == 6486


def test_energy_total_is_left_out_when_an_inverter_is_missing():
    body = copy.deepcopy(V2_ENERGY)
    del body["sessy_energy"]["inverter2"]
    parsed = parse_energy_status(body)
    assert "total_charging_energy" not in parsed
    assert parsed["inverter_1_charging_energy"] == 13053


def _connecting_driver(energy_response):
    session = _session(
        (200, {"strategy": "POWER_STRATEGY_API"}),
        (200, V2_STATUS),
        energy_response,
    )
    return SessyPlusDriver("plus.local", session=session, username="u", password="p"), session


@pytest.mark.asyncio
async def test_connect_switches_to_firmware_energy_counters():
    driver, session = _connecting_driver((200, V2_ENERGY))
    assert driver.capabilities.has_energy_counters is False

    assert await driver.connect() is True

    assert driver.capabilities.has_energy_counters is True
    assert driver.capabilities.max_charge_power_w == 6000  # the rest is kept
    keys = {d["key"] for d in driver.sensor_definitions}
    assert {"total_charging_energy", "inverter_1_charging_energy", "pv_energy_l3"} <= keys
    assert any("total_charging_energy" in group.keys for group in driver.read_groups)

    session.get.side_effect = [_Context(_Response(200, V2_ENERGY))]
    snapshot = await driver.read_telemetry(["total_charging_energy", "total_discharging_energy"])
    assert snapshot == {"total_charging_energy": 40121, "total_discharging_energy": 27308}


@pytest.mark.asyncio
async def test_older_firmware_keeps_integrating_power():
    driver, _ = _connecting_driver((404, None))

    assert await driver.connect() is True

    assert driver.capabilities.has_energy_counters is False
    assert "total_charging_energy" not in {d["key"] for d in driver.sensor_definitions}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [(500, None), (200, {}), (200, {"sessy_energy": {}})])
async def test_an_unclear_energy_answer_fails_the_connection(answer):
    """Only a 404 means "no counters": falling back would make the totals jump."""
    driver, session = _connecting_driver(answer)
    assert await driver.connect() is False
    assert driver.connected is False

    session.get.side_effect = [
        _Context(_Response(*response)) for response in (STRATEGY, (200, V2_STATUS), (200, V2_ENERGY))
    ]
    assert await driver.connect() is True
    assert driver.capabilities.has_energy_counters is True


@pytest.mark.asyncio
async def test_an_energy_timeout_fails_the_connection():
    driver, session = _connecting_driver((200, V2_ENERGY))
    session.get.side_effect = [
        _Context(_Response(*STRATEGY)), _Context(_Response(200, V2_STATUS)),
        asyncio.TimeoutError(), asyncio.TimeoutError(),
    ]
    assert await driver.connect() is False


@pytest.mark.asyncio
async def test_a_reconnect_does_not_ask_for_the_counters_again():
    driver, session = _connecting_driver((404, None))
    assert await driver.connect() is True
    session.get.side_effect = [_Context(_Response(*STRATEGY)), _Context(_Response(200, V2_STATUS))]
    assert await driver.connect() is True
    assert driver.capabilities.has_energy_counters is False
