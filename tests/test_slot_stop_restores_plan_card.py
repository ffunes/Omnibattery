"""#955: a price slot that stops gives the plan's card back.

The slot-start notice replaces the plan in the same card. Without this, a slot
that met its 0.1 kWh target in three minutes left "STARTED" up through the
hold that followed.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.omnibattery.const import (
    CONF_NOTIFY_EXECUTION_ENABLED,
    CONF_NOTIFY_PLAN_INFO_ENABLED,
    CONF_PREDICTIVE_CHARGING_NOTIFICATIONS_ENABLED as CONF_PLAN_CHARGE,
    NOTIFICATION_ID_PREFIX,
)
from custom_components.omnibattery.notifications import EXECUTION, PLAN_CHARGE, load_categories
from custom_components.omnibattery.pricing import engine as engine_module
from custom_components.omnibattery.pricing.engine import PricingManager

EVAL_ID = f"{NOTIFICATION_ID_PREFIX}predictive_charging_evaluation"


def _run(settings: dict, *, start: bool = True) -> list[tuple[str, str | None]]:
    """Plan, slot start, slot stop; returns (service, title) for the card."""
    calls: list[tuple[str, str | None]] = []

    async def _async_call(_domain, service, data=None, **_kw):
        if data["notification_id"] == EVAL_ID:
            calls.append((service, data.get("title")))

    hass = SimpleNamespace(services=SimpleNamespace(async_call=_async_call), data={})
    load_categories(hass, settings)
    controller = SimpleNamespace(
        max_price_threshold=None,
        discharge_price_threshold=None,
        _dp_arbitrage_ceiling=None,
        max_contracted_power=2500,
        max_charge_capacity=2500,
        capacity_protection_enabled=False,
        _dynamic_pricing_schedule=object(),
        _last_decision_data={"planner": "optimizer"},
        coordinators=[],
    )
    manager = PricingManager(hass, controller)
    manager._get_price_unit = lambda: "EUR/kWh"

    async def scenario():
        with (
            patch.object(
                engine_module.notifications,
                "format_dynamic_pricing_notification",
                lambda *a, **k: ("PLAN", "m", PLAN_CHARGE),
            ),
            patch.object(
                engine_module.notifications,
                "format_slot_start_notification",
                lambda *a, **k: ("STARTED", "m", EXECUTION),
            ),
        ):
            await manager._send_dynamic_pricing_notification(
                decision_data=controller._last_decision_data,
                schedule=controller._dynamic_pricing_schedule,
            )
            if start:
                await manager._send_dynamic_pricing_slot_start_notification(object())
            await manager._stop_dynamic_price_slot("soc_target_reached", write_idle=False)

    asyncio.run(scenario())
    return calls


def _visible(calls) -> str | None:
    shown = None
    for service, title in calls:
        shown = title if service == "create" else None
    return shown


def test_stop_puts_the_plan_back_after_the_start_notice():
    calls = _run({})
    assert [t for s, t in calls if s == "create"] == ["PLAN", "STARTED", "PLAN"]
    assert _visible(calls) == "PLAN"


def test_stop_with_the_plan_muted_leaves_no_started_card():
    calls = _run({
        CONF_PLAN_CHARGE: False,
        CONF_NOTIFY_PLAN_INFO_ENABLED: False,
        CONF_NOTIFY_EXECUTION_ENABLED: True,
    })
    assert [t for s, t in calls if s == "create"] == ["STARTED"]
    assert _visible(calls) is None


def test_stop_without_a_start_notice_leaves_the_plan_alone():
    calls = _run({CONF_NOTIFY_EXECUTION_ENABLED: False})
    assert calls == [("create", "PLAN")]
    assert _run({}, start=False) == [("create", "PLAN")]


def test_restored_card_is_the_plan_not_a_later_reevaluation():
    """Real formatters: the re-evaluation that replaced the decision mid-slot
    (no planner, no holds) must not be what the card shows after the stop."""
    from datetime import timedelta

    from custom_components.omnibattery.pricing import (
        DynamicPricingSchedule,
        PriceSlot,
        SLOT_PURPOSE_DEFICIT,
    )

    calls: list[tuple[str, str | None, str | None]] = []

    async def _async_call(_domain, service, data=None, **_kw):
        if data["notification_id"] == EVAL_ID:
            calls.append((service, data.get("title"), data.get("message")))

    hass = SimpleNamespace(services=SimpleNamespace(async_call=_async_call), data={})
    load_categories(hass, {})
    manager = PricingManager(hass, None)
    now = manager._now()
    start = now.replace(minute=0, second=0, microsecond=0)
    slot = PriceSlot(start, start + timedelta(hours=1), 0.08)
    hold = PriceSlot(start + timedelta(hours=10), start + timedelta(hours=11), 0.25)
    schedule = DynamicPricingSchedule(
        hours_needed=1.0,
        selected_slots=[slot],
        average_price=0.08,
        estimated_cost=0.01,
        total_available_slots=1,
        evaluation_time=now,
        energy_deficit_kwh=0.1,
        charging_needed=True,
        slot_purposes={slot: SLOT_PURPOSE_DEFICIT},
        slot_energy_targets_kwh={slot: 0.1},
    )
    plan = {
        "planner": "optimizer",
        "should_charge": True,
        "energy_deficit_kwh": 0.1,
        "planned_grid_charge_kwh": 0.1,
        "avg_soc": 60.0,
        "usable_energy_kwh": 5.0,
    }
    controller = SimpleNamespace(
        max_price_threshold=None,
        discharge_price_threshold=None,
        _dp_arbitrage_ceiling=None,
        max_contracted_power=2500,
        max_charge_capacity=2500,
        capacity_protection_enabled=False,
        _dynamic_pricing_schedule=schedule,
        _dp_plan_holds=[hold],
        _last_decision_data=plan,
        coordinators=[],
    )
    manager._controller = controller
    manager._get_price_unit = lambda: "EUR/kWh"

    async def scenario():
        await manager._send_dynamic_pricing_notification(decision_data=plan, schedule=schedule)
        # The pre-slot / spent-decision refresh replaces the decision.
        controller._last_decision_data = {"should_charge": False, "energy_deficit_kwh": 0.0}
        await manager._send_dynamic_pricing_slot_start_notification(slot)
        await manager._stop_dynamic_price_slot("soc_target_reached", write_idle=False)

    asyncio.run(scenario())
    creates = [(t, m) for s, t, m in calls if s == "create"]
    assert len(creates) == 3
    assert creates[1][0] != creates[0][0]  # the start notice took the card
    assert "0.10 kWh" in creates[1][1] and "2500" not in creates[1][1]
    assert creates[2] == creates[0]
    assert calls[-1][0] == "create"


# ----------------------------------------------------------------------
# Exits that skip the slot's own stop: the per-cycle check gives the card back
# ----------------------------------------------------------------------

def _bypass(release, **flags) -> tuple[list, PricingManager]:
    """Plan, slot start, ``release(controller, manager)``, two control cycles."""
    calls: list[tuple[str, str | None]] = []

    async def _async_call(_domain, service, data=None, **_kw):
        if data["notification_id"] == EVAL_ID:
            calls.append((service, data.get("title")))

    hass = SimpleNamespace(services=SimpleNamespace(async_call=_async_call), data={})
    load_categories(hass, {})
    controller = SimpleNamespace(
        max_price_threshold=None,
        discharge_price_threshold=None,
        _dp_arbitrage_ceiling=None,
        max_contracted_power=2500,
        max_charge_capacity=2500,
        capacity_protection_enabled=False,
        _dynamic_pricing_schedule=object(),
        _last_decision_data={"planner": "optimizer"},
        coordinators=[],
        _current_price_slot_active=False,
        **flags,
    )
    manager = PricingManager(hass, controller)
    manager._get_price_unit = lambda: "EUR/kWh"

    async def scenario():
        with (
            patch.object(
                engine_module.notifications,
                "format_dynamic_pricing_notification",
                lambda *a, **k: ("PLAN", "m", PLAN_CHARGE),
            ),
            patch.object(
                engine_module.notifications,
                "format_slot_start_notification",
                lambda *a, **k: ("STARTED", "m", EXECUTION),
            ),
        ):
            await manager._send_dynamic_pricing_notification(
                decision_data=controller._last_decision_data,
                schedule=controller._dynamic_pricing_schedule,
            )
            controller._current_price_slot_active = True
            await manager._send_dynamic_pricing_slot_start_notification(object())
            await manager.reconcile_slot_start_card()  # the slot is running
            release(controller, manager)
            await manager.reconcile_slot_start_card()
            await manager.reconcile_slot_start_card()
            controller.sent_after = len(calls)
            await manager._send_dynamic_pricing_notification(
                decision_data=controller._last_decision_data,
                schedule=controller._dynamic_pricing_schedule,
            )

    asyncio.run(scenario())
    return calls, controller


def _slot_dropped(controller, _manager):
    """What the manual override, the error path and the dead meter do."""
    controller._current_price_slot_active = False
    controller.grid_charging_active = False


def test_a_slot_released_without_the_stop_gets_the_plan_back():
    calls, controller = _bypass(_slot_dropped)
    assert [t for s, t in calls if s == "create"] == ["PLAN", "STARTED", "PLAN"]
    assert _visible(calls) == "PLAN"
    assert controller.sent_after == len(calls)  # once, and the plan is not re-sent


def test_negative_price_cleanup_gives_the_plan_back():
    from custom_components.omnibattery.pricing import SLOT_PURPOSE_NEGATIVE_PRICE

    def cleanup(controller, manager):
        manager._prune_completed_opportunities = lambda: None
        manager.clear_negative_price_runtime("mode_or_configuration_changed")

    calls, _ = _bypass(
        cleanup,
        _active_dynamic_slot_purpose=SLOT_PURPOSE_NEGATIVE_PRICE,
        predictive_charging_mode="dynamic_pricing",
    )
    assert _visible(calls) == "PLAN"


def test_a_running_slot_keeps_its_start_notice():
    """Also while the charge waits for the house's demand to drop."""
    def suspended(controller, _manager):
        controller._predictive_charge_suspended_for_demand = True

    calls, _ = _bypass(suspended)
    assert calls[:2] == [("create", "PLAN"), ("create", "STARTED")]
    assert len(calls) == 2 and _visible(calls) == "STARTED"


def test_predictive_switched_off_leaves_no_card_and_the_next_plan_shows():
    def switched_off(controller, _manager):
        controller.predictive_charging_enabled = False
        controller.predictive_charging_overridden = True
        _slot_dropped(controller, _manager)

    calls, controller = _bypass(switched_off)
    assert calls[: controller.sent_after] == [
        ("create", "PLAN"), ("create", "STARTED"), ("dismiss", None),
    ]
    # Switched back on, the same plan is announced again (not deduplicated).
    assert calls[controller.sent_after:] == [("create", "PLAN")]
