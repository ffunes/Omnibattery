"""Battery card: time left until the battery stops charging (#596)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

# Feeds the battery's states through the model, then one patch every 2 s.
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
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel; this.__t = 1e12; Date.now = () => this.__t;", ctx);

const { bat, powers, weekly, lang } = JSON.parse(process.argv[3]);
const states = {}, entities = {};
const add = (id, tk, dev, state, attributes = {}) => {
  states[id] = { entity_id: id, state: String(state), attributes };
  entities[id] = { entity_id: id, platform: "omnibattery", translation_key: tk, device_id: dev };
};
if (weekly) add("sensor.weekly", "weekly_full_charge", "sys", weekly.state, { batteries: weekly.batteries });
const inst = Object.create(ctx.__cls.prototype);
Object.assign(inst, {
  _panelConfig: {},
  // The user renamed the device: the weekly sensor lists it by its registry name.
  _hass: { states, entities, devices: { d1: { name: "Venus 1", name_by_user: "Garage" } } },
  _lang: () => lang,
});
const r = {};
console.log(JSON.stringify(powers.map((power) => {
  for (const [key, state] of Object.entries({ ...bat, "sensor.ac_power": -power }))
    add(key, key.split(".")[1], "d1", state);
  ctx.__t += 2000;
  return inst._timeToFull(r, inst._batteryModel()[0]);
})));
"""

BATTERY = {
    "sensor.battery_soc": 40,
    "sensor.battery_total_energy": 5,
    "number.charging_cutoff_capacity": 90,
}


def _shown(tmp_path, powers=(2000, 2000), *, weekly=None, lang="en", **changes):
    """Text after every reading; a changed key is given without its domain."""
    bat = {k: changes.get(k.split(".")[1], v) for k, v in BATTERY.items()}
    script = tmp_path / "harness.js"
    script.write_text(HARNESS, encoding="utf-8")
    case = {
        "bat": {k: v for k, v in bat.items() if v is not None},
        "powers": list(powers), "weekly": weekly, "lang": lang,
    }
    out = subprocess.run(
        ["node", str(script), str(PANEL), json.dumps(case)],
        capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def _text(tmp_path, **kwargs):
    return _shown(tmp_path, **kwargs)[-1]


def test_counts_to_the_maximum_soc_and_names_it(tmp_path):
    # 50 % of 5 kWh at 2 kW = 75 min
    assert _text(tmp_path) == "90% in 1 h 15 min"
    assert _text(tmp_path, lang="nl") == "90% over 1 u 15 min"


def test_full_when_the_maximum_is_100_or_the_battery_has_none(tmp_path):
    assert _text(tmp_path, charging_cutoff_capacity=100) == "Full in 1 h 30 min"
    assert _text(tmp_path, charging_cutoff_capacity=None) == "Full in 1 h 30 min"


@pytest.mark.parametrize(("state", "entry", "expected"), [
    ("charging", {"soc": 40}, "Full in 1 h 30 min"),
    ("charging", {"skipped_last_full": "2026-12-22"}, "90% in 1 h 15 min"),
    ("complete", {"soc": 40}, "90% in 1 h 15 min"),
])
def test_a_running_weekly_charge_raises_the_target(tmp_path, state, entry, expected):
    assert _text(tmp_path, weekly={"state": state, "batteries": {"Venus 1": entry}}) == expected


@pytest.mark.parametrize("changes", [
    {"powers": (0, 0)},
    {"powers": (-800, -800)},
    {"powers": (31, 31)},  # 80 h
    {"battery_soc": 90},
    {"battery_soc": "unavailable"},
    {"battery_total_energy": 0},
    {"battery_total_energy": "unknown"},
])
def test_nothing_when_it_makes_no_sense(tmp_path, changes):
    assert _text(tmp_path, **changes) == ""


def test_last_minutes_never_read_zero(tmp_path):
    assert _text(tmp_path, battery_soc=89.9) == "90% in 5 min"


def test_power_swings_do_not_move_the_text(tmp_path):
    shown = _shown(tmp_path, powers=[2000] * 30 + [1200, 2800] * 30)
    assert set(shown[1:]) == {"90% in 1 h 15 min"}


def test_a_long_pause_forgets_the_old_power(tmp_path):
    # The new charge starts at a few watts: they must not count for the whole pause.
    shown = _shown(tmp_path, powers=[500] * 30 + [0] * 900 + [250] * 3 + [2000] * 30)
    assert shown[29] == "90% in 5 h"
    assert shown[-1] in ("90% in 1 h 15 min", "90% in 1 h 30 min")
