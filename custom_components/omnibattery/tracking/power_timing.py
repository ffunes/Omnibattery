"""How long each battery takes to follow an order, measured from normal operation.

Observation only: nothing in the control loop reads it. The time is the one
Omnibattery sees, from the order to the first reading that shows it done, so it
includes the delay of the reading; the interval between readings is kept next
to each measure as its precision. Shown in the diagnostics download.
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from statistics import median
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store

from ..const import DOMAIN, ENGAGE_STARTED_W
from ..infra.coordinator import _DELIVERED_POWER_KEYS

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1
_SAVE_DELAY_S = 300.0

KINDS = ("start", "reversal", "setpoint")

_KEEP = 50  # measures kept per battery, direction and kind
_MIN_MEASURES = 5
_MIN_STEP_W = 200.0
_REACHED = 0.1  # of the new order
_TIMEOUT_S = 60.0
_MAX_GAP_S = 30.0
# Upper edges of the groups by time stopped: a cold start is not a warm one.
_STOPPED_GROUPS_S = (("under_1_min", 60.0), ("1_to_30_min", 1800.0), ("over_30_min", float("inf")))


@dataclass
class _Pending:
    kind: str
    sign: int
    order_w: float
    at: float
    stopped_s: float | None


def _started_w(order_w: float) -> float:
    return min(ENGAGE_STARTED_W, 0.5 * abs(order_w))


def _reached(order_w: float, delivered_w: float) -> bool:
    return abs(delivered_w - order_w) < _REACHED * abs(order_w)


def _power_read_at(coordinator: Any) -> Any:
    """When the delivered power was last read; a tick may bring other data only."""
    return max(
        (
            at for keys, at in coordinator._last_update_times.items()
            if _DELIVERED_POWER_KEYS.intersection(keys)
        ),
        default=None,
    )


class PowerTiming:
    """Start, reversal and setpoint times for every battery of one entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}.power_timing"
        )
        # device_key -> "charge"/"discharge" -> kind ->
        #   {"measures": [[s, reading interval s, order W, s stopped or None]],
        #    "not_done": orders not followed within _TIMEOUT_S}
        self._data: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
        # device_key -> (last order, monotonic of the stop or None if not seen)
        self._orders: dict[str, tuple[float, float | None]] = {}
        self._pending: dict[str, _Pending] = {}
        # device_key -> (time of the last power reading, monotonic when seen)
        self._reads: dict[str, tuple[Any, float]] = {}
        self._save_pending = False

    async def async_load(self) -> None:
        """Restore the measures; a bad file must not stop setup."""
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not load the battery response times")
            return
        if isinstance(data, dict):
            self._data = data

    async def async_save(self) -> None:
        """Write the measures now."""
        await self._store.async_save(self._to_save())

    def _to_save(self) -> dict[str, Any]:
        self._save_pending = False
        return copy.deepcopy(self._data)

    def forget(self, coordinator: Any) -> None:
        """Drop what is in progress: the battery is not following our orders."""
        for state in (self._orders, self._pending, self._reads):
            state.pop(coordinator.device_key, None)

    def order(self, coordinator: Any, net_w: float, delivered_w: float | None) -> None:
        """Note an order (+charge / -discharge), repeated or not."""
        key = coordinator.device_key
        now = monotonic()
        last = self._orders.get(key)
        if last is None:
            # After a restart or a pause: what the battery was doing is unknown.
            self._orders[key] = (net_w, None)
            return
        previous_w, stopped_at = last
        if net_w == 0:
            self._pending.pop(key, None)
            self._orders[key] = (0, now if previous_w else stopped_at)
            return
        self._orders[key] = (net_w, stopped_at)
        sign = 1 if net_w > 0 else -1
        pending = self._pending.get(key)
        if previous_w * sign <= 0:
            self._pending.pop(key, None)
            # Still running that way from an order just withdrawn: not a start.
            if delivered_w is None or sign * delivered_w >= _started_w(net_w):
                return
            reversal = sign * delivered_w <= -ENGAGE_STARTED_W
            stopped_s = (
                now - stopped_at
                if not reversal and previous_w == 0 and stopped_at is not None
                else None
            )
            self._pending[key] = _Pending(
                "reversal" if reversal else "start", sign, net_w, now, stopped_s
            )
            return
        if pending is not None:
            if pending.kind != "setpoint":
                pending.order_w = net_w
                return
            if _reached(pending.order_w, net_w):
                return
            del self._pending[key]
        if (
            abs(net_w - previous_w) >= _MIN_STEP_W
            and delivered_w is not None
            and not _reached(net_w, delivered_w)
        ):
            self._pending[key] = _Pending("setpoint", sign, net_w, now, None)

    def sample(self, coordinator: Any, delivered_w: float | None) -> None:
        """Check the order in progress against a new power reading."""
        if not coordinator.is_available or delivered_w is None:
            self.forget(coordinator)
            return
        key = coordinator.device_key
        now = monotonic()
        read_at = _power_read_at(coordinator)
        last = self._reads.get(key)
        if last is not None and last[0] == read_at:
            return
        self._reads[key] = (read_at, now)
        pending = self._pending.get(key)
        if pending is None:
            return
        interval = None if last is None else now - last[1]
        if interval is None or interval > _MAX_GAP_S:
            del self._pending[key]
            return
        elapsed = now - pending.at
        if elapsed > _TIMEOUT_S:
            del self._pending[key]
            self._kind_data(key, pending)["not_done"] += 1
        elif (
            _reached(pending.order_w, delivered_w)
            if pending.kind == "setpoint"
            else pending.sign * delivered_w >= _started_w(pending.order_w)
        ):
            del self._pending[key]
            measures = self._kind_data(key, pending)["measures"]
            measures.append([
                round(elapsed, 1),
                round(interval, 1),
                round(abs(pending.order_w)),
                None if pending.stopped_s is None else round(pending.stopped_s),
            ])
            del measures[:-_KEEP]
        else:
            return
        if not self._save_pending:
            self._save_pending = True
            self._store.async_delay_save(self._to_save, _SAVE_DELAY_S)

    def _kind_data(self, key: str, pending: _Pending) -> dict[str, Any]:
        return (
            self._data.setdefault(key, {})
            .setdefault("charge" if pending.sign > 0 else "discharge", {})
            .setdefault(pending.kind, {"measures": [], "not_done": 0})
        )

    def diagnostics(self, device_key: str) -> dict[str, Any]:
        """Return one battery's times per direction and kind."""
        data = self._data.get(device_key, {})
        result: dict[str, Any] = {}
        for way in ("charge", "discharge"):
            result[way] = {}
            for kind in KINDS:
                kind_data = data.get(way, {}).get(kind, {})
                measures = kind_data.get("measures", [])
                block = {
                    **_summary(measures),
                    f"not_done_in_{_TIMEOUT_S:.0f}_s": kind_data.get("not_done", 0),
                }
                if kind == "start":
                    block["by_time_stopped"] = _by_time_stopped(measures)
                result[way][kind] = block
        return result


def _summary(measures: list[list[Any]]) -> dict[str, Any]:
    return {
        "measures": len(measures),
        "few_data": len(measures) < _MIN_MEASURES,
        "median_s": round(median(m[0] for m in measures), 1) if measures else None,
        "max_s": max((m[0] for m in measures), default=None),
        "read_interval_s": round(median(m[1] for m in measures), 1) if measures else None,
    }


def _by_time_stopped(measures: list[list[Any]]) -> dict[str, Any]:
    groups: dict[str, list[list[Any]]] = {}
    for measure in measures:
        if measure[3] is not None:
            name = next(name for name, edge in _STOPPED_GROUPS_S if measure[3] < edge)
            groups.setdefault(name, []).append(measure)
    return {name: _summary(group) for name, group in groups.items()}
