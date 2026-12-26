"""Control tab canvas: the shipped _gridBox and _packCanvas, run in Node.

Cards are sized in whole grid columns and rows; each falls until it rests on a
card it overlaps horizontally. The layout must never overlap two cards, never
leave a card hanging above a gap, keep every card on the column grid, and fold
to one column when the panel is narrower than one default card.
"""

import json
import re
import shutil
import subprocess
from itertools import combinations
from pathlib import Path

from custom_components import omnibattery

PANEL = Path(omnibattery.__file__).parent / "frontend/marstek-panel.js"
GAP = 18
COL = 170
ROW = 40
CARD_W = 4 * COL - GAP  # 662
WIDTH_4K = 3072 - 256 - 16 - 2 * 30  # 4K at 125 %, sidebar open, scrollbar, padding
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
const { fn, args } = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(Panel.prototype[fn](...args)));
})().catch((err) => { console.error(err); process.exit(1); });
"""

# Heights of real Control cards, roughly: short switch cards next to tall ones.
HEIGHTS = [120, 640, 210, 380, 150, 900, 260, 170, 520, 140, 330, 200]


def _call(fn, *args):
    node = shutil.which("node")
    assert node, "Node is required to execute the shipped frontend"
    result = subprocess.run(
        [node, "--experimental-vm-modules", "-e", HARNESS, str(PANEL)],
        input=json.dumps({"fn": fn, "args": args}),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _pack(items, width):
    return _call("_packCanvas", items, width)


def _box(g, natural_h, width):
    return _call("_gridBox", g, natural_h, width)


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
    width = WIDTH_4K
    assert 16 * COL - GAP <= width  # 16 grid columns: four default cards
    placed = _pack([{"x": None, "w": CARD_W, "h": h} for h in HEIGHTS], width)
    _assert_valid(placed, width)
    assert sorted({c["x"] for c in placed}) == [0, 680, 1360, 2040]
    # a tall card does not push the short cards of the other columns down
    assert max(c["y"] for c in placed[:4]) == 0


def test_a_laptop_shows_two_columns_of_narrower_cards():
    # 1440 px laptop with the sidebar open, and a 1280 px panel: 6 and 7 columns
    for width in (1124, 1220):
        box = _box({}, 99, width)
        assert (box["w"], box["folded"]) == (3 * COL - GAP, False)
        placed = _pack([{"x": None, "w": box["w"], "h": h} for h in HEIGHTS], width)
        _assert_valid(placed, width)
        assert {c["x"] for c in placed} == {0, 3 * COL}
        # a size the user saved is not changed
        assert _box({"w": 4}, 99, width)["w"] == CARD_W
    # one column less or more: the default card stays at four
    assert _box({}, 99, 5 * COL)["w"] == CARD_W
    assert _box({}, 99, 8 * COL)["w"] == CARD_W


def test_narrow_panel_folds_to_one_column_without_losing_cards():
    items = [{"x": 1356, "w": 900, "h": h} for h in HEIGHTS]
    placed = _pack(items, 400)
    _assert_valid(placed, 400)
    assert {(c["x"], c["w"]) for c in placed} == {(0, 400)}
    assert [c["y"] for c in placed] == sorted(c["y"] for c in placed)


def test_saved_places_are_kept_and_clamped_into_the_panel():
    items = [
        {"x": 0, "w": 1342, "h": 300},  # spans two default cards
        {"x": 680, "w": CARD_W, "h": 200},  # under the wide card's right half
        {"x": 0, "w": CARD_W, "h": 100},  # under its left half: fills that gap
        {"x": 5000, "w": CARD_W, "h": 250},  # saved on a wider screen
    ]
    placed = _pack(items, 2000)
    _assert_valid(placed, 2000)
    assert [(c["x"], c["y"]) for c in placed[:3]] == [(0, 0), (680, 318), (0, 318)]
    assert placed[3]["x"] == 2000 - CARD_W


def test_a_card_dropped_almost_touching_another_stacks_below_it():
    placed = _pack([{"x": 0, "w": CARD_W, "h": 300}, {"x": 665, "w": CARD_W, "h": 100}], 2000)
    _assert_valid(placed, 2000)
    assert placed[1]["y"] == 300 + GAP


def test_a_wide_card_without_a_place_stays_on_the_column_grid():
    # 5 columns wide on a panel of 13: the third default column would not fit it
    width = 13 * COL - GAP
    items = [{"x": None, "w": 5 * COL - GAP, "h": h} for h in (300, 100, 200, 50)]
    placed = _pack(items, width)
    _assert_valid(placed, width)
    assert all(c["x"] % COL == 0 for c in placed)


def test_sizes_are_whole_columns_and_rows():
    # one-switch card (99 px of controls): default 4 columns, rounded up to 3 rows
    box = _box({}, 99, WIDTH_4K)
    assert (box["w"], box["h"], box["fixed"], box["x"]) == (CARD_W, 3 * ROW - GAP, False, None)
    # 5 x 7 saved, in column 2: kept, even when the controls need more (they scroll)
    box = _box({"c": 2, "w": 5, "h": 7}, 591, WIDTH_4K)
    assert (box["x"], box["w"], box["h"], box["fixed"]) == (2 * COL, 5 * COL - GAP, 7 * ROW - GAP, True)
    # ...or less
    assert _box({"h": 9}, 99, WIDTH_4K)["h"] == 9 * ROW - GAP


def test_saved_sizes_are_clamped_and_invalid_ones_ignored():
    width = 13 * COL - GAP
    box = _box({"c": 11, "w": 20, "h": 1}, 99, width)
    assert box["w"] == 13 * COL - GAP and box["x"] == 0  # width capped, column pulled back
    assert box["h"] == 3 * ROW - GAP and not box["fixed"]  # below the minimum: automatic
    box = _box({"c": 10, "w": 4}, 99, width)
    assert box["x"] == 9 * COL  # the card would stick out: moved left to fit
    assert _box({"c": "x", "w": 4.5, "h": None}, 99, width)["w"] == CARD_W


def test_panel_narrower_than_one_card_shows_cards_full_width():
    box = _box({"c": 8, "w": 6, "h": 5}, 99, 640)
    assert (box["x"], box["w"], box["folded"]) == (0, 640, True)
    assert box["h"] == 5 * ROW - GAP


def test_control_keeps_its_storage_keys_and_each_tab_has_its_own():
    # Layouts saved before the Batteries and Car tabs joined the canvas stay valid.
    assert _call("_ctlGeoKey") == "omnibattery:control-grid"
    assert _call("_ctlOrderKey") == "omnibattery:control-order"
    source = PANEL.read_text(encoding="utf-8")
    assert 'this._view === "baterias" ? "batteries" : this._view === "coche" ? "car" : "control"' in source
    # the px layout of the first canvas version is the Control tab's only
    assert 'this._ctlScope() === "control" && JSON.parse(localStorage.getItem("omnibattery:control-cards"))' in source


def test_battery_and_car_cards_use_the_control_canvas():
    source = PANEL.read_text(encoding="utf-8")

    def method(signature):
        body = source[source.index(signature):]
        return body[: body.index("\n  }\n")]

    for view in ("_renderBaterias() {", "_renderCoche() {"):
        assert "return this._canvasView(" in method(view), view
    shared = method("_canvasView(grid) {")
    assert "this._initCanvas(grid)" in shared and "this._buildArrangeBar(grid)" in shared
    # both cards keep their content in the body the canvas measures and scrolls
    for card in ("_buildBatteryCard(b) {", "_buildChargerCard(c) {"):
        assert 'body.className = "card-body"' in method(card), card
    assert 'card.querySelector(":scope > .card-body") || card.querySelector(".bat-ctl-grid")' in method("_canvasBody(card) {")


def test_every_control_card_has_a_place_in_the_default_order():
    source = PANEL.read_text(encoding="utf-8")
    sections = source[source.index("const SYS_SECTIONS = [") : source.index("const DEFAULT_SYS_ORDER = [")]
    order = source[source.index("const DEFAULT_SYS_ORDER = [") :]
    order = re.findall(r'"(\w+)"', order[: order.index("];")])
    assert sorted(order) == sorted(re.findall(r'\n    tk: "(\w+)"', sections))
    assert order[:2] == ["secManual", "secVacation"]
    assert order[-2:] == ["secPhaseProtection", "secOffgridMeter"]
    assert sections.count('key: "vacation_mode"') == 1
