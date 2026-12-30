"""Managed charger <-> battery PD boundary (plan §7, EV-7, EV-8)."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.control.ev_charging import ManagedLoadPolicy
from custom_components.omnibattery.infra.external_loads import ExternalLoads

from .test_external_loads import _controller, _device, _state


def _policy(measured=2300.0, exclude=1300.0, charge=False, discharge=False):
    return ManagedLoadPolicy("car", measured, exclude, charge, discharge, None, "excluded")


def _with_manager(loads: ExternalLoads, *policies):
    loads.ev_manager = SimpleNamespace(policies={p.key + str(i): p for i, p in enumerate(policies)})
    return loads


def test_ev8_no_manager_is_unchanged():
    states = {"sensor.dev": _state(1000)}
    plain = _controller([_device()], states)
    managed = _with_manager(_controller([_device()], states))
    managed.ev_manager.policies = {}
    assert plain.calculate_adjustment() == managed.calculate_adjustment() == 1000
    assert plain.consumption_delta_kw() == managed.consumption_delta_kw()


def test_policy_counts_without_any_excluded_device():
    """The no-excluded-devices early return must not drop the car (advisor note)."""
    loads = _with_manager(_controller([]), _policy())
    assert loads.calculate_adjustment() == 1300
    assert loads._controller._excluded_included_adjustment == 1300
    assert loads.consumption_delta_kw() == pytest.approx(-2.3)


def test_policy_adds_to_excluded_devices():
    loads = _with_manager(_controller([_device()], {"sensor.dev": _state(1000)}), _policy())
    assert loads.calculate_adjustment() == 2300
    assert loads._controller._excluded_included_adjustment == 2300
    assert loads.consumption_delta_kw() == pytest.approx(-3.3)


def test_a_car_outside_the_grid_meter_is_added_to_the_reading():
    # 2.3 kW of car the meter never saw, 1.3 kW of it from the grid: the PD
    # gets the solar part added, capacity protection still re-adds the grid
    # part, and there is nothing to take out of the home sensor.
    policy = ManagedLoadPolicy("car", 0.0, 1300.0, False, False, None, "excluded", unseen_w=2300.0)
    loads = _with_manager(_controller([]), policy)
    assert loads.calculate_adjustment() == -1000
    assert loads._controller._excluded_included_adjustment == 1300
    assert loads.consumption_delta_kw() == 0
    loads = _with_manager(_controller([_device()], {"sensor.dev": _state(1000)}), policy)
    assert loads.calculate_adjustment() == 0


def test_the_money_count_adds_a_car_outside_the_grid_meter_once():
    # The savings card prices the grid reading plus what the sensor misses.
    outside = ManagedLoadPolicy("car", 0.0, 6400.0, False, False, None, "excluded", unseen_w=6400.0)
    assert _with_manager(_controller([]), outside).unmetered_power_w() == 6400
    # inside the meter the reading already has the car
    assert _with_manager(_controller([]), _policy()).unmetered_power_w() == 0
    # its excluded twin on the same sensor is not counted on top (D10)
    twin = _device(power_sensor="sensor.wb", included_in_consumption=False)
    loads = _with_manager(_controller([twin], {"sensor.wb": _state(6400)}), outside)
    loads._config_entry.data["chargers"] = [{"charger_key": "car", "power_sensor": "sensor.wb"}]
    assert loads.unmetered_power_w() == 6400


def test_a_charger_outside_the_grid_meter_is_not_in_the_home_figures():
    from custom_components.omnibattery import _excluded_devices_panel_config
    from custom_components.omnibattery.chargers.setup import history_load_devices

    data = {"excluded_devices": [{"power_sensor": "sensor.wb"}],
            "chargers": [{"charger_key": "k", "power_sensor": "sensor.wb", "outside_grid_meter": True}]}
    assert history_load_devices(data) == []  # its twin dropped, and never in the home sensor
    [device] = _excluded_devices_panel_config(data, SimpleNamespace(async_get_entity_id=lambda *_: None))
    assert device["is_ev_charger"] and device["included_in_consumption"] is False


def test_ev7_profile_drops_the_whole_car_whatever_the_battery_does():
    """The learned profile is the same with or without a managed session."""
    for exclude in (0.0, 1300.0, 2300.0):
        loads = _with_manager(_controller([]), _policy(exclude=exclude))
        assert loads.consumption_delta_kw() == pytest.approx(-2.3)


def test_d17_excluded_surplus_devices_are_served_before_the_car():
    """The car counts as non-house load, so an excluded solar-surplus device
    sees the surplus left after the real house, not after the car."""
    states = {
        "sensor.dev": _state(1000),
        "sensor.solar": _state(3000),
        "sensor.home": _state(400 + 1000 + 2300),  # house + device + car
    }
    device = _device(allow_solar_surplus=True)
    plain = _controller([device], states, solar_production_sensor="sensor.solar",
                        home_consumption_sensor="sensor.home")
    managed = _with_manager(
        _controller([device], states, solar_production_sensor="sensor.solar",
                    home_consumption_sensor="sensor.home"),
        _policy(exclude=0.0),
    )
    # Without the car accounted, house = 2700 W leaves 300 W -> 700 W excluded.
    assert plain.calculate_adjustment() == 700
    # With it, surplus = 3000 - 400 covers the device -> nothing excluded for it.
    assert managed.calculate_adjustment() == 0


def _blocker_controller(policies):
    calls = []
    controller = SimpleNamespace(
        _ev_charging_mgr=SimpleNamespace(policies=policies),
        set_charge_block=lambda *a, **k: calls.append(("set_charge", a[0])),
        remove_charge_block=lambda *a, **k: calls.append(("remove_charge", a[0])),
        set_discharge_block=lambda *a, **k: calls.append(("set_discharge", a[0])),
        remove_discharge_block=lambda *a, **k: calls.append(("remove_discharge", a[0])),
    )
    return controller, calls


def test_managed_blocks_use_their_own_sources():
    controller, calls = _blocker_controller({"car": _policy(charge=True, discharge=True)})
    ChargeDischargeController._refresh_managed_ev_blocks(controller)
    assert calls == [("set_charge", "managed_ev_solar_priority"),
                     ("set_discharge", "managed_ev_settling")]
    controller, calls = _blocker_controller({"car": _policy()})
    ChargeDischargeController._refresh_managed_ev_blocks(controller)
    assert calls == [("remove_charge", "managed_ev_solar_priority"),
                     ("remove_discharge", "managed_ev_settling")]


def test_managed_blocks_without_chargers_only_remove():
    controller, calls = _blocker_controller({})
    controller._ev_charging_mgr = None
    ChargeDischargeController._refresh_managed_ev_blocks(controller)
    assert [c[0] for c in calls] == ["remove_charge", "remove_discharge"]


def test_prepare_cycle_runs_before_manual_mode_and_blockers():
    """The policy is current before any early return (plan §7.2)."""
    source = inspect.getsource(ChargeDischargeController._run_control_cycle)
    prepare = source.index("ev_mgr.prepare_cycle()")
    assert prepare < source.index("if self.manual_mode_enabled:")
    assert prepare < source.index("self._refresh_operation_blockers()")
    assert source.index("calculate_adjustment()") < source.index("abs(sensor_actual - active_target) < self.deadband")
    blockers = inspect.getsource(ChargeDischargeController._refresh_operation_blockers)
    assert blockers.index("_refresh_managed_ev_blocks()") < blockers.index(
        "_refresh_surplus_price_hold_block()"
    )


def test_d10_managed_charger_wins_over_its_excluded_twin():
    states = {"sensor.wallbox": _state(2300), "sensor.heater": _state(500)}
    devices = [_device(power_sensor="sensor.wallbox"), _device(power_sensor="sensor.heater")]
    loads = _controller(devices, states)
    assert loads.calculate_adjustment() == 2800  # today: both excluded
    loads._config_entry.data["chargers"] = [{"charger_key": "k", "power_sensor": "sensor.wallbox"}]
    _with_manager(loads, _policy(measured=2300, exclude=2300))
    # The car is counted once (by its policy), the heater unchanged.
    assert loads.calculate_adjustment() == 2800
    assert loads.consumption_delta_kw() == pytest.approx(-2.8)
    # The status sensors go by the configured index: the heater stays at 1.
    assert set(loads.device_status) == {1}
    assert loads.device_status[1]["power_sensor"] == "sensor.heater"


async def test_d10_repair_button_removes_the_excluded_twin():
    from custom_components.omnibattery.repairs import ExcludedTwinRepairFlow, async_create_fix_flow

    entry = SimpleNamespace(entry_id="e", data={"excluded_devices": [
        {"power_sensor": "sensor.wb"}, {"power_sensor": "sensor.heater"}]})
    reloads = []

    def update(e, data):
        e.data = data

    async def reload(entry_id):
        reloads.append(entry_id)

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_entry=lambda _id: entry,
                                       async_update_entry=update, async_reload=reload),
        async_create_task=lambda coro: coro,
    )
    flow = await async_create_fix_flow(hass, "charger_duplicate_excluded_k",
                                       {"entry_id": "e", "sensor": "sensor.wb"})
    assert isinstance(flow, ExcludedTwinRepairFlow)
    flow.hass = hass
    pending = []
    hass.async_create_task = pending.append
    result = await flow.async_step_confirm({})
    assert result["type"] == "create_entry"
    assert entry.data["excluded_devices"] == [{"power_sensor": "sensor.heater"}]
    await pending[0]
    assert reloads == ["e"]
