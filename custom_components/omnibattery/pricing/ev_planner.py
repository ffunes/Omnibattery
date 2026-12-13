"""EVPlanner: the cheapest grid quarters that reach the car's target by departure.

Pure and stateless (plan §5.2). The car's battery only fills, so the cheapest
quarters are the optimum; ties go to the earlier slot, which keeps equal-price
quarters contiguous. Each start of a charge also pays ``START_COST`` (it
decides, it is never reported), so a price difference of tenths of a cent
does not split the charge into several sessions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

# What one more start of the charge is worth, in the price's currency: the
# battery optimizer's START_COST_EUR. A V2C Trydan opens a session per start.
START_COST = 0.01


@dataclass(frozen=True)
class PlannedQuarter:
    start: datetime
    end: datetime
    power_w: float
    price: float


@dataclass(frozen=True)
class EVPlan:
    quarters: tuple[PlannedQuarter, ...] = ()
    energy_kwh: float = 0.0
    uncovered_kwh: float = 0.0
    cost: float = 0.0
    provisional: bool = False   # departure beyond the published prices
    reason: str = "ok"
    created: datetime | None = field(default=None, compare=False)

    @property
    def at_risk(self) -> bool:
        return self.uncovered_kwh > 0.01

    def as_attributes(self) -> dict:
        return {
            "energy_kwh": round(self.energy_kwh, 2),
            "uncovered_kwh": round(self.uncovered_kwh, 2),
            "cost": round(self.cost, 2),
            "provisional": self.provisional,
            "reason": self.reason,
            "quarters": [
                {"start": q.start.isoformat(), "end": q.end.isoformat(),
                 "power_w": round(q.power_w), "price": q.price}
                for q in self.quarters
            ],
        }


def plan_ev_charge(
    slots: list,
    *,
    energy_kwh: float,
    max_power_w: float,
    min_power_w: float,
    now: datetime,
    departure: datetime,
    margin_w: dict[datetime, float] | None = None,
    solar_kwh: float = 0.0,
    max_price: float | None = None,
    exclude: list[tuple[datetime, datetime]] = (),
    start_cost: float = 0.0,
    running: bool = False,
) -> EVPlan:
    """Choose quarters for ``energy_kwh − solar_kwh`` before ``departure``.

    ``slots`` are PriceSlot-like (start, end, price). ``margin_w`` caps the car
    per slot start (site import room); missing = no cap. ``exclude`` are
    windows never booked (High-Price Sale: the battery is exporting then).
    ``start_cost`` is paid per stretch of charge; ``running``: the car is
    charging now, so going on in the current slot is not a start.
    """
    need = max(0.0, energy_kwh - max(0.0, solar_kwh))
    if need <= 0:
        return EVPlan(reason="nothing_to_charge", created=now)
    # Usable windows in time order: (price, start, end, kWh at its cap, kWh at
    # the charger's minimum).
    windows = []
    priced_out = False
    for slot in sorted(slots, key=lambda s: s.start):
        start, end = max(slot.start, now), min(slot.end, departure)
        if end <= start or any(a < end and start < b for a, b in exclude):
            continue
        if max_price is not None and slot.price > max_price:
            priced_out = True
            continue
        # An hourly price slot is as roomy as its tightest quarter.
        room = [w for t, w in (margin_w or {}).items() if slot.start <= t < slot.end]
        cap = min([max_power_w, *room])
        if cap < min_power_w:
            continue
        hours = (end - start).total_seconds() / 3600
        windows.append((slot.price, start, end, cap * hours / 1000, min_power_w * hours / 1000))
    provisional = not slots or max(s.end for s in slots) < departure
    joined = [i > 0 and windows[i - 1][2] == w[1] for i, w in enumerate(windows)]

    def fee_of(i: int, fee: float) -> float:
        return 0.0 if running and i == 0 and windows[0][1] == now else fee

    def pick(worth: float, fee: float) -> list[int]:
        """The windows that pay off when a kWh is worth ``worth``: two states
        (charging or not) walked once, a start paying ``fee``."""
        off, on, trail = 0.0, math.inf, []
        for i, (price, _start, _end, kwh, _floor) in enumerate(windows):
            gain = (price - worth) * kwh
            begin = min(off, on) + gain + fee_of(i, fee)
            keep = on + gain if joined[i] else math.inf
            trail.append((on < off, keep <= begin))
            off, on = min(off, on), min(keep, begin)
        chosen, charging = [], on < off
        for i in range(len(windows) - 1, -1, -1):
            was_on, kept = trail[i]
            if charging:
                chosen.append(i)
            charging = (kept or was_on) if charging else was_on
        return chosen

    def solve(fee: float) -> dict[int, float]:
        """kWh per chosen window: the lowest worth of a kWh that reaches the
        need, then the excess taken back from the dearest windows."""
        if not windows:
            return {}
        low = min(w[0] for w in windows) - 1.0
        # At this worth every window pays for a start of its own: all of them.
        high = max(w[0] for w in windows) + fee / min(w[3] for w in windows) + 1.0
        if sum(windows[i][3] for i in pick(high, fee)) > need:
            # 32 halvings: closer than that, equal prices stop tipping together.
            for _ in range(32):
                mid = (low + high) / 2
                if sum(windows[i][3] for i in pick(mid, fee)) >= need:
                    high = mid
                else:
                    low = mid
        kwh = {i: windows[i][3] for i in pick(high, fee)}
        surplus = sum(kwh.values()) - need
        settled: set[int] = set()
        while surplus > 1e-6 and len(settled) < len(kwh):
            i = max((i for i in kwh if i not in settled), key=lambda i: windows[i][:2])
            # Dropping a window from the middle of a stretch would add a start.
            inner = fee > 0 and joined[i] and i - 1 in kwh and i + 1 in kwh and joined[i + 1]
            if not inner and surplus >= kwh[i] - 1e-9:
                surplus -= kwh.pop(i)
                settled.clear()
            else:  # down to the charger's minimum, never below
                cut = min(surplus, kwh[i] - windows[i][4])
                kwh[i] -= cut
                surplus -= cut
                settled.add(i)
        return kwh

    def score(kwh: dict[int, float]) -> float:
        starts = sum(fee_of(i, start_cost) for i in kwh if not (joined[i] and i - 1 in kwh))
        return sum(windows[i][0] * e for i, e in kwh.items()) + starts

    kwh = solve(0.0)
    if start_cost > 0:
        # Never worse than the plain cheapest quarters, starts included.
        kwh = min(kwh, solve(start_cost), key=score)
    chosen = tuple(
        PlannedQuarter(windows[i][1], windows[i][2],
                       e * 3_600_000 / (windows[i][2] - windows[i][1]).total_seconds(), windows[i][0])
        for i, e in sorted(kwh.items())
    )
    energy = sum(kwh.values())
    cost = sum(windows[i][0] * e for i, e in kwh.items())
    uncovered = max(0.0, need - energy)
    reason = "ok"
    if uncovered > 0.01:
        reason = "max_price" if priced_out else ("no_prices" if provisional else "not_enough_time")
    return EVPlan(chosen, energy, uncovered, cost, provisional, reason, now)
