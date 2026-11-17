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

from ..infra.external_loads import _CHARGING_SUBSTRINGS, _PRESENT_STATES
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

_LOGGER = logging.getLogger(__name__)

_FAULT_SUBSTRINGS = ("fault", "error", "fehler", "fallo", "storing")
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


def normalize_status(raw: str | None, power_w: float | None) -> str:
    """Map a free-text wallbox status (any language) to a normalized state."""
    if power_w is not None and power_w > CHARGING_POWER_W:
        return STATUS_CHARGING
    if raw is None:
        # No status entity: presence unknowable, assume a car may be there.
        return STATUS_PLUGGED if power_w is not None else STATUS_UNAVAILABLE
    value = raw.strip().lower()
    if value in ("unknown", "unavailable"):
        return STATUS_PLUGGED if power_w is not None else STATUS_UNAVAILABLE
    if any(s in value for s in _FAULT_SUBSTRINGS):
        return STATUS_FAULT
    if value in _PRESENT_STATES or any(s in value for s in _CHARGING_SUBSTRINGS):
        # "charging" with no power = plugged, waiting (suspended by EV/EVSE).
        return STATUS_PLUGGED
    # OCPP 1.6 states as lbbrhzn publishes them.
    if value in ("preparing", "suspendedev", "suspendedevse", "finishing"):
        return STATUS_PLUGGED
    return STATUS_IDLE


class EntityChargerDriver(ChargerDriver):
    def __init__(self, hass, config: dict) -> None:
        self.hass = hass
        self._cfg = config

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
        )

    def telemetry(self) -> ChargerTelemetry:
        cfg = self._cfg
        states = self.hass.states
        power_state = states.get(cfg["power_sensor"])
        power_w = _watts(power_state)
        status_entity = cfg.get("status_sensor")
        status_state = states.get(status_entity) if status_entity else None
        raw = None if status_state is None else str(status_state.state)
        current_state = states.get(cfg["current_entity"])
        energy = cfg.get("session_energy_sensor")
        sampled = getattr(power_state, "last_reported", None) or getattr(
            power_state, "last_updated", None
        )
        return ChargerTelemetry(
            status=normalize_status(raw, power_w),
            power_w=power_w,
            current_a=_float(states.get(cfg["current_sensor"])) if cfg.get("current_sensor") else None,
            session_energy_kwh=_float(states.get(energy)) if energy else None,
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

    async def pause(self) -> ChargerCommandResult:
        switch = self._cfg.get("switch_entity")
        if switch:
            return await self._call("switch", "turn_off", {"entity_id": switch})
        if self.capabilities().zero_is_pause:
            return await self.set_limit(0)
        return ChargerCommandResult(False, "cannot_pause")

    async def resume(self) -> ChargerCommandResult:
        switch = self._cfg.get("switch_entity")
        if switch:
            return await self._call("switch", "turn_on", {"entity_id": switch})
        return ChargerCommandResult(True, "no_switch")


def _float_attr(state: Any, name: str) -> float | None:
    if state is None:
        return None
    try:
        return float(state.attributes.get(name))
    except (TypeError, ValueError):
        return None
