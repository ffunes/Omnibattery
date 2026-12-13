"""Plan §6: one row per price/energy feature the car touches (or leaves alone)."""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.chargers.base import STATUS_CHARGING, ChargerTelemetry
from custom_components.omnibattery.chargers.setup import history_load_devices
from custom_components.omnibattery.control import ev_charging as ev
from custom_components.omnibattery.pricing.chronological import EnergyInterval
from custom_components.omnibattery.pricing.ev_planner import EVPlan, PlannedQuarter

from .charger_sim import SimCharger

T0 = datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc)
Q = timedelta(minutes=15)


def _manager(cfg=None, controller=None):
    entry = SimpleNamespace(data={"chargers": [{"charger_key": "k", **(cfg or {})}]})
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None))
    return ev.EVChargingManager(hass, entry, controller or SimpleNamespace(), {"k": SimCharger()})


# --- 6.1 optimizer (D7-a) -------------------------------------------------

def test_booked_quarters_take_import_room_not_battery_load():
    manager = _manager()
    manager.plans["k"] = EVPlan((PlannedQuarter(T0, T0 + Q, 4000.0, 0.1),))
    intervals = [EnergyInterval(T0, T0 + Q, 0.2, 0.0), EnergyInterval(T0 + Q, T0 + 2 * Q, 0.2, 0.0)]
    out = manager.reserve_import(intervals)
    assert out[0].consumption_kwh == 0.2 and out[0].grid_load_kwh == 0.2  # not house load
    assert out[0].reserved_import_kwh == pytest.approx(1.0)
    assert out[1] == intervals[1]


def test_engine_reserves_after_the_drain_cap():
    from custom_components.omnibattery.pricing import engine

    source = inspect.getsource(engine)
    cap = source.index("intervals = cap_battery_drain(intervals, discharge_limit_w / 1000.0)")
    assert cap < source.index("intervals = ev_mgr.reserve_import(intervals)")


# --- 6.1 consumption forecast (EV-7) --------------------------------------

def test_history_counts_the_charger_once():
    data = {
        "excluded_devices": [{"power_sensor": "sensor.wb"}, {"power_sensor": "sensor.heater"}],
        "chargers": [{"charger_key": "k", "power_sensor": "sensor.wb"}],
    }
    sensors = [d["power_sensor"] for d in history_load_devices(data)]
    assert sensors == ["sensor.heater", "sensor.wb"]
    assert history_load_devices({"excluded_devices": [{"power_sensor": "x"}]}) == [{"power_sensor": "x"}]


def test_profile_fingerprint_sees_a_new_charger():
    from custom_components.omnibattery.tracking.consumption_profile import ConsumptionProfileTracker

    def fingerprint(data):
        tracker = ConsumptionProfileTracker.__new__(ConsumptionProfileTracker)
        tracker._config_entry = SimpleNamespace(data=data)
        tracker._hass = None
        return tracker.configuration_fingerprint()

    assert fingerprint({}) != fingerprint({"chargers": [{"charger_key": "k", "power_sensor": "sensor.wb"}]})


# --- 6.1 solar reserve for the car ----------------------------------------

def _claim(priority, mode="solar", plugged=True, target=10.0):
    manager = _manager({"target_kwh": target})
    state = manager.states["k"]
    state.priority, state.mode = priority, mode
    manager._telemetry["k"] = ChargerTelemetry(
        status=STATUS_CHARGING if plugged else "idle", power_w=0.0, session_energy_kwh=4.0
    )
    return manager.claimable_solar_kwh()


def test_car_first_claims_what_is_left_of_the_target():
    assert _claim(ev.PRIORITY_CAR) == pytest.approx(6.0)


@pytest.mark.parametrize("priority,mode,plugged", [
    (ev.PRIORITY_BATTERY, "solar", True),
    (ev.PRIORITY_CAR, "cheap", True),
    (ev.PRIORITY_CAR, "solar", False),
])
def test_no_claim_otherwise(priority, mode, plugged):
    assert _claim(priority, mode, plugged) == 0.0


def test_claim_reaches_every_solar_balance_through_one_door():
    """Charge delay, the weekly outlook and the DP engine read one claim."""
    from custom_components.omnibattery.control.charge_delay import ChargeDelayManager
    from custom_components.omnibattery.control.weekly_full_charge import WeeklyFullChargeManager
    from custom_components.omnibattery.pricing.engine import PricingManager

    assert "_read_excluded_demand_claim_kwh" in inspect.getsource(ChargeDelayManager._excluded_claim_kwh)
    assert "_excluded_claim_kwh" in inspect.getsource(WeeklyFullChargeManager.update_solar_outlook)
    assert "claimable_solar_demand_kwh" in inspect.getsource(PricingManager._read_excluded_demand_claim_kwh)


# --- 4.4 automatic priority overrides ------------------------------------

def test_weekly_day_forces_battery_first_and_a_risky_departure_wins():
    weekly = SimpleNamespace(is_active=lambda: True)
    manager = _manager({"priority": ev.PRIORITY_CAR}, SimpleNamespace(_weekly_charge_mgr=weekly))
    state = manager.states["k"]
    assert manager._effective_priority(manager.config("k"), 50, state) == ev.PRIORITY_BATTERY
    manager.entry.data["chargers"][0]["guarantee_departure"] = True
    manager.plans["k"] = EVPlan(uncovered_kwh=3.0)
    assert manager._effective_priority(manager.config("k"), 50, state) == ev.PRIORITY_CAR  # D15


# --- 6.2 real time ----------------------------------------------------------

def test_phase_headroom_counts_the_car_once():
    snapshot = {"configured": True, "reading_a": 20.0, "limit_a": 25.0}
    limiter = SimpleNamespace(enabled=True, phase_values=("l1", "l2", "l3"),
                              phase_snapshot=lambda _p: dict(snapshot))
    manager = _manager(controller=SimpleNamespace(_phase_power_limiter=limiter))
    tel = ChargerTelemetry(status=STATUS_CHARGING, power_w=2300.0)
    caps = SimCharger().caps
    # 20 A on the phase of which 10 A is the car -> the car may take 15 A.
    assert manager._phase_headroom_a({"phase": "l1"}, tel, caps) == pytest.approx(15.0)
    snapshot["reading_a"] = None  # degraded phase: never raise
    assert manager._phase_headroom_a({"phase": "l1"}, tel, caps) == pytest.approx(6.0)


def test_negative_import_price_reads_the_pricing_manager():
    pricing = SimpleNamespace(_get_current_price=lambda: -0.02)
    assert _manager(controller=SimpleNamespace(_pricing_mgr=pricing))._negative_import_price()
    pricing = SimpleNamespace(_get_current_price=lambda: None)
    assert not _manager(controller=SimpleNamespace(_pricing_mgr=pricing))._negative_import_price()
    assert not _manager()._negative_import_price()


def test_high_price_sale_stops_battery_to_car():
    state = ev.ChargerState()
    assert ev.battery_supply_allowed(True, 90, 30, state, hps_active=False)
    assert not ev.battery_supply_allowed(True, 90, 30, state, hps_active=True)


def test_residual_load_reads_the_same_adjusted_figure_as_the_pd():
    """Mixed fleet: the guards read previous_sensor, set from the PD's
    exclusion-adjusted reading, so the car is invisible to them too."""
    from custom_components.omnibattery import ChargeDischargeController

    source = inspect.getsource(ChargeDischargeController._run_control_cycle)
    assert source.index("sensor_actual -= excluded_adjustment") < source.index(
        "self.previous_sensor = sensor_actual"
    )


# --- §6 rows marked "sin cambios": they must see exactly what they saw before --

UNCHANGED_MODULES = [
    "control.charge_delay",          # Retraso de carga (only via the shared claim)
    "pricing.curtailment",           # Pre-descarga inteligente
    "control.discharge_reserve",     # Reserva de descarga por precio
    "tracking.hourly_balance",       # Saldo horario neto (D14)
    "control.surplus_price_hold",    # Retención de excedente
    "infra.manual_control",          # Franjas / modo manual de batería
]


@pytest.mark.parametrize("module", UNCHANGED_MODULES)
def test_unchanged_features_never_read_the_car(module):
    import importlib

    source = inspect.getsource(importlib.import_module(f"custom_components.omnibattery.{module}"))
    assert "_ev_charging_mgr" not in source and "ev_charging" not in source, module


def test_an_idle_charger_changes_none_of_their_inputs():
    """No car plugged: the PD adjustment and the consumption correction every
    unchanged feature reads are the ones without a charger."""
    from .test_external_loads import _controller, _device, _state

    states = {"sensor.dev": _state(800)}
    plain = _controller([_device()], states)
    with_car = _controller([_device()], states)
    manager = _manager()
    manager._telemetry["k"] = ChargerTelemetry(status="idle", power_w=0.0)
    manager.policies = {"k": ev.ManagedLoadPolicy("k", 0.0, 0.0, False, False, None, "excluded")}
    with_car.ev_manager = manager
    assert with_car.calculate_adjustment() == plain.calculate_adjustment()
    assert with_car.consumption_delta_kw() == plain.consumption_delta_kw()
    assert with_car.claimable_solar_demand_kwh() == 0.0  # a reading: the car is away


def test_rows_are_the_house_before_the_cars_reservation():
    """Margin from _dp_eval_rows: they come from house_forecast (raw house)."""
    from custom_components.omnibattery.pricing import engine

    source = inspect.getsource(engine)
    assert "start: (shown_solar[index], consumption[index])" in source
    assert "*house.get(i.start, (i.solar_kwh, i.grid_load_kwh))" in source


def test_the_car_uses_the_batteries_live_import_cap():
    live = SimpleNamespace(_grid_charge_cap_w=lambda: 2500.0, max_contracted_power=7000)
    assert _manager(controller=live)._import_cap_w() == 2500.0
    spent = SimpleNamespace(_grid_charge_cap_w=lambda: 0.0, max_contracted_power=7000)
    assert _manager(controller=spent)._import_cap_w() == 0.0      # quarter spent, still on
    above = SimpleNamespace(_grid_charge_cap_w=lambda: 9000.0, max_contracted_power=7000)
    assert _manager(controller=above)._import_cap_w() == 7000.0   # never above configured
    assert _manager(controller=SimpleNamespace(max_contracted_power=0))._import_cap_w() is None


def test_a_spent_quarter_pauses_the_car():
    from custom_components.omnibattery.control.ev_charging import ChargerState, CycleInputs, decide
    from custom_components.omnibattery.chargers.base import ChargerCapabilities

    inp = CycleInputs(now=T0, telemetry=ChargerTelemetry(status=STATUS_CHARGING, power_w=2300.0),
                      caps=ChargerCapabilities(), mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR,
                      grid_w=2800.0, battery_w=0.0, site_cap_w=0.0)
    assert decide(inp, ChargerState(sent_a=10)) == (0.0, "import_limit")


async def test_slow_wallboxes_get_fewer_orders():
    import asyncio

    from custom_components.omnibattery.chargers.base import ChargerCapabilities

    sim = SimCharger(ChargerCapabilities(latency_s=30))
    manager = _manager({"control_enabled": True})
    manager.hass.async_create_task = lambda coro, *_: asyncio.get_running_loop().create_task(coro)
    manager.controller.schedule_control_cycle = lambda: None
    manager._clear_repair = lambda *_: None
    manager._maybe_send("k", sim, sim.caps, 8, T0)
    await asyncio.gather(*manager._tasks)
    manager._maybe_send("k", sim, sim.caps, 10, T0 + timedelta(seconds=10))
    assert not manager._tasks  # 30 s latency -> 15 s between raises
    manager._maybe_send("k", sim, sim.caps, 10, T0 + timedelta(seconds=15))
    await asyncio.gather(*manager._tasks)
    assert sim.orders[-1] == ("set_limit", 10)


def test_unconfirmed_presence_claims_no_sun():
    manager = _manager({"target_kwh": 10.0})
    state = manager.states["k"]
    state.priority, state.mode = ev.PRIORITY_CAR, "solar"
    manager._telemetry["k"] = ChargerTelemetry(status="plugged", power_w=0.0,
                                               presence_confirmed=False)
    assert manager.claimable_solar_kwh() == 0.0


def test_a_booked_car_never_makes_the_battery_buy_more():
    """D7-a end to end: the car's reservation narrows the import room; it must
    never read as house load the battery plans to cover (that bought ~7 kWh
    more on a 2x5 kWh fleet before the fix). One SOC step of tolerance."""
    import tests.test_predictive_sweep as sw

    for case in sw.CASES[::90]:  # the sweep with OMNI_SWEEP_EV_KW covers the rest
        before = sw.EV_BOOKED_KW
        try:
            sw.EV_BOOKED_KW = 0
            plain = sw.total(sw.run(sw.scenario(case)))
            sw.EV_BOOKED_KW = 4.5
            with_car = sw.total(sw.run(sw.scenario(case)))
        finally:
            sw.EV_BOOKED_KW = before
        assert with_car <= plain + 0.2, sw.case_id(case)
