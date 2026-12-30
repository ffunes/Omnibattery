"""Calculated sensors for the Omnibattery integration."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from ..const import DOMAIN, EFFICIENCY_SENSOR_DEFINITIONS, STORED_ENERGY_SENSOR_DEFINITIONS, CYCLE_SENSOR_DEFINITIONS
from ..energy import (
    BACKUP_DAILY_CHARGING_ENERGY_KEY,
    BACKUP_DAILY_DISCHARGING_ENERGY_KEY,
    effective_total_charging_energy,
    effective_total_discharging_energy,
)

# Daily sensors add today's software-integrated backup leg of their lifetime source.
_BACKUP_DAILY_KEYS = {
    "total_discharging_energy": BACKUP_DAILY_DISCHARGING_ENERGY_KEY,
    "total_charging_energy": BACKUP_DAILY_CHARGING_ENERGY_KEY,
}
from ..drivers.base import (
    AC_PORT_POWER_KEY,
    BATTERY_DC_POWER_KEY,
    DELIVERED_AC_POWER_KEY,
    mppt_power_keys,
)
from ..infra.coordinator import MarstekVenusDataUpdateCoordinator
from ..infra.entity_naming import english_entity_id
from ..tracking.backfill import local_day_bounds

# Skip integration across gaps larger than this (stalled coordinator / sensor
# offline) so a resumed update can't dump one giant energy block.
_MAX_INTEGRATION_GAP_S = 600.0

# Only sample the dual-plane efficiency (vA/vD) while PV is not feeding the
# cells: above this MPPT total the AC port no longer equals the battery's own
# conversion leg, so the AC/DC comparison would be contaminated.
_MPPT_ZERO_W = 10.0

# Ignore samples where either plane is near idle: standby self-consumption and
# zero-crossings carry no useful conversion information and would just add noise.
_MIN_POWER_W = 20.0

# A dual-plane leg is trusted once its smaller bucket reaches this (#1020). One
# mis-booked 1.5 s poll at a few kW is a few Wh, well under 1 % of it, and the
# 4-decimal restore of the buckets becomes negligible.
_MIN_LEG_KWH = 1.0

# Battery-side counters move in 0.1 kWh steps: a leg measured against them needs
# this much before one step is ~2 % of it (#706).
_MIN_COUNTER_KWH = 5.0

# Marks buckets measured at the AC port. The ones 2.0.0 stored for Anker compared
# 10008 with itself (~100 %) and must not be restored (#706), nor the 2.0.1b1
# ones, which booked a Max AC's charge as discharge (#1010). Bumped for every SKU:
# at restore the SKU, and so whether it has PV, may not be known yet.
_PORT_METHOD = "ac_port_v2"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the calculated sensor platform."""
    coordinators: list[MarstekVenusDataUpdateCoordinator] = hass.data[DOMAIN][entry.entry_id]["coordinators"]
    entities = []
    for coordinator in coordinators:
        for definition in EFFICIENCY_SENSOR_DEFINITIONS:
            entities.append(MarstekVenusEfficiencySensor(coordinator, definition))
        for definition in STORED_ENERGY_SENSOR_DEFINITIONS:
            entities.append(MarstekVenusStoredEnergySensor(coordinator, definition))
        for definition in CYCLE_SENSOR_DEFINITIONS:
            entities.append(MarstekVenusCycleSensor(coordinator, definition))
    async_add_entities(entities)


class MarstekVenusEfficiencySensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Representation of a Marstek Venus efficiency sensor."""

    # Unit that meters its own AC port (Anker 10208, #706).
    _port_metered = False

    # #1144: the buckets move on every poll, one attributes row each. Restoring
    # them reads Home Assistant's restore store, not the Recorder.
    _unrecorded_attributes = frozenset({
        "charge_ac_kwh", "charge_dc_kwh", "discharge_ac_kwh", "discharge_dc_kwh",
        "stored_kwh",
    })

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the efficiency sensor."""
        super().__init__(coordinator)
        self.definition = definition

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_should_poll = False
        self._dependency_keys = definition["dependency_keys"]
        # On DC-coupled-PV units the AC-side hardware energy counters can't see
        # PV charging the cells, so their round-trip ratio runs >100%. For those
        # units measure the real inverter loss directly while PV is idle (MPPT=0):
        # the AC port (ac_power) and the DC battery terminal (battery_power) are
        # two independent planes whose difference is the conversion loss. Each leg
        # is the ratio of two simultaneous power readings, so unlike a cumulative
        # charge/discharge ratio it has no SoC-endpoint dependence and can't blow
        # up on partial cycles. AC-only models, including Anker Max/XE, keep the
        # accurate hardware counters; only capabilities marked as independent PV
        # use integration.
        capabilities = getattr(coordinator, "capabilities", None)
        self._port_metered = bool(getattr(capabilities, "ac_port_metered", False))
        self._integrate_mode = bool(
            (
                getattr(capabilities, "has_mppt_pv", False)
                or getattr(capabilities, "has_solar_telemetry", False)
            )
            and getattr(capabilities, "independent_power_planes", True)
            and not self._port_metered
        )
        # Energy on each plane, split by direction (kWh), MPPT=0 windows only.
        self._charge_ac_kwh = 0.0      # AC drawn while charging the cells
        self._charge_dc_kwh = 0.0      # DC stored while charging the cells
        self._discharge_ac_kwh = 0.0   # AC delivered while discharging
        self._discharge_dc_kwh = 0.0   # DC extracted while discharging
        self._last_mono: float | None = None
        # AC-port mode: SOC change booked between samples (units without PV), and
        # the last SOC / counters seen.
        self._stored_kwh = 0.0
        self._last_soc = None
        self._last_counters = None
        # Lets the controller read the integrated legs (not in coordinator.data).
        coordinator.efficiency_sensor = self

    def _leg_efficiencies(self):
        """Return (charge_eff, discharge_eff); a leg is None until trustworthy."""
        def leg(out_kwh, in_kwh):
            # Enough energy, and no more out of the conversion than went in (#1020).
            return out_kwh / in_kwh if _MIN_LEG_KWH <= out_kwh <= in_kwh else None

        return (
            leg(self._charge_dc_kwh, self._charge_ac_kwh),
            leg(self._discharge_ac_kwh, self._discharge_dc_kwh),
        )

    @property
    def native_value(self):
        """Return round-trip efficiency (%)."""
        if self._port_metered:
            return self._port_round_trip()
        if self._integrate_mode:
            charge_eff, discharge_eff = self._leg_efficiencies()
            # A DC-coupled-PV unit (Venus A/D) charges its cells through the
            # MPPT, not the AC port, so the charge leg only samples during the
            # rare AC grid-charge windows — most installs never measure it and
            # round-trip would sit at "unknown" forever. The inverter's AC<->DC
            # conversion is near-symmetric, so when only one leg has been seen
            # estimate the round trip from it; the real product takes over as
            # soon as both legs exist. Per-leg attributes flag which is which.
            if charge_eff is None and discharge_eff is None:
                return None
            charge_eff = charge_eff if charge_eff is not None else discharge_eff
            discharge_eff = discharge_eff if discharge_eff is not None else charge_eff
            return round(charge_eff * discharge_eff * 100, 2)

        if self.coordinator.data is None:
            return None

        charge_energy = self.coordinator.data.get(self._dependency_keys["charge"], 0)
        if self._dependency_keys["charge"] == "total_charging_energy":
            charge_energy = effective_total_charging_energy(self.coordinator.data) or 0
        if self._dependency_keys["discharge"] == "total_discharging_energy":
            discharge_energy = effective_total_discharging_energy(
                self.coordinator.data
            ) or 0
        else:
            discharge_energy = self.coordinator.data.get(
                self._dependency_keys["discharge"], 0
            )

        if charge_energy <= 0:
            return None

        # Hardware lifetime counters are normally a reliable round-trip
        # measurement. Some devices, however, can expose charge and discharge
        # counters with different historical baselines. A ratio above 100% is
        # physically impossible: report unknown rather than a made-up 100%.
        ratio = discharge_energy / charge_energy
        if ratio > 1.0:
            return None
        return round(ratio * 100, 2)

    def _port_has_pv(self) -> bool:
        # Read per sample: the SKU, and so whether it has PV, can be learnt after setup.
        return bool(getattr(self.coordinator.capabilities, "has_solar_telemetry", False))

    def _port_round_trip(self):
        """Round trip (%) measured at the AC port (#706), None until trustworthy.

        Without PV every kWh in and out crosses the port, so their ratio is the
        round trip, less the standby AC Power reads as 0 W; the SOC change
        settles the endpoints. With
        PV the panels also charge the cells, so each leg compares the port with
        the battery-side counters while PV is idle.
        """
        if self._port_has_pv():
            charge = (
                self._charge_dc_kwh / self._charge_ac_kwh
                if self._charge_dc_kwh >= _MIN_COUNTER_KWH and self._charge_ac_kwh > 0
                else None
            )
            discharge = (
                self._discharge_ac_kwh / self._discharge_dc_kwh
                if self._discharge_dc_kwh >= _MIN_COUNTER_KWH
                else None
            )
            if charge is None and discharge is None:
                return None
            # As in the dual-plane mode, one leg stands in for the other until
            # both are measured (charge needs a grid charge with PV idle).
            charge = charge if charge is not None else discharge
            discharge = discharge if discharge is not None else charge
            ratio = charge * discharge
        else:
            capacity = (self.coordinator.data or {}).get("battery_total_energy") or 0
            # Wait for a battery's worth of charge, so SOC steps are small against it.
            if capacity <= 0 or self._charge_ac_kwh < capacity:
                return None
            ratio = (self._discharge_ac_kwh + self._stored_kwh) / self._charge_ac_kwh
        # Outside (0, 100 %] means a wrong sign or a counter fault: unknown, not 100 %.
        return round(ratio * 100, 2) if 0 < ratio <= 1.0 else None

    @property
    def extra_state_attributes(self):
        """Expose per-leg efficiency and integrated energy (vA/vD and AC-port units).

        The energy buckets survive restarts; the leg efficiencies give partial
        visibility before a full round trip (e.g. a unit that only discharges at
        night surfaces its discharge efficiency while round-trip stays None).
        """
        # #1144: 0.01 kWh steps. At 0.0001 a bucket changed on every poll, and
        # every attribute change is a new state in the history.
        if self._port_metered:
            return {
                "method": _PORT_METHOD,
                "charge_ac_kwh": round(self._charge_ac_kwh, 2),
                "discharge_ac_kwh": round(self._discharge_ac_kwh, 2),
                "charge_dc_kwh": round(self._charge_dc_kwh, 2),
                "discharge_dc_kwh": round(self._discharge_dc_kwh, 2),
                "stored_kwh": round(self._stored_kwh, 2),
            }
        if not self._integrate_mode:
            return None
        charge_eff, discharge_eff = self._leg_efficiencies()
        return {
            "charge_efficiency": round(charge_eff * 100, 2) if charge_eff is not None else None,
            "discharge_efficiency": round(discharge_eff * 100, 2) if discharge_eff is not None else None,
            "charge_ac_kwh": round(self._charge_ac_kwh, 2),
            "charge_dc_kwh": round(self._charge_dc_kwh, 2),
            "discharge_ac_kwh": round(self._discharge_ac_kwh, 2),
            "discharge_dc_kwh": round(self._discharge_dc_kwh, 2),
        }

    async def async_added_to_hass(self) -> None:
        """Restore integrated energy counters on startup."""
        await super().async_added_to_hass()
        if not (self._integrate_mode or self._port_metered):
            return
        last = await self.async_get_last_state()
        if last is None:
            return
        if self._port_metered and last.attributes.get("method") != _PORT_METHOD:
            return  # buckets from before the AC-port measure (#706): start over
        try:
            self._charge_ac_kwh = float(last.attributes.get("charge_ac_kwh") or 0.0)
            self._charge_dc_kwh = float(last.attributes.get("charge_dc_kwh") or 0.0)
            self._discharge_ac_kwh = float(last.attributes.get("discharge_ac_kwh") or 0.0)
            self._discharge_dc_kwh = float(last.attributes.get("discharge_dc_kwh") or 0.0)
            self._stored_kwh = float(last.attributes.get("stored_kwh") or 0.0)
        except (TypeError, ValueError):
            pass

    @callback
    def _handle_coordinator_update(self) -> None:
        """Integrate terminal power on each coordinator update, then write state."""
        self._accumulate()
        super()._handle_coordinator_update()

    def _accumulate(self) -> None:
        """Integrate AC- and DC-plane energy by direction, while PV is idle."""
        if self._port_metered:
            self._accumulate_port()
            return
        if not self._integrate_mode:
            return
        data = self.coordinator.data
        if not data:
            return
        battery = data.get("battery_power")  # DC terminal, + charge / - discharge
        dc = data.get(BATTERY_DC_POWER_KEY)  # drivers whose battery_power is AC-side
        if dc is not None:
            battery = dc
        ac = data.get("ac_power")            # AC port, opposite sign to battery
        if ac is None:
            # Registerless drivers with PV (Hoymiles 4020 X) have no ac_power
            # register but do measure their own AC port. Without this the whole
            # dual-plane leg never samples and efficiency stays unknown forever.
            delivered = data.get(DELIVERED_AC_POWER_KEY)
            ac = None if delivered is None else -delivered
        if battery is None or ac is None:
            return
        if getattr(
            getattr(self.coordinator, "capabilities", None), "has_mppt_pv", False
        ):
            solar = sum(
                v
                for k in mppt_power_keys(self.coordinator)
                if (v := data.get(k)) is not None
            )
        else:
            solar = data.get("solar_power") or 0.0

        now = time.monotonic()
        last = self._last_mono
        self._last_mono = now
        # First sample (fresh start or post-restart): seed the timer, accumulate
        # nothing — monotonic resets across restarts, so this also skips downtime.
        if last is None:
            return
        # PV feeding the cells, or either plane near idle: skip but keep the timer
        # current so the next valid sample doesn't integrate the skipped span.
        if solar > _MPPT_ZERO_W or abs(battery) < _MIN_POWER_W or abs(ac) < _MIN_POWER_W:
            return
        dt = now - last
        if dt <= 0 or dt > _MAX_INTEGRATION_GAP_S:
            return
        hours = dt / 3600.0
        ac_kwh = abs(ac) * hours / 1000.0
        dc_kwh = abs(battery) * hours / 1000.0
        if battery > 0:  # charging the cells: AC drawn in, DC stored
            self._charge_ac_kwh += ac_kwh
            self._charge_dc_kwh += dc_kwh
        else:            # discharging the cells: DC extracted, AC delivered
            self._discharge_ac_kwh += ac_kwh
            self._discharge_dc_kwh += dc_kwh

    def _accumulate_port(self) -> None:
        """Integrate the AC port by direction (#706); with PV, the counters as DC side."""
        data = self.coordinator.data
        if not data:
            return
        has_pv = self._port_has_pv()
        # Without PV, AC Power (10008) is the port: within 1 % of a MID meter
        # (#706), while 10208 stays positive as a Max AC charges (#1010).
        ac = data.get(AC_PORT_POWER_KEY if has_pv else "ac_power")  # +out / -in
        soc = data.get("battery_soc")
        counters = (data.get("total_charging_energy"), data.get("total_discharging_energy"))
        now = time.monotonic()
        # Every baseline moves on every sample, so a skipped span is never booked.
        last, self._last_mono = self._last_mono, now
        last_soc, self._last_soc = self._last_soc, soc
        last_counters, self._last_counters = self._last_counters, counters
        if last is None or ac is None:
            return
        dt = now - last
        if dt <= 0 or dt > _MAX_INTEGRATION_GAP_S:
            return
        ac_kwh = abs(ac) * dt / 3_600_000.0
        if has_pv:
            # Panels feeding the cells (or unknown), or the battery or port idle:
            # standby draw would pile into the charge side with no counter step.
            solar = data.get("solar_power")
            battery = data.get("battery_power")
            if (
                solar is None or solar > _MPPT_ZERO_W
                or battery is None or abs(battery) < _MIN_POWER_W
                or abs(ac) < _MIN_POWER_W
            ):
                return
            if last_counters is None or None in counters or None in last_counters:
                return
            charged = counters[0] - last_counters[0]
            discharged = counters[1] - last_counters[1]
            # A reset, or a garbled 32-bit read far beyond what the port moved.
            if charged < 0 or discharged < 0 or charged + discharged > 0.2 + 2 * ac_kwh:
                return
            self._charge_dc_kwh += charged
            self._discharge_dc_kwh += discharged
        else:
            capacity = data.get("battery_total_energy")
            if soc is not None and last_soc is not None and capacity:
                self._stored_kwh += (soc - last_soc) / 100.0 * capacity
        if ac < 0:
            self._charge_ac_kwh += ac_kwh
        else:
            self._discharge_ac_kwh += ac_kwh

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class MarstekVenusStoredEnergySensor(CoordinatorEntity, SensorEntity):
    """Representation of a Marstek Venus stored energy sensor."""

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the stored energy sensor."""
        super().__init__(coordinator)
        self.definition = definition

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_should_poll = False
        self._dependency_keys = definition["dependency_keys"]

    @property
    def native_value(self):
        """Return the state of the stored energy sensor."""
        if self.coordinator.data is None:
            return None

        soc_key = self._dependency_keys["soc"]
        capacity_key = self._dependency_keys["capacity"]

        soc = self.coordinator.data.get(soc_key, 0)
        capacity = self.coordinator.data.get(capacity_key, 0)

        if capacity <= 0:
            return None

        stored_energy = (soc / 100) * capacity
        return round(stored_energy, 3)

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class MarstekVenusCycleSensor(CoordinatorEntity, SensorEntity):
    """Calculated battery cycle count."""

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the cycle count sensor."""
        super().__init__(coordinator)
        self.definition = definition

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_state_class = definition.get("state_class")
        self._attr_icon = definition.get("icon")
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_should_poll = False
        self._dependency_keys = definition["dependency_keys"]

    @property
    def native_value(self):
        """Return the driver's configured equivalent-cycle calculation."""
        if self.coordinator.data is None:
            return None

        if self._dependency_keys["discharge"] == "total_discharging_energy":
            discharge = effective_total_discharging_energy(
                self.coordinator.data
            ) or 0
        else:
            discharge = self.coordinator.data.get(
                self._dependency_keys["discharge"], 0
            )
        charge = self.coordinator.data.get(self._dependency_keys["charge"], 0)
        if self._dependency_keys["charge"] == "total_charging_energy":
            charge = effective_total_charging_energy(self.coordinator.data) or 0
        capacity = self.coordinator.data.get(self._dependency_keys["capacity"], 0)

        if not capacity or capacity <= 0:
            return None

        if getattr(self.coordinator.capabilities, "cycles_from_discharge_only", False):
            return round(discharge / capacity, 1)
        return round((discharge + charge) / 2 / capacity, 1)

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class MarstekVenusSolarPowerSensor(CoordinatorEntity, SensorEntity):
    """Total DC-coupled PV power for a Venus D/A unit: sum of its MPPT inputs."""

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the solar power sensor."""
        super().__init__(coordinator)
        self.definition = definition

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_should_poll = False
        self._mppt_keys = definition["dependency_keys"]["mppt"]

    @property
    def native_value(self):
        """Return the sum of this unit's MPPT power inputs (W)."""
        if self.coordinator.data is None:
            return None

        total = 0
        for key in self._mppt_keys:
            value = self.coordinator.data.get(key)
            if value is not None:
                total += value
        return round(total)

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


# Synthesised charge/discharge energy for drivers without hardware counters
# (Zendure). Reuses the Marstek register keys so the existing translations and
# dashboard cards apply unchanged.
SYNTHETIC_ENERGY_SENSOR_DEFINITIONS: list[dict] = [
    {"key": "total_charging_energy",         "direction": "charge",    "period": "total",
     "unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
     "precision": 2, "icon": "mdi:battery-plus-variant"},
    {"key": "total_discharging_energy",      "direction": "discharge", "period": "total",
     "unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
     "precision": 2, "icon": "mdi:battery-minus-variant"},
    {"key": "total_daily_charging_energy",   "direction": "charge",    "period": "daily",
     "unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
     "precision": 2, "icon": "mdi:battery-plus-variant"},
    {"key": "total_daily_discharging_energy","direction": "discharge", "period": "daily",
     "unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
     "precision": 2, "icon": "mdi:battery-minus-variant"},
]

# Daily energy derived from lifetime hardware counters. Anker reports accurate
# cumulative charge/discharge energy but has no registers that reset at midnight.
# Keep this separate from SyntheticEnergySensor: using hardware counter deltas is
# more accurate than integrating instantaneous power at poll cadence.
CUMULATIVE_DAILY_ENERGY_SENSOR_DEFINITIONS: list[dict] = [
    {"key": "total_daily_charging_energy", "source_key": "total_charging_energy",
     "unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
     "precision": 2, "icon": "mdi:battery-plus-variant"},
    {"key": "total_daily_discharging_energy", "source_key": "total_discharging_energy",
     "unit": "kWh", "device_class": "energy", "state_class": "total_increasing",
     "precision": 2, "icon": "mdi:battery-minus-variant"},
]


@dataclass
class _CumulativeDailyEnergyData(ExtraStoredData):
    """Persisted daily accumulator backed by a lifetime hardware counter."""

    kwh: float
    last_total: float | None
    reset_date: str

    def as_dict(self) -> dict:
        """Serialize for Home Assistant's restore-state store."""
        return {
            "kwh": self.kwh,
            "last_total": self.last_total,
            "reset_date": self.reset_date,
        }

    @classmethod
    def from_dict(cls, restored: dict) -> "_CumulativeDailyEnergyData | None":
        """Rebuild persisted state, rejecting incomplete or malformed data."""
        try:
            last_total = restored.get("last_total")
            return cls(
                kwh=float(restored["kwh"]),
                last_total=float(last_total) if last_total is not None else None,
                reset_date=str(restored["reset_date"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def update(
        self, total: float, today: str, max_step_kwh: float | None = None
    ) -> None:
        """Accumulate a lifetime-counter sample into the current local day."""
        if today != self.reset_date:
            # The first sample after midnight becomes the new baseline. During
            # normal operation this loses at most one cumulative-counter poll
            # interval (30 s); after a long offline period no exact split is possible.
            self.kwh = 0.0
            self.last_total = total
            self.reset_date = today
            return

        if self.last_total is None:
            self.last_total = total
            return

        delta = total - self.last_total
        self.last_total = total
        if 0 <= delta and (max_step_kwh is None or delta <= max_step_kwh):
            self.kwh += delta
        # A negative delta means the lifetime counter reset or wrapped. A step
        # above ``max_step_kwh`` is another counter, not energy (#621). Preserve
        # today's accumulated value and use the new reading as the next baseline.


def _legacy_daily_energy_value(last_state: State | None, today: str) -> float | None:
    """Return today's value from the daily-register entity this replaces.

    The Marstek migration keeps the entity ID but changes its implementation
    from a Modbus register sensor to a derived sensor. The old sensor has no extra
    restore data, so retain its last numeric state if Home Assistant recorded it
    today.  A state from an earlier local day must not leak into a new day's
    counter.
    """
    if last_state is None:
        return None
    if dt_util.as_local(last_state.last_updated).date().isoformat() != today:
        return None
    try:
        value = float(last_state.state)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _highest_daily_energy_value(states: list[State]) -> float | None:
    """Return the highest valid daily-counter value from recorder states."""
    values = []
    for state in states:
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            continue
        if value >= 0:
            values.append(value)
    return max(values, default=None)


class CumulativeDailyEnergySensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Daily charge/discharge energy derived from a lifetime hardware counter."""

    # #1144: unrounded, they move on every poll while the backup port is in use.
    _unrecorded_attributes = frozenset(
        {"backup_charging_energy", "backup_discharging_energy"}
    )

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the derived daily energy sensor."""
        super().__init__(coordinator)
        self.definition = definition
        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_suggested_display_precision = definition.get("precision")
        self._attr_should_poll = False

        self._key = definition["key"]
        self._source_key = definition["source_key"]
        self._precision = definition.get("precision", 2)
        self._energy_data = _CumulativeDailyEnergyData(
            kwh=0.0,
            last_total=None,
            reset_date=dt_util.now().date().isoformat(),
        )
        # CoordinatorEntity registers its listener before the asynchronous
        # RestoreEntity/Recorder recovery below finishes. Ignore callbacks in
        # that window so a reload cannot publish a transient zero.
        self._restore_complete = False

    async def async_added_to_hass(self) -> None:
        """Restore today's accumulator and cumulative-counter baseline."""
        await super().async_added_to_hass()
        stored = await self.async_get_last_extra_data()
        restored = _CumulativeDailyEnergyData.from_dict(stored.as_dict()) if stored else None
        today = dt_util.now().date().isoformat()
        restored_current_day = restored is not None and restored.reset_date == today
        if restored_current_day:
            self._energy_data = restored
        # On migration from a Marstek daily-register sensor there is no extra restore
        # payload: that sensor did not inherit RestoreEntity. A previous release
        # may also have persisted a small post-migration value before this
        # recovery runs. Read today's recorder history in either case and keep
        # the greater value: daily counters are monotonic within a day, so this
        # preserves the old reading plus any value already accumulated by the new
        # implementation while ignoring unavailable states and later zeroes.
        # A typed discharge restore stores the hardware-derived portion, while
        # the published state includes today's backup accumulator. Trust that
        # typed baseline so Recorder cannot fold the same backup kWh in twice.
        recovered_value = None
        if (
            not restored_current_day
            or self._source_key != "total_discharging_energy"
        ):
            recovered_value = await self._recover_daily_value_from_recorder(today)
            if recovered_value is None:
                recovered_value = _legacy_daily_energy_value(
                    await self.async_get_last_state(), today
                )
            if (
                recovered_value is not None
                and self._source_key == "total_discharging_energy"
            ):
                recovered_value = max(
                    0.0,
                    recovered_value - self._backup_daily_discharge_kwh(),
                )
        if recovered_value is not None and recovered_value > self._energy_data.kwh:
            self._energy_data = _CumulativeDailyEnergyData(
                recovered_value, self._energy_data.last_total, today
            )
        self._restore_complete = True
        self._publish_daily()

    async def _recover_daily_value_from_recorder(self, today: str) -> float | None:
        """Recover this entity's current-day state from Home Assistant Recorder."""
        backfill = getattr(
            self.coordinator,
            "_omnibattery_backfill_coordinator",
            None,
        )
        if backfill is not None:
            configured_timezone = getattr(
                getattr(self.hass, "config", None), "time_zone", None
            )
            local_tz = dt_util.get_time_zone(configured_timezone) or dt_util.UTC
            local_date = date.fromisoformat(today)
            start, end = local_day_bounds(
                local_date,
                local_tz,
                now=dt_util.now(),
            )
            token = backfill.new_token()
            states = await backfill.async_query(
                token,
                self.entity_id,
                start,
                end,
                block=f"daily_energy:{self.entity_id}",
                include_start_time_state=False,
            )
            if states is None:
                return None
            try:
                return _highest_daily_energy_value(states)
            finally:
                del states
        # Real setup always attaches the entry-owned coordinator before this
        # entity is created.  Without it there is no safe way to issue a
        # Recorder query without bypassing the entry's serialization and
        # cancellation guarantees.
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Consume the newest hardware total and publish the daily delta."""
        if not self._restore_complete:
            return
        self._accumulate()
        self._publish_daily()
        super()._handle_coordinator_update()

    def _accumulate(self) -> None:
        data = self.coordinator.data
        if not data:
            return
        raw_total = data.get(self._source_key)
        try:
            total = float(raw_total)
        except (TypeError, ValueError):
            return
        if total < 0:
            return
        # #621: a generic battery repointed from a daily counter to the lifetime
        # one booked the whole difference as today's energy.
        # shortcut: one reading more than twice the capacity ahead is dropped, so
        # two full cycles made while Home Assistant was down the same day are
        # lost too; compare the source entities instead if that ever matters.
        try:
            max_step_kwh = 2.0 * float(data.get("battery_total_energy"))
        except (TypeError, ValueError):
            max_step_kwh = None
        self._energy_data.update(
            total,
            dt_util.now().date().isoformat(),
            max_step_kwh if max_step_kwh and max_step_kwh > 0 else None,
        )

    def _publish_daily(self) -> None:
        """Make the derived key available to system aggregates and the panel."""
        if self.coordinator.data is not None:
            self.coordinator.data[self._key] = (
                self._energy_data.kwh + self._backup_daily_discharge_kwh()
            )
            self.coordinator.data[f"{self._key}_reset_date"] = (
                self._energy_data.reset_date
            )

    @property
    def native_value(self) -> float:
        """Return energy accumulated since local midnight."""
        return round(
            self._energy_data.kwh + self._backup_daily_discharge_kwh(),
            self._precision,
        )

    def _backup_daily_discharge_kwh(self) -> float:
        """Return today's software-integrated backup leg of the source counter."""
        backup_key = _BACKUP_DAILY_KEYS.get(getattr(self, "_source_key", None))
        if backup_key is None or self.coordinator.data is None:
            return 0.0
        try:
            value = float(self.coordinator.data.get(backup_key, 0.0))
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, value)

    @property
    def extra_restore_state_data(self) -> _CumulativeDailyEnergyData:
        """Persist raw precision and the last observed lifetime total."""
        return self._energy_data

    @property
    def extra_state_attributes(self):
        """Expose reset metadata useful when diagnosing daily totals."""
        attributes = {
            "reset_date": self._energy_data.reset_date,
            "source": self._source_key,
        }
        backup_key = _BACKUP_DAILY_KEYS.get(self._source_key)
        if (
            backup_key is not None
            and self.coordinator.data is not None
            and backup_key in self.coordinator.data
        ):
            leg = "discharging" if self._source_key == "total_discharging_energy" else "charging"
            attributes[f"backup_{leg}_energy"] = self._backup_daily_discharge_kwh()
        return attributes

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


@dataclass
class _SyntheticEnergyData(ExtraStoredData):
    """Raw accumulator persisted independently of the displayed state.

    The displayed state reads ``unavailable`` whenever the battery connection
    drops (frequent for Zendure's single connection). If a restart's last
    persisted *state* is non-numeric it can't be parsed back, which previously
    zeroed the lifetime total. This extra data is taken from the entity object
    at dump time, not the state string, so it survives an unavailable-at-
    shutdown and the total is never lost.
    """

    kwh: float
    reset_date: str | None

    def as_dict(self) -> dict:
        """Serialize for the restore-state store."""
        return {"kwh": self.kwh, "reset_date": self.reset_date}

    @classmethod
    def from_dict(cls, restored: dict) -> "_SyntheticEnergyData | None":
        """Rebuild from stored data, or None if it is malformed."""
        try:
            return cls(float(restored["kwh"]), restored.get("reset_date"))
        except (KeyError, TypeError, ValueError):
            return None


class SyntheticEnergySensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Charge/discharge energy (kWh) integrated from battery_power.

    For drivers without hardware energy counters (Zendure): the device reports no
    kWh, so the value is a Riemann sum of battery_power over time, signed by
    direction. One entity per (direction, period) — daily entities reset at local
    midnight, total entities accumulate for the device's lifetime. Persisted across
    restarts via RestoreEntity (state = kWh; a `reset_date` attribute drives the
    daily reset across a restart that straddles midnight). The integration is an
    estimate at poll cadence, not a metered value.
    """

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the synthetic energy sensor."""
        super().__init__(coordinator)
        self.definition = definition
        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_suggested_display_precision = definition.get("precision")
        self._attr_should_poll = False

        self._key = definition["key"]
        self._direction = definition["direction"]       # "charge" / "discharge"
        self._daily = definition["period"] == "daily"
        self._precision = definition.get("precision", 2)
        self._kwh = 0.0
        self._last_mono: float | None = None
        self._reset_date = dt_util.now().date() if self._daily else None
        # Per-serial backup so a delete + re-add reclaims the lifetime total.
        self._backup = None
        self._restored_from_entity = False
        self._backup_restore_done = False
        # See CumulativeDailyEnergySensor: coordinator callbacks may arrive
        # while RestoreEntity is still awaiting storage.
        self._restore_complete = False

    async def async_added_to_hass(self) -> None:
        """Restore the accumulated energy on startup.

        Prefer the typed extra data (immune to a non-numeric last state); fall
        back to the recorded state string for installs that predate it.
        """
        await super().async_added_to_hass()

        from ..synthetic_energy_backup import async_get_backup
        self._backup = await async_get_backup(self.hass)

        stored = await self.async_get_last_extra_data()
        data = _SyntheticEnergyData.from_dict(stored.as_dict()) if stored else None
        self._restored_from_entity = data is not None
        if data is not None:
            self._kwh = data.kwh
            stored_reset_date = data.reset_date
        else:
            # Legacy fallback. A non-numeric state (unavailable/unknown) leaves
            # the accumulator untouched rather than wiping a real lifetime total.
            last = await self.async_get_last_state()
            stored_reset_date = last.attributes.get("reset_date") if last else None
            if last is not None:
                try:
                    self._kwh = float(last.state)
                except (TypeError, ValueError):
                    pass

        if self._daily:
            today = dt_util.now().date()
            # A restart that straddled local midnight starts a fresh day.
            if stored_reset_date != today.isoformat():
                self._kwh = 0.0
            self._reset_date = today

        # No per-entity restore (deleted and re-added): reclaim the lifetime total
        # from the per-serial backup. The serial is normally already known here.
        self._maybe_restore_from_backup()

        # Seed the running total into coordinator.data immediately so the cycle /
        # efficiency sensors can read it before the first poll re-publishes it.
        self._restore_complete = True
        self._publish_total()

    @callback
    def _maybe_restore_from_backup(self) -> None:
        """Reclaim kWh from the per-serial backup once the serial is known.

        Skipped when a per-entity restore already supplied the total. The serial
        is set by the driver before this entity is added, so this normally runs
        in async_added_to_hass; a slow first poll can delay it, so
        _handle_coordinator_update retries. *Adds* to the live accumulator (rather
        than overwriting) so the few samples taken before the serial appeared are
        not lost. Runs at most once.
        """
        if self._backup_restore_done or self._restored_from_entity or self._backup is None:
            return
        serial = self.coordinator.driver.serial
        if not serial:
            return
        self._backup_restore_done = True
        saved = self._backup.get(serial, self._key)
        if saved is None:
            return
        # A daily counter only carries forward within the same local day.
        if self._daily and saved.get("reset_date") != self._reset_date.isoformat():
            return
        self._kwh += saved.get("kwh", 0.0)

    def _save_to_backup(self) -> None:
        """Mirror the running total into the per-serial backup (debounced)."""
        if self._backup is None:
            return
        serial = self.coordinator.driver.serial
        if not serial:
            return
        self._backup.set(
            serial,
            self._key,
            self._kwh,
            self._reset_date.isoformat() if self._reset_date else None,
        )

    def _publish_total(self) -> None:
        """Expose the running total in coordinator.data.

        The cycle and round-trip-efficiency sensors read coordinator.data, not
        this entity, so without this the synthesised totals stay invisible to
        them (cycles pinned at 0, efficiency at unknown). The coordinator mutates
        its data dict in place each poll, so the key persists between refreshes.
        """
        if self.coordinator.data is not None:
            self.coordinator.data[self._key] = self._kwh
            if self._daily and self._reset_date is not None:
                self.coordinator.data[f"{self._key}_reset_date"] = (
                    self._reset_date.isoformat()
                )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Integrate battery_power on each coordinator update, then write state."""
        if not self._restore_complete:
            return
        self._maybe_restore_from_backup()
        self._accumulate()
        self._publish_total()
        self._save_to_backup()
        super()._handle_coordinator_update()

    def _accumulate(self) -> None:
        """Add the energy moved since the last sample in this entity's direction."""
        data = self.coordinator.data
        now = time.monotonic()
        last = self._last_mono
        self._last_mono = now

        # Reset daily counters at local midnight regardless of battery activity.
        if self._daily:
            today = dt_util.now().date()
            if today != self._reset_date:
                self._kwh = 0.0
                self._reset_date = today

        # An unreachable battery keeps its last power: it would count for ever.
        if not data or not self.coordinator.is_available:
            return
        battery = data.get("battery_power")  # signed: + charge / - discharge
        if battery is None or last is None:
            return
        dt = now - last
        if dt <= 0 or dt > _MAX_INTEGRATION_GAP_S:
            return
        kwh = abs(battery) * (dt / 3600.0) / 1000.0
        if self._direction == "charge" and battery > 0:
            self._kwh += kwh
        elif self._direction == "discharge" and battery < 0:
            self._kwh += kwh

    @property
    def native_value(self) -> float:
        """Return the accumulated energy (kWh)."""
        return round(self._kwh, self._precision)

    @property
    def extra_restore_state_data(self) -> _SyntheticEnergyData:
        """Persist the raw accumulator so it survives an unavailable shutdown."""
        return _SyntheticEnergyData(
            self._kwh,
            self._reset_date.isoformat() if self._reset_date else None,
        )

    @property
    def extra_state_attributes(self):
        """Expose the daily reset date so a restart can detect a day rollover."""
        if not self._daily:
            return None
        return {"reset_date": self._reset_date.isoformat()}

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class SyntheticCapacitySensor(CoordinatorEntity, SensorEntity):
    """Nominal battery capacity (kWh) for drivers without energy counters.

    Marstek exposes battery_total_energy as a register sensor; Zendure has no such
    register, so the coordinator injects the user-set capacity into data instead.
    This entity surfaces that value under the same translation_key so the panel,
    more-info and aggregate sensors see it like a register-backed battery.
    """

    def __init__(self, coordinator: MarstekVenusDataUpdateCoordinator) -> None:
        """Initialize the capacity sensor."""
        super().__init__(coordinator)
        self._attr_has_entity_name = True
        self._attr_translation_key = "battery_total_energy"
        self._attr_unique_id = f"{coordinator.device_key}_battery_total_energy"
        self.entity_id = english_entity_id("sensor", coordinator.name, "battery_total_energy")
        self._attr_device_class = "energy"
        self._attr_state_class = "total"
        self._attr_native_unit_of_measurement = "kWh"
        self._attr_should_poll = False

    @property
    def native_value(self):
        """Return the user-set capacity injected by the coordinator (None if unset)."""
        if self.coordinator.data is None:
            return None
        capacity = self.coordinator.data.get("battery_total_energy")
        return capacity if capacity and capacity > 0 else None

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class PackFieldSensor(CoordinatorEntity, SensorEntity):
    """Per-pack telemetry sensor (one per pack × field).

    The driver pre-scales packData[] into pack{N}_{suffix} keys; this entity reads
    one of them. Uses a plain name (not a translation key) so per-pack entities
    need no translations. The SoC field also exposes the pack's serial / model /
    state as attributes so heterogeneous packs can be told apart.
    """

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, pack_index: int, spec: dict
    ) -> None:
        """Initialize. pack_index is 1-based; spec is a PACK_FIELD_SPECS entry."""
        super().__init__(coordinator)
        self._pack_index = pack_index
        self._spec = spec
        self._key = f"pack{pack_index}_{spec['suffix']}"
        self._attr_has_entity_name = True
        self._attr_name = f"Pack {pack_index} {spec['name']}"
        self._attr_unique_id = f"{coordinator.device_key}_{self._key}"
        self.entity_id = english_entity_id("sensor", coordinator.name, self._key)
        self._attr_native_unit_of_measurement = spec.get("unit")
        self._attr_device_class = spec.get("device_class")
        self._attr_state_class = "measurement"
        self._attr_icon = spec.get("icon")
        self._attr_suggested_display_precision = spec.get("precision")
        self._attr_should_poll = False

    @property
    def native_value(self):
        """Return this pack field's current value."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get(self._key)

    @property
    def extra_state_attributes(self):
        """On the SoC sensor, surface the pack's serial / model / state."""
        if self._spec["suffix"] != "soc" or self.coordinator.data is None:
            return None
        attrs = {}
        for label, suffix in (("serial_number", "sn"), ("model", "model"), ("state", "state")):
            value = self.coordinator.data.get(f"pack{self._pack_index}_{suffix}")
            if value is not None:
                attrs[label] = value
        return attrs or None

    @property
    def device_info(self):
        """Return device information (same device as the battery)."""
        return self.coordinator.battery_device_info


class MarstekVenusBatteryCellPowerSensor(CoordinatorEntity, SensorEntity):
    """True battery cell power for a Venus D/A unit: battery_power plus DC PV (MPPT).

    The battery_power register mirrors the AC side with inverted sign and excludes
    the DC PV, which charges the cells without crossing the AC port. Adding the
    unit's MPPT recovers the battery's own power. Same sign as battery_power
    (+ charge / - discharge).
    """

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the battery cell power sensor."""
        super().__init__(coordinator)
        self.definition = definition

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("sensor", coordinator.name, definition["key"])
        self._attr_device_class = definition.get("device_class")
        self._attr_state_class = definition.get("state_class")
        self._attr_native_unit_of_measurement = definition.get("unit")
        self._attr_icon = definition.get("icon")
        self._attr_should_poll = False
        self._battery_key = definition["dependency_keys"]["battery"]
        self._mppt_keys = definition["dependency_keys"]["mppt"]

    @property
    def native_value(self):
        """Return battery_power plus this unit's MPPT total (W)."""
        if self.coordinator.data is None:
            return None

        battery = self.coordinator.data.get(self._battery_key)
        if battery is None:
            return None
        solar = 0
        for key in self._mppt_keys:
            value = self.coordinator.data.get(key)
            if value is not None:
                solar += value
        return round(battery + solar)

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info
