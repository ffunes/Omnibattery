"""Number platform for the Omnibattery integration."""
from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .pricing.calculations import solar_forecast_shortfalls
from .no_battery import entities_for
from .const import (
    CONFIG_NUMBER_DEFINITIONS,
    DYNAMIC_BOUNDS_SYSTEM_POWER,
    DYNAMIC_BOUNDS_SYSTEM_POWER_CAP,
    DYNAMIC_BOUNDS_FLEET_MIN_SOC,
    FLEET_MIN_SOC_MARGIN_PCT,
    CONF_ENABLE_SYSTEM_POWER_LIMITS,
    CONF_MAX_PRICE_THRESHOLD,
    CONF_DISCHARGE_PRICE_THRESHOLD,
    CONF_MAX_PRICE_THRESHOLD_ENABLED,
    CONF_DISCHARGE_PRICE_THRESHOLD_ENABLED,
    effective_price_threshold,
    CONF_MIN_ARBITRAGE_MARGIN,
    CONF_PREDICTIVE_SAFETY_MARGIN_PCT,
    CONF_ROUND_TRIP_EFFICIENCY,
    DEFAULT_ROUND_TRIP_EFFICIENCY,
    MIN_ROUND_TRIP_EFFICIENCY,
    MAX_ROUND_TRIP_EFFICIENCY,
    CONF_ENABLE_TEMP_CHARGE_LIMIT,
    CONF_TEMP_CHARGE_LIMIT_C,
    DEFAULT_TEMP_CHARGE_LIMIT_C,
    CONF_TEMP_CHARGE_LIMIT_BAND_C,
    DEFAULT_TEMP_CHARGE_LIMIT_BAND_C,
    CONF_TEMP_CHARGE_LIMIT_FLOOR_PCT,
    DEFAULT_TEMP_CHARGE_LIMIT_FLOOR_PCT,
    CONF_PREDICTIVE_CHARGING_MODE,
    CONF_PRICE_INTEGRATION_TYPE,
    CONF_NL_ENERGY_TAX_PER_KWH,
    PRICE_INTEGRATION_ZONNEPLAN,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PRICE_INTEGRATION_CKW,
    CONF_NEGATIVE_INJECTION_THRESHOLD,
    CONF_PREDISCHARGE_RESERVE_SOC,
    DEFAULT_NEGATIVE_INJECTION_THRESHOLD,
    DEFAULT_PREDISCHARGE_RESERVE_SOC,
    CONF_SURPLUS_PRICE_HOLD_ENABLED,
    MIN_CHARGE_HYSTERESIS_PERCENT,
    MAX_CHARGE_HYSTERESIS_PERCENT,
    DOMAIN,
    CONF_MAX_CONTRACTED_POWER,
    effective_system_power,
    total_battery_power,
)
from .drivers.base import (
    KEY_CHARGING_CUTOFF_CAPACITY,
    KEY_DISCHARGING_CUTOFF_CAPACITY,
    KEY_MAX_CHARGE_POWER,
    KEY_MAX_DISCHARGE_POWER,
    KEY_SET_CHARGE_POWER,
    KEY_SET_DISCHARGE_POWER,
    can_take_setpoint,
    canonical_key,
    is_read_only,
    is_observed,
)
from .control.pack_soc import effective_min_soc
from .energy import effective_round_trip_efficiency
from .infra.coordinator import MarstekVenusDataUpdateCoordinator
from .infra.manual_control import assert_manual_control
from .infra.entity_naming import (
    english_entity_id,
    excluded_device_name,
    system_entity_id,
    SYSTEM_UNIQUE_ID_PREFIX,
)

_LOGGER = logging.getLogger(__name__)

# Lowest max-power limit the options flow accepts (config_flow battery_limits).
_SOFTWARE_POWER_CAP_MIN_W = 100


def _effective_setpoint_max(
    coordinator: MarstekVenusDataUpdateCoordinator,
    kind: str,
    hardware_max: int,
) -> int:
    """Return the current per-direction ceiling for a manual setpoint."""
    try:
        configured_max = int(
            getattr(
                coordinator,
                f"effective_max_{kind}_power",
                getattr(coordinator, f"max_{kind}_power"),
            )
        )
    except (AttributeError, TypeError, ValueError):
        configured_max = int(hardware_max)
    return max(0, min(int(hardware_max), configured_max))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the number platform."""
    from .chargers.entities import charger_entities

    async_add_entities(charger_entities(hass, entry, "number"))
    coordinators: list[MarstekVenusDataUpdateCoordinator] = hass.data[DOMAIN][entry.entry_id]["coordinators"]
    entities = []

    # Add Modbus register numbers (per battery)
    for coordinator in coordinators:
        # A read-only battery gets no control at all, its driver's own included.
        if is_read_only(coordinator):
            continue
        for definition in coordinator.number_definitions:
            entities.append(MarstekVenusNumber(coordinator, definition))

        # A battery that takes no power command gets none of the controls below.
        # Every one of them exists to shape a set-point this integration will
        # never send: software SOC limits the PD loop would enforce, manual power
        # targets, soft power ceilings. Creating them would offer the user knobs
        # that quietly do nothing. Its own driver-declared numbers (the optional
        # target SOC) are added by the loop above and are unaffected.
        if is_observed(coordinator):
            continue

        # For batteries without hardware SOC cutoff registers (v3/vA/vD), expose
        # software-enforced max/min SOC as live-editable entities. The PD controller
        # already enforces these in software; previously they were only changeable
        # through the options flow.
        #
        # A driver may still back one of the two with a device setting (Indevolt:
        # its reserve is the min SOC, there is no max-SOC setting). Its register
        # number then owns that limit, with the same unique ID, so the software
        # twin is skipped.
        if not coordinator.capabilities.hardware_soc_cutoff:
            register_keys = {d["key"] for d in coordinator.number_definitions}
            if KEY_CHARGING_CUTOFF_CAPACITY not in register_keys:
                entities.append(SoftSocLimitNumber(coordinator, "max"))
            if KEY_DISCHARGING_CUTOFF_CAPACITY not in register_keys:
                entities.append(SoftSocLimitNumber(coordinator, "min"))

        if coordinator.enable_charge_hysteresis:
            entities.append(ChargeHysteresisNumber(coordinator))

        # Drivers without force_mode/set_*_power registers (Zendure) get
        # software manual-power setpoints; the controller applies them via
        # apply_setpoint while global manual mode or individual battery manual
        # ownership is active.
        if coordinator.needs_software_manual_control:
            entities.append(ManualSetPowerNumber(coordinator, "charge"))
            entities.append(ManualSetPowerNumber(coordinator, "discharge"))

        # Drivers whose max_charge_power is not a writable register (Zendure
        # chargeMaxLimit telemetry, Anker 10036 read-only sensor) get a software
        # charge-power ceiling under the device/hardware cap.
        if coordinator.needs_software_max_charge:
            entities.append(SoftMaxChargeNumber(coordinator))
        if coordinator.needs_software_max_discharge:
            entities.append(SoftMaxDischargeNumber(coordinator))

    # Add config numbers (system-level, PD parameters). Conditional entities are
    # gated on their feature key being present (enabled OR disabled) — the panel
    # hides disabled features' sliders, and toggling a feature switch doesn't
    # reload platforms, so the entities must exist either way. System power
    # limits predate their enable key, so presence is not required for them.
    # Features whose keys are backfilled on every entry but which only run under
    # dynamic pricing; their sliders would otherwise render on time-slot installs.
    dynamic_pricing_only = {
        CONF_SURPLUS_PRICE_HOLD_ENABLED,
    }
    is_dynamic_pricing = (
        entry.data.get(CONF_PREDICTIVE_CHARGING_MODE) == PREDICTIVE_MODE_DYNAMIC_PRICING
    )
    for definition in CONFIG_NUMBER_DEFINITIONS:
        condition = definition.get("condition")
        if (
            condition
            and condition not in entry.data
            and condition != CONF_ENABLE_SYSTEM_POWER_LIMITS
        ):
            continue
        if condition in dynamic_pricing_only and not is_dynamic_pricing:
            continue
        if definition["key"] == CONF_NL_ENERGY_TAX_PER_KWH and not _wants_nl_energy_tax(
            hass, entry
        ):
            continue
        entities.append(ConfigNumberEntity(hass, entry, definition))

    # Dynamic-pricing charge ceiling / discharge floor as live entities (#408),
    # so automations can rewrite them. Scoped to dynamic-pricing mode (the
    # discharge floor only applies there).
    if (
        entry.data.get("enable_predictive_charging")
        and entry.data.get(CONF_PREDICTIVE_CHARGING_MODE) == PREDICTIVE_MODE_DYNAMIC_PRICING
    ):
        entities.append(PriceThresholdNumber(hass, entry, "charge"))
        entities.append(PriceThresholdNumber(hass, entry, "discharge"))
        entities.append(ArbitrageNumber(hass, entry, "margin"))
        entities.append(ArbitrageNumber(hass, entry, "efficiency"))
        entities.append(SmartPredischargeNumber(hass, entry, "threshold"))
        entities.append(SmartPredischargeNumber(hass, entry, "reserve"))

    # Temperature charge limit sliders (system-level, when the feature is configured)
    if CONF_ENABLE_TEMP_CHARGE_LIMIT in entry.data:
        for kind in ("limit", "band", "floor"):
            entities.append(TempChargeLimitNumber(hass, entry, kind))

    # Per-excluded-device "exclusion %" sliders (runtime adjustable). EV
    # no-telemetry devices have no numeric power sensor, so the slider would do
    # nothing for them — skip those.
    for index, device in enumerate(entry.data.get("excluded_devices", [])):
        if device.get("ev_charger_no_telemetry", False):
            continue
        entities.append(ExcludedDeviceExclusionPctNumber(hass, entry, index))

    # Without batteries only what talks about the grid, the house, the sun,
    # the prices, the phases or the car (no_battery.py).
    async_add_entities(entities_for(entry.data, entities))


def _wants_nl_energy_tax(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """The Dutch energy tax slider: Dutch installations whose price has no tax split.

    Zonneplan's forecast carries the tax per slot, so it needs no slider. A
    value set before stays editable wherever it is.
    """
    if entry.data.get(CONF_NL_ENERGY_TAX_PER_KWH):
        return True
    if entry.data.get(CONF_PRICE_INTEGRATION_TYPE) == PRICE_INTEGRATION_ZONNEPLAN:
        return False
    return getattr(getattr(hass, "config", None), "country", None) == "NL"


class MarstekVenusNumber(CoordinatorEntity, NumberEntity):
    """Representation of a Marstek Venus number."""

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator)
        self.definition = definition
        
        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("number", coordinator.name, definition["key"])
        self._attr_icon = definition.get("icon")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_native_min_value = definition["min"]
        self._attr_native_max_value = definition["max"]
        self._attr_native_step = definition["step"]
        self._attr_entity_registry_enabled_default = definition.get("enabled_by_default", True)
        self._attr_should_poll = False
        self._scale = definition.get("scale", 1.0)  # Scale factor for register conversion

    @property
    def native_max_value(self):
        """Expose the configured max power as the setpoint slider ceiling."""
        key = self.definition["key"]
        if key == KEY_SET_CHARGE_POWER:
            return _effective_setpoint_max(
                self.coordinator, "charge", self.definition["max"]
            )
        if key == KEY_SET_DISCHARGE_POWER:
            return _effective_setpoint_max(
                self.coordinator, "discharge", self.definition["max"]
            )
        return self.definition["max"]

    @property
    def native_min_value(self):
        """Return the slider floor.

        On Venus E v2/v3 the max-power registers only hold the 800/2500 W
        hardware selector (their definition min is 800). The user limit is
        enforced in software, so the slider allows the same 100 W floor as
        the options flow (#815). The driver still writes 800 W on the wire.
        """
        if self.definition["key"] in (
            KEY_MAX_CHARGE_POWER,
            KEY_MAX_DISCHARGE_POWER,
        ) and getattr(self.coordinator, "needs_software_power_cap", False):
            return _SOFTWARE_POWER_CAP_MIN_W
        return self.definition["min"]

    @property
    def native_value(self):
        """Return the configured value represented by the number entity.

        Venus E v2/v3 report the hardware selector (800/2500 W) through the
        same register that backs these entities. That register is not the
        user's software cap, so expose the persisted/user value there instead
        of making the slider jump to the hardware ceiling after polling.
        """
        key = self.definition["key"]
        if getattr(self.coordinator, "needs_software_power_cap", False):
            if key == KEY_MAX_CHARGE_POWER:
                return float(
                    getattr(
                        self.coordinator,
                        "configured_max_charge_power",
                        self.coordinator.user_max_charge_power,
                    )
                )
            if key == KEY_MAX_DISCHARGE_POWER:
                return float(
                    getattr(
                        self.coordinator,
                        "configured_max_discharge_power",
                        self.coordinator.user_max_discharge_power,
                    )
                )
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get(key)
        if value is None:
            return None
        if key == KEY_SET_CHARGE_POWER:
            return min(float(value), float(self.native_max_value))
        if key == KEY_SET_DISCHARGE_POWER:
            return min(float(value), float(self.native_max_value))
        return value

    async def async_set_native_value(self, value: float) -> None:
        """Set the value of the number."""
        from logging import getLogger
        _LOGGER = getLogger(__name__)
        
        key = self.definition["key"]
        # The setpoint registers are re-asserted by the control loop every
        # cycle; refuse the write instead of reverting it silently.
        assert_manual_control(self.hass, self.coordinator, key)
        if key == KEY_SET_CHARGE_POWER:
            value = max(0.0, min(float(value), float(self.native_max_value)))
        elif key == KEY_SET_DISCHARGE_POWER:
            value = max(0.0, min(float(value), float(self.native_max_value)))

        # Convert value using scale factor if needed
        # For example: 95% with scale=0.1 -> write 950 to register
        register_value = int(value / self._scale)
        
        # Log the conversion for debugging
        if self._scale != 1.0:
            _LOGGER.info("Converting %s: %.1f%s -> register value %d (scale=%.1f)",
                        self.definition['name'], value, self._attr_native_unit_of_measurement or '', 
                        register_value, self._scale)

        # Venus E v2/v3 use the configured max-power number as the software cap
        # while the polling path also sees the device's hardware cap. Keep the
        # user value current before the write triggers an immediate refresh; the
        # wire value itself remains owned by the driver.
        if key == KEY_MAX_CHARGE_POWER and getattr(
            self.coordinator, "needs_software_power_cap", False
        ):
            self.coordinator.user_max_charge_power = int(value)
            self.coordinator.persist_battery_config(
                "user_max_charge_power", int(value)
            )
        elif key == KEY_MAX_DISCHARGE_POWER and getattr(
            self.coordinator, "needs_software_power_cap", False
        ):
            self.coordinator.user_max_discharge_power = int(value)
            self.coordinator.persist_battery_config(
                "user_max_discharge_power", int(value)
            )

        # Write the converted value via the logical control key
        written = await self.coordinator.write_control(key, register_value, do_refresh=True)
        if key in (KEY_SET_CHARGE_POWER, KEY_SET_DISCHARGE_POWER):
            # Manual intent for the #477 re-assert (see select force_mode).
            setattr(self.coordinator, f"manual_{key}", int(value))
            self.coordinator.persist_battery_config(f"manual_{key}", int(value))

        # Update coordinator attributes immediately for control loop
        # This ensures changes take effect immediately without waiting for scan_interval
        if self.definition['key'] == KEY_CHARGING_CUTOFF_CAPACITY:
            old_max_soc = self.coordinator.max_soc
            self.coordinator.max_soc = value
            self.coordinator.persist_battery_config("max_soc", int(value))

            # RESET HYSTERESIS when max_soc changes
            if self.coordinator.enable_charge_hysteresis:
                # If increasing max_soc and battery is below new limit, clear hysteresis
                current_soc = self.coordinator.data.get("battery_soc", 0) if self.coordinator.data else 0
                if value > old_max_soc and current_soc < value:
                    self.coordinator._hysteresis_active = False
                    _LOGGER.info("%s: Hysteresis reset (max_soc %.1f%% → %.1f%%, SOC=%.1f%%)",
                                self.coordinator.name, old_max_soc, value, current_soc)

            _LOGGER.info("%s: Updated max_soc %.1f%% → %.1f%% (immediate sync)",
                         self.coordinator.name, old_max_soc, value)

        elif self.definition['key'] == KEY_DISCHARGING_CUTOFF_CAPACITY:
            old_min_soc = self.coordinator.min_soc
            self.coordinator.min_soc = value
            self.coordinator.persist_battery_config("min_soc", int(value))
            _LOGGER.info("%s: Updated min_soc %.1f%% → %.1f%% (immediate sync)",
                         self.coordinator.name, old_min_soc, value)

        elif self.definition['key'] == KEY_MAX_CHARGE_POWER:
            old_value = getattr(
                self.coordinator,
                "effective_max_charge_power",
                self.coordinator.max_charge_power,
            )
            old_configured = getattr(self.coordinator, "configured_max_charge_power", None)
            self.coordinator.configured_max_charge_power = int(value)
            self.coordinator.persist_battery_config("max_charge_power", int(value))
            _LOGGER.info("%s: Updated max_charge_power %dW → %dW (immediate sync)",
                         self.coordinator.name, old_value, int(value))
            # The plan sizes its grid-charge slots with this limit, but per-battery
            # limits stay out of predictive_balance_fingerprint (drivers also write
            # them from the device). A user change re-plans here instead (#978).
            if old_configured != int(value):
                entry = getattr(self.coordinator, "_config_entry", None)
                controller = (
                    (self.hass.data.get(DOMAIN) or {})
                    .get(getattr(entry, "entry_id", None), {})
                    .get("controller")
                )
                if controller is not None:
                    controller.invalidate_predictive_plan(
                        f"{self.coordinator.name} max charge power changed"
                    )

        # A driver that publishes the discharge ceiling under another key declares
        # it with ``canonical_key``; keep it on the same coordinator path as the
        # canonical ``max_discharge_power`` key used by the control loop.
        elif canonical_key(self.definition) == KEY_MAX_DISCHARGE_POWER:
            old_value = getattr(
                self.coordinator,
                "effective_max_discharge_power",
                self.coordinator.max_discharge_power,
            )
            self.coordinator.configured_max_discharge_power = int(value)
            self.coordinator.persist_battery_config("max_discharge_power", int(value))
            _LOGGER.info(
                "%s: Updated discharge power limit via %s %dW → %dW (immediate sync)",
                self.coordinator.name,
                self.definition['key'],
                old_value,
                int(value),
            )

        # Show the written value at once. The entity reads coordinator.data,
        # which only catches up when this key's read group is next polled (up
        # to 5s for "medium"), so Home Assistant's own device page snapped the
        # slider back to the old value until then. A refused write keeps the
        # old value, and the next poll corrects either way.
        # Venus E v2/v3 max-power keys hold the 800/2500 W hardware selector in
        # coordinator.data (read as device_max_*); the user value lives in
        # configured_max_* and native_value already shows it.
        software_capped = key in (KEY_MAX_CHARGE_POWER, KEY_MAX_DISCHARGE_POWER) and getattr(
            self.coordinator, "needs_software_power_cap", False
        )
        if written and not software_capped and isinstance(self.coordinator.data, dict):
            self.coordinator.data[key] = value
            self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


def _floor_to_step(value: int, step) -> int:
    """Floor a bound magnitude onto the slider's absolute step grid.

    HA number sliders snap to absolute multiples of ``step``, and the dashboard
    panel floors the element's min the same way (marstek-panel.js ``_sliderMin``).
    Rounding *down* keeps every advertised bound reachable and never advertises
    more power than the user actually configured.
    """
    try:
        s = float(step)
    except (TypeError, ValueError):
        return value
    if s <= 0:
        return value
    return int(value // s * s)


def config_number_bounds(definition: dict, data) -> tuple[float, float]:
    """Return (min, max) for a CONFIG_NUMBER_DEFINITIONS entry.

    Entries without a ``dynamic_bounds`` marker keep their authored min/max.
    The system-power marker derives target-grid bounds from the configured
    per-battery limits, narrowed by the optional system cap; the import side is
    widened to the contracted power when that is set (the house draws from the
    same meter, see below). The system-cap
    marker derives each cap's own maximum from the configured sum for that
    direction:

        max = +sum(max_charge_power)     (positive = import -> battery charges)
        min = -sum(max_discharge_power)  (negative = export -> battery discharges)

    Units: authored min/max are already in *display* units (the charge-delay
    margin is authored in hours with ``scale: 60``), while a dynamic source
    yields *stored* units — so only the dynamic branch divides by ``scale``.

    Each direction independently falls back to its authored bound when its sum
    floors to 0. That keeps the slider non-degenerate (HA needs min < max, and
    the frontend divides by ``max - min``) for a not-yet-configured entry.
    """
    static_min, static_max = definition["min"], definition["max"]
    dynamic_bounds = definition.get("dynamic_bounds")
    if dynamic_bounds == DYNAMIC_BOUNDS_SYSTEM_POWER_CAP:
        charge_w, discharge_w = total_battery_power(data)
        configured_w = (
            charge_w
            if definition.get("power_direction") == "charge"
            else discharge_w
        )
        hi = _floor_to_step(configured_w, definition.get("step", 1))
        return static_min, hi if hi > 0 else static_max

    if dynamic_bounds != DYNAMIC_BOUNDS_SYSTEM_POWER:
        return static_min, static_max

    charge_w, discharge_w = effective_system_power(data)
    # A positive target is grid IMPORT, and the house draws from the same meter:
    # during a grid charge the packs get whatever the house leaves of the target,
    # so a ceiling at the battery sum starves them whenever the house draws
    # (2 x 3000 W packs, a 6000 W target, a car at 2.3 kW plus a washer: 1.8 kW
    # into the packs). The ceiling on the import side is the grid connection,
    # which the user configures as the contracted power; use it when it is set
    # and larger than the battery sum. The per-battery limits still clip what
    # each pack is told, so the packs never exceed their own ceilings, and a
    # target the house no longer needs simply imports less. The export side
    # keeps the battery sum: the house helps there, it never starves a sale.
    try:
        contracted_w = max(0, int(float(data.get(CONF_MAX_CONTRACTED_POWER, 0) or 0)))
    except (TypeError, ValueError):
        contracted_w = 0
    if contracted_w > charge_w:
        charge_w = contracted_w
    step = definition.get("step", 1)
    scale = definition.get("scale", 1) or 1
    hi = _floor_to_step(charge_w, step)
    lo = _floor_to_step(discharge_w, step)
    return (
        -lo / scale if lo > 0 else static_min,
        hi / scale if hi > 0 else static_max,
    )


class ConfigNumberEntity(NumberEntity):
    """Number entity for system-level configuration parameters (PD controller, etc.)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, definition: dict) -> None:
        """Initialize the config number entity."""
        self.hass = hass
        self.entry = entry
        self._definition = definition
        self._key = definition["key"]

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{definition['key']}"
        self.entity_id = system_entity_id("number", definition["key"])
        self._attr_icon = definition.get("icon")
        unit = definition.get("unit")
        if unit == "/kWh":
            # A price difference: in the price source's currency, like the
            # arbitrage margin and the price thresholds.
            is_chf = entry.data.get(CONF_PRICE_INTEGRATION_TYPE) == PRICE_INTEGRATION_CKW
            unit = ("CHF" if is_chf else "€") + unit
        self._attr_native_unit_of_measurement = unit
        # min/max are not set here: they are properties, so entries marked
        # dynamic_bounds can follow config_entry.data without a reload.
        self._attr_native_step = definition["step"]
        self._attr_mode = NumberMode.SLIDER
        self._attr_entity_category = EntityCategory.CONFIG
        # The solar safety margin follows a learned value until one is set
        # (like the efficiency): polled, as that value moves with the days.
        self._follows_learned = definition["key"] == CONF_PREDICTIVE_SAFETY_MARGIN_PCT
        # A fleet-bound level is polled too: a minimum SOC changed on the device
        # reaches the coordinator, not config_entry.data.
        self._fleet_min_bound = (
            definition.get("dynamic_bounds") == DYNAMIC_BOUNDS_FLEET_MIN_SOC
        )
        self._attr_should_poll = self._follows_learned or self._fleet_min_bound
        self._scale = definition.get("scale", 1)

    async def async_added_to_hass(self) -> None:
        """Refresh the slider when config_entry.data changes.

        Selecting a PD tuning profile rewrites Kp/Kd/deadband/max-change in
        config_entry.data; without this the slider would keep showing its old
        value until HA reloads. Mirrors the profile select's own listener.
        """
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Re-render the slider value after a config entry update."""
        self.async_write_ha_state()

    @property
    def native_min_value(self) -> float:
        """Lower bound; dynamic for entries marked ``dynamic_bounds``.

        A plain property rather than ``_attr_native_min_value``: the bound has
        to follow config_entry.data (per-battery limits, system caps), and every
        write path goes through ``async_update_entry`` -> ``_handle_entry_update``
        -> ``async_write_ha_state``, at which point HA recomputes the entity's
        capability attributes. Freezing the value in __init__ would only refresh
        on a full platform reload.
        """
        lo, hi = config_number_bounds(self._definition, self.entry.data)
        if self._fleet_min_bound:
            # The highest minimum a commanded battery is configured to keep
            # (or its hardware holds back), plus the margin; one step under
            # the maximum at most, so the slider keeps a range.
            minimums = [
                effective_min_soc(c)
                for c in getattr(self._controller(), "coordinators", None) or ()
                if can_take_setpoint(c)
            ]
            if minimums:
                lo = min(max(minimums) + FLEET_MIN_SOC_MARGIN_PCT, hi - self._definition["step"])
        return lo

    @property
    def native_max_value(self) -> float:
        """Upper bound; see :meth:`native_min_value`."""
        return config_number_bounds(self._definition, self.entry.data)[1]

    @property
    def native_value(self):
        """Return the current value from config_entry.data, in display units.

        Without a stored safety margin the slider shows what the planner
        uses: the learned one, or the default while there are too few days.
        """
        raw = self.entry.data.get(self._key, self._definition["default"])
        if self._follows_learned and self._key not in self.entry.data:
            raw = getattr(self._controller(), "_predictive_safety_margin_pct", raw)
        return raw / self._scale

    def _controller(self):
        return (
            (getattr(self.hass, "data", None) or {}).get(DOMAIN, {})
            .get(getattr(self.entry, "entry_id", None), {})
            .get("controller")
        )

    @property
    def extra_state_attributes(self) -> dict | None:
        """For the safety margin: whether it follows the learned value."""
        if not self._follows_learned:
            return None
        uses_default = self._key not in self.entry.data
        controller = self._controller()
        source = getattr(controller, "_predictive_safety_margin_source", "default")
        tracker = getattr(controller, "_consumption_tracker", None)
        return {
            "uses_default": uses_default,
            # "measured" tags the panel slider; "default" while there is no history.
            "default_kind": source if uses_default else None,
            # Shown with a fixed value too, to compare before letting go of it.
            "learned_pct": getattr(controller, "_predictive_safety_margin_learned_pct", None),
            "learned_days": len(
                solar_forecast_shortfalls(getattr(tracker, "_solar_forecast_history", None))
            ),
        }

    async def async_set_native_value(self, value: float) -> None:
        """Update the value in config_entry.data and hot-reload controller."""
        new_data = dict(self.entry.data)
        new_data[self._key] = int(value * self._scale) if self._scale != 1 else value
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)

        # Hot-reload PD params in the controller without restarting the integration
        controller = self.hass.data[DOMAIN][self.entry.entry_id].get("controller")
        if controller:
            controller.update_pd_parameters()

        _LOGGER.info("Config parameter %s updated to %s", self._key, value)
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


class ArbitrageNumber(NumberEntity):
    """Minimum arbitrage margin and round-trip efficiency for the charge gate.

    The margin is unset by default, which leaves grid-charge slot selection
    exactly as it was: a static ceiling only. Setting it makes the ceiling move
    with the day's spread, so charging is skipped when the expensive hours are
    not far enough above the cheap ones to repay conversion losses. Setting it
    back to 0 turns the gate off again, since a NumberEntity cannot be cleared
    to "unset" from the UI.

    Both values live in ``config_entry.data`` and are re-read by
    ``update_pd_parameters`` on every entry update, the same hot-reload path the
    existing price thresholds use.
    """

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, kind: str) -> None:
        """kind = 'margin' (currency/kWh, 0 or unset = disabled) or 'efficiency' (ratio)."""
        self.hass = hass
        self.entry = entry
        self._kind = kind
        is_margin = kind == "margin"
        # The measured efficiency moves with the batteries, not with the entry:
        # polled, so the value shown and its "measured" tag stay current.
        self._attr_should_poll = not is_margin
        key = CONF_MIN_ARBITRAGE_MARGIN if is_margin else CONF_ROUND_TRIP_EFFICIENCY
        self._conf_key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
        self.entity_id = system_entity_id("number", key)
        self._attr_icon = "mdi:scale-balance" if is_margin else "mdi:battery-sync"

        if is_margin:
            self._attr_native_min_value = 0.0
            self._attr_native_max_value = 0.5
            self._attr_native_step = 0.001
            is_chf = entry.data.get(CONF_PRICE_INTEGRATION_TYPE) == PRICE_INTEGRATION_CKW
            self._attr_native_unit_of_measurement = "CHF/kWh" if is_chf else "\u20ac/kWh"
        else:
            self._attr_native_min_value = MIN_ROUND_TRIP_EFFICIENCY
            self._attr_native_max_value = MAX_ROUND_TRIP_EFFICIENCY
            self._attr_native_step = 0.01

    async def async_added_to_hass(self) -> None:
        """Refresh state when config_entry.data changes (options flow / sibling write)."""
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()

    def _controller(self):
        return (
            (getattr(self.hass, "data", None) or {}).get(DOMAIN, {})
            .get(getattr(self.entry, "entry_id", None), {})
            .get("controller")
        )

    @property
    def native_value(self):
        """The margin, 0 while unset (both mean off); the efficiency in use.

        An unset margin used to be ``unknown``, which the panel drops as a
        leftover, so the slider never appeared on installs that had not set
        one. Every reader treats unset and 0 alike (``<= 0`` / ``or 0.0``).

        Without a stored efficiency the slider shows what the engine uses: the
        measured fleet value, or the default while no battery has enough
        history.
        """
        if self._kind == "margin":
            value = self.entry.data.get(self._conf_key)
            return 0.0 if value is None else value
        stored = self.entry.data.get(self._conf_key)
        if stored is not None:
            return stored
        controller = self._controller()
        if controller is None:
            return DEFAULT_ROUND_TRIP_EFFICIENCY
        return round(effective_round_trip_efficiency(controller)[0], 4)

    @property
    def extra_state_attributes(self) -> dict | None:
        """For the efficiency: whether it follows the measured value."""
        if self._kind == "margin":
            return None
        uses_default = self._conf_key not in self.entry.data
        controller = self._controller()
        source = effective_round_trip_efficiency(controller)[1] if controller else "default"
        return {
            "uses_default": uses_default,
            # "measured" tags the panel slider; "default" while there is no history.
            "default_kind": source if uses_default else None,
        }

    async def async_set_native_value(self, value: float) -> None:
        """Persist to config_entry.data; the controller re-reads on the update listener."""
        new_data = dict(self.entry.data)
        new_data[self._conf_key] = value
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        _LOGGER.info("Dynamic pricing %s updated to %s", self._conf_key, value)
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


class PriceThresholdNumber(NumberEntity):
    """Live-editable dynamic-pricing charge ceiling / discharge floor (#408).

    Mirrors the optional config-flow value into ``config_entry.data`` so an
    automation can rewrite it via ``number.set_value``. ``update_pd_parameters``
    re-reads both thresholds on every entry update (the same hot-reload hook the
    options flow uses), so changes take effect on the next control cycle. The
    value may be unset (``None`` → ``unknown`` state) or disabled by its sibling
    switch (#612); the engine then falls back (discharge → charge ceiling →
    daily average).
    """

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = -1.0
    _attr_native_max_value = 2.0
    _attr_native_step = 0.001
    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, kind: str) -> None:
        """kind = 'charge' (max_price_threshold) or 'discharge' (discharge floor)."""
        self.hass = hass
        self.entry = entry
        self._kind = kind
        key = "max_price_threshold" if kind == "charge" else "discharge_price_threshold"
        self._conf_key = CONF_MAX_PRICE_THRESHOLD if kind == "charge" else CONF_DISCHARGE_PRICE_THRESHOLD
        self._attr_translation_key = key
        # unique_id keeps the legacy prefix (registry identity → preserves history
        # across the Omnibattery rebrand); only the entity_id is rebranded.
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
        self.entity_id = system_entity_id("number", key)
        self._attr_icon = "mdi:cash-plus" if kind == "charge" else "mdi:cash-minus"
        is_chf = entry.data.get(CONF_PRICE_INTEGRATION_TYPE) == PRICE_INTEGRATION_CKW
        self._attr_native_unit_of_measurement = "CHF/kWh" if is_chf else "€/kWh"

    async def async_added_to_hass(self) -> None:
        """Refresh state when config_entry.data changes (options flow / sibling write)."""
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self):
        """Current threshold from config_entry.data (None → unknown)."""
        return self.entry.data.get(self._conf_key)

    async def async_set_native_value(self, value: float) -> None:
        """Persist after enforcing charge ceiling <= discharge floor (#408).

        Only an active sibling constrains the value: a stored-but-disabled one
        (#612) is ignored by the engine, so it must not block edits here.
        """
        max_price = effective_price_threshold(
            self.entry.data, CONF_MAX_PRICE_THRESHOLD, CONF_MAX_PRICE_THRESHOLD_ENABLED
        )
        discharge_price = effective_price_threshold(
            self.entry.data, CONF_DISCHARGE_PRICE_THRESHOLD, CONF_DISCHARGE_PRICE_THRESHOLD_ENABLED
        )
        if self._kind == "charge" and discharge_price is not None and value > discharge_price:
            raise ServiceValidationError(
                f"Charge threshold ({value}) cannot exceed the discharge floor ({discharge_price})."
            )
        if self._kind == "discharge" and max_price is not None and value < max_price:
            raise ServiceValidationError(
                f"Discharge floor ({value}) cannot be below the charge threshold ({max_price})."
            )

        new_data = dict(self.entry.data)
        new_data[self._conf_key] = value
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        _LOGGER.info("Dynamic pricing %s price threshold updated to %s", self._kind, value)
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


class SmartPredischargeNumber(NumberEntity):
    """Hot-editable anti-curtailment parameter, dynamic-pricing only."""

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    _DEFINITIONS = {
        "threshold": (
            CONF_NEGATIVE_INJECTION_THRESHOLD,
            -2.0,
            2.0,
            0.001,
            "mdi:cash-minus",
            DEFAULT_NEGATIVE_INJECTION_THRESHOLD,
        ),
        "reserve": (
            CONF_PREDISCHARGE_RESERVE_SOC,
            0.0,
            100.0,
            1.0,
            "mdi:battery-lock",
            DEFAULT_PREDISCHARGE_RESERVE_SOC,
        ),
    }

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, kind: str) -> None:
        self.hass = hass
        self.entry = entry
        self._kind = kind
        key, minimum, maximum, step, icon, default = self._DEFINITIONS[kind]
        self._conf_key = key
        self._default = default
        self._attr_translation_key = key
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
        self.entity_id = system_entity_id("number", key)
        self._attr_icon = icon
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum
        self._attr_native_step = step
        if kind == "threshold":
            is_chf = entry.data.get(CONF_PRICE_INTEGRATION_TYPE) == PRICE_INTEGRATION_CKW
            self._attr_native_unit_of_measurement = "CHF/kWh" if is_chf else "€/kWh"
        else:
            self._attr_native_unit_of_measurement = "%"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return self.entry.data.get(self._conf_key, self._default)

    async def async_set_native_value(self, value: float) -> None:
        new_data = dict(self.entry.data)
        new_data[self._conf_key] = value
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        controller = self.hass.data[DOMAIN][self.entry.entry_id].get("controller")
        if controller is not None:
            controller.update_pd_parameters()
            # Never keep applying a plan calculated with the previous
            # threshold or reserve.  The existing reevaluate button (or the
            # next scheduled evaluation) rebuilds it.
            controller._pricing_mgr.clear_curtailment_runtime(
                "configuration_changed"
            )
        _LOGGER.info("Smart pre-discharge %s updated to %s", self._conf_key, value)
        self.async_write_ha_state()

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }



class TempChargeLimitNumber(NumberEntity):
    """Live-editable temperature charge-derate parameter (limit / band / floor).

    Mirrors the value into ``config_entry.data``; the controller re-reads all
    three on every entry update (``update_pd_parameters``), so a change takes
    effect on the next control cycle.
    """

    _attr_has_entity_name = True
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    # kind -> (translation_key/entity slug, conf_key, default, unit, min, max, step, icon)
    _SPEC = {
        "limit": ("temp_charge_limit_c", CONF_TEMP_CHARGE_LIMIT_C, DEFAULT_TEMP_CHARGE_LIMIT_C,
                  "°C", 20, 60, 1, "mdi:thermometer-high"),
        "band": ("temp_charge_limit_band_c", CONF_TEMP_CHARGE_LIMIT_BAND_C, DEFAULT_TEMP_CHARGE_LIMIT_BAND_C,
                 "°C", 1, 30, 1, "mdi:thermometer-lines"),
        "floor": ("temp_charge_limit_floor_pct", CONF_TEMP_CHARGE_LIMIT_FLOOR_PCT, DEFAULT_TEMP_CHARGE_LIMIT_FLOOR_PCT,
                  "%", 0, 100, 5, "mdi:battery-charging-low"),
    }

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, kind: str) -> None:
        """kind = 'limit' (°C), 'band' (°C) or 'floor' (% of normal charge power)."""
        self.hass = hass
        self.entry = entry
        self._kind = kind
        key, conf_key, default, unit, lo, hi, step, icon = self._SPEC[kind]
        self._conf_key = conf_key
        self._default = default
        self._attr_translation_key = key
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
        self.entity_id = system_entity_id("number", key)
        self._attr_native_unit_of_measurement = unit
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi
        self._attr_native_step = step
        self._attr_icon = icon

    async def async_added_to_hass(self) -> None:
        """Refresh state when config_entry.data changes (options flow / sibling write)."""
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        """Current value from config_entry.data (default when unset)."""
        return self.entry.data.get(self._conf_key, self._default)

    async def async_set_native_value(self, value: float) -> None:
        """Persist the new value to config_entry.data."""
        new_data = dict(self.entry.data)
        new_data[self._conf_key] = int(value)
        self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        _LOGGER.info("Temperature charge limit %s updated to %s", self._kind, int(value))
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


class ExcludedDeviceExclusionPctNumber(NumberEntity):
    """Runtime slider: percentage of an excluded device's demand kept excluded
    from the battery.

    100% (default) = device fully excluded (battery never covers it — original
    behaviour). Lower values let the battery cover the remaining fraction
    (e.g. 60% → battery may cover 40% of the device's demand). Mirrors the
    per-device Solar Surplus switch: stores the value in config_entry.data and
    is read each control cycle by ExternalLoads._exclusion_factor().
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, index: int) -> None:
        """Initialize the exclusion-percentage slider for one excluded device."""
        self.hass = hass
        self.entry = entry
        self._device_index = index

        device = entry.data.get("excluded_devices", [])[index]
        friendly = excluded_device_name(hass, device)

        self._attr_has_entity_name = True
        self._attr_translation_key = "excluded_device_exclusion_pct"
        self._device_label = friendly
        self._attr_translation_placeholders = {"device": friendly}
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}exclusion_pct_{index}"
        self.entity_id = system_entity_id("number", f"exclusion_pct_{index}")
        self._attr_icon = "mdi:battery-charging-50"
        self._attr_native_unit_of_measurement = "%"
        self._attr_native_min_value = 0
        self._attr_native_max_value = 100
        self._attr_native_step = 5
        self._attr_mode = NumberMode.SLIDER
        self._attr_entity_category = EntityCategory.CONFIG
        self._attr_should_poll = False

    async def async_added_to_hass(self) -> None:
        """Re-render the slider when config_entry.data changes (e.g. reconfigure)."""
        self.async_on_remove(self.entry.add_update_listener(self._handle_entry_update))

    async def _handle_entry_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict:
        """Panel grouping, plus whether the percentage applies at all.

        Only an excluded device (the home sensor includes it) is scaled by
        this; for an additional device it does nothing, so the panel hides it.
        """
        from .switch import excluded_device_attributes

        attrs = excluded_device_attributes(self.entry, self._device_index, self._device_label)
        if attrs:
            attrs["applies"] = attrs["type"] == "excluded"
        return attrs

    @property
    def native_value(self) -> float:
        """Return the current exclusion percentage (default 100 = fully excluded)."""
        devices = self.entry.data.get("excluded_devices", [])
        if self._device_index < len(devices):
            return float(devices[self._device_index].get("exclusion_pct", 100))
        return 100.0

    async def async_set_native_value(self, value: float) -> None:
        """Persist the exclusion percentage for this device in config_entry.data."""
        new_data = dict(self.entry.data)
        devices = [dict(d) for d in new_data.get("excluded_devices", [])]
        if self._device_index < len(devices):
            devices[self._device_index]["exclusion_pct"] = int(value)
            new_data["excluded_devices"] = devices
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)
            _LOGGER.info(
                "Exclusion percentage for device %d (%s) → %d%%",
                self._device_index + 1,
                devices[self._device_index].get("power_sensor", ""),
                int(value),
            )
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


class SoftSocLimitNumber(CoordinatorEntity, NumberEntity):
    """Software-enforced SOC limit for batteries that don't expose hardware cutoff registers.

    Mirrors the UX of the v2 charging/discharging_cutoff_capacity number entities,
    but writes only to coordinator state and config_entry.data — no Modbus write.
    The PD controller reads coordinator.max_soc / coordinator.min_soc each cycle.

    The bounds come from the driver, not from constants here. They started as
    the Venus D's hardware floors and every brand inherited them, which put a
    12 % floor on a LUNA2000 whose own minimum is 5 % (#495).
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator, kind: str) -> None:
        """Initialize. kind must be 'max' or 'min'."""
        super().__init__(coordinator)
        self._kind = kind
        self._attr_has_entity_name = True
        self._attr_native_unit_of_measurement = "%"
        self._attr_native_step = 1
        self._attr_should_poll = False
        capabilities = coordinator.capabilities
        if kind == "max":
            self._attr_translation_key = "charging_cutoff_capacity"
            self._attr_unique_id = f"{coordinator.device_key}_charging_cutoff_capacity"
            self._attr_icon = "mdi:battery-arrow-up"
            low, high = capabilities.charge_cutoff_range
        else:
            self._attr_translation_key = "discharging_cutoff_capacity"
            self._attr_unique_id = f"{coordinator.device_key}_discharging_cutoff_capacity"
            self._attr_icon = "mdi:battery-arrow-down"
            low, high = capabilities.discharge_cutoff_range
        self._attr_native_min_value = float(low)
        self._attr_native_max_value = float(high)
        self.entity_id = english_entity_id("number", coordinator.name, self._attr_translation_key)

    @property
    def native_value(self) -> float:
        """Return the current software limit."""
        if self._kind == "max":
            return float(self.coordinator.max_soc)
        return float(self.coordinator.min_soc)

    async def async_set_native_value(self, value: float) -> None:
        """Update the limit on the coordinator and persist it."""
        new_value = int(value)
        if self._kind == "max":
            old = self.coordinator.max_soc
            self.coordinator.max_soc = new_value
            self.coordinator.persist_battery_config("max_soc", new_value)
            # Mirror v2 hysteresis-reset behavior when raising the limit
            if self.coordinator.enable_charge_hysteresis:
                current_soc = self.coordinator.data.get("battery_soc", 0) if self.coordinator.data else 0
                if new_value > old and current_soc < new_value:
                    self.coordinator._hysteresis_active = False
                    _LOGGER.info("%s: Hysteresis reset (max_soc %d%% → %d%%, SOC=%.1f%%)",
                                 self.coordinator.name, old, new_value, current_soc)
            _LOGGER.info("%s: max_soc %d%% → %d%% (software limit)",
                         self.coordinator.name, old, new_value)
        else:
            old = self.coordinator.min_soc
            self.coordinator.min_soc = new_value
            self.coordinator.persist_battery_config("min_soc", new_value)
            _LOGGER.info("%s: min_soc %d%% → %d%% (software limit)",
                         self.coordinator.name, old, new_value)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class ManualSetPowerNumber(CoordinatorEntity, NumberEntity):
    """Manual charge/discharge power setpoint for drivers without force_mode /
    set_*_power registers (Zendure).

    Mirrors the UX of the Marstek set_charge_power/set_discharge_power register
    entities, but writes only to coordinator state. While the global Manual Mode
    switch or the individual battery manual switch is on, the controller asserts
    this value via the driver's apply_setpoint each cycle (see
    _apply_software_manual_setpoints).
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator, kind: str) -> None:
        """Initialize. kind must be 'charge' or 'discharge'."""
        super().__init__(coordinator)
        self._kind = kind
        self._attr_has_entity_name = True
        self._attr_native_unit_of_measurement = "W"
        self._attr_native_min_value = 0
        self._attr_native_step = 10
        self._attr_should_poll = False
        if kind == "charge":
            self._attr_translation_key = "set_charge_power"
            self._attr_unique_id = f"{coordinator.device_key}_set_charge_power"
            self._attr_icon = "mdi:battery-arrow-up-outline"
            self._hardware_max = coordinator.capabilities.max_charge_power_w
            self._attr_native_max_value = self._hardware_max
        else:
            self._attr_translation_key = "set_discharge_power"
            self._attr_unique_id = f"{coordinator.device_key}_set_discharge_power"
            self._attr_icon = "mdi:battery-arrow-down-outline"
            self._hardware_max = coordinator.capabilities.max_discharge_power_w
            self._attr_native_max_value = self._hardware_max
        self.entity_id = english_entity_id("number", coordinator.name, self._attr_translation_key)

    @property
    def native_max_value(self):
        """Keep software manual controls below the live configured ceiling."""
        hardware_max = getattr(
            self,
            "_hardware_max",
            self.coordinator.capabilities.max_charge_power_w
            if self._kind == "charge"
            else self.coordinator.capabilities.max_discharge_power_w,
        )
        return _effective_setpoint_max(self.coordinator, self._kind, hardware_max)

    @property
    def native_value(self) -> float:
        """Return the live commanded power (mirrors the active setpoint, like the
        Marstek register entity)."""
        if self._kind == "charge":
            value = self.coordinator.commanded_charge_power
        else:
            value = self.coordinator.commanded_discharge_power
        return min(float(value), float(self.native_max_value))

    async def async_set_native_value(self, value: float) -> None:
        """Store the manual target (used in manual mode) and reflect it now.

        The optimistic commanded update avoids the slider snapping back to the
        old value before the next control cycle re-asserts it.
        """
        new_value = max(0, min(int(value), int(self.native_max_value)))
        if self._kind == "charge":
            self.coordinator.manual_set_charge_power = new_value
            self.coordinator.persist_battery_config("manual_set_charge_power", new_value)
            if new_value > 0:
                self.coordinator.commanded_charge_power = new_value
                self.coordinator.commanded_discharge_power = 0
                self.coordinator.manual_set_discharge_power = 0
                self.coordinator.manual_force_mode = "Charge"
                self.coordinator.persist_battery_config("manual_set_discharge_power", 0)
                self.coordinator.persist_battery_config("manual_force_mode", "Charge")
        else:
            self.coordinator.manual_set_discharge_power = new_value
            self.coordinator.persist_battery_config("manual_set_discharge_power", new_value)
            if new_value > 0:
                self.coordinator.commanded_discharge_power = new_value
                self.coordinator.commanded_charge_power = 0
                self.coordinator.manual_set_charge_power = 0
                self.coordinator.manual_force_mode = "Discharge"
                self.coordinator.persist_battery_config("manual_set_charge_power", 0)
                self.coordinator.persist_battery_config("manual_force_mode", "Discharge")
        _LOGGER.info("%s: manual_set_%s_power → %dW", self.coordinator.name, self._kind, new_value)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class SoftMaxChargeNumber(CoordinatorEntity, NumberEntity):
    """Software charge-power ceiling when max_charge_power is not writable
    (Zendure chargeMaxLimit telemetry, Anker input 10036 sensor).

    Stores a user limit on the coordinator; the poll loop applies
    min(device_cap, user limit) to coordinator.max_charge_power, which the PD
    allocator honours. Uses the same translation_key as the Marstek writable
    register entity so the dashboard renders it as "Máx. carga".
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator) -> None:
        """Initialize the soft max-charge entity."""
        super().__init__(coordinator)
        self._attr_has_entity_name = True
        self._attr_translation_key = "max_charge_power"
        self._attr_unique_id = f"{coordinator.device_key}_max_charge_power"
        self.entity_id = english_entity_id("number", coordinator.name, "max_charge_power")
        self._attr_icon = "mdi:battery-arrow-up-outline"
        self._attr_native_unit_of_measurement = "W"
        self._attr_native_min_value = 0
        self._attr_native_step = 10
        self._attr_should_poll = False

    @property
    def native_max_value(self) -> float:
        """Follow the ceiling the device currently reports.

        A property, not a frozen attribute: the device cap moves when the user
        raises the limit in the vendor app, and the poll adopts it
        (``_sync_device_reported_limits``). Freezing it in __init__ meant the
        slider only caught up on a reload (issue #449).
        """
        return float(getattr(
            self.coordinator,
            "device_max_charge_power",
            self.coordinator.capabilities.max_charge_power_w,
        ))

    @property
    def native_value(self) -> float:
        """Return the user-set charge ceiling."""
        return float(self.coordinator.user_max_charge_power)

    async def async_set_native_value(self, value: float) -> None:
        """Store the ceiling, persist it, and apply it against the device cap now."""
        new_value = int(value)
        self.coordinator.user_max_charge_power = new_value
        self.coordinator.persist_battery_config("user_max_charge_power", new_value)
        # Reflect immediately without waiting for the next poll.
        device_cap = None
        if self.coordinator.data is not None:
            device_cap = self.coordinator.data.get("max_charge_power")
        if device_cap is not None and hasattr(self.coordinator, "device_max_charge_power"):
            self.coordinator.device_max_charge_power = int(device_cap)
        effective = getattr(self.coordinator, "effective_max_charge_power", None)
        if effective is None:
            effective = min(int(device_cap), new_value) if device_cap is not None else new_value
        if not hasattr(self.coordinator, "_configured_max_charge_power"):
            self.coordinator.max_charge_power = int(effective)
        _LOGGER.info("%s: user_max_charge_power → %dW", self.coordinator.name, new_value)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class SoftMaxDischargeNumber(CoordinatorEntity, NumberEntity):
    """Software discharge-power ceiling when max_discharge_power has no writable
    register (Anker input 10038 sensor, or other telemetry-only drivers).
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator) -> None:
        """Initialize the soft max-discharge entity."""
        super().__init__(coordinator)
        self._attr_has_entity_name = True
        self._attr_translation_key = "max_discharge_power"
        self._attr_unique_id = f"{coordinator.device_key}_max_discharge_power"
        self.entity_id = english_entity_id("number", coordinator.name, "max_discharge_power")
        self._attr_icon = "mdi:battery-arrow-down-outline"
        self._attr_native_unit_of_measurement = "W"
        self._attr_native_min_value = 0
        self._attr_native_step = 10
        self._attr_should_poll = False

    @property
    def native_max_value(self) -> float:
        """Follow the ceiling the device currently reports.

        A property, not a frozen attribute: the device cap moves when the user
        raises the limit in the vendor app, and the poll adopts it
        (``_sync_device_reported_limits``). Freezing it in __init__ meant the
        slider only caught up on a reload (issue #449).
        """
        return float(getattr(
            self.coordinator,
            "device_max_discharge_power",
            self.coordinator.capabilities.max_discharge_power_w,
        ))

    @property
    def native_value(self) -> float:
        """Return the user-set discharge ceiling."""
        return float(self.coordinator.user_max_discharge_power)

    async def async_set_native_value(self, value: float) -> None:
        """Store the ceiling, persist it, and apply it against the device cap now."""
        new_value = int(value)
        self.coordinator.user_max_discharge_power = new_value
        self.coordinator.persist_battery_config("user_max_discharge_power", new_value)
        device_cap = None
        if self.coordinator.data is not None:
            device_cap = self.coordinator.data.get("max_discharge_power")
        if device_cap is not None and hasattr(self.coordinator, "device_max_discharge_power"):
            self.coordinator.device_max_discharge_power = int(device_cap)
        effective = getattr(self.coordinator, "effective_max_discharge_power", None)
        if effective is None:
            effective = min(int(device_cap), new_value) if device_cap is not None else new_value
        if not hasattr(self.coordinator, "_configured_max_discharge_power"):
            self.coordinator.max_discharge_power = int(effective)
        _LOGGER.info("%s: user_max_discharge_power → %dW", self.coordinator.name, new_value)
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class ChargeHysteresisNumber(CoordinatorEntity, NumberEntity):
    """Number entity for the per-battery charge hysteresis percentage.

    This value is stored in config_entry.data and read by the PD controller at runtime.
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_has_entity_name = True
        self._attr_translation_key = "charge_hysteresis_percent"
        self._attr_unique_id = f"{coordinator.device_key}_charge_hysteresis_percent"
        self.entity_id = english_entity_id("number", coordinator.name, "charge_hysteresis_percent")
        self._attr_icon = "mdi:battery-sync"
        self._attr_native_unit_of_measurement = "%"
        self._attr_native_min_value = MIN_CHARGE_HYSTERESIS_PERCENT
        self._attr_native_max_value = MAX_CHARGE_HYSTERESIS_PERCENT
        self._attr_native_step = 1
        self._attr_should_poll = False

    @property
    def native_value(self) -> float:
        """Return the current hysteresis percentage from the coordinator."""
        return float(self.coordinator.charge_hysteresis_percent)

    async def async_set_native_value(self, value: float) -> None:
        """Update the hysteresis on the coordinator and persist it."""
        new_value = max(MIN_CHARGE_HYSTERESIS_PERCENT, int(value))
        old = self.coordinator.charge_hysteresis_percent
        self.coordinator.charge_hysteresis_percent = new_value
        self.coordinator.persist_battery_config("charge_hysteresis_percent", new_value)
        _LOGGER.info(
            "%s: charge_hysteresis_percent %d%% → %d%%",
            self.coordinator.name, old, new_value,
        )
        self.async_write_ha_state()

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info
