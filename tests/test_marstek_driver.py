"""Unit tests for the Marstek Modbus driver (driver abstraction Phase 1).

The driver is exercised with an injected fake Modbus client, so no hardware and
no Home Assistant are needed. These pin the brand-specific logic that later
phases move out of the coordinator and control loop:

* capabilities derived from the firmware version,
* the logical-key -> register telemetry read,
* the signed-net-power -> force_mode + charge/discharge translation.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery.drivers import (
    DriverCapabilities,
    MarstekModbusDriver,
)
from custom_components.omnibattery.const import (
    MESSAGE_WAIT_MS,
    MESSAGE_WAIT_MS_RS485_GATEWAY,
    READ_TIMEOUT_S,
    REGISTER_MAP,
)
from custom_components.omnibattery.drivers.marstek import max_power_for_battery_version
from custom_components.omnibattery.drivers.marstek_client import BLOCK_REFUSED


def _fake_client():
    client = AsyncMock()
    client.async_write_register = AsyncMock(return_value=True)
    client.async_read_register = AsyncMock(return_value=0)
    return client


def _driver(version="v3", definitions=None, client=None, **kw):
    if version == "vD" and "ems_version" not in kw:
        kw["ems_version"] = 149
    return MarstekModbusDriver(
        "1.2.3.4", 502, version,
        definitions=definitions or [],
        client=client or _fake_client(),
        **kw,
    )


_DEFS = [
    {"key": "battery_soc", "register": 37005, "data_type": "uint16"},
    {"key": "battery_power", "register": 30001, "data_type": "int16", "count": 1},
    {"key": "no_register", "name": "calc-only"},  # no register -> not indexed
]


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch):
    """Skip the real 0.2 s post-write settle so readback tests stay fast."""
    async def _instant(*_a, **_k):
        return None

    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.asyncio.sleep",
        _instant,
    )


# ----------------------------------------------------------------------
# capabilities
# ----------------------------------------------------------------------
def test_v2_reports_hardware_soc_cutoff():
    assert _driver("v2").capabilities.hardware_soc_cutoff is True


@pytest.mark.parametrize("version", ["v3", "vA", "vD"])
def test_v3_family_has_no_hardware_cutoff(version):
    assert _driver(version).capabilities.hardware_soc_cutoff is False


@pytest.mark.parametrize("version,expected", [
    ("v2", "Venus E v2"),
    ("v3", "Venus E v3"),
    ("vA", "Venus A"),
    ("vD", "Venus D"),
])
def test_model_label_is_correct(version, expected):
    assert _driver(version).model_label == expected


def test_capabilities_carry_power_envelope_and_force_mode():
    caps = _driver("v3", max_charge_power_w=800, max_discharge_power_w=1200).capabilities
    assert isinstance(caps, DriverCapabilities)
    assert caps.max_charge_power_w == 800
    assert caps.max_discharge_power_w == 1200
    assert caps.has_force_mode is True
    assert caps.push_telemetry is False


def test_capability_envelope_uses_hardware_ceiling_not_user_limit():
    """With real definitions, the apply-path clamp is the model's hardware
    register max, not the per-battery user limit — otherwise raising
    max_charge_power at runtime can't lift charging above the value configured at
    setup (the controller already enforces the user limit upstream)."""
    drv = MarstekModbusDriver(
        "1.2.3.4", 502, "v2",
        max_charge_power_w=800,       # low user setting must NOT cap the envelope
        max_discharge_power_w=800,
        client=_fake_client(),        # definitions=None -> real v2 defs load
    )
    assert drv.capabilities.max_charge_power_w == 2500
    assert drv.capabilities.max_discharge_power_w == 2500


@pytest.mark.parametrize("version", ["v2", "v3", "vEMax", "vA", "vD"])
def test_no_hardware_power_floor(version):
    """min_*_power_w must come from the setpoint registers (min 0), not from
    max_charge_power's min (800 W on v2/v3). The latter is only the lowest
    ceiling the user may configure; reading it as a floor clamped predictive
    charging to 800 W of grid import."""
    drv = MarstekModbusDriver(
        "1.2.3.4", 502, version,
        client=_fake_client(),        # definitions=None -> real defs load
        **({"ems_version": 149} if version == "vD" else {}),
    )
    assert drv.capabilities.min_charge_power_w == 0
    assert drv.capabilities.min_discharge_power_w == 0


@pytest.mark.parametrize("ems_version,expected", [
    (None, 2200),
    (147, 2200),
    (148, 2200),
    (149, 2500),
    (150, 2500),
])
def test_venus_d_power_ceiling_depends_on_ems_firmware(ems_version, expected):
    assert max_power_for_battery_version("vD", ems_version) == expected
    drv = MarstekModbusDriver(
        "1.2.3.4", 502, "vD", client=_fake_client(), ems_version=ems_version
    )
    assert drv.capabilities.max_charge_power_w == expected
    assert drv.capabilities.max_discharge_power_w == expected
    power_defs = {
        d["key"]: d["max"]
        for d in drv.number_definitions
        if d["key"] in {
            "set_charge_power", "set_discharge_power",
            "max_charge_power", "max_discharge_power",
        }
    }
    assert set(power_defs.values()) == {expected}


def test_venus_d_power_ceiling_updates_when_firmware_is_detected():
    drv = MarstekModbusDriver("1.2.3.4", 502, "vD", client=_fake_client())
    assert drv.capabilities.max_charge_power_w == 2200

    assert drv.update_ems_version(149) is True
    assert drv.capabilities.max_charge_power_w == 2500
    assert {d["max"] for d in drv.number_definitions if "power" in d["key"]} == {2500}

    assert drv.update_ems_version(147) is True
    assert drv.capabilities.max_discharge_power_w == 2200


def test_mppt_pv_capability_derived_from_definitions():
    # MPPT/PV presence comes from the seeded entity definitions (Venus D/A),
    # not the version string.
    no_pv = _driver("v3", definitions=_DEFS).capabilities
    assert no_pv.has_mppt_pv is False
    with_pv = _driver(
        "vD",
        definitions=_DEFS + [{"key": "mppt1_power", "register": 33000, "data_type": "uint16"}],
    ).capabilities
    assert with_pv.has_mppt_pv is True


def test_alarm_registers_capability_derived_from_definitions():
    no_alarm = _driver("v3", definitions=_DEFS).capabilities
    assert no_alarm.has_alarm_registers is False
    with_alarm = _driver(
        "v2",
        definitions=_DEFS + [{"key": "alarm_status", "register": 36000, "data_type": "uint32"}],
    ).capabilities
    assert with_alarm.has_alarm_registers is True


@pytest.mark.parametrize("version", ["v2", "v3", "vEMax", "vA", "vD"])
def test_rs485_control_capability(version):
    assert _driver(version).capabilities.has_rs485_control is True


def test_v3_driver_declares_supplemental_discharge_inputs():
    driver = _driver("v3")

    assert driver.supplemental_discharge_dependency_keys == frozenset(
        {"ac_offgrid_power", "inverter_state"}
    )


@pytest.mark.parametrize("version", ["v2", "vA", "vD"])
def test_other_marstek_models_do_not_declare_supplemental_discharge(version):
    driver = _driver(version)

    assert driver.supplemental_discharge_dependency_keys == frozenset()
    assert driver.supplemental_discharge_power_w(
        {"ac_offgrid_power": 1000, "inverter_state": 4},
        frozenset({"ac_offgrid_power"}),
    ) is None


def test_v3_driver_normalizes_only_fresh_backup_mode_output():
    driver = _driver("v3")
    backup_data = {"ac_offgrid_power": 1000, "inverter_state": 4}

    assert driver.supplemental_discharge_power_w(
        backup_data,
        frozenset(),
    ) is None
    assert driver.supplemental_discharge_power_w(
        backup_data,
        frozenset({"ac_offgrid_power"}),
    ) == 1000.0
    assert driver.supplemental_discharge_power_w(
        {"ac_offgrid_power": 1000, "inverter_state": 6},
        frozenset({"ac_offgrid_power"}),
    ) == 0.0


# ----------------------------------------------------------------------
# entity definitions (loaded from the version, Phase 4b)
# ----------------------------------------------------------------------
def test_definitions_loaded_from_version_when_not_injected():
    # Production passes no definitions: the driver loads this version's real set.
    from custom_components.omnibattery.const import (
        SENSOR_DEFINITIONS,
        NUMBER_DEFINITIONS,
        SELECT_DEFINITIONS,
        SWITCH_DEFINITIONS,
        BINARY_SENSOR_DEFINITIONS,
        BUTTON_DEFINITIONS,
    )
    from custom_components.omnibattery.drivers.marstek_alarms import with_alarm_registers
    drv = MarstekModbusDriver("1.2.3.4", 502, "v2", client=_fake_client())
    # The v2 sensor set is the shared register file plus the driver's own
    # fault/alarm registers (marstek_alarms), so no longer the same list.
    assert drv.sensor_definitions == with_alarm_registers(SENSOR_DEFINITIONS)
    assert drv.button_definitions is BUTTON_DEFINITIONS
    assert drv.all_definitions == (
        with_alarm_registers(SENSOR_DEFINITIONS) + NUMBER_DEFINITIONS + SELECT_DEFINITIONS
        + SWITCH_DEFINITIONS + BINARY_SENSOR_DEFINITIONS
    )
    # all_definitions is the polled union; buttons (stateless) are excluded.
    assert len(drv.all_definitions) == (
        len(drv.sensor_definitions) + len(drv.number_definitions)
        + len(drv.select_definitions) + len(drv.switch_definitions)
        + len(drv.binary_sensor_definitions)
    )
    assert drv.button_definitions  # buttons exist, just not polled


def test_injected_definitions_leave_per_platform_lists_empty():
    # Test/override path: a flat list seeds telemetry only, no per-platform split.
    drv = _driver("v3", definitions=_DEFS)
    assert drv.sensor_definitions == []
    assert drv.all_definitions == _DEFS


def test_capabilities_use_version_loaded_definitions():
    # vD really exposes MPPT/PV; v2 does not but carries alarm registers. Pins
    # that the version-loaded definitions (not just the version string) feed the
    # capability derivation / telemetry index.
    vd = MarstekModbusDriver("1.2.3.4", 502, "vD", client=_fake_client()).capabilities
    assert vd.has_mppt_pv is True
    v2 = MarstekModbusDriver("1.2.3.4", 502, "v2", client=_fake_client()).capabilities
    assert v2.has_mppt_pv is False
    assert v2.has_alarm_registers is True


@pytest.mark.parametrize("version", ["v2", "v3", "vEMax", "vA", "vD"])
def test_marstek_daily_energy_is_derived_from_lifetime_counters(version):
    """Every Marstek model uses the same software-derived daily counters."""
    drv = MarstekModbusDriver("1.2.3.4", 502, version, client=_fake_client())

    assert drv.capabilities.has_daily_energy_counters is False
    sensor_keys = {definition["key"] for definition in drv.sensor_definitions}
    assert sensor_keys.isdisjoint(
        {"total_daily_charging_energy", "total_daily_discharging_energy"}
    )
    assert {
        "total_charging_energy",
        "total_discharging_energy",
    }.issubset(sensor_keys)


# ----------------------------------------------------------------------
# read_telemetry
# ----------------------------------------------------------------------
async def test_read_telemetry_reads_requested_keys_unscaled():
    client = _fake_client()
    client.async_read_register = AsyncMock(side_effect=[47, -612])
    drv = _driver("v3", definitions=_DEFS, client=client)

    snap = await drv.read_telemetry(["battery_soc", "battery_power"])

    assert snap == {"battery_soc": 47, "battery_power": -612}
    # battery_power read uses the int16 type / count from the definition.
    call = client.async_read_register.call_args_list[1]
    assert call.kwargs["register"] == 30001
    assert call.kwargs["data_type"] == "int16"


async def test_read_telemetry_skips_unknown_and_failed_keys():
    client = _fake_client()
    # battery_soc returns a value; battery_power read fails (None).
    client.async_read_register = AsyncMock(side_effect=[47, None])
    drv = _driver("v3", definitions=_DEFS, client=client)

    snap = await drv.read_telemetry(["battery_soc", "battery_power", "not_a_key"])

    assert snap == {"battery_soc": 47}  # None dropped, unknown key skipped


async def test_read_telemetry_defaults_to_all_indexed_keys():
    drv = _driver("v3", definitions=_DEFS, client=_fake_client())
    snap = await drv.read_telemetry()
    assert set(snap) == {"battery_soc", "battery_power"}  # no_register excluded


# ----------------------------------------------------------------------
# read_groups + block-read internalisation (Phase 4d)
# ----------------------------------------------------------------------
def test_read_groups_partition_telemetry_into_blocks_and_singletons():
    # Production path (no injected definitions): the driver loads the version's
    # register blocks and exposes them as multi-key groups, every other polled key
    # as its own singleton group, with no key appearing twice.
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=_fake_client())
    groups = drv.read_groups

    multi_key = {g.keys for g in groups if len(g.keys) > 1}
    assert ("max_cell_voltage", "min_cell_voltage") in multi_key
    assert ("set_charge_power", "set_discharge_power") in multi_key
    assert ("max_charge_power", "max_discharge_power") in multi_key

    all_keys = [k for g in groups for k in g.keys]
    assert len(all_keys) == len(set(all_keys))  # blocks not also polled as singletons
    assert ("battery_soc",) in {g.keys for g in groups}  # ordinary key -> singleton
    assert all(g.scan_interval for g in groups)  # every group carries a cadence


def test_injected_definitions_have_no_block_groups():
    # The test/override path polls every key individually (no block table loaded).
    drv = _driver("v3", definitions=_DEFS)
    assert all(len(g.keys) == 1 for g in drv.read_groups)
    assert {g.keys for g in drv.read_groups} == {("battery_soc",), ("battery_power",)}


async def test_read_telemetry_collapses_full_block_into_single_request():
    client = _fake_client()
    client.async_read_block = AsyncMock(return_value=[3580, 3479])  # raw words
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)

    snap = await drv.read_telemetry(["max_cell_voltage", "min_cell_voltage"])

    client.async_read_block.assert_awaited_once()
    assert client.async_read_register.await_count == 0  # served by the block read
    # raw decoded values, unscaled (the coordinator applies scale/precision)
    assert snap == {"max_cell_voltage": 3580, "min_cell_voltage": 3479}


async def test_read_telemetry_partial_block_falls_back_to_per_register():
    client = _fake_client()
    client.async_read_register = AsyncMock(return_value=3580)
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)

    # Only one of the block's two members requested -> cannot block-read it.
    snap = await drv.read_telemetry(["max_cell_voltage"])

    client.async_read_block.assert_not_awaited()
    assert client.async_read_register.await_count == 1
    assert snap == {"max_cell_voltage": 3580}


async def test_read_telemetry_mixes_block_and_singleton():
    client = _fake_client()
    client.async_read_block = AsyncMock(return_value=[100, 200])
    client.async_read_register = AsyncMock(return_value=55)
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)

    snap = await drv.read_telemetry(
        ["set_charge_power", "set_discharge_power", "battery_soc"]
    )

    client.async_read_block.assert_awaited_once()       # the set-point block
    assert client.async_read_register.await_count == 1  # battery_soc singleton
    assert snap == {"set_charge_power": 100, "set_discharge_power": 200, "battery_soc": 55}


async def test_read_telemetry_refused_block_falls_back_to_individual_reads(caplog):
    client = _fake_client()
    client.async_read_block = AsyncMock(return_value=BLOCK_REFUSED)
    client.async_read_register = AsyncMock(side_effect=[3580, 3479])
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)

    snap = await drv.read_telemetry(["max_cell_voltage", "min_cell_voltage"])

    client.async_read_block.assert_awaited_once()
    assert client.async_read_register.await_count == 2
    assert snap == {"max_cell_voltage": 3580, "min_cell_voltage": 3479}
    assert "Block read at register 37007 (2 registers) was refused" in caplog.text
    assert "max_cell_voltage, min_cell_voltage" in caplog.text


async def test_read_telemetry_does_not_retry_a_refused_block():
    client = _fake_client()
    client.async_read_block = AsyncMock(return_value=BLOCK_REFUSED)
    client.async_read_register = AsyncMock(side_effect=[3580, 3479, 3581, 3480])
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)
    keys = ["max_cell_voltage", "min_cell_voltage"]

    first = await drv.read_telemetry(keys)
    second = await drv.read_telemetry(keys)

    client.async_read_block.assert_awaited_once()
    assert client.async_read_register.await_count == 4
    assert first == {"max_cell_voltage": 3580, "min_cell_voltage": 3479}
    assert second == {"max_cell_voltage": 3581, "min_cell_voltage": 3480}


async def test_read_telemetry_timeout_omits_block_members_without_fallback():
    client = _fake_client()
    client.async_read_block = AsyncMock(return_value=None)  # transport failure
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)

    snap = await drv.read_telemetry(["max_cell_voltage", "min_cell_voltage"])

    client.async_read_block.assert_awaited_once()
    assert client.async_read_register.await_count == 0  # no per-register retry
    assert snap == {}  # failed block -> members omitted, not None


# ----------------------------------------------------------------------
# BMS CAN-silence zero-placeholder guard (Venus E v3 firmware 151)
# ----------------------------------------------------------------------
async def test_v3_bms_silence_flags_zero_placeholders_and_recovers(caplog):
    """v3 flags zero BMS placeholders, survives partial silence, and recovers."""
    import logging

    drv = _driver("v3")

    with caplog.at_level(logging.INFO):
        # 1. Live 37007/37008 establish healthy SOC before silence hits.
        assert (
            drv.untrusted_telemetry_keys(
                {"max_cell_voltage": 3320, "min_cell_voltage": 3315, "battery_soc": 65}
            )
            == frozenset()
        )

        # 2. Zeroed 37007/37008 arm silence and log WARNING once.
        silent_snap = {
            "battery_total_energy": 0,
            "battery_voltage": 0,
            "max_cell_voltage": 0,
            "min_cell_voltage": 0,
            "battery_power": 0,
            **{f"cell_{n}_voltage": 0 for n in range(1, 17)},
        }
        flagged = drv.untrusted_telemetry_keys(silent_snap)
        assert flagged == {
            "battery_total_energy",
            "battery_voltage",
            "max_cell_voltage",
            "min_cell_voltage",
            *(f"cell_{n}_voltage" for n in range(1, 17)),
        }
        assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == {"battery_soc"}
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

        # 3. Partial silence: non-zero 30100 / 32105 must NOT oscillate the silence flag.
        assert (
            drv.untrusted_telemetry_keys(
                {"battery_voltage": 5120, "battery_total_energy": 5120}
            )
            == frozenset()
        )
        assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == {"battery_soc"}
        assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
        assert len([r for r in caplog.records if r.levelno == logging.INFO]) == 0

        # 4. Recovery via live extrema clears silence and logs INFO once.
        assert (
            drv.untrusted_telemetry_keys(
                {"max_cell_voltage": 3320, "min_cell_voltage": 3315}
            )
            == frozenset()
        )
        infos = [r for r in caplog.records if r.levelno == logging.INFO]
        assert len(infos) == 1

    # Normal low-SOC drain (5% -> 0%) is accepted cleanly.
    assert drv.untrusted_telemetry_keys({"battery_soc": 5}) == frozenset()
    assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == frozenset()

    # Sudden 65% -> 0% drop while 37007/37008 stays live provisionally holds one
    # zero poll (covering the 5s/2s group timing gap), then accepts a second zero.
    assert drv.untrusted_telemetry_keys({"battery_soc": 65}) == frozenset()
    assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == {"battery_soc"}
    assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == frozenset()

    # Mixed live+zero liveness flags only the zero without arming silence.
    assert drv.untrusted_telemetry_keys(
        {"max_cell_voltage": 3350, "min_cell_voltage": 0}
    ) == {"min_cell_voltage"}
    assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == frozenset()

    # Out-of-range SOC is always flagged; connect() resets silence & SOC state.
    for bad_soc in (-1, 101, 65535):
        assert drv.untrusted_telemetry_keys({"battery_soc": bad_soc}) == {"battery_soc"}
    drv.untrusted_telemetry_keys({"max_cell_voltage": 0, "min_cell_voltage": 0})
    drv._client.async_connect = AsyncMock(return_value=True)
    assert await drv.connect() is True
    assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == frozenset()


def test_v3_bms_silence_hold_and_recovery_grace_windows(monkeypatch, caplog):
    """Hold stops after 300 s (keeping capacity safe); SOC 0 stays guarded 30 s post-recovery."""
    import logging
    from custom_components.omnibattery.drivers.marstek import (
        _BMS_RECOVERY_SOC_GRACE_S,
        _MAX_BMS_SILENCE_HOLD_S,
    )

    now = {"t": 1000.0}
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.time.monotonic",
        lambda: now["t"],
    )
    drv = _driver("v3")

    with caplog.at_level(logging.INFO):
        assert drv.untrusted_telemetry_keys(
            {"max_cell_voltage": 0, "min_cell_voltage": 0}
        ) == {"max_cell_voltage", "min_cell_voltage"}

        now["t"] = 1000.0 + _MAX_BMS_SILENCE_HOLD_S - 1.0
        assert drv.untrusted_telemetry_keys(
            {
                "battery_soc": 0,
                "battery_voltage": 0,
                "battery_total_energy": 0,
                "max_cell_voltage": 0,
                "min_cell_voltage": 0,
                "cell_1_voltage": 0,
            }
        ) == {
            "battery_soc",
            "battery_voltage",
            "battery_total_energy",
            "max_cell_voltage",
            "min_cell_voltage",
            "cell_1_voltage",
        }

        # Once hold expires, live BMS telemetry surfaces so a lasting fault is visible,
        # while static nominal capacity (battery_total_energy) and out-of-range SOC stay guarded.
        now["t"] = 1000.0 + _MAX_BMS_SILENCE_HOLD_S
        assert drv.untrusted_telemetry_keys(
            {
                "battery_soc": 0,
                "battery_voltage": 0,
                "battery_total_energy": 0,
                "max_cell_voltage": 0,
                "min_cell_voltage": 0,
                "cell_1_voltage": 0,
            }
        ) == {"battery_total_energy"}
        assert drv.untrusted_telemetry_keys({"battery_soc": 101}) == {"battery_soc"}
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2

        # After 37007/37008 recover, SOC = 0 remains suppressed throughout the staged
        # recovery grace window (well beyond a single 5 s poll), then opens at expiry.
        now["t"] = 1400.0
        assert (
            drv.untrusted_telemetry_keys(
                {"max_cell_voltage": 3320, "min_cell_voltage": 3315}
            )
            == frozenset()
        )
        for dt_s in (2.0, 8.0, 15.0, _BMS_RECOVERY_SOC_GRACE_S - 0.5):
            now["t"] = 1400.0 + dt_s
            assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == {"battery_soc"}

        now["t"] = 1400.0 + _BMS_RECOVERY_SOC_GRACE_S
        assert drv.untrusted_telemetry_keys({"battery_soc": 0}) == frozenset()

        # Holding also works normally on a subsequent silence episode.
        assert drv.untrusted_telemetry_keys(
            {"max_cell_voltage": 0, "min_cell_voltage": 0, "battery_soc": 0}
        ) == {"max_cell_voltage", "min_cell_voltage", "battery_soc"}


def test_v3_cell_temperature_zero_is_held_only_while_the_bms_is_silent():
    """D#1150: a silent BMS answers 0, but 0 °C is also a real winter reading."""
    drv = _driver("v3")
    frozen = {"max_cell_temperature": 0, "min_cell_temperature": -5}

    drv.untrusted_telemetry_keys({"max_cell_voltage": 3320, "min_cell_voltage": 3315})
    assert drv.untrusted_telemetry_keys(frozen) == frozenset()

    drv.untrusted_telemetry_keys({"max_cell_voltage": 0, "min_cell_voltage": 0})
    assert drv.untrusted_telemetry_keys(
        {"max_cell_temperature": 0, "min_cell_temperature": 0}
    ) == {"max_cell_temperature", "min_cell_temperature"}


@pytest.mark.parametrize("version", ["v2", "vA", "vD"])
def test_non_v3_marstek_models_do_not_flag_bms_placeholders(version):
    drv = _driver(version)
    assert (
        drv.untrusted_telemetry_keys(
            {
                "max_cell_voltage": 0,
                "min_cell_voltage": 0,
                "battery_total_energy": 0,
                "battery_soc": 0,
            }
        )
        == frozenset()
    )


async def test_coordinator_holds_v3_bms_values_without_reconnect_storm_during_can_silence(
    monkeypatch,
):
    """Staggered 2 s/5 s/30 s schedules across onset and staged recovery without reconnects.

    Simulates 1.8 s between poll starts (coordinator's 1.5 s ``update_interval``
    plus ~0.3 s of v3 Modbus frames) so 37007/37008 (2 s) and battery_soc (5 s)
    slip out of phase both when silence begins and when registers recover.
    """
    import asyncio
    from datetime import datetime, timedelta, timezone

    from custom_components.omnibattery.infra.coordinator import (
        MarstekVenusDataUpdateCoordinator,
    )

    clock = {"t": 0.0}
    base_utc = datetime(2026, 7, 1, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(
        "homeassistant.util.dt.utcnow",
        lambda: base_utc + timedelta(seconds=clock["t"]),
    )
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.time.monotonic",
        lambda: 1000.0 + clock["t"],
    )

    # Start healthy so live readings seed prior SOC and coordinator.data.
    reads = {
        37007: 3320,  # max_cell_voltage (high = 2 s)
        37008: 3315,  # min_cell_voltage (high = 2 s)
        37005: 65,    # battery_soc (medium = 5 s, critical)
        32105: 5120,  # battery_total_energy (low = 30 s)
        30001: 120,   # battery_power (high = 2 s)
    }
    register_calls: list[int] = []
    client = _fake_client()

    async def _read_block(start: int, count: int, **_k):
        addrs = range(start, start + count)
        if all(addr in reads for addr in addrs):
            return [reads[addr] & 0xFFFF for addr in addrs]
        return None

    async def _read_register(register, *_a, **_k):
        register_calls.append(register)
        return reads.get(register)

    client.async_read_block = AsyncMock(side_effect=_read_block)
    client.async_read_register = AsyncMock(side_effect=_read_register)
    drv = MarstekModbusDriver("1.2.3.4", 502, "v3", client=client)

    kept_groups = {
        ("max_cell_voltage", "min_cell_voltage"),
        ("battery_soc",),
        ("battery_total_energy",),
        ("battery_power",),
    }
    drv._read_groups = [g for g in drv.read_groups if g.keys in kept_groups]

    registry = SimpleNamespace(async_get_entity_id=lambda *args: None, entities={})
    coordinator = SimpleNamespace(
        name="Battery",
        host="192.0.2.10",
        device_key="192.0.2.10_1",
        driver=drv,
        _def_by_key={d["key"]: d for d in drv.all_definitions},
        _get_entity_type=lambda definition, fallback_key=None: "sensor",
        _entity_registry=registry,
        _is_shutting_down=False,
        _suspension_reset_time=None,
        _last_update_times={},
        _critical_group_failures={},
        boost_fast_poll_until=0.0,
        lock=asyncio.Lock(),
        _consecutive_failures=0,
        _max_failures_before_reconnect=3,
        _max_failures_before_suspend=10,
        _is_connected=True,
        data={},
        async_reconnect_fresh=AsyncMock(return_value=True),
        capabilities=drv.capabilities,
        battery_capacity_kwh=5.12,
        _alarm_notifier=SimpleNamespace(check=AsyncMock()),
        reload_entry_when_reachable=False,
    )

    # Ticks 0.0, 1.8, 3.6 s: all healthy; at 3.6 s block_37007 runs and battery_soc waits.
    for t in (0.0, 1.8, 3.6):
        clock["t"] = t
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)

    # CAN silence starts between 3.6 s and 5.4 s: at t = 5.4 s, block_37007 is skipped
    # (1.8 < 2 s) so battery_soc = 0 arrives alone before block_37007 notices.
    reads.update({37007: 0, 37008: 0, 37005: 0, 32105: 0, 30001: 0})
    for t in (5.4, 7.2, 9.0, 10.8, 12.6, 14.4, 16.2):
        clock["t"] = t
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
        assert coordinator.data["battery_soc"] == 65

    assert coordinator.data["max_cell_voltage"] == 3.32
    assert coordinator.data["min_cell_voltage"] == 3.315
    assert coordinator.data["battery_total_energy"] == 5.12
    assert coordinator.data["battery_power"] == 0
    assert coordinator._critical_group_failures == {}
    coordinator.async_reconnect_fresh.assert_not_awaited()
    # Low-interval capacity register (32105, 30 s) was only queried at t = 0.0 s.
    assert register_calls.count(32105) == 1

    # Staged recovery: 37007/37008 and 32105 recover at t = 40.0 while 37005 lags by
    # > 6 s (still reading 0 at 40.0 and 45.4 s) before refilling to 64 at 52.0 s.
    reads.update({37007: 3340, 37008: 3330, 32105: 5250})
    for t in (40.0, 45.4):
        clock["t"] = t
        await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
        assert coordinator.data["battery_soc"] == 65

    assert coordinator.data["max_cell_voltage"] == 3.34
    assert coordinator.data["min_cell_voltage"] == 3.33
    assert coordinator.data["battery_total_energy"] == 5.25

    reads[37005] = 64
    clock["t"] = 52.0
    await MarstekVenusDataUpdateCoordinator._async_update_data(coordinator)
    assert coordinator.data["battery_soc"] == 64
    assert register_calls.count(32105) == 2


# ----------------------------------------------------------------------
# apply_setpoint
# ----------------------------------------------------------------------
async def test_apply_setpoint_charge_sets_force_mode_1():
    client = _fake_client()
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600, read_back=False)

    assert res.ok is True
    assert res.net_power_w == 600
    assert res.confirmed is False
    # write-only cycle: optimistic set-point echo, no battery_power
    assert res.applied == {"force_mode": 1, "set_charge_power": 600, "set_discharge_power": 0}
    assert res.battery_power_w is None
    reg = REGISTER_MAP["v3"]
    writes = {c.args[0]: c.args[1] for c in client.async_write_register.call_args_list}
    assert writes[reg["set_charge_power"]] == 600
    assert writes[reg["set_discharge_power"]] == 0
    assert writes[reg["force_mode"]] == 1


async def test_apply_setpoint_discharge_sets_force_mode_2():
    client = _fake_client()
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(-450, read_back=False)

    assert res.net_power_w == -450
    reg = REGISTER_MAP["v3"]
    writes = {c.args[0]: c.args[1] for c in client.async_write_register.call_args_list}
    assert writes[reg["set_discharge_power"]] == 450
    assert writes[reg["set_charge_power"]] == 0
    assert writes[reg["force_mode"]] == 2


async def test_apply_setpoint_zero_idles_force_mode_0():
    client = _fake_client()
    drv = _driver("v3", client=client)

    await drv.apply_setpoint(0, read_back=False)

    reg = REGISTER_MAP["v3"]
    writes = {c.args[0]: c.args[1] for c in client.async_write_register.call_args_list}
    assert writes[reg["force_mode"]] == 0
    assert writes[reg["set_charge_power"]] == 0
    assert writes[reg["set_discharge_power"]] == 0


async def test_apply_setpoint_clamps_to_envelope():
    drv = _driver("v3", max_charge_power_w=800, client=_fake_client())
    res = await drv.apply_setpoint(5000, read_back=False)
    assert res.net_power_w == 800


async def test_apply_setpoint_reports_write_failure():
    client = _fake_client()
    client.async_write_register = AsyncMock(return_value=False)
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600)

    assert res.ok is False
    assert res.failure_reason == "modbus_write_failed"


async def test_apply_setpoint_confirms_on_matching_readback():
    client = _fake_client()
    # readback order in driver: force, charge, discharge, battery_power
    client.async_read_register = AsyncMock(side_effect=[1, 600, 0, 590])
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600, read_back=True)

    assert res.ok is True and res.confirmed is True
    assert res.exact is True
    # delivered power surfaced for non-delivery detection + telemetry echo
    assert res.battery_power_w == 590
    assert res.applied == {
        "force_mode": 1, "set_charge_power": 600, "set_discharge_power": 0,
        "battery_power": 590,
    }


async def test_apply_setpoint_unconfirmed_on_mismatched_readback():
    client = _fake_client()
    # charge echo 300 vs 600 requested: outside the max(100 W, 10%) tolerance
    client.async_read_register = AsyncMock(side_effect=[1, 300, 0, 280])
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600, read_back=True)

    assert res.ok is True and res.confirmed is False
    # echo carries the *readback* values, not the commanded ones
    assert res.applied["set_charge_power"] == 300
    assert res.battery_power_w == 280


async def test_apply_setpoint_confirms_within_echo_tolerance():
    client = _fake_client()
    # charge echo 550 vs 600 requested: within tolerance (battery still ramping /
    # bridge lagging the write, issue #77) — confirmed, but not exact
    client.async_read_register = AsyncMock(side_effect=[1, 550, 0, 530])
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600, read_back=True)

    assert res.ok is True and res.confirmed is True
    assert res.exact is False


async def test_apply_setpoint_force_mode_mismatch_never_confirmed():
    client = _fake_client()
    # set-points echo within tolerance but force_mode did not take: no tolerance
    # for the mode bit — must retry
    client.async_read_register = AsyncMock(side_effect=[0, 600, 0, 590])
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600, read_back=True)

    assert res.ok is True and res.confirmed is False


async def test_apply_setpoint_idle_confirms_with_residual_echo():
    client = _fake_client()
    # idle command: force echoed 0, charge register still draining (80 W residual
    # within the 100 W floor) — confirmed, not exact
    client.async_read_register = AsyncMock(side_effect=[0, 80, 0, 10])
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(0, read_back=True)

    assert res.ok is True and res.confirmed is True
    assert res.exact is False


async def test_apply_setpoint_feedback_timeout_when_readback_fails():
    client = _fake_client()
    # battery_power read (4th) returns None -> readback incomplete
    client.async_read_register = AsyncMock(side_effect=[1, 600, 0, None])
    drv = _driver("v3", client=client)

    res = await drv.apply_setpoint(600, read_back=True)

    assert res.ok is True  # the writes themselves succeeded
    assert res.confirmed is False
    assert res.failure_reason == "feedback_timeout"
    # no telemetry echo -> coordinator leaves coordinator.data to the next poll
    assert res.applied is None
    assert res.battery_power_w is None


async def test_apply_setpoint_write_only_echoes_setpoints_without_battery_power():
    drv = _driver("v3", client=_fake_client())

    res = await drv.apply_setpoint(-450, read_back=False)

    assert res.applied == {"force_mode": 2, "set_charge_power": 0, "set_discharge_power": 450}
    assert "battery_power" not in res.applied
    assert res.battery_power_w is None


async def test_apply_setpoint_addresses_configured_slave():
    client = _fake_client()
    drv = _driver("v3", slave_id=7, client=client)

    await drv.apply_setpoint(100, read_back=False)

    assert client.unit_id == 7


# ----------------------------------------------------------------------
# write_control (generic entity-write path: number/select/switch/button)
# ----------------------------------------------------------------------
async def test_write_control_resolves_key_to_register():
    client = _fake_client()
    drv = _driver("v3", client=client)

    ok = await drv.write_control("force_mode", 2)

    assert ok is True
    reg = REGISTER_MAP["v3"]["force_mode"]
    client.async_write_register.assert_awaited_once_with(reg, 2)


@pytest.mark.parametrize("version", ["v2", "v3", "vEMax", "vA", "vD"])
async def test_write_control_writes_user_work_mode(version):
    """User work mode is a writable register on every supported model."""
    client = _fake_client()
    drv = _driver(version, client=client)

    ok = await drv.write_control("user_work_mode", 1)

    assert ok is True
    client.async_write_register.assert_awaited_once_with(43000, 1)


async def test_write_control_addresses_configured_slave():
    client = _fake_client()
    drv = _driver("v3", slave_id=7, client=client)

    await drv.write_control("force_mode", 1)

    assert client.unit_id == 7


async def test_write_control_returns_false_for_unknown_key():
    client = _fake_client()
    drv = _driver("v3", client=client)

    ok = await drv.write_control("not_a_real_control", 1)

    assert ok is False  # no register for the key -> nothing written
    client.async_write_register.assert_not_awaited()


async def test_write_control_propagates_write_failure():
    client = _fake_client()
    client.async_write_register = AsyncMock(return_value=False)
    drv = _driver("v3", client=client)

    assert await drv.write_control("force_mode", 1) is False


@pytest.mark.parametrize("version", ["v2", "v3"])
@pytest.mark.parametrize("key", ["max_charge_power", "max_discharge_power"])
@pytest.mark.parametrize(
    ("requested", "expected"),
    [(500, 800), (800, 800), (1200, 2500), (2500, 2500)],
)
async def test_write_control_normalizes_venus_e_power_caps(
    version, key, requested, expected
):
    client = _fake_client()
    drv = _driver(version, client=client)

    assert await drv.write_control(key, requested) is True
    client.async_write_register.assert_awaited_once_with(
        REGISTER_MAP[version][key], expected
    )


@pytest.mark.parametrize("version", ["vA", "vD"])
@pytest.mark.parametrize("key", ["max_charge_power", "max_discharge_power"])
async def test_write_control_keeps_venus_a_d_power_caps(version, key):
    client = _fake_client()
    drv = _driver(version, client=client)

    assert await drv.write_control(key, 1200) is True
    client.async_write_register.assert_awaited_once_with(
        REGISTER_MAP[version][key], 1200
    )


# ----------------------------------------------------------------------
# set_rs485_control
# ----------------------------------------------------------------------
async def test_set_rs485_control_enable_writes_0x55aa():
    client = _fake_client()
    drv = _driver("v3", client=client)

    ok = await drv.set_rs485_control(True)

    assert ok is True
    reg = REGISTER_MAP["v3"]["rs485_control"]
    client.async_write_register.assert_awaited_once_with(reg, 21930)  # 0x55AA


async def test_set_rs485_control_disable_writes_0x55bb():
    client = _fake_client()
    drv = _driver("v3", client=client)

    await drv.set_rs485_control(False)

    reg = REGISTER_MAP["v3"]["rs485_control"]
    client.async_write_register.assert_awaited_once_with(reg, 21947)  # 0x55BB


async def test_set_rs485_control_addresses_configured_slave():
    client = _fake_client()
    drv = _driver("v3", slave_id=7, client=client)

    await drv.set_rs485_control(True)

    assert client.unit_id == 7


async def test_set_rs485_control_returns_false_when_register_missing():
    client = _fake_client()
    drv = _driver("vX", client=client)  # unknown version -> no rs485_control register

    ok = await drv.set_rs485_control(True)

    assert ok is False
    client.async_write_register.assert_not_awaited()


async def test_set_rs485_control_propagates_write_failure():
    client = _fake_client()
    client.async_write_register = AsyncMock(return_value=False)
    drv = _driver("v3", client=client)

    assert await drv.set_rs485_control(True) is False


# ----------------------------------------------------------------------
# get_rs485_control (read-back to verify a re-assert took)
# ----------------------------------------------------------------------
async def test_get_rs485_control_reads_enabled():
    client = _fake_client()
    client.async_read_register = AsyncMock(return_value=21930)  # 0x55AA
    drv = _driver("v3", client=client)

    assert await drv.get_rs485_control() is True
    reg = REGISTER_MAP["v3"]["rs485_control"]
    client.async_read_register.assert_awaited_once_with(reg, "uint16")


async def test_get_rs485_control_reads_disabled():
    client = _fake_client()
    client.async_read_register = AsyncMock(return_value=21947)  # 0x55BB
    drv = _driver("v3", client=client)

    assert await drv.get_rs485_control() is False


async def test_get_rs485_control_none_on_read_error():
    client = _fake_client()
    client.async_read_register = AsyncMock(return_value=None)
    drv = _driver("v3", client=client)

    assert await drv.get_rs485_control() is None


async def test_get_rs485_control_none_when_register_missing():
    drv = _driver("vX", client=_fake_client())  # unknown version -> no register

    assert await drv.get_rs485_control() is None


# ----------------------------------------------------------------------
# apply_config
# ----------------------------------------------------------------------
async def test_apply_config_v2_writes_cutoffs_and_app_power_caps():
    client = _fake_client()
    drv = _driver("v2", client=client)

    ok = await drv.apply_config(
        max_soc_pct=100, min_soc_pct=10,
        max_charge_power_w=800, max_discharge_power_w=1200,
    )

    assert ok is True
    regs = REGISTER_MAP["v2"]
    # SOC percentages are written in the cut-off register's deci-percent units;
    # use the identical expression so the test tracks any float quirk in int(/0.1).
    client.async_write_register.assert_any_await(regs["charging_cutoff_capacity"], int(100 / 0.1))
    client.async_write_register.assert_any_await(regs["discharging_cutoff_capacity"], int(10 / 0.1))
    client.async_write_register.assert_any_await(regs["max_charge_power"], 800)
    client.async_write_register.assert_any_await(regs["max_discharge_power"], 2500)
    assert client.async_write_register.await_count == 4


@pytest.mark.parametrize("version", ["vA", "vD"])
async def test_apply_config_keeps_venus_a_d_power_caps(version):
    client = _fake_client()
    drv = _driver(version, client=client)

    await drv.apply_config(
        max_soc_pct=90, min_soc_pct=20,
        max_charge_power_w=800, max_discharge_power_w=1200,
    )

    regs = REGISTER_MAP[version]
    assert client.async_write_register.await_count == 2
    client.async_write_register.assert_any_await(regs["max_charge_power"], 800)
    client.async_write_register.assert_any_await(regs["max_discharge_power"], 1200)


async def test_apply_config_v3_skips_absent_cutoffs():
    client = _fake_client()
    drv = _driver("v3", client=client)

    await drv.apply_config(
        max_soc_pct=90, min_soc_pct=20,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    )

    regs = REGISTER_MAP["v3"]
    # cutoffs are None on v3 -> only the two power caps are written
    assert client.async_write_register.await_count == 2
    client.async_write_register.assert_any_await(regs["max_charge_power"], 2500)
    client.async_write_register.assert_any_await(regs["max_discharge_power"], 2500)


async def test_apply_config_addresses_configured_slave():
    client = _fake_client()
    drv = _driver("v3", slave_id=7, client=client)

    await drv.apply_config(
        max_soc_pct=90, min_soc_pct=20,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    )

    assert client.unit_id == 7


async def test_apply_config_propagates_write_failure():
    client = _fake_client()
    client.async_write_register = AsyncMock(return_value=False)
    drv = _driver("v3", client=client)

    ok = await drv.apply_config(
        max_soc_pct=90, min_soc_pct=20,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    )

    assert ok is False


# ----------------------------------------------------------------------
# set_charge_cutoff (weekly-full-charge / active-balance ceiling)
# ----------------------------------------------------------------------
async def test_set_charge_cutoff_v2_raises_ceiling_to_deci_percent():
    client = _fake_client()
    drv = _driver("v2", client=client)

    ok = await drv.set_charge_cutoff(100)

    assert ok is True
    reg = REGISTER_MAP["v2"]["charging_cutoff_capacity"]
    # 100% raises the BMS ceiling to the register's deci-percent max (1000), and
    # only the charge cut-off is touched — not the discharge cut-off or power caps.
    client.async_write_register.assert_awaited_once_with(reg, int(100 / 0.1))


async def test_set_charge_cutoff_restore_value_scaled():
    client = _fake_client()
    drv = _driver("v2", client=client)

    await drv.set_charge_cutoff(80)

    reg = REGISTER_MAP["v2"]["charging_cutoff_capacity"]
    client.async_write_register.assert_awaited_once_with(reg, int(80 / 0.1))


@pytest.mark.parametrize("version", ["v3", "vA", "vD"])
async def test_set_charge_cutoff_returns_false_when_register_absent(version):
    client = _fake_client()
    drv = _driver(version, client=client)

    ok = await drv.set_charge_cutoff(100)

    assert ok is False  # v3 family has no hardware cutoff register
    client.async_write_register.assert_not_awaited()


async def test_set_charge_cutoff_addresses_configured_slave():
    client = _fake_client()
    drv = _driver("v2", slave_id=7, client=client)

    await drv.set_charge_cutoff(100)

    assert client.unit_id == 7


async def test_set_charge_cutoff_propagates_write_failure():
    client = _fake_client()
    client.async_write_register = AsyncMock(return_value=False)
    drv = _driver("v2", client=client)

    assert await drv.set_charge_cutoff(100) is False


# ----------------------------------------------------------------------
# standby (teardown)
# ----------------------------------------------------------------------
async def test_standby_zeros_setpoints_and_force_mode():
    client = _fake_client()
    drv = _driver("v3", client=client)

    ok = await drv.standby()

    assert ok is True
    reg = REGISTER_MAP["v3"]
    writes = {c.args[0]: c.args[1] for c in client.async_write_register.call_args_list}
    assert writes[reg["set_discharge_power"]] == 0
    assert writes[reg["set_charge_power"]] == 0
    assert writes[reg["force_mode"]] == 0
    assert client.async_write_register.await_count == 3


async def test_standby_addresses_configured_slave():
    client = _fake_client()
    drv = _driver("v3", slave_id=7, client=client)

    await drv.standby()

    assert client.unit_id == 7


async def test_standby_propagates_write_failure():
    client = _fake_client()
    client.async_write_register = AsyncMock(return_value=False)
    drv = _driver("v3", client=client)

    assert await drv.standby() is False


# ----------------------------------------------------------------------
# probe


async def test_probe_returns_true_when_soc_readable(monkeypatch):
    client = AsyncMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_read_register = AsyncMock(return_value=47)
    client.async_close = AsyncMock()
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        lambda *a, **kw: client,
    )

    assert await MarstekModbusDriver.probe("1.2.3.4", 502, "v2") is True
    client.async_read_register.assert_awaited_once()


async def test_probe_details_returns_ems_firmware(monkeypatch):
    client = AsyncMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_read_register = AsyncMock(side_effect=[47, 149])
    client.async_close = AsyncMock()
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        lambda *a, **kw: client,
    )

    assert await MarstekModbusDriver.probe_details(
        "1.2.3.4", 502, "vD"
    ) == (True, 149)


@pytest.mark.parametrize("ems_version,expected", [(147, 2200), (149, 2500)])
async def test_config_flow_uses_detected_venus_d_firmware(
    monkeypatch, ems_version, expected
):
    from custom_components.omnibattery.config_flow import MarstekVenusConfigFlow

    monkeypatch.setattr(
        MarstekModbusDriver,
        "probe_details",
        AsyncMock(return_value=(True, ems_version)),
    )
    flow = MarstekVenusConfigFlow()
    flow.config_data = {"num_batteries": 1}

    form = await flow.async_step_battery_connection({
        "name": "Venus D",
        "host": "1.2.3.4",
        "port": 502,
        "slave_id": 1,
        "battery_version": "vD",
    })

    fields = {
        marker.schema: selector
        for marker, selector in form["data_schema"].schema.items()
    }
    assert flow._current_battery_data["ems_version"] == ems_version
    assert fields["max_charge_power"].config["max"] == expected
    assert fields["max_discharge_power"].config["max"] == expected
    assert "dc_pv_connected" in fields


async def test_config_flow_persists_unused_venus_mppt_inputs():
    from custom_components.omnibattery.config_flow import MarstekVenusConfigFlow

    flow = MarstekVenusConfigFlow()
    flow.config_data = {"num_batteries": 2}
    flow._current_battery_data = {
        "brand": "marstek",
        "name": "Venus D",
        "host": "1.2.3.4",
        "port": 502,
        "slave_id": 1,
        "battery_version": "vD",
        "ems_version": 149,
    }

    result = await flow.async_step_battery_limits({
        "max_charge_power": 2500,
        "max_discharge_power": 2500,
        "max_soc": 100,
        "min_soc": 12,
        "charge_hysteresis_percent": 2,
        "backup_offgrid_threshold": 50,
        "full_charge_voltage_taper_enabled": True,
        "dc_pv_connected": False,
    })

    assert result["step_id"] == "battery_brand"
    assert flow.battery_configs[0]["dc_pv_connected"] is False


async def test_config_flow_hides_dc_pv_option_for_venus_e():
    from custom_components.omnibattery.config_flow import MarstekVenusConfigFlow

    flow = MarstekVenusConfigFlow()
    flow.config_data = {"num_batteries": 1}
    flow._current_battery_data = {
        "brand": "marstek",
        "battery_version": "v3",
    }

    form = await flow.async_step_battery_limits()

    assert "dc_pv_connected" not in {
        marker.schema for marker in form["data_schema"].schema
    }


async def test_options_flow_preserves_unused_venus_mppt_inputs():
    from custom_components.omnibattery.config_flow import OptionsFlowHandler

    battery = {
        "brand": "marstek",
        "name": "Venus D",
        "battery_version": "vD",
        "max_charge_power": 2500,
        "max_discharge_power": 2500,
        "max_soc": 100,
        "min_soc": 12,
        "charge_hysteresis_percent": 2,
        "backup_offgrid_threshold": 50,
        "full_charge_voltage_taper_enabled": True,
        "dc_pv_connected": False,
    }
    entry = SimpleNamespace(
        entry_id="venus-d-entry",
        data={"num_batteries": 2, "batteries": [battery]},
        options={},
    )
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda entry_id: (
                entry if entry_id == entry.entry_id else None
            )
        )
    )
    flow.handler = entry.entry_id
    flow.config_data = {"num_batteries": 2}
    flow._current_battery_data = dict(battery)

    form = await flow.async_step_battery_limits()
    dc_pv_marker = next(
        marker
        for marker in form["data_schema"].schema
        if marker.schema == "dc_pv_connected"
    )
    assert dc_pv_marker.default() is False

    user_input = {
        marker.schema: marker.default()
        for marker in form["data_schema"].schema
        if callable(marker.default)
    }
    result = await flow.async_step_battery_limits(user_input)

    assert result["step_id"] == "battery_brand"
    assert flow.battery_configs[0]["dc_pv_connected"] is False


async def _save_battery_limits_form(version, *, min_soc=12, max_soc=100):
    """Open the battery form and save it unchanged, as a user would."""
    from custom_components.omnibattery.config_flow import OptionsFlowHandler

    battery = {
        "brand": "marstek",
        "name": "Venus",
        "battery_version": version,
        "max_charge_power": 2500,
        "max_discharge_power": 2500,
        "max_soc": max_soc,
        "min_soc": min_soc,
        "charge_hysteresis_percent": 2,
        "backup_offgrid_threshold": 50,
        "full_charge_voltage_taper_enabled": True,
        "dc_pv_connected": False,
    }
    entry = SimpleNamespace(
        entry_id="venus-entry",
        data={"num_batteries": 2, "batteries": [battery]},
        options={},
    )
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda entry_id: (
                entry if entry_id == entry.entry_id else None
            )
        )
    )
    flow.handler = entry.entry_id
    flow.config_data = {"num_batteries": 2}
    flow._current_battery_data = dict(battery)

    form = await flow.async_step_battery_limits()
    user_input = {
        marker.schema: marker.default()
        for marker in form["data_schema"].schema
        if callable(marker.default)
    }
    await flow.async_step_battery_limits(user_input)
    return flow.battery_configs[0]


@pytest.mark.parametrize(
    ("version", "saved_min_soc"),
    [("v2", 30), ("v3", 50), ("vA", 50), ("vD", 50)],
)
async def test_options_flow_keeps_a_min_soc_set_on_the_soc_limit_entity(version, saved_min_soc):
    """The entity offers up to 50 % without a hardware cutoff; v2's register stops at 30 %."""
    saved = await _save_battery_limits_form(version, min_soc=50)

    assert saved["min_soc"] == saved_min_soc


@pytest.mark.parametrize(
    ("version", "saved_max_soc"),
    [("v2", 80), ("v3", 50), ("vA", 50), ("vD", 50)],
)
async def test_options_flow_keeps_a_max_soc_set_on_the_soc_limit_entity(version, saved_max_soc):
    """The entity offers down to 50 % without a hardware cutoff; v2 keeps the form's 80 %."""
    saved = await _save_battery_limits_form(version, max_soc=50)

    assert saved["max_soc"] == saved_max_soc


async def test_probe_returns_false_when_connection_fails(monkeypatch):
    client = AsyncMock()
    client.async_connect = AsyncMock(return_value=False)
    client.async_close = AsyncMock()
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        lambda *a, **kw: client,
    )

    assert await MarstekModbusDriver.probe("1.2.3.4", 502, "v2") is False
    client.async_read_register.assert_not_awaited()


async def test_probe_returns_false_for_unknown_version():
    assert await MarstekModbusDriver.probe("1.2.3.4", 502, "v99") is False


async def test_probe_returns_false_when_read_returns_none(monkeypatch):
    client = AsyncMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_read_register = AsyncMock(return_value=None)
    client.async_close = AsyncMock()
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        lambda *a, **kw: client,
    )

    assert await MarstekModbusDriver.probe("1.2.3.4", 502, "v3") is False


async def test_probe_always_closes_client(monkeypatch):
    client = AsyncMock()
    client.async_connect = AsyncMock(return_value=True)
    client.async_read_register = AsyncMock(side_effect=RuntimeError("boom"))
    client.async_close = AsyncMock()
    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        lambda *a, **kw: client,
    )

    result = await MarstekModbusDriver.probe("1.2.3.4", 502, "v2")

    assert result is False
    client.async_close.assert_awaited_once()


def test_rs485_gateway_drops_the_v3_message_wait(monkeypatch):
    """The 150 ms wait is a TCP-server delay; an RS485 gateway skips it (#411)."""
    captured = {}

    def _fake_client_factory(*args, **kwargs):
        captured.update(kwargs)
        return _fake_client()

    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        _fake_client_factory,
    )

    MarstekModbusDriver("1.2.3.4", 502, "v3")
    assert captured["message_wait_ms"] == MESSAGE_WAIT_MS["v3"]

    MarstekModbusDriver("1.2.3.4", 502, "vD", rs485_gateway=True)
    assert captured["message_wait_ms"] == MESSAGE_WAIT_MS_RS485_GATEWAY

    # The gateway replaces the TCP server for every firmware version, v2 too.
    MarstekModbusDriver("1.2.3.4", 502, "v2", rs485_gateway=True)
    assert captured["message_wait_ms"] == MESSAGE_WAIT_MS_RS485_GATEWAY


# The stall a Venus D takes every five minutes, measured at the Modbus proxy
# over eleven hours: 138 of them, mean 4.05 s, longest 4.46 s.
VENUS_D_STALL_S = 4.46


def test_venus_d_attempt_outlasts_the_five_minute_stall():
    """A per-attempt timeout shorter than the stall expires in every one of them.

    The retry then duplicates the request, the battery answers both, and one of
    the two replies is discarded as unmatched - twelve times an hour on a
    battery that always came back.
    """
    assert READ_TIMEOUT_S["vD"] > VENUS_D_STALL_S + 1


def test_per_attempt_timeout_reaches_the_client(monkeypatch):
    """Whatever the map says for a version is what the client is built with."""
    captured = {}

    def _fake_client_factory(*args, **kwargs):
        captured.update(kwargs)
        return _fake_client()

    monkeypatch.setattr(
        "custom_components.omnibattery.drivers.marstek.MarstekModbusClient",
        _fake_client_factory,
    )

    for version in ("v2", "v3", "vEMax", "vA", "vD"):
        MarstekModbusDriver("1.2.3.4", 502, version)
        assert captured["timeout"] == READ_TIMEOUT_S[version], version


# ----------------------------------------------------------------------
# apply_config writes a setting only when it changed
# ----------------------------------------------------------------------
async def test_apply_config_writes_nothing_when_the_battery_already_holds_it():
    """Setup ran on every Home Assistant start and rewrote the battery's own
    settings (Venus E v3: the power caps) although they had not changed."""
    client = _fake_client()
    regs = REGISTER_MAP["v3"]
    held = {regs["max_charge_power"]: 2500, regs["max_discharge_power"]: 2500}
    client.async_read_register = AsyncMock(side_effect=lambda reg, *_a, **_k: held.get(reg))
    drv = _driver("v3", client=client)

    ok = await drv.apply_config(
        max_soc_pct=95, min_soc_pct=12,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    )

    assert ok is True
    client.async_write_register.assert_not_awaited()


async def test_apply_config_writes_only_the_settings_that_differ():
    client = _fake_client()
    regs = REGISTER_MAP["v2"]
    held = {
        regs["charging_cutoff_capacity"]: int(100 / 0.1),
        regs["discharging_cutoff_capacity"]: int(12 / 0.1),
        regs["max_charge_power"]: 2500,
        regs["max_discharge_power"]: 2500,
    }
    client.async_read_register = AsyncMock(side_effect=lambda reg, *_a, **_k: held.get(reg))
    drv = _driver("v2", client=client)

    await drv.apply_config(
        max_soc_pct=95, min_soc_pct=12,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    )

    assert client.async_write_register.await_args_list == [
        ((regs["charging_cutoff_capacity"], int(95 / 0.1)),)
    ]


async def test_apply_config_writes_a_setting_it_cannot_read():
    client = _fake_client()
    client.async_read_register = AsyncMock(return_value=None)
    drv = _driver("v3", client=client)

    await drv.apply_config(
        max_soc_pct=95, min_soc_pct=12,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    )

    assert client.async_write_register.await_count == 2


def test_v3_driver_counts_backup_port_inflow_as_charge():
    """A grid former charging from its island: port negative, state Charge or Backup."""
    driver = _driver("v3")
    fresh = frozenset({"ac_offgrid_power"})

    assert driver.supplemental_charge_power_w({"ac_offgrid_power": -1656, "inverter_state": 2}, fresh) == 1656.0
    assert driver.supplemental_charge_power_w({"ac_offgrid_power": -900, "inverter_state": 4}, fresh) == 900.0
    assert driver.supplemental_charge_power_w({"ac_offgrid_power": 300, "inverter_state": 4}, fresh) == 0.0
    assert driver.supplemental_charge_power_w({"ac_offgrid_power": -500, "inverter_state": 6}, fresh) == 0.0
    assert driver.supplemental_charge_power_w({"ac_offgrid_power": -500, "inverter_state": 2}, frozenset()) is None


@pytest.mark.parametrize("version", ["v2", "vA", "vD"])
def test_other_marstek_models_do_not_supplement_charge(version):
    assert _driver(version).supplemental_charge_power_w(
        {"ac_offgrid_power": -1000, "inverter_state": 2},
        frozenset({"ac_offgrid_power"}),
    ) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["v2", "v3"])
async def test_a_read_only_battery_gets_none_of_the_drivers_own_writes(version):
    """Connect, polling, reconcile, RS485 readback and close never write."""
    client = _fake_client()
    client.async_read_block = AsyncMock(side_effect=lambda start, count, **_: [0] * count)
    driver = MarstekModbusDriver("1.2.3.4", 502, version, client=client)
    driver.read_only = True

    await driver.connect()
    for _ in range(3):
        for group in driver.read_groups:
            data = await driver.read_telemetry(list(group.keys))
            for reason in ("init", "connect", "read_group", "poll"):
                driver.reconcile(data, reason=reason)
    await driver.get_rs485_control()  # reads 0: RS485 control mode is not enabled
    await driver.close()

    client.async_write_register.assert_not_called()


# ----------------------------------------------------------------------
# Venus E Max: a v3 with 3600 W, an 800/3600 W selector and 10 cells (D#1076)
# ----------------------------------------------------------------------
def test_venus_e_max_is_a_v3_with_its_own_power_and_cells():
    v3 = MarstekModbusDriver("1.2.3.4", 502, "v3", client=_fake_client())
    emax = MarstekModbusDriver("1.2.3.4", 502, "vEMax", client=_fake_client())

    assert emax.model_label == "Venus E Max"
    assert REGISTER_MAP["vEMax"] == REGISTER_MAP["v3"]
    assert emax.capabilities == replace(
        v3.capabilities, max_charge_power_w=3600, max_discharge_power_w=3600
    )
    assert MarstekModbusDriver.traits_for(
        {"battery_version": "vEMax"}
    ) == MarstekModbusDriver.traits_for({"battery_version": "v3"})
    assert emax.supplemental_discharge_dependency_keys

    # Cells 11-16 always read 0 on this pack: they must not be polled at all.
    missing = {d["key"] for d in v3.all_definitions} - {
        d["key"] for d in emax.all_definitions
    }
    assert missing == {f"cell_{n}_voltage" for n in range(11, 17)}

    assert {d["key"]: d["max"] for d in emax.number_definitions} == dict.fromkeys(
        ("set_charge_power", "set_discharge_power", "max_charge_power", "max_discharge_power"),
        3600,
    )
    assert {d["max"] for d in v3.number_definitions} == {2500}  # the v3 table is untouched


@pytest.mark.parametrize("key", ["max_charge_power", "max_discharge_power"])
@pytest.mark.parametrize(("requested", "expected"), [(500, 800), (800, 800), (2500, 3600), (3600, 3600)])
async def test_venus_e_max_power_cap_is_800_or_3600(key, requested, expected):
    client = _fake_client()
    drv = _driver("vEMax", client=client)

    assert await drv.write_control(key, requested) is True
    client.async_write_register.assert_awaited_once_with(REGISTER_MAP["vEMax"][key], expected)


@pytest.mark.parametrize(("net", "key"), [(5000, "set_charge_power"), (-5000, "set_discharge_power")])
async def test_venus_e_max_setpoint_reaches_3600_w(net, key):
    client = _fake_client()
    drv = MarstekModbusDriver("1.2.3.4", 502, "vEMax", client=client)

    await drv.apply_setpoint(net, read_back=False)

    writes = dict(call.args for call in client.async_write_register.await_args_list)
    assert writes[REGISTER_MAP["vEMax"][key]] == 3600


def test_venus_e_max_holds_bms_values_during_can_silence_like_a_v3():
    drv = MarstekModbusDriver("1.2.3.4", 502, "vEMax", client=_fake_client())

    assert drv.untrusted_telemetry_keys(
        {"max_cell_voltage": 0, "min_cell_voltage": 0, "battery_soc": 0}
    ) == {"max_cell_voltage", "min_cell_voltage", "battery_soc"}


def test_the_setup_form_offers_every_supported_version():
    from custom_components.omnibattery.const import SUPPORTED_VERSIONS
    from custom_components.omnibattery.drivers.marstek_flow import _model_selector

    offered = [option["value"] for option in _model_selector().config["options"]]
    assert offered == SUPPORTED_VERSIONS
