"""Weekly Full Charge skips a battery that reached 100 % in the last 3 days.

A battery that touched 100 % (``soc_vs_ceiling``, not the BMS-cutoff "full") on
one of the 3 calendar days before the target day D keeps its normal ceiling
that week; the others go to 100 %. With every battery skipped there is no
weekly charge. The force button charges them all.

The skipped battery here has ``max_soc`` 100 and sits far below it: that is the
battery the rule is for (only a battery allowed to 100 % reaches it between two
weekly days), and with it at its ceiling the tests would prove nothing.
"""
from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.infra.clock import local_now
from custom_components.omnibattery.pricing import SLOT_PURPOSE_DEFICIT, PriceSlot
from custom_components.omnibattery.pricing.optimizer import optimize_charge
from tests import test_predictive_scenarios as h
from tests import test_weekly_refill_hold as refill
from tests import test_weekly_sweep as ws
from tests.conftest import _FakeMarstekDriver
from tests.test_slot_target_split import _Coord, _ctrl
from tests.test_weekly_full_charge_lifecycle import MONDAY, _clock, _night_manager
from tests.test_weekly_predictive_charge import _hours_manager

pytestmark = []  # not the sweep's marks (imported modules carry their own)

D = MONDAY.date()  # the target day of the lifecycle helpers ("mon")


class _Battery(SimpleNamespace):
    __hash__ = object.__hash__  # the controller keys its per-battery state by it


def _battery(name, soc=40, **overrides):
    values = dict(
        name=name,
        driver=_FakeMarstekDriver(),
        max_soc=100,
        data={"battery_soc": soc, "battery_total_energy": 5.0},
        battery_manual_mode_enabled=False,
        capabilities=SimpleNamespace(hardware_soc_cutoff=True),
        set_charge_cutoff=AsyncMock(return_value=True),
        enable_charge_hysteresis=True,
        _hysteresis_active=False,
        _hysteresis_base_soc=None,
        _config_entry=SimpleNamespace(data={"batteries": [{"name": name, "max_soc": 100}]}),
    )
    values.update(overrides)
    return _Battery(**values)


def _weekly(monkeypatch, moment, last_full, batteries=None, **overrides):
    """The real manager at ``moment`` with ``last_full`` as its history."""
    overrides.setdefault("weekly_full_charge_registers_written", False)
    overrides.setdefault("_weekly_charge_saved_max_soc", {})
    overrides.setdefault("_weekly_charge_status", {"state": "Idle"})
    overrides.setdefault("charge_delay_enabled", False)
    controller, manager = _night_manager(**overrides)
    controller.coordinators = list(batteries if batteries is not None else [_battery("A")])
    controller._is_backup_function_active = lambda _coordinator: False
    manager._last_full = dict(last_full)
    manager._bms_cutoff_counts = {}
    manager.tick_bms_cutoff = MagicMock()
    manager.update_solar_outlook = MagicMock()
    manager.is_battery_full = MagicMock(return_value=False)
    manager.save_state = AsyncMock()
    manager._create_background_task = lambda coroutine, _name: coroutine.close()
    _clock(monkeypatch, moment)
    return controller, manager


# ----------------------------------------------------------------------
# A. The verdict
# ----------------------------------------------------------------------

@pytest.mark.parametrize("days_before", [1, 2, 3])
def test_a_battery_full_in_the_three_days_before_is_skipped(monkeypatch, days_before):
    _controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(hours=9), {"A": D - timedelta(days=days_before)}
    )

    assert manager.is_active() is False


@pytest.mark.parametrize("last_full", [{}, {"A": D - timedelta(days=4)}, {"A": D}])
def test_older_or_no_history_still_charges(monkeypatch, last_full):
    """No history (first week), full four days ago, or full today in the run."""
    _controller, manager = _weekly(monkeypatch, MONDAY + timedelta(hours=9), last_full)

    assert manager.is_active() is True


def test_full_on_the_target_day_keeps_the_run_in_the_night_after(monkeypatch):
    """The window counts from the target day, not from today: a battery that
    filled during the run is not "full yesterday" at 02:00."""
    _controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(days=1, hours=2), {"A": D}
    )

    assert manager.is_active() is True


def test_the_skip_holds_in_the_night_after(monkeypatch):
    _controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(days=1, hours=2), {"A": D - timedelta(days=1)}
    )

    assert manager.is_active() is False


def test_the_force_button_charges_a_skipped_battery(monkeypatch):
    _controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(hours=9), {"A": D - timedelta(days=1)},
        _force_full_charge=True,
    )

    assert manager.is_active() is True


@pytest.mark.asyncio
async def test_a_skipped_battery_that_fills_on_the_target_day_stays_skipped(monkeypatch):
    """Its sun takes it to 100 % on the target day: the verdict must not flip
    (the run would start in the middle of the day)."""
    battery = _battery("A", soc=100)
    controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(hours=14), {"A": D - timedelta(days=1)}, [battery]
    )

    await manager.handle_registers()

    battery.set_charge_cutoff.assert_not_awaited()
    assert manager.is_active() is False
    assert manager._last_full == {"A": D - timedelta(days=1)}
    assert controller._weekly_charge_status["state"] == "Skipped"


@pytest.mark.asyncio
async def test_reaching_100_is_recorded_on_any_day(monkeypatch):
    thursday = MONDAY + timedelta(days=3, hours=13)
    full = _battery("A", soc=100)
    short = _battery("B", soc=99)
    # A coupled-pack battery reads 100 % while its last pack is still filling.
    packs = _battery("C", soc=100)
    packs.data.update(battery_soc_pack_1=100, battery_soc_pack_2=97)
    _controller, manager = _weekly(monkeypatch, thursday, {}, [full, short, packs])

    await manager.handle_registers()

    assert manager._last_full == {"A": thursday.date()}


@pytest.mark.asyncio
async def test_the_history_is_saved(monkeypatch):
    controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(days=3), {"A": D - timedelta(days=1)}
    )
    del manager.save_state  # the real one
    manager._store = SimpleNamespace(async_save=AsyncMock())

    await manager.save_state()

    payload = manager._store.async_save.await_args.args[0]
    assert payload.get("last_full") == {"A": (D - timedelta(days=1)).isoformat()}


@pytest.mark.asyncio
async def test_a_restart_keeps_the_history_outside_the_run(monkeypatch):
    """Saved on Sunday, restarted on the Monday: not the same run, and the
    history still decides."""
    _controller, manager = _weekly(monkeypatch, MONDAY + timedelta(hours=9), {})
    manager._store = SimpleNamespace(async_load=AsyncMock(return_value={
        "date": (D - timedelta(days=1)).isoformat(),
        "complete": False,
        "registers_written": False,
        "last_full": {"A": (D - timedelta(days=1)).isoformat(), "B": "not a date"},
    }))

    await manager.load_state()

    assert manager._last_full == {"A": D - timedelta(days=1)}
    assert manager.is_active() is False


def test_one_battery_to_charge_keeps_the_run(monkeypatch):
    _controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(hours=9), {"A": D - timedelta(days=1)},
        [_battery("A"), _battery("B")],
    )

    assert manager.is_active() is True


def test_a_fleet_with_no_battery_to_command_is_as_before(monkeypatch):
    """Every battery in manual mode: nothing is "skipped"."""
    controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(hours=9), {"A": D - timedelta(days=1)},
        [_battery("A", battery_manual_mode_enabled=True)],
    )

    assert manager.is_active() is True
    assert controller._weekly_charge_status["state"] != "Skipped"


# ----------------------------------------------------------------------
# B. A mixed fleet: A skipped (40 %, max_soc 100), B charges
# ----------------------------------------------------------------------

def _mixed(monkeypatch, **b_overrides):
    a = _battery("A", soc=40)
    b = _battery("B", soc=60, **b_overrides)
    controller, manager = _weekly(
        monkeypatch, MONDAY + timedelta(hours=9), {"A": D - timedelta(days=1)}, [a, b]
    )
    return a, b, controller, manager


@pytest.mark.asyncio
async def test_only_the_charging_battery_gets_the_100_cutoff(monkeypatch):
    a, b, controller, manager = _mixed(monkeypatch)

    await manager.handle_registers()

    a.set_charge_cutoff.assert_not_awaited()
    b.set_charge_cutoff.assert_awaited_once_with(100)
    assert controller._weekly_charge_saved_max_soc == {"B": 100}
    assert manager.update_solar_outlook.call_args.args[0] == [b]
    status = controller._weekly_charge_status
    assert status["state"] == "Charging to 100%"
    assert status["batteries"]["A"]["skipped_last_full"] == (D - timedelta(days=1)).isoformat()
    assert "skipped_last_full" not in status["batteries"]["B"]


@pytest.mark.asyncio
async def test_the_run_completes_without_waiting_for_the_skipped_battery(monkeypatch):
    a, b, controller, manager = _mixed(monkeypatch)
    controller._balance_monitor = None
    controller._normal_balance_last_delta_v = {}
    manager.is_battery_full = MagicMock(side_effect=lambda c: c is b)
    b.data["battery_soc"] = 100

    await manager.handle_registers()

    assert controller.weekly_full_charge_complete is True
    # The skipped battery is where it was: no cutoff write, no hysteresis
    # latched at 40 % (it would not charge again until it dropped further).
    a.set_charge_cutoff.assert_not_awaited()
    assert a._hysteresis_active is False
    assert b._hysteresis_active is True
    assert set(controller._weekly_charge_status["batteries"]) == {"B"}


@pytest.mark.asyncio
async def test_an_unfinished_run_restores_only_the_battery_it_raised(monkeypatch):
    """Sunrise came before B was full. By then the next target day is a week
    away, so the skip itself can no longer tell A apart: the saved values do.
    A write here would replace a Zendure's own Target SOC with a stored one."""
    a, b, controller, manager = _mixed(monkeypatch)
    await manager.handle_registers()
    b.set_charge_cutoff.reset_mock()

    _clock(monkeypatch, MONDAY + timedelta(days=1, hours=9))
    manager.is_active()  # the real tick_bms_cutoff's first step: the window is over
    await manager.handle_registers()

    a.set_charge_cutoff.assert_not_awaited()
    b.set_charge_cutoff.assert_awaited_once_with(100)  # its saved ceiling
    assert controller._weekly_charge_needs_restore is False


def _pending_ctrl(a, b, planned_kwh=0.0, **extra):
    ctrl = _ctrl([a, b], planned_kwh, **extra)
    ctrl._weekly_charge_mgr = SimpleNamespace(
        is_active=lambda: True, skips=lambda c: c is a, fleet_skips=lambda: False
    )
    return ctrl


def test_the_ceiling_and_the_gap_are_per_battery():
    a = _Coord("A", 40.0, 5.0, 2500, max_soc=90)
    b = _Coord("B", 60.0, 5.0, 2500, max_soc=90)
    ctrl = _pending_ctrl(a, b)

    assert ChargeDischargeController._charge_ceiling_soc(ctrl, a) == 90.0
    assert ChargeDischargeController._charge_ceiling_soc(ctrl, b) == 100.0
    assert ChargeDischargeController._weekly_full_charge_gap_kwh(ctrl, [a, b]) == pytest.approx(2.0)


def test_the_skipped_battery_keeps_its_own_ceiling_while_100_is_unlocked():
    a = _Coord("A", 40.0, 5.0, 2500, max_soc=90)
    b = _Coord("B", 60.0, 5.0, 2500, max_soc=90)
    ctrl = _pending_ctrl(
        a, b, grid_charging_active=False, _predictive_charge_target_soc=None,
        _get_active_slot=lambda _c, _kind: None,
    )

    assert ChargeDischargeController._effective_charge_max_soc(ctrl, a, True) == (90, "max_soc")
    assert ChargeDischargeController._effective_charge_max_soc(ctrl, b, True) == (
        100, "weekly_full_charge")


def test_the_weekly_tails_leave_the_skipped_battery_out():
    manager = _hours_manager(("A", 40.0, 5.0, 2500, False), ("B", 60.0, 5.0, 2500, False))
    a, _b = manager._controller.coordinators
    manager._controller._weekly_charge_mgr = SimpleNamespace(skips=lambda c: c is a)

    tails = list(manager._weekly_tails())

    assert len(tails) == 1
    assert tails[0][0] == pytest.approx(2.0)


def test_a_slot_charged_to_its_end_takes_only_the_charging_battery_to_100():
    """A pending weekly slot runs to its end or to 100 %: for the battery the
    weekly charge fills. The skipped one gets what the slot's quota leaves."""
    a = _Coord("A", 40.0, 5.0, 2500, max_soc=100)
    b = _Coord("B", 60.0, 5.0, 2500, max_soc=100)
    now = local_now()
    slot = PriceSlot(now - timedelta(minutes=5), now + timedelta(minutes=10), 0.10)
    ctrl = _pending_ctrl(
        a, b, 0.5,
        _active_dynamic_slot_purpose=SLOT_PURPOSE_DEFICIT,
        _dynamic_pricing_schedule=SimpleNamespace(
            chronological_planning_active=True,
            selected_slots=[slot],
            slot_energy_targets_kwh={slot: 0.5},
            slot_charge_to_end=frozenset({slot}),
        ),
    )

    targets = ChargeDischargeController._compute_predictive_target_soc(ctrl, log=False)

    assert targets[b] == 100.0
    assert targets[a] == 40.0  # nothing left for it: no "to the end" step either


def test_a_slot_s_quota_fills_the_charging_battery_first():
    """The plan counts the weekly charge done once its gap is bought: the
    energy must reach the battery that needs it."""
    a = _Coord("A", 40.0, 5.0, 2500, max_soc=100)
    b = _Coord("B", 60.0, 5.0, 2500, max_soc=100)
    ctrl = _pending_ctrl(a, b, 2.5)

    targets = ChargeDischargeController._compute_deficit_target_soc(
        ctrl, planned_kwh=2.5, log=False
    )

    assert targets[b] == pytest.approx(100.0)  # its 2 kWh
    assert targets[a] == pytest.approx(50.0)  # the other 0.5 kWh


def test_a_full_skipped_battery_is_not_held_for_the_others(monkeypatch):
    """``weekly_full_hold`` keeps a full battery still until the others are
    full; the skipped one is not part of the run."""
    refill._fixed_now.__wrapped__(monkeypatch)
    manager, blocks = refill._manager(
        in_slot=True, current=0.47, full={"Marstek", "Zendure"}
    )
    weekly = manager._controller._weekly_charge_mgr
    weekly.skips = lambda coordinator: coordinator is refill.MARSTEK

    manager.apply_weekly_refill_hold()

    assert refill._full_hold("Zendure") in blocks
    assert refill._full_hold("Marstek") not in blocks


def test_the_hold_between_charge_blocks_leaves_the_skipped_battery_free(monkeypatch):
    """It is not refilled, so nothing is lost by letting it cover the house:
    the hold is set battery by battery instead of on the whole fleet."""
    refill._fixed_now.__wrapped__(monkeypatch)
    manager, blocks = refill._manager()
    manager._controller._weekly_charge_mgr.skips = lambda c: c is refill.MARSTEK

    manager.apply_weekly_refill_hold()

    assert refill.GAP not in blocks
    assert ("weekly_refill_hold", "Zendure") in blocks
    assert ("weekly_refill_hold", "Marstek") not in blocks

    # Nobody skipped any more: back to the fleet's hold, no leftovers.
    manager._controller._weekly_charge_mgr.skips = lambda c: False
    manager.apply_weekly_refill_hold()
    assert set(blocks) == {refill.GAP}


def test_the_plan_s_hold_leaves_the_skipped_battery_free(monkeypatch):
    refill._fixed_now.__wrapped__(monkeypatch)
    manager, blocks = refill._planned([refill._slot(17, 30, 0.47)])
    manager._controller._weekly_charge_mgr.skips = lambda c: c is refill.MARSTEK

    manager.apply_weekly_refill_hold()

    assert refill.GAP not in blocks
    assert blocks[("weekly_refill_hold", "Zendure")] == {"origin": "plan"}
    assert ("weekly_refill_hold", "Marstek") not in blocks


def test_the_projection_holds_only_what_the_hold_keeps(monkeypatch):
    refill._fixed_now.__wrapped__(monkeypatch)
    manager, _blocks = refill._planned([refill._slot(17, 30, 0.47)])
    for battery, soc in ((refill.MARSTEK, 60.0), (refill.ZENDURE, 35.0)):
        monkeypatch.setattr(battery, "data", {"battery_soc": soc, "battery_total_energy": 5.0},
                            raising=False)
        monkeypatch.setattr(battery, "min_soc", 10, raising=False)
    manager._controller._weekly_charge_mgr.skips = lambda c: c is refill.MARSTEK

    hold = manager.weekly_refill_hold_fn()

    # Marstek 2.5 kWh usable (skipped), Zendure 1.25: a third is kept.
    assert hold(refill.NOW, 3.75, 2.0) == pytest.approx(1.25)


# ----------------------------------------------------------------------
# C. The planner
# ----------------------------------------------------------------------

CAPACITY = 5.12


def _plan(monkeypatch, skipped=("battery_1",), *, now="00:05", solar="none", flat=True,
          socs=(40.0, 60.0), capacities=(CAPACITY, CAPACITY), prices="2.0TD"):
    """00:05 on the target day, no sun, one flat price: nothing is worth
    buying but the weekly gap. battery_1 at 40 %, battery_2 at 60 %, both with
    max_soc 100."""
    case = ("2x5k-uneven", 50, prices, not now.startswith("+"), solar, now)
    at = ws.start_of(case)
    sc = ws.scenario(case, at=at, socs=list(socs), pending=True)
    sc = dataclasses.replace(
        sc,
        fleet=tuple(
            dict(battery, max_soc=100, capacity_kwh=capacity)
            for battery, capacity in zip(sc.fleet, capacities)
        ),
        slots=tuple(PriceSlot(s.start, s.end, 0.20) for s in sc.slots) if flat else sc.slots,
    )
    box = {}
    real = h._controller

    def build(s):
        c = box["c"] = real(s)
        c._weekly_charge_mgr.skips = lambda coordinator: coordinator.name in skipped
        return c

    monkeypatch.setattr(h, "_controller", build)
    outcome = h._run_engine(sc, monkeypatch)
    return outcome, box["c"]


def test_the_plan_buys_only_the_gap_of_the_battery_that_charges(monkeypatch):
    outcome, c = _plan(monkeypatch)

    assert outcome.planner == "optimizer"
    bought = sum(kwh for _slot, kwh in outcome.booked)
    gap = 0.40 * CAPACITY  # battery_2 to 100 %
    assert gap - 0.1 <= bought <= gap + 0.15  # not battery_1's 3.07 kWh on top
    # The charge counts as done in the plan: it touches the weekly top.
    assert c._dp_weekly_full_at is not None
    assert c._dp_weekly_full_at <= ws.WINDOW_END


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(now="10:00", solar="sunny"),
        dict(now="10:00"),
        dict(now="19:00", solar="sunny"),
        dict(now="19:00"),
        dict(now="+02:00"),
        dict(now="+02:00", solar="sunny"),
        # The plan also buys for the skipped battery: between the two tops.
        dict(flat=False),
        dict(now="19:00", flat=False),
        dict(now="+02:00", flat=False, solar="sunny"),
        # The charging battery reads 100 % and is not complete yet: no gap.
        dict(socs=(40.0, 100.0)),
        dict(now="19:00", socs=(40.0, 100.0), flat=False),
        dict(capacities=(10.24, 2.56)),
        dict(now="19:00", capacities=(2.56, 10.24), flat=False),
    ],
    ids=lambda kwargs: " ".join(f"{k}={v}" for k, v in kwargs.items()),
)
def test_the_optimizer_plans_a_run_with_a_skipped_battery(monkeypatch, kwargs):
    """The weekly top under the storage top, across the day: a failure in
    that branch would fall back to the previous planner unseen."""
    outcome, c = _plan(monkeypatch, **kwargs)

    assert outcome.planner == "optimizer"
    request = outcome.request
    soc = kwargs.get("socs", (40.0, 60.0))[1]
    capacity = kwargs.get("capacities", (CAPACITY, CAPACITY))[1]
    gap = (100.0 - soc) / 100.0 * capacity
    assert getattr(request, "full_headroom_kwh", None) == pytest.approx(gap)
    assert request.full_headroom_kwh < request.headroom_kwh
    full_at = c._dp_weekly_full_at
    assert full_at is None or full_at <= ws.WINDOW_END
    if kwargs.get("flat", True):
        # Nothing but the weekly gap is worth buying at one price.
        step = sum(kwargs.get("capacities", (CAPACITY, CAPACITY))) / 100.0
        assert sum(kwh for _slot, kwh in outcome.booked) <= gap + step + 0.05
    if request.full_by <= max(slot.end for slot in request.price_slots) and (
        kwargs.get("now", "00:05") != "+02:00" or gap < 1.0
    ):
        # The window's end is inside the prices and the gap fits: it is met.
        assert full_at is not None


@pytest.mark.parametrize("now", ["00:05", "10:00", "19:00", "+02:00"])
def test_the_last_percent_buys_nothing_for_the_skipped_battery(monkeypatch, now):
    """28 Dec 2026: Venus 1 was 0.05 kWh short and the plan published 0.27, the
    reading step it plans short plus a charge past the weekly top. The
    controller handed the rest to a battery that was not to be filled."""
    outcome, c = _plan(monkeypatch, now=now, socs=(92.0, 99.0))

    gap = 0.01 * CAPACITY
    bought = [kwh for _slot, kwh in outcome.booked]
    assert sum(bought) == pytest.approx(gap, abs=0.001)
    assert c._dp_weekly_full_at is not None


def test_a_full_reading_still_books_its_slot_and_nothing_more(monkeypatch):
    """100 % read but not complete: the slot stays (the batteries have to say
    so), without energy for the skipped one."""
    outcome, _c = _plan(monkeypatch, socs=(40.0, 100.0))

    assert outcome.booked
    assert 0.0 < sum(kwh for _slot, kwh in outcome.booked) < 0.01


def test_what_pays_for_the_skipped_battery_is_still_bought(monkeypatch):
    """The cheap night also buys what the skipped battery needs for the day."""
    outcome, _c = _plan(monkeypatch, flat=False, socs=(20.0, 90.0))

    assert sum(kwh for _slot, kwh in outcome.booked) > 0.10 * CAPACITY + 1.0


def test_the_plan_still_stores_in_the_skipped_battery(monkeypatch):
    """Its room is not the weekly charge's, but it is still room."""
    outcome, _c = _plan(monkeypatch)
    request = outcome.request

    assert request.headroom_kwh == pytest.approx(1.0 * CAPACITY)
    assert getattr(request, "full_headroom_kwh", None) == pytest.approx(0.40 * CAPACITY)


def test_without_a_skipped_battery_the_request_is_the_old_one(monkeypatch):
    outcome, _c = _plan(monkeypatch, skipped=())

    assert getattr(outcome.request, "full_headroom_kwh", None) is None
    assert outcome.request.skipped_batteries is None
    bought = sum(kwh for _slot, kwh in outcome.booked)
    assert bought >= 1.0 * CAPACITY - 0.1


def test_the_day_before_draws_no_weekly_charge_when_every_battery_skips(monkeypatch):
    sunday = MONDAY - timedelta(days=1) + timedelta(hours=18)
    controller, _manager = _weekly(monkeypatch, sunday, {"A": sunday.date()})
    controller._weekly_charge_mgr = _manager

    assert ChargeDischargeController._weekly_full_charge_tomorrow(controller, sunday) is False


def test_the_day_before_draws_the_weekly_charge_otherwise(monkeypatch):
    sunday = MONDAY - timedelta(days=1) + timedelta(hours=18)
    controller, _manager = _weekly(
        monkeypatch, sunday, {"A": date(2026, 8, 10)}  # a week ago
    )
    controller._weekly_charge_mgr = _manager

    assert ChargeDischargeController._weekly_full_charge_tomorrow(controller, sunday) is True


# ----------------------------------------------------------------------
# D. The battery that charges is kept for a cheaper hour
# ----------------------------------------------------------------------

def _plain(request):
    """The plan as one fleet energy: without the skipped batteries' figures."""
    return optimize_charge(dataclasses.replace(request, skipped_batteries=None)).plan


def _bought(plan):
    return [(a.slot.start, round(a.planned_battery_kwh, 6)) for a in plan.allocations]


def test_the_evening_waits_for_the_night_while_the_skipped_battery_covers(monkeypatch):
    """28 Dec 2026: only Venus 1 was short of 100 % and the plan bought for it
    at the afternoon's price. As one fleet energy, waiting for the valley
    meant buying back all the house took in the evening; kept until then, it
    is its own gap and the skipped batteries cover the house."""
    outcome, c = _plan(monkeypatch, now="19:00", solar="sunny", flat=False, socs=(80.0, 60.0))

    assert outcome.planner == "optimizer"
    valley = ws.DAY + timedelta(days=1)
    assert outcome.booked and all(slot.start >= valley for slot, _kwh in outcome.booked)
    gap = 0.40 * CAPACITY
    assert sum(kwh for _slot, kwh in outcome.booked) == pytest.approx(gap, abs=0.05)
    # Kept from now on: the weekly hold, battery by battery in the controller.
    holds = {slot.start for slot in c._dp_plan_weekly_holds}
    assert ws.start_of(("", 0, "", True, "", "19:00")) in holds
    assert c._dp_weekly_full_at <= ws.WINDOW_END
    # The fleet's plan refilled the evening too.
    assert sum(kwh for _start, kwh in _bought(_plain(outcome.request))) > 3 * gap


@pytest.mark.parametrize("kwargs", [
    # The skipped battery cannot cover the evening: keeping the other costs the house.
    dict(now="19:00", solar="sunny", socs=(12.0, 60.0)),
    # The whole night is bought anyway: nothing to save.
    dict(now="19:00", socs=(80.0, 60.0)),
    # The sun fills it.
    dict(now="10:00", solar="sunny", socs=(80.0, 60.0)),
], ids=["skipped empty", "no sun tomorrow", "sun fills"])
def test_the_plan_is_the_fleet_s_when_keeping_saves_nothing(monkeypatch, kwargs):
    outcome, _c = _plan(monkeypatch, flat=False, **kwargs)
    request = outcome.request
    plan, plain = optimize_charge(request).plan, _plain(request)

    assert request.skipped_batteries is not None
    assert _bought(plan) == _bought(plain)
    assert plan.weekly_holds == plain.weekly_holds
    assert plan.trajectory == plain.trajectory


def _kept_findings(request, plan) -> list[str]:
    """The kept plan executed battery by battery, from its own inputs: the
    battery that charges holds through the plan's weekly holds while the
    skipped one covers the house and stores the sun first, then charges at its
    curve in the booked slots with the house on the grid. Findings where the
    plan's trajectory or its completion differ."""
    eff = plan.charge_efficiency
    skipped, discharge_kw, charge_kw = request.skipped_batteries
    kept = request.usable_initial_kwh - skipped
    top = kept + request.full_headroom_kwh
    skipped_top = skipped + request.headroom_kwh - request.full_headroom_kwh
    charging = {a.slot.start for a in plan.allocations}
    held = {slot.start for slot in plan.weekly_holds} - charging
    price_slots = sorted(request.price_slots, key=lambda slot: slot.start)
    projected = dict(plan.trajectory)
    findings, full_at = [], None
    for i in sorted(request.intervals, key=lambda item: item.start):
        if i.start < request.now:
            continue
        slot = next(s.start for s in price_slots if s.start <= i.start < s.end)
        hours = (i.end - i.start).total_seconds() / 3600.0
        net = i.grid_load_kwh - i.solar_kwh
        if slot in charging:
            # Minute by minute: the taper changes the power on the way.
            for _ in range(60):
                below = top - kept
                kw = min([request.full_by_power_kw] + [
                    kw for edge, kw in request.charge_curve if below <= edge + 1e-9])
                room = max(0.0, request.grid_ceiling_kw * hours - max(0.0, net)) / 60
                add = min(below, min(kw * hours / 60, room) * eff)
                kept += add
                if full_at is None and kept >= top - 1e-6:
                    full_at = i.end
                    break
            if full_at is not None:
                break  # the rest of the quarter is the whole fleet's again
        elif slot in held:
            if net > 0:
                skipped -= min(net, skipped * eff, discharge_kw * hours) / eff
            else:
                took = min(-net, charge_kw * hours, (skipped_top - skipped) / eff)
                skipped += took * eff
                kept += min(-net - took, request.full_by_power_kw * hours, (top - kept) / eff) * eff
        else:
            findings.append(f"{i.start:%d %H:%M} is neither held nor charged before the top")
            break
        if abs(projected[i.end] - (kept + skipped)) > 0.02:
            findings.append(f"{i.end:%d %H:%M} plan {projected[i.end]:.3f} kWh, "
                            f"battery by battery {kept + skipped:.3f}")
            break
    if full_at is None:
        findings.append("the battery that charges does not reach its top")
    elif full_at != plan.weekly_full_at:
        findings.append(f"full at {full_at:%d %H:%M}, the plan says {plan.weekly_full_at:%d %H:%M}")
    elif full_at > request.full_by:
        findings.append("full after the window's end")
    return findings


KEPT_GRID = [
    dict(now=now, solar=solar, socs=socs, prices=prices)
    for now in ("10:00", "15:00", "19:00", "22:30", "+02:00")
    for solar in ("none", "dull", "sunny")
    for socs in ((100.0, 40.0), (80.0, 60.0), (80.0, 97.0), (50.0, 80.0), (25.0, 60.0))
    for prices in ("2.0TD", "night-cheap", "solar-dip")
]


def _check_kept(monkeypatch, kwargs) -> bool:
    """Whether the plan keeps the charging battery; it then runs as published."""
    outcome, _c = _plan(monkeypatch, flat=False, **kwargs)
    request = outcome.request
    plan, plain = optimize_charge(request).plan, _plain(request)
    assert outcome.planner == "optimizer"
    if _bought(plan) == _bought(plain) and plan.weekly_holds == plain.weekly_holds:
        return False
    assert not _kept_findings(request, plan)
    # It costs less than the fleet's plan, by the plan's own account.
    assert plan.optimizer_cost < plain.optimizer_cost
    return True


@pytest.mark.parametrize("kwargs", [
    dict(now="19:00", solar="sunny", socs=(80.0, 60.0)),
    dict(now="10:00", socs=(80.0, 97.0)),
    dict(now="22:30", solar="dull", socs=(25.0, 60.0), prices="solar-dip"),
], ids=lambda kwargs: " ".join(f"{k}={v}" for k, v in kwargs.items()))
def test_the_kept_plan_runs_battery_by_battery_as_published(monkeypatch, kwargs):
    assert _check_kept(monkeypatch, kwargs)


@pytest.mark.sweep
@pytest.mark.weekly_sweep
@pytest.mark.parametrize(
    "kwargs", KEPT_GRID, ids=lambda kwargs: " ".join(f"{k}={v}" for k, v in kwargs.items()))
def test_kept_sweep(monkeypatch, kwargs):
    """The weekly sweep's cases have no skipped battery: these do."""
    _check_kept(monkeypatch, kwargs)
