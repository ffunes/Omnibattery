"""Options flow for managed chargers (plan §8)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.core import StateMachine

from custom_components.omnibattery.chargers import flow as charger_flow
from custom_components.omnibattery.chargers.base import ChargerTelemetry
from custom_components.omnibattery.config_flow import OptionsFlowHandler
from tests.test_huawei_driver import _serialise

ROOT = Path(__file__).parents[1] / "custom_components" / "omnibattery"
_real_status_line = charger_flow._status_line  # the fixture below stands in for it


@pytest.fixture(autouse=True)
def _full_form(monkeypatch):
    """These tests cover the full form; the OCPP-only one turns it back on."""
    monkeypatch.setattr(charger_flow, "OCPP_ONLY", False)


class _FakeServer:
    """What the setup form uses of the OCPP server."""

    def __init__(self):
        self.port, self.error, self.seen, self._drivers, self.stopped = 9000, None, [], [], False

    def seen_unknown(self):
        return list(self.seen)

    async def async_stop(self):
        self.stopped = True


@pytest.fixture(autouse=True)
def ocpp(monkeypatch):
    """The entry's OCPP server, as the form starts it: no socket, no ocpp import."""
    server = _FakeServer()

    async def _get(hass, entry, port):
        server.port = port
        hass.data = {"omnibattery": {"_ocpp_servers": {entry.entry_id: server}}}
        return server

    async def _line(hass, entry, charger):
        return "STATUS"

    monkeypatch.setattr(charger_flow, "_ocpp_server", _get)
    monkeypatch.setattr(charger_flow, "_status_line", _line)
    return server

ENTITY_CHARGER = {
    "name": "Garage Wallbox",
    "backend": "entity",
    "current_entity": "number.wb_current",
    "power_sensor": "sensor.wb_power",
    "phases": "1",
    "min_current_a": 6,
    "max_current_a": 16,
    "safe_current_a": 6,
    "nominal_voltage_v": 230,
}


def _flow(data=None):
    entry = SimpleNamespace(entry_id="e1", data=data or {})
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_known_entry=lambda _id: entry),
        config=SimpleNamespace(api=SimpleNamespace(local_ip="192.168.1.10")),
    )
    flow.handler = entry.entry_id
    saved = []

    async def _save():
        saved.append(dict(flow.config_data))
        return {"type": "create_entry"}

    flow._save_and_finish = _save
    return flow, saved


async def _start(data=None, backend="entity"):
    """A flow past the backend step, as the user reaches charger_edit."""
    flow, saved = _flow(data)
    await flow.async_step_charger_backend({"backend": backend})
    return flow, saved


async def test_menu_lists_chargers():
    flow, _ = _flow()
    result = await flow.async_step_init()
    assert "chargers" in result["menu_options"]


async def test_no_charger_starts_with_the_backend():
    flow, _ = _flow()
    result = await flow.async_step_chargers()
    assert result["step_id"] == "charger_backend"


async def test_a_new_entity_charger_is_saved_from_its_own_screen():
    flow, saved = await _start()
    result = await flow.async_step_charger_edit({**ENTITY_CHARGER, "outside_grid_meter": True})
    assert result == {"type": "create_entry"}  # no further screen
    charger = saved[0]["chargers"][0]
    assert charger["charger_key"] == "garage_wallbox" and charger["outside_grid_meter"] is True
    assert charger["phases"] == 1 and charger["control_enabled"] is False
    assert charger["mode"] == "off" and charger["departures"] == {}
    assert charger["switch_entity"] is None


async def test_departure_times_are_set_from_the_menu_and_survive_an_edit():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "k", "departures": {"mon": "07:30:00"}}
    flow, saved = _flow({"chargers": [stored]})
    assert "charger_departures" in (await flow.async_step_chargers())["menu_options"]
    form = await flow.async_step_charger_departures()
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in form["data_schema"].schema}
    assert suggested["mon"] == "07:30:00" and suggested["tue"] is None
    await flow.async_step_charger_departures({"tue": "08:00:00"})
    assert saved[0]["chargers"] == [{**stored, "departures": {"tue": "08:00:00"}}]
    flow, saved = await _start({"chargers": [stored]})
    await flow.async_step_charger_edit(dict(ENTITY_CHARGER))
    assert saved[0]["chargers"][0]["departures"] == {"mon": "07:30:00"}


async def test_key_is_immutable_and_cleared_fields_are_dropped():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "garage_wallbox",
              "switch_entity": "switch.wb", "mode": "solar"}
    flow, saved = await _start({"chargers": [stored]})
    await flow.async_step_charger_edit({**ENTITY_CHARGER, "name": "Renamed"})
    charger = saved[0]["chargers"][0]
    assert charger["charger_key"] == "garage_wallbox"
    assert charger["name"] == "Renamed" and charger["switch_entity"] is None
    assert charger["mode"] == "solar"  # dashboard knobs survive an edit


async def test_validation_errors():
    flow, _ = await _start({"three_phase_enabled": True})
    result = await flow.async_step_charger_edit(
        {**ENTITY_CHARGER, "current_entity": None, "max_current_a": 5}  # under the 6 A minimum
    )
    assert result["errors"] == {
        "current_entity": "charger_current_entity_required",
        "max_current_a": "charger_limits_invalid",
        "phase": "battery_phase_required",
    }


async def test_ocpp_backend_needs_an_id():
    flow, _ = await _start(backend="ocpp16")
    keys = {str(k) for k in (await flow.async_step_charger_edit())["data_schema"].schema}
    assert "charge_point_id" in keys and not keys & charger_flow.ENTITY_FIELDS
    data = {k: v for k, v in ENTITY_CHARGER.items() if k not in ("current_entity", "power_sensor")}
    result = await flow.async_step_charger_edit({**data, "backend": "ocpp16"})
    assert result["errors"] == {"charge_point_id": "charger_id_required"}
    result = await flow.async_step_charger_edit({**data, "backend": "ocpp16", "charge_point_id": "WB1"})
    assert result == {"type": "create_entry"}


def _keys(form):
    return {str(k) for k in form["data_schema"].schema}


def _id_field(form):
    key = next(k for k in form["data_schema"].schema if str(k) == "charge_point_id")
    return (key.description or {}).get("suggested_value"), form["data_schema"].schema[key]


async def test_a_new_ocpp_charger_is_offered_the_id_that_called(ocpp):
    flow, saved = _flow()
    menu = await flow.async_step_charger_backend({"backend": "ocpp16"})
    assert menu["step_id"] == "charger_ocpp" and menu["menu_options"] == ["charger_ocpp", "charger_edit"]
    assert menu["description_placeholders"] == {"url": "ws://192.168.1.10:9000/", "seen": "—"}
    ocpp.seen = ["TRYDAN-1", "OLD"]
    again = await flow.async_step_charger_ocpp()  # "Look again"
    assert again["description_placeholders"]["seen"] == "TRYDAN-1, OLD"
    suggested, selector = _id_field(await flow.async_step_charger_edit())  # "Continue"
    assert suggested == "TRYDAN-1"  # the latest caller, already filled in
    assert selector.config["options"] == ["TRYDAN-1", "OLD"] and selector.config["custom_value"] is True
    await flow.async_step_charger_edit(
        {"name": "Trydan", "charge_point_id": "TRYDAN-1", "phases": "1", "max_current_a": 16})
    assert saved[0]["chargers"][0]["charge_point_id"] == "TRYDAN-1"
    flow.async_remove()  # saved: the server stays up for the reload to put the charger on it
    assert ocpp.stopped is False


async def test_nobody_called_and_the_id_is_typed_by_hand(ocpp):
    flow, _ = _flow()
    await flow.async_step_charger_backend({"backend": "ocpp16"})
    suggested, selector = _id_field(await flow.async_step_charger_edit())
    assert suggested is None and selector is str


async def test_an_abandoned_ocpp_setup_stops_the_server_it_started(ocpp):
    flow, _ = _flow()
    tasks = []
    flow.hass.async_create_task = tasks.append
    await flow.async_step_charger_backend({"backend": "ocpp16"})
    flow.async_remove()
    await tasks.pop()
    assert ocpp.stopped
    ocpp._drivers = [object()]  # a charger is on it: somebody else's, left alone
    flow.async_remove()
    assert not tasks


async def test_with_the_port_taken_the_form_says_so_and_asks_for_the_id(ocpp):
    ocpp.error = "address in use"
    flow, _ = _flow()
    form = await flow.async_step_charger_backend({"backend": "ocpp16"})
    assert form["step_id"] == "charger_edit" and form["errors"] == {"base": "ocpp_port_busy"}
    result = await flow.async_step_charger_edit({**ENTITY_CHARGER, "charge_point_id": ""})
    assert result["errors"] == {"charge_point_id": "charger_id_required"}  # said once, not for ever


async def test_an_ocpp_charger_already_set_up_skips_the_connect_screen_and_sees_who_is_refused(ocpp):
    stored = {"backend": "ocpp16", "charger_key": "k", "name": "WB", "charge_point_id": "WB1",
              "phases": 1, "max_current_a": 16}
    flow, _ = _flow({"chargers": [stored]})
    flow.hass.data = {"omnibattery": {"_ocpp_servers": {"e1": ocpp}}}
    ocpp.seen = ["WB2"]  # the id the charger really sends: the typed one was wrong
    form = await flow.async_step_charger_backend({"backend": "ocpp16"})
    assert form["step_id"] == "charger_edit"
    suggested, selector = _id_field(form)
    assert suggested == "WB1" and selector.config["options"] == ["WB2"]


async def test_the_main_form_leaves_out_what_almost_nobody_changes():
    advanced = {"min_current_a", "safe_current_a", "nominal_voltage_v", "latency_s", "connector_id", "ocpp_port"}
    for backend in ("entity", "ocpp16"):
        flow, _ = await _start(backend=backend)
        assert not (advanced | {"phase"}) & _keys(await flow.async_step_charger_edit())
        flow, _ = await _start({"three_phase_enabled": True}, backend)
        assert "phase" in _keys(await flow.async_step_charger_edit())


async def test_the_phase_can_be_set_before_the_protection_is_switched_on():
    # Its switch asks for nothing: with no phase stored, no limit holds the car.
    flow, saved = await _start({"three_phase_enabled": False, "phase_2_current_sensor": "sensor.l2"})
    assert "phase" in _keys(await flow.async_step_charger_edit())
    await flow.async_step_charger_edit(dict(ENTITY_CHARGER))  # still optional
    flow, saved = await _start({"phase_2_current_sensor": "sensor.l2"})
    await flow.async_step_charger_edit({**ENTITY_CHARGER, "phase": "l2"})
    assert saved[0]["chargers"][0]["phase"] == "l2"


async def test_a_new_charger_takes_its_minimum_from_the_entity_and_a_safe_current_inside():
    form = {k: v for k, v in ENTITY_CHARGER.items()
            if k not in ("min_current_a", "safe_current_a", "nominal_voltage_v")}
    for low, expected in ((0, 6), (8, 8)):
        flow, saved = await _start()
        number = SimpleNamespace(state="16", attributes={"min": low, "max": 32})
        flow.hass.states = SimpleNamespace(get=lambda _e, number=number: number)
        await flow.async_step_charger_edit({**form, "switch_entity": "switch.wb"})
        charger = saved[0]["chargers"][0]
        assert (charger["min_current_a"], charger["safe_current_a"]) == (expected, expected)


async def test_editing_the_charger_keeps_its_advanced_values_and_phase():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "k", "phase": "l2", "safe_current_a": 13.0,
              "min_current_a": 7.0, "nominal_voltage_v": 240.0, "latency_s": 25.0, "connector_id": 2,
              "ocpp_port": 9100}
    form = {k: v for k, v in ENTITY_CHARGER.items() if k not in ("safe_current_a", "nominal_voltage_v")}
    for high, safe in ((16, 13.0), (10, 10.0)):  # a lower maximum brings the safe current down
        flow, saved = await _start({"chargers": [stored]})
        await flow.async_step_charger_edit({**form, "max_current_a": high})
        charger = saved[0]["chargers"][0]
        assert charger["safe_current_a"] == safe
        for key in ("phase", "min_current_a", "nominal_voltage_v", "latency_s", "connector_id", "ocpp_port"):
            assert charger[key] == stored[key], key


async def test_advanced_settings_save_over_the_charger():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "k", "mode": "solar", "vehicles": [{"name": "Tesla"}]}
    flow, saved = _flow({"chargers": [stored]})
    assert "charger_advanced" in (await flow.async_step_chargers())["menu_options"]
    form = await flow.async_step_charger_advanced()
    assert _keys(form) == {"min_current_a", "safe_current_a", "nominal_voltage_v", "latency_s"}
    with pytest.raises(vol.Invalid):  # above the charger's maximum
        form["data_schema"]({"safe_current_a": 20})
    await flow.async_step_charger_advanced(form["data_schema"]({"latency_s": 30}))
    assert saved[0]["chargers"] == [{**stored, "latency_s": 30}]
    # A minimum above the safe current takes it along; one above the maximum is refused.
    await flow.async_step_charger_advanced(form["data_schema"]({"min_current_a": 10}))
    charger = saved[1]["chargers"][0]
    assert (charger["min_current_a"], charger["safe_current_a"]) == (10, 10)
    result = await flow.async_step_charger_advanced(form["data_schema"]({"min_current_a": 20}))
    assert result["errors"] == {"min_current_a": "charger_limits_invalid"} and len(saved) == 2


async def test_advanced_settings_of_an_ocpp_charger_have_its_connector_and_port():
    # Stored by an older version, without the hidden fields.
    flow, saved = _flow({"chargers": [{"backend": "ocpp16", "charger_key": "k", "charge_point_id": "WB1"}]})
    form = await flow.async_step_charger_advanced()
    assert len(_serialise(form["data_schema"])) == 6
    await flow.async_step_charger_advanced(form["data_schema"]({"ocpp_port": 9100}))
    charger = saved[0]["chargers"][0]
    assert charger["ocpp_port"] == 9100 and charger["connector_id"] == 1
    assert charger["safe_current_a"] == 6 and charger["charge_point_id"] == "WB1"


async def test_limits_start_from_what_the_charger_accepts():
    for low, high, expected in ((6, 32, (6, 32)), (0, 13, (6, 13)), (8, 10, (8, 10)),
                                (0, 100, (6, 16)), (0, 0, (6, 16)), (40, 80, (6, 16))):
        flow, saved = await _start()
        number = SimpleNamespace(state="16", attributes={"min": low, "max": high})
        flow.hass.states = SimpleNamespace(get=lambda _e, number=number: number)
        flow._charger_detected = {"current_entity": "number.wb_current"}
        fields = {str(k): k for k in (await flow.async_step_charger_edit())["data_schema"].schema}
        assert "min_current_a" not in fields and fields["max_current_a"].default() == expected[1]
        # The minimum is not asked: it is stored from the same entity.
        await flow.async_step_charger_edit(
            {**ENTITY_CHARGER, "max_current_a": expected[1], "switch_entity": "switch.wb"})
        assert saved[0]["chargers"][0]["min_current_a"] == expected[0]


async def test_the_limits_already_saved_win_over_the_entity():
    flow, saved = await _start({"chargers": [{**ENTITY_CHARGER, "min_current_a": 7, "charger_key": "k"}]})
    number = SimpleNamespace(state="16", attributes={"min": 0, "max": 40})
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    flow._charger_detected = {"current_entity": "number.other"}
    fields = {str(k): k for k in (await flow.async_step_charger_edit())["data_schema"].schema}
    assert fields["max_current_a"].default() == 16
    await flow.async_step_charger_edit({**ENTITY_CHARGER, "current_entity": "number.other"})
    assert saved[0]["chargers"][0]["min_current_a"] == 7


async def test_the_form_opens_with_no_entity_to_read_the_limits_from():
    for backend in ("entity", "ocpp16"):
        flow, _ = _flow()
        # Home Assistant's own state machine: get(None) raises.
        flow.hass.states = StateMachine(SimpleNamespace(), asyncio.get_running_loop())
        form = await flow.async_step_charger_backend({"backend": backend})
        if backend == "ocpp16":  # past the screen with the server's address
            form = await flow.async_step_charger_edit()
        fields = {str(k): k for k in form["data_schema"].schema}
        assert fields["max_current_a"].default() == 16


@pytest.mark.parametrize("path", [
    ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))], ids=lambda p: p.stem)
async def test_every_field_of_the_setup_has_its_label_and_help(path):
    steps = json.loads(path.read_text(encoding="utf-8"))["options"]["step"]
    shown = {"charger_edit": set(), "charger_advanced": set()}
    for backend in ("entity", "ocpp16"):
        flow, _ = await _start({"three_phase_enabled": True}, backend)
        shown["charger_edit"] |= _keys(await flow.async_step_charger_edit())
        flow, _ = _flow({"chargers": [{"backend": backend}]})
        shown["charger_advanced"] |= _keys(await flow.async_step_charger_advanced())
        shown["charger_backend"] = _keys(await flow.async_step_charger_backend())
    for step, fields in shown.items():
        assert set(steps[step]["data"]) == set(steps[step]["data_description"]) == fields, step
    assert set((await flow.async_step_chargers())["menu_options"]) == set(steps["chargers"]["menu_options"])
    assert "{charger}" in steps["chargers"]["description"]
    assert (await flow.async_step_chargers())["description_placeholders"] == {"charger": "STATUS"}
    connect = steps["charger_ocpp"]
    assert set(connect["menu_options"]) == {"charger_ocpp", "charger_edit"}
    assert "{url}" in connect["description"] and "{seen}" in connect["description"]


async def test_slots_add_reject_overlap_and_clear():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "k", "time_slots": []}
    flow, saved = _flow({"chargers": [stored]})
    night = {"days": ["mon"], "start": "23:00:00", "end": "06:00:00", "mode": "fast"}
    await flow.async_step_charger_slots(night)
    slots = saved[-1]["chargers"][0]["time_slots"]
    assert len(slots) == 1 and slots[0]["mode"] == "fast"

    flow, saved = _flow({"chargers": [{**stored, "time_slots": slots}]})
    result = await flow.async_step_charger_slots(
        {"days": ["tue"], "start": "05:00:00", "end": "07:00:00", "mode": "solar"}
    )
    assert result["errors"] == {"base": "overlapping_slots"}
    await flow.async_step_charger_slots({**night, "clear_slots": True})
    assert saved[-1]["chargers"][0]["time_slots"] == []


async def test_remove_charger():
    flow, saved = _flow({"chargers": [{**ENTITY_CHARGER, "charger_key": "k"}]})
    await flow.async_step_charger_remove({"confirm": True})
    assert saved[-1]["chargers"] == []


async def test_ocpp_only_form_hides_the_rest_and_keeps_stored_values(monkeypatch):
    monkeypatch.setattr(charger_flow, "OCPP_ONLY", True)
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "k", "soc_sensor": "sensor.car_soc",
              "departures": {"mon": "07:30:00"}, "latency_s": 25.0, "connector_id": 2}
    flow, saved = _flow({"chargers": [stored]})
    assert "charger_slots" not in (await flow.async_step_chargers())["menu_options"]
    form = await flow.async_step_charger_edit()
    assert {str(k) for k in form["data_schema"].schema} == charger_flow.OCPP_FIELDS - {"phase"}
    result = await flow.async_step_charger_edit({
        "name": "Trydan", "charge_point_id": "7V9980", "phases": "3", "max_current_a": 32,
    })
    assert result == {"type": "create_entry"}
    charger = saved[0]["chargers"][0]
    assert charger["backend"] == "ocpp16" and charger["charge_point_id"] == "7V9980"
    assert charger["soc_sensor"] == "sensor.car_soc" and charger["latency_s"] == 25.0
    assert charger["departures"] == {"mon": "07:30:00"} and charger["connector_id"] == 2


async def test_entity_backend_that_cannot_pause_needs_a_switch():
    flow, _ = await _start()
    number = SimpleNamespace(state="16", attributes={"min": 6})
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    result = await flow.async_step_charger_edit(dict(ENTITY_CHARGER))
    assert result["errors"] == {"switch_entity": "charger_needs_switch"}
    result = await flow.async_step_charger_edit({**ENTITY_CHARGER, "switch_entity": "switch.wb"})
    assert result == {"type": "create_entry"}
    number.attributes["min"] = 0
    flow, _ = await _start()
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    assert await flow.async_step_charger_edit(dict(ENTITY_CHARGER)) == {"type": "create_entry"}


def _states(**entities):
    """A state machine holding ``entity_id=(state, unit)``."""
    table = {
        entity_id: SimpleNamespace(state=state, attributes={"unit_of_measurement": unit} if unit else {})
        for entity_id, (state, unit) in entities.items()
    }
    return SimpleNamespace(get=table.get)


async def test_an_entity_in_the_wrong_unit_is_refused_field_by_field():
    form = {**ENTITY_CHARGER, "current_sensor": "sensor.amps", "session_energy_sensor": "sensor.kwh"}
    flow, saved = await _start()
    flow.hass.states = _states(**{
        "number.wb_current": ("16", "%"), "sensor.wb_power": ("1.2", "MW"),
        "sensor.amps": ("6000", "mA"), "sensor.kwh": ("3", "km"),
    })
    result = await flow.async_step_charger_edit(form)
    assert result["errors"] == dict.fromkeys(
        ("current_entity", "power_sensor", "current_sensor", "session_energy_sensor"), "charger_wrong_unit")
    # What the driver reads: W, kW, A, Wh, kWh. A number with no unit (Wallbox) is taken as it is.
    flow.hass.states = _states(**{
        "number.wb_current": ("16", None), "sensor.wb_power": ("1.2", "kW"),
        "sensor.amps": ("6", "A"), "sensor.kwh": ("300", "Wh"),
    })
    assert await flow.async_step_charger_edit(form) == {"type": "create_entry"}


async def test_a_new_charger_that_gives_no_reading_is_not_saved_but_a_stored_one_is():
    silent = _states(**{"number.wb_current": ("unavailable", "A")})  # and no power sensor at all
    flow, saved = await _start()
    flow.hass.states = silent
    result = await flow.async_step_charger_edit(dict(ENTITY_CHARGER))
    assert result["errors"] == {"current_entity": "charger_no_value", "power_sensor": "charger_no_value"}
    # Already set up: its settings can be changed with the charger switched off.
    flow, saved = await _start({"chargers": [{**ENTITY_CHARGER, "charger_key": "k"}]})
    flow.hass.states = silent
    assert await flow.async_step_charger_edit(dict(ENTITY_CHARGER)) == {"type": "create_entry"}


async def test_the_menu_says_what_the_charger_is_doing(monkeypatch):
    async def _labels(hass, language, category, integrations):
        assert (language, category, integrations) == ("es", "entity", {"omnibattery"})
        return {"component.omnibattery.entity.sensor.charger_status.state.charging": "Cargando"}

    monkeypatch.setattr(charger_flow, "async_get_translations", _labels)
    tel = ChargerTelemetry(status="charging", power_w=1380.4)
    manager = SimpleNamespace(telemetry=lambda key: tel if key == "k" else None)
    station = SimpleNamespace(boot={"vendor": "V2C", "model": "Trydan", "firmware": "2.5"})
    hass = SimpleNamespace(config=SimpleNamespace(language="es"), data={"omnibattery": {
        "e1": {"controller": SimpleNamespace(_ev_charging_mgr=manager)},
        "_ocpp_servers": {"e1": SimpleNamespace(_states={"7V": station})},
    }})
    entry = SimpleNamespace(entry_id="e1")
    line = await _real_status_line(hass, entry, {"charger_key": "k", "name": "Garaje", "charge_point_id": "7V"})
    assert line == "**Garaje** (V2C Trydan): Cargando · 1380 W"
    hass.data = {}  # nothing running for it yet: its bare state, and no power
    assert await _real_status_line(hass, entry, {"charger_key": "k"}) == "**k**: unavailable"


# The enabled entities of a real V2C Trydan device (HA 2026.10, Spanish UI).
TRYDAN = [
    ("binary_sensor.evse_conectado", "connected", "Conectado", {"device_class": "plug"}),
    ("binary_sensor.evse_cargando", None, "Cargando", {}),
    ("binary_sensor.evse_listo", "ready", "Listo", {}),
    # Not a V2C entity: a cloud link must never be read as the car's plug.
    ("binary_sensor.evse_cloud", "connected", "Cloud connected", {"device_class": "connectivity"}),
    ("number.evse_intensidad", "intensity", "Intensidad", {"unit_of_measurement": "A", "device_class": "current"}),
    ("number.evse_intensidad_minima", "min_intensity", "Intensidad mínima", {"unit_of_measurement": "A", "device_class": "current"}),
    ("number.evse_intensidad_maxima", "max_intensity", "Intensidad máxima", {"unit_of_measurement": "A", "device_class": "current"}),
    ("sensor.evse_potencia_de_carga", "charge_power", "Potencia de carga", {"unit_of_measurement": "W", "device_class": "power"}),
    ("sensor.evse_energia_de_carga", "charge_energy", "Energía de carga", {"unit_of_measurement": "kWh", "device_class": "energy"}),
    ("sensor.evse_tiempo_de_carga", "charge_time", "Tiempo de carga", {"unit_of_measurement": "s", "device_class": "duration"}),
    ("sensor.evse_energia_de_la_casa", "house_power", "Energía de la casa", {"unit_of_measurement": "W", "device_class": "power"}),
    ("sensor.evse_energia_fotovoltaica", "fv_power", "Energía fotovoltaica", {"unit_of_measurement": "W", "device_class": "power"}),
    ("switch.evse_pausar_sesion", "paused", "Pausar sesión", {}),
    ("switch.evse_bloquear_evse", "locked", "Bloquear EVSE", {}),
    ("switch.evse_temporizador", "timer", "Temporizador de punto de recarga", {}),
    ("switch.evse_modulacion_dinamica", "dynamic", "Modulación de intensidad dinámica", {}),
    ("switch.evse_pausar_modulacion", "pause_dynamic", "Pausar la modulación de control dinámico", {}),
    ("select.evse_modo_de_carga", "charge_mode", "Modo de carga", {}),
]


def _device(rows, platform=None):
    entries = [
        SimpleNamespace(entity_id=e, translation_key=k, original_name=n, platform=platform,
                        unique_id=None, disabled_by=None)
        for e, k, n, _ in rows
    ]
    states = {e: SimpleNamespace(state="16", attributes=a) for e, _, _, a in rows}
    return entries, states


def test_detects_the_trydan_entities():
    entries, states = _device(TRYDAN)
    assert charger_flow.detect_charger_entities(entries, states) == {
        "current_entity": "number.evse_intensidad",
        "power_sensor": "sensor.evse_potencia_de_carga",
        "switch_entity": None,  # only pause (on = paused), lock and timer switches
        "status_sensor": "binary_sensor.evse_conectado",
        "current_sensor": None,
        "session_energy_sensor": "sensor.evse_energia_de_carga",
    }


def _trydan_by_integration():
    entries, states = _device(TRYDAN, "v2c")
    next(e for e in entries if e.entity_id == "binary_sensor.evse_cloud").platform = "other"
    return entries, states


def test_a_known_integration_is_read_by_its_keys_not_by_words():
    entries, states = _trydan_by_integration()
    assert charger_flow.detect_charger_entities(entries, states) == {
        "current_entity": "number.evse_intensidad",  # not its minimum or maximum
        "power_sensor": "sensor.evse_potencia_de_carga",
        "switch_entity": "switch.evse_pausar_sesion", "switch_inverted": True,  # on = paused
        "status_sensor": "binary_sensor.evse_conectado",  # the cloud link is not V2C's
        "current_sensor": None,
        "session_energy_sensor": "sensor.evse_energia_de_carga",
        "integration": "v2c",
    }


def _registry(platform, *rows):
    """Registry entries ``(entity_id, translation_key, unique_id[, disabled_by])`` of one integration."""
    return [
        SimpleNamespace(entity_id=row[0], translation_key=row[1], unique_id=row[2], platform=platform,
                        original_name=None, disabled_by=row[3] if len(row) > 3 else None)
        for row in rows
    ]


@pytest.mark.parametrize("entries,expected", [
    # Zaptec (D#1136): the charger's own maximum, never the installation's or the minimum.
    (_registry(
        "zaptec",
        ("number.go_max_stroom", "charger_max_current", "abc-1_charger_max_current"),
        ("number.go_min_stroom", "charger_min_current", "abc-1_charger_min_current"),
        ("number.huis_beschikbare_stroom", "available_current", "inst-9_available_current"),
        ("sensor.go_toegewezen_stroom", "allocated_charge_current", "abc-1_allocated_charge_current"),
        ("sensor.go_vermogen", "total_charge_power", "abc-1_total_charge_power"),
        ("sensor.go_sessie", "total_charge_power_session", "abc-1_total_charge_power_session"),
        ("sensor.go_modus", "charger_operation_mode", "abc-1_charger_operation_mode"),
        ("switch.go_laden", "charger_operation_mode", "abc-1_charger_operation_mode"),
     ), {"current_entity": "number.go_max_stroom", "power_sensor": "sensor.go_vermogen",
         "switch_entity": "switch.go_laden", "status_sensor": "sensor.go_modus", "current_sensor": None,
         "session_energy_sensor": "sensor.go_sessie", "switch_inverted": False, "integration": "zaptec"}),
    # Wallbox: its status is left out on purpose.
    (_registry(
        "wallbox",
        ("number.wb_max", "maximum_charging_current", "max_charging_current-123"),
        ("sensor.wb_power", "charging_power", "charging_power-123"),
        ("sensor.wb_status", "status_description", "status_description-123"),
        ("sensor.wb_added", "added_energy", "added_energy-123"),
        ("switch.wb_pause", "pause_resume", "paused-123"),
     ), {"current_entity": "number.wb_max", "power_sensor": "sensor.wb_power",
         "switch_entity": "switch.wb_pause", "status_sensor": None, "current_sensor": None,
         "session_energy_sensor": "sensor.wb_added", "switch_inverted": False, "integration": "wallbox"}),
    # Peblar: the power has no translation key, and its current sensor is disabled.
    (_registry(
        "peblar",
        ("number.p_limit", "charge_current_limit", "SN1_charge_current_limit"),
        ("sensor.p_power", None, "SN1_power_total"),
        ("sensor.p_power_l1", "power_phase_1", "SN1_power_phase_1"),
        ("sensor.p_state", "cp_state", "SN1_cp_state"),
        ("sensor.p_current", None, "SN1_current_total", "integration"),
        ("sensor.p_session", "energy_session", "SN1_energy_session"),
        ("sensor.p_lifetime", "energy_total", "SN1_energy_total"),
        ("switch.p_charge", "charge", "SN1_charge"),
     ), {"current_entity": "number.p_limit", "power_sensor": "sensor.p_power",
         "switch_entity": "switch.p_charge", "status_sensor": "sensor.p_state", "current_sensor": None,
         "session_energy_sensor": "sensor.p_session", "switch_inverted": False, "integration": "peblar"}),
    # Alfen: no translation keys on the number and the power, and no switch (0 A pauses).
    (_registry(
        "alfen_wallbox",
        ("number.a_socket", None, "ID7_main_normal_max_current_socket_1"),
        ("number.a_station", None, "ID7_max_station_current"),
        ("sensor.a_power", None, "ID7-active_power_total_socket_1"),
        ("sensor.a_status", None, "ID7-status_socket_1"),
        ("sensor.a_session", "session_energy", "ID7-session_energy"),
     ), {"current_entity": "number.a_socket", "power_sensor": "sensor.a_power", "switch_entity": None,
         "status_sensor": "sensor.a_status", "current_sensor": None,
         "session_energy_sensor": "sensor.a_session", "switch_inverted": False,
         "integration": "alfen_wallbox"}),
], ids=["zaptec", "wallbox", "peblar", "alfen"])
def test_each_known_integration_gets_the_entity_of_every_role(entries, expected):
    assert charger_flow.detect_charger_entities(entries, {}) == expected


def test_a_known_integration_with_the_wrong_device_guesses_nothing():
    # Zaptec's installation device: the word match used to offer one of its settings.
    entries = _registry(
        "zaptec",
        ("number.huis_beschikbare_stroom", "available_current", "inst-9_available_current"),
        ("number.huis_3_naar_1_fase", "three_to_one_phase_switch_current", "inst-9_three_to_one_phase_switch_current"),
    )
    found = charger_flow.detect_charger_entities(entries, {})
    assert found["current_entity"] is None and found["power_sensor"] is None


async def _trydan_flow(monkeypatch, data=None):
    entries, states = _trydan_by_integration()
    monkeypatch.setattr(charger_flow.er, "async_get", lambda _hass: "registry")
    monkeypatch.setattr(charger_flow.er, "async_entries_for_device", lambda _reg, _dev: entries)
    flow, saved = _flow(data)
    flow.hass.states = states
    return flow, saved, await flow.async_step_charger_backend({"backend": "entity", "device_id": "trydan"})


TRYDAN_FORM = {
    "name": "Trydan", "phases": "1", "max_current_a": 16,
    "current_entity": "number.evse_intensidad", "power_sensor": "sensor.evse_potencia_de_carga",
    "switch_entity": "switch.evse_pausar_sesion",
}


async def test_the_pause_switch_of_a_known_integration_is_stored_as_one(monkeypatch):
    flow, saved, form = await _trydan_flow(monkeypatch)
    assert charger_flow.ENTITY_FIELDS <= _keys(form)  # not checked on a real charger: still shown
    await flow.async_step_charger_edit(dict(TRYDAN_FORM))
    assert saved[0]["chargers"][0]["switch_inverted"] is True
    # Another switch is an ordinary one: on = charging.
    flow, saved, _ = await _trydan_flow(monkeypatch)
    await flow.async_step_charger_edit({**TRYDAN_FORM, "switch_entity": "switch.evse_bloquear_evse"})
    assert saved[0]["chargers"][0]["switch_inverted"] is False
    # A later edit with no device picked keeps what is known of the stored switch.
    stored = {**TRYDAN_FORM, "phases": 1, "charger_key": "trydan", "switch_inverted": True, "backend": "entity"}
    flow, saved = await _start({"chargers": [stored]})
    await flow.async_step_charger_edit(dict(TRYDAN_FORM))
    assert saved[0]["chargers"][0]["switch_inverted"] is True


async def test_an_integration_checked_on_a_real_charger_skips_the_entity_fields(monkeypatch):
    monkeypatch.setattr(charger_flow, "_VERIFIED", frozenset({"v2c"}))
    flow, saved, form = await _trydan_flow(monkeypatch)
    assert _keys(form) == {"name", "phases", "max_current_a", "outside_grid_meter"}
    await flow.async_step_charger_edit({"name": "Trydan", "phases": "1", "max_current_a": 16})
    charger = saved[0]["chargers"][0]
    assert {k: charger[k] for k in TRYDAN_FORM if "_entity" in k or "_sensor" in k} == {
        k: v for k, v in TRYDAN_FORM.items() if "_entity" in k or "_sensor" in k}
    assert charger["status_sensor"] == "binary_sensor.evse_conectado" and charger["switch_inverted"] is True
    # Editing it later shows them, as for any charger.
    flow, _ = await _start({"chargers": [charger]})
    assert charger_flow.ENTITY_FIELDS <= _keys(await flow.async_step_charger_edit())


async def test_a_hidden_entity_that_fails_the_check_is_shown_to_be_fixed(monkeypatch):
    monkeypatch.setattr(charger_flow, "_VERIFIED", frozenset({"v2c"}))
    flow, saved, _ = await _trydan_flow(monkeypatch)
    flow.hass.states["sensor.evse_potencia_de_carga"].state = "unavailable"
    retry = await flow.async_step_charger_edit({"name": "Trydan", "phases": "1", "max_current_a": 16})
    assert retry["errors"] == {"power_sensor": "charger_no_value"} and not saved
    fields = {str(k): k for k in retry["data_schema"].schema}
    assert fields["power_sensor"].description == {"suggested_value": "sensor.evse_potencia_de_carga"}


def test_detection_leaves_a_tie_empty():
    entries, states = _device([
        ("sensor.a", None, "Power L1", {"device_class": "power"}),
        ("sensor.b", None, "Power L2", {"device_class": "power"}),
    ])
    assert charger_flow.detect_charger_entities(entries, states)["power_sensor"] is None


async def test_device_prefills_the_entity_form_and_a_guess_can_be_cleared(monkeypatch):
    entries, states = _device(TRYDAN)
    monkeypatch.setattr(charger_flow.er, "async_get", lambda _hass: "registry")
    monkeypatch.setattr(charger_flow.er, "async_entries_for_device", lambda _reg, _dev: entries)
    flow, _ = _flow()
    flow.hass.states = states
    form = await flow.async_step_charger_backend({"backend": "entity", "device_id": "trydan"})
    assert form["step_id"] == "charger_edit"
    fields = {str(k): k for k in form["data_schema"].schema}
    assert fields["current_entity"].description == {"suggested_value": "number.evse_intensidad"}
    assert "backend" not in fields and not fields.keys() & charger_flow.OCPP_SERVER_FIELDS
    assert "power_sensor" not in form["data_schema"]({})  # emptied by the user, stays empty
    # An error re-shows what was submitted, not the guess the user emptied.
    emptied = {k: v for k, v in ENTITY_CHARGER.items() if k != "power_sensor"}
    emptied["current_entity"] = "number.evse_intensidad"
    retry = await flow.async_step_charger_edit(emptied)
    assert retry["errors"] == {"power_sensor": "missing_power_sensor"}
    assert not next(k for k in retry["data_schema"].schema if str(k) == "power_sensor").description


class _Registry:
    """Entity registry stub: the target sliders that exist, by unique id."""

    def __init__(self, unique_ids):
        self.entities = {uid: f"number.{uid}" for uid in unique_ids}
        self.removed = []

    def async_get_entity_id(self, _domain, _platform, unique_id):
        return self.entities.get(unique_id)

    def async_remove(self, entity_id):
        self.removed.append(entity_id)


TESLA = {"name": "Tesla", "soc_sensor": "sensor.tesla_soc", "capacity_kwh": 60,
         "connected_sensor": "binary_sensor.tesla_plug"}
LEAF = {"name": "Leaf", "soc_sensor": "sensor.leaf_soc", "capacity_kwh": 40,
        "connected_sensor": "binary_sensor.leaf_plug"}


def _cars_flow(monkeypatch, charger, targets=()):
    flow, saved = _flow({"chargers": [{**ENTITY_CHARGER, "charger_key": "k", **charger}]})
    registry = _Registry(f"omnibattery_charger_k_{kind}" for kind in targets)
    monkeypatch.setattr(charger_flow.er, "async_get", lambda _hass: registry)
    return flow, saved, registry


async def test_cars_are_added_one_after_another(monkeypatch):
    flow, saved, _ = _cars_flow(monkeypatch, {})
    assert "charger_vehicles" in (await flow.async_step_chargers())["menu_options"]
    form = await flow.async_step_charger_vehicles()
    assert form["step_id"] == "charger_vehicle"
    assert [str(k) for k in form["data_schema"].schema] == [
        "name", "soc_sensor", "capacity_kwh", "connected_sensor"
    ]  # a one-phase charger does not ask for vehicle capability
    form = await flow.async_step_charger_vehicle({**TESLA, "connected_sensor": None})
    assert form["errors"] == {"base": "vehicle_incomplete"}
    form = await flow.async_step_charger_vehicle(TESLA)
    assert form["step_id"] == "charger_more_vehicles"
    assert form["description_placeholders"] == {"count": "1", "max": "3"}
    form = await flow.async_step_charger_more_vehicles({"add_more": True})
    assert form["description_placeholders"] == {"number": "2"}
    await flow.async_step_charger_vehicle(LEAF)
    result = await flow.async_step_charger_more_vehicles({"add_more": False})
    assert result == {"type": "create_entry"}
    assert saved[0]["chargers"][0]["vehicles"] == [TESLA, LEAF]


async def test_one_phase_charger_hides_and_drops_vehicle_phase_setting(monkeypatch):
    legacy_car = {**TESLA, "vehicle_phases": 1}
    flow, saved, _ = _cars_flow(monkeypatch, {"vehicles": [legacy_car]})
    form = await flow.async_step_charger_vehicles()
    assert "vehicle_phases" not in {str(k) for k in form["data_schema"].schema}
    await flow.async_step_charger_vehicle(legacy_car)
    await flow.async_step_charger_more_vehicles({"add_more": False})
    assert "vehicle_phases" not in saved[0]["chargers"][0]["vehicles"][0]


async def test_changing_charger_to_one_phase_keeps_stored_vehicle_phases():
    stored = {
        **ENTITY_CHARGER,
        "phases": 3,
        "charger_key": "garage_wallbox",
        "vehicles": [{**TESLA, "vehicle_phases": 1}],
    }
    flow, saved = await _start({"chargers": [stored]})
    data = {**ENTITY_CHARGER, "phases": "1"}
    await flow.async_step_charger_edit(data)
    assert saved[0]["chargers"][0]["vehicles"][0]["vehicle_phases"] == 1


async def test_vehicle_phase_setting_defaults_to_charger_and_can_be_overridden(monkeypatch):
    flow, saved, _ = _cars_flow(monkeypatch, {"phases": "3"})
    form = await flow.async_step_charger_vehicles()
    phase_field = next(
        key for key in form["data_schema"].schema if str(key) == "vehicle_phases"
    )
    assert phase_field.default() == "3"
    await flow.async_step_charger_vehicle({**TESLA, "vehicle_phases": "1"})
    await flow.async_step_charger_more_vehicles({"add_more": False})
    assert saved[0]["chargers"][0]["vehicles"][0]["vehicle_phases"] == 1


async def test_the_third_car_saves_without_asking_for_more(monkeypatch):
    flow, saved, _ = _cars_flow(monkeypatch, {"vehicles": [TESLA, LEAF]})
    await flow.async_step_charger_vehicles()
    for car in (TESLA, LEAF):
        await flow.async_step_charger_vehicle(car)
        await flow.async_step_charger_more_vehicles({"add_more": True})
    result = await flow.async_step_charger_vehicle({**LEAF, "name": "Zoe"})
    assert result == {"type": "create_entry"}
    assert [car["name"] for car in saved[0]["chargers"][0]["vehicles"]] == ["Tesla", "Leaf", "Zoe"]


async def test_a_car_is_removed_and_the_next_keeps_its_target(monkeypatch):
    stored = [{**TESLA, "target_soc": 70}, {**LEAF, "target_soc": 90}]
    flow, saved, registry = _cars_flow(
        monkeypatch, {"vehicles": stored}, targets=("target_soc", "target_soc_2"))
    form = await flow.async_step_charger_vehicles()
    assert "remove_vehicle" in {str(k) for k in form["data_schema"].schema}
    form = await flow.async_step_charger_vehicle({**TESLA, "remove_vehicle": True})
    assert form["data_schema"]({})["add_more"] is True  # the Leaf is still to come
    await flow.async_step_charger_more_vehicles({"add_more": True})
    await flow.async_step_charger_vehicle({**LEAF, "capacity_kwh": 39})
    await flow.async_step_charger_more_vehicles({"add_more": False})
    assert saved[0]["chargers"][0]["vehicles"] == [
        {**LEAF, "capacity_kwh": 39.0, "target_soc": 90}
    ]
    # the second slider has no car any more; the first is now the Leaf's
    assert registry.removed == ["number.omnibattery_charger_k_target_soc_2"]


async def test_the_car_stored_on_the_charger_shows_up_as_car_one(monkeypatch):
    legacy = {"soc_sensor": "sensor.car_soc", "vehicle_capacity_kwh": 60, "target_soc": 65}
    flow, saved, _ = _cars_flow(monkeypatch, legacy)
    form = await flow.async_step_charger_vehicles()
    shown = {str(k): k.description for k in form["data_schema"].schema}
    assert shown["soc_sensor"] == {"suggested_value": "sensor.car_soc"}
    assert shown["capacity_kwh"] == {"suggested_value": 60}
    await flow.async_step_charger_vehicle({
        "name": "Tesla", "soc_sensor": "sensor.car_soc", "capacity_kwh": 60,
        "connected_sensor": "binary_sensor.tesla_plug"})
    await flow.async_step_charger_more_vehicles({"add_more": False})
    charger = saved[0]["chargers"][0]
    assert charger["vehicles"] == [
        {**TESLA, "soc_sensor": "sensor.car_soc", "target_soc": 65}
    ]
    # the charger's own copy is gone: one place holds the car
    assert not {"soc_sensor", "vehicle_capacity_kwh", "target_soc"} & set(charger)


async def test_the_charger_form_has_no_car_fields_and_keeps_the_cars(monkeypatch):
    flow, saved = await _start({"chargers": [{**ENTITY_CHARGER, "charger_key": "k", "vehicles": [TESLA]}]})
    form = await flow.async_step_charger_edit()
    assert not {"soc_sensor", "vehicle_capacity_kwh"} & {str(k) for k in form["data_schema"].schema}
    await flow.async_step_charger_edit({**ENTITY_CHARGER, "latency_s": 10})
    assert saved[0]["chargers"][0]["vehicles"] == [TESLA]
