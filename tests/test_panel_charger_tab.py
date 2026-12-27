"""Panel 'Coche' tab: present only with a charger, a battery-style card per charger device."""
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
const ctx = { HTMLElement: class {}, customElements: { get: () => null, define: () => {} },
              document: {}, window: {}, console };
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);
const inst = Object.create(ctx.__cls.prototype);
inst._panelConfig = {};
inst._lang2 = () => "en";
const ent = (id, tk, dev) => ({ entity_id: id, translation_key: tk, device_id: dev, platform: "omnibattery" });
const st = (state, name, attrs = {}) => ({ state, attributes: { friendly_name: name, ...attrs } });
const hass = JSON.parse(process.argv[3]);
inst._hass = hass;
const out = { devicesBefore: inst._chargerDevices() };
hass.entities = {
  "sensor.wb_status": ent("sensor.wb_status", "charger_status", "d1"),
  "sensor.wb_control": ent("sensor.wb_control", "charger_control_status", "d1"),
  "select.wb_mode": ent("select.wb_mode", "charger_mode", "d1"),
  "switch.wb_off": ent("switch.wb_off", "charger_control_enabled", "d1"),
};
hass.devices = { d1: { name: "Wallbox" } };
hass.states = {
  "sensor.wb_status": st("charging", "Wallbox Charger status"),
  "sensor.wb_control": st("solar", "Wallbox Control status", { plan: { quarters: [
    { start: "2026-11-17T02:00:00+00:00", end: "2026-11-17T02:15:00+00:00", power_w: 3680, price: 0.1 }],
    energy_kwh: 0.92, uncovered_kwh: 1.5, cost: 0.09, provisional: true },
    last_vehicle: "Tesla", last_vehicle_soc_entity: "sensor.tesla_soc", last_vehicle_capacity_kwh: 60 }),
  "sensor.tesla_soc": st("63.6", "Tesla SOC"),
  "select.wb_mode": st("solar", "Wallbox Charging mode"),
};
out.devices = inst._chargerDevices();
out.model = inst._chargerModel();
out.html = inst._chargerPlanHtml(hass.states["sensor.wb_control"].attributes.plan);
out.empty = inst._chargerPlanHtml(null);
// Resumen hero: the last car's ring, its kWh, and the bar at 8 of 16 A
hass.entities["sensor.wb_amps"] = ent("sensor.wb_amps", "charger_current", "d1");
hass.entities["number.wb_limit"] = ent("number.wb_limit", "charger_limit_a", "d1");
hass.states["sensor.wb_amps"] = st("8", "Wallbox Current");
hass.states["number.wb_limit"] = st("16", "Wallbox Current limit", { max: 16 });
hass.entities["binary_sensor.wb_plug"] = ent("binary_sensor.wb_plug", "charger_vehicle_plugged", "d1");
hass.states["binary_sensor.wb_plug"] = st("on", "Wallbox Vehicle plugged");
const el = () => ({ style: {}, classList: { add() {}, remove() {} }, addEventListener() {},
                    removeEventListener() {}, setAttribute(k, v) { this[k] = v; } });
inst._lang = () => "en";  // number format
const car = { c: inst._chargerModel()[0], circ: 100 };
for (const k of ["title", "ring", "fg", "val", "sub", "power", "session", "bar", "status"]) car[k] = el();
car.col = { classList: { toggle: (name, on) => { car.unplugged = name === "unplugged" && on; } } };
inst._patchSocCar(car);
out.hero = { unplugged: car.unplugged, title: car.title.textContent, soc: car.val.innerHTML, offset: car.fg["stroke-dashoffset"],
             sub: car.sub.textContent, bar: car.bar.style.width, status: car.status.textContent };
hass.states["sensor.tesla_soc"].state = "unavailable";
hass.states["sensor.wb_amps"].state = "0";
inst._patchSocCar(car);
out.heroIdle = { soc: car.val.innerHTML, sub: car.sub.textContent, bar: car.bar.style.width };
// unplugged: the last car's SOC is still readable, and not shown
hass.states["sensor.tesla_soc"].state = "63.6";
hass.states["binary_sensor.wb_plug"].state = "off";
inst._patchSocCar(car);
out.heroUnplugged = { unplugged: car.unplugged, title: car.title.textContent, soc: car.val.innerHTML, sub: car.sub.textContent };
// Coche card: time left to the car's target, two readings 2 s apart
vm.runInContext("this.__t = 1e12; Date.now = () => (this.__t += 2000);", ctx);
hass.entities["sensor.wb_power"] = ent("sensor.wb_power", "charger_power", "d1");
const any = (own = {}) => new Proxy(() => {}, { get: (_, k) => (k in own ? own[k] : (own[k] = any())),
  set: (_, k, v) => { own[k] = v; return true; }, apply: () => any() });
inst._setChip = inst._linkMoreInfo = () => {};
out.eta = (watts, attrs) => {
  hass.states["sensor.wb_power"] = st(String(watts), "Wallbox Power");
  Object.assign(hass.states["sensor.wb_control"].attributes, { vehicle_soc_entity: "sensor.tesla_soc" }, attrs);
  const r = any({ ring: any({ circ: 100 }), M: {}, store: {}, rows: {}, etaAt: undefined, etaMs: 0, etaWms: 0 });
  for (let i = 0; i < 2; i++) inst._patchChargerCard(r, inst._chargerModel()[0]);
  return r.eta.textContent;
};
const level = { energy_needed_kwh: 9.84, target_soc: 80 };
out.eta = [
  out.eta(7380, level),
  out.eta(0, level),
  out.eta(7380, { energy_needed_kwh: 0 }),
  out.eta(7380, { energy_needed_kwh: null }),  // no target
  out.eta(7380, { energy_needed_kwh: 9.84, vehicle_soc_entity: null, target_soc: null }),
];
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_coche_tab_model_and_plan(tmp_path):
    script = tmp_path / "h.js"
    script.write_text(HARNESS, encoding="utf-8")
    hass = {"entities": {}, "states": {}}
    out = json.loads(subprocess.run(
        ["node", str(script), str(PANEL), json.dumps(hass)],
        capture_output=True, encoding="utf-8", check=True,
    ).stdout)
    assert out["devicesBefore"] == [] and out["devices"] == ["d1"]
    # an entity with no state (disabled) gets no widget
    assert out["model"] == [{"dev": "d1", "name": "Wallbox", "ids": {
        "charger_status": "sensor.wb_status", "charger_control_status": "sensor.wb_control",
        "charger_mode": "select.wb_mode"}}]
    html = out["html"]
    assert "No plan" in out["empty"]
    assert "3.7 kW" in html and "1.5 kWh not covered" in html and "provisional" in html
    assert out["hero"] == {"unplugged": False, "title": "Car · Tesla", "soc": "64<span>%</span>", "offset": "36.40",
                           "sub": "38.2 / 60.0 kWh", "bar": "50%", "status": "solar"}
    assert out["heroIdle"] == {"soc": "—<span>%</span>", "sub": "", "bar": "0%"}
    assert out["heroUnplugged"] == {"unplugged": True, "title": "Car · Unplugged", "sub": "",
                                    "soc": '<ha-icon class="ring-nocar" icon="mdi:car-electric"></ha-icon>'}
    assert out["eta"] == ["80% in 1 h 15 min", "", "", "", "Target in 1 h 15 min"]

def test_car_card_control_switch_comes_first_then_mode_and_car():
    source = PANEL.read_text(encoding="utf-8")
    block = source[source.index("const EV_CONTROLS = ["):source.index("const BAT_CONTROLS = [")]
    keys = re.findall(r'\{ key: "(\w+)"', block)
    assert keys[:3] == ["charger_control_enabled", "charger_mode", "charger_vehicle"]


def test_coche_tab_sits_between_batteries_and_control():
    source = PANEL.read_text(encoding="utf-8")
    tabs = source[source.index("const TABS = ["):source.index("this._tabEls = {};")]
    assert tabs.index('["baterias"') < tabs.index('["control"')
    assert 'TABS.splice(2, 0, ["coche"' in tabs


def test_panel_labels_exist_in_all_six_languages():
    source = PANEL.read_text(encoding="utf-8")
    for key in ("tabCoche", "evPlan", "evPlanEmpty", "evUncovered", "evCost", "evProvisional",
                "evControlled", "evMonitorOnly", "evOffline", "evUnplugged", "dailyOperationEv",
                "timeToTarget"):
        assert len(re.findall(rf"\b{key}: \"", source)) == 6, key


def test_managed_charger_feeds_the_ev_node_once():
    from types import SimpleNamespace

    from custom_components.omnibattery import _excluded_devices_panel_config

    ent_reg = SimpleNamespace(async_get_entity_id=lambda domain, platform, uid:
                              "sensor.wb_charging_power" if uid == "omnibattery_charger_ocpp_power" else None)
    data = {
        "excluded_devices": [{"power_sensor": "sensor.wb"}, {"power_sensor": "sensor.heater"}],
        "chargers": [{"charger_key": "k", "power_sensor": "sensor.wb"},
                     {"charger_key": "ocpp", "power_sensor": None, "outside_grid_meter": True}],
    }
    devices = _excluded_devices_panel_config(data, ent_reg)
    assert [d["power_sensor"] for d in devices] == ["sensor.heater", "sensor.wb", "sensor.wb_charging_power"]
    assert [d["is_ev_charger"] for d in devices] == [False, True, True]
    # wired before the grid meter: the diagram adds it to the grid reading
    assert [d.get("outside_grid_meter") for d in devices] == [None, False, True]
    assert [d["included_in_consumption"] for d in devices] == [True, True, False]


GRID_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = { HTMLElement: class {}, customElements: { get: () => null, define: () => {} },
              document: {}, window: {}, console };
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);
const w =(v) => ({ state: String(v), attributes: { unit_of_measurement: "W" } });
const model = (outside, clampW) => {
  const inst = Object.create(ctx.__cls.prototype);
  inst._panelConfig = { grid_entity: "sensor.grid", excluded_devices: [{
    power_sensor: "sensor.car", enabled: true, is_ev_charger: true,
    included_in_consumption: !outside, outside_grid_meter: outside }] };
  inst._hass = { entities: {}, states: { "sensor.grid": w(clampW), "sensor.car": w(6400) } };
  const m = inst._model();
  return { grid: m.grid, home: m.home, ev: m.ev };
};
console.log(JSON.stringify({ outside: model(true, 900), exporting: model(true, -500), inside: model(false, 7300) }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_diagram_grid_is_the_meter_plus_a_charger_outside_it(tmp_path):
    script = tmp_path / "g.js"
    script.write_text(GRID_HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(
        ["node", str(script), str(PANEL)], capture_output=True, text=True, check=True,
    ).stdout)
    # the meter reads the house only (0.9 kW); the car's 6.4 kW come on top
    assert out["outside"] == pytest.approx({"grid": 7.3, "home": 0.9, "ev": 6.4})
    # 0.5 kW exported at the meter while the car draws 6.4 kW: a net import
    assert out["exporting"]["grid"] == pytest.approx(5.9)
    # inside the meter the reading already has the car: unchanged
    assert out["inside"] == pytest.approx({"grid": 7.3, "home": 0.9, "ev": 6.4})


POWER_HARNESS = GRID_HARNESS[:GRID_HARNESS.index("const model =")] + r"""
const chart = async (outside, extra = {}) => {
  const inst = Object.create(ctx.__cls.prototype);
  inst._panelConfig = { grid_entity: "sensor.grid", home_entity: "sensor.home", excluded_devices: [{
    power_sensor: "sensor.car", enabled: true, is_ev_charger: true,
    included_in_consumption: !outside, outside_grid_meter: outside, ...extra }] };
  // the car has no statistics, only history: 6.4 kW, the house 0.9 kW
  const mean = { "sensor.grid": outside ? 900 : 7300, "sensor.home": outside ? 900 : 7300 };
  const start = Date.now() - 86400000;
  inst._hass = { entities: {}, states: { "sensor.grid": w(0), "sensor.home": w(0), "sensor.car": w(0), "switch.car": w(0) },
    callWS: async (msg) => msg.type === "recorder/statistics_during_period"
      ? Object.fromEntries(Object.entries(mean).map(([id, v]) => [id, [{ start, mean: v }]]))
      : Object.fromEntries(msg.entity_ids.map((id) => [id, [{ s: "6400", lu: start / 1000 }]])) };
  inst._hass.states["switch.car"].state = "off";
  inst._drawPowerHistory = () => {};
  await inst._fetchPowerHistory();
  const last = (line) => line && line[line.length - 1];
  const { home, grid, ev } = inst._powerSeries;
  return { home: last(home), grid: last(grid), ev: last(ev) };
};
(async () => console.log(JSON.stringify({ outside: await chart(true), inside: await chart(false),
  off: await chart(false, { enabled_entity: "switch.car" }) })))();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_power_chart_draws_the_car_apart_from_the_home(tmp_path):
    script = tmp_path / "p.js"
    script.write_text(POWER_HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(
        ["node", str(script), str(PANEL)], capture_output=True, text=True, check=True,
    ).stdout)
    # same figures as the flow diagram, whichever side of the meter the car is on
    assert out["outside"] == pytest.approx({"home": 0.9, "grid": 7.3, "ev": 6.4})
    assert out["inside"] == pytest.approx({"home": 0.9, "grid": 7.3, "ev": 6.4})
    # a device switched off is not drawn, as in the diagram
    assert out["off"] == {"home": 7.3, "grid": 7.3, "ev": None}


def test_daily_chart_draws_the_car_series():
    source = PANEL.read_text(encoding="utf-8")
    for needle in ('pickOperation(["actual_ev_kwh"])', 'pickOperation(["planned_ev_kwh"])',
                   "[ref.paths.evActual, actualEv, false]", "[ref.paths.evForecast, plannedEv, true]",
                   "ref.evLegend.hidden"):
        assert needle in source, needle
