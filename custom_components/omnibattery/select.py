"""Select platform for the Omnibattery integration."""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .no_battery import entities_for
from .const import (
    PHASE_THREE_PHASE,
    DOMAIN,
    CONF_BATTERY_PHASE,
    CONF_BATTERY_VERSION,
    CONF_CHARGE_PRIORITY,
    CONF_DISCHARGE_LAST_BATTERY,
    CONF_OBSERVED_CHARGE_PRIORITY,
    CONF_PRIMARY_BATTERY,
    CONF_PRIMARY_FEEDFORWARD_ENABLED,
    CONF_THREE_PHASE_ENABLED,
    DEFAULT_CHARGE_PRIORITY,
    DEFAULT_DISCHARGE_LAST_BATTERY,
    DEFAULT_OBSERVED_CHARGE_PRIORITY,
    DEFAULT_PRIMARY_BATTERY,
    CONF_WEEKLY_FULL_CHARGE_DAY,
    DEFAULT_THREE_PHASE_ENABLED,
    PHASE_ASSIGNMENT_VALUES,
    PHASE_UNASSIGNED,
    CONF_PD_TUNING_PROFILE,
    CONF_HIGH_PRICE_DISCHARGE_ENABLED,
    CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED,
    CONF_PREDICTIVE_CHARGING_MODE,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PD_PROFILE_CUSTOM,
    PD_TUNING_PROFILES,
    PD_TUNING_PROFILE_OPTIONS,
    effective_battery_power_limits,
    normalize_battery_phase,
    pd_profile_from_params,
)
from .control import observed_priority
from .drivers.registry import DEFAULT_BRAND
from .drivers.base import (
    KEY_FORCE_MODE,
    NativeOperatingMode,
    has_observed_and_commanded,
    is_observed,
    is_read_only,
    supports_nom_mode,
)
from .infra.coordinator import MarstekVenusDataUpdateCoordinator
from .infra.entity_naming import english_entity_id, system_entity_id, SYSTEM_UNIQUE_ID_PREFIX
from .infra.manual_control import assert_manual_control

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the select platform."""
    from .chargers.entities import charger_entities

    async_add_entities(charger_entities(hass, entry, "select"))
    coordinators: list[MarstekVenusDataUpdateCoordinator] = hass.data[DOMAIN][entry.entry_id]["coordinators"]
    entities = []

    # Add Modbus register selects (per battery)
    for coordinator in coordinators:
        # A read-only battery gets no control at all, its driver's own included.
        if is_read_only(coordinator):
            continue
        for definition in coordinator.select_definitions:
            entities.append(MarstekVenusSelect(coordinator, definition))

        controller = hass.data[DOMAIN][entry.entry_id].get("controller")
        if supports_nom_mode(coordinator) and controller is not None:
            entities.append(
                BatteryAutonomousModeSelect(coordinator, controller._autonomous_mode_mgr)
            )

        # A battery that takes no power command is never allocated to, so the
        # phase limiter has nothing to limit on it and there is no set-point for
        # a software force mode to shape.
        if is_observed(coordinator):
            continue

        # Physical phase is metadata for the safety limiter, not a battery
        # register. It remains available as a live selector whenever the global
        # protection switch is on.
        entities.append(BatteryPhaseSelect(hass, entry, coordinator))
        # Drivers without a force_mode register (Zendure) get a software force
        # mode; the controller applies it via apply_setpoint while global manual
        # mode or this battery's individual manual ownership is active.
        if coordinator.needs_software_manual_control:
            entities.append(ManualForceModeSelect(coordinator))

    # Add weekly full charge day select (system-level, always present: the enable
    # switch is always available, so the day must be pickable before enabling —
    # toggling the switch does not reload platforms).
    entities.append(WeeklyFullChargeDaySelect(hass, entry))

    # Add PD tuning profile select (system-level, always available)
    entities.append(PdTuningProfileSelect(hass, entry))

    # Which battery leads, on either side. Only meaningful with more than one,
    # and the battery count is structural: changing it reloads the entry.
    if len(entry.data.get("batteries", [])) > 1:
        entities.append(PrimaryBatterySelect(hass, entry))
        entities.append(DischargeLastBatterySelect(hass, entry))
        entities.append(ChargePrioritySelect(hass, entry))
    # Who charges first only has two sides with a battery on each of them.
    if has_observed_and_commanded(coordinators):
        entities.append(ObservedChargePrioritySelect(hass, entry))

    # High-price sale (#270): one ladder over both triggers. Dynamic pricing
    # only, like the other price-aware export toggles (see switch.py).
    controller = hass.data[DOMAIN][entry.entry_id].get("controller")
    if (
        controller
        and entry.data.get(CONF_PREDICTIVE_CHARGING_MODE) == PREDICTIVE_MODE_DYNAMIC_PRICING
        and CONF_HIGH_PRICE_DISCHARGE_ENABLED in entry.data
    ):
        entities.append(HighPriceSaleSelect(hass, entry, controller))

    # Without batteries only what talks about the grid, the house, the sun,
    # the prices, the phases or the car (no_battery.py).
    async_add_entities(entities_for(entry.data, entities))


class BatteryPhaseSelect(CoordinatorEntity, SelectEntity):
    """Live physical-phase assignment for one battery."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        coordinator: MarstekVenusDataUpdateCoordinator,
    ) -> None:
        """Initialize the phase selector."""
        super().__init__(coordinator)
        self.hass = hass
        self.entry = entry

        self._attr_has_entity_name = True
        self._attr_translation_key = "battery_phase"
        self._attr_unique_id = f"{coordinator.device_key}_battery_phase"
        self.entity_id = english_entity_id("select", coordinator.name, "battery_phase")
        self._attr_options = list(PHASE_ASSIGNMENT_VALUES)
        self._attr_icon = "mdi:transmission-tower"
        self._attr_should_poll = False

    @property
    def current_option(self) -> str:
        """Return the normalized live phase assignment."""
        return normalize_battery_phase(
            getattr(self.coordinator, "phase", PHASE_UNASSIGNED)
        )

    @property
    def available(self) -> bool:
        """Expose the selector only while three-phase protection is active."""
        coordinator_available = getattr(self.coordinator, "available", None)
        if coordinator_available is None:
            is_available = getattr(self.coordinator, "is_available", None)
            coordinator_available = (
                is_available() if callable(is_available) else True
            )
        return bool(
            coordinator_available
            and self.entry.data.get(
                CONF_THREE_PHASE_ENABLED, DEFAULT_THREE_PHASE_ENABLED
            )
        )

    async def async_select_option(self, option: str) -> None:
        """Update the phase metadata and persist it for the next restart."""
        if option not in self._attr_options:
            raise ValueError(f"Invalid battery phase: {option}")
        phase = normalize_battery_phase(option)
        self.coordinator.phase = phase
        self.coordinator.persist_battery_config(CONF_BATTERY_PHASE, phase)
        _LOGGER.info("%s: battery phase set to %s", self.coordinator.name, phase)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Refresh availability when the global protection switch changes."""
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Re-render the selector after a config-entry update."""
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information for the battery."""
        return self.coordinator.battery_device_info


class BatteryAutonomousModeSelect(CoordinatorEntity, SelectEntity):
    """Native mode of a battery that regulates on its own.

    Shows what the user asked for. What the battery does and why NOM is held off
    are in the attributes.
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator, manager) -> None:
        """Initialize the operating mode selector."""
        super().__init__(coordinator)
        self._manager = manager

        self._attr_has_entity_name = True
        self._attr_translation_key = "autonomous_operating_mode"
        self._attr_unique_id = f"{coordinator.device_key}_autonomous_operating_mode"
        self.entity_id = english_entity_id(
            "select", coordinator.name, "autonomous_operating_mode"
        )
        self._attr_options = [mode.value for mode in NativeOperatingMode]
        self._attr_icon = "mdi:home-lightning-bolt-outline"
        self._attr_should_poll = False

    @property
    def current_option(self) -> str:
        """Return the mode the user asked for."""
        return self._manager.requested(self.coordinator).value

    @property
    def extra_state_attributes(self) -> dict:
        """Return the effective mode and what is holding NOM off."""
        return self._manager.snapshot(self.coordinator)

    async def async_select_option(self, option: str) -> None:
        """Store the choice and let the manager act on it."""
        await self._manager.async_set_requested_mode(self.coordinator, option)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information for the battery."""
        return self.coordinator.battery_device_info


class MarstekVenusSelect(CoordinatorEntity, SelectEntity):
    """Representation of a Marstek Venus select."""

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the select."""
        super().__init__(coordinator)
        self.definition = definition
        
        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("select", coordinator.name, definition["key"])
        self._attr_options = list(definition["options"].keys())
        self._attr_entity_registry_enabled_default = definition.get("enabled_by_default", True)
        self._attr_should_poll = False
        self._options_map = definition["options"]

    @property
    def current_option(self):
        """Return the current option."""
        if self.definition.get("use_shadow_state"):
            shadow = self.coordinator.get_shadow_select(self.definition["key"])
            if shadow is not None:
                for option, val in self._options_map.items():
                    if val == shadow:
                        return option
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get(self.definition["key"])
        for option, val in self._options_map.items():
            if val == value:
                return option
        return None

    async def async_select_option(self, option: str) -> None:
        """Select an option.

        Force Mode is re-asserted by the control loop every cycle, so writing it
        while the controller owns the battery is refused rather than silently
        reverted (see infra.manual_control).
        """
        assert_manual_control(self.hass, self.coordinator, self.definition["key"])
        value = self._options_map[option]
        await self.coordinator.write_control(self.definition["key"], value, do_refresh=True)
        if self.definition["key"] == KEY_FORCE_MODE:
            # Remember the intent: some v3 firmwares drop forced mode during a
            # Modbus stall and the manual loop re-asserts it (issue #477).
            self.coordinator.manual_force_mode = option
            self.coordinator.persist_battery_config("manual_force_mode", option)
        if self.definition.get("use_shadow_state"):
            self.coordinator.set_shadow_select(self.definition["key"], value)

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


WEEKDAY_OPTIONS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# Map full names to internal short codes used in config_entry.data and WEEKDAY_MAP
WEEKDAY_TO_CODE = {
    "monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu",
    "friday": "fri", "saturday": "sat", "sunday": "sun",
}
CODE_TO_WEEKDAY = {v: k for k, v in WEEKDAY_TO_CODE.items()}


class WeeklyFullChargeDaySelect(SelectEntity):
    """Select entity to choose the day for weekly full charge."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the weekly full charge day select."""
        self.hass = hass
        self.entry = entry

        self._attr_has_entity_name = True
        self._attr_translation_key = "weekly_full_charge_day"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}weekly_full_charge_day"
        self.entity_id = system_entity_id("select", "weekly_full_charge_day")
        self._attr_icon = "mdi:calendar-week"
        self._attr_options = WEEKDAY_OPTIONS
        self._attr_should_poll = False

    @property
    def current_option(self) -> str:
        """Return the currently selected day as full name."""
        code = self.entry.data.get(CONF_WEEKLY_FULL_CHARGE_DAY, "sun")
        return CODE_TO_WEEKDAY.get(code, "sunday")

    async def async_select_option(self, option: str) -> None:
        """Update the selected day in config_entry.data."""
        code = WEEKDAY_TO_CODE.get(option, option)
        new_data = dict(self.entry.data)
        new_data[CONF_WEEKLY_FULL_CHARGE_DAY] = code
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        _LOGGER.info("Weekly full charge day updated to %s (%s)", option, code)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


def battery_priority_applies(data) -> bool:
    """Whether the panel's battery priority card concerns this installation.

    It does when the batteries differ in brand, model or power, and when one of
    its settings is already away from its default. Identical batteries left on
    automatic need none of it, so every entity of the card says it does not
    apply and the panel draws no card.
    """
    batteries = data.get("batteries", [])
    # shortcut: brands that keep their model under a key of their own are told
    # apart by power only; add a per-driver kind if two such models ever share it.
    kinds = {
        (
            battery.get("brand") or DEFAULT_BRAND,
            battery.get(CONF_BATTERY_VERSION),
            *effective_battery_power_limits(battery),
        )
        for battery in batteries
    }
    names = {battery.get("name") for battery in batteries} - {None, ""}
    return (
        len(kinds) > 1
        or data.get(CONF_PRIMARY_BATTERY) in names
        or data.get(CONF_DISCHARGE_LAST_BATTERY) in names
        or data.get(CONF_CHARGE_PRIORITY) in names
        or bool(data.get(CONF_PRIMARY_FEEDFORWARD_ENABLED))
    )


class _BatteryNameSelect(SelectEntity):
    """Base for a system-level select whose options are the battery names.

    ``automatic`` is a state rather than a battery, so it carries a translation;
    the names do not.
    """

    _AUTOMATIC = "automatic"
    _conf_key: str = ""
    _default: str = ""
    # ``applies`` follows the other settings of the card, which reload nothing.
    _attr_should_poll = True

    @property
    def extra_state_attributes(self) -> dict:
        """Whether the panel shows this row."""
        return {"applies": battery_priority_applies(self.entry.data)}

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the select."""
        self.hass = hass
        self.entry = entry

        self._attr_has_entity_name = True
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{self._attr_translation_key}"
        self.entity_id = system_entity_id("select", self._attr_translation_key)

    @property
    def options(self) -> list[str]:
        """Automatic, plus every configured battery by name."""
        names = [
            battery.get("name", "")
            for battery in self.entry.data.get("batteries", [])
            if battery.get("name")
        ]
        return [self._AUTOMATIC, *names]

    @property
    def current_option(self) -> str:
        """Return the nominated battery, or automatic when none is set."""
        name = self.entry.data.get(self._conf_key, self._default)
        return name if name in self.options else self._AUTOMATIC

    @property
    def _controller(self):
        """The running controller, or None before setup has finished."""
        return self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id, {}).get("controller")

    async def async_select_option(self, option: str) -> None:
        """Persist the choice and hand it to the running controller."""
        name = "" if option == self._AUTOMATIC else option
        new_data = dict(self.entry.data)
        new_data[self._conf_key] = name
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)

        # The controller reads this every cycle; setting it here means the choice
        # takes effect now rather than at the next reload. The config key doubles
        # as the controller attribute name for both of these.
        controller = self._controller
        if controller is not None:
            setattr(controller, self._conf_key, name)
        _LOGGER.info("%s set to %s", self._conf_key, name or "automatic")
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


class PrimaryBatterySelect(_BatteryNameSelect):
    """Which battery serves the house first.

    Discharge normally goes to the fullest battery. Nominating a primary puts
    that one ahead of the ladder, and it is the battery the feedforward
    addresses when that switch is on.
    """

    _conf_key = CONF_PRIMARY_BATTERY
    _default = DEFAULT_PRIMARY_BATTERY
    _attr_translation_key = "primary_battery"
    _attr_icon = "mdi:numeric-1-box-outline"


class DischargeLastBatterySelect(_BatteryNameSelect):
    """Which battery discharges after all the others, such as a backup one.

    An order, not a reserve: it joins once the demand passes 95 % of what the
    others can give, not at the efficiency crossover. Named primary too, the
    primary wins.
    """

    _conf_key = CONF_DISCHARGE_LAST_BATTERY
    _default = DEFAULT_DISCHARGE_LAST_BATTERY
    _attr_translation_key = "discharge_last_battery"
    _attr_icon = "mdi:battery-lock"


class ChargePrioritySelect(_BatteryNameSelect):
    """Which battery is filled first.

    Left automatic, the order follows the day: with sun enough for everything the
    battery needing the most hours goes first, and on a thin day the one that
    loses the least to conversion.
    """

    # #990: the live order and its hours change through the day.
    _unrecorded_attributes = frozenset({"order", "hours_to_full"})

    _conf_key = CONF_CHARGE_PRIORITY
    _default = DEFAULT_CHARGE_PRIORITY
    _attr_translation_key = "charge_priority"
    _attr_icon = "mdi:battery-arrow-up"
    # The order and the hours-to-full it reports are recomputed every cycle;
    # unpolled they would freeze at the moment the selection last changed.
    _attr_should_poll = True

    @property
    def extra_state_attributes(self) -> dict:
        """Show the order in force and what decided it."""
        from .control.charge_order import charge_order, scarce_solar_day, time_to_full_h

        controller = self._controller
        if controller is None:
            return super().extra_state_attributes
        batteries = list(getattr(controller, "coordinators", []))
        return {
            **super().extra_state_attributes,
            "order": [c.name for c in charge_order(controller, batteries)],
            "hours_to_full": {
                c.name: round(time_to_full_h(controller, c), 1) for c in batteries
            },
            "thin_solar_day": scarce_solar_day(controller),
        }


class ObservedChargePrioritySelect(SelectEntity):
    """Who charges first: the batteries that take no setpoint, or the fleet.

    See control/observed_priority.py.
    """

    # The offer moves every few seconds.
    _unrecorded_attributes = frozenset({"offer_w"})

    _attr_has_entity_name = True
    _attr_translation_key = "observed_charge_priority"
    _attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}observed_charge_priority"
    _attr_icon = "mdi:battery-sync-outline"
    _attr_options = list(observed_priority.MODES)
    # The attributes follow the control cycle, not the selection.
    _attr_should_poll = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the select."""
        self.hass = hass
        self.entry = entry
        self.entity_id = system_entity_id("select", "observed_charge_priority")

    @property
    def _controller(self):
        """The running controller, or None before setup has finished."""
        return self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id, {}).get("controller")

    @property
    def current_option(self) -> str:
        """Return the stored mode."""
        mode = self.entry.data.get(CONF_OBSERVED_CHARGE_PRIORITY)
        return mode if mode in self._attr_options else DEFAULT_OBSERVED_CHARGE_PRIORITY

    async def async_select_option(self, option: str) -> None:
        """Persist the choice and hand it to the running controller."""
        new_data = dict(self.entry.data)
        new_data[CONF_OBSERVED_CHARGE_PRIORITY] = option
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        controller = self._controller
        if controller is not None:
            controller.observed_charge_priority = option
        _LOGGER.info("Charge priority with observed batteries set to %s", option)
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict:
        """Who leads now and the offer on the meter, to see the rule at work."""
        state = getattr(self._controller, "_observed_priority_state", None)
        if state is None:
            return {}
        return {"leading": state.leader, "offer_w": round(state.shift_w)}

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


class PdTuningProfileSelect(SelectEntity):
    """One-click PD tuning presets (system-level).

    Selecting a preset writes its PD gain parameters (Kp, Kd, max power change)
    into config_entry.data; the integration's existing config-entry update listener
    then hot-reloads them. Deadband is intentionally left to the user. The "custom"
    option leaves the sliders for manual fine-tuning. The displayed option is derived
    from the live parameters, so moving a profiled slider by hand falls back to
    "custom" automatically.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the PD tuning profile select."""
        self.hass = hass
        self.entry = entry

        self._attr_has_entity_name = True
        self._attr_translation_key = "pd_tuning_profile"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}pd_tuning_profile"
        self.entity_id = system_entity_id("select", "pd_tuning_profile")
        self._attr_icon = "mdi:tune-variant"
        self._attr_options = list(PD_TUNING_PROFILE_OPTIONS)
        self._attr_should_poll = False

    @property
    def current_option(self) -> str:
        """Return the active profile.

        An explicit "custom" selection sticks; otherwise the option is detected
        from the live parameters so a manual slider change reflects as "custom".
        """
        if self.entry.data.get(CONF_PD_TUNING_PROFILE) == PD_PROFILE_CUSTOM:
            return PD_PROFILE_CUSTOM
        return pd_profile_from_params(self.entry.data)

    async def async_select_option(self, option: str) -> None:
        """Apply a profile (writes its gain params) or switch to manual mode."""
        new_data = dict(self.entry.data)
        new_data[CONF_PD_TUNING_PROFILE] = option
        if option != PD_PROFILE_CUSTOM:
            new_data.update(PD_TUNING_PROFILES[option])
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        # The entry's update listener hot-reloads the controller's PD params.
        _LOGGER.info("PD tuning profile set to %s", option)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Refresh displayed option whenever the config entry changes.

        Manual PD slider moves update config_entry.data via the number entities;
        this keeps the profile select in sync (falling back to "custom").
        """
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Re-render the current option after a config entry update."""
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


# Software force mode: same option strings as the Marstek force_mode register
# select so the existing translations / dashboard label apply unchanged.
MANUAL_FORCE_MODE_OPTIONS = ["None", "Charge", "Discharge"]


class ManualForceModeSelect(CoordinatorEntity, SelectEntity):
    """Software force mode for drivers without a force_mode register.

    Stores the choice on the coordinator; while the global Manual Mode switch or
    this battery's individual manual switch is on, the controller drives the
    battery to the matching charge/discharge setpoint via apply_setpoint (see
    _apply_software_manual_setpoints). "None" leaves the battery idle.
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator) -> None:
        """Initialize the software force-mode select."""
        super().__init__(coordinator)
        self._attr_has_entity_name = True
        self._attr_translation_key = "force_mode"
        self._attr_unique_id = f"{coordinator.device_key}_force_mode"
        self.entity_id = english_entity_id("select", coordinator.name, "force_mode")
        self._attr_options = MANUAL_FORCE_MODE_OPTIONS
        self._attr_icon = "mdi:gesture-tap-button"
        self._attr_should_poll = False

    @property
    def current_option(self) -> str:
        """Return the live force mode derived from the commanded power, mirroring
        the Marstek force_mode register (which the controller overwrites)."""
        if self.coordinator.commanded_charge_power > 0:
            return "Charge"
        if self.coordinator.commanded_discharge_power > 0:
            return "Discharge"
        # A user may choose the direction before entering a non-zero power. Keep
        # that intent visible instead of immediately snapping back to None.
        stored = self.coordinator.manual_force_mode
        return stored if stored in MANUAL_FORCE_MODE_OPTIONS else "None"

    async def async_select_option(self, option: str) -> None:
        """Store the manual force mode and reflect it now.

        The optimistic commanded update (using the stored manual power for the
        chosen direction) keeps the select on the picked option until the next
        control cycle re-asserts it, instead of snapping back.
        """
        self.coordinator.manual_force_mode = option
        if option == "Charge":
            self.coordinator.commanded_charge_power = self.coordinator.manual_set_charge_power
            self.coordinator.commanded_discharge_power = 0
        elif option == "Discharge":
            self.coordinator.commanded_charge_power = 0
            self.coordinator.commanded_discharge_power = self.coordinator.manual_set_discharge_power
        else:
            # Stop the active manual command once. The controller deliberately
            # does not reassert 0 W on later idle cycles, so Anker users can then
            # select another Solix operating mode without Omnibattery reverting it.
            await self.coordinator.apply_power(0, read_back=False)
            await self.coordinator.async_request_refresh()
            self.coordinator.commanded_charge_power = 0
            self.coordinator.commanded_discharge_power = 0
        self.coordinator.persist_battery_config("manual_force_mode", option)
        _LOGGER.info("%s: manual_force_mode → %s", self.coordinator.name, option)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


HIGH_PRICE_SALE_OFF = "off"
HIGH_PRICE_SALE_SURPLUS = "surplus"
HIGH_PRICE_SALE_SURPLUS_ARBITRAGE = "surplus_arbitrage"
# option -> (trigger 1 surplus export, trigger 2 buy-back arbitrage)
HIGH_PRICE_SALE_TRIGGERS = {
    HIGH_PRICE_SALE_OFF: (False, False),
    HIGH_PRICE_SALE_SURPLUS: (True, False),
    HIGH_PRICE_SALE_SURPLUS_ARBITRAGE: (True, True),
}


class HighPriceSaleSelect(SelectEntity):
    """Risk ladder for selling stored energy into high export prices (#270).

    Trigger 1 sells only surplus that tomorrow's solar refills; trigger 2 also
    sells energy the home needs later and buys it back. Arbitrage without the
    surplus sale is not offered: that surplus has no better use.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, controller) -> None:
        """Initialize the high-price sale select."""
        self.hass = hass
        self.entry = entry
        self.controller = controller

        self._attr_has_entity_name = True
        self._attr_translation_key = "high_price_sale"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}high_price_sale"
        self.entity_id = system_entity_id("select", "high_price_sale")
        self._attr_icon = "mdi:transmission-tower-export"
        self._attr_options = list(HIGH_PRICE_SALE_TRIGGERS)
        self._attr_should_poll = False

    @property
    def current_option(self) -> str:
        """Return the option matching the controller's trigger flags."""
        if self.controller.high_price_discharge_enabled:
            return HIGH_PRICE_SALE_SURPLUS_ARBITRAGE
        if self.controller.high_price_surplus_export_enabled:
            return HIGH_PRICE_SALE_SURPLUS
        return HIGH_PRICE_SALE_OFF

    async def async_select_option(self, option: str) -> None:
        """Store both trigger flags for the chosen option."""
        # ponytail: no explicit override removal on the way down.
        # refresh_override() runs every control cycle and releases on a failed
        # scope gate, so the export stops on the next cycle.
        surplus, arbitrage = HIGH_PRICE_SALE_TRIGGERS[option]
        self.controller.high_price_surplus_export_enabled = surplus
        self.controller.high_price_discharge_enabled = arbitrage
        new_data = dict(self.entry.data)
        new_data[CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED] = surplus
        new_data[CONF_HIGH_PRICE_DISCHARGE_ENABLED] = arbitrage
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        _LOGGER.info("High-price sale set to %s", option)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }
