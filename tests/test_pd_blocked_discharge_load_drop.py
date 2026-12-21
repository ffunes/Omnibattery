"""Regression (#633): a load switching off kicks a grid charge past a blocked discharge.

Zendure 800 Pro with Allow Discharge off: brief charge orders (~100 W) right
after a big load switches off, with the house still importing.

Every importing cycle ends in "No available batteries", which restarts the
incremental base at 0 and re-anchors ``previous_error`` (the October fix, see
``test_pd_blocked_discharge_derivative.py``). That stopped D winding up cycle
after cycle, but one step still gets through: import falls 2250 -> 250 W in a
single sample, the adaptive grid filter passes it unsmoothed, and on a base of
0 the D term (kd * alpha * -2000 W) outweighs P (kp * 250 W * 0.5). With the
shipping defaults that is 0 - (44 - 150) = +106 W of charge against a 250 W
import. Nothing stops it: the direction hysteresis and the zero-cross hold only
act on a flip against ``last_output_sign``, and the deadband does not apply
with 250 W of error. The next sample's feedforward asks to discharge, which is
blocked, so the pulse lasts one cycle; with the feedforward inside its cooldown
(the load ran for less than 10 s) the PD is left alone and charges for 8 s,
peaking near 190 W.

The October test does not see the kick because its ``min_charge_power=400``
zeroes it; the default is 0. A last order that was a discharge is safe too: the
zero-cross hold then clamps the kick as a flip.

It is not tied to that early return either: a discharge blocked for the whole
system (time slot, price) leaves through the "restricted" path and kicks alike.

The mirror kicks the same way: with the charge blocked and the last order a
discharge, a surplus dropping 2250 -> 250 W orders a 106 W discharge into the
export (up to 188 W for 8 s inside the feedforward cooldown).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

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


def _run(
    house_w, *, last_output_sign=1, min_charge_power=0, system_block=False,
    charge_blocked=False, battery_w=None, **state,
):
    """Run one 1 s cycle per house reading; return [(grid_w, order_w)], the
    order positive for a charge and negative for a discharge.

    Discharge is blocked and charge is allowed (the other way round with
    ``charge_blocked``): on the only battery (Allow Discharge off), or with
    ``system_block`` for the whole system (a time slot).
    The meter shows the house plus whatever the controller last ordered, or
    plus ``battery_w`` (the power really flowing, one per cycle, which the
    battery then also reports). ``state`` overrides controller attributes.
    """
    state_holder = {"state": _state(house_w[0], T0)}
    controller = _main_controller(state_holder, [])
    battery = controller.coordinators[0]
    battery.capabilities = SimpleNamespace(actuator_latency_s=3.0)  # Zendure
    orders = [0.0]

    async def _record(_coordinator, charge, _discharge):
        orders.append(charge - _discharge)

    controller.__dict__.update(
        previous_power=0.0,
        # The first reading is old news, not a load step for the feedforward.
        previous_error=float(house_w[0]),
        last_output_sign=last_output_sign,
        # Shipping defaults = the Balanced profile.
        kp=DEFAULT_PD_KP,
        kd=DEFAULT_PD_KD,
        ki=0,
        dt=2.0,
        derivative_tau=3.0,
        max_power_change_per_cycle=DEFAULT_PD_MAX_POWER_CHANGE,
        direction_hysteresis=DEFAULT_PD_DIRECTION_HYSTERESIS,
        deadband=DEFAULT_PD_DEADBAND,
        min_charge_power=min_charge_power,
        min_discharge_power=0,
        oscillation_threshold=3,
        _grid_filter_ema=None,
        _grid_filter_tau=DEFAULT_GRID_FILTER_TAU,
        _zero_cross_since=None,
        _flip_hyst_suppressed=False,
        _step_candidate=None,
        _last_feedforward_monotonic=None,
        _last_feedforward_sign=0,
        _measured_battery_power=lambda: None,
        # Anti-windup defaults, read once a battery reports its power.
        saturation_backcalc_threshold=150.0,
        saturation_backcalc_cycles=3,
        saturation_backcalc_fallback_s=15.0,
        _saturation_cycles=0,
        _saturation_shortfall_since=None,
        _backcalc_is_saturated=lambda _is_charging: False,
        _should_log_rate_limiter=lambda _change: False,
        _clear_rate_limiter_state=lambda: None,
        _get_available_batteries=lambda is_charging, include_operation_blocks=True: (
            [battery] if is_charging != charge_blocked or system_block else []
        ),
        _is_operation_allowed=lambda is_charging: (
            is_charging != charge_blocked or not system_block
        ),
        _operation_blockers_for_log=lambda _is_charging: "time_slot_discharge",
        _set_battery_power=_record,
        _is_grid_at_min_soc_discharge_window=lambda: False,
    )
    controller.__dict__.update(state)
    # Reached once the charge brings the meter inside the deadband.
    controller._power_distribution._rebalance_expired_load_sharing_hold = _async_false
    # The real control law and every gate the kick has to get past.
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
    for i, house in enumerate(house_w, start=1):
        ts = T0 + timedelta(seconds=i)
        # +-1 W so every reading is a new control sample.
        flowing = orders[-1] if battery_w is None else battery_w[i - 1]
        if battery_w is not None:
            controller._measured_battery_power = lambda flowing=flowing: flowing
        grid = house + flowing + i % 2
        state_holder["state"] = _state(grid, ts)
        asyncio.run(controller._run_control_cycle(now=ts))
        log.append((grid, orders[-1]))
    return log


LOAD_OFF = [2250] * 4 + [250] * 10


@pytest.mark.parametrize(
    ("house_w", "kwargs"),
    [
        pytest.param(LOAD_OFF, {}, id="allow_discharge_off"),
        # The load ran for 4 s: its own switch-on fired the feedforward, so the
        # switch-off lands inside the cooldown and the PD is left on its own.
        pytest.param([250] * 4 + LOAD_OFF, {}, id="load_ran_for_4s"),
        pytest.param(LOAD_OFF, {"last_output_sign": 0}, id="no_order_since_restart"),
        # This path froze ``previous_error``; the feedforward firing on the
        # switch-on is what left it at the loaded reading.
        pytest.param([250] * 4 + LOAD_OFF, {"system_block": True}, id="time_slot_blocks_discharge"),
        # There a minimum charge power made it worse: a kick it zeroed stayed
        # restricted, the error stayed frozen and D wound up to 400-680 W.
        pytest.param(
            [250] * 4 + LOAD_OFF,
            {"system_block": True, "min_charge_power": 400},
            id="time_slot_min_charge_winds_up",
        ),
        # A kick held back must not wait inside D: the first 100 W of export
        # released it as a 400 W charge, held for seconds against a 300 W import.
        pytest.param(
            [250] * 4 + [2250] * 4 + [250] * 6 + [-100] * 4,
            {"system_block": True},
            id="time_slot_small_export_after_the_drop",
        ),
    ],
)
def test_load_switching_off_does_not_kick_a_grid_charge_633(house_w, kwargs):
    log = _run(house_w, **kwargs)

    charged = [(grid, order) for grid, order in log if order > 0 and grid > DEFAULT_PD_DEADBAND]
    assert not charged, f"charge ordered while importing, (grid W, charge W): {charged}"


@pytest.mark.parametrize("system_block", [False, True], ids=["allow_discharge_off", "time_slot"])
@pytest.mark.parametrize(
    ("export_w", "min_charge_power"),
    [(-300, 0), (-600, 400)],
)
def test_real_export_after_the_load_drop_still_starts_the_charge_633(
    export_w, min_charge_power, system_block
):
    """The same load drop ending in a sustained export above PD Min Charge Power
    is a real surplus: whatever stops the kick above must still let this charge
    start within a few seconds."""
    log = _run(
        [2250] * 4 + [export_w] * 10,
        min_charge_power=min_charge_power, system_block=system_block,
    )

    assert log[-1][1] >= max(min_charge_power, 1), (
        f"sustained {export_w} W export never started a charge: {log[4:]}"
    )


def test_direct_tracking_keeps_its_charge_while_the_battery_ramps_down_633():
    """Without PD the order is the measured charge minus the import. A battery
    still ramping down to a 300 W order reads above it, and with a real 400 W
    surplus the meter imports meanwhile. The stop above is for the derivative:
    it must neither hold this order at 300 W nor cut it (capping at order minus
    import would drop it to 100 W, then 50 W)."""
    log = _run(
        [-400] * 5,
        battery_w=[600, 450, 300, 400, 400],
        no_pd_mode_enabled=True, _grid_filter_tau=0.0, previous_power=300.0,
    )

    orders = [order for _grid, order in log]
    assert orders == pytest.approx([400] * 5, abs=2), f"charge not on the surplus: {log}"



SURPLUS_DROP = [-2250] * 4 + [-250] * 10


@pytest.mark.parametrize(
    ("house_w", "kwargs"),
    [
        pytest.param(SURPLUS_DROP, {}, id="charge_blocked_on_the_battery"),
        pytest.param([-250] * 4 + SURPLUS_DROP, {}, id="surplus_lasted_4s"),
        pytest.param(SURPLUS_DROP, {"last_output_sign": 0}, id="no_order_since_restart"),
        pytest.param(
            [-250] * 4 + SURPLUS_DROP, {"system_block": True}, id="time_slot_blocks_charge"
        ),
    ],
)
def test_surplus_dropping_does_not_kick_a_discharge_into_the_export_633(house_w, kwargs):
    log = _run(house_w, charge_blocked=True, **{"last_output_sign": -1, **kwargs})

    discharged = [(grid, order) for grid, order in log if order < 0 and grid < -DEFAULT_PD_DEADBAND]
    assert not discharged, f"discharge ordered while exporting, (grid W, order W): {discharged}"


@pytest.mark.parametrize("system_block", [False, True], ids=["charge_blocked_on_the_battery", "time_slot"])
def test_real_import_after_the_surplus_drop_still_starts_the_discharge_633(system_block):
    log = _run(
        [-2250] * 4 + [300] * 10,
        charge_blocked=True, last_output_sign=-1, system_block=system_block,
    )

    assert log[-1][1] <= -1, f"sustained 300 W import never started a discharge: {log[4:]}"


def test_direct_tracking_keeps_its_discharge_while_the_battery_ramps_down_633():
    """The mirror of the charge case above: a 300 W discharge order, the battery
    still delivering more, a real 400 W load."""
    log = _run(
        [400] * 5,
        charge_blocked=True, last_output_sign=-1,
        battery_w=[-600, -450, -300, -400, -400],
        no_pd_mode_enabled=True, _grid_filter_tau=0.0, previous_power=-300.0,
    )

    orders = [order for _grid, order in log]
    assert orders == pytest.approx([-400] * 5, abs=2), f"discharge not on the load: {log}"


@pytest.mark.parametrize("sign", [1, -1], ids=["new_load", "new_surplus"])
def test_feedforward_is_not_held_while_the_battery_ramps_down_633(sign):
    """An 800 W load arrives with the battery still ramping down from a larger
    discharge (order already 0), so the meter still exports the battery's own
    excess when the step confirms. The feedforward fires once per 10 s: held
    back there, the slow PD covered the load alone (3300 W*s imported against
    680 W*s). Same for a new surplus under a charge ramping down."""
    log = _run(
        [sign * w for w in (300, 300, 800, 800)],
        battery_w=[-sign * w for w in (1200, 1100, 1000, 900)],
        system_block=True, _is_operation_allowed=lambda _is_charging: True,
        last_output_sign=-sign, previous_error=-sign * 1000.0,
    )

    assert -sign * log[-1][1] > 700, f"confirmed 500 W step not ordered: {log}"
