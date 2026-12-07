"""Control tab canvas: the shipped _packCanvas, run in Node.

Cards keep their own width and height; each falls until it rests on a card it
overlaps horizontally. The layout must never overlap two cards, never leave a
card hanging above a gap, and fold to one column when the panel is narrow.
"""

import json
import shutil
import subprocess
from itertools import combinations
from pathlib import Path

from custom_components import omnibattery

PANEL = Path(omnibattery.__file__).parent / "frontend/marstek-panel.js"
GAP = 18
CARD_W = 660
HARNESS = r"""
(async () => {
const fs = require('node:fs');
const vm = require('node:vm');
let Panel;
const context = vm.createContext({
  HTMLElement: class {},
  customElements: { get() {}, define(name, cls) { Panel = cls; } },
});
const runtime = new vm.SourceTextModule(fs.readFileSync(process.argv[1], 'utf8'), { context });
await runtime.link(() => { throw new Error('Unexpected external import'); });
await runtime.evaluate();
const { items, width } = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(Panel.prototype._packCanvas(items, width)));
})().catch((err) => { console.error(err); process.exit(1); });
"""

# Heights of real Control cards, roughly: short switch cards next to tall ones.
HEIGHTS = [120, 640, 210, 380, 150, 900, 260, 170, 520, 140, 330, 200]


def _pack(items, width):
    node = shutil.which("node")
    assert node, "Node is required to execute the shipped frontend"
    result = subprocess.run(
        [node, "--experimental-vm-modules", "-e", HARNESS, str(PANEL)],
        input=json.dumps({"items": items, "width": width}),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _near(a, b):
    """Closer than the gap horizontally: these two must stack."""
    return a["x"] < b["x"] + b["w"] + GAP and b["x"] < a["x"] + a["w"] + GAP


def _assert_valid(placed, width):
    for card in placed:
        assert 0 <= card["x"] and card["x"] + card["w"] <= width
    for a, b in combinations(placed, 2):
        if _near(a, b):
            assert a["y"] + a["h"] + GAP <= b["y"] or b["y"] + b["h"] + GAP <= a["y"], (a, b)
    for card in placed:
        rests = card["y"] == 0 or any(
            _near(card, p) and p["y"] + p["h"] + GAP == card["y"] for p in placed
        )
        assert rests, f"card hangs over a gap: {card}"


def test_default_cards_fill_four_columns_on_a_4k_screen():
    width = 3072 - 256 - 16 - 2 * 30  # 4K at 125 %, sidebar open, scrollbar, padding
    placed = _pack([{"x": None, "w": CARD_W, "h": h} for h in HEIGHTS], width)
    _assert_valid(placed, width)
    assert sorted({c["x"] for c in placed}) == [0, 678, 1356, 2034]
    # a tall card does not push the short cards of the other columns down
    assert max(c["y"] for c in placed[:4]) == 0


def test_narrow_panel_folds_to_one_column_without_losing_cards():
    items = [{"x": 1356, "w": 900, "h": h} for h in HEIGHTS]
    placed = _pack(items, 400)
    _assert_valid(placed, 400)
    assert {(c["x"], c["w"]) for c in placed} == {(0, 400)}
    assert [c["y"] for c in placed] == sorted(c["y"] for c in placed)


def test_saved_places_are_kept_and_clamped_into_the_panel():
    items = [
        {"x": 0, "w": 1338, "h": 300},  # spans two default columns
        {"x": 678, "w": 660, "h": 200},  # under the wide card's right half
        {"x": 0, "w": 660, "h": 100},  # under its left half: fills that gap
        {"x": 5000, "w": 660, "h": 250},  # saved on a wider screen
    ]
    placed = _pack(items, 2000)
    _assert_valid(placed, 2000)
    assert [(c["x"], c["y"]) for c in placed[:3]] == [(0, 0), (678, 318), (0, 318)]
    assert placed[3]["x"] == 2000 - 660


def test_a_card_dropped_almost_touching_another_stacks_below_it():
    placed = _pack([{"x": 0, "w": 660, "h": 300}, {"x": 665, "w": 660, "h": 100}], 2000)
    _assert_valid(placed, 2000)
    assert placed[1]["y"] == 300 + GAP
