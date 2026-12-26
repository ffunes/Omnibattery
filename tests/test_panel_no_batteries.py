"""Panel of a home without batteries: no battery node, column, rows or tab (cut 7)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()

# Same harness as tests/test_panel_charger_tab.py: the panel class in a bare vm.
HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = { HTMLElement: class {}, customElements: { get: () => null, define: () => {} },
              document: {}, window: {}, console };
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);
const w = (v) => ({ state: String(v), attributes: { unit_of_measurement: "W" } });
const el = () => ({ style: {} });
const panel = (noBatteries, charger) => {
  const inst = Object.create(ctx.__cls.prototype);
  inst._lang2 = () => "en";
  inst._panelConfig = { grid_entity: "sensor.grid", solar_entity: "sensor.solar" };
  if (noBatteries) inst._panelConfig.no_batteries = true;
  inst._hass = { entities: {}, states: { "sensor.grid": w(-800), "sensor.solar": w(2000) } };
  if (charger) {
    inst._hass.entities["sensor.wb_status"] = { entity_id: "sensor.wb_status",
      translation_key: "charger_status", device_id: "d1", platform: "omnibattery" };
    inst._hass.states["sensor.wb_status"] = { state: "charging", attributes: {} };
  }
  return inst;
};
const view = (noBatteries, charger) => {
  const inst = panel(noBatteries, charger);
  const m = inst._model();
  const r = { nBatt: { node: el() }, nGrid: { node: el() }, leads: { batt: [el(), el()], grid: [el()] },
              flows: { batt: [el()], grid: [el()] }, socLeft: el(), dChRow: el(), dDisRow: el(), dImpRow: el() };
  if (!m.hasBattery) inst._hideBatteryParts(r);
  const shown = (e) => e.style.display !== "none";
  return {
    tabs: inst._tabList().map((t) => t[0]),
    model: m,
    battery: [r.nBatt.node, ...r.leads.batt, ...r.flows.batt, r.socLeft, r.dChRow, r.dDisRow].map(shown),
    rest: [r.nGrid.node, ...r.leads.grid, ...r.flows.grid, r.dImpRow].map(shown),
    week: inst._weeklyGroups({ charge: noBatteries ? null : [1], discharge: noBatteries ? null : [1],
                               import: [2], export: [3] }).map((g) => g.label),
  };
};
console.log(JSON.stringify({ car: view(true, true), meterOnly: view(true, false), fleet: view(false, true) }));
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = tmp_path_factory.mktemp("panel") / "h.js"
    script.write_text(HARNESS, encoding="utf-8")
    # NaN is not JSON: a NaN anywhere in a model comes out as null and fails below.
    return json.loads(subprocess.run(
        ["node", str(script), str(PANEL)], capture_output=True, encoding="utf-8", check=True,
    ).stdout)


def test_no_battery_tab_when_the_car_can_take_its_place(out):
    assert out["car"]["tabs"] == ["resumen", "coche", "control"]
    # with no charger it stays, with its own "no batteries" message
    assert out["meterOnly"]["tabs"] == ["resumen", "baterias", "control"]
    assert out["fleet"]["tabs"] == ["resumen", "baterias", "coche", "control"]


def test_no_battery_node_cable_column_or_energy_row(out):
    for case in ("car", "meterOnly"):
        assert out[case]["battery"] == [False] * 7, case
        assert out[case]["rest"] == [True] * 4, case
    assert out["fleet"]["battery"] == [True] * 7


def test_the_flow_still_adds_up_without_a_battery(out):
    model = out["car"]["model"]
    assert model["hasBattery"] is False and out["fleet"]["model"]["hasBattery"] is True
    # exporting 0.8 kW of 2 kW of sun: the house takes the rest
    assert (model["grid"], model["solar"], model["battery"]) == (-0.8, 2, 0)
    assert model["home"] == pytest.approx(1.2)
    # the numbers the cards print: none of them is NaN
    for key in ("grid", "solar", "home", "battery", "dailyCharge", "dailyDischarge", "active"):
        assert isinstance(model[key], (int, float)), key


def test_the_week_shows_only_the_grid(out):
    assert out["car"]["week"] == ["Imported", "Exported"]
    assert out["fleet"]["week"][:2] == ["Charge", "Discharge"]


def test_the_summary_hides_the_battery_on_every_refresh():
    """In ``_patch``, so a rebuilt diagram (v1/v2 toggle) cannot bring it back."""
    source = PANEL.read_text(encoding="utf-8")
    patch = source[source.index("  _patch(m) {"):source.index("// ----- flow nodes -----")]
    assert "if (!m.hasBattery) this._hideBatteryParts(r);" in patch
    # rows of entities that do not exist, and the SOC chart, go with it
    assert ".filter((row) => !(this._noBatteries() && !this._sysEntityId(row.key)));" in source
    # nor a headline: the integration status is one of them
    assert 'if (this._noBatteries()) now.style.display = "none";' in source
    assert 'if (!rows.length) wrap.style.display = "none";' in source
    assert "this._cards.mini.hidden = saving != null || this._noBatteries();" in source


def test_the_backend_tells_the_panel_from_the_configured_list():
    source = Path("custom_components/omnibattery/__init__.py").read_text(encoding="utf-8")
    assert 'if not has_batteries(data):' in source
    assert 'panel_config["no_batteries"] = True' in source
