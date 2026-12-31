"""The accent color: presets and any picked color, on the Control tab's Appearance card."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()

LANGS = ("en", "es", "ca", "de", "fr", "nl")

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const store = {};
// Just enough DOM for the picker: attributes, children, classes and listeners.
const element = (tag) => ({
  tag, attrs: {}, children: [], on: {}, classes: new Set(), style: { setProperty() {} },
  setAttribute(k, v) { this.attrs[k] = v; },
  addEventListener(e, fn) { this.on[e] = fn; },
  appendChild(c) { this.children.push(c); return c; },
  get classList() { return { toggle: (c, on) => (on ? this.classes.add(c) : this.classes.delete(c)) }; },
});
const ctx = {
  HTMLElement: class {
    constructor() { this.props = {}; this.style = { setProperty: (k, v) => { this.props[k] = v; } }; }
    attachShadow() {}
    setAttribute() {}
  },
  customElements: { get: () => null, define: () => {} },
  document: { createElement: element },
  localStorage: { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
  window: {}, console,
};
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel; this.__hc = hexToHueChroma;", ctx);

const KEY = "omnibattery:accent-hue";
const theme = (p) => { p._applyTheme(); return [p.props["--accent-h"], p.props["--accent-c"]]; };
const reload = (saved) => { if (saved !== undefined) store[KEY] = saved; return theme(new ctx.__cls()); };
const panel = new ctx.__cls();
panel._hass = { locale: { language: "en" } };
const out = { first: theme(panel) };
const row = panel._accentPicker();
const dots = row.children.slice(0, -1);
const custom = row.children.at(-1);
const input = custom.children.at(-1);
const pressed = () => dots.map((d) => d.attrs["aria-pressed"] === "true");
out.names = dots.map((d) => d.attrs["aria-label"]);
out.presets = dots.map((d) => { d.on.click(); return [panel.props["--accent-h"], pressed().indexOf(true), store[KEY]]; });
out.presetReloaded = reload();
input.value = "#ff0000";
input.on.input();
out.ring = [null, 10, 30, 50, 100].map((soc) => panel._socColor(soc));
out.custom = { saved: store[KEY], pressed: pressed().includes(true), on: custom.classes.has("on"), now: theme(panel), reloaded: reload() };
dots[0].on.click();
out.customOffAgain = custom.classes.has("on");
out.hues = Object.fromEntries(["#ff0000", "#00ff00", "#0000ff", "#808080", "#000000"].map((h) => [h, ctx.__hc(h)]));
out.invalid = ["junk", "#12", "#gggggg", "", "red; color: red"].map(reload);
console.log(JSON.stringify(out));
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


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = tmp_path_factory.mktemp("accent") / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["node", str(script), str(PANEL)],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_a_preset_is_applied_marked_and_remembered(run):
    assert run["first"] == ["155", "0.15"]
    assert run["names"] == ["Green", "Turquoise", "Blue", "Purple", "Pink", "Orange"]
    hues = ["155", "200", "245", "300", "345", "58"]
    # the same saved values as the old palette button, so a choice made with it stays
    assert run["presets"] == [[hue, i, hue] for i, hue in enumerate(hues)]
    assert run["presetReloaded"] == ["58", "0.15"]


def test_any_color_can_be_picked_and_is_remembered(run):
    custom = run["custom"]
    assert custom["saved"] == "#ff0000"
    assert custom["on"] and not custom["pressed"]
    assert custom["now"] == custom["reloaded"]
    assert float(custom["now"][0]) == pytest.approx(29.2, abs=0.1)
    assert run["customOffAgain"] is False


def test_a_picked_color_gives_its_hue_with_limited_chroma(run):
    # Reference OKLCH hues of the sRGB primaries.
    for color, hue in {"#ff0000": 29.2, "#00ff00": 142.5, "#0000ff": 264.1}.items():
        assert run["hues"][color]["hue"] == pytest.approx(hue, abs=0.1)
        assert run["hues"][color]["chroma"] == 0.15
    for gray in ("#808080", "#000000"):
        assert run["hues"][gray]["chroma"] == pytest.approx(0, abs=1e-4)


def test_an_invalid_saved_value_falls_back_to_green(run):
    assert run["invalid"] == [["155", "0.15"]] * 5


def test_the_charge_ring_does_not_use_the_accent(run):
    # With a red accent, a full battery must not look like a low one.
    unknown, low, mid, half, full = run["ring"]
    assert unknown == half == full == "var(--battery)"
    assert len({low, mid, full}) == 3
    source = PANEL.read_text(encoding="utf-8")
    assert re.search(r"--battery: oklch\([\d. ]+\);", source)  # a fixed color
    assert not re.search(r'class="ring-fg"[^>]*var\(--accent\)', source)


def test_the_padlock_covers_the_color_buttons():
    source = PANEL.read_text(encoding="utf-8")
    rule = next(line for line in source.splitlines() if ".ctl-root.sliders-locked :is(" in line)
    assert ".accent-dot" in rule and "pointer-events: none" in rule


def test_the_picker_is_on_the_control_tab_and_not_in_the_app_bar():
    source = PANEL.read_text(encoding="utf-8")
    bar = source[source.index("  _renderAppbar() {"):].split("\n  }\n")[0]
    assert "accent" not in bar.lower() and "palette" not in bar
    assert "cardByTk.secAppearance = this._buildAppearanceCard();" in source
    assert '"secAppearance",\n];' in source  # last in the default order


def test_every_language_has_the_texts():
    source = PANEL.read_text(encoding="utf-8")
    for key in ("accentColor", "accentCustom", "accentGreen", "accentOrange"):
        assert len(re.findall(rf"\b{key}: \"[^\"]+\"", source)) == len(LANGS), key
    # the card's title and its help
    assert len(re.findall(r'\bsecAppearance: "[^"]+"', source)) == 2 * len(LANGS)
