"""Cost of the day with and without the battery."""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.tracking import savings_tracker
from custom_components.omnibattery.tracking.savings_tracker import (
    SavingsTracker,
    Tally,
    TradePrices,
    interval_tally,
    split_energy,
)
from tests.conftest import FakeCoordinator

PRICES = TradePrices(buy=0.30, sell_solar=0.10, sell_battery=0.10)
LINES = ("home_cover", "grid_sale", "grid_charge", "stored_sun")


def test_split_energy_same_sign_and_crossing():
    assert split_energy(1000, 1000, 1.0) == pytest.approx((1.0, 0.0))
    assert split_energy(-500, -1500, 1.0) == pytest.approx((0.0, 1.0))
    # +1000 W falling to -1000 W: half the hour on each side, a triangle each.
    assert split_energy(1000, -1000, 1.0) == pytest.approx((0.25, 0.25))


@pytest.mark.parametrize(
    "grid_w, battery_w, expected",
    [
        # Discharge covers the house: 1 kWh not bought (nothing paid for inside).
        (0, 1000, {"paid": 0.0, "without": 0.30, "home_cover": 0.30}),
        # Discharge goes out: 1 kWh sold.
        (-1000, 1000, {"paid": -0.10, "without": 0.0, "grid_sale": 0.10}),
        # Discharge covers 0.4 kWh of house and sells 0.6 kWh.
        (-600, 1000, {"paid": -0.06, "without": 0.12, "home_cover": 0.12, "grid_sale": 0.06}),
        # Grid charge: 1 kWh bought that the house did not need goes into the battery.
        (1500, -1000, {"paid": 0.45, "without": 0.15, "in_battery": 0.30}),
        # Sun stored: 1 kWh not sold.
        (-200, -1000, {"paid": -0.02, "without": -0.12, "in_battery": 0.10}),
        # Charge of 1 kWh, 0.3 from the grid and 0.7 from sun that would have left.
        (300, -1000, {"paid": 0.09, "without": -0.07, "in_battery": 0.16}),
        # Idle battery: both worlds are the same one.
        (800, 0, {"paid": 0.24, "without": 0.24}),
    ],
)
def test_interval_lines(grid_w, battery_w, expected):
    tally, in_battery = interval_tally(grid_w, grid_w, battery_w, battery_w, 1.0, PRICES)
    for name in ("paid", "without", *LINES):
        assert getattr(tally, name) == pytest.approx(expected.get(name, 0.0)), name
    assert in_battery == pytest.approx(expected.get("in_battery", 0.0))


@pytest.mark.parametrize("buy", [0.30, -0.05])
@pytest.mark.parametrize("sells", [(0.10, 0.10), (0.12, 0.08), (-0.02, -0.02)])
@pytest.mark.parametrize(
    "grid, battery",
    [((900, -700), (500, 1200)), ((-300, 400), (-800, -100)), ((200, 200), (-900, 900))],
)
@pytest.mark.parametrize("in_battery, stored_kwh", [(0.0, None), (0.8, 4.0), (-0.3, 0.0)])
def test_the_saving_is_without_minus_paid_plus_what_went_into_the_battery(
    buy, sells, grid, battery, in_battery, stored_kwh
):
    tally, after = interval_tally(
        grid[0], grid[1], battery[0], battery[1], 0.5, TradePrices(buy, *sells),
        in_battery=in_battery, stored_kwh=stored_kwh,
    )
    assert tally.grid_charge == tally.stored_sun == 0.0
    assert tally.saving - (tally.without - tally.paid) == pytest.approx(after - in_battery)


def test_charging_alone_saves_nothing_and_pays_into_the_battery():
    tally, in_battery = interval_tally(300, 300, -1000, -1000, 1.0, PRICES, in_battery=0.5)
    assert tally.saving == 0.0
    assert in_battery == pytest.approx(0.5 + 0.3 * 0.30 + 0.7 * 0.10)


def test_a_discharge_takes_out_its_share_and_books_the_margin():
    """1 kWh out of 4 stored, 0.4 covering the house and 0.6 sold: a quarter
    of the 0.80 inside leaves, split by kWh."""
    tally, in_battery = interval_tally(
        -600, -600, 1000, 1000, 1.0, PRICES, in_battery=0.80, stored_kwh=4.0
    )
    assert in_battery == pytest.approx(0.60)
    assert tally.home_cover == pytest.approx(0.4 * (0.30 - 0.20))
    assert tally.grid_sale == pytest.approx(0.6 * (0.10 - 0.20))
    assert tally.saving == pytest.approx(0.12 + 0.06 - 0.20)


@pytest.mark.parametrize("stored_kwh", [None, 0.0])
def test_unknown_or_empty_store_takes_all_the_money_out(stored_kwh):
    tally, in_battery = interval_tally(
        0, 0, 1000, 1000, 0.1, PRICES, in_battery=0.5, stored_kwh=stored_kwh
    )
    assert in_battery == 0.0
    assert tally.home_cover == pytest.approx(0.1 * 0.30 - 0.5)


def test_a_charge_at_a_negative_price_lowers_what_is_inside():
    tally, in_battery = interval_tally(
        1000, 1000, -1000, -1000, 1.0, TradePrices(-0.05, 0.10, 0.10), in_battery=0.2
    )
    assert in_battery == pytest.approx(0.15)
    assert tally.saving == 0.0
    assert tally.paid == pytest.approx(-0.05)


def test_grid_charge_at_0_08_used_at_0_20_costs_0_08_over_the_round_trip():
    """Plan case: charge from the grid at 0.08, empty the battery into the
    house at 0.20, 0.9 round trip, SOC read in whole percent. Each kWh delivered
    cost 0.08 / 0.9 and saved the rest of the 0.20."""
    eff = 0.9 ** 0.5  # each way
    capacity, step_h = 5.0, 0.01
    cells = in_battery = delivered = saving = 0.0

    def stored():
        return capacity * round(cells / capacity * 100) / 100

    for _ in range(300):  # 1 kW for 3 h
        tally, in_battery = interval_tally(
            1000, 1000, -1000, -1000, step_h, TradePrices(0.08, 0.05, 0.05),
            in_battery=in_battery, stored_kwh=stored(),
        )
        cells += step_h * eff
        saving += tally.saving
    assert saving == 0.0
    assert in_battery == pytest.approx(0.24)

    while cells > 1e-9:
        out = min(step_h, cells * eff)  # AC kWh of this step
        watts = out / step_h * 1000
        tally, in_battery = interval_tally(
            0, 0, watts, watts, step_h, TradePrices(0.20, 0.05, 0.05),
            in_battery=in_battery, stored_kwh=stored(),
        )
        cells -= out / eff
        delivered += out
        saving += tally.saving

    assert in_battery == 0.0
    assert delivered == pytest.approx(2.7)
    assert (0.20 * delivered - saving) / delivered == pytest.approx(0.08 / 0.9)
    assert saving / delivered == pytest.approx(0.20 - 0.08 / 0.9)


def test_without_a_solar_reading_there_is_no_panels_share():
    tally, _ = interval_tally(-600, -600, 1000, 1000, 1.0, PRICES)
    assert tally.bare == pytest.approx(tally.without)
    assert tally.solar_saving == pytest.approx(0.0)


@pytest.mark.parametrize(
    "grid_w, battery_w, solar_w, expected",
    [
        # 2 kW of sun, 0.5 kW of house, idle battery: 0.5 kWh not bought, 1.5 kWh sold.
        (-1500, 0, 2000, {"bare": 0.15, "without": -0.15, "solar_self": 0.15, "solar_export": 0.15}),
        # 1 kW of sun into a 3 kW house: all of it used, nothing sold.
        (2000, 0, 1000, {"bare": 0.90, "without": 0.60, "solar_self": 0.30}),
        # Same sun and house while the battery stores 1 kW of the surplus:
        # the panels' share does not change, the sale given up goes into the battery.
        (-500, -1000, 2000, {"bare": 0.15, "without": -0.15, "solar_self": 0.15,
                             "solar_export": 0.15, "in_battery": 0.10}),
    ],
)
def test_panels_share(grid_w, battery_w, solar_w, expected):
    tally, in_battery = interval_tally(
        grid_w, grid_w, battery_w, battery_w, 1.0, PRICES, solar_w, solar_w
    )
    for name in ("bare", "without", "solar_self", "solar_export"):
        assert getattr(tally, name) == pytest.approx(expected.get(name, 0.0)), name
    assert in_battery == pytest.approx(expected.get("in_battery", 0.0))
    assert tally.solar_self + tally.solar_export == pytest.approx(tally.solar_saving)
    assert tally.saving - (tally.without - tally.paid) == pytest.approx(in_battery)


def test_battery_export_gets_no_sun_bonus():
    """Panels export 0.5 kWh and the battery adds 1 kWh: the bonus is for the panels only."""
    tally, _ = interval_tally(-1500, -1500, 1000, 1000, 1.0, TradePrices(0.30, 0.12, 0.08))
    assert tally.paid == pytest.approx(-(0.5 * 0.12 + 1.0 * 0.08))
    assert tally.without == pytest.approx(-0.5 * 0.12)
    assert tally.grid_sale == pytest.approx(0.08)


# ----------------------------------------------------------------------
# Tracker
# ----------------------------------------------------------------------

class _Store:
    saved: dict | None = None
    writes = 0

    def __init__(self, *args):
        pass

    async def async_load(self):
        return _Store.saved

    async def async_save(self, data):
        _Store.saved = data

    def async_delay_save(self, data_func, delay):
        # As Home Assistant: a later call replaces the pending one, so only a
        # save with no delay is certain to reach the disk.
        if delay == 0:
            _Store.saved = data_func()
            _Store.writes += 1


class _World:
    """A house whose meter, battery and prices the test sets by hand."""

    def __init__(self, monkeypatch):
        _Store.saved = None
        _Store.writes = 0
        self.mono = 1000.0
        self.now = datetime(2026, 12, 1, 12, 0, 0)
        self.grid_w = 0.0
        self.prices = (0.30, 0.10, 0.10)
        self.batteries = [FakeCoordinator(data={"w": 0.0})]
        monkeypatch.setattr(savings_tracker, "Store", _Store)
        monkeypatch.setattr(savings_tracker, "monotonic", lambda: self.mono)
        monkeypatch.setattr(savings_tracker, "local_now", lambda: self.now)
        monkeypatch.setattr(
            savings_tracker,
            "battery_ac_power_w",
            lambda c: c.data["w"] if c.is_available else None,
        )
        self.solar_kw = 0.0
        self.unmetered_w = 0.0
        self.controller = SimpleNamespace(
            _external_loads=SimpleNamespace(unmetered_power_w=lambda: self.unmetered_w),
            consumption_sensor="sensor.grid",
            solar_production_sensor=None,
            hourly_balance_enabled=False,
            _consumption_tracker=SimpleNamespace(_read_power_kw=lambda entity_id: self.solar_kw),
            coordinators=self.batteries,
            _apply_meter_transform=lambda state: self.grid_w,
            _pricing_mgr=SimpleNamespace(current_trade_prices=lambda: self.prices),
        )
        self.hass = SimpleNamespace(states=SimpleNamespace(get=lambda entity_id: None))

    def tracker(self) -> SavingsTracker:
        return SavingsTracker(self.hass, self.controller)

    def run(self, tracker: SavingsTracker, seconds: float, step: float = 10.0) -> None:
        """Advance the clock, sampling every ``step`` seconds."""
        for _ in range(int(seconds / step)):
            self.mono += step
            self.now += timedelta(seconds=step)
            tracker.sample()


@pytest.fixture
def world(monkeypatch):
    return _World(monkeypatch)


def test_an_hour_of_discharge_into_the_house(world):
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 200.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert tracker.today.paid == pytest.approx(0.2 * 0.30)
    assert tracker.today.without == pytest.approx(1.2 * 0.30)
    assert tracker.today.saving == pytest.approx(0.30)
    assert tracker.total.saving == pytest.approx(0.30)
    assert tracker.since == "2026-12-01"
    assert tracker.hours_without_data() == pytest.approx(0.0, abs=0.01)


def test_no_price_counts_nothing_and_shows_as_hours_without_data(world):
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)
    world.prices = None  # gone at 12:30:00, seen at once: a quarter's first minutes re-read
    world.run(tracker, 1800)

    assert tracker.today.saving == pytest.approx(0.5 * 0.30, abs=0.002)
    assert tracker.hours_without_data() == pytest.approx(0.5, abs=0.01)


def test_the_total_reaches_the_disk_while_running(world):
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert 11 <= _Store.writes <= 12  # every 5 minutes, not on every sample
    assert _Store.saved["total"]["home_cover"] == pytest.approx(0.30, abs=0.03)


def test_panels_and_battery_each_get_their_share(world):
    world.controller.solar_production_sensor = "sensor.solar"
    world.solar_kw = 2.0
    world.batteries[0].data["w"] = -1000.0  # storing 1 kW of a 1.5 kW surplus
    world.grid_w = -500.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert tracker.today.solar_saving == pytest.approx(0.15 + 0.15)
    # The sale given up is not a loss of the day: it is what the stored sun cost.
    assert tracker.today.saving == 0.0
    assert tracker.in_battery == pytest.approx(0.10)
    assert tracker.today.paid == pytest.approx(-0.05)


def test_no_solar_reading_pauses_only_the_panels_share(world):
    """At night the inverter is unavailable while the battery covers the house."""
    world.controller.solar_production_sensor = "sensor.solar"
    world.solar_kw = None
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    assert tracker.total.saving == pytest.approx(0.30)
    assert tracker.total.solar_saving == 0.0
    assert tracker.partial_s == pytest.approx(3600)


def test_gap_longer_than_a_minute_is_not_an_interval(world):
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.mono += 600
    tracker.sample()
    assert tracker.today.saving == 0.0


def test_unreachable_battery_is_left_out_not_frozen(world):
    world.batteries.append(FakeCoordinator(data={"w": 2000.0}, is_available=False))
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert tracker.today.saving == pytest.approx(0.30)  # only the reachable 1 kW
    assert tracker.partial_s == pytest.approx(3600)


def test_an_observed_battery_counts_as_part_of_the_house(world):
    """#823: a read-only battery trading on its own (Zonneplan Nexus) is left
    out of the saving, as the plan leaves it out of the fleet."""
    world.batteries.append(SimpleNamespace(  # charging 2 kW from the grid
        data={"w": -2000.0},
        is_available=True,
        capabilities=SimpleNamespace(supports_power_setpoint=False),
    ))
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 1200.0 - 1000.0 + 2000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert tracker.today.saving == pytest.approx(0.30)  # only the controlled 1 kW
    assert tracker.today.without == pytest.approx((1.2 + 2.0) * 0.30)
    assert tracker.partial_s == 0.0


def test_midnight_starts_a_new_day_and_keeps_the_total(world):
    world.now = datetime(2026, 12, 1, 23, 30, 0)
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert tracker.today_date == "2026-12-02"
    assert tracker.today.saving == pytest.approx(0.15, abs=0.002)
    assert tracker.total.saving == pytest.approx(0.30)
    assert tracker.since == "2026-12-01"
    assert tracker.hours_without_data() == pytest.approx(0.0, abs=0.01)


async def test_restart_keeps_today_and_total(world):
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    await tracker.async_save()

    restored = world.tracker()
    await restored.async_load()
    assert restored.today.saving == pytest.approx(0.30)
    assert restored.total.saving == pytest.approx(0.30)
    assert restored.since == "2026-12-01"
    assert restored.covered_s == pytest.approx(3600)

    # The first sample after the restart has no previous one: nothing is booked.
    world.mono += 5
    restored.sample()
    assert restored.total.saving == pytest.approx(0.30)


async def test_restart_on_another_day_keeps_only_the_total(world):
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    await tracker.async_save()

    world.now += timedelta(days=1)
    restored = world.tracker()
    await restored.async_load()
    assert restored.today.saving == 0.0
    assert restored.total.saving == pytest.approx(0.30)


async def test_unreadable_total_loads_as_zero_and_keeps_the_start_date(world):
    _Store.saved = {"total": "rubbish", "since": "2026-11-01", "in_battery": "rubbish"}
    tracker = world.tracker()
    await tracker.async_load()
    assert tracker.total == Tally()
    assert tracker.in_battery == 0.0
    assert tracker.since == "2026-11-01"


async def test_a_file_from_before_starts_empty_and_the_total_does_not_move(world):
    """The live total of 2026-12-12: 4.64 = 10.02 + 0.24 - 0.81 - 4.81."""
    old = {"paid": 5.36, "without": 10.0, "home_cover": 10.02, "grid_sale": 0.24,
           "grid_charge": -0.81, "stored_sun": -4.81}
    _Store.saved = {"since": "2026-11-30", "total": old, "months": {"2026-12": old}}
    tracker = world.tracker()
    await tracker.async_load()

    assert tracker.in_battery == 0.0
    total = _sensor(world, tracker, "total_savings")
    assert total.native_value == 4.64
    assert total.extra_state_attributes["in_battery"] == 0.0
    tracker.sample()
    world.run(tracker, 600)  # idle battery
    assert total.native_value == 4.64
    assert tracker.months["2026-12"].saving == pytest.approx(4.64)


async def test_restart_keeps_what_is_in_the_battery(world):
    world.batteries[0].data.update(w=-1000.0, battery_soc=50, battery_total_energy=10.0)
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    await tracker.async_save()

    restored = world.tracker()
    await restored.async_load()
    assert restored.in_battery == pytest.approx(0.30)
    assert restored.in_battery == tracker.in_battery


def test_charging_alone_books_no_saving(world):
    """Half an hour from the grid, half an hour of sun that would have sold."""
    world.batteries[0].data["w"] = -1000.0
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)
    world.grid_w = 0.0
    world.controller.solar_production_sensor = "sensor.solar"
    world.solar_kw = 1.0
    world.run(tracker, 1800)

    assert tracker.today.saving == 0.0
    assert tracker.today.paid > tracker.today.without
    assert tracker.in_battery == pytest.approx(0.5 * 0.30 + 0.5 * 0.10, abs=0.002)


@pytest.mark.parametrize(
    "second, counted_kwh",
    [
        # Unreachable: its last reading still counts, it holds energy paid for.
        (FakeCoordinator(data={"w": 0.0, "battery_soc": 100, "battery_total_energy": 5.0},
                         device_key="second", is_available=False), 10.0),
        # Observed (#823): part of the house, its energy is not in the battery's cost.
        (SimpleNamespace(data={"w": 0.0, "battery_soc": 100, "battery_total_energy": 5.0},
                         is_available=True,
                         capabilities=SimpleNamespace(supports_power_setpoint=False)), 5.0),
    ],
)
def test_the_stored_energy_counts_the_batteries_the_power_counts(world, second, counted_kwh):
    world.batteries[0].data.update(w=1000.0, battery_soc=100, battery_total_energy=5.0)
    world.batteries.append(second)
    tracker = world.tracker()
    tracker.in_battery = 1.0
    tracker.sample()
    world.run(tracker, 10)  # 1/360 kWh out
    assert tracker.in_battery == pytest.approx(1.0 - (1 / 360) / counted_kwh)


# ----------------------------------------------------------------------
# Prices of the moment
# ----------------------------------------------------------------------

def _pricing(buy, export_price=None):
    now = datetime(2026, 12, 1, 12, 30)
    mgr = object.__new__(PricingManager)
    mgr._controller = SimpleNamespace()
    mgr._get_current_price = lambda: buy
    mgr._now = lambda: now
    mgr._has_export_curve = lambda: export_price is not None
    mgr.get_future_export_price_slots = lambda: [
        SimpleNamespace(
            start=now.replace(minute=0),
            end=now.replace(minute=0) + timedelta(hours=1),
            price=export_price,
        )
    ]
    return mgr


def test_without_an_export_curve_the_sell_price_is_the_buy_price():
    assert _pricing(0.25).current_trade_prices() == (0.25, 0.25, 0.25)


def test_export_curve_gives_one_sell_price_for_sun_and_battery():
    assert _pricing(0.25, 0.12).current_trade_prices() == (0.25, 0.12, 0.12)


def test_no_buy_price_means_no_prices():
    assert _pricing(None, 0.12).current_trade_prices() is None


# ----------------------------------------------------------------------
# Entities
# ----------------------------------------------------------------------

def _sensor(world, tracker, kind):
    from custom_components.omnibattery.sensors.savings_sensors import SavingsSensor

    world.controller._pricing_mgr._has_export_curve = lambda: False
    return SavingsSensor(world.controller, tracker, kind, "EUR")


def test_sensors_are_unknown_until_something_is_counted(world):
    tracker = world.tracker()
    assert _sensor(world, tracker, "daily_savings").native_value is None
    assert _sensor(world, tracker, "total_savings").native_value is None


def test_sensors_show_the_day_the_total_and_the_lines(world):
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 200.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert _sensor(world, tracker, "daily_cost").native_value == 0.06
    assert _sensor(world, tracker, "daily_cost_without_battery").native_value == 0.36
    day = _sensor(world, tracker, "daily_savings")
    assert day.native_value == 0.30
    assert day.last_reset is not None
    assert day.extra_state_attributes["home_cover"] == 0.30
    assert day.extra_state_attributes["sell_price"] == "buy"
    total = _sensor(world, tracker, "total_savings")
    assert total.native_value == 0.30
    assert total.last_reset is None
    assert total.extra_state_attributes["since"] == "2026-12-01"
    assert total.extra_state_attributes["in_battery"] == 0.0
    assert "in_battery" in total._unrecorded_attributes


def test_solar_sensors_show_the_panels_share(world):
    world.controller.solar_production_sensor = "sensor.solar"
    world.solar_kw = 2.0
    world.grid_w = -1500.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert _sensor(world, tracker, "daily_cost_without_solar").native_value == 0.15
    day = _sensor(world, tracker, "daily_solar_savings")
    assert day.native_value == 0.30
    assert day.extra_state_attributes == {"solar_self": 0.15, "solar_export": 0.15}
    assert _sensor(world, tracker, "total_solar_savings").native_value == 0.30


# ----------------------------------------------------------------------
# Hourly net balance
# ----------------------------------------------------------------------

def test_net_balance_cancels_import_and_export_of_the_same_hour(world):
    world.controller.hourly_balance_enabled = True
    world.grid_w = 600.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)
    world.grid_w = -600.0
    tracker.sample()
    world.run(tracker, 1790)

    # 0.3 kWh in and 0.3 kWh out: nothing to pay. Instant by instant it
    # would be 0.3 x 0.30 - 0.3 x 0.10 = 0.06.
    assert tracker.today.paid == pytest.approx(0.0, abs=0.002)
    assert tracker.today.saving == pytest.approx(0.0, abs=1e-9)


def test_net_balance_values_the_battery_on_what_is_left_of_the_hour(world):
    """Half an hour covering 1 kW of house, half an hour of 1 kW of sun going out."""
    world.controller.hourly_balance_enabled = True
    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 0.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1800)
    world.batteries[0].data["w"] = 0.0
    world.grid_w = -1000.0
    tracker.sample()
    world.run(tracker, 1790)

    # With no battery the hour nets to zero; with it, 0.5 kWh is sold. The
    # battery is worth that sale (0.05), not the 0.15 of import it "avoided".
    assert tracker.today.without == pytest.approx(0.0, abs=0.002)
    assert tracker.today.saving == pytest.approx(0.05, abs=0.002)
    assert tracker.today.grid_sale == pytest.approx(0.05, abs=0.002)


def test_net_balance_hour_that_turns_puts_the_battery_money_back(world):
    """Half an hour charging 1 kW from the grid, half an hour giving it to the
    house: the hour nets to nothing, so nothing went in and nothing came out."""
    world.controller.hourly_balance_enabled = True
    world.batteries[0].data.update(w=-1000.0, battery_soc=50, battery_total_energy=10.0)
    world.grid_w = 1000.0
    tracker = world.tracker()
    tracker.in_battery = 0.5
    tracker.sample()
    world.run(tracker, 1800)
    assert tracker.in_battery == pytest.approx(0.5 + 0.5 * 0.30, abs=0.002)

    world.batteries[0].data["w"] = 1000.0
    world.grid_w = 0.0
    world.run(tracker, 1790)
    assert tracker.in_battery == pytest.approx(0.5, abs=0.002)
    assert tracker.today.saving == pytest.approx(0.0, abs=0.002)


def test_net_balance_settles_each_hour_on_its_own(world):
    world.controller.hourly_balance_enabled = True
    world.grid_w = 600.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)  # 12:00-13:00 importing
    world.grid_w = -600.0
    tracker.sample()
    world.run(tracker, 3590)  # 13:00-14:00 exporting

    assert tracker.today.paid == pytest.approx(0.6 * 0.30 - 0.6 * 0.10, abs=0.003)


def test_each_calendar_month_keeps_its_own_figures(world):
    world.now = datetime(2026, 12, 31, 23, 30, 0)
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)

    assert tracker.months["2026-12"].saving == pytest.approx(0.15, abs=0.002)
    assert tracker.months["2027-01"].saving == pytest.approx(0.15, abs=0.002)
    assert tracker.total.saving == pytest.approx(0.30)


async def test_months_survive_a_restart_and_show_newest_first(world):
    from custom_components.omnibattery.sensors.savings_sensors import SavingsHistorySensor

    world.now = datetime(2026, 12, 31, 23, 30, 0)
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3600)
    await tracker.async_save()

    restored = world.tracker()
    await restored.async_load()
    rows = SavingsHistorySensor(restored, "EUR").extra_state_attributes["months"]
    assert [row["month"] for row in rows] == ["2027-01", "2026-12"]
    assert rows[1]["battery"] == pytest.approx(0.15, abs=0.01)
    assert rows[1]["home_cover"] == pytest.approx(0.15, abs=0.01)
    assert rows[1]["paid"] == pytest.approx(restored.months["2026-12"].paid, abs=0.006)
    assert "months" in SavingsHistorySensor._unrecorded_attributes


async def test_a_total_from_before_the_months_goes_to_its_first_month(world):
    # Stored totals always carried the lines (since the first build, 7a0421a1).
    _Store.saved = {
        "since": "2026-11-30",
        "total": {"paid": 1.0, "without": 3.0, "home_cover": 2.5, "grid_charge": -0.5},
    }
    tracker = world.tracker()
    await tracker.async_load()
    assert tracker.months["2026-11"].saving == pytest.approx(2.0)


def test_panel_card_has_its_texts_in_every_language():
    import re
    from pathlib import Path

    panel = Path("custom_components/omnibattery/frontend/marstek-panel.js").read_text(
        encoding="utf-8"
    )
    for key in ("cardSavings", "savDayPaid", "savDayEarned", "savWithoutPaid", "savWithoutEarned", "savBarePaid", "savBareEarned", "savSolarExport", "savSinceBoth", "savNoData", "savHistory", "savColTotal", "savNetBalance", "savCost", "savDetails", "savTiming"):
        assert len(re.findall(rf"\b{key}: \"", panel)) == 6, key
    # A charge books nothing now: the two charge lines and the "pending" hint went.
    for key in ("savGridCharge", "savStoredSun", "savPending"):
        assert key not in panel, key


@pytest.mark.parametrize("net_balance", [False, True])
def test_a_load_the_meter_does_not_see_is_bought_not_sold(world, net_balance):
    """The battery feeds 1 kW to a device behind the billing meter but outside
    the grid sensor: the sensor reads an export, the bill an import avoided."""
    world.controller.hourly_balance_enabled = net_balance
    world.grid_w = -1000.0
    world.batteries[0].data["w"] = 1000.0
    world.unmetered_w = 1000.0
    tracker = world.tracker()
    world.run(tracker, 1800)
    assert tracker.today.grid_sale == pytest.approx(0.0)
    assert tracker.today.home_cover == pytest.approx(0.5 * 0.30, rel=0.02)
    assert tracker.today.paid == pytest.approx(0.0, abs=1e-9)


def test_sun_into_a_load_the_meter_does_not_see_is_not_sold(world):
    world.controller.solar_production_sensor = "sensor.solar"
    world.solar_kw = 1.0
    world.grid_w = -1000.0
    world.unmetered_w = 1000.0
    tracker = world.tracker()
    world.run(tracker, 1800)
    assert tracker.today.solar_export == pytest.approx(0.0)
    assert tracker.today.solar_self == pytest.approx(0.5 * 0.30, rel=0.02)


# ----------------------------------------------------------------------
# The identity
# ----------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("mode", ["instant", "net", "switching"])
def test_the_saving_is_without_minus_paid_plus_what_went_in(world, monkeypatch, mode, seed):
    """For any powers, prices and SOC, at every sample: saving - (without -
    paid) = what the batteries hold now - what they held at the start, less
    what moved with energy nobody counted."""
    rng = random.Random(seed)
    uncounted = 0.0
    follow = SavingsTracker._follow_uncounted_energy

    def spy(self, charges):
        nonlocal uncounted
        held = self.in_battery
        follow(self, charges)
        uncounted += self.in_battery - held

    monkeypatch.setattr(SavingsTracker, "_follow_uncounted_energy", spy)
    world.batteries.append(FakeCoordinator(data={"w": 0.0}, device_key="second"))
    world.controller.solar_production_sensor = "sensor.solar"
    world.controller.hourly_balance_enabled = mode == "net"
    tracker = world.tracker()
    tracker.in_battery = start = 0.7  # as loaded from a file
    tracker.sample()
    for step in range(2000):  # about 5.5 h of 10 s samples
        if step % 30 == 0:
            world.prices = tuple(rng.uniform(-0.05, 0.40) for _ in range(3))
        if rng.random() < 0.15:
            world.grid_w = rng.uniform(-3000, 3000)
            world.solar_kw = rng.choice([None, rng.uniform(0, 3)])
            world.unmetered_w = rng.choice([0.0, rng.uniform(0, 800)])
            for battery in world.batteries:
                battery.data.update(
                    w=rng.uniform(-2500, 2500),
                    battery_soc=rng.choice([None, 0, rng.uniform(0, 100)]),
                    battery_total_energy=rng.choice([None, 0, 5.12]),
                )
                battery.is_available = rng.random() > 0.1
        if mode == "switching" and rng.random() < 0.02:
            world.controller.hourly_balance_enabled ^= True
        if rng.random() < 0.005:
            world.mono += 600  # a gap: not an interval
        world.run(tracker, 10)
        for period in (tracker.today, tracker.total):
            assert period.saving - (period.without - period.paid) == pytest.approx(
                tracker.in_battery - start - uncounted, abs=1e-9
            ), step
    assert tracker.covered_s > 4 * 3600
    assert tracker.in_battery != start


# ----------------------------------------------------------------------
# Energy that moved while nothing was counted
# ----------------------------------------------------------------------

def _pause(world, tracker, seconds=20):
    """The meter drops out: nothing is counted."""
    transform = world.controller._apply_meter_transform
    world.controller._apply_meter_transform = lambda state: None
    world.run(tracker, seconds)
    world.controller._apply_meter_transform = transform


def _held(world, *, in_battery=1.0, soc=50, capacity=10.0):
    """A tracker that has counted one interval with an idle battery."""
    world.batteries[0].data.update(w=0.0, battery_soc=soc, battery_total_energy=capacity)
    tracker = world.tracker()
    tracker.in_battery = in_battery
    tracker.sample()
    world.run(tracker, 10)
    return tracker


@pytest.mark.parametrize("soc, expected", [(75, 1.5), (25, 0.5), (50, 1.0)])
def test_energy_that_moved_during_a_pause_keeps_the_cost_per_kwh(world, soc, expected):
    tracker = _held(world)
    world.batteries[0].data["battery_soc"] = soc
    _pause(world, tracker)
    world.run(tracker, 20)
    assert tracker.in_battery == pytest.approx(expected)
    assert tracker.today.saving == 0.0


async def test_energy_that_moved_while_home_assistant_was_stopped(world):
    tracker = _held(world)
    await tracker.async_save()
    world.batteries[0].data["battery_soc"] = 75
    restored = world.tracker()
    await restored.async_load()
    world.run(restored, 20)
    assert restored.in_battery == pytest.approx(1.5)


def test_sun_stored_in_off_grid_mode_costs_nothing(world):
    """No grid, no sale given up: only what moves after it follows the cost inside."""
    tracker = _held(world)
    world.controller.offgrid_mode_enabled = True
    world.batteries[0].data["battery_soc"] = 75
    world.run(tracker, 20)
    world.controller.offgrid_mode_enabled = False
    world.run(tracker, 20)
    assert tracker.in_battery == pytest.approx(1.0)


def test_a_corrected_capacity_is_not_a_charge(world):
    tracker = _held(world, capacity=5.0)
    world.batteries[0].data["battery_total_energy"] = 10.0
    _pause(world, tracker)
    world.run(tracker, 20)
    assert tracker.in_battery == pytest.approx(1.0)


def test_a_charge_during_a_pause_with_a_corrected_capacity(world):
    """50 % to 75 % is half as much again, whatever the capacity."""
    tracker = _held(world, capacity=5.0)
    world.batteries[0].data.update(battery_soc=75, battery_total_energy=10.0)
    _pause(world, tracker)
    world.run(tracker, 20)
    assert tracker.in_battery == pytest.approx(1.5)


@pytest.mark.parametrize("net_balance", [False, True])
def test_a_soc_of_0_on_the_first_sample_after_a_pause_keeps_the_money(world, net_balance):
    world.controller.hourly_balance_enabled = net_balance
    tracker = _held(world)
    _pause(world, tracker)
    world.batteries[0].data.update(battery_soc=0, w=1000.0)
    world.run(tracker, 10)  # the pause ends on this one
    world.batteries[0].data["battery_soc"] = 50
    world.run(tracker, 10)
    assert tracker.in_battery == pytest.approx(1.0 - (1 / 360) / 5.0)  # one interval of 1 kW


@pytest.mark.parametrize("missing", ["battery_soc", "battery_total_energy"])
def test_a_reading_missing_for_a_moment_does_not_take_all_the_money(world, missing):
    tracker = _held(world)
    world.batteries[0].data["w"] = 1000.0
    value = world.batteries[0].data.pop(missing)
    world.run(tracker, 20)
    world.batteries[0].data[missing] = value
    world.run(tracker, 10)
    assert tracker.in_battery == pytest.approx(1.0, abs=0.002)


@pytest.mark.parametrize("missing", ["battery_soc", "battery_total_energy"])
def test_a_battery_that_never_reports_is_left_out_of_the_store(world, missing):
    """The others still count: one discharge takes its share, not everything."""
    silent = {"w": 0.0, "battery_soc": 50, "battery_total_energy": 5.0}
    del silent[missing]
    world.batteries.append(FakeCoordinator(data=silent, device_key="second"))
    tracker = _held(world)
    world.batteries[0].data["w"] = 1000.0
    world.run(tracker, 10)  # from 0 to 1 kW: half an interval's energy
    assert tracker.in_battery == pytest.approx(1.0 - (0.5 / 360) / 5.0)
    # Energy moved in a pause is still followed for the battery that reports.
    held = tracker.in_battery
    world.batteries[0].data.update(w=0.0, battery_soc=75)
    _pause(world, tracker)
    world.run(tracker, 20)
    assert tracker.in_battery == pytest.approx(held * 1.5)


@pytest.mark.parametrize("soc_after", [50, 51])
def test_net_balance_hour_goes_on_after_a_short_dropout(world, soc_after):
    """0.5 kWh in, a 20 s dropout, 0.5 kWh out: the hour still nets to nothing."""
    world.controller.hourly_balance_enabled = True
    world.batteries[0].data.update(battery_soc=50, battery_total_energy=10.0)
    world.grid_w = 1030.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 1750)
    world.batteries[0].data["battery_soc"] = soc_after
    _pause(world, tracker)
    world.grid_w = -1030.0
    world.run(tracker, 1760)
    assert tracker.today.paid == pytest.approx(0.0, abs=0.003)


def test_net_balance_discharge_costs_the_same_per_kwh_after_a_pause(world):
    """The hour is settled from its start: that start moves with the energy."""
    world.controller.hourly_balance_enabled = True
    world.batteries[0].data.update(w=1000.0, battery_soc=50, battery_total_energy=10.0)
    tracker = world.tracker()
    tracker.in_battery = 1.0  # 0.20 per kWh
    tracker.sample()
    world.run(tracker, 900)
    world.batteries[0].data["battery_soc"] = 47.5  # the 0.25 kWh just counted
    world.run(tracker, 10)
    before = tracker.today.saving
    world.batteries[0].data["battery_soc"] = 97.5  # 5 kWh nobody counted
    _pause(world, tracker)
    world.run(tracker, 20)
    assert tracker.today.saving == pytest.approx(before, abs=1e-3)  # nothing booked by the pause
    assert tracker.in_battery == pytest.approx(0.20 * 9.75, abs=0.01)
    world.run(tracker, 900)
    out = tracker.covered_s / 3600.0
    assert tracker.today.saving == pytest.approx(out * (0.30 - 0.20), abs=0.002)


# ----------------------------------------------------------------------
# Prices that turn late, and daylight saving
# ----------------------------------------------------------------------

def test_a_price_that_turns_just_after_the_quarter_is_seen(world):
    world.batteries[0].data["w"] = 1000.0
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 930)  # 12:15:30, still the old price
    world.prices = (0.50, 0.10, 0.10)
    world.run(tracker, 870)  # to 12:30:00
    assert tracker.today.saving == pytest.approx((930 * 0.30 + 870 * 0.50) / 3600, abs=0.001)


@pytest.fixture
def amsterdam(monkeypatch):
    monkeypatch.setattr(
        savings_tracker.dt_util, "get_default_time_zone", lambda: ZoneInfo("Europe/Amsterdam")
    )


@pytest.mark.parametrize(
    "day, covered_h, missing_h",
    [
        (datetime(2027, 3, 28), 11, 0),  # 00:00 to 12:00 is 11 real hours
        (datetime(2027, 10, 31), 12, 1),  # and here 13
    ],
)
def test_hours_without_data_on_the_daylight_saving_days(amsterdam, world, day, covered_h, missing_h):
    tracker = world.tracker()
    tracker.today_started = day
    tracker.covered_s = covered_h * 3600.0
    assert tracker.hours_without_data(day.replace(hour=12)) == pytest.approx(missing_h)


def test_net_balance_settles_the_repeated_autumn_hour_on_its_own(amsterdam, world):
    """02:00-03:00 twice: importing in the first, exporting in the second."""
    world.controller.hourly_balance_enabled = True
    world.grid_w = 600.0
    world.now = datetime(2027, 10, 31, 2, 0, fold=0)
    tracker = world.tracker()
    tracker.sample()
    world.run(tracker, 3590)
    world.grid_w = -600.0
    world.now = datetime(2027, 10, 31, 2, 0, fold=1)
    world.mono += 10
    tracker.sample()
    for _ in range(359):
        world.mono += 10
        world.now = (world.now + timedelta(seconds=10)).replace(fold=1)
        tracker.sample()
    assert tracker.today.paid == pytest.approx(0.6 * 0.30 - 0.6 * 0.10, abs=0.003)
