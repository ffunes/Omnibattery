"""Execute the shipped timeline without replacing its state or rendering methods.

Node provides DOM primitives only. State decoding, delay/action decisions, cell
accessibility, all 144 timeline cells, SVG paths and navigation run unchanged.
"""

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from custom_components import omnibattery

PANEL = Path(omnibattery.__file__).parent / "frontend/marstek-panel.js"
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
const scenario = JSON.parse(fs.readFileSync(0, 'utf8'));
const panel = Object.create(Panel.prototype);
const entityId = 'sensor.test_daily_operation_timeline';
const attrs = { local_date: '2026-10-05', current_index: 8, current_progress: 0.5, ...scenario.attrs };
// Other entities of the integration: { entity_id: { key, state, attributes } }.
const others = Object.entries(scenario.entities || {});
panel._panelConfig = {};
panel._hass = {
  states: scenario.missingEntity ? {} : {
    [entityId]: { entity_id: entityId, state: scenario.state || 'ready', attributes: attrs },
    ...Object.fromEntries(others.map(([id, e]) => [id, { entity_id: id, state: e.state, attributes: e.attributes || {} }])),
  },
  entities: scenario.missingEntity ? {} : {
    [entityId]: { entity_id: entityId, platform: 'omnibattery', translation_key: 'daily_operation_timeline' },
    ...Object.fromEntries(others.map(([id, e]) => [id, { entity_id: id, platform: 'omnibattery', translation_key: e.key }])),
  },
  devices: {}, config: { time_zone: 'UTC' },
  locale: { language: 'en', time_zone: 'server', time_format: '24' },
};
const node = () => ({
  style: {}, attributes: {}, toggles: {}, children: {}, className: '',
  hidden: false, textContent: '', innerHTML: '',
  setAttribute(key, value) { this.attributes[key] = value; },
  removeAttribute(key) { delete this.attributes[key]; },
  querySelector(selector) { return this.children[selector] ||= node(); },
  get classList() { return { toggle: (key, value) => { this.toggles[key] = !!value; } }; },
});
const ref = Object.fromEntries(
  'card badge notice planChecked hourlyBalanceLegend saleLegend holdLegend socMarginLegend solarMarginLegend plannedLoadLegend gridStandbyLegend yAxis socAxis viewport stage tooltip previous next nowMarker nowText priceScale priceHigh priceLow priceLegend priceLegendText exportPriceLegend exportPriceLegendText'
    .split(' ').map(key => [key, node()])
);
ref.card.style.setProperty = () => {};
ref.viewport.clientWidth = 480;
ref.viewport.scrollWidth = ref.stage.scrollWidth = 1440;
ref.viewport.scrollLeft = 0;
ref.scrollState = { manual: false, initialized: false, programmaticUntil: 0 };
ref.now = node();
ref.cells = Array.from({ length: 144 }, node);
ref.paths = Object.fromEntries(
  'solarActual solarForecast consumptionActual consumptionForecast plannedLoad socActual socForecast socMargin solarMargin price exportPrice'
    .split(' ').map(key => [key, node()])
);
panel._r = { dailyOperation: ref };
const snapshot = panel._dailyOperationState();
const indexes = scenario.indexes || [7, 8, 9, 96];
if (scenario.first === 'timeline') panel._patchDailyOperationTimeline();
if (snapshot && scenario.first === 'cell') panel._dailyOperationUpdateCell(snapshot, 8);
const items = snapshot ? indexes.map(index => panel._dailyOperationItem(snapshot, index)) : [];
// Exercise the cell method directly and then the real complete timeline patch.
if (snapshot) for (const index of indexes) panel._dailyOperationUpdateCell(snapshot, index);
if (scenario.first !== 'timeline') panel._patchDailyOperationTimeline();
process.stdout.write(JSON.stringify({
  snapshot: snapshot ? { hasValues: snapshot.hasValues, unavailable: snapshot.unavailable, currentIndex: snapshot.currentIndex } : null,
  items,
  tooltips: snapshot ? items.map(item => panel._dailyOperationTooltipHTML(snapshot, item)) : [],
  solarMarginLegendHidden: ref.solarMarginLegend.hidden,
  plannedLoadLegendHidden: ref.plannedLoadLegend.hidden,
  cells: indexes.map(index => ({
    className: ref.cells[index].className, toggles: ref.cells[index].toggles,
    background: ref.cells[index].style.backgroundImage || null,
    aria: ref.cells[index].attributes['aria-label'] || null,
    delayHidden: ref.cells[index].querySelector('.daily-op-delay-mark').hidden,
    setpointHidden: ref.cells[index].querySelector('.daily-op-setpoint-mark').hidden,
  })),
  gridStandbyLegendHidden: ref.gridStandbyLegend.hidden,
  saleLegendHidden: ref.saleLegend.hidden,
  patchedCells: ref.cells.filter(cell => Object.hasOwn(cell.attributes, 'aria-label')).length,
  cardHidden: ref.card.hidden, notice: ref.notice.textContent, noticeHidden: ref.notice.hidden,
  planChecked: ref.planChecked.hidden ? null : ref.planChecked.textContent,
  paths: Object.fromEntries(Object.entries(ref.paths).map(([key, path]) => [key, path.attributes.d || ''])),
  priceScale: { hidden: ref.priceScale.hidden, high: ref.priceHigh.textContent, highTop: ref.priceHigh.style.top || null, low: ref.priceLow.textContent, lowHidden: ref.priceLow.hidden },
  priceLegend: ref.priceLegend.hidden ? null : ref.priceLegendText.textContent,
  exportPriceLegend: ref.exportPriceLegend.hidden ? null : ref.exportPriceLegendText.textContent,
  navigation: { previousDisabled: ref.previous.disabled, nextDisabled: ref.next.disabled, centered: ref.scrollState.initialized },
}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


def _run(attrs=None, **scenario):
    node = shutil.which("node")
    assert node, "Node is required to execute the shipped frontend"
    result = subprocess.run(
        [node, "--experimental-vm-modules", "-e", HARNESS, str(PANEL)],
        input=json.dumps({"attrs": attrs or {}, **scenario}),
        text=True,
        encoding="utf-8",  # Node writes UTF-8; Windows' default code page garbles "·"
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _series(**values):
    """Sparse real payload arrays, including valid zero and absent samples."""
    return [values.get(str(index)) for index in range(96)]


@pytest.mark.parametrize("first", ["item", "cell", "timeline"])
def test_null_delay_is_safe_from_each_runtime_entry_point(first):
    result = _run(
        {"delay": None, "actual_action_mask": _series(**{"8": 2})},
        first=first,
    )
    assert result["items"][1]["actions"] == ["grid"]
    assert result["items"][1]["delay"] is False
    assert result["cells"][1]["delayHidden"] is True
    assert result["patchedCells"] == 144


@pytest.mark.parametrize("delay", [None, {}, {"enabled": False}, {"state": "idle"}])
def test_missing_or_idle_delay_keeps_actual_current_action(delay):
    result = _run(
        {
            "delay": delay,
            "actual_action_mask": _series(**{"8": 4}),
            "actual_source": _series(**{"8": "observed"}),
            "solar_actual_kwh": _series(**{"8": 0}),
        }
    )
    current = result["items"][1]
    assert current["actions"] == ["discharge"]
    assert current["delay"] is False
    assert current["solarActual"] == 0
    assert result["cells"][1]["className"] == "daily-op-cell daily-op-base-discharge"
    assert result["cells"][1]["delayHidden"] is True
    assert "Observed: Battery discharge" in result["cells"][1]["aria"]
    assert result["patchedCells"] == 144
    assert result["navigation"]["centered"] is True


@pytest.mark.parametrize(
    "attrs",
    [
        {},
        {"delay": None},
        {"actual_action_mask": [0] * 96, "planned_action_mask": [0] * 96},
    ],
)
def test_empty_or_zero_masks_do_not_fabricate_timeline_actions(attrs):
    result = _run(attrs)
    assert result["snapshot"]["hasValues"] is False
    assert result["notice"] == "No daily operation data"
    assert result["patchedCells"] == 144
    assert all(
        item["actions"] == [] and item["solarActual"] is None
        for item in result["items"]
    )
    assert all(
        cell["className"] == "daily-op-cell daily-op-base-neutral"
        for cell in result["cells"]
    )
    assert all(
        "No action" in cell["aria"] and "0.000 kWh" not in cell["aria"]
        for cell in result["cells"]
    )
    assert all(path == "" for path in result["paths"].values())


def test_missing_entity_hides_card_without_synthesizing_data():
    result = _run(missingEntity=True)
    assert result["snapshot"] is None
    assert result["cardHidden"] is True
    assert result["patchedCells"] == 0


def test_known_zero_energy_is_evidence_without_an_action():
    result = _run({"solar_actual_kwh": _series(**{"7": 0, "8": 0})})
    assert result["snapshot"]["hasValues"] is True
    assert result["noticeHidden"] is True
    assert result["items"][1]["solarActual"] == 0
    assert result["items"][1]["actions"] == []
    assert "Solar (Real): 0.000 kWh" in result["cells"][1]["aria"]
    assert result["paths"]["solarActual"].startswith("M")
    # The observed current point is the hand-off, not invented future energy.
    assert result["paths"]["solarForecast"].count("M") == 1
    assert "L" not in result["paths"]["solarForecast"]
    assert result["items"][2]["solarForecast"] is None


@pytest.mark.parametrize(
    "state",
    [
        "waiting for solar",
        "waiting for forecast",
        "waiting_for_solar",
        "waiting",
        "blocked",
        "Delayed until 03:00",
    ],
)
def test_waiting_and_delayed_states_only_mark_current_cell(state):
    result = _run({"delay": {"state": state, "enabled": True}})
    assert [item["delay"] for item in result["items"]] == [False, True, False, False]
    assert [cell["delayHidden"] for cell in result["cells"]] == [
        True,
        False,
        True,
        True,
    ]
    assert result["cells"][1]["toggles"]["daily-op-delay"] is True
    assert all(item["actions"] == [] for item in result["items"])


def test_status_alias_and_unlock_time_remain_visible():
    result = _run({"delay": {"status": "Delayed", "estimated_unlock_time": "03:00"}})
    assert result["items"][1]["delay"] is True
    assert result["items"][1]["delayUntil"] == "03:00"
    assert result["cells"][1]["delayHidden"] is False


@pytest.mark.parametrize("enabled", [False, "off", 0])
def test_disabled_delay_suppresses_waiting_and_interval_marks(enabled):
    result = _run(
        {
            "delay": {"state": "waiting for solar", "enabled": enabled},
            "delay_until": _series(**{"7": "02:00", "8": "03:00", "9": "04:00"}),
        }
    )
    assert all(item["delay"] is False for item in result["items"])
    assert all(cell["delayHidden"] is True for cell in result["cells"])


@pytest.mark.parametrize(
    "delay",
    [
        {"state": "waiting for solar", "weekly_full_charge_bypasses_delay": True},
        {"state": "Skipped - full charge day"},
    ],
)
def test_weekly_bypass_suppresses_delay_and_setpoint_marks(delay):
    result = _run(
        {
            "delay": delay,
            "setpoint": {"state": "charging_to_setpoint"},
            "actual_context_mask": _series(**{"8": 1}),
            "planned_context_mask": _series(**{"9": 1}),
            "delay_until": _series(**{"8": "03:00", "9": "04:00"}),
        }
    )
    assert all(
        item["delay"] is False
        and item["delayUntil"] is None
        and item["setpoint"] is False
        for item in result["items"]
    )
    assert all(
        cell["delayHidden"] is True and cell["setpointHidden"] is True
        for cell in result["cells"]
    )


def test_the_setpoint_mark_shows_only_on_the_quarters_that_charge():
    # 4 Dec 2026: with a 75 % setpoint the plan never reached, every quarter of
    # the day carried the mark, the night with the battery held included.
    result = _run(
        {
            "actual_context_mask": _series(**{"5": 1, "6": 1, "7": 1}),
            "planned_context_mask": _series(**{"9": 1, "10": 1}),
            "actual_action_mask": _series(**{"6": 1, "7": 4}),
            "planned_action_mask": _series(**{"9": 2}),
        },
        indexes=[5, 6, 7, 9, 10],
    )
    # Idle, solar charge, discharge; then a planned grid charge and a planned idle.
    assert [item["setpoint"] for item in result["items"]] == [False, True, False, True, False]
    assert [cell["setpointHidden"] for cell in result["cells"]] == [True, False, True, False, True]


def test_interval_delay_is_preserved_without_a_top_level_delay_payload():
    result = _run({"delay_until": _series(**{"7": "02:00", "9": "04:00"})})
    assert [item["delay"] for item in result["items"]] == [True, False, True, False]
    assert result["items"][0]["delayUntil"] == "02:00"
    assert result["items"][2]["delayUntil"] == "04:00"


def test_real_current_and_forecast_keep_observed_and_planned_actions_separate():
    result = _run(
        {
            "actual_action_mask": _series(**{"7": 4, "8": 2}),
            "planned_action_mask": _series(**{"7": 1, "8": 4, "9": 1}),
            "actual_source": _series(**{"7": "observed", "8": "observed"}),
        }
    )
    assert [item["status"] for item in result["items"]] == [
        "real",
        "current",
        "forecast",
        "forecast",
    ]
    assert [item["actions"] for item in result["items"]] == [
        ["discharge"],
        ["grid"],
        ["solar"],
        [],
    ]
    assert "Observed: Battery discharge" in result["cells"][0]["aria"]
    assert "Observed: Grid charge" in result["cells"][1]["aria"]
    assert "Plan: Solar charge" in result["cells"][2]["aria"]


def test_current_forecast_never_becomes_an_observed_action():
    result = _run({"planned_action_mask": _series(**{"8": 2, "9": 2})})
    assert result["items"][1]["actions"] == []
    assert "No action" in result["cells"][1]["aria"]
    assert result["cells"][1]["className"] == "daily-op-cell daily-op-base-neutral"
    assert result["items"][2]["actions"] == ["grid"]
    assert "Plan: Grid charge" in result["cells"][2]["aria"]


def test_grid_price_shows_in_the_cell_and_as_a_stepped_line():
    result = _run(
        {
            "price_per_kwh": _series(**{"7": 0.25, "8": 0.3125, "9": -0.01}),
            "extended_horizon": {"price_per_kwh": [0.4] + [None] * 47},
        }
    )
    assert [item["price"] for item in result["items"]] == [0.25, 0.3125, -0.01, 0.4]
    assert "Grid price: 0.313 /kWh" in result["cells"][1]["aria"]
    # Each price holds for its whole interval: two points per interval.
    assert result["paths"]["price"].startswith("M70,")
    assert "L80," in result["paths"]["price"]
    # High/low labels give the axis-less line its scale.
    assert result["priceScale"]["hidden"] is False
    assert result["priceScale"]["highTop"] == "10.96%"
    assert result["priceScale"]["lowHidden"] is False
    assert result["priceScale"]["high"] and result["priceScale"]["low"]


def test_no_price_data_draws_no_price_line():
    result = _run({"actual_action_mask": _series(**{"8": 2})})
    assert [item["price"] for item in result["items"]] == [None] * 4
    assert result["paths"]["price"] == ""
    assert result["priceScale"]["hidden"] is True


def test_the_export_price_shares_the_scale_of_the_grid_price():
    """D#1139: both lines on one scale, a negative export price at the bottom."""
    result = _run(
        {
            "price_per_kwh": _series(**{"7": 0.30, "8": 0.10, "9": 0.30}),
            "export_price_per_kwh": _series(**{"7": 0.10, "8": -0.10, "9": 0.10}),
            "extended_horizon": {
                "price_per_kwh": [0.30] + [None] * 47,
                "export_price_per_kwh": [0.20] + [None] * 47,
            },
        }
    )
    assert [item["exportPrice"] for item in result["items"]] == [0.10, -0.10, 0.10, 0.20]
    assert "Export price: -0.100 /kWh" in result["cells"][1]["aria"]
    assert "<span>Export price</span><strong>-0.100 /kWh</strong>" in result["tooltips"][1]
    # 0.30 at the top (40), -0.10 at the bottom (156), 0.10 halfway on both lines.
    assert result["paths"]["price"].startswith("M70,40.00 L80,40.00 L80,98.00 L90,98.00 L90,40.00")
    assert result["paths"]["exportPrice"].startswith("M70,98.00 L80,98.00 L80,156.00 L90,156.00 L90,98.00")
    assert (result["priceScale"]["high"], result["priceScale"]["low"]) == ("0.300", "-0.100")
    assert result["priceLegend"] == "Grid price 0.100–0.300 /kWh"
    assert result["exportPriceLegend"] == "Export price -0.100–0.100 /kWh"


def test_a_flat_export_price_is_one_figure_in_the_legend():
    result = _run(
        {
            "price_per_kwh": _series(**{"7": 0.30, "8": 0.10}),
            "export_price_per_kwh": _series(**{"7": 0.06, "8": 0.06}),
        }
    )
    assert result["exportPriceLegend"] == "Export price 0.060 /kWh"


def test_no_export_price_leaves_the_chart_as_it_was():
    result = _run({"price_per_kwh": _series(**{"7": 0.25, "8": 0.3125})})
    assert result["paths"]["exportPrice"] == ""
    assert result["exportPriceLegend"] is None
    assert result["priceLegend"] == "Grid price 0.250–0.313 /kWh"
    assert all("Export price" not in tooltip for tooltip in result["tooltips"])


def test_flat_price_shows_one_label_at_the_line():
    result = _run({"price_per_kwh": _series(**{"7": 0.2, "8": 0.2, "9": 0.2})})
    assert result["priceScale"]["highTop"] == "50.68%"
    assert result["priceScale"]["lowHidden"] is True


def test_a_held_battery_cell_is_hatched_and_named():
    """The class alone drew nothing: the cell's inline background wins over
    any stylesheet rule, so the hatch has to be set there."""
    result = _run(
        {
            "actual_context_mask": _series(**{"7": 64}),
            "solar_actual_kwh": _series(**{"7": 0}),
            "consumption_actual_kwh": _series(**{"7": 0.1}),
        }
    )
    held, current = result["cells"][0], result["cells"][1]

    assert held["className"] == "daily-op-cell daily-op-base-hold"
    assert "var(--daily-op-hold)" in held["background"]
    assert "Battery held in reserve" in held["aria"]
    assert current["background"] == "none"


def _colours(status_arrays, index, **extra):
    result = _run({**status_arrays, **extra}, indexes=[index])
    return result["items"][0]["actions"]


@pytest.mark.parametrize("kwh,shown", [(0.000944, False), (0.0024, False), (0.0025, True), (0.01, True)])
def test_a_past_quarter_of_noise_has_no_colour(kwh, shown):
    # Issue #853: 60 s at 56 W coloured the whole quarter.
    charge = {"actual_action_mask": _series(**{"7": 2}), "actual_charge_to_battery_kwh": _series(**{"7": kwh})}
    discharge = {"actual_action_mask": _series(**{"7": 4}), "actual_discharge_from_battery_kwh": _series(**{"7": kwh})}
    assert _colours(charge, 7) == (["grid"] if shown else [])
    assert _colours(discharge, 7) == (["discharge"] if shown else [])


def test_a_past_quarter_without_energy_data_keeps_its_colour():
    assert _colours({"actual_action_mask": _series(**{"7": 4})}, 7) == ["discharge"]


def test_the_quarter_in_progress_keeps_its_colour_while_it_adds_up():
    arrays = {"actual_action_mask": _series(**{"8": 4}), "actual_discharge_from_battery_kwh": _series(**{"8": 0.001})}
    assert _colours(arrays, 8) == ["discharge"]


@pytest.mark.parametrize("kwh,shown", [(0.001, False), (0.2, True)])
def test_a_forecast_quarter_of_noise_has_no_colour_today_nor_after_midnight(kwh, shown):
    for mask, name, key in ((1, "solar", "solar_to_battery_kwh"), (2, "grid", "grid_to_battery_kwh"), (4, "discharge", "battery_to_home_kwh")):
        expected = [name] if shown else []
        today = {"planned_action_mask": _series(**{"20": mask}), key: _series(**{"20": kwh})}
        assert _colours(today, 20) == expected
        tomorrow = {"extended_projection": [{"extension_index": 0, "action_mask": mask, key: kwh}]}
        assert _colours(tomorrow, 96) == expected


def test_a_forecast_sale_the_sun_pays_the_house_of_keeps_its_colour():
    # #1002: nothing to the house, the battery selling.
    sale = {
        "planned_action_mask": _series(**{"20": 4}),
        "battery_to_home_kwh": _series(**{"20": 0.0}),
        "planned_discharge_from_battery_kwh": _series(**{"20": 1.5}),
    }
    assert _colours(sale, 20) == ["discharge"]


def test_forecast_noise_inside_a_stretch_of_the_same_action_keeps_its_colour():
    # Sun and house in balance for two quarters, the battery discharging on
    # both sides: the hole read as the battery stopping.
    def plan(**kwh):
        return {
            "planned_action_mask": _series(**{index: 4 for index in kwh}),
            "battery_to_home_kwh": _series(**kwh),
        }

    inside = plan(**{"20": 0.1, "21": 0.0001, "22": 0.001, "23": 0.1})
    assert _colours(inside, 21) == ["discharge"]
    assert _colours(inside, 22) == ["discharge"]
    # The stretch has to be real on both sides.
    assert _colours(plan(**{"20": 0.1, "21": 0.0001}), 21) == []
    assert _colours(plan(**{"21": 0.0001, "22": 0.1}), 21) == []
    # A quarter with no planned discharge breaks the stretch.
    assert _colours(plan(**{"19": 0.1, "21": 0.0001, "22": 0.1}), 21) == []


@pytest.mark.parametrize(("margin", "drawn"), [((55, 70), True), ((60, 80.4), False)])
def test_the_margin_soc_line_is_drawn_only_where_it_differs(margin, drawn):
    result = _run(
        {
            "operations": {
                "actual_soc_pct": _series(**{"8": 50}),
                "planned_soc_pct": _series(**{"9": 60, "10": 80}),
                "soc_margin_end_pct": _series(**{"9": margin[0], "10": margin[1]}),
            }
        },
        first="timeline",
    )
    assert bool(result["paths"]["socForecast"])
    assert bool(result["paths"]["socMargin"]) is drawn


@pytest.mark.parametrize(("switch", "drawn"), [("on", True), ("off", False)])
def test_the_margin_solar_line_is_the_forecast_less_the_margin_while_predictive_plans(switch, drawn):
    result = _run(
        {
            "solar_forecast_kwh": _series(**{"9": 0.4, "10": 0.2}),
            "operations": {
                "planned_soc_pct": _series(**{"9": 60, "10": 80}),
                "soc_margin_end_pct": _series(**{"9": 50, "10": 80.4}),
            },
        },
        entities={
            "switch.predictive": {"key": "predictive_charging", "state": switch},
            "number.margin": {"key": "predictive_safety_margin_pct", "state": "25"},
        },
        indexes=[8, 9, 10],
        first="timeline",
    )
    now, ahead, close = result["items"]
    assert now["solarMargin"] is None
    assert ahead["solarMargin"] == (pytest.approx(0.3) if drawn else None)
    assert bool(result["paths"]["solarMargin"]) is drawn
    assert result["solarMarginLegendHidden"] is not drawn
    assert ("Solar with margin" in result["tooltips"][1]) is drawn
    assert ("Solar with margin: " in result["cells"][1]["aria"]) is drawn
    # The SOC row needs no switch: its line comes from the plan itself.
    assert "SOC with solar margin" in result["tooltips"][1]
    assert "SOC with solar margin" not in result["tooltips"][2]


@pytest.mark.parametrize(("mask", "standby"), [(0, True), (2, False)])
def test_a_charge_the_drawn_day_does_not_need_is_a_stand_by_hatch(mask, standby):
    # 30 Nov 2026: the plan kept 0.1 kWh at 16:00 for a day 35 % short of sun;
    # on the drawn forecast the battery was full by then and nothing showed.
    result = _run(
        {
            "operations": {
                "planned_action_mask": _series(**{"9": mask}),
                "planned_grid_charge_decision": _series(**{"9": "scheduled"}),
            }
        },
        first="timeline",
    )
    assert result["items"][2]["gridStandby"] is standby
    assert ("--daily-op-grid" in (result["cells"][2]["background"] or "")) is standby
    assert result["gridStandbyLegendHidden"] is not standby
    assert result["items"][1]["gridStandby"] is False


@pytest.mark.parametrize("index", [7, 8, 9])
def test_a_quarter_that_sells_battery_energy_has_its_own_colour_and_name(index):
    # #702: measured (7), in progress (8) and planned (9) look the same.
    kind = "planned" if index > 8 else "actual"
    result = _run(
        {
            f"{kind}_action_mask": _series(**{str(index): 4}),
            f"{kind}_context_mask": _series(**{str(index): 128}),
            f"{kind}_discharge_from_battery_kwh": _series(**{str(index): 1.5}),
            # The sun covers the house: the sale still wins over its window.
            "solar_actual_kwh": _series(**{str(index): 0.3}),
            "solar_forecast_kwh": _series(**{str(index): 0.3}),
            "consumption_actual_kwh": _series(**{str(index): 0.1}),
            "consumption_forecast_kwh": _series(**{str(index): 0.1}),
        },
        indexes=[index],
    )
    (cell,), (item,), (tooltip,) = result["cells"], result["items"], result["tooltips"]
    assert item["actions"] == ["sale"]
    assert cell["className"] == "daily-op-cell daily-op-base-sale"
    assert "Grid sale" in cell["aria"] and "Grid sale" in tooltip
    assert "Battery discharge" not in tooltip
    assert "Energy from battery" in tooltip and "1.500 kWh" in tooltip
    assert result["saleLegendHidden"] is False


def test_the_sale_needs_the_battery_to_give_energy_once_measured():
    # An order to export that the battery did not follow, and a plain discharge.
    result = _run(
        {
            "actual_action_mask": _series(**{"6": 4, "7": 1}),
            "actual_context_mask": _series(**{"7": 128}),
            "planned_action_mask": _series(**{"9": 4}),
            # The plan sold at 7; what the quarter did is what counts.
            "planned_context_mask": _series(**{"7": 128, "9": 4}),
        },
        indexes=[6, 7, 9],
    )
    assert [item["actions"] for item in result["items"]] == [["discharge"], ["solar"], ["discharge"]]
    assert result["saleLegendHidden"] is True


_WALLBOX = {"name": "Wallbox", "kwh": 0.9}


def test_a_planned_load_is_a_line_named_in_the_tooltip_today_and_after_midnight():
    result = _run(
        {
            "planned_load": _series(**{"9": [_WALLBOX, {"name": "Heater", "kwh": 0.5}]}),
            "extended_horizon": {"planned_load": [[_WALLBOX]] + [None] * 47},
        }
    )
    # Up from 0 and back down around each stretch, so one quarter shows too.
    assert result["paths"]["plannedLoad"].count("M") == 2
    assert result["paths"]["plannedLoad"].count("L") == 4
    assert result["plannedLoadLegendHidden"] is False
    tip = result["tooltips"][2]
    assert "Planned load · Wallbox" in tip and "0.900 kWh · estimated" in tip
    assert "Planned load · Heater" in tip and "0.500 kWh · estimated" in tip
    assert "Planned load · Wallbox: 0.900 kWh · estimated" in result["cells"][2]["aria"]
    assert "0.900 kWh · estimated" in result["tooltips"][3]  # 00:00 tomorrow
    assert "dailyOperationPlannedSlots" not in PANEL.read_text(encoding="utf-8")
    assert "Planned load" not in result["tooltips"][1]


def test_no_planned_load_draws_no_line_and_hides_its_legend():
    result = _run({"actual_action_mask": _series(**{"8": 2})})
    assert result["paths"]["plannedLoad"] == ""
    assert result["plannedLoadLegendHidden"] is True
    assert not any("Planned load" in tip for tip in result["tooltips"])


def test_the_planned_load_labels_are_in_the_six_languages():
    panel = PANEL.read_text(encoding="utf-8")
    for key in ("dailyOperationPlannedLoad", "dailyOperationPlannedEstimated"):
        assert panel.count(f"{key}:") == 6, key
    assert '<span class="daily-op-legend-item daily-op-legend-planned-load" hidden>' in panel


@pytest.mark.parametrize(("ago", "shown"), [(timedelta(0), True), (timedelta(days=1), False), (None, False)])
def test_the_card_says_when_the_plan_was_last_checked_today(ago, shown):
    at = None if ago is None else datetime.now(timezone.utc) - ago
    result = _run(entities={"binary_sensor.plan": {
        "key": "predictive_charging_active", "state": "off",
        "attributes": {"evaluation_time": at and at.isoformat()},
    }})

    assert result["planChecked"] == (f"Plan checked at {at:%H:%M}" if shown else None)


def test_the_plan_check_line_is_in_the_six_languages():
    assert PANEL.read_text(encoding="utf-8").count("dailyOperationPlanChecked:") == 6


NOW_BUTTON = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const made = [];
const node = () => {
  const el = {
    style: { setProperty() {} }, dataset: {}, attributes: {}, on: {}, className: '', innerHTML: '',
    hidden: false, classList: { add() {}, toggle() {} },
    setAttribute(key, value) { this.attributes[key] = value; }, removeAttribute(key) { delete this.attributes[key]; },
    append() {}, appendChild(child) { return child; }, querySelector: () => node(),
    addEventListener(type, listener) { this.on[type] = listener; },
  };
  made.push(el);
  return el;
};
const context = vm.createContext({
  HTMLElement: class {}, customElements: { get() {}, define() {} },
  document: { createElement: node, createElementNS: node }, window: { addEventListener() {} },
});
const source = fs.readFileSync(process.argv[1], 'utf8').replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(source + ';this.Panel = MarstekVenusPanel;', context);
const panel = Object.create(context.Panel.prototype);
Object.assign(panel, { _panelConfig: {}, _hass: { states: {}, locale: { language: 'en' } }, _r: {} });
panel._buildDailyOperationTimelineCard();
const ref = panel._r.dailyOperation;
const button = (label) => made.find(el => el.attributes['aria-label'] === label);
const now = button('Back to now');
const size = (viewport, stage) => {
  ref.viewport.clientWidth = viewport;
  ref.viewport.scrollWidth = ref.stage.scrollWidth = stage;
};
size(480, 1440); // 144 quarters of 10 px
panel._dailyOperationSnapshot = { currentIndex: 60, currentProgress: 0.5 };
panel._centerDailyOperationNow(panel._dailyOperationSnapshot);
const opened = ref.viewport.scrollLeft;
// The user moves the chart and pins a quarter, then asks for now.
ref.viewport.scrollLeft = 960;
ref.scrollState.programmaticUntil = 0;
ref.viewport.on.scroll();
const moved = { manual: ref.scrollState.manual, nextDisabled: ref.next.disabled };
panel._dailyOpPinnedIndex = 100;
ref.tooltip.hidden = false;
now.on.click();
const back = ref.viewport.scrollLeft;
const pinned = [panel._dailyOpPinnedIndex, ref.tooltip.hidden];
const enabled = !now.disabled;
size(1440, 1440); // nothing to scroll
ref.viewport.scrollLeft = 0;
panel._updateDailyOperationNav();
process.stdout.write(JSON.stringify({
  opened, moved, back, pinned, enabled, disabledWhenAllFits: now.disabled,
  alike: ['type', 'className'].every(key => now[key] === button('Previous')[key]) && now.title === 'Back to now',
}));
"""


def test_the_now_button_brings_a_moved_chart_back_to_the_opening_view():
    """D#1146: after a manual scroll only the tab brought the chart back to now."""
    result = subprocess.run(
        [shutil.which("node"), "-e", NOW_BUTTON, str(PANEL)],
        text=True, encoding="utf-8", capture_output=True, timeout=10, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "opened": 365,  # 605 px less half the 480 px view
        "moved": {"manual": True, "nextDisabled": True},
        "back": 365,
        "pinned": [None, True],
        "enabled": True,
        "disabledWhenAllFits": True,
        "alike": True,
    }


def test_the_now_button_label_is_in_the_six_languages():
    source = PANEL.read_text(encoding="utf-8")
    assert source.count("dailyOperationBackToNow: ") == 6
