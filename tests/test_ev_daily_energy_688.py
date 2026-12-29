"""#688: the EV chargers' energy today, as a sensor and as a row apart from Home."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import custom_components.omnibattery.tracking.consumption_tracker as ct
from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.infra.clock import local_now
from custom_components.omnibattery.tracking.consumption_tracker import ConsumptionTracker

PANEL = Path("custom_components/omnibattery/frontend/marstek-panel.js").resolve()


def _state(value, unit="W"):
    return SimpleNamespace(state=str(value), attributes={"unit_of_measurement": unit})


def _tracker(states, sensors):
    tracker = ConsumptionTracker.__new__(ConsumptionTracker)
    tracker._hass = SimpleNamespace(states=states, data={})
    tracker._daily_ev_last = {}
    tracker._controller = SimpleNamespace(
        ev_power_sensors=lambda: sensors,
        _daily_ev_energy_kwh=0.0,
        _daily_home_energy_kwh=20.0,
        _daily_home_energy_date=local_now().date(),
        _daily_solar_energy_kwh=0.0,
        _daily_solar_energy_date=local_now().date(),
        _daily_grid_import_energy_kwh=0.0,
        _daily_grid_export_energy_kwh=0.0,
        _daily_grid_energy_date=local_now().date(),
        _daily_solar_forecast_initial_kwh=None,
        _daily_solar_forecast_initial_date=local_now().date(),
    )
    return tracker


@pytest.mark.asyncio
async def test_each_charger_adds_its_own_energy_and_a_missing_reading_adds_nothing(monkeypatch):
    states = {"sensor.a": _state(7000), "sensor.b": _state(2, "kW")}
    tracker = _tracker(states, ["sensor.a", "sensor.b"])
    clock = [0.0]
    monkeypatch.setattr(ct, "monotonic", lambda: clock[0])

    async def after_an_hour(**changes):
        states.update({f"sensor.{name}": state for name, state in changes.items()})
        clock[0] += 3600.0
        await tracker.accumulate_daily_ev_energy()
        return tracker._controller._daily_ev_energy_kwh

    await tracker.accumulate_daily_ev_energy()
    assert await after_an_hour() == pytest.approx(9.0)  # 7 kWh + 2 kWh
    # one charger lost: the other one keeps counting
    assert await after_an_hour(a=_state("unavailable")) == pytest.approx(11.0)
    # back after the gap: the hour without a reading is not made up
    assert await after_an_hour(a=_state(7000), b=_state("charging")) == pytest.approx(11.0)
    assert await after_an_hour() == pytest.approx(18.0)
    assert tracker._controller._daily_home_energy_kwh == 20.0


@pytest.mark.asyncio
async def test_the_total_survives_a_restart_and_resets_at_midnight():
    saved = {}

    async def _save(data):
        saved.update(data)

    async def _load():
        return saved

    tracker = _tracker({}, [])
    tracker._controller._daily_ev_energy_kwh = 6.5
    tracker._daily_energy_store = SimpleNamespace(async_save=_save)
    await tracker.async_save_daily_energy()

    restored = _tracker({}, [])
    restored._controller.config_entry = SimpleNamespace(data={})
    restored._daily_energy_store = SimpleNamespace(async_load=_load)
    await restored.load_daily_energy()
    assert restored._controller._daily_ev_energy_kwh == 6.5

    restored._daily_ev_last = {"sensor.a": (0.0, 7.0)}
    restored.handle_daily_energy_reset()
    assert restored._controller._daily_ev_energy_kwh == 6.5  # same day
    restored._controller._daily_home_energy_date = None
    restored.handle_daily_energy_reset()
    assert restored._controller._daily_ev_energy_kwh == 0.0
    assert restored._daily_ev_last == {}


def test_the_chargers_counted_are_those_of_the_flow_diagram(monkeypatch):
    registry = SimpleNamespace(async_get_entity_id=lambda _domain, _platform, uid: (
        "sensor.ocpp_power" if uid == "omnibattery_charger_ocpp_power" else None
    ))
    monkeypatch.setattr("homeassistant.helpers.entity_registry.async_get", lambda _hass: registry)
    data = {
        "excluded_devices": [
            {"power_sensor": "sensor.peblar", "is_ev_charger": True},
            {"power_sensor": "sensor.off", "is_ev_charger": True, "enabled": False},
            {"power_sensor": "sensor.wb", "is_ev_charger": True},  # twin of the managed one
            {"power_sensor": None, "is_ev_charger": True, "ev_charger_no_telemetry": True},
            {"power_sensor": "sensor.heater"},
        ],
        "chargers": [{"charger_key": "wb", "power_sensor": "sensor.wb"}, {"charger_key": "ocpp"}],
    }
    controller = SimpleNamespace(hass=None, config_entry=SimpleNamespace(data=data))
    assert ChargeDischargeController.ev_power_sensors(controller) == [
        "sensor.peblar", "sensor.wb", "sensor.ocpp_power",
    ]


HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = { HTMLElement: class {}, customElements: { get: () => null, define: () => {} },
              document: {}, window: {}, console };
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[2], "utf8").replace(/import\.meta\.url/g, '"file:///"');
vm.runInContext(src + "\n;this.__cls = MarstekVenusPanel;", ctx);
// An element that accepts whatever _patch writes on it.
const el = () => new Proxy(() => {}, {
  get: (t, k) => (k in t ? t[k] : (t[k] = el())), set: (t, k, v) => { t[k] = v; return true; },
  apply: () => el() });
const kwh = (v) => ({ state: String(v), attributes: { unit_of_measurement: "kWh" } });
const card = (evKwh, inHome, extra = []) => {
  const inst = Object.create(ctx.__cls.prototype);
  inst._lang2 = () => "en";
  inst._lang = () => "en";
  inst._panelConfig = { excluded_devices: [
    { power_sensor: "sensor.car", is_ev_charger: true, included_in_consumption: inHome },
    { power_sensor: "sensor.pool", included_in_consumption: false }, ...extra] };
  inst._hass = { entities: {}, states: {} };
  const add = (id, key, state) => {
    inst._hass.entities[id] = { entity_id: id, translation_key: key, platform: "omnibattery" };
    inst._hass.states[id] = state;
  };
  add("sensor.home", "system_daily_home_energy", kwh(10));
  if (evKwh != null) add("sensor.ev", "system_daily_ev_charger_energy", kwh(evKwh));
  inst._patchEdge = inst._patchSocCar = () => {};
  inst._updateSavingsCard = () => { throw new Error("daily card done"); };
  const r = { flowSvg: el() };
  inst._r = new Proxy(r, { get: (t, k) => (k in t ? t[k] : (t[k] = el())) });
  try { inst._patch(inst._model()); } catch (e) { if (e.message !== "daily card done") throw e; }
  const shown = r.dEvRow.style.display !== "none";
  return { shown, home: r.dHomeV.innerHTML.split("<")[0], ...(shown && {
    value: r.dEvV.innerHTML.split("<")[0], bar: r.dEvBar.style.width }) };
};
// The energy flow's "% self-sufficient": the house without the car, all in W.
const selfSufficient = (gridW, homeW, carW, car) => {
  const inst = Object.create(ctx.__cls.prototype);
  inst._lang2 = inst._lang = () => "en";
  const w = (v) => ({ state: String(v), attributes: { unit_of_measurement: "W" } });
  inst._panelConfig = { grid_entity: "sensor.grid", home_entity: "sensor.home", excluded_devices: car
    ? [{ power_sensor: "sensor.car", is_ev_charger: true, ...car }] : [] };
  inst._hass = { entities: {}, states: {
    "sensor.grid": w(gridW), "sensor.home": w(homeW), "sensor.car": w(carW) } };
  inst._patchEdge = () => {};
  inst._patchSocCar = () => { throw new Error("hub done"); };
  const r = { flowSvg: el(), car: el() };
  inst._r = new Proxy(r, { get: (t, k) => (k in t ? t[k] : (t[k] = el())) });
  try { inst._patch(inst._model()); } catch (e) { if (e.message !== "hub done") throw e; }
  return r.hubSelf.textContent;
};
const outside = { included_in_consumption: false, outside_grid_meter: true };
if (process.argv[3] === "self") {
  console.log(JSON.stringify({
    noCar: selfSufficient(500, 1000, 0), gridCar: selfSufficient(7000, 8000, 7000, {}),
    houseToo: selfSufficient(7500, 8000, 7000, {}), allGrid: selfSufficient(8000, 8000, 7000, {}),
    outsideCar: selfSufficient(0, 1000, 7000, outside),
    outsideToo: selfSufficient(500, 1000, 7000, outside) }));
} else console.log(JSON.stringify({
  inside: card(2, true), outside: card(20, false), none: card(null, true), stale: card("unavailable", true),
  disabled: card(2, true, [{ is_ev_charger: true, included_in_consumption: false, enabled: false }]),
  over: card(12, true) }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_home_leaves_the_car_out_only_when_the_sensor_contains_it(tmp_path):
    script = tmp_path / "h.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(
        ["node", str(script), str(PANEL)], capture_output=True, encoding="utf-8", check=True,
    ).stdout)
    # the sensor says 10 kWh, 2 of them the car's
    assert out["inside"] == {"shown": True, "home": "8.00", "value": "2.00", "bar": "25%"}
    # wired before the grid meter: never in Home
    assert out["outside"] == {"shown": True, "home": "10.00", "value": "20.00", "bar": "100%"}
    assert out["none"] == out["stale"] == {"shown": False, "home": "10.00"}
    # a disabled charger outside the meter does not put the car back
    assert out["disabled"] == out["inside"]
    assert out["over"]["home"] == "0.00"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_self_sufficiency_is_the_house_s_own_not_the_car_s(tmp_path):
    script = tmp_path / "h.js"
    script.write_text(HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(
        ["node", str(script), str(PANEL), "self"], capture_output=True, encoding="utf-8", check=True,
    ).stdout)
    assert out == {
        "noCar": 50,
        "gridCar": 100,  # 7 kW from the grid for the car, the battery carries the house's 1 kW
        "houseToo": 50,  # half of the house's 1 kW is bought too
        "allGrid": 0,
        # wired before the grid meter: the reading never had the car
        "outsideCar": 100, "outsideToo": 50,
    }
