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
from custom_components.omnibattery.drivers import zendure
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
    pro = _ProCoord(
        name="pro", max_discharge_power=2400, min_soc=10,
        data={"battery_soc": soc, "solar_power": solar, "battery_power": 0},
    )
    pro._driver = ZendureLocalDriver("192.0.2.48", model=ZENDURE_MODEL_2400AC_PRO)
    return pro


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


def _step(ctrl, pro, sun_w, *, throttled=True):
    """One cycle: command the unit, then report back as a 2400 Pro does (#1087).

    With a new setpoint the panels only give the setpoint; the pack covers what
    the sun cannot.
    """
    output = _discharge(ctrl, 650).get(pro, 0)
    solar = min(sun_w, output) if output and throttled else sun_w
    pro.data.update(
        ac_mode=2, output_limit=output, solar_power=solar, battery_power=solar - output
    )
    return output


def test_panels_throttled_to_the_setpoint_do_not_lower_the_cap():
    """#1087: 70 W of sun gave 50 -> 30 -> 10 -> 0 W and a relay click each round."""
    pro = _pro(solar=70)
    ctrl = _controller([pro])
    assert [_step(ctrl, pro, 70) for _ in range(6)] == [50] * 6


def test_released_panels_raise_the_cap():
    """The unit lets the panels go after about a minute: 196 W, 166 W into the pack."""
    pro = _pro(solar=50)
    ctrl = _controller([pro])
    assert _step(ctrl, pro, 196) == 30
    assert _step(ctrl, pro, 196, throttled=False) == 30
    assert _step(ctrl, pro, 196) == 175


def test_fading_sun_lowers_the_cap_before_the_pack_covers_it():
    """The pack adding to the output is real missing sun, however small the gap."""
    pro = _pro(solar=170)
    ctrl = _controller([pro])
    assert [_step(ctrl, pro, 170) for _ in range(2)] == [150, 150]
    assert _step(ctrl, pro, 140) == 150  # the sun drops during this cycle
    assert [_step(ctrl, pro, 140) for _ in range(3)] == [120] * 3
    _step(ctrl, pro, 0)  # sunset
    assert [_step(ctrl, pro, 0) for _ in range(3)] == [0] * 3


def _reports(pro, *, output, solar, battery):
    pro.data.update(
        ac_mode=2, output_limit=output, solar_power=solar, battery_power=battery
    )


@pytest.mark.parametrize(
    ("output", "solar", "battery"),
    [
        (50, 35, 0), (50, 36, 0), (30, 26, 0), (40, 35, 0), (40, 31, 0),
        (40, 34, 0), (55, 40, 0), (50, 39, 0), (40, 26, 0), (35, 27, -7),
    ],
)
def test_a_dip_in_the_sun_keeps_a_power_the_unit_can_hold(output, solar, battery):
    """#1087: the readings before 10 of the 12 stops measured with 2.1.0b4.

    Each one was answered with 5-20 W; the unit then read 0 W of panels and the
    battery was stopped and started again.
    """
    pro = _pro()
    _reports(pro, output=output, solar=solar, battery=battery)
    assert _discharge(_controller([pro]), 450) == {pro: 25}


@pytest.mark.parametrize(("solar", "expected"), [(39, None), (42, None), (45, 25)])
def test_no_start_with_less_than_the_unit_can_hold(solar, expected):
    """#1087: the other 2 stops followed a start at 20 W, with 39 and 42 W of sun."""
    pro = _pro(solar=solar)
    assert _discharge(_controller([pro]), 450).get(pro) == expected


@pytest.mark.parametrize(
    ("solar", "battery"), [(0, 0), (0, -25), (10, -15)], ids=["dark", "night", "dusk"]
)
def test_the_pack_does_not_replace_lost_sun(solar, battery):
    pro = _pro()
    _reports(pro, output=25, solar=25, battery=0)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 450) == {pro: 25}  # positive control
    _reports(pro, output=25, solar=solar, battery=battery)
    assert _discharge(ctrl, 450) == {}


# --- at the unit's own min SOC: ask for more than the sun (#1087) ------------


def _at_own_floor(*, output=0, solar=25, battery=0, soc=10):
    """A running 2400 Pro whose own min SOC (10 %) keeps the pack out of it."""
    pro = _pro(soc=soc)
    pro.data["min_soc"] = 10
    _reports(pro, output=output, solar=solar, battery=battery)
    return pro


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(zendure.time, "monotonic", lambda: now[0])
    return now


def test_panels_limited_to_25_w_climb_back_to_the_sun():
    """28 Dec: the output stayed at 25 W for minutes with about 200 W of sun."""
    pro = _at_own_floor(output=25, solar=25)
    ctrl = _controller([pro])
    outputs = []
    for _ in range(10):
        output = _discharge(ctrl, 450)[pro]
        outputs.append(output)
        _reports(pro, output=output, solar=min(200, output), battery=0)
    assert outputs == [50, 75, 100, 125, 150, 175, 200, 225, 225, 225]


def test_the_house_demand_still_caps_the_panels():
    pro = _at_own_floor(output=100, solar=200, battery=100)
    assert _discharge(_controller([pro]), 100) == {pro: 100}


@pytest.mark.parametrize(
    ("solar", "battery"), [(0, 0), (0, -25)], ids=["false-zero", "pack-helps"]
)
def test_a_short_zero_reading_does_not_stop_the_output(clock, solar, battery):
    """28 Dec 11:09:30 and 11:11:49: one 0 W reading at 25 W cost a relay cycle."""
    pro = _at_own_floor(output=25, solar=25)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 450) == {pro: 50}
    _reports(pro, output=25, solar=solar, battery=battery)
    assert _discharge(ctrl, 450) == {pro: 25}
    clock[0] += 119
    assert _discharge(ctrl, 450) == {pro: 25}
    clock[0] += 1
    assert _discharge(ctrl, 450) == {}  # the sun is really gone


def test_a_good_reading_starts_the_wait_again(clock):
    pro = _at_own_floor(output=25, solar=0)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 450) == {pro: 25}
    clock[0] += 100
    _reports(pro, output=25, solar=30, battery=0)
    assert _discharge(ctrl, 450) == {pro: 55}
    clock[0] += 100
    _reports(pro, output=55, solar=0, battery=0)
    assert _discharge(ctrl, 450) == {pro: 25}


def test_a_pack_that_keeps_helping_lowers_the_output(clock):
    pro = _at_own_floor(output=125, solar=100, battery=-25)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 450) == {pro: 125}
    clock[0] += 120
    assert _discharge(ctrl, 450) == {pro: 80}


def test_above_its_own_min_soc_the_unit_would_use_the_pack():
    """At 11 % with min SOC 10 % it gave 925 W from the pack: stay under the sun."""
    pro = _at_own_floor(output=100, solar=122)
    ctrl = _controller([pro])
    assert _discharge(ctrl, 450) == {pro: 145}  # positive control: at its min SOC
    pro.data["battery_soc"] = 11
    assert _discharge(ctrl, 450) == {pro: 100}


@pytest.mark.parametrize(("solar", "expected"), [(39, None), (42, None), (45, 25)])
def test_the_start_still_needs_45_w_of_sun(solar, expected):
    pro = _at_own_floor(output=0, solar=solar)
    assert _discharge(_controller([pro]), 450).get(pro) == expected


# --- next to a battery that is asked to discharge too (#1087) ----------------


def _with_marstek(*, output, solar, soc=14):
    pro = _at_own_floor(output=output, solar=solar)
    marstek = FakeCoordinator(
        name="marstek", max_discharge_power=1500, min_soc=12,
        data={"battery_soc": soc, "battery_power": 0},
    )
    ctrl = _controller([pro, marstek])
    ctrl._active_discharge_batteries = [pro]
    return pro, marstek, ctrl


def test_a_second_battery_does_not_take_the_share_of_the_panels():
    """31 Dec 10:56: 195 W fell to 5 W with 170 W of sun when a Marstek joined."""
    pro, marstek, ctrl = _with_marstek(output=195, solar=170)
    for _ in range(10):
        split = _discharge(ctrl, 580)
        assert split == {pro: 195, marstek: 385}
        _reports(pro, output=split[pro], solar=min(170, split[pro]), battery=0)


def test_the_panels_never_give_more_than_the_house_takes():
    pro, marstek, ctrl = _with_marstek(output=195, solar=170)
    assert _discharge(ctrl, 580) == {pro: 195, marstek: 385}  # both now active
    assert _discharge(ctrl, 150) == {pro: 150, marstek: 0}


def test_above_the_floor_the_split_follows_the_limits():
    pro, marstek, ctrl = _with_marstek(output=195, solar=170, soc=50)
    pro.data["battery_soc"] = 50
    ctrl._active_discharge_batteries = [pro, marstek]
    assert _discharge(ctrl, 3000) == {pro: 1845, marstek: 1155}
