"""Status card: one row per battery, what comes next and which rows show."""

import json
import re
import shutil
import subprocess
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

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

const { lang, attributes, battery, flow, nonResponsive, planned } = JSON.parse(process.argv[3]);
const states = {}, entities = {};
const add = (key, state, attrs = {}) => {
  const id = `sensor.${key}`;
  states[id] = { entity_id: id, state, attributes: attrs };
  entities[id] = { entity_id: id, platform: "omnibattery", translation_key: key, device_id: "sys" };
};
add("integration_status", "balanced", attributes);
add("non_responsive_batteries", "None", nonResponsive);
if (planned) add("planned_action", ...planned);
const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: {},
  _hass: {
    states, entities, language: lang, locale: { language: lang },
    config: { time_zone: "Europe/Madrid" },
    // The user renamed the battery; the backend still says "Venus".
    devices: { d1: { name: "Venus", name_by_user: "Garage" } },
    formatEntityState: (so) => `ha:${so.state}`,
  },
  _lang: () => lang,
});
const tones = { good: {}, warn: {}, bad: {}, neutral: {} };
for (const tone in tones) {
  tones[tone] = [...ctx.__rows].filter((row) => inst._diagOnTop(row, { tone, on: false })).map((row) => row.key);
}
console.log(JSON.stringify({
  battery: inst._nowBattery({ dev: "d1", name: "Garage", ...battery }, flow),
  repeats: inst._nowRepeats(inst._nowBattery({ dev: "d1", name: "Garage", ...battery }, flow)),
  next: inst._nowNext(),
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
            "lang": "en", "attributes": {}, "battery": {"powerW": 0},
            "flow": 0, "nonResponsive": {}, "planned": None, **given,
        }
        out = subprocess.run(
            ["node", str(script), str(PANEL), json.dumps(args)],
            capture_output=True, text=True, check=True, encoding="utf-8",
        ).stdout
        return json.loads(out.strip().splitlines()[-1])

    return run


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


def test_the_line_of_a_single_battery_shows_only_when_it_adds_something(card):
    assert card(battery={"powerW": -804}, flow=-0.804)["repeats"]
    assert card()["repeats"]
    for given in (
        {"attributes": FULL},
        {"attributes": EMPTY, "flow": -0.8},
        {"attributes": {"manual_batteries": ["Venus"]}},
        {"battery": {"powerW": 500, "readOnly": True}},
        {"nonResponsive": {"Venus": {"excluded": True}}},
    ):
        assert not card(**given)["repeats"], given


def _planned(action, clock, days=0):
    """The planned action sensor, with its next change that many days from now."""
    zone = ZoneInfo("Europe/Madrid")
    day = datetime.now(zone).date() + timedelta(days=days)
    start = datetime.combine(day, time.fromisoformat(clock), tzinfo=zone)
    return ["discharge", {"next_action": action, "next_action_start": start.isoformat()}]


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("en", "Next: solar charge, tomorrow 10:00"),
        ("es", "Después: carga solar, mañana 10:00"),
        ("de", "Danach: Solarladung, morgen 10:00"),
    ],
)
def test_next_comes_from_the_planned_action_sensor(card, lang, expected):
    # there is no timeline entity here: the sensor is the only source
    assert card(lang=lang, planned=_planned("solar_charge", "10:00", days=1))["next"] == expected


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("solar_charge", "Next: solar charge, 22:30"),
        ("grid_charge", "Next: grid charge, 22:30"),
        ("discharge", "Next: battery discharge, 22:30"),
        ("sell", "Next: grid sale, 22:30"),
        ("hold", "Next: battery held in reserve, 22:30"),
    ],
)
def test_next_today_has_no_day(card, action, expected):
    assert card(planned=_planned(action, "22:30"))["next"] == expected


def test_next_is_empty_with_nothing_to_say_or_without_the_sensor(card):
    assert card(planned=["discharge", {"next_action": None, "next_action_start": None}])["next"] == ""
    assert card(planned=["unavailable", {}])["next"] == ""
    assert card(planned=None)["next"] == ""


def test_the_next_line_opens_the_planned_action_sensor():
    source = PANEL.read_text(encoding="utf-8")
    assert "this._linkMoreInfo(next, this._sysEntityId(K.plannedAction));" in source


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
        # a negative hourly balance is a figure, the PD verdict comes and goes all
        # day, and the battery has its own row
        assert not {"balance_neto", "system_pd_control_quality", "non_responsive_batteries"} & set(tones[tone])


def test_the_new_texts_exist_in_all_six_languages():
    source = PANEL.read_text(encoding="utf-8")
    for key in ("nowNext", "nowFull", "nowMin", "diagAll", "diagQuiet"):
        assert len(re.findall(rf"\b{key}: \"", source)) == 6, key
