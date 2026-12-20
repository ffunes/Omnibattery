"""Planned load of an excluded device (evcc or any load that picks its own
cheapest hours before a set time).

Pure: no hass. ``ExternalLoads.planned_loads`` reads the entities and builds
the ``PlannedLoad`` list; the plan, the re-plan trigger, the chart, the
notification and the diagnostics all read that one list, so they cannot
disagree on what was reserved.

Every datetime here is in the frame of the plan's ``now``: aware in its
timezone, or naive local wall time when ``now`` is naive.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

_QUARTER = timedelta(minutes=15)
# An end further away is a mistyped date, and estimating walks every quarter to it.
_MAX_AHEAD = timedelta(days=7)
# A copied plan whose last slot ends further from the end entity is another
# plan (a stale read, another loadpoint). Not tighter: the end entity and the
# copy are read up to a poll apart, and evcc moves a trimmed slot meanwhile.
_COPY_END_TOLERANCE = timedelta(minutes=5)
# Less time than this still owed past the slots is evcc's rounding.
_MIN_TAIL = timedelta(minutes=1)

STATUS_VALID = "valid"
STATUS_NO_PLAN = "no_plan"
STATUS_PAST = "past"
STATUS_INVALID = "invalid"
STATUS_NO_ENERGY = "no_energy"

# Where the pieces came from: estimated here, or the device's own plan copied
# from its end entity's attributes or read from evcc.
SOURCE_ESTIMATE = "estimate"
SOURCE_ATTRIBUTES = "attributes"
SOURCE_EVCC = "evcc"


@dataclass(frozen=True)
class PlannedPiece:
    """One stretch in which the device draws ``power_w``: from the grid, or
    (``sun``) from the forecast solar surplus it follows."""

    start: datetime
    end: datetime
    power_w: float
    sun: bool = False


@dataclass(frozen=True)
class PlannedLoad:
    """What one excluded device plans to draw, as the plan will reserve it."""

    name: str
    status: str
    # When the device plans to be done, as read; None with no plan.
    end: datetime | None = None
    energy_kwh: float | None = None
    # Empty unless ``status`` is STATUS_VALID.
    pieces: tuple[PlannedPiece, ...] = ()
    # The device also follows solar surplus: it takes each quarter's forecast
    # surplus first and only the rest is grid reservation.
    solar_surplus: bool = False
    source: str = SOURCE_ESTIMATE


def same_readings(load: PlannedLoad, reference: PlannedLoad) -> bool:
    """Whether ``load`` reads the end and the energy ``reference`` was built on.

    The margins are sensor jitter (evcc's end dances a few seconds), far
    below what could move the 2 kWh that re-plan. Estimates only: a copied
    plan can move its slots at the same end and energy.
    """
    return (
        load.name == reference.name
        and load.source == reference.source == SOURCE_ESTIMATE
        and load.status == reference.status == STATUS_VALID
        and abs((load.end - reference.end).total_seconds()) < 60.0
        and abs(load.energy_kwh - reference.energy_kwh) < 0.5
    )


def planned_kwh(
    loads: Iterable[PlannedLoad], start: datetime, end: datetime, *, grid_only: bool = False
) -> float:
    """Energy the planned loads draw between ``start`` and ``end``;
    ``grid_only``: without what they take from the sun."""
    return sum(
        piece.power_w / 1000.0
        * max(0.0, (min(piece.end, end) - max(piece.start, start)).total_seconds())
        / 3600.0
        for load in loads
        for piece in load.pieces
        if not (grid_only and piece.sun)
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
    end: datetime | None,
    energy_kwh: float | None,
    power_w: float | None,
    present: bool,
    solar_surplus: bool,
    now: datetime,
    horizon_end: datetime | None,
    price_slots: Sequence = (),
    drawing: bool = False,
    full_power: bool = False,
    surplus: Sequence = (),
    copied: Mapping | None = None,
    copied_source: str = SOURCE_EVCC,
) -> PlannedLoad | None:
    """What one device plans to draw, from values its entities already gave.

    ``now`` is aware: a naive ``end`` is read in its timezone and every time
    returned is in it. ``end`` None is "no plan". ``copied``: the device's
    own plan (``_copied_pieces``); when usable its slots are reserved as they
    are and nothing is estimated. Otherwise the device draws ``energy_kwh``
    at ``power_w`` somewhere between now and ``end``; None reserves nothing,
    and so does ``present`` False. ``horizon_end`` None does not clip (the
    device status needs no horizon). ``drawing``: the device is drawing now,
    which changes where the leftover is kept; ``full_power``: at its whole
    power, so on its plan and not on the sun. ``surplus``: the plan's forecast
    solar surplus as (start, end, kWh) in time order, which a ``solar_surplus``
    device takes before its grid quarters. Returns None for an ``end`` no
    timezone can hold, or with neither a usable copy nor a power to estimate.
    """
    tz = now.tzinfo

    def utc(value: datetime) -> datetime:
        # Aware arithmetic on a shared tzinfo is wall clock: wrong across DST.
        # Via ``tz`` first so a time it cannot hold (year 1) fails here, not on the way out.
        return (value if value.tzinfo else value.replace(tzinfo=tz)).astimezone(tz).astimezone(UTC)

    def load(status, energy=None, pieces=(), source=SOURCE_ESTIMATE):
        return PlannedLoad(
            name,
            status,
            end=None if end is None else until.astimezone(tz),
            energy_kwh=energy,
            pieces=tuple(
                replace(p, start=p.start.astimezone(tz), end=p.end.astimezone(tz))
                for p in _clip(pieces, now, horizon)
            ),
            solar_surplus=solar_surplus,
            source=source,
        )

    now = utc(now)
    horizon = utc(horizon_end) if horizon_end is not None else None
    if end is None:
        return load(STATUS_NO_PLAN)
    try:
        until = utc(end)
    except OverflowError:  # a date the timezone cannot hold, as evcc's year 1
        return None
    if until <= now:
        return load(STATUS_PAST)
    if until - now > _MAX_AHEAD:
        return load(STATUS_INVALID)
    pieces = None if copied is None else _copied_pieces(copied, until, power_w, utc)
    if pieces is not None:
        live = _clip(pieces, now, None) if present else []
        energy = sum(p.power_w * (p.end - p.start).total_seconds() for p in live) / 3.6e6
        return load(STATUS_VALID, energy, live, copied_source)
    if power_w is None:
        return None
    if energy_kwh is None:
        return load(STATUS_NO_ENERGY)
    if not present:
        energy_kwh = 0.0
    prices = [(utc(s.start), utc(s.end), s.price) for s in price_slots]
    sun = [(utc(a), utc(b), kwh) for a, b, kwh in surplus] if solar_surplus else []
    return load(
        STATUS_VALID, energy_kwh,
        _sun_first(now, until, energy_kwh, power_w, prices, drawing, full_power, sun),
    )


def _sun_first(
    start: datetime,
    end: datetime,
    energy_kwh: float,
    power_w: float,
    prices: list,
    drawing: bool,
    full_power: bool,
    surplus: list,
) -> list[PlannedPiece]:
    """``_estimate`` for a device that also follows solar surplus, as evcc in
    solar mode with a plan: in time order it takes the forecast surplus of
    every interval that is not one of its grid quarters while those still have
    energy to come, and its plan shrinks to the rest. Sun after its last grid
    quarter finds it done. ``surplus``: (start, end, kWh), UTC; none: the
    plain estimate.
    """
    quarters = _quarters(start, end, prices)
    grid = _estimate(start, end, energy_kwh, power_w, quarters, drawing)
    # A draw below its whole power, with surplus forecast now and outside its
    # grid quarters, is the sun's: not a plan the estimate missed, which would
    # reserve one block from now.
    if drawing and not full_power and any(a <= start < b and kwh > 0 for a, b, kwh in surplus):
        plain = _estimate(start, end, energy_kwh, power_w, quarters)
        if not any(p.start < quarters[0][1] for p in plain):
            grid = plain
    sun = []
    for a, b, kwh in surplus:
        rate = kwh / (b - a).total_seconds()
        a, b = max(a, start), min(b, end)
        # In a grid quarter the plan already gives it that quarter's surplus first.
        if a >= b or any(p.start < b and p.end > a for p in grid):
            continue
        seconds = (b - a).total_seconds()
        left = sum(p.power_w * (p.end - p.start).total_seconds() for p in grid if p.start >= b) / 3.6e6
        take = min(rate * seconds, power_w * seconds / 3.6e6, left)
        if take <= 0:
            continue
        sun.append(PlannedPiece(a, b, take * 3.6e6 / seconds, sun=True))
        grid = [p for p in grid if p.end <= a] + _estimate(
            b, end, left - take, power_w, [(max(x, b), y, price) for x, y, price in quarters if y > b]
        )
    return sorted(sun + grid, key=lambda p: p.start)


def _quarters(start: datetime, end: datetime, prices: list) -> list[tuple]:
    """The clock-aligned quarters of ``start``..``end`` as (start, end, price),
    None where nothing is priced."""
    quarters = []
    q = start - timedelta(minutes=start.minute % 15, seconds=start.second, microseconds=start.microsecond)
    while q < end:
        a, b = max(q, start), min(q + _QUARTER, end)
        price = next((p for s, e, p in prices if s <= a < e and p is not None), None)
        quarters.append((a, b, price))
        q += _QUARTER
    return quarters


def _estimate(
    start: datetime,
    end: datetime,
    energy_kwh: float,
    power_w: float,
    quarters: list,
    drawing: bool = False,
) -> list[PlannedPiece]:
    """Where in ``start``..``end`` the device draws ``energy_kwh``, as evcc plans
    it; ``quarters``: ``_quarters`` of that span.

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


def _copied_pieces(raw: Mapping, end: datetime, power_cap: float | None, utc) -> list[PlannedPiece] | None:
    """evcc's own plan as pieces (UTC, merged); None when it is not usable.

    ``raw``: evcc's ``/api/loadpoints/N/plan`` answer, or the same keys as
    attributes of the end entity. ``plan`` lists the slots (``start``,
    ``end``; ``value`` is a price), ``power`` is the loadpoint's maximum (W),
    ``duration`` the seconds still needed and ``planTime`` the target. The
    last slot must end at ``end`` (the end entity): otherwise it is another
    plan. Time still needed past the slots is the part evcc leaves after its
    last rate; it draws it right before ``planTime``. ``power_cap``: the
    device's own maximum, when set.
    """
    try:
        power = _positive(raw.get("power"))
        if power_cap is not None:
            power = power_cap if power is None else min(power, power_cap)
        if power is None:
            return None
        pieces = []
        for slot in raw.get("plan") or ():
            start, stop = (_when(slot[key], utc) for key in ("start", "end"))
            if stop <= start:
                return None
            pieces.append(PlannedPiece(start, stop, power))
        if not pieces:
            return None
        pieces.sort(key=lambda p: p.start)
        last = max(p.end for p in pieces)
        if abs(last - end) > _COPY_END_TOLERANCE:
            return None
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None
    try:
        owed = timedelta(seconds=float(raw.get("duration") or 0)) - sum(
            (p.end - p.start for p in pieces), timedelta(0)
        )
        if owed > _MIN_TAIL and raw.get("planTime"):
            target = _when(raw["planTime"], utc)
            if target > last:
                pieces.append(PlannedPiece(max(last, target - owed), target, power))
    except (OverflowError, TypeError, ValueError):
        pass  # the slots stand without their tail
    return _merge(pieces)


def _positive(value) -> float | None:
    """``value`` as a finite number above zero, else None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _when(value, utc) -> datetime:
    """A slot time (ISO text, as evcc and Home Assistant attributes give it, or
    a datetime) in UTC; raises ValueError or OverflowError when it is none."""
    if not isinstance(value, datetime):
        # Go writes up to nanoseconds; Python reads up to microseconds.
        value = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(value)))
    return utc(value)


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
