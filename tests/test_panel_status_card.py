"""Status card: the headline, one row per battery, what comes next and which rows show."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = {
  HTMLElement: class {},
  customElements: { get: () => null, define: () => {} },
  document: {}, window: {}, console,
};
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel; this.__rows = DIAG_ROWS;", ctx);

const { lang, status, attributes, battery, flow, nonResponsive, plan } = JSON.parse(process.argv[3]);
const states = {}, entities = {};
const add = (key, state, attrs = {}) => {
  const id = `sensor.${key}`;
  states[id] = { entity_id: id, state, attributes: attrs };
  entities[id] = { entity_id: id, platform: "omnibattery", translation_key: key, device_id: "sys" };
};
add("integration_status", status, attributes);
add("non_responsive_batteries", "None", nonResponsive);
if (plan) add("daily_operation_timeline", "2026-12-26", plan);
const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: { daily_operation_timeline_entity: "sensor.daily_operation_timeline" },
  _hass: {
    states, entities, language: lang, locale: { language: lang },
    // The user renamed the battery; the backend still says "Venus".
    devices: { d1: { name: "Venus", name_by_user: "Garage" } },
    formatEntityState: (so) => `ha:${so.state}`,
  },
  _lang: () => lang,
});
const m = { battery: flow, diagStates: { integration_status: states["sensor.integration_status"] } };
const tones = { good: {}, warn: {}, bad: {}, neutral: {} };
for (const tone in tones) {
  tones[tone] = [...ctx.__rows].filter((row) => inst._diagOnTop(row, { tone, on: false })).map((row) => row.key);
}
console.log(JSON.stringify({
  head: inst._nowHead(m),
  battery: inst._nowBattery({ dev: "d1", name: "Garage", ...battery }, flow),
  next: plan ? inst._nowNext() : null,
  tones,
}));
"""

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@pytest.fixture
def card(tmp_path):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")

    def run(**given):
        args = {
            "lang": "en", "status": "balanced", "attributes": {}, "battery": {"powerW": 0},
            "flow": 0, "nonResponsive": {}, "plan": None, **given,
        }
        out = subprocess.run(
            ["node", str(script), str(PANEL), json.dumps(args)],
            capture_output=True, text=True, check=True, encoding="utf-8",
        ).stdout
        return json.loads(out.strip().splitlines()[-1])

    return run


@pytest.mark.parametrize(
    ("status", "flow", "attributes", "expected"),
    [
        ("discharging", -0.804, {}, ("ha:discharging 804 W", "good")),
        ("charging", 0.6, {"temperature_charge_limit": {"Venus": {"limiting": True}}},
         ("ha:charging 600 W - Limited by temperature", "good")),
        ("grid_charging", 2.4, {}, ("ha:grid_charging · 2.40 kW", "good")),
        ("manual", 0, {}, ("ha:manual", "warn")),
        ("balanced", -0.02, {}, ("ha:balanced", "good")),
    ],
)
def test_headline_says_the_state_and_its_power(card, status, flow, attributes, expected):
    head = card(status=status, flow=flow, attributes=attributes)["head"]
    assert (head["text"], head["tone"]) == expected


FULL = {"battery_charge_blockers": {"Venus": {"max_soc": {}, "charge_hysteresis": {}}}}
WAITING = {"battery_charge_blockers": {"Venus": {"charge_hysteresis": {}}}}
EMPTY = {"battery_discharge_blockers": {"Venus": {"min_soc": {}}}}


@pytest.mark.parametrize(
    ("attributes", "flow", "expected"),
    [
        (FULL, 1.5, "Idle · full"),
        (FULL, 0, "Idle · full"),
        # The others discharge: being full is not why this one does nothing.
        (FULL, -0.8, "Idle"),
        (WAITING, 1.5, "Idle · hysteresis"),
        (EMPTY, -0.8, "Idle · at minimum SOC"),
        (EMPTY, 1.5, "Idle"),
        # A block without a text of its own is not turned into another reason.
        ({"battery_discharge_blockers": {"Venus": {"price_reserve": {}}}}, -0.8, "Idle"),
        ({}, 0, "Idle"),
    ],
)
def test_an_idle_battery_gives_a_reason_only_when_it_is_known(card, attributes, flow, expected):
    says = card(attributes=attributes, flow=flow)["battery"]
    assert says == {"text": expected, "tone": "neutral"}


def test_a_battery_says_what_it_does_or_that_it_needs_attention(card):
    assert card(battery={"powerW": -804}, flow=-0.804)["battery"] == {
        "text": "Discharging · 804 W", "tone": "good"}
    # its last reading may still show power
    assert card(battery={"powerW": -804}, nonResponsive={"Venus": {"excluded": True}})["battery"] == {
        "text": "No response", "tone": "warn"}
    assert card(attributes={"manual_batteries": ["Venus"]})["battery"] == {
        "text": "Manual mode", "tone": "warn"}
    assert card(battery={"powerW": 0, "readOnly": True})["battery"] == {
        "text": "Read-only", "tone": "neutral"}


def _plan(today, tomorrow, **extra):
    return {
        "timeline_available": True, "current_index": 80,
        "operations": {"planned_action_mask": today},
        "extended_horizon": {"interval_count": 96},
        "extended_projection": [{"index": i, "action_mask": mask} for i, mask in enumerate(tomorrow)],
        **extra,
    }


NIGHT = [4] * 24 + [0] * 16  # discharging to 06:00, then nothing to 10:00


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("en", "Next: solar charge, tomorrow 10:00"),
        ("es", "Después: carga solar, mañana 10:00"),
        ("de", "Danach: Solarladung, morgen 10:00"),
    ],
)
def test_next_is_the_following_change_of_action(card, lang, expected):
    # a single quarter of another action (09:00) is not announced
    tomorrow = [*NIGHT[:36], 2, *NIGHT[37:], *[1] * 56]
    assert card(lang=lang, plan=_plan([4] * 96, tomorrow))["next"] == expected


def test_next_today_has_no_day_and_nothing_to_say_is_empty(card):
    today = [4] * 90 + [2] * 6
    assert card(plan=_plan(today, [0] * 96))["next"] == "Next: grid charge, 22:30"
    assert card(plan=_plan([4] * 96, [4] * 96))["next"] == ""
    assert card(plan=_plan(today, [0] * 96, stale=True))["next"] == ""


def test_only_rows_with_something_to_say_show_over_the_fold(card):
    tones = card()["tones"]
    assert tones["neutral"] == []
    # green rows: a feature at work, never "everything is fine"
    assert set(tones["good"]) == {
        "discharge_window", "predictive_charging_active", "curtailment_status",
        "surplus_price_hold_status", "high_price_discharge_status", "discharge_reserve_status",
        "capacity_protection_active",
    }
    for tone in ("warn", "bad"):
        assert {"system_alarm_status", "three_phase_protection_status"} <= set(tones[tone])
        # a negative hourly balance is a figure, and the battery has its own row
        assert not {"balance_neto", "non_responsive_batteries"} & set(tones[tone])


def test_the_new_texts_exist_in_all_six_languages():
    source = PANEL.read_text(encoding="utf-8")
    for key in ("nowNext", "nowFull", "nowMin", "diagAll", "diagQuiet"):
        assert len(re.findall(rf"\b{key}: \"", source)) == 6, key
