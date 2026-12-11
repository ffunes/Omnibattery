"""Planned load of an excluded device (evcc or any schedulable load).

Pure: no hass. ``ExternalLoads.planned_loads`` reads the entities and builds
the ``PlannedLoad`` list; the plan, the re-plan trigger, the chart, the
notification and the diagnostics all read that one list, so they cannot
disagree on what was reserved.

Every datetime here is in the frame of the plan's ``now``: aware in its
timezone, or naive local wall time when ``now`` is naive.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

_QUARTER = timedelta(minutes=15)
# A longer window is a mistyped date, and estimating walks every quarter of it.
_MAX_WINDOW = timedelta(days=7)

STATUS_VALID = "valid"
STATUS_NO_PLAN = "no_plan"
STATUS_PAST = "past"
STATUS_INVALID = "invalid"
STATUS_NO_ENERGY = "no_energy"


@dataclass(frozen=True)
class PlannedPiece:
    """One stretch in which the device draws ``power_w`` from the grid."""

    start: datetime
    end: datetime
    power_w: float


@dataclass(frozen=True)
class PlannedLoad:
    """What one excluded device plans to draw, as the plan will reserve it."""

    name: str
    status: str
    # True: the device gave its slots. False: estimated inside its window.
    exact: bool = False
    window: tuple[datetime, datetime] | None = None
    energy_kwh: float | None = None
    # Empty unless ``status`` is STATUS_VALID.
    pieces: tuple[PlannedPiece, ...] = ()
    # The device also follows solar surplus: it takes each quarter's forecast
    # surplus first and only the rest is grid reservation.
    solar_surplus: bool = False


def planned_kwh(loads: Iterable[PlannedLoad], start: datetime, end: datetime) -> float:
    """Energy the planned loads draw between ``start`` and ``end``."""
    return sum(
        piece.power_w / 1000.0
        * max(0.0, (min(piece.end, end) - max(piece.start, start)).total_seconds())
        / 3600.0
        for load in loads
        for piece in load.pieces
    )


def reserve_planned_import(intervals: list, loads: Iterable[PlannedLoad]) -> list:
    """Add the planned loads to each interval's ``reserved_import_kwh``.

    Grid ceiling only: the load is never house consumption, so the plan
    neither discharges the battery for it nor buys energy for it. A load that
    follows solar surplus first takes the quarter's surplus (its sun less the
    house load the ceiling sees), which the battery then no longer gets; only
    the rest is reserved.
    """
    loads = [load for load in loads if load.pieces]
    if not loads:
        return intervals
    grid = [load for load in loads if not load.solar_surplus]
    sun = [load for load in loads if load.solar_surplus]
    out = []
    for item in intervals:
        on_sun = planned_kwh(sun, item.start, item.end)
        taken = min(on_sun, max(0.0, item.solar_kwh - item.grid_load_kwh))
        kwh = planned_kwh(grid, item.start, item.end) + on_sun - taken
        if kwh > 0 or taken > 0:
            item = replace(
                item,
                solar_kwh=item.solar_kwh - taken,
                reserved_import_kwh=item.reserved_import_kwh + kwh,
            )
        out.append(item)
    return out


def ceiling_overruns(intervals: Iterable, ceiling_kw: float) -> list[tuple[datetime, datetime]]:
    """(start, end) runs where the house's net import and a planned load's
    reservation pass the import ceiling: real time then cuts the peak from
    the battery, which a hold does not plan for. ``intervals`` carry the
    whole house load (not idled by a hold) and the reservation; a ceiling
    <= 0 is no ceiling."""
    runs: list[tuple[datetime, datetime]] = []
    if ceiling_kw <= 0:
        return runs
    for item in intervals:
        hours = (item.end - item.start).total_seconds() / 3600.0
        house = max(0.0, item.grid_load_kwh - item.solar_kwh)
        if item.reserved_import_kwh > 0 and house + item.reserved_import_kwh > ceiling_kw * hours + 1e-9:
            if runs and runs[-1][1] == item.start:
                runs[-1] = (runs[-1][0], item.end)
            else:
                runs.append((item.start, item.end))
    return runs


def resolve_planned_load(
    name: str,
    *,
    window: tuple[datetime | None, datetime | None] | None,
    energy_kwh: Iterable[float | None],
    power_w: float,
    slots: object,
    present: bool,
    solar_surplus: bool,
    now: datetime,
    horizon_end: datetime | None,
    price_slots: Sequence = (),
    drawing: bool = False,
) -> PlannedLoad | None:
    """What one device plans to draw, from values its entities already gave.

    ``now`` is aware: naive inputs are read in its timezone and every time
    returned is in it. ``window`` is (start, end) as read, (None, None) when
    both read "unknown" (no plan), None when nothing usable was read.
    ``energy_kwh`` lists the energy figures in order of preference: the first
    that is not None wins. ``slots`` is the raw slot list, None if absent; a
    usable one wins over the window. ``present`` False reserves nothing.
    ``horizon_end`` None does not clip (the device status needs no horizon).
    ``drawing``: the device is drawing now, which changes where a window in
    progress keeps its leftover. Returns None when there is nothing to go on.
    """
    tz = now.tzinfo

    def utc(value: datetime) -> datetime:
        # Aware arithmetic on a shared tzinfo is wall clock: wrong across DST.
        # Via ``tz`` first so a time it cannot hold (year 1) fails here, not on the way out.
        return (value if value.tzinfo else value.replace(tzinfo=tz)).astimezone(tz).astimezone(UTC)

    now = utc(now)
    horizon = utc(horizon_end) if horizon_end is not None else None
    exact = _parse_slots(slots, power_w, utc) if slots is not None else None

    def load(status, start=None, end=None, energy=None, pieces=()):
        return PlannedLoad(
            name,
            status,
            exact=exact is not None,
            window=None if start is None else (start.astimezone(tz), end.astimezone(tz)),
            energy_kwh=energy,
            pieces=tuple(
                PlannedPiece(p.start.astimezone(tz), p.end.astimezone(tz), p.power_w)
                for p in _clip(pieces, now, horizon)
            ),
            solar_surplus=solar_surplus,
        )

    if exact is not None:
        if not exact:
            return load(STATUS_NO_PLAN)
        start, end = exact[0].start, exact[-1].end
        live = _clip(exact, now, None)
        if not live:
            return load(STATUS_PAST, start, end)
        if not present:
            return load(STATUS_VALID, start, end, 0.0)
        energy = sum(p.power_w / 1000.0 * (p.end - p.start).total_seconds() / 3600.0 for p in live)
        return load(STATUS_VALID, start, end, energy, live)

    if window is None:
        return None
    if window == (None, None):
        return load(STATUS_NO_PLAN)
    try:
        start, end = utc(window[0]), utc(window[1])
    except OverflowError:  # a date the timezone cannot hold, as evcc's year 1
        return None
    if end <= start or end - start > _MAX_WINDOW:
        return load(STATUS_INVALID, start, end)
    if end <= now:
        return load(STATUS_PAST, start, end)
    energy = next((value for value in energy_kwh if value is not None), None)
    if energy is None:
        return load(STATUS_NO_ENERGY, start, end)
    if not present:
        energy = 0.0
    prices = [(utc(s.start), utc(s.end), s.price) for s in price_slots]
    pieces = _estimate(max(start, now), end, energy, power_w, prices, drawing and start <= now)
    return load(STATUS_VALID, start, end, energy, pieces)


def _estimate(
    start: datetime,
    end: datetime,
    energy_kwh: float,
    power_w: float,
    prices: list,
    drawing: bool = False,
) -> list[PlannedPiece]:
    """Where in ``start``..``end`` the device draws ``energy_kwh``, as evcc plans it.

    The cheapest clock-aligned quarters, later first on a tie, and the
    leftover trimmed off the earliest chosen one. A device already
    ``drawing`` (``start`` is now) ends early instead, or runs from now in one
    block when now is not one of those quarters. UTC in, UTC out.
    """
    if energy_kwh <= 0:
        return []
    hours = energy_kwh * 1000.0 / power_w
    # Compared as floats: an absurd figure would overflow a timedelta.
    if hours * 3600.0 >= (end - start).total_seconds():
        return [PlannedPiece(start, end, power_w)]
    needed = timedelta(hours=hours)
    quarters = []
    q = start - timedelta(minutes=start.minute % 15, seconds=start.second, microseconds=start.microsecond)
    while q < end:
        a, b = max(q, start), min(q + _QUARTER, end)
        price = next((p for s, e, p in prices if s <= a < e and p is not None), None)
        quarters.append((a, b, price))
        q += _QUARTER
    # Unpriced quarters go first: evcc counts on the time past its last rate
    # before it spends a priced slot. No prices at all: one block at the end.
    chosen, total = [], timedelta(0)
    for a, b, price in sorted(
        quarters, key=lambda q: (-math.inf if q[2] is None else q[2], -q[0].timestamp())
    ):
        if total >= needed:
            break
        chosen.append([a, b, -math.inf if price is None else price])
        total += b - a
    chosen.sort()
    if drawing and chosen[0][0] != start:
        # It draws in a quarter the estimate left out: the estimate is wrong,
        # so it carries on from now until done. Estimated again each read, its
        # own draw moved the reservation and re-planned every 15 minutes.
        return [PlannedPiece(start, start + needed, power_w)]
    excess = total - needed
    # Off the earliest start, as evcc. While the device draws, off the end of
    # the dearest and latest: the earliest is then the quarter it is in, which
    # lost its reservation at every re-read and re-planned every 15 minutes.
    trim = sorted(chosen, key=lambda c: (c[2], c[0]), reverse=True) if drawing else chosen
    for piece in trim:
        cut = min(excess, piece[1] - piece[0])
        if drawing:
            piece[1] -= cut
        else:
            piece[0] += cut
        excess -= cut
        if excess <= timedelta(0):
            break
    return _merge([PlannedPiece(a, b, power_w) for a, b, _price in chosen if a < b])


def _parse_slots(raw: object, power_w: float, utc) -> list[PlannedPiece] | None:
    """A slot list as pieces (UTC, sorted, merged); None when it is not usable.

    Each slot has ``start`` and ``end`` (ISO text or datetime) and optionally
    ``power_w`` or ``energy_kwh``; evcc's ``value`` (a price) is ignored.
    """
    if not isinstance(raw, (list, tuple)):
        return None
    pieces = []
    try:
        for slot in raw:
            start, end = (
                utc(v if isinstance(v, datetime) else datetime.fromisoformat(v))
                for v in (slot["start"], slot["end"])
            )
            if end <= start:
                return None
            if slot.get("power_w") is not None:
                power = float(slot["power_w"])
            elif slot.get("energy_kwh") is not None:
                power = float(slot["energy_kwh"]) * 1000.0 / ((end - start).total_seconds() / 3600.0)
            else:
                power = power_w
            if not math.isfinite(power) or power < 0:
                return None
            pieces.append(PlannedPiece(start, end, power))
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None
    return _merge(sorted(pieces, key=lambda p: p.start))


def _merge(pieces: list[PlannedPiece]) -> list[PlannedPiece]:
    """Sorted pieces without overlaps, contiguous ones of equal power joined.

    One device draws once: on an overlap the earlier piece keeps the time.
    """
    out: list[PlannedPiece] = []
    for piece in pieces:
        if out and piece.start < out[-1].end:
            if piece.end <= out[-1].end:
                continue
            piece = replace(piece, start=out[-1].end)
        if out and out[-1].end == piece.start and out[-1].power_w == piece.power_w:
            out[-1] = replace(out[-1], end=piece.end)
        else:
            out.append(piece)
    return out


def _clip(pieces, start: datetime, end: datetime | None) -> list[PlannedPiece]:
    """The part of ``pieces`` between ``start`` and ``end`` (None: no end)."""
    out = []
    for piece in pieces:
        a = max(piece.start, start)
        b = piece.end if end is None else min(piece.end, end)
        if a < b:
            out.append(replace(piece, start=a, end=b))
    return out
