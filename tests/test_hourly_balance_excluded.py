"""Net Balance does not discharge the battery for an excluded device.

The device's grid import shows in the hour's balance; before, the balance
asked the battery to export it back within the hour, so the battery fed a
load it was told to leave alone. The device's energy now cancels import
above the hour's target, and never asks for import.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

from custom_components.omnibattery.tracking import hourly_balance as hb

from .test_hourly_balance_deliberate import _first_cycle, _run, _setup


def test_device_import_is_not_exported_back():
    mgr, clock, grid, offsets, controller = _setup()
    controller._excluded_included_adjustment = 3000.0
    _first_cycle(mgr, clock)
    _run(mgr, clock, grid, 20, 3000.0)
    assert offsets["hourly_balance"] == 0.0


def test_house_import_next_to_the_device_is_still_compensated():
    mgr, clock, grid, offsets, controller = _setup()
    controller._excluded_included_adjustment = 3000.0
    _first_cycle(mgr, clock)
    _run(mgr, clock, grid, 20, 3300.0)
    # 300 W of house for 20 min = 100 Wh over the 40 min left = -150 W.
    assert -200 < offsets["hourly_balance"] < -100


def test_device_fed_by_the_sun_never_asks_for_import():
    mgr, clock, grid, offsets, controller = _setup()
    controller._excluded_included_adjustment = 3000.0
    _first_cycle(mgr, clock)
    _run(mgr, clock, grid, 20, 0.0)
    assert offsets["hourly_balance"] == 0.0


def test_energy_sensor_that_updates_in_steps():
    mgr, clock, grid, offsets, controller = _setup(ext_mode="direct_kwh")
    controller._excluded_included_adjustment = 3000.0
    _first_cycle(mgr, clock)
    seen = []

    async def go():
        for cycle in range(1, 41):  # 20 min, the sensor moves every 5 min
            clock.t += timedelta(seconds=30)
            if cycle % 10 == 0:
                grid["ext"] -= 3000.0 * 5 / 60 / 1000.0
            await mgr.async_process()
            seen.append(offsets["hourly_balance"])

    with patch.object(hb.dt_util, "now", clock.now), patch.object(hb, "monotonic", clock.mono):
        asyncio.run(go())
    assert all(abs(w) < 20 for w in seen)


def test_grid_charge_with_the_device_on_forgives_nothing_later():
    mgr, clock, grid, offsets, controller = _setup()
    controller._excluded_included_adjustment = 3000.0
    _first_cycle(mgr, clock)
    _run(mgr, clock, grid, 10, 5400.0, grid_charge=True)
    assert mgr._excluded_wh == 0.0
    controller._excluded_included_adjustment = 0.0
    _run(mgr, clock, grid, 10, 600.0)
    assert offsets["hourly_balance"] < -100


def test_device_energy_resets_with_the_hour():
    mgr, clock, grid, _offsets, controller = _setup()
    controller._excluded_included_adjustment = 3000.0
    _first_cycle(mgr, clock)
    _run(mgr, clock, grid, 20, 3000.0)
    assert mgr._excluded_wh > 900
    controller._excluded_included_adjustment = 0.0
    clock.t = clock.t.replace(minute=0) + timedelta(hours=1)
    _run(mgr, clock, grid, 1, 0.0)
    assert mgr._excluded_wh == 0.0
