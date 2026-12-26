"""Values of the Control sliders follow the language, like the rest of the panel."""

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
const inst = Object.create(ctx.__cls.prototype);
inst._lang = () => process.argv[3];
console.log(JSON.stringify([
  inst._fmtCtlNum("6.0", 0.5, "h"), inst._fmtCtlNum("6900", 50, "W"), inst._fmtCtlNum("unknown", 1, "W"),
]));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("es", ["6,0 h", "6900 W", "— W"]),
        ("en", ["6.0 h", "6,900 W", "— W"]),
        ("de", ["6,0 h", "6.900 W", "— W"]),
    ],
)
def test_control_numbers_follow_the_language(tmp_path, lang, expected):
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL), lang],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    assert json.loads(out.strip().splitlines()[-1]) == expected
