"""Extra household consumption the user announces for one day.

It feeds the forecast the planners read and never the learned consumption.
"""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.omnibattery import (
    SET_EXTRA_CONSUMPTION_SCHEMA,
    _async_register_services,
)
from custom_components.omnibattery.const import DOMAIN
from custom_components.omnibattery.control.charge_order import charge_outlook_kwh
from custom_components.omnibattery.sensor import ConsumptionProfileSensor
from custom_components.omnibattery.tracking.consumption_tracker import ConsumptionTracker
from tests import test_charge_order as O
from tests import test_energy_projection as P
from tests import test_excluded_demand_claim as C
from tests import test_predictive_scenarios as T
from tests.test_consumption_profile import _day, _profile
from tests.test_consumption_tracker import _FakeConsumptionStore
from tests.test_pricing_engine import _controller as _pricing_controller
from tests.test_pricing_engine import _mgr
from tests.test_solar_margin_learned import _Services

MADRID = ZoneInfo("Europe/Madrid")
TODAY = date(2026, 12, 23)
PARTY = date(2026, 12, 24)
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=MADRID)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(dt_util, "now", lambda *_a: NOW)


def _tracker(*, vacation=False):
    """The real tracker on a learned day of 0.1 kWh per quarter (9.6 kWh), with
    the 20:00-22:00 dinner at three times that (11.2 kWh in all)."""
    days = {}
    for age in range(1, 22):
        day = _day(TODAY - timedelta(days=age), 0.1)
        day.energy_kwh[80:88] = [0.3] * 8
        days[day.local_date] = day
    tracker = ConsumptionTracker.__new__(ConsumptionTracker)
    tracker._consumption_profile = tracker.consumption_profile = _profile(days)
    tracker._consumption_store = _FakeConsumptionStore({})
    tracker._vacation_periods = []
    tracker._vacation_nights = [
        {"date": "2026-12-22", "energy_kwh": 0.8, "coverage_s": 14400.0}
    ]
    tracker._controller = SimpleNamespace(
        vacation_mode_enabled=vacation,
        _daily_consumption_history=[(TODAY - timedelta(days=1), 11.2)],
        _daily_grid_at_min_soc_kwh=0.0,
        _charge_delay_forecast_cache=4.0,
        invalidated=[],
    )
    tracker._controller.invalidate_predictive_plan = tracker._controller.invalidated.append
    tracker._controller._consumption_tracker = tracker
    return tracker


def _announce(tracker, start, end, kwh):
    asyncio.run(tracker.async_set_extra_consumption(start, end, kwh))


def _kwh(tracker, start, end):
    return tracker.forecast_consumption_between(start, end).energy_kwh


def test_the_whole_day_takes_the_usual_shape_and_only_that_day_changes():
    tracker = _tracker()
    usual = tracker.forecast_consumption_for_date(PARTY)
    assert usual.source == "profile" and usual.energy_kwh == pytest.approx(11.2)

    _announce(tracker, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), 5.0)

    party = tracker.forecast_consumption_for_date(PARTY)
    assert party.energy_kwh == pytest.approx(16.2)
    assert party.extra_kwh == pytest.approx(5.0)
    assert [now / before for now, before in zip(party.intervals_kwh, usual.intervals_kwh)] == (
        pytest.approx([16.2 / 11.2] * 96)
    )
    for other in (TODAY, PARTY + timedelta(days=1)):
        assert tracker.forecast_consumption_for_date(other).energy_kwh == pytest.approx(11.2)


def test_the_extra_stays_inside_its_hours_and_runs_out_with_them():
    tracker = _tracker()
    _announce(tracker, _at(PARTY, 20), _at(PARTY, 22), 4.0)

    party = tracker.forecast_consumption_for_date(PARTY)
    assert party.intervals_kwh[79] == pytest.approx(0.1)
    assert party.intervals_kwh[80:88] == pytest.approx([0.8] * 8)
    assert party.intervals_kwh[88] == pytest.approx(0.1)
    # At 21:07:30 half a quarter and three whole ones are left: 7/16 of it.
    late = tracker.forecast_consumption_between(
        _at(PARTY, 21, 7) + timedelta(seconds=30), _at(PARTY + timedelta(days=1), 0)
    )
    assert late.extra_kwh == pytest.approx(4.0 * 3.5 / 8)
    # The dated shape keeps the whole quarter: the planner takes its own share.
    assert late.intervals_by_date[PARTY][84] == pytest.approx(0.8)
    assert _kwh(tracker, _at(PARTY, 22), _at(PARTY, 23)) == pytest.approx(0.4)


def test_a_dinner_past_midnight_lands_on_both_dates():
    tracker = _tracker()
    next_day = PARTY + timedelta(days=1)
    _announce(tracker, _at(PARTY, 23), _at(next_day, 1), 2.0)

    # Naive bounds are what the control plan passes.
    night = tracker.forecast_consumption_between(
        datetime(2026, 12, 24, 18), datetime(2026, 12, 25, 8)
    )
    assert night.extra_kwh == pytest.approx(2.0)
    assert sum(night.intervals_by_date[PARTY][92:96]) == pytest.approx(0.4 + 1.0)
    assert sum(night.intervals_by_date[next_day][0:4]) == pytest.approx(0.4 + 1.0)


def test_the_extra_adds_to_the_vacation_baseline():
    tracker = _tracker(vacation=True)  # 0.2 kW: 4.8 kWh a day
    _announce(tracker, _at(PARTY, 20), _at(PARTY, 22), 4.0)

    span = tracker.forecast_consumption_between(_at(TODAY, 18), _at(PARTY, 23))
    assert span.source == "vacation_baseline"
    assert span.energy_kwh == pytest.approx(0.2 * 29 + 4.0)
    assert span.intervals_by_date[TODAY][80] == pytest.approx(0.05)
    assert span.intervals_by_date[PARTY][80] == pytest.approx(0.55)


def test_learning_never_sees_the_extra():
    tracker = _tracker()
    history = list(tracker._controller._daily_consumption_history)
    _announce(tracker, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), 50.0)

    assert tracker._controller._daily_consumption_history == history
    assert tracker.get_avg_daily_consumption() == pytest.approx(11.2)
    assert tracker._consumption_profile.forecast_energy_between(
        _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), fallback="legacy_daily"
    ).energy_kwh == pytest.approx(11.2)


def test_the_extra_survives_a_restart_and_expires(monkeypatch):
    tracker = _tracker()
    _announce(tracker, _at(PARTY, 20), _at(PARTY, 22), 4.0)
    assert tracker._controller._charge_delay_forecast_cache is None

    restarted = _tracker()
    restarted._consumption_store = _FakeConsumptionStore(tracker._consumption_store._data)
    assert asyncio.run(restarted.load_consumption_history()) is True
    assert restarted.forecast_consumption_for_date(PARTY).extra_kwh == pytest.approx(4.0)

    monkeypatch.setattr(dt_util, "now", lambda *_a: _at(PARTY, 22, 1))
    assert restarted.pending_extra_consumption() == {}
    asyncio.run(restarted.save_consumption_history())
    assert restarted._consumption_store._data["extra_consumption"] == []


# ----------------------------------------------------------------------
# The action
# ----------------------------------------------------------------------

def _call(tracker, **fields):
    hass = SimpleNamespace(
        data={DOMAIN: {"entry": {"controller": tracker._controller}}}, services=_Services()
    )
    _async_register_services(hass)
    data = SET_EXTRA_CONSUMPTION_SCHEMA(fields)
    asyncio.run(
        hass.services.handlers[(DOMAIN, "set_extra_consumption")](SimpleNamespace(data=data))
    )
    return list(tracker._extra_consumption.values())


def test_the_action_replaces_and_removes_the_extra_of_its_day():
    tracker = _tracker()
    whole_day = (_at(PARTY, 0), _at(PARTY + timedelta(days=1), 0))
    assert _call(tracker, date="2026-12-24", energy_kwh=5) == [(*whole_day, 5.0)]
    assert _call(tracker, date="2026-12-24", energy_kwh=3) == [(*whole_day, 3.0)]
    assert len(_call(tracker, date="2026-12-31", energy_kwh=8)) == 2
    assert [extra[2] for extra in _call(tracker, date="2026-12-24", energy_kwh=0)] == [8.0]
    assert len(tracker._controller.invalidated) == 4  # each one re-plans


def test_the_action_today_counts_from_now_on():
    midnight = _at(PARTY, 0)
    assert _call(_tracker(), date="2026-12-23", energy_kwh=5) == [(NOW, midnight, 5.0)]
    # A start already gone by is the user's: part of that energy is spent.
    assert _call(
        _tracker(), date="2026-12-23", energy_kwh=5, start_time="10:00", end_time="14:00"
    ) == [(_at(TODAY, 10), _at(TODAY, 14), 5.0)]


def test_an_end_before_the_start_is_the_next_day():
    assert _call(
        _tracker(), date="2026-12-31", energy_kwh=5, start_time="21:00", end_time="02:00"
    ) == [(_at(date(2026, 12, 31), 21), _at(date(2027, 1, 1), 2), 5.0)]


@pytest.mark.parametrize("fields", [
    {"date": "2026-12-22"},
    {"date": "2026-12-23", "end_time": "10:00"},
])
def test_the_action_rejects_hours_already_gone(fields):
    tracker = _tracker()
    with pytest.raises(ServiceValidationError):
        _call(tracker, energy_kwh=5, **fields)
    assert tracker._extra_consumption == {}


@pytest.mark.parametrize("kwh", [-1, 101, float("nan"), "much"])
def test_the_action_rejects_a_wrong_energy(kwh):
    with pytest.raises(vol.Invalid):
        SET_EXTRA_CONSUMPTION_SCHEMA({"date": "2026-12-24", "energy_kwh": kwh})


# ----------------------------------------------------------------------
# The readers that start from the daily average
# ----------------------------------------------------------------------

def test_the_dc_priority_counts_the_extra_before_sunset(monkeypatch):
    O._at(monkeypatch, 8)
    controller = O._controller([
        O._battery("Marstek", capacity=10.0, soc=0, limit_w=2500),
        O._battery("Huawei", capacity=10.0, soc=0, limit_w=7000, dc_coupled=True),
    ], forecast=20.0, avg_consumption=12.0)
    before = charge_outlook_kwh(controller)[0]
    controller._consumption_tracker.forecast_consumption_between = (
        lambda start, end: SimpleNamespace(extra_kwh=1.5)
    )
    assert charge_outlook_kwh(controller)[0] == pytest.approx(before - 1.5)


def test_the_daily_evaluation_adds_the_extra_to_an_unlearned_day():
    def _expected(extra):
        controller = C._ctrl(consumption=8.0)
        tracker = controller._consumption_tracker
        tracker.consumption_profile = SimpleNamespace(_timezone=lambda: MADRID)
        tracker.forecast_consumption_between = lambda *_a, **_k: SimpleNamespace(
            mature=False, source="legacy_daily", energy_kwh=9.5 + extra, extra_kwh=extra
        )
        controller._pricing_mgr = SimpleNamespace(
            energy_horizon_end=lambda now: now + timedelta(days=1, hours=8)
        )
        return C._run(controller)["avg_consumption_kwh"]

    assert _expected(0.0) == pytest.approx(8.0)
    assert _expected(5.0) == pytest.approx(13.0)


def test_a_new_extra_drops_the_cached_projection(monkeypatch):
    scenario = P._sunny_scenario()
    controller, manager = P._build(scenario, monkeypatch)
    end = manager.energy_horizon_end(scenario.now)
    controller._consumption_tracker._extra_consumption = {}
    first = manager.energy_projection(scenario.now, end)
    assert manager.energy_projection(scenario.now, end) is first
    controller._consumption_tracker._extra_consumption = {PARTY: (NOW, NOW, 5.0)}
    assert manager.energy_projection(scenario.now, end) is not first


def test_the_forecast_sensor_shows_the_pending_extras():
    tracker = _tracker()
    _announce(tracker, _at(TODAY, 20), _at(TODAY, 22), 4.0)
    tracker._consumption_profile._today = lambda: TODAY
    sensor = ConsumptionProfileSensor(tracker._controller)
    assert sensor.native_value == pytest.approx(15.2)
    assert sensor.extra_state_attributes["extra_consumption"] == [{
        "start": "2026-12-23T20:00:00+01:00",
        "end": "2026-12-23T22:00:00+01:00",
        "energy_kwh": 4.0,
    }]


def test_the_live_correction_leaves_the_extra_alone():
    """Without a learned profile the rest of the day is reconciled with the
    daily average, which knows nothing of the extra: it took part of it back."""
    async def average():
        return 20.0

    async def decide(**overrides):
        return {"should_charge": False}

    def _remaining(extra):
        now = datetime(2026, 8, 11, 12, 0)
        ctrl = _pricing_controller(
            _daily_home_energy_date=now.date(),
            _daily_home_energy_kwh=10.0,
            _consumption_tracker=SimpleNamespace(
                consumption_profile=SimpleNamespace(_timezone=lambda: None),
                get_dynamic_base_consumption=average,
                calculate_sunrise=lambda for_date=None: 6.0,
                forecast_consumption_between=lambda *_a, **_k: SimpleNamespace(
                    energy_kwh=15.0 + extra, extra_kwh=extra, source="legacy_daily",
                    coverage_ratio=0.0, total_days=2, fallback_reason="insufficient_days",
                ),
            ),
            _should_activate_grid_charging=decide,
        )
        manager = _mgr(ctrl)
        manager._remaining_solar_today_kwh = lambda _now: 0.0
        decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))
        return decision["remaining_consumption_kwh"]

    assert _remaining(5.0) == pytest.approx(_remaining(0.0) + 5.0)


# ----------------------------------------------------------------------
# The optimizer
# ----------------------------------------------------------------------

@pytest.mark.parametrize("night_price, buys_more", [(0.08, True), (0.25, False)])
def test_the_plan_buys_the_extra_only_when_the_night_is_cheaper(
    monkeypatch, night_price, buys_more
):
    """A small house (30 % of #1038's) with a dinner for guests tomorrow."""
    class _WithExtra(T._Tracker):
        _usual_consumption_between = T._Tracker.forecast_consumption_between
        forecast_consumption_between = ConsumptionTracker.forecast_consumption_between
        _add_extra_consumption = ConsumptionTracker._add_extra_consumption
        _extra_consumption: dict = {}

        @property
        def _consumption_profile(self):
            return self.consumption_profile

    load = T.load_scenario

    def _small_house(path):
        scenario = load(path)
        return dataclasses.replace(
            scenario, bins_kwh=tuple(kwh * 0.3 for kwh in scenario.bins_kwh)
        )

    monkeypatch.setattr(T, "load_scenario", _small_house)
    monkeypatch.setattr(T, "_Tracker", _WithExtra)

    def _booked():
        with monkeypatch.context() as patch:
            outcome = T._on_a_day_night_tariff(patch, night_price=night_price)
        return sum(kwh for _slot, kwh in outcome.booked)

    usual = _booked()
    tallinn = ZoneInfo("Europe/Tallinn")
    dinner = date(2026, 12, 4)
    _WithExtra._extra_consumption = {dinner: (
        datetime(2026, 12, 4, 19, tzinfo=tallinn), datetime(2026, 12, 4, 22, tzinfo=tallinn), 1.0
    )}
    with_guests = _booked()
    if buys_more:
        assert usual > 0.5
        assert with_guests - usual == pytest.approx(1.0, abs=0.25)
    else:
        assert usual == with_guests == 0
