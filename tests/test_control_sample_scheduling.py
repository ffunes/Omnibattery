"""Regression tests for separating meter health from control samples.

The controller is exercised with small stubs so these tests cover the real
``_run_control_cycle`` and predictive-control branches without requiring a live
Home Assistant event loop or a battery connection.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.core import State

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import PREDICTIVE_MODE_DYNAMIC_PRICING
from custom_components.omnibattery.tracking.non_responsive_tracker import (
    NonResponsiveTracker,
)
from tests.conftest import _FakeMarstekDriver

_TRACKER = "custom_components.omnibattery.tracking.non_responsive_tracker"


class _HashableNamespace(SimpleNamespace):
    __hash__ = object.__hash__
    __eq__ = object.__eq__


async def _async_noop(*_args, **_kwargs):
    return None


async def _async_false(*_args, **_kwargs):
    return False


def _state(value, reported_at, *, updated_at=None, attributes=None):
    return State(
        "sensor.grid_power",
        str(value),
        attributes=attributes or {},
        last_changed=updated_at or reported_at,
        last_reported=reported_at,
        last_updated=updated_at or reported_at,
    )


def _main_controller(state_holder, pd_calls):
    class _Coordinator(SimpleNamespace):
        __hash__ = object.__hash__

    coordinator = _Coordinator(
        _is_shutting_down=False,
        driver=_FakeMarstekDriver(),
        is_available=True,
        data={"battery_soc": 50},
        max_soc=90,
        min_soc=10,
        name="battery",
        commanded_charge_power=0,
        commanded_discharge_power=0,
    )

    async def _max_soc_measurement(*_args, **_kwargs):
        return False

    class _States:
        def get(self, _entity_id):
            return state_holder["state"]

    def _pd(error, sensor_elapsed_s, stale_safety_recalc):
        pd_calls.append((error, sensor_elapsed_s, stale_safety_recalc))
        return -500.0

    controller = SimpleNamespace(
        coordinators=[coordinator],
        _phase_power_limiter=SimpleNamespace(
            enabled=False,
            begin_cycle=lambda: None,
            update_degraded_warning=lambda: None,
        ),
        _non_responsive=SimpleNamespace(
            update_repairs=lambda *a: None,
            clear=lambda c, **k: None,
            last_reason=lambda c, default="": default,
        ),
        _consumption_tracker=None,
        _balance_monitor=None,
        _pricing_mgr=SimpleNamespace(maybe_check_price_data_health=lambda: None),
        manual_mode_enabled=False,
        _weekly_charge_mgr=SimpleNamespace(
            handle_registers=_async_noop, is_battery_full=lambda c: False,
        ),
        _charge_delay_mgr=SimpleNamespace(handle_daily_reset_and_eval=lambda: None),
        _refresh_operation_blockers=lambda: None,
        _try_apply_manual_slot=_async_noop,
        _phase_safety_pending=False,
        _max_soc_mgr=SimpleNamespace(handle_measurement=_max_soc_measurement),
        _apply_dead_meter_fallback=_async_false,
        predictive_charging_enabled=False,
        previous_power=-400.0,
        previous_sensor=None,
        previous_error=0.0,
        first_execution=False,
        last_output_sign=-1,
        last_error_sign=0,
        sign_changes=0,
        error_integral=0.0,
        derivative_filtered=0.0,
        _stale_cycles=0,
        _last_sensor_report_time=None,
        _last_sensor_cadence_time=None,
        _last_control_sample_value=None,
        _control_sample_is_new=True,
        _slow_sensor_issue_created=False,
        _slow_sensor_intervals=0,
        _fast_sensor_intervals=0,
        _max_sensor_stale_s=65.0,
        consumption_sensor="sensor.grid_power",
        config_entry=SimpleNamespace(entry_id="control-sample", data={}),
        hass=SimpleNamespace(states=_States()),
        _apply_meter_transform=lambda state: float(state.state),
        _check_solar_forecast_health=lambda: None,
        _check_main_sensor_liveness=lambda _now=None: None,
        _check_missing_configured_sensors=lambda: None,
        _is_capacity_protection_soc_limited=lambda: False,
        _filter_grid_sample=lambda raw, _elapsed: raw,
        compute_active_target=lambda: 0.0,
        _resolve_home_consumption_sensor=lambda: None,
        _external_loads=SimpleNamespace(
            calculate_adjustment=lambda: 0.0,
            check_ev_charger_state=lambda: (False, False),
        ),
        _hourly_balance_mgr=None,
        _apply_capacity_protection=lambda sensor, target: (target, sensor),
        _apply_icp_excluded_protection=lambda _filtered, sensor, _target: sensor,
        _capacity_protection_force_idle=False,
        deadband=40.0,
        _is_charge_blocked=lambda *_args, **_kwargs: False,
        _is_discharge_blocked=lambda *_args, **_kwargs: False,
        is_charge_blocked=lambda *_args, **_kwargs: False,
        is_discharge_blocked=lambda *_args, **_kwargs: False,
        _stop_blocked_active_batteries=_async_false,
        _stop_all_batteries_for_block=_async_noop,
        _refresh_effective_system_capacities=lambda: None,
        no_pd_mode_enabled=False,
        _check_feedforward_step=lambda _error: False,
        _delivered_power_reliable=lambda: True,
        _compute_pd_new_power=_pd,
        _apply_zero_cross_hold=lambda power, _error, stale_recalc=False: power,
        _apply_min_power=lambda power, _error: power,
        _apply_relay_dwell=lambda power, _error, stale_recalc=False: power,
        _is_operation_allowed=lambda _is_charging: True,
        _price_based_discharge_blocked=False,
        _solar_surplus_discharge_blocked=False,
        _get_available_batteries=lambda is_charging, include_operation_blocks=True: [coordinator],
        _effective_system_capacity=lambda _batteries, is_charging: 2500.0,
        max_contracted_power=0,
        grid_charging_active=False,
        _daily_grid_at_min_soc_kwh=0.0,
        _grid_at_min_soc_last_ts=None,
        _grid_at_min_soc_sensor=None,
        _power_distribution=SimpleNamespace(
            _select_batteries_for_operation=lambda _power, batteries, is_charging=None: batteries,
            _distribute_power_by_limits=lambda power, batteries, is_charging=None: {
                battery: power / len(batteries) for battery in batteries
            },
        ),
        _log_power_command_plan=lambda **_kwargs: None,
        _set_battery_power=_async_noop,
        _update_pd_quality_metrics=lambda *_args, **_kwargs: None,
        _pd_demand_blocked=lambda _error, _commanded_power: False,
        _set_pd_limited=lambda _value: None,
        _set_pd_blocked=lambda _value: None,
        _pd_limited=False,
        _pd_blocked=False,
        _active_discharge_batteries=[],
        _active_charge_batteries=[],
    )
    controller._run_control_cycle = ChargeDischargeController._run_control_cycle.__get__(
        controller, ChargeDischargeController
    )
    controller._track_sensor_report = ChargeDischargeController._track_sensor_report.__get__(
        controller, ChargeDischargeController
    )
    controller._sensor_age_seconds = ChargeDischargeController._sensor_age_seconds.__get__(
        controller, ChargeDischargeController
    )
    controller._sensor_is_within_stale_tolerance = ChargeDischargeController._sensor_is_within_stale_tolerance.__get__(
        controller, ChargeDischargeController
    )
    return controller


def test_repeated_publication_does_not_reapply_pd_but_real_change_runs_once():
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))
    assert len(pd_calls) == 1
    previous_power = controller.previous_power

    # Same transformed value, newer last_reported, unchanged last_updated.
    state_holder["state"] = _state(
        100,
        first_report + timedelta(seconds=4),
        updated_at=first_report,
    )
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=4)))
    assert len(pd_calls) == 1
    assert controller.previous_power == previous_power

    # A real value change is consumed exactly once by the incremental PD path.
    state_holder["state"] = _state(
        200,
        first_report + timedelta(seconds=8),
        updated_at=first_report + timedelta(seconds=8),
    )
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=8)))
    assert len(pd_calls) == 2

    # The watchdog sees the already-consumed state but must not apply P/D again.
    previous_power = controller.previous_power
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=10)))
    assert len(pd_calls) == 2
    assert controller.previous_power == previous_power


def test_full_battery_with_a_charge_episode_clears_the_tracker():
    """A battery at 100%/a confirmed BMS cutoff stops being commanded to
    charge (is_battery_full() in _get_available_batteries), so it never
    reaches _check_non_delivery's charge path again - the only other place
    that clears the non-responsive tracker via the BMS-full exemption.
    _run_control_cycle must clear a charge-side episode directly, or a
    battery that tapered through a brief non-delivery episode on its way to
    100% stays "degraded" forever once idle-full, and a battery_not_delivering
    Repair it already raised never resolves on its own.
    """
    reported_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, reported_at)}
    controller = _main_controller(state_holder, [])
    controller._weekly_charge_mgr.is_battery_full = lambda c: True
    controller._non_responsive = NonResponsiveTracker(fail_threshold=3)
    coord = controller.coordinators[0]
    for _ in range(6):  # grace round (wake) + second threshold-cross (exclude)
        controller._non_responsive.record_non_delivery(
            coord, 1250, 5, reason="charge_non_delivery",
        )
    assert controller._non_responsive.batteries[coord]["degraded_since"] is not None
    controller._non_responsive.batteries[coord]["repair_raised"] = True

    with patch(f"{_TRACKER}.ir.async_delete_issue") as delete_issue:
        asyncio.run(controller._run_control_cycle(now=reported_at))

    assert controller._non_responsive.batteries[coord]["fail_count"] == 0
    assert controller._non_responsive.batteries[coord]["degraded_since"] is None
    delete_issue.assert_called_once()


def test_full_battery_with_a_discharge_episode_is_left_alone():
    """A full battery is still a live discharge candidate: if it ACKs a
    discharge set-point but stays in Standby, _check_non_delivery deliberately
    records standby_no_delivery to drive the wake/reconnect recovery (#26).
    The full-battery sweep must not wipe that just because SOC also reads
    full, or a genuine discharge fault (or a record_comm_failure reason, none
    of which carry the charge_ prefix either) never reaches exclusion or its
    own Repair.
    """
    reported_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, reported_at)}
    controller = _main_controller(state_holder, [])
    controller._weekly_charge_mgr.is_battery_full = lambda c: True
    controller._non_responsive = NonResponsiveTracker(fail_threshold=3)
    coord = controller.coordinators[0]
    for _ in range(6):  # grace round (wake) + second threshold-cross (exclude)
        controller._non_responsive.record_non_delivery(
            coord, 600, 0, reason="standby_no_delivery",
        )
    fail_count_before = controller._non_responsive.batteries[coord]["fail_count"]
    degraded_since_before = controller._non_responsive.batteries[coord]["degraded_since"]
    assert degraded_since_before is not None
    # Repair already open for the discharge fault: it must stay open.
    degraded_since_before -= timedelta(days=1)
    controller._non_responsive.batteries[coord]["degraded_since"] = degraded_since_before
    controller._non_responsive.batteries[coord]["repair_raised"] = True

    with patch(f"{_TRACKER}.ir.async_delete_issue") as delete_issue:
        asyncio.run(controller._run_control_cycle(now=reported_at))

    delete_issue.assert_not_called()

    assert controller._non_responsive.batteries[coord]["fail_count"] == fail_count_before
    assert controller._non_responsive.batteries[coord]["degraded_since"] == degraded_since_before


def test_non_full_battery_is_left_alone():
    """The new full-battery sweep must not touch a battery that isn't full."""
    reported_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, reported_at)}
    controller = _main_controller(state_holder, [])
    controller._weekly_charge_mgr.is_battery_full = lambda c: False
    cleared = []
    controller._non_responsive.clear = lambda c, **k: cleared.append(c)

    asyncio.run(controller._run_control_cycle(now=reported_at))

    assert cleared == []


def test_unavailable_consumption_sensor_does_not_spam_warnings(caplog):
    reported_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state("unavailable", reported_at)}
    controller = _main_controller(state_holder, [])
    controller.meter_inverted = False
    controller._apply_meter_transform = (
        ChargeDischargeController._apply_meter_transform.__get__(
            controller, ChargeDischargeController
        )
    )
    controller._log_consumption_sensor_issue = (
        ChargeDischargeController._log_consumption_sensor_issue.__get__(
            controller, ChargeDischargeController
        )
    )
    caplog.set_level(logging.DEBUG, logger="custom_components.omnibattery")

    asyncio.run(controller._run_control_cycle(now=reported_at))
    asyncio.run(controller._run_control_cycle(now=reported_at + timedelta(seconds=2)))

    matching = [
        record
        for record in caplog.records
        if "Consumption sensor sensor.grid_power" in record.getMessage()
    ]
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert [record.levelno for record in matching] == [logging.DEBUG]
    assert "is unavailable" in matching[0].getMessage()

    # A numeric sample ends the episode, so a later outage is reported once again.
    state_holder["state"] = _state(100, reported_at + timedelta(seconds=4))
    asyncio.run(controller._run_control_cycle(now=reported_at + timedelta(seconds=4)))
    state_holder["state"] = _state("unknown", reported_at + timedelta(seconds=6))
    asyncio.run(controller._run_control_cycle(now=reported_at + timedelta(seconds=6)))

    matching = [
        record
        for record in caplog.records
        if "Consumption sensor sensor.grid_power" in record.getMessage()
    ]
    assert [record.levelno for record in matching] == [logging.DEBUG, logging.DEBUG]
    assert "is unknown" in matching[1].getMessage()


def test_manual_grid_charge_does_not_induce_automatic_discharge_when_idle():
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(700, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)
    controller.previous_power = 0.0
    controller.last_output_sign = 0
    controller.ki = 0.0
    controller._power_distribution._rebalance_expired_load_sharing_hold = _async_false

    manual = _HashableNamespace(
        _is_shutting_down=False,
        driver=_FakeMarstekDriver(),
        battery_manual_mode_enabled=True,
        data={"battery_power": 700},
        name="manual battery",
    )
    controller.coordinators.append(manual)

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))

    # With no automatic charge active, the intentional manual import is not a
    # reason to discharge an automatic battery.
    assert pd_calls == []
    assert controller.previous_power == 0.0


def test_manual_grid_charge_reduces_automatic_charge_without_discharge():
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(1000, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)
    controller.previous_power = 2000.0
    controller.last_output_sign = 1
    controller.ki = 0.0
    controller._power_distribution._rebalance_expired_load_sharing_hold = _async_false
    controller.coordinators[0].data = {
        "battery_soc": 50,
        "battery_power": 2000,
    }

    def _reduce_automatic_charge(error, sensor_elapsed_s, stale_safety_recalc):
        pd_calls.append((error, sensor_elapsed_s, stale_safety_recalc))
        return 1000.0

    controller._compute_pd_new_power = _reduce_automatic_charge
    manual = _HashableNamespace(
        _is_shutting_down=False,
        driver=_FakeMarstekDriver(),
        battery_manual_mode_enabled=True,
        data={"battery_power": 1000},
        name="manual battery",
    )
    controller.coordinators.append(manual)

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))

    # The 1 kW import is used to reduce the automatic 2 kW charge to 1 kW;
    # it must not be turned into an automatic discharge command.
    assert pd_calls and pd_calls[0][0] == 1000
    assert controller.previous_power == 1000.0


def test_busy_loop_cadence_does_not_consume_pending_real_change():
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))
    assert len(pd_calls) == 1

    # Publication callbacks continue to feed cadence while the previous cycle is
    # busy. They intentionally do not update the last control fingerprint.
    for seconds in (4, 8):
        ChargeDischargeController._observe_sensor_cadence(
            controller, first_report + timedelta(seconds=seconds)
        )

    state_holder["state"] = _state(
        250,
        first_report + timedelta(seconds=8),
        updated_at=first_report + timedelta(seconds=8),
    )
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=9)))

    assert len(pd_calls) == 2
    assert controller._last_sensor_cadence_time == first_report + timedelta(seconds=8)


def test_silent_sensor_uses_stale_safety_without_reapplying_pd():
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))
    previous_power = controller.previous_power

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=70)))

    assert len(pd_calls) == 1
    assert controller.previous_power == previous_power


def test_only_a_cycle_without_a_new_sample_reports_that_it_kept_the_last_command():
    """The flag lets a safety-timer tick give PD Min Cycle Interval back."""
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)

    def _cycle(seconds):
        controller._cycle_kept_last_command = False
        asyncio.run(
            controller._run_control_cycle(now=first_report + timedelta(seconds=seconds))
        )
        return controller._cycle_kept_last_command

    # A new sample runs P/D.
    assert _cycle(1) is False
    assert len(pd_calls) == 1
    # The next tick sees the same sample and keeps the last command.
    assert _cycle(3) is True
    assert len(pd_calls) == 1
    # A silent meter forces a safety recalculation, which is not kept.
    assert _cycle(70) is False



def test_paced_tick_keeps_command_but_leaves_new_sample_for_next_cycle():
    """#654: a 2 s tick inside the pacing window must not act on a fresh sample."""
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))
    assert len(pd_calls) == 1

    state_holder["state"] = _state(200, first_report + timedelta(seconds=2))
    controller._timer_tick_paced = True
    controller._cycle_kept_last_command = False
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=2)))
    assert len(pd_calls) == 1
    assert controller._cycle_kept_last_command is True

    # Same value, next unpaced cycle: still treated as new, so P/D acts on it.
    controller._timer_tick_paced = False
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=4)))
    assert len(pd_calls) == 2
    # Elapsed spans the last consumed report, not 0 (which freezes the EMA).
    assert pd_calls[-1][1] == 2.0


def test_paced_tick_with_pending_safety_runs_a_normal_cycle():
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    pd_calls = []
    controller = _main_controller(state_holder, pd_calls)
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))

    state_holder["state"] = _state(200, first_report + timedelta(seconds=2))
    controller._timer_tick_paced = True
    controller._phase_safety_pending = True
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=2)))
    assert len(pd_calls) == 2
    assert pd_calls[-1][2] is False  # fresh sample, not a stale recalc


def _predictive_controller(state_holder, writes):
    class _Coordinator(SimpleNamespace):
        __hash__ = object.__hash__

    coordinator = _Coordinator(
        name="battery", driver=_FakeMarstekDriver(),
        data={"battery_soc": 50}, max_soc=90,
    )

    class _States:
        def get(self, _entity_id):
            return state_holder["state"]

    controller = SimpleNamespace(
        is_charge_blocked=lambda: False,
        get_charge_blockers=dict,
        hass=SimpleNamespace(states=_States()),
        consumption_sensor="sensor.grid_power",
        _apply_meter_transform=lambda state: float(state.state),
        _last_sensor_report_time=None,
        _last_sensor_cadence_time=None,
        _last_control_sample_value=None,
        _control_sample_is_new=True,
        _slow_sensor_issue_created=False,
        _slow_sensor_intervals=0,
        _fast_sensor_intervals=0,
        config_entry=SimpleNamespace(entry_id="predictive-sample", data={}),
        _max_sensor_stale_s=65.0,
        _grid_charging_initialized=True,
        grid_charging_active=True,
        _predictive_charge_suspended_for_demand=False,
        _predictive_demand_state="charging",
        _predictive_demand_fresh_samples=0,
        _predictive_demand_recovery_samples=0,
        _predictive_demand_transition_monotonic=0.0,
        _predictive_protection_command_w=0.0,
        _predictive_protection_reason=None,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        first_execution=False,
        _predictive_charge_target_soc={coordinator: 80.0},
        capacity_protection_enabled=False,
        _get_available_batteries=lambda is_charging, **_kwargs: [coordinator],
        _filter_grid_sample=lambda raw, _elapsed: raw,
        _effective_system_capacity=lambda _batteries, is_charging: 2500.0,
        max_contracted_power=1000.0,
        deadband=50.0,
        dt=2.0,
        kp=0.3,
        kd=0.0,
        derivative_tau=3.0,
        derivative_filtered=0.0,
        previous_error=0.0,
        previous_power=-500.0,
        max_power_change_per_cycle=800.0,
        _power_distribution=SimpleNamespace(
            _select_batteries_for_operation=lambda _power, batteries, is_charging=None: batteries,
            _distribute_power_by_limits=lambda power, batteries, is_charging=None: {
                battery: power / len(batteries) for battery in batteries
            },
            select_for_surplus=lambda _power, batteries: batteries,
        ),
        coordinators=[coordinator],
        _phase_power_limiter=SimpleNamespace(enabled=False),
        _set_battery_power=lambda coordinator, charge, discharge, **_kwargs: _record_write(
            writes, coordinator, charge, discharge
        ),
    )
    controller._track_sensor_report = ChargeDischargeController._track_sensor_report.__get__(
        controller, ChargeDischargeController
    )
    controller._sensor_is_within_stale_tolerance = ChargeDischargeController._sensor_is_within_stale_tolerance.__get__(
        controller, ChargeDischargeController
    )
    controller._handle_predictive_grid_charging = ChargeDischargeController._handle_predictive_grid_charging.__get__(
        controller, ChargeDischargeController
    )
    controller._suspend_predictive_grid_charging_for_demand = ChargeDischargeController._suspend_predictive_grid_charging_for_demand.__get__(
        controller, ChargeDischargeController
    )
    controller._predictive_charge_ceiling = ChargeDischargeController._predictive_charge_ceiling.__get__(
        controller, ChargeDischargeController
    )
    controller._predictive_min_charge_power = ChargeDischargeController._predictive_min_charge_power.__get__(
        controller, ChargeDischargeController
    )
    controller._predictive_hard_limit_confirmed = ChargeDischargeController._predictive_hard_limit_confirmed.__get__(
        controller, ChargeDischargeController
    )
    controller._predictive_demand_settle_window_s = ChargeDischargeController._predictive_demand_settle_window_s.__get__(
        controller, ChargeDischargeController
    )
    controller._handle_predictive_demand_protection = ChargeDischargeController._handle_predictive_demand_protection.__get__(
        controller, ChargeDischargeController
    )
    controller._reset_predictive_demand_runtime = ChargeDischargeController._reset_predictive_demand_runtime.__get__(
        controller, ChargeDischargeController
    )
    controller._set_predictive_protection_status = ChargeDischargeController._set_predictive_protection_status.__get__(
        controller, ChargeDischargeController
    )
    controller._measured_battery_power = lambda: None
    return controller


async def _record_write(writes, coordinator, charge, discharge):
    writes.append((coordinator, charge, discharge))


def _complete_predictive_latency_wait(controller):
    controller._predictive_demand_transition_monotonic = time.monotonic() - 10.0


def _confirm_predictive_hard_limit(controller, state_holder, first_report, value=3000):
    """Feed the three fresh publications required by hard protection."""
    for seconds in (0, 4, 8):
        state_holder["state"] = _state(
            value,
            first_report + timedelta(seconds=seconds),
        )
        asyncio.run(controller._handle_predictive_grid_charging())


def test_predictive_pd_does_not_integrate_identical_publications():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(100, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)

    asyncio.run(controller._handle_predictive_grid_charging())
    first_power = controller.previous_power
    first_write_count = len(writes)

    state_holder["state"] = _state(
        100,
        first_report + timedelta(seconds=4),
        updated_at=first_report,
    )
    asyncio.run(controller._handle_predictive_grid_charging())

    assert controller.previous_power == first_power
    assert len(writes) == first_write_count

    state_holder["state"] = _state(
        200,
        first_report + timedelta(seconds=8),
        updated_at=first_report + timedelta(seconds=8),
    )
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller.previous_power != first_power


def test_predictive_ordinary_overshoot_modulates_without_idle_command():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(1100, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)

    asyncio.run(controller._handle_predictive_grid_charging())
    first_power = controller.previous_power
    assert first_power < 0
    assert writes[-1][1] > 0
    assert writes[-1][2] == 0
    assert controller._predictive_charge_suspended_for_demand is False

    # Still above the regulation target, but below the confirmed hard-limit
    # threshold: the incremental state continues from the previous command.
    state_holder["state"] = _state(
        1150,
        first_report + timedelta(seconds=4),
    )
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller.previous_power < 0
    assert controller.previous_power != first_power
    assert all(charge > 0 and discharge == 0 for _, charge, discharge in writes)


def test_predictive_zero_cross_is_clamped_to_positive_effective_charge():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(1100, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.previous_power = -50.0
    controller.previous_error = 0.0
    controller.deadband = 250.0  # grid stays inside ceiling+trigger (#683 release)

    asyncio.run(controller._handle_predictive_grid_charging())

    # The P term asks to cross into internal discharge, but predictive mode
    # retains a positive device-side charge and its negative internal state.
    assert controller.previous_power < 0
    assert writes[-1][1] >= 100
    assert writes[-1][2] == 0
    assert (writes[-1][1], writes[-1][2]) != (0, 0)
    assert controller._predictive_charge_suspended_for_demand is False


def test_predictive_zero_cross_respects_rate_limit_before_charge_floor():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(4000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.previous_power = -500.0
    controller.previous_error = 0.0
    controller.deadband = 5000.0  # keep the floor engaged (#683 release not in play)

    asyncio.run(controller._handle_predictive_grid_charging())

    # A large P correction is rate-limited before the positive floor is
    # applied. The internal sign must remain charging (negative), rather than
    # becoming a positive value that would be interpreted as discharge state.
    assert controller.previous_power == -100.0
    assert writes[-1][1] == 100
    assert writes[-1][2] == 0


def test_predictive_demand_spike_keeps_predictive_slot_while_settling():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)

    _confirm_predictive_hard_limit(controller, state_holder, first_report)

    assert controller.grid_charging_active is True
    assert controller._predictive_charge_suspended_for_demand is True
    assert controller._grid_charging_initialized is False
    assert controller.first_execution is False
    assert controller.previous_power == 0
    assert len(writes) == 3
    # Above the ceiling the command walks down to idle (#683) but never discharges.
    assert all(discharge == 0 for _, _, discharge in writes[:2])
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 0)

    # The predictive owner itself remains idle while telemetry settles; normal
    # PD must not receive this old charge-inclusive meter sample.
    write_count = len(writes)
    asyncio.run(controller._handle_predictive_grid_charging())
    assert len(writes) == write_count


def test_predictive_hard_limit_survives_timer_passes_between_publications():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)

    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_hard_limit_samples == 1

    # The 2 s safety timer runs between two meter publications: it is no
    # evidence either way, so it neither counts nor commands anything. With a
    # reset here a meter slower than the timer could never confirm (#1075).
    write_count = len(writes)
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_hard_limit_samples == 1
    assert len(writes) == write_count
    assert controller._predictive_charge_suspended_for_demand is False

    for seconds in (5, 10):
        state_holder["state"] = _state(
            3000,
            first_report + timedelta(seconds=seconds),
        )
        asyncio.run(controller._handle_predictive_grid_charging())
        asyncio.run(controller._handle_predictive_grid_charging())

    assert controller._predictive_charge_suspended_for_demand is True


def test_predictive_hard_limit_streak_resets_when_the_meter_goes_silent():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    controller = _predictive_controller(state_holder, [])

    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_hard_limit_samples == 1

    controller._max_sensor_stale_s = -1.0  # the same sample is now too old
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_hard_limit_samples == 0


def test_predictive_hard_limit_streak_does_not_carry_into_a_new_slot():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    controller = _predictive_controller(state_holder, [])

    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_hard_limit_samples == 1

    # The slot ends on that sample and another one starts later.
    controller._grid_charging_initialized = False
    controller._predictive_resume_charge_power = None
    controller._compute_predictive_target_soc = lambda: {controller.coordinators[0]: 80.0}
    state_holder["state"] = _state(3000, first_report + timedelta(seconds=4))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_hard_limit_samples == 1


def test_predictive_discharges_when_stopping_the_charge_is_not_enough():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(1150, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    # The charge already walked down to idle and the reserve switch is off:
    # the house alone is 150 W over the 1000 W cap, inside the hard margin.
    controller.previous_power = 0.0

    for seconds in (0, 4):
        state_holder["state"] = _state(1150, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_charge_suspended_for_demand is True

    _complete_predictive_latency_wait(controller)
    for seconds in (8, 12):
        state_holder["state"] = _state(1150, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())

    assert controller._predictive_demand_state == "emergency_discharge"
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 150)


def test_predictive_peak_shaving_waits_for_two_fresh_samples_before_discharge():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2900.0
    controller.capacity_protection_enabled = True
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    assert len(writes) == 2  # peak case confirms on 2 fresh samples (#683)
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 0)
    _complete_predictive_latency_wait(controller)

    # First post-idle publication still may include inverter ramp/old charge.
    state_holder["state"] = _state(3000, first_report + timedelta(seconds=12))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert len(writes) == 2

    # A second independent sample confirms a real 1 kW excess, which is the
    # only amount Peak Shaving is allowed to discharge.
    state_holder["state"] = _state(3000, first_report + timedelta(seconds=16))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 100)
    assert controller._predictive_demand_state == "emergency_discharge"


def test_predictive_charge_blocker_keeps_peak_protection_ownership():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2900.0
    controller.capacity_protection_enabled = True
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    controller.is_charge_blocked = lambda: True
    _complete_predictive_latency_wait(controller)
    for seconds in (12, 16):
        state_holder["state"] = _state(3000, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())

    assert controller.grid_charging_active is True
    assert controller._predictive_demand_state == "emergency_discharge"
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 100)


def test_predictive_protection_clears_status_while_settling_after_peak():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2900.0
    controller.capacity_protection_enabled = True
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    _complete_predictive_latency_wait(controller)
    for seconds in (12, 16):
        state_holder["state"] = _state(3000, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._capacity_protection_status["active"] is True

    state_holder["state"] = _state(1500, first_report + timedelta(seconds=20))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._capacity_protection_active is False
    assert controller._capacity_protection_status["action"] == "settling"


def test_predictive_emergency_uses_physical_load_when_excluded_load_is_ignored():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2000.0
    controller.capacity_protection_enabled = False
    controller._excluded_included_adjustment = 2500.0
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    _complete_predictive_latency_wait(controller)
    for seconds in (12, 16):
        state_holder["state"] = _state(3000, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())

    assert controller._predictive_protection_reason == "emergency"
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 1000)


def test_predictive_settling_counts_samples_only_after_measured_idle():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2300.0
    controller.capacity_protection_enabled = True
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False
    measured = {"power": 500.0}
    controller._measured_battery_power = lambda: measured["power"]

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    _complete_predictive_latency_wait(controller)

    # Reports received while the old charge is still physically present do not
    # count towards the two post-idle confirmations.
    state_holder["state"] = _state(3000, first_report + timedelta(seconds=12))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_demand_fresh_samples == 0

    measured["power"] = 0.0
    state_holder["state"] = _state(3000, first_report + timedelta(seconds=16))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert controller._predictive_demand_fresh_samples == 1
    assert len(writes) == 2  # peak case confirms on 2 fresh samples (#683)

    state_holder["state"] = _state(3000, first_report + timedelta(seconds=20))
    asyncio.run(controller._handle_predictive_grid_charging())
    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 700)


def test_predictive_peak_does_not_recalculate_from_watchdog_sample():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2900.0
    controller.capacity_protection_enabled = True
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    _complete_predictive_latency_wait(controller)
    for seconds in (12, 16):
        state_holder["state"] = _state(3000, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())
    write_count = len(writes)

    # The battery has ramped to discharge, but the meter has not published. The
    # old 3 kW import must not be combined with that new battery telemetry.
    controller._measured_battery_power = lambda: -1000.0
    asyncio.run(controller._handle_predictive_grid_charging())

    assert len(writes) == write_count
    assert controller._predictive_protection_command_w == 100.0


def test_predictive_peak_stops_discharge_when_meter_is_too_stale():
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    controller.max_contracted_power = 2900.0
    controller.capacity_protection_enabled = True
    controller._capacity_protection_status = {}
    controller._capacity_protection_active = False

    _confirm_predictive_hard_limit(controller, state_holder, first_report)
    _complete_predictive_latency_wait(controller)
    for seconds in (12, 16):
        state_holder["state"] = _state(3000, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())

    stale_report = datetime.now(timezone.utc) - timedelta(seconds=70)
    state_holder["state"] = _state(3000, stale_report)
    asyncio.run(controller._handle_predictive_grid_charging())

    assert [(charge, discharge) for _, charge, discharge in writes][-1] == (0, 0)
    assert controller._predictive_demand_state == "settling_after_discharge"
    assert controller._capacity_protection_status["active"] is False


def test_predictive_target_battery_absorbs_measured_export_only():
    """Issue #470: the predictive target caps grid energy, not solar surplus."""
    first_report = datetime.now(timezone.utc)
    state_holder = {"state": _state(-3000, first_report)}
    writes = []
    controller = _predictive_controller(state_holder, writes)
    predictive = controller.coordinators[0]
    # Past its predictive target, still below its normal max SOC.
    surplus = type(predictive)(
        name="surplus", driver=_FakeMarstekDriver(),
        data={"battery_soc": 38}, max_soc=100,
    )
    controller.coordinators = [predictive, surplus]
    controller._get_available_batteries = (
        lambda is_charging, ignore_predictive_target=False, **_kwargs: (
            [predictive, surplus] if ignore_predictive_target else [predictive]
        )
    )
    controller._effective_system_capacity = lambda batteries, is_charging: 800.0 * len(batteries)

    asyncio.run(controller._handle_predictive_grid_charging())
    surplus_writes = [w for w in writes if w[0] is surplus]
    assert surplus_writes[-1][1] > 0

    # Import appears (solar gone): the surplus-only command walks down to
    # zero instead of drawing grid energy past the predictive target.
    for seconds in (4, 8, 12):
        state_holder["state"] = _state(2000, first_report + timedelta(seconds=seconds))
        asyncio.run(controller._handle_predictive_grid_charging())
    assert [w for w in writes if w[0] is surplus][-1][1] == 0
    assert controller._predictive_surplus_power == 0.0


def test_only_the_chosen_batteries_absorb_the_export():
    writes = []
    controller = _predictive_controller(
        {"state": _state(-3000, datetime.now(timezone.utc))}, writes
    )
    buying = controller.coordinators[0]
    first, second = (
        type(buying)(name=name, driver=_FakeMarstekDriver(), data={"battery_soc": 38}, max_soc=100)
        for name in ("first", "second")
    )
    controller.coordinators = [buying, first, second]
    controller._get_available_batteries = (
        lambda is_charging, ignore_predictive_target=False, **_kwargs: (
            controller.coordinators if ignore_predictive_target else [buying]
        )
    )
    controller._power_distribution.select_for_surplus = lambda _power, batteries: batteries[:1]

    asyncio.run(controller._handle_predictive_grid_charging())

    assert [w[1] > 0 for w in writes if w[0] is first] == [True]
    assert [w[1] for w in writes if w[0] is second] == [0]


def _phase_limited_after_cycle(assigned_w):
    """Run one 1003 W charge cycle with phase protection on and return the flag."""
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    state_holder = {"state": _state(-1003, first_report)}
    controller = _main_controller(state_holder, [])
    controller.previous_power = 0.0
    controller.last_output_sign = 0
    controller.ki = 0.0
    controller._power_distribution._rebalance_expired_load_sharing_hold = _async_false
    controller._compute_pd_new_power = lambda *_args: 1003.0
    controller._phase_power_limiter.enabled = True
    controller._phase_power_limiter.has_degraded_phase = lambda: False
    controller._power_distribution._distribute_power_by_limits = (
        lambda _power, batteries, is_charging=None: {batteries[0]: assigned_w}
    )
    flags = []
    controller._set_pd_limited = flags.append

    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))
    return flags[-1]


def test_5w_rounding_is_not_reported_as_phase_limited():
    # Issue #559: 1003 W rounded to 1000 W read as a phase cap.
    assert _phase_limited_after_cycle(1000) is False


def test_real_phase_cap_is_still_reported_as_limited():
    assert _phase_limited_after_cycle(800) is True


def _empty_pool_controller(state_holder, writes, *, excluded):
    controller = _predictive_controller(state_holder, writes)
    battery = controller.coordinators[0]
    battery.is_available = True
    battery.rs485_user_disabled = False
    controller._get_available_batteries = lambda is_charging, **_kwargs: []
    controller._non_responsive = SimpleNamespace(is_excluded=lambda _c: excluded)
    return controller


def test_predictive_slot_held_while_only_battery_is_non_responsive():
    # #623: an empty pool caused by a comms exclusion is not "target reached".
    state_holder = {"state": _state(100, datetime.now(timezone.utc))}
    writes = []
    controller = _empty_pool_controller(state_holder, writes, excluded=True)

    asyncio.run(controller._handle_predictive_grid_charging())

    assert controller.grid_charging_active is True
    assert controller._grid_charging_initialized is False
    assert writes == []


def test_predictive_slot_completes_when_empty_pool_is_target_reached():
    state_holder = {"state": _state(100, datetime.now(timezone.utc))}
    writes = []
    controller = _empty_pool_controller(state_holder, writes, excluded=False)

    asyncio.run(controller._handle_predictive_grid_charging())

    assert controller.grid_charging_active is False


def _reserve_holding_cycle(*, first_execution: bool):
    """One cycle importing 100 W with the PD asking for a discharge while the
    SOC reserve holds. Returns (controller, power writes)."""
    first_report = datetime(2026, 1, 1, tzinfo=timezone.utc)
    controller = _main_controller({"state": _state(100, first_report)}, [])
    controller.previous_power = 0.0
    controller.last_output_sign = 0
    controller.first_execution = first_execution
    controller._reserve_blocks_discharge = True
    writes = []

    async def _write(_coordinator, charge, discharge, **_kwargs):
        writes.append((charge, discharge))

    controller._set_battery_power = _write
    asyncio.run(controller._run_control_cycle(now=first_report + timedelta(seconds=1)))
    return controller, writes


def test_reserve_holding_clamps_a_discharge_without_freezing_the_pd():
    # #1030: "solar covers the house" read from a stale charge reading let the
    # PD discharge below the reserve threshold.
    controller, writes = _reserve_holding_cycle(first_execution=False)

    assert writes == [(0, 0)]
    assert controller.previous_power == 0
    # Not a restriction: the error keeps tracking, so the next cycle's
    # derivative does not turn a falling import into a charge.
    assert controller.previous_error == 100


def test_reserve_holding_starts_the_first_cycle_at_zero():
    controller, writes = _reserve_holding_cycle(first_execution=True)

    assert writes == [(0, 0)]
    assert controller.previous_power == 0
