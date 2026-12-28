"""Entities for the cost of the day with and without the battery."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from ..infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX, system_entity_id
from ..tracking import savings_tracker
from ..tracking.savings_tracker import SavingsTracker, Tally

_LINES = ("home_cover", "grid_sale", "grid_charge", "stored_sun")
_SOLAR_LINES = ("solar_self", "solar_export")

# kind -> (period, Tally attribute, icon)
SAVINGS_SENSOR_KINDS = {
    "daily_cost": ("today", "paid", "mdi:cash"),
    "daily_cost_without_battery": ("today", "without", "mdi:cash-off"),
    "daily_savings": ("today", "saving", "mdi:piggy-bank-outline"),
    "total_savings": ("total", "saving", "mdi:piggy-bank"),
}
# Only with a solar production sensor: the panels' share, apart from the battery's.
SOLAR_SAVINGS_SENSOR_KINDS = {
    "daily_cost_without_solar": ("today", "bare", "mdi:cash-off"),
    "daily_solar_savings": ("today", "solar_saving", "mdi:solar-power-variant-outline"),
    "total_solar_savings": ("total", "solar_saving", "mdi:solar-power-variant"),
}


# kind -> the Tally field holding the energy tax part of its saving.
_TAX_FIELD = {
    "daily_savings": "battery_tax",
    "total_savings": "battery_tax",
    "daily_solar_savings": "solar_tax",
    "total_solar_savings": "solar_tax",
}


def _is_today(tracker: SavingsTracker) -> bool:
    """Whether the tracker's "today" is still the local date (no sample yet past midnight)."""
    # The tracker's own clock, so both read the same local date.
    return tracker.today_date in (None, savings_tracker.local_now().date().isoformat())


def _device_info() -> dict:
    return {
        "identifiers": {(DOMAIN, "marstek_venus_system")},
        "name": "Omnibattery System",
        "manufacturer": "Omnibattery",
        "model": "Multi-Battery System",
    }


def _month_row(month: str, tally: Tally) -> dict:
    return {
        "month": month,
        "battery": round(tally.saving, 2) + 0.0,
        "solar": round(tally.solar_saving, 2) + 0.0,
        "paid": round(tally.paid, 2) + 0.0,
        **_lines(tally, _LINES + _SOLAR_LINES + ("battery_tax", "solar_tax")),
    }


class SavingsHistorySensor(SensorEntity):
    """This month's saving, with every calendar month since the count began.

    The months are an attribute the recorder leaves out: the list only grows,
    and a copy of it per state change would bloat the database.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "system_savings_history"
    _attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}savings_history"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:calendar-month"
    _attr_should_poll = True
    _unrecorded_attributes = frozenset({"months"})

    def __init__(self, tracker: SavingsTracker, currency: str) -> None:
        self._tracker = tracker
        self._attr_native_unit_of_measurement = currency
        self.entity_id = system_entity_id("sensor", "savings_history")

    @property
    def native_value(self) -> float | None:
        """What battery and panels saved together in the current calendar month."""
        tally = self._tracker.months.get(dt_util.now().strftime("%Y-%m"))
        if tally is None:
            return None
        return round(tally.saving + tally.solar_saving, 2) + 0.0

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "months": [
                _month_row(month, tally)
                for month, tally in sorted(self._tracker.months.items(), reverse=True)
            ]
        }

    @property
    def device_info(self):
        return _device_info()


def _lines(tally: Tally, names: tuple[str, ...] = _LINES) -> dict[str, float]:
    return {name: round(getattr(tally, name), 2) + 0.0 for name in names}


class SavingsSensor(SensorEntity):
    """Money paid, money that would have been paid with no battery, or the saving.

    ``total`` and not ``total_increasing``: energy used or sold below what it
    cost lowers the saving, and that drop is not a meter reset.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    # #990: the breakdown moves with the state. Named, never MATCH_ALL: the
    # statistics of a total sensor read last_reset from the recorded states.
    _unrecorded_attributes = frozenset({
        "home_cover", "grid_sale", "grid_charge", "stored_sun",
        "solar_self", "solar_export", "in_battery", "in_battery_tax", "tax",
    })
    _attr_should_poll = True

    def __init__(self, controller: Any, tracker: SavingsTracker, kind: str, currency: str) -> None:
        self._controller = controller
        self._tracker = tracker
        self._kind = kind
        self._period, self._field, self._attr_icon = (
            SAVINGS_SENSOR_KINDS.get(kind) or SOLAR_SAVINGS_SENSOR_KINDS[kind]
        )
        self._attr_translation_key = f"system_{kind}"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}{kind}"
        self._attr_native_unit_of_measurement = currency
        self.entity_id = system_entity_id("sensor", kind)

    @property
    def native_value(self) -> float | None:
        if self._tracker.since is None:
            return None  # nothing counted yet: no price or no meter so far
        if self._period == "today" and not _is_today(self._tracker):
            # Past midnight, before the first sample of the day: last_reset
            # already says today, so yesterday's figure would be counted twice.
            return 0.0
        # + 0.0: a tiny negative rounds to -0.0, which would show as "-0,00".
        return round(getattr(getattr(self._tracker, self._period), self._field), 2) + 0.0

    @property
    def last_reset(self) -> datetime | None:
        """Daily figures start again at local midnight; the total never does."""
        return dt_util.start_of_local_day() if self._period == "today" else None

    @property
    def extra_state_attributes(self) -> dict | None:
        tracker = self._tracker
        # Of the saving, the energy tax not paid: only where it is known.
        tax = {}
        if tracker.tax_known and self._kind in _TAX_FIELD:
            period = getattr(tracker, self._period)
            tax = {"tax": round(getattr(period, _TAX_FIELD[self._kind]), 2) + 0.0}
        if self._kind == "daily_savings":
            return {
                **_lines(tracker.today),
                **tax,
                # Paid for what the batteries hold and not used yet: a night
                # charge shows here until the energy is used.
                "in_battery": round(tracker.in_battery, 2) + 0.0,
                "hours_without_data": round(tracker.hours_without_data(), 2),
                "hours_partial": round(tracker.partial_s / 3600.0, 2),
                # Settled per civil hour on its net energy (Hourly Net Balance).
                "net_balance": tracker.net_balance,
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
                # Paid for what the batteries hold and not used yet: the
                # total is "without battery" minus "paid" plus this.
                "in_battery": round(tracker.in_battery, 2) + 0.0,
                **(
                    {"in_battery_tax": round(tracker.in_battery_tax, 2) + 0.0}
                    if tracker.tax_known
                    else {}
                ),
                **tax,
            }
        if self._kind == "daily_solar_savings":
            return {**_lines(tracker.today, _SOLAR_LINES), **tax}
        if self._kind == "total_solar_savings":
            return {**_lines(tracker.total, _SOLAR_LINES), **tax}
        return None

    @property
    def device_info(self):
        return _device_info()
