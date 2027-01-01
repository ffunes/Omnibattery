"""Charger backend over the HA entities of an installed wallbox integration.

Same idea as ``drivers/esphome.py`` for batteries: read ``hass.states``, write
through ``number.set_value`` / ``switch.turn_on|off``. Works with lbbrhzn/ocpp,
go-e, Easee, Wallbox, evcc... There is no command acknowledgement: the manager
judges delivery by the measured power following the limit.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from homeassistant.util import dt as dt_util

from ..infra.external_loads import _PRESENT_STATES
from .base import (
    CHARGING_POWER_W,
    STATUS_CHARGING,
    STATUS_FAULT,
    STATUS_IDLE,
    STATUS_PLUGGED,
    STATUS_UNAVAILABLE,
    ChargerCapabilities,
    ChargerCommandResult,
    ChargerDriver,
    ChargerTelemetry,
)
from .brands import InstalledBrand

_LOGGER = logging.getLogger(__name__)

# Vocabularies taken from the integrations' source (2026-11): HA Wallbox
# ChargerStatus, Easee easee_status keys, Zaptec charger_operation_mode, the
# OCPP 1.6 ChargePointStatus that lbbrhzn/ocpp publishes, plus binary sensors.
# "No car" needs a positive match: an unknown text is read as a car that may be
# there (pausing a wallbox must not make it look empty and never resume).
_NO_CAR = frozenset({
    "disconnected", "available", "idle", "unplugged", "not connected",
    "not_connected", "no car", "no_car", "no vehicle", "no_vehicle", "off",
    "no_ev_connected",  # Peblar cp_state
    "false", "not_home", "away", "absent",
})
_FAULT_SUBSTRINGS = ("fault", "error", "erratic", "fehler", "fallo", "storing")
_PLUGGED_SUBSTRINGS = (
    "wait", "await", "ready", "pause", "complet", "finish", "connected_",
    "car connected", "suspended", "preparing", "scheduled", "authent", "authoriz",
)
# A wallbox status that mentions charging, by substring: for a status sensor
# "Ready to charge" or "Discharging" still means a car is there. The excluded
# devices' activity sensors match whole words instead (#975), so this set lives
# here now.
_CHARGING_SUBSTRINGS = (
    "charg",     # EN/FR: charging, charge, chargement
    "cargand",   # ES: cargando
    "carreg",    # CA/PT: carregant, carregando
    "laden",     # NL/DE: laden, ladend
    "caricand",  # IT: caricando
    "carica",    # IT: in carica
    "ladd",      # SV: laddar, laddning
    "lading",    # NO/DA: lading, oplading
)
STALE_POWER_S = 300  # a power sensor silent this long is not telemetry
_ABSENT = ("unknown", "unavailable", None)


def _float(state: Any) -> float | None:
    if state is None or state.state in _ABSENT:
        return None
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _watts(state: Any) -> float | None:
    value = _float(state)
    if value is None:
        return None
    unit = str(state.attributes.get("unit_of_measurement", "W"))
    return value * 1000.0 if unit.lower() == "kw" else value


def _kwh(state: Any) -> float | None:
    value = _float(state)
    if value is None:
        return None
    unit = str(state.attributes.get("unit_of_measurement", "kWh"))
    return value / 1000.0 if unit.lower() == "wh" else value


def _age_s(state: Any) -> float | None:
    moment = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
    return None if moment is None else (dt_util.utcnow() - moment).total_seconds()


def normalize_status(raw: str | None, power_w: float | None) -> tuple[str, bool]:
    """(normalized status, presence confirmed) for a free-text wallbox status."""
    if power_w is not None and power_w > CHARGING_POWER_W:
        return STATUS_CHARGING, True
    if raw is None:
        # No status entity: presence unknowable, assume a car may be there.
        return (STATUS_PLUGGED if power_w is not None else STATUS_UNAVAILABLE), False
    value = raw.strip().lower()
    if value in ("unknown", "unavailable"):
        return (STATUS_PLUGGED if power_w is not None else STATUS_UNAVAILABLE), False
    if value in _NO_CAR:
        return STATUS_IDLE, True
    if any(s in value for s in _FAULT_SUBSTRINGS):
        return STATUS_FAULT, True
    confirmed = (
        value in _PRESENT_STATES
        or any(s in value for s in _CHARGING_SUBSTRINGS)
        or any(s in value for s in _PLUGGED_SUBSTRINGS)
    )
    return STATUS_PLUGGED, confirmed


class EntityChargerDriver(ChargerDriver):
    def __init__(self, hass, config: dict, brand: InstalledBrand | None = None) -> None:
        self.hass = hass
        self._cfg = config
        self._brand = brand  # None: an integration the registry does not know

    def capabilities(self) -> ChargerCapabilities:
        cfg = self._cfg
        number = self.hass.states.get(cfg["current_entity"])
        number_min = _float_attr(number, "min")
        return ChargerCapabilities(
            min_current_a=float(cfg.get("min_current_a", 6)),
            max_current_a=float(cfg.get("max_current_a", 16)),
            current_step_a=float(_float_attr(number, "step") or 1.0),
            phases=int(cfg.get("phases", 1)),
            nominal_voltage_v=float(cfg.get("nominal_voltage_v", 230)),
            zero_is_pause=number_min is not None and number_min <= 0,
            confirms_commands=False,
            latency_s=float(cfg.get("latency_s", 10)),
            has_session_energy=bool(cfg.get("session_energy_sensor")),
            reports_presence=bool(cfg.get("status_sensor")),
        )

    def telemetry(self) -> ChargerTelemetry:
        cfg = self._cfg
        states = self.hass.states
        power_state = states.get(cfg["power_sensor"])
        power_w = _watts(power_state)
        current_a = _float(states.get(cfg["current_sensor"])) if cfg.get("current_sensor") else None
        status_entity = cfg.get("status_sensor")
        status_state = states.get(status_entity) if status_entity else None
        raw = None if status_state is None else str(status_state.state)
        age = _age_s(power_state)
        # A quiet sensor holds its last value (many publish on change only):
        # it is unknown only while the wallbox itself says it is charging.
        if age is not None and age > STALE_POWER_S and raw is not None:
            text = raw.strip().lower()
            if text not in _NO_CAR and any(s in text for s in _CHARGING_SUBSTRINGS):
                power_w = None
        current_state = states.get(cfg["current_entity"])
        energy = cfg.get("session_energy_sensor")
        sampled = getattr(power_state, "last_reported", None) or getattr(
            power_state, "last_updated", None
        )
        status, confirmed = normalize_status(raw, power_w)
        if power_w is None and current_a is not None and status != STATUS_UNAVAILABLE:
            # Missing power: current x voltage, only from a live current sensor.
            power_w = self.capabilities().amps_to_w(current_a)
            if power_w > CHARGING_POWER_W:
                status = STATUS_CHARGING
        return ChargerTelemetry(
            status=status,
            power_w=power_w,
            current_a=current_a,
            session_energy_kwh=_kwh(states.get(energy)) if energy else None,
            presence_confirmed=confirmed,
            limit_a=_float(current_state),
            sampled_at=sampled or dt_util.utcnow(),
        )

    async def _call(self, domain: str, service: str, data: dict) -> ChargerCommandResult:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except Exception as err:  # noqa: BLE001 - any backend error is a rejection
            _LOGGER.warning("Charger %s.%s failed: %s", domain, service, err)
            return ChargerCommandResult(False, str(err))
        return ChargerCommandResult(True)

    async def set_limit(self, current_a: float | None) -> ChargerCommandResult:
        value = float(self._cfg.get("max_current_a", 16)) if current_a is None else current_a
        return await self._call(
            "number", "set_value",
            {"entity_id": self._cfg["current_entity"], "value": value},
        )

    def _stopped_state(self) -> str:
        # A pause switch (switch_inverted: V2C) is on while the car is stopped.
        return "on" if self._cfg.get("switch_inverted") else "off"

    def stopped(self) -> bool:
        switch = self._cfg.get("switch_entity")
        current = self.hass.states.get(switch) if switch else None
        return current is not None and current.state == self._stopped_state()

    def stop_blocks_authorization(self) -> bool:
        found = self._brand
        if found is None or not found.brand.stop_blocks_authorization or not found.authorized_sensor:
            return False
        # Only "off" is a session waiting to be authorised: "unknown" is a
        # charger that asks for none, and a missing reading proves nothing.
        authorized = self.hass.states.get(found.authorized_sensor)
        return authorized is not None and authorized.state == "off" and self.stopped()

    async def pause(self) -> ChargerCommandResult:
        switch = self._cfg.get("switch_entity")
        if switch:
            # Stopped and not drawing: nothing to stop. Zaptec reads off unless
            # charging and rejects that stop, which counted toward the Repair.
            if self.stopped():
                tel = self.telemetry()
                if tel.power_known and tel.drawing_w <= CHARGING_POWER_W:
                    return ChargerCommandResult(True)
            return await self._call(
                "switch", f"turn_{self._stopped_state()}", {"entity_id": switch}
            )
        if self.capabilities().zero_is_pause:
            return await self.set_limit(0)
        return ChargerCommandResult(False, "cannot_pause")

    async def async_close(self, safe_current_a: float | None = None) -> None:
        """D11 with entities: no backend default exists, so on a clean stop a
        controlled charger is left charging at the safe current."""
        if safe_current_a:
            await self.resume()
            await self.set_limit(float(safe_current_a))

    async def resume(self) -> ChargerCommandResult:
        switch = self._cfg.get("switch_entity")
        if switch:
            service = "turn_off" if self._cfg.get("switch_inverted") else "turn_on"
            return await self._call("switch", service, {"entity_id": switch})
        return ChargerCommandResult(True, "no_switch")


def _float_attr(state: Any, name: str) -> float | None:
    if state is None:
        return None
    try:
        return float(state.attributes.get(name))
    except (TypeError, ValueError):
        return None
