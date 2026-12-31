"""Tests for the guaranteed-minimum-SOC floor in ``_should_activate_grid_charging`` (#417).

A solar-positive day computes zero (negative) deficit, so the predictive
charger would charge nothing overnight and the battery hits the hardware floor
in the morning before solar ramps up. The floor forces a charge sized to reach
the configured SOC regardless of the daily balance.

The method only touches a handful of attributes, so it is exercised unbound on
a stub controller (no Home Assistant runtime needed).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import (
    CHARGE_EFFICIENCY,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PREDICTIVE_MODE_TIME_SLOT,
)
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.tracking.consumption_profile import ConsumptionForecast
from tests.conftest import _FakeMarstekDriver


class _Coord:
    def __init__(self, soc, capacity_kwh, min_soc=12, max_soc=95):
        self.min_soc = min_soc
        self.max_soc = max_soc
        self.data = {"battery_soc": soc, "battery_total_energy": capacity_kwh}
        self.driver = _FakeMarstekDriver()


async def _noop():
    pass


def _consumption(value):
    async def _f():
        return value
    return _f


def _ctrl(coords, floor, *, solar="50.0", consumption=2.0):
    # solar far exceeds consumption → natural deficit is negative (no charge).
    return SimpleNamespace(
        predictive_charging_enabled=True,
        predictive_charging_overridden=False,
        coordinators=list(coords),
        _predictive_safety_margin_pct=0.0,
        _predictive_min_soc_floor=floor,
        _predictive_min_soc_floor_enabled=floor > 0,
        _daily_consumption_history=[],
        solar_forecast_sensor="sensor.solar",
        hass=SimpleNamespace(states=SimpleNamespace(get=lambda _e: SimpleNamespace(state=solar))),
        _consumption_tracker=SimpleNamespace(get_dynamic_base_consumption=_consumption(consumption)),
    )


def _run(ctrl):
    return asyncio.run(ChargeDischargeController._should_activate_grid_charging(ctrl))


def test_legacy_predictive_override_skips_solar_forecast_lookup():
    """A legacy paused entry must not evaluate its unset forecast sensor (#217)."""
    ctrl = SimpleNamespace(
        predictive_charging_enabled=True,
        predictive_charging_overridden=True,
        solar_forecast_sensor=None,
    )

    result = _run(ctrl)

    assert result["should_charge"] is False
    assert result["reason"] == "Predictive charging disabled"


def test_battery_in_manual_mode_is_not_logged_as_missing_data(caplog):
    """A battery the user drives by hand has data; it is just not ours (#1031)."""
    coord = _Coord(soc=16, capacity_kwh=5.12)
    coord.battery_manual_mode_enabled = True

    result = _run(_ctrl([coord], floor=0))

    assert result["should_charge"] is False
    assert result["reason"] == "no_controllable_battery"
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_floor_forces_charge_on_solar_positive_day():
    # 10 kWh battery at 15%, floor 30%, hysteresis 5% → trigger at 25%.
    # 15% < 25% → fires; charges to floor (30%), deficit = (30-15)% * 10 = 1.5 kWh.
    result = _run(_ctrl([_Coord(15.0, 10.0)], floor=30.0))
    assert result["should_charge"] is True
    assert abs(result["energy_deficit_kwh"] - 1.5) < 0.05
    assert "Guaranteed minimum" in result["reason"]


def test_floor_disabled_does_not_charge():
    # Same balanced day, floor off → no charge.
    result = _run(_ctrl([_Coord(15.0, 10.0)], floor=0.0))
    assert result["should_charge"] is False


def test_soc_above_floor_no_effect():
    # SOC already above the floor → floor contributes nothing.
    result = _run(_ctrl([_Coord(40.0, 10.0)], floor=30.0))
    assert result["should_charge"] is False


def test_floor_deficit_covers_every_battery_under_the_floor():
    # Three 5.12 kWh batteries at 14/15/15%, floor 20%, hysteresis 5% → the 14%
    # one triggers. Sizing the deficit from that battery alone (0.31 kWh) left
    # the other two under the floor, so the average never cleared the band and
    # the slot re-fired hourly all night. The deficit must cover all three:
    # (6 + 5 + 5)% * 5.12 kWh = 0.82 kWh.
    result = _run(
        _ctrl([_Coord(14.0, 5.12), _Coord(15.0, 5.12), _Coord(15.0, 5.12)], floor=20.0)
    )
    assert result["should_charge"] is True
    assert abs(result["energy_deficit_kwh"] - 0.8192) < 0.01
    assert result["floor_active"] is True


def test_no_battery_under_the_band_does_not_charge_the_others():
    # All three inside the band [15%, 20%) → the trigger never fires.
    result = _run(
        _ctrl([_Coord(16.0, 5.12), _Coord(17.0, 5.12), _Coord(18.0, 5.12)], floor=20.0)
    )
    assert result["should_charge"] is False


def test_soc_in_hysteresis_band_no_charge():
    # SOC between (floor - margin) and floor: hysteresis band — should NOT re-trigger.
    # floor=30%, margin=5% → band is [25%, 30%]; SOC=27% is inside, no charge.
    result = _run(_ctrl([_Coord(27.0, 10.0)], floor=30.0))
    assert result["should_charge"] is False


# --- handle_time_slot_predictive_charging: floor re-evaluation trigger ---------
# Regression for the self-disarm bug: once last_evaluation_soc drifts below
# (floor - margin), a 30% drop can never fire again, so the floor must trigger
# its own re-evaluation while SOC is below (floor - margin) and we're not already
# grid charging.


def _make_engine(soc, floor, *, grid_charging_active, last_evaluation_soc):
    calls = {"activate": 0, "handle": 0, "notify": 0}

    async def _activate():
        calls["activate"] += 1
        return {"should_charge": True, "energy_deficit_kwh": 1.0}

    async def _handle():
        calls["handle"] += 1

    async def _notify(**_kwargs):
        calls["notify"] += 1

    controller = SimpleNamespace(
        charging_time_slots=["slot"],
        predictive_charging_overridden=False,
        grid_charging_active=grid_charging_active,
        last_evaluation_soc=last_evaluation_soc,
        _predictive_min_soc_floor=floor,
        _predictive_min_soc_floor_enabled=floor > 0,
        coordinators=[_Coord(soc, 10.0)],
        max_contracted_power=5000,
        _grid_charging_initialized=False,
        first_execution=False,
        _slot_entry_time=None,
        _last_decision_data=None,
        _check_time_window=lambda: True,
        _should_activate_grid_charging=_activate,
        _handle_predictive_grid_charging=_handle,
    )
    engine = PricingManager(hass=SimpleNamespace(), controller=controller)
    engine._send_predictive_charging_notification = _notify
    return engine, controller, calls


def test_floor_below_re_evaluates_when_clamped():
    # last_evaluation_soc clamped just above the hysteresis threshold (the self-disarm
    # scenario): |12 - 13.9| < 30 so the swing threshold can't fire, but SOC is below
    # (floor - margin = 15%) → a re-evaluation must be forced and charging activated.
    engine, ctrl, calls = _make_engine(
        soc=12.0, floor=20.0, grid_charging_active=False, last_evaluation_soc=13.9
    )
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 1
    assert ctrl.grid_charging_active is True
    assert calls["notify"] == 1


def test_no_re_evaluation_while_already_charging():
    # Already charging for the floor → the not-grid_charging_active guard stops
    # the floor trigger from re-evaluating every cycle during the charge ramp.
    engine, ctrl, calls = _make_engine(
        soc=12.0, floor=20.0, grid_charging_active=True, last_evaluation_soc=13.9
    )
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 0
    assert calls["handle"] == 1


def _make_initial_slot_engine(*, forecast_configured, forecast_state, should_charge=True):
    """Build a deterministic first-evaluation Time Slot harness."""
    calls = {"activate": 0, "notify": 0, "handle": 0, "sensor_reads": 0}
    clock = {"now": datetime(2026, 8, 21, 1, 0)}
    state = {"value": forecast_state}

    async def _activate():
        calls["activate"] += 1
        forecast_kwh = None
        if state["value"] not in {"unavailable", "unknown", "invalid"}:
            forecast_kwh = 1.5
        return {
            "should_charge": should_charge,
            "solar_forecast_kwh": forecast_kwh,
        }

    async def _notify(**_kwargs):
        calls["notify"] += 1

    async def _handle():
        calls["handle"] += 1

    def _get_state(_entity_id):
        calls["sensor_reads"] += 1
        return SimpleNamespace(
            state=state["value"],
            attributes={"unit_of_measurement": "kWh"},
        )

    async def _async_call(_domain, _service, _data):
        pass

    controller = SimpleNamespace(
        charging_time_slots=["slot"],
        predictive_charging_overridden=False,
        grid_charging_active=False,
        last_evaluation_soc=None,
        _predictive_min_soc_floor=0.0,
        _predictive_min_soc_floor_enabled=False,
        coordinators=[_Coord(50.0, 10.0)],
        max_contracted_power=5000,
        _grid_charging_initialized=False,
        first_execution=False,
        _handle_predictive_grid_charging=_handle,
        _slot_entry_time=None,
        _last_decision_data=None,
        _active_time_slot_quota_kwh=None,
        _forecast_grace_s=300.0,
        _check_time_window=lambda: True,
        solar_forecast_remaining_sensor=(
            "sensor.solar_remaining" if forecast_configured else None
        ),
        solar_forecast_sensor=None,
        hass=SimpleNamespace(
            states=SimpleNamespace(get=_get_state),
            services=SimpleNamespace(async_call=_async_call),
        ),
    )
    engine = PricingManager(hass=controller.hass, controller=controller)
    engine._current_horizon_grid_charging_decision = _activate
    engine._send_predictive_charging_notification = _notify
    engine._apply_time_slot_chronological_plan = (
        lambda decision_data, *, now: decision_data
    )
    engine._now = lambda: clock["now"]
    return engine, controller, calls, state, clock


def test_initial_evaluation_with_valid_forecast_does_not_wait():
    engine, controller, calls, _state, _clock = _make_initial_slot_engine(
        forecast_configured=True,
        forecast_state="1.5",
    )

    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert calls["notify"] == 1
    # One pre-check read plus the read that arms the forecast-revision trigger
    # against the values this evaluation decided on. No retry wait either way.
    assert calls["sensor_reads"] == 2
    assert controller.last_evaluation_soc == 50.0


def test_initial_evaluation_without_forecast_does_not_wait_or_read_sensor():
    engine, controller, calls, _state, _clock = _make_initial_slot_engine(
        forecast_configured=False,
        forecast_state="unavailable",
    )

    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert calls["notify"] == 1
    assert calls["sensor_reads"] == 0
    assert controller.last_evaluation_soc == 50.0


def test_initial_evaluation_retries_when_configured_forecast_is_unavailable():
    """Do not publish a one-shot safe-mode notification during a forecast blip."""
    engine, controller, calls, state, clock = _make_initial_slot_engine(
        forecast_configured=True,
        forecast_state="unavailable",
    )

    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 0
    assert calls["notify"] == 0
    assert controller.last_evaluation_soc is None
    assert controller.grid_charging_active is False

    clock["now"] += timedelta(seconds=120)
    state["value"] = "1.5"
    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert calls["notify"] == 1
    assert controller.last_evaluation_soc == 50.0
    assert controller.grid_charging_active is True


def test_initial_evaluation_retries_when_forecast_still_reads_the_previous_day():
    """A midnight slot must not invent a deficit from the exhausted remainder.

    A 00:00 slot opens a few hundred milliseconds before the provider publishes
    the new day, so its remaining-today sensor still reads 0 kWh. Evaluating it
    produced a phantom full-day deficit and a "STARTED" notification for a
    charge that the next evaluation immediately cancelled.
    """
    engine, controller, calls, state, _clock = _make_initial_slot_engine(
        forecast_configured=True,
        forecast_state="0",
    )

    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 0
    assert calls["notify"] == 0
    assert controller.grid_charging_active is False

    state["value"] = "40.9"
    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert calls["notify"] == 1


def test_unavailable_forecast_uses_conservative_fallback_after_grace():
    engine, controller, calls, _state, clock = _make_initial_slot_engine(
        forecast_configured=True,
        forecast_state="unavailable",
    )

    asyncio.run(engine.handle_time_slot_predictive_charging())
    clock["now"] += timedelta(seconds=301)
    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert calls["notify"] == 1
    assert controller.last_evaluation_soc == 50.0
    assert controller._last_decision_data["solar_forecast_fallback"] is True


def test_second_time_slot_evaluates_immediately_with_valid_forecast():
    engine, controller, calls, _state, clock = _make_initial_slot_engine(
        forecast_configured=True,
        forecast_state="1.5",
        should_charge=False,
    )
    in_window = {"value": True}
    controller._check_time_window = lambda: in_window["value"]
    engine._ensure_time_slot_chronological_preview = (
        lambda **_kwargs: _noop()
    )
    engine._record_predictive_shortfall = lambda _mode: 0.0

    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 1

    in_window["value"] = False
    clock["now"] += timedelta(minutes=10)
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert controller.last_evaluation_soc is None

    in_window["value"] = True
    clock["now"] += timedelta(minutes=10)
    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 2
    assert calls["notify"] == 2
    assert controller.last_evaluation_soc == 50.0


def test_above_floor_no_swing_no_re_evaluation():
    # SOC above the floor and no 30% swing → nothing triggers a re-evaluation.
    engine, ctrl, calls = _make_engine(
        soc=49.0, floor=20.0, grid_charging_active=False, last_evaluation_soc=50.0
    )
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 0
    assert ctrl.grid_charging_active is False


def test_a_floor_the_battery_cannot_reach_is_not_evaluated_every_cycle():
    """PR#1117: a 100 % floor over an 80 % max SOC keeps the SOC under the band."""
    engine, controller, calls, _state, clock = _make_initial_slot_engine(
        forecast_configured=False, forecast_state="0", should_charge=False
    )
    controller._predictive_min_soc_floor = 100.0
    controller._predictive_min_soc_floor_enabled = True

    for _ in range(10):
        asyncio.run(engine.handle_time_slot_predictive_charging())
        clock["now"] += timedelta(seconds=2)
    assert calls["activate"] == 1

    clock["now"] += timedelta(minutes=15)
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 2


def test_crossing_the_floor_right_after_an_evaluation_is_not_delayed():
    engine, controller, calls, _state, clock = _make_initial_slot_engine(
        forecast_configured=False, forecast_state="0", should_charge=False
    )
    controller._predictive_min_soc_floor = 50.0
    controller._predictive_min_soc_floor_enabled = True
    asyncio.run(engine.handle_time_slot_predictive_charging())

    controller.coordinators[0].data["battery_soc"] = 44.0
    clock["now"] += timedelta(seconds=2)
    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 2


# --- floor_recovered: stop condition when SOC climbs back to the floor -----------
# Without this, floor_crossed starts charging but nothing ever stops it on a
# solar-positive day (no 30% SOC drop triggers a re-eval while SOC is rising).


def _make_engine_recovered(soc, floor, *, last_evaluation_soc):
    """Grid charging IS active (floor_crossed already fired); SOC has climbed back."""
    calls = {"activate": 0, "notify": 0}

    async def _activate():
        calls["activate"] += 1
        # Solar-positive day: re-eval at floor finds no deficit → stop charging.
        return {"should_charge": False, "energy_deficit_kwh": 0.0}

    async def _notify(**_kwargs):
        calls["notify"] += 1

    controller = SimpleNamespace(
        charging_time_slots=["slot"],
        predictive_charging_overridden=False,
        grid_charging_active=True,          # already charging
        last_evaluation_soc=last_evaluation_soc,
        _predictive_min_soc_floor=floor,
        _predictive_min_soc_floor_enabled=floor > 0,
        coordinators=[_Coord(soc, 10.0)],
        max_contracted_power=5000,
        _grid_charging_initialized=False,
        first_execution=False,
        _slot_entry_time=None,
        _last_decision_data=None,
        _check_time_window=lambda: True,
        _should_activate_grid_charging=_activate,
        _handle_predictive_grid_charging=_noop,
    )
    engine = PricingManager(hass=SimpleNamespace(), controller=controller)
    engine._send_predictive_charging_notification = _notify
    return engine, controller, calls


def test_floor_recovered_stops_charging():
    # Battery was at 12% (floor_crossed fired, charging started, last_eval_soc=12%).
    # SOC has now climbed to 20% (the floor). floor_recovered must fire a re-eval
    # which finds no deficit → grid_charging_active becomes False.
    engine, ctrl, calls = _make_engine_recovered(soc=20.0, floor=20.0, last_evaluation_soc=12.0)
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 1
    assert ctrl.grid_charging_active is False


def test_floor_recovered_stops_when_the_current_window_has_no_quota():
    """A floor re-evaluation must not retain a stale grid-charge command."""
    engine, ctrl, calls = _make_engine_recovered(
        soc=20.0, floor=20.0, last_evaluation_soc=12.0
    )
    engine._apply_time_slot_chronological_plan = lambda data, *, now: {
        **data,
        "active_slot_energy_target_kwh": 0.0,
        "should_charge": False,
    }

    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert ctrl.grid_charging_active is False


def test_reversed_decision_replaces_the_slot_notification():
    """A re-evaluation that stops charging must report "Not required".

    Otherwise the slot-entry "STARTED" notification stays on screen for the rest
    of the slot while nothing is charging.
    """
    engine, ctrl, calls = _make_engine_recovered(
        soc=20.0, floor=20.0, last_evaluation_soc=12.0
    )
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert ctrl.grid_charging_active is False
    assert calls["notify"] == 1


def test_floor_recovered_does_not_fire_below_floor():
    # SOC at 18% (below floor=20%) while charging → floor_recovered must NOT fire,
    # charging continues.
    engine, ctrl, calls = _make_engine_recovered(soc=18.0, floor=20.0, last_evaluation_soc=12.0)
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 0
    assert ctrl.grid_charging_active is True


def test_floor_recovered_does_not_fire_twice():
    # After floor_recovered fires and last_eval_soc is updated to the floor (20%),
    # a second cycle at the same SOC must NOT re-evaluate again.
    engine, ctrl, calls = _make_engine_recovered(soc=20.0, floor=20.0, last_evaluation_soc=20.0)
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 0


# --- slot-exit cleanup resets last_evaluation_soc even when charging never ran ----
# Regression: on a solar-sufficient day the initial eval sets last_evaluation_soc
# but grid_charging_active/_grid_charging_initialized stay False. The exit cleanup
# was gated on those flags, so last_evaluation_soc kept its value and the NEXT
# day's slot was not treated as an initial eval → its notification never fired.


def _make_engine_out_of_window(*, grid_charging_active, last_evaluation_soc):
    dismissed = {"n": 0}

    async def _async_call(domain, service, data):
        if service == "dismiss":
            dismissed["n"] += 1

    controller = SimpleNamespace(
        charging_time_slots=["slot"],
        predictive_charging_overridden=False,
        grid_charging_active=grid_charging_active,
        last_evaluation_soc=last_evaluation_soc,
        _grid_charging_initialized=False,
        error_integral=1.0,
        previous_error=1.0,
        sign_changes=3,
        _slot_entry_time=object(),
        _check_time_window=lambda: False,   # out of window → else branch
    )
    engine = PricingManager(
        hass=SimpleNamespace(services=SimpleNamespace(async_call=_async_call)),
        controller=controller,
    )

    async def _skip_preview(*, now):
        return None

    # These tests isolate slot-exit cleanup; preview evaluation has its own
    # coverage in test_chronological_pricing.py.
    engine._ensure_time_slot_chronological_preview = _skip_preview
    return engine, controller, dismissed


def test_slot_exit_resets_eval_soc_after_no_charge_day():
    # Not-needed day: last_evaluation_soc set by initial eval, charging never ran.
    engine, ctrl, dismissed = _make_engine_out_of_window(
        grid_charging_active=False, last_evaluation_soc=42.0
    )
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert ctrl.last_evaluation_soc is None   # reset → next day is a fresh initial eval
    assert dismissed["n"] == 1                 # lingering "Not required" notification cleared


def test_slot_exit_noop_when_nothing_to_clean():
    # Fully idle outside a slot (no prior eval): cleanup must not run every cycle.
    engine, ctrl, dismissed = _make_engine_out_of_window(
        grid_charging_active=False, last_evaluation_soc=None
    )
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert dismissed["n"] == 0


# --- chronological guaranteed-floor deadlines (Time Slot mode) ----------------
# The reactive trigger above only fires once SOC is already below
# (floor - hysteresis).  The predictive half lives in the chronological plan:
# it must start the charge at the window's start, sized so the battery still
# holds the floor when the sun arrives.  #447: the window parse rejected every
# configured slot, so this half never ran and the reactive trigger fired at the
# very end of the cheap window.

_FLOOR_TZ = timezone(timedelta(hours=2))
_FLOOR_CAP = 5.12
_FLOOR_BASE_KW = 0.3618


def _floor_manager(soc, *extra_socs, floor=20.0):
    coords = []
    for index, value in enumerate((soc, *extra_socs)):
        coord = _Coord(value, _FLOOR_CAP, min_soc=12, max_soc=100)
        coord.name = f"Venus {index}"
        coord.is_available = True
        coords.append(coord)
    coord = coords[0]

    def forecast_between(start, end, *, fallback="legacy_daily"):
        hours = (end - start).total_seconds() / 3600.0
        return ConsumptionForecast(
            _FLOOR_BASE_KW * hours, [_FLOOR_BASE_KW * 0.25] * 96, "profile", True
        )

    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        forecast_consumption_between=forecast_between,
        solar_profile=SimpleNamespace(_days={}, get_snapshot=lambda **_k: None),
        calculate_sunrise=lambda for_date=None: 6.3,
        calculate_solar_noon=lambda: 13.0,
    )
    windows = [{
        "start_time": "01:00:00",
        "end_time": "05:00:00",
        "days": ["mon", "tue", "wed", "thu", "fri", "sat"],
    }]
    controller = SimpleNamespace(
        coordinators=coords,
        charging_time_slots=windows,
        config_entry=SimpleNamespace(data={}, options={}),
        _consumption_tracker=tracker,
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        _predictive_min_soc_floor=floor,
        _predictive_min_soc_floor_enabled=True,
        _active_time_slot_quota_kwh=None,
        max_contracted_power=14000.0,
        max_charge_capacity=1500.0,
        max_price_threshold=None,
        charge_delay_enabled=False,
        _solar_t_start=None,
        _is_battery_manual_owned=lambda _c: False,
        _charge_ceiling_soc=lambda _c: 100.0,
    )
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=lambda _e: None)), controller)
    manager._store_chronological_diagnostics = lambda _d: None
    # Plenty of sun today, all of it after sunrise.
    manager._solar_timeline_input = lambda now, data, *, horizon_end: SimpleNamespace(
        remaining_kwh=20.0,
        periods=None,
        temporal_shape=None,
        original_source="remaining_sensor",
        conversion="none",
        source="remaining",
    )
    return manager


def _floor_decision(soc):
    return _floor_manager(soc)._apply_time_slot_chronological_plan(
        {
            "should_charge": False,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 0.0,
            "planned_grid_charge_kwh": 0.0,
            "excluded_demand_claim_kwh": 0.0,
        },
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
    )


def test_floor_charges_at_window_start_not_when_soc_already_crossed():
    # 45% at 01:00 is far above the reactive band (floor 20% - 5% = 15%), but
    # the projection says 0.36 kW until 06:18 drains it past the floor, so the
    # window must already be charging.
    decision = _floor_decision(45.0)

    assert decision["floor_active"] is True
    assert decision["should_charge"] is True
    assert decision["active_slot_energy_target_kwh"] > 0.5


def test_lower_soc_at_window_start_asks_for_more_energy():
    assert (
        _floor_decision(25.0)["active_slot_energy_target_kwh"]
        > _floor_decision(45.0)["active_slot_energy_target_kwh"]
    )


# --- peak shaving holding the battery overnight --------------------------------
# A user raises the peak-shaving threshold to 100% at night so the battery only
# covers load above the contracted limit. The floor projection assumed a full
# overnight drain and booked a grid charge for a battery that never moved.


def _held_floor_decision(soc, limit_w):
    manager = _floor_manager(soc)
    manager._controller._is_capacity_protection_soc_limited = lambda: True
    manager._controller.max_contracted_power = limit_w
    return manager._apply_time_slot_chronological_plan(
        {
            "should_charge": False,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 0.0,
            "planned_grid_charge_kwh": 0.0,
            "excluded_demand_claim_kwh": 0.0,
        },
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
    )


def test_peak_shaving_hold_does_not_project_an_overnight_floor_charge():
    decision = _held_floor_decision(45.0, limit_w=3600)

    assert not decision.get("floor_active")
    assert decision["should_charge"] is False


def _afternoon_shaving_plan(held):
    # #1067: 27% below a 31% threshold at 15:32, after today's sunrise.
    manager = _floor_manager(27.0, floor=0.0)
    controller = manager._controller
    controller.capacity_protection_enabled = True
    controller.capacity_protection_soc_threshold = 31
    controller._is_capacity_protection_soc_limited = lambda: held
    controller._planning_floor_soc = (
        lambda c: ChargeDischargeController._planning_floor_soc(controller, c)
    )
    now = datetime(2026, 9, 11, 15, 32, tzinfo=_FLOOR_TZ)
    return manager.build_extended_chronological_projection(
        now=now,
        slots=(),
        base_decision_data={"avg_consumption_kwh": _FLOOR_BASE_KW * 24},
        price_ceiling=None,
        horizon_end=now.replace(hour=0, minute=0) + timedelta(days=1, hours=12),
    ).plan


def test_peak_shaving_hold_after_sunrise_keeps_the_band_for_peaks():
    # The hold trims load only up to sunrise; after it, normal load must
    # still stop at the threshold, not run the band down to min_soc.
    held = _afternoon_shaving_plan(True)
    unheld = _afternoon_shaving_plan(False)

    assert held.minimum_projected_energy_kwh == pytest.approx(
        unheld.minimum_projected_energy_kwh
    )
    assert held.earliest_depletion_at == unheld.earliest_depletion_at


def test_peak_shaving_hold_still_counts_load_above_the_limit():
    # 362 W load against a 50 W cap: the battery still shaves 312 W all
    # night, which drains 45% past the 20% floor before sunrise. The cap is
    # also the grid import cap (#506), so it limits the charge that could
    # answer the floor; only the floor projection is asserted here.
    decision = _held_floor_decision(45.0, limit_w=50)

    assert decision["floor_active"] is True


def _no_discharge_floor_decision(scope, discharge_elsewhere=True):
    manager = _floor_manager(45.0)
    every_day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    slots = [{
        "start_time": "00:00:00",
        "end_time": "07:00:00",
        "days": every_day,
        "enabled": True,
        "allow_charge": True,
        "battery_scope": scope,
    }]
    if discharge_elsewhere:  # what makes the night a no-discharge period
        slots.append({
            "start_time": "18:00:00",
            "end_time": "22:00:00",
            "days": every_day,
            "allow_discharge": True,
            "battery_scope": scope,
        })
    manager._controller.config_entry.data["no_discharge_time_slots"] = slots
    return manager._apply_time_slot_chronological_plan(
        {
            "should_charge": False,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 0.0,
            "planned_grid_charge_kwh": 0.0,
            "excluded_demand_claim_kwh": 0.0,
        },
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
    )


def test_no_discharge_window_does_not_project_an_overnight_floor_charge():
    decision = _no_discharge_floor_decision("all")

    assert not decision.get("floor_active")
    assert decision["should_charge"] is False


def test_charge_only_slot_alone_does_not_idle_the_battery_in_the_plan():
    decision = _no_discharge_floor_decision("all", discharge_elsewhere=False)

    assert decision["floor_active"] is True


def test_per_battery_no_discharge_window_is_not_projected_fleet_wide():
    assert _no_discharge_floor_decision("other_battery")["floor_active"] is True


# --- price-based discharge control holding the battery overnight (#594) --------


def _price_blocked_floor_decision(night_price, **thresholds):
    manager = _floor_manager(45.0)
    manager._controller.predictive_charging_mode = PREDICTIVE_MODE_DYNAMIC_PRICING
    manager._controller.dp_price_discharge_control = True
    manager._controller.discharge_price_threshold = None
    manager._controller._dp_daily_avg_price = None
    for name, value in thresholds.items():
        setattr(manager._controller, name, value)
    # The live feed is naive local wall time; the planner clock is aware.
    midnight = datetime(2026, 9, 11, 0, 0)
    prices = [
        PriceSlot(
            midnight + timedelta(hours=hour),
            midnight + timedelta(hours=hour + 1),
            night_price if hour < 7 else 0.30,
        )
        for hour in range(24)
    ]
    manager.get_future_price_slots = lambda horizon_end=None: prices
    decision = {
        "should_charge": False,
        "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
        "energy_deficit_kwh": 0.0,
        "planned_grid_charge_kwh": 0.0,
        "excluded_demand_claim_kwh": 0.0,
    }
    manager._build_chronological_plan(
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
        # No charge candidates, as in the diagnostics refresh and the
        # dashboard outside its selected slots: the block must not need them.
        slots=[],
        decision_data=decision,
        price_ceiling=None,
    )
    return decision


def test_price_blocked_night_does_not_project_a_floor_charge():
    assert not _price_blocked_floor_decision(0.25, discharge_price_threshold=0.27).get(
        "floor_active"
    )


def test_price_block_falls_back_to_the_daily_average():
    assert not _price_blocked_floor_decision(0.25, _dp_daily_avg_price=0.28).get(
        "floor_active"
    )


def test_night_above_the_price_threshold_still_projects_the_drain():
    assert _price_blocked_floor_decision(0.29, discharge_price_threshold=0.27)[
        "floor_active"
    ] is True


def test_peak_shaving_release_inside_the_window_re_evaluates():
    engine, ctrl, calls = _make_engine(
        soc=49.0, floor=20.0, grid_charging_active=False, last_evaluation_soc=50.0
    )
    ctrl._last_eval_peak_shaving_held = True
    ctrl._is_capacity_protection_soc_limited = lambda: False

    asyncio.run(engine.handle_time_slot_predictive_charging())

    assert calls["activate"] == 1
    assert ctrl._last_eval_peak_shaving_held is False


if __name__ == "__main__":
    test_floor_forces_charge_on_solar_positive_day()
    test_floor_deficit_covers_every_battery_under_the_floor()
    test_no_battery_under_the_band_does_not_charge_the_others()
    test_floor_disabled_does_not_charge()
    test_soc_above_floor_no_effect()
    test_soc_in_hysteresis_band_no_charge()
    test_floor_below_re_evaluates_when_clamped()
    test_no_re_evaluation_while_already_charging()
    test_above_floor_no_swing_no_re_evaluation()
    test_floor_recovered_stops_charging()
    test_reversed_decision_replaces_the_slot_notification()
    test_initial_evaluation_retries_when_forecast_still_reads_the_previous_day()
    test_floor_recovered_does_not_fire_below_floor()
    test_floor_recovered_does_not_fire_twice()
    test_slot_exit_resets_eval_soc_after_no_charge_day()
    test_slot_exit_noop_when_nothing_to_clean()
    test_floor_charges_at_window_start_not_when_soc_already_crossed()
    test_lower_soc_at_window_start_asks_for_more_energy()
    print("ok")


def test_floor_below_the_band_charges_even_when_the_fleet_gap_is_small():
    """Reported: 30% avg under a 35% floor, window deferred with "no quota".

    Peak shaving holds both batteries, so the projection shows no overnight
    drain and the fleet gap (0.46 kWh) stays under 5% of the fleet capacity.
    One battery is still below (floor - hysteresis), which is exactly what the
    reactive trigger bands, so the window must carry the charge.
    """
    manager = _floor_manager(28.0, 33.0, floor=35.0)
    manager._controller._is_capacity_protection_soc_limited = lambda: True
    manager._controller.max_contracted_power = 3600
    decision = manager._apply_time_slot_chronological_plan(
        {
            "should_charge": False,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 0.0,
            "planned_grid_charge_kwh": 0.0,
            "excluded_demand_claim_kwh": 0.0,
        },
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
    )

    assert decision["floor_active"] is True
    assert decision["should_charge"] is True
    assert not decision.get("chronological_deferred")
    assert decision["active_slot_energy_target_kwh"] > 0.4


def test_floor_lifts_the_margin_only_for_the_floor_energy():
    # #724: 25% at 01:00 drains about 1.25 kWh past the 12% cutoff before
    # sunrise; the 20% floor adds 0.41 kWh on top. Only those 0.41 kWh may be
    # bought above the 0.35 arbitrage ceiling.
    now = datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ)
    slots = [
        PriceSlot(now + timedelta(hours=h), now + timedelta(hours=h + 1), 0.50)
        for h in range(5)
    ]
    decision = {
        "should_charge": True,
        "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
        "energy_deficit_kwh": 1.25,
        "planned_grid_charge_kwh": 1.25,
        "excluded_demand_claim_kwh": 0.0,
    }

    plan = _floor_manager(25.0)._build_chronological_plan(
        now=now, slots=slots, decision_data=decision, price_ceiling=0.35
    )

    assert decision["floor_active"] is True
    # The grid feeds the house while the slot charges, so the battery stores
    # the floor energy less the load it no longer has to carry meanwhile.
    floor_kwh = (20.0 - 12.0) / 100.0 * _FLOOR_CAP
    rate = 1.5 * CHARGE_EFFICIENCY
    load_kw = plan.intervals[0].consumption_kwh * 4
    assert plan.allocated_kwh == pytest.approx(
        floor_kwh * rate / (rate + load_kw), abs=0.02
    )


# --- no-discharge intervals still net household load against solar (#616) -----


def _captured_intervals(monkeypatch, manager, now):
    from custom_components.omnibattery.pricing import engine as engine_module

    captured = []
    real = engine_module.build_energy_deadlines

    def capture(intervals, *args, **kwargs):
        captured.append(list(intervals))
        return real(intervals, *args, **kwargs)

    monkeypatch.setattr(engine_module, "build_energy_deadlines", capture)
    manager._build_chronological_plan(
        now=now,
        slots=[],
        decision_data={
            "should_charge": False,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 0.0,
            "planned_grid_charge_kwh": 0.0,
            "excluded_demand_claim_kwh": 0.0,
        },
        price_ceiling=None,
    )
    return captured[0]


def test_the_plan_publishes_the_total_less_the_grid_carried_load():
    """PR #835 review: the load above the discharge power comes off the
    total the plan buys and the published figures, once per decision."""
    manager = _floor_manager(45.0)
    manager._controller._predictive_min_soc_floor_enabled = False
    # 100 W under a 0.36 kW load: 0.26 kW goes to the grid.
    manager._controller.coordinators[0].effective_max_discharge_power = 100.0
    now = datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ)
    decision = {
        "should_charge": True,
        "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
        "energy_deficit_kwh": 10.0,
        "planned_grid_charge_kwh": 10.0,
        "excluded_demand_claim_kwh": 0.0,
    }

    def build():
        return manager._build_chronological_plan(
            now=now, slots=[], decision_data=decision, price_ceiling=None
        )

    plan = build()
    carried = decision["grid_carried_load_kwh"]
    # 0.26 kW above the limit wherever the sun does not cover the house,
    # from 01:00 until the horizon's sunrise.
    assert 0.0 < carried < (_FLOOR_BASE_KW - 0.1) * 29.3 + 0.01
    assert decision["battery_discharge_limit_w"] == 100
    assert decision["planned_grid_charge_kwh"] == pytest.approx(10.0 - carried, abs=1e-3)
    assert decision["energy_deficit_kwh"] == pytest.approx(10.0 - carried, abs=1e-3)
    assert plan.total_required_kwh <= 10.0 - carried + 1e-6

    build()  # a rebuild nets the same load, not twice
    assert decision["planned_grid_charge_kwh"] == pytest.approx(10.0 - carried, abs=1e-3)


@pytest.mark.parametrize("system_limit_w, expected_w", [(850, 850), (0, 1600)])
def test_the_plan_caps_the_discharge_power_at_the_system_limit(system_limit_w, expected_w):
    """#1005: two 800 W batteries under an 850 W system discharge limit hand
    out 850 W, not 1600; a disabled limit (0) leaves the sum."""
    manager = _floor_manager(45.0, 45.0)
    manager._controller._predictive_min_soc_floor_enabled = False
    for coord in manager._controller.coordinators:
        coord.effective_max_discharge_power = 800.0
    manager._controller._configured_system_limit = (
        lambda is_charging: 0 if is_charging else system_limit_w
    )
    decision = {
        "should_charge": True,
        "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
        "energy_deficit_kwh": 10.0,
        "planned_grid_charge_kwh": 10.0,
        "excluded_demand_claim_kwh": 0.0,
    }

    manager._build_chronological_plan(
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
        slots=[],
        decision_data=decision,
        price_ceiling=None,
    )

    assert decision["battery_discharge_limit_w"] == expected_w


def test_daytime_no_discharge_window_credits_only_the_solar_surplus(monkeypatch):
    # Battery may not discharge 11:00-17:00, but the house still eats solar
    # first: only the surplus may be projected as battery charge.
    manager = _floor_manager(45.0)
    manager._controller.config_entry.data["no_discharge_time_slots"] = [{
        "start_time": "17:00:00",
        "end_time": "11:00:00",
        "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "enabled": True,
        "allow_discharge": True,
        "battery_scope": "all",
    }]
    now = datetime(2026, 9, 11, 10, 0, tzinfo=_FLOOR_TZ)
    baseline = _captured_intervals(monkeypatch, _floor_manager(45.0), now)
    blocked = _captured_intervals(monkeypatch, manager, now)

    inside = [
        (raw, item)
        for raw, item in zip(baseline, blocked)
        if 11 <= item.start.astimezone(_FLOOR_TZ).hour < 17
    ]
    assert inside
    assert any(raw.solar_kwh > 0 and raw.consumption_kwh > 0 for raw, _ in inside)
    for raw, item in inside:
        assert item.consumption_kwh == 0.0
        assert item.solar_kwh == pytest.approx(
            max(0.0, raw.solar_kwh - raw.consumption_kwh)
        )


# --- peak shaving band is a peak reserve, not normal-load energy (#627) -------


def test_peak_shaving_band_is_not_counted_as_usable_energy():
    # 10 kWh at 30%, min_soc 12%, no sun, 2.5 kWh load. Without peak shaving
    # 1.8 kWh is usable; with a 20% threshold only 1.0 kWh covers normal load.
    plain = _run(_ctrl([_Coord(30.0, 10.0)], floor=0.0, solar="0.0", consumption=2.5))
    ctrl = _ctrl([_Coord(30.0, 10.0)], floor=0.0, solar="0.0", consumption=2.5)
    ctrl.capacity_protection_enabled = True
    ctrl.capacity_protection_soc_threshold = 20
    shaved = _run(ctrl)

    assert abs(plain["usable_energy_kwh"] - 1.8) < 0.01
    assert abs(shaved["usable_energy_kwh"] - 1.0) < 0.01
    assert shaved["energy_deficit_kwh"] > plain["energy_deficit_kwh"] + 0.7


def test_peaks_only_threshold_at_max_soc_does_not_zero_usable_energy():
    # #843: threshold 100% at night means "cover peaks only", not "reserve
    # the whole battery"; at 90% the plan must still see the energy above min_soc.
    plain = _run(_ctrl([_Coord(90.0, 10.0)], floor=0.0, solar="0.0", consumption=2.5))
    ctrl = _ctrl([_Coord(90.0, 10.0)], floor=0.0, solar="0.0", consumption=2.5)
    ctrl.capacity_protection_enabled = True
    ctrl.capacity_protection_soc_threshold = 100
    peaks_only = _run(ctrl)

    assert peaks_only["usable_energy_kwh"] == pytest.approx(plain["usable_energy_kwh"])
    assert peaks_only["usable_energy_kwh"] > 7.0


def _shaving_floor_decision(threshold, *, held=False, floor=20.0):
    manager = _floor_manager(45.0, floor=floor)
    controller = manager._controller
    if threshold is not None:
        controller.capacity_protection_enabled = True
        controller.capacity_protection_soc_threshold = threshold
        controller._is_capacity_protection_soc_limited = lambda: held
        controller._planning_floor_soc = (
            lambda c: ChargeDischargeController._planning_floor_soc(controller, c)
        )
    return manager._apply_time_slot_chronological_plan(
        {
            "should_charge": False,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 0.0,
            "planned_grid_charge_kwh": 0.0,
            "excluded_demand_claim_kwh": 0.0,
        },
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
    )


def test_peak_shaving_band_brings_projected_depletion_forward():
    # Normal load stops drawing on the battery at the 30% threshold, not at
    # min_soc, so the projection runs out earlier.
    shaved = _shaving_floor_decision(30)["earliest_projected_depletion"]
    plain = _shaving_floor_decision(None)["earliest_projected_depletion"]

    assert datetime.fromisoformat(shaved) < datetime.fromisoformat(plain)


def test_predictive_floor_above_threshold_keeps_the_same_floor_target():
    # Reporter's setup: floor 25% over threshold 20%. Reaching 25% at sunrise
    # costs the same energy whichever floor the usable figure is measured from.
    assert _shaving_floor_decision(20, floor=25.0)[
        "active_slot_energy_target_kwh"
    ] == pytest.approx(
        _shaving_floor_decision(None, floor=25.0)["active_slot_energy_target_kwh"]
    )


def test_peak_shaving_hold_keeps_min_soc_floor_for_the_projection():
    # Held: intervals already carry only load above the limit, which the band
    # covers, so the band must not be reserved twice.
    held = _shaving_floor_decision(100, held=True)
    unheld = _shaving_floor_decision(100)
    assert held["active_slot_energy_target_kwh"] < unheld["active_slot_energy_target_kwh"]


@pytest.mark.parametrize(("margin", "reserve_on"), [(0.05, True), (0.05, False), (0.0, False)])
def test_dynamic_pricing_lets_the_plan_hold_without_the_reserve_switch(margin, reserve_on):
    # #888: the optimizer may hold whenever deadlines are valued (always, in
    # Dynamic Pricing: a zero margin means round-trip losses only), whatever
    # the old switch says; the previous allocator never holds (D2).
    now = datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ)
    slots = [
        PriceSlot(now + timedelta(hours=h), now + timedelta(hours=h + 1), 0.40)
        for h in range(5)
    ]
    manager = _floor_manager(25.0)
    manager._controller.min_arbitrage_margin = margin
    manager._controller.predictive_charging_mode = PREDICTIVE_MODE_DYNAMIC_PRICING
    manager._controller._discharge_reserve_mgr = SimpleNamespace(
        feature_enabled=lambda: reserve_on
    )
    requests = []
    evaluate = manager.evaluate_chronological_projection
    manager.evaluate_chronological_projection = lambda request: (
        requests.append(request) or evaluate(request)
    )

    manager._build_chronological_plan(
        now=now,
        slots=slots,
        decision_data={
            "should_charge": True,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 1.25,
            "planned_grid_charge_kwh": 1.25,
            "excluded_demand_claim_kwh": 0.0,
        },
        price_ceiling=None,
    )

    assert requests[0].hold_allowed is True


@pytest.mark.parametrize(
    ("mode", "efficiency"),
    [(PREDICTIVE_MODE_DYNAMIC_PRICING, 0.85), (PREDICTIVE_MODE_TIME_SLOT, None)],
)
def test_zero_margin_values_deadlines_in_dynamic_pricing_only(mode, efficiency):
    # Margin 0 means "round-trip losses only" in Dynamic Pricing; Time Slot
    # prices are synthetic and never valued.
    now = datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ)
    slots = [
        PriceSlot(now + timedelta(hours=h), now + timedelta(hours=h + 1), 0.40)
        for h in range(5)
    ]
    manager = _floor_manager(25.0)
    manager._controller.min_arbitrage_margin = 0.0
    manager._controller.predictive_charging_mode = mode
    manager._controller.round_trip_efficiency = 0.85
    requests = []
    evaluate = manager.evaluate_chronological_projection
    manager.evaluate_chronological_projection = lambda request: (
        requests.append(request) or evaluate(request)
    )

    manager._build_chronological_plan(
        now=now,
        slots=slots,
        decision_data={
            "should_charge": True,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 1.25,
            "planned_grid_charge_kwh": 1.25,
            "excluded_demand_claim_kwh": 0.0,
        },
        price_ceiling=None,
    )

    assert requests[0].import_value_efficiency == efficiency
    assert requests[0].import_value_margin == 0.0


def test_the_plan_sizes_its_slots_with_the_power_the_fleet_averages():
    """Two 5.12 kWh batteries at 20 % and 80 % with 750 W each: filling both
    takes as long as the emptier one, 4.1 kWh / 750 W, not 5.1 kWh / 1500 W."""
    manager = _floor_manager(20.0, 80.0)
    manager._controller._predictive_min_soc_floor_enabled = False
    now = datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ)

    def power_w(with_limits):
        if with_limits:
            for coordinator in manager._controller.coordinators:
                coordinator.effective_max_charge_power = 750
        decision = {
            "should_charge": True,
            "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
            "energy_deficit_kwh": 10.0,
            "planned_grid_charge_kwh": 10.0,
            "excluded_demand_claim_kwh": 0.0,
        }
        manager._build_chronological_plan(
            now=now, slots=[], decision_data=decision, price_ceiling=None
        )
        return decision["battery_charge_power_w"]

    # No per-battery limit known: the summed power, as before.
    assert power_w(False) == 1500
    room = [(100.0 - 20.0) / 100.0 * _FLOOR_CAP, (100.0 - 80.0) / 100.0 * _FLOOR_CAP]
    assert power_w(True) == round(sum(room) / (room[0] / 0.75) * 1000.0)
    assert power_w(True) < 1500


def test_dynamic_pricing_sizes_energy_that_fits_now_with_the_room_of_now():
    """#984 weighs the room each battery has after the fleet drains; energy
    that fits in the room of now drains nothing, so the 20 % / 80 % fleet
    keeps the average of the emptier battery, as in Time Slot."""
    manager = _floor_manager(20.0, 80.0)
    controller = manager._controller
    controller._predictive_min_soc_floor_enabled = False
    controller.predictive_charging_mode = PREDICTIVE_MODE_DYNAMIC_PRICING
    controller.min_arbitrage_margin = 0.0
    controller.round_trip_efficiency = 0.85
    for coordinator in controller.coordinators:
        coordinator.effective_max_charge_power = 750
    room = [(100.0 - 20.0) / 100.0 * _FLOOR_CAP, (100.0 - 80.0) / 100.0 * _FLOOR_CAP]
    decision = {
        "should_charge": True,
        "avg_consumption_kwh": _FLOOR_BASE_KW * 24,
        "energy_deficit_kwh": sum(room),
        "planned_grid_charge_kwh": sum(room),
        "excluded_demand_claim_kwh": 0.0,
    }
    manager._build_chronological_plan(
        now=datetime(2026, 9, 11, 1, 0, tzinfo=_FLOOR_TZ),
        slots=[],
        decision_data=decision,
        price_ceiling=None,
    )

    assert decision["battery_charge_power_w"] == round(
        sum(room) / (room[0] / 0.75) * 1000.0
    )
