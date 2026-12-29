"""Battery card: a no-response chip and a retry button while a battery is flagged."""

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

const attrs = JSON.parse(process.argv[3]);
const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: {},
  // The user renamed the device: the sensor still lists it by its registry name.
  _hass: { states: {}, entities: {}, devices: { d1: { name: "Zendure 1", name_by_user: "Garage" } },
           language: "es", locale: { language: "es" } },
  _lang: () => "es",
});
const r = { noresp: { style: {} }, retry: { style: {}, dataset: {} } };
const b = { dev: "d1", entIdsDomain: { "button:reset_non_responsive": "button.zendure_1_reset_non_responsive" } };
inst._patchNoResponse(r, b, { state: "x", attributes: { "Zendure 1": attrs } });
console.log(JSON.stringify({
  chip: r.noresp.style.display === "none" ? null : r.noresp.textContent,
  retry: r.retry.style.display === "none" ? null : r.retry.dataset.eid,
}));
"""


def _render(tmp_path, attrs):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL), json.dumps(attrs)],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_flagged_battery_shows_the_chip_and_the_retry_button(tmp_path):
    shown = _render(tmp_path, {"excluded": True, "unreachable": False, "remaining_minutes": 4.2})
    assert shown == {
        "chip": "Sin respuesta · 5 min",
        "retry": "button.zendure_1_reset_non_responsive",
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_healthy_battery_shows_neither(tmp_path):
    assert _render(tmp_path, {"excluded": False, "unreachable": False}) == {"chip": None, "retry": None}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_unreachable_battery_gets_the_chip_but_no_retry(tmp_path):
    shown = _render(tmp_path, {"excluded": True, "unreachable": True})
    assert shown == {"chip": "Sin respuesta", "retry": None}
