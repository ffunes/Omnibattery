"""Options-flow steps for managed EV chargers (plan §8, D6: one charger).

Only the hardware description lives here; modes, priority, targets and the
departure override are dashboard entities. The charger's cars (up to
MAX_VEHICLES) have their own screens, one car after another.
"""
from __future__ import annotations

import math
from typing import Any

import voluptuous as vol
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.selector import (
    DeviceSelector,
    DeviceSelectorConfig,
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

from ..const import CONF_THREE_PHASE_ENABLED, DOMAIN, PHASE_CONFIG, PHASE_VALUES
from ..control.ev_charging import (
    MAX_VEHICLES,
    MODE_CHEAP,
    MODE_FAST,
    MODE_OFF,
    MODE_SOLAR,
    MODE_SOLAR_MIN,
    WEEKDAYS,
    slots_overlap,
    vehicle_target_kind,
    vehicles_of,
)
from .base import STATUS_UNAVAILABLE
from .entity_driver import _float
from .setup import BACKEND_ENTITY, BACKEND_OCPP16

SLOT_MODES = [MODE_OFF, MODE_FAST, MODE_SOLAR, MODE_SOLAR_MIN, MODE_CHEAP]
MAX_CHARGER_SLOTS = 8
OPTIONAL_FIELDS = (
    "current_entity", "power_sensor", "switch_entity", "status_sensor", "current_sensor",
    "session_energy_sensor", "charge_point_id", "phase", "auth_secret",
)
VEHICLE_FIELDS = ("name", "soc_sensor", "capacity_kwh", "connected_sensor")
# One car's settings on the charger record, from before the Cars screen.
LEGACY_VEHICLE_KEYS = ("soc_sensor", "vehicle_capacity_kwh", "target_soc")
# ponytail: only the built-in OCPP server is offered while it is brought up on
# hardware. The entity backend, departures, slots and the tuning fields stay
# in the code, hidden; their stored values survive an edit. False = full form.
OCPP_ONLY = False
OCPP_FIELDS = frozenset({
    "name", "charge_point_id", "auth_secret", "phases", "phase",
    "max_current_a", "outside_grid_meter",
})
ENTITY_FIELDS = frozenset({
    "current_entity", "power_sensor", "switch_entity", "status_sensor", "current_sensor",
    "session_energy_sensor",
})
OCPP_SERVER_FIELDS = frozenset({"charge_point_id", "connector_id", "auth_secret", "ocpp_port"})

# Device auto-fill: role -> (domains, device_class or unit, words that point to
# it, minimum score). Words are looked up in translation_key + original name,
# so core integrations match in any language. A tie or a score under the
# minimum leaves the role empty for the user to pick.
_ROLES = {
    "current_entity": (("number",), "A", ("charg", "intensity", "current", "amp"), 0),
    "power_sensor": (("sensor",), "power", ("charg", "active"), 0),
    # Needs a positive match: the driver turns it on to charge, and wallboxes
    # also expose pause (V2C, inverted), lock and timer switches.
    "switch_entity": (("switch",), None, ("charg", "enable"), 1),
    "status_sensor": (("sensor", "binary_sensor"), None, ("status", "state", "connect", "plug"), 1),
    "current_sensor": (("sensor",), "current", ("import", "charg"), 0),
    # Needs a positive match: a lifetime counter would read as energy already added.
    "session_energy_sensor": (("sensor",), "energy", ("session", "charg"), 1),
}
_AVOID = (
    "min", "max", "limit", "offered", "house", "home", "grid", "pv", "fv", "solar",
    "battery", "pause", "lock", "timer", "dynamic", "avail", "smart", "signal", "error",
    "total", "register", "lifetime",
)


# Known integrations, read from their source in 2026-12: role -> (entity domain, the key the
# integration gives the entity), so nothing is guessed. A role left out stays empty: the word
# match is not used for them. "switch_inverted": its only switch pauses (on = paused).
# Left out on purpose: Wallbox's status ("Ready" there is a charger with no car) and the
# per-phase current sensors, which no single field can take.
_KNOWN: dict[str, dict[str, Any]] = {
    "v2c": {
        "current_entity": ("number", "intensity"), "power_sensor": ("sensor", "charge_power"),
        "switch_entity": ("switch", "paused"), "switch_inverted": True,
        "status_sensor": ("binary_sensor", "connected"),
        "session_energy_sensor": ("sensor", "charge_energy"),
    },
    "wallbox": {
        "current_entity": ("number", "maximum_charging_current"),
        "power_sensor": ("sensor", "charging_power"), "switch_entity": ("switch", "pause_resume"),
        "session_energy_sensor": ("sensor", "added_energy"),
    },
    "peblar": {
        "current_entity": ("number", "charge_current_limit"), "power_sensor": ("sensor", "power_total"),
        "switch_entity": ("switch", "charge"), "status_sensor": ("sensor", "cp_state"),
        "current_sensor": ("sensor", "current_total"),
        "session_energy_sensor": ("sensor", "energy_session"),
    },
    # The charger's own maximum: "available_current" is the installation's, and writes to it fail.
    "zaptec": {
        "current_entity": ("number", "charger_max_current"),
        "power_sensor": ("sensor", "total_charge_power"),
        "switch_entity": ("switch", "charger_operation_mode"),
        "status_sensor": ("sensor", "charger_operation_mode"),
        "session_energy_sensor": ("sensor", "total_charge_power_session"),
    },
    "alfen_wallbox": {
        "current_entity": ("number", "main_normal_max_current_socket_1"),
        "power_sensor": ("sensor", "active_power_total_socket_1"),
        "status_sensor": ("sensor", "status_socket_1"),
        "session_energy_sensor": ("sensor", "session_energy"),
    },
}
# Checked on a real charger through its integration: their setup does not show the entity
# fields. None yet: until then the fields come filled in for the user to check.
_VERIFIED: frozenset[str] = frozenset()


def _known_entities(entries) -> dict[str, Any] | None:
    """The roles of a known integration's device, each found by its key; None for any other."""
    platform = next((p for p in (getattr(e, "platform", None) for e in entries) if p in _KNOWN), None)
    if platform is None:
        return None
    table = _KNOWN[platform]
    own = [
        e for e in entries
        if getattr(e, "platform", None) == platform and not getattr(e, "disabled_by", None)
    ]
    found: dict[str, Any] = dict.fromkeys(_ROLES)
    for role in _ROLES:
        if role not in table:
            continue
        domain, key = table[role]
        same = [e for e in own if e.entity_id.split(".")[0] == domain]
        # By translation key; the unique id carries the key where the integration sets none.
        hits = [e for e in same if e.translation_key == key] or [
            e for e in same
            if str(e.unique_id or "").endswith((f"_{key}", f"-{key}"))
            or str(e.unique_id or "").startswith(f"{key}-")
        ]
        if len(hits) == 1:
            found[role] = hits[0].entity_id
    found["switch_inverted"] = bool(table.get("switch_inverted") and found["switch_entity"])
    found["integration"] = platform
    return found


def detect_charger_entities(entries, states) -> dict[str, Any]:
    """The entity per role among a device's registry entries; the user checks it next.

    A known integration gets them by key; any other, the best match by words."""
    known = _known_entities(entries)
    if known is not None:
        return known
    found: dict[str, str | None] = dict.fromkeys(_ROLES)
    for role, (domains, kind, words, minimum) in _ROLES.items():
        scored = []
        for entry in entries:
            state = states.get(entry.entity_id)
            attrs = state.attributes if state else {}
            if entry.entity_id.split(".")[0] not in domains or (
                kind and kind not in (attrs.get("device_class"), attrs.get("unit_of_measurement"))
            ):
                continue
            # A cloud/Wi-Fi "connected" sensor's off would read as no car.
            if entry.entity_id.startswith("binary_sensor.") and attrs.get("device_class") != "plug":
                continue
            text = f"{entry.translation_key or ''} {entry.original_name or ''}".lower()
            score = sum(w in text for w in words) - sum(w in text for w in _AVOID)
            scored.append((score, entry.entity_id))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= minimum and (len(scored) == 1 or scored[1][0] < scored[0][0]):
            found[role] = scored[0][1]
    return found


async def _ocpp_server(hass, entry, port: int):
    """The entry's OCPP server, started if need be: the form listens before any charger exists."""
    # The ocpp library reads its JSON schemas from disk on import.
    module = await async_import_module(hass, f"{__package__}.ocpp_server")
    return await module.async_get_ocpp_server(hass, entry, port)


def _seen_stations(hass, entry) -> list[str]:
    """Ids of the chargers that called the entry's OCPP server and are not set up."""
    servers = getattr(hass, "data", {}).get(DOMAIN, {}).get("_ocpp_servers", {})
    server = servers.get(entry.entry_id)
    return server.seen_unknown() if server is not None else []


def _shown(name: str, backend: str, show_phase: bool) -> bool:
    """Whether a charger_edit field is on the form for this installation."""
    if name == "phase" and not show_phase:
        return False  # only the three-phase protection reads it
    if OCPP_ONLY:
        return name in OCPP_FIELDS
    return name not in (OCPP_SERVER_FIELDS if backend == BACKEND_ENTITY else ENTITY_FIELDS)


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
    """Optional field prefilled with the stored value. Suggested, not default:
    a default comes back when the user clears the field, so it could never be emptied."""
    value = current.get(name)
    if value in (None, ""):
        return vol.Optional(name)
    return vol.Optional(name, description={"suggested_value": value})


# The units the entity driver reads, in lower case. An entity that gives none is taken as it is.
_UNITS = {
    "current_entity": ("a",), "power_sensor": ("w", "kw"),
    "current_sensor": ("a",), "session_energy_sensor": ("wh", "kwh"),
}


def _check_entities(data: dict, states, new: bool, errors: dict[str, str]) -> None:
    """A wrong unit is always an error; no reading at all, only while setting the charger up:
    later the user must be able to change a setting with the charger switched off."""
    for name, units in _UNITS.items():
        if name in errors or not data.get(name):
            continue
        state = states.get(data[name])
        unit = getattr(state, "attributes", {}).get("unit_of_measurement")
        if unit and str(unit).lower() not in units:
            errors[name] = "charger_wrong_unit"
        elif new and name in ("current_entity", "power_sensor") and _float(state) is None:
            errors[name] = "charger_no_value"


async def _status_line(hass, entry, charger: dict) -> str:
    """The charger as it is right now, for the menu: name, model when known, state and power."""
    from .entities import _manager

    manager = _manager(hass, entry)
    tel = manager.telemetry(charger["charger_key"]) if manager is not None else None
    status = tel.status if tel is not None else STATUS_UNAVAILABLE
    labels = await async_get_translations(hass, hass.config.language, "entity", {DOMAIN})
    parts = [labels.get(f"component.{DOMAIN}.entity.sensor.charger_status.state.{status}", status)]
    if tel is not None and tel.online and tel.power_w is not None:
        parts.append(f"{tel.power_w:.0f} W")
    # Known only after the station's BootNotification: a reconnect sends none.
    server = hass.data.get(DOMAIN, {}).get("_ocpp_servers", {}).get(entry.entry_id)
    station = getattr(server, "_states", {}).get(str(charger.get("charge_point_id")))
    boot = getattr(station, "boot", None) or {}
    model = " ".join(str(boot[k]) for k in ("vendor", "model") if boot.get(k))
    name = charger.get("name") or charger["charger_key"]
    return f"**{name}**{f' ({model})' if model else ''}: {' · '.join(parts)}"


def validate_charger(data: dict, three_phase: bool, hass=None, new: bool = False) -> dict[str, str]:
    errors: dict[str, str] = {}
    if data["backend"] == BACKEND_ENTITY:
        if not data.get("current_entity"):
            errors["current_entity"] = "charger_current_entity_required"
        elif not data.get("switch_entity") and _number_limit(hass, data["current_entity"], "min", 0) > 0:
            # It cannot pause: 0 A is below the number's minimum and there is
            # no switch, so every pause would be rejected.
            errors["switch_entity"] = "charger_needs_switch"
        if not data.get("power_sensor"):
            errors["power_sensor"] = "missing_power_sensor"
        if getattr(hass, "states", None) is not None:
            _check_entities(data, hass.states, new, errors)
    elif not str(data.get("charge_point_id") or "").strip():
        errors["charge_point_id"] = "charger_id_required"
    if data["min_current_a"] > data["max_current_a"]:
        errors["max_current_a"] = "charger_limits_invalid"
    if three_phase and int(data["phases"]) == 1 and data.get("phase") not in PHASE_VALUES:
        errors["phase"] = "battery_phase_required"
    return errors


def _number_limit(hass, entity_id: str | None, name: str, fallback: float) -> float:
    """The ``min`` or ``max`` of a number entity; the fallback with none picked."""
    if not entity_id:
        return fallback  # OCPP, or no device chosen: states.get(None) raises
    state = getattr(getattr(hass, "states", None), "get", lambda _e: None)(entity_id)
    try:
        return float(state.attributes.get(name, fallback))
    except (AttributeError, TypeError, ValueError):
        return fallback


def _entity_limits(hass, entity_id: str | None) -> tuple[float, float]:
    """A new charger's ``(min, max)`` current, from its number entity when it gives sane ones."""
    min_a = max(6, _number_limit(hass, entity_id, "min", 6))
    max_a = _number_limit(hass, entity_id, "max", 16)
    # Not a charger's limits: Home Assistant reads 100 for a number whose
    # integration gives no maximum, and the fields reject the rest.
    if min_a > 32 or not min_a <= max_a <= 80:
        return 6, 16
    return min_a, max_a


def _parse_slot_time(value: Any) -> tuple[int, int, str] | None:
    """Parse ``HH:MM`` or ``HH:MM:SS`` into ``(hour, minute, formatted)``."""
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    formatted = (
        f"{hour:02d}:{minute:02d}:{second:02d}"
        if len(parts) == 3
        else f"{hour:02d}:{minute:02d}"
    )
    return hour, minute, formatted


def _charger_current_bounds(charger: dict[str, Any]) -> tuple[float, float]:
    """Return ``(min_current_a, max_current_a)`` with charger defaults."""
    try:
        min_a = float(charger.get("min_current_a", 6))
    except (TypeError, ValueError):
        min_a = 6.0
    try:
        max_a = float(charger.get("max_current_a", 16))
    except (TypeError, ValueError):
        max_a = 16.0
    return min_a, max_a


def validate_charger_slots(
    raw_slots: Any, charger: dict[str, Any]
) -> tuple[list[dict[str, Any]], str | None]:
    """Validate and normalize a charger's weekly ``time_slots`` list.

    Reuses the weekly window, overlap and count rules shared with the options
    flow and ``EVChargingManager`` so live updates enforce identical invariants.
    """
    if not isinstance(raw_slots, list):
        return [], "incomplete_window"
    if len(raw_slots) > MAX_CHARGER_SLOTS:
        return [], "charger_too_many_slots"
    min_a, max_a = _charger_current_bounds(charger)
    if min_a > max_a:
        return [], "charger_limits_invalid"

    normalized: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    next_id = 1

    for raw in raw_slots:
        if not isinstance(raw, dict):
            return [], "incomplete_window"
        raw_days = raw.get("days")
        if not isinstance(raw_days, (list, tuple)) or not set(raw_days).issubset(WEEKDAYS):
            return [], "charger_slot_days_required"
        day_set = set(raw_days)
        days = [d for d in WEEKDAYS if d in day_set]
        if not days:
            return [], "charger_slot_days_required"

        start_parsed = _parse_slot_time(raw.get("start"))
        end_parsed = _parse_slot_time(raw.get("end"))
        if start_parsed is None or end_parsed is None:
            return [], "incomplete_window"
        if start_parsed[:2] == end_parsed[:2]:
            return [], "incomplete_window"

        mode = raw.get("mode")
        if mode not in SLOT_MODES:
            return [], "charger_slot_mode_invalid"

        raw_limit = raw.get("limit_a")
        if raw_limit in (None, ""):
            limit_a = None
        elif isinstance(raw_limit, bool):
            return [], "charger_slot_limit_invalid"
        else:
            try:
                limit_val = float(raw_limit)
            except (TypeError, ValueError):
                return [], "charger_slot_limit_invalid"
            if not math.isfinite(limit_val) or limit_val < min_a or limit_val > max_a:
                return [], "charger_slot_limit_invalid"
            limit_a = int(limit_val) if limit_val.is_integer() else limit_val

        raw_id = raw.get("slot_id")
        if isinstance(raw_id, str) and raw_id.strip() and raw_id.strip() not in used_ids:
            slot_id = raw_id.strip()
        else:
            while f"slot_{next_id}" in used_ids:
                next_id += 1
            slot_id = f"slot_{next_id}"
        used_ids.add(slot_id)

        slot = {
            "slot_id": slot_id,
            "enabled": bool(raw.get("enabled", True)),
            "days": days,
            "start": start_parsed[2],
            "end": end_parsed[2],
            "mode": mode,
            "limit_a": limit_a,
        }
        if any(slots_overlap(slot, existing) for existing in normalized):
            return [], "overlapping_slots"
        normalized.append(slot)

    return normalized, None


class ChargerOptionsFlowMixin:
    """Mixed into OptionsFlowHandler (needs config_entry, config_data, _save_and_finish)."""

    def _chargers(self) -> list[dict]:
        return [dict(c) for c in self.config_entry.data.get("chargers", [])]

    async def async_step_chargers(self, user_input=None):
        if not self._chargers():
            return await self.async_step_charger_edit()
        options = [
            "charger_edit", "charger_vehicles", "charger_departures", "charger_slots",
            "charger_advanced", "charger_remove",
        ]
        if OCPP_ONLY:
            options.remove("charger_departures")
            options.remove("charger_slots")
        return self.async_show_menu(
            step_id="chargers", menu_options=options,
            description_placeholders={
                "charger": await _status_line(self.hass, self.config_entry, self._chargers()[0]),
            },
        )

    async def async_step_charger_backend(self, user_input=None):
        """Backend first, so charger_edit shows only its fields; a device fills in the entities."""
        current = (self._chargers() or [{}])[0]
        if user_input is not None:
            self._charger_backend = user_input["backend"]
            device_id = user_input.get("device_id")
            self._charger_detected = {}
            if self._charger_backend == BACKEND_ENTITY and device_id:
                entries = er.async_entries_for_device(er.async_get(self.hass), device_id)
                self._charger_detected = detect_charger_entities(entries, self.hass.states)
            self._charger_hide_entities = bool(
                self._charger_detected.get("integration") in _VERIFIED
                and not current.get("charger_key")
                and self._charger_detected.get("current_entity")
                and self._charger_detected.get("power_sensor")
            )
            if self._charger_backend == BACKEND_OCPP16 and not current.get("charge_point_id"):
                return await self.async_step_charger_ocpp()
            return await self.async_step_charger_edit()
        schema = vol.Schema({
            vol.Required("backend", default=current.get("backend", BACKEND_ENTITY)):
                _select([BACKEND_ENTITY, BACKEND_OCPP16], "charger_backend"),
            vol.Optional("device_id"): DeviceSelector(DeviceSelectorConfig(entity={"domain": "number"})),
        })
        return self.async_show_form(step_id="charger_backend", data_schema=schema)

    async def async_step_charger_ocpp(self, user_input=None):
        """The address to put in the charger: its id arrives with its first call."""
        current = (self._chargers() or [{}])[0]
        server = self._ocpp_server = await _ocpp_server(
            self.hass, self.config_entry, int(current.get("ocpp_port") or 9000))
        if server.error is not None:
            return await self.async_step_charger_edit()  # nothing to wait for; it says why
        host = getattr(getattr(self.hass.config, "api", None), "local_ip", None) or "homeassistant.local"
        return self.async_show_menu(
            # The first option shows this screen again, with whoever has called since.
            step_id="charger_ocpp", menu_options=["charger_ocpp", "charger_edit"],
            description_placeholders={
                "url": f"ws://{host}:{server.port}/",
                "seen": ", ".join(server.seen_unknown()) or "—",
            },
        )

    @callback
    def async_remove(self) -> None:
        """An abandoned setup leaves no OCPP server listening for nobody."""
        server = getattr(self, "_ocpp_server", None)
        if server is not None and not server._drivers:
            self.hass.async_create_task(server.async_stop())

    async def async_step_charger_edit(self, user_input: dict[str, Any] | None = None):
        backend = BACKEND_OCPP16 if OCPP_ONLY else getattr(self, "_charger_backend", None)
        if backend is None:
            return await self.async_step_charger_backend()
        chargers = self._chargers()
        current = chargers[0] if chargers else {}
        three_phase = bool(self.config_entry.data.get(CONF_THREE_PHASE_ENABLED, False))
        # Also with the protection set up but off: its switch turns it on
        # without asking for the charger's phase.
        show_phase = three_phase or any(
            self.config_entry.data.get(sensor) for sensor, _fuse in PHASE_CONFIG.values()
        )
        errors: dict[str, str] = {}
        detected = getattr(self, "_charger_detected", {})
        hide = getattr(self, "_charger_hide_entities", False)
        if user_input is not None:
            if hide:  # not on the form: the entities are the ones found by key
                user_input = {**{k: detected[k] for k in ENTITY_FIELDS if detected.get(k)}, **user_input}
            data = {
                **user_input,
                "phases": int(user_input["phases"]),
                "backend": backend,
                # Set on the advanced screen; a new charger starts from its entity's minimum.
                "min_current_a": float(current.get(
                    "min_current_a", _entity_limits(self.hass, user_input.get("current_entity"))[0])),
                "max_current_a": float(user_input["max_current_a"]),
            }
            # Also set there; it stays inside the limits.
            data["safe_current_a"] = min(
                max(float(current.get("safe_current_a", 6)), data["min_current_a"]),
                data["max_current_a"],
            )
            if backend == BACKEND_ENTITY:
                # A pause switch is known only from the table, or kept from the stored charger.
                pause = {
                    detected.get("switch_entity") if detected.get("switch_inverted") else None,
                    current.get("switch_entity") if current.get("switch_inverted") else None,
                }
                data["switch_inverted"] = data.get("switch_entity") in pause - {None}
            errors = validate_charger(
                data, three_phase, self.hass, new=not current.get("charger_key"))
            if errors.keys() & ENTITY_FIELDS:
                self._charger_hide_entities = hide = False  # the user has to see them to fix them
            if not errors:
                # charger_key is immutable: IDs, entities and history hang on it.
                key = current.get("charger_key") or slugify(data["name"]) or "charger"
                defaults = {
                    "mode": "off", "priority": "battery_first", "enabled": True,
                    "control_enabled": False, "time_slots": [], "departures": {},
                }
                # A cleared optional field is absent from user_input: store None.
                # Hidden fields are not in the form, so they keep their value.
                cleared = {
                    name: data.get(name) for name in OPTIONAL_FIELDS
                    if _shown(name, backend, show_phase)
                }
                self.config_data["chargers"] = [
                    {**defaults, **current, **data, **cleared, "charger_key": key},
                ]
                if backend == BACKEND_OCPP16:
                    self._ocpp_server = None  # the reload puts this charger on it
                return await self._save_and_finish()

        # A picked device overrides the stored entities, unmatched roles included.
        # After an error, only what was submitted: a field the user emptied stays empty.
        c = {**current, **detected} if user_input is None else user_input
        seen = _seen_stations(self.hass, self.config_entry) if backend == BACKEND_OCPP16 else []
        if user_input is None and seen and not c.get("charge_point_id"):
            c = {**c, "charge_point_id": seen[0]}
        if user_input is None and getattr(getattr(self, "_ocpp_server", None), "error", None):
            errors["base"] = "ocpp_port_busy"
        max_a = _entity_limits(self.hass, c.get("current_entity"))[1]
        schema = vol.Schema({
            vol.Required("name", default=c.get("name", "Wallbox")): str,
            _opt("current_entity", c): _entity("number"),
            _opt("power_sensor", c): _entity("sensor"),
            _opt("switch_entity", c): _entity("switch"),
            _opt("status_sensor", c): _entity(["sensor", "binary_sensor"]),
            _opt("current_sensor", c): _entity("sensor"),
            _opt("session_energy_sensor", c): _entity("sensor"),
            _opt("charge_point_id", c): SelectSelector(SelectSelectorConfig(
                options=seen, custom_value=True, mode=SelectSelectorMode.DROPDOWN)) if seen else str,
            _opt("auth_secret", c): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            vol.Required("phases", default=str(c.get("phases", 1))): _select(["1", "3"], "charger_phases"),
            _opt("phase", c): _select(PHASE_VALUES, "battery_phase"),
            vol.Required("max_current_a", default=c.get("max_current_a", max_a)): _number(1, 80, 1, "A"),
            vol.Optional("outside_grid_meter", default=bool(c.get("outside_grid_meter", False))): bool,
        })
        schema = vol.Schema({
            k: v for k, v in schema.schema.items()
            if _shown(str(k), backend, show_phase) and not (hide and str(k) in ENTITY_FIELDS)
        })
        return self.async_show_form(step_id="charger_edit", data_schema=schema, errors=errors or None)

    async def async_step_charger_advanced(self, user_input=None):
        """Values whose defaults suit almost every charger."""
        chargers = self._chargers()
        charger = chargers[0]
        low, high = _charger_current_bounds(charger)
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input["min_current_a"] > high:
                errors["min_current_a"] = "charger_limits_invalid"
            else:
                # The safe current stays inside the limits, as on the charger screen.
                safe = max(user_input["safe_current_a"], user_input["min_current_a"])
                self.config_data["chargers"] = [
                    {**charger, **user_input, "safe_current_a": safe}, *chargers[1:],
                ]
                return await self._save_and_finish()
        c = charger if user_input is None else user_input
        schema: dict[Any, Any] = {
            vol.Required("min_current_a", default=c.get("min_current_a", low)): _number(1, 32, 1, "A"),
            vol.Required("safe_current_a", default=c.get("safe_current_a", low)): _number(1, high, 1, "A"),
            vol.Required("nominal_voltage_v", default=c.get("nominal_voltage_v", 230)): _number(100, 400, 1, "V"),
            vol.Required("latency_s", default=c.get("latency_s", 10)): _number(2, 120, 1, "s"),
        }
        if charger.get("backend") == BACKEND_OCPP16:
            schema[vol.Required("connector_id", default=int(c.get("connector_id") or 1))] = (
                vol.All(int, vol.Range(min=1)))
            schema[vol.Required("ocpp_port", default=int(c.get("ocpp_port") or 9000))] = (
                vol.All(int, vol.Range(min=1, max=65535)))
        return self.async_show_form(
            step_id="charger_advanced", data_schema=vol.Schema(schema), errors=errors or None)

    async def async_step_charger_departures(self, user_input=None):
        """D12: weekly departure calendar (the datetime entity overrides once)."""
        chargers = self._chargers()
        charger = chargers[0]
        if user_input is not None:
            charger["departures"] = {d: user_input[d] for d in WEEKDAYS if user_input.get(d)}
            self.config_data["chargers"] = [charger, *chargers[1:]]
            return await self._save_and_finish()
        stored = charger.get("departures") or {}
        schema = vol.Schema({_opt(day, stored): TimeSelector() for day in WEEKDAYS})
        return self.async_show_form(step_id="charger_departures", data_schema=schema)

    async def async_step_charger_vehicles(self, user_input=None):
        """The charger's cars, one screen each, like the excluded devices: the
        stored ones first (to change or remove), then new ones."""
        self._vehicles: list[dict] = []
        self._vehicle_cursor = 0
        return await self.async_step_charger_vehicle()

    async def async_step_charger_vehicle(self, user_input: dict[str, Any] | None = None):
        charger = self._chargers()[0]
        stored = vehicles_of(charger)
        current = stored[self._vehicle_cursor] if self._vehicle_cursor < len(stored) else {}
        charger_phases = int(charger.get("phases", 1))
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("remove_vehicle"):
                self._vehicle_cursor += 1
                return await self.async_step_charger_more_vehicles()
            if all(user_input.get(name) for name in VEHICLE_FIELDS):
                # over the stored car: its SOC target is the card's slider, not a field
                vehicle = {
                    **current,
                    **{name: user_input[name] for name in VEHICLE_FIELDS},
                    "capacity_kwh": float(user_input["capacity_kwh"]),
                }
                if charger_phases == 3:
                    vehicle["vehicle_phases"] = int(
                        user_input.get(
                            "vehicle_phases", current.get("vehicle_phases", 3)
                        )
                    )
                else:
                    vehicle.pop("vehicle_phases", None)
                self._vehicles.append(vehicle)
                self._vehicle_cursor += 1
                return await self.async_step_charger_more_vehicles()
            errors["base"] = "vehicle_incomplete"
        c = current if user_input is None else user_input
        schema = {
            # Only a stored car can be removed; a new one is just not added.
            **({vol.Optional("remove_vehicle", default=False): bool} if current else {}),
            _opt("name", c): str,
            _opt("soc_sensor", c): _entity("sensor"),
            _opt("capacity_kwh", c): _number(1, 250, 0.5, "kWh"),
            _opt("connected_sensor", c): _entity(["binary_sensor", "sensor"]),
        }
        if charger_phases == 3:
            schema[vol.Required(
                "vehicle_phases",
                default=str(c.get("vehicle_phases", 3)),
            )] = _select(["1", "3"], "charger_phases")
        schema = vol.Schema(schema)
        return self.async_show_form(
            step_id="charger_vehicle", data_schema=schema, errors=errors or None,
            description_placeholders={"number": str(len(self._vehicles) + 1)},
        )

    async def async_step_charger_more_vehicles(self, user_input=None):
        chargers = self._chargers()
        more_stored = self._vehicle_cursor < len(vehicles_of(chargers[0]))
        full = len(self._vehicles) >= MAX_VEHICLES
        if user_input is None and not full:
            return self.async_show_form(
                step_id="charger_more_vehicles",
                data_schema=vol.Schema({vol.Required("add_more", default=more_stored): bool}),
                description_placeholders={
                    "count": str(len(self._vehicles)), "max": str(MAX_VEHICLES),
                },
            )
        if not full and user_input.get("add_more"):
            return await self.async_step_charger_vehicle()
        charger = {k: v for k, v in chargers[0].items() if k not in LEGACY_VEHICLE_KEYS}
        charger["vehicles"] = self._vehicles
        charger.pop("last_vehicle", None)  # an index into the old list
        # A removed car's target slider would stay behind as a dead entity.
        registry = er.async_get(self.hass)
        for index in range(len(self._vehicles), MAX_VEHICLES):
            entity_id = registry.async_get_entity_id(
                "number", "omnibattery",
                f"omnibattery_charger_{charger['charger_key']}_{vehicle_target_kind(index)}",
            )
            if entity_id:
                registry.async_remove(entity_id)
        if not any(car.get("connected_sensor") for car in self._vehicles):
            entity_id = registry.async_get_entity_id(
                "select", "omnibattery", f"omnibattery_charger_{charger['charger_key']}_vehicle")
            if entity_id:
                registry.async_remove(entity_id)
        self.config_data["chargers"] = [charger, *chargers[1:]]
        return await self._save_and_finish()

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
                validated, err = validate_charger_slots([*slots, slot], charger)
                if err is not None:
                    errors["base"] = err
                else:
                    slots = validated
            if not errors:
                charger["time_slots"] = slots
                self.config_data["chargers"] = [charger, *chargers[1:]]
                return await self._save_and_finish()
        min_a, max_a = _charger_current_bounds(charger)
        schema = vol.Schema({
            vol.Required("days", default=list(WEEKDAYS)): _select(WEEKDAYS, "weekday", multiple=True),
            vol.Required("start", default="00:00:00"): TimeSelector(),
            vol.Required("end", default="06:00:00"): TimeSelector(),
            vol.Required("mode", default=MODE_FAST): _select(SLOT_MODES, "charger_mode"),
            vol.Optional("limit_a"): _number(min_a, max_a, 1, "A"),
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
