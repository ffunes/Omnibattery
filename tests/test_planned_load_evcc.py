"""evcc's own plan copied into the planned load (docs/plans/evcc-compatibilidad-real.md).

The answers below are evcc 0.321.1's, as its public demo gave them on
2026-12-20 (``/api/loadpoints/N/plan``): a plan for loadpoint 1, none for 2.
``now`` is always passed in: freezegun cannot patch Home Assistant's clock.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.omnibattery.pricing.planned_load import (
    SOURCE_ATTRIBUTES,
    SOURCE_ESTIMATE,
    SOURCE_EVCC,
    STATUS_NO_SLOTS,
    STATUS_VALID,
    planned_kwh,
    resolve_planned_load,
    same_readings,
)

DEMO_PLAN = {
    "planId": 1,
    "planTime": "2026-12-20T13:30:00Z",
    "duration": 1636,
    "plan": [
        {"start": "2026-12-20T12:45:00+01:00", "end": "2026-12-20T13:00:00+01:00", "value": 0.255},
        {"start": "2026-12-20T13:00:00+01:00", "end": "2026-12-20T13:12:16+01:00", "value": 0.255},
    ],
    "power": 11040,
    "optimizer": False,
}
DEMO_NO_PLAN = {
    "planId": 0,
    "planTime": "0001-01-01T00:00:00Z",
    "duration": 0,
    "plan": None,
    "power": 44160,
    "optimizer": False,
}
# What ha-evcc's plan_projected_end read at the same time.
DEMO_END = datetime(2026, 12, 20, 12, 12, 18, tzinfo=UTC)
NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def _resolve(**overrides):
    args = dict(
        end=DEMO_END, energy_kwh=None, power_w=None, present=True, solar_surplus=False,
        now=NOW, horizon_end=None, price_slots=(), copied=DEMO_PLAN,
    )
    args.update(overrides)
    return resolve_planned_load("Car", **args)


def _spans(load):
    return [(p.start.astimezone(UTC), p.end.astimezone(UTC), p.power_w) for p in load.pieces]


def _kwh(load):
    return planned_kwh([load], NOW - timedelta(days=1), NOW + timedelta(days=2))


def test_evccs_slots_are_reserved_as_they_are_at_its_power():
    load = _resolve()
    assert load.status == STATUS_VALID and load.source == SOURCE_EVCC
    # The two slots touch and draw the same power: one piece, not on a quarter.
    assert _spans(load) == [(
        datetime(2026, 12, 20, 11, 45, tzinfo=UTC), datetime(2026, 12, 20, 12, 12, 16, tzinfo=UTC), 11040.0,
    )]
    assert load.energy_kwh == pytest.approx(11.04 * 1636 / 3600)
    assert _kwh(load) == pytest.approx(load.energy_kwh)


def test_the_devices_own_maximum_caps_evccs_power():
    (piece,) = _resolve(power_w=7400.0).pieces
    assert piece.power_w == 7400.0


def test_the_copy_wins_over_the_estimate_and_its_energy_figure():
    load = _resolve(energy_kwh=40.0, power_w=11000.0)
    assert load.source == SOURCE_EVCC
    assert _kwh(load) == pytest.approx(11.0 * 1636 / 3600)


def test_no_plan_from_evcc_falls_back_to_the_estimate():
    load = _resolve(copied=DEMO_NO_PLAN, energy_kwh=5.0, power_w=11000.0)
    assert load.source == SOURCE_ESTIMATE and _kwh(load) == pytest.approx(5.0)


def test_without_a_copy_or_a_power_nothing_is_reserved_and_the_status_says_why():
    for copied in (DEMO_NO_PLAN, None):
        load = _resolve(copied=copied, energy_kwh=5.0)
        assert load.status == STATUS_NO_SLOTS and load.pieces == ()


def test_a_copy_trailing_a_moved_end_still_counts():
    """evcc re-planned: the end entity moved at once, the copy a poll later.
    Its slots stand for those seconds rather than the device dropping out."""
    load = _resolve(end=DEMO_END + timedelta(hours=3))
    assert load.source == SOURCE_EVCC and _kwh(load) > 0


def test_seconds_between_the_end_entity_and_the_copy_still_match():
    assert _resolve(end=DEMO_END + timedelta(minutes=2)).source == SOURCE_EVCC


def test_time_owed_past_evccs_last_rate_is_drawn_right_before_the_target():
    """evcc plans only part inside its rates and charges the rest after them."""
    raw = dict(DEMO_PLAN, duration=1636 + 3600, planTime="2026-12-20T15:00:00Z")
    load = _resolve(copied=raw)
    assert _spans(load) == [
        (datetime(2026, 12, 20, 11, 45, tzinfo=UTC), datetime(2026, 12, 20, 12, 12, 16, tzinfo=UTC), 11040.0),
        (datetime(2026, 12, 20, 14, tzinfo=UTC), datetime(2026, 12, 20, 15, tzinfo=UTC), 11040.0),
    ]


def test_the_optimizers_duration_is_its_slots_so_nothing_is_added():
    raw = dict(DEMO_PLAN, optimizer=True, power=6000)
    assert _kwh(_resolve(copied=raw)) == pytest.approx(6.0 * 1636 / 3600)


def test_a_year_one_target_leaves_the_slots_alone():
    raw = dict(DEMO_PLAN, duration=99999, planTime="0001-01-01T00:00:00Z")
    assert len(_resolve(copied=raw).pieces) == 1


def test_a_slot_in_progress_counts_from_now():
    load = _resolve(now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    assert _spans(load)[0][0] == datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    assert load.energy_kwh == pytest.approx(11.04 * (12 * 60 + 16) / 3600)


def test_a_device_drawing_outside_its_slots_keeps_them():
    """The demo's car drew 1.4 kW on the sun well before its plan."""
    assert _spans(_resolve(drawing=True)) == _spans(_resolve())


def test_an_absent_device_reserves_nothing_but_keeps_the_source():
    load = _resolve(present=False)
    assert load.pieces == () and load.energy_kwh == 0.0 and load.source == SOURCE_EVCC


@pytest.mark.parametrize("start,end", [
    ("2026-12-20T12:45:00.123456789+01:00", "2026-12-20T12:12:16.5Z"),
    ("2026-12-20T11:45:00Z", "2026-12-20T12:12:16Z"),
])
def test_go_timestamps_parse(start, end):
    raw = dict(DEMO_PLAN, plan=[{"start": start, "end": end}])
    assert _resolve(copied=raw).source == SOURCE_EVCC


@pytest.mark.parametrize("plan", [
    [{"start": "garbage", "end": "2026-12-20T12:12:16Z"}],
    [{"start": "2026-12-20T12:12:16Z", "end": "2026-12-20T11:45:00Z"}],
    [{"end": "2026-12-20T12:12:16Z"}],
    "not a list",
    [None],
])
def test_an_unreadable_plan_falls_back_to_the_estimate(plan):
    load = _resolve(copied=dict(DEMO_PLAN, plan=plan), energy_kwh=5.0, power_w=11000.0)
    assert load.source == SOURCE_ESTIMATE


@pytest.mark.parametrize("power", [None, 0, -5, "nan", "x"])
def test_without_a_usable_power_the_copy_needs_the_devices_own(power):
    raw = dict(DEMO_PLAN, power=power)
    assert _resolve(copied=raw) is None or _resolve(copied=raw).source != SOURCE_EVCC
    assert _resolve(copied=raw, power_w=11000.0).source == SOURCE_EVCC


def test_split_plans_keep_the_hours_between_free():
    """Replica17's evcc plan (#620): midday and early morning, nothing between."""
    raw = {
        "plan": [
            {"start": "2026-12-20T12:00:00+01:00", "end": "2026-12-20T15:30:00+01:00"},
            {"start": "2026-12-21T03:45:00+01:00", "end": "2026-12-21T07:48:00+01:00"},
        ],
        "power": 3680, "duration": 3.5 * 3600 + 4.05 * 3600, "planTime": "2026-12-21T07:48:00+01:00",
    }
    load = _resolve(copied=raw, end=datetime(2026, 12, 21, 6, 48, tzinfo=UTC), now=NOW)
    assert [(a.hour, b.hour) for a, b, _p in _spans(load)] == [(11, 14), (2, 6)]


def test_the_source_from_attributes_is_kept():
    assert _resolve(copied_source=SOURCE_ATTRIBUTES).source == SOURCE_ATTRIBUTES


def test_a_copied_plan_never_takes_the_same_readings_shortcut():
    """Its slots can move at the same end and energy: always read afresh."""
    load = _resolve()
    assert not same_readings(load, load)
    estimate = _resolve(copied=None, energy_kwh=5.0, power_w=11000.0)
    assert same_readings(estimate, estimate)


# ----------------------------------------------------------------------
# ExternalLoads: where the copy comes from
# ----------------------------------------------------------------------

import logging  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from custom_components.omnibattery.infra import evcc_plan  # noqa: E402
from custom_components.omnibattery.infra.evcc_plan import (  # noqa: E402
    PLAN_HOLD,
    EvccPlanReader,
    loadpoint_number,
)
from custom_components.omnibattery.infra.external_loads import ExternalLoads  # noqa: E402

END_ID = "sensor.evcc_carport_plan_projected_end"


class _States(dict):
    def get(self, entity_id):  # noqa: D401 - dict.get with one argument
        return super().get(entity_id)


def _st(value, **attributes):
    return SimpleNamespace(state=str(value), attributes=attributes)


def _loads(device=None, end_attributes=None, energy=None):
    device = device or {"power_sensor": "sensor.carport_power", "planned_end_sensor": END_ID}
    states = _States({END_ID: _st(DEMO_END.isoformat(), **(end_attributes or {}))})
    if energy is not None:
        device = dict(device, remaining_demand_sensor="sensor.energy", planned_power_w=11000.0)
        states["sensor.energy"] = _st(energy, unit_of_measurement="kWh")
    hass = SimpleNamespace(states=states)
    entry = SimpleNamespace(data={"excluded_devices": [device]})
    controller = SimpleNamespace(solar_production_sensor=None, home_consumption_sensor=None)
    return ExternalLoads(hass, entry, controller)


def _planned(loads, now=NOW):
    return loads.planned_loads(now=now, horizon_end=now + timedelta(days=1), price_slots=())


class _Cache:
    def __init__(self, answer):
        self.answer = answer

    def plan(self, entity_id, now):
        return self.answer if entity_id == END_ID else None


def test_slots_read_from_evcc_are_reserved_without_power_or_energy():
    loads = _loads()
    loads.evcc_plans = _Cache(DEMO_PLAN)
    (load,) = _planned(loads)
    assert load.source == SOURCE_EVCC
    assert _kwh(load) == pytest.approx(11.04 * 1636 / 3600)


def test_a_plan_list_among_the_end_entitys_attributes_is_copied():
    """A REST sensor on evcc's /plan, as #976 builds one."""
    attributes = {key: DEMO_PLAN[key] for key in ("plan", "power", "duration", "planTime")}
    (load,) = _planned(_loads(end_attributes=attributes))
    assert load.source == SOURCE_ATTRIBUTES and load.pieces


def test_without_a_copy_or_a_power_a_device_shows_no_slots():
    (load,) = _planned(_loads())
    assert load.status == STATUS_NO_SLOTS and load.pieces == ()


def test_evcc_silent_and_a_power_and_energy_set_estimate():
    loads = _loads(energy=5.0)
    loads.evcc_plans = _Cache(None)
    (load,) = _planned(loads)
    assert load.source == SOURCE_ESTIMATE and _kwh(load) == pytest.approx(5.0)


def test_the_device_status_names_the_source(monkeypatch):
    # device_state takes no ``now``: it reads the clock, and the demo's end is a fixed date.
    monkeypatch.setattr("homeassistant.util.dt.now", lambda *_a, **_k: NOW)
    loads = _loads()
    loads.evcc_plans = _Cache(DEMO_PLAN)
    loads.device_status[0] = {}
    _state, attrs = loads.device_state(0)
    assert attrs["planned_window_source"] == SOURCE_EVCC


# ----------------------------------------------------------------------
# EvccPlanReader: which loadpoint, and evcc going quiet
# ----------------------------------------------------------------------

DEMO_LOADPOINTS = [{"title": "Carport"}, {"title": "Garage"}, {"title": "Heat pump"}]


@pytest.mark.parametrize("unique_id,number", [
    ("evcc_intg.evcc_carport_plan_projected_end", 1),
    ("evcc_intg.evcc_heat_pump_plan_projected_end", 3),
    # An entry title that changed after the entities were made.
    ("evcc_intg.old_name_garage_plan_projected_end", None),
    ("evcc_intg.evcc_nowhere_plan_projected_end", None),
])
def test_the_loadpoint_comes_from_the_unique_id_and_evccs_titles(unique_id, number):
    assert loadpoint_number(unique_id, "evcc", DEMO_LOADPOINTS) == number


def test_the_longer_title_wins_and_twins_resolve_to_none():
    lps = [{"title": "Garage"}, {"title": "Garage 2"}]
    assert loadpoint_number("evcc_intg.evcc_garage_2_plan_projected_end", "evcc", lps) == 2
    assert loadpoint_number("evcc_intg.evcc_garage_plan_projected_end", "evcc", [{"title": "Garage"}] * 2) is None


class _Reader(EvccPlanReader):
    def __init__(self, answers, registry=("evcc_intg.evcc_carport_plan_projected_end", "192.168.1.9:7070", "evcc")):
        super().__init__(hass=None)
        self.answers = answers
        self.registry = registry
        self.urls: list[str] = []

    def _registry_entry(self, entity_id):
        return self.registry

    async def _get_json(self, url):
        self.urls.append(url)
        return self.answers.get(url.rsplit("7070", 1)[1])


async def test_the_reader_finds_the_loadpoint_and_keeps_its_plan():
    reader = _Reader({"/api/state": {"loadpoints": DEMO_LOADPOINTS}, "/api/loadpoints/1/plan": DEMO_PLAN})
    await reader.async_refresh([END_ID], now=NOW)
    assert reader.urls == ["http://192.168.1.9:7070/api/state", "http://192.168.1.9:7070/api/loadpoints/1/plan"]
    assert reader.plan(END_ID, NOW) == DEMO_PLAN
    # The loadpoint is not asked again on the next poll.
    await reader.async_refresh([END_ID], now=NOW + timedelta(seconds=30))
    assert reader.urls[-1].endswith("/api/loadpoints/1/plan") and len(reader.urls) == 3


async def test_evcc_silent_holds_the_last_plan_for_an_hour():
    reader = _Reader({"/api/state": {"loadpoints": DEMO_LOADPOINTS}, "/api/loadpoints/1/plan": DEMO_PLAN})
    await reader.async_refresh([END_ID], now=NOW)
    reader.answers = {}
    await reader.async_refresh([END_ID], now=NOW + timedelta(minutes=1))
    assert reader.plan(END_ID, NOW + timedelta(minutes=59)) == DEMO_PLAN
    assert reader.plan(END_ID, NOW + PLAN_HOLD + timedelta(seconds=1)) is None


async def test_no_matching_loadpoint_is_logged_once(caplog):
    reader = _Reader({"/api/state": {"loadpoints": [{"title": "Elsewhere"}]}})
    with caplog.at_level(logging.WARNING):
        await reader.async_refresh([END_ID], now=NOW)
        await reader.async_refresh([END_ID], now=NOW + timedelta(seconds=30))
    assert reader.plan(END_ID, NOW) is None
    assert sum("no single loadpoint" in r.message for r in caplog.records) == 1


async def test_a_host_with_its_scheme_is_used_as_it_is():
    reader = _Reader(
        {"/api/state": {"loadpoints": DEMO_LOADPOINTS}},
        registry=("evcc_intg.evcc_carport_plan_projected_end", "https://evcc.local:7070/", "evcc"),
    )
    await reader.async_refresh([END_ID], now=NOW)
    assert reader.urls[0] == "https://evcc.local:7070/api/state"


@pytest.mark.parametrize("platform,unique_id,attributes,carries", [
    ("evcc_intg", "evcc_intg.evcc_carport_plan_projected_end", {}, True),
    # Another ha-evcc timestamp (the plan's target time) is not the plan's end.
    ("evcc_intg", "evcc_intg.evcc_carport_effective_plan_time", {}, False),
    ("template", "x", {}, False),
    ("rest", "x", {"plan": []}, True),
    # evcc's answer while there is no plan: the key is there, the list is not.
    ("rest", "x", {"plan": None}, True),
])
def test_which_end_entities_bring_their_slots(monkeypatch, platform, unique_id, attributes, carries):
    entry = SimpleNamespace(platform=platform, unique_id=unique_id)
    monkeypatch.setattr(evcc_plan.er, "async_get", lambda hass: SimpleNamespace(async_get=lambda e: entry))
    hass = SimpleNamespace(states=_States({"sensor.x": _st("2026-12-20T12:00:00Z", **attributes)}))
    assert evcc_plan.carries_plan(hass, "sensor.x") is carries
