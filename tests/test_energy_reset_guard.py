"""Tests for ``is_untrusted_energy_reading`` (coordinator.py).

Regression for daily charge/discharge energy sensors occasionally reading 0
mid-day (comm noise on the Modbus/HTTP read), which HA's total_increasing
statistics treated as a legitimate meter reset - double-counting the energy
once the real value reappeared, and skewing the Home Consumption calc. Only a
drop to exactly 0 for a "daily" counter near local midnight is a real reset;
anywhere else it must be discarded like any other implausible backward jump.
"""
from __future__ import annotations

from datetime import datetime

from custom_components.omnibattery.infra import coordinator as coordinator_module
from custom_components.omnibattery.infra.coordinator import is_untrusted_energy_reading


def _set_now(monkeypatch, hour, minute):
    monkeypatch.setattr(
        coordinator_module.dt_util, "now", lambda: datetime(2026, 7, 1, hour, minute)
    )


def test_midday_zero_on_daily_counter_is_discarded(monkeypatch):
    _set_now(monkeypatch, 15, 0)
    assert is_untrusted_energy_reading("total_daily_charging_energy", 0, 1.34) is True


def test_midnight_zero_on_daily_counter_is_accepted(monkeypatch):
    _set_now(monkeypatch, 0, 2)
    assert is_untrusted_energy_reading("total_daily_charging_energy", 0, 2.41) is False


def test_midday_zero_on_lifetime_counter_is_discarded(monkeypatch):
    _set_now(monkeypatch, 15, 0)
    assert is_untrusted_energy_reading("total_charging_energy", 0, 491.0) is True


def test_partial_read_backward_jump_is_discarded(monkeypatch):
    _set_now(monkeypatch, 15, 0)
    assert is_untrusted_energy_reading("total_charging_energy", 50.0, 491.0) is True


def test_normal_increase_is_accepted(monkeypatch):
    _set_now(monkeypatch, 15, 0)
    assert is_untrusted_energy_reading("total_daily_charging_energy", 1.5, 1.34) is False


def test_first_reading_with_no_previous_is_accepted():
    assert is_untrusted_energy_reading("total_daily_charging_energy", 0, None) is False


def test_negative_reading_is_discarded_even_without_previous():
    # Signed int32 0xFFFFFFFF * 0.01 on total_discharging_energy decodes to -0.01 kWh.
    assert is_untrusted_energy_reading("total_discharging_energy", -0.01, None) is True
    assert is_untrusted_energy_reading("total_discharging_energy", -0.01, 491.0) is True


def test_non_finite_readings_are_discarded():
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert is_untrusted_energy_reading("total_charging_energy", bad, None) is True
        assert is_untrusted_energy_reading("total_charging_energy", bad, 100.0) is True


def test_implausible_ceiling_is_discarded_even_without_previous():
    # Unsigned uint32 0xFFFFFFFF * 0.01 decodes to 42,949,672.95 kWh.
    huge = 42_949_672.95
    assert is_untrusted_energy_reading("total_charging_energy", huge, None) is True
    assert is_untrusted_energy_reading("total_charging_energy", huge, 0.0) is True
    assert is_untrusted_energy_reading("total_charging_energy", huge, 491.0) is True


def test_upward_spike_is_discarded_once_baseline_exists():
    assert (
        is_untrusted_energy_reading(
            "total_charging_energy",
            491.0 + coordinator_module.MAX_PLAUSIBLE_ENERGY_JUMP_KWH + 1.0,
            491.0,
        )
        is True
    )
    # 0x0001_0000 step at 0.01 kWh/LSB (+655.36 kWh partial high-word read).
    assert is_untrusted_energy_reading("total_charging_energy", 1310.71, 655.35) is True
    assert is_untrusted_energy_reading("total_charging_energy", 775.36, 120.0) is True
    # Normal increments well below MAX_PLAUSIBLE_ENERGY_JUMP_KWH pass.
    assert is_untrusted_energy_reading("total_charging_energy", 493.5, 491.0) is False
    assert is_untrusted_energy_reading("total_charging_energy", 800.0, 491.0) is False
    # Large legitimate lifetime total on first read (prev is None or 0) passes.
    assert is_untrusted_energy_reading("total_charging_energy", 12_345.67, None) is False
    assert is_untrusted_energy_reading("total_charging_energy", 12_345.67, 0.0) is False


def test_boolean_values_are_ignored():
    assert is_untrusted_energy_reading("total_charging_energy", True, 100.0) is False
    assert is_untrusted_energy_reading("total_charging_energy", 100.0, False) is False


async def test_coordinator_discards_implausible_energy_without_previous_value(caplog):
    """Structurally invalid readings advance the poll clock; transient spikes retry."""
    import asyncio
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from custom_components.omnibattery.drivers.base import ReadGroup
    from custom_components.omnibattery.infra.coordinator import (
        MarstekVenusDataUpdateCoordinator,
    )

    energy_group = ReadGroup("low", ("total_discharging_energy", "total_charging_energy"))
    driver = SimpleNamespace(
        read_groups=[energy_group],
        read_telemetry=AsyncMock(
            return_value={
                "total_discharging_energy": -1,       # -0.01 kWh after scale
                "total_charging_energy": 4_294_967_295,  # 42,949,672.95 kWh after scale
            }
        ),
        control_dependency_keys=set(),
        critical_control_keys=frozenset(),
        active_alarms=lambda data: [],
    )
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None, entities={})
    coordinator = SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        driver=driver,
        _def_by_key={
            "total_discharging_energy": {
                "key": "total_discharging_energy",
                "scale": 0.01,
                "precision": 2,
                "state_class": "total_increasing",
            },
            "total_charging_energy": {
                "key": "total_charging_energy",
                "scale": 0.01,
                "precision": 2,
                "state_class": "total_increasing",
            },
        },
        _get_entity_type=lambda definition, fallback_key=None: "sensor",
        _entity_registry=registry,
        _is_shutting_down=False,
        _suspension_reset_time=None,
        _last_update_times={},
        _critical_group_failures={},
        boost_fast_poll_until=0.0,
        lock=asyncio.Lock(),
        _consecutive_failures=0,
        _max_failures_before_reconnect=99,
        _max_failures_before_suspend=100,
        _is_connected=True,
        data={},
        async_reconnect_fresh=AsyncMock(return_value=True),
        capabilities=SimpleNamespace(
            has_energy_counters=True, has_daily_energy_counters=True
        ),
        battery_capacity_kwh=0,
        _alarm_notifier=SimpleNamespace(check=AsyncMock()),
    )

    with caplog.at_level(logging.DEBUG):
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert "total_discharging_energy" not in coordinator.data
    assert "total_charging_energy" not in coordinator.data
    # Structurally invalid values advance the poll clock so a 30 s error register
    # is not hammered every 1.5 s.
    assert energy_group.keys in coordinator._last_update_times
    assert "Discarding implausible total_increasing reading" in caplog.text

    # Transient high-word / backward spikes with a baseline do NOT advance the clock
    # so the next 1.5 s poll retries them immediately.
    coordinator.data = {"total_charging_energy": 120.0, "total_discharging_energy": 491.0}
    coordinator._last_update_times.clear()
    driver.read_telemetry = AsyncMock(
        return_value={
            "total_charging_energy": 77536,    # 775.36 kWh (+655.36 kWh spike)
            "total_discharging_energy": 5000,  # 50.00 kWh (partial backward jump)
        }
    )
    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator.data["total_charging_energy"] == 120.0
    assert coordinator.data["total_discharging_energy"] == 491.0
    assert energy_group.keys not in coordinator._last_update_times


async def test_coordinator_recovers_from_bad_first_reading_and_battery_reset(
    monkeypatch, caplog
):
    """Consistent readings unblock a bad startup baseline and log WARNING at threshold."""
    import asyncio
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from custom_components.omnibattery.drivers.base import ReadGroup
    from custom_components.omnibattery.infra.coordinator import (
        MarstekVenusDataUpdateCoordinator,
    )

    _set_now(monkeypatch, 15, 0)
    energy_group = ReadGroup("low", ("total_charging_energy",))
    driver = SimpleNamespace(
        read_groups=[energy_group],
        read_telemetry=AsyncMock(return_value={}),
        control_dependency_keys=set(),
        critical_control_keys=frozenset(),
        active_alarms=lambda data: [],
    )
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None, entities={})
    coordinator = SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        driver=driver,
        _def_by_key={
            "total_charging_energy": {
                "key": "total_charging_energy",
                "scale": 0.01,
                "precision": 2,
                "state_class": "total_increasing",
            },
        },
        _get_entity_type=lambda definition, fallback_key=None: "sensor",
        _entity_registry=registry,
        _is_shutting_down=False,
        _suspension_reset_time=None,
        _last_update_times={},
        _critical_group_failures={},
        boost_fast_poll_until=0.0,
        lock=asyncio.Lock(),
        _consecutive_failures=0,
        _max_failures_before_reconnect=99,
        _max_failures_before_suspend=100,
        _is_connected=True,
        # Partial first read on startup lost its high word: 491.00 kWh instead of 1,146.36 kWh.
        data={"total_charging_energy": 491.0},
        async_reconnect_fresh=AsyncMock(return_value=True),
        capabilities=SimpleNamespace(
            has_energy_counters=True, has_daily_energy_counters=True
        ),
        battery_capacity_kwh=0,
        _alarm_notifier=SimpleNamespace(check=AsyncMock()),
    )

    with caplog.at_level(logging.WARNING):
        # Polls 1 & 2: rejected without advancing clock; immediate retry on next tick.
        for raw in (114_636, 114_636):
            driver.read_telemetry = AsyncMock(
                return_value={"total_charging_energy": raw}
            )
            await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
            assert coordinator.data["total_charging_energy"] == 491.0
            assert energy_group.keys not in coordinator._last_update_times

        # Poll 3: consistent real value unblocks baseline and logs WARNING.
        driver.read_telemetry = AsyncMock(return_value={"total_charging_energy": 114_637})
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
        assert coordinator.data["total_charging_energy"] == 1146.37
        assert energy_group.keys in coordinator._last_update_times
        assert "Accepting new total_increasing baseline" in caplog.text

        # Single-poll +655.36 kWh transient glitch is still discarded without moving baseline.
        coordinator._last_update_times.clear()
        driver.read_telemetry = AsyncMock(return_value={"total_charging_energy": 180_173})
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
        assert coordinator.data["total_charging_energy"] == 1146.37
        driver.read_telemetry = AsyncMock(return_value={"total_charging_energy": 114_640})
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
        assert coordinator.data["total_charging_energy"] == 1146.40

        # Backward jump after battery/counter replacement confirms on 3rd consistent poll.
        for raw in (1250, 1250):
            coordinator._last_update_times.clear()
            driver.read_telemetry = AsyncMock(return_value={"total_charging_energy": raw})
            await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
            assert coordinator.data["total_charging_energy"] == 1146.40
        driver.read_telemetry = AsyncMock(return_value={"total_charging_energy": 1251})
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
        assert coordinator.data["total_charging_energy"] == 12.51

        # Repeated mid-day zeros NEVER adopt 0, warn at poll 3, and back off poll clock.
        caplog.clear()
        for idx in range(4):
            coordinator._last_update_times.clear()
            driver.read_telemetry = AsyncMock(return_value={"total_charging_energy": 0})
            await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
            assert coordinator.data["total_charging_energy"] == 12.51
            assert (energy_group.keys in coordinator._last_update_times) is (idx >= 2)
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "Repeatedly discarding unexpected zero" in warnings[0].message

        # Repeated structurally invalid readings warn once at poll 3 and keep clock moving.
        caplog.clear()
        for _ in range(4):
            coordinator._last_update_times.clear()
            driver.read_telemetry = AsyncMock(
                return_value={"total_charging_energy": 4_294_967_295}
            )
            await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
            assert coordinator.data["total_charging_energy"] == 12.51
            assert energy_group.keys in coordinator._last_update_times
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "Repeatedly discarding invalid total_increasing reading" in warnings[0].message
