"""Which battery is filled first.

The one named in *Charge priority* always goes first. Behind it, or without a
name, the batteries take turns: the emptiest leads, and it keeps the lead until
it is :data:`TURN_YIELD_SOC` points ahead of another one. Without the turns the
same battery would lead every low-sun day, because the fleet is level again each
morning, and the others would never charge.

How the power is split among them is decided in ``control/power_distribution.py``.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store

from ..const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1
_SAVE_DELAY_S = 300.0

# The battery leading the charge hands over once it is this far ahead of the
# emptiest one (SOC points).
TURN_YIELD_SOC = 10.0
# Closer than this to the emptiest one is a tie: the one that has gone longest
# without charging leads. Behind the leader, one that is charging keeps its place
# until another one is this much emptier.
TURN_TIE_SOC = 5.0
# With no battery charging for this long, the next charge starts a new turn.
TURN_SESSION_GAP_S = 4 * 3600.0


class ChargeTurns:
    """Which battery leads the charge, kept across restarts."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store = Store(hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}.charge_turns")
        self.holder: str | None = None  # device_key
        self.last_charged: dict[str, float] = {}  # device_key -> epoch seconds
        self._save_pending = False

    async def async_load(self) -> None:
        """Restore the turn; a bad file must not stop setup."""
        try:
            data = await self._store.async_load()
            if data:
                self.last_charged = {key: float(at) for key, at in data["last_charged"].items()}
                self.holder = data["holder"]
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not load the charge turns")

    async def async_save(self) -> None:
        """Write the turn now."""
        await self._store.async_save(self._to_save())

    def _to_save(self) -> dict[str, Any]:
        self._save_pending = False
        return {"holder": self.holder, "last_charged": dict(self.last_charged)}

    def charged(self, batteries) -> None:
        """Note that these batteries are charging now."""
        if not batteries:
            return
        self.last_charged |= dict.fromkeys((c.device_key for c in batteries), time.time())
        if not self._save_pending:
            self._save_pending = True
            self._store.async_delay_save(self._to_save, _SAVE_DELAY_S)


def charge_ceiling_soc(coordinator, controller=None) -> float:
    """The state of charge this battery is being charged to.

    Normally its configured ``max_soc``. While a Weekly Full Charge or a Force
    Full Charge runs, the controller lifts it to 100 % (``_charge_ceiling_soc``),
    and the room has to be measured against that too. Measured against
    ``max_soc``, a battery that has reached it reads as full, its share of the
    charge drops to nothing, and it sits idle until every other battery has
    reached its own ``max_soc``, with the run's deadline still ahead.
    Observed: a 2.5 kW battery at its 95 % max_soc took 0 W for two and a half
    hours of a weekly grid charge beside a battery still filling, while the plan
    had it charging alongside; the watts its partner could not take were not
    drawn at all.

    Only a numeric answer is taken; anything else falls back to ``max_soc``.
    """
    ceiling = getattr(controller, "_charge_ceiling_soc", None) if controller is not None else None
    if callable(ceiling):
        value = ceiling(coordinator)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return float(getattr(coordinator, "max_soc", 100) or 100)


def _soc(coordinator) -> float:
    """State of charge; unknown sorts with the full ones."""
    soc = (coordinator.data or {}).get("battery_soc")
    return 100.0 if soc is None else float(soc)


def _named(controller) -> str:
    return (getattr(controller, "charge_priority", "") or "").strip()


def _turn_holder(controller, batteries):
    """The battery whose turn it is to lead among these, or None without any.

    The named one takes no turns, it always leads.
    """
    batteries = [c for c in batteries if c.name != _named(controller)]
    if not batteries:
        return None
    turns = getattr(controller, "_charge_turns", None)
    if turns is None:
        return min(batteries, key=_soc)
    emptiest = min(map(_soc, batteries))
    last = turns.last_charged
    if time.time() - max(last.values(), default=0.0) < TURN_SESSION_GAP_S:
        for coordinator in batteries:
            if (
                coordinator.device_key == turns.holder
                and _soc(coordinator) - emptiest < TURN_YIELD_SOC
            ):
                return coordinator
    return min(
        (c for c in batteries if _soc(c) - emptiest < TURN_TIE_SOC),
        key=lambda c: (last.get(c.device_key, 0.0), _soc(c)),
    )


def take_turn(controller, batteries) -> None:
    """Record who leads among all the batteries that can charge now."""
    turns = getattr(controller, "_charge_turns", None)
    if turns is None:
        return
    holder = _turn_holder(controller, batteries)
    if holder is not None:
        turns.holder = holder.device_key


def charge_order(controller, batteries) -> list:
    """Batteries in the order they should be filled; moves no turn.

    The named one, then the one whose turn it is, then the emptiest first.
    """
    named = _named(controller)
    holder = _turn_holder(controller, batteries)
    active = getattr(controller, "_active_charge_batteries", ())
    return sorted(batteries, key=lambda c: (
        c.name != named,
        c is not holder,
        _soc(c) - (TURN_TIE_SOC if c in active else 0),
    ))


def surplus_order(controller, batteries, active) -> list:
    """The order for the surplus beside a grid purchase, which holds the turns.

    The named one, then the emptiest; one already taking surplus keeps its place.
    """
    named = _named(controller)
    return sorted(batteries, key=lambda c: (
        c.name != named, _soc(c) - (TURN_TIE_SOC if c in active else 0)
    ))
