"""Lower bound of the fleet-wide SOC levels: highest configured battery minimum + 5.

Guaranteed Minimum SOC, the peak-shaving threshold and the charge-delay
setpoint started at 20, 20 and 12 % whatever minimum SOC the batteries had.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.omnibattery.const import (
    CONF_CAPACITY_PROTECTION_SOC_THRESHOLD,
    CONF_DELAY_SOC_SETPOINT,
    CONF_PREDICTIVE_MIN_SOC_FLOOR,
    CONF_PREDISCHARGE_RESERVE_SOC,
    CONFIG_NUMBER_DEFINITIONS,
    DOMAIN,
    DYNAMIC_BOUNDS_FLEET_MIN_SOC,
)
from custom_components.omnibattery.number import ConfigNumberEntity

FLEET_KEYS = (
    CONF_PREDICTIVE_MIN_SOC_FLOOR,
    CONF_CAPACITY_PROTECTION_SOC_THRESHOLD,
    CONF_DELAY_SOC_SETPOINT,
)


def _battery(min_soc, *, reserve=None, commanded=True):
    return SimpleNamespace(
        min_soc=min_soc,
        data={} if reserve is None else {"hardware_reserve_soc": reserve},
        capabilities=SimpleNamespace(supports_power_setpoint=commanded),
    )


def _entity(key, *batteries, data=None, controller=True):
    entry = SimpleNamespace(entry_id="entry", data=data or {})
    held = {"controller": SimpleNamespace(coordinators=list(batteries))} if controller else {}
    hass = SimpleNamespace(data={DOMAIN: {"entry": held}})
    definition = next(d for d in CONFIG_NUMBER_DEFINITIONS if d["key"] == key)
    return ConfigNumberEntity(hass, entry, definition)


def test_the_three_levels_follow_the_fleet_minimum_in_1_pct_steps():
    for key in FLEET_KEYS:
        definition = next(d for d in CONFIG_NUMBER_DEFINITIONS if d["key"] == key)
        assert definition["dynamic_bounds"] == DYNAMIC_BOUNDS_FLEET_MIN_SOC
        assert definition["step"] == 1
    assert not any(
        d.get("dynamic_bounds") == DYNAMIC_BOUNDS_FLEET_MIN_SOC
        for d in CONFIG_NUMBER_DEFINITIONS
        if d["key"] not in FLEET_KEYS
    )
    # "Equal to the minimum" means no reserve there: no margin.
    assert CONF_PREDISCHARGE_RESERVE_SOC not in FLEET_KEYS


@pytest.mark.parametrize("key", FLEET_KEYS)
def test_lower_bound_is_the_highest_configured_minimum_plus_5(key):
    assert _entity(key, _battery(5), _battery(12)).native_min_value == 17
    assert _entity(key, _battery(15), _battery(15)).native_min_value == 20
    assert _entity(key, _battery(30)).native_min_value == 35


def test_a_hardware_reserve_above_the_minimum_counts():
    entity = _entity(CONF_PREDICTIVE_MIN_SOC_FLOOR, _battery(10, reserve=25), _battery(12))
    assert entity.native_min_value == 30


def test_a_battery_that_takes_no_setpoint_does_not_count():
    entity = _entity(CONF_PREDICTIVE_MIN_SOC_FLOOR, _battery(12), _battery(40, commanded=False))
    assert entity.native_min_value == 17


@pytest.mark.parametrize("key", FLEET_KEYS)
def test_without_batteries_the_authored_minimum_stays(key):
    authored = next(d for d in CONFIG_NUMBER_DEFINITIONS if d["key"] == key)["min"]
    assert _entity(key).native_min_value == authored
    assert _entity(key, controller=False).native_min_value == authored


def test_the_bound_stays_under_the_maximum():
    entity = _entity(CONF_PREDICTIVE_MIN_SOC_FLOOR, _battery(50, reserve=95))
    assert entity.native_min_value == entity.native_max_value - 1


def test_a_stored_value_under_the_bound_is_shown_as_stored():
    entity = _entity(
        CONF_DELAY_SOC_SETPOINT, _battery(12), data={CONF_DELAY_SOC_SETPOINT: 14}
    )
    assert entity.native_min_value == 17
    assert entity.native_value == 14


def test_the_levels_are_polled_so_a_minimum_changed_on_the_device_moves_the_bound():
    assert _entity(CONF_PREDICTIVE_MIN_SOC_FLOOR, _battery(12)).should_poll
