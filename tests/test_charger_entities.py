"""Charger entities: presence gating, stable ids, knobs write entry.data."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.omnibattery.chargers.base import STATUS_CHARGING, ChargerTelemetry
from custom_components.omnibattery.chargers.entities import charger_entities

PLATFORMS = ("select", "number", "switch", "datetime", "sensor", "binary_sensor")
CAR = {"name": "Leaf", "soc_sensor": "sensor.leaf_soc", "capacity_kwh": 40.0,
       "connected_sensor": "binary_sensor.leaf_plug"}


def _env(chargers):
    entry = SimpleNamespace(entry_id="e1", data={"chargers": chargers})
    changed = []
    manager = SimpleNamespace(
        on_config_changed=changed.append,
        telemetry=lambda _k: ChargerTelemetry(status=STATUS_CHARGING, power_w=2300.0),
        status=lambda _k: {"reason": "solar", "target_a": 10},
        plan_attributes=lambda _k: None,
    )

    def update_entry(e, data):
        e.data = data

    hass = SimpleNamespace(
        data={"omnibattery": {"e1": {"controller": SimpleNamespace(_ev_charging_mgr=manager)}}},
        config_entries=SimpleNamespace(async_update_entry=update_entry),
    )
    return hass, entry, changed


def test_no_charger_no_entities():
    hass, entry, _ = _env([])
    assert all(charger_entities(hass, entry, p) == [] for p in PLATFORMS)


def test_ids_hang_on_the_immutable_key():
    hass, entry, _ = _env([{"charger_key": "garage", "name": "A"}])
    ids = {e.unique_id for p in PLATFORMS for e in charger_entities(hass, entry, p)}
    assert all(i.startswith("omnibattery_charger_garage_") for i in ids) and len(ids) == 19
    entry.data["chargers"][0]["name"] = "B"
    assert ids == {e.unique_id for p in PLATFORMS for e in charger_entities(hass, entry, p)}


def test_target_soc_only_with_car_soc_and_capacity():
    hass, entry, _ = _env([{"charger_key": "k"}])
    keys = {e.translation_key for e in charger_entities(hass, entry, "number")}
    assert "charger_target_soc" not in keys
    hass, entry, _ = _env([{"charger_key": "k", "soc_sensor": "sensor.car", "vehicle_capacity_kwh": 60}])
    keys = {e.translation_key for e in charger_entities(hass, entry, "number")}
    assert "charger_target_soc" in keys


async def test_select_writes_entry_data_and_tells_the_manager():
    hass, entry, changed = _env([{"charger_key": "k"}])
    mode = next(e for e in charger_entities(hass, entry, "select") if e.translation_key == "charger_mode")
    mode.async_write_ha_state = lambda: None
    assert mode.current_option == "off"
    await mode.async_select_option("solar")
    assert entry.data["chargers"][0]["mode"] == "solar" and changed == ["k"]
    assert mode.current_option == "solar"


async def test_car_select_follows_the_manager_and_hands_it_a_pick():
    hass, entry, _ = _env([{"charger_key": "k", "vehicles": [CAR, {**CAR, "name": "Tesla"}]}])
    manager = hass.data["omnibattery"]["e1"]["controller"]._ev_charging_mgr
    picked = []
    manager.vehicle_index = lambda _cfg, _key: None
    manager.select_vehicle = lambda key, index: picked.append((key, index))
    select = next(e for e in charger_entities(hass, entry, "select") if e.translation_key == "charger_vehicle")
    assert select.options == ["Leaf", "Tesla"] and select.current_option is None
    await select.async_select_option("Tesla")
    assert picked == [("k", 1)]
    manager.vehicle_index = lambda _cfg, _key: 0
    assert select.current_option == "Leaf"
    # one car with no "connected" sensor is always that car: nothing to pick
    hass, entry, _ = _env([{"charger_key": "k", "soc_sensor": "sensor.car", "vehicle_capacity_kwh": 60}])
    assert "charger_vehicle" not in {e.translation_key for e in charger_entities(hass, entry, "select")}


def test_live_values_come_from_the_manager():
    hass, entry, _ = _env([{"charger_key": "k"}])
    sensors = {e.translation_key: e for e in charger_entities(hass, entry, "sensor")}
    assert sensors["charger_power"].native_value == 2300.0
    assert sensors["charger_control_status"].native_value == "solar"
    assert sensors["charger_effective_limit"].native_value == 10
    binaries = {e.translation_key: e for e in charger_entities(hass, entry, "binary_sensor")}
    assert binaries["charger_vehicle_plugged"].is_on and not binaries["charger_fault"].is_on


def test_every_charger_string_exists_in_all_languages():
    import json
    from pathlib import Path

    from custom_components.omnibattery.control.ev_charging import MODES, PRIORITIES, REASONS

    root = Path(__file__).parents[1] / "custom_components" / "omnibattery"
    hass, entry, _ = _env([{"charger_key": "k", "vehicles": [CAR] * 3}])
    files = [root / "strings.json", *sorted((root / "translations").glob("*.json"))]
    assert len(files) == 7
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        for platform in PLATFORMS:
            for entity in charger_entities(hass, entry, platform):
                assert doc["entity"][platform][entity.translation_key]["name"], (path.name, entity.translation_key)
        states = doc["entity"]
        assert set(states["select"]["charger_mode"]["state"]) == set(MODES), path.name
        assert set(states["select"]["charger_priority"]["state"]) == set(PRIORITIES), path.name
        assert set(states["sensor"]["charger_control_status"]["state"]) == set(REASONS), path.name
        for step in ("chargers", "charger_edit", "charger_departures", "charger_slots", "charger_remove",
                     "charger_vehicle", "charger_more_vehicles"):
            assert doc["options"]["step"][step]["title"], (path.name, step)
        assert doc["options"]["step"]["chargers"]["menu_options"]["charger_vehicles"], path.name
        assert set(doc["options"]["step"]["charger_vehicle"]["data"]) == {
            "remove_vehicle", "name", "soc_sensor", "capacity_kwh", "vehicle_phases", "connected_sensor"}, path.name
        assert doc["options"]["error"]["vehicle_incomplete"], path.name
        for slot in ("charger_target_soc", "charger_target_soc_2", "charger_target_soc_3"):
            assert "{vehicle}" in doc["entity"]["number"][slot]["name"], (path.name, slot)
        assert doc["options"]["step"]["charger_edit"]["data"]["outside_grid_meter"], path.name
        for issue in ("charger_commands_failing", "ocpp_port_unavailable"):
            assert doc["issues"][issue]["description"], (path.name, issue)
        # hassfest: a fixable issue has a fix_flow and no description of its own
        twin = doc["issues"]["charger_duplicate_excluded"]
        assert "description" not in twin, path.name
        assert twin["fix_flow"]["step"]["confirm"]["description"], path.name


def test_decide_reasons_are_all_declared():
    import inspect
    import re

    from custom_components.omnibattery.control import ev_charging

    source = inspect.getsource(ev_charging.decide)
    said = set(re.findall(r'"([a-z_]+)"', source))
    assert said <= set(ev_charging.REASONS) | set(ev_charging.MODES), said - set(ev_charging.REASONS)


def test_diagnostics_show_the_decision_and_redact_secrets():
    from custom_components.omnibattery.control import ev_charging as ev
    from custom_components.omnibattery.diagnostics import TO_REDACT, _ev_chargers_info

    from .charger_sim import SimCharger

    entry = SimpleNamespace(data={"chargers": [{"charger_key": "k"}]})
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None))
    manager = ev.EVChargingManager(hass, entry, SimpleNamespace(), {"k": SimCharger()})
    manager._telemetry["k"] = ChargerTelemetry(status=STATUS_CHARGING, power_w=1.0)
    info = _ev_chargers_info(SimpleNamespace(_ev_charging_mgr=manager))
    assert info["k"]["reason"] == "starting" and info["k"]["telemetry"]["status"] == "charging"
    assert info["k"]["capabilities"]["min_current_a"] == 6
    assert {"auth_secret", "charge_point_id"} <= TO_REDACT
    assert _ev_chargers_info(SimpleNamespace()) == {}


async def test_entity_backend_is_left_at_the_safe_current_on_a_clean_stop():
    from custom_components.omnibattery.chargers.entity_driver import EntityChargerDriver

    calls = []

    async def call(domain, service, data, blocking=True):
        calls.append((domain, service, data.get("value")))

    hass = SimpleNamespace(services=SimpleNamespace(async_call=call),
                           states=SimpleNamespace(get=lambda _e: None))
    driver = EntityChargerDriver(hass, {"current_entity": "number.i", "power_sensor": "sensor.p",
                                        "switch_entity": "switch.s"})
    await driver.async_close(8)
    assert calls == [("switch", "turn_on", None), ("number", "set_value", 8.0)]
    calls.clear()
    await driver.async_close(None)               # monitor mode: untouched
    assert calls == []


def _targets(hass, entry):
    return {e.translation_key: e for e in charger_entities(hass, entry, "number")
            if e.translation_key.startswith("charger_target_soc")}


async def test_each_car_has_its_own_soc_target_kept_in_its_record():
    cars = [{**CAR, "name": "Tesla", "target_soc": 70}, CAR, {"name": "Bike", "connected_sensor": "x"}]
    hass, entry, changed = _env([{"charger_key": "k", "vehicles": cars}])
    targets = _targets(hass, entry)
    # the third has no SOC sensor or capacity: no % target for it
    assert set(targets) == {"charger_target_soc", "charger_target_soc_2"}
    assert targets["charger_target_soc"].unique_id == "omnibattery_charger_k_target_soc"  # the old id
    assert targets["charger_target_soc"].native_value == 70
    assert targets["charger_target_soc_2"].native_value == 80  # never moved
    assert targets["charger_target_soc_2"].translation_placeholders == {"vehicle": "Leaf"}
    second = targets["charger_target_soc_2"]
    second.async_write_ha_state = lambda: None
    await second.async_set_native_value(90)
    stored = entry.data["chargers"][0]["vehicles"]
    assert [car.get("target_soc") for car in stored] == [70, 90, None] and changed == ["k"]
    # the first car is removed: the second moves up with its own target
    entry.data["chargers"][0]["vehicles"] = stored[1:]
    assert _targets(hass, entry)["charger_target_soc"].native_value == 90


async def test_a_car_stored_on_the_charger_is_car_one():
    # Records from before the Cars screen: nothing is moved until something is written.
    hass, entry, _ = _env([{"charger_key": "k", "soc_sensor": "sensor.car",
                            "vehicle_capacity_kwh": 60, "target_soc": 65}])
    target = _targets(hass, entry)["charger_target_soc"]
    assert target.native_value == 65 and target.translation_placeholders == {"vehicle": "EV"}
    target.async_write_ha_state = lambda: None
    await target.async_set_native_value(75)
    assert entry.data["chargers"][0]["vehicles"] == [
        {"soc_sensor": "sensor.car", "capacity_kwh": 60, "target_soc": 75}]


def test_a_departure_that_has_passed_is_not_shown():
    """D#1140: the plan ignores a past override, so the entity shows none."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    now = dt_util.utcnow()
    hass, entry, _ = _env([{"charger_key": "k", "next_departure": (now + timedelta(hours=1)).isoformat()}])
    departure = charger_entities(hass, entry, "datetime")[0]
    assert departure.native_value == now + timedelta(hours=1)
    entry.data["chargers"][0]["next_departure"] = (now - timedelta(hours=1)).isoformat()
    assert departure.native_value is None


def test_without_batteries_the_battery_controls_are_not_created():
    """Priority, "battery first up to", house reserve and "battery may feed the car"."""
    cfg = {"charger_key": "garage", "name": "A", "vehicles": [CAR]}
    hass, entry, _ = _env([cfg])
    with_battery = {e.unique_id for p in PLATFORMS for e in charger_entities(hass, entry, p)}
    entry.data["batteries"] = []
    without = {e.unique_id for p in PLATFORMS for e in charger_entities(hass, entry, p)}

    assert with_battery - without == {
        f"omnibattery_charger_garage_{kind}"
        for kind in ("priority", "battery_until_pct", "home_reserve_soc", "battery_supply")
    }
    assert without < with_battery
