"""Aggregate sensors for the Omnibattery integration."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
import logging
import time

_LOGGER = logging.getLogger(__name__)

from ..no_battery import has_batteries
from ..const import (
    DOMAIN,
    DEBUG_POLL_SENSOR_VALUES,
    CONF_SOLAR_PRODUCTION_SENSOR,
    CONF_METER_INVERTED,
    CONF_OFFGRID_POWER_SENSOR,
    CONF_OFFGRID_METER_INVERTED,
    CONF_OFFGRID_MODE_ENABLED,
    CONF_BATTERY_MANUAL_MODE_ENABLED,
    pd_profile_from_params,
)
from ..drivers.base import DELIVERED_AC_POWER_KEY, InverterStatus, mppt_power_keys
from ..infra.coordinator import MarstekVenusDataUpdateCoordinator
from ..infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX, system_entity_id
from ..tracking.consumption_tracker import (
    has_battery_charging,
    home_balance_is_suspicious,
)
from ..tracking.savings_tracker import (
    DirectionalEnergyTracker,
    read_directional_power_w,
)


# Define aggregate sensor definitions
AGGREGATE_SENSOR_DEFINITIONS = [
    {
        "key": "system_soc",
        "name": "System SOC",
        "unit": "%",
        "device_class": SensorDeviceClass.BATTERY,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:battery",
        "precision": 0,
    },
    {
        "key": "system_charge_power",
        "name": "System Charge Power",
        "unit": "W",
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:battery-charging",
        "precision": 0,
    },
    {
        "key": "system_discharge_power",
        "name": "System Discharge Power",
        "unit": "W",
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:battery-minus",
        "precision": 0,
    },
    {
        "key": "system_total_energy",
        "name": "System Total Energy",
        "unit": "kWh",
        "device_class": SensorDeviceClass.ENERGY,
        "state_class": "total",
        "icon": "mdi:battery-heart",
        "precision": 2,
    },
    {
        "key": "system_stored_energy",
        "name": "System Stored Energy",
        "unit": "kWh",
        "device_class": SensorDeviceClass.ENERGY,
        "state_class": "total",
        "icon": "mdi:battery-high",
        "precision": 3,
    },
    {
        "key": "system_daily_charging_energy",
        "name": "System Daily Charging Energy",
        "unit": "kWh",
        "device_class": SensorDeviceClass.ENERGY,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "icon": "mdi:battery-plus",
        "precision": 2,
    },
    {
        "key": "system_daily_discharging_energy",
        "name": "System Daily Discharging Energy",
        "unit": "kWh",
        "device_class": SensorDeviceClass.ENERGY,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "icon": "mdi:battery-minus",
        "precision": 2,
    },
    {
        "key": "home_consumption",
        "name": "Home Consumption",
        "unit": "W",
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:home-lightning-bolt",
        "precision": 0,
    },
]


# Signed net cell power across all batteries (+charge / -discharge), added for
# systems with DC-coupled PV. Mirrors the dashboard's per-battery cell-power
# formula so the SOC card's Charge/Discharge blocks can link to a value that
# matches what they display, instead of the AC-only system_charge_power (#347).
SYSTEM_BATTERY_CELL_POWER_DEFINITION = {
    "key": "system_battery_cell_power",
    "name": "System Battery Cell Power",
    "unit": "W",
    "device_class": SensorDeviceClass.POWER,
    "state_class": SensorStateClass.MEASUREMENT,
    "icon": "mdi:home-battery",
    "precision": 0,
}


class DailyGridAtMinSocSensor(SensorEntity):
    """Tracks daily grid energy imported when all batteries are at min SOC during a discharge window.

    This energy represents household demand that the battery could not cover.
    It is accumulated in real-time by the ChargeDischargeController and resets at midnight.
    """

    def __init__(self, controller) -> None:
        """Initialize the sensor."""
        self._controller = controller

        self._attr_has_entity_name = True
        self._attr_unique_id = "marstek_venus_system_daily_grid_at_min_soc_energy"
        self.entity_id = system_entity_id("sensor", "daily_grid_at_min_soc_energy")
        self._attr_translation_key = "system_daily_grid_at_min_soc_energy"
        self._attr_native_unit_of_measurement = "kWh"
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:transmission-tower-import"
        self._attr_should_poll = False

    async def async_added_to_hass(self) -> None:
        """Register with controller once entity is added to HA."""
        self._controller._grid_at_min_soc_sensor = self

    @property
    def native_value(self) -> float:
        """Return accumulated daily grid import at min SOC."""
        return round(self._controller._daily_grid_at_min_soc_kwh, 2)

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


class PdControlQualitySensor(SensorEntity):
    """Diagnostic sensor exposing PD control-loop quality so users can see the
    effect of the tuning profile / sliders.

    The state is a verdict (stable / oscillating / sluggish / battery_limited /
    collecting_data) rather than a raw number, so it tells the user what to do
    instead of showing a watt value that reads like a power flow. The underlying
    grid-error RMS (W) and oscillation rate live in the attributes.
    """

    # Thresholds for the verdict. Oscillation is the dominant symptom of
    # over-aggressive tuning (hunting), once it is more than a few watts around
    # the deadband; a high RMS with low oscillation is the signature of sluggish
    # tuning that never catches up.
    _OSC_HIGH_PER_MIN = 4.0
    _OSC_RMS_MIN_W = 100.0
    _RMS_HIGH_W = 150.0
    _OSC_LOW_PER_MIN = 1.0

    # The metric only advances while the loop is in control. Past this age the
    # EMAs describe an old situation, so report "collecting_data" rather than a
    # stale verdict (5x the 60s metric window).
    _STALE_AFTER_S = 300.0

    # A tuning fault lasts. A load step, or a hob switching on and off, makes the
    # same numbers for a minute or two with any tuning.
    _FAULT_HOLD_S = 180.0
    _fault = None  # (verdict, monotonic time of its first reading in a row)

    _STATES = [
        "disabled",
        "stable",
        "oscillating",
        "sluggish",
        "battery_limited",
        "blocked",
        "collecting_data",
    ]

    def __init__(self, controller) -> None:
        """Initialize the sensor."""
        self._controller = controller

        self._attr_has_entity_name = True
        self._attr_unique_id = "marstek_venus_system_pd_control_quality"
        self.entity_id = system_entity_id("sensor", "pd_control_quality")
        self._attr_translation_key = "system_pd_control_quality"
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = list(self._STATES)
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = "mdi:tune-vertical"
        self._attr_should_poll = True  # metrics live on the controller; poll to refresh

    @property
    def native_value(self):
        """Return the tuning verdict; a fault only once it has lasted."""
        state = self._live_state()
        if state not in ("oscillating", "sluggish"):
            self._fault = None
            return state
        now = time.monotonic()
        if self._fault is None or self._fault[0] != state:
            self._fault = (state, now)
        return state if now - self._fault[1] >= self._FAULT_HOLD_S else "stable"

    def _live_state(self):
        """Return the state the metrics give right now."""
        c = self._controller
        if getattr(c, "no_pd_mode_enabled", False):
            return "disabled"  # No-PD direct-tracking mode: PD loop not running
        if getattr(c, "pd_blocked", False):
            return "blocked"  # charge delay / time slot / price / EV: loop muzzled
        if getattr(c, "pd_limited", False):
            return "battery_limited"
        rms = c.pd_quality_rms_error
        if rms is None:
            return "collecting_data"
        age = getattr(c, "pd_quality_age_s", None)
        if age is not None and age > self._STALE_AFTER_S:
            return "collecting_data"
        return self._verdict(rms, c.pd_quality_oscillation_per_min)

    # #990: the live metrics change every cycle.
    _unrecorded_attributes = frozenset(
        {"rms_error_w", "oscillation_per_min", "metric_age_s"}
    )

    @property
    def extra_state_attributes(self) -> dict:
        """Expose the raw RMS error, oscillation rate, and active params/profile."""
        c = self._controller
        rms = c.pd_quality_rms_error
        age = getattr(c, "pd_quality_age_s", None)
        return {
            "rms_error_w": round(rms) if rms is not None else None,
            "oscillation_per_min": round(c.pd_quality_oscillation_per_min, 2),
            "metric_age_s": round(age) if age is not None else None,
            "kp": c.kp,
            "kd": c.kd,
            "deadband_w": c.deadband,
            "max_power_change_w": c.max_power_change_per_cycle,
            "active_profile": pd_profile_from_params(c.config_entry.data),
        }

    @classmethod
    def _verdict(cls, rms: float, osc: float) -> str:
        """Derive the tuning verdict from the live metrics."""
        if osc >= cls._OSC_HIGH_PER_MIN and rms >= cls._OSC_RMS_MIN_W:
            return "oscillating"  # hunting: smoother profile / higher deadband
        if rms > cls._RMS_HIGH_W and osc < cls._OSC_LOW_PER_MIN:
            return "sluggish"     # too slow: more aggressive profile
        return "stable"

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


_DAILY_AGGREGATE_SOURCE_KEYS = {
    "system_daily_charging_energy": "total_daily_charging_energy",
    "system_daily_discharging_energy": "total_daily_discharging_energy",
}


class MarstekVenusAggregateSensor(RestoreEntity, SensorEntity):
    """Representation of an aggregate sensor combining all batteries."""

    # #990: home consumption's raw balance changes with every state, so each
    # state stored its own attributes row.
    _unrecorded_attributes = frozenset({"raw_balance_w", "balance_quality"})

    def __init__(
        self, coordinators: list[MarstekVenusDataUpdateCoordinator], definition: dict, entry: ConfigEntry, hass: HomeAssistant
    ) -> None:
        """Initialize the aggregate sensor."""
        self.coordinators = coordinators
        self.definition = definition
        self.entry = entry
        self.hass = hass

        # Set entity attributes
        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"marstek_venus_system_{definition['key']}"
        self.entity_id = system_entity_id("sensor", definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_should_poll = False

        self._daily_source_key = _DAILY_AGGREGATE_SOURCE_KEYS.get(definition["key"])
        self._daily_value: float | None = None
        self._daily_reset_date = dt_util.now().date().isoformat()

        self._last_valid_home_consumption: float | None = None
        self._last_valid_home_consumption_at = None
        self._home_consumption_raw_balance: float | None = None
        self._home_consumption_quality = "unknown"

    async def async_added_to_hass(self) -> None:
        """Restore daily aggregates before coordinator callbacks can publish."""
        await super().async_added_to_hass()

        if self._daily_source_key is not None:
            today = dt_util.now().date().isoformat()
            last_state = await self.async_get_last_state()
            if last_state is not None:
                reset_date = last_state.attributes.get("reset_date")
                if reset_date is None:
                    reset_date = (
                        dt_util.as_local(last_state.last_updated).date().isoformat()
                    )
                if reset_date == today:
                    try:
                        restored_value = float(last_state.state)
                    except (TypeError, ValueError):
                        restored_value = None
                    if restored_value is not None and restored_value >= 0:
                        self._daily_value = restored_value
            self._daily_reset_date = today
            self._refresh_daily_value()

        # Register only after restore. Registering in __init__ allowed the
        # aggregate to publish while per-battery RestoreEntity work was pending.
        for coordinator in self.coordinators:
            self.async_on_remove(
                coordinator.async_add_listener(self._handle_coordinator_update)
            )
        if self._follows_the_meter:
            # No battery refresh to ride on: follow the meter and the sun.
            sources = [
                entity_id
                for entity_id in (
                    self.entry.data.get("consumption_sensor"),
                    self.entry.data.get(CONF_SOLAR_PRODUCTION_SENSOR),
                )
                if entity_id
            ]
            self.async_on_remove(
                async_track_state_change_event(self.hass, sources, self._handle_source_event)
            )

    @property
    def _follows_the_meter(self) -> bool:
        """Home consumption in a home without batteries: grid + solar."""
        return self.definition["key"] == "home_consumption" and not has_batteries(
            self.entry.data
        )

    @callback
    def _handle_source_event(self, _event) -> None:
        self.async_write_ha_state()

    def _handle_coordinator_update(self) -> None:
        """Handle updated data from any coordinator."""
        if self._daily_source_key is not None:
            self._refresh_daily_value()
        self.async_write_ha_state()

    @property
    def native_value(self):
        """Return the state of the aggregate sensor."""
        key = self.definition["key"]
        
        if key == "system_soc":
            return self._calculate_system_soc()
        elif key == "system_charge_power":
            return self._calculate_total_charge_power()
        elif key == "system_discharge_power":
            return self._calculate_total_discharge_power()
        elif key == "system_total_energy":
            return self._calculate_total_energy()
        elif key == "system_stored_energy":
            return self._calculate_total_stored_energy()
        elif key in _DAILY_AGGREGATE_SOURCE_KEYS:
            return self._daily_value
        elif key == "home_consumption":
            return self._calculate_home_consumption()
        elif key == "system_battery_cell_power":
            return self._calculate_battery_cell_power()

        return None

    def _calculate_battery_cell_power(self) -> float | None:
        """Signed net cell power across all batteries (+charge / -discharge).

        Mirrors the dashboard's per-battery cell-power formula exactly, so the SOC
        card's Charge/Discharge blocks link to a value that matches what they show:
        ``-ac_power - ac_offgrid_power + DC PV`` (offgrid only in Backup Mode).
        DC PV is the sum of MPPT channels when available. An aggregate
        ``solar_power`` value (Anker Solarbank 4) is never added: Anker's
        ac_power is the negated pack power, which already includes PV (#738).
        ac_power is preferred over the
        unreliable battery_power register; drivers without ac_power (no MPPT, so this
        sensor isn't created for them) fall back to their signed battery_power.
        """
        total = 0.0
        has_data = False
        for coordinator in self.coordinators:
            # Disconnected units keep stale ac_power/MPPT (merged dict, never expired).
            if not (coordinator.is_available and coordinator.data):
                continue
            data = coordinator.data
            ac = data.get("ac_power")
            if ac is not None:
                mppt_values = (
                    [
                        data.get(mk)
                        for mk in mppt_power_keys(coordinator)
                        if data.get(mk) is not None
                    ]
                    # Coordinators predating the topology setting retain the
                    # historical MPPT-inclusive calculation. Production Venus
                    # A/D coordinators set this explicitly from configuration.
                    if getattr(coordinator, "dc_pv_connected", True)
                    else []
                )
                # Only per-MPPT channels are added. An aggregate ``solar_power``
                # (Anker Solarbank 4) is not: there ac_power is the negated
                # pack power (register 10008), which already includes the PV
                # charging the cells, so adding it double-counts PV (#738).
                mppt = sum(mppt_values) if mppt_values else 0.0
                # Off-grid/backup output only draws from the cells in Backup Mode
                # (inverter_state == 4, grid down) or in off-grid mode. With the grid
                # present it's fed by passthrough, so counting it would inflate
                # discharge / eat charge.
                aco = self._cell_backup_port_w(coordinator)
                total += -ac - aco + mppt
                has_data = True
            else:
                battery_power = data.get("battery_power")
                if battery_power is not None:
                    total += battery_power
                    has_data = True
        if not has_data:
            return None
        return round(total, self.definition.get("precision", 0))

    def _calculate_system_soc(self) -> float | None:
        """Calculate capacity-weighted SOC across the automatically controlled batteries.

        A battery in manual mode is outside Omnibattery's control (cell balancing,
        winter storage), so its SOC would hide how much the controlled fleet has
        left (#693). Only when every battery is manual do they all count.
        """
        total_capacity = 0
        total_stored = 0
        socs = []

        automatic = [
            c for c in self.coordinators
            if not getattr(c, CONF_BATTERY_MANUAL_MODE_ENABLED, False)
        ]
        for coordinator in automatic or self.coordinators:
            if coordinator.data:
                soc = coordinator.data.get("battery_soc")
                if soc is None:
                    continue
                socs.append(soc)
                capacity = coordinator.data.get("battery_total_energy")
                if capacity is not None and capacity > 0:
                    total_capacity += capacity
                    total_stored += (soc / 100.0) * capacity

        if total_capacity <= 0:
            # Drivers without a hardware capacity (Zendure, Sessy) leave
            # battery_total_energy absent until the user configures it, which
            # used to make the whole system SOC unknown. Plain mean instead.
            if not socs:
                return None
            weighted_soc = sum(socs) / len(socs)
        else:
            weighted_soc = (total_stored / total_capacity) * 100
        decimals = [
            c.traits.soc_decimals
            for c in self.coordinators
            if c.traits.soc_decimals is not None
        ]
        precision = max(decimals) if decimals else self.definition.get("precision", 0)
        return round(weighted_soc, precision)

    def _cell_backup_port_w(self, coordinator) -> float:
        """Backup-port power the cells supply (+) or absorb (−), else 0.

        In Backup Mode, or always in off-grid mode: with no grid nothing passes
        through, and a grid-forming battery charging from its island reports
        Charge, not Backup.
        """
        # shortcut: off-grid counts every battery's backup port as cells; a support
        # battery whose grid port is on the island passes its port loads through,
        # so they would read as discharge. Upgrade if such a setup reports it.
        data = coordinator.data
        entry_data = getattr(getattr(self, "entry", None), "data", {})
        offgrid_active = bool(
            entry_data.get(CONF_OFFGRID_MODE_ENABLED, False)
            and entry_data.get(CONF_OFFGRID_POWER_SENSOR)
        )
        if offgrid_active or coordinator.driver.inverter_status(data) is InverterStatus.BACKUP:
            return data.get("ac_offgrid_power") or 0.0
        return 0.0

    def _battery_bus_power(self, coordinator) -> float | None:
        """AC-convention battery power, its backup port included when the cells feed it.

        Only on the ac_power path: delivered-AC and battery_power sources already
        cover the whole unit. Not for Home Consumption, whose off-grid meter is
        that port.
        """
        data = coordinator.data
        power = self._ac_convention_power(data)
        if (
            power is not None
            and data.get(DELIVERED_AC_POWER_KEY) is None
            and data.get("ac_power") is not None
        ):
            power += self._cell_backup_port_w(coordinator)
        return power

    @staticmethod
    def _ac_convention_power(data: dict) -> float | None:
        """Return battery power at the AC bus (charge negative, discharge positive).

        Three sources, most direct first. ``ac_delivered_power`` is the device's
        own AC port, published in ``battery_power`` convention by the drivers that
        can measure it. ``ac_power`` is the register Marstek exposes. Last is
        ``battery_power`` negated, which is *cell* power: on a battery with PV on
        its own DC bus it reads "charging" from the sun with nothing crossing the
        AC port, so using it here bills the array to the house (issue #453).
        """
        delivered = data.get(DELIVERED_AC_POWER_KEY)
        if delivered is not None:
            return -delivered
        power = data.get("ac_power")
        if power is not None:
            return power
        battery_power = data.get("battery_power")
        if battery_power is not None:
            return -battery_power
        return None

    def _calculate_total_charge_power(self) -> float | None:
        """Calculate total charge power across all batteries.

        Charge power is negative in ac_power, so we sum only negative values and return absolute value.
        """
        total_power = 0
        has_data = False

        for coordinator in self.coordinators:
            # Disconnected units keep a stale ac_power (merged dict, never expired).
            if coordinator.is_available and coordinator.data:
                power = self._battery_bus_power(coordinator)
                if power is not None:
                    # Only count negative values (charging)
                    if power < 0:
                        total_power += abs(power)
                        has_data = True

        if not has_data:
            return 0  # Return 0 instead of None when not charging

        return round(total_power, self.definition.get("precision", 0))

    def _calculate_total_discharge_power(self) -> float | None:
        """Calculate total discharge power across all batteries.

        Discharge power is positive in ac_power, so we sum only positive values.
        """
        total_power = 0
        has_data = False
        ac_powers = []  # For debug logging

        for coordinator in self.coordinators:
            # Disconnected units keep a stale ac_power (merged dict, never expired).
            if coordinator.is_available and coordinator.data:
                power = self._battery_bus_power(coordinator)
                if power is not None:
                    ac_powers.append(f"{coordinator.name}={power}W")
                    # Only count positive values (discharging)
                    if power > 0:
                        total_power += power
                        has_data = True

        # Debug logging to see what's being summed
        if DEBUG_POLL_SENSOR_VALUES and ac_powers:
            _LOGGER.debug(
                "System discharge power calculation: %s -> total=%sW",
                ", ".join(ac_powers),
                total_power,
            )

        if not has_data:
            return 0  # Return 0 instead of None when not discharging

        return round(total_power, self.definition.get("precision", 0))

    def _calculate_total_energy(self) -> float | None:
        """Calculate total energy capacity across all batteries (sum of battery_total_energy sensors)."""
        total_energy = 0
        has_data = False
        
        for coordinator in self.coordinators:
            if coordinator.data:
                # Get the battery_total_energy sensor value
                energy = coordinator.data.get("battery_total_energy")
                if energy is not None:
                    total_energy += energy
                    has_data = True
        
        if not has_data:
            return None
        
        return round(total_energy, self.definition.get("precision", 2))

    def _calculate_total_stored_energy(self) -> float | None:
        """Calculate total stored energy across all batteries (calculated from SOC and total_energy)."""
        total_stored = 0
        has_data = False
        
        for coordinator in self.coordinators:
            if coordinator.data:
                soc = coordinator.data.get("battery_soc")
                total_energy = coordinator.data.get("battery_total_energy")
                
                if soc is not None and total_energy is not None:
                    # Stored energy = (SOC / 100) * Total Energy
                    stored_energy = (soc / 100.0) * total_energy
                    total_stored += stored_energy
                    has_data = True
        
        if not has_data:
            return None
        
        return round(total_stored, self.definition.get("precision", 3))
    
    def _complete_daily_sum(self, today: str) -> float | None:
        """Return the sum only when every source belongs to the current day."""
        if self._daily_source_key is None:
            return None

        total_energy = 0.0
        reset_key = f"{self._daily_source_key}_reset_date"
        for coordinator in self.coordinators:
            data = coordinator.data
            if not data or data.get(reset_key) != today:
                return None
            energy = data.get(self._daily_source_key)
            try:
                value = float(energy)
            except (TypeError, ValueError):
                return None
            if value < 0:
                return None
            total_energy += value

        return round(total_energy, self.definition.get("precision", 2))

    def _refresh_daily_value(self) -> None:
        """Accept complete monotonic sums, resetting only on a local-day change."""
        today = dt_util.now().date().isoformat()
        if today != self._daily_reset_date:
            self._daily_reset_date = today
            self._daily_value = 0.0

        candidate = self._complete_daily_sum(today)
        if candidate is None:
            return
        if self._daily_value is None or candidate >= self._daily_value:
            self._daily_value = candidate
            return

        _LOGGER.debug(
            "Ignoring same-day decrease for %s: %.2f -> %.2f",
            self.entity_id,
            self._daily_value,
            candidate,
        )

    @property
    def extra_state_attributes(self):
        """Expose diagnostics for restored daily values and home estimates."""
        attributes = {}
        if self._daily_source_key is not None:
            attributes["reset_date"] = self._daily_reset_date

        if self.definition["key"] == "home_consumption":
            raw_balance = self._home_consumption_raw_balance
            if raw_balance is not None:
                attributes["raw_balance_w"] = raw_balance
            attributes["balance_quality"] = self._home_consumption_quality

        return attributes or None

    def _read_power_w(self, entity_id: str) -> float | None:
        """Read a power entity and return its value in Watts, or None if unusable."""
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            return None
        unit = state.attributes.get("unit_of_measurement", "W")
        return value * 1000.0 if unit == "kW" else value

    def _calculate_home_consumption(self) -> float | None:
        """Calculate instantaneous household consumption (W).

        Derived from the energy balance at the AC bus:
            home = grid + sum(ac_power) + external_solar
        DC-coupled PV (MPPT) does not appear here: it is already netted into each
        battery's ac_power at the inverter. Mirrors the panel's flow derivation.
        """
        data = self.entry.data

        offgrid_active = bool(
            data.get(CONF_OFFGRID_MODE_ENABLED, False)
            and data.get(CONF_OFFGRID_POWER_SENSOR)
        )
        grid_eid = (
            data.get(CONF_OFFGRID_POWER_SENSOR)
            if offgrid_active
            else data.get("consumption_sensor")
        )
        grid_w = self._read_power_w(grid_eid) if grid_eid else None
        if grid_w is None:
            return None
        meter_inverted = (
            data.get(CONF_OFFGRID_METER_INVERTED, False)
            if offgrid_active
            else data.get(CONF_METER_INVERTED, False)
        )
        if meter_inverted:
            grid_w = -grid_w
        total = grid_w
        for coordinator in self.coordinators:
            # Skip a disconnected battery: its ac_power stays frozen at the last
            # poll (coordinator.data is merged, never expired), so a unit that
            # dropped mid-discharge would keep adding a phantom contribution while
            # the grid meter already shows its load — double-counting it here.
            if coordinator.is_available and coordinator.data:
                # Registerless drivers (e.g. Zendure) expose no ac_power; fall
                # back to −battery_power so their discharge is not dropped from
                # the home total (mirrors the charge/discharge aggregates).
                ac = self._ac_convention_power(coordinator.data)
                if ac is not None:
                    total += ac

        solar_eid = data.get(CONF_SOLAR_PRODUCTION_SENSOR)
        if solar_eid:
            solar_w = self._read_power_w(solar_eid)
            if solar_w is not None:
                total += solar_w

        raw_balance = round(total, self.definition.get("precision", 0))
        self._home_consumption_raw_balance = raw_balance

        # A negative or implausibly small household load is normally caused by
        # independently polled grid/solar/battery values being sampled at
        # different instants while the batteries are charging. Keep the last
        # coherent estimate as a numeric display value instead of turning a
        # transient mismatch into 0 W or unknown. The consumption tracker has
        # its own strict validation and will not integrate this held value.
        if home_balance_is_suspicious(
            total,
            battery_charging=has_battery_charging(self.coordinators),
            last_valid_w=self._last_valid_home_consumption,
        ):
            last_value = self._last_valid_home_consumption
            last_at = self._last_valid_home_consumption_at
            if last_value is not None and last_at is not None:
                held_s = (dt_util.utcnow() - last_at).total_seconds()
                if held_s >= 0:
                    self._home_consumption_quality = "held_last_valid"
                    _LOGGER.debug(
                        "Holding last valid home consumption %.0f W for %.1f s "
                        "after suspicious balance %.0f W",
                        last_value,
                        held_s,
                        raw_balance,
                    )
                    return last_value

            self._home_consumption_quality = "invalid_balance"
            return None

        value = round(total, self.definition.get("precision", 0))
        if value <= 0:
            self._home_consumption_quality = "invalid_balance"
            return None

        self._last_valid_home_consumption = value
        self._last_valid_home_consumption_at = dt_util.utcnow()
        self._home_consumption_quality = "calculated"
        return value

    @property
    def device_info(self):
        """Return device information for the system."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        # Available if at least one coordinator has data
        return self._follows_the_meter or any(
            coordinator.data is not None for coordinator in self.coordinators
        )


class SystemAlarmSensor(SensorEntity):
    """System-level alarm sensor that aggregates fault/alarm status across all batteries.

    State: "OK" when no active alarms or faults.
           "Warning" when one or more alarm bits are set but no fault bits.
           "Fault" when one or more fault bits are set on any battery.

    The extra_state_attributes dict exposes per-battery active alarm/fault labels so
    the user can see which battery is affected and what the condition is.
    """

    _attr_has_entity_name = True
    _attr_unique_id = "marstek_venus_system_alarm_status"
    _attr_translation_key = "system_alarm_status"
    _attr_icon = "mdi:bell-alert"
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinators: list[MarstekVenusDataUpdateCoordinator]) -> None:
        """Initialize the system alarm sensor."""
        self.coordinators = coordinators
        self.entity_id = system_entity_id("sensor", "alarm_status")

        for coordinator in coordinators:
            coordinator.async_add_listener(self._handle_coordinator_update)

    def _handle_coordinator_update(self) -> None:
        # See MarstekVenusAggregateSensor: guard the disabled-entity case where
        # hass is None to avoid breaking the coordinator listener-notify loop.
        if self.hass is None:
            return
        self.async_write_ha_state()

    @property
    def native_value(self) -> str:
        """Return overall alarm state across all batteries."""
        any_fault = False
        any_alarm = False
        for coordinator in self.coordinators:
            if not coordinator.data:
                continue
            for alarm in coordinator.driver.active_alarms(coordinator.data):
                if alarm.kind == "fault":
                    any_fault = True
                else:
                    any_alarm = True
        if any_fault:
            return "Fault"
        if any_alarm:
            return "Warning"
        return "OK"

    @property
    def extra_state_attributes(self) -> dict:
        """Return per-battery active alarm and fault descriptions."""
        attrs: dict = {}
        for coordinator in self.coordinators:
            if not coordinator.data:
                continue
            active: list[str] = [
                f"[{alarm.kind.capitalize()}] {alarm.description}"
                for alarm in coordinator.driver.active_alarms(coordinator.data)
                if alarm.description
            ]
            if active:
                attrs[coordinator.name] = active
        return attrs

    @property
    def device_info(self):
        """Attach to the system device."""
        return {
            "identifiers": {(DOMAIN, "marstek_venus_system")},
            "name": "Omnibattery System",
            "manufacturer": "Omnibattery",
            "model": "Multi-Battery System",
        }


def _system_device_info() -> dict:
    """Return device information for the system."""
    return {
        "identifiers": {(DOMAIN, "marstek_venus_system")},
        "name": "Omnibattery System",
        "manufacturer": "Omnibattery",
        "model": "Multi-Battery System",
    }


_DIRECTIONAL_ENERGY_SPECS = {
    "grid_to_battery": ("grid_to_battery_energy", "mdi:transmission-tower-import"),
    "solar_to_battery": ("solar_to_battery_energy", "mdi:solar-power"),
    "battery_to_home": ("battery_to_home_energy", "mdi:home-battery"),
    "battery_to_grid": ("battery_to_grid_energy", "mdi:transmission-tower-export"),
}

_DIRECTIONAL_POWER_SPECS = {
    "grid_to_battery": ("grid_to_battery_power", "mdi:transmission-tower-import"),
    "solar_to_battery": ("solar_to_battery_power", "mdi:solar-power"),
    "battery_to_home": ("battery_to_home_power", "mdi:home-battery"),
    "battery_to_grid": ("battery_to_grid_power", "mdi:transmission-tower-export"),
}


class DirectionalEnergySensor(SensorEntity):
    """Cumulative directional battery energy (kWh) for Home Assistant's Energy dashboard."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = "kWh"
    _attr_suggested_display_precision = 2
    _attr_should_poll = True

    def __init__(self, tracker: DirectionalEnergyTracker, flow: str) -> None:
        """Initialize a directional energy sensor."""
        self._tracker = tracker
        self._flow = flow
        key, self._attr_icon = _DIRECTIONAL_ENERGY_SPECS[flow]
        self._attr_translation_key = f"system_{key}"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
        self.entity_id = system_entity_id("sensor", key)

    @property
    def native_value(self) -> float:
        """Return cumulative energy for this flow in kWh."""
        return round(self._tracker.totals[self._flow], 3)

    @property
    def device_info(self) -> dict:
        """Return device information for the system."""
        return _system_device_info()


class DirectionalPowerSensor(SensorEntity):
    """Live instantaneous directional battery power (W, never negative)."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "W"
    _attr_suggested_display_precision = 0
    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, controller, flow: str) -> None:
        """Initialize a directional power sensor."""
        self._hass = hass
        self._controller = controller
        self._flow = flow
        key, self._attr_icon = _DIRECTIONAL_POWER_SPECS[flow]
        self._attr_translation_key = f"system_{key}"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
        self.entity_id = system_entity_id("sensor", key)

    async def async_added_to_hass(self) -> None:
        """Publish on every battery refresh, like the other system power sensors."""
        await super().async_added_to_hass()
        for coordinator in self._controller.coordinators:
            self.async_on_remove(coordinator.async_add_listener(self.async_write_ha_state))

    @property
    def native_value(self) -> int | None:
        """Return instantaneous non-negative power for this flow in W."""
        flows = read_directional_power_w(self._hass, self._controller)
        if flows is None:
            return None
        return max(0, round(getattr(flows, self._flow)))

    @property
    def device_info(self) -> dict:
        """Return device information for the system."""
        return _system_device_info()
