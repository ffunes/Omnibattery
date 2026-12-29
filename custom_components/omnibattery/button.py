"""Button platform for the Omnibattery integration."""
from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .no_battery import entities_for
from .const import (
    DOMAIN,
    CONF_ENABLE_PREDICTIVE_CHARGING,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PREDICTIVE_MODE_TIME_SLOT,
)
from .drivers.base import can_take_setpoint, is_read_only
from .infra.coordinator import MarstekVenusDataUpdateCoordinator
from .infra.entity_naming import english_entity_id, system_entity_id, SYSTEM_UNIQUE_ID_PREFIX
from .pricing.engine import DynamicPricingEvaluationHorizon

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the button platform."""
    coordinators: list[MarstekVenusDataUpdateCoordinator] = hass.data[DOMAIN][entry.entry_id]["coordinators"]
    controller = hass.data[DOMAIN][entry.entry_id].get("controller")
    entities = []

    # Add regular battery buttons
    for coordinator in coordinators:
        # A read-only battery gets no control at all, its driver's own included.
        if is_read_only(coordinator):
            continue
        for definition in coordinator.button_definitions:
            entities.append(MarstekVenusButton(coordinator, definition))
        # Only a battery the controller commands can be flagged non-responsive.
        if controller and can_take_setpoint(coordinator):
            entities.append(ResetNonResponsiveButton(controller, coordinator))

    # System-level button: re-run the predictive charge evaluation on demand.
    # Real-time price is deliberately excluded: it re-decides every cycle while
    # the price is below the threshold, so the button would do nothing.
    if (
        controller
        and CONF_ENABLE_PREDICTIVE_CHARGING in entry.data
        and controller.predictive_charging_mode in (
            PREDICTIVE_MODE_DYNAMIC_PRICING,
            PREDICTIVE_MODE_TIME_SLOT,
        )
    ):
        entities.append(ReevaluateDynamicPricingButton(controller))

    # Without batteries only what talks about the grid, the house, the sun,
    # the prices, the phases or the car (no_battery.py).
    async_add_entities(entities_for(entry.data, entities))


class MarstekVenusButton(ButtonEntity):
    """Representation of a Marstek Venus button."""

    def __init__(
        self, coordinator: MarstekVenusDataUpdateCoordinator, definition: dict
    ) -> None:
        """Initialize the button."""
        self.coordinator = coordinator

        self._attr_has_entity_name = True
        self._attr_translation_key = definition["key"]
        self._attr_unique_id = f"{coordinator.device_key}_{definition['key']}"
        self.entity_id = english_entity_id("button", coordinator.name, definition["key"])
        self._attr_icon = definition.get("icon")
        self._attr_device_class = definition.get("device_class")
        self._attr_entity_registry_enabled_default = definition.get("enabled_by_default", True)
        self._attr_should_poll = False
        self._key = definition["key"]
        self._command = definition["command"]

    async def async_press(self) -> None:
        """Press the button."""
        await self.coordinator.write_control(self._key, self._command, do_refresh=True)

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class ResetNonResponsiveButton(ButtonEntity):
    """Per-battery button: retry now a battery flagged non-responsive."""

    def __init__(self, controller, coordinator) -> None:
        """Initialize the reset button."""
        self.controller = controller
        self.coordinator = coordinator

        self._attr_has_entity_name = True
        self._attr_translation_key = "reset_non_responsive"
        self._attr_unique_id = f"{coordinator.device_key}_reset_non_responsive"
        self.entity_id = english_entity_id("button", coordinator.name, "reset_non_responsive")
        self._attr_icon = "mdi:battery-sync-outline"
        self._attr_should_poll = False

    async def async_press(self) -> None:
        """Put the battery back in the pool without waiting for the cooldown."""
        # Under the control lock, so a cycle never sees the exclusion lift halfway.
        async with self.controller._control_lock:
            # delivering=False: a retry proves nothing, so the 30 min Repair for
            # a battery that really is dead keeps counting (#452).
            self.controller._non_responsive.clear(
                self.coordinator, delivering=False, cause="Manual retry"
            )
        # The diagnostic sensor is polled; refresh it so the panel chip clears now.
        await async_update_entity(
            self.hass, system_entity_id("sensor", "non_responsive_batteries")
        )

    @property
    def device_info(self):
        """Return device information."""
        return self.coordinator.battery_device_info


class ReevaluateDynamicPricingButton(ButtonEntity):
    """System button to re-run the dynamic-pricing predictive charge evaluation on demand."""

    def __init__(self, controller) -> None:
        """Initialize the re-evaluation button."""
        self.controller = controller

        self._attr_has_entity_name = True
        self._attr_translation_key = "reevaluate_dynamic_pricing"
        self._attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}reevaluate_dynamic_pricing"
        self.entity_id = system_entity_id("button", "reevaluate_dynamic_pricing")
        self._attr_icon = "mdi:calendar-refresh"
        self._attr_should_poll = False

    async def async_press(self) -> None:
        """Rebuild whatever plan the configured predictive mode works from."""
        if self.controller.predictive_charging_mode != PREDICTIVE_MODE_DYNAMIC_PRICING:
            # Time slot has no calendar to rebuild. Clearing the SOC reference
            # makes the next cycle inside a window run a full initial
            # evaluation, notification included; outside one it does nothing,
            # which is correct — that mode cannot charge there anyway.
            self.controller.invalidate_predictive_plan("re-evaluate button")
            return
        # The button is commonly pressed after a price/forecast adjustment.  It
        # must not reuse the full-day 00:05 balance after energy has elapsed.
        pricing = self.controller._pricing_mgr
        before = pricing.plan_times()
        await pricing.evaluate_dynamic_pricing_now(
            horizon=DynamicPricingEvaluationHorizon.REMAINING,
            extended_horizon=True,
            reason="re-evaluate button pressed",
        )
        # The panel reads it when the press ends, to say that nothing changed.
        self._attr_extra_state_attributes = {"plan_changed": pricing.plan_times() != before}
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
