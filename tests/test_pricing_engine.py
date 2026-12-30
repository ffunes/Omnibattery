"""Characterization tests for PricingManager (module-8 PR3).

These pin the *current* behavior of the runtime pricing engine extracted from
``ChargeDischargeController`` so the move to ``pricing/engine.py`` is proven
cero-cambio-funcional. Runtime state stays on the controller by reference; the
manager reads/writes it via ``self._controller`` (matching the production wiring
where ``sensor.py`` / ``binary_sensor.py`` and the PD control loop also touch it).

No hardware, no running Home Assistant. ``PricingManager.__init__`` only stores
``hass``/``controller`` references, so it is built directly with a SimpleNamespace
hass and a stub controller. Tests cover the pure / early-return branches that need
no ``hass`` and no time mocking.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from custom_components.omnibattery.infra.clock import local_now
from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.button import ReevaluateDynamicPricingButton
from custom_components.omnibattery.const import (
    CHARGE_EFFICIENCY,
    DEFAULT_ROUND_TRIP_EFFICIENCY,
    CONF_SOLAR_FORECAST_REMAINING_SENSOR,
    PRICE_INTEGRATION_CKW,
    PRICE_INTEGRATION_NORDPOOL,
    PRICE_INTEGRATION_TIBBER,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PREDICTIVE_MODE_REALTIME_PRICE,
    PREDICTIVE_MODE_TIME_SLOT,
)
from custom_components.omnibattery.pricing import (
    BatterySnapshot,
    CurtailmentPlan,
    PreDischargeSlot,
    PriceSlot,
)
from custom_components.omnibattery.pricing import engine as pricing_engine
from custom_components.omnibattery.pricing.engine import (
    DynamicPricingEvaluationHorizon,
    PricingManager,
    _apply_excluded_demand_claim,
)
from custom_components.omnibattery.tracking.consumption_profile import (
    ConsumptionForecast,
    INTERVAL_COUNT,
)
from custom_components.omnibattery.solar_forecast import (
    SolarForecastInput,
    SolarForecastPeriod,
)
from custom_components.omnibattery.pricing.nordpool import OfficialNordPoolSource
from custom_components.omnibattery.pricing.curtailment import (
    EXPORT_MODE_AUTOMATIC,
    EXPORT_MODE_CUSTOM,
    EXPORT_MODE_SELF_CONSUMPTION,
)
from tests.conftest import _FakeMarstekDriver


# ----------------------------------------------------------------------
# Test doubles
# ----------------------------------------------------------------------

def _controller(**overrides):
    """Stub controller exposing only the state/collaborators the manager reads.
    ``_removed`` / ``_set`` record discharge-block calls so tests can assert which
    branch of ``apply_price_discharge_block`` ran."""
    removed: list = []
    set_calls: list = []

    base = dict(
        # discharge-block recorders
        remove_discharge_block=lambda source: removed.append(source),
        set_discharge_block=lambda source, reason, details=None: set_calls.append(
            (source, reason, details)
        ),
        _price_based_discharge_blocked=False,
        # pricing state
        _dynamic_pricing_schedule=None,
        _dynamic_pricing_evaluated_date=None,
        _dp_evening_reevaluated_date=None,
        _dp_daily_avg_price=None,
        # config defaults (DP discharge-control path)
        predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT,
        dp_price_discharge_control=False,
        rt_price_discharge_control=False,
        price_sensor=None,
        price_integration_type=PRICE_INTEGRATION_NORDPOOL,
        max_price_threshold=None,
        discharge_price_threshold=None,
        min_arbitrage_margin=None,
        round_trip_efficiency=DEFAULT_ROUND_TRIP_EFFICIENCY,
        average_price_sensor=None,
    )
    base.update(overrides)
    ctrl = SimpleNamespace(**base)
    ctrl._removed = removed
    ctrl._set = set_calls
    return ctrl


def _mgr(ctrl):
    return PricingManager(
        SimpleNamespace(config=SimpleNamespace(time_zone="UTC")), ctrl
    )


def _schedule(slots):
    """Minimal schedule stand-in: only ``selected_slots`` is read here."""
    return SimpleNamespace(selected_slots=slots)


# ----------------------------------------------------------------------
# _get_price_unit
# ----------------------------------------------------------------------

def test_price_unit_ckw_is_chf():
    assert _mgr(_controller(price_integration_type=PRICE_INTEGRATION_CKW))._get_price_unit() == "CHF/kWh"


def test_price_unit_default_is_eur():
    assert _mgr(_controller(price_integration_type=PRICE_INTEGRATION_NORDPOOL))._get_price_unit() == "€/kWh"


def test_price_unit_uses_configured_nordpool_currency():
    state = SimpleNamespace(attributes={"unit_of_measurement": "SEK/kWh"})
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    ctrl = _controller(
        price_integration_type=PRICE_INTEGRATION_NORDPOOL,
        price_sensor="sensor.nord_pool_se3_current_price",
    )

    assert PricingManager(hass, ctrl)._get_price_unit() == "SEK/kWh"


def test_hacs_nordpool_current_price_and_unit_are_normalized_from_cents():
    state = SimpleNamespace(
        state="12.5",
        attributes={
            "price_in_cents": True,
            "unit": "kWh",
            "currency": "EUR",
            "unit_of_measurement": "c/kWh",
            "raw_today": [],
        },
    )
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    ctrl = _controller(
        price_integration_type=PRICE_INTEGRATION_NORDPOOL,
        price_sensor="sensor.nordpool_kwh_nl_eur",
    )
    manager = PricingManager(hass, ctrl)

    assert manager._get_current_price() == 0.125
    assert manager._get_price_unit() == "€/kWh"


def test_future_price_slots_reuses_parse_until_source_or_quarter_changes():
    state = SimpleNamespace(last_updated=datetime(2026, 8, 30, 0, 0))
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    ctrl = _controller(price_sensor="sensor.nordpool")
    manager = PricingManager(hass, ctrl)
    current = datetime(2026, 8, 30, 0, 5)
    manager._now = lambda: current
    slot = PriceSlot(current, current + timedelta(minutes=15), 0.1)
    calls = []

    def parse_slots(*, horizon_end=None, quiet=False):
        calls.append((horizon_end, quiet))
        return [slot]

    manager._parse_price_data = parse_slots

    assert manager.get_future_price_slots() == [slot]
    assert manager.get_future_price_slots() == [slot]
    assert calls == [(None, True)]

    state.last_updated += timedelta(seconds=1)
    assert manager.get_future_price_slots() == [slot]
    current += timedelta(minutes=15)
    assert manager.get_future_price_slots() == [slot]
    assert calls == [(None, True), (None, True), (None, True)]


def test_future_price_slots_caches_each_horizon_within_the_same_price_state():
    state = SimpleNamespace(last_updated=datetime(2026, 8, 30, 0, 0))
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    manager = PricingManager(hass, _controller(price_sensor="sensor.nordpool"))
    current = datetime(2026, 8, 30, 0, 5)
    manager._now = lambda: current
    slot = PriceSlot(current, current + timedelta(minutes=15), 0.1)
    horizon = datetime(2026, 8, 31, 0, 0)
    calls = []

    def parse_slots(*, horizon_end=None, quiet=False):
        calls.append(horizon_end)
        return [slot]

    manager._parse_price_data = parse_slots

    for _ in range(2):
        assert manager.get_future_price_slots() == [slot]
        assert manager.get_future_price_slots(horizon_end=horizon) == [slot]
    assert calls == [None, horizon]

    state.last_updated += timedelta(seconds=1)
    manager.get_future_price_slots()
    manager.get_future_price_slots(horizon_end=horizon)
    assert len(calls) == 4
    current += timedelta(minutes=15)
    manager.get_future_price_slots()
    assert len(calls) == 5


# ----------------------------------------------------------------------
# is_in_dynamic_pricing_slot
# ----------------------------------------------------------------------

def test_in_slot_false_when_no_schedule():
    assert _mgr(_controller()).is_in_dynamic_pricing_slot() is False


def test_in_slot_true_when_now_inside_a_slot():
    now = local_now()
    slot = PriceSlot(start=now - timedelta(minutes=30), end=now + timedelta(minutes=30), price=0.1)
    ctrl = _controller(_dynamic_pricing_schedule=_schedule([slot]))
    assert _mgr(ctrl).is_in_dynamic_pricing_slot() is True


def test_in_slot_false_when_slot_in_the_past():
    now = local_now()
    slot = PriceSlot(start=now - timedelta(hours=2), end=now - timedelta(hours=1), price=0.1)
    ctrl = _controller(_dynamic_pricing_schedule=_schedule([slot]))
    assert _mgr(ctrl).is_in_dynamic_pricing_slot() is False


# ----------------------------------------------------------------------
# evaluation-time guards (deterministic "already done today" branch)
# ----------------------------------------------------------------------

def test_evening_reeval_false_when_already_done_today():
    ctrl = _controller(_dp_evening_reevaluated_date=local_now().date())
    assert _mgr(ctrl)._is_evening_reevaluation_time() is False


def test_daily_dynamic_pricing_uses_persisted_remaining_sensor_when_cache_is_empty():
    """The 00:05 evaluation must not fall back to the legacy daily balance."""
    calls = []

    async def daily_decision():
        calls.append("daily")
        return {
            "should_charge": False,
            "avg_soc": 50.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
        }

    async def remaining_decision(*, now=None):
        calls.append("remaining")
        return {
            "should_charge": False,
            "avg_soc": 50.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
        }

    async def no_op(*_args, **_kwargs):
        return None

    ctrl = _controller(
        config_entry=SimpleNamespace(
            data={CONF_SOLAR_FORECAST_REMAINING_SENSOR: "sensor.remaining"},
            options={},
        ),
        solar_forecast_remaining_sensor=None,
        solar_forecast_sensor=None,
        _should_activate_grid_charging=daily_decision,
        _dp_eval_retry_count=0,
    )
    manager = _mgr(ctrl)
    manager._evaluate_remaining_grid_charging = remaining_decision
    manager._maybe_refresh_service_prices = no_op
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: []
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan(
        status="no_risk", reason="none"
    )
    manager._send_dynamic_pricing_notification = no_op
    diagnostic_builds = []

    def build_diagnostics(**kwargs):
        diagnostic_builds.append(kwargs)
        return None

    manager._build_chronological_plan = build_diagnostics

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )

    assert calls == ["remaining"]
    assert len(diagnostic_builds) == 1
    assert diagnostic_builds[0]["diagnostic_only"] is True
    assert diagnostic_builds[0]["slots"] == []


def test_daily_dynamic_pricing_plans_across_tomorrow_like_a_re_plan():
    """2026-11-17: a fixed-tariff template holds tomorrow's prices at 00:05.
    The 00:05 run planned to midnight; the first re-plan, extended to tomorrow,
    dropped the 07:00 slot six minutes into its charge. Both runs must plan on
    the same horizon, and the day's solar reference keeps today's sun only."""
    planning_end = datetime(2026, 11, 19, 0, 0)
    horizons = []
    captured = []

    async def remaining_decision(*, now=None, horizon_end=None):
        horizons.append(horizon_end)
        return {
            "should_charge": False,
            "avg_soc": 50.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
            # Balance: today's 5.48 kWh plus tomorrow's 9.14 kWh.
            "solar_forecast_kwh": 14.62,
            "remaining_solar_kwh": 5.48,
        }

    async def no_op(*_args, **_kwargs):
        return None

    ctrl = _controller(
        config_entry=SimpleNamespace(
            data={CONF_SOLAR_FORECAST_REMAINING_SENSOR: "sensor.remaining"},
            options={},
        ),
        solar_forecast_remaining_sensor=None,
        solar_forecast_sensor=None,
        _dp_eval_retry_count=0,
        _consumption_tracker=SimpleNamespace(
            capture_daily_solar_forecast=captured.append
        ),
    )
    manager = _mgr(ctrl)
    manager._now = lambda: datetime(2026, 11, 17, 0, 5)
    manager._read_remaining_solar_reading = lambda _now: 5.48

    def extended(_now):
        manager.planning_horizon_reason = "extended"
        return planning_end

    manager._extended_planning_end = extended
    manager._evaluate_remaining_grid_charging = remaining_decision
    manager._maybe_refresh_service_prices = no_op
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: []
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan(
        status="no_risk", reason="none"
    )
    manager._send_dynamic_pricing_notification = no_op
    manager._build_chronological_plan = lambda **_kwargs: None

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )

    assert horizons == [planning_end]
    assert ctrl._dp_planning_end == planning_end
    assert ctrl._last_decision_data["planning_horizon_reason"] == "extended"
    assert captured == [5.48]


def test_dynamic_pricing_builds_diagnostics_when_balance_needs_no_charge():
    async def no_charge_decision():
        return {
            "should_charge": False,
            "avg_soc": 80.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
        }

    async def no_op(*_args, **_kwargs):
        return None

    start = local_now() + timedelta(hours=1)
    slots = [PriceSlot(start=start, end=start + timedelta(hours=1), price=0.1)]
    ctrl = _controller(
        config_entry=SimpleNamespace(data={}, options={}),
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        max_contracted_power=7000,
        max_charge_capacity=1200,
        _should_activate_grid_charging=no_charge_decision,
        _dp_eval_retry_count=0,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = no_op
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: slots
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan(
        status="no_risk", reason="none"
    )
    manager._send_dynamic_pricing_notification = no_op
    diagnostic_builds = []

    def build_diagnostics(**kwargs):
        diagnostic_builds.append(kwargs)
        kwargs["decision_data"]["chronological_planning_active"] = False
        return None

    manager._build_chronological_plan = build_diagnostics

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )

    # The plan decides first (the balance cannot veto it); booking nothing,
    # the evaluation falls back to the diagnostic projection.
    assert [b.get("diagnostic_only", False) for b in diagnostic_builds] == [False, True]
    assert diagnostic_builds[-1]["slots"] == slots


# ----------------------------------------------------------------------
# Daily average price (#569)
# ----------------------------------------------------------------------

def _daily_average_manager(now, raw_slots):
    """A manager on a no-deficit day whose price feed holds ``raw_slots``."""
    async def no_charge_decision():
        return {
            "should_charge": False,
            "avg_soc": 80.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
        }

    async def no_op(*_args, **_kwargs):
        return None

    ctrl = _controller(
        config_entry=SimpleNamespace(data={}, options={}),
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        max_contracted_power=7000,
        max_charge_capacity=1200,
        _should_activate_grid_charging=no_charge_decision,
        _dp_eval_retry_count=0,
    )
    manager = _mgr(ctrl)
    manager._now = lambda: now
    manager._raw_price_slots = lambda **_kwargs: (list(raw_slots), "no_slots")
    manager._maybe_refresh_service_prices = no_op
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan(
        status="no_risk", reason="none"
    )
    manager._send_dynamic_pricing_notification = no_op
    manager._build_chronological_plan = lambda **_kwargs: None
    return manager


def _evaluated_daily_average(now, raw_slots):
    manager = _daily_average_manager(now, raw_slots)
    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )
    return manager._controller._dp_daily_avg_price


def _hourly(start, prices):
    return [
        PriceSlot(
            start + timedelta(hours=index),
            start + timedelta(hours=index + 1),
            price,
        )
        for index, price in enumerate(prices)
    ]


def test_daily_average_price_is_the_same_at_any_hour_of_the_day():
    day = datetime(2026, 9, 21)
    # Today 0.00..0.23 (mean 0.115), then an expensive tomorrow.
    feed = _hourly(day, [hour / 100 for hour in range(24)] + [1.0] * 24)

    at_midnight = _evaluated_daily_average(day.replace(minute=5), feed)
    at_evening = _evaluated_daily_average(day.replace(hour=18), feed)

    assert at_midnight == pytest.approx(0.115)
    assert at_evening == pytest.approx(0.115)


def test_daily_average_price_weights_slots_by_their_duration():
    day = datetime(2026, 9, 21)
    feed = [
        PriceSlot(day, day + timedelta(hours=12), 0.10),
        *(
            PriceSlot(
                day + timedelta(hours=12, minutes=15 * index),
                day + timedelta(hours=12, minutes=15 * (index + 1)),
                0.30,
            )
            for index in range(48)
        ),
    ]

    assert _evaluated_daily_average(day.replace(hour=13), feed) == pytest.approx(0.20)


def test_daily_average_price_of_a_future_only_feed_keeps_the_remaining_slots():
    """A feed that dropped the elapsed hours cannot give a whole-day figure."""
    day = datetime(2026, 9, 21)
    now = day.replace(hour=18)
    feed = _hourly(now, [0.30] * 6 + [0.10] * 6)
    manager = _daily_average_manager(now, feed)
    remaining = manager._parse_price_data(horizon_end=manager.energy_horizon_end(now))
    expected = sum(slot.price for slot in remaining) / len(remaining)

    assert _evaluated_daily_average(now, feed) == pytest.approx(expected)
    assert expected != pytest.approx(0.30)


# ----------------------------------------------------------------------
# _is_dp_soc_drop_reeval (SOC-drop upward re-eval, #411)
# ----------------------------------------------------------------------

def _coord(soc):
    """Coordinator stand-in exposing only ``data['battery_soc']``."""
    return SimpleNamespace(data={"battery_soc": soc})


def test_soc_drop_reeval_false_when_no_reference():
    # Before the 00:05 eval sets a reference, the trigger never fires.
    ctrl = _controller(_dp_last_eval_soc=None, coordinators=[_coord(20)])
    assert _mgr(ctrl)._is_dp_soc_drop_reeval() is False


def test_soc_drop_reeval_true_on_large_drop():
    # Reporter's case: eval'd at 60%, woke to 24% → 36% drop ≥ 30% threshold.
    ctrl = _controller(_dp_last_eval_soc=60.0, coordinators=[_coord(24)])
    assert _mgr(ctrl)._is_dp_soc_drop_reeval() is True


def test_soc_drop_reeval_false_below_threshold():
    # 60 → 40 is a 20% drop, under the 30% threshold.
    ctrl = _controller(_dp_last_eval_soc=60.0, coordinators=[_coord(40)])
    assert _mgr(ctrl)._is_dp_soc_drop_reeval() is False


def test_soc_drop_reeval_false_on_soc_rise():
    # Directional: a rise (charged up) never triggers an upward re-plan.
    ctrl = _controller(_dp_last_eval_soc=30.0, coordinators=[_coord(70)])
    assert _mgr(ctrl)._is_dp_soc_drop_reeval() is False


def test_soc_drop_reeval_false_when_no_coordinator_data():
    ctrl = _controller(_dp_last_eval_soc=60.0, coordinators=[SimpleNamespace(data=None)])
    assert _mgr(ctrl)._is_dp_soc_drop_reeval() is False


# ----------------------------------------------------------------------
# _apply_excluded_demand_claim (today-only solar reservation, #341)
# ----------------------------------------------------------------------

def _quarters(start, count):
    return [
        (start + timedelta(minutes=15 * i), start + timedelta(minutes=15 * (i + 1)))
        for i in range(count)
    ]


_TODAY_END = datetime(2026, 8, 29, 0, 0)


def test_excluded_claim_scales_today_intervals_proportionally():
    boundaries = _quarters(datetime(2026, 8, 28, 12, 0), 4)
    solar, applied = _apply_excluded_demand_claim(
        boundaries, [1.0, 2.0, 1.0, 0.0], 2.0, _TODAY_END
    )

    assert applied == pytest.approx(2.0)
    assert sum(solar) == pytest.approx(2.0)
    assert solar == pytest.approx([0.5, 1.0, 0.5, 0.0])


def test_excluded_claim_is_capped_at_todays_solar():
    boundaries = _quarters(datetime(2026, 8, 28, 12, 0), 2)
    solar, applied = _apply_excluded_demand_claim(
        boundaries, [1.0, 1.0], 10.0, _TODAY_END
    )

    assert applied == pytest.approx(2.0)
    assert sum(solar) == pytest.approx(0.0)


def test_excluded_claim_never_touches_tomorrows_forecast():
    # A cross-midnight projection also carries tomorrow's forecast. The sensor
    # reports demand remaining *today*, so those intervals must stay intact.
    boundaries = _quarters(datetime(2026, 8, 28, 23, 30), 4)
    solar, applied = _apply_excluded_demand_claim(
        boundaries, [1.0, 1.0, 5.0, 5.0], 4.0, _TODAY_END
    )

    assert applied == pytest.approx(2.0)
    assert solar[:2] == pytest.approx([0.0, 0.0])
    assert solar[2:] == pytest.approx([5.0, 5.0])


def test_excluded_claim_without_solar_today_changes_nothing():
    boundaries = _quarters(datetime(2026, 8, 28, 23, 30), 4)
    intervals = [0.0, 0.0, 5.0, 5.0]
    solar, applied = _apply_excluded_demand_claim(
        boundaries, intervals, 4.0, _TODAY_END
    )

    assert applied == 0.0
    assert solar == intervals


def test_excluded_claim_of_zero_returns_the_intervals_untouched():
    boundaries = _quarters(datetime(2026, 8, 28, 12, 0), 2)
    intervals = [1.0, 2.0]
    solar, applied = _apply_excluded_demand_claim(
        boundaries, intervals, 0.0, _TODAY_END
    )

    assert applied == 0.0
    assert solar is intervals


# ----------------------------------------------------------------------
# _is_excluded_demand_reeval (excluded-device solar claim, #341)
# ----------------------------------------------------------------------

def _claim_ctrl(reference, current, **overrides):
    """Controller stub for the claim-driven re-evaluation predicate."""
    loads = SimpleNamespace(claimable_solar_demand_kwh=lambda: current)
    base = dict(
        _dp_last_eval_excluded_claim_kwh=reference,
        _external_loads=loads,
        _last_decision_data={},
        _dp_excluded_demand_reeval_at=None,
        _dp_excluded_demand_reeval_step=0,
    )
    base.update(overrides)
    return _controller(**base)


def _claim_mgr(ctrl, remaining_solar=12.0):
    """Manager whose live remaining-solar read is stubbed out."""
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: remaining_solar
    manager._read_remaining_solar_input = lambda **_kw: SimpleNamespace(
        remaining_kwh=remaining_solar
    )
    return manager


_CLAIM_NOW = datetime(2026, 8, 28, 12, 0)


def test_excluded_demand_reeval_false_before_first_evaluation():
    ctrl = _claim_ctrl(None, 7.0)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_true_when_a_session_starts():
    # Nothing claimed at 00:05, 7 kWh claimed once the car is plugged in.
    ctrl = _claim_ctrl(0.0, 7.0)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is True


def test_excluded_demand_reeval_true_when_a_session_ends():
    # Bidirectional: the released solar must go back to the battery plan.
    ctrl = _claim_ctrl(7.0, 0.0)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is True


def test_excluded_demand_reeval_false_below_threshold():
    ctrl = _claim_ctrl(7.0, 5.5)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_false_when_sensor_unavailable():
    ctrl = _claim_ctrl(7.0, None)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_false_without_external_loads():
    ctrl = _claim_ctrl(0.0, 7.0, _external_loads=None)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_respects_cooldown():
    ctrl = _claim_ctrl(
        0.0, 7.0,
        _dp_excluded_demand_reeval_at=_CLAIM_NOW - timedelta(minutes=5),
    )
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is False

    ctrl._dp_excluded_demand_reeval_at = _CLAIM_NOW - timedelta(minutes=20)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is True


def test_excluded_demand_reeval_growth_waits_its_step():
    # The second growth in a row waits 30 minutes, not 15; nothing is capped.
    ctrl = _claim_ctrl(
        0.0, 7.0,
        _dp_excluded_demand_reeval_step=1,
        _dp_excluded_demand_reeval_at=_CLAIM_NOW - timedelta(minutes=20),
    )
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is False

    ctrl._dp_excluded_demand_reeval_at = _CLAIM_NOW - timedelta(minutes=30)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is True


def test_the_wait_grows_with_each_re_plan_in_a_row_and_starts_over_after_a_calm_hour():
    last = _CLAIM_NOW
    assert pricing_engine._reeval_ready(None, 2, last) is True
    assert [pricing_engine._reeval_wait(step) for step in range(4)] == [
        timedelta(minutes=m) for m in (15, 30, 60, 60)
    ]
    assert pricing_engine._reeval_next_step(None, 0, last) == 0
    # Fired as soon as its wait ended: one step more, up to the last.
    assert pricing_engine._reeval_next_step(last, 0, last + timedelta(minutes=15)) == 1
    assert pricing_engine._reeval_next_step(last, 1, last + timedelta(minutes=30)) == 2
    assert pricing_engine._reeval_next_step(last, 2, last + timedelta(minutes=60)) == 2
    # The calm hour counts from the wait's end, or the hourly step reset itself.
    assert pricing_engine._reeval_next_step(last, 2, last + timedelta(minutes=119)) == 2
    assert pricing_engine._reeval_next_step(last, 2, last + timedelta(minutes=120)) == 0
    assert pricing_engine._reeval_next_step(last, 0, last + timedelta(minutes=75)) == 0


def test_excluded_demand_reeval_false_without_remaining_solar():
    # After sundown there is nothing left to reserve or release. The guard reads
    # the live remaining forecast, not the stored full-day figure.
    ctrl = _claim_ctrl(0.0, 7.0)
    manager = _claim_mgr(ctrl, remaining_solar=0.0)
    assert manager._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_compares_raw_readings():
    # The stored reference is the raw reading, so a device asking for more than
    # the forecast can deliver does not re-trigger on every cycle.
    ctrl = _claim_ctrl(20.0, 20.0)
    manager = _claim_mgr(ctrl, remaining_solar=5.0)
    assert manager._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_ignores_moves_above_remaining_solar():
    # An overnight session draining from 39.14 to 29.82 kWh against 7.73 kWh of
    # sun: the plan claims 7.73 either way, so the move must not spend a run.
    ctrl = _claim_ctrl(39.14, 29.82)
    manager = _claim_mgr(ctrl, remaining_solar=7.73)
    assert manager._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_fires_when_move_crosses_remaining_solar():
    # From above the forecast to 2 kWh below it changes what the plan claims.
    ctrl = _claim_ctrl(39.14, 5.5)
    manager = _claim_mgr(ctrl, remaining_solar=7.73)
    assert manager._is_excluded_demand_reeval(_CLAIM_NOW) is True


_LONG_WAIT = dict(
    _dp_excluded_demand_reeval_step=2,
    _dp_excluded_demand_reeval_at=_CLAIM_NOW - timedelta(minutes=20),
)


def test_excluded_demand_reeval_session_end_waits_only_the_first_step():
    # Car full while growths wait an hour: the stale claim would keep the
    # battery off the sun, so the release re-plans after 15 minutes.
    ctrl = _claim_ctrl(7.53, 0.0, **_LONG_WAIT)
    assert _claim_mgr(ctrl, remaining_solar=6.61)._is_excluded_demand_reeval(_CLAIM_NOW) is True


def test_excluded_demand_reeval_release_with_residual_waits_only_the_first_step():
    # evcc can keep a small remainder after the car stops at its own limit.
    ctrl = _claim_ctrl(7.53, 0.3, **_LONG_WAIT)
    assert _claim_mgr(ctrl, remaining_solar=6.61)._is_excluded_demand_reeval(_CLAIM_NOW) is True


def test_excluded_demand_reeval_increase_waits_the_long_step():
    ctrl = _claim_ctrl(0.0, 5.0, **_LONG_WAIT)
    assert _claim_mgr(ctrl, remaining_solar=6.61)._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_reeval_release_still_waits_the_first_step():
    ctrl = _claim_ctrl(
        7.53, 0.0,
        _dp_excluded_demand_reeval_step=2,
        _dp_excluded_demand_reeval_at=_CLAIM_NOW - timedelta(minutes=5),
    )
    assert _claim_mgr(ctrl, remaining_solar=6.61)._is_excluded_demand_reeval(_CLAIM_NOW) is False


def test_excluded_demand_trigger_moves_reference_before_rebuilding(monkeypatch):
    # A release waits only the first step, so a rebuild that fails before it
    # refreshes the reference must not leave the same move armed.
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return _CLAIM_NOW

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)
    ctrl = _claim_ctrl(
        7.53, 0.0,
        _dp_excluded_demand_reeval_step=2,
        _dynamic_pricing_evaluated_date=_CLAIM_NOW.date(),
        _dp_eval_retry_count=0,
        _dp_config_dirty=False,
    )
    manager = _claim_mgr(ctrl, remaining_solar=6.61)

    async def noop(*_args, **_kwargs):
        return None

    async def failing_rebuild(**_kwargs):
        raise RuntimeError("rebuild failed")

    manager._maybe_refresh_service_prices = noop
    manager._check_dp_pre_slot_reevaluation = noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._evaluate_dynamic_pricing = failing_rebuild

    with pytest.raises(RuntimeError):
        asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert ctrl._dp_last_eval_excluded_claim_kwh == 0.0
    assert manager._is_excluded_demand_reeval(_CLAIM_NOW + timedelta(minutes=20)) is False
    # A release books its time and leaves the growths' wait as it was.
    assert (ctrl._dp_excluded_demand_reeval_at, ctrl._dp_excluded_demand_reeval_step) == (_CLAIM_NOW, 2)


def test_excluded_demand_growth_lengthens_the_next_wait(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return _CLAIM_NOW

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)
    ctrl = _claim_ctrl(
        0.0, 7.0,
        _dp_excluded_demand_reeval_at=_CLAIM_NOW - timedelta(minutes=15),
        _dynamic_pricing_evaluated_date=_CLAIM_NOW.date(),
        _dp_eval_retry_count=0,
        _dp_config_dirty=False,
    )
    manager = _claim_mgr(ctrl)

    async def noop(*_args, **_kwargs):
        return None

    async def stop(**_kwargs):
        raise RuntimeError("stop after the trigger")

    manager._maybe_refresh_service_prices = noop
    manager._check_dp_pre_slot_reevaluation = noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._evaluate_dynamic_pricing = stop

    with pytest.raises(RuntimeError, match="stop after the trigger"):
        asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert (ctrl._dp_excluded_demand_reeval_at, ctrl._dp_excluded_demand_reeval_step) == (_CLAIM_NOW, 1)


# ----------------------------------------------------------------------
# _is_solar_forecast_reeval (provider revises the remaining forecast)
# ----------------------------------------------------------------------

def _forecast_ctrl(reference, produced_reference=0.0, **overrides):
    """Controller stub for the forecast-driven re-evaluation predicate."""
    base = dict(
        _dp_last_eval_solar_remaining_kwh=reference,
        _dp_last_eval_solar_produced_kwh=produced_reference,
        _daily_solar_energy_kwh=0.0,
        _daily_solar_energy_date=_CLAIM_NOW.date(),
        # The accumulator only advances when something feeds it; the projection
        # is silent without a configured source.
        solar_production_sensor="sensor.pv_production",
        coordinators=[],
        _last_decision_data={},
        _dp_solar_forecast_reeval_at=None,
    )
    base.update(overrides)
    return _controller(**base)


def _forecast_mgr(ctrl, current, produced=None):
    """Manager whose live forecast/production reads are stubbed out."""
    manager = _mgr(ctrl)
    manager._read_remaining_solar_reading = lambda _now: current
    if produced is not None:
        ctrl._daily_solar_energy_kwh = produced
    return manager


def test_solar_forecast_reeval_false_before_first_evaluation():
    ctrl = _forecast_ctrl(None)
    assert _forecast_mgr(ctrl, 4.0)._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_ignores_the_ordinary_decline():
    # 13.1 kWh left at 00:05, 9 kWh harvested since: 4.1 kWh left is exactly
    # what the same forecast projected. The sun shining is not a revision.
    ctrl = _forecast_ctrl(13.1)
    manager = _forecast_mgr(ctrl, 4.1, produced=9.0)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_ignores_a_full_day_that_ends_at_zero():
    # Sunset on an accurate forecast: everything predicted was produced.
    ctrl = _forecast_ctrl(13.1)
    manager = _forecast_mgr(ctrl, 0.0, produced=13.1)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_true_when_the_day_turns_out_cloudy():
    # Planned on 13.1 kWh, only 1.8 harvested, provider now says 4.1: the plan
    # projected 11.3 still to come, so 7.2 kWh went missing.
    ctrl = _forecast_ctrl(13.1)
    manager = _forecast_mgr(ctrl, 4.1, produced=1.8)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is True


def test_solar_forecast_reeval_true_when_the_day_clears_up():
    ctrl = _forecast_ctrl(4.1)
    manager = _forecast_mgr(ctrl, 13.1, produced=1.0)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is True


def test_solar_forecast_reeval_false_below_threshold():
    ctrl = _forecast_ctrl(6.0)
    manager = _forecast_mgr(ctrl, 5.0, produced=0.0)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_false_when_the_sensor_is_unavailable():
    # An unavailable read is None, not a collapse to zero.
    ctrl = _forecast_ctrl(13.1)
    manager = _forecast_mgr(ctrl, None, produced=1.8)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_false_without_a_production_source():
    # No solar sensor and no battery PV: the accumulator is rolled over at
    # midnight anyway, so its date proves nothing and it stays at 0.0 all day.
    # Comparing against it would read the ordinary decline as a revision.
    ctrl = _forecast_ctrl(13.1, solar_production_sensor=None)
    manager = _forecast_mgr(ctrl, 4.1)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_false_without_todays_production():
    # No same-day accumulator means no projection to compare against.
    ctrl = _forecast_ctrl(13.1, _daily_solar_energy_date=None)
    manager = _forecast_mgr(ctrl, 4.1)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def test_solar_forecast_reeval_false_late_in_the_evening():
    # The 00:05 evaluation is close enough; don't clash with it.
    ctrl = _forecast_ctrl(13.1, _daily_solar_energy_date=datetime(2026, 8, 28, 23, 10).date())
    manager = _forecast_mgr(ctrl, 0.0, produced=1.8)
    assert manager._is_solar_forecast_reeval(datetime(2026, 8, 28, 23, 10)) is False


@pytest.mark.parametrize(
    ("minute", "second", "expected"),
    [(0, 17, False), (4, 59, False), (5, 2, False), (6, 0, True)],
)
def test_solar_forecast_reeval_leaves_the_new_day_to_the_00_05_evaluation(
    minute, second, expected
):
    # The sensor rolls to the new day's total at midnight while the reference
    # still holds last evening's 0 kWh. That is a new day, not a revision.
    now = datetime(2026, 8, 29, 0, minute, second)
    ctrl = _forecast_ctrl(0.0, _daily_solar_energy_date=now.date())
    manager = _forecast_mgr(ctrl, 13.2, produced=0.0)
    assert manager._is_solar_forecast_reeval(now) is expected


def test_solar_forecast_reeval_respects_cooldown():
    ctrl = _forecast_ctrl(
        13.1,
        _dp_solar_forecast_reeval_at=_CLAIM_NOW - timedelta(minutes=10),
    )
    manager = _forecast_mgr(ctrl, 4.1, produced=1.8)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False

    ctrl._dp_solar_forecast_reeval_at = _CLAIM_NOW - timedelta(minutes=45)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is True


def _hourly_periods(day, hours):
    """Dated forecast periods: {hour: kWh} on ``day`` (UTC)."""
    return tuple(
        SolarForecastPeriod(
            datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo("UTC")),
            datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo("UTC")) + timedelta(hours=1),
            kwh,
        )
        for hour, kwh in hours.items()
    )


def _period_mgr(reference, current, **overrides):
    """Manager whose plan read ``reference`` and whose sensor now holds ``current``."""
    ctrl = _forecast_ctrl(13.1, _dp_last_eval_solar_periods=reference, **overrides)
    manager = _forecast_mgr(ctrl, 4.1, produced=1.8)  # the scalar rule alone would re-plan
    manager._read_remaining_solar_input = lambda **_kwargs: SimpleNamespace(periods=current)
    return manager


_PERIOD_NOW = _CLAIM_NOW.replace(hour=7, minute=0, tzinfo=ZoneInfo("UTC"))
_TODAY = {10: 3.0, 11: 4.0, 12: 4.0, 13: 2.0}


def test_solar_forecast_reeval_ignores_production_when_the_periods_did_not_change():
    # Dated periods are compared with themselves: panels delivering less than
    # forecast are not a revision, whatever the production-carried rule says.
    periods = _hourly_periods(_PERIOD_NOW, _TODAY)
    manager = _period_mgr(periods, _hourly_periods(_PERIOD_NOW, _TODAY))
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is False


def test_solar_forecast_reeval_true_on_a_small_revision_of_today():
    # 2026-12-04: a 07:00 fetch took 0.16 kWh off the day with an hour of cheap
    # prices left; under the 1.5 kWh rule nothing re-planned until they were over.
    manager = _period_mgr(
        _hourly_periods(_PERIOD_NOW, _TODAY),
        _hourly_periods(_PERIOD_NOW, {**_TODAY, 11: 3.84}),
    )
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is True


def test_solar_forecast_reeval_true_when_only_tomorrow_is_revised():
    tomorrow = _PERIOD_NOW + timedelta(days=1)
    today = _hourly_periods(_PERIOD_NOW, _TODAY)
    manager = _period_mgr(
        today + _hourly_periods(tomorrow, {11: 5.0}),
        today + _hourly_periods(tomorrow, {11: 3.0}),
    )
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is True


def test_solar_forecast_reeval_ignores_period_noise_and_hours_gone_by():
    # A recomputed total 1 Wh off is noise, and an hour already over (the
    # provider's estimate of what was produced) is not part of the plan.
    manager = _period_mgr(
        _hourly_periods(_PERIOD_NOW, {5: 1.0, **_TODAY}),
        _hourly_periods(_PERIOD_NOW, {5: 0.2, **_TODAY, 11: 4.001}),
    )
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is False


def test_solar_forecast_period_revision_respects_cooldown():
    manager = _period_mgr(
        _hourly_periods(_PERIOD_NOW, _TODAY),
        _hourly_periods(_PERIOD_NOW, {**_TODAY, 11: 3.0}),
        _dp_solar_forecast_reeval_at=_PERIOD_NOW - timedelta(minutes=10),
    )
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is False
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW + timedelta(minutes=25)) is True


def test_solar_forecast_period_trigger_on_a_real_sensor_read():
    # Nothing stubbed between the sensor and the trigger: the plan's read arms
    # it, a revision fires it, and the re-plan's read disarms it again.
    def state(noon_kwh):
        return SimpleNamespace(
            state="13.0",
            attributes={
                "unit_of_measurement": "kWh",
                "periods": [
                    {"start": p.start.isoformat(), "end": p.end.isoformat(), "energy_kwh": p.energy_kwh}
                    for p in _hourly_periods(_PERIOD_NOW, {**_TODAY, 12: noon_kwh})
                ],
            },
        )

    sensor = {"sensor.remaining": state(4.0)}
    ctrl = _forecast_ctrl(
        None, produced_reference=None, _dp_last_eval_solar_periods=None,
        solar_forecast_remaining_sensor="sensor.remaining", config_entry=None,
    )
    manager = _mgr(ctrl)
    manager._hass = SimpleNamespace(
        states=SimpleNamespace(get=sensor.get), config=SimpleNamespace(time_zone="UTC")
    )

    def plan():
        periods = manager._read_remaining_solar_input(now=_PERIOD_NOW).periods
        ctrl._last_decision_data = {"solar_forecast_periods": periods}
        manager._refresh_solar_forecast_reference(_PERIOD_NOW)

    plan()
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is False
    sensor["sensor.remaining"] = state(3.5)
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is True
    plan()
    assert manager._is_solar_forecast_reeval(_PERIOD_NOW) is False


def test_refresh_solar_forecast_reference_stores_the_periods():
    periods = _hourly_periods(_PERIOD_NOW, _TODAY)
    ctrl = _forecast_ctrl(
        None, produced_reference=None, _dp_last_eval_solar_periods=None,
        solar_forecast_periods=periods,
    )
    manager = _forecast_mgr(ctrl, None)
    manager._refresh_solar_forecast_reference(_PERIOD_NOW)
    assert ctrl._dp_last_eval_solar_periods == periods
    # A read without periods keeps them, like the scalar pair.
    ctrl.solar_forecast_periods = ()
    manager._refresh_solar_forecast_reference(_PERIOD_NOW)
    assert ctrl._dp_last_eval_solar_periods == periods


def test_refresh_solar_forecast_reference_stores_both_halves():
    ctrl = _forecast_ctrl(None, produced_reference=None)
    _forecast_mgr(ctrl, 4.1, produced=1.8)._refresh_solar_forecast_reference(_CLAIM_NOW)
    assert ctrl._dp_last_eval_solar_remaining_kwh == 4.1
    assert ctrl._dp_last_eval_solar_produced_kwh == 1.8


def test_refresh_solar_forecast_reference_keeps_the_old_pair_on_unavailable():
    # A blip must not store a phantom zero the recovery would read as a jump.
    ctrl = _forecast_ctrl(13.1, produced_reference=1.0)
    _forecast_mgr(ctrl, None, produced=1.8)._refresh_solar_forecast_reference(_CLAIM_NOW)
    assert ctrl._dp_last_eval_solar_remaining_kwh == 13.1
    assert ctrl._dp_last_eval_solar_produced_kwh == 1.0


def test_refresh_solar_forecast_reference_disarms_the_trigger():
    ctrl = _forecast_ctrl(13.1)
    manager = _forecast_mgr(ctrl, 4.1, produced=1.8)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is True
    manager._refresh_solar_forecast_reference(_CLAIM_NOW)
    assert manager._is_solar_forecast_reeval(_CLAIM_NOW) is False


def _balance_ctrl(**overrides):
    """Controller stub carrying only the balance knobs the fingerprint reads."""
    base = dict(
        _predictive_safety_margin_pct=0.0,
        _predictive_min_soc_floor=20.0,
        _predictive_min_soc_floor_enabled=True,
        coordinators=[SimpleNamespace(device_key="b1", min_soc=12, max_soc=95)],
        last_evaluation_soc=42.0,
        _dp_config_dirty=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _fingerprint(ctrl):
    return ChargeDischargeController.predictive_balance_fingerprint(ctrl)


def test_balance_fingerprint_moves_with_a_per_battery_soc_limit():
    ctrl = _balance_ctrl()
    before = _fingerprint(ctrl)
    ctrl.coordinators[0].max_soc = 80
    assert _fingerprint(ctrl) != before


def test_balance_fingerprint_moves_with_the_predictive_knobs():
    for field, value in (
        ("_predictive_safety_margin_pct", 15.0),
        ("_predictive_min_soc_floor", 35.0),
        ("_predictive_min_soc_floor_enabled", False),
    ):
        ctrl = _balance_ctrl()
        before = _fingerprint(ctrl)
        setattr(ctrl, field, value)
        assert _fingerprint(ctrl) != before, field


@pytest.mark.parametrize(
    ("field", "before", "after"),
    [
        # Which slots the plan buys, not only how much: each used to leave the
        # old slots booked until the next scheduled evaluation.
        ("max_price_threshold", None, 0.30),
        ("max_price_threshold", 0.30, 0.25),
        ("min_arbitrage_margin", None, 0.05),
        ("min_arbitrage_margin", 0.05, 0.08),
        ("round_trip_efficiency", 0.85, 0.80),
        ("negative_injection_threshold", 0.0, -0.05),
        ("predischarge_reserve_soc", 20.0, 30.0),
        # A moved or switched-off weekly run must not keep its slots.
        ("weekly_full_charge_enabled", True, False),
        ("weekly_full_charge_day", "sat", "sun"),
    ],
)
def test_balance_fingerprint_moves_with_the_slot_and_weekly_knobs(field, before, after):
    ctrl = _balance_ctrl(**{field: before})
    fingerprint = _fingerprint(ctrl)
    setattr(ctrl, field, after)
    assert _fingerprint(ctrl) != fingerprint


def test_balance_fingerprint_ignores_settings_read_live():
    # Read every cycle, so a change needs no re-plan.
    ctrl = _balance_ctrl(surplus_hold_min_saving=0.02)
    before = _fingerprint(ctrl)
    ctrl.surplus_hold_min_saving = 0.03
    assert _fingerprint(ctrl) == before


def test_balance_fingerprint_ignores_unrelated_battery_state():
    # Shadow selects, manual force mode and capability detection all persist
    # through the same config entry; none of them may re-plan the day.
    ctrl = _balance_ctrl()
    before = _fingerprint(ctrl)
    ctrl.coordinators[0].manual_force_mode = "Charge"
    ctrl.coordinators[0].data = {"battery_total_energy": 5.12}
    assert _fingerprint(ctrl) == before


def test_invalidate_predictive_plan_arms_both_modes():
    ctrl = _balance_ctrl()
    ChargeDischargeController.invalidate_predictive_plan(ctrl, "test")
    # Time slot: the next cycle inside a window is an initial evaluation.
    assert ctrl.last_evaluation_soc is None
    # Dynamic pricing: consumed by the handler on its next cycle.
    assert ctrl._dp_config_dirty is True


def test_dynamic_pricing_rebuilds_once_on_a_dirty_configuration():
    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _controller(
        _dynamic_pricing_evaluated_date=local_now().date(),
        _dp_config_dirty=True,
        predictive_charging_overridden=False,
        _current_price_slot_active=False,
        grid_charging_active=False,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._check_dp_pre_slot_reevaluation = _async_noop
    manager._refresh_surplus_hold_plan = _async_noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._evaluate_dynamic_pricing = _evaluate

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert calls == [
        {
            "horizon": DynamicPricingEvaluationHorizon.REMAINING,
            "extended_horizon": True,
        }
    ]
    assert ctrl._dp_config_dirty is False

    # The flag is consumed, so the next cycle does not rebuild again.
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert len(calls) == 1


def test_a_configuration_change_re_plans_once_the_settings_stand_still():
    # A manual threshold switch writes twice (the switch, then its starting
    # value) and a slider writes as it moves; each write used to run its own
    # full evaluation. The flag now waits CONFIG_REPLAN_SETTLE_S.
    from time import monotonic

    from custom_components.omnibattery.pricing.engine import CONFIG_REPLAN_SETTLE_S

    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _controller(
        _dynamic_pricing_evaluated_date=local_now().date(),
        _dp_config_dirty=True,
        _dp_config_dirty_at=monotonic(),
        predictive_charging_overridden=False,
        _current_price_slot_active=False,
        grid_charging_active=False,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._check_dp_pre_slot_reevaluation = _async_noop
    manager._refresh_surplus_hold_plan = _async_noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._evaluate_dynamic_pricing = _evaluate

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert calls == []
    assert ctrl._dp_config_dirty is True

    ctrl._dp_config_dirty_at = monotonic() - CONFIG_REPLAN_SETTLE_S - 0.1
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert len(calls) == 1
    assert ctrl._dp_config_dirty is False


def test_invalidate_predictive_plan_stamps_the_change():
    from time import monotonic

    ctrl = _balance_ctrl()
    before = monotonic()
    ChargeDischargeController.invalidate_predictive_plan(ctrl, "test")
    assert before <= ctrl._dp_config_dirty_at <= monotonic()


async def _async_noop(*_args, **_kwargs):
    return None


# ----------------------------------------------------------------------
# _is_price_publication_reeval / Phase 2.9 trigger (tomorrow's prices publish)
# ----------------------------------------------------------------------

def _publication_ctrl(**overrides):
    base = dict(
        _dynamic_pricing_evaluated_date=local_now().date(),
        _dp_price_publication_reeval_date=None,
        _current_price_slot_active=False,
        predictive_charging_overridden=False,
        grid_charging_active=False,
    )
    base.update(overrides)
    return _controller(**base)


def _publication_mgr(ctrl, evaluate=None):
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._check_dp_pre_slot_reevaluation = _async_noop
    manager._refresh_surplus_hold_plan = _async_noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    if evaluate is not None:
        manager._evaluate_dynamic_pricing = evaluate
    return manager


def test_price_publication_reeval_fires_once_per_day():
    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _publication_ctrl()
    manager = _publication_mgr(ctrl, _evaluate)
    manager._prices_reach_beyond_today = lambda _now: True

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert calls == [{"horizon": DynamicPricingEvaluationHorizon.REMAINING}]
    assert ctrl._dp_price_publication_reeval_date == local_now().date()

    # Same day, second cycle: the stored date disarms it even though tomorrow's
    # prices are still visible.
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert len(calls) == 1


def test_price_publication_reeval_waits_for_the_active_slot_to_end():
    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _publication_ctrl(_current_price_slot_active=True)
    manager = _publication_mgr(ctrl, _evaluate)
    manager._prices_reach_beyond_today = lambda _now: True

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert calls == []

    # The slot ends: the same new-price fact now re-evaluates.
    ctrl._current_price_slot_active = False
    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    assert calls == [{"horizon": DynamicPricingEvaluationHorizon.REMAINING}]


def test_first_cycle_after_midnight_resets_the_day_and_does_not_re_plan():
    """2026-11-17: a feed that always holds tomorrow made the publication
    trigger re-plan at 00:00, before the reset, which then saw today's date
    and never ran. The reset runs first, and the trigger waits for the day's
    own evaluation (00:05), which disarms it."""
    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)
        ctrl._dynamic_pricing_evaluated_date = local_now().date()

    yesterday = local_now().date() - timedelta(days=1)
    ctrl = _publication_ctrl(
        _dynamic_pricing_evaluated_date=yesterday,
        _dp_price_publication_reeval_date=yesterday,
        _dp_solar_forecast_reeval_at=_CLAIM_NOW,
        _dp_eval_retry_count=0,
    )
    manager = _publication_mgr(ctrl, _evaluate)
    manager._prices_reach_beyond_today = lambda _now: True
    for name in (
        "_reset_predictive_demand_runtime",
        "clear_curtailment_runtime",
        "_clear_surplus_hold",
        "_clear_plan_orders",
    ):
        setattr(manager, name, lambda *_args: None)

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert calls == []
    assert ctrl._dynamic_pricing_evaluated_date is None
    assert ctrl._dp_solar_forecast_reeval_at is None

    # Any trigger that re-plans in the first cycle still finds the day reset.
    ctrl._dynamic_pricing_evaluated_date = yesterday
    ctrl._dp_solar_forecast_reeval_at = _CLAIM_NOW
    manager._is_dp_soc_drop_reeval = lambda: True

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert len(calls) == 1
    assert ctrl._dp_solar_forecast_reeval_at is None


def _new_day_reset_ctrl(projection_end):
    midnight = local_now().replace(hour=0, minute=0, second=0, microsecond=0)
    hold = PriceSlot(midnight, midnight + timedelta(hours=6, minutes=30), 0.40)
    export = PriceSlot(midnight + timedelta(hours=10), midnight + timedelta(hours=11), 0.05)
    room = object()
    ctrl = _publication_ctrl(
        _dynamic_pricing_evaluated_date=midnight.date() - timedelta(days=1),
        _dp_eval_retry_count=0,
        _dp_plan_holds=frozenset({hold}),
        _dp_plan_weekly_holds=frozenset({hold}),
        _dp_weekly_full_at=midnight - timedelta(hours=1),
        _dp_plan_exports=frozenset({export}),
        _dp_export_decision=None,
        _dp_plan_sales={export: 1.0},
        _dp_plan_solar_delay=True,
        _dp_plan_room=room,
        _dp_eval_projection=(
            None
            if projection_end is None
            else ((midnight + projection_end, -1.0),)
        ),
    )
    manager = _publication_mgr(ctrl)
    for name in (
        "_reset_predictive_demand_runtime",
        "clear_curtailment_runtime",
        "_clear_surplus_hold",
    ):
        setattr(manager, name, lambda *_args: None)
    return ctrl, manager, hold, export, room


def test_new_day_reset_keeps_the_orders_of_a_plan_that_reaches_past_midnight():
    """2026-11-19: the evening plan held the battery until 06:30. The reset at
    00:00 dropped its holds and the 00:05 evaluation brought them back, so the
    battery was left to the modules for five minutes and discharged in the
    night's cheapest quarter."""
    ctrl, manager, hold, export, room = _new_day_reset_ctrl(timedelta(hours=24))

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert ctrl._dynamic_pricing_evaluated_date is None  # the day was reset
    assert ctrl._dp_plan_holds == frozenset({hold})
    assert ctrl._dp_plan_weekly_holds == frozenset({hold})
    assert ctrl._dp_plan_exports == frozenset({export})
    assert ctrl._dp_plan_sales == {export: 1.0}
    assert ctrl._dp_plan_solar_delay is True
    assert ctrl._dp_plan_room is room
    # The triggers' references are reset as before.
    assert ctrl._dp_weekly_full_at is None
    assert ctrl._dp_eval_projection is None


@pytest.mark.parametrize("projection_end", [timedelta(0), None])
def test_new_day_reset_drops_the_orders_of_a_plan_that_ended_at_midnight(projection_end):
    """A plan up to the last price of the day (or none) says nothing about
    the new day: the modules decide until the 00:05 evaluation, as before."""
    ctrl, manager, *_ = _new_day_reset_ctrl(projection_end)

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert ctrl._dynamic_pricing_evaluated_date is None
    assert ctrl._dp_plan_holds is None
    assert ctrl._dp_plan_weekly_holds is None
    assert ctrl._dp_weekly_full_at is None
    assert ctrl._dp_plan_exports is None
    assert ctrl._dp_plan_sales is None
    assert ctrl._dp_plan_solar_delay is False
    assert ctrl._dp_plan_room is None


def test_price_publication_reeval_disarmed_when_the_daily_eval_already_saw_tomorrow():
    async def no_charge_decision():
        return {
            "should_charge": False,
            "avg_soc": 80.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
        }

    start = local_now() + timedelta(hours=1)
    slots = [PriceSlot(start=start, end=start + timedelta(hours=1), price=0.1)]
    ctrl = _controller(
        config_entry=SimpleNamespace(data={}, options={}),
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        max_contracted_power=7000,
        max_charge_capacity=1200,
        _should_activate_grid_charging=no_charge_decision,
        _dp_eval_retry_count=0,
        _dp_price_publication_reeval_date=None,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: slots
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan(
        status="no_risk", reason="none"
    )
    manager._send_dynamic_pricing_notification = _async_noop
    manager._build_chronological_plan = lambda **_kwargs: None
    # The rolling-window provider already exposes tomorrow's prices at the
    # 00:05 DAILY evaluation.
    manager._prices_reach_beyond_today = lambda _now: True

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )

    today = local_now().date()
    assert ctrl._dp_price_publication_reeval_date == today
    # So the trigger stays silent for the rest of the day even though tomorrow
    # is still visible.
    assert manager._is_price_publication_reeval(local_now()) is False


def test_price_publication_reeval_never_runs_outside_dynamic_pricing_mode():
    """Gated by the caller: _run_control_cycle only dispatches to the dynamic
    pricing handler (which contains this trigger) when the mode is Dynamic
    Pricing (see __init__.py's mode dispatch)."""
    calls = []

    async def _dp_spy():
        calls.append("dp")

    async def _async_false(*_args, **_kwargs):
        return False

    ctrl = SimpleNamespace(
        coordinators=[],
        _phase_power_limiter=SimpleNamespace(
            begin_cycle=lambda: None,
            update_degraded_warning=lambda: None,
            enabled=False,
        ),
        _non_responsive=SimpleNamespace(update_repairs=lambda hass, entry_id, coordinators=(): None),
        hass=object(),
        config_entry=SimpleNamespace(entry_id="x"),
        _check_main_sensor_liveness=lambda now: None,
        _consumption_tracker=None,
        _balance_monitor=None,
        _pricing_mgr=SimpleNamespace(maybe_check_price_data_health=lambda: None),
        manual_mode_enabled=False,
        _weekly_charge_mgr=SimpleNamespace(handle_registers=_async_noop),
        _charge_delay_mgr=SimpleNamespace(handle_daily_reset_and_eval=lambda: None),
        _refresh_operation_blockers=lambda: None,
        _try_apply_manual_slot=_async_noop,
        _max_soc_mgr=SimpleNamespace(handle_measurement=_async_false),
        _apply_dead_meter_fallback=_async_false,
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT,
        # grid_charging_active True makes whichever branch runs return right
        # after the handler call, without needing the rest of the PD control
        # loop stubbed out.
        grid_charging_active=True,
        _handle_dynamic_pricing_predictive_charging=_dp_spy,
        _handle_time_slot_predictive_charging=_async_noop,
    )

    asyncio.run(ChargeDischargeController._run_control_cycle(ctrl))
    assert calls == []

    ctrl.predictive_charging_mode = PREDICTIVE_MODE_DYNAMIC_PRICING
    asyncio.run(ChargeDischargeController._run_control_cycle(ctrl))
    assert calls == ["dp"]


def _reading_mgr(conversion, remaining=4.1):
    """Manager whose normalized solar input carries ``conversion``."""
    manager = _mgr(_controller())
    manager._read_remaining_solar_input = lambda **_kw: SimpleNamespace(
        remaining_kwh=remaining, conversion=conversion
    )
    return manager


def test_read_remaining_solar_reading_accepts_provider_backed_conversions():
    for conversion in ("none", "dated_periods", "dated_periods_zero_scalar"):
        assert _reading_mgr(conversion)._read_remaining_solar_reading(_CLAIM_NOW) == 4.1


def test_read_remaining_solar_reading_rejects_a_clock_mapped_legacy_forecast():
    # ``temporal_fraction`` decays by the clock while the caller's projection
    # carries the reference forward by measured production, so an overcast
    # morning would read as a revision the provider never made. ``pre_solar``
    # hands back the untouched full-day figure and steps down when the curve
    # takes over.
    for conversion in ("temporal_fraction", "pre_solar", "unsafe_zero"):
        assert _reading_mgr(conversion)._read_remaining_solar_reading(_CLAIM_NOW) is None


# ----------------------------------------------------------------------
# Time slot mode re-evaluates on a revised forecast
# ----------------------------------------------------------------------

def _time_slot_engine():
    """Steady slot: SOC unchanged, floor off — only the forecast can trigger."""
    from tests.test_min_soc_floor import _make_engine

    return _make_engine(
        soc=50.0, floor=0.0, grid_charging_active=False, last_evaluation_soc=50.0
    )


def test_time_slot_does_not_re_evaluate_without_a_forecast_move():
    engine, _ctrl, calls = _time_slot_engine()
    engine._is_solar_forecast_reeval = lambda _now: False
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 0


def test_time_slot_re_evaluates_when_the_forecast_moves():
    # The slot decided against grid charging on an optimistic forecast; the
    # provider revised it down, so the balance must be recomputed inside the
    # window rather than waiting for a 30% SOC swing that will never come.
    engine, ctrl, calls = _time_slot_engine()
    engine._is_solar_forecast_reeval = lambda _now: True
    asyncio.run(engine.handle_time_slot_predictive_charging())
    assert calls["activate"] == 1
    assert ctrl.grid_charging_active is True
    assert ctrl._dp_solar_forecast_reeval_at is not None


def test_refresh_excluded_demand_reference_stores_the_raw_reading():
    ctrl = _claim_ctrl(None, 7.0)
    _claim_mgr(ctrl)._refresh_excluded_demand_reference()
    assert ctrl._dp_last_eval_excluded_claim_kwh == 7.0


def test_refresh_excluded_demand_reference_keeps_the_old_value_on_unavailable():
    # A blip must not reset the reference to 0: the sensor coming back at its
    # old value would then read as a full-value move and fire a spurious re-plan.
    ctrl = _claim_ctrl(4.0, None)
    _claim_mgr(ctrl)._refresh_excluded_demand_reference()
    assert ctrl._dp_last_eval_excluded_claim_kwh == 4.0


def test_refresh_excluded_demand_reference_leaves_an_unset_reference_alone():
    ctrl = _claim_ctrl(None, None)
    _claim_mgr(ctrl)._refresh_excluded_demand_reference()
    assert ctrl._dp_last_eval_excluded_claim_kwh is None


def test_excluded_demand_reeval_false_late_at_night():
    # 23:00 onward the 00:05 evaluation is close enough.
    ctrl = _claim_ctrl(0.0, 7.0)
    late = _CLAIM_NOW.replace(hour=23, minute=10)
    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(late) is False


# ----------------------------------------------------------------------
# Re-evaluation triggers (evening, SOC drop) call the remaining-horizon evaluator
# ----------------------------------------------------------------------

def _reevaluation_trigger_calls(*, evening, soc_drop):
    calls = []

    async def _evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _controller(
        _dynamic_pricing_evaluated_date=local_now().date(),
        predictive_charging_overridden=False,
        _current_price_slot_active=False,
        grid_charging_active=False,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._check_dp_pre_slot_reevaluation = _async_noop
    manager._refresh_surplus_hold_plan = _async_noop
    manager._is_evening_reevaluation_time = lambda: evening
    manager._is_dp_soc_drop_reeval = lambda: soc_drop
    manager._evaluate_dynamic_pricing = _evaluate

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())
    return ctrl, calls


def test_dynamic_pricing_soc_drop_rebuilds_the_remaining_horizon():
    # #472: a SOC drop is a full re-plan of the remaining horizon.
    _ctrl, calls = _reevaluation_trigger_calls(evening=False, soc_drop=True)
    assert calls == [{"horizon": DynamicPricingEvaluationHorizon.REMAINING}]


def test_evening_reevaluation_rebuilds_the_remaining_horizon_once():
    # One evaluator: the evening trigger is the same remaining-horizon rebuild.
    # It runs once even when the SOC-drop trigger is also due.
    ctrl, calls = _reevaluation_trigger_calls(evening=True, soc_drop=True)
    assert calls == [{"horizon": DynamicPricingEvaluationHorizon.REMAINING}]
    assert ctrl._dp_evening_reevaluated_date == local_now().date()


# ----------------------------------------------------------------------
# _project_remaining_consumption (evening recharge deficit, #409)
# ----------------------------------------------------------------------

def test_remaining_consumption_keeps_historical_remainder_when_larger():
    # 18:00, 12 kWh used so far. Today's historical remainder is 8 kWh;
    # the six-hour overnight leg adds another 5 kWh at the historical rate.
    remaining, rate = PricingManager._project_remaining_consumption(
        18.0, 12.0, 20.0, 12.0
    )
    assert round(rate, 3) == 0.833
    assert round(remaining, 2) == 13.0


def test_remaining_consumption_uses_normal_remainder_after_heavy_day():
    # A heavy morning that has already passed the daily average must keep the
    # normal historical remainder, not project the morning spike until midnight.
    heavy, _ = PricingManager._project_remaining_consumption(
        18.0, 18.0, 17.0, 12.0
    )
    assert heavy == pytest.approx(8.5)


def test_remaining_consumption_cold_accumulator_uses_avg_rate():
    # A cold accumulator after restart cannot subtract today's consumption, so
    # project the historical hourly average over the hours that remain.
    remaining, rate = PricingManager._project_remaining_consumption(
        18.0, 0.0, 24.0, 12.0, accumulator_ready=False
    )
    assert rate == 1.0                   # 24 kWh / 24 h
    assert round(remaining, 2) == 12.0   # 1.0 × 12 h through sunrise


def test_remaining_consumption_at_midnight_is_the_overnight_leg():
    remaining, _ = PricingManager._project_remaining_consumption(
        24.0, 20.0, 20.0, 6.0
    )
    assert remaining == pytest.approx(5.0)


def test_remaining_consumption_discussion_263_midday_baseline():
    # Discussion #263: at noon, 1.2 kWh already consumed from a 5.8 kWh daily
    # average leaves at least 4.6 kWh.  Its normal time-prorated remainder is
    # only 2.9 kWh, so the historical unspent energy must win.
    remaining, rate = PricingManager._project_remaining_consumption(
        12.0, 1.2, 5.8, 18.0
    )
    assert rate == pytest.approx(5.8 / 24.0)
    assert remaining == pytest.approx(4.6 + 5.8 / 4.0)


def test_remaining_consumption_does_not_extrapolate_morning_spike():
    # Reported regression: at 07:47 the observed-rate projection turned an
    # 17.98 kWh daily average into 40.61 kWh remaining.  Once the day has already
    # exceeded its average, retain only the normal time-prorated remainder.
    now_h = 7.0 + 47.0 / 60.0
    consumed = 40.61 * now_h / (24.0 - now_h)
    remaining, rate = PricingManager._project_remaining_consumption(
        now_h, consumed, 17.98, 24.0 - now_h + 6.0
    )
    expected_today = 17.98 * (24.0 - now_h) / 24.0
    expected_overnight = 17.98 * 6.0 / 24.0
    assert remaining == pytest.approx(expected_today + expected_overnight)
    assert remaining < 17.98
    assert rate == pytest.approx(17.98 / 24.0)


def test_remaining_consumption_respects_configured_consumption_window():
    remaining, rate = PricingManager._project_remaining_consumption(
        8.0,
        20.0,
        18.0,
        22.0,
        window_hours_per_day=18.0,
        remaining_window_hours=14.0,
        today_remaining_window_hours=10.0,
    )
    assert remaining == pytest.approx(14.0)
    assert rate == pytest.approx(1.0)


def test_remaining_consumption_invalid_accumulator_date_uses_hourly_fallback():
    # A restored/stale accumulator from a previous day must not be subtracted
    # from today's average.  Its historical hourly fallback still covers the
    # hours remaining rather than dropping the estimate to zero.
    remaining, rate = PricingManager._project_remaining_consumption(
        12.0, 1.2, 5.8, 18.0, accumulator_ready=False
    )
    assert rate == pytest.approx(5.8 / 24.0)
    assert remaining == pytest.approx(4.35)


def test_pre_slot_reevaluation_uses_remaining_consumption_and_solar(monkeypatch):
    import asyncio

    now = datetime(2026, 8, 11, 12, 0)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)

    async def get_average_consumption():
        return 20.0

    decision_calls = []

    async def should_activate(**overrides):
        decision_calls.append(overrides)
        return {"should_charge": False}

    slot = PriceSlot(
        start=now + timedelta(hours=1),
        end=now + timedelta(hours=1, minutes=15),
        price=0.10,
    )
    schedule = SimpleNamespace(
        selected_slots=[slot],
        charging_needed=True,
        deficit_charging_needed=True,
        slot_purposes={slot: "deficit"},
    )
    ctrl = _controller(
        _dynamic_pricing_schedule=schedule,
        _dp_pre_evaluated_slots={},
        _dp_pre_evaluated_purposes={},
        _current_price_slot_active=False,
        _consumption_tracker=SimpleNamespace(
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.0,
        ),
        _household_accumulator_date=now.date(),
        _household_energy_accumulator=6.0,
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now_h: 3.5

    asyncio.run(manager._check_dp_pre_slot_reevaluation())

    # 6 kWh used by noon leaves 14 kWh today, plus 5 kWh until sunrise.
    assert decision_calls == [{
        "consumption_override_kwh": 19.0,
        "solar_forecast_override_kwh": 3.5,
    }]
    assert ctrl._dp_pre_evaluated_slots[slot.start] is False
    assert ctrl._dp_pre_evaluated_purposes[slot.start] is None


def test_midday_calendar_rebuild_uses_remaining_consumption_and_solar(monkeypatch):
    """Manual rebuilds subtract the full-day home total from the forecast."""
    import asyncio

    now = datetime(2026, 8, 11, 12, 0)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)

    async def get_average_consumption():
        return 5.8

    calls = []

    async def should_activate(**overrides):
        calls.append(overrides)
        return {"should_charge": False, "avg_soc": 50.0}

    async def no_op(*_args, **_kwargs):
        return None

    ctrl = _controller(
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        smart_predischarge_enabled=False,
        _dp_arbitrage_ceiling=None,
        _dp_last_eval_soc=None,
        _dp_eval_retry_count=0,
        _household_accumulator_date=now.date(),
        _household_energy_accumulator=0.2,
        _daily_home_energy_date=now.date(),
        _daily_home_energy_kwh=1.2,
        _consumption_tracker=SimpleNamespace(
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.0,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = no_op
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: []
    manager._send_dynamic_pricing_notification = no_op
    manager._remaining_solar_today_kwh = lambda _now_h: 2.4

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.REMAINING,
            extended_horizon=True,
        )
    )

    assert calls == [{
        "consumption_override_kwh": pytest.approx(6.05),
        "solar_forecast_override_kwh": 2.4,
    }]
    assert ctrl._last_decision_data["consumption_scope"] == "remaining"
    assert ctrl._last_decision_data["daily_avg_consumption_kwh"] == 5.8
    assert ctrl._last_decision_data["consumed_today_kwh"] == 1.2
    assert ctrl._last_decision_data["consumption_accumulator_source"] == "daily_home_energy"
    assert ctrl._last_decision_data["remaining_solar_kwh"] == 2.4


def test_remaining_fallback_is_conditioned_on_today_consumption():
    async def get_average_consumption():
        return 20.0

    calls = []

    async def should_activate(**overrides):
        calls.append(overrides)
        return {"should_charge": False}

    forecast = SimpleNamespace(
        energy_kwh=15.0,
        source="legacy_daily",
        coverage_ratio=0.0,
        total_days=2,
        fallback_reason="insufficient_days",
    )
    profile = SimpleNamespace(
        _timezone=lambda: None,
        forecast_energy_between=lambda *_args, **_kwargs: forecast,
    )
    now = datetime(2026, 8, 11, 12, 0)
    ctrl = _controller(
        _daily_home_energy_date=now.date(),
        _daily_home_energy_kwh=15.0,
        _consumption_tracker=SimpleNamespace(
            consumption_profile=profile,
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.0,
            # The forecast is requested from the tracker, not the profile.
            forecast_consumption_between=lambda *_args, **_kwargs: forecast,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now_h: 0.0

    decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert calls == [{
        "consumption_override_kwh": pytest.approx(12.0),
        "solar_forecast_override_kwh": 0.0,
    }]
    assert decision["consumption_scope"] == "remaining_fallback"
    assert decision["consumption_fallback_correction_kwh"] == pytest.approx(-3.0)


def test_midnight_remaining_balance_uses_periods_when_scalar_is_zero():
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 25, 0, 0, tzinfo=madrid)
    periods = [
        {
            "start": (now + timedelta(hours=8)).isoformat(),
            "end": (now + timedelta(hours=20)).isoformat(),
            "energy_kwh": 12.0,
        }
    ]
    state = SimpleNamespace(
        state="0",
        attributes={
            "unit_of_measurement": "kWh",
            "solar_forecast_periods": periods,
        },
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(time_zone="Europe/Madrid"),
        states=SimpleNamespace(get=lambda _entity_id: state),
    )
    calls = []

    async def get_average_consumption():
        return 6.0

    async def should_activate(**overrides):
        calls.append(overrides)
        return {
            "should_charge": False,
            "solar_forecast_kwh": overrides["solar_forecast_override_kwh"],
        }

    controller = _controller(
        solar_forecast_remaining_sensor="sensor.remaining",
        solar_forecast_sensor=None,
        _consumption_tracker=SimpleNamespace(
            consumption_profile=None,
            get_dynamic_base_consumption=get_average_consumption,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = PricingManager(hass, controller)

    decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert calls[0]["solar_forecast_override_kwh"] == pytest.approx(12.0)
    assert decision["remaining_solar_kwh"] == pytest.approx(12.0)
    assert decision["solar_forecast_conversion"] == "dated_periods_zero_scalar"


def test_extended_balance_keeps_remaining_solar_to_today():
    # The 00:05 forecast reference is captured from remaining_solar_kwh; a
    # horizon planned to tomorrow's end must add tomorrow's sun only to the
    # balance, never to that field (14.62 kWh shown for a 5.48 kWh day).
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 11, 17, 0, 0, tzinfo=madrid)
    periods = [
        {
            "start": (now + timedelta(hours=9)).isoformat(),
            "end": (now + timedelta(hours=17)).isoformat(),
            "energy_kwh": 5.48,
        },
        {
            "start": (now + timedelta(hours=33)).isoformat(),
            "end": (now + timedelta(hours=41)).isoformat(),
            "energy_kwh": 9.14,
        },
    ]
    state = SimpleNamespace(
        state="5.48",
        attributes={
            "unit_of_measurement": "kWh",
            "solar_forecast_periods": periods,
        },
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(time_zone="Europe/Madrid"),
        states=SimpleNamespace(get=lambda _entity_id: state),
    )
    calls = []

    async def get_average_consumption():
        return 6.0

    async def should_activate(**overrides):
        calls.append(overrides)
        return {
            "should_charge": False,
            "solar_forecast_kwh": overrides["solar_forecast_override_kwh"],
        }

    controller = _controller(
        solar_forecast_remaining_sensor="sensor.remaining",
        solar_forecast_sensor=None,
        _consumption_tracker=SimpleNamespace(
            consumption_profile=None,
            get_dynamic_base_consumption=get_average_consumption,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = PricingManager(hass, controller)

    decision = asyncio.run(
        manager._evaluate_remaining_grid_charging(
            now=now, horizon_end=now + timedelta(days=2)
        )
    )

    assert calls[0]["solar_forecast_override_kwh"] == pytest.approx(14.62)
    assert decision["remaining_solar_kwh"] == pytest.approx(5.48)


def test_manual_button_uses_remaining_horizon_at_midday():
    import asyncio

    calls = []

    class PricingStub:
        plan = "old"

        def plan_times(self):
            return self.plan

        async def evaluate_dynamic_pricing_now(
            self, *, horizon, extended_horizon=False, reason=None
        ):
            calls.append((horizon, extended_horizon, reason))
            self.plan = "new"

    button = ReevaluateDynamicPricingButton(
        SimpleNamespace(
            _pricing_mgr=PricingStub(),
            predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        )
    )
    button.async_write_ha_state = lambda: None
    asyncio.run(button.async_press())

    assert calls == [
        (DynamicPricingEvaluationHorizon.REMAINING, True, "re-evaluate button pressed")
    ]
    assert button.extra_state_attributes == {"plan_changed": True}
    asyncio.run(button.async_press())
    assert button.extra_state_attributes == {"plan_changed": False}


def test_plan_times_change_with_the_hours_only():
    """What the re-evaluate button calls a new plan: other hours, not another
    kWh figure nor a quarter that is already over."""
    now = datetime(2026, 8, 11, 12, 0)

    def quarter(minutes, kind, kwh):
        start = now + timedelta(minutes=minutes)
        return (start, start + timedelta(minutes=15), kind, 0.1, kwh)

    def slot(hours):
        return PriceSlot(now + timedelta(hours=hours), now + timedelta(hours=hours + 1), 0.1)

    def times(**plan):
        manager = PricingManager(SimpleNamespace(), SimpleNamespace(**plan))
        manager._now = lambda: now
        return manager.plan_times()

    base = times(
        _dp_plan_quarters=(quarter(-15, "charge", 0.5), quarter(60, "charge", 0.5)),
        _dp_plan_holds=frozenset({slot(-1), slot(3)}),
    )
    assert base == times(
        _dp_plan_quarters=(quarter(60, "charge", 0.47),), _dp_plan_holds=frozenset({slot(3)})
    )
    assert base != times(
        _dp_plan_quarters=(quarter(75, "charge", 0.5),), _dp_plan_holds=frozenset({slot(3)})
    )
    assert base != times(
        _dp_plan_quarters=(quarter(60, "charge", 0.5),), _dp_plan_holds=frozenset({slot(4)})
    )
    # Without the optimizer the calendar decides, and only when it charges.
    calendar = SimpleNamespace(charging_needed=True, selected_slots=[slot(2)])
    assert times(_dynamic_pricing_schedule=calendar) != times()
    calendar.charging_needed = False
    assert times(_dynamic_pricing_schedule=calendar) == times()


def test_manual_button_invalidates_the_plan_in_time_slot_mode():
    # Time slot has no calendar to rebuild; the button must clear the SOC
    # reference so the next cycle inside a window is an initial evaluation.
    class PricingStub:
        async def evaluate_dynamic_pricing_now(self, **_kwargs):
            raise AssertionError("time slot mode has no dynamic-pricing calendar")

    controller = _balance_ctrl(
        _pricing_mgr=PricingStub(),
        predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT,
    )
    controller.invalidate_predictive_plan = (
        lambda reason: ChargeDischargeController.invalidate_predictive_plan(
            controller, reason
        )
    )
    asyncio.run(ReevaluateDynamicPricingButton(controller).async_press())

    assert controller.last_evaluation_soc is None


def test_startup_rebuild_uses_remaining_horizon(monkeypatch):
    import asyncio

    now = datetime(2026, 8, 11, 12, 0)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)
    monkeypatch.setattr(pricing_engine.asyncio, "sleep", no_sleep)
    calls = []

    async def evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _controller(
        _dynamic_pricing_evaluated_date=None,
        predictive_charging_enabled=True,
        coordinators=[SimpleNamespace(data={"battery_soc": 50.0})],
    )
    manager = _mgr(ctrl)
    manager._evaluate_dynamic_pricing = evaluate

    asyncio.run(manager.startup_evaluation())

    assert calls == [{
        "horizon": DynamicPricingEvaluationHorizon.REMAINING,
        "extended_horizon": True,
    }]


def test_price_retry_uses_remaining_horizon(monkeypatch):
    import asyncio

    now = datetime(2026, 8, 11, 0, 20)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    async def no_op(*_args, **_kwargs):
        return None

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)
    calls = []

    async def evaluate(**kwargs):
        calls.append(kwargs)

    ctrl = _controller(
        _dynamic_pricing_evaluated_date=None,
        _dp_eval_retry_count=1,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = no_op
    manager._evaluate_dynamic_pricing = evaluate

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert calls == [{"horizon": DynamicPricingEvaluationHorizon.REMAINING}]


def test_energy_balance_accepts_remaining_horizon_overrides():
    import asyncio

    def fail_if_sensor_read(_entity_id):
        raise AssertionError("remaining-horizon evaluation must not read the daily forecast sensor")

    async def fail_if_average_read():
        raise AssertionError("remaining-horizon evaluation already supplied consumption")

    coordinator = SimpleNamespace(
        driver=_FakeMarstekDriver(),
        data={"battery_soc": 50.0, "battery_total_energy": 10.0},
        min_soc=10.0,
        max_soc=95.0,
    )
    ctrl = SimpleNamespace(
        predictive_charging_enabled=True,
        predictive_charging_overridden=False,
        coordinators=[coordinator],
        _predictive_safety_margin_pct=0.0,
        _predictive_min_soc_floor=0.0,
        _predictive_min_soc_floor_enabled=False,
        _daily_consumption_history=[],
        solar_forecast_sensor="sensor.solar",
        hass=SimpleNamespace(
            states=SimpleNamespace(get=fail_if_sensor_read),
        ),
        _consumption_tracker=SimpleNamespace(
            get_dynamic_base_consumption=fail_if_average_read,
        ),
    )

    result = asyncio.run(
        ChargeDischargeController._should_activate_grid_charging(
            ctrl,
            consumption_override_kwh=3.0,
            solar_forecast_override_kwh=1.0,
        )
    )

    # 4 kWh usable + 1 kWh remaining solar covers the 3 kWh remaining load.
    assert result["should_charge"] is False
    assert result["avg_consumption_kwh"] == 3.0
    assert result["solar_forecast_kwh"] == 1.0
    assert result["consumption_scope"] == "remaining"


# ----------------------------------------------------------------------
# _remaining_solar_today_kwh (evening/SOC-drop recharge, pre-dawn blind spot)
# ----------------------------------------------------------------------

def _solar_ctrl(forecast="40.0", produced=0.0, t_start=None):
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda eid: SimpleNamespace(state=forecast) if forecast is not None else None))
    ctrl = _controller(
        solar_forecast_sensor="sensor.solcast_today",
        _daily_solar_energy_kwh=produced,
        _solar_t_start=t_start,
        _consumption_tracker=SimpleNamespace(
            estimate_t_end=lambda: 21.0,
            get_solar_fraction_done=lambda now_h, t_start, t_end: 0.5,
        ),
    )
    return PricingManager(hass, ctrl)


def test_remaining_solar_predawn_uses_full_forecast():
    # #411 regression: SOC-drop re-eval fires pre-dawn (accumulator 0, no
    # T_start) → the whole forecast is still to come, not 0.
    assert _solar_ctrl()._remaining_solar_today_kwh(6.0) == 40.0


def test_remaining_solar_zero_when_no_production_after_fallback_hour():
    # Past T_START_FALLBACK_HOUR with nothing produced: solar sensor likely
    # broken — keep the conservative 0 so the evening top-up still books slots.
    assert _solar_ctrl()._remaining_solar_today_kwh(16.0) == 0.0


def test_remaining_solar_keeps_the_curve_when_accumulator_is_warm():
    # A poor morning is not deferred into the afternoon as fictional PV.
    assert _solar_ctrl(produced=10.0, t_start=8.0)._remaining_solar_today_kwh(12.0) == 20.0


def test_remaining_solar_uses_fraction_when_t_start_known():
    # Accumulator cold but production started → sinusoidal fraction (stub: 50%).
    assert _solar_ctrl(t_start=8.0)._remaining_solar_today_kwh(14.0) == 20.0


def test_curtailment_forecast_uses_sensor_value_without_hidden_haircut():
    tracker = SimpleNamespace(
        calculate_sunrise=lambda for_date=None: 6.0,
        calculate_solar_noon=lambda: 12.0,
        get_solar_fraction_done=lambda hour, start, end: 0.5,
        get_avg_daily_consumption=lambda: 8.0,
    )
    ctrl = _controller(
        solar_forecast_sensor="sensor.solar",
        _solar_t_start=None,
        _consumption_tracker=tracker,
    )
    hass = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda _entity_id: SimpleNamespace(state="4.03")
        )
    )

    forecast, _model, consumption = PricingManager(
        hass, ctrl
    )._curtailment_forecast_model(datetime(2026, 8, 13, 5, 42))

    assert forecast == pytest.approx(4.03)
    assert consumption == 8.0


def test_remaining_solar_zero_when_forecast_unavailable():
    assert _solar_ctrl(forecast="unavailable")._remaining_solar_today_kwh(6.0) == 0.0


def test_remaining_solar_zero_when_no_sensor_configured():
    ctrl = _controller(solar_forecast_sensor=None)
    assert PricingManager(SimpleNamespace(), ctrl)._remaining_solar_today_kwh(6.0) == 0.0


def test_extended_timeline_adds_tomorrow_periods_without_leaking_into_today():
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 24, 23, 45, tzinfo=madrid)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    periods = (
        SolarForecastPeriod(
            midnight + timedelta(hours=8),
            midnight + timedelta(hours=12),
            4.0,
        ),
    )
    manager = PricingManager(
        SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Madrid")),
        _controller(),
    )
    current_day = manager._solar_timeline_input(
        now,
        {
            "solar_forecast_input": SolarForecastInput(
                0.0,
                "remaining_sensor",
                periods=periods,
            )
        },
        horizon_end=midnight,
    )
    extended = manager._solar_timeline_input(
        now,
        {
            "solar_forecast_input": SolarForecastInput(
                0.0,
                "remaining_sensor",
                periods=periods,
            )
        },
        horizon_end=midnight + timedelta(hours=12),
    )
    repeated = manager._solar_timeline_input(
        now,
        {
            "remaining_solar_kwh": 0.0,
            "solar_remaining_raw_kwh": 4.0,
            "solar_forecast_periods": periods,
            "solar_forecast_conversion": "extended_dated_periods",
        },
        horizon_end=midnight + timedelta(hours=12),
    )

    assert current_day.remaining_kwh == 0.0
    assert extended.remaining_kwh == pytest.approx(4.0)
    assert extended.conversion == "extended_dated_periods"
    assert repeated.remaining_kwh == pytest.approx(4.0)


def test_extended_chronological_plan_uses_consumption_shape_by_date():
    """Tomorrow's matching hour must not overwrite today's profile shape."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 24, 10, 0, tzinfo=madrid)
    tomorrow = now.date() + timedelta(days=1)
    today_shape = [0.0] * INTERVAL_COUNT
    tomorrow_shape = [0.0] * INTERVAL_COUNT
    today_shape[40] = 1.0
    tomorrow_shape[40] = 9.0
    aggregate = [0.0] * INTERVAL_COUNT
    aggregate[40] = 10.0
    forecast = ConsumptionForecast(
        10.0,
        aggregate,
        "profile",
        True,
        intervals_by_date={
            now.date(): today_shape,
            tomorrow: tomorrow_shape,
        },
    )
    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        forecast_consumption_between=lambda *_args, **_kwargs: forecast,
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
    )
    manager = _mgr(ctrl)
    horizon_end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
        days=1, hours=12
    )

    projection = manager.build_extended_chronological_projection(
        now=now,
        slots=[],
        base_decision_data={
            "avg_consumption_kwh": 1.0,
            "solar_forecast_input": SolarForecastInput(0.0, "none"),
        },
        price_ceiling=None,
        horizon_end=horizon_end,
    )
    plan = projection.plan

    assert plan is not None
    at_ten = [
        item for item in plan.intervals
        if item.start.hour == 10 and item.start.minute == 0
    ]
    assert [(item.start.date(), item.consumption_kwh) for item in at_ten] == [
        (now.date(), pytest.approx(1.0)),
        (tomorrow, pytest.approx(9.0)),
    ]


def test_extended_projection_adapter_is_read_only_for_dashboard_callers():
    """A visual cross-midnight projection cannot alter predictive runtime state."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 24, 10, 0, tzinfo=madrid)
    horizon_end = now.replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1, hours=12)
    shape = [0.0] * INTERVAL_COUNT
    shape[40] = 1.0
    forecast = ConsumptionForecast(1.0, shape, "profile", True)
    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        forecast_consumption_between=lambda *_args, **_kwargs: forecast,
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
        _last_chronological_diagnostics={"before": "unchanged"},
    )
    base_decision_data = {
        "avg_consumption_kwh": 1.0,
        "solar_forecast_input": SolarForecastInput(0.0, "none"),
    }

    result = _mgr(ctrl).build_extended_chronological_projection(
        now=now,
        slots=[],
        base_decision_data=base_decision_data,
        price_ceiling=None,
        horizon_end=horizon_end,
    )

    assert result.plan is not None
    assert base_decision_data == {
        "avg_consumption_kwh": 1.0,
        "solar_forecast_input": SolarForecastInput(0.0, "none"),
    }
    assert ctrl._last_chronological_diagnostics == {"before": "unchanged"}
    assert result.diagnostics["chronological_planning_active"] is False
    with pytest.raises(TypeError):
        result.diagnostics["chronological_source"] = "mutated"


def test_time_slot_window_plan_keeps_the_house_load_for_the_panel():
    """The plan idles the battery inside a window; ``house_forecast`` still
    carries the load, or the Daily Operation house line drops to 0 there."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 11, 15, 22, 0, tzinfo=madrid)
    midnight = now.replace(hour=0) + timedelta(days=1)
    forecast = ConsumptionForecast(
        9.6, [0.1] * INTERVAL_COUNT, "profile", True
    )
    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        forecast_consumption_between=lambda *_args, **_kwargs: forecast,
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
        predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT,
    )
    manager = _mgr(ctrl)
    window = PriceSlot(midnight, midnight + timedelta(hours=8), 0.0)
    manager._time_slot_price_slots_for_horizon = lambda *_args: [window]

    plan = manager.build_extended_chronological_projection(
        now=now,
        slots=[window],
        base_decision_data={"solar_forecast_input": SolarForecastInput(0.0, "none")},
        price_ceiling=None,
        horizon_end=midnight + timedelta(hours=12),
    ).plan

    inside = [i for i in plan.intervals if window.start <= i.start < window.end]
    assert len(inside) == 32
    assert all(i.consumption_kwh == 0.0 for i in inside)
    assert all(plan.house_forecast[i.start][1] > 0.0 for i in inside)
    assert all(
        plan.house_forecast[i.start] == (i.solar_kwh, i.consumption_kwh)
        for i in plan.intervals
        if i not in inside
    )


def test_plan_rows_for_the_panel_carry_the_house_not_the_battery_drain():
    """Dynamic Pricing: a quarter the plan idles the battery in (price block)
    is drawn with the house load and the whole sun."""
    from custom_components.omnibattery.pricing.chronological import EnergyInterval

    start = datetime(2026, 11, 16, 0, 0)
    end = start + timedelta(minutes=15)
    held = EnergyInterval(start, end, 0.2, 0.05).with_battery_idle()
    plan = SimpleNamespace(
        intervals=[held],
        allocations=[],
        trajectory=((end, 5.0),),
        projection_inputs=(5.0, 10.0),
        house_forecast={start: (0.05, 0.2)},
    )
    controller = SimpleNamespace()
    pricing_engine.PricingManager._store_eval_projection(
        SimpleNamespace(_controller=controller, _fleet_capacity_kwh=lambda: 10.0),
        plan,
    )

    assert (held.solar_kwh, held.consumption_kwh) == (0.0, 0.0)
    assert controller._dp_eval_rows == ((start, end, 0.05, 0.2, 0.0, 0.0),)


def test_panel_sun_is_drawn_without_the_safety_margin():
    """15 Nov 2026: 3.2 kWh forecast for tomorrow morning and a 6 kWh safety
    margin drew no sun at all. The margin (now a share of the sun) stays in
    the plan's own intervals; the panel's series carry the forecast."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 11, 15, 22, 45, tzinfo=madrid)
    midnight = now.replace(hour=0, minute=0) + timedelta(days=1)
    periods = tuple(
        SolarForecastPeriod(
            midnight + timedelta(hours=8 + hour),
            midnight + timedelta(hours=9 + hour),
            0.8,
        )
        for hour in range(4)
    )
    forecast = ConsumptionForecast(
        9.6, [0.1] * INTERVAL_COUNT, "profile", True
    )
    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        forecast_consumption_between=lambda *_args, **_kwargs: forecast,
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        solar_profile_mode="active",
        _predictive_safety_margin_pct=25.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
    )
    manager = PricingManager(
        SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Madrid")), ctrl
    )

    result = manager.build_extended_chronological_projection(
        now=now,
        slots=[],
        base_decision_data={
            "solar_forecast_input": SolarForecastInput(
                0.0, "remaining_sensor", periods=periods
            )
        },
        price_ceiling=None,
        horizon_end=midnight + timedelta(hours=12),
    )
    plan = result.plan

    # A share of the sun never eats the whole budget (a flat 6 kWh did).
    assert result.diagnostics["solar_timeline_fallback_reason"] is None
    assert result.diagnostics["solar_shown_fallback_reason"] is None
    assert sum(i.solar_kwh for i in plan.intervals) == pytest.approx(2.4)
    assert sum(i.solar_kwh for i in plan.shown_intervals) == pytest.approx(3.2)
    assert sum(solar for solar, _house in plan.house_forecast.values()) == (
        pytest.approx(3.2)
    )
    morning = midnight + timedelta(hours=9)
    assert plan.house_forecast[morning][0] == pytest.approx(0.2)


def test_extended_projection_survives_the_autumn_dst_change():
    """The repeated 02:00 hour must not make the projection fall back."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 10, 24, 10, 0, tzinfo=madrid)
    horizon_end = now.replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1, hours=12)
    forecast = ConsumptionForecast(1.0, [1.0 / INTERVAL_COUNT] * INTERVAL_COUNT, "profile", True)
    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        forecast_consumption_between=lambda *_args, **_kwargs: forecast,
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
    )

    result = _mgr(ctrl).build_extended_chronological_projection(
        now=now,
        slots=[],
        base_decision_data={
            "avg_consumption_kwh": 1.0,
            "solar_forecast_input": SolarForecastInput(0.0, "none"),
        },
        price_ceiling=None,
        horizon_end=horizon_end,
    )

    assert result.plan is not None
    starts = [item.start for item in result.plan.intervals]
    assert starts == sorted(starts)
    assert sum(1 for start in starts if start.date() == now.date() + timedelta(days=1) and start.hour == 2) == 8


def test_extended_projection_refreshes_the_live_solar_budget():
    """A dashboard redraw must not reuse a morning solar remainder."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 25, 18, 0, tzinfo=madrid)
    horizon_end = now.replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1, hours=12)
    controller = _controller(
        solar_forecast_sensor=None,
        solar_forecast_remaining_sensor="sensor.remaining",
        solar_forecast_source="previous",
        solar_forecast_diagnostic_source="previous_source",
        solar_forecast_periods=("previous_periods",),
        solar_forecast_conversion="previous_conversion",
    )
    state = SimpleNamespace(
        state="1.81",
        attributes={"unit_of_measurement": "kWh"},
    )
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    manager = PricingManager(hass, controller)
    captured: dict[str, object] = {}

    def capture_projection(**kwargs):
        captured.update(kwargs["decision_data"])
        return None

    manager._build_chronological_plan_for_horizon = capture_projection
    stale_input = SolarForecastInput(8.23, "stale", conversion="stale")
    base = {"solar_forecast_input": stale_input}

    result = manager.build_extended_chronological_projection(
        now=now,
        slots=[],
        base_decision_data=base,
        price_ceiling=None,
        horizon_end=horizon_end,
    )

    assert result.plan is None
    assert captured["solar_forecast_input"].remaining_kwh == pytest.approx(1.81)
    assert captured["solar_forecast_input"].source == "remaining_sensor"
    assert base["solar_forecast_input"] is stale_input
    assert controller.solar_forecast_source == "previous"
    assert controller.solar_forecast_diagnostic_source == "previous_source"
    assert controller.solar_forecast_periods == ("previous_periods",)
    assert controller.solar_forecast_conversion == "previous_conversion"


def test_canonical_diagnostics_refresh_writes_no_control_runtime_state():
    """Reload diagnostics are owned by PricingManager, not the dashboard."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 24, 10, 0, tzinfo=madrid)
    schedule = SimpleNamespace(selected_slots=[])
    actuator_calls: list[object] = []
    ctrl = _controller(
        _last_decision_data={"should_charge": True, "control": "unchanged"},
        _last_chronological_diagnostics={"previous": "diagnostic"},
        _dynamic_pricing_schedule=schedule,
        _charge_delay_unlocked=False,
        _delay_setpoint_reached=False,
        _charge_delay_status={"state": "Delayed"},
        _daily_operation_last_projection_monotonic=17.0,
        _daily_operation_last_projection_signature=("saved",),
        grid_charging_active=True,
        coordinators=[
            SimpleNamespace(
                apply_power=lambda *args, **kwargs: actuator_calls.append(
                    (args, kwargs)
                )
            )
        ],
    )
    manager = _mgr(ctrl)
    decision_calls: list[datetime] = []
    build_calls: list[dict] = []

    local_decision_data = {
        "avg_consumption_kwh": 2.0,
        "planned_grid_charge_kwh": 0.0,
    }

    async def local_decision(*, now: datetime | None = None):
        assert now is not None
        decision_calls.append(now)
        return local_decision_data

    def build_plan(**kwargs):
        build_calls.append(kwargs)
        kwargs["decision_data"].update(
            {
                "chronological_source": "profile",
                "solar_timeline_source": "provider",
                "solar_timeline_effective_kwh": 1.2,
            }
        )
        manager._store_chronological_diagnostics(kwargs["decision_data"])
        return pricing_engine.ChronologicalPlan()

    manager._evaluate_remaining_grid_charging = local_decision
    manager._build_chronological_plan_for_horizon = build_plan
    before_decision_ref = ctrl._last_decision_data
    before_decision = copy.deepcopy(before_decision_ref)
    before_schedule = ctrl._dynamic_pricing_schedule
    before_flags = (
        ctrl._charge_delay_unlocked,
        ctrl._delay_setpoint_reached,
        copy.deepcopy(ctrl._charge_delay_status),
        ctrl._daily_operation_last_projection_monotonic,
        ctrl._daily_operation_last_projection_signature,
        ctrl.grid_charging_active,
    )

    refreshed = asyncio.run(
        manager.async_refresh_chronological_diagnostics(now=now)
    )

    assert refreshed is True
    assert decision_calls == [now]
    assert build_calls[0]["slots"] == []
    assert build_calls[0]["diagnostic_only"] is True
    # No sunrise is available from this stub tracker, so the horizon falls back
    # to the next midnight in the HA timezone, not in the caller's.
    assert build_calls[0]["horizon_end"] == datetime(
        2026, 8, 25, 0, 0, tzinfo=ZoneInfo("UTC")
    )
    assert build_calls[0]["persist_diagnostics"] is True
    assert ctrl._last_decision_data is before_decision_ref
    assert ctrl._last_decision_data == before_decision
    assert local_decision_data == {
        "avg_consumption_kwh": 2.0,
        "planned_grid_charge_kwh": 0.0,
    }
    assert ctrl._dynamic_pricing_schedule is before_schedule
    assert (
        ctrl._charge_delay_unlocked,
        ctrl._delay_setpoint_reached,
        ctrl._charge_delay_status,
        ctrl._daily_operation_last_projection_monotonic,
        ctrl._daily_operation_last_projection_signature,
        ctrl.grid_charging_active,
    ) == before_flags
    assert actuator_calls == []
    assert ctrl._last_chronological_diagnostics == {
        "chronological_source": "profile",
        "solar_timeline_source": "provider",
        "solar_timeline_effective_kwh": 1.2,
    }


# ----------------------------------------------------------------------
# _evaluate_dynamic_pricing (discussion #87: schedule capped by headroom)
# ----------------------------------------------------------------------

def test_dynamic_pricing_sizes_slots_from_planned_charge_not_full_deficit():
    import asyncio

    async def should_charge():
        return {
            "should_charge": True,
            "avg_soc": 19.0,
            "avg_consumption_kwh": 4.552857,
            "energy_deficit_kwh": 4.552857,
            "planned_grid_charge_kwh": 1.5808,
        }

    async def no_op(*_args, **_kwargs):
        return None

    start = local_now() + timedelta(hours=1)
    slots = [
        PriceSlot(
            start=start + timedelta(minutes=15 * i),
            end=start + timedelta(minutes=15 * (i + 1)),
            price=0.30 - i / 1000,
        )
        for i in range(18)
    ]
    # Round-trip losses always count: the charge needs dear slots after it to
    # be used in.
    slots += [
        PriceSlot(
            start=start + timedelta(minutes=15 * i),
            end=start + timedelta(minutes=15 * (i + 1)),
            price=0.60,
        )
        for i in range(18, 24)
    ]
    ctrl = _controller(
        _should_activate_grid_charging=should_charge,
        _last_decision_data=None,
        _dp_last_eval_soc=None,
        _dp_eval_retry_count=0,
        max_contracted_power=7000,
        max_charge_capacity=1200,
    )
    mgr = _mgr(ctrl)
    mgr._maybe_refresh_tibber_prices = no_op
    mgr._parse_price_data = lambda horizon_end=None, **_kwargs: slots
    mgr._send_dynamic_pricing_notification = no_op

    asyncio.run(
        mgr._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )

    # 1.58 kWh planned, less the house load (4.55 kWh/day) the grid carries
    # while 1.2 kW charges (#785): about 1.33 kWh, so 1.5 h instead of 2 h.
    assert ctrl._dynamic_pricing_schedule.hours_needed == 1.5
    assert len(ctrl._dynamic_pricing_schedule.selected_slots) == 6
    assert ctrl._last_decision_data["planned_grid_charge_kwh"] == pytest.approx(
        1.5808 * (1.2 * CHARGE_EFFICIENCY) / (1.2 * CHARGE_EFFICIENCY + 4.552857 / 24)
    )


# ----------------------------------------------------------------------
# apply_price_discharge_block — early-return branches (no hass touched)
# ----------------------------------------------------------------------

def test_discharge_block_removed_when_mode_not_price():
    ctrl = _controller(predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT)
    _mgr(ctrl).apply_price_discharge_block()
    assert ctrl._removed == ["price_discharge"]
    assert ctrl._set == []


def test_discharge_block_removed_when_dp_control_disabled():
    ctrl = _controller(
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        dp_price_discharge_control=False,
        price_sensor="sensor.price",
    )
    _mgr(ctrl).apply_price_discharge_block()
    assert ctrl._removed == ["price_discharge"]


def test_discharge_block_removed_when_dp_enabled_but_no_sensor():
    ctrl = _controller(
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        dp_price_discharge_control=True,
        price_sensor=None,
    )
    _mgr(ctrl).apply_price_discharge_block()
    assert ctrl._removed == ["price_discharge"]


def test_discharge_block_removed_when_rt_control_disabled():
    ctrl = _controller(
        predictive_charging_mode=PREDICTIVE_MODE_REALTIME_PRICE,
        rt_price_discharge_control=False,
        price_sensor="sensor.price",
    )
    _mgr(ctrl).apply_price_discharge_block()
    assert ctrl._removed == ["price_discharge"]


# ----------------------------------------------------------------------
# apply_price_discharge_block — separate discharge floor / idle band (#408)
# ----------------------------------------------------------------------

def _mgr_with_price(ctrl, price):
    """PricingManager whose price sensor reads ``price`` (Nordpool float path)."""
    state = SimpleNamespace(state=str(price), attributes={})
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _eid: state))
    return PricingManager(hass, ctrl)


def _dp_band_controller(**overrides):
    base = dict(
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        dp_price_discharge_control=True,
        price_sensor="sensor.price",
        max_price_threshold=0.20,   # charge ceiling
        discharge_price_threshold=0.30,  # discharge floor
    )
    base.update(overrides)
    return _controller(**base)


def test_dp_discharge_floor_blocks_inside_idle_band():
    # price 0.25 sits in the idle band (ceiling 0.20 < 0.25 < floor 0.30):
    # discharge stays blocked. Single-threshold behavior would unblock at 0.21.
    ctrl = _dp_band_controller()
    _mgr_with_price(ctrl, 0.25).apply_price_discharge_block()
    assert ctrl._set and ctrl._set[0][0] == "price_discharge"
    assert ctrl._price_based_discharge_blocked is True


def test_dp_discharge_allowed_above_floor():
    ctrl = _dp_band_controller()
    _mgr_with_price(ctrl, 0.35).apply_price_discharge_block()
    assert ctrl._removed == ["price_discharge"]
    assert ctrl._price_based_discharge_blocked is False


def test_dp_discharge_floor_unset_falls_back_to_charge_ceiling():
    # Back-compat: no floor → reuse max_price_threshold (0.20) for both, so
    # price 0.25 > 0.20 unblocks discharge exactly as before #408.
    ctrl = _dp_band_controller(discharge_price_threshold=None)
    _mgr_with_price(ctrl, 0.25).apply_price_discharge_block()
    assert ctrl._removed == ["price_discharge"]


# ----------------------------------------------------------------------
# _maybe_refresh_tibber_prices (#21: default call only returns today)
# ----------------------------------------------------------------------

class _FakeTibberServices:
    """Records ``async_call`` args; ``get_prices`` always reports available."""

    def __init__(self):
        self.calls: list = []

    def has_service(self, domain, service):
        return domain == "tibber" and service == "get_prices"

    async def async_call(self, domain, service, data, blocking=True, return_response=True):
        self.calls.append(data)
        return {"prices": {}}


def test_tibber_refresh_requests_through_day_after_tomorrow():
    import asyncio
    from homeassistant.util import dt as dt_util

    services = _FakeTibberServices()
    hass = SimpleNamespace(services=services)
    ctrl = _controller(
        price_integration_type=PRICE_INTEGRATION_TIBBER,
        _tibber_price_slots=[],
        _tibber_prices_fetched_at=None,
    )

    asyncio.run(PricingManager(hass, ctrl)._maybe_refresh_tibber_prices(force=True))

    assert len(services.calls) == 1
    end = dt_util.parse_datetime(services.calls[0]["end"])
    assert end == dt_util.start_of_local_day() + timedelta(days=2)
    assert ctrl._price_based_discharge_blocked is False


# ----------------------------------------------------------------------
# Official Nord Pool service provider
# ----------------------------------------------------------------------

class _FakeNordPoolServices:
    """Records the official service request and returns one current-day area."""

    def __init__(self, response=None):
        self.calls: list = []
        self.response = response or {}

    def has_service(self, domain, service):
        return domain == "nordpool" and service == "get_prices_for_date"

    async def async_call(self, domain, service, data, blocking=True, return_response=True):
        self.calls.append((domain, service, data))
        return self.response


def test_official_nordpool_refresh_requests_today_and_selected_area(monkeypatch):
    import asyncio
    from homeassistant.util import dt as dt_util

    now = local_now()
    services = _FakeNordPoolServices(
        {
            "ES": [
                {
                    "start": (now - timedelta(minutes=15)).isoformat(),
                    "end": (now + timedelta(minutes=15)).isoformat(),
                    "price": 123.45,
                }
            ]
        }
    )
    hass = SimpleNamespace(
        services=services,
        states=SimpleNamespace(get=lambda _entity_id: SimpleNamespace(attributes={})),
    )
    source = [OfficialNordPoolSource("nordpool-entry", "ES")]
    monkeypatch.setattr(
        pricing_engine,
        "resolve_official_nordpool_source",
        lambda *_args: source[0],
    )
    ctrl = _controller(
        price_sensor="sensor.nord_pool_es_current_price",
        _nordpool_price_slots=[],
        _nordpool_prices_fetched_at=None,
    )
    manager = PricingManager(hass, ctrl)

    asyncio.run(manager._maybe_refresh_nordpool_prices(force=True))
    asyncio.run(manager._maybe_refresh_nordpool_prices())

    # One refresh asks for today and tomorrow; the second call is cached.
    assert len(services.calls) == 2
    domain, service, data = services.calls[0]
    assert (domain, service) == ("nordpool", "get_prices_for_date")
    assert data == {
        "config_entry": "nordpool-entry",
        "date": dt_util.now().date(),
        "areas": ["ES"],
    }
    assert services.calls[1][2]["date"] == dt_util.now().date() + timedelta(days=1)
    # The fake echoes the same slot for both days; it must not be duplicated.
    assert len(ctrl._nordpool_price_slots) == 1
    assert ctrl._nordpool_price_slots[0].price == 0.12345
    assert manager._get_current_price() == 0.12345

    # A hot-reload that selects another official market area must invalidate
    # the otherwise-fresh hourly cache immediately.
    source[0] = OfficialNordPoolSource("nordpool-entry", "FR")
    services.response = {
        "FR": [
            {
                "start": (now - timedelta(minutes=15)).isoformat(),
                "end": (now + timedelta(minutes=15)).isoformat(),
                "price": 200.0,
            }
        ]
    }
    asyncio.run(manager._maybe_refresh_nordpool_prices())

    assert len(services.calls) == 4
    assert services.calls[2][2]["areas"] == ["FR"]
    assert ctrl._nordpool_price_slots[0].price == 0.2


class _FakeNordPoolTwoDayServices:
    """Answers per delivery date; ``tomorrow`` None raises like an unpublished day."""

    def __init__(self, today, tomorrow):
        self.today = today
        self.tomorrow = tomorrow
        self.calls: list = []

    def has_service(self, domain, service):
        return domain == "nordpool" and service == "get_prices_for_date"

    async def async_call(self, domain, service, data, blocking=True, return_response=True):
        from homeassistant.util import dt as dt_util

        self.calls.append(data["date"])
        if data["date"] == dt_util.now().date():
            return self.today
        if self.tomorrow is None:
            raise ValueError("No data available for that date")
        return self.tomorrow


def _nordpool_entry(start, price):
    return {
        "start": start.isoformat(),
        "end": (start + timedelta(hours=1)).isoformat(),
        "price": price,
    }


def test_official_nordpool_refresh_includes_tomorrow_once_published(monkeypatch):
    """An evening plan must see the cheaper post-midnight hours."""
    import asyncio

    midnight = local_now().replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1)
    services = _FakeNordPoolTwoDayServices(
        {"NL": [_nordpool_entry(midnight - timedelta(hours=1), 250.0)]},
        {"NL": [_nordpool_entry(midnight + timedelta(hours=2), 80.0)]},
    )
    hass = SimpleNamespace(
        services=services,
        states=SimpleNamespace(get=lambda _entity_id: SimpleNamespace(attributes={})),
    )
    monkeypatch.setattr(
        pricing_engine,
        "resolve_official_nordpool_source",
        lambda *_args: OfficialNordPoolSource("nordpool-entry", "NL"),
    )
    ctrl = _controller(
        price_sensor="sensor.nord_pool_nl_current_price",
        _nordpool_price_slots=[],
        _nordpool_prices_fetched_at=None,
    )
    manager = PricingManager(hass, ctrl)

    asyncio.run(manager._maybe_refresh_nordpool_prices(force=True))

    assert [slot.price for slot in ctrl._nordpool_price_slots] == [0.25, 0.08]
    horizon = manager._parse_price_data(horizon_end=midnight + timedelta(hours=8))
    assert [slot.start for slot in horizon][-1] == midnight + timedelta(hours=2)


def test_official_nordpool_refresh_keeps_today_when_tomorrow_unpublished(monkeypatch):
    import asyncio

    start = local_now().replace(minute=0, second=0, microsecond=0)
    services = _FakeNordPoolTwoDayServices(
        {"NL": [_nordpool_entry(start, 150.0)]},
        None,
    )
    hass = SimpleNamespace(
        services=services,
        states=SimpleNamespace(get=lambda _entity_id: SimpleNamespace(attributes={})),
    )
    monkeypatch.setattr(
        pricing_engine,
        "resolve_official_nordpool_source",
        lambda *_args: OfficialNordPoolSource("nordpool-entry", "NL"),
    )
    ctrl = _controller(
        price_sensor="sensor.nord_pool_nl_current_price",
        _nordpool_price_slots=[],
        _nordpool_prices_fetched_at=None,
    )

    asyncio.run(PricingManager(hass, ctrl)._maybe_refresh_nordpool_prices(force=True))

    assert len(services.calls) == 2
    assert [slot.price for slot in ctrl._nordpool_price_slots] == [0.15]


def test_hacs_nordpool_raw_today_does_not_call_official_service():
    import asyncio

    services = _FakeNordPoolServices()
    state = SimpleNamespace(
        state="0.10",
        attributes={
            "raw_today": [
                {
                    "start": local_now(),
                    "end": local_now() + timedelta(hours=1),
                    "value": 0.10,
                }
            ]
        },
    )
    hass = SimpleNamespace(
        services=services,
        states=SimpleNamespace(get=lambda _entity_id: state),
    )
    ctrl = _controller(
        price_sensor="sensor.nordpool_kwh_es_eur",
        _nordpool_price_slots=[],
        _nordpool_prices_fetched_at=None,
    )

    asyncio.run(PricingManager(hass, ctrl)._maybe_refresh_nordpool_prices(force=True))

    assert services.calls == []


# ----------------------------------------------------------------------
# Smart pre-discharge runtime lifecycle
# ----------------------------------------------------------------------

def test_smart_predischarge_is_scoped_to_predictive_dynamic_pricing():
    ctrl = _controller(
        smart_predischarge_enabled=True,
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
    )
    manager = _mgr(ctrl)

    assert manager._smart_predischarge_enabled() is True

    ctrl.predictive_charging_mode = PREDICTIVE_MODE_REALTIME_PRICE
    assert manager._smart_predischarge_enabled() is False


def test_smart_predischarge_cleanup_removes_override_and_blockers():
    calls = []
    ctrl = _controller()
    ctrl.coordinators = []
    ctrl.remove_setpoint_override = lambda source: calls.append(("override", source))
    ctrl.remove_discharge_block = lambda source, coordinator=None: calls.append(
        ("block", source, coordinator)
    )
    ctrl._curtailment_plan = CurtailmentPlan(status="predischarging", reason="selected")
    manager = _mgr(ctrl)

    manager.clear_curtailment_runtime("disabled")

    assert ("override", "curtailment_predischarge") in calls
    assert ("block", "curtailment_negative_window", None) in calls
    assert ctrl._curtailment_runtime_status == "disabled"
    assert ctrl._curtailment_runtime_reason == "disabled"


def test_smart_predischarge_runtime_starts_stops_and_protects_negative_window():
    now = local_now()
    active_pre_slot = PreDischargeSlot(
        now - timedelta(minutes=1), now + timedelta(minutes=10), 0.40
    )
    future_risk = PriceSlot(
        now + timedelta(hours=1), now + timedelta(hours=2), -0.10
    )
    calls = []
    state = SimpleNamespace(state="0.0", attributes={})
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    coordinator = SimpleNamespace(data={"battery_soc": 80.0}, is_available=True, name="b1")
    ctrl = _controller(
        smart_predischarge_enabled=True,
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        coordinators=[coordinator],
        consumption_sensor="sensor.grid",
        _curtailment_plan=CurtailmentPlan(
            status="planned",
            reason="headroom_required",
            risk_slots=[future_risk],
            selected_discharge_slots=[active_pre_slot],
            required_headroom_kwh=3.0,
        ),
        remove_setpoint_override=lambda source: calls.append(("remove_override", source)),
        set_setpoint_override=lambda source, value, priority=0: calls.append(
            ("set_override", source, value, priority)
        ),
        remove_discharge_block=lambda source, coordinator=None: calls.append(
            ("remove_block", source, coordinator)
        ),
        set_discharge_block=lambda source, reason, details=None, coordinator=None: calls.append(
            ("set_block", source, reason, coordinator)
        ),
        _apply_meter_transform=lambda _state: 0.0,
        _curtailment_active=False,
        _curtailment_active_export_target_w=0.0,
    )
    manager = PricingManager(hass, ctrl)
    manager._get_current_price = lambda: 0.30
    manager._curtailment_battery_snapshots = lambda: [
        BatterySnapshot("b1", 80.0, 10.0, 100.0, 10.0, 2000.0)
    ]

    manager.refresh_curtailment_runtime()

    assert any(call[:2] == ("set_override", "curtailment_predischarge") for call in calls)
    assert ctrl._curtailment_runtime_status == "predischarging"

    # The same runtime plan protects the negative window with a net-zero grid
    # target, so domestic load can still be supplied by the battery.
    ctrl._curtailment_plan = CurtailmentPlan(
        status="planned",
        reason="headroom_required",
        risk_slots=[PriceSlot(now - timedelta(minutes=1), now + timedelta(minutes=10), -0.10)],
        selected_discharge_slots=[],
        required_headroom_kwh=3.0,
    )
    manager._get_current_price = lambda: -0.10
    manager.refresh_curtailment_runtime()

    assert ctrl._curtailment_runtime_status == "protected_window"
    assert any(
        call[:2] == ("set_override", "curtailment_negative_window")
        and call[2:] == (0.0, 6)
        for call in calls
    )
    assert not any(
        call[0] == "set_block" and call[1] == "curtailment_negative_window"
        for call in calls
    )

    ctrl.smart_predischarge_enabled = False
    manager.refresh_curtailment_runtime()
    assert ctrl._curtailment_runtime_status == "disabled"
    assert ("remove_override", "curtailment_predischarge") in calls


def test_curtailment_auto_replans_after_headroom_changes():
    now = local_now()
    risk = PriceSlot(now + timedelta(hours=2), now + timedelta(hours=3), -0.10)
    candidate = PriceSlot(now + timedelta(minutes=30), now + timedelta(hours=1, minutes=30), 0.30)
    coordinator = SimpleNamespace(data={"battery_soc": 70.0}, is_available=True, name="b1")
    plan = CurtailmentPlan(
        status="protected",
        reason="headroom_sufficient",
        risk_slots=[risk],
        required_headroom_kwh=4.0,
        current_headroom_kwh=6.0,
    )
    ctrl = _controller(
        smart_predischarge_enabled=True,
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        coordinators=[coordinator],
        _curtailment_plan=plan,
        _curtailment_last_planned_headroom_kwh=6.0,
        _curtailment_last_auto_replan=None,
        _dynamic_pricing_schedule=_schedule([]),
    )
    manager = _mgr(ctrl)
    manager._curtailment_battery_snapshots = lambda: [
        BatterySnapshot("b1", 50.0, 10.0, 100.0, 10.0, 2000.0)
    ]
    manager.get_future_price_slots = lambda: [candidate, risk]
    rebuilt = []
    manager._build_curtailment_plan = lambda slots, reserved, now=None: rebuilt.append(
        (slots, reserved, now)
    )

    assert manager._maybe_rebuild_curtailment_plan(
        plan, manager._curtailment_battery_snapshots(), now
    ) is True
    assert rebuilt and rebuilt[0][0] == [candidate, risk]
    assert ctrl._curtailment_last_auto_replan == now


def test_curtailment_runtime_releases_space_for_underproduction_and_stops_on_excess():
    now = local_now()
    risk = PriceSlot(now + timedelta(minutes=5), now + timedelta(hours=1), -0.10)
    plan = CurtailmentPlan(
        status="protected",
        reason="headroom_sufficient",
        risk_slots=[risk],
        required_headroom_kwh=3.0,
        solar_reserve_remaining_kwh=3.0,
        solar_reserve_by_slot={risk: 3.0},
        solar_forecast_by_slot={risk: 4.0},
        consumption_forecast_by_slot={risk: 0.0},
        headroom_margin_kwh=0.0,
        opportunistic_space_kwh=1.0,
    )
    plan.actual_solar_by_slot = {risk: 2.0}
    ctrl = _controller(
        smart_predischarge_enabled=True,
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        max_charge_capacity=4000.0,
        _curtailment_plan=plan,
    )
    manager = _mgr(ctrl)
    snapshots = [BatterySnapshot("b1", 60.0, 10.0, 100.0, 10.0, 2000.0)]

    manager._update_curtailment_opportunistic_diagnostics(plan, snapshots, now)
    assert plan.solar_reserve_remaining_kwh == pytest.approx(1.5)
    assert plan.opportunistic_space_kwh == pytest.approx(2.5)
    assert plan.opportunistic_charge_reason == "solar_underproduction_released_space"

    plan.actual_solar_by_slot = {risk: 6.0}
    manager._update_curtailment_opportunistic_diagnostics(plan, snapshots, now)
    assert plan.solar_reserve_remaining_kwh == pytest.approx(4.5)
    assert plan.opportunistic_space_kwh == 0.0
    assert plan.opportunistic_charge_reason == "solar_overproduction_reduced_space"


@pytest.mark.parametrize("system_limit_w, expected_w", [(850, 425.0), (0, 800.0)])
def test_curtailment_snapshots_share_the_system_discharge_limit(system_limit_w, expected_w):
    """#1005: the sale and pre-discharge planners sum the snapshots' power, so
    two 800 W batteries under an 850 W system limit must add up to 850 W. A
    blocked battery keeps its own power and takes no share."""
    coords = [
        SimpleNamespace(
            name=name,
            data={"battery_soc": 80.0, "battery_total_energy": 5.12},
            is_available=True,
            rs485_user_disabled=False,
            max_soc=100.0,
        )
        for name in ("b1", "b2", "blocked")
    ]
    ctrl = _controller(
        coordinators=coords,
        _counts_towards_fleet_energy=lambda _c: True,
        _non_responsive=SimpleNamespace(is_excluded=lambda _c: False),
        _is_backup_function_active=lambda _c: False,
        _is_manual_slot_owned=lambda _c: False,
        get_discharge_blockers=lambda c: ["user"] if c.name == "blocked" else [],
        _battery_power_limit=lambda _c, is_charging: 800,
        _effective_discharge_min_soc=lambda _c: (12.0, None),
        _configured_system_limit=lambda is_charging: 0 if is_charging else system_limit_w,
    )

    b1, b2, blocked = _mgr(ctrl)._curtailment_battery_snapshots()

    assert b1.max_discharge_power_w == b2.max_discharge_power_w == pytest.approx(expected_w)
    assert blocked.can_discharge is False
    assert blocked.max_discharge_power_w == 800.0


def test_curtailment_daily_solar_accumulator_releases_space_progressively():
    now = local_now()
    risk = PriceSlot(now + timedelta(minutes=5), now + timedelta(hours=1), -0.10)
    plan = CurtailmentPlan(
        status="protected",
        reason="headroom_sufficient",
        risk_slots=[risk],
        solar_forecast_kwh=4.0,
        solar_reserve_by_slot={risk: 3.0},
        solar_forecast_by_slot={risk: 4.0},
        consumption_forecast_by_slot={risk: 0.0},
    )
    manager = _solar_ctrl(forecast="4.0", produced=1.0, t_start=6.0)
    manager._controller._curtailment_plan = plan
    snapshots = [BatterySnapshot("b1", 60.0, 10.0, 100.0, 10.0, 2000.0)]

    manager._update_curtailment_opportunistic_diagnostics(plan, snapshots, now)

    # The fake tracker says 50% of the forecast should have arrived by now;
    # 1 kWh actual versus 2 kWh expected halves the remaining reserve.
    assert plan.solar_reserve_remaining_kwh == pytest.approx(1.5)
    assert plan.opportunistic_space_kwh == pytest.approx(2.5)
    assert plan.opportunistic_charge_reason == "solar_underproduction_released_space"


def test_remaining_forecast_is_not_scaled_against_daily_solar_accumulator():
    now = local_now()
    risk = PriceSlot(now + timedelta(minutes=5), now + timedelta(hours=1), -0.10)
    plan = CurtailmentPlan(
        status="protected",
        reason="headroom_sufficient",
        risk_slots=[risk],
        solar_forecast_kwh=1.81,
        solar_forecast_is_remaining=True,
        solar_reserve_by_slot={risk: 1.5},
        solar_forecast_by_slot={risk: 1.81},
        consumption_forecast_by_slot={risk: 0.0},
    )
    manager = _solar_ctrl(forecast="20.52", produced=12.34, t_start=6.0)
    snapshots = [BatterySnapshot("b1", 60.0, 10.0, 100.0, 10.0, 2000.0)]

    manager._update_curtailment_opportunistic_diagnostics(plan, snapshots, now)

    assert plan.solar_reserve_remaining_kwh == pytest.approx(1.5)
    assert plan.opportunistic_space_kwh == pytest.approx(2.5)


@pytest.mark.parametrize("export_allowed, exports", [(True, True), (False, False)])
def test_smart_predischarge_runtime_exports_only_when_the_slot_allows_it(
    export_allowed, exports
):
    now = local_now()
    active_pre_slot = PreDischargeSlot(
        now - timedelta(minutes=1), now + timedelta(minutes=10), 0.40,
        export_allowed=export_allowed,
    )
    future_risk = PriceSlot(now + timedelta(hours=1), now + timedelta(hours=2), -0.10)
    calls = []
    state = SimpleNamespace(state="0.0", attributes={})
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: state))
    coordinator = SimpleNamespace(data={"battery_soc": 80.0}, is_available=True, name="b1")
    ctrl = _controller(
        smart_predischarge_enabled=True,
        predictive_charging_enabled=True,
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        predischarge_export_mode=EXPORT_MODE_AUTOMATIC,
        coordinators=[coordinator],
        consumption_sensor="sensor.grid",
        _curtailment_plan=CurtailmentPlan(
            status="planned",
            reason="headroom_required",
            risk_slots=[future_risk],
            selected_discharge_slots=[active_pre_slot],
            required_headroom_kwh=3.0,
        ),
        remove_setpoint_override=lambda source: None,
        set_setpoint_override=lambda source, value, priority=0: calls.append(value),
        remove_discharge_block=lambda source, coordinator=None: None,
        set_discharge_block=lambda source, reason, details=None, coordinator=None: None,
        _apply_meter_transform=lambda _state: 0.0,
        _curtailment_active=False,
        _curtailment_active_export_target_w=0.0,
    )
    manager = PricingManager(hass, ctrl)
    manager._get_current_price = lambda: 0.30
    manager._curtailment_battery_snapshots = lambda: [
        BatterySnapshot("b1", 80.0, 10.0, 100.0, 10.0, 2000.0)
    ]

    manager.refresh_curtailment_runtime()

    assert ctrl._curtailment_runtime_status == "predischarging"
    assert (calls[-1] < 0) is exports


def test_curtailment_export_settings_keep_legacy_compatibility_and_modes():
    legacy_zero = _controller(predischarge_max_export_power_w=0.0)
    legacy_custom = _controller(predischarge_max_export_power_w=750.0)
    automatic = _controller(
        predischarge_export_mode=EXPORT_MODE_AUTOMATIC,
        predischarge_max_export_power_w=750.0,
    )
    custom = _controller(
        predischarge_export_mode=EXPORT_MODE_CUSTOM,
        predischarge_export_limit_w=900.0,
    )

    assert _mgr(legacy_zero)._curtailment_export_settings() == (
        EXPORT_MODE_SELF_CONSUMPTION,
        0.0,
    )
    assert _mgr(legacy_custom)._curtailment_export_settings() == (
        EXPORT_MODE_CUSTOM,
        750.0,
    )
    assert _mgr(automatic)._curtailment_export_settings() == (
        EXPORT_MODE_AUTOMATIC,
        0.0,
    )
    assert _mgr(custom)._curtailment_export_settings() == (
        EXPORT_MODE_CUSTOM,
        900.0,
    )


# ----------------------------------------------------------------------
# Sunrise energy horizon wiring (phase 3)
# ----------------------------------------------------------------------


def test_daily_profile_consumes_energy_horizon_end():
    coordinator = SimpleNamespace(
        driver=_FakeMarstekDriver(),
        data={"battery_soc": 50.0, "battery_total_energy": 10.0},
        min_soc=10.0,
        max_soc=95.0,
    )
    calls = []

    def horizon_end(start):
        end = start + timedelta(days=1, hours=6)
        calls.append((start, end))
        return end

    forecast = ConsumptionForecast(
        7.05,
        [7.05 / INTERVAL_COUNT] * INTERVAL_COUNT,
        "profile",
        True,
    )
    ctrl = SimpleNamespace(
        predictive_charging_enabled=True,
        predictive_charging_overridden=False,
        coordinators=[coordinator],
        _predictive_safety_margin_pct=0.0,
        _predictive_min_soc_floor=0.0,
        _predictive_min_soc_floor_enabled=False,
        _daily_consumption_history=[],
        solar_forecast_sensor=None,
        hass=SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None)),
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(_timezone=lambda: ZoneInfo("UTC")),
            forecast_consumption_between=lambda start, end, **_kwargs: forecast,
            get_dynamic_base_consumption=lambda: None,
        ),
        _pricing_mgr=SimpleNamespace(energy_horizon_end=horizon_end),
    )

    result = asyncio.run(
        ChargeDischargeController._should_activate_grid_charging(
            ctrl,
            solar_forecast_override_kwh=0.0,
        )
    )

    assert calls and calls[0][1] == calls[0][0] + timedelta(days=1, hours=6)
    assert result["avg_consumption_kwh"] == pytest.approx(7.05)


def test_daily_profile_scope_publishes_energy_horizon_end():
    """Phase 4: the daily-profile decision exposes the horizon it planned to."""
    coordinator = SimpleNamespace(
        driver=_FakeMarstekDriver(),
        data={"battery_soc": 50.0, "battery_total_energy": 10.0},
        min_soc=10.0,
        max_soc=95.0,
    )

    def horizon_end(start):
        return start + timedelta(days=1, hours=6)

    forecast = ConsumptionForecast(
        7.05,
        [7.05 / INTERVAL_COUNT] * INTERVAL_COUNT,
        "profile",
        True,
    )
    ctrl = SimpleNamespace(
        predictive_charging_enabled=True,
        predictive_charging_overridden=False,
        coordinators=[coordinator],
        _predictive_safety_margin_pct=0.0,
        _predictive_min_soc_floor=0.0,
        _predictive_min_soc_floor_enabled=False,
        _daily_consumption_history=[],
        solar_forecast_sensor=None,
        hass=SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None)),
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(_timezone=lambda: ZoneInfo("UTC")),
            forecast_consumption_between=lambda start, end, **_kwargs: forecast,
            get_dynamic_base_consumption=lambda: None,
        ),
        _pricing_mgr=SimpleNamespace(energy_horizon_end=horizon_end),
    )

    result = asyncio.run(
        ChargeDischargeController._should_activate_grid_charging(
            ctrl,
            solar_forecast_override_kwh=0.0,
        )
    )

    assert result["consumption_scope"] == "daily_profile"
    assert "energy_horizon_end" in result
    assert result["energy_horizon_end"].hour == 6


def test_remaining_scope_does_not_publish_daily_profile_horizon():
    """Phase 4: the override (``remaining``) path publishes no profile horizon.

    The caller that supplies the override owns the horizon and overwrites this
    key with its own; a daily average on its own covers a calendar day and can
    say nothing about the sunrise horizon.
    """
    ctrl = _controller(
        _daily_consumption_history=[],
        solar_forecast_sensor=None,
        _consumption_tracker=SimpleNamespace(
            get_dynamic_base_consumption=lambda: None,
        ),
        _should_activate_grid_charging=None,
    )
    ctrl.predictive_charging_enabled = True
    ctrl.predictive_charging_overridden = False
    ctrl.coordinators = [
        SimpleNamespace(
            driver=_FakeMarstekDriver(),
            data={"battery_soc": 50.0, "battery_total_energy": 10.0},
            min_soc=10.0,
            max_soc=95.0,
        )
    ]
    ctrl._predictive_safety_margin_pct = 0.0
    ctrl._predictive_min_soc_floor = 0.0
    ctrl._predictive_min_soc_floor_enabled = False
    ctrl.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _entity_id: None))

    result = asyncio.run(
        ChargeDischargeController._should_activate_grid_charging(
            ctrl,
            consumption_override_kwh=5.0,
            solar_forecast_override_kwh=0.0,
        )
    )

    assert result["consumption_scope"] == "remaining"
    assert result["energy_horizon_end"] is None


def test_remaining_rebuilds_keep_the_same_overnight_budget():
    """A later rebuild cannot erase the overnight leg planned in the morning."""
    daily_average = 5.64
    sunrise_hours = 6.0
    morning, _ = PricingManager._project_remaining_consumption(
        5.0 / 60.0,
        0.0,
        daily_average,
        24.0 - 5.0 / 60.0 + sunrise_hours,
    )
    evening, _ = PricingManager._project_remaining_consumption(
        18.0,
        0.0,
        daily_average,
        12.0,
    )

    assert morning == pytest.approx(daily_average * 1.25)
    assert evening == pytest.approx(morning)


def test_nieass_410_balance_needs_the_overnight_charge():
    """#410: 3.48 usable + 2.30 solar no longer stops at 5.64 kWh."""
    daily_consumption = 5.64
    through_sunrise, _ = PricingManager._project_remaining_consumption(
        0.0,
        0.0,
        daily_consumption,
        30.0,
    )
    usable = 3.48
    solar = 2.30

    assert usable + solar >= daily_consumption
    assert through_sunrise - usable - solar == pytest.approx(1.27)


def test_remaining_and_chronological_layers_receive_one_horizon():
    now = datetime(2026, 9, 19, 18, 0)
    horizon = datetime(2026, 9, 20, 6, 30)
    forecast_ends = []
    plan_ends = []

    async def average():
        return 6.0

    async def should_activate(**overrides):
        return {
            "should_charge": False,
            "avg_consumption_kwh": overrides["consumption_override_kwh"],
        }

    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        get_dynamic_base_consumption=average,
        calculate_sunrise=lambda for_date=None: 6.5,
        forecast_consumption_between=lambda start, end, **_kwargs: (
            forecast_ends.append(end)
            or ConsumptionForecast(3.0, [3.0 / INTERVAL_COUNT] * INTERVAL_COUNT, "profile", True)
        ),
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        _should_activate_grid_charging=should_activate,
        _daily_home_energy_date=now.date(),
        _daily_home_energy_kwh=3.0,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: 0.0
    manager._build_chronological_plan_for_horizon = lambda **kwargs: (
        plan_ends.append(kwargs["horizon_end"]) or pricing_engine.ChronologicalPlan()
    )

    asyncio.run(manager._evaluate_remaining_grid_charging(now=now))
    manager._build_chronological_plan(
        now=now,
        slots=[],
        decision_data={},
        price_ceiling=None,
    )

    # The overnight-consumption diagnostic (added for the sunrise horizon)
    # makes a second profile-forecast call scoped to the overnight leg; both
    # calls still resolve to the same horizon end.
    assert forecast_ends == [horizon, horizon]
    assert plan_ends == [horizon]


def test_evaluate_remaining_publishes_horizon_and_overnight_kwh_profile_branch():
    """Phase 4: the profile branch reports the overnight-only leg separately."""
    now = datetime(2026, 9, 19, 20, 0)
    horizon = datetime(2026, 9, 20, 6, 30)

    async def get_average_consumption():
        return 6.0

    async def should_activate(**overrides):
        return {"should_charge": False}

    def forecast_between(start, end, **_kwargs):
        if start.hour == 0 and start.minute == 0:
            # Overnight-only leg (midnight -> horizon).
            return ConsumptionForecast(
                1.5, [1.5 / INTERVAL_COUNT] * INTERVAL_COUNT, "profile", True
            )
        # Full remaining window (now -> horizon).
        return ConsumptionForecast(
            4.0, [4.0 / INTERVAL_COUNT] * INTERVAL_COUNT, "profile", True
        )

    ctrl = _controller(
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(_timezone=lambda: None),
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.5,
            forecast_consumption_between=forecast_between,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: 0.0
    manager.energy_horizon_end = lambda _now: horizon

    decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert decision["consumption_scope"] == "remaining_profile"
    assert decision["energy_horizon_end"] == horizon
    assert decision["overnight_consumption_kwh"] == pytest.approx(1.5)


def test_evaluate_remaining_overnight_leg_covers_every_forecast_source():
    """A source other than the learned profile still reports its overnight leg.

    ``vacation_baseline`` (and a ``legacy_daily`` forecast without a warm
    accumulator) takes its total straight from the forecast over the whole
    horizon, so the overnight leg is the same forecast sliced — not zero.
    """
    now = datetime(2026, 9, 19, 20, 0)
    horizon = datetime(2026, 9, 20, 6, 30)

    async def get_average_consumption():
        return 6.0

    async def should_activate(**overrides):
        return {"should_charge": False}

    def forecast_between(start, end, **_kwargs):
        energy = 1.2 if (start.hour == 0 and start.minute == 0) else 3.4
        return ConsumptionForecast(
            energy,
            [energy / INTERVAL_COUNT] * INTERVAL_COUNT,
            "vacation_baseline",
            True,
        )

    ctrl = _controller(
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(_timezone=lambda: None),
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.5,
            forecast_consumption_between=forecast_between,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: 0.0
    manager.energy_horizon_end = lambda _now: horizon

    decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert decision["remaining_consumption_kwh"] == pytest.approx(3.4)
    assert decision["overnight_consumption_kwh"] == pytest.approx(1.2)


def test_evaluate_remaining_publishes_horizon_and_overnight_kwh_legacy_daily_branch():
    """Phase 4: the legacy-daily fallback reuses its inline overnight figure."""
    async def get_average_consumption():
        return 20.0

    async def should_activate(**overrides):
        return {"should_charge": False}

    forecast = SimpleNamespace(
        energy_kwh=15.0,
        source="legacy_daily",
        coverage_ratio=0.0,
        total_days=2,
        fallback_reason="insufficient_days",
    )
    now = datetime(2026, 8, 11, 12, 0)
    ctrl = _controller(
        _daily_home_energy_date=now.date(),
        _daily_home_energy_kwh=15.0,
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(_timezone=lambda: None),
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.0,
            forecast_consumption_between=lambda *_args, **_kwargs: forecast,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now_h: 0.0

    decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert decision["consumption_scope"] == "remaining_fallback"
    assert decision["energy_horizon_end"] == datetime(2026, 8, 12, 6, 0)
    # historical_rate (20.0 / 24h) * overnight_window_hours (6.0h)
    assert decision["overnight_consumption_kwh"] == pytest.approx(5.0)


def test_evaluate_remaining_publishes_horizon_and_overnight_kwh_projection_branch():
    """Phase 4: the no-profile projection branch derives the same overnight leg."""
    async def get_average_consumption():
        return 6.0

    async def should_activate(**overrides):
        return {"should_charge": False}

    now = datetime(2026, 8, 11, 0, 0)
    ctrl = _controller(
        solar_forecast_remaining_sensor=None,
        solar_forecast_sensor=None,
        _consumption_tracker=SimpleNamespace(
            consumption_profile=None,
            get_dynamic_base_consumption=get_average_consumption,
            calculate_sunrise=lambda for_date=None: 6.0,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: 0.0

    decision = asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert decision["consumption_scope"] == "remaining"
    assert decision["energy_horizon_end"] == datetime(2026, 8, 12, 6, 0)
    # historical_rate (6.0 / 24h) * overnight_window_hours (6.0h)
    assert decision["overnight_consumption_kwh"] == pytest.approx(1.5)


def test_price_horizon_uses_control_end_and_twelve_hour_extension(monkeypatch):
    now = datetime(2026, 9, 19, 18, 0)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)
    control_end = datetime(2026, 9, 20, 2, 0)
    captured = []

    async def no_charge():
        return {
            "should_charge": False,
            "avg_soc": 50.0,
            "energy_deficit_kwh": 0.0,
            "avg_consumption_kwh": 0.0,
        }

    ctrl = _controller(
        config_entry=SimpleNamespace(data={}, options={}),
        solar_forecast_sensor=None,
        _should_activate_grid_charging=no_charge,
        _dp_eval_retry_count=0,
    )
    manager = _mgr(ctrl)
    manager.energy_horizon_end = lambda _now: control_end
    manager._maybe_refresh_service_prices = _async_noop
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: (
        captured.append(horizon_end) or []
    )
    manager._build_chronological_plan = lambda **_kwargs: None
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan()
    manager._send_dynamic_pricing_notification = _async_noop

    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
        )
    )
    asyncio.run(
        manager._evaluate_dynamic_pricing(
            horizon=DynamicPricingEvaluationHorizon.DAILY,
            extended_horizon=True,
        )
    )

    # _evaluate_dynamic_pricing also checks _prices_reach_beyond_today (Phase
    # 5), which parses with its own beyond-today horizon. Only once: that
    # check's cache key is unchanged on the second call (same fixed `now`),
    # so the cache absorbs it and only the two horizon-under-test calls repeat.
    beyond_today_horizon = datetime(2026, 9, 21, 0, 0)
    assert captured == [beyond_today_horizon, control_end, now + timedelta(hours=12)]


def test_control_horizon_persists_but_dashboard_projection_does_not():
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 9, 19, 18, 0, tzinfo=madrid)
    shape = [0.25] * INTERVAL_COUNT
    forecast = ConsumptionForecast(12.5, shape, "profile", True)
    tracker = SimpleNamespace(
        consumption_profile=SimpleNamespace(),
        calculate_sunrise=lambda for_date=None: 6.0,
        forecast_consumption_between=lambda *_args, **_kwargs: forecast,
    )
    ctrl = _controller(
        _consumption_tracker=tracker,
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
        _last_chronological_diagnostics=None,
    )
    manager = PricingManager(
        SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Madrid")), ctrl
    )
    manager._solar_timeline_input = lambda *_args, **_kwargs: SolarForecastInput(
        0.0, "none"
    )

    control = manager._build_chronological_plan(
        now=now,
        slots=[],
        decision_data={"avg_consumption_kwh": 12.5},
        price_ceiling=None,
        diagnostic_only=True,
    )
    saved = copy.deepcopy(ctrl._last_chronological_diagnostics)
    projection = manager.build_extended_chronological_projection(
        now=now,
        slots=[],
        base_decision_data={"avg_consumption_kwh": 18.5},
        price_ceiling=None,
        horizon_end=now.replace(hour=0, minute=0) + timedelta(days=1, hours=12),
    )

    assert control is not None
    assert saved is not None
    assert projection.plan is not None
    assert ctrl._last_chronological_diagnostics == saved


def test_midnight_reset_retains_post_midnight_slots(monkeypatch):
    now = datetime(2026, 9, 20, 0, 10)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(pricing_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(pricing_engine, "local_now", FixedDateTime.now)
    expired = PriceSlot(now - timedelta(hours=2), now - timedelta(hours=1), 0.20)
    retained = PriceSlot(now + timedelta(minutes=20), now + timedelta(hours=1), 0.10)
    schedule = pricing_engine.DynamicPricingSchedule(
        hours_needed=2.0,
        selected_slots=[expired, retained],
        average_price=0.15,
        estimated_cost=0.30,
        total_available_slots=2,
        evaluation_time=now - timedelta(hours=4),
        energy_deficit_kwh=2.0,
        slot_energy_targets_kwh={expired: 1.0, retained: 1.0},
    )
    ctrl = _controller(
        _dynamic_pricing_schedule=schedule,
        _dynamic_pricing_evaluated_date=now.date() - timedelta(days=1),
        _dp_eval_retry_count=0,
        _current_price_slot_active=False,
        _dp_pre_evaluated_slots={},
        _dp_pre_evaluated_purposes={},
        _dp_completed_slots=set(),
        _active_dynamic_slot_purpose=None,
        _dp_arbitrage_ceiling=None,
        _dp_last_eval_soc=None,
        _dp_last_eval_excluded_claim_kwh=None,
        _dp_excluded_demand_reeval_at=None,
        _dp_excluded_demand_reeval_step=0,
        _dp_last_eval_solar_remaining_kwh=None,
        _dp_last_eval_solar_produced_kwh=None,
        _dp_solar_forecast_reeval_at=None,
        _dp_config_dirty=False,
        predictive_charging_overridden=True,
        grid_charging_active=False,
        _predictive_charge_suspended_for_demand=False,
    )
    manager = _mgr(ctrl)
    manager._maybe_refresh_service_prices = _async_noop
    manager._check_dp_pre_slot_reevaluation = _async_noop
    manager._is_evening_reevaluation_time = lambda: False
    manager._is_dp_soc_drop_reeval = lambda: False
    manager._is_excluded_demand_reeval = lambda _now: False
    manager._is_solar_forecast_reeval = lambda _now: False
    manager._refresh_surplus_hold_plan = _async_noop
    manager._reset_predictive_demand_runtime = lambda: None
    manager.clear_curtailment_runtime = lambda _reason: None
    manager._clear_surplus_hold = lambda _reason: None

    asyncio.run(manager.handle_dynamic_pricing_predictive_charging())

    assert schedule.selected_slots == [retained]
    assert schedule.slot_energy_targets_kwh == {retained: 1.0}
    assert ctrl._dynamic_pricing_schedule is schedule
    assert ctrl._dynamic_pricing_evaluated_date is None


def test_time_slot_without_next_window_keeps_midnight_horizon():
    # #611: Time Slot without a next window falls back to midnight.
    mode = PREDICTIVE_MODE_TIME_SLOT
    now = datetime(2026, 9, 19, 12, 0)
    captured = []
    ctrl = _controller(
        predictive_charging_mode=mode,
        _consumption_tracker=SimpleNamespace(consumption_profile=SimpleNamespace()),
    )
    manager = _mgr(ctrl)

    async def remaining(*, now=None, horizon_end=None):
        captured.append(horizon_end)
        return {}

    manager._evaluate_remaining_grid_charging = remaining

    asyncio.run(manager._current_horizon_grid_charging_decision(now=now))

    assert captured == [datetime(2026, 9, 20, 0, 0)]


ALL_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _window(start, end, days=ALL_DAYS):
    return {
        "start_time": f"{start}:00",
        "end_time": f"{end}:00",
        "days": list(days),
        "enabled": True,
    }


def _ts_manager(windows, forecast=None):
    """Time Slot manager; sunrise 07:30; flat 1 kWh/h consumption profile."""
    def forecast_between(start, end, **_kwargs):
        hours = (end - start).total_seconds() / 3600.0
        return ConsumptionForecast(
            hours, [hours / INTERVAL_COUNT] * INTERVAL_COUNT, "profile", True
        )

    async def average():
        return 24.0

    async def should_activate(**overrides):
        return {"should_charge": False}

    ctrl = _controller(
        predictive_charging_mode=PREDICTIVE_MODE_TIME_SLOT,
        charging_time_slots=windows,
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(_timezone=lambda: None),
            get_dynamic_base_consumption=average,
            calculate_sunrise=lambda for_date=None: 7.5,
            forecast_consumption_between=forecast_between,
        ),
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: 0.0
    return manager


def _balance(manager, now):
    return asyncio.run(manager._current_horizon_grid_charging_decision(now=now))


# 2026-09-19 is a Saturday.
@pytest.mark.parametrize(
    ("windows", "now", "expected"),
    [
        # 1. two daily windows, inside 12-16: up to tomorrow 02:00.
        (
            [_window("02:00", "06:00"), _window("12:00", "16:00")],
            datetime(2026, 9, 19, 12, 30),
            datetime(2026, 9, 20, 2, 0),
        ),
        # 2. inside 02-06: up to today 12:00.
        (
            [_window("02:00", "06:00"), _window("12:00", "16:00")],
            datetime(2026, 9, 19, 3, 0),
            datetime(2026, 9, 19, 12, 0),
        ),
        # 3. single window: its own next day does not count -> midnight.
        ([_window("02:00", "06:00")], datetime(2026, 9, 19, 3, 0),
         datetime(2026, 9, 20, 0, 0)),
        # 4a. A daily 12-16, B Mondays 02-06; Sunday 12:30 -> Monday 02:00.
        (
            [_window("12:00", "16:00"), _window("02:00", "06:00", ["mon"])],
            datetime(2026, 9, 20, 12, 30),
            datetime(2026, 9, 21, 2, 0),
        ),
        # 4b. Monday 12:30: next B is next Monday, past the sunrise bound.
        (
            [_window("12:00", "16:00"), _window("02:00", "06:00", ["mon"])],
            datetime(2026, 9, 21, 12, 30),
            datetime(2026, 9, 22, 7, 30),
        ),
        # 5a. overnight 22-06 + 12-16, at 12:30 -> 22:00 today.
        (
            [_window("22:00", "06:00"), _window("12:00", "16:00")],
            datetime(2026, 9, 19, 12, 30),
            datetime(2026, 9, 19, 22, 0),
        ),
        # 5b. inside 22-06 at 23:00: next is 12:00 tomorrow, bounded by sunrise.
        (
            [_window("22:00", "06:00"), _window("12:00", "16:00")],
            datetime(2026, 9, 19, 23, 0),
            datetime(2026, 9, 20, 7, 30),
        ),
    ],
)
def test_time_slot_balance_horizon_is_next_window(windows, now, expected):
    manager = _ts_manager(windows)
    decision = _balance(manager, now)
    assert decision["energy_horizon_end"] == expected
    # The balance covers exactly [now, horizon): nothing counted twice
    # across midnight.
    hours = (expected - now).total_seconds() / 3600.0
    assert decision["remaining_consumption_kwh"] == pytest.approx(hours)


@pytest.mark.parametrize(
    ("now", "horizon"),
    [
        (datetime(2026, 9, 19, 12, 30), datetime(2026, 9, 20, 2, 0)),
        (datetime(2026, 9, 19, 3, 0), datetime(2026, 9, 19, 12, 0)),
    ],
)
def test_time_slot_plan_uses_the_balance_horizon(now, horizon):
    manager = _ts_manager([_window("02:00", "06:00"), _window("12:00", "16:00")])
    seen = []

    def build(**kwargs):
        seen.append((kwargs["horizon_end"], kwargs["slots"]))
        return None

    manager._build_chronological_plan_for_horizon = build
    decision = _balance(manager, now)
    manager._apply_time_slot_chronological_plan(decision, now=now)

    assert seen[0][0] == decision["energy_horizon_end"] == horizon
    assert seen[0][1] == manager._time_slot_price_slots_for_horizon(now, horizon)
    assert seen[0][1]


@pytest.mark.parametrize(
    ("windows", "now", "expected"),
    [
        # (a) no active window: the upcoming one is the reference.
        (
            [_window("02:00", "06:00"), _window("12:00", "16:00")],
            datetime(2026, 9, 19, 23, 0),
            datetime(2026, 9, 20, 7, 30),
        ),
        (
            [_window("02:00", "06:00"), _window("12:00", "16:00")],
            datetime(2026, 9, 19, 10, 0),
            datetime(2026, 9, 20, 2, 0),
        ),
        # (a) a single window still has no next one: midnight.
        ([_window("02:00", "06:00")], datetime(2026, 9, 19, 23, 0),
         datetime(2026, 9, 20, 0, 0)),
        # (b) a window starting exactly where the active one ends counts.
        (
            [_window("02:00", "06:00"), _window("06:00", "08:00")],
            datetime(2026, 9, 19, 3, 0),
            datetime(2026, 9, 19, 6, 0),
        ),
    ],
)
def test_time_slot_horizon_reference_window_and_adjacency(windows, now, expected):
    decision = _balance(_ts_manager(windows), now)
    assert decision["energy_horizon_end"] == expected


def _solar_fraction(hour):
    return min(1.0, max(0.0, (hour - 8.0) / 16.0))


def test_time_slot_balance_counts_only_solar_before_the_horizon():
    # 03:00, horizon 12:00: only the morning share of the 6 kWh remaining
    # today (F(12) = 0.25 of the day) is available before the next window.
    manager = _ts_manager([_window("02:00", "06:00"), _window("12:00", "16:00")])
    manager._remaining_solar_today_kwh = lambda _now: 6.0
    manager._curtailment_forecast_model = lambda _now: (6.0, _solar_fraction, 0.0)
    seen = []

    async def should_activate(**overrides):
        seen.append(overrides)
        return {"should_charge": False}

    manager._controller._should_activate_grid_charging = should_activate
    decision = _balance(manager, datetime(2026, 9, 19, 3, 0))

    assert seen[0]["solar_forecast_override_kwh"] == pytest.approx(1.5)
    assert decision["remaining_solar_kwh"] == pytest.approx(1.5)


def test_time_slot_balance_solar_uses_dated_periods_before_the_horizon():
    manager = _ts_manager([_window("02:00", "06:00"), _window("12:00", "16:00")])
    day = datetime(2026, 9, 19, tzinfo=ZoneInfo("UTC"))
    periods = (
        SolarForecastPeriod(day + timedelta(hours=6), day + timedelta(hours=12), 1.0),
        SolarForecastPeriod(day + timedelta(hours=12), day + timedelta(hours=18), 5.0),
    )
    manager._remaining_solar_today_kwh = lambda _now: 6.0
    manager._read_remaining_solar_input = lambda **_kw: SimpleNamespace(
        remaining_kwh=6.0,
        periods=periods,
        source="remaining",
        original_source="remaining",
        conversion=None,
    )
    seen = []

    async def should_activate(**overrides):
        seen.append(overrides)
        return {"should_charge": False}

    manager._controller._should_activate_grid_charging = should_activate
    _balance(manager, datetime(2026, 9, 19, 3, 0))

    assert seen[0]["solar_forecast_override_kwh"] == pytest.approx(1.0)


def test_solar_is_not_trimmed_when_the_horizon_passes_midnight():
    # Dynamic Pricing and the 23:00 Time Slot case: horizon after midnight.
    manager = _ts_manager([_window("22:00", "06:00"), _window("12:00", "16:00")])
    manager._remaining_solar_today_kwh = lambda _now: 6.0
    manager._curtailment_forecast_model = lambda _now: (6.0, _solar_fraction, 0.0)
    seen = []

    async def should_activate(**overrides):
        seen.append(overrides)
        return {"should_charge": False}

    manager._controller._should_activate_grid_charging = should_activate
    _balance(manager, datetime(2026, 9, 19, 23, 0))

    assert seen[0]["solar_forecast_override_kwh"] == pytest.approx(6.0)


def test_realtime_price_horizon_is_the_next_sunrise():
    manager = _ts_manager([])
    manager._controller.predictive_charging_mode = PREDICTIVE_MODE_REALTIME_PRICE
    decision = _balance(manager, datetime(2026, 9, 19, 14, 0))
    assert decision["energy_horizon_end"] == datetime(2026, 9, 20, 7, 30)


def test_time_slot_evening_peak_and_night_load_are_charged_in_the_window():
    # At 12:30 the balance sees demand through 02:00 tomorrow (13.5 h), not
    # just until midnight (11.5 h).
    manager = _ts_manager([_window("02:00", "06:00"), _window("12:00", "16:00")])
    decision = _balance(manager, datetime(2026, 9, 19, 12, 30))
    assert decision["remaining_consumption_kwh"] == pytest.approx(13.5)


def test_soc_drop_at_0300_counts_today_and_the_next_overnight_leg():
    now = datetime(2026, 9, 20, 3, 0)
    calls = []

    async def average():
        return 6.0

    async def should_activate(**overrides):
        calls.append(overrides)
        return {"should_charge": False}

    ctrl = _controller(
        _consumption_tracker=SimpleNamespace(
            get_dynamic_base_consumption=average,
            calculate_sunrise=lambda for_date=None: 6.0,
        ),
        _daily_home_energy_date=now.date(),
        _daily_home_energy_kwh=0.75,
        _should_activate_grid_charging=should_activate,
    )
    manager = _mgr(ctrl)
    manager._remaining_solar_today_kwh = lambda _now: 10.0

    asyncio.run(manager._evaluate_remaining_grid_charging(now=now))

    assert calls == [
        {
            "consumption_override_kwh": pytest.approx(6.75),
            "solar_forecast_override_kwh": 10.0,
        }
    ]


# ----------------------------------------------------------------------
# _contracted_charge_ceiling (issue #502)
# ----------------------------------------------------------------------

@pytest.mark.parametrize("overrides", [
    {"capacity_protection_enabled": True},
    {"capacity_protection_enabled": False},
    {},  # peak shaving not configured at all
])
def test_charge_ceiling_is_the_contracted_power(overrides):
    # max_contracted_power is the single grid import cap (#506), so every
    # charge-power estimate plans against it whether peak shaving is on or off.
    manager = _mgr(_controller(max_contracted_power=5000, **overrides))

    assert manager._contracted_charge_ceiling() == 5000


def test_excluded_demand_reeval_yesterdays_long_wait_does_not_block_today():
    """P7: yesterday's re-plans must not block today's.

    No daily count is kept: the longest wait is an hour, whichever day it
    started on.
    """
    yesterday = _CLAIM_NOW - timedelta(days=1)
    ctrl = _claim_ctrl(
        0.0,
        7.0,
        _dp_excluded_demand_reeval_step=2,
        _dp_excluded_demand_reeval_at=yesterday,
    )

    assert _claim_mgr(ctrl)._is_excluded_demand_reeval(_CLAIM_NOW) is True


# ----------------------------------------------------------------------
# Planner fallback visibility (B9)
# ----------------------------------------------------------------------

def _planner_fallback_rig(monkeypatch):
    """Manager whose chronological builder fails while ``state['fail']`` is set."""
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 8, 24, 10, 0, tzinfo=madrid)
    shape = [0.0] * INTERVAL_COUNT
    forecast = ConsumptionForecast(1.0, shape, "profile", True)
    state = {"fail": True}

    def forecast_between(*_args, **_kwargs):
        if state["fail"]:
            raise ValueError("boom " + "x" * 300)
        return forecast

    ctrl = _controller(
        _consumption_tracker=SimpleNamespace(
            consumption_profile=SimpleNamespace(),
            forecast_consumption_between=forecast_between,
        ),
        solar_profile_mode="off",
        _predictive_safety_margin_pct=0.0,
        coordinators=[],
        _is_battery_manual_owned=lambda _coordinator: False,
        max_contracted_power=0.0,
        max_charge_capacity=0.0,
        hass=SimpleNamespace(),
        config_entry=SimpleNamespace(entry_id="abc123"),
    )
    created: list = []
    deleted: list = []
    fake_ir = SimpleNamespace(
        IssueSeverity=SimpleNamespace(ERROR="error"),
        async_create_issue=lambda hass, domain, issue_id, **kw: created.append(
            (issue_id, kw)
        ),
        async_delete_issue=lambda hass, domain, issue_id: deleted.append(issue_id),
    )
    monkeypatch.setattr(pricing_engine, "ir", fake_ir)
    manager = _mgr(ctrl)

    def build():
        decision_data = {
            "avg_consumption_kwh": 1.0,
            "solar_forecast_input": SolarForecastInput(0.0, "none"),
        }
        plan = manager._build_chronological_plan_for_horizon(
            now=now,
            slots=[],
            decision_data=decision_data,
            price_ceiling=None,
            diagnostic_only=True,
            horizon_end=now + timedelta(hours=6),
            persist_diagnostics=False,
        )
        return plan, decision_data

    return state, build, created, deleted


def test_planner_fallback_raises_repair_issue_and_logs_error_once(
    monkeypatch, caplog
):
    _state, build, created, _deleted = _planner_fallback_rig(monkeypatch)

    with caplog.at_level("DEBUG", logger=pricing_engine._LOGGER.name):
        plan, decision_data = build()
        errors_first = [r for r in caplog.records if r.levelname == "ERROR"]
        caplog.clear()
        build()
        errors_second = [r for r in caplog.records if r.levelname == "ERROR"]

    # The fallback outcome itself is unchanged.
    assert plan is None
    assert decision_data["chronological_planning_active"] is False
    assert decision_data["chronological_plan_reason"].startswith("fallback: boom")

    assert len(errors_first) == 1
    assert errors_second == []
    assert len(created) == 1
    issue_id, kwargs = created[0]
    assert issue_id == "planner_fallback_abc123"
    assert kwargs["translation_key"] == "planner_fallback"
    assert kwargs["is_fixable"] is False
    assert kwargs["is_persistent"] is False
    error = kwargs["translation_placeholders"]["error"]
    assert error.startswith("ValueError: boom")
    assert len(error) == 200


def test_planner_recovery_deletes_the_issue_once(monkeypatch):
    state, build, created, deleted = _planner_fallback_rig(monkeypatch)

    build()
    assert len(created) == 1 and deleted == []

    state["fail"] = False
    plan, _ = build()
    assert plan is not None
    assert deleted == ["planner_fallback_abc123"]

    build()
    assert deleted == ["planner_fallback_abc123"]


# ----------------------------------------------------------------------
# per-day automatic discharge price references
# ----------------------------------------------------------------------

def test_automatic_discharge_reference_uses_each_days_published_average():
    manager = _mgr(_controller())
    now = datetime(2026, 12, 23, 16, 0)
    tomorrow = now.date() + timedelta(days=1)
    calls = []

    def average(day_start):
        calls.append(day_start)
        return 0.12

    manager._whole_day_average_price = average
    reference = manager._dp_price_discharge_references(now, 0.24)

    assert reference(now.date()) == pytest.approx(0.24)
    assert reference(tomorrow) == pytest.approx(0.12)
    assert reference(tomorrow) == pytest.approx(0.12)
    assert calls == [datetime(2026, 12, 24)]


def test_automatic_discharge_reference_falls_back_when_day_average_missing():
    manager = _mgr(_controller())
    now = datetime(2026, 12, 23, 16, 0)
    manager._whole_day_average_price = lambda _day_start: None
    reference = manager._dp_price_discharge_references(now, 0.24)

    assert reference(now.date() + timedelta(days=1)) == pytest.approx(0.24)


def test_fixed_discharge_threshold_is_used_for_every_day():
    manager = _mgr(_controller(discharge_price_threshold=0.30))
    now = datetime(2026, 12, 23, 16, 0)
    manager._whole_day_average_price = lambda _day_start: 0.12
    reference = manager._dp_price_discharge_references(now, 0.30)

    assert reference(now.date() + timedelta(days=1)) == pytest.approx(0.30)


def test_plan_price_blocks_use_published_daily_average_when_horizon_ends_at_noon():
    manager = _mgr(_controller())
    now = datetime(2026, 12, 23, 16, 0)
    tomorrow = datetime(2026, 12, 24)
    slots = [
        PriceSlot(tomorrow + timedelta(hours=hour),
                  tomorrow + timedelta(hours=hour + 1), price)
        for hour, price in ((0, 0.10), (6, 0.20), (12, 0.25), (18, 0.05))
    ]
    manager._whole_day_average_price = lambda day_start: (
        0.15 if day_start.date() == tomorrow.date() else 0.30
    )
    manager.get_future_price_slots = lambda horizon_end=None: [
        slot for slot in slots if slot.start < horizon_end
    ]

    noon_blocks = manager._dp_blocked_price_slots(
        now, tomorrow + timedelta(hours=12), 0.30
    )
    full_day_blocks = manager._dp_blocked_price_slots(
        now, tomorrow + timedelta(days=1), 0.30
    )

    assert [slot.start for slot in noon_blocks] == [slots[0].start]
    assert [slot.start for slot in full_day_blocks] == [
        slots[0].start, slots[3].start
    ]
    # The same morning prices get the same discharge decision even when the
    # plan horizon is shortened to noon.
    assert [slot.start for slot in noon_blocks] == [
        slot.start for slot in full_day_blocks if slot.start < tomorrow + timedelta(hours=12)
    ]


@pytest.mark.parametrize("prices_missing", [False, True])
def test_the_last_evaluation_time_is_kept_without_a_charge_but_not_without_prices(prices_missing):
    """D#1105: with no charge there is no schedule, so the time lives apart.
    A run that needs prices and has none is retried: it checked nothing."""
    from homeassistant.util import dt as dt_util

    now = datetime(2026, 12, 25, 16, 59)

    async def remaining_decision(*, now=None):
        return {
            "should_charge": prices_missing,
            "avg_soc": 50.0,
            "energy_deficit_kwh": 2.0 if prices_missing else 0.0,
            "avg_consumption_kwh": 0.0,
        }

    async def no_op(*_args, **_kwargs):
        return None

    ctrl = _controller(
        config_entry=SimpleNamespace(
            data={CONF_SOLAR_FORECAST_REMAINING_SENSOR: "sensor.remaining"},
            options={},
        ),
        solar_forecast_remaining_sensor=None,
        solar_forecast_sensor=None,
        _dp_eval_retry_count=0,
        _dp_last_eval_at=None,
    )
    manager = _mgr(ctrl)
    manager._now = lambda: now
    manager._evaluate_remaining_grid_charging = remaining_decision
    manager._maybe_refresh_service_prices = no_op
    manager._parse_price_data = lambda horizon_end=None, **_kwargs: []
    manager._build_curtailment_plan = lambda *_args, **_kwargs: CurtailmentPlan(
        status="no_risk", reason="none"
    )
    manager._send_dynamic_pricing_notification = no_op
    manager._build_chronological_plan = lambda **_kwargs: None

    asyncio.run(
        manager._evaluate_dynamic_pricing(horizon=DynamicPricingEvaluationHorizon.REMAINING)
    )

    # With a time zone: the panel's browser may be in another one.
    assert ctrl._dp_last_eval_at == (None if prices_missing else dt_util.as_local(now))
