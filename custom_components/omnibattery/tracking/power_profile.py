"""Conversion efficiency per power level, measured from normal operation.

Each battery that measures its AC port and its cells separately
(``dc_power_measured``) adds the energy of both sides to the band of its AC
power. The powers where each battery loses least decide how a charge is shared
(``control/power_distribution.py``); the diagnostics download shows them.
"""
from __future__ import annotations

import copy
import logging
from bisect import bisect_right
from itertools import pairwise
from time import monotonic
from typing import TYPE_CHECKING, Any

import numpy as np
from homeassistant.helpers.storage import Store

from ..const import (
    DOMAIN,
    MULTI_BATTERY_CHARGE_CROSSOVER_W,
    MULTI_BATTERY_DISCHARGE_CROSSOVER_W,
    MULTI_BATTERY_MIN_CHARGE_SHARE_W,
    PACK_DC_POWER_KEYS,
)
from ..drivers.base import (
    AC_PORT_POWER_KEY,
    BATTERY_DC_POWER_KEY,
    DELIVERED_AC_POWER_KEY,
)
from ..energy import measured_battery_efficiency, too_new_to_check_curve

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1
_SAVE_DELAY_S = 300.0

# Lower edge of each band, in AC watts. The last one has no upper edge.
BANDS_W = (50, 100, 200, 300, 400, 500, 600, 800, 1000, 1200, 1500, 1750, 2000, 2300)

_IDLE_W = 5.0  # the AC port moves nothing
_FOREIGN_W = 10.0  # solar or a backup load above this mixes with the conversion
_MAX_GAP_S = 30.0
_MAX_STEP = 0.2  # a larger change between two samples is a ramp, not a level
# The two sides are not read at the same instant, so a step leaves them apart
# for a few seconds: wait this long after the last one.
_SETTLE_S = 10.0
_SETTLE_PACKS_S = 35.0  # the packs of a Venus A/D are read every 30 s
# Solar, which does not go through the conversion.
_FOREIGN_KEYS = ("solar_power", *(f"mppt{n}_power" for n in range(1, 5)))
_MIN_BAND_S = 600.0
# Each pack's meter has its own gain error (~7 % on a Zendure), which only
# averages out while the packs share the power. Times the even share.
# shortcut: assumes packs of similar size, weigh by capacity if a mixed stack
# never gets a curve.
_MAX_PACK_SHARE = 1.4
# Outside this the two readings are not the two sides of the conversion: one
# copies the other (~100 %) or they do not cover the same battery.
_CREDIBLE_PCT = (50.0, 99.0)

_BAND_LOSS_PCT = 1.0  # the efficient band ends where it loses this against the best
_MIN_BANDS = 3
# How far the curve may be from the lifetime round trip (0-1). More above it: the
# curve leaves out what is lost inside the cells, 4 % on a Zendure in 10 days.
_MAX_UNDER_REFERENCE = 0.04
_MAX_OVER_REFERENCE = 0.08


def _reads_packs(data: dict) -> bool:
    """Whether the cells are measured pack by pack (Venus A/D)."""
    return any(key in data for key in PACK_DC_POWER_KEYS)


def _backup_load_mixed_in(coordinator: Any) -> bool:
    """Whether the backup port moves power that only one of the two readings sees.

    With the grid up, a Venus E v3 feeds that port from the grid, outside both:
    1053 W on it left the cells at their idle 24 W. Its driver tells when it is
    the cells instead; where the driver cannot tell, any load counts.
    """
    key = "ac_offgrid_power"
    if abs(coordinator.data.get(key) or 0.0) <= _FOREIGN_W:
        return False
    driver, fresh = coordinator.driver, frozenset({key})
    return any(
        through_cells(coordinator.data, fresh) != 0
        for through_cells in (
            driver.supplemental_discharge_power_w, driver.supplemental_charge_power_w
        )
    )


def _planes_w(coordinator: Any) -> tuple[float, float] | None:
    """Return (AC, cells) power, + charge / - discharge, or None if not comparable."""
    data = coordinator.data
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
    if _backup_load_mixed_in(coordinator):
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


def _efficiency_pct(way: str, ac: float, dc: float) -> float:
    """Return what comes out of what goes in, from the energy of both sides."""
    return round(100.0 * (dc / ac if way == "charge" else ac / dc), 1)


def _is_credible(ac_w: float, efficiency_pct: float) -> bool:
    """Whether both sides can be true; under the least share the loss is half of it."""
    return (
        ac_w < MULTI_BATTERY_MIN_CHARGE_SHARE_W
        or _CREDIBLE_PCT[0] <= efficiency_pct < _CREDIBLE_PCT[1]
    )


def _way(is_charging: bool) -> str:
    return "charge" if is_charging else "discharge"


def _limit_w(coordinator: Any, is_charging: bool) -> int:
    """The user's limit within the device's; temperature and taper do not move it."""
    return coordinator.max_charge_power if is_charging else coordinator.max_discharge_power


def _pct_at(curve: list[tuple[float, float]], power_w: float) -> float:
    """Efficiency at this power: linear between the bands, flat beyond them."""
    return float(np.interp(power_w, *zip(*curve)))


def _band_around_best(curve: list[tuple[float, float]]) -> tuple[float, float]:
    """Return the powers around the best one that lose at most ``_BAND_LOSS_PCT``."""
    best = max(range(len(curve)), key=lambda index: curve[index][1])
    floor = curve[best][1] - _BAND_LOSS_PCT

    def edge(points: list[tuple[float, float]]) -> float:
        for (power, pct), (next_power, next_pct) in pairwise(points):
            if next_pct < floor:
                return power + (next_power - power) * (pct - floor) / (pct - next_pct)
        return points[-1][0]

    return edge(curve[best::-1]), edge(curve[best:])


def fixed_band(limit_w: float, is_charging: bool) -> tuple[float, float]:
    """Return the efficient band of a battery without a usable curve, in AC watts."""
    crossover_w = (
        MULTI_BATTERY_CHARGE_CROSSOVER_W if is_charging
        else MULTI_BATTERY_DISCHARGE_CROSSOVER_W
    )
    return min(crossover_w, limit_w) / 2, limit_w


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
            _planes_w(coordinator)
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

    def _curve(self, device_key: str, way: str) -> list[tuple[float, float]]:
        """Return (mean AC W, efficiency %) of the bands with enough minutes."""
        return [
            (ac * 3_600_000.0 / seconds, _efficiency_pct(way, ac, dc))
            for seconds, ac, dc in self._measured_bands(device_key, way)
        ]

    def _measured_bands(self, device_key: str, way: str) -> list[list[float]]:
        bands = self._data.get(device_key, {}).get(way, {})
        return [
            total for _, total in sorted(bands.items(), key=lambda item: int(item[0]))
            if total[0] >= _MIN_BAND_S
        ]

    def _mean_round_trip(self, device_key: str) -> float | None:
        """Return the curve's round trip (0-1) weighted by energy."""
        charge = self._measured_bands(device_key, "charge")
        discharge = self._measured_bands(device_key, "discharge")
        if not charge or not discharge:
            return None
        return (
            sum(dc for _, _, dc in charge) / sum(ac for _, ac, _ in charge)
            * sum(ac for _, ac, _ in discharge) / sum(dc for _, _, dc in discharge)
        )

    def unusable_reason(self, coordinator: Any, is_charging: bool) -> str | None:
        """Return why this battery's curve cannot be used in this direction, or None."""
        if not coordinator.capabilities.dc_power_measured:
            return "not_measured"
        key = coordinator.device_key
        curves = {way: self._curve(key, way) for way in ("charge", "discharge")}
        if not all(_is_credible(*point) for curve in curves.values() for point in curve):
            return "not_credible"
        curve = curves[_way(is_charging)]
        # Without the upper half, the best would be the top of a rising stretch.
        if len(curve) < _MIN_BANDS or curve[-1][0] < _limit_w(coordinator, is_charging) / 2:
            return "few_bands"
        if too_new_to_check_curve(coordinator):
            return None
        round_trip = self._mean_round_trip(key)
        reference = measured_battery_efficiency(coordinator, for_curve=True)
        if round_trip is None or reference is None:
            return "no_reference"
        if not -_MAX_UNDER_REFERENCE <= round_trip - reference <= _MAX_OVER_REFERENCE:
            return "off_reference"
        return None

    def efficiency_at(
        self, coordinator: Any, is_charging: bool, power_w: float
    ) -> float | None:
        """Return the efficiency (0-1) at this AC power, or None without a usable curve."""
        if self.unusable_reason(coordinator, is_charging):
            return None
        curve = self._curve(coordinator.device_key, _way(is_charging))
        return _pct_at(curve, power_w) / 100.0

    def efficient_band(self, coordinator: Any, is_charging: bool) -> tuple[float, float]:
        """Return the AC powers (W) where this battery is within a point of its best."""
        limit = _limit_w(coordinator, is_charging)
        if self.unusable_reason(coordinator, is_charging):
            return fixed_band(limit, is_charging)
        curve = self._curve(coordinator.device_key, _way(is_charging))
        # Only up to the limit: what it cannot reach is not its best.
        reachable = [point for point in curve if point[0] < limit]
        return _band_around_best([*reachable, (limit, _pct_at(curve, limit))])

    def curve_diagnostics(self, coordinator: Any) -> dict[str, Any]:
        """Return whether the curve can be used, why not, and the band that results."""
        result: dict[str, Any] = {}
        for is_charging in (True, False):
            reason = self.unusable_reason(coordinator, is_charging)
            result[_way(is_charging)] = {
                "usable": reason is None,
                "reason": reason,
                "band_w": [round(w) for w in self.efficient_band(coordinator, is_charging)],
            }
        for name, value in (
            ("round_trip_pct", self._mean_round_trip(coordinator.device_key)),
            ("reference_pct", measured_battery_efficiency(coordinator, for_curve=True)),
        ):
            result[name] = None if value is None else round(100.0 * value, 1)
        return result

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
                efficiency = _efficiency_pct(way, ac, dc)
                rows.append({
                    "from_w": int(band),
                    "minutes": round(seconds / 60.0, 1),
                    "ac_w": round(ac * 3_600_000.0 / seconds),
                    "cells_w": round(dc * 3_600_000.0 / seconds),
                    "loss_w": round((taken - out) * 3_600_000.0 / seconds),
                    "efficiency_pct": efficiency,
                    "credible": _is_credible(int(band), efficiency),
                    "few_data": seconds < _MIN_BAND_S,
                })
            result[way] = rows
        result["round_trip"] = [
            {
                "from_w": charge["from_w"],
                "efficiency_pct": round(
                    charge["efficiency_pct"] * discharge["efficiency_pct"] / 100.0, 1
                ),
                "few_data": charge["few_data"] or discharge["few_data"],
            }
            for charge in result["charge"] for discharge in result["discharge"]
            if charge["from_w"] == discharge["from_w"]
        ]
        idle = data.get("idle")
        result["idle"] = None if idle is None else {
            "minutes": round(idle[0] / 60.0, 1),
            "cells_w": round(idle[1] * 3_600_000.0 / idle[0], 1),
        }
        return result
