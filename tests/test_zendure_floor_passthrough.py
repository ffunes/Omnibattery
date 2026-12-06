"""A SolarFlow 2400 Pro at its minimum SOC passes its own panels to the house (#848).

At the floor the battery was commanded 0 W, so its panel power charged it or
was lost while the house imported. On hardware a small discharge command at
the floor sends that power straight to the house with the SOC held where it is.
The controller keeps the battery in the discharge pool there, capped at what
its panels give, and only there.

Driven through the real blocker registry, availability, per-battery limit and
load sharing; only the managers around them are stubbed.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.control.power_distribution import PowerDistribution
from custom_components.omnibattery.drivers.zendure import (
    ZENDURE_MODEL_2400AC_PRO,
    ZendureLocalDriver,
)
from tests.conftest import FakeCoordinator


class _ProCoord(FakeCoordinator):
    """A coordinator whose driver is a real (unconnected) SolarFlow 2400 Pro."""

    _driver = ZendureLocalDriver("192.0.2.48", model=ZENDURE_MODEL_2400AC_PRO)

    @property
    def driver(self):
        return self._driver


def _pro(soc=10, solar=122):
    return _ProCoord(
        name="pro", max_discharge_power=2400, min_soc=10,
        data={"battery_soc": soc, "solar_power": solar, "battery_power": 0},
    )


def _controller(coords, *, min_discharge_power=0):
    identity = lambda coordinator, limit: limit  # noqa: E731
    ctrl = ChargeDischargeController.__new__(ChargeDischargeController)
    ctrl.__dict__.update(
        coordinators=list(coords),
        _global_discharge_blockers={},
        _battery_discharge_blockers={},
        _non_responsive=SimpleNamespace(is_excluded=lambda c: False),
        _is_backup_function_active=lambda c: False,
        _is_manual_slot_owned=lambda c: False,
        _get_active_slot=lambda c, direction="any": None,
        _temp_limit_mgr=SimpleNamespace(apply_discharge_limit=identity),
        _apply_slot_power_ceiling=lambda c, is_charging, limit: limit,
        enable_system_power_limits=False,
        min_discharge_power=min_discharge_power,
        _active_charge_batteries=[],
        _active_discharge_batteries=[],
        _phase_power_limiter=None,
    )
    ctrl._power_distribution = PowerDistribution(
        SimpleNamespace(), SimpleNamespace(data={}), ctrl
    )
    return ctrl


def _discharge(ctrl, demand_w):
    """One discharge step of the PD loop: floor blockers, pool, clamp, split."""
    ctrl._refresh_battery_discharge_limit_blocks()
    available = ctrl._get_available_batteries(is_charging=False)
    demand = min(demand_w, ctrl._effective_system_capacity(available, is_charging=False))
    pd = ctrl._power_distribution
    selected = pd._select_batteries_for_operation(demand, available, False)
    return pd._distribute_power_by_limits(demand, selected, False)


def test_at_the_floor_the_panels_cover_the_house():
    """Solar 122 W, house importing 320 W: 102 W through (100 W after 5 W rounding)."""
    pro = _pro(solar=122)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 320) == {pro: 100}
    assert ctrl._battery_power_limit(pro, False) == 102


def test_passthrough_never_exceeds_the_house_demand():
    """Solar 500 W, house 300 W: 300 W, nothing exported."""
    pro = _pro(solar=500)
    assert _discharge(_controller([pro]), 300) == {pro: 300}


@pytest.mark.parametrize(
    ("solar", "min_discharge_power"),
    [(0, 0), (None, 0), (122, 150)],
    ids=["no-sun", "no-reading", "below-pd-minimum"],
)
def test_no_usable_panel_power_keeps_the_floor_at_zero(solar, min_discharge_power):
    # Positive control: the same battery with sun passes through.
    sunny = _pro(solar=500)
    assert _discharge(_controller([sunny]), 320) == {sunny: 320}

    pro = _pro(solar=solar)
    assert _discharge(_controller([pro], min_discharge_power=min_discharge_power), 320) == {}


@pytest.mark.parametrize(
    ("source", "per_battery"),
    [
        ("price_discharge", False),
        ("time_slot_discharge", True),
        ("ev_charging", False),
        ("user_battery_discharge_disabled", True),
    ],
)
def test_another_block_keeps_the_floor_at_zero(source, per_battery):
    pro = _pro(solar=500)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 320) == {pro: 320}  # positive control

    ctrl.set_discharge_block(source, source, coordinator=pro if per_battery else None)
    assert _discharge(ctrl, 320) == {}


def test_below_the_floor_the_panels_recharge_it():
    pro = _pro(soc=10, solar=500)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 320) == {pro: 320}  # positive control: at the floor

    pro.data["battery_soc"] = 9
    assert _discharge(ctrl, 320) == {}


def test_re_entry_band_keeps_the_cap():
    """Panels nudging the SOC 1 % above the floor keep it capped, not released."""
    pro = _pro(soc=10, solar=122)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 320) == {pro: 100}
    pro.data["battery_soc"] = 11
    assert _discharge(ctrl, 320) == {pro: 100}


def test_a_refused_passthrough_backs_off():
    """A unit that did not deliver at the floor (_check_non_delivery) stays out."""
    pro = _pro(solar=500)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 320) == {pro: 320}  # positive control
    pro._discharge_refused_soc = 10
    assert _discharge(ctrl, 320) == {}


def test_passthrough_with_idle_cells_is_not_a_non_delivery():
    """The cells read ~0 W while the AC port carries the panels to the house."""
    pro = _pro(solar=122)
    pro.data["ac_delivered_power"] = -100  # AC port out, battery_power 0
    calls = []
    ctrl = _controller([pro])
    ctrl._high_soc_taper_started = {}
    ctrl._non_responsive = SimpleNamespace(
        clear=lambda c: calls.append("clear"),
        record_non_delivery=lambda *a, **k: calls.append("record"),
    )
    asyncio.run(ctrl._check_non_delivery(pro, 100, 0, attempt=0))
    assert calls == ["clear"]
