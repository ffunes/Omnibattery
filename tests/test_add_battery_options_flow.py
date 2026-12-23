"""Options flow: "Add a battery" asks only for the new one and keeps the rest (D#677)."""
from __future__ import annotations

import json

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.omnibattery.drivers import registry
from tests.flow_harness import CASES, drive, normalize
from tests.real_hass import real_hass  # noqa: F401  (fixture used by name)
from tests.test_no_battery_flow import _entry, _options, flow_hass  # noqa: F401  (fixture used by name)

# What the flow could lose or rewrite: slider limits, MAC tracking, read-only, phase, unknown keys.
STORED = [
    {**CASES["zendure"].existing, "name": "Zendure", "user_max_charge_power": 900,
     "user_max_discharge_power": 700, "track_mac": True, "mac": "00:00:5e:00:53:01"},
    {**CASES["marstek"].existing, "name": "Venus", "battery_read_only": True, "battery_phase": "L2"},
]


def _inputs(case, route: str) -> dict:
    return {
        "init": "batteries", "batteries": route, "battery_count": {"num_batteries": 1},
        "battery_brand": {"brand": case.brand}, case.connection_step: case.add_input,
        "battery_limits": case.limits_input, **case.extra_add_steps,
    }


@pytest.mark.parametrize("case_id", CASES)
async def test_adds_one_battery_and_leaves_the_others_as_stored(flow_hass, case_id):  # noqa: F811
    hass, case = flow_hass, CASES[case_id]
    entry = _entry(hass, [dict(b) for b in STORED])

    result, steps = await _options(hass, entry, _inputs(case, "add_battery"))

    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    assert steps == [
        "init", "batteries", "battery_brand", case.connection_step,
        *case.extra_add_steps, "battery_limits",
    ]
    assert json.dumps(entry.data["batteries"][:2]) == json.dumps(STORED)
    assert entry.data["num_batteries"] == len(entry.data["batteries"]) == 3

    # The new one is what the count route stores for a new battery.
    other = _entry(hass, [])
    await _options(hass, other, _inputs(case, "battery_count"))
    assert normalize(entry.data["batteries"][2]) == normalize(other.data["batteries"][0])


async def test_from_no_batteries_both_routes_leave_the_same_entry(flow_hass):  # noqa: F811
    hass, case = flow_hass, CASES["marstek"]
    entries = [_entry(hass, []), _entry(hass, [])]
    for entry, route in zip(entries, ("add_battery", "battery_count")):
        await _options(hass, entry, _inputs(case, route))

    assert len(entries[0].data["batteries"]) == 1
    assert dict(entries[0].data) == dict(entries[1].data)


@pytest.mark.parametrize("brand", registry.DRIVERS)
async def test_the_forms_name_the_new_battery_and_start_empty(flow_hass, brand):  # noqa: F811
    hass = flow_hass
    entry = _entry(hass, [dict(b) for b in STORED])
    manager = hass.config_entries.options

    form, _ = await _options(
        hass, entry, {"init": "batteries", "batteries": "add_battery"}, stop_at="battery_brand"
    )
    assert form["description_placeholders"]["battery_num"] == "3"
    assert form["data_schema"]({})["brand"] == "marstek"  # the default, not the stored zendure

    form = await manager.async_configure(form["flow_id"], {"brand": brand})
    assert form["step_id"] == registry.setup_for(brand).entry_step
    assert form["description_placeholders"]["battery_num"] == "3"
    shown = {str(f.schema): f.default() for f in form["data_schema"].schema if callable(f.default)}
    assert shown["name"].endswith(" 3")
    assert not shown.get("host") and not shown.get("device_id")


async def test_a_slider_moved_while_the_form_is_open_is_kept(flow_hass):  # noqa: F811
    hass, case = flow_hass, CASES["marstek"]
    entry = _entry(hass, [dict(b) for b in STORED])
    form, _ = await _options(hass, entry, _inputs(case, "add_battery"), stop_at="battery_limits")

    moved = [{**STORED[0], "user_max_charge_power": 400}, dict(STORED[1])]
    hass.config_entries.async_update_entry(entry, data={**entry.data, "batteries": moved})
    await drive(hass, hass.config_entries.options, form, _inputs(case, "add_battery"))
    await hass.async_block_till_done()

    assert entry.data["batteries"][:2] == moved
    assert len(entry.data["batteries"]) == 3
