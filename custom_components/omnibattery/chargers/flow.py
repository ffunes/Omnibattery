"""Options-flow steps for managed EV chargers (plan §8, D6: one charger).

Only the hardware description lives here; modes, priority, targets and the
departure override are dashboard entities.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)
from homeassistant.util import slugify

from ..const import CONF_THREE_PHASE_ENABLED, PHASE_VALUES
from ..control.ev_charging import (
    MODE_CHEAP,
    MODE_FAST,
    MODE_OFF,
    MODE_SOLAR,
    MODE_SOLAR_MIN,
    WEEKDAYS,
    slots_overlap,
)
from .setup import BACKEND_ENTITY, BACKEND_OCPP16

SLOT_MODES = [MODE_OFF, MODE_FAST, MODE_SOLAR, MODE_SOLAR_MIN, MODE_CHEAP]
MAX_CHARGER_SLOTS = 8
OPTIONAL_FIELDS = (
    "current_entity", "power_sensor", "switch_entity", "status_sensor", "current_sensor",
    "session_energy_sensor", "soc_sensor", "charge_point_id", "phase", "vehicle_capacity_kwh",
    "auth_secret",
)


def _entity(domain) -> EntitySelector:
    return EntitySelector(EntitySelectorConfig(domain=domain))


def _number(low, high, step=1.0, unit=None) -> NumberSelector:
    return NumberSelector(NumberSelectorConfig(
        min=low, max=high, step=step, mode=NumberSelectorMode.BOX, unit_of_measurement=unit,
    ))


def _select(options, key, multiple=False) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(
        options=list(options), translation_key=key, multiple=multiple,
        mode=SelectSelectorMode.DROPDOWN,
    ))


def _opt(name: str, current: dict):
    """Optional field that keeps the stored value (selectors reject '' defaults)."""
    value = current.get(name)
    return vol.Optional(name, default=value) if value not in (None, "") else vol.Optional(name)


def validate_charger(data: dict, three_phase: bool, hass=None) -> dict[str, str]:
    errors: dict[str, str] = {}
    if data["backend"] == BACKEND_ENTITY:
        if not data.get("current_entity"):
            errors["current_entity"] = "charger_current_entity_required"
        elif not data.get("switch_entity") and _number_min(hass, data["current_entity"]) > 0:
            # It cannot pause: 0 A is below the number's minimum and there is
            # no switch, so every pause would be rejected.
            errors["switch_entity"] = "charger_needs_switch"
        if not data.get("power_sensor"):
            errors["power_sensor"] = "missing_power_sensor"
    elif not str(data.get("charge_point_id") or "").strip():
        errors["charge_point_id"] = "charger_id_required"
    if data["min_current_a"] > data["max_current_a"]:
        errors["max_current_a"] = "charger_limits_invalid"
    elif not data["min_current_a"] <= data["safe_current_a"] <= data["max_current_a"]:
        errors["safe_current_a"] = "charger_limits_invalid"
    if three_phase and int(data["phases"]) == 1 and data.get("phase") not in PHASE_VALUES:
        errors["phase"] = "battery_phase_required"
    return errors


def _number_min(hass, entity_id: str) -> float:
    state = getattr(getattr(hass, "states", None), "get", lambda _e: None)(entity_id)
    try:
        return float(state.attributes.get("min", 0))
    except (AttributeError, TypeError, ValueError):
        return 0.0


class ChargerOptionsFlowMixin:
    """Mixed into OptionsFlowHandler (needs config_entry, config_data, _save_and_finish)."""

    def _chargers(self) -> list[dict]:
        return [dict(c) for c in self.config_entry.data.get("chargers", [])]

    async def async_step_chargers(self, user_input=None):
        if not self._chargers():
            return await self.async_step_charger_edit()
        return self.async_show_menu(
            step_id="chargers",
            menu_options=["charger_edit", "charger_slots", "charger_remove"],
        )

    async def async_step_charger_edit(self, user_input: dict[str, Any] | None = None):
        chargers = self._chargers()
        current = chargers[0] if chargers else {}
        three_phase = bool(self.config_entry.data.get(CONF_THREE_PHASE_ENABLED, False))
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                **user_input,
                "phases": int(user_input["phases"]),
                "connector_id": int(user_input.get("connector_id") or 1),
            }
            for key in ("min_current_a", "max_current_a", "safe_current_a",
                        "nominal_voltage_v", "latency_s"):
                if key in data:  # latency_s: older forms did not have it
                    data[key] = float(data[key])
            errors = validate_charger(data, three_phase, self.hass)
            if not errors:
                # charger_key is immutable: IDs, entities and history hang on it.
                key = current.get("charger_key") or slugify(data["name"]) or "charger"
                defaults = {
                    "mode": "off", "priority": "battery_first", "enabled": True,
                    "control_enabled": False, "time_slots": [], "departures": {},
                }
                # A cleared optional field is absent from user_input: store None.
                cleared = {name: data.get(name) for name in OPTIONAL_FIELDS}
                self._pending_charger = {
                    **defaults, **current, **data, **cleared, "charger_key": key,
                }
                return await self.async_step_charger_departures()

        c = {**current, **(user_input or {})}
        schema = vol.Schema({
            vol.Required("name", default=c.get("name", "Wallbox")): str,
            vol.Required("backend", default=c.get("backend", BACKEND_ENTITY)):
                _select([BACKEND_ENTITY, BACKEND_OCPP16], "charger_backend"),
            _opt("current_entity", c): _entity("number"),
            _opt("power_sensor", c): _entity("sensor"),
            _opt("switch_entity", c): _entity("switch"),
            _opt("status_sensor", c): _entity(["sensor", "binary_sensor"]),
            _opt("current_sensor", c): _entity("sensor"),
            _opt("session_energy_sensor", c): _entity("sensor"),
            _opt("charge_point_id", c): str,
            vol.Optional("connector_id", default=int(c.get("connector_id", 1))): int,
            _opt("auth_secret", c): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            vol.Optional("ocpp_port", default=int(c.get("ocpp_port", 9000))): int,
            vol.Required("phases", default=str(c.get("phases", 1))): _select(["1", "3"], "charger_phases"),
            _opt("phase", c): _select(PHASE_VALUES, "battery_phase"),
            vol.Required("min_current_a", default=c.get("min_current_a", 6)): _number(1, 32, 1, "A"),
            vol.Required("max_current_a", default=c.get("max_current_a", 16)): _number(1, 80, 1, "A"),
            vol.Required("safe_current_a", default=c.get("safe_current_a", 6)): _number(0, 80, 1, "A"),
            vol.Required("nominal_voltage_v", default=c.get("nominal_voltage_v", 230)): _number(100, 400, 1, "V"),
            vol.Required("latency_s", default=c.get("latency_s", 10)): _number(2, 120, 1, "s"),
            _opt("soc_sensor", c): _entity("sensor"),
            _opt("vehicle_capacity_kwh", c): _number(1, 250, 0.5, "kWh"),
        })
        return self.async_show_form(step_id="charger_edit", data_schema=schema, errors=errors or None)

    async def async_step_charger_departures(self, user_input=None):
        """D12: weekly departure calendar (the datetime entity overrides once)."""
        pending = self._pending_charger
        if user_input is not None:
            pending["departures"] = {d: user_input[d] for d in WEEKDAYS if user_input.get(d)}
            self.config_data["chargers"] = [pending]
            return await self._save_and_finish()
        stored = pending.get("departures") or {}
        schema = vol.Schema({_opt(day, stored): TimeSelector() for day in WEEKDAYS})
        return self.async_show_form(step_id="charger_departures", data_schema=schema)

    async def async_step_charger_slots(self, user_input: dict[str, Any] | None = None):
        """Add one weekly slot for the Scheduled mode, or clear them all."""
        chargers = self._chargers()
        charger = chargers[0]
        slots = list(charger.get("time_slots", []))
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("clear_slots"):
                slots = []
            else:
                slot = {
                    "slot_id": f"slot_{len(slots) + 1}",
                    "enabled": True,
                    "days": user_input["days"],
                    "start": user_input["start"],
                    "end": user_input["end"],
                    "mode": user_input["mode"],
                    "limit_a": user_input.get("limit_a"),
                }
                if slot["start"] == slot["end"]:
                    errors["base"] = "incomplete_window"
                elif any(slots_overlap(slot, other) for other in slots):
                    errors["base"] = "overlapping_slots"
                elif len(slots) >= MAX_CHARGER_SLOTS:
                    errors["base"] = "charger_too_many_slots"
                else:
                    slots.append(slot)
            if not errors:
                charger["time_slots"] = slots
                self.config_data["chargers"] = [charger, *chargers[1:]]
                return await self._save_and_finish()
        schema = vol.Schema({
            vol.Required("days", default=list(WEEKDAYS)): _select(WEEKDAYS, "weekday", multiple=True),
            vol.Required("start", default="00:00:00"): TimeSelector(),
            vol.Required("end", default="06:00:00"): TimeSelector(),
            vol.Required("mode", default=MODE_FAST): _select(SLOT_MODES, "charger_mode"),
            vol.Optional("limit_a"): _number(0, 80, 1, "A"),
            vol.Optional("clear_slots", default=False): bool,
        })
        return self.async_show_form(
            step_id="charger_slots", data_schema=schema, errors=errors or None,
            description_placeholders={"count": str(len(slots))},
        )

    async def async_step_charger_remove(self, user_input=None):
        if user_input is not None:
            if user_input.get("confirm"):
                self.config_data["chargers"] = []
                return await self._save_and_finish()
            return await self.async_step_chargers()
        return self.async_show_form(
            step_id="charger_remove",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
        )
