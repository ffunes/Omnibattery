"""Island with a designated grid-forming battery: it charges first.

Plan: docs/plans/isla-prioridad-bateria-formadora.md. The meter is the former's
own port (negative while it charges). The first block pins what the code did
before the rule existed (the plan's "facts"); the rest are the invariants the
rule must keep while off-grid mode is on and a former is designated.
"""
from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import custom_components.omnibattery as omnibattery_init
from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.config_flow import OptionsFlowHandler
from custom_components.omnibattery.const import (
    CONF_OFFGRID_GRID_FORMER,
    CONF_OFFGRID_POWER_SENSOR,
)
from custom_components.omnibattery.control import offgrid_former as rule
from custom_components.omnibattery.control.residual_load import uncovered_load_w
from custom_components.omnibattery.sensor import OffgridSolarCeilingSensor
from tests.conftest import FakeCoordinator
from tests.test_control_sample_scheduling import _main_controller, _state

T0 = datetime(2026, 12, 14, 11, 0, tzinfo=timezone.utc)
VENUS = dict(max_charge_w=2500, min_charge_w=400, min_discharge_w=0, deadband_w=30)


def _former(soc=50, **data):
    former = FakeCoordinator(
        name="Venus 2",
        device_key="venus2",
        max_soc=100,
        battery_manual_mode_enabled=True,
        data={"battery_soc": soc, "ac_power": 0, **data},
    )
    former._is_shutting_down = False
    return former


# --- the rule: phases and thresholds ---------------------------------------------


def test_phase_follows_the_formers_soc_with_both_hysteresis_bands():
    phase = rule.PHASE_NORMAL
    seen = []
    for soc in (50, 89, 90, 86, 84, 96, 97, 91, 90, 89, 86, 84):
        phase = rule.next_phase(phase, soc)
        seen.append(phase)
    assert seen == [
        "normal", "normal", "full", "full", "normal",
        "full", "top", "top", "top", "full", "full", "normal",
    ]


def test_phase_bands_hang_from_the_formers_own_max_soc():
    phase = rule.PHASE_NORMAL
    seen = []
    for soc in (60, 70, 66, 64, 77, 71, 70, 69):
        phase = rule.next_phase(phase, soc, max_soc=80)
        seen.append(phase)
    assert seen == ["normal", "full", "full", "normal", "top", "top", "top", "full"]


def test_thresholds_of_the_reference_venus():
    assert rule.limits("normal", **VENUS) == (-2100.0, 0.0, -2200.0)
    # The prototype the user approved after the RCD trips: no support discharge.
    assert rule.limits("full", **VENUS) == (-300.0, None, -900.0)
    assert rule.limits("top", **VENUS) == (0.0, 300.0, 100.0)


def test_a_small_former_keeps_a_proportional_margin():
    t_charge, _, ceiling = rule.limits("normal", **{**VENUS, "max_charge_w": 800})
    assert ceiling == pytest.approx(-704)
    assert t_charge == pytest.approx(-604)


@pytest.mark.parametrize("max_charge", [800, 2500])
def test_ceiling_conditions_hold_for_every_configurable_minimum_and_deadband(max_charge):
    for min_charge in range(0, 2001, 100):
        for min_discharge in range(0, 2001, 100):
            for deadband in range(0, 201, 20):
                args = (max_charge, min_charge, min_discharge, deadband)
                for phase in ("normal", "full", "top"):
                    t_charge, t_discharge, ceiling = rule.limits(phase, *args)
                    # 1. The limiter never cuts sun while the supports discharge.
                    if t_discharge is not None:
                        assert ceiling <= t_discharge - min_discharge - deadband, (phase, args)
                    assert ceiling >= -0.88 * max_charge - 1e-9, (phase, args)
                # 2. In "normal" the PD still sees an error with the limiter cutting.
                t_charge, _, ceiling = rule.limits("normal", *args)
                assert t_charge - ceiling > deadband, args
                # 3. In "full" the supports see their minimum before the limiter cuts,
                #    as long as the former is big enough to hold that minimum at all.
                t_charge, _, ceiling = rule.limits("full", *args)
                if 0.88 * max_charge >= min_charge + 100:
                    assert t_charge - ceiling >= min_charge + 100, args


# --- the rule: target and bounds -------------------------------------------------


def _decide(reading, previous_power, phase="normal", state=None, now=0.0):
    t_charge, t_discharge, _ = rule.limits(phase, **VENUS)
    return rule.decide(
        state or rule.FormerState(), now, reading, previous_power, t_charge, t_discharge,
        gated=phase == "normal", min_charge_w=400, deadband_w=30,
    )


@pytest.mark.parametrize("reading", [-2000, -1000, -31, 0])
def test_stopped_supports_stay_stopped_between_both_thresholds(reading):
    assert _decide(reading, 0.0) == (reading, 0.0, 0.0)


def test_discharge_never_grows_nor_starts_while_the_former_is_not_giving():
    # Invariant 1. Reading under T_discharge minus the deadband.
    target, low, high = _decide(-200, -500.0)
    assert (target, low, high) == (0.0, -500.0, 0.0)
    assert _decide(-200, 0.0)[1:] == (0.0, 0.0)
    # With the former giving, the supports may take more of the house.
    assert _decide(400, -500.0) == (0.0, -math.inf, 0.0)
    assert _decide(400, 0.0) == (0.0, -math.inf, 0.0)


def test_charge_never_grows_nor_starts_while_the_former_is_under_its_share():
    # Invariant 2. Reading over T_charge plus the deadband.
    assert _decide(-1500, 800.0) == (-2100.0, 0.0, 800.0)
    assert _decide(-1500, 0.0)[1:] == (0.0, 0.0)
    assert _decide(-100, 800.0, "full") == (-300.0, 0.0, 800.0)
    # At its share the charge is free to grow, and never to turn into a discharge.
    assert _decide(-2190, 800.0) == (-2100.0, 0.0, math.inf)


def test_a_command_never_changes_sign_in_one_cycle():
    # Invariant 3, whatever the reading.
    for reading in (-3000, -2100, -300, 0, 300, 3000):
        for phase in ("normal", "full", "top"):
            assert _decide(reading, 800.0, phase)[1] == 0.0
            assert _decide(reading, -800.0, phase)[2] == 0.0


def test_full_phase_supports_charge_past_the_trickle_and_never_discharge():
    assert _decide(-700, 0.0, "full") == (-300.0, 0.0, math.inf)
    # The former carries the house alone down to 85 %.
    assert _decide(1800, 0.0, "full") == (1800, 0.0, 0.0)
    assert _decide(1800, -500.0, "full") == (1800, 0.0, 0.0)


@pytest.mark.parametrize("reading", [1, 100, 299, 5000])
def test_top_phase_supports_never_start_a_charge_on_a_positive_reading(reading):
    # Invariant 5: no battery-to-battery transfer.
    _, low, high = _decide(reading, 0.0, "top")
    assert high == 0.0
    if reading > 30:   # past the deadband a running one only comes down
        assert _decide(reading, 600.0, "top")[2] == 600.0


def test_normal_phase_start_waits_for_the_reading_pinned_at_the_ceiling():
    # Invariant 8.
    state = rule.FormerState()
    assert _decide(-2050, 0.0, state=state, now=100.0) == (-2050, 0.0, 0.0)
    assert state.below_since is None                       # over 100 W from the ceiling
    assert _decide(-2190, 0.0, state=state, now=101.0) == (-2190, 0.0, 0.0)
    assert _decide(-2190, 0.0, state=state, now=110.9) == (-2190, 0.0, 0.0)
    # Pinned for 10 s: the supports start at their minimum charge.
    assert _decide(-2190, 0.0, state=state, now=111.0) == (-2100.0, 400.0, math.inf)


def test_a_start_keeps_its_minimum_while_the_limiter_releases_the_sun():
    # The start itself lifts the reading 400 W off the share: without the
    # grace the PD stops it on the next sample and every start fails.
    state = rule.FormerState(below_since=0.0)
    assert _decide(-2190, 0.0, state=state, now=10.0)[1] == 400.0
    assert _decide(-1800, 400.0, state=state, now=11.0) == (-2100.0, 400.0, 400.0)
    assert _decide(-1800, 400.0, state=state, now=39.9)[1] == 400.0
    assert _decide(-1800, 400.0, state=state, now=40.0)[1] == 0.0


def test_a_failed_start_is_not_retried_for_five_minutes():
    state = rule.FormerState(below_since=0.0)
    assert _decide(-2190, 0.0, state=state, now=10.0)[1] == 400.0
    _decide(-1800, 400.0, state=state, now=11.0)           # charging, no sun behind it
    _decide(-2190, 0.0, state=state, now=45.0)             # stopped within 60 s
    assert state.retry_at == 345.0
    assert _decide(-2190, 0.0, state=state, now=300.0)[1:] == (0.0, 0.0)
    assert _decide(-2190, 0.0, state=state, now=345.0)[1] == 400.0


def test_a_charge_that_lasted_is_not_a_failed_start():
    state = rule.FormerState(below_since=0.0)
    _decide(-2190, 0.0, state=state, now=10.0)
    _decide(-2190, 400.0, state=state, now=11.0)
    _decide(-1500, 0.0, state=state, now=200.0)
    assert state.retry_at == 0.0 and state.started_at is None


# --- facts: what the code did before the rule -------------------------------------


def _fleet(former, in_island):
    support = FakeCoordinator(name="Zendure", device_key="zendure", data={"ac_power": -425})
    ctrl = SimpleNamespace(
        coordinators=[former, support],
        offgrid_grid_former="venus2" if in_island else None,
        offgrid_mode_enabled=True,
    )
    ctrl._offgrid_former = lambda **kw: ChargeDischargeController._offgrid_former(ctrl, **kw)
    return ctrl, support


def test_fact_1_a_marstek_former_was_counted_zero_times():
    """Live 11:44: ac_offgrid_power -1718, ac_power 0, battery_power 1697."""
    former = _former(ac_offgrid_power=-1718, battery_power=1697)
    ctrl, _ = _fleet(former, in_island=False)
    assert ChargeDischargeController._uncommanded_battery_powers(ctrl) == [(former, 0.0)]
    assert uncovered_load_w(ctrl, -1718) == -1718 - 425
    # Designated: out of both sums, same figures.
    ctrl, _ = _fleet(former, in_island=True)
    assert ChargeDischargeController._uncommanded_battery_powers(ctrl) == []
    assert uncovered_load_w(ctrl, -1718) == -1718 - 425


def test_fact_1_a_former_with_only_cell_power_was_counted_twice():
    former = _former(battery_power=1697)
    del former.data["ac_power"]
    ctrl, _ = _fleet(former, in_island=False)
    assert ChargeDischargeController._uncommanded_battery_powers(ctrl) == [(former, 1697.0)]
    assert uncovered_load_w(ctrl, -1718) == -1718 - 425 - 1697
    ctrl, _ = _fleet(former, in_island=True)
    assert ChargeDischargeController._uncommanded_battery_powers(ctrl) == []
    assert uncovered_load_w(ctrl, -1718) == -1718 - 425


def test_the_former_is_designated_only_while_the_island_is_on():
    former = _former()
    ctrl, _ = _fleet(former, in_island=True)
    assert ctrl._offgrid_former() is former
    ctrl.offgrid_mode_enabled = False
    assert ctrl._offgrid_former() is None
    assert ctrl._offgrid_former(in_island=False) is former
    ctrl.offgrid_grid_former = "removed_battery"
    assert ctrl._offgrid_former(in_island=False) is None


def test_the_former_leaves_the_automatic_pool_and_takes_no_automatic_write():
    former = _former()
    former.battery_manual_mode_enabled = False     # not even when left on automatic
    ctrl, support = _fleet(former, in_island=True)
    support.data["battery_soc"] = 50
    ctrl.__dict__.update(
        _non_responsive=SimpleNamespace(is_excluded=lambda c: False),
        _is_backup_function_active=lambda c: False,
        _is_manual_slot_owned=lambda c: False,
        is_discharge_blocked=lambda c: False,
    )
    assert ChargeDischargeController._get_available_batteries(ctrl, is_charging=False) == [support]
    assert asyncio.run(ChargeDischargeController._set_battery_power(ctrl, former, 500, 0)) is False


# --- the rule inside the control cycle --------------------------------------------


def _island(reading, *, soc=50, previous_power=0.0, pd=0.0, supports=1):
    """Control-cycle stand-in on the island: one former, ``supports`` batteries."""
    holder = {"state": _state(reading, T0), "step": 0}
    ctrl = _main_controller(holder, [])
    former = _former(soc)
    support = ctrl.coordinators[0]
    support.device_key = "zendure"
    extra = [
        type(support)(**{**support.__dict__, "name": f"support{i}", "device_key": f"s{i}"})
        for i in range(1, supports)
    ]
    commands, stops = [], []

    async def _set(coordinator, charge, discharge):
        if coordinator is not former:   # the real writer skips it, tested above
            commands.append((coordinator, charge - discharge))

    async def _stop(reason):
        stops.append(reason)
        ctrl.previous_power = 0

    async def _no_rebalance(**_kwargs):
        return False

    ctrl._power_distribution._rebalance_expired_load_sharing_hold = _no_rebalance
    ctrl.ki = 0
    ctrl.oscillation_threshold = 100
    ctrl.__dict__.update(
        coordinators=[former, support, *extra],
        offgrid_grid_former="venus2",
        offgrid_mode_enabled=True,
        previous_power=previous_power,
        last_output_sign=0,
        min_charge_power=400,
        min_discharge_power=0,
        deadband=30.0,
        _setpoint_overrides={},
        _setpoint_offsets={},
        _compute_pd_new_power=lambda *_a: pd,
        _get_available_batteries=lambda is_charging, include_operation_blocks=True: [support, *extra],
        _set_battery_power=_set,
        _stop_all_batteries_for_block=_stop,
        _is_grid_at_min_soc_discharge_window=lambda: False,
    )
    for name in ("compute_active_target", "set_setpoint_override", "_offgrid_former"):
        setattr(ctrl, name, getattr(ChargeDischargeController, name).__get__(ctrl))

    def cycle(new_reading=None, state=...):
        holder["step"] += 1
        ts = T0 + timedelta(seconds=holder["step"])
        if state is ...:
            value = holder.get("reading", reading) if new_reading is None else new_reading
            holder["reading"] = value
            # A hair of noise: an identical value is not a new control sample.
            state = _state(value + holder["step"] * 1e-6, ts)
        holder["state"] = state
        commands.clear()
        asyncio.run(ctrl._run_control_cycle(now=ts))
        return ctrl.previous_power

    return SimpleNamespace(
        ctrl=ctrl, cycle=cycle, commands=commands, stops=stops,
        former=former, support=support, extra=extra,
    )


def test_cycle_registers_the_island_target_above_every_other_override():
    rig = _island(-1000)
    rig.ctrl._setpoint_overrides["capacity_protection"] = (10, 4000.0)
    assert rig.cycle() == 0
    priority, target = rig.ctrl._setpoint_overrides["offgrid_former"]
    assert priority == 20 and target == pytest.approx(-1000, abs=1)
    assert rig.ctrl.compute_active_target() == target


def test_cycle_discharges_only_while_the_former_gives():
    rig = _island(500, pd=-500.0)
    assert rig.cycle() == -500
    # The former now charges from the supports: the PD may ask for more, in vain.
    rig.ctrl._compute_pd_new_power = lambda *_a: -900.0
    assert rig.cycle(-200) == -500
    # And a flip to charging is a stop, never a charge.
    rig.ctrl._compute_pd_new_power = lambda *_a: 300.0
    assert rig.cycle(-200) == 0


def test_cycle_winds_a_support_charge_down_to_zero_without_discharging():
    # Invariant 3: the surplus collapses under a running support charge.
    rig = _island(-1000, previous_power=800.0, pd=-600.0)
    assert rig.cycle() == 0
    assert all(power >= 0 for _, power in rig.commands)


def test_cycle_clamps_after_the_mixed_fleet_guards(monkeypatch):
    # Fact 3: their feedforward floor reads the collapse as demand to cover.
    monkeypatch.setattr(omnibattery_init, "apply_guards", lambda _c, _p, _g: -2500.0)
    rig = _island(-1000, previous_power=800.0, pd=500.0)
    assert rig.cycle() == 0


def test_cycle_skips_the_grid_import_cap_and_its_reserve():
    # Facts 4 and 5: no grid to protect, and its hold must not idle the supports.
    rig = _island(500, pd=-500.0)

    def _never(*_a):
        raise AssertionError("capacity protection ran on the island")

    rig.ctrl._apply_capacity_protection = _never
    rig.ctrl._reserve_blocks_discharge = True
    rig.ctrl._capacity_protection_force_idle = True
    rig.ctrl._setpoint_overrides["capacity_protection"] = (10, 4000.0)
    assert rig.cycle() == -500
    assert "capacity_protection" not in rig.ctrl._setpoint_overrides


def test_cycle_ignores_the_excluded_device_correction():
    rig = _island(-1000)
    rig.ctrl._external_loads.calculate_adjustment = lambda: 1500.0
    rig.cycle()
    # Corrected, -2500 W would read as the former over its share.
    assert rig.ctrl._setpoint_overrides["offgrid_former"][1] == pytest.approx(-1000, abs=1)


def test_cycle_starts_the_supports_at_their_minimum_after_the_hold():
    rig = _island(-2190, pd=75.0)
    assert rig.cycle() == 0
    rig.ctrl._offgrid_former_state.below_since -= rule.START_HOLD_S
    assert rig.cycle() == 400
    assert rig.commands == [(rig.support, 400)]


def test_cycle_in_top_phase_never_charges_on_a_positive_reading():
    rig = _island(150, soc=98, pd=600.0)
    assert rig.cycle() == 0
    assert rig.cycle(299) == 0


def test_cycle_stops_a_standing_discharge_when_the_former_enters_full():
    # Evening: in "top" the supports cover the house; under 90 % they may not.
    # The target is then the reading itself, and the deadband must not hold it.
    rig = _island(500, soc=98, pd=-200.0)
    assert rig.cycle() == -200
    rig.former.data["battery_soc"] = 89
    assert rig.cycle() == 0
    assert rig.stops == ["off-grid idle"]


def test_manual_time_slots_do_not_act_on_the_island():
    # Fact 4: a fixed-power slot is not a surplus charge.
    former = _former()
    ctrl, support = _fleet(former, in_island=True)
    ctrl._get_active_slot = lambda *_a: pytest.fail("a manual slot was evaluated")
    asyncio.run(ChargeDischargeController._try_apply_manual_slot(ctrl))
    assert ctrl._manual_slot_owned == set()


def test_cycle_feeds_the_supports_when_the_former_stops_below_90():
    # A former with max SOC 80 % takes a trickle at 72 %: on the fixed bands it
    # stayed "normal", never reached its 2100 W share and the supports waited.
    rig = _island(-700, soc=72, pd=250.0)
    rig.former.max_soc = 80
    assert rig.cycle() == 250
    assert rig.ctrl._offgrid_former_state.phase == "full"
    assert ChargeDischargeController.offgrid_solar_ceiling(rig.ctrl) == (-900.0, "full")


def test_cycle_shares_between_two_supports_as_always():
    # Invariant 7.
    rig = _island(600, pd=-600.0, supports=2)
    assert rig.cycle() == -600
    assert rig.commands == [(rig.support, -300.0), (rig.extra[0], -300.0)]


@pytest.mark.parametrize("blind", ["meter", "stale", "former_offline", "former_soc"])
def test_cycle_stops_the_supports_when_the_island_is_blind(blind):
    # Invariant 4: none of the hold-last-command exits may keep a blind order.
    rig = _island(-2190, previous_power=800.0, pd=900.0)
    if blind == "former_offline":
        rig.former.is_available = False
    elif blind == "former_soc":
        del rig.former.data["battery_soc"]
    if blind == "meter":
        rig.ctrl._apply_meter_transform = lambda _state: None
        rig.ctrl._log_consumption_sensor_issue = lambda _state: None
        power = rig.cycle()
    elif blind == "stale":
        rig.cycle()
        old = _state(-2190, T0 - timedelta(seconds=120))
        power = rig.cycle(state=old)
    else:
        power = rig.cycle()
    assert power == 0 and "off-grid former" in rig.stops, blind
    assert not any(power_w for _, power_w in rig.commands)


def test_leaving_the_island_drops_the_target():
    rig = _island(-1000)
    rig.cycle()
    assert "offgrid_former" in rig.ctrl._setpoint_overrides
    # The switch alone, before any cycle: left there the grid would export.
    rig.ctrl._reset_consumption_source_tracking = lambda: None
    rig.ctrl.offgrid_power_sensor = "sensor.backup_load"
    ChargeDischargeController.set_offgrid_mode(rig.ctrl, False)
    assert "offgrid_former" not in rig.ctrl._setpoint_overrides
    # And a cycle with the island off never brings it back.
    rig.ctrl._setpoint_overrides["offgrid_former"] = (20, -2100.0)
    rig.ctrl._compute_pd_new_power = lambda *_a: 0.0
    rig.cycle()
    assert "offgrid_former" not in rig.ctrl._setpoint_overrides


def test_without_a_designated_former_the_island_runs_as_before():
    rig = _island(500, pd=-500.0)
    rig.ctrl.offgrid_grid_former = None
    called = []
    rig.ctrl._apply_capacity_protection = lambda s, t: called.append(1) or (t, s)
    rig.cycle()
    assert called and "offgrid_former" not in rig.ctrl._setpoint_overrides


class _Clock:
    """``time`` for the control module, one second per simulated cycle."""

    now = 1000.0

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def test_closed_loop_settles_on_the_share_with_all_the_sun_released(monkeypatch):
    """Invariant 9: the limiter (ceiling) and the PD (share) regulate one reading.

    Plant: 4 kW of sun, 300 W of house, a limiter that integrates towards the
    ceiling. The supports must end up taking what the former leaves at its
    share, with nothing curtailed and without hunting between both targets.
    """
    monkeypatch.setattr(   # the cadence repair needs a real hass
        omnibattery_init, "ir",
        SimpleNamespace(async_delete_issue=lambda *_a: None, async_create_issue=lambda *_a, **_k: None),
    )
    clock = _Clock()
    monkeypatch.setattr(omnibattery_init, "time", clock)
    sun_available, house = 4000.0, 300.0
    plant = {"sun": 2500.0, "support": 0.0}
    rig = _island(-2200.0)
    ctrl = rig.ctrl
    ctrl.__dict__.update(
        kp=0.75, kd=0.45, ki=0, dt=1.0, derivative_tau=3.0,
        max_power_change_per_cycle=2000, direction_hysteresis=200,
        _measured_battery_power=lambda: None,
        _should_log_rate_limiter=lambda _change: False,
        _clear_rate_limiter_state=lambda: None,
    )
    for name in ("_compute_pd_new_power", "_apply_min_power"):
        setattr(ctrl, name, getattr(ChargeDischargeController, name).__get__(ctrl))

    def run(steps):
        trace = []
        for _ in range(steps):
            reading = house + plant["support"] - plant["sun"]
            before = plant["support"]
            # What the support delivers is what the mixed-fleet guards rebuild
            # the uncovered load from (Marstek sign: + discharge).
            rig.support.data["ac_power"] = -before
            plant["support"] = rig.cycle(reading)
            trace.append((reading, before, plant["support"]))
            clock.now += 1.0
            # The limiter: cut under the ceiling, release over it.
            plant["sun"] = min(sun_available, max(0.0, plant["sun"] + 0.5 * (reading + 2200.0)))
        return trace

    tail = [reading for reading, _, _ in run(120)[-30:]]
    assert plant["sun"] == sun_available
    assert max(tail) - min(tail) < 60, tail
    assert all(abs(r + 2100.0) <= 30.0 for r in tail), tail
    assert plant["support"] == pytest.approx(sun_available - house - 2100.0, abs=30)

    # Sunset under a running support charge, with the house at 1.5 kW.
    sun_available, house = 0.0, 1500.0
    plant["sun"] = 0.0
    trace = run(120)
    for reading, before, after in trace:
        assert before * after >= 0, "a command changed sign within one cycle"
        if after < before < 0 or after < 0 == before:
            assert reading >= -30.0, "discharge grew while the former was not giving"
        if after > before:
            assert reading <= -2100.0 + 30.0, "charge grew with the former under its share"
    assert uncovered_load_w(ctrl, 0.0) is not None, "the guards ran blind"
    tail = [reading for reading, _, _ in trace[-30:]]
    assert all(abs(r) <= 30.0 for r in tail), tail
    assert plant["support"] == pytest.approx(-house, abs=30)


# --- Home Assistant stop -----------------------------------------------------------


@pytest.mark.parametrize("in_island", [True, False])
def test_stopping_home_assistant_in_island_rests_the_supports(in_island):
    former = _former()
    ctrl, support = _fleet(former, in_island=in_island)
    writes = []

    async def _set(coordinator, charge, discharge):
        writes.append((coordinator, charge, discharge))

    async def _noop():
        return None

    ctrl.__dict__.update(
        _set_battery_power=_set,
        _autonomous_mode_mgr=SimpleNamespace(async_rest_all=_noop),
        _consumption_tracker=None,
    )
    asyncio.run(ChargeDischargeController.async_on_homeassistant_stop(ctrl))
    assert writes == ([(former, 0, 0), (support, 0, 0)] if in_island else [])


# --- the sensor --------------------------------------------------------------------


def _ceiling_sensor(soc, *, in_island=True):
    ctrl = object.__new__(ChargeDischargeController)
    former = _former(soc)
    ctrl.__dict__.update(
        coordinators=[former],
        offgrid_grid_former="venus2",
        offgrid_mode_enabled=in_island,
        min_charge_power=400,
        min_discharge_power=0,
        deadband=30,
    )
    return OffgridSolarCeilingSensor(ctrl), former


@pytest.mark.parametrize(
    "soc, value, phase", [(50, -2200, "normal"), (92, -900, "full"), (98, 100, "top")]
)
def test_ceiling_sensor_gives_the_phase_ceiling_in_the_meter_sign(soc, value, phase):
    for in_island in (True, False):
        sensor, _ = _ceiling_sensor(soc, in_island=in_island)
        assert sensor.available
        assert sensor.native_value == value
        assert sensor.extra_state_attributes == {"phase": phase}


def test_ceiling_sensor_is_unavailable_while_the_formers_soc_is_unknown():
    sensor, former = _ceiling_sensor(50)
    former.is_available = False
    assert not sensor.available and sensor.native_value is None
    former.is_available = True
    del former.data["battery_soc"]
    assert not sensor.available


# --- configuration -----------------------------------------------------------------

BATTERIES = [
    {"name": "Venus 2", "host": "10.0.0.2", "port": 502},
    {"name": "Zendure", "host": "10.0.0.3", "port": 80, "slave_id": 3},
]


def _options_flow(**data):
    entry = SimpleNamespace(
        entry_id="test-entry",
        data={
            "consumption_sensor": "sensor.grid",
            "max_contracted_power": 7000,
            CONF_OFFGRID_POWER_SENSOR: "sensor.backup_load",
            "batteries": BATTERIES,
            **data,
        },
        options={},
    )
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        states=SimpleNamespace(
            get={"sensor.backup_load": SimpleNamespace(
                state="-450", attributes={"unit_of_measurement": "W"}
            )}.get
        ),
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda _entry_id: entry,
            async_entries=lambda _domain: [],
        ),
    )
    flow.handler = entry.entry_id

    async def _saved():
        return {"type": "saved"}

    flow._save_and_finish = _saved
    return flow


async def test_options_form_lists_the_configured_batteries_by_device_key():
    flow = _options_flow(**{CONF_OFFGRID_GRID_FORMER: "10.0.0.2_502"})
    result = await flow.async_step_sensors()
    field = next(k for k in result["data_schema"].schema if k == CONF_OFFGRID_GRID_FORMER)
    assert field.description == {"suggested_value": "10.0.0.2_502"}
    assert result["data_schema"].schema[field].config["options"] == [
        {"value": "10.0.0.2_502", "label": "Venus 2"},
        {"value": "10.0.0.3_80_3", "label": "Zendure"},
    ]


@pytest.mark.parametrize("chosen, stored", [("10.0.0.3_80_3", "10.0.0.3_80_3"), (None, None)])
async def test_options_flow_stores_or_clears_the_grid_former(chosen, stored):
    flow = _options_flow(**{CONF_OFFGRID_GRID_FORMER: "10.0.0.2_502"})
    user_input = {
        "consumption_sensor": "sensor.grid",
        "max_contracted_power": 7000,
        CONF_OFFGRID_POWER_SENSOR: "sensor.backup_load",
        "three_phase_enabled": False,
    }
    if chosen:
        user_input[CONF_OFFGRID_GRID_FORMER] = chosen
    assert await flow.async_step_sensors(user_input) == {"type": "saved"}
    assert flow.config_data[CONF_OFFGRID_GRID_FORMER] == stored


async def test_removing_the_former_battery_clears_the_field():
    flow = _options_flow(**{CONF_OFFGRID_GRID_FORMER: "10.0.0.3_80_3"})
    flow.hass.data = {}
    try:
        await flow.async_step_remove_battery({"battery": "1"})
    except Exception:  # noqa: BLE001 - the device-registry cleanup needs a real hass
        pass
    assert flow.config_data[CONF_OFFGRID_GRID_FORMER] is None
    assert flow.config_data["batteries"] == BATTERIES[:1]
