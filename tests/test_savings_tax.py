"""Savings: the energy tax part, money that follows uncounted energy, and the
Zonneplan export sensor notice."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.pricing import calculations
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.tracking.savings_tracker import TradePrices, interval_tally

from tests.test_savings_tracker import _sensor, world  # noqa: F401 - fixture


# ----------------------------------------------------------------------
# The tax count
# ----------------------------------------------------------------------

def _with_tax(world, taxes):
    world.controller._pricing_mgr.current_energy_tax = lambda: taxes


def test_stored_sun_used_at_night_saves_the_whole_energy_tax(world):
    """From 2027: the sun sells without tax, the house buys with it."""
    world.prices = (0.30, 0.05, 0.05)
    _with_tax(world, (0.12, 0.0, 0.0))
    world.batteries[0].data.update(battery_soc=0, battery_total_energy=10.0)
    world.batteries[0].data["w"] = -1000.0  # sun into the battery, nothing imported
    world.grid_w = 0.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    world.batteries[0].data.update(w=1000.0, battery_soc=10)  # into the house
    world.run(tracker, 3600)

    assert tracker.today.saving == pytest.approx(1.0 * (0.30 - 0.05), abs=0.003)
    assert tracker.today.battery_tax == pytest.approx(1.0 * 0.12, abs=0.002)
    assert tracker.today.battery_tax < tracker.today.saving


def test_a_grid_cycle_saves_no_tax():
    """Tax paid on the night charge comes back on the day's use: no tax saving."""
    night = TradePrices(0.20, 0.20, 0.20)
    day = TradePrices(0.35, 0.35, 0.35)
    tax = TradePrices(0.12, 0.12, 0.12)
    # One hour charging 1 kWh from the grid into an empty store.
    _, money = interval_tally(1000, 1000, -1000, -1000, 1.0, night)
    _, money_tax = interval_tally(1000, 1000, -1000, -1000, 1.0, tax)
    assert money_tax == pytest.approx(0.12)
    # One hour using that kWh in the house.
    used, _ = interval_tally(0, 0, 1000, 1000, 1.0, day, in_battery=money, stored_kwh=1.0)
    used_tax, _ = interval_tally(
        0, 0, 1000, 1000, 1.0, tax, in_battery=money_tax, stored_kwh=1.0
    )
    assert used.saving == pytest.approx(0.15)
    assert used_tax.saving == pytest.approx(0.0)


def test_the_tax_part_is_a_share_of_the_saving_for_any_interval():
    prices = TradePrices(0.30, 0.08, 0.08)
    taxes = TradePrices(0.12, 0.0, 0.0)
    for grid, battery, solar in ((200, 1000, 0), (-400, 800, 1500), (300, -1000, 2000)):
        money, _ = interval_tally(grid, grid, battery, battery, 1.0, prices, solar, solar, 0.2, 5.0)
        tax, _ = interval_tally(grid, grid, battery, battery, 1.0, taxes, solar, solar, 0.05, 5.0)
        assert abs(tax.saving) <= abs(money.saving) + 1e-9 or money.saving <= 0
        assert tax.solar_saving == pytest.approx(
            (money.solar_self / prices.buy) * taxes.buy, abs=1e-9
        )


def test_tax_attributes_only_where_the_tax_is_known(world):
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 200.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 600)
    attrs = _sensor(world, tracker, "daily_savings").extra_state_attributes
    assert "tax" not in attrs
    assert "in_battery" in attrs

    _with_tax(world, (0.12, 0.12, 0.12))
    world.run(tracker, 1200)  # crosses a quarter: the tax is read
    attrs = _sensor(world, tracker, "daily_savings").extra_state_attributes
    assert attrs["tax"] > 0
    assert "tax" in _sensor(world, tracker, "total_savings").extra_state_attributes


def test_tax_pot_survives_a_restart(world):
    _with_tax(world, (0.12, 0.12, 0.12))
    world.batteries[0].data.update(battery_soc=0, battery_total_energy=10.0, w=-1000.0)
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)
    import asyncio

    asyncio.run(tracker.async_save())
    restored = world.tracker()
    asyncio.run(restored.async_load())
    assert restored.in_battery_tax == pytest.approx(tracker.in_battery_tax)
    assert restored.in_battery_kwh == tracker.in_battery_kwh


# ----------------------------------------------------------------------
# Money follows energy that moved while nothing was counted
# ----------------------------------------------------------------------

def test_a_charge_during_a_pause_is_paid_at_the_cost_per_kwh_inside(world):
    """The battery charges while the price is gone: the later discharge must
    not spread the old money over the new kWh."""
    world.batteries[0].data.update(battery_soc=10, battery_total_energy=10.0, w=-1000.0)
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 900)  # 0.25 kWh at 0.30
    cost_per_kwh = tracker.in_battery / 1.0
    world.prices = None
    world.batteries[0].data["battery_soc"] = 60  # 5 kWh uncounted
    world.run(tracker, 900)
    world.prices = (0.30, 0.10, 0.10)
    world.run(tracker, 60)  # counting again, still charging briefly
    assert tracker.in_battery == pytest.approx(cost_per_kwh * 6.0, rel=0.05)


def test_an_unknown_store_does_not_take_all_the_money(world):
    world.batteries[0].data.update(battery_soc=50, battery_total_energy=10.0, w=1000.0)
    world.grid_w = 0.0
    tracker = world.tracker()
    tracker.in_battery = 1.0
    tracker.sample()
    world.run(tracker, 10)
    del world.batteries[0].data["battery_soc"]  # one sample without SOC
    world.run(tracker, 10)
    world.batteries[0].data["battery_soc"] = 50
    world.run(tracker, 10)
    # Three short discharges of 1/360 kWh out of ~5 kWh: a sliver each.
    assert tracker.in_battery == pytest.approx(1.0 - 3 * (1 / 360) / 5.0, rel=0.01)


def test_daily_sensors_read_zero_past_midnight_before_the_first_sample(world):
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 200.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 600)
    assert _sensor(world, tracker, "daily_savings").native_value > 0
    world.now += timedelta(days=1)  # past midnight, no sample yet
    assert _sensor(world, tracker, "daily_savings").native_value == 0.0
    assert _sensor(world, tracker, "total_savings").native_value > 0


# ----------------------------------------------------------------------
# The tax inside the price
# ----------------------------------------------------------------------

def _zonneplan_entry(start: str, end: str, incl: float, excl: float | None) -> dict:
    entry = {
        "start_date": start,
        "end_date": end,
        "price_tax_included": {"amount": round(incl * 10_000_000)},
    }
    if excl is not None:
        entry["price_tax_excluded"] = {"amount": round(excl * 10_000_000)}
    return entry


def test_zonneplan_tax_is_the_price_minus_the_tax_excluded_price():
    attrs = {"forecast": [
        _zonneplan_entry("2026-12-01T12:00:00", "2026-12-01T12:15:00", 0.2518, 0.141),
        _zonneplan_entry("2026-12-01T12:15:00", "2026-12-01T12:30:00", 0.2518, None),
    ]}
    (slot, tax), (_, missing) = calculations.parse_zonneplan_tax_slots(attrs)
    assert slot.price == pytest.approx(0.2518)
    assert tax == pytest.approx(0.2518 - 0.141)
    assert missing is None


def _tax_mgr(now, *, integration="zonneplan", attrs=None, setting=0.0, export_curve=False):
    mgr = object.__new__(PricingManager)
    mgr._now = lambda: now
    mgr._has_export_curve = lambda: export_curve
    state = SimpleNamespace(attributes=attrs or {})
    mgr._hass = SimpleNamespace(states=SimpleNamespace(get=lambda entity_id: state))
    mgr._controller = SimpleNamespace(
        price_integration_type=integration,
        price_sensor="sensor.zonneplan",
        nl_energy_tax_per_kwh=setting,
    )
    return mgr


@pytest.mark.parametrize(
    "now, export_curve, sell_tax",
    [
        (datetime(2026, 12, 31, 12, 5), True, 0.11),  # net metering: export carries the tax
        (datetime(2027, 1, 1, 12, 5), True, 0.0),  # paid without it from 2027
        (datetime(2027, 1, 1, 12, 5), False, 0.11),  # valued at the buy price
    ],
)
def test_zonneplan_energy_tax_of_the_moment(now, export_curve, sell_tax):
    day = now.date().isoformat()
    attrs = {"forecast": [
        _zonneplan_entry(f"{day}T12:00:00", f"{day}T12:15:00", 0.25, 0.14),
    ]}
    taxes = _tax_mgr(now, attrs=attrs, export_curve=export_curve).current_energy_tax()
    assert taxes == pytest.approx((0.11, sell_tax, sell_tax))


def test_other_suppliers_use_the_setting_and_none_without_it():
    now = datetime(2027, 1, 5, 9, 0)
    assert _tax_mgr(now, integration="frank_energie").current_energy_tax() is None
    assert _tax_mgr(
        now, integration="frank_energie", setting=0.1108, export_curve=True
    ).current_energy_tax() == pytest.approx((0.1108, 0.0, 0.0))


# ----------------------------------------------------------------------
# Notice and slider
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "integration, export_sensor, raised",
    [
        ("zonneplan", None, True),
        ("zonneplan", "sensor.zonneplan", False),
        ("nordpool", None, False),
    ],
)
def test_zonneplan_without_export_sensor_raises_a_notice(monkeypatch, integration, export_sensor, raised):
    from custom_components import omnibattery

    calls = []
    monkeypatch.setattr(omnibattery.ir, "async_create_issue", lambda *a, **k: calls.append(("create", a[2])))
    monkeypatch.setattr(omnibattery.ir, "async_delete_issue", lambda *a, **k: calls.append(("delete", a[2])))
    ctrl = SimpleNamespace(
        hass=object(),
        config_entry=SimpleNamespace(entry_id="e1"),
        price_integration_type=integration,
        price_sensor="sensor.zonneplan",
        export_price_sensor=export_sensor,
    )
    omnibattery.ChargeDischargeController._check_zonneplan_export_sensor(ctrl)
    assert calls == [("create" if raised else "delete", "zonneplan_export_sensor_missing_e1")]


@pytest.mark.parametrize(
    "country, integration, stored, shown",
    [
        ("NL", "frank_energie", None, True),
        ("NL", "zonneplan", None, False),  # the forecast carries the tax
        ("ES", "nordpool", None, False),
        ("BE", "nordpool", 0.1, True),  # a value set before stays editable
    ],
)
def test_energy_tax_slider_only_for_dutch_installations(country, integration, stored, shown):
    from custom_components.omnibattery.number import _wants_nl_energy_tax

    data = {"price_integration_type": integration}
    if stored is not None:
        data["nl_energy_tax_per_kwh"] = stored
    hass = SimpleNamespace(config=SimpleNamespace(country=country))
    assert _wants_nl_energy_tax(hass, SimpleNamespace(data=data)) is shown


# ----------------------------------------------------------------------
# Daylight saving time
# ----------------------------------------------------------------------

@pytest.fixture
def amsterdam(monkeypatch):
    from zoneinfo import ZoneInfo

    from custom_components.omnibattery.tracking import savings_tracker

    monkeypatch.setattr(
        savings_tracker.dt_util, "get_default_time_zone", lambda: ZoneInfo("Europe/Amsterdam")
    )
    return savings_tracker


def test_spring_day_shows_no_phantom_hour_without_data(amsterdam, world):
    tracker = world.tracker()
    tracker.today_started = datetime(2027, 3, 28, 0, 0)
    tracker.covered_s = 11 * 3600.0  # 00:00 to 12:00 is 11 real hours that day
    assert tracker.hours_without_data(datetime(2027, 3, 28, 12, 0)) == pytest.approx(0.0)


def test_autumn_day_does_not_hide_an_hour_without_data(amsterdam, world):
    tracker = world.tracker()
    tracker.today_started = datetime(2027, 10, 31, 0, 0)
    tracker.covered_s = 12 * 3600.0  # 00:00 to 12:00 is 13 real hours that day
    assert tracker.hours_without_data(datetime(2027, 10, 31, 12, 0)) == pytest.approx(1.0)


def test_the_repeated_autumn_hour_is_its_own_net_hour(amsterdam):
    first = datetime(2027, 10, 31, 2, 30, fold=0)
    second = datetime(2027, 10, 31, 2, 30, fold=1)
    assert amsterdam._utc_offset(first) == timedelta(hours=2)
    assert amsterdam._utc_offset(second) == timedelta(hours=1)
    assert amsterdam._real_seconds(first, second) == pytest.approx(3600.0)
