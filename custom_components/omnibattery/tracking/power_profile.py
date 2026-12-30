"""Conversion efficiency per power level, measured from normal operation.

Observation only: nothing in the control loop reads it. Each battery that
measures its AC port and its cells separately (``dc_power_measured``) adds the
energy of both sides to the band of its AC power. Shown in the diagnostics
download.
"""
from __future__ import annotations

import copy
import logging
from bisect import bisect_right
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store

from ..const import DOMAIN, PACK_DC_POWER_KEYS
from ..drivers.base import (
    AC_PORT_POWER_KEY,
    BATTERY_DC_POWER_KEY,
    DELIVERED_AC_POWER_KEY,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1
_SAVE_DELAY_S = 300.0

# Lower edge of each band, in AC watts. The last one has no upper edge.
BANDS_W = (50, 100, 200, 300, 400, 500, 600, 800, 1000, 1200, 1500, 1750, 2000, 2300)

_IDLE_W = 5.0  # the AC port moves nothing
_FOREIGN_W = 10.0  # solar or an off-grid load above this mixes with the conversion
_MAX_GAP_S = 30.0
_MAX_STEP = 0.2  # a larger change between two samples is a ramp, not a level
# The two sides are not read at the same instant, so a step leaves them apart
# for a few seconds: wait this long after the last one.
_SETTLE_S = 10.0
_SETTLE_PACKS_S = 35.0  # the packs of a Venus A/D are read every 30 s
# Solar or an off-grid load, which do not go through the conversion.
_FOREIGN_KEYS = (
    "solar_power", "ac_offgrid_power", *(f"mppt{n}_power" for n in range(1, 5))
)
_MIN_BAND_S = 600.0
# Each pack's meter has its own gain error (~7 % on a Zendure), which only
# averages out while the packs share the power. Times the even share.
# shortcut: assumes packs of similar size, weigh by capacity if a mixed stack
# never gets a curve.
_MAX_PACK_SHARE = 1.4
# Outside this the two readings are not the two sides of the conversion: one
# copies the other (~100 %) or they do not cover the same battery.
_CREDIBLE_PCT = (50.0, 99.0)


def _reads_packs(data: dict) -> bool:
    """Whether the cells are measured pack by pack (Venus A/D)."""
    return any(key in data for key in PACK_DC_POWER_KEYS)


def _planes_w(data: dict) -> tuple[float, float] | None:
    """Return (AC, cells) power, + charge / - discharge, or None if not comparable."""
    ac = data.get(AC_PORT_POWER_KEY if AC_PORT_POWER_KEY in data else "ac_power")
    ac = data.get(DELIVERED_AC_POWER_KEY) if ac is None else -ac
    if _reads_packs(data):
        packs = [w for key in PACK_DC_POWER_KEYS if (w := data.get(key)) is not None]
        dc = sum(packs) if packs else None
    else:
        dc = data.get(
            BATTERY_DC_POWER_KEY if BATTERY_DC_POWER_KEY in data else "battery_power"
        )
    if ac is None or dc is None:
        return None
    if any(abs(data.get(key) or 0.0) > _FOREIGN_W for key in _FOREIGN_KEYS):
        return None
    return float(ac), float(dc)


def _packs_uneven(data: dict) -> bool:
    """Whether one pack carries much more of the power than the others."""
    powers = []
    while (power := data.get(f"pack{len(powers) + 1}_power")) is not None:
        powers.append(abs(power))
    return len(powers) > 1 and max(powers) * len(powers) > _MAX_PACK_SHARE * sum(powers)


def _is_step(before: float, after: float) -> bool:
    """Whether the power changed too much to be one level (sign change included)."""
    return abs(after - before) > max(_FOREIGN_W, _MAX_STEP * max(abs(before), abs(after)))


class PowerProfile:
    """AC and cell energy per AC power band, for every battery of one entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}.power_profile"
        )
        # device_key -> {"charge"/"discharge": {band: [s, AC kWh, cell kWh]},
        #                "idle": [s, kWh out of the cells]}
        self._data: dict[str, dict[str, Any]] = {}
        # device_key -> (monotonic, AC W, cell W, monotonic of the last step)
        self._last: dict[str, tuple[float, float, float, float]] = {}
        self._save_pending = False

    async def async_load(self) -> None:
        """Restore the totals; a bad file must not stop setup."""
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not load the battery power profile")
            return
        if isinstance(data, dict):
            self._data = data

    async def async_save(self) -> None:
        """Write the totals now."""
        await self._store.async_save(self._to_save())

    def _to_save(self) -> dict[str, dict[str, Any]]:
        self._save_pending = False
        return copy.deepcopy(self._data)

    def sample(self, coordinator: Any) -> None:
        """Add the time since this battery's previous sample."""
        key = coordinator.device_key
        planes = (
            _planes_w(coordinator.data)
            if coordinator.is_available and coordinator.data
            else None
        )
        last = self._last.pop(key, None)
        if planes is None:
            return
        now = monotonic()
        ac, dc = planes
        if last is None or not 0 < now - last[0] <= _MAX_GAP_S:
            self._last[key] = (now, ac, dc, now)
            return
        before, last_ac, last_dc, stepped_at = last
        if _is_step(last_ac, ac) or _is_step(last_dc, dc):
            stepped_at = now
        self._last[key] = (now, ac, dc, stepped_at)
        settle = _SETTLE_PACKS_S if _reads_packs(coordinator.data) else _SETTLE_S
        if now - stepped_at < settle:
            return
        if abs(ac) > _IDLE_W and _packs_uneven(coordinator.data):
            return
        self._add(key, ac, dc, now - before)

    def _add(self, key: str, ac: float, dc: float, seconds: float) -> None:
        kwh = seconds / 3_600_000.0
        if abs(ac) <= _IDLE_W:
            total = self._data.setdefault(key, {}).setdefault("idle", [0.0, 0.0])
            added = (seconds, -dc * kwh)
        elif abs(ac) >= BANDS_W[0] and ac * dc > 0:
            band = str(BANDS_W[bisect_right(BANDS_W, abs(ac)) - 1])
            total = (
                self._data.setdefault(key, {})
                .setdefault("charge" if ac > 0 else "discharge", {})
                .setdefault(band, [0.0, 0.0, 0.0])
            )
            added = (seconds, abs(ac) * kwh, abs(dc) * kwh)
        else:
            return
        for index, value in enumerate(added):
            total[index] += value
        if not self._save_pending:
            self._save_pending = True
            self._store.async_delay_save(self._to_save, _SAVE_DELAY_S)

    def diagnostics(self, device_key: str) -> dict[str, Any]:
        """Return one battery's bands with their efficiency and loss."""
        data = self._data.get(device_key, {})
        result: dict[str, Any] = {}
        for way in ("charge", "discharge"):
            rows = []
            for band, (seconds, ac, dc) in sorted(
                data.get(way, {}).items(), key=lambda item: int(item[0])
            ):
                out, taken = (dc, ac) if way == "charge" else (ac, dc)
                efficiency = round(100.0 * out / taken, 1)
                rows.append({
                    "from_w": int(band),
                    "minutes": round(seconds / 60.0, 1),
                    "ac_w": round(ac * 3_600_000.0 / seconds),
                    "cells_w": round(dc * 3_600_000.0 / seconds),
                    "loss_w": round((taken - out) * 3_600_000.0 / seconds),
                    "efficiency_pct": efficiency,
                    "credible": _CREDIBLE_PCT[0] <= efficiency < _CREDIBLE_PCT[1],
                    "few_data": seconds < _MIN_BAND_S,
                })
            result[way] = rows
        idle = data.get("idle")
        result["idle"] = None if idle is None else {
            "minutes": round(idle[0] / 60.0, 1),
            "cells_w": round(idle[1] * 3_600_000.0 / idle[0], 1),
        }
        return result
