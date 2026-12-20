"""Planned load of an excluded device (docs/plans/evcc-carga-planificada).

The pure resolver turns what the device's entities said (when it plans to be
done, the energy still to draw, its power) into the pieces the plan will
reserve; ``ExternalLoads.planned_loads`` reads those entities. The rows of the
plan's sensor table, then the estimation and a clock change.
``now`` is always passed in: freezegun cannot patch Home Assistant's clock.
"""
from __future__ import annotations

import logging
from dataclasses import replace as dataclasses_replace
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
        end=None, energy_kwh=None, power_w=4000.0, present=True,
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

def test_no_end_is_no_plan():
    load = _resolve(end=None, energy_kwh=10.0)
    assert load.status == STATUS_NO_PLAN and load.pieces == () and load.end is None


def test_an_end_already_over_is_past():
    load = _resolve(end=_at(12), energy_kwh=10.0)
    assert load.status == STATUS_PAST and load.pieces == ()
    assert load.end == _at(12)


def test_an_end_past_the_horizon_is_clipped_to_it():
    load = _resolve(end=_at(5, day=12), energy_kwh=100.0, horizon_end=_at(23))
    assert _spans(load) == [(_at(20), _at(23))]


def test_zero_energy_reserves_nothing():
    load = _resolve(end=_at(23), energy_kwh=0.0)
    assert load.status == STATUS_VALID and load.pieces == () and load.energy_kwh == 0.0


def test_more_energy_than_fits_before_the_end_takes_everything_from_now():
    load = _resolve(end=_at(23), energy_kwh=20.0)
    assert _spans(load) == [(_at(20), _at(23))]
    assert _kwh(load) == pytest.approx(12.0)


def test_without_an_energy_figure_nothing_is_reserved_but_the_end_shows():
    load = _resolve(end=_at(23), energy_kwh=None)
    assert load.status == STATUS_NO_ENERGY and load.pieces == ()
    assert load.end == _at(23)


def test_an_absent_device_reserves_nothing():
    load = _resolve(end=_at(23), energy_kwh=4.0, present=False)
    assert load.status == STATUS_VALID and load.pieces == ()


def test_an_absurd_energy_figure_takes_everything_without_overflowing():
    load = _resolve(end=_at(23), energy_kwh=1e300)
    assert _spans(load) == [(_at(20), _at(23))]


# ----------------------------------------------------------------------
# Estimation between now and the end
# ----------------------------------------------------------------------

def test_the_cheapest_quarters_are_reserved():
    load = _resolve(
        now=_at(21), end=_at(1, day=12), energy_kwh=4.0,
        price_slots=_hourly(_at(21), [0.3, 0.1, 0.2, 0.3]),
    )
    assert _spans(load) == [(_at(22), _at(23))]
    assert _kwh(load) == pytest.approx(4.0)


def test_the_estimate_runs_from_now_whenever_the_device_means_to_start():
    # No start is read: a cheapest hour right now is taken, even if the
    # device's own plan began later.
    load = _resolve(end=_at(23), energy_kwh=4.0, price_slots=_hourly(_at(20), [0.1, 0.3, 0.3]))
    assert _spans(load) == [(_at(20), _at(21))]


def test_a_tie_goes_to_the_later_quarters():
    load = _resolve(
        now=_at(21), end=_at(1, day=12), energy_kwh=4.0,
        price_slots=_hourly(_at(21), [0.1, 0.3, 0.1, 0.3]),
    )
    assert _spans(load) == [(_at(23), _at(0, day=12))]


def test_the_leftover_is_trimmed_off_the_earliest_quarter():
    load = _resolve(
        now=_at(21), end=_at(1, day=12), energy_kwh=4.0 * 50 / 60,
        price_slots=_hourly(_at(21), [0.3, 0.1, 0.2, 0.3]),
    )
    assert _spans(load) == [(_at(22, 10), _at(23))]
    assert _kwh(load) == pytest.approx(4.0 * 50 / 60)


def test_a_leftover_longer_than_the_earliest_quarter_goes_on_into_the_next():
    # 21:08-21:15 is the cheapest, 7 minutes; 55 minutes needed: 52 cheap ones
    # plus 22:45, 12 too many, taken off the earliest: all 7, then 5 more.
    load = _resolve(
        now=_at(21, 8), end=_at(23), energy_kwh=4.0 * 55 / 60,
        price_slots=_hourly(_at(21), [0.1, 0.2]),
    )
    assert _spans(load) == [(_at(21, 20), _at(22)), (_at(22, 45), _at(23))]
    assert _kwh(load) == pytest.approx(4.0 * 55 / 60)


def test_without_prices_one_block_against_the_end():
    load = _resolve(end=_at(1, day=12), energy_kwh=6.0)
    assert _spans(load) == [(_at(23, 30), _at(1, day=12))]
    assert _kwh(load) == pytest.approx(6.0)


def test_quarters_past_the_last_price_are_taken_first():
    now, end = _at(21), _at(1, day=12)
    # evcc counts on the time after its last rate: 23:00-01:00 holds the 2 h.
    load = _resolve(now=now, end=end, energy_kwh=8.0, price_slots=_hourly(_at(21), [0.1, 0.3]))
    assert _spans(load) == [(_at(23), _at(1, day=12))]
    # Only what does not fit there spends a priced quarter, the cheapest one.
    load = _resolve(now=now, end=end, energy_kwh=12.0, price_slots=_hourly(_at(21), [0.1, 0.3]))
    assert _spans(load) == [(_at(21), _at(22)), (_at(23), _at(1, day=12))]
    # And past the horizon the plan reserves nothing.
    load = _resolve(now=now, end=end, energy_kwh=4.0, horizon_end=_at(23),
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
    # 20 kWh at 11 kW due by 05:00, the cheap block being 02:00-04:00:
    # estimated 02:10:55-04:00, and the car starts right there.
    end, horizon = _at(5, day=12), _at(8, day=12)
    prices = _hourly(_at(18), [0.30] * 6 + [0.20, 0.20, 0.10, 0.10] + [0.20] * 4)

    def read(now, energy, drawing):
        return _resolve(end=end, energy_kwh=energy, power_w=11000.0, now=now,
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


def test_an_end_more_than_a_week_away_is_invalid():
    load = _resolve(end=_at(21, day=19), energy_kwh=6.0)
    assert load.status == STATUS_INVALID and load.pieces == ()


def test_a_date_the_timezone_cannot_hold_is_no_load():
    # evcc's "no plan" is year 1, read raw.
    now = datetime(2026, 12, 11, 20, tzinfo=MADRID)
    assert _resolve(end=datetime(1, 1, 1, tzinfo=UTC), energy_kwh=6.0, now=now) is None


# ----------------------------------------------------------------------
# Clock change (Europe/Madrid, aware datetimes)
# ----------------------------------------------------------------------

def _madrid(utc_dt):
    return utc_dt.astimezone(MADRID)


def _car(now, end, energy, slots):
    return resolve_planned_load(
        "Car", end=end, energy_kwh=energy, power_w=4000.0, present=True,
        solar_surplus=False, now=now, horizon_end=None, price_slots=slots,
    )


def test_spring_forward_charge_lands_in_the_right_quarters():
    # 29 March 2026: 02:00 CET jumps to 03:00 CEST. 01:00 CET-05:00 CEST is 3 h.
    now = _madrid(datetime(2026, 3, 29, 0, tzinfo=UTC))
    end = _madrid(datetime(2026, 3, 29, 3, tzinfo=UTC))
    prices = [_madrid(datetime(2026, 3, 29, h, tzinfo=UTC)) for h in range(4)]
    slots = [PriceSlot(a, b, p) for a, b, p in zip(prices, prices[1:], [0.3, 0.1, 0.3])]

    # Exactly 3 h of energy fills it; on the wall clock it would look 4 h long.
    (piece,) = _car(now, end, 12.0, slots).pieces
    assert piece.start.astimezone(UTC) == datetime(2026, 3, 29, 0, tzinfo=UTC)
    assert piece.end.astimezone(UTC) - piece.start.astimezone(UTC) == 3 * H

    (piece,) = _car(now, end, 4.0, slots).pieces
    assert piece.start.astimezone(UTC) == datetime(2026, 3, 29, 1, tzinfo=UTC)
    assert piece.end.astimezone(UTC) == datetime(2026, 3, 29, 2, tzinfo=UTC)
    assert (piece.start.hour, piece.start.tzinfo) == (3, MADRID)


def test_fall_back_charge_lands_in_the_second_two_oclock():
    # 25 October 2026: 03:00 CEST falls back to 02:00 CET. 01:00 CEST-04:00 CET is 4 h.
    now = _madrid(datetime(2026, 10, 24, 23, tzinfo=UTC))
    end = _madrid(datetime(2026, 10, 25, 3, tzinfo=UTC))
    hours = [_madrid(datetime(2026, 10, 24, 23, tzinfo=UTC) + i * H) for i in range(5)]
    # 01 CEST, 02 CEST, 02 CET (the cheap one), 03 CET.
    slots = [PriceSlot(a, b, p) for a, b, p in zip(hours, hours[1:], [0.3, 0.3, 0.1, 0.3])]

    (piece,) = _car(now, end, 16.0, slots).pieces
    assert piece.end.astimezone(UTC) - piece.start.astimezone(UTC) == 4 * H

    (piece,) = _car(now, end, 4.0, slots).pieces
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
        "planned_end_sensor": "sensor.end",
        "remaining_demand_sensor": "sensor.energy",
        "planned_power_w": 4000.0,
    }
    device.update(overrides)
    return device


def _states(end=_at(23), energy=4.0, **extra):
    states = {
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
    {"planned_end_sensor": None},
])
def test_devices_outside_the_meter_or_without_telemetry_plan_nothing(override):
    assert _planned(_loads(_device(**override), _states())) == []


def test_an_end_without_slots_or_a_power_reserves_nothing_and_says_so():
    (load,) = _planned(_loads(_device(planned_power_w=None), _states()))
    assert load.status == "no_slots" and load.pieces == ()


def test_a_planned_end_reserves_the_remaining_demand():
    (load,) = _planned(_loads(_device(), _states()))
    assert load.status == STATUS_VALID
    assert load.name == "Wallbox"
    assert _kwh(load) == pytest.approx(4.0)


def test_an_unknown_end_reads_as_no_plan():
    (load,) = _planned(_loads(_device(), _states(end="unknown")))
    assert load.status == STATUS_NO_PLAN and load.pieces == ()


def test_an_unavailable_end_keeps_the_last_reading_for_an_hour():
    states = _states(end=_at(5, day=12), energy=100.0)
    loads = _loads(_device(), states)
    (before,) = _planned(loads)
    states["sensor.end"] = _st("unavailable")
    (during,) = _planned(loads, now=_at(20, 59))
    assert during.end == before.end and during.pieces
    assert _planned(loads, now=_at(21, 1)) == []


def test_an_unavailable_end_stops_counting_when_it_passes():
    states = _states(end=_at(20, 20), energy=100.0)
    loads = _loads(_device(), states)
    _planned(loads)
    del states["sensor.end"]
    assert len(_planned(loads, now=_at(20, 10))) == 1
    assert _planned(loads, now=_at(20, 25)) == []


def test_an_end_too_far_away_is_logged_once(caplog):
    loads = _loads(_device(), _states(end=_at(21, day=25)))
    with caplog.at_level(logging.WARNING):
        (load,) = _planned(loads)
        _planned(loads)
        loads.device_state(0)
    assert load.status == STATUS_INVALID and load.pieces == ()
    assert sum("planned end" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.parametrize("loads", [
    _loads(_device(remaining_demand_sensor=None), _states()),
    _loads(_device(), _states(energy="unavailable")),
], ids=["no sensor", "unreadable"])
def test_without_a_readable_remaining_demand_it_reads_as_no_energy(loads):
    (load,) = _planned(loads)
    assert load.status == STATUS_NO_ENERGY and load.end is not None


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


@pytest.fixture
def madrid_default_zone():
    previous = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(MADRID)
    yield
    dt_util.set_default_time_zone(previous)


def test_a_naive_end_is_local_and_a_naive_now_gets_naive_local_times(madrid_default_zone):
    # input_datetime publishes local wall time without a zone; a timestamp
    # sensor publishes UTC. The control plan runs on naive local time.
    loads = _loads(_device(), _states(end="2026-12-11 23:00:00", energy=100.0))
    (load,) = _planned(loads, now=datetime(2026, 12, 11, 20, 0), horizon_end=datetime(2026, 12, 12, 8))
    assert [(p.start, p.end) for p in load.pieces] == [
        (datetime(2026, 12, 11, 20, 0), datetime(2026, 12, 11, 23, 0))
    ]

    loads = _loads(_device(), _states(end="2026-12-11T23:00:00+00:00", energy=100.0))
    (load,) = _planned(loads, now=datetime(2026, 12, 11, 20, 0), horizon_end=datetime(2026, 12, 12, 8))
    assert load.pieces[-1].end == datetime(2026, 12, 12, 0, 0)
    (load,) = _planned(loads, now=_at(19), horizon_end=_at(7, day=12))
    assert [(p.start, p.end) for p in load.pieces] == [(_at(19), _at(23))]
    assert load.pieces[0].start.tzinfo == UTC


@pytest.mark.parametrize("zone", ["Europe/Madrid", "Europe/Amsterdam"])
@pytest.mark.parametrize("end", ["0001-01-01T00:00:00Z", "0001-01-01 00:00:00"])
def test_evccs_year_one_is_no_plan_and_does_not_crash(zone, end):
    # evcc's "no plan" date, as a raw REST sensor would pass it on. Year 1
    # converts in no zone: before UTC east of Greenwich, out of range west of it.
    previous = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(ZoneInfo(zone))
    try:
        loads = _loads(_device(), _states(end=end))
        (load,) = _planned(loads, now=datetime(2026, 12, 11, 20), horizon_end=datetime(2026, 12, 12, 8))
        assert load.status == STATUS_NO_PLAN
        assert loads.device_state(0)[1]["planned_window_status"] == STATUS_NO_PLAN
    finally:
        dt_util.set_default_time_zone(previous)


def test_the_device_status_shows_the_end_and_its_status():
    now = dt_util.now()
    loads = _loads(_device(), _states(end=now + 3 * H))
    _state, attrs = loads.device_state(0)
    assert attrs["planned_window_status"] == STATUS_VALID
    assert dt_util.parse_datetime(attrs["planned_window_end"]) == now + 3 * H

    loads = _loads({"power_sensor": "sensor.wallbox"}, {})
    assert "planned_window_status" not in loads.device_state(0)[1]


# ----------------------------------------------------------------------
# The equal-share solar claim drops by what the planned load already places
# ----------------------------------------------------------------------

def _claim(energy=10.0, **device):
    # The claim reads the clock at the quarter's start: an end one hour after
    # it holds 4 kWh at 4 kW.
    now = dt_util.now()
    end = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0) + H
    return _loads(_device(**device), _states(end=end, energy=energy)).claimable_solar_demand_kwh()


def test_the_claim_drops_by_the_energy_placed_before_the_end():
    # 4 of the 10 kWh still to come fit before the end: 6 are left to the sun.
    assert _claim() == pytest.approx(6.0)


def test_a_charge_that_fits_before_its_end_leaves_nothing_to_claim():
    assert _claim(energy=3.0) == pytest.approx(0.0)


def test_once_the_end_has_passed_the_whole_demand_is_claimed_from_the_sun():
    # Nothing is placed any more: a demand sensor that stays above zero after
    # its charge (a fixed template) claims today's sun in full.
    loads = _loads(_device(), _states(end=dt_util.now() - H, energy=2.5))
    assert loads.claimable_solar_demand_kwh() == pytest.approx(2.5)


def test_the_claim_drops_whatever_the_solar_surplus_switch():
    # Its sun comes off the plan's intervals, piece by piece, not off the claim.
    assert _claim(allow_solar_surplus=True) == pytest.approx(6.0)


def test_the_exclusion_percentage_scales_what_is_left_to_claim():
    assert _claim(exclusion_pct=50) == pytest.approx(3.0)


def test_a_device_without_a_planned_end_claims_as_before():
    assert _claim(planned_end_sensor=None) == pytest.approx(10.0)


def test_the_claim_holds_within_a_quarter_while_a_charge_runs(monkeypatch):
    # A charge in progress places less every minute; the claim keys the energy
    # projection's cache, so it moves only from one quarter to the next.
    loads = _loads(_device(), _states(end=_at(13), energy=10.0))

    def claim_at(minute):
        monkeypatch.setattr(dt_util, "now", lambda *_a, **_k: _at(12, minute))
        return loads.claimable_solar_demand_kwh()

    # 4 kW from 12:00 to 13:00 placed: 6 of the 10 kWh left to claim.
    assert claim_at(1) == claim_at(14) == pytest.approx(6.0)
    assert claim_at(16) == pytest.approx(7.0)


# ----------------------------------------------------------------------
# A device on solar surplus takes the sun before its grid quarters
# ----------------------------------------------------------------------

# Dear by day, cheapest 02:00-05:00; 20 kWh at 4 kW (5 h) due by 07:00 tomorrow.
_NIGHT = [0.30] * 16 + [0.10] * 3 + [0.20] * 2  # from 10:00


def _sunny(surplus, **overrides):
    args = dict(
        end=_at(7, day=12), energy_kwh=20.0, now=_at(10), solar_surplus=True,
        price_slots=_hourly(_at(10), _NIGHT), surplus=surplus,
    )
    args.update(overrides)
    return _resolve(**args)


def _split(load):
    sun = sum(p.power_w * (p.end - p.start) / H for p in load.pieces if p.sun) / 1000.0
    return sun, _kwh(load) - sun


def test_todays_sun_goes_to_the_device_and_the_grid_keeps_the_rest():
    # 3 kWh of surplus in each of 11:00-13:00: 6 from the sun, 14 from the grid,
    # which drops its dearest hour and a half.
    load = _sunny([(_at(11), _at(12), 3.0), (_at(12), _at(13), 3.0)])
    assert _split(load) == (pytest.approx(6.0), pytest.approx(14.0))
    assert [(p.start, p.end, p.power_w) for p in load.pieces if p.sun] == [
        (_at(11), _at(12), 3000.0), (_at(12), _at(13), 3000.0),
    ]
    assert _spans(load)[2:] == [(_at(2, day=12), _at(5, day=12)), (_at(6, 30, day=12), _at(7, day=12))]


def test_the_sun_it_takes_is_capped_at_its_power_and_its_energy():
    # 9 kWh in one hour: 4 at its 4 kW. And a 3 kWh demand takes no more than 3.
    assert _split(_sunny([(_at(11), _at(12), 9.0)])) == (pytest.approx(4.0), pytest.approx(16.0))
    assert _split(_sunny([(_at(11), _at(12), 9.0)], energy_kwh=3.0)) == (pytest.approx(3.0), pytest.approx(0.0))


def test_sun_after_its_last_grid_quarter_finds_it_done():
    # Due by noon tomorrow: the night has charged it before tomorrow's sun.
    load = _sunny([(_at(9, day=12), _at(10, day=12), 3.0)], end=_at(12, day=12),
                  price_slots=_hourly(_at(10), _NIGHT + [0.30] * 5))
    assert _split(load) == (pytest.approx(0.0), pytest.approx(20.0))


def test_a_grid_quarter_in_the_sun_is_not_taken_twice():
    # The cheapest hour is a sunny one: it is a grid quarter (the plan gives it
    # that quarter's surplus first), so no sun piece sits on it.
    prices = _hourly(_at(10), [0.30, 0.05] + _NIGHT[2:])
    load = _sunny([(_at(11), _at(12), 3.0), (_at(12), _at(13), 3.0)], price_slots=prices)
    assert [(p.start, p.end) for p in load.pieces if p.sun] == [(_at(12), _at(13))]
    assert _kwh(load) == pytest.approx(20.0)


def test_the_switch_off_leaves_the_sun_alone():
    surplus = [(_at(11), _at(12), 3.0)]
    assert _sunny(surplus, solar_surplus=False) == _sunny((), solar_surplus=False)
    assert _sunny(()) == dataclasses_replace(_sunny((), solar_surplus=False), solar_surplus=True)


def test_a_device_drawing_the_sun_keeps_its_night_quarters():
    # At 11:30 it draws 3 kW of surplus, outside its grid quarters: that is the
    # sun, not a plan the estimate missed (which would reserve a block from now).
    load = _sunny([(_at(11), _at(12), 3.0)], now=_at(11, 30), drawing=True)
    assert _split(load) == (pytest.approx(1.5), pytest.approx(18.5))
    assert not any(p.start < _at(2, day=12) for p in load.pieces if not p.sun)
    # At its whole power it is on a plan the estimate missed: one block from now.
    load = _sunny([(_at(11), _at(12), 3.0)], now=_at(11, 30), drawing=True, full_power=True)
    assert _spans(load) == [(_at(11, 30), _at(16, 30))]


def test_the_plans_surplus_reaches_the_resolver():
    loads = _loads(_device(allow_solar_surplus=True), _states(end=_at(7, day=12), energy=20.0))
    (load,) = loads.planned_loads(
        now=_at(10), horizon_end=_at(12, day=12), price_slots=(), surplus=[(_at(11), _at(12), 3.0)]
    )
    assert _split(load) == (pytest.approx(3.0), pytest.approx(17.0))


def test_the_managed_charger_s_twin_reserves_nothing():
    """D10: an excluded device on the managed charger's power sensor is the car
    the charger already books; its planned load is not reserved a second time."""
    loads = _loads(_device(), _states())
    assert len(_planned(loads)) == 1
    loads._config_entry.data["chargers"] = [{"power_sensor": "sensor.wallbox"}]
    loads.ev_manager = SimpleNamespace(policies={})
    assert _planned(loads) == []
