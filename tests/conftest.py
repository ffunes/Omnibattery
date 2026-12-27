"""Shared pytest configuration for the Marstek Venus Energy Manager test suite.

The Home Assistant test harness comes from ``pytest-homeassistant-custom-component``.
Nothing here talks to real hardware.

Note: tests that use the full in-process ``hass`` fixture build a Home Assistant
event loop. On Windows that loop needs a local socketpair which ``pytest-socket``
(bundled with the HA plugin) blocks, so full integration-level tests are expected
to run in CI on Linux. The unit-level tests in this suite are deliberately written
without the ``hass`` fixture so they run everywhere, including a Windows dev box.

To opt a future test into loading the integration, request the
``enable_custom_integrations`` fixture provided by the plugin.
"""
from __future__ import annotations

import asyncio
import socket
import struct
import sys
import time

import pytest

from custom_components.omnibattery.const import BURST_POLL_WINDOW_S
from custom_components.omnibattery.drivers import BatteryDriver, DriverCapabilities
from custom_components.omnibattery.drivers.base import LFP_CELL_VOLTAGE_PROFILE
from custom_components.omnibattery.drivers.registry import traits_for_brand


def pytest_configure(config: pytest.Config) -> None:
    """Allow the asyncio self-pipe socketpair so the ``hass`` fixture runs on Windows.

    The HA test plugin disables sockets before every test
    (``pytest_socket.disable_socket(allow_unix_socket=True)``). On Linux the
    asyncio event-loop self-pipe uses an ``AF_UNIX`` socketpair (allowed); on
    Windows it falls back to an ``AF_INET`` socketpair, which the guard blocks —
    so the (session-scoped) event loop can never be built and any ``hass``-based
    test errors at setup. The plugin calls ``disable_socket`` by reference at
    runtime, so neutralising it here (before any loop is created) lifts the guard
    for the whole session. Tests in this suite do no real network I/O.

    Scoped to Windows only: on Linux/CI the guard works and is kept, so accidental
    network use is still caught there.
    """
    if sys.platform != "win32":
        return

    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None  # type: ignore[assignment]
    pytest_socket.enable_socket()

    # Every event loop opens a local TCP pair, whose ports Windows keeps in
    # TIME_WAIT after the close. Two runs in a row nearly fill the 16384 ports,
    # and a pair that gets the ports of an old one waits in accept() for ever:
    # the worker dies at the timeout on whatever test it had. SO_LINGER 0
    # closes them with no TIME_WAIT.
    socketpair = socket.socketpair

    def _socketpair_without_time_wait(*args, **kwargs):
        pair = socketpair(*args, **kwargs)
        for sock in pair:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
        return pair

    socket.socketpair = _socketpair_without_time_wait  # type: ignore[assignment]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Record a passing planner sweep: the pre-merge hook skips the same code.
    Only a run at least as wide as the hook's sample (one case in eleven)."""
    import os

    if (exitstatus != 0 or hasattr(session.config, "workerinput")
            or session.config.getoption("markexpr") != "sweep" or not session.testscollected
            or int(os.environ.get("OMNI_SWEEP_SAMPLE") or 1) > 11):
        return
    from tests import sweep_stamp

    sweep_stamp.record()


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip ``hass``-based tests when the HA test plugin is disabled.

    The fast unit run uses ``-p no:homeassistant`` (see ``pytest.ini``), which
    drops the plugin and its ``hass`` fixture. Without this, the integration
    tests that request ``hass`` would error at setup instead of being skipped.
    Drop the flag (e.g. ``-o addopts=""``) to actually run them.
    """
    if config.pluginmanager.has_plugin("homeassistant"):
        return

    skip_no_hass = pytest.mark.skip(
        reason="needs the HA test plugin; run without -p no:homeassistant"
    )
    for item in items:
        if "hass" in getattr(item, "fixturenames", ()):
            item.add_marker(skip_no_hass)


@pytest.fixture(autouse=True)
def _restore_current_event_loop():
    """Leave a usable current event loop behind for the next test.

    Many unit tests here drive coroutines with ``asyncio.run``, which closes its
    loop and clears the thread's current loop on exit. With the Home Assistant
    plugin active (``-o addopts=""``) the next test's fixtures call
    ``asyncio.get_event_loop()`` and raise ``RuntimeError: There is no current
    event loop``, so every test after the first one errors at setup.
    """
    yield
    policy = asyncio.get_event_loop_policy()
    try:
        loop = policy.get_event_loop()
    except RuntimeError:
        loop = None
    if loop is None or loop.is_closed():
        policy.set_event_loop(policy.new_event_loop())


@pytest.fixture(autouse=True)
def _indevolt_no_flash_writes():
    """No Indevolt fake device may receive a write outside the RAM tuple 47015.

    Applies to every test, so a new Indevolt test is covered without opting in.
    A test of the user-settings channel opts in per device
    (``allow_config_writes``), and even then only 1142/1138/1147 may arrive.
    See tests/test_indevolt_no_flash_writes.py for why this matters.
    """
    from tests.indevolt_fake import FLASH_WEAR_MESSAGE, FakeIndevoltDevice
    from tests.indevolt_fake import unexpected_flash_writes as flash_writes

    FakeIndevoltDevice.instances.clear()
    yield
    for device in FakeIndevoltDevice.instances:
        offending = flash_writes(device)
        assert not offending, f"{FLASH_WEAR_MESSAGE}\nOffending requests: {offending}"
    FakeIndevoltDevice.instances.clear()


class _FakeMarstekDriver:
    """Minimal driver stub with Marstek net_power_from_data logic for unit tests."""

    @staticmethod
    def net_power_from_data(data: dict):
        force = data.get("force_mode")
        charge = data.get("set_charge_power")
        discharge = data.get("set_discharge_power")
        if force is None or charge is None or discharge is None:
            return None
        force = int(round(float(force)))
        if force == 1:  # _FORCE_CHARGE
            return int(round(float(charge)))
        if force == 2:  # _FORCE_DISCHARGE
            return -int(round(float(discharge)))
        return 0

    inverter_status = BatteryDriver.inverter_status
    on_backup_power = BatteryDriver.on_backup_power
    is_self_managed = BatteryDriver.is_self_managed
    active_alarms = BatteryDriver.active_alarms
    device_max_soc = BatteryDriver.device_max_soc
    ac_contribution_w = BatteryDriver.ac_contribution_w
    critical_control_keys = BatteryDriver.critical_control_keys
    forcible_power_from_data = BatteryDriver.forcible_power_from_data
    manual_control_by_registers = True

    @staticmethod
    def ac_register_power_w(data: dict):
        # Marstek's ``ac_power`` is +discharge; the query speaks +charge.
        value = data.get("ac_power")
        return None if value is None else -float(value)

    @property
    def control_dependency_keys(self) -> frozenset:
        return frozenset({
            "set_charge_power", "set_discharge_power",
            "max_charge_power", "max_discharge_power",
            "force_mode",
            "charging_cutoff_capacity", "discharging_cutoff_capacity",
        })


def fake_traits(brand, battery_version):
    """``coordinator.traits`` for a double: the registry's traits for this brand and
    stored version, the same derivation the real coordinator uses (stale keys
    included)."""
    return traits_for_brand(brand, {"brand": brand, "battery_version": battery_version})


class FakeCoordinator:
    """Test double pinned to the real coordinator's public surface.

    Every key in ``_DEFAULTS`` mirrors a real ``MarstekVenusDataUpdateCoordinator``
    attribute or property (``is_available`` and ``device_key`` are properties
    there, the rest are instance attributes). The constructor rejects any keyword
    outside that set, so a test cannot invent ``available=`` to match a production
    typo — the real attribute is ``is_available``. That was the interface-drift
    hole: ``SimpleNamespace`` happily *wrote* the bogus name, so the later read
    succeeded and the test went green while production crashed.

    Reading an attribute that was never set raises ``AttributeError`` for free
    (ordinary class), so a production read of a wrong name fails the test too.
    This is intentionally *not* ``__slots__``: production attaches private runtime
    state onto the live coordinator (``_pd_write_count``, ``_hysteresis_active``,
    …) by assignment, and the fake must allow that exactly as the real object does.
    """

    _DEFAULTS = {
        "name": "test",
        "host": "1.2.3.4",
        "port": 502,
        "slave_id": 1,
        "brand": "marstek",
        "battery_version": "v2",
        "data": None,
        "is_available": True,
        "device_key": "1.2.3.4_502",
        "max_charge_power": 2500,
        "max_discharge_power": 2500,
        "max_soc": 80,
        "min_soc": 10,
        "commanded_charge_power": 0,
        "battery_manual_mode_enabled": False,
        "rs485_user_disabled": False,
        "balance_hold": False,
        "apply_power": None,
        "set_charge_cutoff": None,
        "write_control": None,
        "boost_fast_poll_until": 0.0,
    }

    def __init__(self, **kw):
        unknown = set(kw) - set(self._DEFAULTS)
        if unknown:
            raise AttributeError(
                f"FakeCoordinator: unknown coordinator attribute(s) {sorted(unknown)}; "
                "the real coordinator does not expose them (interface drift guard)"
            )
        for key, default in self._DEFAULTS.items():
            setattr(self, key, kw.get(key, default))

    def start_burst_poll(self) -> None:
        """Mirror MarstekVenusDataUpdateCoordinator.start_burst_poll (real method,
        not a constructor default, so _set_battery_power can call it unconditionally)."""
        self.boost_fast_poll_until = time.monotonic() + BURST_POLL_WINDOW_S

    @property
    def effective_max_charge_power(self) -> int:
        """Mirror the real property; ``max_charge_power`` is its alias there."""
        return self.max_charge_power

    @property
    def traits(self):
        """Mirror ``coordinator.traits``: the registry's traits for this brand and
        stored version (so the same derivations as production, stale keys included)."""
        return fake_traits(self.brand, self.battery_version)

    @property
    def driver(self) -> _FakeMarstekDriver:
        return _FakeMarstekDriver()

    @property
    def capabilities(self) -> DriverCapabilities:
        """Mirror the real coordinator's driver-owned capabilities.

        The real ``coordinator.capabilities`` proxies the Marstek driver, which
        derives these from the version's register map + entity definitions. The
        fake reproduces that derivation from ``battery_version`` so capability
        consumers can be unit-tested without a live driver.
        """
        v3_family = self.battery_version in ("v3", "vA", "vD")
        has_pv = self.battery_version in ("vA", "vD")
        return DriverCapabilities(
            hardware_soc_cutoff=not v3_family,
            has_force_mode=True,
            push_telemetry=False,
            max_charge_power_w=self.max_charge_power,
            max_discharge_power_w=self.max_discharge_power,
            has_mppt_pv=has_pv,
            mppt_power_keys=(
                ("mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power")
                if has_pv
                else ()
            ),
            has_alarm_registers=self.battery_version == "v2",
            has_rs485_control=True,
            actuator_latency_s=0.8 if v3_family else 0.3,
            cell_voltage_profile=LFP_CELL_VOLTAGE_PROFILE,
        )


class _BmsCutoffClock:
    """Fake ``monotonic`` for tick_bms_cutoff(): every read is one control cycle.

    tick_bms_cutoff() reads the clock once per call, so each tick lands ``step``
    seconds after the previous one. The default step makes the required number
    of refusal samples span exactly the confirmation window.
    """

    def __init__(self, step: float) -> None:
        self.now = 1000.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


@pytest.fixture
def bms_cutoff_clock(monkeypatch) -> _BmsCutoffClock:
    """Run the BMS-cutoff detector on a fake clock (see ``_BmsCutoffClock``)."""
    from custom_components.omnibattery.control import weekly_full_charge

    clock = _BmsCutoffClock(
        weekly_full_charge._BMS_CUTOFF_CONFIRM_S
        / (weekly_full_charge._BMS_CUTOFF_REQUIRED_CYCLES - 1)
    )
    monkeypatch.setattr(weekly_full_charge, "monotonic", clock)
    return clock
