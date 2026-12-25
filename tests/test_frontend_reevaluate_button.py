"""Re-evaluate button: busy until the press ends, then a message if nothing changed."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const el = () => {
  const node = { attrs: {}, on: {}, appendChild() {}, disabled: false,
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(k, fn) { this.on[k] = fn; } };
  node.icon = { setAttribute(_k, v) { node.shown = v; } };
  node.querySelector = () => node.icon;
  return node;
};
const made = [];
const ctx = {
  HTMLElement: class {},
  customElements: { get: () => null, define: () => {} },
  CustomEvent: class { constructor(type, init) { this.type = type; Object.assign(this, init); } },
  document: { createElement: () => (made.push(el()), made[made.length - 1]), createDocumentFragment: el },
  window: {}, console,
};
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);

const mode = process.argv[3];
let finish;
const pressed = new Promise((ok, fail) => { finish = mode === "fails" ? () => fail(new Error("x")) : ok; });
const events = [];
const asked = [];
const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: {},
  _hass: {
    states: { "button.x": { attributes: {} } }, entities: {}, language: "es", locale: { language: "es" },
    callService: () => pressed,
    callApi: async (method, path) => {
      asked.push(`${method} ${path}`);
      return { attributes: mode === "time_slot" ? {} : { plan_changed: mode === "changed" } };
    },
  },
  _lang: () => "es", _help: () => "",
  dispatchEvent: (e) => events.push([e.type, e.detail.message, e.bubbles && e.composed]),
});
const item = { key: "reevaluate_dynamic_pricing", domain: "button", lk: "itemReevaluatePrices", icon: "mdi:calendar-refresh" };
inst._buildSysControl(item, "button.x", {}, false);
const btn = made[0];
const click = btn.on.click();
const during = [btn.disabled, btn.shown];
finish();
click.then(() => console.log(JSON.stringify({ during, after: [btn.disabled, btn.shown], events, asked })));
"""


def _press(tmp_path, mode):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL), mode],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("mode", ["same", "changed", "time_slot", "fails"])
def test_button_is_busy_until_the_press_ends(tmp_path, mode):
    shown = _press(tmp_path, mode)
    assert shown["during"] == [True, "mdi:loading"]
    assert shown["after"] == [False, "mdi:calendar-refresh"]
    assert shown["asked"] == ([] if mode == "fails" else ["GET states/button.x"])
    # Only a re-evaluation that says it changed nothing gets the message.
    assert shown["events"] == (
        [["hass-notification", "Sin plan nuevo", True]] if mode == "same" else []
    )
