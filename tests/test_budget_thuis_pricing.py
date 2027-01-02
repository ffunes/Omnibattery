"""Budget Thuis export bonus (ZonneBonus): price, hours and who earns it."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.const import BUDGET_THUIS_EXPORT_BONUS_HOURS
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.calculations import budget_thuis_export_slots
from custom_components.omnibattery.pricing.engine import PricingManager

NOON = datetime(2027, 1, 4, 12)


def _slots(start, prices, minutes=60):
    step = timedelta(minutes=minutes)
    return [PriceSlot(start + i * step, start + (i + 1) * step, p) for i, p in enumerate(prices)]


def _price(start, price, *, solar=True):
    return budget_thuis_export_slots(_slots(start, [price]), solar=solar)[0].price


@pytest.mark.parametrize(
    ("bare", "expected"),
    [(0.10, 0.13), (0.20, 0.26), (0.30, 0.36), (0.0, 0.0), (-0.05, -0.05)],
)
def test_bonus_is_capped_and_needs_a_positive_price(bare, expected):
    assert _price(NOON, bare) == pytest.approx(expected)


@pytest.mark.parametrize("month", range(1, 13))
def test_bonus_only_within_the_hours_of_the_month(month):
    first, end = BUDGET_THUIS_EXPORT_BONUS_HOURS[month]
    day = datetime(2027, month, 15)
    paid = [h for h in range(24) if _price(day.replace(hour=h), 0.10) > 0.11]
    assert paid == list(range(first, end))


def test_no_bonus_for_battery_export_nor_before_2027():
    assert _price(NOON, 0.10, solar=False) == pytest.approx(0.10)
    assert _price(datetime(2026, 12, 31, 12), 0.10) == pytest.approx(0.10)


def test_quarters_get_the_average_of_their_hour():
    slots = _slots(NOON, [0.06, 0.08, 0.12, 0.14, 0.20], minutes=15)
    assert [s.price for s in budget_thuis_export_slots(slots, solar=False)] == pytest.approx(
        [0.10] * 4 + [0.20]
    )
    assert [s.price for s in budget_thuis_export_slots(slots, solar=True)] == pytest.approx(
        [0.13] * 4 + [0.26]
    )


def test_cap_applies_to_the_hour_not_to_each_quarter():
    slots = _slots(NOON, [0.10, 0.10, 0.10, 0.30], minutes=15)
    assert budget_thuis_export_slots(slots, solar=True)[0].price == pytest.approx(0.15 * 1.3)


def _manager(now, *, enabled=True, export_type="nordpool", prices=(0.06, 0.08, 0.12, 0.14)):
    raw = [
        {"start": s.start, "end": s.end, "value": s.price}
        for s in _slots(now.replace(minute=0), prices, minutes=15)
    ]
    controller = SimpleNamespace(
        price_integration_type="nordpool",
        export_price_sensor="sensor.export",
        export_price_integration_type=export_type,
        budget_thuis_export_bonus_enabled=enabled,
    )
    state = SimpleNamespace(state="0.1", attributes={"raw_today": raw, "raw_tomorrow": []})
    manager = PricingManager(
        SimpleNamespace(states=SimpleNamespace(get=lambda _entity: state)), controller
    )
    manager._now = lambda: now
    manager._get_current_price = lambda: 0.25
    return manager


def test_sun_and_battery_have_their_own_price():
    now = NOON.replace(minute=35)
    manager = _manager(now)
    # The past quarters of the hour count in its average.
    assert manager.current_trade_prices() == pytest.approx((0.25, 0.13, 0.10))
    slots = manager.get_future_export_price_slots(now + timedelta(hours=1))
    assert [s.start.minute for s in slots] == [30, 45]
    horizon = NOON + timedelta(hours=1)
    sun = manager._optimizer_export_prices(slots, horizon)
    battery = manager._optimizer_export_prices(slots, horizon, battery=True)
    assert list(sun.values()) == pytest.approx([0.13, 0.13])
    assert list(battery.values()) == pytest.approx([0.10, 0.10])


def test_off_leaves_the_sensor_prices_alone():
    manager = _manager(NOON.replace(minute=35), enabled=False)
    assert manager.current_trade_prices() == pytest.approx((0.25, 0.12, 0.12))


@pytest.mark.parametrize("export_type", ["zonneplan", "frank_energie", "enerprice"])
def test_ignored_with_a_provider_whose_price_is_not_the_bare_one(export_type):
    """The stored option outlives a change of provider."""
    assert not _manager(NOON, export_type=export_type)._budget_thuis_bonus_on()
