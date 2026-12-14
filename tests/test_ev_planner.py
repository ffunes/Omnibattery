"""EVPlanner table tests (plan §5, EV-5) and departure resolution."""
from __future__ import annotations

import itertools
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.control import ev_charging as ev
from custom_components.omnibattery.pricing.ev_planner import plan_ev_charge

@pytest.fixture(autouse=True)
def _no_notifications(monkeypatch):
    from homeassistant.components import persistent_notification

    monkeypatch.setattr(persistent_notification, "async_create", lambda *a, **k: None)


T0 = datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc)
Q = timedelta(minutes=15)


def _slots(prices, start=T0):
    return [SimpleNamespace(start=start + i * Q, end=start + (i + 1) * Q, price=p)
            for i, p in enumerate(prices)]


def _plan(prices, energy, *, hours=None, **kw):
    slots = _slots(prices)
    departure = kw.pop("departure", T0 + (hours or len(prices) / 4) * timedelta(hours=1))
    return plan_ev_charge(slots, energy_kwh=energy, max_power_w=7360, min_power_w=1380,
                          now=kw.pop("now", T0), departure=departure, **kw)


def test_reachable_target_takes_the_cheapest_quarters():
    plan = _plan([0.30, 0.10, 0.20, 0.05, 0.40], 3.68)  # two full quarters at 7.36 kW
    assert [q.price for q in plan.quarters] == [0.10, 0.05]
    assert plan.energy_kwh == pytest.approx(3.68) and plan.reason == "ok" and not plan.at_risk


def test_last_quarter_is_trimmed_but_never_below_the_minimum():
    plan = _plan([0.1, 0.2], 0.2)  # 0.2 kWh in a quarter = 800 W < 1380 W minimum
    assert plan.quarters[0].power_w == 1380


def test_unreachable_target_reports_the_gap():
    plan = _plan([0.1, 0.2], 10.0)
    assert plan.at_risk and plan.reason == "not_enough_time"
    assert plan.uncovered_kwh == pytest.approx(10 - 3.68)


def test_max_price_leaves_the_rest_uncovered():
    plan = _plan([0.1, 0.5, 0.6], 5.0, max_price=0.3)
    assert [q.price for q in plan.quarters] == [0.1]
    assert plan.reason == "max_price"


def test_crossing_midnight():
    start = datetime(2026, 11, 17, 23, 0, tzinfo=timezone.utc)
    slots = _slots([0.3, 0.3, 0.3, 0.3, 0.1, 0.1], start=start)
    plan = plan_ev_charge(slots, energy_kwh=3.68, max_power_w=7360, min_power_w=1380,
                          now=start, departure=start + timedelta(hours=1, minutes=30))
    assert all(q.start.day == 18 for q in plan.quarters)


def test_tomorrow_prices_missing_is_provisional():
    plan = _plan([0.1, 0.2], 1.0, departure=T0 + timedelta(hours=10))
    assert plan.provisional and not plan.at_risk
    plan = _plan([0.1], 10.0, departure=T0 + timedelta(hours=10))
    assert plan.reason == "no_prices"


def test_equal_prices_stay_contiguous():
    plan = _plan([0.1] * 8, 3.68)
    starts = [q.start for q in plan.quarters]
    assert starts == [T0, T0 + Q]


def _runs(plan):
    return sum(1 for a, b in zip((None, *plan.quarters), plan.quarters) if a is None or a.end != b.start)


def test_a_start_costs_more_than_a_slightly_dearer_quarter():
    # Two quarters' worth. Half a cent apart is not worth a second start: one
    # stretch, the dearer middle quarter at the charger's minimum.
    prices = [0.100, 0.103, 0.100, 0.300]
    assert [q.price for q in _plan(prices, 3.68).quarters] == [0.100, 0.100]
    plan = _plan(prices, 3.68, start_cost=0.01)
    assert [(q.price, round(q.power_w)) for q in plan.quarters] == [
        (0.100, 7360), (0.103, 1380), (0.100, 5980)]
    assert _runs(plan) == 1 and plan.energy_kwh == pytest.approx(3.68)
    # A real price gap is worth the second start.
    plan = _plan([0.10, 0.30, 0.10], 3.68, start_cost=0.01)
    assert [q.price for q in plan.quarters] == [0.10, 0.10] and _runs(plan) == 2


def test_going_on_charging_now_is_not_a_start():
    prices = [0.104, 0.300, 0.100]  # one quarter's worth
    assert _plan(prices, 1.84, start_cost=0.01).quarters[0].price == 0.100
    assert _plan(prices, 1.84, start_cost=0.01, running=True).quarters[0].price == 0.104


def test_partial_current_quarter_and_solar_credit():
    plan = _plan([0.1, 0.2], 1.84, now=T0 + timedelta(minutes=10))
    assert plan.quarters[0].start == T0 + timedelta(minutes=10)
    assert _plan([0.1], 2.0, solar_kwh=3.0).reason == "nothing_to_charge"


def test_import_margin_caps_a_quarter():
    plan = _plan([0.1, 0.2], 3.68, margin_w={T0: 2000})
    assert plan.quarters[0].power_w == 2000


def test_ev5_reachable_under_the_price_cap_is_always_reached():
    """Brute force: whenever some choice of quarters under the cap reaches the
    target, the greedy plan reaches it too."""
    rng = random.Random(5)
    for _ in range(300):
        prices = [round(rng.uniform(0, 0.5), 2) for _ in range(rng.randint(1, 6))]
        energy = rng.uniform(0.5, 8)
        cap = rng.choice([None, 0.25])
        allowed = [p for p in prices if cap is None or p <= cap]
        reachable = len(allowed) * 7.36 / 4 >= energy
        plan = _plan(prices, energy, max_price=cap)
        assert (not plan.at_risk) == reachable, (prices, energy, cap, plan)
        assert all(cap is None or q.price <= cap for q in plan.quarters)
        # The start cost changes which quarters, never whether, and it never
        # pays more for fewer starts than they are worth.
        joined = _plan(prices, energy, max_price=cap, start_cost=0.01)
        assert joined.at_risk == plan.at_risk and _runs(joined) <= _runs(plan)
        assert all(cap is None or q.price <= cap for q in joined.quarters)
        assert joined.cost - plan.cost <= 0.01 * (_runs(plan) - _runs(joined)) + 1e-9
        # And no cheaper unused quarter was skipped for a dearer one.
        used = {q.start for q in plan.quarters}
        for a, b in itertools.product(_slots(prices), repeat=2):
            if a.start in used and b.start not in used and (cap is None or b.price <= cap):
                assert a.price <= b.price


# ------------------------------------------------------ manager wiring

def _manager(cfg, prices=(0.1, 0.2, 0.3)):
    from .charger_sim import SimCharger

    entry = SimpleNamespace(data={"chargers": [{"charger_key": "k", **cfg}]})
    pricing = SimpleNamespace(get_future_price_slots=lambda horizon_end=None: _slots(prices))
    controller = SimpleNamespace(_pricing_mgr=pricing)
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None))
    manager = ev.EVChargingManager(hass, entry, controller, {"k": SimCharger()})
    manager._telemetry["k"] = manager.drivers["k"].telemetry()  # a car on the charger
    return manager


def test_override_departure_wins_once_then_the_calendar():
    manager = _manager({})
    now = datetime(2026, 11, 16, 6, 0, tzinfo=timezone.utc)  # Monday
    cfg = {"departures": {"mon": "07:30", "wed": "08:00"}}
    assert manager.next_departure(cfg, now).hour == 7
    cfg["next_departure"] = (now + timedelta(hours=3)).isoformat()
    assert manager.next_departure(cfg, now) == now + timedelta(hours=3)
    cfg["next_departure"] = (now - timedelta(hours=1)).isoformat()  # past: ignored
    assert manager.next_departure(cfg, now).hour == 7
    assert manager.next_departure({}, now) is None


def test_cheap_mode_plans_and_off_drops_the_plan():
    departure = (T0 + timedelta(hours=1)).isoformat()
    manager = _manager({"mode": "cheap", "target_kwh": 1.84, "next_departure": departure})
    manager.replan("k", T0)
    assert manager.plans["k"].quarters[0].price == 0.1
    assert manager._planned_w("k", T0) == pytest.approx(3680)  # sim max: 16 A x 230 V
    manager.entry.data["chargers"][0]["mode"] = "solar"
    manager.replan("k", T0)
    assert "k" not in manager.plans


def test_cheap_mode_without_a_departure_plans_until_the_next_eight():
    from homeassistant.util import dt as dt_util

    # It never charged: no departure meant no plan, and 0 A for ever.
    manager = _manager({"mode": "cheap", "target_kwh": 0.92})  # one quarter at the sim's 3.68 kW
    seen = {}
    manager.controller._pricing_mgr.get_future_price_slots = (
        lambda horizon_end=None: seen.update(end=horizon_end) or _slots((0.3, 0.1)))
    manager.replan("k", T0)
    assert [q.price for q in manager.plans["k"].quarters] == [0.1]
    end = seen["end"]  # the engine's clock: naive local
    assert end.tzinfo is None and (end.hour, end.minute) == (8, 0)
    assert timedelta(0) < end - dt_util.as_local(T0).replace(tzinfo=None) <= timedelta(days=1)
    # A guaranteed departure in a solar mode still needs a real one.
    manager.entry.data["chargers"][0].update(mode="solar", guarantee_departure=True)
    manager.replan("k", T0)
    assert "k" not in manager.plans


def test_cheap_mode_plans_on_the_engines_naive_local_clock():
    """Live 2026-12-13: the engine's price slots, sale windows and plan rows
    are naive local time, the car's clock is aware UTC. Comparing them raised,
    the error read as «no prices», and Cheapest hours waited at 0 A inside the
    cheapest hour there is."""
    from zoneinfo import ZoneInfo

    from homeassistant.util import dt as dt_util

    from custom_components.omnibattery.pricing import PriceSlot
    from custom_components.omnibattery.pricing.chronological import EnergyInterval
    from custom_components.omnibattery.pricing.engine import PricingManager

    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Madrid"))
    try:
        local = dt_util.as_local(T0).replace(tzinfo=None)
        raw = [PriceSlot(local + i * Q, local + (i + 1) * Q, p)
               for i, p in enumerate((0.3, 0.1, 0.1))]
        manager = _manager({"mode": "cheap", "target_kwh": 0.92})  # one quarter at 3.68 kW
        manager.controller._pricing_mgr.get_future_price_slots = (
            lambda horizon_end=None: PricingManager._filter_future_slots(raw, horizon_end, now=local))
        manager.controller.max_contracted_power = 6900
        manager.controller._dp_eval_rows = tuple((s.start, s.end, 0.0, 0.25, 0.0) for s in raw)
        manager.controller._dp_plan_sales = {PriceSlot(local + Q, local + 2 * Q, 0.3): 1}
        manager.replan("k", T0)
        plan = manager.plans["k"]
        # The first 0.1 quarter is a sale: the second one, back on the UTC clock.
        assert plan.reason == "ok" and [q.start for q in plan.quarters] == [T0 + 2 * Q]
        assert manager._planned_w("k", T0 + 2 * Q) == pytest.approx(3680)
        out = manager.reserve_import([EnergyInterval(s.start, s.end, 0.2, 0.0) for s in raw])
        assert [round(i.reserved_import_kwh, 2) for i in out] == [0, 0, 0.92]
    finally:
        dt_util.set_default_time_zone(previous)


def test_the_car_never_books_above_the_battery_charge_price_ceiling():
    departure = (T0 + timedelta(hours=1)).isoformat()
    manager = _manager({"mode": "cheap", "target_kwh": 3.68, "next_departure": departure})
    manager.controller.max_price_threshold = 0.25  # set by hand; None while it is automatic
    manager.replan("k", T0)
    plan = manager.plans["k"]
    assert [q.price for q in plan.quarters] == [0.1, 0.2] and plan.reason == "max_price"
    manager.controller.max_price_threshold = None
    manager.replan("k", T0)
    assert [q.price for q in manager.plans["k"].quarters] == [0.1, 0.2, 0.3]


def test_no_target_books_nothing():
    departure = (T0 + timedelta(hours=1)).isoformat()
    manager = _manager({"mode": "cheap", "next_departure": departure, "vehicle_capacity_kwh": 60})
    assert manager.energy_needed_kwh(manager.config("k"), "k") is None
    manager.replan("k", T0)
    assert manager.plans["k"].quarters == () and manager.plans["k"].reason == "nothing_to_charge"


def test_the_user_limit_slows_the_plan_down():
    departure = (T0 + timedelta(hours=1)).isoformat()
    # 1.38 kWh would fit in one quarter at the sim's 16 A; at 8 A it takes the three there are.
    manager = _manager({"mode": "cheap", "target_kwh": 1.38, "next_departure": departure, "limit_a": 8})
    manager.replan("k", T0)
    assert [round(q.power_w) for q in manager.plans["k"].quarters] == [1840] * 3  # 8 A x 230 V
    assert not manager.plans["k"].at_risk


def test_soc_target_needs_soc_and_capacity():
    manager = _manager({})
    manager.hass.states = SimpleNamespace(get=lambda _e: SimpleNamespace(state="40"))
    cfg = {"soc_sensor": "sensor.car", "vehicle_capacity_kwh": 60, "target_soc": 80, "target_kwh": 5}
    assert manager.energy_needed_kwh(cfg, "k") == pytest.approx(24)
    del cfg["target_soc"]  # never moved: the slider's 80 counts, not the kWh
    assert manager.energy_needed_kwh(cfg, "k") == pytest.approx(24)
    assert manager.energy_needed_kwh({"target_kwh": 5}, "k") == 5


def test_sale_windows_are_never_booked():
    plan = _plan([0.1, 0.2, 0.3], 3.68, exclude=[(T0, T0 + Q)])
    assert all(q.start != T0 for q in plan.quarters)


def test_hourly_slot_is_as_roomy_as_its_tightest_quarter():
    hour = [SimpleNamespace(start=T0, end=T0 + 4 * Q, price=0.1)]
    plan = plan_ev_charge(hour, energy_kwh=5.0, max_power_w=7360, min_power_w=1380, now=T0,
                          departure=T0 + 4 * Q, margin_w={T0: 7000, T0 + Q: 3000, T0 + 2 * Q: 5000})
    assert plan.quarters[0].power_w == 3000


def test_manager_feeds_sales_and_margin_to_the_planner():
    departure = (T0 + timedelta(hours=1)).isoformat()
    manager = _manager({"mode": "cheap", "target_kwh": 1.84, "next_departure": departure})
    rows = tuple((T0 + i * Q, T0 + (i + 1) * Q, 0.0, 0.5, 0.0) for i in range(4))  # 2 kW house
    manager.controller.max_contracted_power = 4000
    manager.controller._dp_eval_rows = rows
    from collections import namedtuple

    slot = namedtuple("Slot", "start end")
    manager.controller._dp_plan_sales = {slot(T0, T0 + Q): 3000}
    manager.replan("k", T0)
    quarters = manager.plans["k"].quarters
    assert quarters and all(q.start != T0 for q in quarters)   # the sale quarter is skipped
    assert all(q.power_w <= 2000 for q in quarters)             # 4 kW cap − 2 kW house


def test_plan_notification_only_when_the_plan_changes(monkeypatch):
    from homeassistant.components import persistent_notification

    sent = []
    monkeypatch.setattr(persistent_notification, "async_create",
                        lambda hass, message, title=None, notification_id=None: sent.append((title, message)))
    departure = (T0 + timedelta(hours=1)).isoformat()
    manager = _manager({"mode": "cheap", "target_kwh": 1.84, "next_departure": departure, "name": "WB"})
    plugged = manager._telemetry.pop("k")
    manager.replan("k", T0)
    assert sent == [] and "k" not in manager.plans  # no car on the charger: no plan, nothing to tell
    manager._telemetry["k"] = plugged
    manager.replan("k", T0)  # now with a car: told once
    manager.replan("k", T0)
    assert len(sent) == 1 and sent[0][0] == "EV Charging: plan for WB"
    # The battery plan's table: a row per price, then the total.
    assert "🚗 Grid charging planned: 1.84 kWh" in sent[0][1]
    assert (
        "\n\n| Slot | Price | Energy | Cost |\n|---|---|---|---|\n"
        "| 🚗 20:00–20:15 | 0.1000 €/kWh | 0.92 kWh | ~0.09 € |\n"
        "| 🚗 20:15–20:30 | 0.2000 €/kWh | 0.92 kWh | ~0.18 € |\n"
        "| **Total** | 0.1500 €/kWh | 1.84 kWh | ~0.28 € |\n\n"
    ) in sent[0][1]
    manager.entry.data["chargers"][0]["target_kwh"] = 20
    manager.replan("k", T0)
    assert len(sent) == 2
    assert "⚠️ Not reachable before departure: 17.24 kWh short" in sent[1][1]
    assert sent[1][1].endswith("⏳ Provisional: tomorrow's prices are not published yet.")
    from custom_components.omnibattery.notifications import load_categories

    # Its own switch mutes it; without one it follows the charge plan's.
    manager.hass.data = {}
    for data in ({"notify_ev_plan_enabled": False},
                 {"predictive_charging_notifications_enabled": False}):
        load_categories(manager.hass, data)
        manager.entry.data["chargers"][0]["target_kwh"] -= 1
        manager.replan("k", T0)
        assert len(sent) == 2
    load_categories(manager.hass, {"predictive_charging_notifications_enabled": False,
                                   "notify_ev_plan_enabled": True})
    manager.entry.data["chargers"][0]["target_kwh"] = 1
    manager.replan("k", T0)
    assert len(sent) == 3


def test_plan_notification_reason_and_nothing_to_charge():
    from custom_components.omnibattery.notifications.plan import format_ev_plan_notification
    from custom_components.omnibattery.pricing.ev_planner import EVPlan

    def body(plan):
        return format_ev_plan_notification("WB", plan, unit="€/kWh", now=T0, lang="en")[1]

    assert body(EVPlan(reason="nothing_to_charge")) == "✓ Nothing to charge from the grid."
    assert body(EVPlan(uncovered_kwh=3, reason="max_price")).splitlines() == [
        "⚠️ Not reachable before departure: 3.00 kWh short",
        "💶 The other hours cost more than the charge price ceiling.",
    ]
    assert "⏱️ Not enough time" in body(EVPlan(uncovered_kwh=3, reason="not_enough_time"))


def test_a_moved_booking_replans_the_batteries():
    calls = []
    departure = (T0 + timedelta(hours=1)).isoformat()
    manager = _manager({"mode": "cheap", "target_kwh": 1.84, "next_departure": departure})
    manager.controller.invalidate_predictive_plan = calls.append
    manager.replan("k", T0)
    manager.replan("k", T0)                      # same booking: no re-plan
    assert calls == ["EV charging plan changed"]
    manager.entry.data["chargers"][0]["mode"] = "solar"
    manager.replan("k", T0)                      # booking gone
    assert len(calls) == 2


def _cars_manager(states, plugged=True, cars=2):
    """A charger with `cars` cars at 40 %; `states` = what each "connected" sensor says."""
    from custom_components.omnibattery.chargers.base import ChargerTelemetry

    vehicles = [
        {"name": "Tesla", "soc_sensor": "sensor.tesla_soc", "capacity_kwh": 60,
         "connected_sensor": "binary_sensor.tesla_plug", "target_soc": 90},
        {"name": "Leaf", "soc_sensor": "sensor.leaf_soc", "capacity_kwh": 40,
         "connected_sensor": "sensor.leaf_cable"},
    ][:cars]
    manager = _manager({"vehicles": vehicles, "target_kwh": 5})
    values = {"sensor.tesla_soc": "40", "sensor.leaf_soc": "40", **states}
    manager.hass.states = SimpleNamespace(
        get=lambda e: SimpleNamespace(state=values[e]) if e in values else None)
    manager._telemetry["k"] = ChargerTelemetry(
        status="plugged" if plugged else "idle", power_w=0.0, session_energy_kwh=0.0)
    return manager


@pytest.mark.parametrize("states, car, need", [
    # the charger and exactly one car agree: that car's SOC, capacity and target
    ({"binary_sensor.tesla_plug": "on", "sensor.leaf_cable": "disconnected"}, "Tesla", 30.0),
    ({"binary_sensor.tesla_plug": "off", "sensor.leaf_cable": "Connected"}, "Leaf", 16.0),
    # no car says so (a guest, or the car's cloud is late): only the kWh target is left
    ({"binary_sensor.tesla_plug": "off", "sensor.leaf_cable": "unavailable"}, None, 5.0),
    ({}, None, 5.0),
    # both say so (one is plugged in somewhere else): neither SOC is trusted
    ({"binary_sensor.tesla_plug": "on", "sensor.leaf_cable": "connected"}, None, 5.0),
])
def test_the_car_on_the_charger_is_the_one_whose_sensor_agrees(states, car, need):
    manager = _cars_manager(states)
    cfg = manager.config("k")
    assert manager.energy_needed_kwh(cfg, "k") == pytest.approx(need)
    manager.states["k"] = ev.ChargerState()
    status = manager.status("k")
    assert status["vehicle"] == car and status["vehicle_unknown"] is (car is None)
    assert status["vehicle_soc_entity"] == (car and f"sensor.{car.lower()}_soc")


def test_a_car_counts_only_while_the_charger_has_one_plugged_in():
    manager = _cars_manager({"binary_sensor.tesla_plug": "on"}, plugged=False)
    assert manager.vehicle_index(manager.config("k"), "k") is None
    manager.states["k"] = ev.ChargerState()
    assert manager.status("k")["vehicle_unknown"] is False  # nothing is plugged in: nothing to name
    # one car is not a special case once it has its sensor
    single = _cars_manager({"binary_sensor.tesla_plug": "off"}, cars=1)
    assert single.vehicle_index(single.config("k"), "k") is None
    assert single.energy_needed_kwh(single.config("k"), "k") == 5

