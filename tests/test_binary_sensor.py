"""Tests for system-level binary sensor diagnostics."""
from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

from custom_components.omnibattery.binary_sensor import (
    CurtailmentStatusSensor,
    PredictiveChargingStatusSensor,
)
from custom_components.omnibattery.pricing import CurtailmentPlan


def _sensor(*, runtime_status: str, plan: CurtailmentPlan | None):
    controller = SimpleNamespace(
        smart_predischarge_enabled=True,
        _curtailment_runtime_status=runtime_status,
        _curtailment_runtime_reason="test",
        _curtailment_active_export_target_w=0.0,
        negative_injection_threshold=0.0,
        _curtailment_plan=plan,
    )
    return CurtailmentStatusSensor(None, None, controller)


def test_curtailment_attributes_expose_external_inverter_signal():
    plan = CurtailmentPlan(
        status="shortfall",
        reason="insufficient_pre_discharge_power_or_slots",
        required_headroom_kwh=4.0,
        current_headroom_kwh=2.5,
        shortfall_kwh=1.5,
    )

    attrs = _sensor(runtime_status="protected_window", plan=plan).extra_state_attributes

    assert attrs["protected_window_active"] is True
    assert attrs["headroom_deficit_kwh"] == 1.5
    assert attrs["inverter_curtailment_required"] is True


def test_curtailment_signal_is_unknown_without_safe_plan():
    attrs = _sensor(runtime_status="fail_safe", plan=None).extra_state_attributes

    assert attrs["protected_window_active"] is False
    assert attrs["inverter_curtailment_required"] is None


def test_with_the_plan_deciding_the_windows_and_slots_are_the_plan_s():
    from datetime import timedelta

    from custom_components.omnibattery.infra.clock import local_now
    from custom_components.omnibattery.pricing import PriceSlot
    from custom_components.omnibattery.pricing.engine import PlanRoom

    t = local_now() + timedelta(hours=1)
    order = PriceSlot(t, t + timedelta(minutes=15), 0.30)
    risk = PriceSlot(t + timedelta(hours=2), t + timedelta(hours=2, minutes=15), -0.05)
    module = CurtailmentPlan(status="no_risk", reason="no_negative_injection_window")
    sensor = _sensor(runtime_status="planned", plan=module)
    room = PlanRoom({order: (2.5, -1.0)}, frozenset({risk}), {risk: 1.0})
    sensor.controller._pricing_mgr = SimpleNamespace(_plan_room=lambda: room)
    attrs = sensor.extra_state_attributes
    assert attrs["decided_by"] == "plan"
    assert attrs["next_window"] == risk.start.isoformat()
    assert [x["start"] for x in attrs["risk_slots"]] == [risk.start.isoformat()]
    assert attrs["selected_discharge_slots"] == [
        {"start": order.start.isoformat(), "end": order.end.isoformat(), "price": 0.30, "power_w": 2500}
    ]


def test_predictive_attributes_omit_redundant_fields():
    controller = SimpleNamespace(
        _daily_consumption_history=[(date(2026, 8, 16), 7.5)],
        _daily_solar_energy_date=None,
        _daily_solar_forecast_initial_date=None,
        _daily_solar_forecast_initial_kwh=None,
        _dynamic_pricing_schedule=None,
        _household_accumulator_date=date(2026, 8, 17),
        _household_energy_accumulator=3.25,
        _last_decision_data={
            "grid_charge_kwh": 4.0,
            "min_reserve_kwh": 2.0,
            "planned_grid_charge_kwh": 1.5,
            "consumption_accumulator_ready": True,
            "consumption_accumulator_source": "daily_home_energy",
        },
        _last_chronological_diagnostics={
            "chronological_source": "profile",
            "solar_timeline_source": "learned",
            "solar_timeline_effective_kwh": 3.2,
            "solar_profile_mature": True,
            "solar_profile_days": 12,
            "solar_profile_coverage_ratio": 0.84,
            "minimum_projected_energy_kwh": 1.7,
            "minimum_projected_soc": 28.5,
            "chronological_plan_reason": "ok",
        },
        _predictive_charge_target_soc=None,
        _pricing_mgr=None,
        charging_time_slots=[],
        coordinators=[],
        last_evaluation_soc=42.0,
        max_contracted_power=7000,
        predictive_charging_mode="time_slot",
        predictive_charging_overridden=False,
        solar_forecast_diagnostic_source="remaining_sensor",
        solar_forecast_remaining_sensor="sensor.solar_remaining",
        solar_forecast_sensor=None,
        solar_forecast_source="remaining",
        _is_in_predictive_charging_slot=lambda: False,
    )

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["solar_forecast_source"] == "remaining"
    assert attrs["household_consumption_full_day_kwh"] == 3.25
    assert attrs["daily_consumption_history"] == [("2026-08-16", 7.5)]
    assert attrs["planned_grid_charge_kwh"] == 1.5
    assert attrs["consumption_accumulator_source"] == "daily_home_energy"
    assert attrs["chronological_planning_active"] is False
    assert attrs["chronological_source"] == "profile"
    assert attrs["solar_timeline_source"] == "learned"
    assert attrs["solar_profile_days"] == 12
    assert attrs["minimum_projected_soc"] == 28.5
    assert "solar_shadow_selected_source" not in attrs

    redundant = {
        "consumption_accumulator_ready",
        "grid_charge_kwh",
        "history_days",
        "household_consumption_battery_window_kwh",
        "min_reserve_kwh",
        "solar_forecast_diagnostic_source",
        "solar_production_today_kwh",
    }
    assert redundant.isdisjoint(attrs)


def _predictive_controller(*, decision, chronological):
    """Controller stub for the predictive-charging status attributes."""
    return SimpleNamespace(
        _daily_consumption_history=[],
        _daily_solar_energy_date=None,
        _daily_solar_forecast_initial_date=None,
        _daily_solar_forecast_initial_kwh=None,
        _dynamic_pricing_schedule=None,
        _household_accumulator_date=None,
        _household_energy_accumulator=0.0,
        _last_decision_data=decision,
        _last_chronological_diagnostics=chronological,
        _predictive_charge_target_soc=None,
        _pricing_mgr=None,
        charging_time_slots=[],
        coordinators=[],
        last_evaluation_soc=None,
        max_contracted_power=7000,
        predictive_charging_mode="time_slot",
        predictive_charging_overridden=False,
        solar_forecast_diagnostic_source=None,
        solar_forecast_remaining_sensor="sensor.solar_remaining",
        solar_forecast_sensor=None,
        solar_forecast_source="remaining",
        _is_in_predictive_charging_slot=lambda: False,
    )


def test_excluded_demand_claim_is_exposed():
    controller = _predictive_controller(
        decision={
            "excluded_demand_claim_kwh": 6.5,
            "solar_available_to_battery_kwh": 7.19,
        },
        chronological={},
    )

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["excluded_demand_claim_kwh"] == 6.5
    assert attrs["solar_available_to_battery_kwh"] == 7.19


def test_excluded_demand_claim_falls_back_to_chronological_diagnostics():
    # Pre-slot and evening re-evaluations replace the decision dict without
    # running the chronological planner, so the persisted snapshot fills in.
    controller = _predictive_controller(
        decision={},
        chronological={
            "excluded_demand_claim_kwh": 6.5,
            "solar_available_to_battery_kwh": 7.19,
        },
    )

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["excluded_demand_claim_kwh"] == 6.5
    assert attrs["solar_available_to_battery_kwh"] == 7.19


def test_excluded_demand_claim_is_not_recorded():
    unrecorded = PredictiveChargingStatusSensor._unrecorded_attributes

    assert "excluded_demand_claim_kwh" in unrecorded
    assert "solar_available_to_battery_kwh" in unrecorded


def test_with_the_optimizer_the_reason_is_the_plan_s_and_no_deadlines():
    """The old balance's reason and deadlines said what the plan does not do
    (a weekly day: "charging 3.58 kWh" while the plan bought nothing)."""
    controller = _predictive_controller(
        decision={
            "planner": "optimizer",
            "reason": "Weekly full charge: charging 3.58 kWh to reach 100% (current avg 30%)",
            "planned_grid_charge_kwh": 0.0,
            "energy_deficit_kwh": 3.58,
            "chronological_plan_reason": "cheaper_to_import",
        },
        chronological={
            "deadline_required_kwh": 7.842,
            "flexible_required_kwh": 0.0,
            "deadline_shortfall_kwh": 0.0,
            "total_shortfall_kwh": 0.0,
            "energy_deadlines": [{"deadline": "2026-11-10T03:15:00", "required_kwh": 0.084}],
        },
    )

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["decision_reason"] == "Plan: 0.00 kWh from the grid (cheaper_to_import)"
    for key in (
        "deadline_required_kwh", "flexible_required_kwh", "deadline_shortfall_kwh",
        "total_shortfall_kwh", "energy_deadlines",
    ):
        assert attrs[key] is None, key
    assert attrs["planned_grid_charge_kwh"] == 0.0
    assert attrs["energy_deficit_kwh"] == 3.58  # the balance, kept


def test_without_the_optimizer_the_old_reason_and_deadlines_stay():
    controller = _predictive_controller(
        decision={"reason": "Energy deficit: 3.00 kWh", "chronological_plan_reason": "ok"},
        chronological={"deadline_required_kwh": 3.0, "energy_deadlines": []},
    )

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["decision_reason"] == "Energy deficit: 3.00 kWh"
    assert attrs["deadline_required_kwh"] == 3.0


def test_the_plan_s_planned_loads_are_listed_with_their_total():
    from datetime import datetime

    from custom_components.omnibattery.pricing.planned_load import (
        STATUS_NO_PLAN,
        STATUS_VALID,
        PlannedLoad,
        PlannedPiece,
    )

    controller = _predictive_controller(decision={}, chronological={})
    controller._dp_planned_loads = (
        PlannedLoad("Wallbox", STATUS_VALID, pieces=(
            PlannedPiece(datetime(2026, 12, 12, 1, 0), datetime(2026, 12, 12, 2, 0), 3600.0),
            PlannedPiece(datetime(2026, 12, 12, 4, 0), datetime(2026, 12, 12, 4, 30), 3600.0),
        )),
        PlannedLoad("Heater", STATUS_VALID, source="evcc", pieces=(
            PlannedPiece(datetime(2026, 12, 12, 3, 0), datetime(2026, 12, 12, 3, 15), 2000.0),
        )),
        PlannedLoad("Dryer", STATUS_NO_PLAN),  # nothing reserved: not listed
    )

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["planned_loads"] == [
        {"device": "Wallbox", "start": "2026-12-12T01:00:00", "end": "2026-12-12T04:30:00",
         "kwh": 5.4, "source": "estimate"},
        {"device": "Heater", "start": "2026-12-12T03:00:00", "end": "2026-12-12T03:15:00",
         "kwh": 0.5, "source": "evcc"},
    ]
    assert attrs["planned_loads_kwh"] == 5.9


def test_without_planned_loads_the_plan_sensor_has_no_such_attributes():
    controller = _predictive_controller(decision={}, chronological={})

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert "planned_loads" not in attrs and "planned_loads_kwh" not in attrs


def test_planned_loads_are_not_recorded():
    unrecorded = PredictiveChargingStatusSensor._unrecorded_attributes

    assert {"planned_loads", "planned_loads_kwh"} <= unrecorded


def test_the_evaluation_time_is_there_without_a_schedule():
    """D#1105: a plan with no charge has no schedule, but it was checked."""
    controller = _predictive_controller(decision={}, chronological={})
    controller.predictive_charging_mode = "dynamic_pricing"
    controller.max_price_threshold = None
    controller._dp_last_eval_at = datetime(2026, 12, 25, 16, 59, tzinfo=timezone.utc)

    attrs = PredictiveChargingStatusSensor(None, None, controller).extra_state_attributes

    assert attrs["evaluation_time"] == "2026-12-25T16:59:00+00:00"
