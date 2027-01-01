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
async def test_telemetry_reads_v2_status():
    session = _session(
        (200, V2_STATUS),
        (200, V2_ENERGY),
        (200, {"wifi_sta": {"rssi": -58}}),
        (200, {"self": {"installed_firmware": {"version": "1.2.3"}}}),
    )
    snapshot = await SessyPlusDriver("plus.local", session=session).read_telemetry()

    urls = [call.args[0] for call in session.get.call_args_list]
    assert urls == [
        "http://plus.local/api/v2/power/status",
        "http://plus.local/api/v2/energy/status",
        "http://plus.local/api/v1/network/status",
        "http://plus.local/api/v1/ota/status",
    ]
    assert snapshot["battery_soc"] == 4
    assert snapshot["battery_power"] == 3013
    assert snapshot["plus_battery_empty"] is False
    assert snapshot["wifi_signal_strength"] == -58
    assert snapshot["software_version"] == "1.2.3"
    assert snapshot["total_charging_energy"] == 40121


def test_capabilities_use_the_counters_and_the_plus_envelope():
    caps = SessyPlusDriver("plus.local").capabilities
    assert caps.has_energy_counters is True
    assert caps.actuator_latency_s == 3.0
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
    result = await _three_phase_driver(session).apply_setpoint(4500, read_back=False)
    assert result.ok and result.net_power_w == 4500
    assert session.post.call_args_list[0].kwargs["json"] == {"strategy": "POWER_STRATEGY_API"}
    assert _sent(session) == [-1500, -1500, -1500]


def _three_phase_driver(session):
    return SessyPlusDriver("plus.local", session=session, battery_phase=lambda: "three_phase")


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
    result = await _three_phase_driver(session).apply_setpoint(net_w, read_back=False)
    assert result.ok and result.net_power_w == -sum(sent)
    assert _sent(session) == sent


@pytest.mark.asyncio
async def test_only_a_three_phase_battery_gets_an_even_split():
    """Otherwise the firmware chooses; the phase can change while running."""
    stored = {}
    driver = _from_config(PLUS_CONFIG, stored=stored.get)
    driver._session = session = _session()
    for phase in (None, "unassigned", "l1"):
        stored["battery_phase"] = phase
        assert (await driver.apply_setpoint(-740, read_back=False)).ok
        assert session.post.call_args.kwargs["json"] == {"setpoint": 740}
    stored["battery_phase"] = "three_phase"
    assert (await driver.apply_setpoint(-740, read_back=False)).ok
    assert _sent(session) == [247, 247, 246]


@pytest.mark.asyncio
async def test_idle_is_sent_as_a_plain_total():
    session = _session()
    assert await _three_phase_driver(session).standby() is True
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


async def _probe(username="user"):
    return await SessyLocalDriver.probe("sessy.local", 80, username, "pw")


@pytest.mark.asyncio
@pytest.mark.parametrize("serial", ["S0123456", "s0123456"])
async def test_probe_detects_a_plus_by_its_serial(monkeypatch, serial):
    session = _probing(monkeypatch, (200, {"self_serial": serial}), STRATEGY, (200, V2_STATUS), (404, None))
    assert await _probe() == "sessy_plus"
    urls = [call.args[0] for call in session.get.call_args_list]
    assert not any(url.endswith("/api/v1/power/status") for url in urls)


@pytest.mark.asyncio
@pytest.mark.parametrize("info", [{}, {"self_serial": None}, {"self_serial": "unknown"}])
async def test_probe_uses_the_username_without_a_serial(monkeypatch, info):
    _probing(monkeypatch, (200, info), STRATEGY, (200, V2_STATUS), (404, None))
    assert await _probe("s0123456") == "sessy_plus"

    _probing(monkeypatch, (200, info), STRATEGY, V1_STATUS)
    assert await _probe("A0123456") == "sessy"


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


def _from_config(config, stored=None):
    return SessyLocalDriver.from_config(
        config, DriverContext(
            hass=None, name="Sessy", device_key="key", persist=None, stored=stored,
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


def _uses_counters(driver):
    keys = {d["key"] for d in driver.sensor_definitions}
    groups = [group for group in driver.read_groups if "total_charging_energy" in group.keys]
    used = driver.capabilities.has_energy_counters
    assert used is bool(groups) is ("total_charging_energy" in keys)
    assert used is ("inverter_1_charging_energy" in keys)
    return used


@pytest.mark.asyncio
async def test_the_counters_are_there_before_and_after_connecting():
    """A battery that is offline at startup must not publish calculated totals."""
    driver, session = _connecting_driver((200, V2_ENERGY))
    assert _uses_counters(driver)

    assert await driver.connect() is True
    assert _uses_counters(driver)

    session.get.side_effect = [_Context(_Response(200, V2_ENERGY))]
    snapshot = await driver.read_telemetry(["total_charging_energy", "total_discharging_energy"])
    assert snapshot == {"total_charging_energy": 40121, "total_discharging_energy": 27308}


@pytest.mark.asyncio
async def test_only_a_404_removes_the_counters():
    driver, _ = _connecting_driver((404, None))
    assert await driver.connect() is True
    assert not _uses_counters(driver)
    assert driver.capabilities.max_charge_power_w == 6000  # the rest is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [
    [(500, None)],
    [(200, {})],
    [asyncio.TimeoutError(), asyncio.TimeoutError()],
])
async def test_another_energy_failure_keeps_the_connection_and_the_counters(answers):
    driver, session = _connecting_driver((200, V2_ENERGY))
    session.get.side_effect = [
        answer if isinstance(answer, Exception) else _Context(_Response(*answer))
        for answer in (STRATEGY, (200, V2_STATUS), *answers)
    ]
    assert await driver.connect() is True
    assert driver.connected is True
    assert _uses_counters(driver)


@pytest.mark.asyncio
async def test_a_reconnect_asks_for_the_counters_until_they_answered():
    driver, session = _connecting_driver((500, None))
    assert await driver.connect() is True
    session.get.side_effect = [
        _Context(_Response(*response)) for response in (STRATEGY, (200, V2_STATUS), (404, None))
    ]
    assert await driver.connect() is True
    assert not _uses_counters(driver)
    session.get.side_effect = [_Context(_Response(*STRATEGY)), _Context(_Response(200, V2_STATUS))]
    assert await driver.connect() is True
    assert not _uses_counters(driver)


# --------------------------------------------------------------------------- #
# A sudden 0 % SOC
# --------------------------------------------------------------------------- #


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.sessy_plus.time.monotonic", lambda: now["t"])
    return now


def _ignored(driver, soc):
    return driver.untrusted_telemetry_keys({"battery_soc": soc, "battery_power": 0}) == {"battery_soc"}


def test_a_sudden_zero_soc_is_ignored_for_a_limited_time(clock):
    driver = SessyPlusDriver("plus.local")
    assert not _ignored(driver, 84)
    assert _ignored(driver, 0)
    clock["t"] += 59
    assert _ignored(driver, 0)
    # A read without the SOC does not end the wait.
    assert driver.untrusted_telemetry_keys({"software_version": "1"}) == frozenset()
    clock["t"] += 1
    assert not _ignored(driver, 0)  # it stays 0: a real one
    assert not _ignored(driver, 0)


def test_the_wait_starts_again_after_a_normal_soc(clock):
    driver = SessyPlusDriver("plus.local")
    assert not _ignored(driver, 27)
    assert _ignored(driver, 0)
    clock["t"] += 30
    assert not _ignored(driver, 27)
    clock["t"] += 3600
    assert _ignored(driver, 0)


def test_a_sudden_zero_soc_is_believed_when_the_battery_says_it_is_empty(clock):
    """A wrong SOC can drop from 92 % to a real 0 %; ``empty`` clears again within seconds."""
    driver = SessyPlusDriver("plus.local")
    assert not _ignored(driver, 92)
    assert _ignored(driver, 0)
    status = {"sessy": {"state_of_charge": 0, "operating_state": {"empty": True}}}
    assert driver.untrusted_telemetry_keys(parse_power_status(status)) == frozenset()
    assert not _ignored(driver, 0)


@pytest.mark.parametrize("previous", [None, 1, 5])
def test_an_expected_zero_soc_is_believed_at_once(clock, previous):
    """After a start without an earlier reading, or a battery that drains to 0 %."""
    driver = SessyPlusDriver("plus.local")
    if previous is not None:
        assert not _ignored(driver, previous)
    assert not _ignored(driver, 0)
