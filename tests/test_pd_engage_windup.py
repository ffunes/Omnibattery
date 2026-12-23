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


# --- two batteries: one delivers, the other is still starting -----------------------
#
# Reference install, 2026-12-22: the Zendure read 0 W for 12-17 s after its order while
# the Venus v3 took the whole ~2100 W surplus. Judged on the fleet's summed power the
# fleet had started, the order wound up, and the Zendure started at ~2100 W on top of
# the v3: ~2000 W of import, both batteries to 0, and again.


class _Battery(SimpleNamespace):
    __hash__ = object.__hash__


def _battery(name, **capabilities):
    return _Battery(
        name=name, is_available=True, _is_shutting_down=False, max_soc=100, min_soc=10,
        data={"battery_soc": 50, "battery_power": 0.0},
        driver=SimpleNamespace(
            ac_contribution_w=lambda data, *_order: data["battery_power"],
            is_self_managed=lambda _data: False,
        ),
        capabilities=SimpleNamespace(**{
            "actuator_latency_s": 3.0, "readback_latency_s": None, "engage_grace_s": None,
            "delivered_power_reliable": True, "supports_power_setpoint": True, **capabilities,
        }),
        commanded_charge_power=0, commanded_discharge_power=0,
    )


class _Fleet:
    """The real control cycle over two batteries sharing the order evenly.

    ``fast`` delivers its order the next second. ``slow`` delivers nothing until it has
    held an order in one direction for ``start_after`` seconds, and its reading trails
    by ``telemetry_lag`` seconds. The meter sees both at once.
    """

    def __init__(self, monkeypatch, start_after=15, telemetry_lag=0, **tuning):
        self.now = T0
        monkeypatch.setattr(dt_util, "utcnow", lambda: self.now)
        self.start_after, self.lag = start_after, telemetry_lag
        self.fast, self.slow = _battery("fast"), _battery("slow")
        self.batteries = [self.fast, self.slow]
        self.order = {b: 0.0 for b in self.batteries}
        self.flowing = {b: 0.0 for b in self.batteries}
        self.held, self.slow_history = 0, [0.0] * (telemetry_lag + 1)
        self.meter = {"state": _state(0, T0)}
        c = self.controller = _main_controller(self.meter, [])
        c.__dict__.update(
            coordinators=self.batteries,
            previous_power=0.0, previous_error=0.0, last_output_sign=0,
            kp=DEFAULT_PD_KP, kd=DEFAULT_PD_KD, ki=0, dt=2.0, derivative_tau=3.0,
            max_power_change_per_cycle=DEFAULT_PD_MAX_POWER_CHANGE,
            direction_hysteresis=DEFAULT_PD_DIRECTION_HYSTERESIS, deadband=DEFAULT_PD_DEADBAND,
            min_charge_power=0, min_discharge_power=0, oscillation_threshold=3,
            _grid_filter_ema=None, _grid_filter_tau=DEFAULT_GRID_FILTER_TAU,
            _zero_cross_since=None, _flip_hyst_suppressed=False,
            saturation_backcalc_threshold=150.0, saturation_backcalc_cycles=3,
            saturation_backcalc_fallback_s=15.0, _saturation_cycles=0,
            _saturation_shortfall_since=None, _backcalc_is_saturated=lambda _is_charging: False,
            _should_log_rate_limiter=lambda _change: False,
            _clear_rate_limiter_state=lambda: None,
            _is_grid_at_min_soc_discharge_window=lambda: False,
            _fast_sensor_intervals=10_000,
            _get_available_batteries=lambda *_a, **_k: list(self.batteries),
            _effective_system_capacity=lambda _batteries, is_charging: 5000.0,
            _set_battery_power=self._record,
            _is_manual_slot_owned=lambda _battery: False,
            _is_battery_manual_owned=ChargeDischargeController._is_battery_manual_owned,
            _coordinator_delivered_power=ChargeDischargeController._coordinator_delivered_power,
            _last_commanded_net_sign={}, _charge_engage_started={}, _discharge_engage_started={},
            _engage_delivered={}, _recent_demand_w=[],
            _battery_power_limit=lambda _battery, _is_charging: 2500.0,
        )
        c.__dict__.update(tuning)
        c._power_distribution._rebalance_expired_load_sharing_hold = _async_false
        for name in (
            "_measured_battery_power", "_delivered_power_reliable", "_filter_grid_sample",
            "_compute_no_pd_new_power", "_compute_pd_new_power", "_apply_zero_cross_hold",
            "_apply_min_power",
        ):
            setattr(c, name, getattr(ChargeDischargeController, name).__get__(
                c, ChargeDischargeController
            ))

    async def _record(self, battery, charge, discharge):
        """The bookkeeping of the real _set_battery_power."""
        c, net = self.controller, charge - discharge
        sign = (net > 0) - (net < 0)
        if sign and c._last_commanded_net_sign.get(battery) != sign:
            stamps = c._charge_engage_started if sign > 0 else c._discharge_engage_started
            stamps[battery] = self.now
        c._last_commanded_net_sign[battery] = sign
        battery.commanded_charge_power = max(net, 0)
        battery.commanded_discharge_power = max(-net, 0)
        self.order[battery] = net

    def run(self, house_w, seconds):
        """Returns [(order of each battery, W flowing in the slow one, grid W)], one per second."""
        log = []
        for i in range(seconds):
            self.now += timedelta(seconds=1)
            self.held = self.held + 1 if self.order[self.slow] else 0
            self.flowing[self.fast] = self.order[self.fast]
            self.flowing[self.slow] = (
                self.order[self.slow] if self.held > self.start_after else 0.0
            )
            self.slow_history.append(self.flowing[self.slow])
            self.fast.data["battery_power"] = self.flowing[self.fast]
            self.slow.data["battery_power"] = self.slow_history[-1 - self.lag]
            grid = house_w + sum(self.flowing.values()) + i % 2
            self.meter["state"] = _state(grid, self.now)
            asyncio.run(self.controller._run_control_cycle(now=self.now))
            log.append((tuple(self.order.values()), self.flowing[self.slow], grid))
        return log


def test_a_battery_starting_beside_another_brings_no_more_than_its_share(monkeypatch):
    log = _Fleet(monkeypatch, start_after=15).run(-2100, 30)

    start = next(i for i, (_orders, flowing, _grid) in enumerate(log) if flowing)
    imported = max(grid for _orders, _flowing, grid in log[start:])
    assert imported <= 2100 / 2 + 2 * DEFAULT_PD_DEADBAND, f"{imported:.0f} W imported: {log}"
    # The first one goes on taking the surplus meanwhile, and hands over without a stop.
    assert min(grid for _orders, _flowing, grid in log[10:start]) > -250, log
    assert all(min(orders) > 0 for orders, _flowing, _grid in log[start:]), log


def test_discharging_beside_a_starting_battery_does_not_wind_up_either(monkeypatch):
    """There the discharge ceiling of the mixed-fleet guards holds the order."""
    log = _Fleet(monkeypatch).run(2100, 30)
    assert max(-sum(orders) for orders, _flowing, _grid in log) <= 2100 + 2 * DEFAULT_PD_DEADBAND


def test_a_late_reading_does_not_cut_the_order_of_a_battery_that_started(monkeypatch):
    fleet = _Fleet(monkeypatch, telemetry_lag=2)
    log = fleet.run(-2100, 40)
    start = next(i for i, (_orders, flowing, _grid) in enumerate(log) if flowing)
    assert min(sum(orders) for orders, _flowing, _grid in log[start:]) >= 0.9 * 2100, log


def test_a_battery_that_never_starts_is_covered_only_for_its_grace(monkeypatch):
    fleet = _Fleet(monkeypatch, start_after=10_000)
    (fast, slow), _flowing, _grid = fleet.run(-2100, 35)[28]
    assert fast > 1.5 * slow
    # From the next reading outside the deadband: the split and the order of today,
    # so the write that finds the battery silent and excludes it goes on as before.
    log = fleet.run(-2200, 5)
    assert all(fast == slow for (fast, slow), _flowing, _grid in log[1:]), log


def test_the_cover_never_takes_the_import_past_the_contracted_power(monkeypatch):
    fleet = _Fleet(
        monkeypatch, max_contracted_power=500, _grid_import_cap_w=lambda: 500.0
    )
    monkeypatch.setattr(ChargeDischargeController, "_grid_charge_cap_w", lambda _self: 500.0)
    log = fleet.run(-2100, 30)
    assert max(grid for _orders, _flowing, grid in log) <= 500 + 2 * DEFAULT_PD_DEADBAND, log


def _covering(monkeypatch, **tuning):
    """The first battery takes 2100 W, the second has read 0 W for 10 s."""
    fleet = _Fleet(monkeypatch, previous_power=2100.0, **tuning)
    asyncio.run(fleet._record(fleet.fast, 2100, 0))
    asyncio.run(fleet._record(fleet.slow, 1050, 0))
    fleet.fast.data["battery_power"] = 2100.0
    fleet.now += timedelta(seconds=10)
    return fleet


def _cap(fleet, new_power, error):
    return ChargeDischargeController._cap_until_started(fleet.controller, new_power, error)


def test_a_meter_around_balance_does_not_lift_the_cap(monkeypatch):
    fleet = _covering(monkeypatch)
    for error in (20.0, -20.0, 20.0, -20.0, 20.0):
        fleet.now += timedelta(seconds=1)
        assert _cap(fleet, 2600.0, error) <= 2120.0


@pytest.mark.parametrize("case", ["manual", "excluded", "unreliable"])
def test_a_battery_that_is_not_starting_does_not_cap(case, monkeypatch):
    fleet = _covering(monkeypatch)
    if case == "manual":
        fleet.slow.battery_manual_mode_enabled = True
    elif case == "excluded":  # the pool leaves it out, so its order is 0
        asyncio.run(fleet._record(fleet.slow, 0, 0))
    else:
        fleet.slow.capabilities.delivered_power_reliable = False
    assert _cap(fleet, 2600.0, -20.0) == 2600.0


def test_a_short_dip_of_a_battery_that_delivered_is_not_a_start(monkeypatch):
    """The Venus v3 reads 0 W for 1-4 s every ~123 s."""
    fleet = _covering(monkeypatch)
    fleet.slow.data["battery_power"] = 1050.0
    assert _cap(fleet, 3200.0, -20.0) == 3200.0
    fleet.now += timedelta(seconds=2)
    fleet.fast.data["battery_power"] = 0.0
    assert _cap(fleet, 3200.0, -1000.0) == 3200.0


def test_no_cover_beside_a_battery_whose_reading_trails(monkeypatch):
    fleet = _covering(monkeypatch)
    allocation = {fleet.fast: 1050, fleet.slow: 1050}
    cover = ChargeDischargeController._cover_starting_share
    assert cover(fleet.controller, allocation, 5000.0) == {fleet.fast: 2100, fleet.slow: 1050}
    fleet.slow.capabilities.delivered_power_reliable = False
    assert cover(fleet.controller, allocation, 5000.0) == allocation


# --- the first battery is read every 2-4 s (Venus v3, live 2026-12-22) ---------------


def _handing_over(monkeypatch):
    """The slow one has just started: its reading and the first one's trail the meter."""
    fleet = _covering(monkeypatch)
    fleet.controller._covered_starts = [fleet.slow]
    assert _cap(fleet, 2000.0, 1050.0) == 2100.0  # seen: the total is held
    asyncio.run(fleet._record(fleet.fast, 1050, 0))
    return fleet


def test_no_feedforward_on_a_reading_the_start_left_behind(monkeypatch):
    """12:32:31, both batteries to 0: 1499 W read - 1337 W imported = 162 W."""
    fleet = _handing_over(monkeypatch)
    trail = ChargeDischargeController._start_readings_trail
    assert trail(fleet.controller)
    # 12:32:55: the hold is over and the first one still reads its old power.
    fleet.now += timedelta(seconds=4)
    assert trail(fleet.controller)
    fleet.fast.data["battery_power"] = 1050.0
    fleet.slow.data["battery_power"] = 1050.0
    assert not trail(fleet.controller)


def test_a_battery_that_never_matches_its_order_blocks_it_for_a_while_only(monkeypatch):
    fleet = _handing_over(monkeypatch)  # the first one keeps reading 2100 W
    fleet.now += timedelta(seconds=14)
    assert not ChargeDischargeController._start_readings_trail(fleet.controller)


def test_the_demand_seen_before_a_late_reading_is_not_forgotten(monkeypatch):
    """12:32:38: with the meter near balance and the first one still read at 0 W, the
    2400 W demand left the 3 s window and the order was cut to 1298 W."""
    fleet = _covering(monkeypatch)
    fleet.fast.data["battery_power"] = 0.0
    fleet.controller._engage_delivered = {
        fleet.fast: fleet.controller._charge_engage_started[fleet.fast]
    }
    _cap(fleet, 2400.0, -2400.0)
    for _ in range(5):
        fleet.now += timedelta(seconds=1)
        capped = _cap(fleet, 2400.0, -130.0)
    assert capped == 2400.0


@pytest.mark.parametrize("house_w, start_after, first_read", [
    (-3000, 12, 2), (-2100, 12, 3), (-2100, 9, 1),
])
def test_no_second_peak_with_the_first_battery_read_late(
    house_w, start_after, first_read, monkeypatch
):
    """12:32:55: 2.5 kW ordered again to the first battery, ~1300 W imported."""
    fleet = _Fleet(
        monkeypatch, start_after=start_after, _step_candidate=None, _last_feedforward_monotonic=None,
        _last_feedforward_sign=0, min_charge_power=400,
    )
    controller = fleet.controller
    controller._check_feedforward_step = ChargeDischargeController._check_feedforward_step.__get__(
        controller, ChargeDischargeController
    )
    monkeypatch.setattr(
        "custom_components.omnibattery.time.monotonic", lambda: fleet.now.timestamp()
    )

    class _ReadLate(dict):
        """Read every 4 s."""

        seen = first_read

        def __setitem__(self, key, value):
            self.seen += 1
            if self.seen % 4 == 0:
                super().__setitem__(key, value)

    fleet.fast.data = _ReadLate(fleet.fast.data)
    log = fleet.run(house_w, 40)
    start = next(i for i, (_orders, flowing, _grid) in enumerate(log) if flowing)
    # The share it brings, once; no second peak from an order on the old reading.
    assert max(grid for _orders, _flowing, grid in log[start + 3:]) < 300, log
