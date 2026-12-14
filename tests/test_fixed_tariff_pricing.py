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


# ----------------------------------------------------------------------
# The engine reads the provider like any other curve
# ----------------------------------------------------------------------
import asyncio  # noqa: E402
import logging  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from custom_components.omnibattery.pricing.engine import PricingManager  # noqa: E402
from custom_components.omnibattery.tracking.savings_tracker import (  # noqa: E402
    has_price_source,
)

NIGHT = 0.05


def controller(**overrides):
    values = dict(
        price_integration_type="fixed_tariff",
        price_sensor=None,
        export_price_sensor=None,
        fixed_tariff_bands=[band("23:00:00", "07:00:00", NIGHT, WEEKDAYS)],
        fixed_tariff_base_price=BASE,
        td20_export_price=None,
        td20_workday_entity=None,
        _td20_workdays={},
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def manager(ctrl, now, hass=None):
    mgr = PricingManager(hass or SimpleNamespace(), ctrl)
    mgr._now = lambda: now
    return mgr


def test_engine_reads_current_price_and_two_days_of_slots():
    assert manager(controller(), datetime(2026, 11, 25, 23, 20))._get_current_price() == NIGHT
    mgr = manager(controller(), datetime(2026, 11, 25, 12))
    assert mgr._get_current_price() == BASE
    slots, _status = mgr._raw_price_slots()
    assert len(slots) == 192
    assert slots[0].start == datetime(2026, 11, 25) and slots[-1].end == datetime(2026, 11, 27)


def test_without_the_base_price_or_the_bands_there_are_no_slots_and_a_warning(caplog):
    for missing in ({"fixed_tariff_base_price": None}, {"fixed_tariff_bands": None}):
        caplog.clear()
        mgr = manager(controller(**missing), datetime(2026, 11, 25, 12))
        with caplog.at_level(logging.WARNING):
            assert mgr._raw_price_slots() == ([], "no_slots")
        assert "fixed tariff bands and prices are not configured" in caplog.text
        assert mgr._get_current_price() is None


def test_surplus_price_is_a_flat_export_curve_on_the_quarter_hour_grid():
    now = datetime(2026, 11, 25, 12)
    mgr = manager(controller(td20_export_price=0.04), now)
    assert mgr._has_export_curve()
    exports = mgr.get_future_export_price_slots(datetime(2026, 11, 25, 23, 59))
    assert len(exports) == 48 and {slot.price for slot in exports} == {0.04}
    assert mgr.current_trade_prices() == (BASE, 0.04, 0.04)
    assert manager(controller(td20_export_price=0.0), now)._has_export_curve()
    assert not manager(controller(), now)._has_export_curve()


def test_workday_service_prices_the_holiday_of_tomorrow_as_a_sunday():
    async def async_call(_domain, _service, data, **_kwargs):
        return {data["entity_id"]: {"workday": data["check_date"] != "2026-12-08"}}

    hass = SimpleNamespace(services=SimpleNamespace(async_call=async_call))
    ctrl = controller(
        td20_workday_entity="binary_sensor.workday_sensor",
        fixed_tariff_bands=[band("08:00:00", "20:00:00", 0.3, WEEKDAYS)],
    )
    mgr = manager(ctrl, datetime(2026, 12, 7, 21), hass)
    asyncio.run(mgr._maybe_refresh_td20_workdays())
    slots, _status = mgr._raw_price_slots()
    assert slots[quarters(12)].price == 0.3  # Monday noon
    assert {slot.price for slot in slots[96:]} == {BASE}  # Tuesday 8 December


def test_price_unit_is_the_currency_of_home_assistant():
    def unit(currency):
        hass = SimpleNamespace(config=SimpleNamespace(currency=currency))
        return manager(controller(), datetime(2026, 11, 25, 12), hass)._get_price_unit()

    assert unit("GBP") == "GBP/kWh"
    assert unit("PLN") == "PLN/kWh"
    assert unit("EUR") == "€/kWh"


def test_the_savings_tracker_counts_it_as_a_price_source():
    assert has_price_source(controller())


def test_price_discharge_control_reads_it_without_a_sensor():
    calls = []
    ctrl = controller(
        predictive_charging_mode="dynamic_pricing",
        dp_price_discharge_control=True,
        discharge_price_threshold=0.08,
        set_discharge_block=lambda *args: calls.append(args[0]),
        remove_discharge_block=lambda source: calls.append(f"removed {source}"),
        _price_based_discharge_blocked=False,
    )
    manager(ctrl, datetime(2026, 11, 25, 23, 20)).apply_price_discharge_block()
    assert calls == ["price_discharge"] and ctrl._price_based_discharge_blocked is True
    ctrl._price_based_discharge_blocked = None
    manager(ctrl, datetime(2026, 11, 25, 12)).apply_price_discharge_block()
    assert ctrl._price_based_discharge_blocked is False
