from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.const import (
    CONF_METER_INVERTED,
    CONF_PHASE_1_FUSE_SIZE,
    CONF_PHASE_1_CURRENT_SENSOR,
    CONF_PHASE_2_FUSE_SIZE,
    CONF_PHASE_2_CURRENT_SENSOR,
    CONF_PHASE_3_FUSE_SIZE,
    CONF_PHASE_3_CURRENT_SENSOR,
    CONF_SLOT_ENABLED,
    CONF_SLOT_MODE,
    CONF_TIME_SLOTS,
    CONF_THREE_PHASE_ENABLED,
    PHASE_L1,
    PHASE_L2,
    PHASE_L3,
    PHASE_UNASSIGNED,
    PHASE_THREE_PHASE,
    SLOT_MODE_MANUAL,
)
from custom_components.omnibattery.control import (
    phase_power_limit as phase_power_limit_module,
)
from custom_components.omnibattery.control.phase_power_limit import (
    PhasePowerLimiter,
    calculate_phase_budgets,
    normalize_current_sensor_state,
)
from custom_components.omnibattery.config_flow import (
    _phase_protection_schema,
    _validate_phase_protection,
)
from custom_components.omnibattery.sensor import ThreePhaseProtectionSensor
from tests.conftest import _FakeMarstekDriver
from tests.test_control_sample_scheduling import (
    _main_controller,
    _predictive_controller,
    _state as _grid_state,
)


class FakeStates:
    def __init__(self, states: dict[str, object]):
        self._states = states

    def get(self, entity_id):
        return self._states.get(entity_id)


class FakeCoordinator:
    def __init__(self, name: str, phase: str, max_power: int = 4000):
        self.name = name
        self.phase = phase
        self.data = {"battery_power": 0}
        self.driver = _FakeMarstekDriver()
        self.max_charge_power = max_power
        self.max_discharge_power = max_power
        self.commanded_charge_power = 0
        self.commanded_discharge_power = 0


class FakeController:
    def __init__(self, coordinators):
        self.coordinators = coordinators
        self._active_charge_batteries = []
        self._active_discharge_batteries = []

    @staticmethod
    def _coordinator_delivered_power(coordinator):
        return float(coordinator.data.get("battery_power", 0))

    @staticmethod
    def _battery_power_limit(coordinator, is_charging):
        return coordinator.max_charge_power if is_charging else coordinator.max_discharge_power

    @staticmethod
    def _clamp_to_system_capacity(total, _batteries, _is_charging):
        return total


def _state(value, unit="A", now=None, age_s=0):
    now = now or datetime.now(timezone.utc)
    return SimpleNamespace(
        state=str(value),
        attributes={"unit_of_measurement": unit},
        last_reported=now - timedelta(seconds=age_s),
        last_updated=now - timedelta(seconds=age_s),
    )


def _limiter(states, coordinators, *, now=None, configured_phases=None):
    entry = SimpleNamespace(
        data={
            CONF_THREE_PHASE_ENABLED: True,
            CONF_METER_INVERTED: False,
            CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
            CONF_PHASE_2_CURRENT_SENSOR: "sensor.l2",
            CONF_PHASE_3_CURRENT_SENSOR: "sensor.l3",
            CONF_PHASE_1_FUSE_SIZE: 25,
            CONF_PHASE_2_FUSE_SIZE: 25,
            CONF_PHASE_3_FUSE_SIZE: 25,
        }
    )
    if configured_phases is not None:
        phase_fields = {
            PHASE_L1: (CONF_PHASE_1_CURRENT_SENSOR, CONF_PHASE_1_FUSE_SIZE),
            PHASE_L2: (CONF_PHASE_2_CURRENT_SENSOR, CONF_PHASE_2_FUSE_SIZE),
            PHASE_L3: (CONF_PHASE_3_CURRENT_SENSOR, CONF_PHASE_3_FUSE_SIZE),
        }
        for phase, (sensor_key, limit_key) in phase_fields.items():
            if phase not in configured_phases:
                entry.data[sensor_key] = None
                entry.data[limit_key] = None
    controller = FakeController(coordinators)
    hass = SimpleNamespace(states=FakeStates(states))
    return PhasePowerLimiter(
        hass,
        entry,
        controller,
        max_age_s=65,
    )


def _warning_limiter(*, phase_enabled=True, slots=None):
    entry = SimpleNamespace(
        data={
            CONF_THREE_PHASE_ENABLED: phase_enabled,
            CONF_TIME_SLOTS: slots or [],
        }
    )
    return PhasePowerLimiter(SimpleNamespace(), entry)


def _capture_warning_repairs(monkeypatch):
    created = []
    deleted = []
    monkeypatch.setattr(
        phase_power_limit_module.ir,
        "async_create_issue",
        lambda *args, **kwargs: created.append((args, kwargs)),
    )
    monkeypatch.setattr(
        phase_power_limit_module.ir,
        "async_delete_issue",
        lambda *args, **kwargs: deleted.append((args, kwargs)),
    )
    return created, deleted


def test_manual_warning_is_cleared_without_a_manual_bypass(monkeypatch):
    created, deleted = _capture_warning_repairs(monkeypatch)
    limiter = _warning_limiter()

    limiter.update_manual_mode_warning("entry", False)

    assert created == []
    assert deleted[0][0][2] == "three_phase_manual_mode_entry"
    assert limiter._manual_warning_created is False


def test_manual_warning_covers_manual_mode_and_manual_slots(monkeypatch):
    created, deleted = _capture_warning_repairs(monkeypatch)
    limiter = _warning_limiter()

    limiter.update_manual_mode_warning("entry", True)
    assert len(created) == 1

    limiter.update_manual_mode_warning("entry", False)
    assert len(deleted) == 1

    limiter.config_entry.data[CONF_TIME_SLOTS] = [
        {CONF_SLOT_ENABLED: True, CONF_SLOT_MODE: SLOT_MODE_MANUAL}
    ]
    limiter.update_manual_mode_warning("entry", False)
    assert len(created) == 2

    limiter.config_entry.data[CONF_TIME_SLOTS][0][CONF_SLOT_ENABLED] = False
    limiter.update_manual_mode_warning("entry", False)
    assert len(deleted) == 2


def test_manual_warning_stays_cleared_when_three_phase_protection_is_disabled(
    monkeypatch,
):
    created, deleted = _capture_warning_repairs(monkeypatch)
    limiter = _warning_limiter(phase_enabled=False)

    limiter.update_manual_mode_warning("entry", True)

    assert created == []
    assert deleted[0][0][2] == "three_phase_manual_mode_entry"


def test_phase_budget_uses_controller_battery_sign():
    no_battery = calculate_phase_budgets(20, 0, 25)
    assert no_battery["charge_budget_a"] == 5
    assert no_battery["discharge_budget_a"] == 25

    budgets = calculate_phase_budgets(20, 5, 25)

    assert budgets == {
        "base_a": 15,
        "charge_budget_a": 10,
        "discharge_budget_a": 25,
    }

    export = calculate_phase_budgets(-20, -5, 25)
    assert export["base_a"] == -15
    assert export["charge_budget_a"] == 25
    assert export["discharge_budget_a"] == 10


@pytest.mark.parametrize(
    ("grid_charging_active", "expected"),
    [(False, 1340), (True, -1340)],
)
def test_phase_safety_review_preserves_active_power_sign_convention(
    grid_charging_active, expected
):
    battery = FakeCoordinator("L1 battery", PHASE_L1)
    battery.commanded_charge_power = 1340
    calls = []

    async def _set_battery_power(coordinator, charge, discharge):
        calls.append((coordinator, charge, discharge))

    controller = SimpleNamespace(
        coordinators=[battery],
        _phase_power_limiter=SimpleNamespace(enabled=True),
        _power_distribution=SimpleNamespace(
            _distribute_power_by_limits=lambda total, selected, is_charging: {
                selected[0]: total
            },
        ),
        _coordinator_delivered_power=ChargeDischargeController._coordinator_delivered_power,
        _set_battery_power=_set_battery_power,
        _last_commanded_net_sign={},
        _phase_safety_pending=True,
        grid_charging_active=grid_charging_active,
    )
    controller._signed_power_from_allocations = (
        lambda charging, discharging: ChargeDischargeController._signed_power_from_allocations(
            controller, charging, discharging
        )
    )

    asyncio.run(ChargeDischargeController._apply_phase_safety_review(controller))

    assert controller.previous_power == expected
    assert calls == [(battery, 1340, 0)]
    assert controller._phase_safety_pending is False


@pytest.mark.parametrize(
    ("last_order", "expected"),
    [(0, {"ordered": 300, "own": 0}), (None, {"ordered": 420, "own": 420})],
    ids=["ordered_to_idle", "no_order_yet"],
)
def test_phase_safety_review_leaves_alone_a_charge_nobody_ordered(last_order, expected):
    """#1134: a Zendure under its min SOC charges by itself. Each phase reading made
    that charge an order of ours, and the PD then cut it because the house imports.
    Only before the first order may the measured power stand for the unknown one."""
    ordered = FakeCoordinator("ordered", PHASE_L3)
    ordered.commanded_charge_power = 300
    own = FakeCoordinator("own", PHASE_L1)
    own.data = {"battery_power": 540}
    orders = {}

    async def _set_battery_power(coordinator, charge, discharge):
        assert discharge == 0
        orders[coordinator.name] = charge

    controller = SimpleNamespace(
        coordinators=[ordered, own],
        _phase_power_limiter=SimpleNamespace(enabled=True),
        _power_distribution=SimpleNamespace(
            _distribute_power_by_limits=lambda total, selected, is_charging: {
                battery: total / len(selected) for battery in selected
            },
        ),
        _coordinator_delivered_power=FakeController._coordinator_delivered_power,
        _set_battery_power=_set_battery_power,
        _signed_power_from_allocations=lambda charging, discharging: charging - discharging,
        _last_commanded_net_sign={ordered: 1, own: last_order},
        _phase_safety_pending=True,
    )

    asyncio.run(ChargeDischargeController._apply_phase_safety_review(controller))

    assert orders == expected
    assert controller.previous_power == sum(expected.values())


def _capped_controller(controller):
    """Give a cycle double the real limiter, with L1 leaving 1035 W to charge."""
    [battery] = controller.coordinators
    battery.phase = PHASE_L1
    battery.max_charge_power = battery.max_discharge_power = 4000
    battery.commanded_charge_power = battery.commanded_discharge_power = 0
    limiter = _limiter({"sensor.l1": _state(20), "sensor.l2": _state(0),
                        "sensor.l3": _state(0)}, [battery])
    limiter.update_degraded_warning = lambda: None

    async def _set_battery_power(coordinator, charge, discharge, **_kwargs):
        coordinator.commanded_charge_power = charge
        coordinator.commanded_discharge_power = discharge

    controller._set_battery_power = _set_battery_power
    controller._phase_power_limiter = limiter
    controller._power_distribution._distribute_power_by_limits = (
        lambda power, batteries, is_charging: limiter.limit_allocation(
            {batteries[0]: power}, is_charging, batteries
        )
    )
    return battery, limiter


def test_status_stays_limiting_while_a_cycle_keeps_the_capped_order():
    """PR #1111: the status went back to active on every cycle without a new grid sample."""
    start = datetime.now(timezone.utc)
    holder = {"state": _grid_state(-2000, start)}
    controller = _main_controller(holder, [])
    battery, limiter = _capped_controller(controller)
    controller.grid_charging_active = False
    controller._last_commanded_net_sign = {}
    for name in ("_apply_phase_safety_review", "_signed_power_from_allocations"):
        setattr(controller, name,
                getattr(ChargeDischargeController, name).__get__(controller))
    controller._coordinator_delivered_power = limiter.controller._coordinator_delivered_power
    controller._compute_pd_new_power = lambda *_args: 2000.0

    def _cycle(seconds):
        asyncio.run(controller._run_control_cycle(now=start + timedelta(seconds=seconds)))
        return limiter.diagnostics()

    assert _cycle(0)["state"] == "limiting"
    capped = limiter.diagnostics()["limited_battery_details"]
    # The next ticks see the same grid sample; one also has a new phase reading.
    assert _cycle(2)["limited_battery_details"] == capped
    controller._phase_safety_pending = True
    assert _cycle(4)["limited_battery_details"] == capped
    assert battery.commanded_charge_power == 1035

    # A new sample that asks for less than the phase allows ends it at once.
    holder["state"] = _grid_state(-600, start + timedelta(seconds=6))
    controller._compute_pd_new_power = lambda *_args: 500.0
    assert _cycle(6)["state"] == "active"
    assert _cycle(8)["state"] == "active"


def test_status_stays_limiting_while_a_grid_charge_keeps_the_capped_order():
    start = datetime.now(timezone.utc)
    controller = _predictive_controller({"state": _grid_state(100, start)}, [])
    controller.max_contracted_power = 5000.0
    controller.previous_power = -2000.0
    _battery, limiter = _capped_controller(controller)

    for _ in range(3):
        limiter.begin_cycle()
        asyncio.run(controller._handle_predictive_grid_charging())
        assert limiter.diagnostics()["state"] == "limiting"


def test_phase_budgets_never_exceed_configured_current_limit():
    budgets = calculate_phase_budgets(2.82, -3.275362318840579, 9)

    assert budgets["base_a"] == pytest.approx(6.095362318840579)
    assert budgets["charge_budget_a"] == pytest.approx(2.9046376811594206)
    assert budgets["discharge_budget_a"] == 9

    export_base = calculate_phase_budgets(-6, 0, 9)
    assert export_base["charge_budget_a"] == 9
    assert export_base["discharge_budget_a"] == 3


def test_direct_discharge_command_is_capped_by_phase_current_limit():
    now = datetime.now(timezone.utc)
    battery = FakeCoordinator("L1 battery", PHASE_L1, max_power=6000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [battery],
    )

    assert limiter.limit_single_command(battery, 0, 6000) == (0, 5175)


def test_sensor_normalization_handles_ma_inversion_and_staleness():
    now = datetime(2026, 8, 3, tzinfo=timezone.utc)

    assert normalize_current_sensor_state(
        _state(1.5, "mA", now), now=now
    ).value_a == 0.0015
    assert normalize_current_sensor_state(
        _state(1500, "A", now), meter_inverted=True, now=now
    ).value_a == -1500
    stale = normalize_current_sensor_state(
        _state(1500, "A", now, age_s=66), now=now
    )
    assert stale.value_a is None
    assert stale.reason == "sensor_stale"


def test_allocation_caps_phase_and_moves_overflow_to_healthy_phase():
    now = datetime.now(timezone.utc)
    b1 = FakeCoordinator("L1 battery", PHASE_L1)
    b2 = FakeCoordinator("L2 battery", PHASE_L2)
    limiter = _limiter(
        {
            "sensor.l1": _state(20, now=now),
            "sensor.l2": _state(5, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [b1, b2],
    )

    allocation = limiter.limit_allocation({b1: 2000, b2: 2000}, True, [b1, b2])

    assert allocation[b1] == 1035
    assert allocation[b2] == 2965
    assert sum(allocation.values()) == 4000

    # If L1 telemetry is unavailable, its battery is held at zero while L2
    # accepts the rejected portion up to its own safe capacity.
    limiter.hass.states._states["sensor.l1"] = _state("unavailable", now=now)
    limiter.begin_cycle()
    allocation = limiter.limit_allocation({b1: 2000, b2: 2000}, True, [b1, b2])
    assert allocation[b1] == 0
    assert allocation[b2] == 4000


def test_allocation_never_adds_an_unselected_battery():
    now = datetime.now(timezone.utc)
    selected = FakeCoordinator("Selected", PHASE_L1)
    unselected = FakeCoordinator("Unselected", PHASE_L1)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [selected, unselected],
    )

    allocation = limiter.limit_allocation(
        {selected: 100},
        True,
        [selected, unselected],
    )

    assert allocation[selected] == 100
    assert allocation[unselected] == 0


def test_overflow_activates_fallback_only_after_selected_phase_is_capped():
    now = datetime.now(timezone.utc)
    selected = FakeCoordinator("Selected L1", PHASE_L1)
    fallback = FakeCoordinator("Fallback L2", PHASE_L2)
    limiter = _limiter(
        {
            "sensor.l1": _state(20, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [selected, fallback],
    )

    allocation = limiter.limit_allocation(
        {selected: 2000},
        True,
        [selected, fallback],
    )

    assert allocation == {selected: 1035, fallback: 965}


def test_overflow_can_use_an_unconfigured_phase_without_a_phase_cap():
    now = datetime.now(timezone.utc)
    selected = FakeCoordinator("Selected L1", PHASE_L1)
    fallback = FakeCoordinator("Fallback L2", PHASE_L2)
    limiter = _limiter(
        {
            "sensor.l1": _state(20, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [selected, fallback],
        configured_phases={PHASE_L1},
    )

    allocation = limiter.limit_allocation(
        {selected: 2000},
        True,
        [selected, fallback],
    )

    assert allocation == {selected: 1035, fallback: 965}


def test_allocation_preserves_normal_proportional_split_below_phase_cap():
    now = datetime.now(timezone.utc)
    b1 = FakeCoordinator("First", PHASE_L1)
    b2 = FakeCoordinator("Second", PHASE_L1)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [b1, b2],
    )

    assert limiter.limit_allocation({b1: 750, b2: 250}, True, [b1, b2]) == {
        b1: 750,
        b2: 250,
    }


def test_degraded_phase_is_detected_without_a_new_sensor_event():
    now = datetime.now(timezone.utc)
    battery = FakeCoordinator("L1 battery", PHASE_L1)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now, age_s=66),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [battery],
    )

    assert limiter.has_degraded_phase() is True
    assert limiter.limit_allocation({battery: 500}, True) == {battery: 0}


def test_unconfigured_phases_are_optional_and_unlimited():
    now = datetime.now(timezone.utc)
    l1_battery = FakeCoordinator("L1 battery", PHASE_L1)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [l1_battery],
        configured_phases={PHASE_L1},
    )

    assert limiter.has_degraded_phase() is False
    assert limiter.phase_snapshot(PHASE_L2)["reason"] == "not_configured"

    l2_battery = FakeCoordinator("L2 battery", PHASE_L2)
    limiter.controller.coordinators.append(l2_battery)
    limiter.begin_cycle()

    assert limiter.has_degraded_phase() is False
    assert limiter.limit_allocation({l2_battery: 500}, True) == {l2_battery: 500}
    assert limiter.limit_single_command(l2_battery, 1000, 0) == (1000, 0)


def test_unassigned_battery_is_exempt_and_valid_phase_is_capped():
    now = datetime.now(timezone.utc)
    b1 = FakeCoordinator("L1 battery", PHASE_L1)
    unassigned = FakeCoordinator("Unassigned", PHASE_UNASSIGNED)
    limiter = _limiter(
        {
            "sensor.l1": _state(20, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [b1, unassigned],
    )

    assert limiter.limit_single_command(b1, 2000, 0) == (1035, 0)
    assert limiter.limit_single_command(unassigned, 1000, 0) == (1000, 0)
    assert limiter.limit_allocation({unassigned: 1500}, True) == {unassigned: 1500}
    assert limiter.has_degraded_phase() is False


def test_protection_diagnostics_report_limited_and_unassigned_batteries():
    now = datetime.now(timezone.utc)
    l1_battery = FakeCoordinator("L1 battery", PHASE_L1)
    l2_battery = FakeCoordinator("L2 battery", PHASE_L2)
    unassigned = FakeCoordinator("Unassigned", PHASE_UNASSIGNED)
    limiter = _limiter(
        {
            "sensor.l1": _state(20, now=now),
            "sensor.l2": _state(5, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [l1_battery, l2_battery, unassigned],
    )

    limiter.limit_allocation(
        {l1_battery: 2000, l2_battery: 2000},
        True,
        [l1_battery, l2_battery],
    )
    details = limiter.diagnostics()

    assert details["state"] == "limiting"
    assert details["protection_enabled"] is True
    assert details["limited_batteries"] == ["L1 battery"]
    assert details["limited_battery_details"] == [
        {
            "battery": "L1 battery",
            "phase": PHASE_L1,
            "direction": "charging",
            "requested_power_w": 2000,
            "assigned_power_w": 1035,
            "limited_power_w": 965,
            "reason": "phase_limit",
        }
    ]
    assert details["phases"][PHASE_L1]["batteries"] == ["L1 battery"]
    assert details["unassigned_batteries"] == ["Unassigned"]

    limiter.begin_cycle()
    limiter.limit_allocation({l1_battery: 100}, True, [l1_battery])
    assert limiter.diagnostics()["state"] == "active"

    limiter.enabled = False
    disabled = limiter.diagnostics()
    assert disabled["state"] == "disabled"
    assert disabled["limited_batteries"] == []



@pytest.mark.parametrize(
    ("configured_phases", "battery_phase", "charger", "expected"),
    [
        ((), PHASE_UNASSIGNED, False, "not_configured"),
        ((), PHASE_THREE_PHASE, False, "not_configured"),
        ((), PHASE_L1, False, "not_configured"),
        ((), PHASE_L1, True, "not_configured"),
        ((PHASE_L1,), PHASE_UNASSIGNED, False, "not_configured"),
        ((PHASE_L1,), PHASE_L2, False, "not_configured"),
        ((PHASE_L1,), PHASE_L1, False, "active"),
        ((PHASE_L1,), PHASE_UNASSIGNED, True, "active"),
        # A three-phase battery is active when at least one usable phase
        # budget protects it; intentionally unused phases impose no cap.
        ((PHASE_L1, PHASE_L2), PHASE_THREE_PHASE, False, "active"),
        ((PHASE_L1, PHASE_L2, PHASE_L3), PHASE_THREE_PHASE, False, "active"),
    ],
)
def test_status_is_not_configured_when_no_phase_can_limit_anything(
    configured_phases, battery_phase, charger, expected
):
    """#1101: the switch alone must not read as a working protection."""
    sensor_ids = {
        PHASE_L1: "sensor.l1",
        PHASE_L2: "sensor.l2",
        PHASE_L3: "sensor.l3",
    }
    states = {sensor_ids[phase]: _state(5) for phase in configured_phases}
    limiter = _limiter(
        states,
        [FakeCoordinator("Battery", battery_phase)],
        configured_phases=configured_phases,
    )
    if charger:
        limiter.controller._ev_charging_mgr = object()

    assert limiter.diagnostics()["state"] == expected


def test_protection_status_states_are_translated_in_every_language():
    root = Path(phase_power_limit_module.__file__).parents[1]
    for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
        strings = json.loads(path.read_text(encoding="utf-8"))
        states = strings["entity"]["sensor"]["three_phase_protection_status"]["state"]
        assert set(states) == {
            "disabled", "not_configured", "active", "limiting", "degraded"
        }, path.name

def test_three_phase_protection_sensor_exposes_status_and_attributes():
    now = datetime.now(timezone.utc)
    battery = FakeCoordinator("L1 battery", PHASE_L1)
    limiter = _limiter(
        {
            "sensor.l1": _state(20, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [battery],
    )
    limiter.limit_single_command(battery, 2000, 0)
    limiter.controller._phase_power_limiter = limiter
    sensor = ThreePhaseProtectionSensor(
        limiter.hass,
        limiter.config_entry,
        limiter.controller,
    )

    assert sensor.entity_id == "sensor.omnibattery_three_phase_protection_status"
    assert sensor.native_value == "limiting"
    assert sensor.extra_state_attributes["limited_batteries"] == ["L1 battery"]
    assert sensor.extra_state_attributes["phases"][PHASE_L1]["reading_a"] == 20


def test_config_validation_rejects_duplicate_sensors_and_bad_units():
    hass = SimpleNamespace(
        states=FakeStates(
            {
                "sensor.l1": _state(10, "A"),
                "sensor.l2": _state(10, "mA"),
                "sensor.l3": _state(10, "A"),
            }
        )
    )
    valid = {
        CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
        CONF_PHASE_2_CURRENT_SENSOR: "sensor.l2",
        CONF_PHASE_3_CURRENT_SENSOR: "sensor.l3",
        CONF_PHASE_1_FUSE_SIZE: 25,
        CONF_PHASE_2_FUSE_SIZE: 25,
        CONF_PHASE_3_FUSE_SIZE: 25,
    }
    assert _validate_phase_protection(hass, valid) == {}

    two_phase = {
        key: valid[key]
        for key in (
            CONF_PHASE_1_CURRENT_SENSOR,
            CONF_PHASE_1_FUSE_SIZE,
            CONF_PHASE_2_CURRENT_SENSOR,
            CONF_PHASE_2_FUSE_SIZE,
        )
    }
    assert _validate_phase_protection(hass, two_phase) == {}

    invalid = {**valid, CONF_PHASE_2_CURRENT_SENSOR: "sensor.l1", CONF_PHASE_3_FUSE_SIZE: 0}
    errors = _validate_phase_protection(hass, invalid)
    assert errors[CONF_PHASE_1_CURRENT_SENSOR] == "phase_sensors_must_differ"
    assert errors[CONF_PHASE_2_CURRENT_SENSOR] == "phase_sensors_must_differ"
    assert errors[CONF_PHASE_3_FUSE_SIZE] == "phase_limit_must_be_positive"

    missing = {**valid}
    for key in (
        CONF_PHASE_1_CURRENT_SENSOR,
        CONF_PHASE_1_FUSE_SIZE,
        CONF_PHASE_2_CURRENT_SENSOR,
        CONF_PHASE_2_FUSE_SIZE,
    ):
        missing.pop(key)
    missing_errors = _validate_phase_protection(hass, missing)
    assert missing_errors == {}

    partial = {
        CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
        CONF_PHASE_1_FUSE_SIZE: None,
    }
    partial_errors = _validate_phase_protection(hass, partial)
    assert partial_errors[CONF_PHASE_1_FUSE_SIZE] == "phase_sensor_and_limit_required"

    orphan_limit_errors = _validate_phase_protection(
        hass,
        {CONF_PHASE_1_FUSE_SIZE: 25},
    )
    assert orphan_limit_errors[CONF_PHASE_1_CURRENT_SENSOR] == (
        "phase_sensor_and_limit_required"
    )


def test_phase_form_accepts_a_single_configured_phase():
    assert _phase_protection_schema()(
        {
            CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
            CONF_PHASE_1_FUSE_SIZE: 25,
        }
    ) == {
        CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
        CONF_PHASE_1_FUSE_SIZE: 25.0,
    }


def test_phase_form_allows_clearing_a_saved_phase_pair():
    defaults = {
        CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
        CONF_PHASE_1_FUSE_SIZE: 25,
        CONF_PHASE_2_CURRENT_SENSOR: "sensor.l2",
        CONF_PHASE_2_FUSE_SIZE: 25,
        CONF_PHASE_3_CURRENT_SENSOR: "sensor.l3",
        CONF_PHASE_3_FUSE_SIZE: 25,
    }

    assert _phase_protection_schema(defaults)(
        {
            CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
            CONF_PHASE_1_FUSE_SIZE: 25,
            CONF_PHASE_2_CURRENT_SENSOR: "sensor.l2",
            CONF_PHASE_2_FUSE_SIZE: 25,
        }
    ) == {
        CONF_PHASE_1_CURRENT_SENSOR: "sensor.l1",
        CONF_PHASE_1_FUSE_SIZE: 25.0,
        CONF_PHASE_2_CURRENT_SENSOR: "sensor.l2",
        CONF_PHASE_2_FUSE_SIZE: 25.0,
    }


def _degraded_discharge_limiter(measured_w, *, requested_w):
    """Run one healthy cycle with a measured discharge, then lose the sensor."""
    now = datetime.now(timezone.utc)
    battery = FakeCoordinator("L1 battery", PHASE_L1)
    battery.data["battery_power"] = -float(measured_w)
    limiter = _limiter(
        {
            "sensor.l1": _state(2.0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [battery],
    )
    limiter.begin_cycle()
    limiter.limit_allocation({battery: measured_w}, False)

    limiter.hass.states._states["sensor.l1"] = _state(2.0, now=now, age_s=66)
    limiter.begin_cycle()
    return limiter, battery, limiter.limit_allocation({battery: requested_w}, False)


def test_degraded_phase_holds_the_discharge_instead_of_zeroing_it():
    """Cutting a discharge hands its load back to the grid and raises the
    current on the very phase the envelope protects."""
    limiter, battery, allocation = _degraded_discharge_limiter(600, requested_w=600)

    assert limiter.phase_snapshot(PHASE_L1)["reason"] == "sensor_stale"
    assert allocation == {battery: 600}


def test_degraded_phase_never_raises_the_discharge_it_holds():
    _limiter_, battery, allocation = _degraded_discharge_limiter(200, requested_w=1500)

    assert allocation == {battery: 200}


def test_degraded_phase_still_blocks_charging_completely():
    limiter, battery, _ = _degraded_discharge_limiter(600, requested_w=600)
    limiter.begin_cycle()

    assert limiter.limit_allocation({battery: 600}, True) == {battery: 0}


def test_degraded_phase_holds_the_discharge_for_a_single_command():
    limiter, battery, _ = _degraded_discharge_limiter(600, requested_w=600)
    limiter.begin_cycle()

    assert limiter.limit_single_command(battery, 0, 1500) == (0, 600)
    assert limiter.limit_single_command(battery, 1500, 0) == (0, 0)


def test_an_idle_phase_holds_nothing_when_its_sensor_dies():
    _limiter_, battery, allocation = _degraded_discharge_limiter(0, requested_w=1500)

    assert allocation == {battery: 0}


def test_a_lasting_degradation_is_reported_in_repairs(monkeypatch):
    now = datetime.now(timezone.utc)
    created, deleted = _capture_warning_repairs(monkeypatch)
    battery = FakeCoordinator("L1 battery", PHASE_L1)
    limiter = _limiter(
        {
            "sensor.l1": _state(2.0, now=now, age_s=66),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [battery],
    )
    clock = {"now": now}
    monkeypatch.setattr(
        phase_power_limit_module.dt_util, "utcnow", lambda: clock["now"]
    )

    limiter.phase_snapshot(PHASE_L1)
    limiter.update_degraded_warning()
    assert created == []

    clock["now"] = now + timedelta(seconds=301)
    limiter.update_degraded_warning()
    assert len(created) == 1
    assert created[0][1]["translation_key"] == "three_phase_sensor_degraded"

    limiter.hass.states._states["sensor.l1"] = _state(2.0, now=clock["now"])
    limiter.phase_snapshot(PHASE_L1)
    limiter.update_degraded_warning()
    # The first healthy check of a run sweeps every phase (a persisted Repair
    # from before a restart); the recovery then deletes the L1 issue itself.
    assert deleted[-1][0][2].endswith(f"_{PHASE_L1}")





def test_partial_phase_configuration_fails_safe_for_three_phase_battery():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus],
    )
    # A sensor without its matching fuse size is invalid, not intentionally unused.
    limiter.config_entry.data[CONF_PHASE_3_FUSE_SIZE] = None
    limiter.refresh_config()

    snapshot = limiter.phase_snapshot(PHASE_L3)
    assert snapshot["reason"] == "invalid_configuration"
    assert snapshot["degraded"] is True
    assert limiter.limit_allocation({nexus: 9000}, True, [nexus]) == {nexus: 0}


def test_unconfigured_phase_clears_an_existing_degraded_repair_timer(monkeypatch):
    now = datetime.now(timezone.utc)
    created, deleted = _capture_warning_repairs(monkeypatch)
    battery = FakeCoordinator("Battery", PHASE_UNASSIGNED)
    limiter = _limiter({}, [battery], configured_phases=set())
    issue_id = f"three_phase_sensor_degraded_test-entry_{PHASE_L1}"
    limiter.config_entry.entry_id = "test-entry"
    limiter._degraded_since[PHASE_L1] = now - timedelta(seconds=301)
    limiter._degraded_warning_phases.add(PHASE_L1)

    limiter.phase_snapshot(PHASE_L1)
    limiter.update_degraded_warning()

    assert PHASE_L1 not in limiter._degraded_since
    assert created == []
    assert deleted
    assert any(item[0][2] == issue_id for item in deleted)


def test_three_phase_battery_is_limited_by_tightest_phase_when_charging():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(24, now=now),
        },
        [nexus],
    )

    allocation = limiter.limit_allocation({nexus: 9000}, True, [nexus])

    # L3 has only 1 A / 205 W of phase headroom; the three-phase setpoint
    # therefore cannot exceed three times that per-phase budget.
    assert allocation[nexus] == 615


def test_three_phase_battery_is_limited_by_tightest_phase_when_discharging():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(-24, now=now),
        },
        [nexus],
    )

    allocation = limiter.limit_allocation({nexus: 9000}, False, [nexus])

    assert allocation[nexus] == 615


def test_three_phase_direct_charge_command_uses_all_three_phase_budgets():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(24, now=now),
        },
        [nexus],
    )

    assert limiter.limit_single_command(nexus, 9000, 0) == (615, 0)


def test_three_phase_direct_discharge_command_uses_all_three_phase_budgets():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(-24, now=now),
        },
        [nexus],
    )

    assert limiter.limit_single_command(nexus, 0, 9000) == (0, 615)


def test_phase_limiter_uses_solis_active_power_not_battery_power():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE)
    # The generic controller would report the deliberately different battery
    # value. Phase protection must use the driver's AC active-power source.
    nexus.data["battery_power"] = 9000
    nexus.driver.phase_protection_power_w = lambda _data: -3000
    phase_current = -1000 / (230 * 0.90)
    limiter = _limiter(
        {
            "sensor.l1": _state(phase_current, now=now),
            "sensor.l2": _state(phase_current, now=now),
            "sensor.l3": _state(phase_current, now=now),
        },
        [nexus],
    )

    for phase in (PHASE_L1, PHASE_L2, PHASE_L3):
        assert limiter.phase_snapshot(phase)["base_a"] == pytest.approx(0, abs=0.01)


def test_missing_solis_active_power_falls_back_to_battery_power():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE)
    nexus.data["battery_power"] = -3000
    nexus.driver.phase_protection_power_w = lambda _data: None
    phase_current = -1000 / (230 * 0.90)
    limiter = _limiter(
        {
            "sensor.l1": _state(phase_current, now=now),
            "sensor.l2": _state(phase_current, now=now),
            "sensor.l3": _state(phase_current, now=now),
        },
        [nexus],
    )

    snapshot = limiter.phase_snapshot(PHASE_L1)
    assert snapshot["base_a"] == pytest.approx(0, abs=0.01)


@pytest.mark.parametrize("power_w", [3000, -3000])
def test_three_phase_battery_power_is_reconstructed_as_one_third_per_phase(power_w):
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE)
    nexus.data["battery_power"] = power_w
    phase_current = (power_w / 3) / (230 * 0.90)
    limiter = _limiter(
        {
            "sensor.l1": _state(phase_current, now=now),
            "sensor.l2": _state(phase_current, now=now),
            "sensor.l3": _state(phase_current, now=now),
        },
        [nexus],
    )

    for phase in (PHASE_L1, PHASE_L2, PHASE_L3):
        assert limiter.phase_snapshot(phase)["base_a"] == pytest.approx(0, abs=0.01)


def test_three_phase_battery_requires_all_three_phase_sensors():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus],
    )
    limiter.hass.states._states["sensor.l2"] = _state("unavailable", now=now)

    assert limiter.phase_snapshot(PHASE_L2)["degraded"] is True
    assert limiter.limit_allocation({nexus: 3000}, True) == {nexus: 0}


def test_three_phase_battery_appears_in_diagnostics_for_all_phases():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Zonneplan Nexus", PHASE_THREE_PHASE)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [nexus],
    )

    details = limiter.diagnostics()

    assert details["unassigned_batteries"] == []
    for phase in (PHASE_L1, PHASE_L2, PHASE_L3):
        assert details["phases"][phase]["batteries"] == ["Zonneplan Nexus"]



def test_diagnostics_reports_not_configured_when_no_phase_protection_is_set():
    limiter = _warning_limiter()

    assert limiter.diagnostics()["state"] == "not_configured"

def test_diagnostics_reports_not_configured_when_all_batteries_are_unassigned():
    now = datetime.now(timezone.utc)
    unassigned = FakeCoordinator("Zonneplan Nexus", PHASE_UNASSIGNED)
    limiter = _limiter(
        {
            "sensor.l1": _state(0, now=now),
            "sensor.l2": _state(0, now=now),
            "sensor.l3": _state(0, now=now),
        },
        [unassigned],
    )

    details = limiter.diagnostics()

    # Configured phase meters do not activate protection unless a battery
    # is assigned and its automatic commands can be constrained.
    assert details["state"] == "not_configured"
    assert details["unassigned_batteries"] == ["Zonneplan Nexus"]
    assert details["degraded_phases"] == []



def test_three_phase_battery_uses_only_configured_phase_budgets():
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter(
        {"sensor.l1": _state(24, now=now), "sensor.l2": _state(0, now=now)},
        [nexus],
        configured_phases={PHASE_L1, PHASE_L2},
    )
    assert limiter.limit_allocation({nexus: 9000}, True, [nexus]) == {nexus: 615}


def test_three_phase_battery_is_not_limited_when_no_phase_is_configured():
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    limiter = _limiter({}, [nexus], configured_phases=set())
    assert limiter.has_degraded_phase() is False
    assert limiter.limit_allocation({nexus: 9000}, True, [nexus]) == {nexus: 9000}
    assert limiter.limit_single_command(nexus, 9000, 0) == (9000, 0)


def test_three_phase_direct_command_is_not_reported_limited_by_battery_maximum():
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=2500)
    limiter = _limiter({}, [nexus], configured_phases=set())

    assert limiter.limit_single_command(nexus, 9000, 0) == (2500, 0)
    assert limiter._limited_batteries == {}


def test_unconfigured_phase_does_not_start_degraded_repair_timer(monkeypatch):
    now = datetime.now(timezone.utc)
    created, _deleted = _capture_warning_repairs(monkeypatch)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE)
    limiter = _limiter(
        {"sensor.l1": _state(0, now=now), "sensor.l2": _state(0, now=now)},
        [nexus],
        configured_phases={PHASE_L1, PHASE_L2},
    )
    snapshot = limiter.phase_snapshot(PHASE_L3)
    assert snapshot["reason"] == "not_configured"
    assert snapshot["degraded"] is False
    assert PHASE_L3 not in limiter._degraded_since
    limiter.update_degraded_warning()
    assert created == []


@pytest.mark.parametrize("limiting_phase", [PHASE_L1, PHASE_L2, PHASE_L3])
def test_backcalc_recognizes_three_phase_battery_at_any_configured_phase_limit(limiting_phase):
    now = datetime.now(timezone.utc)
    nexus = FakeCoordinator("Nexus", PHASE_THREE_PHASE, max_power=9000)
    nexus.commanded_charge_power = 3000
    currents = {PHASE_L1: 0, PHASE_L2: 0, PHASE_L3: 0}
    currents[limiting_phase] = 24.9
    limiter = _limiter(
        {f"sensor.{phase}": _state(value, now=now) for phase, value in currents.items()},
        [nexus],
    )
    controller = SimpleNamespace(
        coordinators=[nexus],
        _phase_power_limiter=limiter,
        saturation_backcalc_threshold=50,
    )
    assert ChargeDischargeController._backcalc_is_saturated(controller, True) is True
