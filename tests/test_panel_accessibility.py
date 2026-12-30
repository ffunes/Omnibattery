"""Panel: names for screen readers, one Tab stop in the chart, the tab in the address."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND = Path("custom_components/omnibattery/frontend").resolve()
PANEL = FRONTEND / "marstek-panel.js"

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = {
  HTMLElement: class {},
  customElements: { get: () => null, define: () => {} },
  document: {}, window: {}, console, location: { hash: "" },
};
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel; this.__secs = SYS_SECTIONS;", ctx);
const p = Object.create(ctx.__cls.prototype);
p._lang2 = () => "es";
const el = () => ({
  attrs: {}, classes: new Set(),
  setAttribute(k, v) { this.attrs[k] = v; },
  classList: { toggle() {} },
});
const out = {};

const sw = el(), range = el();
p._nameControl({ type: "switch", el: sw }, "Modo manual");
p._nameControl({ type: "number", el: range }, "Banda");
p._nameControl({ type: "button" }, "Reevaluar");
p._showSwitch(sw, true);
out.names = [sw.attrs, range.attrs];

const cells = [0, 1, 2].map(() => ({ tabIndex: -1 }));
p._r = { dailyOperation: { cells } };
p._dailyOperationTabStop(cells[1]);
p._dailyOperationTabStop(cells[2]);
out.stops = cells.map((c) => c.tabIndex);

p._tabEls = { resumen: {}, control: {} };
out.tabs = ["#control", "#coche", ""].map((hash) => { ctx.location.hash = hash; return p._hashView(); });

p._hass = { formatEntityState: (_s, o) => `HA:${o}` };
out.options = ["None", "Charge", "Discharge", "manual"].map((o) => p._fmtOption({}, o));

const scan = (keys) => {
  p._hass = { states: Object.fromEntries(keys.map((k) => [k, { state: "1", attributes: {} }])) };
  p._index = () => ({ byKey: new Map(keys.map((k) => [k, [k]])) });
  return p._sysScan(ctx.__secs).sections.map((s) => s.sec.tk);
};
out.noPd = [
  scan(["no_pd_mode", "no_pd_command_delay", "pd_controller_kp"]),
  scan(["no_pd_command_delay", "pd_controller_kp"]),
];
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = tmp_path_factory.mktemp("panel") / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    run = subprocess.run(
        ["node", str(script), str(PANEL)], capture_output=True, text=True, check=True, encoding="utf-8",
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_controls_have_a_name_and_switches_say_if_they_are_on(out):
    assert out["names"] == [
        {"aria-label": "Modo manual", "role": "switch", "aria-checked": "true"},
        {"aria-label": "Banda"},
    ]


def test_the_daily_chart_has_one_tab_stop(out):
    assert out["stops"] == [-1, -1, 0]


def test_the_tab_comes_from_the_address_only_when_it_exists(out):
    assert out["tabs"] == ["control", None, None]


def test_force_mode_options_are_translated_on_screen(out):
    assert out["options"] == ["Ninguno", "Carga", "Descarga", "HA:manual"]


def test_the_no_pd_card_needs_its_switch(out):
    assert out["noPd"] == [["secPd", "secNoPd"], ["secPd"]]


def test_images_and_fonts_come_with_the_integration():
    source = PANEL.read_text(encoding="utf-8")
    images = set(re.findall(r'"(home-scene[^"]+)"', source))
    fonts = {f"fonts/{name}" for name in re.findall(r'"([\w-]+\.woff2)"', source)}
    assert (len(images), len(fonts)) == (4, 2)
    for name in images | fonts:
        assert (FRONTEND / name).is_file(), name
    assert "googleapis" not in source
