"""Planned window of an excluded device (docs/plans/evcc-carga-planificada, phases 1 and 4).

The pure resolver turns what the device's entities said (a window, an energy
figure, a power, maybe its slots) into the pieces the plan will reserve;
``ExternalLoads.planned_loads`` reads those entities. One test per row of the
plan's sensor table, then the estimation, the slot list and a clock change.
``now`` is always passed in: freezegun cannot patch Home Assistant's clock.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from homeassistant.util import dt as dt_util

from custom_components.omnibattery.infra.external_loads import ExternalLoads
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.planned_load import (
    STATUS_INVALID,
    STATUS_NO_ENERGY,
    STATUS_NO_PLAN,
    STATUS_PAST,
    STATUS_VALID,
    planned_kwh,
    resolve_planned_load,
)

MADRID = ZoneInfo("Europe/Madrid")
H = timedelta(hours=1)


def _at(hour, minute=0, day=11):
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def _resolve(**overrides):
    args = dict(
        window=None, energy_kwh=(), power_w=4000.0, slots=None, present=True,
        solar_surplus=False, now=_at(20), horizon_end=None, price_slots=(),
    )
    args.update(overrides)
    return resolve_planned_load("Car", **args)


def _spans(load):
    return [(p.start.astimezone(UTC), p.end.astimezone(UTC)) for p in load.pieces]


def _kwh(load):
    return planned_kwh([load], _at(0, day=1), _at(0, day=28))


def _hourly(start, prices):
    return [PriceSlot(start + i * H, start + (i + 1) * H, p) for i, p in enumerate(prices)]


# ----------------------------------------------------------------------
# The sensor table, pure rows
# ----------------------------------------------------------------------

def test_both_dates_unknown_is_no_plan():
    load = _resolve(window=(None, None), energy_kwh=(10.0,))
    assert load.status == STATUS_NO_PLAN and load.pieces == ()


def test_a_window_already_over_is_past():
    load = _resolve(window=(_at(10), _at(12)), energy_kwh=(10.0,))
    assert load.status == STATUS_PAST and load.pieces == ()
    assert load.window == (_at(10), _at(12))


def test_a_window_in_progress_starts_now():
    load = _resolve(window=(_at(19), _at(23)), energy_kwh=(100.0,))
    assert _spans(load) == [(_at(20), _at(23))]


@pytest.mark.parametrize("end", [_at(21), _at(22)])
def test_an_end_not_after_the_start_is_invalid(end):
    load = _resolve(window=(_at(22), end), energy_kwh=(10.0,))
    assert load.status == STATUS_INVALID and load.pieces == ()


def test_a_window_past_the_horizon_is_clipped_to_it():
    load = _resolve(window=(_at(21), _at(5, day=12)), energy_kwh=(100.0,), horizon_end=_at(23))
    assert _spans(load) == [(_at(21), _at(23))]


def test_zero_energy_reserves_nothing_and_does_not_fall_through():
    load = _resolve(window=(_at(21), _at(23)), energy_kwh=(0.0, 10.0))
    assert load.status == STATUS_VALID and load.pieces == () and load.energy_kwh == 0.0


def test_more_energy_than_the_window_holds_takes_the_whole_window():
    load = _resolve(window=(_at(21), _at(23)), energy_kwh=(20.0,))
    assert _spans(load) == [(_at(21), _at(23))]
    assert _kwh(load) == pytest.approx(8.0)


def test_the_next_energy_figure_is_used_when_the_first_is_unreadable():
    load = _resolve(window=(_at(21), _at(23)), energy_kwh=(None, 4.0))
    assert load.energy_kwh == 4.0 and _kwh(load) == pytest.approx(4.0)


def test_without_any_energy_figure_nothing_is_reserved_but_the_window_shows():
    load = _resolve(window=(_at(21), _at(23)), energy_kwh=(None, None))
    assert load.status == STATUS_NO_ENERGY and load.pieces == ()
    assert load.window == (_at(21), _at(23))


def test_an_absent_device_reserves_nothing():
    load = _resolve(window=(_at(21), _at(23)), energy_kwh=(4.0,), present=False)
    assert load.status == STATUS_VALID and load.pieces == ()


def test_nothing_readable_is_no_load():
    assert _resolve(window=None, slots=None) is None


def test_an_absurd_energy_figure_takes_the_whole_window_without_overflowing():
    load = _resolve(window=(_at(21), _at(23)), energy_kwh=(1e300,))
    assert _spans(load) == [(_at(21), _at(23))]


# ----------------------------------------------------------------------
# Estimation inside the window
# ----------------------------------------------------------------------

def test_the_cheapest_quarters_are_reserved():
    load = _resolve(
        window=(_at(21), _at(1, day=12)), energy_kwh=(4.0,),
        price_slots=_hourly(_at(21), [0.3, 0.1, 0.2, 0.3]),
    )
    assert _spans(load) == [(_at(22), _at(23))]
    assert _kwh(load) == pytest.approx(4.0)


def test_a_tie_goes_to_the_later_quarters():
    load = _resolve(
        window=(_at(21), _at(1, day=12)), energy_kwh=(4.0,),
        price_slots=_hourly(_at(21), [0.1, 0.3, 0.1, 0.3]),
    )
    assert _spans(load) == [(_at(23), _at(0, day=12))]


def test_the_leftover_is_trimmed_off_the_earliest_quarter():
    load = _resolve(
        window=(_at(21), _at(1, day=12)), energy_kwh=(4.0 * 50 / 60,),
        price_slots=_hourly(_at(21), [0.3, 0.1, 0.2, 0.3]),
    )
    assert _spans(load) == [(_at(22, 10), _at(23))]
    assert _kwh(load) == pytest.approx(4.0 * 50 / 60)


def test_a_leftover_longer_than_the_earliest_quarter_goes_on_into_the_next():
    # 21:08-21:15 is the cheapest, 7 minutes; 55 minutes needed: 52 cheap ones
    # plus 22:45, 12 too many, taken off the earliest: all 7, then 5 more.
    load = _resolve(
        window=(_at(21, 8), _at(23)), now=_at(21, 8), energy_kwh=(4.0 * 55 / 60,),
        price_slots=_hourly(_at(21), [0.1, 0.2]),
    )
    assert _spans(load) == [(_at(21, 20), _at(22)), (_at(22, 45), _at(23))]
    assert _kwh(load) == pytest.approx(4.0 * 55 / 60)


def test_without_prices_one_block_against_the_end():
    load = _resolve(window=(_at(21), _at(1, day=12)), energy_kwh=(6.0,))
    assert _spans(load) == [(_at(23, 30), _at(1, day=12))]
    assert _kwh(load) == pytest.approx(6.0)


def test_quarters_past_the_last_price_are_taken_first():
    window = (_at(21), _at(1, day=12))
    # evcc counts on the time after its last rate: 23:00-01:00 holds the 2 h.
    load = _resolve(window=window, energy_kwh=(8.0,), price_slots=_hourly(_at(21), [0.1, 0.3]))
    assert _spans(load) == [(_at(23), _at(1, day=12))]
    # Only what does not fit there spends a priced quarter, the cheapest one.
    load = _resolve(window=window, energy_kwh=(12.0,), price_slots=_hourly(_at(21), [0.1, 0.3]))
    assert _spans(load) == [(_at(21), _at(22)), (_at(23), _at(1, day=12))]
    # And past the horizon the plan reserves nothing.
    load = _resolve(window=window, energy_kwh=(4.0,), horizon_end=_at(23),
                    price_slots=_hourly(_at(21), [0.2, 0.2]))
    assert load.status == STATUS_VALID and load.pieces == ()


def _moved(reference, current, now, horizon):
    """The re-plan trigger's measure: kWh moved over the quarters still to come."""
    moved, start = 0.0, now
    while start < horizon:
        end = min(
            start.replace(minute=start.minute // 15 * 15, second=0, microsecond=0)
            + timedelta(minutes=15),
            horizon,
        )
        moved += abs(planned_kwh([current], start, end) - planned_kwh([reference], start, end))
        start = end
    return moved


def _worst_move_while_charging(*, lag_s, rounding, drawing):
    # 20 kWh at 11 kW in a 01:00-05:00 window whose cheap block is 02:00-04:00:
    # estimated 02:10:55-04:00, and the car starts right there.
    window, horizon = (_at(1, day=12), _at(5, day=12)), _at(8, day=12)
    prices = _hourly(_at(18), [0.30] * 6 + [0.20, 0.20, 0.10, 0.10] + [0.20] * 4)

    def read(now, energy, drawing):
        return _resolve(window=window, energy_kwh=(energy,), power_w=11000.0, now=now,
                        horizon_end=horizon, price_slots=prices, drawing=drawing)

    reference = read(_at(0, 30, day=12), 20.0, False)
    car_start = reference.pieces[0].start
    assert _spans(reference) == [(car_start, _at(4, day=12))]
    assert _at(2, 10, day=12) < car_start < _at(2, 11, day=12)
    now, worst = car_start + timedelta(seconds=30), 0.0
    while now < _at(4, day=12):
        drawn = 11.0 * max(0.0, (now - car_start).total_seconds() - lag_s) / 3600.0
        energy = max(0.0, 20.0 - drawn)
        if rounding:
            energy = round(energy / rounding) * rounding
        worst = max(worst, _moved(reference, read(now, energy, drawing), now, horizon))
        now += timedelta(seconds=30)
    return worst


@pytest.mark.parametrize(("lag_s", "rounding"), [(0, None), (60, None), (0, 0.1)])
def test_a_device_that_draws_keeps_its_estimate_between_reads(lag_s, rounding):
    # Its energy reading lags or is rounded, as real ones are. Far under the
    # 2 kWh that re-plans.
    assert _worst_move_while_charging(lag_s=lag_s, rounding=rounding, drawing=True) < 0.5


def test_without_the_drawing_rule_a_lagging_reading_moved_whole_quarters():
    # What the rule is for: off the earliest, the quarter the car is in lost
    # its reservation and a later one gained it, 2.75 kWh each, every 15 minutes.
    assert _worst_move_while_charging(lag_s=60, rounding=None, drawing=False) > 2.0


def test_a_window_longer_than_a_week_is_invalid():
    load = _resolve(window=(_at(21), _at(21, day=19)), energy_kwh=(6.0,))
    assert load.status == STATUS_INVALID and load.pieces == ()


def test_a_date_the_timezone_cannot_hold_is_no_load():
    # evcc's "no plan" is year 1; read raw, with a real end beside it.
    start = datetime(1, 1, 1, tzinfo=UTC)
    now = datetime(2026, 12, 11, 20, tzinfo=MADRID)
    assert _resolve(window=(start, _at(23)), energy_kwh=(6.0,), now=now) is None


# ----------------------------------------------------------------------
# Slot list
# ----------------------------------------------------------------------

def test_the_evcc_plan_shape_is_used_as_given_and_wins_over_the_window():
    slots = [
        {"start": "2026-12-11T22:00:00Z", "end": "2026-12-11T23:00:00Z", "value": 0.12},
        {"start": "2026-12-12T03:00:00+00:00", "end": "2026-12-12T04:00:00+00:00", "value": 0.10},
    ]
    load = _resolve(window=(_at(21), _at(5, day=12)), energy_kwh=(100.0,), slots=slots)
    assert load.exact is True and load.status == STATUS_VALID
    assert _spans(load) == [(_at(22), _at(23)), (_at(3, day=12), _at(4, day=12))]
    assert load.window == (_at(22), _at(4, day=12))
    assert _kwh(load) == pytest.approx(8.0)


def test_a_slot_may_carry_its_power_or_its_energy():
    slots = [
        {"start": _at(21), "end": _at(22), "power_w": 2000},
        {"start": _at(22, 30), "end": _at(23), "energy_kwh": 1.5},
    ]
    load = _resolve(slots=slots)
    assert [p.power_w for p in load.pieces] == pytest.approx([2000.0, 3000.0])
    assert _kwh(load) == pytest.approx(3.5)


def test_overlapping_slots_are_merged_not_counted_twice():
    slots = [
        {"start": _at(22), "end": _at(23)},
        {"start": _at(22, 30), "end": _at(23, 30)},
        {"start": _at(22, 15), "end": _at(22, 45)},
    ]
    load = _resolve(slots=slots)
    assert _spans(load) == [(_at(22), _at(23, 30))]
    assert _kwh(load) == pytest.approx(6.0)


def test_past_slots_are_dropped_and_one_in_progress_starts_now():
    slots = [
        {"start": _at(18), "end": _at(19)},
        {"start": _at(19, 30), "end": _at(20, 30)},
        {"start": _at(22), "end": _at(23)},
    ]
    load = _resolve(slots=slots)
    assert _spans(load) == [(_at(20), _at(20, 30)), (_at(22), _at(23))]
    assert load.energy_kwh == pytest.approx(6.0)


def test_slots_all_over_are_past_and_an_empty_list_is_no_plan():
    assert _resolve(slots=[{"start": _at(18), "end": _at(19)}]).status == STATUS_PAST
    load = _resolve(slots=[], window=(_at(21), _at(23)), energy_kwh=(4.0,))
    assert load.status == STATUS_NO_PLAN and load.exact is True


@pytest.mark.parametrize("slots", [
    "2026-12-11T22:00:00Z",
    {"start": "2026-12-11T22:00:00Z", "end": "2026-12-11T23:00:00Z"},
    [{"start": "tonight", "end": "2026-12-11T23:00:00Z"}],
    [{"start": "2026-12-11T22:00:00Z"}],
    [{"start": "2026-12-11T23:00:00Z", "end": "2026-12-11T22:00:00Z"}],
    [{"start": "2026-12-11T22:00:00Z", "end": "2026-12-11T23:00:00Z", "power_w": "fast"}],
    [{"start": "2026-12-11T22:00:00Z", "end": "2026-12-11T23:00:00Z", "power_w": -5}],
    ["2026-12-11T22:00:00Z"],
])
def test_a_malformed_slot_list_falls_back_to_the_window(slots):
    load = _resolve(slots=slots, window=(_at(21), _at(23)), energy_kwh=(100.0,))
    assert load.exact is False
    assert _spans(load) == [(_at(21), _at(23))]


def test_a_slot_madrid_cannot_hold_makes_the_list_unusable():
    # Year 1 at 00:00 UTC is before year 1 in Madrid's local mean time.
    slots = [{"start": "0001-01-01T00:00:00+00:00", "end": "0001-01-01T01:00:00+00:00"}]
    load = _resolve(slots=slots, window=(_at(21), _at(23)), energy_kwh=(100.0,),
                    now=_at(20).astimezone(MADRID))
    assert load.exact is False and _spans(load) == [(_at(21), _at(23))]


# ----------------------------------------------------------------------
# Clock change (Europe/Madrid, aware datetimes)
# ----------------------------------------------------------------------

def _madrid(utc_dt):
    return utc_dt.astimezone(MADRID)


def test_spring_forward_window_lands_in_the_right_quarters():
    # 29 March 2026: 02:00 CET jumps to 03:00 CEST. 01:00 CET-05:00 CEST is 3 h.
    start = _madrid(datetime(2026, 3, 29, 0, tzinfo=UTC))
    end = _madrid(datetime(2026, 3, 29, 3, tzinfo=UTC))
    now = _madrid(datetime(2026, 3, 28, 23, 30, tzinfo=UTC))
    prices = [_madrid(datetime(2026, 3, 29, h, tzinfo=UTC)) for h in range(4)]
    slots = [PriceSlot(a, b, p) for a, b, p in zip(prices, prices[1:], [0.3, 0.1, 0.3])]

    # Exactly 3 h of energy fills it; on the wall clock it would look 4 h long.
    whole = resolve_planned_load(
        "Car", window=(start, end), energy_kwh=(12.0,), power_w=4000.0, slots=None,
        present=True, solar_surplus=False, now=now, horizon_end=None, price_slots=slots,
    )
    (piece,) = whole.pieces
    assert piece.start.astimezone(UTC) == datetime(2026, 3, 29, 0, tzinfo=UTC)
    assert piece.end.astimezone(UTC) - piece.start.astimezone(UTC) == 3 * H

    load = resolve_planned_load(
        "Car", window=(start, end), energy_kwh=(4.0,), power_w=4000.0, slots=None,
        present=True, solar_surplus=False, now=now, horizon_end=None, price_slots=slots,
    )
    (piece,) = load.pieces
    assert piece.start.astimezone(UTC) == datetime(2026, 3, 29, 1, tzinfo=UTC)
    assert piece.end.astimezone(UTC) == datetime(2026, 3, 29, 2, tzinfo=UTC)
    assert (piece.start.hour, piece.start.tzinfo) == (3, MADRID)


def test_fall_back_window_lands_in_the_second_two_oclock():
    # 25 October 2026: 03:00 CEST falls back to 02:00 CET. 01:00 CEST-04:00 CET is 4 h.
    start = _madrid(datetime(2026, 10, 24, 23, tzinfo=UTC))
    end = _madrid(datetime(2026, 10, 25, 3, tzinfo=UTC))
    now = _madrid(datetime(2026, 10, 24, 22, 30, tzinfo=UTC))
    hours = [_madrid(datetime(2026, 10, 24, 23, tzinfo=UTC) + i * H) for i in range(5)]
    # 01 CEST, 02 CEST, 02 CET (the cheap one), 03 CET.
    slots = [PriceSlot(a, b, p) for a, b, p in zip(hours, hours[1:], [0.3, 0.3, 0.1, 0.3])]

    whole = resolve_planned_load(
        "Car", window=(start, end), energy_kwh=(16.0,), power_w=4000.0, slots=None,
        present=True, solar_surplus=False, now=now, horizon_end=None, price_slots=slots,
    )
    (piece,) = whole.pieces
    assert piece.end.astimezone(UTC) - piece.start.astimezone(UTC) == 4 * H

    load = resolve_planned_load(
        "Car", window=(start, end), energy_kwh=(4.0,), power_w=4000.0, slots=None,
        present=True, solar_surplus=False, now=now, horizon_end=None, price_slots=slots,
    )
    (piece,) = load.pieces
    assert piece.start.astimezone(UTC) == datetime(2026, 10, 25, 1, tzinfo=UTC)
    assert piece.end.astimezone(UTC) == datetime(2026, 10, 25, 2, tzinfo=UTC)
    assert (piece.start.hour, piece.start.fold) == (2, 1)


# ----------------------------------------------------------------------
# ExternalLoads.planned_loads: the rows that need the entities
# ----------------------------------------------------------------------

class _States:
    def __init__(self, mapping):
        self.mapping = mapping

    def get(self, entity_id):
        return self.mapping.get(entity_id)


def _st(value, **attributes):
    return SimpleNamespace(state=str(value), attributes=attributes)


def _iso(dt):
    return dt.isoformat()


def _device(**overrides):
    device = {
        "power_sensor": "sensor.wallbox",
        "planned_start_sensor": "sensor.start",
        "planned_end_sensor": "sensor.end",
        "planned_energy_sensor": "sensor.energy",
        "planned_power_w": 4000.0,
    }
    device.update(overrides)
    return device


def _states(start=_at(21), end=_at(23), energy=4.0, **extra):
    states = {
        "sensor.start": _st(start if isinstance(start, str) else _iso(start)),
        "sensor.end": _st(end if isinstance(end, str) else _iso(end)),
        "sensor.energy": _st(energy, unit_of_measurement="kWh"),
    }
    states.update(extra)
    return states


def _loads(device, states):
    hass = SimpleNamespace(states=_States(states))
    entry = SimpleNamespace(data={"excluded_devices": [device]})
    controller = SimpleNamespace(solar_production_sensor=None, home_consumption_sensor=None)
    return ExternalLoads(hass, entry, controller)


def _planned(loads, now=_at(20), horizon_end=_at(12, day=12), price_slots=()):
    return loads.planned_loads(now=now, horizon_end=horizon_end, price_slots=price_slots)


def test_a_device_without_planned_fields_plans_nothing():
    loads = _loads({"power_sensor": "sensor.wallbox", "planned_power_w": 4000.0}, _states())
    assert _planned(loads) == []


@pytest.mark.parametrize("override", [
    {"included_in_consumption": False},
    {"ev_charger_no_telemetry": True},
    {"planned_power_w": None},
    {"planned_end_sensor": None},
])
def test_devices_outside_the_meter_or_without_telemetry_plan_nothing(override):
    assert _planned(_loads(_device(**override), _states())) == []


def test_a_planned_window_reserves_its_energy():
    (load,) = _planned(_loads(_device(), _states()))
    assert load.status == STATUS_VALID and load.exact is False
    assert load.name == "Wallbox"
    assert _kwh(load) == pytest.approx(4.0)


def test_unknown_dates_read_as_no_plan():
    (load,) = _planned(_loads(_device(), _states(start="unknown", end="unknown")))
    assert load.status == STATUS_NO_PLAN and load.pieces == ()


def test_unavailable_dates_keep_the_last_reading_for_an_hour():
    states = _states(end=_at(5, day=12), energy=100.0)
    loads = _loads(_device(), states)
    (before,) = _planned(loads)
    states["sensor.start"] = _st("unavailable")
    (during,) = _planned(loads, now=_at(20, 59))
    assert during.window == before.window and during.pieces
    assert _planned(loads, now=_at(21, 1)) == []


def test_unavailable_dates_stop_counting_when_their_window_ends():
    states = _states(start=_at(19), end=_at(20, 20), energy=100.0)
    loads = _loads(_device(), states)
    _planned(loads)
    del states["sensor.end"]
    assert len(_planned(loads, now=_at(20, 10))) == 1
    assert _planned(loads, now=_at(20, 25)) == []


def test_only_one_readable_date_counts_as_unavailable():
    loads = _loads(_device(), _states(end="unknown"))
    assert _planned(loads) == []


def test_an_incoherent_window_is_logged_once(caplog):
    loads = _loads(_device(), _states(start=_at(23), end=_at(21)))
    with caplog.at_level(logging.WARNING):
        (load,) = _planned(loads)
        _planned(loads)
        loads.device_state(0)
    assert load.status == STATUS_INVALID and load.pieces == ()
    assert sum("planned window" in r.getMessage() for r in caplog.records) == 1


def test_remaining_demand_stands_in_for_an_unreadable_energy_sensor():
    states = _states(energy="unavailable", **{"sensor.demand": _st(2.0, unit_of_measurement="kWh")})
    (load,) = _planned(_loads(_device(remaining_demand_sensor="sensor.demand"), states))
    assert load.energy_kwh == pytest.approx(2.0)


def test_no_energy_sensor_reads_as_no_energy():
    (load,) = _planned(_loads(_device(planned_energy_sensor=None), _states()))
    assert load.status == STATUS_NO_ENERGY and load.window is not None


def test_an_absent_device_reserves_nothing_through_the_presence_gate():
    states = _states(**{"binary_sensor.plugged": _st("off")})
    (load,) = _planned(_loads(_device(remaining_demand_presence_sensor="binary_sensor.plugged"), states))
    assert load.status == STATUS_VALID and load.pieces == ()
    states["binary_sensor.plugged"] = _st("on")
    (load,) = _planned(_loads(_device(remaining_demand_presence_sensor="binary_sensor.plugged"), states))
    assert _kwh(load) == pytest.approx(4.0)


def test_a_disabled_device_reserves_nothing():
    (load,) = _planned(_loads(_device(enabled=False), _states()))
    assert load.pieces == ()


def test_the_exclusion_percentage_does_not_scale_the_reservation():
    (load,) = _planned(_loads(_device(exclusion_pct=50), _states()))
    assert _kwh(load) == pytest.approx(4.0)


def test_the_solar_surplus_option_is_carried():
    (load,) = _planned(_loads(_device(allow_solar_surplus=True), _states()))
    assert load.solar_surplus is True


@pytest.mark.parametrize("attribute", ["slots", "plan"])
def test_a_slots_entity_wins_over_the_window(attribute):
    slots = [{"start": _iso(_at(22)), "end": _iso(_at(22, 30)), "value": 0.1}]
    states = _states(**{"sensor.evcc_plan": _st("on", **{attribute: slots})})
    (load,) = _planned(_loads(_device(planned_slots_entity="sensor.evcc_plan"), states))
    assert load.exact is True and _spans(load) == [(_at(22), _at(22, 30))]


def test_an_unusable_slots_entity_falls_back_to_the_window():
    states = _states(**{"sensor.evcc_plan": _st("on", plan="garbage")})
    (load,) = _planned(_loads(_device(planned_slots_entity="sensor.evcc_plan"), states))
    assert load.exact is False and _kwh(load) == pytest.approx(4.0)


@pytest.fixture
def madrid_default_zone():
    previous = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(MADRID)
    yield
    dt_util.set_default_time_zone(previous)


def test_naive_dates_are_local_and_a_naive_now_gets_naive_local_times(madrid_default_zone):
    # input_datetime publishes local wall time without a zone; a timestamp
    # sensor publishes UTC. The control plan runs on naive local time.
    states = _states(start="2026-12-11 22:00:00", end="2026-12-11T23:00:00+00:00", energy=100.0)
    loads = _loads(_device(), states)

    (load,) = _planned(loads, now=datetime(2026, 12, 11, 20, 0), horizon_end=datetime(2026, 12, 12, 8))
    assert [(p.start, p.end) for p in load.pieces] == [
        (datetime(2026, 12, 11, 22, 0), datetime(2026, 12, 12, 0, 0))
    ]

    (load,) = _planned(loads, now=_at(19), horizon_end=_at(7, day=12))
    assert [(p.start, p.end) for p in load.pieces] == [(_at(21), _at(23))]
    assert load.pieces[0].start.tzinfo == UTC


def test_evccs_year_one_is_no_plan_and_does_not_crash(madrid_default_zone):
    # evcc's "no plan" date, as a raw REST sensor would pass it on.
    states = _states(start="0001-01-01T00:00:00+00:00", end="0001-01-01T00:00:00Z")
    loads = _loads(_device(), states)
    (load,) = _planned(loads, now=datetime(2026, 12, 11, 20), horizon_end=datetime(2026, 12, 12, 8))
    assert load.status == STATUS_NO_PLAN
    assert loads.device_state(0)[1]["planned_window_status"] == STATUS_NO_PLAN


@pytest.mark.parametrize("zone", ["Europe/Madrid", "Europe/Amsterdam"])
def test_a_year_one_start_beside_a_real_end_is_unreadable_not_a_crash(zone):
    # Two sensors polled apart while evcc changes its plan. Year 1 converts in
    # no zone: before UTC east of Greenwich, out of range west of it.
    previous = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(ZoneInfo(zone))
    try:
        states = _states(start="0001-01-01 00:00:00", end="2026-12-11T23:00:00+00:00")
        loads = _loads(_device(), states)
        assert _planned(loads, now=datetime(2026, 12, 11, 20), horizon_end=datetime(2026, 12, 12, 8)) == []
        assert "planned_window_status" not in loads.device_state(0)[1]
        assert loads.claimable_solar_demand_kwh() is None
    finally:
        dt_util.set_default_time_zone(previous)


def test_the_device_status_shows_the_window_and_its_status():
    now = dt_util.now()
    states = _states(start=now + H, end=now + 3 * H)
    loads = _loads(_device(), states)
    _state, attrs = loads.device_state(0)
    assert attrs["planned_window_status"] == STATUS_VALID
    assert dt_util.parse_datetime(attrs["planned_window_start"]) == now + H

    loads = _loads({"power_sensor": "sensor.wallbox"}, {})
    assert "planned_window_status" not in loads.device_state(0)[1]


# ----------------------------------------------------------------------
# The equal-share solar claim drops by what the window already places
# ----------------------------------------------------------------------

def _claim(**device):
    now = dt_util.now()
    states = _states(start=now + H, end=now + 2 * H, energy=3.0,
                     **{"sensor.demand": _st(10.0, unit_of_measurement="kWh")})
    return _loads(_device(remaining_demand_sensor="sensor.demand", **device), states).claimable_solar_demand_kwh()


def test_the_claim_drops_by_the_energy_placed_in_the_window():
    # 3 kWh planned in the window: 7 of the 10 kWh still to come are left to the sun.
    assert _claim() == pytest.approx(7.0)
    # Without a planned energy sensor the remaining demand fills the window: 4 kW x 1 h.
    assert _claim(planned_energy_sensor=None) == pytest.approx(6.0)


def test_the_claim_drops_whatever_the_solar_surplus_switch():
    assert _claim(allow_solar_surplus=True) == pytest.approx(7.0)


def test_the_exclusion_percentage_scales_what_is_left_to_claim():
    assert _claim(exclusion_pct=50) == pytest.approx(3.5)


def test_a_device_without_a_planned_window_claims_as_before():
    assert _claim(planned_start_sensor=None) == pytest.approx(10.0)


def test_the_claim_holds_within_a_quarter_while_a_window_runs(monkeypatch):
    # A window in progress places less every minute; the claim keys the energy
    # projection's cache, so it moves only from one quarter to the next.
    states = _states(start=_at(11), end=_at(13), energy="unavailable",
                     **{"sensor.demand": _st(10.0, unit_of_measurement="kWh")})
    loads = _loads(_device(remaining_demand_sensor="sensor.demand"), states)

    def claim_at(minute):
        monkeypatch.setattr(dt_util, "now", lambda *_a, **_k: _at(12, minute))
        return loads.claimable_solar_demand_kwh()

    # 4 kW from 12:00 to 13:00 placed: 6 of the 10 kWh left to claim.
    assert claim_at(1) == claim_at(14) == pytest.approx(6.0)
    assert claim_at(16) == pytest.approx(7.0)
