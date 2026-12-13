"""Regression tests for #1048: excluded-device sensor lag on grid updates.

When a grid-sensor update triggers a control cycle immediately, an excluded
device's power sensor that updates a few milliseconds later (e.g. a template
derived from the grid meter) used to be sampled at its pre-drop value, turning
a drop in excluded load into a phantom grid export and a false charge pulse.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from homeassistant.core import State

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.infra.external_loads import ExternalLoads


def _state(entity_id: str, value: float, reported_at: datetime) -> State:
    return State(
        entity_id,
        str(value),
        attributes={"unit_of_measurement": "W"},
        last_changed=reported_at,
        last_reported=reported_at,
        last_updated=reported_at,
    )


def _bind_settle_helpers(ctl: SimpleNamespace) -> SimpleNamespace:
    for name in (
        "_has_active_metered_excluded_devices",
        "_schedule_excluded_settle_run",
        "_fire_excluded_settle_run",
        "_run_excluded_settle_cycle",
        "_cancel_excluded_settle_run",
        "_schedule_no_pd_debounced_run",
        "_fire_no_pd_debounced_run",
        "_run_no_pd_debounced_cycle",
        "_cancel_no_pd_debounced_run",
    ):
        method = getattr(ChargeDischargeController, name, None)
        if method is not None:
            setattr(ctl, name, method.__get__(ctl, ChargeDischargeController))
    return ctl


def _excluded_controller(
    monkeypatch,
    states: dict[str, State],
    *,
    excluded_devices: list[dict],
    min_cycle_interval_s: float = 0.0,
    no_pd: bool = False,
    no_pd_delay: float = 0.0,
):
    clock = [10.0]
    monkeypatch.setattr(
        "custom_components.omnibattery.time",
        SimpleNamespace(monotonic=lambda: clock[0]),
    )
    scheduled: list[tuple[float, object, list[bool]]] = []

    def _fake_call_later(_hass, delay, cb):
        cancelled = [False]
        entry = (delay, cb, cancelled)
        scheduled.append(entry)

        def _unsub():
            cancelled[0] = True

        return _unsub

    monkeypatch.setattr(
        "custom_components.omnibattery.async_call_later",
        _fake_call_later,
    )

    created_tasks: list[object] = []

    def _create_bg_task(coro, _name):
        created_tasks.append(coro)
        return None

    class _States:
        def get(self, entity_id):
            return states.get(entity_id)

    config_entry = SimpleNamespace(
        entry_id="test-1048",
        data={"excluded_devices": excluded_devices},
    )
    hass = SimpleNamespace(states=_States())
    runs: list[tuple[float, object, float]] = []

    ctl = SimpleNamespace(
        hass=hass,
        config_entry=config_entry,
        _unloading=False,
        no_pd_mode_enabled=no_pd,
        _no_pd_command_delay=no_pd_delay,
        _no_pd_debounce_unsub=None,
        _excluded_settle_unsub=None,
        _excluded_settle_first_monotonic=None,
        _min_cycle_interval_s=min_cycle_interval_s,
        _last_cycle_monotonic=0.0,
        _control_lock=asyncio.Lock(),
        _timer_tick_paced=False,
        _cycle_kept_last_command=False,
        _create_entry_background_task=_create_bg_task,
        solar_production_sensor=None,
        home_consumption_sensor=None,
        _excluded_included_adjustment=0.0,
        _solar_surplus_discharge_blocked=False,
    )
    external_loads = ExternalLoads(hass, config_entry, ctl)
    ctl._external_loads = external_loads

    async def _run_control_cycle(now=None):
        grid = float(states["sensor.grid_power"].state)
        adjustment = external_loads.calculate_adjustment()
        sensor_actual = grid - adjustment
        runs.append((clock[0], now, sensor_actual))
        ctl._cycle_kept_last_command = ctl._timer_tick_paced

    ctl._run_control_cycle = _run_control_cycle
    _bind_settle_helpers(ctl)
    return ctl, clock, scheduled, created_tasks, runs


async def test_grid_drop_waits_for_lagging_excluded_sensor_before_evaluating(monkeypatch):
    """#1048: grid updates at t=0, template excluded sensor updates 22 ms later."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, 740000, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 1499.0, t0),
    }
    ctl, clock, scheduled, created_tasks, runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
    )

    # Grid-sensor change arrives while radiator template still holds pre-drop 1499 W.
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)

    assert runs == [], "Must not sample stale excluded sensor on the grid event turn"
    assert len(scheduled) == 1
    delay, cb, cancelled = scheduled[0]
    assert 0.05 <= delay <= 1.0
    assert not cancelled[0]

    # 22 ms later HA updates the excluded sensor from 1499 W to 256 W.
    clock[0] += 0.022
    states["sensor.radiator_power"] = _state(
        "sensor.radiator_power", 256.0, t0 + timedelta(milliseconds=22)
    )

    # Settle timer fires after the settle delay.
    clock[0] += delay - 0.022
    cb(None)
    assert len(created_tasks) == 1
    await created_tasks.pop(0)

    assert len(runs) == 1
    _ts, _now, sensor_actual = runs[0]
    assert sensor_actual == 104.0  # 360 - 256 (no -1139 W phantom export)


async def test_no_settle_delay_when_no_active_metered_excluded_devices(monkeypatch):
    """Installations without active metered excluded devices run immediately."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    for devices in (
        [],
        [{"power_sensor": "sensor.radiator_power", "enabled": False}],
        [{"activity_sensor": "binary_sensor.ev", "ev_charger_no_telemetry": True}],
    ):
        states = {
            "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
            "sensor.radiator_power": _state("sensor.radiator_power", 1499.0, t0),
        }
        ctl, _clock, scheduled, _tasks, runs = _excluded_controller(
            monkeypatch, states, excluded_devices=devices
        )
        await ChargeDischargeController.async_update_charge_discharge(ctl, None)
        assert len(runs) == 1
        assert scheduled == []


async def test_1hz_meter_with_min_cycle_interval_not_starved_by_settle(monkeypatch):
    """A 1 s meter with min_cycle_interval=1 s still runs every 1 s reading."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 256.0, t0),
    }
    ctl, clock, scheduled, created_tasks, runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
        min_cycle_interval_s=1.0,
    )

    # Sample 1 arrives at t=10.0, settles and runs at t=10.25.
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    delay, cb, _ = scheduled[0]
    clock[0] += delay
    cb(None)
    await created_tasks.pop(0)
    assert len(runs) == 1

    # Sample 2 arrives 1.0 s after sample 1 (t=11.0); elapsed is 0.75 s at arrival,
    # but >= 1.0 s once settled -> must NOT be dropped.
    clock[0] = 11.0
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert len(scheduled) == 2
    delay2, cb2, _ = scheduled[1]
    clock[0] += delay2
    cb2(None)
    await created_tasks.pop(0)
    assert len(runs) == 2


async def test_back_to_back_events_extend_settle_within_max_cap(monkeypatch):
    """A burst re-arms settle for a later event, capped so fast meters cannot starve."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 256.0, t0),
    }
    ctl, clock, scheduled, created_tasks, runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
    )

    # First event at t=10.0.
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert len(scheduled) == 1
    assert not scheduled[0][2][0]

    # Second event 0.2 s later cancels the first timer and re-arms.
    clock[0] = 10.2
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert scheduled[0][2][0] is True
    assert len(scheduled) == 2

    # Continuous 0.2 s events reach the max cap (1.0 s) and stop pushing the timer out.
    for step in (10.4, 10.6, 10.8, 11.0, 11.2):
        clock[0] = step
        await ChargeDischargeController.async_update_charge_discharge(ctl, None)

    active = [item for item in scheduled if not item[2][0]]
    assert len(active) == 1
    # Must fire at or before t=11.0 (10.0 + 1.0 max cap), so the 11.2 call did not extend past cap.
    _delay, cb, _ = active[0]
    cb(None)
    await created_tasks.pop(0)
    assert len(runs) == 1


async def test_safety_timer_during_settle_paces_and_keeps_sample_for_settle_run(monkeypatch):
    """A 2 s safety tick landing inside the settle window must stay paced."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 1499.0, t0),
    }
    ctl, clock, scheduled, created_tasks, runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
    )

    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    delay, cb, _ = scheduled[0]

    # Safety-timer tick arrives 10 ms later while settle is still pending.
    clock[0] = 10.01
    await ChargeDischargeController.async_update_charge_discharge(ctl, t0)
    assert ctl._timer_tick_paced is True
    assert ctl._last_cycle_monotonic == 0.0  # restored because tick kept last command

    # Excluded sensor updates at +22 ms, then settle fires.
    states["sensor.radiator_power"] = _state(
        "sensor.radiator_power", 256.0, t0 + timedelta(milliseconds=22)
    )
    clock[0] = 10.0 + delay
    cb(None)
    await created_tasks.pop(0)
    assert ctl._timer_tick_paced is False
    assert runs[-1][2] == 104.0


async def test_no_pd_short_delay_still_waits_for_excluded_settle(monkeypatch):
    """No-PD mode with 0 s or tiny command delay still waits out excluded settle."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 1499.0, t0),
    }
    ctl, clock, scheduled, created_tasks, runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
        no_pd=True,
        no_pd_delay=0.1,
    )

    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert runs == []
    assert len(scheduled) == 1
    assert scheduled[0][0] >= 0.25

    # A safety-timer tick during the No-PD settle window must stay paced.
    clock[0] = 10.15
    await ChargeDischargeController.async_update_charge_discharge(ctl, t0)
    assert ctl._timer_tick_paced is True
    assert ctl._last_cycle_monotonic == 0.0

    # A consecutive grid event near the end of the settle window cancels and re-arms.
    clock[0] = 10.24
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert scheduled[0][2][0] is True
    assert len(scheduled) == 2

    states["sensor.radiator_power"] = _state(
        "sensor.radiator_power", 256.0, t0 + timedelta(milliseconds=262)
    )
    delay2, cb2, _ = scheduled[1]
    clock[0] += delay2
    cb2(None)
    await created_tasks.pop(0)
    assert runs[-1][2] == 104.0


async def test_postponed_settle_rearm_cancels_previous_timer(monkeypatch):
    """Re-arming after a min_cycle_interval deferral must not orphan the prior timer."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 256.0, t0),
    }
    ctl, clock, scheduled, created_tasks, runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
        min_cycle_interval_s=1.0,
    )

    # First event arms settle at t=10.0; meanwhile a safety tick ran at t=9.5 (elapsed=0.5)
    # after first firing, or simulate _last_cycle_monotonic updated before settle fires.
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    ctl._last_cycle_monotonic = 9.9  # safety tick acted just before settle fired
    clock[0] = 10.25
    scheduled[0][1](None)
    await created_tasks.pop(0)
    assert runs == []
    assert len(scheduled) == 2  # re-armed for remaining (~0.65 s)
    assert not scheduled[1][2][0]

    # Another grid event arrives at t=10.7 (passes throttle while scheduled[1] at 10.90 is still pending);
    # it must cancel scheduled[1], leaving no orphan.
    clock[0] = 10.7
    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert scheduled[1][2][0] is True
    assert len(scheduled) == 3

    clock[0] = 11.0
    scheduled[2][1](None)
    await created_tasks.pop(0)
    assert len(runs) == 1


async def test_stop_background_tasks_cancels_pending_excluded_settle(monkeypatch):
    """Unloading cancels any armed excluded-settle timer."""
    t0 = datetime(2026, 12, 13, 4, 15, 1, tzinfo=timezone.utc)
    states = {
        "sensor.grid_power": _state("sensor.grid_power", 360.0, t0),
        "sensor.radiator_power": _state("sensor.radiator_power", 1499.0, t0),
    }
    ctl, _clock, scheduled, _tasks, _runs = _excluded_controller(
        monkeypatch,
        states,
        excluded_devices=[
            {
                "power_sensor": "sensor.radiator_power",
                "included_in_consumption": True,
                "enabled": True,
            }
        ],
    )
    ctl._background_tasks = set()
    ctl._startup_dynamic_pricing_task = None
    ctl._charge_delay_mgr = SimpleNamespace()
    ctl._weekly_charge_mgr = SimpleNamespace()

    await ChargeDischargeController.async_update_charge_discharge(ctl, None)
    assert len(scheduled) == 1
    assert not scheduled[0][2][0]

    await ChargeDischargeController.async_stop_background_tasks(ctl)
    assert scheduled[0][2][0] is True
    assert ctl._excluded_settle_unsub is None
    assert ctl._excluded_settle_first_monotonic is None
