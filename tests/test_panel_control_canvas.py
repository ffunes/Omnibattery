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
const { fn, args, viewport, arranged, savings } = JSON.parse(fs.readFileSync(0, 'utf8'));
// a viewport width = the Overview tab, whose layout depends on it
context.window = { innerWidth: viewport };
const panel = Object.assign(Object.create(Panel.prototype), { _ctlGeo: {}, _arrangeMode: arranged },
  viewport ? { _view: 'resumen' } : {});
panel._ctlCanvas = {};
panel._cards = { savings: { hidden: savings === 'no data',
  parentNode: savings === 'hidden by the user' ? {} : panel._ctlCanvas } };
process.stdout.write(JSON.stringify(panel[fn](...args)));
})().catch((err) => { console.error(err); process.exit(1); });
"""

# Heights of real Control cards, roughly: short switch cards next to tall ones.
HEIGHTS = [120, 640, 210, 380, 150, 900, 260, 170, 520, 140, 330, 200]


def _call(fn, *args, viewport=None, arranged=False, savings="shown"):
    node = shutil.which("node")
    assert node, "Node is required to execute the shipped frontend"
    result = subprocess.run(
        [node, "--experimental-vm-modules", "-e", HARNESS, str(PANEL)],
        input=json.dumps({"fn": fn, "args": args, "viewport": viewport, "arranged": arranged,
                          "savings": savings}),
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
    assert '{ resumen: "overview", baterias: "batteries", coche: "car" }[this._view] || "control"' in source
    assert _call("_ctlGeoKey", viewport=1440) == "omnibattery:overview-grid"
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


def test_arrange_buttons_live_in_the_app_bar_and_never_pile_up():
    # Above the cards they left a gap in every tab. A view rebuilt in place
    # (hidden card, new battery) must replace them, not add a second pair.
    source = PANEL.read_text(encoding="utf-8")
    body = source[source.index("  _buildArrangeBar(stack) {"):]
    body = body[: body.index("\n  }\n")]
    assert "this._barSlot.replaceChildren(" in body
    assert "bar.appendChild(btn)" not in body
    assert ".ctl-root:not(.arranging) > .ctl-bar { display: none; }" in source


def test_every_control_card_has_a_place_in_the_default_order():
    source = PANEL.read_text(encoding="utf-8")
    sections = source[source.index("const SYS_SECTIONS = [") : source.index("const DEFAULT_SYS_ORDER = [")]
    order = source[source.index("const DEFAULT_SYS_ORDER = [") :]
    order = re.findall(r'"(\w+)"', order[: order.index("];")])
    # Appearance is the panel's own card, with no entities behind it
    assert sorted(order) == sorted([*re.findall(r'\n    tk: "(\w+)"', sections), "secAppearance"])
    assert order[:2] == ["secManual", "secVacation"]
    assert order[-3:] == ["secPhaseProtection", "secOffgridMeter", "secAppearance"]
    assert sections.count('key: "vacation_mode"') == 1


# --- Overview: the same canvas on ten columns that always fill the width


def _overview_defaults():
    source = PANEL.read_text(encoding="utf-8")
    table = source[source.index("const OVERVIEW_GEO = {") :]
    table = table[: table.index("};")]
    return {
        tk: {"c": int(c), "w": int(w), "half": bool(half)}
        for tk, c, w, half in re.findall(r"(\w+): \{ c: (\d+), w: (\d+)(, half: true)? \}", table)
    }


# Natural heights on a 1440 px laptop: the free one is the power chart's.
OVERVIEW_H = {"soc": 444, "dailyOperation": 357, "flow": 319, "savings": 420, "daily": 485, "weekly": 220, "socToday": 246, "power": 226}


def _overview(geo, order, width, viewport):
    boxes = [_call("_gridBox", geo[tk], OVERVIEW_H[tk], width, viewport=viewport) for tk in order]
    placed = _call("_packCanvas", boxes, width, viewport=viewport)
    _assert_valid(placed, width)
    return dict(zip(order, placed, strict=True))


def test_overview_default_layout_reaches_both_edges_at_any_width():
    geo = _overview_defaults()
    assert list(geo) == list(OVERVIEW_H)
    for width in (1011, 1114, 1604, 2756):
        cards = _overview(geo, list(geo), width, viewport=1440)
        for wide in ("soc", "dailyOperation"):
            assert (cards[wide]["x"], cards[wide]["w"]) == (0, width)
        assert cards["flow"]["x"] == cards["savings"]["x"] == 0
        for last in ("weekly", "socToday", "power"):
            assert cards[last]["x"] + cards[last]["w"] == width
        # neighbours are one gap apart, and the charts start level with the flow
        assert cards["flow"]["w"] + GAP == cards["daily"]["x"] == cards["power"]["x"]
        assert cards["daily"]["x"] + cards["daily"]["w"] + GAP == cards["weekly"]["x"]
        assert cards["flow"]["y"] == cards["daily"]["y"] == cards["weekly"]["y"]
        # SOC today fits under the weekly chart, next to today's energy
        assert cards["socToday"]["y"] == cards["weekly"]["y"] + cards["weekly"]["h"] + GAP
        assert cards["power"]["y"] - cards["daily"]["y"] - cards["daily"]["h"] - GAP <= 1


def test_overview_moving_the_plan_to_the_end_brings_the_flow_up():
    # #1114: the flow right under the status card, with the charts next to it
    geo = _overview_defaults()
    order = [tk for tk in geo if tk != "dailyOperation"] + ["dailyOperation"]
    cards = _overview(geo, order, 1114, viewport=1440)
    assert cards["flow"]["y"] == cards["daily"]["y"] == OVERVIEW_H["soc"] + GAP
    assert cards["dailyOperation"]["y"] == max(c["y"] for c in cards.values())


def test_soc_today_shows_next_to_the_cost_card_and_takes_its_place_without_it():
    # It used to show only while there was no cost card.
    source = PANEL.read_text(encoding="utf-8")
    assert '["weekly", c.weekly], ["socToday", c.mini]' in source
    under_weekly = {"c": 7, "w": 3, "half": True}
    under_flow = {"c": 0, "w": 4, "half": True}
    for savings, saved, place in (
        ("shown", None, under_weekly),
        ("no data", None, under_flow),
        ("hidden by the user", None, under_flow),
        # moved by the user: the column is theirs, whatever the cost card does
        ("shown", 0, under_flow),
        ("hidden by the user", 7, under_weekly),
    ):
        got = _call("_overviewPlace", "socToday", saved, viewport=1440, savings=savings)
        assert got == place, (savings, saved)
    assert _call("_overviewPlace", "flow", None, viewport=1440) == {"c": 0, "w": 4}


def test_overview_cards_can_be_hidden_like_the_control_ones():
    # each tab its own list, and the one Control had stays valid
    assert _call("_ctlHiddenKey") == "omnibattery:control-hidden"
    assert _call("_ctlHiddenKey", viewport=1440) == "omnibattery:overview-hidden"
    source = PANEL.read_text(encoding="utf-8")
    assert 'this._ctlScope() === "overview" && this._parkHiddenCards(grid)' in source
    # the card is locked while arranging, its eye is not
    eye = source[source.index("      .ctl-hide-btn { display: none;"):]
    assert "pointer-events: auto;" in eye[: eye.index("}")]
    # the diagram built anew by its v1/v2 toggle keeps the eye
    assert 'fresh.querySelector(".card-head").append(card.querySelector(".ctl-hide-btn"))' in source
    for key in ("ctlHide:", "ctlShow:", "ctlHidden:"):
        assert source.count(key) == source.count("ctlArrange:"), key


def test_overview_on_a_tablet_and_a_phone_only_keeps_the_order():
    # a place and a width saved on a wide window are not used on a narrow one
    geo = {tk: {**g, "c": 5, "w": 4} for tk, g in _overview_defaults().items()}
    tablet = _overview(geo, list(geo), 840, viewport=900)
    assert {tk for tk, c in tablet.items() if c["w"] != 840} == {"daily", "weekly", "socToday"}
    assert tablet["daily"]["y"] == tablet["weekly"]["y"]
    assert tablet["weekly"]["x"] + tablet["weekly"]["w"] == 840
    phone = _overview(geo, list(geo), 362, viewport=390)
    assert {c["w"] for c in phone.values()} == {362}
    assert [c["y"] for c in phone.values()] == sorted(c["y"] for c in phone.values())


def test_overview_cards_are_never_shorter_than_what_they_show():
    # as it comes, a card is as tall as what it shows: not rounded up to whole rows
    assert _call("_gridBox", {"c": 0, "w": 4}, 301, 1114, viewport=1440)["h"] == 301
    for saved, rows in ((None, 8), (5, 8), (10, 10)):
        box = _call("_gridBox", {"c": 0, "w": 4, "h": saved}, 301, 1114, viewport=1440, arranged=True)
        assert (box["h"], box["rows"], box["fixed"]) == (rows * ROW - GAP, rows, saved is not None)


def test_overview_cards_of_the_same_rows_are_equally_tall_once_arranged():
    # 444, 467 and 480 px all read "10" when only the size label was in rows
    status, flow, energy = (
        _call("_gridBox", {"c": 0, "w": 3}, h, 2372, viewport=2703, arranged=True) for h in (444, 467, 480)
    )
    assert (status["rows"], status["h"]) == (12, 462)
    assert flow["h"] == energy["h"] == 502
    assert _call("_gridBox", {"c": 0, "w": 5, "h": 13}, 444, 2372, viewport=2703, arranged=True)["h"] == flow["h"]


def test_overview_cards_grow_to_close_the_holes_without_moving():
    placed = [
        {"x": 0, "y": 0, "w": 400, "h": 700},
        {"x": 418, "y": 0, "w": 300, "h": 200},  # chart with a card under it
        {"x": 418, "y": 503, "w": 618, "h": 100},  # chart at the end: down to 700
        {"x": 736, "y": 0, "w": 300, "h": 485},
    ]
    inf = 10**9
    assert _call("_fillCanvas", placed, [120, inf, inf, 120]) == [700, 485, 197, 485]
    # a text card lines up, but does not become an empty box; a set height is kept
    assert _call("_fillCanvas", placed, [120, 120, 120, 120]) == [700, 200, 197, 485]
    assert _call("_fillCanvas", placed, [0, 0, 0, 0]) == [700, 200, 100, 485]


def test_overview_cards_go_down_to_two_columns_where_they_fit():
    # 2372 px: two columns are 460 px; 1114 px: 209 px, too few for the ring
    for width, cols in ((2372, 2), (1604, 2), (1114, 3)):
        assert _call("_ctlGrid", width, viewport=1440)["min"] == cols
        box = _call("_gridBox", {"c": 0, "w": 2}, 301, width, viewport=1440, arranged=True)
        assert box["w"] == round(cols * (width + GAP) / 10) - GAP
        assert box["w"] >= 290


# --- Moving a card: the whole gesture, on three stacked Overview cards of a phone

DRAG_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const el = (props = {}) => ({ style: {}, dataset: {}, on: {}, children: [], hidden: false, isConnected: true,
  classList: { add() {}, remove() {}, toggle() {}, contains: (c) => c === "card" },
  addEventListener(k, fn) { this.on[k] = fn; },
  removeEventListener(k) { delete this.on[k]; },
  setPointerCapture() {},
  prepend(c) { this.children.unshift(c); },
  appendChild(c) { this.children = [...this.children.filter((x) => x !== c), c]; return c; },
  ...props });
const saved = {};
let frame = () => {};
const ctx = vm.createContext({
  HTMLElement: class {},
  customElements: { get: () => null, define: () => {} },
  document: { createElement: () => el() },
  localStorage: { getItem: (k) => saved[k] ?? null, setItem: (k, v) => { saved[k] = v; } },
  requestAnimationFrame: (fn) => { frame = fn; },
  ResizeObserver: class { observe() {} },
  window: { innerWidth: 390 }, console,
});
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);

const [gesture, arrange] = JSON.parse(process.argv[3]);
let scrollTop = 200;
const main = el({ getBoundingClientRect: () => ({ top: 60, bottom: 844 }) });
Object.defineProperty(main, "scrollTop", { get: () => scrollTop, set: (v) => { scrollTop = Math.max(0, v); } });
const cv = el({ clientWidth: 362, getBoundingClientRect: () => ({ left: 14, top: 100 - scrollTop }) });
Object.defineProperty(cv, "offsetHeight", { get: () => parseFloat(cv.style.height) });
cv.querySelectorAll = () => cv.children;
for (const tk of ["soc", "dailyOperation", "flow"]) {
  const head = el();
  const card = el({ dataset: { tk }, head, offsetWidth: 362, offsetHeight: 302, draggable: arrange,
    querySelector: (sel) => (sel.includes(".card-head") ? head : null),
    getBoundingClientRect: () => ({ left: 14, top: 100 - scrollTop + parseFloat(card.style.top) }) });
  cv.appendChild(card);
}
const panel = Object.assign(Object.create(ctx.__cls.prototype),
  { _view: "resumen", _arrangeMode: arrange, _main: main, _r: {}, _t: (k) => k });
panel._initCanvas(cv);
panel._layoutCanvas();

const flow = cv.children[2]; // 540 px down the screen, the other two above it
const at = (clientY) => ({ clientX: 34, clientY, pointerId: 1, isPrimary: true, pointerType: gesture,
  preventDefault() {}, dataTransfer: { setData() {} } });
const order = () => JSON.parse(saved["omnibattery:overview-order"] || "null");
const out = {};
if (gesture === "drag") {
  flow.on.dragstart(at(560));
  cv.on.dragover(at(220));
  flow.on.dragend();
} else {
  const handle = flow.head.children[0];
  const carry = (...ys) => {
    handle.on.pointerdown(at(ys.shift()));
    out.nativeDrag = flow.draggable;
    for (const y of ys) handle.on.pointermove?.(at(y));
    out.followed ??= flow.style.translate;
    for (let i = 0; i < 60; i++) frame();
    handle.on.lostpointercapture?.();
  };
  carry(560, 220);
  Object.assign(out, { near: order(), scroll: scrollTop, draggable: flow.draggable, dropped: flow.style.translate });
  // from where it is now, up to the top edge of the page
  if (out.near) carry(240, 70);
  out.end = scrollTop;
  scrollTop = 200;
  frame(); // the gesture is over: the page stays
  out.left = scrollTop;
}
console.log(JSON.stringify({ ...out, order: order() }));
"""


def _move_flow(tmp_path, gesture, arrange=True):
    script = tmp_path / "harness.js"
    script.write_text(DRAG_HARNESS, encoding="utf-8")
    result = subprocess.run(
        ["node", str(script), str(PANEL), json.dumps([gesture, arrange])],
        capture_output=True, text=True, check=False, encoding="utf-8", timeout=10,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_mouse_moves_a_card_by_dragging_it(tmp_path):
    assert _move_flow(tmp_path, "drag")["order"] == ["soc", "flow", "dailyOperation"]


def test_a_finger_moves_a_card_by_its_handle(tmp_path):
    # #1114: a finger on a card scrolls the page and sends none of the mouse's drag events
    got = _move_flow(tmp_path, "touch")
    assert (got["near"], got["scroll"]) == (["soc", "flow", "dailyOperation"], 200)
    # it is drawn under the finger (300 px down), not in the place it would take (320)
    assert (got["followed"], got["dropped"]) == ("0px -20px", "")
    # at the edge the page follows the finger, up to a place that was out of sight
    assert (got["order"], got["end"]) == (["flow", "soc", "dailyOperation"], 0)
    assert got["left"] == 200
    # no native drag starts on top of it, and a mouse can drag the card again after
    assert (got["nativeDrag"], got["draggable"]) == (False, True)


def test_the_handle_does_nothing_for_a_mouse_or_outside_arrange_mode(tmp_path):
    for gesture, arrange in (("mouse", True), ("touch", False)):
        got = _move_flow(tmp_path, gesture, arrange)
        assert (got["order"], got["nativeDrag"]) == (None, arrange)


def test_only_the_handle_and_the_grip_stop_a_finger_from_scrolling():
    source = PANEL.read_text(encoding="utf-8")
    css = source[source.index("/* ===== Control tab ===== */"):]
    rules = dict(re.findall(r"\n      (\S+) \{([^}]*touch-action: none[^}]*)\}", css))
    assert list(rules) == [".ctl-move", ".ctl-resize"]
    # Overview locks what is inside its cards while arranging, but not the handle
    assert "pointer-events: auto" in rules[".ctl-move"]
