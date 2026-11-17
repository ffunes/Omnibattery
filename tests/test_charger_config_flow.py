"""Options flow for managed chargers (plan §8)."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.omnibattery.config_flow import OptionsFlowHandler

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


async def test_menu_lists_chargers():
    flow, _ = _flow()
    result = await flow.async_step_init()
    assert "chargers" in result["menu_options"]


async def test_no_charger_opens_the_form_directly():
    flow, _ = _flow()
    result = await flow.async_step_chargers()
    assert result["step_id"] == "charger_edit"


async def test_add_entity_charger_then_departures():
    flow, saved = _flow()
    result = await flow.async_step_charger_edit(dict(ENTITY_CHARGER))
    assert result["step_id"] == "charger_departures"
    await flow.async_step_charger_departures({"mon": "07:30:00"})
    charger = saved[0]["chargers"][0]
    assert charger["charger_key"] == "garage_wallbox"
    assert charger["phases"] == 1 and charger["control_enabled"] is False
    assert charger["mode"] == "off" and charger["departures"] == {"mon": "07:30:00"}
    assert charger["switch_entity"] is None


async def test_key_is_immutable_and_cleared_fields_are_dropped():
    stored = {**ENTITY_CHARGER, "phases": 1, "charger_key": "garage_wallbox",
              "switch_entity": "switch.wb", "mode": "solar"}
    flow, saved = _flow({"chargers": [stored]})
    await flow.async_step_charger_edit({**ENTITY_CHARGER, "name": "Renamed"})
    await flow.async_step_charger_departures({})
    charger = saved[0]["chargers"][0]
    assert charger["charger_key"] == "garage_wallbox"
    assert charger["name"] == "Renamed" and charger["switch_entity"] is None
    assert charger["mode"] == "solar"  # dashboard knobs survive an edit


async def test_validation_errors():
    flow, _ = _flow({"three_phase_enabled": True})
    result = await flow.async_step_charger_edit(
        {**ENTITY_CHARGER, "current_entity": None, "min_current_a": 20}
    )
    assert result["errors"] == {
        "current_entity": "charger_current_entity_required",
        "max_current_a": "charger_limits_invalid",
        "phase": "battery_phase_required",
    }


async def test_ocpp_backend_needs_an_id():
    flow, _ = _flow()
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


async def test_entity_backend_that_cannot_pause_needs_a_switch():
    flow, _ = _flow()
    number = SimpleNamespace(attributes={"min": 6})
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    result = await flow.async_step_charger_edit(dict(ENTITY_CHARGER))
    assert result["errors"] == {"switch_entity": "charger_needs_switch"}
    result = await flow.async_step_charger_edit({**ENTITY_CHARGER, "switch_entity": "switch.wb"})
    assert result["step_id"] == "charger_departures"
    number.attributes["min"] = 0
    flow, _ = _flow()
    flow.hass.states = SimpleNamespace(get=lambda _e: number)
    assert (await flow.async_step_charger_edit(dict(ENTITY_CHARGER)))["step_id"] == "charger_departures"
