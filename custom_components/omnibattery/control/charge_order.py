"""Which battery is filled first.

The one named in *Charge priority* always goes first. Behind it, or without a
name, the batteries take turns: the emptiest leads, and it keeps the lead until
it is :data:`TURN_YIELD_SOC` points ahead of another one. Without the turns the
same battery would lead every low-sun day, because the fleet is level again each
morning, and the others would never charge.

How the power is split among them is decided in ``control/power_distribution.py``.

On a day the forecast cannot fill them, the DC-coupled one leads instead: its
photovoltaic input never leaves DC, so scarce kilowatt-hours lose the least
there.

Two things about "scarce" that cost real time on the reference installation:

* it is measured against the room in the **DC-coupled battery**, not the room in
  the whole fleet. Asking "is there enough to fill everything" is almost never
  true on a mixed installation, so every day came out scarce and the AC battery
  was passed over on all of them -- while its own empty capacity was most of
  what made the day look scarce. It sat at its 12 % floor taking 0.02 kWh in a
  day; measured against the DC battery's room, the next day it took 13.99 kWh.
  Beyond that room there is nothing left to concentrate, so the day stops being
  scarce at exactly the point the preference stops paying. That also retires the
  hybrid from the front as it fills, with nobody having to command it aside.
* the solar and consumption halves run off **one clock**.
  :func:`read_remaining_solar_kwh` keeps its own ``now``; left to itself it
  converts the solar side against a different minute than the consumption side
  was trimmed to, and a test that pins the clock moves only half the sum.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..const import DOMAIN, SCARCITY_HYSTERESIS_KWH
from ..drivers.base import can_take_setpoint
from ..solar_forecast import read_remaining_solar_kwh

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1
_SAVE_DELAY_S = 300.0

# The battery leading the charge hands over once it is this far ahead of the
# emptiest one (SOC points).
TURN_YIELD_SOC = 10.0
# Closer than this to the emptiest one is a tie: the one that has gone longest
# without charging leads.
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


def _is_dc_coupled(coordinator) -> bool:
    """Whether this battery's PV reaches it without an AC stage, and can be aimed.

    The commandability check is not incidental. ``scarce_solar_day`` asks whether
    today's sun fits inside the DC-coupled batteries, and answers by measuring
    their empty room. An observed battery's room is not room this integration can
    fill -- counting it inflates the measure, calls the day scarce, and parks the
    AC-coupled battery that could actually have taken the energy.
    """
    if not can_take_setpoint(coordinator):
        return False
    return bool(getattr(getattr(coordinator, "driver", None), "dc_coupled", False))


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


def battery_remaining_kwh(coordinator, controller=None):
    """How much room a battery still has, in kWh, or None if unknown.

    Measured to :func:`charge_ceiling_soc`; without a controller, to the
    battery's own ``max_soc``.
    """
    capacity = getattr(coordinator, "battery_capacity_kwh", 0) or 0
    if capacity <= 0 and coordinator.data:
        capacity = coordinator.data.get("battery_total_energy") or 0
    if not capacity:
        return None
    soc = coordinator.data.get("battery_soc") if coordinator.data else None
    if soc is None:
        return None
    ceiling = charge_ceiling_soc(coordinator, controller)
    return max(0.0, capacity * (ceiling - float(soc)) / 100.0)


def charge_outlook_kwh(controller, now=None):
    """``(surplus still expected today, the room it is measured against)`` in kWh.

    Both halves have to describe the same stretch of day. The solar half comes
    from :func:`read_remaining_solar_kwh`, the integration's one normalized
    answer to "how much is still to come" -- a provider's remaining figure passes
    through untouched, a legacy whole-day sensor is converted once, and either
    unit is handled there. Consumption is cut to the part of its own measurement
    window still ahead, because a whole-day average against a remaining forecast
    tilts every afternoon towards scarcity.

    None while any input is missing, or while no battery is DC-coupled, which
    both mean "no opinion" rather than "scarce".
    """
    tracker = getattr(controller, "_consumption_tracker", None)
    if tracker is None:
        return None

    dc_coupled = [
        coordinator for coordinator in getattr(controller, "coordinators", [])
        if _is_dc_coupled(coordinator)
    ]
    if not dc_coupled:
        # Nothing to concentrate the scarce kilowatt-hours into, so the question
        # does not arise. Measuring against the fleet instead is the trap above.
        return None
    dc_room = sum(battery_remaining_kwh(c, controller) or 0.0 for c in dc_coupled)

    now = now or dt_util.now()
    # One clock for both halves -- see the module docstring.
    solar = read_remaining_solar_kwh(
        controller.hass, controller, now=now, update_controller=False
    )
    # "fallback"/"unsafe_zero" is how that module says it had nothing usable to
    # read. Taking its 0 kWh at face value would call every day scarce.
    if (
        solar is None
        or getattr(solar, "source", None) in (None, "fallback")
        or getattr(solar, "conversion", None) == "unsafe_zero"
    ):
        return None

    now_h = now.hour + now.minute / 60.0
    remaining_consumption = tracker.get_avg_daily_consumption()
    try:
        window_per_day = float(tracker.get_consumption_window_hours_per_day())
        if window_per_day > 0:
            t_end = tracker.estimate_t_end()
            ahead = float(tracker.consumption_window_hours_in_range(now_h, t_end))
            remaining_consumption *= max(0.0, ahead) / window_per_day
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            remaining_consumption += tracker.forecast_consumption_between(
                now, midnight + timedelta(hours=t_end)
            ).extra_kwh
    except Exception:  # noqa: BLE001 - an unlearned tracker keeps the whole-day figure
        pass

    return solar.remaining_kwh - remaining_consumption, dc_room


def scarce_solar_day(controller, now=None) -> bool:
    """Whether today's sun is worth concentrating in the DC-coupled battery.

    True while the expected surplus still fits in it. Beyond that the excess has
    to be shared out regardless, and there is nothing to gain by keeping the
    other batteries waiting.

    Latched: a forecast wanders all day, and without a band the charge order
    would follow it. An unknown outlook leaves the standing verdict alone.
    """
    scarce = bool(getattr(controller, "_scarce_solar_latched", False))
    outlook = charge_outlook_kwh(controller, now=now)
    if outlook is None:
        if not any(
            _is_dc_coupled(coordinator)
            for coordinator in getattr(controller, "coordinators", [])
        ):
            # No DC battery at all: not "unknown", genuinely never scarce, and a
            # latch left standing from a removed battery would outlive it.
            controller._scarce_solar_latched = False
            return False
        return scarce
    surplus, dc_room = outlook
    if scarce:
        if surplus > dc_room + SCARCITY_HYSTERESIS_KWH:
            scarce = False
    elif surplus < dc_room - SCARCITY_HYSTERESIS_KWH:
        scarce = True
    controller._scarce_solar_latched = scarce
    return scarce


def _soc(coordinator) -> float:
    """State of charge; unknown sorts with the full ones."""
    soc = (coordinator.data or {}).get("battery_soc")
    return 100.0 if soc is None else float(soc)


def _named(controller) -> str:
    return (getattr(controller, "charge_priority", "") or "").strip()


def _turn_holder(controller, batteries, scarce):
    """The battery whose turn it is to lead among these, or None without any.

    The named one takes no turns, it always leads. On a scarce day the turn is
    among the DC-coupled ones, which go ahead of the rest.
    """
    batteries = [c for c in batteries if c.name != _named(controller)]
    if scarce:
        batteries = [c for c in batteries if _is_dc_coupled(c)] or batteries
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
    holder = _turn_holder(controller, batteries, scarce_solar_day(controller))
    if holder is not None:
        turns.holder = holder.device_key


def charge_order(controller, batteries) -> list:
    """Batteries in the order they should be filled; moves no turn.

    The named one, then the one whose turn it is, then the emptiest first. On a
    scarce day the DC-coupled ones go ahead of the others, because the
    kilowatt-hours that do arrive are worth putting where the least of them is
    lost to conversion. Once the surplus no longer fits there the day counts as
    ample again, which is how an AC-coupled battery gets served without the
    hybrid ever being told to stand down.
    """
    named = _named(controller)
    scarce = scarce_solar_day(controller)
    holder = _turn_holder(controller, batteries, scarce)
    return sorted(batteries, key=lambda c: (
        c.name != named,
        scarce and not _is_dc_coupled(c),
        c is not holder,
        _soc(c),
    ))
