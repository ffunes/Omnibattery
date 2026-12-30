"""A single-phase charger without its phase is told in Repairs, and fixed there.

With the three-phase protection on, no phase limit applies to that car until
its phase is known, and nothing in the dashboard says so.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omnibattery.chargers.base import ChargerCapabilities
from custom_components.omnibattery.const import DOMAIN, PHASE_VALUES
from custom_components.omnibattery.control import ev_charging as ev
from custom_components.omnibattery.repairs import async_create_fix_flow

from .charger_sim import SimCharger
from .real_hass import real_hass  # noqa: F401  (fixture used by name)

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
ISSUE = "charger_phase_missing_k"


def _manager(hass, entry, limiter, drivers):
    controller = SimpleNamespace(_phase_power_limiter=limiter, is_charge_blocked=lambda: True)
    manager = ev.EVChargingManager(hass, entry, controller, drivers)
    manager._grid_w = manager._battery_w = lambda: 0.0
    return manager


def _setup(hass, *, protection=True, phases=1, **cfg):
    entry = MockConfigEntry(domain=DOMAIN, data={"chargers": [
        {"charger_key": "k", "name": "Garage", "phases": phases, **cfg},
        {"charger_key": "other", "name": "Street", "phases": 1, "phase": "l3"},
    ]})
    entry.add_to_hass(hass)
    limiter = SimpleNamespace(enabled=protection, phase_values=PHASE_VALUES,
                              phase_snapshot=lambda _phase: {})
    drivers = {"k": SimCharger(ChargerCapabilities(phases=phases)), "other": SimCharger()}
    return entry, limiter, _manager(hass, entry, limiter, drivers)


def _issue(hass, issue_id=ISSUE):
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


def _save_phase(hass, entry, phase):
    first, *rest = entry.data["chargers"]
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "chargers": [{**first, "phase": phase}, *rest]})


async def test_the_issue_appears_and_goes_once_the_phase_is_set(real_hass):
    hass = real_hass
    entry, _, manager = _setup(hass)
    manager.prepare_cycle(NOW)
    issue = _issue(hass)
    assert issue.is_fixable and issue.translation_key == "charger_phase_missing"
    assert issue.translation_placeholders == {"charger": "Garage"}
    assert _issue(hass, "charger_phase_missing_other") is None  # it has its phase

    _save_phase(hass, entry, "l1")
    manager.prepare_cycle(NOW)
    assert _issue(hass) is None


async def test_a_cleared_phase_field_counts_as_empty(real_hass):
    hass = real_hass
    _, _, manager = _setup(hass, phase=None)  # what the form stores
    manager.prepare_cycle(NOW)
    assert _issue(hass) is not None


async def test_the_issue_follows_the_protection_switch(real_hass):
    hass = real_hass
    _, limiter, manager = _setup(hass, protection=False)
    manager.prepare_cycle(NOW)
    assert _issue(hass) is None
    limiter.enabled = True
    manager.prepare_cycle(NOW)
    assert _issue(hass) is not None
    limiter.enabled = False
    manager.prepare_cycle(NOW)
    assert _issue(hass) is None


async def test_a_three_phase_charger_raises_nothing(real_hass):
    hass = real_hass
    _, _, manager = _setup(hass, phases=3)
    manager.prepare_cycle(NOW)
    assert _issue(hass) is None


async def test_the_form_clears_an_issue_raised_before_the_reload(real_hass):
    """Saving the charger reloads the entry: a new manager finds the old issue."""
    hass = real_hass
    entry, limiter, manager = _setup(hass)
    manager.prepare_cycle(NOW)
    assert _issue(hass) is not None
    _save_phase(hass, entry, "l1")
    _manager(hass, entry, limiter, manager.drivers).prepare_cycle(NOW)
    assert _issue(hass) is None


async def test_removing_the_charger_takes_its_issue_away(real_hass):
    hass = real_hass
    entry, _, manager = _setup(hass)
    manager.prepare_cycle(NOW)
    assert _issue(hass) is not None
    hass.config_entries.async_update_entry(entry, data={**entry.data, "chargers": []})
    await manager.async_shutdown()  # the reload after the removal
    assert _issue(hass) is None


async def _flow(hass):
    flow = await async_create_fix_flow(hass, ISSUE, _issue(hass).data)
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "flow"
    flow.context = {"issue_id": ISSUE}
    flow.issue_id = ISSUE  # set by the Repairs manager on older HA (2025.1)
    return flow


async def test_the_fix_saves_the_chosen_phase_in_that_charger_only(real_hass):
    hass = real_hass
    entry, _, manager = _setup(hass, max_current_a=16.0)
    manager.prepare_cycle(NOW)
    flow = await _flow(hass)

    form = await flow.async_step_init({"issue_id": ISSUE})  # what newer HA passes
    assert form["type"] is FlowResultType.FORM and form["step_id"] == "confirm"
    assert form["description_placeholders"] == {"charger": "Garage"}
    with pytest.raises(vol.Invalid):
        form["data_schema"]({})
    with pytest.raises(vol.Invalid):
        form["data_schema"]({"phase": "three_phase"})
    chosen = form["data_schema"]({"phase": "l2"})

    before = entry.data["chargers"]
    result = await flow.async_step_confirm(chosen)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data["chargers"] == [{**before[0], "phase": "l2"}, before[1]]

    manager.prepare_cycle(NOW)
    assert _issue(hass) is None


async def test_the_fix_of_a_removed_entry_just_closes(real_hass):
    hass = real_hass
    entry, _, manager = _setup(hass)
    manager.prepare_cycle(NOW)
    flow = await _flow(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    assert (await flow.async_step_confirm({"phase": "l2"}))["type"] is FlowResultType.CREATE_ENTRY


def test_the_texts_are_in_every_language():
    root = Path(__file__).parents[1] / "custom_components" / "omnibattery"
    files = [root / "strings.json", *sorted((root / "translations").glob("*.json"))]
    assert len(files) == 7
    for path in files:
        issue = json.loads(path.read_text(encoding="utf-8"))["issues"]["charger_phase_missing"]
        # hassfest: a fixable issue has a fix_flow and no description of its own
        assert set(issue) == {"title", "fix_flow"}, path.name
        step = issue["fix_flow"]["step"]["confirm"]
        assert "{charger}" in issue["title"] and "{charger}" in step["description"], path.name
        assert step["title"] and step["data"]["phase"], path.name
