"""Live scheduled-slots editor backend: validation, WebSocket updates, and translations."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.chargers.base import STATUS_PLUGGED, ChargerTelemetry
from custom_components.omnibattery.chargers.entities import ChargerSensor, charger_entities
from custom_components.omnibattery.chargers.flow import (
    MAX_CHARGER_SLOTS,
    SLOT_MODES,
    validate_charger_slots,
)
from custom_components.omnibattery.chargers.websocket import (
    WS_SET_CHARGER_SLOTS,
    async_register_charger_websocket,
    ws_set_charger_slots,
)
from custom_components.omnibattery.config_flow import OptionsFlowHandler
from custom_components.omnibattery.const import DOMAIN
from custom_components.omnibattery.control import ev_charging as ev

from .charger_sim import SimCharger

ROOT = Path(__file__).parents[1] / "custom_components" / "omnibattery"
PANEL = ROOT / "frontend" / "marstek-panel.js"


def _ws_env(chargers: list[dict], *, manager=None):
    entry = SimpleNamespace(entry_id="e1", data={"chargers": chargers})
    updated = []

    def async_update_entry(target, data):
        target.data = data
        updated.append(data)

    controller = SimpleNamespace(_ev_charging_mgr=manager)
    hass = SimpleNamespace(
        data={DOMAIN: {"e1": {"controller": controller}}},
        config_entries=SimpleNamespace(
            async_entries=lambda domain: [entry] if domain == DOMAIN else [],
            async_update_entry=async_update_entry,
        ),
        states=SimpleNamespace(get=lambda _eid: None),
    )

    results = []
    errors = []
    conn = SimpleNamespace(
        send_result=lambda msg_id, payload: results.append((msg_id, payload)),
        send_error=lambda msg_id, code, message: errors.append((msg_id, code, message)),
    )
    return hass, entry, conn, results, errors, updated


def test_validate_charger_slots_normalizes_and_enforces_all_rules():
    charger = {"charger_key": "k", "min_current_a": 6, "max_current_a": 16}

    slots, err = validate_charger_slots(
        [
            {
                "days": ["fri", "mon", "mon"],
                "start": "23:00",
                "end": "06:00",
                "mode": "fast",
                "limit_a": 12.0,
                "enabled": True,
            },
            {
                "days": ["wed"],
                "start": "09:00:00",
                "end": "12:00:00",
                "mode": "solar",
                "limit_a": "",
                "enabled": False,
            },
        ],
        charger,
    )
    assert err is None
    assert slots == [
        {
            "slot_id": "slot_1",
            "enabled": True,
            "days": ["mon", "fri"],
            "start": "23:00",
            "end": "06:00",
            "mode": "fast",
            "limit_a": 12,
        },
        {
            "slot_id": "slot_2",
            "enabled": False,
            "days": ["wed"],
            "start": "09:00:00",
            "end": "12:00:00",
            "mode": "solar",
            "limit_a": None,
        },
    ]

    # start == end (even across HH:MM vs HH:MM:SS)
    _, err = validate_charger_slots(
        [{"days": ["mon"], "start": "08:00", "end": "08:00:00", "mode": "fast"}],
        charger,
    )
    assert err == "incomplete_window"

    # overlapping slots (including midnight crossing into next day)
    _, err = validate_charger_slots(
        [
            {"days": ["mon"], "start": "23:00", "end": "06:00", "mode": "fast"},
            {"days": ["tue"], "start": "05:00", "end": "07:00", "mode": "solar"},
        ],
        charger,
    )
    assert err == "overlapping_slots"

    # non-overlapping boundary
    ok_slots, err = validate_charger_slots(
        [
            {"days": ["mon"], "start": "23:00", "end": "06:00", "mode": "fast"},
            {"days": ["tue"], "start": "06:00", "end": "08:00", "mode": "solar"},
        ],
        charger,
    )
    assert err is None and len(ok_slots) == 2

    # maximum 8 slots
    eight = [
        {
            "days": ["mon"],
            "start": f"{h:02d}:00",
            "end": f"{h + 1:02d}:00",
            "mode": "fast",
        }
        for h in range(MAX_CHARGER_SLOTS)
    ]
    ok_eight, err = validate_charger_slots(eight, charger)
    assert err is None and len(ok_eight) == MAX_CHARGER_SLOTS

    nine = [
        *eight,
        {"days": ["mon"], "start": "20:00", "end": "21:00", "mode": "fast"},
    ]
    _, err = validate_charger_slots(nine, charger)
    assert err == "charger_too_many_slots"

    # charger current limits
    _, err = validate_charger_slots(
        [{"days": ["mon"], "start": "08:00", "end": "10:00", "mode": "fast", "limit_a": 5}],
        charger,
    )
    assert err == "charger_slot_limit_invalid"
    _, err = validate_charger_slots(
        [{"days": ["mon"], "start": "08:00", "end": "10:00", "mode": "fast", "limit_a": 17}],
        charger,
    )
    assert err == "charger_slot_limit_invalid"
    _, err = validate_charger_slots(
        [{"days": ["mon"], "start": "08:00", "end": "10:00", "mode": "fast", "limit_a": True}],
        charger,
    )
    assert err == "charger_slot_limit_invalid"

    # empty days and invalid mode ('scheduled' is not valid inside a slot)
    _, err = validate_charger_slots(
        [{"days": [], "start": "08:00", "end": "10:00", "mode": "fast"}],
        charger,
    )
    assert err == "charger_slot_days_required"
    _, err = validate_charger_slots(
        [{"days": ["mon"], "start": "08:00", "end": "10:00", "mode": "scheduled"}],
        charger,
    )
    assert err == "charger_slot_mode_invalid"
    assert "scheduled" not in SLOT_MODES


async def test_ws_set_charger_slots_updates_entry_and_re_evaluates_manager(monkeypatch):
    import asyncio

    charger_cfg = {
        "charger_key": "k",
        "mode": ev.MODE_SCHEDULED,
        "min_current_a": 6,
        "max_current_a": 16,
        "control_enabled": False,
        "time_slots": [],
    }
    scheduled_cycles = []
    entry = SimpleNamespace(entry_id="e1", data={"chargers": [charger_cfg]})

    def async_update_entry(target, data):
        target.data = data

    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_entries=lambda domain: [entry] if domain == DOMAIN else [],
            async_update_entry=async_update_entry,
        ),
        states=SimpleNamespace(get=lambda _eid: None),
        async_create_task=lambda coro, *_: asyncio.get_running_loop().create_task(coro),
    )
    controller = SimpleNamespace(
        _apply_meter_transform=lambda _s: 0.0,
        is_charge_blocked=lambda: False,
        _get_available_batteries=lambda **_: [],
        schedule_control_cycle=lambda: scheduled_cycles.append(True),
    )
    sim = SimCharger(plugged=True)
    manager = ev.EVChargingManager(hass, entry, controller, {"k": sim})
    monkeypatch.setattr(manager, "_grid_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_battery_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_system_soc", lambda: 50.0)
    monkeypatch.setattr(manager, "_clear_repair", lambda *_: None)
    hass.data[DOMAIN] = {"e1": {"controller": controller}}
    controller._ev_charging_mgr = manager

    notified = []
    manager.add_listener(lambda: notified.append(True))

    results = []
    errors = []
    conn = SimpleNamespace(
        send_result=lambda msg_id, payload: results.append((msg_id, payload)),
        send_error=lambda msg_id, code, message: errors.append((msg_id, code, message)),
    )

    # Initial cycle with no slots -> off
    now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)  # Tuesday 12:00 UTC
    manager.prepare_cycle(now)
    assert manager.states["k"].mode == ev.MODE_OFF
    assert manager.states["k"].target_a == 0.0

    # Save a live slot covering Tuesday 11:00-14:00 in fast mode capped at 7 A
    ws_set_charger_slots(
        hass,
        conn,
        {
            "id": 42,
            "type": WS_SET_CHARGER_SLOTS,
            "charger_key": "k",
            "time_slots": [
                {
                    "days": ["tue"],
                    "start": "11:00",
                    "end": "14:00",
                    "mode": "fast",
                    "limit_a": 7,
                    "enabled": True,
                }
            ],
        },
    )

    assert not errors
    assert len(results) == 1
    msg_id, payload = results[0]
    assert msg_id == 42
    assert payload["charger_key"] == "k"
    assert len(payload["time_slots"]) == 1
    saved_slot = entry.data["chargers"][0]["time_slots"][0]
    assert saved_slot["slot_id"] == "slot_1"
    assert saved_slot["limit_a"] == 7
    assert scheduled_cycles == [True]
    assert notified  # listener notified immediately on config change

    # Re-evaluate cycle immediately: charger picks up fast mode with 7 A slot limit
    manager.prepare_cycle(now)
    assert manager.states["k"].mode == ev.MODE_FAST
    assert manager.states["k"].slot_id == "slot_1"
    assert manager.states["k"].target_a == 7.0
    assert manager.states["k"].reason == "limit"
    status = manager.status("k")
    assert status["charger_key"] == "k"
    assert status["time_slots"] == [saved_slot]
    assert status["min_current_a"] == 6
    assert status["max_current_a"] == 16

    # Disable the slot live -> immediately returns to off
    ws_set_charger_slots(
        hass,
        conn,
        {
            "id": 43,
            "type": WS_SET_CHARGER_SLOTS,
            "charger_key": "k",
            "time_slots": [{**saved_slot, "enabled": False}],
        },
    )
    assert not errors
    manager.prepare_cycle(now)
    assert manager.states["k"].mode == ev.MODE_OFF
    assert manager.states["k"].target_a == 0.0
    if manager._tasks:
        await asyncio.gather(*list(manager._tasks), return_exceptions=True)


def test_ws_set_charger_slots_rejects_invalid_payloads_without_saving():
    changed = []
    manager = SimpleNamespace(on_config_changed=changed.append)
    existing = [
        {
            "slot_id": "slot_1",
            "enabled": True,
            "days": ["mon"],
            "start": "08:00",
            "end": "10:00",
            "mode": "fast",
            "limit_a": None,
        }
    ]
    hass, entry, conn, results, errors, updated = _ws_env(
        [{"charger_key": "k", "min_current_a": 6, "max_current_a": 16, "time_slots": existing}],
        manager=manager,
    )

    # Unknown charger
    ws_set_charger_slots(
        hass, conn, {"id": 1, "type": WS_SET_CHARGER_SLOTS, "charger_key": "other", "time_slots": []}
    )
    assert errors[-1][:2] == (1, "charger_not_found")

    # Overlap
    ws_set_charger_slots(
        hass,
        conn,
        {
            "id": 2,
            "type": WS_SET_CHARGER_SLOTS,
            "charger_key": "k",
            "time_slots": [
                *existing,
                {"days": ["mon"], "start": "09:00", "end": "11:00", "mode": "solar"},
            ],
        },
    )
    assert errors[-1][:2] == (2, "overlapping_slots")

    # Limit above max_current_a
    ws_set_charger_slots(
        hass,
        conn,
        {
            "id": 3,
            "type": WS_SET_CHARGER_SLOTS,
            "charger_key": "k",
            "time_slots": [
                {"days": ["mon"], "start": "08:00", "end": "10:00", "mode": "fast", "limit_a": 25}
            ],
        },
    )
    assert errors[-1][:2] == (3, "charger_slot_limit_invalid")

    assert results == []
    assert updated == []
    assert changed == []
    assert entry.data["chargers"][0]["time_slots"] == existing


def test_websocket_command_registration_and_sensor_unrecorded_attributes():
    hass = SimpleNamespace(data={})
    async_register_charger_websocket(hass)
    assert WS_SET_CHARGER_SLOTS in hass.data["websocket_api"]
    assert {"charger_key", "time_slots", "min_current_a", "max_current_a"} <= ChargerSensor._unrecorded_attributes

    entry = SimpleNamespace(entry_id="e1", data={"chargers": [{"charger_key": "k", "time_slots": []}]})
    sensor = next(
        e
        for e in charger_entities(hass, entry, "sensor")
        if e.translation_key == "charger_control_status"
    )
    assert sensor is not None


def test_slot_validation_translations_exist_in_all_languages():
    files = [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]
    assert len(files) == 7
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        for err_key in (
            "incomplete_window",
            "overlapping_slots",
            "charger_too_many_slots",
            "charger_slot_days_required",
            "charger_slot_mode_invalid",
            "charger_slot_limit_invalid",
        ):
            assert doc["options"]["error"][err_key], (path.name, err_key)
        for exc_key in (
            "charger_not_found",
            "charger_slot_days_required",
            "charger_slot_mode_invalid",
            "charger_slot_limit_invalid",
        ):
            assert doc["exceptions"][exc_key]["message"], (path.name, exc_key)


def test_panel_scheduled_editor_i18n_keys_exist_in_all_six_languages():
    source = PANEL.read_text(encoding="utf-8")
    keys = (
        "evSlots",
        "evSlotsEmpty",
        "evSlotAdd",
        "evSlotSave",
        "evSlotCancel",
        "evSlotEdit",
        "evSlotDelete",
        "evSlotActive",
        "evSlotDays",
        "evSlotStart",
        "evSlotEnd",
        "evSlotMode",
        "evSlotLimit",
        "evSlotLimitNone",
        "evSlotEnabled",
        "evSlotModeOff",
        "evSlotModeFast",
        "evSlotModeSolar",
        "evSlotModeSolarMin",
        "evSlotModeCheap",
        "evDayMon",
        "evDayTue",
        "evDayWed",
        "evDayThu",
        "evDayFri",
        "evDaySat",
        "evDaySun",
        "evSlotErrDays",
        "evSlotErrTime",
        "evSlotErrOverlap",
        "evSlotErrMax",
        "evSlotErrLimit",
        "evSlotErrMode",
        "evSlotErrSave",
    )
    dictionaries = source.split("const I18N = {", 1)[1]
    for lang in ("en", "es", "ca", "de", "fr", "nl"):
        block = dictionaries.split(f"\n  {lang}: {{", 1)[1].split("\n  },", 1)[0]
        for key in keys:
            assert f'{key}: "' in block, (lang, key)


async def test_options_flow_charger_slots_reuses_limit_validation():
    stored = {
        "name": "Wallbox",
        "backend": "entity",
        "current_entity": "number.wb",
        "power_sensor": "sensor.wb",
        "phases": 1,
        "min_current_a": 6,
        "max_current_a": 16,
        "safe_current_a": 6,
        "nominal_voltage_v": 230,
        "charger_key": "k",
        "time_slots": [],
    }
    entry = SimpleNamespace(entry_id="e1", data={"chargers": [stored]})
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

    res = await flow.async_step_charger_slots(
        {"days": ["mon"], "start": "01:00:00", "end": "05:00:00", "mode": "fast", "limit_a": 20}
    )
    assert res["errors"] == {"base": "charger_slot_limit_invalid"}
    assert saved == []


def test_panel_scheduled_slots_editor_gating_validation_and_live_save(tmp_path):
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node not installed")

    harness = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = { HTMLElement: class {}, customElements: { get: () => null, define: () => {} },
              document: {}, window: {}, console };
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);
const inst = Object.create(ctx.__cls.prototype);
inst._lang2 = () => "en";

// 1. Visibility gating: only visible when charger_mode === "scheduled"
const el = () => ({ style: {}, classList: { toggle() {}, add() {}, remove() {} },
                    addEventListener() {}, querySelector() { return null; },
                    querySelectorAll() { return []; }, setAttribute() {}, innerHTML: "" });
const fakeCard = {
  name: {}, car: el(), ctl: el(), state: el(),
  ring: { ring: el(), fg: el(), val: el(), circ: 100 },
  pwrVal: el(), pwrUnit: el(), pwrLbl: el(), eta: el(),
  M: {}, store: {}, rows: {},
  slotsSect: el(),
  slotsAddBtn: { disabled: false },
  slotsErr: { hidden: true, textContent: "" },
  slotsList: el(),
  slotsForm: el(),
  slotsMeta: { chargerKey: null, slots: [], minA: 6, maxA: 16, activeSlotId: null },
  slotsUi: { editing: null, saving: false, error: null, lastSig: null },
  plan: el(),
  planHtml: null,
};
const wsCalls = [];
inst._hass = {
  states: {
    "select.wb_mode": { state: "solar", attributes: {} },
    "sensor.wb_control": { state: "solar", attributes: { charger_key: "k", time_slots: [], min_current_a: 6, max_current_a: 16 } },
  },
  callWS: async (payload) => { wsCalls.push(payload); return { charger_key: payload.charger_key, time_slots: payload.time_slots }; },
};
const c = { dev: "d1", name: "Wallbox", ids: { charger_mode: "select.wb_mode", charger_control_status: "sensor.wb_control" } };

inst._patchChargerCard(fakeCard, c);
const hiddenInSolar = fakeCard.slotsSect.style.display;
inst._hass.states["select.wb_mode"].state = "scheduled";
inst._patchChargerCard(fakeCard, c);
const shownInScheduled = fakeCard.slotsSect.style.display;
inst._hass.states["select.wb_mode"].state = "fast";
inst._patchChargerCard(fakeCard, c);
const hiddenInFast = fakeCard.slotsSect.style.display;

// 2. Client-side validation mirrors backend rules
const errDays = inst._evValidateSlots([{ days: [], start: "00:00", end: "06:00", mode: "fast" }], 6, 16);
const errTime = inst._evValidateSlots([{ days: ["mon"], start: "08:00", end: "08:00", mode: "fast" }], 6, 16);
const errMode = inst._evValidateSlots([{ days: ["mon"], start: "08:00", end: "10:00", mode: "scheduled" }], 6, 16);
const errLimit = inst._evValidateSlots([{ days: ["mon"], start: "08:00", end: "10:00", mode: "fast", limit_a: 20 }], 6, 16);
const errOverlap = inst._evValidateSlots([
  { days: ["mon"], start: "23:00", end: "06:00", mode: "fast" },
  { days: ["tue"], start: "05:00", end: "07:00", mode: "solar" },
], 6, 16);
const nine = Array.from({ length: 9 }, (_, i) => ({ days: ["mon"], start: `${String(i).padStart(2,"0")}:00`, end: `${String(i+1).padStart(2,"0")}:00`, mode: "fast" }));
const errMax = inst._evValidateSlots(nine, 6, 16);
const validOk = inst._evValidateSlots([
  { days: ["mon"], start: "23:00", end: "06:00", mode: "fast", limit_a: 10 },
  { days: ["tue"], start: "06:00", end: "08:00", mode: "cheap" },
], 6, 16);

// 3. Live save invokes omnibattery/set_charger_slots over WebSocket
(async () => {
  inst._hass.states["select.wb_mode"].state = "scheduled";
  inst._patchChargerCard(fakeCard, c);
  const ok = await inst._evSaveSlots(fakeCard, [{ days: ["mon", "tue"], start: "01:00", end: "05:00", mode: "solar_min", limit_a: 8, enabled: true }]);
  console.log(JSON.stringify({
    hiddenInSolar, shownInScheduled, hiddenInFast,
    errDays: Boolean(errDays), errTime: Boolean(errTime), errMode: Boolean(errMode),
    errLimit: Boolean(errLimit), errOverlap: Boolean(errOverlap), errMax: Boolean(errMax),
    validOk, saveOk: ok, wsCalls,
  }));
})();
"""
    script = tmp_path / "slots.js"
    script.write_text(harness, encoding="utf-8")
    out = json.loads(
        subprocess.run(
            ["node", str(script), str(PANEL)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    assert out["hiddenInSolar"] == "none"
    assert out["shownInScheduled"] == ""
    assert out["hiddenInFast"] == "none"
    assert all(
        out[k]
        for k in ("errDays", "errTime", "errMode", "errLimit", "errOverlap", "errMax")
    )
    assert out["validOk"] is None
    assert out["saveOk"] is True
    assert out["wsCalls"] == [
        {
            "type": "omnibattery/set_charger_slots",
            "charger_key": "k",
            "time_slots": [
                {
                    "days": ["mon", "tue"],
                    "start": "01:00",
                    "end": "05:00",
                    "mode": "solar_min",
                    "limit_a": 8,
                    "enabled": True,
                }
            ],
        }
    ]

    # Ensure the editor contains no calendar date inputs anywhere in _renderChargerSlotsForm
    source = PANEL.read_text(encoding="utf-8")
    form_fn = source[
        source.index("_renderChargerSlotsForm(r) {") : source.index("_renderChargerSlots(r) {")
    ]
    assert 'type="date"' not in form_fn
    assert 'type="datetime-local"' not in form_fn

