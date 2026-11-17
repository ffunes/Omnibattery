"""EVPlanner: the cheapest grid quarters that reach the car's target by departure.

Pure and stateless (plan §5.2). The car's battery only fills, so a greedy fill
by price is optimal; ties go to the earlier slot, which keeps equal-price
quarters contiguous (fewer contactor starts).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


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
) -> EVPlan:
    """Choose quarters for ``energy_kwh − solar_kwh`` before ``departure``.

    ``slots`` are PriceSlot-like (start, end, price). ``margin_w`` caps the car
    per slot start (site import room); missing = no cap. ``exclude`` are
    windows never booked (High-Price Sale: the battery is exporting then).
    """
    need = max(0.0, energy_kwh - max(0.0, solar_kwh))
    if need <= 0:
        return EVPlan(reason="nothing_to_charge", created=now)
    window = []
    for slot in slots:
        start, end = max(slot.start, now), min(slot.end, departure)
        if any(a < end and start < b for a, b in exclude):
            continue
        if end > start:
            window.append((slot.price, slot.start, slot.end, start, end))
    provisional = not slots or max(s.end for s in slots) < departure
    window.sort(key=lambda w: (w[0], w[1]))
    chosen: list[PlannedQuarter] = []
    priced_out = False
    for price, key, slot_end, start, end in window:
        if need <= 1e-6:
            break
        if max_price is not None and price > max_price:
            priced_out = True
            continue
        # An hourly price slot is as roomy as its tightest quarter.
        room = [w for t, w in (margin_w or {}).items() if key <= t < slot_end]
        cap = min([max_power_w, *room])
        if cap < min_power_w:
            continue
        hours = (end - start).total_seconds() / 3600
        power = max(min_power_w, min(cap, need * 1000 / hours))
        chosen.append(PlannedQuarter(start, end, power, price))
        need -= power * hours / 1000
    chosen.sort(key=lambda q: q.start)
    energy = sum(q.power_w * (q.end - q.start).total_seconds() / 3600000 for q in chosen)
    cost = sum(q.power_w * (q.end - q.start).total_seconds() / 3600000 * q.price for q in chosen)
    uncovered = max(0.0, need)
    reason = "ok"
    if uncovered > 0.01:
        reason = "max_price" if priced_out else ("no_prices" if provisional else "not_enough_time")
    return EVPlan(tuple(chosen), energy, uncovered, cost, provisional, reason, now)
