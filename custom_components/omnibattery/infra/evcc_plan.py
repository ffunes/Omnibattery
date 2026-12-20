"""evcc's own charging plan, read from evcc for the excluded devices whose
planned end is an entity of the ha-evcc integration
(docs/plans/evcc-compatibilidad-real.md).

ha-evcc exposes when a plan starts and ends, not its slots; evcc's REST API
has them and asks no password. The end entity's registry entry names the
ha-evcc config entry (evcc's address) and, in its unique_id, the loadpoint's
title, which evcc's ``/api/state`` turns into the loadpoint's number. A poll
fills a cache every 30 s; ``ExternalLoads`` only reads it.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import slugify

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

EVCC_PLATFORM = "evcc_intg"
POLL_INTERVAL = timedelta(seconds=30)
# How long the last plan read still counts while evcc does not answer.
PLAN_HOLD = timedelta(minutes=60)
# Loadpoints are renumbered only when evcc's configuration changes.
_RESOLVE_EVERY = timedelta(minutes=10)
_TIMEOUT = aiohttp.ClientTimeout(total=5)


def is_evcc_entity(hass: "HomeAssistant", entity_id: str | None) -> bool:
    """Whether ``entity_id`` belongs to the ha-evcc integration."""
    if not entity_id:
        return False
    entry = er.async_get(hass).async_get(entity_id)
    return entry is not None and entry.platform == EVCC_PLATFORM


def carries_plan(hass: "HomeAssistant", entity_id: str | None) -> bool:
    """Whether the plan's slots come with ``entity_id``: ha-evcc's projected
    plan end (read from evcc), or an entity with a ``plan`` attribute (evcc
    gives ``null`` while there is no plan, so the key counts, not a list)."""
    if not entity_id:
        return False
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None and entry.platform == EVCC_PLATFORM:
        return entry.unique_id.endswith("_plan_projected_end")
    state = hass.states.get(entity_id)
    return state is not None and "plan" in state.attributes


def loadpoint_number(unique_id: str, entry_title: str, loadpoints: list) -> int | None:
    """The 1-based number of the loadpoint a ha-evcc unique_id names, None
    when none or more than one fits.

    ha-evcc builds it as ``evcc_intg.<entry title>_<loadpoint title>_<key>``,
    each slugified; evcc numbers its loadpoints in ``/api/state`` order.
    """
    rest = unique_id.removeprefix(f"{EVCC_PLATFORM}.")
    prefix = f"{slugify(entry_title)}_"
    if rest.startswith(prefix):
        rest = rest[len(prefix):]
    slugs = [slugify(str(lp.get("title") or "")) if isinstance(lp, dict) else "" for lp in loadpoints]
    fits = [(len(slug), number) for number, slug in enumerate(slugs, 1) if slug and rest.startswith(f"{slug}_")]
    if not fits:
        return None
    longest = max(length for length, _ in fits)
    numbers = [number for length, number in fits if length == longest]
    return numbers[0] if len(numbers) == 1 else None


class EvccPlanReader:
    """The last plan evcc gave for each ha-evcc end entity."""

    def __init__(self, hass: "HomeAssistant") -> None:
        self._hass = hass
        # End entity -> (evcc's plan answer, read at, UTC).
        self._plans: dict[str, tuple[dict, datetime]] = {}
        # End entity -> (evcc's base URL, loadpoint number, resolved at).
        self._targets: dict[str, tuple[str, int, datetime]] = {}
        self._warned: set[str] = set()

    def plan(self, entity_id: str, now: datetime) -> dict | None:
        """evcc's last plan answer for ``entity_id``; None when there is none
        or it is older than PLAN_HOLD."""
        cached = self._plans.get(entity_id)
        if cached is None or now.astimezone(UTC) - cached[1] > PLAN_HOLD:
            return None
        return cached[0]

    async def async_refresh(self, entity_ids, now: datetime | None = None) -> None:
        """Read evcc's plan for each ha-evcc entity in ``entity_ids``."""
        now = (now or datetime.now(UTC)).astimezone(UTC)
        for entity_id in entity_ids:
            target = await self._target(entity_id, now)
            if target is None:
                continue
            base, number = target
            answer = await self._get_json(f"{base}/api/loadpoints/{number}/plan")
            if isinstance(answer, dict):
                self._plans[entity_id] = (answer, now)
            else:
                # Ask again which loadpoint it is: evcc may have been reconfigured.
                self._targets.pop(entity_id, None)

    async def _target(self, entity_id: str, now: datetime) -> tuple[str, int] | None:
        known = self._targets.get(entity_id)
        if known is not None and now - known[2] < _RESOLVE_EVERY:
            return known[0], known[1]
        found = self._registry_entry(entity_id)
        if found is None:
            return None
        unique_id, host, title = found
        base = (host if host.startswith(("http://", "https://")) else f"http://{host}").rstrip("/")
        state = await self._get_json(f"{base}/api/state")
        if not isinstance(state, dict):
            return None
        # evcc before 0.200 wrapped its answers in "result".
        loadpoints = (state.get("result", state) or {}).get("loadpoints") or []
        number = loadpoint_number(unique_id, title, loadpoints)
        if number is None:
            if entity_id not in self._warned:
                self._warned.add(entity_id)
                _LOGGER.warning(
                    "evcc: no single loadpoint of %s matches %s; its slots cannot be copied",
                    base, entity_id,
                )
            return None
        self._warned.discard(entity_id)
        self._targets[entity_id] = (base, number, now)
        return base, number

    def _registry_entry(self, entity_id: str) -> tuple[str, str, str] | None:
        """(unique_id, evcc host, config entry title) of a ha-evcc entity."""
        entry = er.async_get(self._hass).async_get(entity_id)
        if entry is None or entry.platform != EVCC_PLATFORM or not entry.config_entry_id:
            return None
        config_entry = self._hass.config_entries.async_get_entry(entry.config_entry_id)
        host = config_entry.data.get("host") if config_entry is not None else None
        if not host:
            return None
        return entry.unique_id, str(host), config_entry.title

    async def _get_json(self, url: str) -> Any:
        """``url``'s JSON, or None on any failure (evcc down, a non-JSON page)."""
        # ha-evcc reads evcc without certificate checks; so must we, to reach it at all.
        session = async_get_clientsession(self._hass, verify_ssl=False)
        try:
            async with session.get(url, timeout=_TIMEOUT) as response:
                if response.status != 200:
                    return None
                return await response.json(content_type=None)
        except Exception as err:  # noqa: BLE001 - evcc unreachable must never break the plan
            _LOGGER.debug("evcc: %s did not answer: %s", url, err)
            return None
