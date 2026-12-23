"""Acceptance: the integration installed and used with zero batteries.

The whole path on a real Home Assistant: the setup wizard with 0 batteries and
a fixed tariff, the real ``async_setup_entry``, and control cycles with a fake
meter and a simulated charger (docs/plans/uso-sin-baterias-ocpp.md).
"""
from __future__ import annotations

import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omnibattery.chargers.base import ChargerCapabilities
from custom_components.omnibattery.control import ev_charging as ev
from tests.charger_sim import SimCharger
from tests.flow_harness import drive
from tests.real_hass import (  # noqa: F401  (fixture used by name)
    DOMAIN,
    GRID,
    LOGGER,
    integration_problems,
    notification_ids,
    real_hass,
    repair_ids,
)

KEY = "wallbox"
MAX_IMPORT_W = 5000
CHARGER = {
    "charger_key": KEY, "name": "Wallbox", "backend": "entity", "phases": 1,
    "min_current_a": 6.0, "max_current_a": 16.0, "nominal_voltage_v": 230.0,
    "mode": "off", "priority": "battery_first", "enabled": True,
    "control_enabled": True, "time_slots": [], "departures": {}, "target_kwh": 10,
}
FIXED_TARIFF = {
    "start_time": "00:00:00", "end_time": "08:00:00", "price": 0.08,
    "fixed_tariff_base_price": 0.20,
}
# The only notice a home without batteries may get: the car's own plan.
EV_PLAN_NOTICE = f"omnibattery_ev_plan_{KEY}"


def _controller(hass, entry):
    return hass.data[DOMAIN][entry.entry_id]["controller"]


async def _set_charger(hass, entry, **changes) -> None:
    """Change the charger's record the way its entities do."""
    chargers = [{**c, **changes} for c in entry.data["chargers"]]
    hass.config_entries.async_update_entry(entry, data={**entry.data, "chargers": chargers})
    _controller(hass, entry)._ev_charging_mgr.on_config_changed(KEY)
    await hass.async_block_till_done()


async def _cycle(hass, entry, grid_w: float) -> ev.ChargerState:
    """One control cycle with the meter at ``grid_w`` (import +)."""
    hass.states.async_set(GRID, str(grid_w), {"unit_of_measurement": "W"})
    controller = _controller(hass, entry)
    await controller.async_update_charge_discharge(dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)
    return controller._ev_charging_mgr.states[KEY]


def _assert_quiet(hass, caplog) -> None:
    problems = integration_problems(caplog)
    assert not problems, " | ".join(problems)
    # Battery talk at INFO: the excluded-device correction of the PD input.
    assert [r.getMessage() for r in caplog.records if "battery demand" in r.getMessage()] == []
    assert notification_ids(hass) <= {EV_PLAN_NOTICE}, notification_ids(hass)
    assert repair_ids(hass) == set()


async def test_install_and_charge_a_car_without_batteries(real_hass, caplog):
    hass = real_hass
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    sim = SimCharger(ChargerCapabilities(min_current_a=6, max_current_a=16))

    # 1. The wizard: sensors -> 0 batteries -> prices (fixed tariff) -> done.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result, steps = await drive(hass, hass.config_entries.flow, result, {
        "user": {"consumption_sensor": GRID, "max_contracted_power": MAX_IMPORT_W},
        "batteries": {"num_batteries": 0},
        "prices": {"configure_prices": True},
        "dynamic_pricing_config": {"price_integration_type": "fixed_tariff"},
        "fixed_tariff_config": FIXED_TARIFF,
    })
    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    assert steps == ["user", "batteries", "prices", "dynamic_pricing_config", "fixed_tariff_config"]
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(result["result"].entry_id)
    assert entry.data["batteries"] == []
    assert entry.state is ConfigEntryState.LOADED

    # 2. The charger, as Configure -> EV chargers would store it; the start again.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "chargers": [dict(CHARGER)]})
    with patch(
        f"{LOGGER}.chargers.setup.async_build_charger_drivers", return_value={KEY: sim}
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    manager = _controller(hass, entry)._ev_charging_mgr

    # 3a. Solar: nothing while importing, `solar` once the export has lasted.
    await _set_charger(hass, entry, mode=ev.MODE_SOLAR)
    assert (await _cycle(hass, entry, 500)).reason == "waiting_surplus"
    state = await _cycle(hass, entry, -2500)
    assert state.reason == "surplus_confirming"
    state.surplus_since -= ev.SOLAR_START_HOLD
    state = await _cycle(hass, entry, -2500)
    assert (state.reason, state.target_a) == ("solar", 8)

    # 3b. Cheapest hours: gets the tariff's price slots and books hours.
    # Departure 24 h ahead, not the default 08:00: any 24 h holds the whole cheap
    # band, while 05:17-08:00 local left too little of it for 10 kWh.
    await _set_charger(hass, entry, mode=ev.MODE_CHEAP,
                       next_departure=(dt_util.utcnow() + timedelta(hours=24)).isoformat())
    await _cycle(hass, entry, 300)
    horizon = dt_util.now().replace(tzinfo=None) + timedelta(hours=24)
    slots = _controller(hass, entry)._pricing_mgr.get_future_price_slots(horizon_end=horizon)
    assert {slot.price for slot in slots} == {0.08, 0.20}
    plan = manager.plans[KEY]
    assert plan.quarters and not plan.at_risk   # not `== 0`: float dust (3.5e-15) on some clocks
    assert {round(q.price, 2) for q in plan.quarters} == {0.08}

    # 3c. Fast: the car is cut to what the maximum import leaves.
    await _set_charger(hass, entry, mode=ev.MODE_FAST)
    sim.limit_a, sim.paused = 16, False  # charging at 3680 W
    manager.states[KEY].sent_a = 16
    state = await _cycle(hass, entry, 6000)  # 1 kW over the 5 kW maximum
    assert (state.reason, state.target_a) == ("import_limit", 11)

    _assert_quiet(hass, caplog)


async def test_removing_the_last_battery_with_manual_mode_on(real_hass, caplog):
    """1 -> 0 in Options: what only a battery entity could switch off goes off."""
    hass = real_hass
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    battery = {"name": "Venus", "host": "192.0.2.10", "port": 502, "brand": "marstek",
               "battery_version": "v3", "max_charge_power": 2500, "max_discharge_power": 2500,
               "max_soc": 100, "min_soc": 12}
    entry = MockConfigEntry(domain=DOMAIN, title="Omnibattery", version=22, data={
        "consumption_sensor": GRID, "max_contracted_power": MAX_IMPORT_W,
        "num_batteries": 1, "batteries": [battery], "primary_battery": "Venus",
        "manual_mode_enabled": True,
        "enable_predictive_charging": True, "predictive_charging_mode": "time_slot",
        "charging_time_slot": [{"start_time": "02:00:00", "end_time": "05:00:00"}],
        "enable_weekly_full_charge": True, "max_price_threshold": 0.05,
    })
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "192.0.2.10_502")}
    )
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", DOMAIN, "192.0.2.10_502_battery_soc", config_entry=entry, device_id=device.id
    )
    registry.async_get_or_create(
        "switch", DOMAIN, "marstek_venus_system_manual_mode", config_entry=entry
    )

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result, steps = await drive(hass, hass.config_entries.options, result, {
        "init": "batteries", "batteries": "battery_count", "battery_count": {"num_batteries": 0},
    })
    assert result["type"] is FlowResultType.CREATE_ENTRY, (steps, result)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["batteries"] == []
    assert entry.data["manual_mode_enabled"] is False
    assert entry.data["enable_weekly_full_charge"] is False
    assert entry.data["enable_predictive_charging"] is False
    assert not entry.data.get("primary_battery")
    assert dr.async_get(hass).async_get(device.id) is None
    leftovers = [e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)]
    assert "192.0.2.10_502_battery_soc" not in leftovers
    assert "marstek_venus_system_manual_mode" not in leftovers

    # The cycle is no longer cut short by manual mode: the price feed is
    # checked and the price providers are refreshed, with no battery plan.
    controller = _controller(hass, entry)
    assert controller.max_price_threshold is None  # no hidden cap on what the car pays
    with patch.object(
        controller._pricing_mgr, "maybe_check_price_data_health",
        wraps=controller._pricing_mgr.maybe_check_price_data_health,
    ) as price_health, patch.object(
        controller._pricing_mgr, "_maybe_refresh_service_prices",
        wraps=controller._pricing_mgr._maybe_refresh_service_prices,
    ) as price_refresh:
        for grid_w in (800, -600, 2000):
            hass.states.async_set(GRID, str(grid_w), {"unit_of_measurement": "W"})
            await controller.async_update_charge_discharge(dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
    # At least: a change of the meter starts a cycle of its own.
    assert price_health.call_count >= 3
    assert price_refresh.await_count >= 3
    assert controller.manual_mode_enabled is False

    assert integration_problems(caplog) == []
    assert notification_ids(hass) == set()
    assert repair_ids(hass) == set()


@pytest.mark.parametrize("grid_w", [1500, -1500])
async def test_cycles_without_a_charger_are_silent(real_hass, caplog, grid_w):
    """A home with only a meter: the cycle runs to the "no batteries" exit."""
    hass = real_hass
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    entry = MockConfigEntry(domain=DOMAIN, title="Omnibattery", version=22, data={
        "consumption_sensor": GRID, "max_contracted_power": MAX_IMPORT_W,
        "num_batteries": 0, "batteries": [],
    })
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    controller = _controller(hass, entry)
    for step in range(3):
        hass.states.async_set(GRID, str(grid_w + step), {"unit_of_measurement": "W"})
        await controller.async_update_charge_discharge(dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    reached_exit = [r for r in caplog.records if "No batteries configured" in r.getMessage()]
    assert len(reached_exit) >= 3  # plus the ones the meter events start
    assert integration_problems(caplog) == []
    assert notification_ids(hass) == set()
    assert repair_ids(hass) == set()
