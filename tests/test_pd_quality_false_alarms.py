"""PD control-quality verdict: what the house or a setting does is not bad tuning."""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.omnibattery.sensors.aggregate_sensors import PdControlQualitySensor
from tests.test_control_sample_scheduling import _main_controller, _state
from tests.test_pd_quality_handover import _Clock, _Ctrl


def _polled(errors):
    """Sensor states, read every 30 s, over one meter reading per second."""
    ctrl = _Ctrl()
    sensor = PdControlQualitySensor.__new__(PdControlQualitySensor)
    sensor._controller = ctrl
    states, sign = [], 0
    with _Clock() as clock:
        for i, error in enumerate(errors, 1):
            new = (error > 0) - (error < 0) if abs(error) > ctrl.deadband else sign
            ctrl.update(error, blocked=False, sign_changed=bool(sign) and new != sign)
            sign = new
            clock.now += 1.0
            if i % 30 == 0:
                states.append(sensor.native_value)
    return states


def _swing(amplitude, period, seconds=900):
    return [amplitude * math.sin(2 * math.pi * i / period) for i in range(seconds)]


def test_a_small_swing_around_the_deadband_is_stable():
    assert set(_polled(_swing(60, 15))) == {"stable"}


@pytest.mark.parametrize("amplitude", [300, 1500])
def test_hunting_is_reported_once_it_lasts(amplitude):
    states = _polled(_swing(amplitude, 20))
    assert states[:6] == ["stable"] * 6
    assert set(states[8:]) == {"oscillating"}


def test_a_kettle_is_not_sluggish_tuning():
    assert set(_polled([0] * 120 + [2000] * 5 + [0] * 475)) == {"stable"}


def test_a_loop_that_never_catches_up_is_sluggish():
    states = _polled([400] * 600)
    assert states[0] == "stable" and states[-1] == "sluggish"


def test_a_good_reading_starts_the_count_again():
    # 150 s of hunting, calm, and 150 s more
    calm = [0] * 240
    assert set(_polled(_swing(300, 20, 150) + calm + _swing(300, 20, 150))) == {"stable"}


@pytest.mark.parametrize(("order", "skipped"), [(0.0, True), (-200.0, False)])
def test_an_order_held_at_zero_does_not_count(order, skipped):
    """150 W of import with the batteries waiting on the direction hysteresis."""
    reported_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    controller = _main_controller({"state": _state(150, reported_at)}, [])
    controller._compute_pd_new_power = lambda *_args: order
    calls = []
    controller._update_pd_quality_metrics = (
        lambda error, sign_changed, target, skip: calls.append((error, skip))
    )
    asyncio.run(controller._run_control_cycle(now=reported_at + timedelta(seconds=1)))
    assert calls == [(150.0, skipped)]
