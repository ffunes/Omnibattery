"""Savings card: *By month* is filled again when the card is built anew."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
// Each element remembers what querySelector gave, so a new card starts empty.
const el = () => {
  const found = {};
  let html = "";
  return {
    style: {}, dataset: {}, writes: 0, hidden: false, textContent: "",
    classList: { add() {}, remove() {}, toggle() {} },
    appendChild: (child) => child, addEventListener() {}, setAttribute() {}, removeAttribute() {},
    querySelector: (sel) => (found[sel] ||= el()),
    querySelectorAll: () => [],
    get innerHTML() { return html; },
    set innerHTML(v) { html = v; this.writes += 1; },
  };
};
const ctx = {
  HTMLElement: class {},
  customElements: { get: () => null, define: () => {} },
  document: { createElement: el },
  window: {}, console,
};
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);

const states = {}, entities = {};
const add = (key, state, attributes = {}) => {
  const id = `sensor.${key}`;
  states[id] = { entity_id: id, state, attributes };
  entities[id] = { entity_id: id, platform: "omnibattery", translation_key: key };
};
add("system_daily_savings", "1.5");
add("system_savings_history", "1", { months: [{ month: "2026-11", battery: 12.34, solar: 0, paid: 50 }] });

const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: {},
  _hass: { states, entities, devices: {}, config: {}, language: "en", locale: { language: "en" } },
  _detachDailyOperationGlobalListeners() {},
  _canvasView() {}, // places the cards; needs a real page
  // Only the savings card; _renderResumen itself runs unchanged.
  _buildCards() {
    this._cards = Object.fromEntries(
      ["soc", "flow", "daily", "weekly", "power", "mini", "dailyOperation"].map((k) => [k, el()]));
    this._cards.savings = this._buildSavingsCard();
  },
});
const visit = () => {
  inst._renderResumen();
  inst._updateSavingsCard();
  inst._updateSavingsCard();
  const details = inst._r.savBody.querySelector(".sav-by-month");
  const box = details.querySelector(".sav-months");
  return { hidden: details.hidden, writes: box.writes, filled: box.innerHTML.includes("12.34") };
};
console.log(JSON.stringify([visit(), visit()]));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_months_are_listed_again_after_a_tab_change(tmp_path):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL)],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    # One write per card: the second update of the same figures changes nothing.
    listed = {"hidden": False, "writes": 1, "filled": True}
    assert json.loads(out.strip().splitlines()[-1]) == [listed, listed]
