"""Savings card: how the costs read and when the note about the timing shows."""

import json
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
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);

const [lang, paid, without, saving] = JSON.parse(process.argv[3]);
const states = {}, entities = {};
const add = (key, state) => {
  const id = `sensor.${key}`;
  states[id] = { entity_id: id, state: String(state), attributes: { unit_of_measurement: "EUR" } };
  entities[id] = { entity_id: id, platform: "omnibattery", translation_key: key, device_id: "sys" };
};
add("system_daily_cost", paid);
add("system_daily_cost_without_battery", without);
add("system_daily_savings", saving);
const els = {};
const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: {},
  _hass: { states, entities, devices: {}, language: lang, locale: { language: lang } },
  _lang: () => lang,
  _dailyOperationPriceUnit: () => "€/kWh",
  _updateSavingsMonths: () => {},
  _r: {
    savCard: {},
    savBody: {
      querySelector: (sel) => (els[sel] ??= { classList: { toggle() {} } }),
      querySelectorAll: () => [],
    },
  },
});
inst._updateSavingsCard();
console.log(JSON.stringify(["fig-paid .muted", "paid", "fig-without .muted", "without", "note"].map((c) => els[`.sav-${c}`].textContent)));
"""

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _card(tmp_path, *args):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL), json.dumps(args)],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_a_negative_cost_reads_as_earned_and_the_note_explains_the_saving(tmp_path):
    *costs, note = _card(tmp_path, "es", -0.12, -0.18, 0.07)
    assert costs == ["Has ganado", "0,12 €", "Sin batería habrías ganado", "0,18 €"]
    assert note.startswith("El ahorro se cuenta al usar la energía guardada")


def test_costs_that_add_up_need_no_note(tmp_path):
    # 0.42 - 0.30 = 0.12: one cent apart is only the rounding of the three figures.
    for saving in (0.12, 0.13):
        assert _card(tmp_path, "en", 0.30, 0.42, saving) == [
            "You have paid", "0.30 €", "Without battery you would have paid", "0.42 €", "",
        ]


def test_each_cost_has_its_own_verb(tmp_path):
    assert _card(tmp_path, "es", -0.0, 0.42, 0.42)[:4] == [
        "Has pagado", "0,00 €", "Sin batería habrías pagado", "0,42 €",
    ]
