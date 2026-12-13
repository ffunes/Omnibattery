"""Options flow for managed chargers (plan §8)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery.chargers import flow as charger_flow
from custom_components.omnibattery.config_flow import OptionsFlowHandler


@pytest.fixture(autouse=True)
def _full_form(monkeypatch):
    """These tests cover the full form; the OCPP-only one turns it back on."""
    monkeypatch.setattr(charger_flow, "OCPP_ONLY", False)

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
        config_entries=SimpleNamespace(async_get_known_entry=lambda _id: entry)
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


async def test_add_entity_charger_then_departures():
    flow, saved = await _start()
    result = await flow.async_step_charger_edit({**ENTITY_CHARGER, "outside_grid_meter": True})
    assert result["step_id"] == "charger_departures"
    await flow.async_step_charger_departures({"mon": "07:30:00"})
    charger = saved[0]["chargers"][0]
    assert charger["charger_key"] == "garage_wallbox" and charger["outside_grid_meter"] is True
    assert charger["phases"] == 1 and charger["control_enabled"] is False
    assert charger["mode"] == "off" and charger["departures"] == {"mon": "07:30:00"}
    assert charger["switch_entity"] is None


async def test_key_is_immutable_and_cleared_fields_are_dropped():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "garage_wallbox",
              "switch_entity": "switch.wb", "mode": "solar"}
    flow, saved = await _start({"chargers": [stored]})
    await flow.async_step_charger_edit({**ENTITY_CHARGER, "name": "Renamed"})
    await flow.async_step_charger_departures({})
    charger = saved[0]["chargers"][0]
    assert charger["charger_key"] == "garage_wallbox"
    assert charger["name"] == "Renamed" and charger["switch_entity"] is None
    assert charger["mode"] == "solar"  # dashboard knobs survive an edit


async def test_validation_errors():
    flow, _ = await _start({"three_phase_enabled": True})
    result = await flow.async_step_charger_edit(
        {**ENTITY_CHARGER, "current_entity": None, "min_current_a": 20}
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
    assert result["step_id"] == "charger_departures"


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
    assert {str(k) for k in form["data_schema"].schema} == charger_flow.OCPP_FIELDS
    result = await flow.async_step_charger_edit({
        "name": "Trydan", "charge_point_id": "7V9980", "phases": "3",
        "min_current_a": 6, "max_current_a": 32, "safe_current_a": 6,
    })
    assert result == {"type": "create_entry"}  # no departures step
    charger = saved[0]["chargers"][0]
    assert charger["backend"] == "ocpp16" and charger["charge_point_id"] == "7V9980"
    assert charger["soc_sensor"] == "sensor.car_soc" and charger["latency_s"] == 25.0
    assert charger["departures"] == {"mon": "07:30:00"} and charger["connector_id"] == 2


async def test_entity_backend_that_cannot_pause_needs_a_switch():
    flow, _ = await _start()
    number = SimpleNamespace(attributes={"min": 6})
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    result = await flow.async_step_charger_edit(dict(ENTITY_CHARGER))
    assert result["errors"] == {"switch_entity": "charger_needs_switch"}
    result = await flow.async_step_charger_edit({**ENTITY_CHARGER, "switch_entity": "switch.wb"})
    assert result["step_id"] == "charger_departures"
    number.attributes["min"] = 0
    flow, _ = await _start()
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    assert (await flow.async_step_charger_edit(dict(ENTITY_CHARGER)))["step_id"] == "charger_departures"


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


def _device(rows):
    entries = [SimpleNamespace(entity_id=e, translation_key=k, original_name=n) for e, k, n, _ in rows]
    states = {e: SimpleNamespace(attributes=a) for e, _, _, a in rows}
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
    retry = await flow.async_step_charger_edit(emptied)
    assert retry["errors"] == {"power_sensor": "missing_power_sensor"}
    assert not next(k for k in retry["data_schema"].schema if str(k) == "power_sensor").description
