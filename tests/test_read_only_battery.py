"""A battery the user marked read-only: read, and never written to.

Its own app or integration runs it. Shared code treats it as an observed
battery (``can_take_setpoint`` answers no), and nothing reaches its driver's
write methods from any entry point of the coordinator, at setup, on a
reconnect or at unload.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

import custom_components.omnibattery as integration
from custom_components.omnibattery.const import DOMAIN, total_battery_power
from custom_components.omnibattery.drivers import registry
from custom_components.omnibattery.drivers.base import (
    DriverCapabilities,
    NativeOperatingMode,
    OperatingModeResult,
    can_take_setpoint,
    is_observed,
    is_read_only,
)
from custom_components.omnibattery.infra import read_only as read_only_module
from custom_components.omnibattery.infra.coordinator import (
    MarstekVenusDataUpdateCoordinator,
)
from tests.nom_house import House
from tests.test_minimal_driver_contract import MinimalDriver


class RecordingDriver(MinimalDriver):
    """A driver with every kind of control; each write leaves its name in ``calls``."""

    @property
    def capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            hardware_soc_cutoff=True, has_force_mode=True, push_telemetry=False,
            max_charge_power_w=800, max_discharge_power_w=800,
            has_mppt_pv=False, has_alarm_registers=False, has_rs485_control=True,
        )

    async def write_control(self, key: str, value: int) -> bool:
        self.calls.append(f"write_control:{key}")
        return True

    async def set_rs485_control(self, enable: bool) -> bool:
        self.calls.append(f"set_rs485_control:{enable}")
        return True

    async def apply_operating_mode(self, mode, *, read_back=True):
        self.calls.append("apply_operating_mode")
        return OperatingModeResult(ok=True, confirmed=True, requested_mode=mode)


def _stored(brand, host, read_only, **extra):
    stored = {
        "name": host, "host": host, "port": 502, "brand": brand,
        "max_charge_power": 800, "max_discharge_power": 800,
        "max_soc": 100, "min_soc": 12, **extra,
    }
    if read_only:
        stored["read_only"] = True
    return stored


def _coordinator(monkeypatch, *, read_only=True, brand="recording", host="192.0.2.1", **extra):
    """A real coordinator; only what needs a running Home Assistant is stubbed."""
    monkeypatch.setitem(registry.DRIVERS, "recording", RecordingDriver)
    monkeypatch.setattr(DataUpdateCoordinator, "__init__", lambda *_a, **_k: None)
    coordinator = MarstekVenusDataUpdateCoordinator(
        MagicMock(), _stored(brand, host, read_only, **extra), "sensor.grid_power"
    )
    coordinator.hass = MagicMock()
    coordinator.data = {}
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_add_listener = lambda *_a, **_k: (lambda: None)
    return coordinator


# ------------------------------------------------------------ what it is

def test_shared_code_sees_an_observed_battery(monkeypatch):
    coordinator = _coordinator(monkeypatch)
    assert is_read_only(coordinator)
    assert can_take_setpoint(coordinator) is False
    assert is_observed(coordinator)
    assert coordinator.traits.takes_power_setpoint is False
    assert coordinator.driver.read_only is True


def test_without_the_mark_nothing_changes(monkeypatch):
    coordinator = _coordinator(monkeypatch, read_only=False)
    assert not is_read_only(coordinator)
    assert can_take_setpoint(coordinator) is True
    assert coordinator.traits.takes_power_setpoint is True
    assert coordinator.driver.read_only is False
    # A double that answers every attribute is not taken for a read-only battery.
    assert can_take_setpoint(MagicMock()) is True


def test_its_power_limits_are_not_the_fleets():
    data = {"batteries": [
        _stored("marstek", "192.0.2.1", False),
        _stored("marstek", "192.0.2.2", True),
    ]}
    assert total_battery_power(data) == (800, 800)


def test_the_device_page_says_so(monkeypatch):
    assert _coordinator(monkeypatch).battery_device_info["model"].endswith("(read-only)")
    assert "read-only" not in _coordinator(
        monkeypatch, read_only=False
    ).battery_device_info["model"]


# ------------------------------------------------------------ nothing is written

async def _every_write(coordinator):
    await coordinator.write_control("max_charge_power", 500, do_refresh=False)
    await coordinator.apply_power(-300)
    await coordinator.apply_power(0, read_back=False)
    await coordinator.set_rs485_control(True)
    await coordinator.apply_config(
        max_soc_pct=100, min_soc_pct=12, max_charge_power_w=800, max_discharge_power_w=800,
    )
    await coordinator.set_charge_cutoff(100)
    await coordinator.apply_operating_mode(NativeOperatingMode.MANUAL)
    await coordinator._restore_zeroed_power_limit("max_charge_power")
    await coordinator.standby()
    await coordinator.set_rs485_control(False)


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False])
async def test_no_write_entry_point_reaches_the_driver(monkeypatch, read_only):
    coordinator = _coordinator(monkeypatch, read_only=read_only)
    await _every_write(coordinator)
    if read_only:
        assert coordinator.driver.calls == []
    else:
        # The same calls on a commanded battery: every write method is reached.
        assert {call.split(":")[0] for call in coordinator.driver.calls} == {
            "write_control", "apply_setpoint", "set_rs485_control", "apply_config",
            "set_charge_cutoff", "apply_operating_mode", "standby",
        }


@pytest.mark.asyncio
async def test_a_refused_write_reports_that_nothing_was_written(monkeypatch):
    coordinator = _coordinator(monkeypatch)
    assert await coordinator.write_control("max_charge_power", 500) is False
    assert await coordinator.set_rs485_control(True) is False
    assert await coordinator.set_charge_cutoff(100) is False
    assert await coordinator.standby() is False
    mode = await coordinator.apply_operating_mode(NativeOperatingMode.NOM)
    assert (mode.ok, mode.failure_reason) == (False, "read_only")
    # A power command is a clean no-op, as for any battery that takes none.
    power = await coordinator.apply_power(500)
    assert (power.ok, power.net_power_w) == (True, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False])
async def test_a_reconnect_does_not_take_rs485_control(monkeypatch, read_only):
    coordinator = _coordinator(monkeypatch, read_only=read_only)
    assert await coordinator.async_reconnect_fresh() is True
    assert ("set_rs485_control:True" in coordinator.driver.calls) is (not read_only)


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False])
async def test_unloading_hands_nothing_back(monkeypatch, read_only):
    """No final 0 W and no RS485 release: it was never taken (#1085)."""
    coordinator = _coordinator(monkeypatch, read_only=read_only)
    assert await coordinator.connect()
    controller = MagicMock()
    controller.async_stop_background_tasks = AsyncMock()
    for manager in (
        "_hourly_balance_mgr", "_consumption_tracker", "_daily_operation_timeline",
        "_ev_charging_mgr", "_autonomous_mode_mgr",
    ):
        setattr(controller, manager, None)
    hass = MagicMock()
    hass.data = {DOMAIN: {"e1": {"coordinators": [coordinator], "controller": controller}}}
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_entries = lambda _domain: []
    monkeypatch.setattr(integration, "_async_unregister_frontend_panel", lambda _h: None)

    assert await integration.async_unload_entry(hass, SimpleNamespace(entry_id="e1")) is True
    if read_only:
        assert coordinator.driver.calls == []
    else:
        assert coordinator.driver.calls == ["standby", "set_rs485_control:False"]


# ------------------------------------------------------------ entities

@pytest.mark.asyncio
async def test_it_has_every_sensor_and_no_control(monkeypatch):
    """Through the real platform setups, next to the same battery commanded."""
    from custom_components.omnibattery import (
        binary_sensor, button, number, select, sensor, switch,
    )

    watched = _coordinator(monkeypatch, brand="marstek", host="192.0.2.1", battery_version="v2")
    commanded = _coordinator(
        monkeypatch, read_only=False, brand="marstek", host="192.0.2.2", battery_version="v2"
    )
    entry = SimpleNamespace(
        entry_id="entry", options={},
        data={"batteries": [_stored("marstek", c.host, c.read_only) for c in (watched, commanded)]},
    )
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry": {"coordinators": [watched, commanded]}}}
    monkeypatch.setattr(sensor, "_remove_obsolete_solar_entities", lambda *a, **k: None)

    def keys(platform_entities, coordinator):
        prefix = f"{coordinator.device_key}_"
        return {
            e.unique_id[len(prefix):] for e in platform_entities
            if str(e.unique_id).startswith(prefix)
        }

    for platform in (number, select, switch, button):
        added: list = []
        await platform.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        assert keys(added, commanded), platform.__name__
        # The one control it keeps is the way back.
        kept = {"battery_read_only"} if platform is switch else set()
        assert keys(added, watched) == kept, platform.__name__
        assert kept <= keys(added, commanded)
        for entity in added:
            if str(entity.unique_id).endswith("_battery_read_only"):
                assert entity.is_on is (entity.coordinator is watched)

    for platform in (sensor, binary_sensor):
        added = []
        await platform.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        # The hysteresis readout describes a charge command it never receives.
        assert keys(added, commanded) - keys(added, watched) <= {"charge_hysteresis_active"}
        assert keys(added, watched), platform.__name__
        if platform is sensor:
            # What the panel's battery card reads to show its "Read-only" chip.
            soc = {e.unique_id: e.extra_state_attributes for e in added
                   if str(e.unique_id).endswith("_battery_soc")}
            assert soc[f"{watched.device_key}_battery_soc"].get("read_only") is True
            assert "read_only" not in soc[f"{commanded.device_key}_battery_soc"]


def test_the_controls_left_from_before_are_removed(monkeypatch):
    watched = SimpleNamespace(read_only=True, device_key="192.0.2.1_502")
    commanded = SimpleNamespace(read_only=False, device_key="192.0.2.2_502")
    entry = SimpleNamespace(entry_id="e1")

    def entity(domain, key, device_key, entry_id="e1"):
        return SimpleNamespace(
            entity_id=f"{domain}.{device_key}_{key}", domain=domain,
            unique_id=f"{device_key}_{key}", config_entry_id=entry_id,
        )

    by_device = {
        "dev-watched": [
            entity("sensor", "battery_soc", watched.device_key),
            entity("number", "max_charge_power", watched.device_key),
            entity("select", "force_mode", watched.device_key),
            entity("switch", "allow_charge", watched.device_key),
            entity("switch", "battery_read_only", watched.device_key),   # kept: the way back
            entity("button", "reset_non_responsive", watched.device_key),
            entity("binary_sensor", "charge_hysteresis_active", watched.device_key),
            entity("binary_sensor", "wifi_status", watched.device_key),
            entity("switch", "someone_elses", watched.device_key, entry_id="other"),
        ],
        "dev-commanded": [entity("number", "max_charge_power", commanded.device_key)],
    }
    devices = MagicMock()
    devices.async_get_device.side_effect = AssertionError("deprecated in Home Assistant 2026.10")
    devices.async_get_device_by_identifier = lambda identifier, entry_id: SimpleNamespace(
        id={"192.0.2.1_502": "dev-watched", "192.0.2.2_502": "dev-commanded"}[identifier[1]]
    )
    registry_ = MagicMock()
    monkeypatch.setattr(read_only_module.dr, "async_get", lambda _hass: devices)
    monkeypatch.setattr(read_only_module.er, "async_get", lambda _hass: registry_)
    monkeypatch.setattr(
        read_only_module.er, "async_entries_for_device",
        lambda _registry, device_id, include_disabled_entities=False: by_device[device_id],
    )

    removed = read_only_module.remove_read_only_controls(MagicMock(), entry, [watched, commanded])

    assert removed == [
        "number.192.0.2.1_502_max_charge_power",
        "select.192.0.2.1_502_force_mode",
        "switch.192.0.2.1_502_allow_charge",
        "button.192.0.2.1_502_reset_non_responsive",
        "binary_sensor.192.0.2.1_502_charge_hysteresis_active",
    ]
    assert [call.args[0] for call in registry_.async_remove.call_args_list] == removed


# ------------------------------------------------------------ closed loop

def _watched_house(**kwargs):
    """A house whose second battery could take orders, but is marked read-only."""
    house = House(has_mode=False, **kwargs)
    house.battery.capabilities.supports_power_setpoint = True
    house.battery.read_only = True
    return house


@pytest.mark.parametrize("scene", [
    {"house": 3000, "nom": -1200.0},   # it discharges: the commanded one covers the rest
    {"solar": 2000, "nom": 800.0},     # it charges: the commanded one takes what is left
    {"house": 500, "nom": 800.0},      # it charges from the grid: it is not fed
])
def test_next_to_a_commanded_battery_it_counts_as_an_observed_one(scene):
    watched = _watched_house(**scene).run(60)
    observed = House(has_mode=False, **scene).run(60)
    assert watched.history == observed.history
    assert watched.commands, "the commanded battery kept working"


def test_a_fleet_of_only_read_only_batteries_commands_nothing():
    house = _watched_house(house=1500, nom=-400.0, with_marstek=False)
    sent = []
    real = house.controller._set_battery_power

    async def _record(coordinator, charge, discharge, **kwargs):
        sent.append((coordinator.name, charge, discharge))
        return await real(coordinator, charge, discharge, **kwargs)

    house.controller._set_battery_power = _record
    house.run(60)
    assert all((charge, discharge) == (0, 0) for _name, charge, discharge in sent), sent
    assert house.commands == []


# --- the tick in the battery form -----------------------------------------------------


def _limits_flow(battery, *, options):
    from custom_components.omnibattery.config_flow import (
        MarstekVenusConfigFlow,
        OptionsFlowHandler,
    )

    if options:
        entry = SimpleNamespace(entry_id="read-only-test", data={"batteries": [dict(battery)]})
        flow = OptionsFlowHandler(entry)
        flow.hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_get_known_entry=lambda _: entry)
        )
        flow.handler = entry.entry_id
        flow._save_and_finish = AsyncMock(return_value={"type": "create_entry"})
    else:
        flow = MarstekVenusConfigFlow()
        flow.async_step_time_slots = AsyncMock(return_value={"type": "form"})
    flow.config_data = {"num_batteries": 1}
    flow._current_battery_data = dict(battery)
    return flow


def _field(form, name):
    return next((k for k in form["data_schema"].schema if str(k.schema) == name), None)


@pytest.mark.parametrize("options", [False, True])
@pytest.mark.parametrize("brand", list(registry.DRIVERS))
async def test_the_tick_is_offered_for_every_brand_that_takes_orders(brand, options):
    form = await _limits_flow({"brand": brand, "read_only": True}, options=options).async_step_battery_limits()
    names = [str(k.schema) for k in form["data_schema"].schema]
    if brand == "generic_ha":
        assert "read_only" not in names      # only ever read: nothing to choose
    else:
        assert names[0] == "read_only"       # first: it decides what the rest means


_SESSY_LIMITS = {"max_charge_power": 800, "max_discharge_power": 800, "max_soc": 100,
                 "min_soc": 10, "battery_capacity_kwh": 5}


@pytest.mark.parametrize(("options", "stored", "submitted", "saved"), [
    (False, None, None, None),   # never ticked: the key is not stored at all
    (False, None, True, True),
    (True, None, None, None),
    (True, None, True, True),
    (True, True, False, None),   # unticked again: back to a commanded battery
    (True, True, None, True),    # options form left as shown keeps the tick
])
async def test_the_tick_is_stored_only_when_set(options, stored, submitted, saved):
    battery = {"brand": "sessy", "host": "192.0.2.9"}
    if stored:
        battery["read_only"] = True
    flow = _limits_flow(battery, options=options)
    form = await flow.async_step_battery_limits()
    assert _field(form, "read_only").default() is bool(stored)

    inputs = dict(_SESSY_LIMITS)
    if submitted is not None:
        inputs["read_only"] = submitted
    await flow.async_step_battery_limits(form["data_schema"](inputs))

    assert flow.battery_configs[0].get("read_only") is saved
    assert ("read_only" in flow.battery_configs[0]) is bool(saved)


# --- the switch on the battery card ---------------------------------------------------


def _switch_rig(monkeypatch, *, read_only):
    from custom_components.omnibattery.switch import BatteryReadOnlySwitch

    coordinator = _coordinator(monkeypatch, read_only=read_only)
    entry = SimpleNamespace(
        entry_id="entry",
        data={"batteries": [_stored("recording", coordinator.host, read_only)]},
    )
    coordinator._config_entry = entry
    tasks: list = []
    hass = SimpleNamespace(
        data={DOMAIN: {}},
        config_entries=SimpleNamespace(
            async_update_entry=lambda e, data: setattr(e, "data", data),
            async_reload=AsyncMock(),
        ),
        async_create_task=lambda coro, name=None: tasks.append(coro),
    )
    coordinator.hass = hass
    return BatteryReadOnlySwitch(hass, entry, coordinator), entry, hass, tasks


@pytest.mark.parametrize("read_only", [True, False])
async def test_the_switch_stores_the_choice_and_reloads(monkeypatch, read_only):
    from custom_components.omnibattery.infra.lifecycle import is_reload_pending

    switch, entry, hass, tasks = _switch_rig(monkeypatch, read_only=read_only)
    assert switch.is_on is read_only

    await (switch.async_turn_off() if read_only else switch.async_turn_on())

    assert entry.data["batteries"][0].get("read_only", False) is (not read_only)
    # The old runtime must not hot-apply the change: only the reload applies it.
    assert is_reload_pending(hass, "entry")
    (reload,) = tasks
    await reload
    hass.config_entries.async_reload.assert_awaited_once_with("entry")
    assert not is_reload_pending(hass, "entry")


@pytest.mark.parametrize("read_only", [True, False])
async def test_the_switch_does_nothing_when_already_there(monkeypatch, read_only):
    switch, entry, hass, tasks = _switch_rig(monkeypatch, read_only=read_only)
    before = entry.data
    await (switch.async_turn_on() if read_only else switch.async_turn_off())
    assert entry.data is before and tasks == []


@pytest.mark.parametrize("brand", list(registry.DRIVERS))
def test_the_switch_is_for_the_same_brands_as_the_tick(brand):
    assert registry.offers_read_only(brand) is (brand != "generic_ha")


# --- the charge-priority select of a fleet with one side again -------------------------


@pytest.mark.parametrize(("sides", "registered", "removed"), [
    ((True, False), True, []),                    # observed + commanded: it stays
    ((False, False), True, ["select.priority"]),  # back under command: nothing to choose
    ((True, True), True, ["select.priority"]),
    ((), True, ["select.priority"]),              # no battery left
    ((False, False), False, []),                  # never existed
])
def test_the_priority_select_goes_when_one_side_is_left(monkeypatch, sides, registered, removed):
    from custom_components.omnibattery.select import ObservedChargePrioritySelect

    select = ObservedChargePrioritySelect(MagicMock(), SimpleNamespace(entry_id="e1", data={}))
    assert read_only_module.PRIORITY_SELECT_UNIQUE_ID == select.unique_id
    registry_ = MagicMock()
    registry_.async_get_entity_id = lambda domain, platform, unique_id: (
        "select.priority"
        if registered and (domain, platform, unique_id)
        == ("select", DOMAIN, read_only_module.PRIORITY_SELECT_UNIQUE_ID)
        else None
    )
    monkeypatch.setattr(read_only_module.er, "async_get", lambda _hass: registry_)
    coordinators = [SimpleNamespace(read_only=read_only) for read_only in sides]

    assert read_only_module.remove_unused_priority_select(MagicMock(), coordinators) == removed
    assert [c.args[0] for c in registry_.async_remove.call_args_list] == removed


@pytest.mark.parametrize("read_only", [True, False])
async def test_the_priority_select_exists_only_with_both_sides(monkeypatch, read_only):
    """Marking one of two batteries read-only is what brings the select."""
    from custom_components.omnibattery import select

    first = _coordinator(
        monkeypatch, read_only=read_only, brand="marstek", host="192.0.2.1", battery_version="v2"
    )
    second = _coordinator(
        monkeypatch, read_only=False, brand="marstek", host="192.0.2.2", battery_version="v2"
    )
    entry = SimpleNamespace(
        entry_id="entry", options={},
        data={"batteries": [_stored("marstek", c.host, c.read_only) for c in (first, second)]},
    )
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry": {"coordinators": [first, second]}}}
    added: list = []
    await select.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))

    assert ("ObservedChargePrioritySelect" in [type(e).__name__ for e in added]) is read_only


def test_setup_cleans_the_registry_before_the_platforms():
    import inspect

    source = inspect.getsource(integration._async_setup_entry)
    forward = source.index("async_forward_entry_setups(entry, PLATFORMS)")
    for call in (
        "remove_read_only_controls(hass, entry, coordinators)",
        "remove_unused_priority_select(hass, coordinators)",
    ):
        assert source.index(call) < forward
