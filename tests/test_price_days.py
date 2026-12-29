"""The optimizer on recorded Zonneplan quarter-hour prices (tests/price_days).

Synthetic blocks do not have the small price steps of a real day. Each file is
planned with High-Price Sale on ("surplus + arbitrage"), once with export paid
at the import price (net metering, to the end of 2026) and once at the bare
EPEX price (from 2027).
"""
from __future__ import annotations

import dataclasses
import functools
import json
import math
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from custom_components.omnibattery.pricing.battery_model import BatteryModel, Quarter
from custom_components.omnibattery.pricing.calculations import parse_zonneplan_export_slots
from custom_components.omnibattery.pricing.optimizer import optimize_charge
from tests.test_optimizer import _request, _with_sale

FILES = sorted((Path(__file__).parent / "price_days").glob("*.json"))
# Dutch energy tax 2026, VAT included: what Zonneplan's tax-excluded price leaves out.
ENERGY_TAX_2026 = 0.110848


def _slots(path):
    """``(slot, bare EPEX)`` pairs of a file, read by the real Zonneplan parser."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    start, step = datetime.fromisoformat(raw["start"]), timedelta(minutes=raw["slot_minutes"])
    return parse_zonneplan_export_slots({"forecast": [
        {
            "start_date": start + i * step,
            "end_date": start + (i + 1) * step,
            "price_tax_included": {"amount": round(price * 1e7)},
            "price_tax_excluded": {"amount": round((price - ENERGY_TAX_2026) * 1e7)},
        }
        for i, price in enumerate(raw["prices"])
    ]})


def _plan_request(path, *, net_metering):
    """An empty 10 kWh / 2.5 kW battery and a flat 400 W house, no solar."""
    pairs = _slots(path)
    prices = [slot.price for slot, _bare in pairs]
    exports = prices if net_metering else [bare for _slot, bare in pairs]
    request = _request(prices, house=0.1, usable=0.0, room=8.5, discharge=2.5)
    return dataclasses.replace(_with_sale(request, exports), hold_allowed=True)


@functools.lru_cache(maxsize=None)
def _planned(path, net_metering):
    """The request and its plan: both tests below read the same ones."""
    request = _plan_request(path, net_metering=net_metering)
    return request, optimize_charge(request).plan


def _replay(request, plan=None):
    """Cost of executing ``plan`` (None: the battery only covers the house), as
    the controller does it: charges to a whole-percent target set once per
    slot, holds, and sales with the grid held at -P."""
    quota = {a.slot: (a.planned_battery_kwh, a.to_slot_end) for a in plan.allocations} if plan else {}
    sales, holds = (dict(plan.sales), set(plan.holds)) if plan else ({}, set())
    model = BatteryModel(
        capacity_kwh=request.fleet_capacity_kwh, round_trip_efficiency=0.85,
        floor_kwh=request.fleet_capacity_kwh * request.fleet_soc_pct / 100 - request.usable_initial_kwh,
        usable_kwh=request.usable_initial_kwh + request.headroom_kwh,
    )
    step = request.fleet_capacity_kwh / 100
    energy, total = request.usable_initial_kwh, 0.0
    # One interval per slot: these are quarter-hour prices.
    for interval, slot in zip(request.intervals, request.price_slots, strict=True):
        assert (interval.start, interval.end) == (slot.start, slot.end)
        hours = (slot.end - slot.start).total_seconds() / 3600
        house, export_price = interval.grid_load_kwh, request.battery_export_prices[slot.start]
        if slot in sales:
            out = min(energy * model.eff, house + sales[slot] * hours, request.discharge_kw * hours)
            energy -= out / model.eff
            grid = house - out
            total += max(grid, 0.0) * slot.price - max(-grid, 0.0) * export_price
            continue
        target = None
        if slot in quota:
            kwh, to_end = quota[slot]
            target = float(model.slot_target(energy, kwh + (step if to_end else 0.0)))
        quarter = Quarter(house, interval.solar_kwh, slot.price, export_price, True,
                          request.effective_power_kw * hours,
                          0.0 if slot in holds else request.discharge_kw * hours)
        after, cost = model.normal_step(quarter, energy, target)
        energy, total = float(after), total + float(cost)
    end_value = min((s.price for s in request.price_slots if s.price > 0), default=0.0) * model.eff
    return total - end_value * energy


def test_there_are_recorded_days():
    assert FILES


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_the_parser_keeps_every_slot(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    pairs = _slots(path)
    assert [slot.price for slot, _bare in pairs] == pytest.approx(raw["prices"])
    assert all(a.end == b.start for (a, _), (b, _) in zip(pairs, pairs[1:]))
    assert all(bare is not None and math.isfinite(bare) for _slot, bare in pairs)


@pytest.mark.parametrize("net_metering", [True, False], ids=["net-metering", "bare-epex"])
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_the_plan_costs_what_it_promises_and_less_than_no_plan(path, net_metering):
    request, plan = _planned(path, net_metering)
    cost = _replay(request, plan)
    assert cost == pytest.approx(plan.optimizer_cost, abs=1e-3)
    assert cost < _replay(request)
    assert all(request.battery_export_prices[slot.start] > 0 for slot, _kw in plan.sales)


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_less_is_sold_at_the_bare_price_than_with_net_metering(path):
    sold = {
        net_metering: sum(kw for _slot, kw in _planned(path, net_metering)[1].sales)
        for net_metering in (True, False)
    }
    assert sold[True] > 0
    assert sold[False] < sold[True]
