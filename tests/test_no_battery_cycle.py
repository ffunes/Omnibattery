"""Control cycle without batteries: no battery plan, no battery talk (cuts 4 and 5).

Every guard reads the configured battery list. The same cycle with a battery
configured is checked next to each case: it must behave as it always did.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery import ChargeDischargeController
from tests.test_control_sample_scheduling import _main_controller, _state
from tests.test_grid_import_cap import _ctrl

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
NO_BATTERIES = {"batteries": []}
ONE_BATTERY = {"batteries": [{"name": "Venus"}]}


def _cycle_controller(data: dict, *, excluded_w: float = 0.0):
    controller = _main_controller({"state": _state(1500, NOW)}, [])
    if not data["batteries"]:
        controller.coordinators = []
    controller.config_entry = SimpleNamespace(entry_id="e", data=data)
    controller.predictive_charging_enabled = True
    controller.predictive_charging_mode = "dynamic_pricing"
    controller.grid_charging_active = False
    controller._grid_charge_waiting = False
    controller._predictive_dispatch_errors = 0
    controller._handle_dynamic_pricing_predictive_charging = AsyncMock()
    controller._pricing_mgr._maybe_refresh_service_prices = AsyncMock()
    controller._external_loads.calculate_adjustment = lambda: excluded_w
    return controller


@pytest.mark.parametrize("data,plans", [(NO_BATTERIES, False), (ONE_BATTERY, True)])
def test_the_battery_plan_runs_only_with_a_battery(data, plans):
    controller = _cycle_controller(data)

    asyncio.run(controller._run_control_cycle(now=NOW))

    assert controller._handle_dynamic_pricing_predictive_charging.await_count == int(plans)
    # Without the plan, the cycle itself keeps the car's price slots fresh.
    assert controller._pricing_mgr._maybe_refresh_service_prices.await_count == int(not plans)


@pytest.mark.parametrize("data,logged", [(NO_BATTERIES, False), (ONE_BATTERY, True)])
def test_no_battery_demand_is_reported_without_a_battery(data, logged, caplog):
    caplog.set_level(logging.INFO, logger="custom_components.omnibattery")
    controller = _cycle_controller(data, excluded_w=3680.0)

    asyncio.run(controller._run_control_cycle(now=NOW))

    assert any("Reducing battery demand" in r.getMessage() for r in caplog.records) is logged


@pytest.mark.parametrize("data,warned", [(NO_BATTERIES, False), (ONE_BATTERY, True)])
def test_import_over_the_limit_warns_only_where_a_battery_could_cover_it(data, warned, caplog):
    caplog.set_level(logging.WARNING, logger="custom_components.omnibattery")
    ctrl = _ctrl(cap=5000, reserve=False)
    ctrl.config_entry = SimpleNamespace(data=data)
    if not data["batteries"]:
        ctrl.coordinators = []
    ctrl._cap_shortfall_since = time.monotonic() - 31  # over the limit for half a minute

    ctrl._apply_capacity_protection(6000.0, 0.0)

    assert any("Grid import cap" in r.getMessage() for r in caplog.records) is warned


def test_a_stub_without_an_entry_counts_as_having_batteries():
    """Only an entry saved with an empty list is "no batteries"."""
    from custom_components.omnibattery import _no_batteries

    assert _no_batteries(SimpleNamespace(config_entry=SimpleNamespace(data=NO_BATTERIES)))
    assert not _no_batteries(SimpleNamespace(config_entry=SimpleNamespace(data=ONE_BATTERY)))
    assert not _no_batteries(SimpleNamespace(config_entry=SimpleNamespace(data={})))
    assert not _no_batteries(object.__new__(ChargeDischargeController))


@pytest.mark.parametrize("data,invalidated", [(NO_BATTERIES, False), (ONE_BATTERY, True)])
def test_the_cars_plan_invalidates_a_battery_plan_only_where_there_is_one(data, invalidated):
    controller = object.__new__(ChargeDischargeController)
    controller.config_entry = SimpleNamespace(data=data)
    controller._dp_config_dirty = False

    controller.invalidate_predictive_plan("EV plan changed")

    assert controller._dp_config_dirty is invalidated
