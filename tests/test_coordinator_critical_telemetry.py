"""Regression tests for partial critical-telemetry failures (issue #26)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.omnibattery.drivers.base import CRITICAL_CONTROL_KEYS, ReadGroup
from custom_components.omnibattery.infra.coordinator import (
    MarstekVenusDataUpdateCoordinator,
)


def _coordinator(
    *,
    critical_succeeds: bool,
    other_succeeds: bool = True,
    reconnect_threshold: int = 99,
):
    critical_group = ReadGroup("high", ("battery_soc",))
    other_group = ReadGroup("high", ("temperature",))

    async def read_telemetry(keys):
        if keys == ["battery_soc"]:
            return {"battery_soc": 80} if critical_succeeds else {}
        return {"temperature": 25} if other_succeeds else {}

    driver = SimpleNamespace(
        read_groups=[critical_group, other_group],
        read_telemetry=read_telemetry,
        control_dependency_keys=set(),
        critical_control_keys=CRITICAL_CONTROL_KEYS,
        active_alarms=lambda data: [],
    )
    registry = SimpleNamespace(
        async_get_entity_id=lambda *args: None,
        entities={},
    )
    coordinator = SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        driver=driver,
        _def_by_key={
            "battery_soc": {"key": "battery_soc"},
            "temperature": {"key": "temperature"},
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
        _max_failures_before_reconnect=reconnect_threshold,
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
    return coordinator, critical_group


async def test_successful_bms_group_does_not_hide_failed_critical_group():
    coordinator, _ = _coordinator(critical_succeeds=False)

    for _ in range(3):
        coordinator._last_update_times.clear()
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator._consecutive_failures == 0
    coordinator.async_reconnect_fresh.assert_awaited_once()


async def test_critical_group_success_clears_its_failure_streak():
    coordinator, critical_group = _coordinator(critical_succeeds=True)
    coordinator._critical_group_failures[critical_group.keys] = 2

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert critical_group.keys not in coordinator._critical_group_failures
    coordinator.async_reconnect_fresh.assert_not_awaited()


async def test_aggregate_and_critical_failures_trigger_only_one_reconnect():
    coordinator, _ = _coordinator(
        critical_succeeds=False,
        other_succeeds=False,
        reconnect_threshold=3,
    )

    for _ in range(3):
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    coordinator.async_reconnect_fresh.assert_awaited_once()


async def test_a_snapshot_of_only_none_is_not_an_answer():
    """#934: a Marstek that answers nothing still hands back the pack slots its
    probe wrote off, purged to None. That counted as a read, so a Venus A that
    started switched off "recovered" every third poll and reloaded the entry."""
    coordinator, _ = _coordinator(critical_succeeds=False)
    coordinator._consecutive_failures = 2
    coordinator.data = {"temperature": 25}
    coordinator.reload_entry_when_reachable = True  # started unreachable
    coordinator._config_entry = SimpleNamespace(entry_id="abc", data={})
    coordinator.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_schedule_reload=Mock()), data={}
    )

    async def purge_only(keys):
        return dict.fromkeys(keys)

    coordinator.driver.read_telemetry = purge_only

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator._consecutive_failures == 3
    assert coordinator._is_connected is False
    assert coordinator.data["temperature"] is None  # the purge still lands
    coordinator.hass.config_entries.async_schedule_reload.assert_not_called()
    assert coordinator.reload_entry_when_reachable is True


async def test_configured_capacity_is_injected_for_drivers_without_nominal_capacity():
    coordinator, _ = _coordinator(critical_succeeds=True)
    coordinator.capabilities = SimpleNamespace(
        has_energy_counters=False,
        has_nominal_capacity=False,
        has_daily_energy_counters=False,
    )
    coordinator.battery_capacity_kwh = 5.28

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator.data["battery_total_energy"] == 5.28


@pytest.mark.parametrize("configured,expected", [(0, 1.92), (5.28, 5.28)])
async def test_detected_capacity_and_manual_override(configured, expected):
    coordinator, _ = _coordinator(critical_succeeds=True)
    coordinator.capabilities.has_nominal_capacity = False
    coordinator.battery_capacity_kwh = configured
    coordinator.driver.read_telemetry = AsyncMock(return_value={
        "battery_soc": 50, "battery_total_energy": 1.92,
    })
    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
    assert coordinator.data["battery_total_energy"] == expected


async def test_unknown_detected_capacity_clears_previous_total():
    coordinator, _ = _coordinator(critical_succeeds=True)
    coordinator.capabilities.has_nominal_capacity = False
    coordinator.data["battery_total_energy"] = 1.92
    coordinator.driver.read_telemetry = AsyncMock(return_value={
        "battery_soc": 50, "battery_total_energy": None,
    })
    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
    assert coordinator.data["battery_total_energy"] is None


def _power_limit_coordinator(
    *, version: str, device_charge: int, device_discharge: int,
    user_charge: int, user_discharge: int,
):
    group = ReadGroup("high", ("max_charge_power", "max_discharge_power"))

    async def read_telemetry(keys):
        return {
            "max_charge_power": device_charge,
            "max_discharge_power": device_discharge,
        }

    driver = SimpleNamespace(
        read_groups=[group],
        read_telemetry=read_telemetry,
        control_dependency_keys=set(),
        critical_control_keys=CRITICAL_CONTROL_KEYS,
        active_alarms=lambda data: [],
    )
    registry = SimpleNamespace(
        async_get_entity_id=lambda *args: None,
        entities={},
    )
    return SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        brand="marstek",
        battery_version=version,
        driver=driver,
        _def_by_key={
            "max_charge_power": {"key": "max_charge_power"},
            "max_discharge_power": {"key": "max_discharge_power"},
        },
        _get_entity_type=lambda definition, fallback_key=None: "number",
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
            has_energy_counters=True,
            has_daily_energy_counters=True,
            has_nominal_capacity=True,
        ),
        battery_capacity_kwh=0,
        _alarm_notifier=SimpleNamespace(check=AsyncMock()),
        number_definitions=[
            {"key": "max_charge_power"},
            {"key": "max_discharge_power"},
        ],
        user_max_charge_power=user_charge,
        user_max_discharge_power=user_discharge,
        needs_software_max_charge=False,
        needs_software_max_discharge=False,
        needs_software_power_cap=version in ("v2", "v3"),
        max_charge_power=2500,
        max_discharge_power=2500,
    )


@pytest.mark.parametrize("version", ["v2", "v3"])
async def test_venus_e_polling_preserves_user_power_caps(version):
    coordinator = _power_limit_coordinator(
        version=version,
        device_charge=800,
        device_discharge=2500,
        user_charge=500,
        user_discharge=1200,
    )

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator.data["max_charge_power"] == 800
    assert coordinator.data["max_discharge_power"] == 2500
    assert coordinator.max_charge_power == 500
    assert coordinator.max_discharge_power == 1200


async def test_non_venus_e_polling_keeps_register_value_as_effective_cap():
    coordinator = _power_limit_coordinator(
        version="vA",
        device_charge=800,
        device_discharge=2500,
        user_charge=500,
        user_discharge=1200,
    )

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator.max_charge_power == 800
    assert coordinator.max_discharge_power == 2500


async def test_lifetime_energy_totals_are_dependencies_for_derived_daily_energy():
    """Daily v3/Anker sensors must work when lifetime entities are disabled."""
    total_group = ReadGroup("low", ("total_charging_energy",))
    driver = SimpleNamespace(
        read_groups=[total_group],
        read_telemetry=AsyncMock(return_value={"total_charging_energy": 49100}),
        control_dependency_keys=set(),
        critical_control_keys=CRITICAL_CONTROL_KEYS,
        active_alarms=lambda data: [],
    )
    disabled_entry = SimpleNamespace(disabled=True, disabled_by="user")
    registry = SimpleNamespace(
        async_get_entity_id=lambda *args: "sensor.battery_total_charging_energy",
        entities={"sensor.battery_total_charging_energy": disabled_entry},
    )
    coordinator = SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        driver=driver,
        _def_by_key={
            "total_charging_energy": {
                "key": "total_charging_energy", "scale": 0.01,
                "precision": 2, "state_class": "total_increasing",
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
            has_energy_counters=True, has_daily_energy_counters=False
        ),
        battery_capacity_kwh=0,
        _alarm_notifier=SimpleNamespace(check=AsyncMock()),
    )

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    driver.read_telemetry.assert_awaited_once_with(["total_charging_energy"])
    assert coordinator.data["total_charging_energy"] == 491.0


@pytest.mark.parametrize("limit_on", [True, False])
async def test_the_temperature_limit_keeps_its_reading_when_the_entity_is_disabled(limit_on):
    """D#1150: without the reading the limit was silently off."""
    driver = SimpleNamespace(
        read_groups=[ReadGroup("medium", ("internal_temperature",))],
        read_telemetry=AsyncMock(return_value={"internal_temperature": 412}),
        control_dependency_keys=set(),
        critical_control_keys=CRITICAL_CONTROL_KEYS,
        active_alarms=lambda data: [],
    )
    coordinator = SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        driver=driver,
        _config_entry=SimpleNamespace(data={"enable_temp_charge_limit": limit_on}),
        _def_by_key={
            "internal_temperature": {
                "key": "internal_temperature", "scale": 0.1, "precision": 1,
            },
        },
        _get_entity_type=lambda definition, fallback_key=None: "sensor",
        _entity_registry=SimpleNamespace(
            async_get_entity_id=lambda *args: "sensor.battery_internal_temperature",
            entities={
                "sensor.battery_internal_temperature": SimpleNamespace(
                    disabled=True, disabled_by="user"
                )
            },
        ),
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
            has_energy_counters=False, has_daily_energy_counters=False
        ),
        battery_capacity_kwh=0,
        _alarm_notifier=SimpleNamespace(check=AsyncMock()),
    )

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    assert coordinator.data.get("internal_temperature") == (41.2 if limit_on else None)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("v2", {"internal_mos1_temperature": 35001, "internal_mos2_temperature": 35002}),
        *(
            (version, {
                "internal_mos1_temperature": 35001,
                "max_cell_temperature": 35010,
                "min_cell_temperature": 35011,
            })
            for version in ("v3", "vEMax", "vA", "vD")
        ),
    ],
)
async def test_marstek_extra_temperatures_cost_no_read_until_enabled(
    version, expected, enabled
):
    """D#1150: off by default, and a disabled one never reaches the Modbus link."""
    from custom_components.omnibattery.drivers import MarstekModbusDriver

    driver = MarstekModbusDriver("192.0.2.10", 502, version)
    registers = {35001, 35002, 35010, 35011}
    reads = []

    async def read_raw(start, count, **_kwargs):
        reads.append((start, count))
        return [0x10000 - 55] * count if start in registers else None  # -5.5 °C

    driver._client._read_raw = read_raw
    definitions = {d["key"]: d for d in driver.all_definitions}
    found = {k: d for k, d in definitions.items() if d.get("register") in registers}
    assert {k: d["register"] for k, d in found.items()} == expected
    assert all(d["enabled_by_default"] is False for d in found.values())

    coordinator, _ = _coordinator(critical_succeeds=True)
    coordinator.driver, coordinator.capabilities = driver, driver.capabilities
    coordinator._def_by_key = definitions
    coordinator._entity_registry = SimpleNamespace(
        async_get_entity_id=lambda _type, _domain, unique_id: unique_id,
        entities={
            f"{coordinator.device_key}_{key}": SimpleNamespace(
                disabled=not enabled, disabled_by=None if enabled else "integration"
            )
            for key in expected
        },
    )

    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    # (first register, how many) of every request that reached one of the four
    touched = [r for r in reads if registers & set(range(r[0], r[0] + r[1]))]
    if enabled:
        assert touched == ([(35001, 2)] if version == "v2" else [(35010, 2), (35001, 1)])
        assert {k: coordinator.data[k] for k in expected} == dict.fromkeys(expected, -5.5)
    else:
        assert touched == []
        assert coordinator.data.keys().isdisjoint(expected)


async def _poll_with_a_write_in_flight(*, write_behind: str):
    """One poll pass with a -265 W command going in behind the ``write_behind``
    group's read. Returns (battery registers, coordinator)."""
    from custom_components.omnibattery.drivers import SetpointResult

    device = {"force_mode": 0, "set_charge_power": 0, "set_discharge_power": 0}
    reading, answer = asyncio.Event(), asyncio.Event()
    setpoints = ReadGroup("high", tuple(device))
    other = ReadGroup("high", ("battery_soc",))

    async def read_telemetry(keys):
        snapshot = dict(device) if "force_mode" in keys else {"battery_soc": 80}
        if (write_behind == "setpoints") == ("force_mode" in keys):
            reading.set()
            await answer.wait()
        return snapshot

    async def apply_setpoint(net, read_back=True):
        device.update(force_mode=2, set_discharge_power=-net)
        # The echo is the commanded value; the register still ramps to it.
        return SetpointResult(
            ok=True, net_power_w=net, confirmed=False,
            applied={**device, "set_discharge_power": 999},
        )

    coordinator, _ = _coordinator(critical_succeeds=True)
    coordinator.driver.read_groups = (
        [setpoints, other] if write_behind == "setpoints" else [other, setpoints]
    )
    coordinator.driver.read_telemetry = read_telemetry
    coordinator.driver.apply_setpoint = apply_setpoint
    coordinator._def_by_key.update({key: {"key": key} for key in device})
    coordinator.data = {**device, "battery_soc": 80}
    coordinator.max_charge_power = coordinator.max_discharge_power = 2500

    poll = asyncio.create_task(
        MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
    )
    await reading.wait()
    write = asyncio.create_task(
        MarstekVenusDataUpdateCoordinator.apply_power(coordinator, -265, read_back=False)
    )
    await asyncio.sleep(0)  # the control loop now waits on the lock
    answer.set()
    await asyncio.gather(poll, write)
    return device, coordinator


async def test_poll_does_not_undo_the_echo_of_a_write_made_during_its_pass():
    """#1030: the pass read the set-points, yielded, the command went in, and
    the end-of-pass merge put "idle" back over its echo. The stop one cycle
    later then read "already idle" and was skipped with no warning."""
    device, coordinator = await _poll_with_a_write_in_flight(write_behind="setpoints")

    assert device["force_mode"] == 2  # the battery is discharging
    assert coordinator.data["force_mode"] == 2
    assert coordinator.data["set_discharge_power"] == 999  # the write's echo
    assert coordinator.data["battery_soc"] == 80  # the rest of the pass lands


async def test_a_read_taken_after_the_write_still_wins():
    device, coordinator = await _poll_with_a_write_in_flight(write_behind="other")

    assert coordinator.data["set_discharge_power"] == device["set_discharge_power"] == 265
