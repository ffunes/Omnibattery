"""Unit tests for TemperatureChargeLimitManager (thermal charge derate).

No hardware, no Home Assistant: the manager only stores ``hass``/``controller``
references and reads plain attributes off the controller stub, so it is built
directly. ``apply_temperature_limit`` mirrors ``apply_charge_taper``'s
cap-and-return contract, so the assertions are on the returned integer limit.

The derate enforces a hard floor equal to the battery's minimum operating power,
read from ``coordinator.capabilities`` (v2/v3 = 800 W, vA/vD/Zendure = 0). Most
cases use a realistic 2500 W ceiling with an 800 W floor so the ramp stays above it.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery.control.temperature_limit import (
    TemperatureChargeLimitManager,
)

CEIL = 2500  # realistic per-battery charge ceiling
FLOOR_W = 800  # v3/vA minimum operating power


class _Coord:
    """Coordinator stand-in with a ``data`` dict and driver ``capabilities``.

    ``min_power`` models the hardware floor: 800 for v2/v3, 0 for vA/vD/Zendure.
    """

    def __init__(self, name="bat", *, data=None, min_power=FLOOR_W):
        self.name = name
        self.data = {} if data is None else data
        self.capabilities = SimpleNamespace(
            min_charge_power_w=min_power,
            min_discharge_power_w=min_power,
        )


def _mgr(
    *,
    enabled=True,
    limit_c=40,
    band_c=10,
    floor_pct=40,
    apply_discharge=False,
    coords=None,
):
    ctrl = SimpleNamespace(
        temp_charge_limit_enabled=enabled,
        temp_limit_apply_discharge=apply_discharge,
        _temp_charge_limit_c=limit_c,
        _temp_charge_limit_band_c=band_c,
        _temp_charge_limit_floor_pct=floor_pct,
        manual_mode_enabled=False,
        _manual_slot_owned=set(),
        _active_charge_batteries=[],
        _active_discharge_batteries=[],
        coordinators=coords or [],
    )
    return TemperatureChargeLimitManager(hass=None, controller=ctrl)


def _cap(temp, limit=CEIL, *, min_power=FLOOR_W, **kw):
    mgr = _mgr(**kw)
    coord = _Coord(data={"internal_temperature": temp}, min_power=min_power)
    return mgr.apply_temperature_limit(coord, limit)


# ----------------------------------------------------------------------
# Derate curve (2500 W ceiling: ramp stays above the 800 W floor)
# ----------------------------------------------------------------------

def test_below_limit_full_power():
    assert _cap(35) == 2500
    assert _cap(40) == 2500  # exactly at the limit is still full power


def test_midband_is_linear():
    # limit 40, band 10, floor 40%: at 45 C -> halfway -> factor 0.7 -> 1750 W
    assert _cap(45) == 1750


def test_at_and_above_band_pins_to_floor():
    assert _cap(50) == 1000  # limit + band -> 40% of 2500
    assert _cap(60) == 1000  # beyond the band stays at the floor


def test_zero_band_steps_to_floor_above_limit():
    assert _cap(40, band_c=0) == 2500  # at the limit: unchanged
    assert _cap(41, band_c=0) == 1000  # any excess -> 40% floor


def test_never_exceeds_incoming_limit():
    # A cool battery returns the limit untouched (min-cap contract).
    assert _cap(30, limit=500) == 500


@pytest.mark.parametrize("temp,expected", [(40, 2500), (42.5, 2125), (47.5, 1375), (50, 1000)])
def test_curve_points(temp, expected):
    assert _cap(temp) == expected


# ----------------------------------------------------------------------
# Hard floor from the battery's minimum operating power (capabilities)
# ----------------------------------------------------------------------

def test_clamps_up_to_floor_when_derate_would_go_lower():
    # 20% of 2500 = 500 W, below the 800 W minimum -> clamped up to 800.
    assert _cap(50, floor_pct=20) == FLOOR_W


def test_floor_zero_clamps_to_hw_floor_when_present():
    # floor 0 would ask for 0 W over the band; the 800 W hw floor makes it 800 W.
    assert _cap(55, floor_pct=0) == FLOOR_W
    # ...but mid-band it is still above the floor and rides the ramp.
    assert _cap(45, floor_pct=0) == 1250  # 2500 * 0.5


def test_vd_has_no_floor_so_floor_zero_stops():
    # vD/Zendure report min_power 0: the derate can reach a full stop.
    assert _cap(55, floor_pct=0, min_power=0) == 0
    assert _cap(50, floor_pct=20, min_power=0) == 500  # no clamp-up


def test_never_raises_a_limit_already_below_floor():
    # A 500 W ceiling stays 500 W even when hot; the clamp must not raise it.
    assert _cap(55, limit=500) == 500
    assert _cap(50, limit=700, floor_pct=0) == 700


# ----------------------------------------------------------------------
# Fail-safe / gating
# ----------------------------------------------------------------------

def test_disabled_passes_through():
    assert _cap(55, enabled=False) == 2500


def test_missing_temperature_passes_through():
    mgr = _mgr()
    assert mgr.apply_temperature_limit(_Coord(data={}), CEIL) == 2500
    assert mgr.apply_temperature_limit(_Coord(data=None), CEIL) == 2500


def test_non_numeric_temperature_passes_through():
    assert _cap("n/a") == 2500


# ----------------------------------------------------------------------
# Discharge sub-toggle
# ----------------------------------------------------------------------

def _dcap(temp, limit=CEIL, *, min_power=FLOOR_W, **kw):
    mgr = _mgr(**kw)
    coord = _Coord(data={"internal_temperature": temp}, min_power=min_power)
    return mgr.apply_discharge_limit(coord, limit)


def test_discharge_off_by_default():
    # Feature enabled but discharge sub-toggle off: discharge untouched.
    assert _dcap(45) == 2500


def test_discharge_on_applies_same_curve_and_floor():
    assert _dcap(45, apply_discharge=True) == 1750
    assert _dcap(50, apply_discharge=True, floor_pct=20) == FLOOR_W


def test_discharge_requires_feature_enabled():
    # Sub-toggle on but whole feature off: still a passthrough.
    assert _dcap(45, enabled=False, apply_discharge=True) == 2500


# ----------------------------------------------------------------------
# Status
# ----------------------------------------------------------------------

def test_get_status_reports_per_battery():
    c1 = _Coord("hot", data={"internal_temperature": 45})
    c2 = _Coord("cool", data={"internal_temperature": 30})
    status = _mgr(coords=[c1, c2]).get_status()
    assert status["hot"]["derating"] is True
    assert status["hot"]["derate_factor"] == 0.7
    assert status["cool"]["derating"] is False
    assert status["cool"]["derate_factor"] == 1.0


def _limiting(*, temp=45, is_charging=True, order=1750, delivered=None, active=True, **ctrl):
    """``limiting`` of a 2500 W battery; at 45 C its ceiling is 1750 W."""
    coord = _Coord(data={"internal_temperature": temp})
    coord.max_charge_power = coord.max_discharge_power = CEIL
    coord.commanded_charge_power = order if is_charging else 0
    coord.commanded_discharge_power = 0 if is_charging else order
    mgr = _mgr(coords=[coord], apply_discharge=ctrl.pop("apply_discharge", False))
    controller = mgr._controller
    if active:
        side = "charge" if is_charging else "discharge"
        getattr(controller, f"_active_{side}_batteries").append(coord)
    measured = order if delivered is None else delivered
    controller._coordinator_delivered_power = lambda _c: measured if is_charging else -measured
    if ctrl.pop("manual_slot", False):
        controller._manual_slot_owned.add(coord)
    vars(controller).update(ctrl)
    return mgr.get_status()["bat"]["limiting"]


def test_limiting_while_charging_at_the_lowered_ceiling():
    assert _limiting() is True


@pytest.mark.parametrize(
    "case",
    [
        {"order": 600},  # hot, but the surplus is smaller than the ceiling
        {"order": 0, "active": False},  # hot and idle
        {"temp": 30, "order": 2500},  # full power, not hot
        {"delivered": 300},  # near full: the battery itself takes less
        {"temp_charge_limit_enabled": False},
        {"manual_mode_enabled": True},  # the limit does not apply to manual orders
        {"manual_slot": True},
    ],
)
def test_not_limiting_when_temperature_cuts_nothing(case):
    assert _limiting(**case) is False


def test_limiting_on_discharge_only_when_opted_in():
    assert _limiting(is_charging=False) is False
    assert _limiting(is_charging=False, apply_discharge=True) is True


# ----------------------------------------------------------------------
# Integration: the real ChargeDischargeController._battery_power_limit hook
#
# Drives the actual production method (not the manager in isolation) with a
# duck-typed ``self``, so the wiring is exercised: charge goes taper -> temp
# derate -> slot ceiling; discharge goes temp derate -> slot ceiling. The
# real TemperatureChargeLimitManager reads its mirrors off this same ``self``.
# ----------------------------------------------------------------------

from custom_components.omnibattery import ChargeDischargeController  # noqa: E402


def _ctrl_self(*, enabled=True, apply_discharge=False, limit_c=40, band_c=10, floor_pct=40):
    ns = SimpleNamespace(
        temp_charge_limit_enabled=enabled,
        temp_limit_apply_discharge=apply_discharge,
        _temp_charge_limit_c=limit_c,
        _temp_charge_limit_band_c=band_c,
        _temp_charge_limit_floor_pct=floor_pct,
        # max-SOC taper is a no-op here (identity), so the temp derate is isolated.
        _max_soc_mgr=SimpleNamespace(apply_charge_taper=lambda coord, limit: limit),
        # slot ceiling: identity (no active slot override in the test).
        _apply_slot_power_ceiling=lambda coord, is_charging, limit: limit,
    )
    ns._temp_limit_mgr = TemperatureChargeLimitManager(hass=None, controller=ns)
    return ns


def _limit(self_ns, coord, is_charging):
    return ChargeDischargeController._battery_power_limit(self_ns, coord, is_charging)


def test_hook_charge_derates_when_hot():
    coord = _Coord(data={"internal_temperature": 45})
    coord.max_charge_power = 2500
    assert _limit(_ctrl_self(), coord, True) == 1750  # 2500 * 0.7


def test_hook_charge_untouched_when_cool():
    coord = _Coord(data={"internal_temperature": 30})
    coord.max_charge_power = 2500
    assert _limit(_ctrl_self(), coord, True) == 2500


def test_hook_charge_no_data_passes_ceiling():
    coord = _Coord(data=None)
    coord.max_charge_power = 2500
    assert _limit(_ctrl_self(), coord, True) == 2500


def test_hook_discharge_off_by_default():
    coord = _Coord(data={"internal_temperature": 45})
    coord.max_discharge_power = 2500
    assert _limit(_ctrl_self(), coord, False) == 2500


def test_hook_discharge_derates_when_opted_in():
    coord = _Coord(data={"internal_temperature": 45})
    coord.max_discharge_power = 2500
    assert _limit(_ctrl_self(apply_discharge=True), coord, False) == 1750
