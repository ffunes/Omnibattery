"""What the user announces about one day's household consumption: more, less or the total.

It feeds the forecast the planners read and never the learned consumption.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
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
from custom_components.omnibattery.sensor import ConsumptionProfileSensor
from custom_components.omnibattery.tracking.consumption_profile import _local_segments
from custom_components.omnibattery.tracking.consumption_tracker import ConsumptionTracker
from tests import test_charge_delay as D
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


def _announce(tracker, start, end, kwh, **kind):
    asyncio.run(tracker.async_set_extra_consumption(start, end, kwh, **kind))


def _announce_total(tracker, day, kwh):
    _announce(tracker, _at(day, 0), _at(day + timedelta(days=1), 0), kwh, is_total=True)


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


def _forecast_dict(tracker, start, end):
    return dataclasses.asdict(tracker.forecast_consumption_between(start, end))


@pytest.mark.parametrize("vacation", [False, True])
def test_with_nothing_announced_the_forecast_is_the_usual_one(vacation):
    tracker = _tracker(vacation=vacation)
    for start, end in (
        (_at(TODAY, 12, 7), _at(PARTY, 8)), (_at(PARTY, 0), _at(PARTY + timedelta(days=1), 0))
    ):
        usual = dataclasses.asdict(tracker._usual_consumption_between(start, end))
        assert _forecast_dict(tracker, start, end) == usual
        # What is set for another day, or taken back, leaves no trace either.
        _announce_total(tracker, PARTY + timedelta(days=5), 30.0)
        assert _forecast_dict(tracker, start, end) == usual
        _announce(tracker, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), -5.0)
        _announce(tracker, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), 0.0)
        assert _forecast_dict(tracker, start, end) == usual


def test_less_than_usual_keeps_the_shape_and_never_goes_below_zero():
    tracker = _tracker()
    usual = tracker.forecast_consumption_for_date(PARTY)
    _announce(tracker, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), -5.6)
    half = tracker.forecast_consumption_for_date(PARTY)
    assert half.energy_kwh == pytest.approx(5.6)
    assert half.extra_kwh == pytest.approx(-5.6)
    assert half.intervals_kwh == pytest.approx([kwh / 2 for kwh in usual.intervals_kwh])

    # The dinner only uses 2.4 kWh: there is no more to take off.
    _announce(tracker, _at(PARTY, 20), _at(PARTY, 22), -5.0)
    away = tracker.forecast_consumption_for_date(PARTY)
    assert away.intervals_by_date[PARTY][79:89] == pytest.approx([0.1] + [0.0] * 8 + [0.1])
    assert away.energy_kwh == pytest.approx(8.8)
    assert away.extra_kwh == pytest.approx(-2.4)
    late = tracker.forecast_consumption_between(_at(PARTY, 20, 7), _at(PARTY, 22))
    assert late.energy_kwh == pytest.approx(0.0, abs=1e-9) and late.energy_kwh >= 0.0


def test_two_cuts_on_the_same_hours_stop_at_zero():
    tracker = _tracker()
    next_day = PARTY + timedelta(days=1)
    _announce(tracker, _at(PARTY, 22), _at(next_day, 2), -1.4)
    _announce(tracker, _at(next_day, 0), _at(next_day + timedelta(days=1), 0), -11.0)
    span = tracker.forecast_consumption_between(_at(PARTY, 0), _at(next_day + timedelta(days=1), 0))
    assert span.intervals_by_date[next_day][:8] == [0.0] * 8
    assert min(min(day) for day in span.intervals_by_date.values()) >= 0.0
    assert span.energy_kwh == pytest.approx(
        sum(sum(span.intervals_by_date[day]) for day in (PARTY, next_day))
    )


def test_a_total_scales_the_usual_shape_and_holds_when_the_day_arrives(monkeypatch):
    tracker = _tracker()
    usual = tracker.forecast_consumption_for_date(PARTY)
    _announce_total(tracker, PARTY, 22.4)
    party = tracker.forecast_consumption_for_date(PARTY)
    assert party.energy_kwh == pytest.approx(22.4)
    assert party.extra_kwh == pytest.approx(11.2)
    assert party.intervals_kwh == pytest.approx([2 * kwh for kwh in usual.intervals_kwh])
    assert tracker.forecast_consumption_for_date(TODAY).energy_kwh == pytest.approx(11.2)

    monkeypatch.setattr(dt_util, "now", lambda *_a: _at(PARTY, 21, 7))
    tracker._consumption_profile._today = lambda: PARTY
    assert list(tracker.pending_extra_consumption()) == [PARTY]
    rest = tracker.forecast_consumption_between(
        _at(PARTY, 21, 7), _at(PARTY + timedelta(days=1), 0)
    )
    # 53 minutes of dinner at 0.6 a quarter, then two hours at 0.2.
    assert rest.energy_kwh == pytest.approx(0.6 * 53 / 15 + 0.2 * 8)

    monkeypatch.setattr(dt_util, "now", lambda *_a: _at(PARTY + timedelta(days=1), 0, 1))
    assert tracker.pending_extra_consumption() == {}


def test_a_total_is_not_counted_twice_once_the_cold_is_learned():
    """The profile learns the cold days: an extra goes on top of them, a total does not."""
    extra, total = _tracker(), _tracker()
    _announce(extra, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), 10.0)
    _announce_total(total, PARTY, 21.2)
    for tracker in (extra, total):
        assert tracker.forecast_consumption_for_date(PARTY).energy_kwh == pytest.approx(21.2)
        cold = {}
        for age in range(1, 22):
            day = _day(TODAY - timedelta(days=age), 0.2)
            cold[day.local_date] = day
        tracker._consumption_profile = tracker.consumption_profile = _profile(cold)
    assert extra.forecast_consumption_for_date(PARTY).energy_kwh == pytest.approx(29.2)
    learned = total.forecast_consumption_for_date(PARTY)
    assert learned.energy_kwh == pytest.approx(21.2)
    assert learned.intervals_kwh == pytest.approx([21.2 / 96] * 96)


def test_a_total_on_a_day_forecast_at_zero_is_spread_evenly():
    tracker = _tracker()
    idle = {}
    for age in range(1, 22):
        day = _day(TODAY - timedelta(days=age), 0.0)
        idle[day.local_date] = day
    tracker._consumption_profile = tracker.consumption_profile = _profile(idle)
    assert tracker.forecast_consumption_for_date(PARTY).energy_kwh == 0.0
    _announce_total(tracker, PARTY, 9.6)
    assert tracker.forecast_consumption_for_date(PARTY).intervals_kwh == pytest.approx([0.1] * 96)


def test_a_total_includes_a_dinner_from_the_night_before():
    tracker = _tracker()
    next_day = PARTY + timedelta(days=1)
    _announce_total(tracker, next_day, 20.0)
    _announce(tracker, _at(PARTY, 23), _at(next_day, 1), 2.0)
    assert tracker.forecast_consumption_for_date(next_day).energy_kwh == pytest.approx(20.0)
    assert tracker.forecast_consumption_for_date(PARTY).energy_kwh == pytest.approx(12.2)


@pytest.mark.parametrize("day", [date(2027, 3, 28), date(2026, 10, 25)])
@pytest.mark.parametrize("learned", [True, False])
def test_a_total_holds_on_the_day_the_clock_changes(monkeypatch, day, learned):
    monkeypatch.setitem(globals(), "TODAY", day - timedelta(days=1))
    monkeypatch.setattr(dt_util, "now", lambda *_a: _at(TODAY, 12))
    tracker = _tracker()
    if not learned:
        tracker._consumption_profile = tracker.consumption_profile = _profile({})
    _announce_total(tracker, day, 20.0)
    forecast = tracker.forecast_consumption_for_date(day)
    assert forecast.source == ("profile" if learned else "legacy_daily")
    assert forecast.energy_kwh == pytest.approx(20.0)
    # The plan reads the dated shape once per real quarter-hour: 92 or 100 of them.
    quarters = _local_segments(_at(day, 0), _at(day + timedelta(days=1), 0))
    assert len(quarters) in (92, 100)
    assert sum(
        forecast.intervals_by_date[day][mid.hour * 4 + mid.minute // 15] for _, _, mid in quarters
    ) == pytest.approx(20.0)


def test_corrections_apply_to_the_vacation_baseline():
    tracker = _tracker(vacation=True)  # 0.2 kW: 4.8 kWh a day
    _announce_total(tracker, PARTY, 9.6)
    assert tracker.forecast_consumption_for_date(PARTY).intervals_kwh == pytest.approx([0.1] * 96)
    _announce(tracker, _at(PARTY, 0), _at(PARTY + timedelta(days=1), 0), -100.0)
    span = tracker.forecast_consumption_between(_at(TODAY, 18), _at(PARTY, 23))
    assert span.energy_kwh == pytest.approx(0.2 * 6)
    # The night that sets the baseline, and the learned average, stay as they were.
    assert tracker.get_avg_daily_consumption() == pytest.approx(4.8)
    assert tracker.vacation_diagnostics()["baseline_daily_kwh"] == pytest.approx(4.8)


def test_all_kinds_survive_a_restart_and_an_older_version_can_read_the_file():
    tracker = _tracker()
    dinner, away = PARTY + timedelta(days=1), PARTY + timedelta(days=2)
    _announce_total(tracker, PARTY, 20.0)
    _announce(tracker, _at(dinner, 20), _at(dinner, 22), 4.0)
    _announce(tracker, _at(away, 8), _at(away, 18), -2.0)
    stored = json.loads(json.dumps(tracker._consumption_store._data))

    # What 2.1.0 and 2.1.1 do with the file: three values each, added as they are.
    assert [
        (datetime.fromisoformat(start), datetime.fromisoformat(end), float(energy_kwh))
        for start, end, energy_kwh in stored.get("extra_consumption", [])
    ] == [(_at(dinner, 20), _at(dinner, 22), 4.0)]

    restarted = _tracker()
    restarted._consumption_store = _FakeConsumptionStore(stored)
    assert asyncio.run(restarted.load_consumption_history()) is True
    assert restarted._extra_consumption == tracker._extra_consumption
    for day in (PARTY, dinner, away):
        assert restarted.forecast_consumption_for_date(day).energy_kwh == pytest.approx(
            tracker.forecast_consumption_for_date(day).energy_kwh
        )

    # A file from those versions has no second list.
    del stored["consumption_corrections"]
    restarted._consumption_store = _FakeConsumptionStore(stored)
    assert asyncio.run(restarted.load_consumption_history()) is True
    assert list(restarted._extra_consumption) == [dinner]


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
    assert _call(tracker, date="2026-12-24", energy_kwh=5) == [(*whole_day, 5.0, False)]
    assert _call(tracker, date="2026-12-24", energy_kwh=3) == [(*whole_day, 3.0, False)]
    assert len(_call(tracker, date="2026-12-31", energy_kwh=8)) == 2
    assert [extra[2] for extra in _call(tracker, date="2026-12-24", energy_kwh=0)] == [8.0]
    assert len(tracker._controller.invalidated) == 4  # each one re-plans


def test_the_action_today_counts_from_now_on():
    midnight = _at(PARTY, 0)
    assert _call(_tracker(), date="2026-12-23", energy_kwh=5) == [(NOW, midnight, 5.0, False)]
    # A start already gone by is the user's: part of that energy is spent.
    assert _call(
        _tracker(), date="2026-12-23", energy_kwh=5, start_time="10:00", end_time="14:00"
    ) == [(_at(TODAY, 10), _at(TODAY, 14), 5.0, False)]


def test_an_end_before_the_start_is_the_next_day():
    assert _call(
        _tracker(), date="2026-12-31", energy_kwh=5, start_time="21:00", end_time="02:00"
    ) == [(_at(date(2026, 12, 31), 21), _at(date(2027, 1, 1), 2), 5.0, False)]


@pytest.mark.parametrize("fields", [
    {"date": "2026-12-22"},
    {"date": "2026-12-23", "end_time": "10:00"},
])
def test_the_action_rejects_hours_already_gone(fields):
    tracker = _tracker()
    with pytest.raises(ServiceValidationError):
        _call(tracker, energy_kwh=5, **fields)
    assert tracker._extra_consumption == {}


@pytest.mark.parametrize("field, kwh", [
    *(("energy_kwh", kwh) for kwh in (-101, 101, float("nan"), "much")),
    *(("total_kwh", kwh) for kwh in (-1, 0, 201, float("nan"), "much")),
])
def test_the_action_rejects_a_wrong_energy(field, kwh):
    with pytest.raises(vol.Invalid):
        SET_EXTRA_CONSUMPTION_SCHEMA({"date": "2026-12-24", field: kwh})


def test_the_action_keeps_one_value_per_day_whatever_its_kind():
    tracker = _tracker()
    whole_day = (_at(PARTY, 0), _at(PARTY + timedelta(days=1), 0))
    assert _call(tracker, date="2026-12-24", energy_kwh=-3) == [(*whole_day, -3.0, False)]
    assert _call(tracker, date="2026-12-24", total_kwh=20) == [(*whole_day, 20.0, True)]
    assert _call(tracker, date="2026-12-24", energy_kwh=2, start_time="20:00") == [
        (_at(PARTY, 20), whole_day[1], 2.0, False)
    ]
    assert _call(tracker, date="2026-12-24", total_kwh=8) == [(*whole_day, 8.0, True)]
    assert _call(tracker, date="2026-12-24", energy_kwh=0) == []
    assert len(tracker._controller.invalidated) == 5


@pytest.mark.parametrize("fields, error", [
    ({"date": "2026-12-24"}, "extra_consumption_one_value"),
    ({"date": "2026-12-24", "energy_kwh": 5, "total_kwh": 20}, "extra_consumption_one_value"),
    ({"date": "2026-12-23", "total_kwh": 20}, "total_consumption_whole_day"),
    ({"date": "2026-12-22", "total_kwh": 20}, "total_consumption_whole_day"),
    ({"date": "2026-12-24", "total_kwh": 20, "start_time": "10:00"}, "total_consumption_whole_day"),
    ({"date": "2026-12-24", "total_kwh": 20, "end_time": "10:00"}, "total_consumption_whole_day"),
])
def test_the_action_explains_what_it_cannot_take(fields, error):
    tracker = _tracker()
    with pytest.raises(ServiceValidationError) as raised:
        _call(tracker, **fields)
    assert raised.value.translation_key == error
    assert tracker._extra_consumption == {}
    package = Path(__file__).parent.parent / "custom_components" / "omnibattery"
    for file in (package / "strings.json", *(package / "translations").glob("*.json")):
        assert json.loads(file.read_text(encoding="utf-8"))["exceptions"][error]["message"]


# ----------------------------------------------------------------------
# The readers that start from the daily average
# ----------------------------------------------------------------------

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
    assert _expected(-5.0) == pytest.approx(3.0)
    assert _expected(-9.5) == 0.0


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
    _announce(tracker, _at(TODAY, 20), _at(TODAY, 22), -2.0)
    assert sensor.native_value == pytest.approx(9.2)
    _announce(tracker, _at(TODAY, 20), _at(TODAY, 22), 0.0)
    _announce_total(tracker, PARTY, 20.0)
    assert sensor.extra_state_attributes["extra_consumption"] == [{
        "start": "2026-12-24T00:00:00+01:00",
        "end": "2026-12-25T00:00:00+01:00",
        "total_kwh": 20.0,
    }]


def test_the_live_correction_leaves_the_extra_alone():
    """Without a learned profile the rest of the day is reconciled with the
    daily average, which knows nothing of the extra: it took part of it back."""
    async def average():
        return 20.0

    async def decide(**overrides):
        return {"should_charge": False}

    def _remaining(extra, consumed=10.0):
        now = datetime(2026, 8, 11, 12, 0)
        ctrl = _pricing_controller(
            _daily_home_energy_date=now.date(),
            _daily_home_energy_kwh=consumed,
            _consumption_tracker=SimpleNamespace(
                consumption_profile=SimpleNamespace(_timezone=lambda: None),
                get_dynamic_base_consumption=average,
                calculate_sunrise=lambda for_date=None: 6.0,
                # All of it this afternoon: none before noon or after midnight.
                forecast_consumption_between=lambda start, _end, **_k: SimpleNamespace(
                    energy_kwh=15.0 + extra, extra_kwh=extra if start == now else 0.0,
                    source="legacy_daily",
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
    assert _remaining(-5.0) == pytest.approx(_remaining(0.0) - 5.0)
    # A busy morning takes 3 of the 10 kWh left: the cut cannot go below zero
    # and eat into the 5 kWh of the night.
    assert _remaining(-10.0, consumed=18.0) == pytest.approx(5.0)


@pytest.mark.parametrize("announce", [
    lambda tracker, day: None,
    lambda tracker, day: _announce_total(tracker, day, 22.4),
    lambda tracker, day: _announce_total(tracker, day, 4.0),
    lambda tracker, day: _announce(tracker, _at(day, 0), _at(day + timedelta(days=1), 0), 6.0),
    lambda tracker, day: _announce(tracker, _at(day, 0), _at(day + timedelta(days=1), 0), -6.0),
    lambda tracker, day: _announce(tracker, _at(day, 8), _at(day, 11), 4.0),
])
@pytest.mark.parametrize("day", [TODAY, PARTY])
def test_a_home_with_no_profile_yet_keeps_to_what_was_announced(announce, day):
    """The day goes as announced, so the live correction has nothing to correct."""
    tracker = _tracker()
    tracker._consumption_profile = tracker.consumption_profile = _profile({}, fallback_daily=11.2)
    tracker.calculate_sunrise = lambda for_date=None: 8.0
    announce(tracker, day)
    now = _at(TODAY, 14)

    async def decide(**overrides):
        return {"should_charge": False, **overrides}

    manager = _mgr(_pricing_controller(
        _daily_home_energy_date=TODAY,
        _daily_home_energy_kwh=_kwh(tracker, _at(TODAY, 0), now),
        _consumption_tracker=tracker,
        _should_activate_grid_charging=decide,
    ))
    manager._remaining_solar_today_kwh = lambda _now: 0.0
    decision = asyncio.run(manager._evaluate_remaining_grid_charging(
        now=now, horizon_end=_at(PARTY + timedelta(days=1), 0)
    ))
    rest_of_today = _kwh(tracker, now, _at(PARTY, 0))
    tomorrow = tracker.forecast_consumption_for_date(PARTY).energy_kwh
    assert decision["consumption_forecast_source"] == "legacy_daily"
    assert decision["overnight_consumption_kwh"] == pytest.approx(tomorrow)
    assert decision["remaining_consumption_kwh"] == pytest.approx(rest_of_today + tomorrow)


def test_the_unlock_estimate_of_the_charge_delay_follows_what_was_announced():
    """Without a learned profile it used the daily average, blind to the correction."""
    def _unlock_h(kwh):
        tracker = _tracker()
        tracker._consumption_profile = tracker.consumption_profile = _profile(
            {}, fallback_daily=11.2
        )
        if kwh is not None:
            _announce(tracker, _at(TODAY, 12), _at(TODAY, 18), kwh)
        tracker.consumption_window_hours_in_range = lambda start, end: max(0.0, end - start)
        tracker.get_consumption_window_hours_per_day = lambda: 24.0
        manager = D._make_mgr(SimpleNamespace(_consumption_tracker=tracker))
        return manager._estimate_energy_balance_unlock_h(
            20.0, 3.0, 8.0, 18.0, 12.0, forecast_is_remaining=True,
            consumption_profile=manager._profile_forecast_between(12.0, 18.0),
        )

    assert _unlock_h(6.0) < _unlock_h(None) < _unlock_h(-2.0)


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
        datetime(2026, 12, 4, 19, tzinfo=tallinn),
        datetime(2026, 12, 4, 22, tzinfo=tallinn), 1.0, False,
    )}
    with_guests = _booked()
    whole_day = (datetime(2026, 12, 4, tzinfo=tallinn), datetime(2026, 12, 5, tzinfo=tallinn))
    _WithExtra._extra_consumption = {dinner: (*whole_day, -1.0, False)}
    with_less = _booked()
    _WithExtra._extra_consumption = {dinner: (*whole_day, 0.1, True)}
    with_almost_nothing = _booked()
    if buys_more:
        assert usual > 0.5
        assert with_guests - usual == pytest.approx(1.0, abs=0.25)
        assert with_almost_nothing < with_less < usual
    else:
        assert usual == with_guests == 0
