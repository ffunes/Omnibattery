"""No sun is expected while the price keeps the inverter off (D#719).

One filter in ``read_solar_forecast_kwh`` serves every reader; the sun learned
for tomorrow and High-Price Sale's own forecast are filtered where they are made.
"""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.omnibattery import ChargeDischargeController, solar_forecast
from custom_components.omnibattery.const import (
    CONF_SOLAR_FORECAST_REMAINING_SENSOR,
    CONF_SOLAR_FORECAST_SENSOR,
)
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing import engine as pricing_engine
from custom_components.omnibattery.pricing.engine import DynamicPricingEvaluationHorizon
from custom_components.omnibattery.solar_forecast import (
    read_remaining_solar_kwh,
    read_solar_forecast_kwh,
)
from tests import test_high_price_discharge_runtime as sale
from tests import test_planning_horizon as horizon
from tests.test_energy_projection import _build
from tests.test_hold_consumption_projection import DAY, _scenario

OFF_HOURS = range(9, 17)


def _hour(day: int, hour: int, price: float) -> PriceSlot:
    start = DAY + timedelta(days=day, hours=hour)
    return PriceSlot(start, start + timedelta(hours=1), price)


def _house(monkeypatch, now, *, on=True, soc=30, days=(0, 1), source="remaining", dated=True):
    """A sunny house (25 kWh a day) whose forecast is read for real, from a sensor.

    Power is cheap to buy at night and dear in the evening; solar sells at a
    loss in ``OFF_HOURS``.
    """
    periods = _scenario(now, 0.3, soc=soc, remaining=0.0).solar_periods
    since = now.replace(tzinfo=periods[0].start.tzinfo)
    value = sum(
        p.energy_kwh for p in periods
        if p.start.date() == DAY.date() and (source == "today" or p.start >= since)
    )
    buy = {**{h: 0.10 for h in range(2, 6)}, **{h: 0.45 for h in range(18, 23)}}
    scenario = dataclasses.replace(
        _scenario(now, 0.3, soc=soc, remaining=value),
        slots=tuple(_hour(d, h, buy.get(h, 0.25)) for d in days for h in range(24)),
    )
    ctrl, mgr = _build(scenario, monkeypatch)
    del mgr._read_remaining_solar_input
    monkeypatch.setattr(pricing_engine, "read_solar_forecast_kwh", read_solar_forecast_kwh)
    attributes = {"unit_of_measurement": "kWh"}
    if dated:
        attributes["solar_forecast_periods"] = [
            {"start": p.start.isoformat(), "end": p.end.isoformat(), "energy_kwh": p.energy_kwh}
            for p in periods
        ]
    sensor = SimpleNamespace(state=str(value), attributes=attributes)
    ctrl.hass.states.get = {"sensor.forecast": sensor}.get
    ctrl.config_entry.data[
        CONF_SOLAR_FORECAST_SENSOR if source == "today" else CONF_SOLAR_FORECAST_REMAINING_SENSOR
    ] = "sensor.forecast"
    monkeypatch.setattr(solar_forecast, "local_now", lambda: now)
    mgr._has_export_curve = lambda: True
    mgr.get_future_export_price_slots = lambda horizon_end=None: [
        _hour(d, h, -0.02 if h in OFF_HOURS else 0.05) for d in days for h in range(24)
    ]
    ctrl.negative_injection_threshold = 0.0
    ctrl.solar_off_negative_price_enabled = on
    return ctrl, mgr


def _by_hour(periods, day=0) -> dict[int, float]:
    found: dict[int, float] = {}
    for period in periods:
        if period.start.date() == (DAY + timedelta(days=day)).date():
            found[period.start.hour] = found.get(period.start.hour, 0.0) + period.energy_kwh
    return found


def _plan(mgr):
    asyncio.run(mgr._evaluate_dynamic_pricing(horizon=DynamicPricingEvaluationHorizon.REMAINING))
    schedule = mgr._controller._dynamic_pricing_schedule
    return dict(schedule.slot_energy_targets_kwh) if schedule is not None else {}


# -- the forecast every reader gets --------------------------------------------


@pytest.mark.parametrize("source", ["remaining", "today"])
def test_the_sun_of_the_off_hours_is_removed_and_not_moved(monkeypatch, source):
    now = DAY + timedelta(hours=7)
    ctrl, _ = _house(monkeypatch, now, on=False, source=source)
    base = read_remaining_solar_kwh(ctrl.hass, ctrl, now=now)
    ctrl, _ = _house(monkeypatch, now, source=source)
    kept = read_remaining_solar_kwh(ctrl.hass, ctrl, now=now)

    for day in (0, 1):
        before, after = _by_hour(base.periods, day), _by_hour(kept.periods, day)
        for hour, kwh in before.items():
            assert after[hour] == pytest.approx(0.0 if hour in OFF_HOURS else kwh), hour
    gone = sum(kwh for hour, kwh in _by_hour(base.periods).items() if hour in OFF_HOURS)
    assert gone > 10.0
    assert kept.remaining_kwh == pytest.approx(base.remaining_kwh - gone, abs=0.01)
    assert ctrl.solar_forecast_periods == kept.periods  # Smart Pre-Discharge reads these


def test_a_period_is_cut_where_the_off_hours_begin(monkeypatch):
    ctrl, mgr = _house(monkeypatch, DAY + timedelta(hours=7))
    zone = pricing_engine.solar_forecast_local_timezone(ctrl.hass, ctrl, DAY)
    begin = (DAY + timedelta(hours=12, minutes=15)).replace(tzinfo=zone).timestamp()
    mgr.solar_off_windows = lambda: ((begin, begin + 900.0),)
    forecast = read_solar_forecast_kwh(ctrl.hass, ctrl)
    noon = [p for p in forecast.periods if p.start.date() == DAY.date() and p.start.hour == 12]
    assert [(p.start.minute, p.end.minute, p.energy_kwh > 0) for p in noon] == [
        (0, 15, True), (15, 30, False), (30, 0, True),
    ]


def test_the_forecast_stays_as_it_is(monkeypatch):
    """Switch off, prices not known yet, above the threshold, or another mode."""
    now = DAY + timedelta(hours=7)
    ctrl, _ = _house(monkeypatch, now, on=False)
    base = read_solar_forecast_kwh(ctrl.hass, ctrl, now=now)

    ctrl, _ = _house(monkeypatch, now, days=())
    assert read_solar_forecast_kwh(ctrl.hass, ctrl, now=now) == base
    ctrl, _ = _house(monkeypatch, now)
    ctrl.negative_injection_threshold = -0.03
    assert read_solar_forecast_kwh(ctrl.hass, ctrl, now=now) == base
    ctrl, _ = _house(monkeypatch, now)
    ctrl.predictive_charging_mode = "time_slot"
    assert read_solar_forecast_kwh(ctrl.hass, ctrl, now=now) == base
    # Without hours there is nothing to take out (documented limit).
    ctrl, _ = _house(monkeypatch, now, dated=False)
    assert read_solar_forecast_kwh(ctrl.hass, ctrl, now=now).kwh == pytest.approx(base.kwh)


def test_without_export_prices_the_buy_price_decides(monkeypatch):
    now = DAY + timedelta(hours=7)
    ctrl, mgr = _house(monkeypatch, now)
    mgr._has_export_curve = lambda: False
    assert mgr.solar_off_windows() == ()
    mgr._solar_off_cache = None
    mgr._raw_price_slots = lambda *, quiet=False: ([_hour(0, 13, 0.0), _hour(0, 14, 0.2)], "")
    windows = mgr.solar_off_windows()
    assert [(end - start) / 3600 for start, end in windows] == [1.0]  # 0.00 counts: inclusive


# -- the plans -----------------------------------------------------------------


def test_sun_at_a_negative_price_no_longer_stops_a_needed_purchase(monkeypatch):
    """25 kWh of sun cover the dear evening, so nothing is bought; with the
    inverter off at midday the evening has to come from the cheap night."""
    now = DAY + timedelta(minutes=10)
    assert sum(_plan(_house(monkeypatch, now, on=False, soc=20)[1]).values()) == 0.0

    bought = _plan(_house(monkeypatch, now, soc=20)[1])
    assert sum(bought.values()) > 1.0
    assert {slot.start.hour for slot in bought} <= set(range(2, 6))


def test_smart_predischarge_makes_no_room_for_the_sun_of_the_off_hours(monkeypatch):
    now = DAY + timedelta(minutes=5)

    def plan(on):
        ctrl, mgr = _house(monkeypatch, now, on=on, soc=90)
        ctrl.smart_predischarge_enabled = True
        ctrl.predischarge_reserve_soc = 0.0
        ctrl._is_backup_function_active = lambda *_a, **_k: False
        ctrl.backup_function_enabled = False
        ctrl._non_responsive = SimpleNamespace(is_excluded=lambda _c: False)
        ctrl._is_manual_slot_owned = lambda _c: False
        ctrl.get_discharge_blockers = lambda _c=None: {}
        ctrl.remove_setpoint_override = lambda _source: None
        ctrl._effective_discharge_min_soc = lambda c: (c.min_soc, None)
        read_remaining_solar_kwh(ctrl.hass, ctrl, now=now)
        return mgr._build_curtailment_plan(mgr.price_slots_between(now, DAY + timedelta(days=1)), now=now)

    assert plan(False).planned_discharge_kwh > 1.0
    without_sun = plan(True)
    assert without_sun.status != "fail_safe"
    assert without_sun.planned_discharge_kwh == 0.0
    assert without_sun.required_headroom_kwh == 0.0


def test_the_sun_learned_for_tomorrow_loses_the_off_hours_too():
    manager = horizon._learned(horizon._manager(None))
    full = manager._with_learned_periods(None, horizon.NOW).periods
    noon = datetime(2026, 11, 6, 12, tzinfo=horizon.UTC).timestamp()
    manager._controller._pricing_mgr = manager
    manager.solar_off_windows = lambda: ((noon, noon + 3600.0),)
    kept = manager._with_learned_periods(None, horizon.NOW).periods

    def at(periods, hour):
        return sum(p.energy_kwh for p in periods if p.start.hour == hour)

    assert at(full, 12) > 0.5
    assert at(kept, 12) == 0.0
    assert [at(kept, h) for h in (10, 11, 13)] == [at(full, h) for h in (10, 11, 13)]


def test_high_price_sale_expects_no_refill_from_the_off_hours(monkeypatch):
    monkeypatch.setattr(dt_util, "as_local", lambda dt: dt.astimezone(ZoneInfo("Europe/Madrid")))
    starts = [sale.HORIZON_END + timedelta(hours=h) for h in range(3)]
    slots = [PriceSlot(s, s + timedelta(hours=1), 0.10) for s in starts]
    manager, controller, _ = sale._manager(pricing=sale._pricing(
        get_future_export_price_slots=lambda horizon_end=None, **_: slots,
    ))
    # 07:00 in Madrid is 05:00 UTC.
    manager._solar_wh_hours = {f"2026-08-03T0{h}:00:00+00:00": 600 for h in (5, 6, 7)}

    def refill():
        return [s.solar_kwh for s in manager._build_fill_slots(
            controller._pricing_mgr, sale.NOW, sale.HORIZON_END)]

    assert refill() == pytest.approx([0.6, 0.6, 0.6])
    off = datetime.fromisoformat("2026-08-03T06:00:00+00:00").timestamp()
    controller._pricing_mgr.solar_off_windows = lambda: ((off, off + 3600.0),)
    assert refill() == pytest.approx([0.6, 0.0, 0.6])


# -- re-planning ---------------------------------------------------------------


def test_new_prices_re_plan_once(monkeypatch):
    now = DAY + timedelta(hours=13, minutes=5)
    ctrl, mgr = _house(monkeypatch, now, days=(0,))
    _plan(mgr)
    assert not mgr._is_solar_forecast_reeval(now)

    _, published = _house(monkeypatch, now)
    mgr._raw_price_slots = published._raw_price_slots
    mgr.get_future_export_price_slots = published.get_future_export_price_slots
    monkeypatch.setattr(mgr, "_now", lambda: now + timedelta(minutes=1))
    assert mgr._is_solar_forecast_reeval(now + timedelta(minutes=1))
    _plan(mgr)
    for minute in (2, 20, 50, 90, 200):  # hours go by, the same prices
        later = now + timedelta(minutes=minute)
        monkeypatch.setattr(mgr, "_now", lambda at=later: at)
        assert not mgr._is_solar_forecast_reeval(later), minute


def test_the_sun_learned_for_tomorrow_is_not_a_revision_of_the_forecast(monkeypatch):
    """A forecast with hours for today only re-planned every 30 minutes: the plan
    had tomorrow's learned sun and the sensor it was compared with did not."""
    now = DAY + timedelta(hours=14)
    ctrl, mgr = _house(monkeypatch, now, on=False)
    attributes = ctrl.hass.states.get("sensor.forecast").attributes
    both_days = attributes["solar_forecast_periods"]
    attributes["solar_forecast_periods"] = [
        period for period in both_days if period["start"].startswith(DAY.date().isoformat())
    ]
    horizon._learned(mgr)
    _plan(mgr)
    assert mgr.planning_horizon_reason == "extended_learned_solar"
    for minute in (1, 31, 120, 400):
        later = now + timedelta(minutes=minute)
        monkeypatch.setattr(mgr, "_now", lambda at=later: at)
        assert not mgr._is_solar_forecast_reeval(later), minute

    attributes["solar_forecast_periods"] = both_days  # tomorrow's hours arrive
    assert mgr._is_solar_forecast_reeval(later)
    _plan(mgr)
    assert not mgr._is_solar_forecast_reeval(later)


def test_the_switch_re_plans_once(monkeypatch):
    """The settings re-plan waits a few seconds; the forecast trigger, which
    sees the same change at once, must not run a second one before it."""
    from tests.test_pricing_engine import _async_noop, _controller, _mgr

    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _controller(
        _dynamic_pricing_evaluated_date=pricing_engine.local_now().date(),
        _dp_config_dirty=True, _dp_config_dirty_at=0.0,
        predictive_charging_overridden=False, _current_price_slot_active=False,
        grid_charging_active=False,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._check_dp_pre_slot_reevaluation = _async_noop
    manager._refresh_surplus_hold_plan = _async_noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._is_solar_forecast_reeval = lambda _now: not calls
    manager._evaluate_dynamic_pricing = _evaluate
    monkeypatch.setattr(pricing_engine, "monotonic", lambda: 1.0)  # still settling
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert calls == []
    monkeypatch.setattr(pricing_engine, "monotonic", lambda: 10.0)
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert len(calls) == 1


# -- learning ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hour", "held_back"), [(12, True), (17, False), (3, False)],
)
def test_only_daylight_off_hours_count_as_held_back_sun(monkeypatch, hour, held_back):
    """At night a negative price stops no sun: it must not rule the day out."""
    at = datetime(2026, 7, 14, hour, 30, tzinfo=dt_util.UTC)
    windows = tuple(
        (at.replace(hour=h, minute=0).timestamp(), at.replace(hour=h, minute=59).timestamp())
        for h in (3, 12)
    )
    controller = ChargeDischargeController.__new__(ChargeDischargeController)
    controller._pricing_mgr = SimpleNamespace(solar_off_windows=lambda: windows)
    controller._consumption_tracker = SimpleNamespace(
        calculate_sunrise=lambda: 6.0, calculate_sunset=lambda: 21.5
    )
    monkeypatch.setattr(dt_util, "now", lambda *_a: at)
    assert controller.solar_curtailment_active is held_back


def test_the_switch_is_saved_and_re_plans():
    from custom_components.omnibattery.switch import SolarOffNegativePriceSwitch
    from tests.test_pricing_engine import _balance_ctrl, _fingerprint

    saved = []
    hass = SimpleNamespace(config_entries=SimpleNamespace(
        async_update_entry=lambda entry, data: saved.append(data)))
    controller = _balance_ctrl()
    controller.solar_off_negative_price_enabled = False
    switch = SolarOffNegativePriceSwitch(hass, SimpleNamespace(data={"kept": 1}), controller)
    switch.async_write_ha_state = lambda: None
    before = _fingerprint(controller)
    asyncio.run(switch.async_turn_on())
    assert switch.is_on
    assert saved == [{"kept": 1, "solar_off_negative_price_enabled": True}]
    assert _fingerprint(controller) != before
