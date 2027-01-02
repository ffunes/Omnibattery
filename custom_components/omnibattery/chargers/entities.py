"""Home Assistant entities for managed chargers (plan §8).

Presence-gated on the charger existing, never on a value. Knobs write the
charger's record in ``entry.data`` (hot-reloaded, no platform reload), like
the excluded-device sliders. Live values come from the manager's last cycle.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.datetime import DateTimeEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from ..no_battery import entities_for
from ..control.ev_charging import (
    MAX_VEHICLES,
    MODES,
    PRIORITIES,
    REASONS,
    vehicle_target_kind,
    vehicles_of,
)

_STATUS = ["unavailable", "idle", "plugged", "charging", "fault"]


def _manager(hass, entry):
    controller = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("controller")
    return getattr(controller, "_ev_charging_mgr", None)


class _ChargerEntity:
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hass, entry, cfg: dict, kind: str) -> None:
        self.hass = hass
        self.entry = entry
        self.key = cfg["charger_key"]
        self._attr_translation_key = f"charger_{kind}"
        # Not keyed on entry_id: a domain migration re-creates the entry and
        # entry-keyed ids came back duplicated (rebrand lesson).
        self._attr_unique_id = f"omnibattery_charger_{self.key}_{kind}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, f"charger:{self.key}")},
            "name": cfg.get("name") or self.key,
            "manufacturer": "Omnibattery",
            "model": f"EV charger ({cfg.get('backend', 'entity')})",
        }

    @property
    def cfg(self) -> dict:
        for charger in self.entry.data.get("chargers", []):
            if charger.get("charger_key") == self.key:
                return charger
        return {}

    @property
    def manager(self):
        return _manager(self.hass, self.entry)

    def _write(self, field: str, value: Any) -> None:
        chargers = [dict(c) for c in self.entry.data.get("chargers", [])]
        for charger in chargers:
            if charger.get("charger_key") == self.key:
                charger[field] = value
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, "chargers": chargers}
        )
        if self.manager is not None:
            self.manager.on_config_changed(self.key)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        manager = self.manager
        if manager is not None:
            self.async_on_remove(manager.add_listener(self.async_write_ha_state))


class ChargerSelect(_ChargerEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hass, entry, cfg, field: str, options, default: str) -> None:
        super().__init__(hass, entry, cfg, field)
        self._field, self._default = field, default
        self._attr_options = list(options)

    @property
    def current_option(self) -> str:
        return self.cfg.get(self._field, self._default)

    async def async_select_option(self, option: str) -> None:
        self._write(self._field, option)


class ChargerVehicleSelect(_ChargerEntity, SelectEntity):
    """Which car is on the charger. It follows the detection; a pick by hand
    holds until the car is unplugged (the manager drops it then)."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hass, entry, cfg) -> None:
        super().__init__(hass, entry, cfg, "vehicle")

    @property
    def options(self) -> list[str]:
        # "EV": a car from before the Cars screen has no name
        return [car.get("name") or "EV" for car in vehicles_of(self.cfg)[:MAX_VEHICLES]]

    @property
    def current_option(self) -> str | None:
        manager = self.manager
        index = None if manager is None else manager.vehicle_index(self.cfg, self.key)
        return None if index is None or index >= len(self.options) else self.options[index]

    async def async_select_option(self, option: str) -> None:
        if self.manager is not None:
            self.manager.select_vehicle(self.key, self.options.index(option))


class ChargerNumber(_ChargerEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX

    def __init__(self, hass, entry, cfg, field, low, high, step, unit, default) -> None:
        super().__init__(hass, entry, cfg, field)
        self._field, self._default = field, default
        self._attr_native_min_value, self._attr_native_max_value = low, high
        self._attr_native_step, self._attr_native_unit_of_measurement = step, unit

    @property
    def native_value(self) -> float | None:
        return self.cfg.get(self._field, self._default)

    async def async_set_native_value(self, value: float) -> None:
        self._write(self._field, value)


class ChargerVehicleTarget(ChargerNumber):
    """A car's SOC target. Kept in the car's record, not on the charger: when
    a car is removed, the ones after it move up with their own target."""

    def __init__(self, hass, entry, cfg, index: int) -> None:
        super().__init__(hass, entry, cfg, vehicle_target_kind(index), 0, 100, 1, "%", 80)
        self._index = index
        # "EV": a car from before the Cars screen has no name
        self._attr_translation_placeholders = {"vehicle": self._car.get("name") or "EV"}

    @property
    def _car(self) -> dict:
        cars = vehicles_of(self.cfg)
        return cars[self._index] if self._index < len(cars) else {}

    @property
    def native_value(self) -> float | None:
        return self._car.get("target_soc", self._default)

    async def async_set_native_value(self, value: float) -> None:
        cars = [dict(car) for car in vehicles_of(self.cfg)]
        if self._index < len(cars):
            cars[self._index]["target_soc"] = value
            self._write("vehicles", cars)


class ChargerSwitch(_ChargerEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hass, entry, cfg, field: str) -> None:
        super().__init__(hass, entry, cfg, field)
        self._field = field

    @property
    def is_on(self) -> bool:
        return bool(self.cfg.get(self._field, False))

    async def async_turn_on(self, **_: Any) -> None:
        self._write(self._field, True)

    async def async_turn_off(self, **_: Any) -> None:
        self._write(self._field, False)


class ChargerDeparture(_ChargerEntity, DateTimeEntity):
    """D12: one-shot override of the weekly departure calendar."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hass, entry, cfg) -> None:
        super().__init__(hass, entry, cfg, "next_departure")

    @property
    def native_value(self) -> datetime | None:
        raw = self.cfg.get("next_departure")
        moment = dt_util.parse_datetime(raw) if raw else None
        # A past override no longer counts (next_departure()), so it is not shown.
        return moment if moment and moment > dt_util.utcnow() else None

    async def async_set_value(self, value: datetime) -> None:
        self._write("next_departure", value.isoformat())


class ChargerSensor(_ChargerEntity, SensorEntity):
    # The decision details change every cycle: shown live, never recorded.
    _unrecorded_attributes = frozenset({
        "charger_key", "mode", "priority", "slot", "time_slots", "min_current_a",
        "max_current_a", "target_a", "sent_a", "budget_w", "controlled",
        "failures", "counts", "policy", "plan", "energy_needed_kwh",
    })
    def __init__(self, hass, entry, cfg, kind, *, unit=None, device_class=None,
                 state_class=None, options=None, diagnostic=False) -> None:
        super().__init__(hass, entry, cfg, kind)
        self._kind = kind
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        if options:
            self._attr_options = options
        if diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        manager = self.manager
        if manager is None:
            return None
        if self._kind == "control_status":
            return manager.status(self.key).get("reason")
        if self._kind == "effective_limit":
            return manager.status(self.key).get("target_a")
        if self._kind == "session_energy":
            return manager.session_energy_kwh(self.key)
        tel = manager.telemetry(self.key)
        if tel is None:
            return None
        return {
            "status": tel.status,
            "power": tel.power_w,
            "current": tel.current_a,
        }[self._kind]

    @property
    def extra_state_attributes(self) -> dict | None:
        manager = self.manager
        if self._kind != "control_status" or manager is None:
            return None
        return {**manager.status(self.key), "plan": manager.plan_attributes(self.key)}


class ChargerSessionEnergy(ChargerSensor, RestoreSensor):
    """After a restart the manager's own count goes on from its last value."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if self.manager is not None and last is not None and last.native_value is not None:
            self.manager.restore_session_energy(self.key, last.native_value)


class ChargerBinarySensor(_ChargerEntity, BinarySensorEntity):
    def __init__(self, hass, entry, cfg, kind, device_class) -> None:
        super().__init__(hass, entry, cfg, kind)
        self._kind = kind
        self._attr_device_class = device_class

    @property
    def is_on(self) -> bool | None:
        manager = self.manager
        tel = None if manager is None else manager.telemetry(self.key)
        if tel is None:
            return None
        return {
            "vehicle_plugged": tel.plugged,
            "online": tel.online,
            "fault": tel.status == "fault",
        }[self._kind]


def charger_entities(hass, entry, platform: str) -> list:
    """Entities of one platform for every configured charger."""
    out: list = []
    for cfg in entry.data.get("chargers", []):
        a = (hass, entry, cfg)
        if platform == "select":
            out += [ChargerSelect(*a, "mode", MODES, "off"),
                    ChargerSelect(*a, "priority", PRIORITIES, "battery_first")]
            # one car with no "connected" sensor is always that car: nothing to pick
            if any(car.get("connected_sensor") for car in vehicles_of(cfg)):
                out.append(ChargerVehicleSelect(*a))
        elif platform == "number":
            top = cfg.get("max_current_a", 16)
            out += [
                # The user's ceiling, movable mid-charge; at the top = none.
                ChargerNumber(*a, "limit_a", cfg.get("min_current_a", 6), top, 1, "A", top),
                ChargerNumber(*a, "battery_until_pct", 0, 100, 1, "%", 80),
                ChargerNumber(*a, "home_reserve_soc", 0, 100, 1, "%", 50),
                ChargerNumber(*a, "target_kwh", 0, 200, 0.5, "kWh", 0),
            ]
            # D3: a % target only with the car's SOC and capacity; never estimated.
            out += [
                ChargerVehicleTarget(*a, index)
                for index, car in enumerate(vehicles_of(cfg)[:MAX_VEHICLES])
                if car.get("soc_sensor") and car.get("capacity_kwh")
            ]
        elif platform == "switch":
            out += [ChargerSwitch(*a, f) for f in
                    ("control_enabled", "battery_supply", "guarantee_departure",
                     "keep_on_after_target")]
        elif platform == "datetime":
            out.append(ChargerDeparture(*a))
        elif platform == "sensor":
            out += [
                ChargerSensor(*a, "status", device_class=SensorDeviceClass.ENUM, options=_STATUS),
                ChargerSensor(*a, "power", unit="W", device_class=SensorDeviceClass.POWER,
                              state_class=SensorStateClass.MEASUREMENT),
                ChargerSensor(*a, "current", unit="A", device_class=SensorDeviceClass.CURRENT,
                              state_class=SensorStateClass.MEASUREMENT),
                ChargerSessionEnergy(*a, "session_energy", unit="kWh",
                                     device_class=SensorDeviceClass.ENERGY,
                                     state_class=SensorStateClass.TOTAL_INCREASING),
                ChargerSensor(*a, "effective_limit", unit="A",
                              device_class=SensorDeviceClass.CURRENT),
                ChargerSensor(*a, "control_status", device_class=SensorDeviceClass.ENUM,
                              options=list(REASONS)),
            ]
        elif platform == "binary_sensor":
            out += [
                ChargerBinarySensor(*a, "vehicle_plugged", BinarySensorDeviceClass.PLUG),
                ChargerBinarySensor(*a, "online", BinarySensorDeviceClass.CONNECTIVITY),
                ChargerBinarySensor(*a, "fault", BinarySensorDeviceClass.PROBLEM),
            ]
    # Without batteries: not the controls that place the car against one.
    return entities_for(entry.data, out)
