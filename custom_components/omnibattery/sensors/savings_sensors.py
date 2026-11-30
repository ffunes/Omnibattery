"""Entities for the cost of the day with and without the battery."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.helpers.entity import EntityCategory
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from ..infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX, system_entity_id
from ..tracking.savings_tracker import SavingsTracker, Tally

_LINES = ("home_cover", "grid_sale", "grid_charge", "stored_sun")

# kind -> (period, Tally attribute, icon)
SAVINGS_SENSOR_KINDS = {
    "daily_cost": ("today", "paid", "mdi:cash"),
    "daily_cost_without_battery": ("today", "without", "mdi:cash-off"),
    "daily_savings": ("today", "saving", "mdi:piggy-bank-outline"),
    "total_savings": ("total", "saving", "mdi:piggy-bank"),
}


def _device_info() -> dict:
    return {
        "identifiers": {(DOMAIN, "marstek_venus_system")},
        "name": "Omnibattery System",
        "manufacturer": "Omnibattery",
        "model": "Multi-Battery System",
    }


def _lines(tally: Tally) -> dict[str, float]:
    return {name: round(getattr(tally, name), 2) for name in _LINES}


class SavingsSensor(SensorEntity):
    """Money paid, money that would have been paid with no battery, or the difference.

    ``total`` and not ``total_increasing``: a day of grid charging lowers the
    saving, and that drop is not a meter reset.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_should_poll = True

    def __init__(self, controller: Any, tracker: SavingsTracker, kind: str, currency: str) -> None:
        self._controller = controller
        self._tracker = tracker
        self._kind = kind
        self._period, self._field, self._attr_icon = SAVINGS_SENSOR_KINDS[kind]
        self._attr_translation_key = f"system_{kind}"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{kind}"
        self._attr_native_unit_of_measurement = currency
        self.entity_id = system_entity_id("sensor", kind)

    @property
    def native_value(self) -> float | None:
        if self._tracker.since is None:
            return None  # nothing counted yet: no price or no meter so far
        # + 0.0: a tiny negative rounds to -0.0, which would show as "-0,00".
        return round(getattr(getattr(self._tracker, self._period), self._field), 2) + 0.0

    @property
    def last_reset(self) -> datetime | None:
        """Daily figures start again at local midnight; the total never does."""
        return dt_util.start_of_local_day() if self._period == "today" else None

    @property
    def extra_state_attributes(self) -> dict | None:
        tracker = self._tracker
        if self._kind == "daily_savings":
            return {
                **_lines(tracker.today),
                "hours_without_data": round(tracker.hours_without_data(), 2),
                "hours_partial": round(tracker.partial_s / 3600.0, 2),
                # Which price the export is valued at: its own, or the buy
                # price (the planner's rule when no export price is set).
                "sell_price": "export"
                if self._controller._pricing_mgr._has_export_curve()
                else "buy",
            }
        if self._kind == "total_savings":
            return {
                **_lines(tracker.total),
                "since": tracker.since,
                "install_cost": tracker.install_cost,
                "recovered_pct": tracker.recovered_pct(),
            }
        return None

    @property
    def device_info(self):
        return _device_info()


class InstallCostNumber(NumberEntity):
    """What the installation cost, to show how much of it the saving has paid back."""

    _attr_has_entity_name = True
    _attr_translation_key = "savings_install_cost"
    _attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}savings_install_cost"
    _attr_icon = "mdi:cash-register"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 1_000_000
    _attr_native_step = 1

    def __init__(self, tracker: SavingsTracker, currency: str) -> None:
        self._tracker = tracker
        self._attr_native_unit_of_measurement = currency
        self.entity_id = system_entity_id("number", "savings_install_cost")

    @property
    def native_value(self) -> float:
        return self._tracker.install_cost

    async def async_set_native_value(self, value: float) -> None:
        self._tracker.install_cost = float(value)
        await self._tracker.async_save()
        self.async_write_ha_state()

    @property
    def device_info(self):
        return _device_info()
