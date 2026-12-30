"""Characterization tests for ChargeDelayManager.

These pin the *current* behavior of the unified charge-delay gate so the
extraction from ``__init__.py`` can be proven to change nothing.

No Home Assistant entities and no Modbus: the manager is built via ``__new__``
(skipping ``__init__``, which needs a real hass for its Store) and wired to a
stand-in controller (SimpleNamespace). ``schedule_save`` is replaced with a spy
so the latch logic can be exercised without an event loop or storage.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery import sensor as sensor_module
from custom_components.omnibattery.control import charge_delay as charge_delay_module
from custom_components.omnibattery.control.charge_delay import (
    ChargeDelayManager,
    _TRANSIENT_UNLOCK_REASONS,
)
from custom_components.omnibattery.const import (
    DELAY_SOC_SETPOINT_HYSTERESIS,
)


# ----------------------------------------------------------------------
# Test doubles
# ----------------------------------------------------------------------

def _h_to_hhmm(hours):
    if hours is None:
        return None
    h = int(hours)
    m = int(round((hours - h) * 60))
    return f"{h:02d}:{m:02d}"


def _tracker(**overrides):
    """A stand-in ConsumptionTracker exposing only the methods the gate calls."""
    base = dict(
        get_today_target_soc=lambda: 80,
        get_avg_daily_consumption=lambda: 5.0,
        get_consumption_window_hours_per_day=lambda: 24.0,
        consumption_window_hours_in_range=lambda a, b: max(0.0, b - a),
        estimate_t_end=lambda: 16.0,
        get_solar_fraction_done=lambda now_h, t0, t1: 0.0,
        detect_solar_t_start=lambda: None,
        h_to_hhmm=_h_to_hhmm,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _coord(soc=50, total_energy=5.0, power=0, min_soc=20):
    return SimpleNamespace(
        data={
            "battery_soc": soc,
            "battery_total_energy": total_energy,
            "battery_power": power,
        },
        min_soc=min_soc,
    )


def _controller(**overrides):
    base = dict(
        charge_delay_enabled=True,
        _charge_delay_status={"state": "Idle", "safety_margin_min": 30},
        _charge_delay_unlocked=False,
        _delay_setpoint_reached=False,
        _delay_soc_setpoint_enabled=False,
        _delay_soc_setpoint=50,
        coordinators=[_coord()],
        solar_forecast_sensor="sensor.forecast",
        _forecast_unavailable_since=None,
        _forecast_grace_s=300,
        _charge_delay_forecast_cache=None,
        _charge_delay_balance_needs_charge=False,
        _charge_delay_balance_deadband_kwh=0.5,
        _daily_solar_energy_kwh=0.0,
        _delay_safety_margin_h=0.5,
        _delay_last_log_time=0,
        _solar_t_start=8.0,
        _charge_delay_last_date=None,
        _effective_system_capacity=lambda coords, is_charging: 3000.0,
        _battery_power_limit=lambda c, is_charging: 3000.0,
        _weekly_charge_mgr=SimpleNamespace(is_active=lambda: False),
    )
    base["_consumption_tracker"] = overrides.pop("_consumption_tracker", _tracker())
    base["_balance_monitor_overrides_delay"] = overrides.pop(
        "_balance_monitor_overrides_delay", lambda: False
    )
    base.update(overrides)
    ctrl = SimpleNamespace(**base)
    return ctrl


def _make_mgr(ctrl, states=None):
    mgr = ChargeDelayManager.__new__(ChargeDelayManager)
    mgr._controller = ctrl
    mgr._store = None
    mgr._save_task = None
    ctrl.hass = SimpleNamespace(
        states=SimpleNamespace(get=lambda eid: (states or {}).get(eid))
    )
    # Spy: count persistence requests without touching a Store or event loop.
    mgr.saves = 0
    def _spy():
        mgr.saves += 1
    mgr.schedule_save = _spy
    return mgr


def _state(value, **attributes):
    return SimpleNamespace(state=str(value), attributes=attributes)


@pytest.mark.asyncio
async def test_flush_state_replaces_cancelled_deferred_save_with_final_snapshot():
    ctrl = _controller()
    mgr = _make_mgr(ctrl)
    mgr._store = SimpleNamespace(async_save=AsyncMock())
    pending = asyncio.create_task(asyncio.sleep(60))
    mgr._save_task = pending

    await mgr.async_flush_state()

    assert pending.cancelled()
    mgr._store.async_save.assert_awaited_once()
    payload = mgr._store.async_save.await_args.args[0]
    assert payload["delay_unlocked"] is False
    assert payload["delay_setpoint_reached"] is False


# ----------------------------------------------------------------------
# is_charge_delayed: early-exit branches
# ----------------------------------------------------------------------

def test_disabled_returns_false():
    ctrl = _controller(charge_delay_enabled=False)
    mgr = _make_mgr(ctrl)
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status["state"] == "Disabled"


def test_unknown_capacity_does_not_block_charge_delay_evaluation(monkeypatch):
    _at_hour(monkeypatch, 9)
    ctrl = _controller(coordinators=[_coord(total_energy=None)])
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(100.0)})
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_unlocked is False


def test_charge_delay_projects_known_battery_when_other_capacity_unknown(monkeypatch):
    _at_hour(monkeypatch, 9)
    ctrl = _controller(coordinators=[_coord(soc=0, total_energy=4.25), _coord(total_energy=None)])
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(100.0)})
    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_status["charge_time_h"] == pytest.approx(1.33)


def test_balance_monitor_override_skips_delay():
    ctrl = _controller(_balance_monitor_overrides_delay=lambda: True)
    mgr = _make_mgr(ctrl)
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status["state"] == "Skipped - Full Charge Day"


def test_already_unlocked_returns_false():
    ctrl = _controller(_charge_delay_unlocked=True)
    mgr = _make_mgr(ctrl)
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status["state"] == "Charging allowed"


def test_unlock_when_should_delay_false():
    ctrl = _controller()
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: False
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_unlocked is True
    assert mgr.saves == 1  # latch persisted on unlock


def test_keep_delay_when_should_delay_true():
    ctrl = _controller()
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: True
    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_unlocked is False


def test_transient_no_forecast_does_not_latch():
    # A fail-safe unlock (no forecast available) allows charging this cycle but
    # must NOT latch the permanent daily unlock, so it can re-arm later.
    assert "no_forecast" in _TRANSIENT_UNLOCK_REASONS
    ctrl = _controller(solar_forecast_sensor=None)
    mgr = _make_mgr(ctrl)
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status["unlock_reason"] == "no_forecast"
    assert ctrl._charge_delay_unlocked is False
    assert mgr.saves == 0  # nothing latched, nothing persisted


def test_delay_rearms_after_forecast_recovers():
    # First cycle: forecast unavailable past grace -> no_forecast unlock (not latched).
    from time import monotonic
    ctrl = _controller(
        _forecast_unavailable_since=monotonic() - 10_000,
        _forecast_grace_s=300,
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state("unavailable")})
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_unlocked is False
    # Next cycle the forecast is healthy again and the day is covered -> the
    # delay re-arms instead of staying disabled for the rest of the day.
    mgr._should_delay_charge = lambda target: True
    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_unlocked is False


def test_genuine_unlock_still_latches():
    # A real "conditions met" unlock (e.g. time_backup) keeps latching as before.
    ctrl = _controller()
    mgr = _make_mgr(ctrl)

    def _stub(target):
        ctrl._charge_delay_status["unlock_reason"] = "time_backup"
        return False

    mgr._should_delay_charge = _stub
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_unlocked is True
    assert mgr.saves == 1


# ----------------------------------------------------------------------
# is_charge_delayed: SOC setpoint gating
# ----------------------------------------------------------------------

def test_setpoint_not_reached_blocks_below_setpoint():
    ctrl = _controller(
        _delay_soc_setpoint_enabled=True,
        _delay_soc_setpoint=50,
        coordinators=[_coord(soc=40)],
    )
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: True
    # Below setpoint and not yet reached -> charge to setpoint (allow, return False)
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status["state"] == "Charging to setpoint"
    assert ctrl._delay_setpoint_reached is False


def test_setpoint_clears_completed_forecast_status_and_publishes_setpoint():
    ctrl = _controller(
        _delay_soc_setpoint_enabled=True,
        _delay_soc_setpoint=50,
        coordinators=[_coord(soc=40)],
        _charge_delay_status={
            "state": "Unlocking (low_forecast)",
            "forecast_kwh": 0,
            "estimated_unlock_time": "07:00",
            "unlock_reason": "low_forecast",
            "soc_setpoint": None,
        },
    )
    mgr = _make_mgr(ctrl)

    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status == {
        "state": "Charging to setpoint",
        "forecast_kwh": None,
        "estimated_unlock_time": None,
        "unlock_reason": None,
        "soc_setpoint": 50,
        "target_soc": 80,
    }


def test_charge_delay_sensor_exposes_soc_setpoint_and_projected_milestones():
    entity = sensor_module.ChargeDelaySensor.__new__(sensor_module.ChargeDelaySensor)
    entity._controller = SimpleNamespace(
        _charge_delay_status={
            "state": "Charging to setpoint",
            "target_soc": 95,
            "soc_setpoint": 50,
            "safety_margin_min": 30,
            "projected_unlock_time": "2026-08-29T11:00:00+02:00",
            "estimated_setpoint_time": "2026-08-29T01:00:00+02:00",
        }
    )

    assert entity.extra_state_attributes["soc_setpoint"] == 50
    assert entity.extra_state_attributes["projected_unlock_time"].endswith("+02:00")
    assert entity.extra_state_attributes["estimated_setpoint_time"].endswith("+02:00")


def test_setpoint_reached_latches_and_evaluates():
    ctrl = _controller(
        _delay_soc_setpoint_enabled=True,
        _delay_soc_setpoint=50,
        coordinators=[_coord(soc=55)],
    )
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: True
    # At/above setpoint -> latch reached, persist, then evaluate delay
    assert mgr.is_charge_delayed() is True
    assert ctrl._delay_setpoint_reached is True
    assert mgr.saves == 1


def test_setpoint_hysteresis_reopens_below_threshold():
    ctrl = _controller(
        _delay_soc_setpoint_enabled=True,
        _delay_soc_setpoint=50,
        _delay_setpoint_reached=True,
        coordinators=[_coord(soc=50 - DELAY_SOC_SETPOINT_HYSTERESIS - 1)],
    )
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: True
    assert mgr.is_charge_delayed() is False
    assert ctrl._delay_setpoint_reached is False
    assert ctrl._charge_delay_status["state"] == "Charging to setpoint"


# ----------------------------------------------------------------------
# _should_delay_charge: fail-safe forecast branches
# ----------------------------------------------------------------------

def test_no_forecast_sensor_unlocks():
    ctrl = _controller(solar_forecast_sensor=None)
    mgr = _make_mgr(ctrl)
    assert mgr._should_delay_charge(80) is False
    assert ctrl._charge_delay_status["unlock_reason"] == "no_forecast"


def test_forecast_unavailable_within_grace_holds_delay():
    ctrl = _controller(_forecast_unavailable_since=None, _forecast_grace_s=300)
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state("unavailable")})
    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_status["state"] == "Waiting for forecast"
    assert ctrl._forecast_unavailable_since is not None


def test_forecast_unavailable_past_grace_unlocks():
    # grace already exhausted: _forecast_unavailable_since far in the past
    from time import monotonic
    ctrl = _controller(
        _forecast_unavailable_since=monotonic() - 10_000,
        _forecast_grace_s=300,
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state("unavailable")})
    assert mgr._should_delay_charge(80) is False
    assert ctrl._charge_delay_status["unlock_reason"] == "no_forecast"


def test_zero_capacity_unlocks():
    ctrl = _controller(coordinators=[_coord(total_energy=0)])
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(10.0)})
    assert mgr._should_delay_charge(80) is False
    assert ctrl._charge_delay_status["unlock_reason"] == "no_forecast"


def test_balance_needs_charge_unlocks_low_forecast(monkeypatch):
    # avg_soc 30, min_soc 20, capacity 10 -> usable 1 kWh; RAW forecast 1.0;
    # consumption 5, deadband 0.5 -> (1 + 1.0) < (5 - 0.5) -> grid needed.
    # No pricing manager -> price-aware release is a no-op -> unlock(low_forecast).
    # The clock is pinned: consumption is trimmed to the hours left in the day,
    # so an unpinned run follows whatever hour the suite starts at and stops
    # being a deficit after midday.
    now = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(
        coordinators=[_coord(soc=30, total_energy=10.0, min_soc=20)],
        _consumption_tracker=_tracker(get_avg_daily_consumption=lambda: 5.0),
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(1.0)})
    assert mgr._should_delay_charge(80) is False
    assert ctrl._charge_delay_status["unlock_reason"] == "low_forecast"


def test_balanced_day_holds_with_deadband():
    # #4 concrete day: usable ~0.4 + raw forecast 15.76 vs 15.40 consumption.
    # A hidden 0.85 haircut (15.76 -> 13.40) would flip this into a false deficit
    # and a latched pre-dawn unlock. The configured safety margin is the only
    # forecast conservatism; the sensor value must remain unchanged here.
    ctrl = _controller(
        coordinators=[_coord(soc=24, total_energy=10.0, min_soc=20)],
        _consumption_tracker=_tracker(get_avg_daily_consumption=lambda: 15.40),
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(15.76)})
    mgr._should_delay_charge(80)
    assert ctrl._charge_delay_balance_needs_charge is False
    assert ctrl._charge_delay_forecast_cache == pytest.approx(15.76)


def test_balance_cache_recomputes_when_forecast_source_changes():
    states = {
        "sensor.forecast": _state(10.0),
        "sensor.remaining": _state(10.0),
    }
    ctrl = _controller(solar_forecast_remaining_sensor="sensor.remaining")
    mgr = _make_mgr(ctrl, states=states)

    mgr._should_delay_charge(80)
    assert ctrl._charge_delay_forecast_source_cache == "remaining"

    states["sensor.remaining"] = _state("unavailable")
    mgr._should_delay_charge(80)
    assert ctrl._charge_delay_forecast_source_cache == "today"


def test_remaining_periods_override_a_midnight_zero_without_unlocking(monkeypatch):
    now = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    periods = [
        {
            "start": (now + timedelta(hours=1)).isoformat(),
            "end": (now + timedelta(hours=2)).isoformat(),
            "energy_kwh": 43.54,
        }
    ]
    ctrl = _controller(solar_forecast_remaining_sensor="sensor.remaining")
    mgr = _make_mgr(ctrl, states={
        "sensor.remaining": _state(0, solar_forecast_periods=periods),
    })

    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_unlocked is False
    assert ctrl._charge_delay_status["forecast_kwh"] == pytest.approx(43.54)
    assert ctrl._charge_delay_status["solar_forecast_conversion"] == (
        "dated_periods_zero_scalar"
    )


def test_scalar_midnight_zero_waits_for_forecast_then_rearms(monkeypatch):
    now = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    states = {"sensor.remaining": _state(0)}
    ctrl = _controller(solar_forecast_remaining_sensor="sensor.remaining")
    mgr = _make_mgr(ctrl, states=states)

    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_unlocked is False
    assert ctrl._charge_delay_status["state"] == "Waiting for forecast"
    assert ctrl._charge_delay_status["unlock_reason"] is None

    states["sensor.remaining"] = _state(43.54)
    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_unlocked is False
    assert ctrl._charge_delay_status["forecast_kwh"] == pytest.approx(43.54)
    assert ctrl._charge_delay_status["unlock_reason"] is None


def test_legacy_today_forecast_is_converted_once_before_charge_delay_uses_it(monkeypatch):
    now = dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(
        _daily_solar_energy_kwh=8.0,
        _consumption_tracker=_tracker(
            get_avg_daily_consumption=lambda: 0.0,
            get_solar_fraction_done=lambda *_args: 0.5,
        ),
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(10.0)})

    mgr._should_delay_charge(80)

    # Midday legacy input is normalized to the remaining half of its curve.
    # It must not be reduced again by the 8 kWh already measured today.
    assert ctrl._charge_delay_status["forecast_kwh"] == pytest.approx(5.0)
    assert ctrl._charge_delay_status["remaining_solar_kwh"] == pytest.approx(5.0)


def test_low_forecast_price_release_holds_for_cheaper_hour():
    # Genuine deficit, cheaper import hour ahead before solar -> hold, do not unlock.
    ctrl = _controller(_solar_t_start=8.0)
    mgr = _make_mgr(ctrl)
    mgr._price_optimal_release_h = lambda now_h, edge_h: 7.0
    assert mgr._low_forecast_price_release(5.0) is True
    assert ctrl._charge_delay_status["estimated_unlock_time"] == "07:00"
    assert "cheap import" in ctrl._charge_delay_status["state"]


def test_low_forecast_price_release_unlocks_when_now_cheapest():
    ctrl = _controller(_solar_t_start=8.0)
    mgr = _make_mgr(ctrl)
    mgr._price_optimal_release_h = lambda now_h, edge_h: now_h  # current slot cheapest
    assert mgr._low_forecast_price_release(5.0) is False


def test_low_forecast_price_release_unlocks_without_price_data():
    ctrl = _controller(_solar_t_start=8.0)
    mgr = _make_mgr(ctrl)
    mgr._price_optimal_release_h = lambda now_h, edge_h: None  # no price data
    assert mgr._low_forecast_price_release(5.0) is False


def test_low_forecast_price_release_unlocks_when_no_presolar_slack():
    # now is already past solar start -> no cheap pre-solar window, unlock now.
    ctrl = _controller(_solar_t_start=8.0)
    mgr = _make_mgr(ctrl)
    called = []
    mgr._price_optimal_release_h = lambda now_h, edge_h: called.append(1) or 9.0
    assert mgr._low_forecast_price_release(9.0) is False
    assert called == []  # short-circuits before touching prices


def test_low_forecast_price_release_uses_fallback_when_no_t_start():
    # No T_start yet (pre-dawn): the window edge falls back to T_START_FALLBACK_HOUR.
    ctrl = _controller(_solar_t_start=None)
    mgr = _make_mgr(ctrl)
    edges = []
    mgr._price_optimal_release_h = lambda now_h, edge_h: edges.append(edge_h) or 7.0
    assert mgr._low_forecast_price_release(5.0) is True
    assert edges == [11]  # T_START_FALLBACK_HOUR


def test_waiting_for_solar_publishes_energy_needed(monkeypatch):
    # Pre-dawn hold: the deficit is SOC arithmetic, so it must be published
    # even though the solar balance cannot be calculated yet.
    now = dt_util.now().replace(hour=6, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(
        _solar_t_start=None,
        coordinators=[_coord(soc=50, total_energy=5.0)],
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(15.0)})

    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_status["state"] == "Waiting for solar"
    # 30% of a 5 kWh battery.
    assert ctrl._charge_delay_status["energy_needed_kwh"] == pytest.approx(1.5)


def test_waiting_for_solar_energy_needed_never_negative(monkeypatch):
    # Above target before sunrise: report no deficit rather than a negative one.
    now = dt_util.now().replace(hour=6, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(
        _solar_t_start=None,
        coordinators=[_coord(soc=90, total_energy=5.0)],
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(15.0)})

    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_status["energy_needed_kwh"] == 0.0


def test_cheap_import_hold_publishes_energy_needed(monkeypatch):
    # The grid-deficit hold also returns before the solar balance is calculated.
    now = dt_util.now().replace(hour=4, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(
        _solar_t_start=None,
        coordinators=[_coord(soc=50, total_energy=5.0)],
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(1.0)})
    mgr._low_forecast_price_release = lambda now_h: True

    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_balance_needs_charge is True
    assert ctrl._charge_delay_status["energy_needed_kwh"] == pytest.approx(1.5)


def test_hold_clears_balance_figures_from_a_previous_cycle(monkeypatch):
    # A hold that returns before the balance runs must not leave yesterday's
    # net solar beside today's deficit.
    now = dt_util.now().replace(hour=4, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(
        _solar_t_start=None,
        coordinators=[_coord(soc=50, total_energy=5.0)],
        _charge_delay_status={
            "state": "Idle",
            "safety_margin_min": 30,
            "net_solar_kwh": 9.9,
            "charge_time_h": 3.3,
        },
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(1.0)})
    mgr._low_forecast_price_release = lambda now_h: True

    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_status["net_solar_kwh"] is None
    assert ctrl._charge_delay_status["charge_time_h"] is None


def test_forecast_unavailable_hold_publishes_energy_needed():
    # The grace hold returns before the forecast is even read, so the deficit
    # has to be published above it to reach the sensor.
    ctrl = _controller(_forecast_unavailable_since=None, _forecast_grace_s=300)
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state("unavailable")})

    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_status["state"] == "Waiting for forecast"
    assert ctrl._charge_delay_status["energy_needed_kwh"] == pytest.approx(1.5)


def test_midnight_zero_forecast_hold_publishes_energy_needed(monkeypatch):
    # The provisional-zero hold (#457) runs just after midnight, before the
    # balance, and dropped the attribute the same way.
    now = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: now)
    ctrl = _controller(solar_forecast_remaining_sensor="sensor.remaining")
    mgr = _make_mgr(ctrl, states={"sensor.remaining": _state(0)})

    assert mgr._should_delay_charge(80) is True
    assert ctrl._charge_delay_status["state"] == "Waiting for forecast"
    assert ctrl._charge_delay_status["energy_needed_kwh"] == pytest.approx(1.5)


# ----------------------------------------------------------------------
# _estimate_energy_balance_unlock_h: projection math
# ----------------------------------------------------------------------

def test_estimate_invalid_window_returns_none():
    ctrl = _controller()
    mgr = _make_mgr(ctrl)
    assert mgr._estimate_energy_balance_unlock_h(10.0, 1.0, 16.0, 8.0, 9.0) is None


def test_estimate_below_threshold_now_returns_now():
    # forecast 0 -> remaining_solar always 0 -> net <= 0 < threshold -> now_h
    ctrl = _controller()
    mgr = _make_mgr(ctrl)
    assert mgr._estimate_energy_balance_unlock_h(0.0, 1.0, 8.0, 16.0, 8.0) == 8.0


def test_estimate_crossing_between_now_and_tend():
    # forecast 10, consumption negligible -> net high at sunrise, 0 at sunset
    ctrl = _controller(
        _consumption_tracker=_tracker(consumption_window_hours_in_range=lambda a, b: 0.0),
    )
    mgr = _make_mgr(ctrl)
    result = mgr._estimate_energy_balance_unlock_h(10.0, 1.0, 8.0, 16.0, 8.0)
    assert 8.0 < result < 16.0


# ----------------------------------------------------------------------
# handle_daily_reset_and_eval: day rollover resets the latch
# ----------------------------------------------------------------------

def test_daily_reset_noop_when_disabled():
    ctrl = _controller(charge_delay_enabled=False, _charge_delay_unlocked=True)
    mgr = _make_mgr(ctrl)
    mgr.handle_daily_reset_and_eval()
    # disabled -> untouched
    assert ctrl._charge_delay_unlocked is True


def test_daily_reset_clears_latch_on_new_day():
    ctrl = _controller(
        _charge_delay_unlocked=True,
        _delay_setpoint_reached=True,
        _charge_delay_last_date=date(2020, 1, 1),
    )
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: True  # keep eval cheap
    mgr.handle_daily_reset_and_eval()
    assert ctrl._charge_delay_unlocked is False
    assert ctrl._delay_setpoint_reached is False
    assert ctrl._solar_t_start is None
    assert ctrl._charge_delay_last_date == dt_util.now().date()
    assert mgr.saves == 1


def test_daily_reset_first_cycle_preserves_restored_unlock():
    # last_date is None (fresh start): a restored unlock must NOT be wiped.
    ctrl = _controller(_charge_delay_unlocked=True, _charge_delay_last_date=None)
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: True
    mgr.handle_daily_reset_and_eval()
    assert ctrl._charge_delay_unlocked is True
    assert ctrl._charge_delay_last_date == dt_util.now().date()


def test_daily_reset_leaves_the_evaluation_to_the_blocker_refresh():
    # _refresh_operation_blockers evaluates the delay right after this in the
    # same cycle; a second full projection here doubled the cycle's cost (#511).
    ctrl = _controller(_charge_delay_last_date=dt_util.now().date())
    mgr = _make_mgr(ctrl)
    calls = []
    mgr._should_delay_charge = lambda target: calls.append(target) or True
    mgr.handle_daily_reset_and_eval()
    assert calls == []


# ----------------------------------------------------------------------
# refresh_setpoint_blocks: per-battery SOC-setpoint floor enforcement
# ----------------------------------------------------------------------

def _ncoord(name, soc):
    c = _coord(soc=soc)
    c.name = name
    return c


def _setpoint_controller(coords, **overrides):
    """Controller stub with a fake per-battery charge-block registry."""
    base = dict(
        charge_delay_enabled=True,
        _delay_soc_setpoint_enabled=True,
        _delay_soc_setpoint=70,
        _charge_delay_unlocked=False,
        _delay_setpoint_reached=False,
        coordinators=coords,
        _balance_monitor_overrides_delay=lambda: False,
    )
    base.update(overrides)
    ctrl = SimpleNamespace(**base)
    # source -> set(coordinator.name) registry, mirroring per-battery charge
    # blocks. Keyed by name because SimpleNamespace coords are unhashable.
    ctrl.blocks = {}
    ctrl.set_charge_block = (
        lambda source, reason, details=None, coordinator=None:
        ctrl.blocks.setdefault(source, set()).add(coordinator.name)
    )
    ctrl.remove_charge_block = (
        lambda source, coordinator=None: ctrl.blocks.get(source, set()).discard(coordinator.name)
    )
    return ctrl


def _mgr_for(ctrl):
    mgr = ChargeDelayManager.__new__(ChargeDelayManager)
    mgr._controller = ctrl
    return mgr


def test_setpoint_blocks_only_battery_above_setpoint():
    # Floor-fill phase, mixed SOC: leader (>= 70) blocked, laggard (< 70) free.
    leader = _ncoord("Marstek", soc=87)
    laggard = _ncoord("Zendure", soc=69)
    ctrl = _setpoint_controller([leader, laggard])
    _mgr_for(ctrl).refresh_setpoint_blocks()
    assert ctrl.blocks.get("charge_delay_setpoint", set()) == {"Marstek"}


def test_setpoint_blocks_cleared_once_floor_reached():
    # _delay_setpoint_reached -> forecast phase governs all; no per-battery floor.
    leader = _ncoord("Marstek", soc=87)
    laggard = _ncoord("Zendure", soc=72)
    ctrl = _setpoint_controller([leader, laggard], _delay_setpoint_reached=True)
    ctrl.blocks["charge_delay_setpoint"] = {"Marstek"}  # stale block from prior cycle
    _mgr_for(ctrl).refresh_setpoint_blocks()
    assert ctrl.blocks.get("charge_delay_setpoint", set()) == set()


def test_setpoint_blocks_cleared_when_day_unlocked():
    leader = _ncoord("Marstek", soc=87)
    laggard = _ncoord("Zendure", soc=60)
    ctrl = _setpoint_controller([leader, laggard], _charge_delay_unlocked=True)
    _mgr_for(ctrl).refresh_setpoint_blocks()
    assert ctrl.blocks.get("charge_delay_setpoint", set()) == set()


def test_setpoint_blocks_noop_when_feature_disabled():
    leader = _ncoord("Marstek", soc=87)
    ctrl = _setpoint_controller([leader], _delay_soc_setpoint_enabled=False)
    _mgr_for(ctrl).refresh_setpoint_blocks()
    assert ctrl.blocks.get("charge_delay_setpoint", set()) == set()


# ----------------------------------------------------------------------
# _price_optimal_release_h: price-aware release within the feasible window
# ----------------------------------------------------------------------
from homeassistant.util import dt as dt_util  # noqa: E402

from custom_components.omnibattery.pricing import (  # noqa: E402
    PriceSlot,
)


def _slot(hour, price):
    """Hourly PriceSlot for today at ``hour`` (matches the manager's today check)."""
    start = dt_util.now().replace(
        hour=int(hour), minute=0, second=0, microsecond=0
    )
    return PriceSlot(start=start, end=start + timedelta(hours=1), price=price)


def _price_ctrl(slots, **overrides):
    base = dict(
        price_sensor="sensor.price",
        predictive_charging_enabled=True,
        predictive_charging_mode="dynamic_pricing",
        _pricing_mgr=SimpleNamespace(get_future_price_slots=lambda horizon_end=None: slots),
    )
    base.update(overrides)
    return _controller(**base)


def test_price_release_none_without_sensor():
    # No price_sensor / pricing manager → legacy edge release (returns None).
    mgr = _make_mgr(_controller())
    assert mgr._price_optimal_release_h(11.0, 16.0) is None


def test_price_release_none_on_empty_slots():
    mgr = _make_mgr(_price_ctrl([]))
    assert mgr._price_optimal_release_h(11.0, 16.0) is None


def test_price_release_none_in_time_slot_mode():
    # Price sensor configured (e.g. for testing) but predictive charging uses
    # time slots, not prices → the solar-delay release must ignore prices.
    slots = [_slot(11, 0.21), _slot(13, 0.14)]
    mgr = _make_mgr(_price_ctrl(slots, predictive_charging_mode="time_slot"))
    assert mgr._price_optimal_release_h(11.0, 16.0) is None


def test_price_release_none_when_predictive_disabled():
    slots = [_slot(11, 0.21), _slot(13, 0.14)]
    mgr = _make_mgr(_price_ctrl(slots, predictive_charging_enabled=False))
    assert mgr._price_optimal_release_h(11.0, 16.0) is None


def test_price_release_holds_for_cheaper_hour_ahead():
    # Cheapest feasible hour is 13:00 (the trough); at 11:00 with edge 16:00 → hold.
    slots = [_slot(11, 0.21), _slot(12, 0.17), _slot(13, 0.14), _slot(14, 0.18)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.0, 16.0) == 13.0


def test_price_release_reads_the_fixed_tariff_without_a_sensor():
    slots = [_slot(11, 0.21), _slot(12, 0.17), _slot(13, 0.14), _slot(14, 0.18)]
    ctrl = _price_ctrl(slots, price_sensor=None, price_integration_type="fixed_tariff")
    assert _make_mgr(ctrl)._price_optimal_release_h(11.0, 16.0) == 13.0


def test_price_release_now_when_current_is_cheapest():
    slots = [_slot(11, 0.14), _slot(12, 0.17), _slot(13, 0.21)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.0, 16.0) == 11.0


def test_price_release_ignores_slots_past_edge():
    # The 13:00 trough sits past the feasibility edge (12.5) → unreachable, so the
    # cheapest *feasible* hour (12:00) wins. This is today's tight-solar shape: the
    # edge precedes the trough, so the trough cannot be captured without risking SOC.
    slots = [_slot(11, 0.21), _slot(12, 0.17), _slot(13, 0.14)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.0, 12.5) == 12.0


def test_price_release_epsilon_prefers_releasing_now():
    # A negligibly-cheaper hour ahead (< 0.005 €/kWh) must not trigger a hold.
    slots = [_slot(11, 0.150), _slot(13, 0.147)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.0, 16.0) == 11.0


def test_price_release_counts_current_partial_hour():
    # Called mid-hour (11:30): the 11:00 slot still covers now and counts as current.
    slots = [_slot(11, 0.14), _slot(12, 0.20)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.5, 16.0) == 11.5


# ----------------------------------------------------------------------
# _price_optimal_release_h with charge_h: window-average (sustained-trough) scoring
# ----------------------------------------------------------------------


def test_window_avg_price_basic():
    # Two-hour charge from 11:00 averages the 11:00 and 12:00 slots.
    slots = [_slot(11, 0.10), _slot(12, 0.20)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._window_avg_price(11.0, 2.0, slots) == pytest.approx(0.15)


def test_window_avg_price_partial_overlap():
    # A 1h charge starting mid-slot (11:30) spans half of 11:00 and half of 12:00.
    slots = [_slot(11, 0.10), _slot(12, 0.30)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._window_avg_price(11.5, 1.0, slots) == pytest.approx(0.20)


def test_window_avg_price_none_on_incomplete_tail():
    # The window runs past the last slot → unscorable (must not look cheap).
    slots = [_slot(11, 0.10), _slot(12, 0.20)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._window_avg_price(11.0, 3.0, slots) is None


def test_window_release_prefers_sustained_trough_over_cheap_start():
    # Single-slot scoring would pick 11:00 (the lone cheapest slot), but the
    # following hour is dear; the sustained trough at 13:00-15:00 is cheaper across
    # the whole 2h charge, so the window scorer holds for 13:00.
    slots = [
        _slot(11, 0.10), _slot(12, 0.30), _slot(13, 0.16),
        _slot(14, 0.16), _slot(15, 0.30),
    ]
    mgr = _make_mgr(_price_ctrl(slots))
    # Legacy single-slot behaviour (no charge_h) still picks the lone cheap start.
    assert mgr._price_optimal_release_h(11.0, 16.0) == 11.0
    # Window-aware (2h charge) holds for the sustained trough.
    assert mgr._price_optimal_release_h(11.0, 16.0, 2.0) == 13.0


def test_window_release_skips_start_whose_window_exceeds_data():
    # start=13 would need price data to 15:00 but the tail stops at 14:00, so 13 is
    # skipped; the cheapest fully-scorable 2h window (12:00) wins.
    slots = [_slot(11, 0.20), _slot(12, 0.10), _slot(13, 0.10)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.0, 16.0, 2.0) == 12.0


def test_window_release_now_when_current_window_cheapest():
    # The charge starting now is the cheapest 2h window → release immediately.
    slots = [_slot(11, 0.10), _slot(12, 0.10), _slot(13, 0.30), _slot(14, 0.30)]
    mgr = _make_mgr(_price_ctrl(slots))
    assert mgr._price_optimal_release_h(11.0, 16.0, 2.0) == 11.0


# ----------------------------------------------------------------------
# energy_balance cushion: price-aware hold instead of an instant unlock
# ----------------------------------------------------------------------

def _at_hour(monkeypatch, hour):
    """Freeze charge_delay's wall clock at ``hour`` (whole hours only)."""
    import custom_components.omnibattery.control.charge_delay as cd

    monkeypatch.setattr(
        cd, "datetime", SimpleNamespace(now=lambda: SimpleNamespace(hour=hour, minute=0))
    )


def _cushion_mgr(forecast):
    """Gate sitting in the cushion band at 09:00.

    needed = (80-50)% x 10 kWh = 3.0 kWh, factored (x1.3) = 3.9 kWh.
    remaining_consumption = 5.0 x 7/24 = 1.46 kWh.
    """
    ctrl = _controller(
        coordinators=[_coord(soc=50, total_energy=10.0, min_soc=20)],
        _consumption_tracker=_tracker(get_avg_daily_consumption=lambda: 5.0),
        _solar_t_start=8.0,
    )
    return _make_mgr(ctrl, states={"sensor.forecast": _state(forecast)})


def test_cushion_shortfall_holds_for_cheaper_hour(monkeypatch):
    # net = 3.39: below the factored 3.9 edge but still above the bare 3.0 need
    # -> hold for the cheaper hour instead of unlocking into the morning peak.
    _at_hour(monkeypatch, 9)
    mgr = _cushion_mgr(4.85)
    mgr._price_optimal_release_h = lambda now_h, edge_h, charge_h=None: 12.0
    assert mgr._should_delay_charge(80) is True
    assert mgr._controller._charge_delay_status["estimated_unlock_time"] == "12:00"
    assert "price" in mgr._controller._charge_delay_status["state"]


def test_cushion_shortfall_unlocks_when_now_is_cheapest(monkeypatch):
    _at_hour(monkeypatch, 9)
    mgr = _cushion_mgr(4.85)
    mgr._price_optimal_release_h = lambda now_h, edge_h, charge_h=None: now_h
    assert mgr._should_delay_charge(80) is False
    assert mgr._controller._charge_delay_status["unlock_reason"] == "energy_balance"


def test_cushion_shortfall_unlocks_without_price_data(monkeypatch):
    # No price data -> legacy instant unlock preserved.
    _at_hour(monkeypatch, 9)
    mgr = _cushion_mgr(4.85)
    mgr._price_optimal_release_h = lambda now_h, edge_h, charge_h=None: None
    assert mgr._should_delay_charge(80) is False
    assert mgr._controller._charge_delay_status["unlock_reason"] == "energy_balance"


def test_genuine_deficit_unlocks_without_consulting_prices(monkeypatch):
    # net = 1.09 < needed 3.0: a real deficit, grid charging may be
    # required -> unlock immediately, prices must not be able to hold it.
    _at_hour(monkeypatch, 9)
    mgr = _cushion_mgr(3.0)
    called = []
    mgr._price_optimal_release_h = lambda *a, **kw: called.append(1) or 12.0
    assert mgr._should_delay_charge(80) is False
    assert mgr._controller._charge_delay_status["unlock_reason"] == "energy_balance"
    assert called == []


def test_cushion_hold_window_never_passes_bare_balance_edge(monkeypatch):
    # The edge handed to the price scorer is the BARE (x1.0) balance crossing,
    # never the factored one, so the hold cannot eat into the target itself.
    _at_hour(monkeypatch, 9)
    mgr = _cushion_mgr(4.85)
    edges = []
    mgr._price_optimal_release_h = lambda now_h, edge_h, charge_h=None: edges.append(edge_h) or now_h
    # Record what the gate actually asked the projection for, so the expected edge
    # is built from the same inputs the code used (not a re-derived guess).
    projections = []
    real_estimate = mgr._estimate_energy_balance_unlock_h
    def _spy(*args, **kwargs):
        result = real_estimate(*args, **kwargs)
        projections.append((args, kwargs, result))
        return result
    mgr._estimate_energy_balance_unlock_h = _spy
    mgr._should_delay_charge(80)

    bare = [p for p in projections if p[1].get("safety_factor") == 1.0]
    assert len(bare) == 1, "the bare-balance projection must be requested exactly once"
    bare_edge = bare[0][2]
    time_backup_h = 16.0 - mgr._controller._charge_delay_status["charge_time_h"] - 0.5
    assert edges == [pytest.approx(min(bare_edge, time_backup_h))]
    assert edges[0] > 9.0  # there was room to wait at all


def test_estimate_bare_edge_is_later_than_factored_edge():
    ctrl = _controller(
        _consumption_tracker=_tracker(consumption_window_hours_in_range=lambda a, b: 0.0),
    )
    mgr = _make_mgr(ctrl)
    factored = mgr._estimate_energy_balance_unlock_h(10.0, 1.0, 8.0, 16.0, 8.0)
    bare = mgr._estimate_energy_balance_unlock_h(10.0, 1.0, 8.0, 16.0, 8.0, safety_factor=1.0)
    assert bare > factored


def test_late_provider_zero_unlocks_without_latching_then_rearms(monkeypatch):
    """#457: Forecast.Solar publishing at ~00:30 must not disable the delay.

    Past the provisional-zero hold hour the gate unlocks (cheap night hours
    stay usable) but must keep the unlock re-evaluable, so the real budget
    re-arms the delay instead of arriving at a latched-open gate.
    """
    clock = [dt_util.now().replace(hour=1, minute=15, second=0, microsecond=0)]
    monkeypatch.setattr(charge_delay_module, "_decision_now", lambda: clock[0])
    states = {"sensor.forecast": _state(0)}
    ctrl = _controller()
    mgr = _make_mgr(ctrl, states=states)

    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_status["unlock_reason"] == "zero_forecast"
    assert ctrl._charge_delay_unlocked is False  # not latched for the day

    clock[0] = clock[0].replace(minute=20)
    states["sensor.forecast"] = _state(43.54)
    assert mgr.is_charge_delayed() is True
    assert ctrl._charge_delay_unlocked is False


def test_charge_time_is_set_by_the_slowest_battery(monkeypatch):
    # A slow inverter must determine fleet charging time even when aggregate power is high.
    _at_hour(monkeypatch, 9)
    slow = _coord(soc=0, total_energy=17.92)
    fast = _coord(soc=0, total_energy=13.8)
    ctrl = _controller(
        coordinators=[slow, fast],
        _effective_system_capacity=lambda coords, is_charging: 9500.0,
        _battery_power_limit=lambda c, is_charging: 2500.0 if c is slow else 7000.0,
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(100.0)})

    mgr._should_delay_charge(100)

    charge_time_h = ctrl._charge_delay_status["charge_time_h"]
    assert charge_time_h == pytest.approx(8.43, abs=0.05)
    assert charge_time_h != pytest.approx(3.93, abs=0.05)


def test_charge_time_unchanged_on_a_single_battery(monkeypatch):
    # A single battery keeps the established energy-over-power estimate unchanged.
    _at_hour(monkeypatch, 9)
    battery = _coord(soc=0, total_energy=4.25)
    ctrl = _controller(
        coordinators=[battery],
        _effective_system_capacity=lambda coords, is_charging: 2500.0,
        _battery_power_limit=lambda c, is_charging: 2500.0,
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(100.0)})

    mgr._should_delay_charge(100)

    expected = 4.25 / (2.5 * 0.85)
    assert ctrl._charge_delay_status["charge_time_h"] == expected


def test_charge_time_still_respects_the_system_power_limit(monkeypatch):
    # A configured fleet power cap must outweigh faster per-battery charge times.
    _at_hour(monkeypatch, 9)
    first = _coord(soc=0, total_energy=4.25)
    second = _coord(soc=0, total_energy=4.25)
    ctrl = _controller(
        coordinators=[first, second],
        _effective_system_capacity=lambda coords, is_charging: 2000.0,
        _battery_power_limit=lambda c, is_charging: 5000.0,
    )
    mgr = _make_mgr(ctrl, states={"sensor.forecast": _state(100.0)})

    mgr._should_delay_charge(100)

    expected = 8.5 / (2.0 * 0.85)
    assert ctrl._charge_delay_status["charge_time_h"] == expected


# ----------------------------------------------------------------------
# Excluded-device solar claim (e.g. an EV) leaves less sun for the battery
# ----------------------------------------------------------------------
def _claim_mgr(monkeypatch, claim):
    _at_hour(monkeypatch, 9)
    mgr = _cushion_mgr(6.0)  # net 4.54 vs factored need 3.9 -> keeps delaying
    mgr._price_optimal_release_h = lambda now_h, edge_h, charge_h=None: None
    if claim != "missing":
        mgr._controller._pricing_mgr = SimpleNamespace(
            _read_excluded_demand_claim_kwh=lambda: claim
        )
    return mgr


def test_excluded_claim_ends_the_delay_when_the_sun_is_taken(monkeypatch):
    mgr = _claim_mgr(monkeypatch, 4.0)  # net 0.54 < 3.0 needed
    assert mgr._should_delay_charge(80) is False
    assert mgr._controller._charge_delay_status["unlock_reason"] == "energy_balance"


@pytest.mark.parametrize("claim", [0.0, None, "missing"])
def test_no_excluded_claim_leaves_the_delay_unchanged(monkeypatch, claim):
    mgr = _claim_mgr(monkeypatch, claim)
    assert mgr._should_delay_charge(80) is True
    assert mgr._controller._charge_delay_status["net_solar_kwh"] == pytest.approx(4.54, abs=0.01)


# ----------------------------------------------------------------------
# Step 8 (D9): the 2.0.0 optimizer plans the delay in Dynamic Pricing
# ----------------------------------------------------------------------

def test_the_delay_does_not_block_while_the_optimizer_plans_it():
    """The plan exports the sun it delays and runs its own grid charge: the
    module's global block (which also stopped planned grid charges) stays off,
    and the day is not latched as unlocked (the module takes over again if the
    optimizer stops planning)."""
    ctrl = _controller(_dp_plan_solar_delay=True, predictive_charging_enabled=True,
                       predictive_charging_mode="dynamic_pricing")
    mgr = _make_mgr(ctrl)
    mgr._should_delay_charge = lambda target: (_ for _ in ()).throw(AssertionError("module asked"))
    assert mgr.is_charge_delayed() is False
    assert ctrl._charge_delay_unlocked is False and mgr.saves == 0


def test_the_setpoint_blocks_stay_off_while_the_optimizer_plans_the_delay():
    coords = [_ncoord("a", 80), _ncoord("b", 40)]
    ctrl = _setpoint_controller(coords, _dp_plan_solar_delay=True, predictive_charging_enabled=True,
                                predictive_charging_mode="dynamic_pricing")
    _mgr_for(ctrl).refresh_setpoint_blocks()
    assert not any(ctrl.blocks.values())  # 80 % >= the 70 % setpoint would block "a"


@pytest.mark.parametrize(
    "overrides",
    [
        dict(predictive_charging_enabled=True, predictive_charging_mode="time_slot"),
        dict(predictive_charging_enabled=False, predictive_charging_mode="dynamic_pricing"),
    ],
    ids=["time_slot", "predictive_off"],
)
def test_a_stale_plan_ownership_does_not_silence_the_delay(overrides):
    """The plan only owns the delay in Dynamic Pricing with predictive charging
    on: after switching to Time Slot (or turning predictive charging off) the
    flag of the last plan must not keep the module quiet."""
    ctrl = _controller(_dp_plan_solar_delay=True, **overrides)
    mgr = _make_mgr(ctrl)
    asked = []
    mgr._should_delay_charge = lambda target: asked.append(target) or True
    assert mgr.is_charge_delayed() is True and asked


def test_the_planned_state_is_translated_everywhere():
    """Step 8: while the optimizer plans the delay its sensor reads "planned";
    like the other states it needs a name in every language."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "custom_components" / "omnibattery"
    sensor = SimpleNamespace(_controller=SimpleNamespace(_charge_delay_status={"state": "Planned"}))
    assert sensor_module.ChargeDelaySensor.native_value.fget(sensor) == "planned"
    for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
        states = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["charge_delay_status"]["state"]
        assert states.get("planned"), path.name


def test_planned_clears_the_module_s_last_decision():
    """While the plan owns the delay the module decides nothing: its last
    estimate (unlock time, balance figures) must not stay on the sensor."""
    ctrl = _controller(_dp_plan_solar_delay=True, predictive_charging_enabled=True,
                       predictive_charging_mode="dynamic_pricing")
    ctrl._charge_delay_status.update(estimated_unlock_time="11:30", unlock_reason="price_optimal",
                                     net_solar_kwh=4.2)
    _make_mgr(ctrl).is_charge_delayed()
    status = ctrl._charge_delay_status
    assert status["state"] == "Planned"
    assert status["estimated_unlock_time"] is None and status["unlock_reason"] is None
    assert status["net_solar_kwh"] is None
