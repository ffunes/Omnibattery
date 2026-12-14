"""Fixed tariff by time bands: a price curve typed by hand, with no sensor."""
from datetime import date, datetime, timedelta

from custom_components.omnibattery.pricing import calculations

BASE = 0.10
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
ALL_DAYS = [*WEEKDAYS, "sat", "sun"]
WEDNESDAY = date(2026, 11, 25)
SATURDAY = date(2026, 11, 28)
SUNDAY = date(2026, 11, 29)


def band(start, end, price, days=ALL_DAYS):
    return {"start_time": start, "end_time": end, "days": days, "price": price}


def prices(day, bands, workdays=None):
    """The 96 quarter-hour prices of ``day``."""
    slots = calculations.fixed_tariff_price_slots([day], bands, BASE, workdays)
    return [slot.price for slot in slots]


def quarters(hours):
    return int(hours * 4)


def test_every_day_is_96_priced_quarters_with_the_base_price_outside_the_bands():
    days = [WEDNESDAY, WEDNESDAY + timedelta(days=1)]
    slots = calculations.fixed_tariff_price_slots(
        days, [band("01:00:00", "02:00:00", 0.05)], BASE
    )
    assert len(slots) == 192
    assert slots[0].start == datetime(2026, 11, 25) and slots[-1].end == datetime(2026, 11, 27)
    assert all(slot.end - slot.start == timedelta(minutes=15) for slot in slots)
    assert all(a.end == b.start for a, b in zip(slots, slots[1:]))
    assert [slot.price for slot in slots[:96]] == (
        [BASE] * 4 + [0.05] * 4 + [BASE] * quarters(22)
    )


def test_the_last_row_wins_italy_in_two_rows():
    f1, f2, f3 = 0.30, 0.25, BASE
    italy = [
        band("07:00:00", "23:00:00", f2, [*WEEKDAYS, "sat"]),
        band("08:00:00", "19:00:00", f1, WEEKDAYS),
    ]
    assert prices(WEDNESDAY, italy) == (
        [f3] * quarters(7) + [f2] * quarters(1) + [f1] * quarters(11)
        + [f2] * quarters(4) + [f3] * quarters(1)
    )
    assert prices(SATURDAY, italy) == (
        [f3] * quarters(7) + [f2] * quarters(16) + [f3] * quarters(1)
    )
    assert prices(SUNDAY, italy) == [f3] * 96


def test_a_band_across_midnight_covers_both_ends_of_each_of_its_days():
    night = [band("23:00:00", "07:00:00", 0.05, ["sat"])]
    assert prices(SATURDAY, night) == (
        [0.05] * quarters(7) + [BASE] * quarters(16) + [0.05] * quarters(1)
    )
    # Sunday is not ticked: its small hours are not part of Saturday's row.
    assert prices(SUNDAY, night) == [BASE] * 96


def test_an_end_at_midnight_is_the_end_of_the_day():
    assert prices(WEDNESDAY, [band("08:00:00", "00:00:00", 0.2)]) == (
        [BASE] * quarters(8) + [0.2] * quarters(16)
    )


def test_equal_start_and_end_is_the_whole_day():
    assert prices(SATURDAY, [band("00:00:00", "00:00:00", 0.05, ["sat"])]) == [0.05] * 96
    assert prices(SATURDAY, [band("07:00:00", "07:00:00", 0.05, ["sat"])]) == [0.05] * 96
    assert prices(SUNDAY, [band("00:00:00", "00:00:00", 0.05, ["sat"])]) == [BASE] * 96


def test_a_holiday_is_priced_as_a_sunday():
    bands = [band("08:00:00", "20:00:00", 0.3, WEEKDAYS), band("10:00:00", "12:00:00", 0.2, ["sun"])]
    sunday = [BASE] * quarters(10) + [0.2] * quarters(2) + [BASE] * quarters(12)
    assert prices(SUNDAY, bands) == sunday
    assert prices(WEDNESDAY, bands, {WEDNESDAY: False}) == sunday
    assert prices(WEDNESDAY, bands, {WEDNESDAY: True}) != sunday
    # Workday says "not a working day" for every Saturday: it stays a Saturday.
    assert prices(SATURDAY, bands, {SATURDAY: False}) == [BASE] * 96


def test_a_boundary_at_half_past_midnight():
    assert prices(WEDNESDAY, [band("00:30:00", "01:00:00", 0.05)]) == (
        [BASE] * 2 + [0.05] * 2 + [BASE] * 92
    )
    assert prices(WEDNESDAY, [band("23:00:00", "00:30:00", 0.05)]) == (
        [0.05] * 2 + [BASE] * 90 + [0.05] * 4
    )


def test_a_boundary_off_the_quarter_counts_from_the_next_quarter():
    assert prices(WEDNESDAY, [band("09:10:00", "09:40:00", 0.05)])[36:40] == [
        BASE, 0.05, 0.05, BASE,
    ]


def test_the_spanish_20td_in_three_rows_matches_its_own_provider_for_a_week():
    punta, llano, valle = 0.20, 0.15, 0.08
    bands = [
        band("08:00:00", "00:00:00", llano, WEEKDAYS),
        band("10:00:00", "14:00:00", punta, WEEKDAYS),
        band("18:00:00", "22:00:00", punta, WEEKDAYS),
    ]
    week = [date(2026, 12, 7) + timedelta(days=offset) for offset in range(7)]
    workdays = {day: day != date(2026, 12, 8) for day in week}  # Tuesday holiday
    hourly = calculations.td20_price_slots(week, punta, llano, valle, workdays)
    quarterly = calculations.fixed_tariff_price_slots(week, bands, valle, workdays)
    assert len(hourly) == 7 * 24 and len(quarterly) == 7 * 96
    for index, hour in enumerate(hourly):
        for quarter in quarterly[index * 4:index * 4 + 4]:
            assert hour.start <= quarter.start and quarter.end <= hour.end
            assert quarter.price == hour.price, quarter.start
