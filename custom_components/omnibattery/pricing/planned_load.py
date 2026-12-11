"""Planned load of an excluded device (evcc or any schedulable load).

Pure: no hass. ``ExternalLoads.planned_loads`` reads the entities and builds
the ``PlannedLoad`` list; the plan, the re-plan trigger, the chart, the
notification and the diagnostics all read that one list, so they cannot
disagree on what was reserved.

Every datetime here is in the frame of the plan's ``now``: aware in its
timezone, or naive local wall time when ``now`` is naive.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime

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
    neither discharges the battery for it nor buys energy for it.
    """
    loads = [load for load in loads if load.pieces]
    if not loads:
        return intervals
    out = []
    for item in intervals:
        kwh = planned_kwh(loads, item.start, item.end)
        if kwh > 0:
            item = replace(item, reserved_import_kwh=item.reserved_import_kwh + kwh)
        out.append(item)
    return out
