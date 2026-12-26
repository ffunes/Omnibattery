"""Learned sustained charge power per battery (#1021).

Night of 8 Dec 2026 (v2.0.0, Dynamic Pricing): a Zendure SolarFlow 2400 AC
(11.04 kWh) and a Marstek Venus E v3 (5.12 kWh), both configured at 2400 W.
The plan booked 19 quarters for 14.17 kWh. The Temperature Charge Limit held
the Zendure at about 1.8 kW from its first half hour on; the Marstek held about
2.36 kW whenever it was asked for 2400 W and was set to 0 W once a quarter's
target was met. The fleet ended 2.9 kWh short.

The learner records what a battery delivers while it is asked for its full
power, and the planner books the slots with that.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import custom_components.omnibattery as omni_init
from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import (
    CHARGE_EFFICIENCY,
    CHARGE_POWER_LEARN_FLOOR_RATIO,
    CHARGE_POWER_LEARN_MAX_AGE_DAYS,
    CHARGE_POWER_LEARN_MIN_RUNS,
    CHARGE_POWER_LEARN_RUNS_KEPT,
)
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.tracking import charge_power_learner as cpl
from custom_components.omnibattery.tracking.charge_power_learner import (
    ChargePowerLearner,
    ChargeSample,
    planning_power_w,
)

T0 = datetime(2026, 12, 8, 1, 15, tzinfo=timezone.utc)
STEP = timedelta(seconds=10)


@pytest.fixture(autouse=True)
def _fixed_now(monkeypatch):
    """A learner that has not seen a cycle yet ages its runs against now."""
    monkeypatch.setattr(cpl, "_utcnow", lambda: T0 + timedelta(days=1))


def _sample(commanded=2400.0, limit=2400.0, delivered=2360.0, soc=50.0,
            ceiling=95.0, taper=False):
    return ChargeSample(
        commanded_w=commanded,
        limit_w=limit,
        delivered_w=delivered,
        soc=soc,
        ceiling_soc=ceiling,
        in_taper_zone=taper,
    )


class _Clock:
    def __init__(self, start=T0):
        self.now = start

    def tick(self, step=STEP):
        self.now += step
        return self.now


def _run(learner, clock, samples, *, key="bat", configured=2400.0):
    """Feed ``samples`` (one per 10 s) during an active slot."""
    for sample in samples:
        learner.observe(key, clock.tick(), slot_active=True,
                        sample=sample, ceiling_w=configured)


def _close(learner, clock, *, key="bat", configured=2400.0):
    """An hour without a slot closes the run; return what it recorded."""
    result = None
    for _ in range(int(3600 / 60) + 1):
        result = learner.observe(key, clock.tick(timedelta(seconds=60)),
                                 slot_active=False, ceiling_w=configured,
                                 sample=_sample(commanded=0.0))
        if result is not None:
            return result
    return result


def _steady(n, **kwargs):
    return [_sample(**kwargs) for _ in range(n)]


# ----------------------------------------------------------------------
# What counts as a sample
# ----------------------------------------------------------------------


def test_a_full_command_is_within_the_tolerance_of_the_limit():
    assert cpl.is_full_command(2400.0, 2400.0)
    assert cpl.is_full_command(2352.0, 2400.0)  # 2 % of 2400 W = 48 W, 50 W floor
    assert not cpl.is_full_command(2340.0, 2400.0)
    assert not cpl.is_full_command(0.0, 2400.0)
    assert not cpl.is_full_command(1500.0, 2400.0)


def test_the_top_band_is_the_last_five_points_below_the_ceiling():
    assert not cpl.in_top_band(89.9, 95.0)
    assert cpl.in_top_band(90.0, 95.0)
    assert cpl.in_top_band(96.0, None)  # no ceiling known: 100 %
    assert cpl.in_top_band(None, 95.0)  # no SOC: not judged


# ----------------------------------------------------------------------
# Runs
# ----------------------------------------------------------------------


def test_a_steady_run_at_the_temperature_limited_command_records_its_power():
    # The Zendure: the limit itself is derated to 1800 W and it is asked for it.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    _run(learner, clock, _steady(6 * 20, commanded=1800.0, limit=1800.0, delivered=1790.0))

    assert _close(learner, clock) == pytest.approx(1790.0)
    assert [run["w"] for run in learner.runs("bat")] == [1790]


def test_pacing_to_the_quarter_target_does_not_lower_the_learned_power():
    # The Marstek: 2400 W for 10 minutes, then 0 W for 5, four quarters long.
    # Only the time at 2400 W counts, after each command's 30 s ramp.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    quarter = _steady(60, delivered=2360.0) + _steady(30, commanded=0.0, delivered=0.0)
    _run(learner, clock, quarter * 4)

    assert _close(learner, clock) == pytest.approx(2360.0)


def test_a_command_below_the_limit_is_not_sampled():
    # The grid import cap or the phase limit cut the command to 1500 W.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    _run(learner, clock, _steady(6 * 30, commanded=1500.0, delivered=1500.0))

    assert _close(learner, clock) is None
    assert learner.runs("bat") == []


def test_the_top_band_and_the_taper_zone_are_not_sampled():
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    _run(learner, clock, _steady(6 * 30, soc=92.0, delivered=1500.0))
    _run(learner, clock, _steady(6 * 30, taper=True, delivered=200.0))

    assert _close(learner, clock) is None


def test_the_ramp_after_a_new_command_is_not_sampled():
    # 0 W for the first 30 s of each command, then 2400 W.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    burst = _steady(3, delivered=0.0) + _steady(60, delivered=2400.0)
    idle = _steady(3, commanded=0.0, delivered=0.0)
    _run(learner, clock, (burst + idle) * 4)

    assert _close(learner, clock) == pytest.approx(2400.0)


def test_a_sample_without_a_reading_breaks_the_qualifying_time():
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    pattern = _steady(1, delivered=None) + _steady(1, delivered=2400.0)
    _run(learner, clock, pattern * 200)

    # No two qualifying samples are adjacent: no qualifying time at all.
    assert _close(learner, clock) is None


def test_a_run_shorter_than_fifteen_minutes_is_not_recorded():
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    _run(learner, clock, _steady(6 * 14))

    assert _close(learner, clock) is None


def test_slots_less_than_an_hour_apart_are_one_run():
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    _run(learner, clock, _steady(6 * 10, delivered=2000.0))
    for _ in range(40):  # 40 minutes between the slots
        assert learner.observe("bat", clock.tick(timedelta(seconds=60)), slot_active=False,
                               ceiling_w=2400.0, sample=_sample(commanded=0.0)) is None
    _run(learner, clock, _steady(6 * 10, delivered=2200.0))

    # 2 x ~10 min, each without its 30 s ramp: one run near 2100 W.
    assert _close(learner, clock) == pytest.approx(2100.0, abs=15.0)
    assert len(learner.runs("bat")) == 1


# ----------------------------------------------------------------------
# The learned value
# ----------------------------------------------------------------------


def _learner_with_runs(powers, *, configured=2400.0, key="bat"):
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    for power in powers:
        _run(learner, clock, _steady(6 * 20, commanded=configured, limit=configured,
                                     delivered=power), key=key, configured=configured)
        _close(learner, clock, key=key, configured=configured)
    return learner


def test_the_configured_power_stays_until_enough_runs_are_recorded():
    learner = _learner_with_runs([1800.0] * (CHARGE_POWER_LEARN_MIN_RUNS - 1))
    assert learner.learned_w("bat", 2400.0) is None

    learner = _learner_with_runs([1800.0] * CHARGE_POWER_LEARN_MIN_RUNS)
    assert learner.learned_w("bat", 2400.0) == pytest.approx(1800.0)


def test_the_learned_power_is_the_median_of_the_last_runs():
    powers = [500.0, 1700.0, 1800.0, 1750.0, 1820.0, 1790.0, 1810.0, 1780.0]
    learner = _learner_with_runs(powers)

    assert len(learner.runs("bat")) == CHARGE_POWER_LEARN_RUNS_KEPT
    # The first run (500 W) fell out; one odd night does not move the median.
    assert learner.learned_w("bat", 2400.0) == pytest.approx(1790.0)


def test_the_learned_power_stays_between_the_floor_and_the_configured_power():
    learner = _learner_with_runs([300.0] * 3)
    assert learner.learned_w("bat", 2400.0) == pytest.approx(
        CHARGE_POWER_LEARN_FLOOR_RATIO * 2400.0
    )


def test_a_changed_charge_power_starts_the_learning_over_and_back_brings_it_back():
    learner = _learner_with_runs([1800.0] * 3)

    assert learner.learned_w("bat", 2000.0) is None  # learned at 2400 W
    assert learner.learned_w("bat", 2400.0) == pytest.approx(1800.0)
    assert len(learner.runs("bat")) == 3  # nothing deleted


def test_a_ceiling_read_differently_before_the_first_poll_keeps_the_runs():
    # After a restart the ceiling may read the config entry's value for a
    # cycle before the device's; the runs must survive it.
    learner = _learner_with_runs([1800.0] * 3)
    learner.observe("bat", T0 + timedelta(days=9), slot_active=False,
                    sample=None, ceiling_w=2500.0)

    assert learner.learned_w("bat", 2400.0) == pytest.approx(1800.0)


def test_runs_learned_under_a_lower_device_ceiling_are_not_used_once_it_rises():
    # The Zendure app set chargeMaxLimit to 800 W for three nights, then back
    # to 2400 W; Omnibattery's own setting never changed.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    for _ in range(3):
        for sample in _steady(6 * 20, commanded=800.0, limit=800.0, delivered=790.0):
            learner.observe("bat", clock.tick(), slot_active=True,
                            sample=sample, ceiling_w=800.0)
        _close(learner, clock)

    assert learner.measured_w("bat", 800.0) == pytest.approx(790.0)
    assert learner.measured_w("bat", 2400.0) is None
    assert learner.learned_w("bat", 2400.0) is None
    assert learner.runs("bat")[0]["ceiling_w"] == 800


def test_runs_without_a_recorded_ceiling_are_clamped_to_the_present_one():
    learner = ChargePowerLearner(None, "e")
    learner._states["bat"] = cpl._BatteryState(
        runs=[{"w": 1800}, {"w": 1800}, {"w": 1800}]
    )
    assert learner.measured_w("bat", 1500.0) == pytest.approx(1500.0)
    assert learner.learned_w("bat", 1500.0) is None  # holds its full 1500 W
    assert learner.learned_w("bat", 2400.0) == pytest.approx(1800.0)


def test_a_command_ramped_up_in_small_steps_still_settles_first():
    # 0 -> 2400 W in 40 W steps, one per 10 s; the battery follows 20 s late.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    ramp = [40.0 * (i + 1) for i in range(60)]
    samples = [
        _sample(commanded=c, limit=2400.0, delivered=max(0.0, c - 80.0)) for c in ramp
    ] + _steady(6 * 20, delivered=2400.0)
    _run(learner, clock, samples)

    # Only the steady 2400 W counts: the settle restarted near the top.
    assert _close(learner, clock) == pytest.approx(2400.0)


def test_the_temperature_limit_moving_the_command_a_few_watts_keeps_sampling():
    # 1800, 1786, 1800, 1772 W ... as the internal temperature wobbles.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    wobble = [1800.0, 1786.0, 1800.0, 1772.0]
    samples = [
        _sample(commanded=wobble[i % 4], limit=wobble[i % 4], delivered=1780.0)
        for i in range(6 * 20)
    ]
    _run(learner, clock, samples)

    # Only the first command's 30 s ramp is left out: 116 of 119 intervals.
    assert _close(learner, clock) == pytest.approx(1780.0)
    assert learner.runs("bat")[0]["minutes"] == round(1160 / 60)


def _temperature_limited_w(celsius):
    """The Temperature Charge Limit at 45 degC, band 10, floor 40 %, on 2400 W."""
    return 2400.0 * (1.0 - 0.6 * max(0.0, celsius - 45.0) / 10.0)


def test_a_one_degree_sensor_flipping_under_the_limit_keeps_sampling():
    """Night of 13 Dec 2026: the Zendure's internal temperature flipped between
    47, 48 and 49 degC about every 17 s for three hours, each flip moving its
    limit by 144 W. The learner samples before the cycle's write, so the
    command trails its limit by one cycle. With every flip restarting the
    settle the run kept 86 of its minutes, mostly the cool start."""
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    temperatures = [47, 47, 48, 48, 49, 48, 47, 48, 49, 49, 48, 47]
    previous_limit = _temperature_limited_w(temperatures[0])
    samples = []
    for i in range(6 * 60 * 3):
        limit = _temperature_limited_w(temperatures[(i // 2) % len(temperatures)])
        samples.append(_sample(commanded=previous_limit, limit=limit,
                               delivered=previous_limit - 20.0))
        previous_limit = limit
    _run(learner, clock, samples)

    power = _close(learner, clock)
    # All but the first settle counts, the lag cycles at what was delivered:
    # the mean delivery of the run, 1960 W.
    assert learner.runs("bat")[0]["minutes"] >= 175
    assert power == pytest.approx(1960.0, abs=5.0)


def test_a_command_cut_below_its_limit_is_not_taken_for_the_lag():
    # The grid import cap trims 2400 to 2000 W once a minute for one cycle.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    minute = _steady(5, delivered=2400.0) + _steady(
        1, commanded=2000.0, delivered=1000.0
    )
    _run(learner, clock, minute * 30)

    assert _close(learner, clock) == pytest.approx(2400.0)


def test_a_large_step_still_waits_out_its_ramp():
    # The limit released from 1200 to 2400 W; the battery needs 30 s to follow.
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    held = _steady(120, commanded=1200.0, limit=1200.0, delivered=1200.0)
    ramp = _steady(3, delivered=0.0)
    released = _steady(120, delivered=2400.0)
    _run(learner, clock, held + ramp + released)

    # 116 intervals at 1200 W and 119 at 2400 W; the ramp's 0 W never counts.
    assert _close(learner, clock) == pytest.approx((116 * 1200 + 119 * 2400) / 235)


def test_a_derate_that_ends_is_unlearned_within_four_runs():
    # Limit raised (45 °C) or a warmer room: the battery holds 2360 W again.
    learner = _learner_with_runs([1800.0] * 7 + [2360.0] * 4)
    assert learner.measured_w("bat", 2400.0) == pytest.approx(2360.0)
    assert learner.learned_w("bat", 2400.0) is None  # the configured power again


class _FakeStore:
    def __init__(self, data):
        self.data = data
        self.saved = None

    async def async_load(self):
        return self.data

    def async_delay_save(self, func, _delay):
        self.saved = func()


async def test_the_runs_survive_a_restart():
    learner = _learner_with_runs([1800.0, 1810.0, 1790.0])
    store = _FakeStore(None)
    learner._store = store
    learner._schedule_save()

    restored = ChargePowerLearner(None, "e")
    restored._store = _FakeStore(store.saved)
    await restored.async_setup()

    assert restored.learned_w("bat", 2400.0) == pytest.approx(1800.0)


async def test_a_damaged_store_is_ignored():
    learner = ChargePowerLearner(None, "e")
    learner._store = _FakeStore({
        "bat": {"runs": [{"w": "x"}, None, {"w": 1800}]},
        "other": {"runs": 5},
        "x": 3,
    })
    await learner.async_setup()

    assert [run["w"] for run in learner.runs("bat")] == [1800]
    assert learner.runs("other") == []


# ----------------------------------------------------------------------
# The planner
# ----------------------------------------------------------------------


def _battery(name, configured):
    return SimpleNamespace(
        name=name,
        device_key=name,
        battery_manual_mode_enabled=False,
        effective_max_charge_power=configured,
        max_charge_power=configured,
    )


def _learned(**powers):
    learner = ChargePowerLearner(None, "e")
    for key, power in powers.items():
        source = _learner_with_runs([power] * 3, key=key)
        learner._states[key] = source._states[key]
    return learner


def test_the_planning_power_is_the_lower_of_configured_and_learned():
    learner = _learned(zendure=1800.0)
    assert planning_power_w(learner, _battery("zendure", 2400)) == 1800.0
    assert planning_power_w(learner, _battery("venus", 2400)) == 2400.0  # nothing learned
    assert planning_power_w(None, _battery("zendure", 2400)) == 2400.0


def test_the_planning_capacity_sums_the_learned_powers():
    controller = ChargeDischargeController.__new__(ChargeDischargeController)
    controller.enable_system_power_limits = False
    controller.system_max_charge_power = 0
    controller._charge_power_learner = _learned(zendure=1800.0, venus=2360.0)
    fleet = [_battery("zendure", 2400), _battery("venus", 2400)]

    # The Venus' 2360 W is within 10 % of its 2400 W: it keeps 2400 W.
    assert controller._effective_system_capacity(fleet, True, planning=True) == 4200
    assert controller._effective_system_capacity(
        fleet, True, planning=True, learned=False
    ) == 4800


def test_the_night_of_8_december_books_enough_quarters():
    """Room to the 95 % ceiling from 10 %: Marstek 0.85 x 5.12 = 4.352 kWh,
    Zendure 0.85 x 11.04 = 9.384 kWh, 13.736 kWh in all.

    Configured, 2.4 kW each: the Zendure alone sets the time, 9.384 / 2.4 =
    3.910 h, so the fleet averages 13.736 / 3.910 = 3.513 kW; at the charge
    efficiency a quarter stores 3.513 x 0.25 x 0.85 = 0.747 kWh: 18.4, 19
    quarters (as booked that night).

    Learned, Zendure 1.80 kW (the Marstek's 2.36 kW is within 10 % of its
    2.4 kW and keeps 2.4; the Zendure sets the time either way): 9.384 / 1.8 =
    5.213 h, 13.736 / 5.213 = 2.635 kW, 0.560 kWh a quarter: 24.5, 25 quarters."""
    rooms = [4.352, 9.384]
    fleet = [_battery("venus", 2400), _battery("zendure", 2400)]

    configured = PricingManager(SimpleNamespace(), SimpleNamespace())
    learned = PricingManager(
        SimpleNamespace(),
        SimpleNamespace(_charge_power_learner=_learned(zendure=1800.0, venus=2360.0)),
    )

    plain_kw = configured._fleet_charge_power_kw(fleet, rooms, sum(rooms))
    learned_kw = learned._fleet_charge_power_kw(fleet, rooms, sum(rooms))

    assert plain_kw == pytest.approx(13.736 / (9.384 / 2.4), rel=1e-6)
    assert learned_kw == pytest.approx(13.736 / (9.384 / 1.8), rel=1e-6)
    quarters = lambda kw: -(-sum(rooms) // (kw * 0.25 * CHARGE_EFFICIENCY))  # noqa: E731
    assert quarters(plain_kw) == 19
    assert quarters(learned_kw) == 25


def test_the_weekly_curve_takes_the_lower_of_temperature_limit_and_learned():
    coordinator = _battery("zendure", 2400.0)
    coordinator.full_charge_voltage_taper_enabled = False
    coordinator.data = {"battery_soc": 4.0, "battery_total_energy": 11.04}
    controller = SimpleNamespace(
        coordinators=[coordinator],
        max_contracted_power=20000,
        max_charge_capacity=2400.0,
        _charge_power_learner=_learned(zendure=1800.0),
    )
    manager = PricingManager(SimpleNamespace(), controller)

    [(_gap, _tail, power_w, tail_power_w)] = list(manager._weekly_tails())
    assert power_w == 1800.0
    assert tail_power_w == 1200.0  # half the rated power, unchanged


# ----------------------------------------------------------------------
# The controller's samples
# ----------------------------------------------------------------------


def _controller_for_samples(monkeypatch, coordinator, *, limit, slot_active=True):
    monkeypatch.setattr(omni_init, "control_vmax", lambda _c: None)
    monkeypatch.setattr(omni_init, "cell_voltage_profile", lambda _c: None)
    controller = ChargeDischargeController.__new__(ChargeDischargeController)
    controller.coordinators = [coordinator]
    controller._current_price_slot_active = slot_active
    controller._charge_engage_started = {}
    controller._battery_charge_limit_before_slot = lambda _c: limit
    controller._normal_balance_voltage_tapered = {}
    controller._is_battery_manual_owned = lambda _c: False
    controller._charge_power_learner = ChargePowerLearner(None, "e")
    controller.enable_system_power_limits = False
    controller.system_max_charge_power = 0
    controller.system_max_discharge_power = 0
    controller._refresh_effective_system_capacities = lambda: None
    return controller


class _Coordinator(SimpleNamespace):
    __hash__ = object.__hash__  # a dict key, as the real coordinator


def _coordinator(commanded, battery_power, soc=50.0):
    return _Coordinator(
        name="zendure",
        device_key="zendure",
        effective_max_charge_power=2400,
        max_charge_power=2400,
        max_soc=95,
        commanded_charge_power=commanded,
        capabilities=SimpleNamespace(engage_grace_s=None),
        data={"battery_power": battery_power, "battery_soc": soc},
    )


def test_the_controller_samples_the_command_limit_and_delivery(monkeypatch):
    coordinator = _coordinator(1800, 1785.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=1800)

    sample = controller._charge_power_sample(coordinator, coordinator.data, T0)

    assert sample == ChargeSample(
        commanded_w=1800.0, limit_w=1800.0, delivered_w=1785.0,
        soc=50.0, ceiling_soc=95, in_taper_zone=False,
    )


@pytest.mark.parametrize(("weekly", "ceiling"), [(True, 100.0), (False, 95.0)])
def test_the_top_band_is_measured_to_the_ceiling_of_the_run(monkeypatch, weekly, ceiling):
    """During a Weekly Full Charge the battery charges to 100 %, not to its
    95 % max_soc: 92 % is not yet its top band."""
    coordinator = _coordinator(2400, 2360.0, soc=92.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=2400)
    controller._weekly_charge_mgr = SimpleNamespace(
        is_active=lambda: weekly, skips=lambda _c: False,
    )

    sample = controller._charge_power_sample(coordinator, coordinator.data, T0)

    assert sample.ceiling_soc == ceiling
    assert cpl.in_top_band(sample.soc, sample.ceiling_soc) is not weekly


def test_a_battery_within_its_engage_grace_has_no_delivery(monkeypatch):
    coordinator = _coordinator(2400, 0.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=2400)
    controller._charge_engage_started[coordinator] = T0 - timedelta(seconds=10)

    sample = controller._charge_power_sample(coordinator, coordinator.data, T0)

    assert sample.delivered_w is None


def test_the_control_cycle_feeds_the_learner(monkeypatch):
    coordinator = _coordinator(1800, 1790.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=1800)
    clock = _Clock()
    monkeypatch.setattr(omni_init.dt_util, "utcnow", lambda: clock.now)

    for _ in range(6 * 20):
        clock.tick()
        controller._observe_charge_power()
    controller._current_price_slot_active = False
    for _ in range(61):
        clock.tick(timedelta(seconds=60))
        controller._observe_charge_power()

    assert [run["w"] for run in controller._charge_power_learner.runs("zendure")] == [1790]


def test_the_summary_names_the_planned_and_learned_power():
    learner = _learned(zendure=1800.0)
    summary = learner.summary([_battery("zendure", 2400), _battery("venus", 2400)])

    assert summary["zendure"]["planning_w"] == 1800
    assert summary["zendure"]["learned_w"] == 1800
    assert len(summary["zendure"]["runs"]) == 3
    assert summary["venus"] == {"planning_w": 2400, "learned_w": None, "runs": []}


def test_a_latched_software_taper_is_not_sampled(monkeypatch):
    # The top cell fell below the entry voltage, the 200 W latch holds until
    # the exit voltage: limit 200 W, command 200 W, still the taper.
    coordinator = _coordinator(200, 196.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=200)
    controller._normal_balance_voltage_tapered[coordinator] = True

    sample = controller._charge_power_sample(coordinator, coordinator.data, T0)

    assert sample.in_taper_zone


def test_a_command_capped_by_a_time_slot_override_is_not_full(monkeypatch):
    # The slot caps the charge at 1200 W; the limit before the slot is 2400 W.
    coordinator = _coordinator(1200, 1195.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=2400)

    sample = controller._charge_power_sample(coordinator, coordinator.data, T0)

    assert sample.limit_w == 2400.0
    assert not cpl.is_full_command(sample.commanded_w, sample.limit_w)


def test_a_failing_sample_does_not_stop_the_control_cycle(monkeypatch):
    coordinator = _coordinator(1800, 1790.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=1800)

    def _broken(_c):
        raise RuntimeError("driver")

    controller._battery_charge_limit_before_slot = _broken
    controller._observe_charge_power()  # no exception


@pytest.mark.parametrize("attribute", ["is_available", "last_update_success"])
def test_kept_data_of_an_unreachable_battery_is_not_sampled(monkeypatch, attribute):
    coordinator = _coordinator(1800, 1790.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=1800)
    seen = []
    controller._charge_power_learner = SimpleNamespace(
        observe=lambda *_a, sample=None, **_k: seen.append(sample)
    )
    controller._observe_charge_power()
    setattr(coordinator, attribute, False)
    controller._observe_charge_power()

    assert seen[0] is not None and seen[1] is None


def test_a_battery_that_holds_its_power_but_reports_its_cells_keeps_it():
    # The Venus reports its cells' power: 2250 W while 2400 W cross its AC port.
    learner = _learner_with_runs([2250.0] * 3)

    assert learner.measured_w("bat", 2400.0) == pytest.approx(2250.0)
    assert learner.learned_w("bat", 2400.0) is None
    assert planning_power_w(learner, _battery("bat", 2400)) == 2400.0


def test_runs_older_than_the_age_limit_no_longer_count():
    learner = _learner_with_runs([1800.0] * 3)
    last = datetime.fromisoformat(learner.runs("bat")[-1]["at"])

    learner.observe("bat", last + timedelta(days=CHARGE_POWER_LEARN_MAX_AGE_DAYS - 1),
                    slot_active=False, sample=None, ceiling_w=2400.0)
    assert learner.learned_w("bat", 2400.0) == pytest.approx(1800.0)

    learner.observe("bat", last + timedelta(days=CHARGE_POWER_LEARN_MAX_AGE_DAYS + 1),
                    slot_active=False, sample=None, ceiling_w=2400.0)
    assert learner.learned_w("bat", 2400.0) is None
    assert len(learner.runs("bat")) == 3  # kept, only not used


def test_a_long_night_outweighs_short_midday_charges():
    learner = ChargePowerLearner(None, "e")
    learner._states["bat"] = cpl._BatteryState(runs=[
        {"w": 2300, "minutes": 15},
        {"w": 1800, "minutes": 240},
        {"w": 2300, "minutes": 20},
    ])
    # The plain median would be 2300 W.
    assert learner.learned_w("bat", 2400.0) == pytest.approx(1800.0)


def test_the_driver_engage_grace_extends_the_settle():
    learner, clock = ChargePowerLearner(None, "e"), _Clock()
    slow = [
        ChargeSample(commanded_w=2400.0, limit_w=2400.0,
                     delivered_w=(600.0 if i < 6 else 2400.0),
                     soc=50.0, ceiling_soc=95.0, settle_s=65.0)
        for i in range(6 * 20)
    ]
    _run(learner, clock, slow)

    # The first 60 s at 600 W fall inside the 65 s settle.
    assert _close(learner, clock) == pytest.approx(2400.0)


@pytest.mark.parametrize("owner", [
    "manual_mode", "manual_slot", "rs485_off", "backup", "non_responsive",
])
def test_a_battery_driven_by_something_else_is_not_sampled(monkeypatch, owner):
    coordinator = _coordinator(2400, 0.0)
    controller = _controller_for_samples(monkeypatch, coordinator, limit=2400)
    if owner == "manual_mode":
        controller.manual_mode_enabled = True
    elif owner == "manual_slot":
        controller._manual_slot_owned = {coordinator}
    elif owner == "rs485_off":
        coordinator.rs485_user_disabled = True
    elif owner == "backup":
        controller._backup_cooldown_until = {coordinator: T0 + timedelta(days=99)}
        monkeypatch.setattr(omni_init.dt_util, "utcnow", lambda: T0)
    else:
        controller._non_responsive = SimpleNamespace(is_excluded=lambda c: c is coordinator)
    seen = []
    controller._charge_power_learner = SimpleNamespace(
        observe=lambda *_a, sample=None, **_k: seen.append(sample)
    )

    controller._observe_charge_power()

    assert seen == [None]


def test_no_sample_is_built_outside_a_grid_charge_slot(monkeypatch):
    coordinator = _coordinator(2400, 2390.0)
    controller = _controller_for_samples(
        monkeypatch, coordinator, limit=2400, slot_active=False
    )
    built = []
    controller._charge_power_sample = lambda *a: built.append(a)

    controller._observe_charge_power()

    assert built == []


def test_the_solar_headroom_plan_keeps_the_configured_power():
    engine = PricingManager.__new__(PricingManager)
    engine._controller = SimpleNamespace(
        planning_charge_capacity=4200, configured_charge_capacity=4800,
        max_charge_capacity=1614,
    )
    assert engine._configured_charge_capacity() == 4800
    assert engine._planning_charge_capacity() == 4200


# ----------------------------------------------------------------------
# Solar surplus keeps the configured power in the optimizer model
# ----------------------------------------------------------------------


def _solar_request(solar_kw):
    from custom_components.omnibattery.pricing import PriceSlot
    from custom_components.omnibattery.pricing.chronological import (
        ChronologicalEvaluationRequest,
        EnergyInterval,
    )

    start = datetime(2026, 12, 17, 11, 0)
    q = timedelta(minutes=15)
    return ChronologicalEvaluationRequest(
        now=start,
        horizon_end=start + 4 * q,
        intervals=tuple(
            EnergyInterval(start + i * q, start + (i + 1) * q, 0.1, 0.9)
            for i in range(4)
        ),
        price_slots=(PriceSlot(start, start + 4 * q, 0.2),),
        total_required_kwh=0.0,
        effective_power_kw=1.8,
        solar_charge_power_kw=solar_kw,
        headroom_kwh=10.0,
    )


def test_solar_stores_at_the_configured_power_and_slots_charge_at_the_learned():
    """ffunes on #1040: the learned power capped the surplus the plan lets
    the battery store as well. That power is measured over hours of grid
    charge at full power; a varying surplus, mostly below it, warms the packs
    less. The slot's grid charge keeps the learned 1.8 kW, the sun the
    configured 2.4 kW."""
    from custom_components.omnibattery.pricing import optimizer as opt
    from custom_components.omnibattery.pricing.battery_model import BatteryModel

    [(_slot, quarters, _ends)] = opt._slot_groups(_solar_request(2.4))
    quarter = quarters[0]
    assert quarter.charge_kwh == pytest.approx(0.6)
    assert quarter.slot_kwh == pytest.approx(0.45)

    model = BatteryModel(capacity_kwh=20.0, round_trip_efficiency=0.81)
    assert model.charge_rate(quarter) == pytest.approx(0.45 * 0.9)
    # 0.8 kWh of surplus in the quarter: 0.6 of it stored, not 0.45.
    stored, _cost = model.normal_step(quarter, 5.0)
    assert float(stored) - 5.0 == pytest.approx(0.6 * 0.9)


def test_without_a_learned_derate_the_quarters_are_unchanged():
    from custom_components.omnibattery.pricing import optimizer as opt

    [(_slot, quarters, _ends)] = opt._slot_groups(_solar_request(None))
    assert quarters[0].charge_kwh == pytest.approx(0.45)
    assert quarters[0].slot_charge_kwh is None
    assert quarters[0].slot_kwh == pytest.approx(0.45)


def test_the_fleet_power_for_the_sun_ignores_the_learned_power():
    rooms = [4.352, 9.384]
    fleet = [_battery("venus", 2400), _battery("zendure", 2400)]
    engine = PricingManager(
        SimpleNamespace(),
        SimpleNamespace(_charge_power_learner=_learned(zendure=1800.0)),
    )
    assert engine._fleet_charge_power_kw(
        fleet, rooms, sum(rooms), learned=False
    ) == pytest.approx(13.736 / (9.384 / 2.4), rel=1e-6)
    assert engine._fleet_charge_power_kw(
        fleet, rooms, sum(rooms)
    ) == pytest.approx(13.736 / (9.384 / 1.8), rel=1e-6)


@pytest.mark.parametrize("learned", [False, True])
def test_the_engine_hands_the_optimizer_the_configured_power_for_the_sun(
    monkeypatch, learned
):
    from tests import test_predictive_scenarios as h

    real_controller = h._controller

    def controller(scenario):
        c = real_controller(scenario)
        # The fleet's power, not the grid import cap, sets the charge.
        c.max_contracted_power = 100_000
        if learned:
            configured = [b.max_charge_power for b in c.coordinators]
            keys = {
                b.device_key: 0.75 * float(b.max_charge_power) for b in c.coordinators
            }
            c._charge_power_learner = _learned(**keys)
            c.configured_charge_capacity = sum(configured)
            c.planning_charge_capacity = 0.75 * sum(configured)
        return c

    monkeypatch.setattr(h, "_controller", controller)
    scenario = h.load_scenario(h.SCENARIO_DIR / "834-midnight-reevaluation.json")
    request = h._run_engine(scenario, monkeypatch).request
    if not learned:
        assert request.solar_charge_power_kw is None
        return
    assert request.solar_charge_power_kw is not None
    assert request.effective_power_kw == pytest.approx(
        0.75 * request.solar_charge_power_kw, rel=1e-6
    )
