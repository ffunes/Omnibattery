"""The app bar palette button cycles the accent hue and remembers it."""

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
const store = {};
const ctx = {
  HTMLElement: class {
    constructor() { this.props = {}; this.style = { setProperty: (k, v) => { this.props[k] = v; } }; }
    attachShadow() {}
    setAttribute() {}
  },
  customElements: { get: () => null, define: () => {} },
  document: { createElement: () => ({ setAttribute() {}, addEventListener(_e, fn) { this.click = fn; } }) },
  localStorage: { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
  window: {}, console,
};
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);

const hue = (p) => { p._applyTheme(); return p.props["--accent-h"]; };
const panel = new ctx.__cls();
const seen = [hue(panel)];
const button = panel._accentButton();
for (let i = 0; i < 6; i++) { button.click(); seen.push(panel.props["--accent-h"]); }
button.click();
const reloaded = hue(new ctx.__cls());
store["omnibattery:accent-hue"] = "junk";
console.log(JSON.stringify({ seen, reloaded, invalid: hue(new ctx.__cls()) }));
"""


def test_text_uses_the_colours_made_for_text():
    # The plain accent on white is 1.9:1. Only the label over the dark photo keeps it.
    source = PANEL.read_text(encoding="utf-8")
    plain = [line for line in source.splitlines() if re.search(r"[; {]color: var\(--accent\)", line)]
    assert len(plain) == 1 and ".hub-self" in plain[0]
    for theme in ("dark", "light"):
        block = source[source.index(f':host([data-theme="{theme}"]) {{'):].split("}")[0]
        for token in ("accent", "battery", "grid", "warn", "orange", "bad"):
            assert f"--{token}-text:" in block, (theme, token)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_accent_cycles_persists_and_ignores_invalid_values(tmp_path):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL)],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    assert json.loads(out.strip().splitlines()[-1]) == {
        "seen": ["155", "200", "245", "300", "345", "58", "155"],
        "reloaded": "200",
        "invalid": "155",
    }
