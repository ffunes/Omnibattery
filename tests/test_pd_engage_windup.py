"""Regression: a battery slow to start lets the PD wind the order up past the demand.

A Zendure SolarFlow 2400 AC+ sent from idle to charge reports 0 W for 10-18 s
before it starts. The incremental law keeps integrating the export and winds the
order up to the rating; the battery then starts at it against ~400 W of surplus,
the grid imports ~2 kW, the order is kicked back to idle and the next start is
slow again: a cycle every ~20 s, seen on the reference install on 4 of 5 days
(2026-12-17..21).

While the battery has not started the order may grow to what it would take
(measured - error, the feedforward's deadbeat), never past it.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.util import dt as dt_util

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import (
    DEFAULT_GRID_FILTER_TAU,
    DEFAULT_PD_DEADBAND,
    DEFAULT_PD_DIRECTION_HYSTERESIS,
    DEFAULT_PD_KD,
    DEFAULT_PD_KP,
    DEFAULT_PD_MAX_POWER_CHANGE,
)

from tests.test_control_sample_scheduling import _async_false, _main_controller, _state

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _run(house_w, start_after, cycles, monkeypatch, telemetry_lag=0, reliable=True, **tuning):
    """One 1 s cycle per reading against a battery that delivers nothing until it
    has held an order in one direction for ``start_after`` cycles, then delivers
    the order. Its telemetry trails by ``telemetry_lag`` cycles, the meter does not.
    Returns [(order_w, flowing_w)], positive for a charge."""
    clock = [T0]
    monkeypatch.setattr(dt_util, "utcnow", lambda: clock[0])
    state_holder = {"state": _state(house_w, T0)}
    controller = _main_controller(state_holder, [])
    battery = controller.coordinators[0]
    battery.capabilities = SimpleNamespace(actuator_latency_s=3.0)  # Zendure
    orders = [0.0]
    delivered = [0.0] * (telemetry_lag + 1)
    plant = {"flowing": 0.0, "held": 0}

    async def _record(_coordinator, charge, discharge):
        orders.append(charge - discharge)

    controller.__dict__.update(
        previous_power=0.0,
        previous_error=float(house_w),
        last_output_sign=0,
        kp=DEFAULT_PD_KP,
        kd=DEFAULT_PD_KD,
        ki=0,
        dt=2.0,
        derivative_tau=3.0,
        max_power_change_per_cycle=DEFAULT_PD_MAX_POWER_CHANGE,
        direction_hysteresis=DEFAULT_PD_DIRECTION_HYSTERESIS,
        deadband=DEFAULT_PD_DEADBAND,
        min_charge_power=0,
        min_discharge_power=0,
        oscillation_threshold=3,
        _grid_filter_ema=None,
        _grid_filter_tau=DEFAULT_GRID_FILTER_TAU,
        _zero_cross_since=None,
        _flip_hyst_suppressed=False,
        _step_candidate=None,
        _last_feedforward_monotonic=None,
        _last_feedforward_sign=0,
        _measured_battery_power=lambda: delivered[-1 - telemetry_lag],
        _delivered_power_reliable=lambda: reliable,
        saturation_backcalc_threshold=150.0,
        saturation_backcalc_cycles=3,
        saturation_backcalc_fallback_s=15.0,
        _saturation_cycles=0,
        _saturation_shortfall_since=None,
        _backcalc_is_saturated=lambda _is_charging: False,
        _should_log_rate_limiter=lambda _change: False,
        _clear_rate_limiter_state=lambda: None,
        _set_battery_power=_record,
        _is_grid_at_min_soc_discharge_window=lambda: False,
        # Past the slow-sensor recovery streak, whose repair call needs a real hass.
        _fast_sensor_intervals=10_000,
    )
    controller.__dict__.update(tuning)
    controller._power_distribution._rebalance_expired_load_sharing_hold = _async_false
    for name in (
        "_filter_grid_sample",
        "_check_feedforward_step",
        "_compute_no_pd_new_power",
        "_compute_pd_new_power",
        "_apply_zero_cross_hold",
        "_apply_min_power",
    ):
        setattr(controller, name, getattr(ChargeDischargeController, name).__get__(
            controller, ChargeDischargeController
        ))

    log = []
    for i in range(1, cycles + 1):
        clock[0] = T0 + timedelta(seconds=i)
        order = orders[-1]
        same_direction = order != 0 and (plant["held"] == 0 or (order > 0) == (plant["last"] > 0))
        plant["held"] = plant["held"] + 1 if same_direction else (1 if order else 0)
        plant["last"] = order
        plant["flowing"] = order if plant["held"] > start_after else 0.0
        delivered.append(plant["flowing"])
        # +-1 W so every reading is a new control sample.
        grid = house_w + plant["flowing"] + i % 2
        state_holder["state"] = _state(grid, clock[0])
        asyncio.run(controller._run_control_cycle(now=clock[0]))
        log.append((orders[-1], plant["flowing"]))
    return log


@pytest.mark.parametrize("house_w", [-400, 400], ids=["charge_from_surplus", "discharge_to_load"])
def test_order_does_not_wind_up_while_the_battery_has_not_started(house_w, monkeypatch):
    log = _run(house_w, start_after=15, cycles=15, monkeypatch=monkeypatch)

    demand = abs(house_w)
    # The first seconds belong to a battery that starts normally; after that a
    # silent battery may be asked for the demand, not for more.
    late = [abs(order) for order, flowing in log[4:] if flowing == 0]
    assert late and max(late) <= demand + DEFAULT_PD_DEADBAND, (
        f"order wound up past the {demand} W demand while the battery read 0 W: {late}"
    )


@pytest.mark.parametrize("start_after", [1, 15], ids=["starts_at_once", "starts_late"])
def test_a_slow_start_still_reaches_the_real_demand(start_after, monkeypatch):
    """The cap is the demand itself: a big surplus is still asked for in full,
    late starter or not."""
    log = _run(-1500, start_after=start_after, cycles=25, monkeypatch=monkeypatch)

    assert max(order for order, _flowing in log) >= 1500 - DEFAULT_PD_DEADBAND


@pytest.mark.parametrize("house_w", [-1500, 1500], ids=["charge", "discharge"])
def test_unreliable_telemetry_does_not_cut_the_order_of_a_started_battery(house_w, monkeypatch):
    """Anker reads 0 W for seconds after it started (#522). The meter is already
    close to balance by then, so the deadbeat is close to 0 and is not the demand."""
    log = _run(house_w, start_after=1, cycles=20, monkeypatch=monkeypatch,
               telemetry_lag=4, reliable=False)

    orders = [abs(order) for order, _flowing in log]
    assert all(b >= a - DEFAULT_PD_DEADBAND for a, b in zip(orders, orders[1:])), orders


@pytest.mark.parametrize("house_w", [-400, 400], ids=["charge", "discharge"])
def test_a_meter_past_balance_means_the_battery_started(house_w, monkeypatch):
    """The order overshot in the grace seconds and the battery started at it: the
    meter asks for less while the telemetry still reads 0 W. Capped there the order
    went to 0, the battery stopped, and the next start did the same."""
    monkeypatch.setattr(
        ChargeDischargeController, "_check_feedforward_step", lambda _self, _error: False
    )
    log = _run(house_w, start_after=3, cycles=30, monkeypatch=monkeypatch, telemetry_lag=2,
               kp=0.9, kd=0.2, max_power_change_per_cycle=2000)

    assert all(order != 0 for order, _flowing in log), log
