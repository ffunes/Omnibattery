"""Planned action sensor (D#1123): what the plan does now and its next change."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.omnibattery import sensor as sensor_module
from custom_components.omnibattery.sensor import PlannedActionSensor
from custom_components.omnibattery.tracking.daily_timeline import (
    PLANNED_ACTIONS,
    planned_action,
)
from tests.test_daily_operation_manager import MADRID, MutableClock, _manager

# (action mask, context mask) of a quarter, as the planner publishes them
MASKS = {
    "idle": (0, 0),
    "solar_charge": (1, 0),
    "grid_charge": (2, 0),
    "discharge": (4, 0),
    "sell": (4, 128),
    "hold": (0, 64),
}


def _day(**changes: str) -> list[str]:
    """96 quarters from the time each action starts: ``_day(h0000="idle", h2200="sell")``."""
    day: list[str] = []
    for index in range(96):
        name = f"h{index // 4:02d}{index % 4 * 15:02d}"
        day.append(changes.get(name) or day[-1])
    return day


def _items(day, plan):
    """The planner's quarters of one local day: none for an hour the clock skips."""
    for index, name in enumerate(plan):
        wall = datetime(day.year, day.month, day.day) + timedelta(minutes=15 * index)
        start = wall.replace(tzinfo=MADRID)
        utc = start.astimezone(timezone.utc)
        if utc.astimezone(MADRID).replace(tzinfo=None) != wall:
            continue
        action, context = MASKS[name]
        yield {
            "index": index,
            "start": start,
            "end": (utc + timedelta(minutes=15)).astimezone(MADRID),
            "action_mask": action,
            "context_mask": context,
        }


def _plan(now, today, tomorrow=None, **extra):
    """A timeline manager that holds this plan."""
    manager = _manager(MutableClock(now))
    manager.rebuild_future_projection(
        {
            "intervals": list(_items(now, today)),
            "extended_intervals": list(_items(now + timedelta(days=1), tomorrow or [])),
            "extended_horizon": {"interval_count": len(tomorrow or []) or 48},
            "sources": {"operation_plan": "dynamic_schedule"},
            **extra,
        },
        now=now,
    )
    return manager


def _planned(now, today, tomorrow=None, **extra):
    state, following, start = planned_action(
        _plan(now, today, tomorrow, **extra).snapshot(), now
    )
    return state, following, start and start.isoformat()


EVENING = datetime(2026, 12, 30, 20, 5, tzinfo=MADRID)


def test_a_change_later_today():
    today = _day(h0000="discharge", h2230="grid_charge")
    assert _planned(EVENING, today) == (
        "discharge", "grid_charge", "2026-12-30T22:30:00+01:00")


def test_the_next_change_is_tomorrow():
    tomorrow = _day(h0000="discharge", h0600="idle", h1000="solar_charge")
    assert _planned(EVENING, _day(h0000="discharge"), tomorrow) == (
        "discharge", "solar_charge", "2026-12-31T10:00:00+01:00")


def test_a_change_that_starts_at_midnight():
    assert _planned(EVENING, _day(h0000="discharge"), _day(h0000="grid_charge")) == (
        "discharge", "grid_charge", "2026-12-31T00:00:00+01:00")


def test_a_single_quarter_is_not_a_change():
    today = _day(
        h0000="discharge", h2100="grid_charge", h2115="discharge", h2200="solar_charge")
    assert _planned(EVENING, today) == (
        "discharge", "solar_charge", "2026-12-30T22:00:00+01:00")


def test_no_change_in_the_whole_horizon():
    # doing nothing is not announced, nor going back to the action of now
    tomorrow = _day(h0000="discharge", h0600="idle", h1800="discharge")
    assert _planned(EVENING, _day(h0000="discharge"), tomorrow) == ("discharge", None, None)
    assert _planned(EVENING, _day(h0000="idle")) == ("idle", None, None)


def test_a_sale_and_a_held_battery_are_actions_of_their_own():
    today = _day(h0000="discharge", h2100="sell", h2200="hold")
    assert _planned(EVENING, today) == (
        "discharge", "sell", "2026-12-30T21:00:00+01:00")
    assert _planned(EVENING.replace(hour=21), today) == (
        "sell", "hold", "2026-12-30T22:00:00+01:00")
    assert _planned(EVENING.replace(hour=22), today) == ("hold", None, None)


@pytest.mark.parametrize(
    ("now", "change", "start"),
    [
        # 23-hour day: 02:00 to 03:00 does not exist
        (datetime(2026, 3, 29, 0, 30, tzinfo=MADRID), "h0500", "2026-03-29T05:00:00+02:00"),
        (datetime(2026, 3, 29, 0, 30, tzinfo=MADRID), "h0145", "2026-03-29T01:45:00+01:00"),
        # 25-hour day: 02:00 to 03:00 happens twice
        (datetime(2026, 10, 25, 0, 30, tzinfo=MADRID), "h0500", "2026-10-25T05:00:00+01:00"),
        (datetime(2026, 10, 25, 2, 5, tzinfo=MADRID), "h0230", "2026-10-25T02:30:00+02:00"),
        (datetime(2026, 10, 25, 2, 5, tzinfo=MADRID, fold=1), "h0230", "2026-10-25T02:30:00+01:00"),
    ],
)
def test_the_day_the_clock_changes(now, change, start):
    today = _day(h0000="discharge", **{change: "grid_charge"})
    assert _planned(now, today) == ("discharge", "grid_charge", start)


@pytest.mark.parametrize(
    ("now", "start"),
    [
        (datetime(2026, 3, 28, 20, tzinfo=MADRID), "2026-03-29T05:00:00+02:00"),
        (datetime(2026, 10, 24, 20, tzinfo=MADRID), "2026-10-25T05:00:00+01:00"),
    ],
)
def test_the_clock_changes_tomorrow(now, start):
    tomorrow = _day(h0000="discharge", h0500="grid_charge")
    assert _planned(now, _day(h0000="discharge"), tomorrow) == (
        "discharge", "grid_charge", start)


def test_without_a_plan_there_is_no_action():
    unknown = (None, None, None)
    today = _day(h0000="discharge", h2200="grid_charge")
    assert planned_action(None, EVENING) == unknown
    # the diary exists before the first plan
    assert planned_action(_manager(MutableClock(EVENING)).snapshot(), EVENING) == unknown
    assert _planned(EVENING, today, stale=True) == unknown
    # what the controller publishes in Manual Mode and in Real-Time Price
    assert _planned(EVENING, [], sources={"operation_plan": "manual_mode"}) == unknown
    assert _planned(EVENING, [], mode="realtime_price") == unknown


def _sensor(monkeypatch, manager, *, manual=False):
    monkeypatch.setattr(sensor_module.dt_util, "now", lambda: EVENING)
    return PlannedActionSensor(
        SimpleNamespace(daily_operation_timeline=manager, manual_mode_enabled=manual)
    )


def test_the_sensor_publishes_the_plan(monkeypatch):
    manager = _plan(EVENING, _day(h0000="discharge", h2100="sell"))
    sensor = _sensor(monkeypatch, manager)

    assert sensor.entity_id == "sensor.omnibattery_planned_action"
    assert sensor.unique_id == "marstek_venus_system_planned_action"
    assert sensor.translation_key == "planned_action"
    assert sensor.device_class.value == "enum"
    assert sensor.options == PLANNED_ACTIONS
    assert sensor.entity_category is None
    assert sensor.native_value == "discharge"
    assert sensor.extra_state_attributes == {
        "next_action": "sell",
        "next_action_start": "2026-12-30T21:00:00+01:00",
    }


async def test_the_sensor_follows_the_plan(monkeypatch):
    manager = _plan(EVENING, _day(h0000="discharge"))
    sensor = _sensor(monkeypatch, manager)
    sensor.hass = SimpleNamespace(loop=None)
    written = []
    monkeypatch.setattr(
        sensor, "schedule_update_ha_state", lambda: written.append(sensor.native_value))
    await sensor.async_added_to_hass()

    manager.rebuild_future_projection({"intervals": [], "stale": True}, now=EVENING)

    assert written == [None]


def test_the_sensor_is_unknown_without_a_plan_or_in_manual_mode(monkeypatch):
    manager = _plan(EVENING, _day(h0000="discharge", h2100="sell"))
    for sensor in (
        _sensor(monkeypatch, manager, manual=True),
        _sensor(monkeypatch, None),
    ):
        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {
            "next_action": None, "next_action_start": None}


@pytest.mark.parametrize("lang", ["en", "es", "ca", "de", "fr", "nl", None])
def test_every_state_has_a_text(lang):
    path = Path("custom_components/omnibattery") / (
        f"translations/{lang}.json" if lang else "strings.json")
    texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["planned_action"]
    assert texts["name"]
    assert set(texts["state"]) == set(PLANNED_ACTIONS)
    assert all(texts["state"].values())
