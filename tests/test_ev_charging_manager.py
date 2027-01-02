"""EVChargingManager: decisions, PD policy, orders (plan §3, §4, §7, §9, §11)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.util import dt as dt_util

from custom_components.omnibattery.chargers.base import (
    STATUS_CHARGING,
    STATUS_FAULT,
    STATUS_IDLE,
    STATUS_PLUGGED,
    STATUS_UNAVAILABLE,
    ChargerCapabilities,
    ChargerTelemetry,
)
from custom_components.omnibattery.control import ev_charging as ev
from custom_components.omnibattery.control.ev_charging import (
    ChargerState,
    CycleInputs,
    decide,
    managed_policy,
)

from .charger_sim import SimCharger

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
CAPS = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=1, nominal_voltage_v=230)


def _tel(power_w=0.0, status=STATUS_PLUGGED):
    return ChargerTelemetry(status=status, power_w=power_w)


def _inp(**kw):
    base = dict(now=NOW, telemetry=_tel(), caps=CAPS, mode=ev.MODE_SOLAR,
                priority=ev.PRIORITY_CAR, grid_w=0.0, battery_w=0.0)
    base.update(kw)
    return CycleInputs(**base)


# ---------------------------------------------------------------- decide()

@pytest.mark.parametrize("status,reason", [
    (STATUS_UNAVAILABLE, "offline"), (STATUS_FAULT, "fault"), (STATUS_IDLE, "no_vehicle"),
])
def test_unusable_charger_gets_zero(status, reason):
    assert decide(_inp(telemetry=_tel(status=status), mode=ev.MODE_FAST), ChargerState()) == (0.0, reason)


def test_a_reached_target_stops_every_mode():
    for mode in (ev.MODE_FAST, ev.MODE_SOLAR_MIN, ev.MODE_CHEAP):
        assert decide(_inp(mode=mode, target_reached=True, planned_w=3000, max_surplus=True),
                      ChargerState()) == (0.0, "target_reached")


def test_kept_on_after_the_target_in_every_mode_within_every_limit():
    """D#1071: on at all the limits allow, and the status says why it is on."""
    def kept(**kw):
        kw = {"mode": ev.MODE_CHEAP, **kw}
        return decide(_inp(target_reached=True, keep_on=True, **kw), ChargerState(sent_a=16))

    for mode in (ev.MODE_FAST, ev.MODE_SOLAR, ev.MODE_SOLAR_MIN, ev.MODE_CHEAP):
        assert kept(mode=mode) == (16, "kept_on")
    assert kept(limit_a=10) == (10, "kept_on")
    assert kept(site_cap_w=3000, grid_w=700) == (10, "kept_on")
    assert kept(phase_headroom_a=8) == (8, "kept_on")
    # Under the charger's minimum it pauses, and says which limit did it.
    assert kept(phase_headroom_a=5) == (0, "phase_limit")
    assert kept(site_cap_w=3000, grid_w=2000) == (0, "import_limit")
    assert kept(mode=ev.MODE_OFF) == (0, "off")
    assert kept(telemetry=_tel(status=STATUS_IDLE)) == (0, "no_vehicle")


def test_off_is_zero():
    assert decide(_inp(mode=ev.MODE_OFF), ChargerState()) == (0.0, "off")


def test_fast_ramps_up_two_amps_per_order_and_drops_at_once():
    state = ChargerState()
    assert decide(_inp(mode=ev.MODE_FAST), state)[0] == 8  # min 6 + 2
    state.sent_a = 8
    assert decide(_inp(mode=ev.MODE_FAST), state)[0] == 10
    state.sent_a = 16
    # A site limit drops straight to the allowed value.
    target, reason = decide(_inp(mode=ev.MODE_FAST, site_cap_w=3000, grid_w=3680,
                                 telemetry=_tel(3680, STATUS_CHARGING)), state)
    assert target == 13 and reason == "import_limit"


def test_import_limit_counts_the_car_once():
    # 2 kW house + 2.3 kW car = 4.3 kW import; cap 5 kW -> car may take 3 kW = 13 A.
    state = ChargerState(sent_a=16)
    target, _ = decide(_inp(mode=ev.MODE_FAST, site_cap_w=5000, grid_w=4300,
                            telemetry=_tel(2300, STATUS_CHARGING)), state)
    assert target == 13


def test_stale_grid_never_raises():
    state = ChargerState(sent_a=6)
    target, reason = decide(_inp(mode=ev.MODE_FAST, site_cap_w=5000, grid_w=None,
                                 telemetry=_tel(1380, STATUS_CHARGING), safe_current_a=16), state)
    assert target == 6 and reason == "grid_stale"  # measured 6 A, not the 16 A safe value


def test_phase_limit_wins_over_global():
    state = ChargerState(sent_a=16)
    target, reason = decide(_inp(mode=ev.MODE_FAST, phase_headroom_a=9.5), state)
    assert target == 9 and reason == "phase_limit"


def test_below_minimum_pauses():
    state = ChargerState(sent_a=16)
    assert decide(_inp(mode=ev.MODE_FAST, phase_headroom_a=5), state) == (0.0, "phase_limit")


def test_solar_waits_then_starts_after_lasting_surplus():
    state = ChargerState()
    export = _inp(grid_w=-2000)  # 2 kW export, car idle
    assert decide(export, state) == (0.0, "surplus_confirming")
    later = _inp(grid_w=-2000, now=NOW + ev.SOLAR_START_HOLD)
    target, reason = decide(later, state)
    assert target == 8 and reason == "solar"


def test_solar_holds_minimum_through_a_short_dip_then_stops():
    state = ChargerState(sent_a=8)
    dip = _inp(grid_w=500, telemetry=_tel(1840, STATUS_CHARGING))  # surplus 1240 W < 6 A
    assert decide(dip, state) == (6, "solar_deficit_hold")
    assert decide(_inp(grid_w=500, telemetry=_tel(1840, STATUS_CHARGING),
                       now=NOW + ev.SOLAR_STOP_HOLD), state) == (0.0, "waiting_surplus")


def test_hysteresis_does_not_cycle_around_six_amps():
    """Surplus wobbling around 6 A never produces a stop/start within the holds."""
    state = ChargerState(sent_a=6)
    targets = []
    for i in range(12):  # 120 s of 10 s samples, alternating ±100 W around 6 A
        surplus = ev.SOLAR_MARGIN_W + 1380 + (100 if i % 2 else -100)
        targets.append(decide(_inp(grid_w=-(surplus - 1380), telemetry=_tel(1380, STATUS_CHARGING),
                                   now=NOW + timedelta(seconds=10 * i)), state)[0])
    assert min(targets) >= 6


def test_solar_min_tops_up_to_the_minimum():
    assert decide(_inp(mode=ev.MODE_SOLAR_MIN, grid_w=300), ChargerState()) == (6, "solar_min")


def test_solar_without_battery_telemetry_waits():
    assert decide(_inp(battery_w=None), ChargerState())[1] == "telemetry_incomplete"


def test_battery_first_leaves_the_surplus_to_the_battery():
    # 3 kW export, battery idle but could take 2.5 kW -> 500 W left, below the minimum.
    state = ChargerState(sent_a=0)
    inp = _inp(priority=ev.PRIORITY_BATTERY, grid_w=-3000, battery_absorb_w=2500)
    assert ev.available_surplus_w(inp) == pytest.approx(400)
    # Car first takes it all.
    assert ev.available_surplus_w(_inp(grid_w=-3000)) == pytest.approx(2900)


def test_battery_first_car_gets_surplus_while_battery_charge_is_blocked():
    """§4.2: a charge delay is a block, so absorb is 0 and the car charges."""
    inp = _inp(priority=ev.PRIORITY_BATTERY, grid_w=-3000, battery_absorb_w=0.0)
    assert ev.available_surplus_w(inp) == pytest.approx(2900)


def test_cheap_mode_follows_the_plan():
    assert decide(_inp(mode=ev.MODE_CHEAP), ChargerState()) == (0.0, "waiting_cheap_slot")
    assert decide(_inp(mode=ev.MODE_CHEAP, planned_w=2300), ChargerState(sent_a=10)) == (10, "planned")


@pytest.mark.parametrize(("charger_phases", "vehicle_phases", "planned_w"), [
    (1, 1, 1380),
    (1, 3, 1380),
    (3, 1, 1380),
    (3, 3, 4140),
])
def test_ev_plan_current_uses_the_phases_available_to_both_charger_and_vehicle(
    charger_phases, vehicle_phases, planned_w
):
    caps = ChargerCapabilities(
        min_current_a=6, max_current_a=16, phases=charger_phases, nominal_voltage_v=230
    )
    inp = _inp(
        caps=caps, vehicle_phases=vehicle_phases, mode=ev.MODE_CHEAP, planned_w=planned_w
    )
    assert decide(inp, ChargerState(sent_a=6)) == (6, "planned")


def test_unconfigured_vehicle_phases_keep_the_existing_charger_default():
    caps = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=3, nominal_voltage_v=230)
    inp = _inp(caps=caps, mode=ev.MODE_CHEAP, planned_w=4140)
    assert decide(inp, ChargerState(sent_a=6)) == (6, "planned")


def test_single_phase_ev_measured_current_is_not_divided_by_three():
    caps = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=3, nominal_voltage_v=230)
    car = ChargerTelemetry(status=STATUS_CHARGING, power_w=1380, current_a=6)
    inp = _inp(
        caps=caps, vehicle_phases=1, mode=ev.MODE_FAST, telemetry=car,
        site_cap_w=5000, grid_w=None, safe_current_a=16,
    )
    assert decide(inp, ChargerState(sent_a=6)) == (6, "grid_stale")


def test_single_phase_ev_import_headroom_uses_one_phase():
    caps = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=3, nominal_voltage_v=230)
    car = ChargerTelemetry(status=STATUS_CHARGING, power_w=2300, current_a=10)
    inp = _inp(
        caps=caps, vehicle_phases=1, mode=ev.MODE_FAST, telemetry=car,
        site_cap_w=5000, grid_w=4300,
    )
    assert decide(inp, ChargerState(sent_a=16)) == (13, "import_limit")


def test_single_phase_ev_solar_surplus_uses_one_phase():
    caps = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=3, nominal_voltage_v=230)
    state = ChargerState(sent_a=0, surplus_since=NOW - ev.SOLAR_START_HOLD)
    inp = _inp(caps=caps, vehicle_phases=1, mode=ev.MODE_SOLAR, grid_w=-1600)
    assert decide(inp, state) == (6, "solar")


def test_guarantee_departure_adds_planned_grid_to_solar():
    state = ChargerState(sent_a=10)
    target, reason = decide(_inp(grid_w=500, planned_w=2300), state)
    assert target == 10 and reason == "guarantee_departure"


def test_a_planned_quarter_keeps_its_amps_above_the_nominal_voltage():
    """#1077: the planner books amps at the nominal voltage; read back at a
    measured 235 V the minimum fell to 5.87 A and the car was paused."""
    six = ChargerTelemetry(status=STATUS_CHARGING, power_w=1410.0, current_a=6.0)  # 235 V
    minimum = CAPS.amps_to_w(CAPS.min_current_a)
    cheap = _inp(mode=ev.MODE_CHEAP, telemetry=six, planned_w=minimum)
    assert decide(cheap, ChargerState(sent_a=6)) == (6, "planned")
    sixteen = replace(six, power_w=3760.0, current_a=16.0)
    full = replace(cheap, telemetry=sixteen, planned_w=CAPS.amps_to_w(CAPS.max_current_a))
    assert decide(full, ChargerState(sent_a=16)) == (16, "planned")
    # Solar with no surplus, past its stop hold: the departure's quarter holds the minimum.
    solar = _inp(telemetry=six, grid_w=1410.0, planned_w=minimum)
    state = ChargerState(sent_a=6, deficit_since=NOW - ev.SOLAR_STOP_HOLD - timedelta(seconds=1))
    assert decide(solar, state) == (6, "guarantee_departure")


def test_negative_price_takes_everything():
    target, reason = decide(_inp(mode=ev.MODE_SOLAR, grid_w=1000, max_surplus=True), ChargerState(sent_a=16))
    assert target == 16 and reason == "negative_price"


# ---------------------------------------------------------- priorities

def test_battery_until_hysteresis():
    state = ChargerState()
    resolve = ev.resolve_priority
    assert resolve(ev.PRIORITY_BATTERY_UNTIL, 70, 80, state) == ev.PRIORITY_BATTERY
    assert resolve(ev.PRIORITY_BATTERY_UNTIL, 80, 80, state) == ev.PRIORITY_CAR
    assert resolve(ev.PRIORITY_BATTERY_UNTIL, 78.5, 80, state) == ev.PRIORITY_CAR
    assert resolve(ev.PRIORITY_BATTERY_UNTIL, 77.9, 80, state) == ev.PRIORITY_BATTERY


def test_battery_supply_only_above_reserve_and_never_during_sale():
    state = ChargerState()
    allowed = ev.battery_supply_allowed
    assert not allowed(True, 51, 50, state, hps_active=False)  # inside hysteresis
    assert allowed(True, 53, 50, state, hps_active=False)
    assert allowed(True, 51, 50, state, hps_active=False)       # latched
    assert not allowed(True, 50, 50, state, hps_active=False)
    assert not allowed(True, 90, 50, state, hps_active=True)
    assert not allowed(False, 90, 50, state, hps_active=False)


# --------------------------------------------------------------- slots

def test_window_crossing_midnight():
    tz = timezone.utc
    mon_2330 = datetime(2026, 11, 16, 23, 30, tzinfo=tz)  # Monday
    tue_0600 = datetime(2026, 11, 17, 6, 0, tzinfo=tz)
    tue_0700 = datetime(2026, 11, 17, 7, 0, tzinfo=tz)
    assert ev.time_in_window(mon_2330, ["mon"], "23:00:00", "06:30")
    assert ev.time_in_window(tue_0600, ["mon"], "23:00", "06:30")
    assert not ev.time_in_window(tue_0700, ["mon"], "23:00", "06:30")
    assert not ev.time_in_window(tue_0600, ["tue"], "23:00", "06:30")


def test_overlapping_slots_detected():
    a = {"days": ["mon"], "start": "22:00", "end": "02:00"}
    assert ev.slots_overlap(a, {"days": ["tue"], "start": "01:00", "end": "03:00"})
    assert not ev.slots_overlap(a, {"days": ["tue"], "start": "02:00", "end": "03:00"})


# ------------------------------------------------------------- policy

def test_policy_excludes_only_the_grid_part_of_the_car():
    # Car 2300, surplus before car and battery 1000 -> exclude 1300.
    inp = _inp(telemetry=_tel(2300, STATUS_CHARGING), grid_w=1300, battery_w=0.0)
    policy = managed_policy("k", inp, ChargerState(), battery_supply=False, controlled=True)
    assert policy.exclude_from_battery_w == pytest.approx(1300)
    assert not policy.block_battery_discharge


def test_policy_battery_supply_excludes_nothing():
    inp = _inp(telemetry=_tel(2300, STATUS_CHARGING), grid_w=2300)
    policy = managed_policy("k", inp, ChargerState(), battery_supply=True, controlled=True)
    assert policy.exclude_from_battery_w == 0


def test_policy_without_battery_telemetry_excludes_all_and_blocks_discharge():
    inp = _inp(telemetry=_tel(2300, STATUS_CHARGING), battery_w=None)
    policy = managed_policy("k", inp, ChargerState(), battery_supply=False, controlled=True)
    assert policy.exclude_from_battery_w == 2300 and policy.block_battery_discharge


def test_policy_blocks_battery_charge_only_while_car_first_settles():
    state = ChargerState(settle_until=NOW + timedelta(seconds=5))
    inp = _inp(telemetry=_tel(1380, STATUS_CHARGING))
    assert managed_policy("k", inp, state, battery_supply=False, controlled=True).block_battery_charge
    assert not managed_policy("k", inp, state, battery_supply=False, controlled=False).block_battery_charge
    assert not managed_policy("k", _inp(priority=ev.PRIORITY_BATTERY, telemetry=_tel(1380, STATUS_CHARGING)),
                              state, battery_supply=False, controlled=True).block_battery_charge
    state.settle_until = NOW
    assert not managed_policy("k", inp, state, battery_supply=False, controlled=True).block_battery_charge


# ---------------------------------------------- invariants in simulation

def _simulate(house, solar, *, mode=ev.MODE_SOLAR, priority=ev.PRIORITY_CAR, absorb=2500,
              supply=False, steps=40, max_charge=2500, max_discharge=2500):
    """Idealised plant: the PD drives (grid − exclusion) to 0 every step."""
    state = ChargerState()
    battery = 0.0  # + discharge
    car = 0.0
    history = []
    for i in range(steps):
        now = NOW + timedelta(seconds=10 * i)
        grid = house + car - solar - battery
        inp = _inp(now=now, telemetry=_tel(car, STATUS_CHARGING if car else STATUS_PLUGGED),
                   mode=mode, priority=priority, grid_w=grid, battery_w=battery,
                   battery_absorb_w=absorb if priority == ev.PRIORITY_BATTERY else 0.0)
        target, _ = decide(inp, state)
        policy = managed_policy("k", inp, state, battery_supply=supply, controlled=True)
        state.sent_a = target
        car = CAPS.amps_to_w(target) if target else 0.0
        grid = house + car - solar - battery
        battery = battery + (grid - policy.exclude_from_battery_w)
        battery = max(-max_charge, min(max_discharge, battery))
        grid = house + car - solar - battery
        history.append((grid, battery, car))
    return history


def test_ev1_solar_mode_does_not_import_for_the_car_once_settled():
    for house, solar in [(400, 3000), (400, 2200), (800, 1500), (300, 6000)]:
        for grid, _battery, car in _simulate(house, solar)[-10:]:
            if car > 0:
                assert grid <= 50, (house, solar, grid)


def test_ev2_battery_never_discharges_more_than_the_house():
    for house, solar, mode in [(500, 0, ev.MODE_FAST), (900, 600, ev.MODE_SOLAR_MIN),
                               (300, 0, ev.MODE_SOLAR_MIN)]:
        for _grid, battery, _car in _simulate(house, solar, mode=mode)[5:]:
            assert battery <= max(0.0, house - solar) + 1, (house, solar, battery)


def test_ev6_battery_discharge_is_never_solar_for_the_car():
    # Night, battery covering the house: the car must not start in solar mode.
    history = _simulate(600, 0)
    assert all(car == 0 for _g, _b, car in history)
    # A battery exporting on purpose (sale, pre-discharge) makes the meter show
    # 1.5 kW of export that is not solar: the car must stay off.
    state = ChargerState()
    for i in range(30):
        target, _ = decide(_inp(grid_w=-1500, battery_w=2000,
                                now=NOW + timedelta(seconds=10 * i)), state)
        assert target == 0


def test_car_first_takes_surplus_before_the_battery():
    _grid, battery, car = _simulate(400, 3000)[-1]
    assert car >= 2300 and battery <= 0


def test_battery_first_lets_the_battery_charge_first():
    _grid, battery, car = _simulate(400, 3000, priority=ev.PRIORITY_BATTERY)[-1]
    assert car == 0 and battery == pytest.approx(-2500)


def test_battery_supply_lets_the_battery_feed_the_car():
    _grid, battery, car = _simulate(500, 0, mode=ev.MODE_FAST, supply=True)[-1]
    assert battery > 500 and car > 0


# ---------------------------------------------------------- the orders

class _Hass:
    def __init__(self):
        self.states = SimpleNamespace(get=lambda _e: None)
        self.config_entries = SimpleNamespace(
            async_update_entry=lambda entry, data: setattr(entry, "data", data))

    def async_create_task(self, coro, *_):
        return asyncio.get_running_loop().create_task(coro)


def _manager(driver, **cfg):
    entry = SimpleNamespace(data={"chargers": [{"charger_key": "k", "control_enabled": True, **cfg}]})
    controller = SimpleNamespace(schedule_control_cycle=lambda: None)
    manager = ev.EVChargingManager(_Hass(), entry, controller, {"k": driver})
    manager._clear_repair = manager._raise_repair = lambda *_: None
    return manager


async def _settle(manager):
    while manager._tasks:
        await asyncio.gather(*list(manager._tasks), return_exceptions=True)


async def test_orders_resume_then_limit_and_skip_unchanged():
    sim = SimCharger()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 8, NOW)
    await _settle(manager)
    assert sim.orders == [("resume", None), ("set_limit", 8)]
    manager._maybe_send("k", sim, CAPS, 8, NOW + timedelta(seconds=30))
    await _settle(manager)
    assert len(sim.orders) == 2


async def test_raise_waits_the_interval_but_a_reduction_does_not():
    sim = SimCharger()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 8, NOW)
    await _settle(manager)
    sent_at = manager.states["k"].sent_at
    manager._maybe_send("k", sim, CAPS, 10, sent_at + timedelta(seconds=1))
    assert not manager._tasks
    manager._maybe_send("k", sim, CAPS, 6, sent_at + timedelta(seconds=1))
    await _settle(manager)
    assert sim.orders[-1] == ("set_limit", 6)


async def test_rejection_keeps_last_accepted_and_backs_off():
    sim = SimCharger()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 8, NOW)
    await _settle(manager)
    sim.accept = False
    manager._maybe_send("k", sim, CAPS, 10, NOW + timedelta(minutes=1))
    await _settle(manager)
    state = manager.states["k"]
    assert state.sent_a == 8 and state.failures == 1 and state.retry_at is not None
    assert state.counts["rejected"] == 1


async def test_timeout_is_counted_and_never_blocks(monkeypatch):
    monkeypatch.setattr(ev, "COMMAND_TIMEOUT_S", 0.01)
    sim = SimCharger(hang=True)
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 0, NOW)
    await _settle(manager)
    state = manager.states["k"]
    assert state.counts["timeout"] == 1 and not state.in_flight and state.sent_a is None


async def test_repair_after_repeated_failures():
    sim = SimCharger(accept=False)
    manager = _manager(sim)
    raised = []
    manager._raise_repair = raised.append
    for i in range(ev.REPAIR_AFTER_FAILURES):
        manager.states["k"].retry_at = None
        manager._maybe_send("k", sim, CAPS, 8, NOW + timedelta(minutes=i))
        await _settle(manager)
    assert raised == ["k"]


def _zaptec_like(switch_state: str, power: str):
    """An entity charger whose switch reads off unless charging and whose
    backend rejects a stop with nothing to stop (Zaptec)."""
    from custom_components.omnibattery.chargers.entity_driver import EntityChargerDriver

    calls = []

    async def call(domain, service, data, blocking=True):
        calls.append((domain, service))
        if service == "turn_off" and power == "0":
            raise RuntimeError("Stop/pausing charging failed")

    now = dt_util.utcnow()
    states = {
        "switch.s": SimpleNamespace(state=switch_state, attributes={}),
        "sensor.p": SimpleNamespace(state=power, attributes={"unit_of_measurement": "W"},
                                    last_reported=now, last_updated=now),
        "number.i": SimpleNamespace(state="6", attributes={"min": 6, "step": 1}),
    }
    hass = SimpleNamespace(services=SimpleNamespace(async_call=call),
                           states=SimpleNamespace(get=states.get))
    cfg = {"current_entity": "number.i", "power_sensor": "sensor.p", "switch_entity": "switch.s"}
    return EntityChargerDriver(hass, cfg), calls


async def test_a_pause_renewal_on_a_switch_already_off_is_not_a_failure():
    """A full car on Zaptec: the switch already reads off, so a pause (and its
    renewal every 10 min) sends nothing instead of a stop the cloud rejects,
    which counted toward the Repair."""
    driver, calls = _zaptec_like("off", "0")
    manager = _manager(driver)
    raised = []
    manager._raise_repair = raised.append
    for i in range(ev.REPAIR_AFTER_FAILURES + 1):
        manager.states["k"].retry_at = None
        manager._maybe_send("k", driver, CAPS, 0, NOW + ev.RENEW_EVERY * i)
        await _settle(manager)
    state = manager.states["k"]
    assert calls == [] and state.failures == 0 and raised == [] and state.sent_a == 0


async def test_a_switch_off_while_the_car_draws_still_gets_the_stop():
    """The drift re-assert stays a real turn_off when the car draws anyway."""
    driver, calls = _zaptec_like("off", "1500")
    manager = _manager(driver)
    manager._maybe_send("k", driver, CAPS, 0, NOW)
    await _settle(manager)
    assert calls == [("switch", "turn_off")]


async def test_a_pause_switch_is_driven_the_other_way_round():
    """V2C: its only switch is "Pause session", on while paused."""
    driver, calls = _zaptec_like("off", "1500")
    driver._cfg["switch_inverted"] = True
    assert (await driver.pause()).accepted and (await driver.resume()).accepted
    assert calls == [("switch", "turn_on"), ("switch", "turn_off")]
    # Already paused and nothing drawn: no order, as with an ordinary switch that reads off.
    driver, calls = _zaptec_like("on", "0")
    driver._cfg["switch_inverted"] = True
    assert (await driver.pause()).accepted and calls == []


async def test_a_running_car_is_held_paused_before_it_resumes():
    """#1077: after a pause of a running order the car waits RESUME_HOLD
    before the next resume, in every mode; a pause is never delayed."""
    sim = SimCharger()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 8, NOW)
    await _settle(manager)
    paused = NOW + timedelta(minutes=1)
    manager._maybe_send("k", sim, CAPS, 0, paused)        # a reduction: at once
    await _settle(manager)
    state = manager.states["k"]
    assert sim.orders[-1] == ("pause", None) and state.paused_at == paused
    fast = _inp(mode=ev.MODE_FAST, telemetry=_tel(), now=paused + timedelta(seconds=30))
    assert decide(fast, state) == (0.0, "resume_hold")
    assert decide(replace(fast, now=paused + ev.RESUME_HOLD), state)[0] >= 6
    # A renewal of the pause does not restart the hold.
    manager._maybe_send("k", sim, CAPS, 0, paused + ev.RENEW_EVERY)
    await _settle(manager)
    assert state.paused_at == paused


def test_a_car_never_driven_is_not_held():
    """No hold after a restart or a pause of a car that was not charging."""
    state = ChargerState(sent_a=0, sent_at=NOW)
    assert decide(_inp(mode=ev.MODE_FAST, telemetry=_tel()), state)[0] >= 6


class _Wallbox:
    """A wallbox behind HA entities, its real state kept apart from its
    readings: the test publishes those, so one can trail the charger.
    ``zaptec``: the cloud rejects a stop with nothing charging and a resume
    while charging. ``reflects``: the number reads an accepted limit at once."""

    _ENTITY = {"power": "sensor.p", "limit": "number.i", "switch": "switch.s"}

    def __init__(self, *, switch=True, number_min=6, zaptec=False):
        from custom_components.omnibattery.chargers.entity_driver import EntityChargerDriver

        self.zaptec, self.charging, self.reflects, self.at = zaptec, False, True, NOW
        self.calls, self.rejected, self.states = [], [], {}
        self.refuse_starts = 0                           # the next starts it rejects
        self._attrs = {"power": {"unit_of_measurement": "W"},
                       "limit": {"min": number_min, "step": 1}, "switch": {}}
        cfg = {"current_entity": "number.i", "power_sensor": "sensor.p"}
        if switch:
            cfg["switch_entity"] = "switch.s"
        hass = SimpleNamespace(services=SimpleNamespace(async_call=self._call),
                               states=SimpleNamespace(get=self.states.get))
        self.driver = EntityChargerDriver(hass, cfg)
        self.reads(power=0, limit=number_min, switch="off")

    def reads(self, **readings):
        """The integration publishes readings, stamped on the cycle clock."""
        for name, value in readings.items():
            self.states[self._ENTITY[name]] = SimpleNamespace(
                state=str(value), attributes=self._attrs[name],
                last_reported=self.at, last_updated=self.at, last_changed=self.at)

    async def _call(self, domain, service, data, blocking=True):
        order = (service, data.get("value"))
        self.calls.append(order)
        if self.zaptec and service == ("turn_on" if self.charging else "turn_off"):
            self.rejected.append(order)
            raise RuntimeError(f"{service} rejected")
        if service == "turn_on" and self.refuse_starts:
            self.refuse_starts -= 1
            self.rejected.append(order)
            raise RuntimeError("turn_on rejected")
        if domain == "switch":
            self.charging = service == "turn_on"
            self.reads(switch=service.removeprefix("turn_"))
        elif self.reflects:
            self.reads(limit=data["value"])


async def _cycle(manager, box, second, **readings):
    """One control cycle ``second`` s after NOW, on the readings in by then."""
    box.at = NOW + timedelta(seconds=second)
    box.reads(**readings)
    manager.prepare_cycle(box.at)
    await _settle(manager)


def _in_control(monkeypatch, box, limit_a=6):
    """A manager in control of ``box``, in Fast. One clock for the cycles, the
    readings and the driver, so a fix may time either."""
    monkeypatch.setattr(dt_util, "utcnow", lambda: box.at)
    manager = _manager(box.driver, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR, limit_a=limit_a)
    for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_system_soc", 50.0)):
        monkeypatch.setattr(manager, name, lambda v=value: v)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    return manager


async def _charging(monkeypatch, *, limit_a=6, **wallbox):
    """A wallbox charging at ``limit_a`` under a manager in control."""
    box = _Wallbox(**wallbox)
    manager = _in_control(monkeypatch, box, limit_a)
    await _cycle(manager, box, -40)                      # hand-over
    await _cycle(manager, box, -30)                      # start
    for second in range(-20, 0):                         # steady: no more orders
        await _cycle(manager, box, second, power=CAPS.amps_to_w(limit_a) + 1)
    switch = [("turn_on", None)] if "switch_entity" in box.driver._cfg else []
    assert box.calls == switch + [("set_value", limit_a)]
    box.calls.clear()
    return box, manager


async def test_a_power_reading_that_trails_an_accepted_stop_gets_no_second_stop(monkeypatch):
    """#1077, Zaptec at the end of a planned block: the stop is accepted and
    the switch reads off, but the power is re-read 7 and 15 s after an order.
    The check at latency_s (10 s) saw the 1381 W of the 7 s reading, took the
    pause for one that did not hold and sent a second stop, which Zaptec
    rejects with nothing left to stop ("Stop/pausing charging failed")."""
    box, manager = await _charging(monkeypatch, zaptec=True)
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_OFF
    late = {7: 1381, 15: 0}
    for second in range(91):
        await _cycle(manager, box, second, **({"power": late[second]} if second in late else {}))
    assert box.calls == [("turn_off", None)], f"rejected by the charger: {box.rejected}"


async def test_a_late_power_reading_does_not_shorten_the_resume_hold(monkeypatch):
    """Same pause: the late reading made the manager forget its 0 A, and the
    60 s a paused car waits (#1077) hang on it. The next block resumed the car
    20 s after the stop."""
    box, manager = await _charging(monkeypatch, zaptec=True)
    cfg = manager.entry.data["chargers"][0]
    cfg["mode"] = ev.MODE_OFF
    late, resumed = {7: 1381, 15: 0}, None
    for second in range(91):
        if second == 12:
            cfg["mode"] = ev.MODE_FAST                   # the next block starts
        await _cycle(manager, box, second, **({"power": late[second]} if second in late else {}))
        if resumed is None and ("turn_on", None) in box.calls:
            resumed = second
    assert resumed is not None and resumed >= ev.RESUME_HOLD.total_seconds(), resumed


async def test_a_limit_reading_that_trails_the_order_gets_no_resume_while_charging(monkeypatch):
    """#1077, Zaptec: "limit moved to 14 A (sent 6 A)". The number still read
    the old limit at latency_s; the manager forgot its order and sent it again
    behind a resume, which Zaptec rejects on a car that is charging
    ("Resuming charging failed")."""
    box, manager = await _charging(monkeypatch, limit_a=8, zaptec=True)
    box.reflects = False                                 # the number reads 8 until re-read
    manager.entry.data["chargers"][0]["limit_a"] = 6
    for second in range(91):
        await _cycle(manager, box, second, **({"limit": 6} if second == 15 else {}))
    assert ("turn_on", None) not in box.calls, f"rejected by the charger: {box.rejected}"


async def test_a_car_already_charging_when_control_starts_gets_no_resume(monkeypatch):
    """The same resume by another door: control switched on, or HA restarted,
    with the car charging. Our limit still goes out."""
    box = _Wallbox(zaptec=True)
    box.charging = True
    box.reads(power=1381, switch="on")
    manager = _in_control(monkeypatch, box)
    for second in range(40):
        await _cycle(manager, box, second)
    assert ("set_value", 6) in box.calls
    assert ("turn_on", None) not in box.calls, f"rejected by the charger: {box.rejected}"


async def test_a_pause_of_ours_gets_its_resume_while_the_readings_still_trail(monkeypatch):
    """The other side of the skipped resume: the switch and the power can trail
    a stop as much as each other. A resume skipped on those readings would
    leave the car paused, and nothing sends it again."""
    box = _Wallbox(zaptec=True)
    box.charging = True
    box.reads(power=1381, switch="on")
    manager = _in_control(monkeypatch, box)
    cfg = manager.entry.data["chargers"][0]
    cfg["mode"] = ev.MODE_OFF
    await _cycle(manager, box, 0)                        # hand-over
    await _cycle(manager, box, 1)                        # our pause, the first order
    assert box.calls == [("turn_off", None)] and not box.charging
    cfg["mode"] = ev.MODE_FAST
    for second in range(2, 10):
        await _cycle(manager, box, second, switch="on")  # not re-read yet
    assert ("turn_on", None) in box.calls and box.charging


async def test_a_pause_forgotten_on_a_stuck_reading_still_gets_its_resume(monkeypatch):
    """Same risk after the drift check forgot our pause: the stop held, the
    power sensor never said so, and the next block must still resume the car."""
    box, manager = await _charging(monkeypatch, zaptec=True)
    cfg = manager.entry.data["chargers"][0]
    cfg["mode"] = ev.MODE_OFF
    for second in range(121):
        if second == 45:
            cfg["mode"] = ev.MODE_FAST                   # the next block starts
        await _cycle(manager, box, second)               # the power is never re-read
    assert box.charging, box.calls


async def test_a_start_the_charger_refused_once_is_repeated(monkeypatch):
    """D#1136, Zaptec: the start is refused but its limit accepted, so the order
    looked done and the car stayed stopped for good."""
    box = _Wallbox(zaptec=True)
    box.refuse_starts = 1
    manager = _in_control(monkeypatch, box)
    for second in range(0, 1500, 5):
        await _cycle(manager, box, second, **({"power": 1381} if box.charging else {}))
        if second == 300:
            assert not box.charging and box.calls.count(("turn_on", None)) == 1
    assert box.charging and box.calls.count(("turn_on", None)) == 2
    assert manager.states["k"].failures == 0


async def test_a_start_is_not_repeated_while_the_switch_is_unavailable(monkeypatch):
    """A Zaptec waiting for authorisation, or a car that ended its session: the
    switch is unavailable and Home Assistant skips the order."""
    box = _Wallbox()
    box.reads(switch="unavailable")
    manager = _in_control(monkeypatch, box)
    calls = []

    async def skipped(domain, service, data, blocking=True):
        calls.append(service)

    box.driver.hass.services.async_call = skipped
    for second in range(0, 1500, 5):
        await _cycle(manager, box, second)
    assert calls.count("turn_on") == 1


class _AuthWallbox(_Wallbox):
    """A Zaptec that asks for authorisation (D#1136). A start on a session not
    authorised only takes it to "waiting", where its switch is unavailable and
    Home Assistant skips every order; once authorised the car starts by itself."""

    _ENTITY = {**_Wallbox._ENTITY, "authorized": "binary_sensor.a", "status": "sensor.m"}

    def __init__(self):
        from custom_components.omnibattery.chargers.brands import BRANDS, InstalledBrand

        super().__init__(zaptec=True)
        self._attrs.update(authorized={}, status={})
        self.driver._cfg["status_sensor"] = "sensor.m"
        self.driver._brand = InstalledBrand(BRANDS["zaptec"], "binary_sensor.a")
        self.plug_in()

    def plug_in(self):
        """A car arrives: the charger is still held by the last session's stop."""
        self.charging = False
        self.reads(authorized="off", status="connected_finished", switch="off", power=0)

    def unplug(self):
        self.charging = False
        self.reads(authorized="off", status="disconnected", switch="unavailable", power=0)

    def authorise(self):
        self.charging = True
        self.reads(authorized="on", status="connected_charging", switch="on", power=1381)

    async def _call(self, domain, service, data, blocking=True):
        if domain == "switch" and self.states["switch.s"].state == "unavailable":
            return                                       # Home Assistant skips the order
        waiting = service == "turn_on" and self.states["binary_sensor.a"].state == "off"
        if waiting and not self.refuse_starts:
            self.calls.append((service, None))
            self.reads(status="connected_requesting", switch="unavailable")
            return
        await super()._call(domain, service, data, blocking)
        if service == "turn_off":
            self.reads(status="connected_finished", power=0)


async def test_a_stop_left_by_the_last_session_is_lifted_until_the_car_is_authorised(monkeypatch):
    """D#1136, a Zaptec that asks for authorisation: the stop of the last
    session outlives it, and a stopped charger offers no authorisation. The
    car could not be authorised, so it never charged."""
    box = _AuthWallbox()
    manager = _in_control(monkeypatch, box)
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_OFF   # not its hour yet
    for second in range(0, 1500, 5):                          # past two renewals of the pause
        await _cycle(manager, box, second)
    assert box.calls == [("turn_on", None)]                   # lifted once, then left waiting
    box.authorise()                                           # the car starts by itself
    for second in range(1500, 3000, 5):
        await _cycle(manager, box, second)
    # Stopped until its hour; an authorised session keeps its stop.
    assert box.calls == [("turn_on", None), ("turn_off", None)] and not box.charging
    assert manager.states["k"].failures == 0


async def test_the_stop_is_lifted_again_for_the_next_session(monkeypatch):
    box = _AuthWallbox()
    manager = _in_control(monkeypatch, box)
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_OFF
    for second in range(0, 90, 5):
        if second == 30:
            box.unplug()                                 # left without being authorised
        if second == 60:
            box.plug_in()
        await _cycle(manager, box, second)
    assert box.calls == [("turn_on", None)] * 2


async def test_a_lift_the_charger_refuses_is_sent_again(monkeypatch):
    box = _AuthWallbox()
    box.refuse_starts = 1
    manager = _in_control(monkeypatch, box)
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_OFF
    for second in range(0, 120, 5):
        await _cycle(manager, box, second)
    assert box.calls == [("turn_on", None)] * 2
    assert box.states["sensor.m"].state == "connected_requesting"


@pytest.mark.parametrize("authorized,switch,blocks", [
    ("off", "off", True),            # stopped, and the session still waits to be authorised
    ("on", "off", False),            # authorised: the stop is ours to keep
    ("unknown", "off", False),       # a charger that asks for no authorisation
    ("off", "unavailable", False),   # already waiting: nothing holds it
])
def test_only_a_stopped_session_not_authorised_has_its_stop_lifted(authorized, switch, blocks):
    box = _AuthWallbox()
    box.reads(authorized=authorized, switch=switch)
    assert box.driver.stop_blocks_authorization() is blocks


def test_a_charger_of_an_integration_not_in_the_registry_keeps_its_stop():
    assert _Wallbox().driver.stop_blocks_authorization() is False


@pytest.mark.parametrize("inverted,reads,stopped", [
    (False, "off", True), (False, "on", False), (False, "unavailable", False),
    (True, "on", True), (True, "off", False),
])
def test_stopped_follows_the_switch_and_its_direction(inverted, reads, stopped):
    box = _Wallbox()
    box.driver._cfg["switch_inverted"] = inverted
    box.reads(switch=reads)
    assert box.driver.stopped() is stopped


def test_a_charger_without_a_switch_never_reads_stopped():
    assert _Wallbox(switch=False).driver.stopped() is False


async def _ignored_pause(monkeypatch, switch_reads=None, *, silent=False, **wallbox):
    """A pause the car ignores: it still draws a minute later. No late reading
    explains that, whether the power is read every second or, ``silent``, a
    steady draw publishes nothing after the reading from before the stop."""
    box, manager = await _charging(monkeypatch, **wallbox)
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_OFF
    stuck = {} if silent else {"power": 1381}
    stuck.update({"switch": switch_reads} if switch_reads else {})
    await _cycle(manager, box, 0)
    for second in range(1, 61):
        await _cycle(manager, box, second, **stuck)
    return box


@pytest.mark.parametrize("wallbox,switch_reads,pause", [
    ({}, "off", ("turn_off", None)),                     # reads off, draws anyway
    ({}, "on", ("turn_off", None)),                      # the stop did not take
    ({"silent": True}, None, ("turn_off", None)),        # a sensor that publishes on change
    ({"switch": False, "number_min": 0}, None, ("set_value", 0)),  # no switch: 0 A is the pause
])
async def test_a_pause_the_car_ignores_is_sent_again(monkeypatch, wallbox, switch_reads, pause):
    """The safety net a fix for the late readings must keep (#1077), on every
    path an entity charger pauses by."""
    box = await _ignored_pause(monkeypatch, switch_reads, **wallbox)
    assert box.calls.count(pause) >= 2, box.calls


async def test_a_pause_the_car_ignores_is_logged_in_watts(monkeypatch, caplog):
    """#1077: the warning printed the car's watts as "1381 A"."""
    await _ignored_pause(monkeypatch, "off")
    assert "1381 A" not in caplog.text


async def test_monitor_only_never_sends(monkeypatch):
    sim = SimCharger()
    manager = _manager(sim, control_enabled=False, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR)
    monkeypatch.setattr(manager, "_grid_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_battery_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_system_soc", lambda: 50.0)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    manager.prepare_cycle(NOW)
    await _settle(manager)
    assert sim.orders == []
    assert manager.status("k")["target_a"] == 8  # what it would have sent
    assert "k" in manager.policies


# --------------------------------------------------------------- §9 faults

def test_stale_meter_drops_to_the_safe_current():
    state = ChargerState(sent_a=16)
    inp = _inp(mode=ev.MODE_FAST, site_cap_w=5000, grid_w=None,
               telemetry=_tel(3680, STATUS_CHARGING), safe_current_a=8)
    assert decide(inp, state) == (8, "grid_stale")


def test_drift_is_reasserted_only_after_settling():
    sim = SimCharger()
    manager = _manager(sim)
    state = manager.states["k"]
    state.sent_a, state.sent_at = 10, NOW
    moved = ChargerTelemetry(status=STATUS_CHARGING, power_w=3680, limit_a=16)
    manager._check_drift("k", moved, CAPS, NOW + timedelta(seconds=1))
    assert state.sent_a == 10  # still settling
    manager._check_drift("k", moved, CAPS, NOW + timedelta(seconds=CAPS.latency_s))
    assert state.sent_a is None and state.counts["drift"] == 1


class _FlakyLink(SimCharger):
    online = True

    def telemetry(self):
        if self.online:
            return ChargerTelemetry(status=STATUS_CHARGING, power_w=3680.0)
        return ChargerTelemetry(status=STATUS_UNAVAILABLE)


async def test_lost_link_keeps_the_car_in_the_pd_until_settled(monkeypatch):
    sim = _FlakyLink()
    manager = _manager(sim, control_enabled=False, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR)
    monkeypatch.setattr(manager, "_grid_w", lambda: 3680.0)
    monkeypatch.setattr(manager, "_battery_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_system_soc", lambda: 50.0)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    manager.prepare_cycle(NOW)
    sim.online = False
    manager.prepare_cycle(NOW + timedelta(seconds=1))
    assert manager.policies["k"].measured_power_w == 3680  # held
    manager.prepare_cycle(NOW + timedelta(seconds=1 + CAPS.latency_s))
    assert manager.policies["k"].measured_power_w == 0


async def test_any_backend_error_is_a_counted_rejection():
    class Broken(SimCharger):
        async def set_limit(self, current_a):
            raise RuntimeError("CallError: NotSupported")

    sim = Broken()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 8, NOW)
    await _settle(manager)
    state = manager.states["k"]
    assert state.counts["error"] == 1 and state.failures == 1 and state.retry_at is not None
    assert not state.in_flight


async def test_running_limit_is_renewed():
    sim = SimCharger()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 8, NOW)
    await _settle(manager)
    manager._maybe_send("k", sim, CAPS, 8, NOW + timedelta(minutes=5))
    assert not manager._tasks
    manager._maybe_send("k", sim, CAPS, 8, NOW + ev.RENEW_EVERY)
    await _settle(manager)
    assert sim.orders[-1] == ("set_limit", 8)


async def test_switching_control_off_gives_the_charger_back(monkeypatch):
    sim = SimCharger()
    manager = _manager(sim, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR)
    for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_system_soc", 50.0)):
        monkeypatch.setattr(manager, name, lambda v=value: v)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    manager.prepare_cycle(NOW)                      # hand-over: take control
    await _settle(manager)
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    await _settle(manager)
    assert sim.orders[-1] == ("set_limit", 8)
    manager.entry.data["chargers"][0]["control_enabled"] = False
    manager.prepare_cycle(NOW + timedelta(seconds=20))
    await _settle(manager)
    assert sim.orders[-2:] == [("resume", None), ("set_limit", None)]  # no cap left
    assert manager.states["k"].sent_a is None


async def test_fast_stops_at_the_energy_target_and_zero_means_no_target(monkeypatch):
    sim = SimCharger()
    done = [4.0]
    plain = sim.telemetry
    sim.telemetry = lambda: replace(plain(), session_energy_kwh=done[0])
    manager = _manager(sim, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR, target_kwh=5)
    for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_system_soc", 50.0)):
        monkeypatch.setattr(manager, name, lambda v=value: v)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    for step in range(3):
        manager.prepare_cycle(NOW + timedelta(seconds=20 * step))
        await _settle(manager)
    assert sim.power_w > 0 and manager.states["k"].reason != "target_reached"
    done[0] = 5.0
    manager.prepare_cycle(NOW + timedelta(seconds=61))
    await _settle(manager)
    assert sim.power_w == 0 and manager.states["k"].reason == "target_reached"
    manager.entry.data["chargers"][0]["target_kwh"] = 0   # no target: until the car is full
    manager.prepare_cycle(NOW + timedelta(seconds=80))     # but just paused: it waits (#1077)
    await _settle(manager)
    assert sim.power_w == 0 and manager.states["k"].reason == "resume_hold"
    manager.prepare_cycle(NOW + timedelta(seconds=61) + ev.RESUME_HOLD)
    await _settle(manager)
    assert sim.power_w > 0 and manager.states["k"].reason == "fast"
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_CHEAP  # nothing to plan, and it says so
    manager.prepare_cycle(NOW + timedelta(seconds=140))
    await _settle(manager)
    assert sim.power_w == 0 and manager.states["k"].reason == "no_target"


async def test_the_user_limit_cuts_a_running_charge_at_once(monkeypatch):
    sim = SimCharger()
    manager = _manager(sim, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR)
    for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_system_soc", 50.0)):
        monkeypatch.setattr(manager, name, lambda v=value: v)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    for step in range(8):                           # take control, then ramp to the top
        manager.prepare_cycle(NOW + timedelta(seconds=20 * step))
        await _settle(manager)
    assert sim.limit_a == 16
    manager.entry.data["chargers"][0]["limit_a"] = 10
    manager.prepare_cycle(NOW + timedelta(seconds=141))  # a second later: a cut does not wait
    await _settle(manager)
    assert sim.limit_a == 10 and manager.states["k"].reason == "limit"


async def test_a_charger_outside_the_grid_meter_is_added_to_it_not_taken_out(monkeypatch):
    # The meter clamp sits after the charger: it reads the house alone.
    sim = SimCharger()
    sim.limit_a, sim.paused = 16, False             # 3680 W
    manager = _manager(sim, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR, outside_grid_meter=True)
    manager.controller.max_contracted_power = 3300
    # Already charging at 16 A: no plug-in and no ramp in the way.
    manager._telemetry["k"], manager.states["k"].sent_a = sim.telemetry(), 16
    readings = {"_grid_w": 1000.0, "_battery_w": 0.0, "_battery_ac_w": 0.0, "_system_soc": 50.0}
    for name in readings:
        monkeypatch.setattr(manager, name, lambda n=name: readings[n])
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    manager.prepare_cycle(NOW)
    await _settle(manager)
    # 1 kW of house under a 3.3 kW cap leaves the car 10 A; taken out of the
    # reading it would have looked like 26 A of room.
    assert (manager.states["k"].target_a, manager.states["k"].reason) == (10, "import_limit")
    # All of the car is grid: the PD keeps the house's reading (+3680 -3680),
    # the home sensor has nothing of it, capacity protection sees the import.
    policy = manager.policies["k"]
    assert (policy.measured_power_w, policy.exclude_from_battery_w, policy.unseen_w) == (0, 3680, 3680)
    assert not policy.block_battery_discharge

    # Solar: 3 kW of surplus going into the battery, the car starting at 6 A.
    # The PD gets the car added, so the battery leaves it that sun.
    manager.entry.data["chargers"][0]["mode"] = ev.MODE_SOLAR
    sim.limit_a = 6
    readings.update(_grid_w=0.0, _battery_w=-3000.0, _battery_ac_w=-3000.0)
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    await _settle(manager)
    policy = manager.policies["k"]
    assert (policy.exclude_from_battery_w, policy.unseen_w) == (0, 1380)
    assert manager.states["k"].budget_w == 2900     # what the battery takes, less the margin


def _simulate_real(house, solar, *, mode=ev.MODE_SOLAR, step_s=2, battery_lag=2,
                   car_lag=4, noise=100.0, gain=0.6, minutes=6, seed=1, caps=CAPS):
    """Like _simulate on a realistic clock: a 2 s cycle, the battery reading
    4 s old, the car following an order 8 s later, ±noise W on the meter and a
    PD closing ``gain`` of its error per cycle. Orders obey the manager's
    interval and settle window, as _maybe_send/_send do."""
    import random

    rng = random.Random(seed)
    state = ChargerState()
    battery, car = 0.0, 0.0
    seen_battery = [0.0] * (battery_lag + 1)
    car_queue = [0.0] * car_lag
    history = []
    for i in range(int(minutes * 60 / step_s)):
        now = NOW + timedelta(seconds=step_s * i)
        grid = house + car - solar - battery
        meter = grid + rng.uniform(-noise, noise)
        inp = _inp(now=now, telemetry=_tel(car, STATUS_CHARGING if car else STATUS_PLUGGED),
                   mode=mode, grid_w=meter, battery_w=seen_battery[0], caps=caps)
        target, _ = decide(inp, state)
        policy = managed_policy("k", inp, state, battery_supply=False, controlled=True)
        reduction = state.sent_a is not None and target < state.sent_a
        if target != state.sent_a and (
            reduction or state.sent_at is None or now - state.sent_at >= ev.MIN_COMMAND_INTERVAL
        ):
            if state.sent_a is None or target > state.sent_a:
                state.settle_until = now + timedelta(
                    seconds=caps.latency_s + ev.BATTERY_TELEMETRY_LAG_S)
            state.sent_a, state.sent_at = target, now
        car_queue.append(caps.amps_to_w(state.sent_a) if state.sent_a else 0.0)
        car = car_queue.pop(0)
        grid = house + car - solar - battery
        battery += gain * (grid + rng.uniform(-noise, noise) - policy.exclude_from_battery_w)
        battery = max(-2500.0, min(2500.0, battery))
        seen_battery = seen_battery[1:] + [battery]
        history.append((house + car - solar - battery, battery, state.sent_a or 0.0))
    return history


CAPS3 = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=3, nominal_voltage_v=230)


@pytest.mark.parametrize("caps,house,solar", [
    (CAPS, 400, 3000), (CAPS, 400, 2200), (CAPS, 800, 1800), (CAPS, 300, 5000),
    (CAPS, 600, 2600), (CAPS, 200, 1900),
    (CAPS3, 400, 7000), (CAPS3, 400, 6000), (CAPS3, 300, 9000), (CAPS3, 500, 5200),
])
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_lag_and_noise_do_not_make_car_and_battery_hunt(caps, house, solar, seed):
    tail = _simulate_real(house, solar, seed=seed, caps=caps)[-60:]  # last two minutes
    amps = [a for _g, _b, a in tail]
    assert max(amps) - min(amps) <= 3, amps
    assert sum(1 for x, y in zip(amps, amps[1:]) if x != y) <= 12, amps  # orders, not chatter
    assert all((x == 0) == (y == 0) for x, y in zip(amps, amps[1:]))     # no start/stop
    assert sum(g for g, _b, _a in tail) / len(tail) <= 100                # EV-1 on average


def test_lag_and_noise_never_feed_the_car_from_the_battery():
    for house, solar in [(500, 0), (900, 600)]:
        batteries = [b for _g, b, _a in _simulate_real(house, solar, mode=ev.MODE_FAST)[10:]]
        # EV-2 beyond the car's latency: a one-cycle blip when the car steps
        # up is allowed, a 10-second average above the house is not.
        for i in range(len(batteries) - 5):
            assert sum(batteries[i:i + 5]) / 5 <= max(0.0, house - solar) + 150


def test_no_new_raise_until_the_last_one_settled():
    state = ChargerState(sent_a=8, settle_until=NOW + timedelta(seconds=5))
    assert decide(_inp(mode=ev.MODE_FAST), state) == (8, "settling")
    state.settle_until = NOW
    assert decide(_inp(mode=ev.MODE_FAST), state)[0] == 10


def test_unknown_car_power_freezes_raises_and_blocks_battery_discharge():
    unknown = ChargerTelemetry(status=STATUS_CHARGING, power_w=None)
    state = ChargerState(sent_a=10)
    assert decide(_inp(mode=ev.MODE_FAST, telemetry=unknown), state) == (10, "telemetry_incomplete")
    policy = managed_policy("k", _inp(telemetry=unknown), state, battery_supply=False, controlled=True)
    assert policy.block_battery_discharge  # EV-2: the car may be the load


@pytest.mark.parametrize("raw,status,confirmed", [
    ("Disconnected", "idle", True), ("available", "idle", True), ("off", "idle", True),
    ("no_ev_connected", "idle", True),  # Peblar
    ("Paused", "plugged", True), ("Waiting for car demand", "plugged", True),
    ("awaiting_start", "plugged", True), ("connected_finished", "plugged", True),
    ("SuspendedEV", "plugged", True), ("completed", "plugged", True),
    ("error_overcurrent", "fault", True), ("Faulted", "fault", True),
    ("something new", "plugged", False),  # unknown: keep controlling, claim nothing
])
def test_wallbox_status_vocabulary(raw, status, confirmed):
    from custom_components.omnibattery.chargers.entity_driver import normalize_status

    assert normalize_status(raw, 0.0) == (status, confirmed)


@pytest.mark.parametrize("caps", [CAPS, CAPS3])
def test_solar_holds_only_while_the_sun_covers_the_car(caps):
    """Hysteresis in watts: hold the current while solar (without margin)
    covers the car's draw; reduce as soon as it would import."""
    car_w = caps.amps_to_w(10)
    state = ChargerState(sent_a=10)
    # surplus = car − battery − grid − margin; grid = −export.
    covered = _inp(caps=caps, telemetry=_tel(car_w, STATUS_CHARGING), grid_w=-50)
    assert decide(covered, state)[0] == 10
    importing = _inp(caps=caps, telemetry=_tel(car_w, STATUS_CHARGING), grid_w=+60)
    assert decide(importing, ChargerState(sent_a=10))[0] < 10


def test_quiet_power_sensor_at_zero_is_known(monkeypatch):
    """A plugged car idle for 10 min on a publish-on-change sensor: 0 W is
    known, so the battery may discharge and Solar may start."""
    from datetime import timedelta as td

    from homeassistant.util import dt as dt_util

    from custom_components.omnibattery.chargers.entity_driver import EntityChargerDriver

    old = dt_util.utcnow() - td(minutes=10)
    states = {
        "sensor.p": SimpleNamespace(state="0", attributes={"unit_of_measurement": "W"},
                                    last_reported=old, last_updated=old),
        "sensor.s": SimpleNamespace(state="Waiting for car demand", attributes={}),
        "number.i": SimpleNamespace(state="6", attributes={"min": 0, "step": 1}),
    }
    hass = SimpleNamespace(states=SimpleNamespace(get=states.get))
    cfg = {"current_entity": "number.i", "power_sensor": "sensor.p", "status_sensor": "sensor.s"}
    tel = EntityChargerDriver(hass, cfg).telemetry()
    assert tel.power_w == 0.0 and tel.plugged
    policy = managed_policy("k", _inp(telemetry=tel), ChargerState(), battery_supply=False, controlled=True)
    assert not policy.block_battery_discharge
    state = ChargerState()
    decide(_inp(telemetry=tel, grid_w=-3000), state)
    assert decide(_inp(telemetry=tel, grid_w=-3000, now=NOW + ev.SOLAR_START_HOLD), state)[0] >= 6
    # The same quiet sensor while the wallbox says "Charging" is unknown.
    states["sensor.s"] = SimpleNamespace(state="Charging", attributes={})
    assert EntityChargerDriver(hass, cfg).telemetry().power_w is None


async def test_offline_charger_gets_no_orders(monkeypatch):
    class Offline(SimCharger):
        def telemetry(self):
            return ChargerTelemetry(status=STATUS_UNAVAILABLE)

    sim = Offline()
    manager = _manager(sim, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR)
    for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_system_soc", 50.0)):
        monkeypatch.setattr(manager, name, lambda v=value: v)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    manager.states["k"].controlled = True
    manager.states["k"].sent_a = 10
    manager.prepare_cycle(NOW)
    await _settle(manager)
    assert sim.orders == [] and manager.states["k"].sent_a == 10


def test_measured_car_energy_feeds_the_daily_chart():
    recorded = []
    manager = _manager(SimCharger())
    manager.controller._daily_operation_timeline = SimpleNamespace(
        record_ev_energy=lambda at, kwh: recorded.append(kwh))
    tel = ChargerTelemetry(status=STATUS_CHARGING, power_w=3600.0)
    manager._record_energy("k", tel, NOW)                          # first sample: no span
    manager._record_energy("k", tel, NOW + timedelta(seconds=10))
    manager._record_energy("k", tel, NOW + timedelta(minutes=30))  # gap capped at 60 s
    assert recorded == [pytest.approx(0.01), pytest.approx(0.06)]
    manager._record_energy("k", ChargerTelemetry(status=STATUS_CHARGING, power_w=None),
                           NOW + timedelta(minutes=31))
    assert len(recorded) == 2                                      # unknown power: nothing


async def test_pauses_are_renewed_and_a_drawing_pause_is_reasserted():
    sim = SimCharger()
    manager = _manager(sim)
    manager._maybe_send("k", sim, CAPS, 0, NOW)
    await _settle(manager)
    manager._maybe_send("k", sim, CAPS, 0, NOW + ev.RENEW_EVERY)
    await _settle(manager)
    assert [o for o, _ in sim.orders] == ["pause", "pause"]   # the 0 A profile does not lapse
    state = manager.states["k"]
    drawing = ChargerTelemetry(status=STATUS_CHARGING, power_w=1380.0)
    manager._check_drift("k", drawing, CAPS, state.sent_at + timedelta(seconds=CAPS.latency_s))
    assert state.sent_a is None and state.counts["drift"] == 1


def test_the_car_gives_way_before_the_battery_shaves_or_grid_charges():
    """§6.2: the import room is the meter without the batteries. A battery
    shaving the peak (discharge +) or charging from the grid at the cap
    (charge −) must not leave the car its current."""
    car = _tel(3680, STATUS_CHARGING)  # 16 A
    # House 4 kW + car 3.7 kW, cap 6 kW, battery shaving 1.7 kW: meter at the cap.
    shaving = _inp(mode=ev.MODE_FAST, telemetry=car, site_cap_w=6000, grid_w=6000, battery_ac_w=1680,
                   battery_shaving=True)
    assert decide(shaving, ChargerState(sent_a=16)) == (8, "import_limit")  # 2 kW of room
    # Cheap quarter: house 1 kW, car 3.7 kW, battery charging 1.3 kW to the 6 kW cap.
    charging = _inp(mode=ev.MODE_FAST, telemetry=car, site_cap_w=6000, grid_w=6000, battery_ac_w=-1320)
    assert decide(charging, ChargerState(sent_a=16))[0] == 16  # the car keeps its room
    # Batteries unreadable: the meter as is.
    blind = _inp(mode=ev.MODE_FAST, telemetry=car, site_cap_w=6000, grid_w=6000, battery_ac_w=None)
    assert decide(blind, ChargerState(sent_a=16))[0] == 16


def test_a_battery_covering_the_house_leaves_the_car_that_room():
    """User, 2026-12-13: a battery discharging 1 kW into the house must not
    take 1 kW from the car. House 1 kW all from the battery, car 3.7 kW, cap
    3.5 kW: the grid carries only the car."""
    car = _tel(3680, STATUS_CHARGING)
    covering = _inp(mode=ev.MODE_FAST, telemetry=car, site_cap_w=3500, grid_w=3680, battery_ac_w=1000)
    assert decide(covering, ChargerState(sent_a=16)) == (15, "import_limit")  # 3.5 kW, not 2.5
    # Past the house (exporting) it is still no room above the cap.
    exporting = replace(covering, grid_w=3180, battery_ac_w=1500)
    assert decide(exporting, ChargerState(sent_a=16)) == (15, "import_limit")


def test_import_room_in_amps_uses_the_cars_measured_voltage():
    # Live 2026-12-13: 27 A drew 5,994 W at 222 V; 230 V left 900 W unused.
    caps = ChargerCapabilities(min_current_a=6, max_current_a=32, phases=1, nominal_voltage_v=230)
    car = ChargerTelemetry(status=STATUS_CHARGING, power_w=5994.0, current_a=27.0)
    inp = _inp(mode=ev.MODE_FAST, caps=caps, telemetry=car, site_cap_w=6900, grid_w=6004,
               battery_ac_w=539)
    assert decide(inp, ChargerState(sent_a=31)) == (31, "import_limit")  # 6,890 W / 222 V
    # A sample that does not fit (74 V): nominal volts.
    odd = replace(inp, telemetry=replace(car, current_a=81.0))
    assert decide(odd, ChargerState(sent_a=31)) == (29, "import_limit")  # 6,890 W / 230 V
    # Three phases: current_a is the busiest one, so nominal volts too.
    three = replace(inp, caps=replace(caps, phases=3), telemetry=replace(car, current_a=9.0))
    assert decide(three, ChargerState(sent_a=9))[0] == 9  # 6,890 W / (3 x 230 V) = 9.98


async def test_peak_shaving_flag_reaches_the_import_room(monkeypatch):
    # House 1 kW from the battery, car 16 A, cap 3.5 kW.
    sim = SimCharger()
    sim.limit_a, sim.paused = 16, False             # 3680 W
    manager = _manager(sim, mode=ev.MODE_FAST, priority=ev.PRIORITY_CAR)
    manager.controller.max_contracted_power = 3500
    manager._telemetry["k"], manager.states["k"].sent_a = sim.telemetry(), 16
    manager.states["k"].controlled = True           # handed over: no first-cycle reset
    readings = {"_battery_w": 1000.0, "_battery_ac_w": 1000.0, "_system_soc": 50.0}
    for name in readings:
        monkeypatch.setattr(manager, name, lambda n=name: readings[n])
    monkeypatch.setattr(manager, "_grid_w", lambda: sim.power_w)  # the meter sees only the car
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    manager.prepare_cycle(NOW)
    await _settle(manager)
    assert manager.states["k"].target_a == 15       # covering the house: the car keeps the room
    manager.controller._capacity_protection_active = True
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    await _settle(manager)
    assert manager.states["k"].target_a == 10       # shaving the peak: the car gives way


async def test_the_plan_is_rebuilt_when_the_car_is_identified(monkeypatch):
    tesla = {"name": "Tesla", "soc_sensor": "sensor.tesla_soc", "capacity_kwh": 60,
             "connected_sensor": "binary_sensor.tesla_plug"}
    leaf = {"name": "Leaf", "soc_sensor": "sensor.leaf_soc", "capacity_kwh": 40,
            "connected_sensor": "binary_sensor.leaf_plug"}
    manager = _manager(SimCharger(), control_enabled=False, mode=ev.MODE_CHEAP,
                       priority=ev.PRIORITY_CAR, vehicles=[tesla, leaf])
    monkeypatch.setattr(manager, "_grid_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_battery_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_system_soc", lambda: 50.0)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    planned = []
    monkeypatch.setattr(manager, "replan", lambda key, now=None: planned.append(now))
    manager.prepare_cycle(NOW)
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    assert len(planned) == 1  # plugged in, nobody identified yet: no SOC to plan with
    manager.hass.states = SimpleNamespace(get=lambda e: SimpleNamespace(
        state={"binary_sensor.tesla_plug": "on", "sensor.tesla_soc": "40"}.get(e, "off")))
    manager.prepare_cycle(NOW + timedelta(seconds=20))
    status = manager.status("k")
    assert len(planned) == 2 and status["vehicle"] == "Tesla"
    assert (status["energy_needed_kwh"], status["target_soc"]) == (24.0, 80)  # 40 % to 80 % of 60 kWh
    manager.prepare_cycle(NOW + timedelta(seconds=30))
    assert len(planned) == 2
    # the user says it is the Leaf: that holds over the detection, and re-plans
    manager.select_vehicle("k", 1)
    manager.prepare_cycle(NOW + timedelta(seconds=40))
    status = manager.status("k")
    assert len(planned) == 4 and status["vehicle"] == "Leaf"
    assert manager.config("k")["last_vehicle"] == 1
    # unplugged: the pick ends with the session, and the dashboard keeps the last car
    manager.drivers["k"].plugged = False
    manager.prepare_cycle(NOW + timedelta(seconds=50))
    status = manager.status("k")
    assert status["vehicle"] is None and status["last_vehicle"] == "Leaf"
    assert status["last_vehicle_soc_entity"] == "sensor.leaf_soc"
    assert status["last_vehicle_capacity_kwh"] == 40
    manager.select_vehicle("k", 1)  # nothing plugged in: no session to hold a pick
    manager.drivers["k"].plugged = True
    manager.prepare_cycle(NOW + timedelta(seconds=60))
    status = manager.status("k")
    assert status["vehicle"] == status["last_vehicle"] == "Tesla"  # the detection again


def _plan_manager(monkeypatch, sim):
    """Cheapest hours with one identified car; the manager and the titles it notified."""
    from homeassistant.components import persistent_notification

    sent = []
    monkeypatch.setattr(persistent_notification, "async_create",
                        lambda hass, message, title=None, notification_id=None: sent.append(title))
    car = {"name": "Tesla", "soc_sensor": "sensor.soc", "capacity_kwh": 60,
           "connected_sensor": "binary_sensor.plug"}
    manager = _manager(sim, control_enabled=False, mode=ev.MODE_CHEAP,
                       priority=ev.PRIORITY_CAR, vehicles=[car])
    manager.hass.states = SimpleNamespace(get=lambda e: SimpleNamespace(
        state={"binary_sensor.plug": "on", "sensor.soc": "40"}.get(e, "off")))
    monkeypatch.setattr(manager, "_grid_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_battery_w", lambda: 0.0)
    monkeypatch.setattr(manager, "_system_soc", lambda: 50.0)
    monkeypatch.setattr(manager, "_phase_headroom_a", lambda *_: None)
    return manager, sent


async def test_soc_returning_from_unavailable_replans_after_hold_with_real_replan(monkeypatch):
    manager, _ = _plan_manager(monkeypatch, SimCharger())
    values = {"binary_sensor.plug": "on", "sensor.soc": "unknown"}
    manager.hass.states = SimpleNamespace(
        get=lambda entity: SimpleNamespace(state=values.get(entity, "off"))
    )
    manager.prepare_cycle(NOW)
    assert manager.states["k"].planned_soc_pct is None
    assert manager.plans["k"].uncovered_kwh == 0  # no SOC: no amount to plan
    values["sensor.soc"] = "40"
    manager.prepare_cycle(NOW + timedelta(seconds=2))
    assert manager.states["k"].planned_soc_pct is None
    manager.prepare_cycle(NOW + ev.SOC_REPLAN_HOLD + timedelta(seconds=2))
    assert manager.states["k"].planned_soc_pct == 40
    assert manager.states["k"].planned_at == NOW + ev.SOC_REPLAN_HOLD + timedelta(seconds=2)
    # the real replan ran on the new SOC: 40 % to 80 % of 60 kWh (no prices here)
    assert manager.plans["k"].uncovered_kwh == pytest.approx(24)


async def test_short_wrong_soc_reading_does_not_replan_or_start_a_new_plan(monkeypatch):
    manager, _ = _plan_manager(monkeypatch, SimCharger())
    values = {"binary_sensor.plug": "on", "sensor.soc": "70"}
    manager.hass.states = SimpleNamespace(
        get=lambda entity: SimpleNamespace(state=values.get(entity, "off"))
    )
    manager.prepare_cycle(NOW)
    original_plan_time = manager.states["k"].planned_at
    values["sensor.soc"] = "0"
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    values["sensor.soc"] = "70"
    manager.prepare_cycle(NOW + timedelta(seconds=14))
    manager.prepare_cycle(NOW + timedelta(seconds=45))
    assert manager.states["k"].planned_soc_pct == 70
    assert manager.states["k"].planned_at == original_plan_time
    assert manager.states["k"].soc_change_since is None
    assert manager.plans["k"].uncovered_kwh == pytest.approx(6)  # still 70 % to 80 %


async def test_material_soc_change_replans_once_after_thirty_seconds(monkeypatch):
    manager, _ = _plan_manager(monkeypatch, SimCharger())
    values = {"binary_sensor.plug": "on", "sensor.soc": "70"}
    manager.hass.states = SimpleNamespace(
        get=lambda entity: SimpleNamespace(state=values.get(entity, "off"))
    )
    manager.prepare_cycle(NOW)
    original_plan_time = manager.states["k"].planned_at
    values["sensor.soc"] = "73"
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    manager.prepare_cycle(NOW + timedelta(seconds=39))
    assert manager.states["k"].planned_at == original_plan_time
    assert manager.plans["k"].uncovered_kwh == pytest.approx(6)  # 70 % to 80 % of 60 kWh
    manager.prepare_cycle(NOW + timedelta(seconds=40))
    assert manager.plans["k"].uncovered_kwh == pytest.approx(4.2)  # 73 % to 80 %
    assert manager.states["k"].planned_soc_pct == 73
    assert manager.states["k"].planned_at == NOW + timedelta(seconds=40)
    manager.prepare_cycle(NOW + timedelta(seconds=50))
    assert manager.states["k"].planned_at == NOW + timedelta(seconds=40)


async def test_replan_uses_vehicle_phases_for_power_and_import_reservation(monkeypatch):
    caps = ChargerCapabilities(min_current_a=6, max_current_a=16, phases=3, nominal_voltage_v=230)
    sim = SimCharger(caps)
    car = {
        "name": "Single-phase EV",
        "soc_sensor": "sensor.soc",
        "capacity_kwh": 40,
        "vehicle_phases": 1,
    }
    departure = NOW + timedelta(hours=1)
    manager = _manager(
        sim, mode=ev.MODE_CHEAP, vehicles=[car], next_departure=departure.isoformat()
    )
    manager._telemetry["k"] = sim.telemetry()
    manager.hass.states = SimpleNamespace(
        get=lambda entity: SimpleNamespace(state="50") if entity == "sensor.soc" else None
    )
    manager.controller._pricing_mgr = SimpleNamespace(
        get_future_price_slots=lambda **_kwargs: [
            SimpleNamespace(start=NOW, end=departure, price=0.10)
        ]
    )
    monkeypatch.setattr(manager, "_notify_plan", lambda *_args: None)

    manager.replan("k", NOW)

    plan = manager.plans["k"]
    assert plan.quarters[0].power_w == pytest.approx(3680)
    @dataclass
    class ImportInterval:
        start: datetime
        end: datetime
        reserved_import_kwh: float = 0.0

    interval = ImportInterval(start=NOW, end=departure)
    reserved = manager.reserve_import([interval])[0]
    assert reserved.reserved_import_kwh == pytest.approx(3.68)


async def test_no_car_on_the_charger_means_no_plan_and_no_notification(monkeypatch):
    manager, sent = _plan_manager(monkeypatch, SimCharger(plugged=False))
    manager.prepare_cycle(NOW)                    # a restart
    manager.prepare_cycle(NOW + ev.REPLAN_EVERY)  # the hourly re-plan
    assert "k" not in manager.plans and sent == []


async def test_the_plan_goes_when_the_car_leaves_not_on_a_blip_or_offline(monkeypatch):
    sim = SimCharger()
    manager, sent = _plan_manager(monkeypatch, sim)
    manager.prepare_cycle(NOW)
    assert "k" in manager.plans and len(sent) == 1
    sim.plugged = False  # a Trydan says "Available" for seconds between transactions
    manager.prepare_cycle(NOW + timedelta(seconds=5))
    assert "k" in manager.plans
    sim.plugged = True
    manager.prepare_cycle(NOW + timedelta(seconds=10))
    sim.telemetry = lambda: ChargerTelemetry(status=STATUS_UNAVAILABLE)
    manager.prepare_cycle(NOW + timedelta(seconds=15))
    manager.prepare_cycle(NOW + timedelta(hours=2))
    assert "k" in manager.plans  # offline is not "no car": the booking holds
    del sim.telemetry
    sim.plugged = False  # the car left
    left = NOW + timedelta(hours=2, seconds=5)
    manager.prepare_cycle(left)
    assert "k" in manager.plans
    manager.prepare_cycle(left + ev.UNPLUG_GRACE)
    assert "k" not in manager.plans
    sim.plugged = True  # back: planned again, and the same plan is not told twice
    manager.prepare_cycle(left + timedelta(minutes=5))
    assert "k" in manager.plans and len(sent) == 1


# ------------------------------------------------- a home without batteries

def _fleet_manager(batteries, coordinators):
    manager = _manager(SimCharger())
    manager.entry.data["batteries"] = batteries
    manager.controller.coordinators = coordinators
    return manager


def test_no_batteries_configured_reads_as_zero_battery_power():
    """Solar then runs on the meter alone: surplus = car - grid - margin."""
    manager = _fleet_manager([], [])
    assert (manager._battery_w(), manager._battery_ac_w()) == (0.0, 0.0)
    target, reason = decide(
        _inp(grid_w=-2000, battery_w=manager._battery_w(), now=NOW + ev.SOLAR_START_HOLD),
        ChargerState(surplus_since=NOW),
    )
    assert (target, reason) == (8, "solar")


def test_a_configured_battery_that_cannot_be_read_stays_unknown():
    """Configured is what counts, not whether it answers: Solar stays blocked."""
    silent = SimpleNamespace(data={}, driver=SimpleNamespace(
        net_power_from_data=lambda _d: None, ac_contribution_w=lambda _d: None))
    for coordinators in ([], [silent]):
        manager = _fleet_manager([{"name": "Venus"}], coordinators)
        assert (manager._battery_w(), manager._battery_ac_w()) == (None, None)


# ------------------------------------- the charger kept on after the target (D#1071)

class _Kept:
    """Cheapest hours with the switch on: one car, its SOC and its next departure."""

    def __init__(self, monkeypatch, *, soc, target_soc=100, departure=None, **cfg):
        self.at, self.soc = NOW, soc
        self.sim = SimCharger()
        self.manager = _manager(self.sim, **{
            "mode": ev.MODE_CHEAP, "priority": ev.PRIORITY_CAR, "keep_on_after_target": True,
            "next_departure": None if departure is None else departure.isoformat(),
            "vehicles": [{"soc_sensor": "sensor.soc", "capacity_kwh": 60, "target_soc": target_soc,
                          "connected_sensor": "sensor.in"}], **cfg})
        self.sensors = {"sensor.in": "on"}
        self.manager.hass.states = SimpleNamespace(get=self._get)
        monkeypatch.setattr(ev, "category_enabled", lambda *_: False)  # no plan notification
        for name, value in (("_grid_w", 0.0), ("_battery_w", 0.0), ("_system_soc", 50.0)):
            monkeypatch.setattr(self.manager, name, lambda v=value: v)
        monkeypatch.setattr(self.manager, "_phase_headroom_a", lambda *_: None)

    def _get(self, entity_id):
        value = self.soc if entity_id == "sensor.soc" else self.sensors.get(entity_id)
        return None if value is None else SimpleNamespace(state=str(value))

    async def run(self, soc=None, *, minutes=2, cycles=3):
        """``cycles`` control cycles over ``minutes``; the control status after them."""
        self.soc = soc
        for _ in range(cycles):
            self.at += timedelta(minutes=minutes) / cycles
            self.manager.prepare_cycle(self.at)
            await _settle(self.manager)
        return self.manager.states["k"].reason

    @property
    def cfg(self):  # live: the manager rewrites the record when it sees the car
        return self.manager.entry.data["chargers"][0]

    @property
    def need(self):
        return self.manager.energy_needed_kwh(self.cfg, "k")


async def test_at_100_the_charger_stays_on_until_the_car_leaves(monkeypatch):
    home = _Kept(monkeypatch, soc=90)
    assert await home.run(90) == "waiting_cheap_slot" and home.sim.power_w == 0
    assert await home.run(100) == "kept_on" and home.sim.power_w > 0
    # Heating the cabin takes some of it back: no new plan and no pause, also
    # an hour later, and while the car's cloud says nothing.
    assert await home.run(99, minutes=120) == "kept_on" and home.need == 0
    assert await home.run(None) == "kept_on"
    home.sensors["sensor.in"] = "unavailable"
    assert await home.run(None) == "kept_on"
    home.sensors["sensor.in"] = "on"
    assert await home.run(95, minutes=120) == "kept_on" and home.need == 0
    assert ("pause", None) not in home.sim.orders[1:]
    assert home.manager.plans["k"].quarters == ()
    # An explicit Off still wins; so does a slot of it.
    all_day = [{"start": "00:00", "end": "23:59", "mode": ev.MODE_OFF}]
    for mode in (ev.MODE_OFF, ev.MODE_SCHEDULED):
        home.cfg.update(mode=mode, time_slots=all_day)
        assert await home.run(99) == "off" and home.sim.power_w == 0
    all_day[0].update(mode=ev.MODE_CHEAP, limit_a=7)
    assert await home.run(99) == "kept_on" and home.sim.limit_a == 7
    home.cfg["mode"] = ev.MODE_CHEAP
    assert await home.run(99) == "kept_on"
    # A charger that says "no car" for some seconds does not end the session ...
    home.sim.plugged = False
    assert await home.run(99, minutes=0.5) == "no_vehicle"
    home.sim.plugged = True
    assert await home.run(99, minutes=0.5) != "waiting_cheap_slot" and home.need == 0
    assert await home.run(99) == "kept_on"
    # ... a car that left does: back at 99 %, it is a new charge.
    home.sim.plugged = False
    await home.run(99, minutes=3)
    home.sim.plugged = True
    assert await home.run(99) == "waiting_cheap_slot" and home.need == pytest.approx(0.6)


async def test_a_new_target_ends_the_reached_one(monkeypatch):
    home = _Kept(monkeypatch, soc=100)
    assert await home.run(100) == "kept_on"
    assert await home.run(97) == "kept_on"
    home.cfg["vehicles"][0]["target_soc"] = 98
    assert home.need == pytest.approx(0.6)   # at once: the change re-plans before the next cycle
    assert await home.run(97) == "waiting_cheap_slot"
    home.cfg["vehicles"][0]["target_soc"] = 100
    assert await home.run(97) == "waiting_cheap_slot" and home.need == pytest.approx(1.8)


async def test_under_100_only_the_hour_before_the_departure(monkeypatch):
    home = _Kept(monkeypatch, soc=80, target_soc=80, departure=NOW + timedelta(hours=3))
    assert await home.run(80, minutes=60) == "target_reached"
    assert await home.run(79, minutes=59) == "target_reached" and home.need == 0
    assert home.sim.power_w == 0
    assert await home.run(79) == "kept_on" and home.sim.power_w > 0   # 59 minutes to go
    assert await home.run(85, minutes=58) == "kept_on"                # the car goes on charging
    assert await home.run(85) == "target_reached" and home.sim.power_w == 0


@pytest.mark.parametrize("cfg", [
    {"target_soc": 80}, {"vehicles": [], "target_kwh": 120},  # kWh, not %
    # the switch off: as before it, also at 100 %
    {"target_soc": 100, "keep_on_after_target": False},
])
async def test_without_a_departure_or_the_switch_the_target_stops_the_car(monkeypatch, cfg):
    home = _Kept(monkeypatch, soc=100, **cfg)
    plain = home.sim.telemetry
    home.sim.telemetry = lambda: replace(plain(), session_energy_kwh=120.0)
    assert await home.run(100) == "target_reached" and home.sim.power_w == 0


async def test_an_energy_target_is_kept_on_too(monkeypatch):
    """Also when the charger counts from 0 again once the car is resumed."""
    home = _Kept(monkeypatch, soc=None, vehicles=[], target_kwh=5,
                 departure=NOW + timedelta(minutes=90))
    plain, done = home.sim.telemetry, [5.0]
    home.sim.telemetry = lambda: replace(plain(), session_energy_kwh=done[0])
    assert await home.run() == "target_reached"
    assert await home.run(minutes=30) == "kept_on"
    done[0] = 0.1
    assert await home.run() == "kept_on" and home.sim.power_w > 0
    home.cfg["target_kwh"] = 8
    assert await home.run() == "waiting_cheap_slot" and home.need == pytest.approx(7.9)


async def test_a_charger_that_cannot_say_the_car_left_holds_no_target(monkeypatch):
    """No status sensor: always "plugged", so a held target would never end."""
    home = _Kept(monkeypatch, soc=100)
    plain = home.sim.telemetry
    home.sim.telemetry = lambda: replace(plain(), presence_confirmed=False)
    assert await home.run(100) == "kept_on"
    assert await home.run(40) == "waiting_cheap_slot" and home.need == 36


async def test_after_a_restart_the_target_is_checked_again(monkeypatch):
    home = _Kept(monkeypatch, soc=100)
    assert await home.run(99) == "waiting_cheap_slot"  # nothing of the session before it
    assert await home.run(100) == "kept_on"
