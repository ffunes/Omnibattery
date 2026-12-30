"""Regression coverage for calculated round-trip efficiency."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import State
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.omnibattery.drivers import AnkerModbusDriver
from custom_components.omnibattery.sensors.calculated_sensors import (
    MarstekVenusEfficiencySensor,
)
from custom_components.omnibattery.drivers.zendure import (
    ZENDURE_MODEL_4000MIX_PRO,
    ZENDURE_MODEL_SOLARFLOW_800_PLUS,
    ZendureLocalDriver,
)


def _lifetime_efficiency_sensor(
    charge_kwh: float,
    discharge_kwh: float,
    *,
    daily_charge_kwh: float | None = None,
    daily_discharge_kwh: float | None = None,
    backup_discharge_kwh: float | None = None,
):
    """Build the non-MPPT sensor path without a live HA coordinator."""
    sensor = object.__new__(MarstekVenusEfficiencySensor)
    sensor._integrate_mode = False
    data = {
        "total_charging_energy": charge_kwh,
        "total_discharging_energy": discharge_kwh,
    }
    if daily_charge_kwh is not None:
        data["total_daily_charging_energy"] = daily_charge_kwh
    if daily_discharge_kwh is not None:
        data["total_daily_discharging_energy"] = daily_discharge_kwh
    if backup_discharge_kwh is not None:
        data["backup_discharging_energy"] = backup_discharge_kwh
        data["effective_total_discharging_energy"] = (
            discharge_kwh + backup_discharge_kwh
        )
    sensor.coordinator = SimpleNamespace(
        data=data,
        capabilities=SimpleNamespace(has_daily_energy_counters=False),
    )
    sensor._dependency_keys = {
        "charge": "total_charging_energy",
        "discharge": "total_discharging_energy",
    }
    return sensor


def test_lifetime_counters_above_100_percent_read_unknown():
    """Independent counter baselines must not surface 300% efficiency, nor a
    made-up 100% (#613): an impossible ratio is unknown."""
    sensor = _lifetime_efficiency_sensor(charge_kwh=10.0, discharge_kwh=30.0)

    assert sensor.native_value is None


def test_lifetime_counter_efficiency_preserves_valid_ratio():
    sensor = _lifetime_efficiency_sensor(charge_kwh=10.0, discharge_kwh=9.2)

    assert sensor.native_value == pytest.approx(92.0)


def test_daily_counters_do_not_override_lifetime_efficiency():
    """Efficiency consistently uses lifetime totals even when daily data exists."""
    sensor = _lifetime_efficiency_sensor(
        charge_kwh=10.0,
        discharge_kwh=9.2,
        daily_charge_kwh=3.9,
        daily_discharge_kwh=3.7,
    )

    assert sensor.native_value == pytest.approx(92.0)


def test_backup_discharge_is_included_in_lifetime_efficiency():
    sensor = _lifetime_efficiency_sensor(
        charge_kwh=10.0,
        discharge_kwh=8.4,
        backup_discharge_kwh=0.8,
    )

    assert sensor.native_value == pytest.approx(92.0)


def test_dual_plane_sampling_falls_back_to_the_measured_ac_port():
    """Issue #467: a PV driver without an ``ac_power`` register still measures
    its own AC port, so the dual-plane legs must sample from that instead of
    leaving efficiency unknown forever."""
    sensor = object.__new__(MarstekVenusEfficiencySensor)
    sensor._integrate_mode = True
    sensor._mppt_keys = ["mppt1_power", "mppt2_power", "mppt3_power", "mppt4_power"]
    sensor._charge_ac_kwh = sensor._charge_dc_kwh = 0.0
    sensor._discharge_ac_kwh = sensor._discharge_dc_kwh = 0.0
    sensor.coordinator = SimpleNamespace(
        data={
            "battery_power": -500.0,      # discharging the cells
            "ac_delivered_power": -450.0,  # battery_power convention: delivering
            "solar_power": 0.0,
        },
        capabilities=SimpleNamespace(has_mppt_pv=False),
    )

    sensor._last_mono = None
    sensor._accumulate()          # seeds the timer
    sensor._last_mono -= 360.0    # pretend six minutes passed
    sensor._accumulate()

    assert sensor._discharge_dc_kwh == pytest.approx(0.05, abs=1e-3)
    assert sensor._discharge_ac_kwh == pytest.approx(0.045, abs=1e-3)
    for _ in range(23):           # past the energy a leg needs (#1020)
        sensor._last_mono -= 360.0
        sensor._accumulate()
    assert sensor.native_value == pytest.approx(81.0, abs=0.5)


@pytest.mark.parametrize("charge_ac_kwh, charge_dc_kwh", [
    (0.0000328, 0.0003),  # #1020: the reported bucket, 914 % shown as 100 %
    (0.6, 0.5),           # possible ratio, too little energy
    (1.9, 2.0),           # enough energy, more out than in
])
def test_untrustworthy_charge_leg_gives_way_to_the_discharge_leg(
    charge_ac_kwh, charge_dc_kwh
):
    """#1020: a charge leg is not used until it has enough energy and a ratio
    of at most 100 %; the discharge leg stands in for it meanwhile."""
    sensor = object.__new__(MarstekVenusEfficiencySensor)
    sensor._integrate_mode = True
    sensor._charge_ac_kwh, sensor._charge_dc_kwh = charge_ac_kwh, charge_dc_kwh
    sensor._discharge_ac_kwh, sensor._discharge_dc_kwh = 2.8457, 3.2331

    attributes = sensor.extra_state_attributes
    assert attributes["charge_efficiency"] is None
    assert attributes["discharge_efficiency"] == pytest.approx(88.02)
    assert sensor.native_value == pytest.approx((2.8457 / 3.2331) ** 2 * 100, abs=0.01)


def test_dc_power_key_is_the_dc_plane_when_published():
    """#625: Hoymiles battery_power is AC-side; the DC plane comes from
    battery_dc_power (V x I) so the loss between the planes is measured."""
    sensor = object.__new__(MarstekVenusEfficiencySensor)
    sensor._integrate_mode = True
    sensor._charge_ac_kwh = sensor._charge_dc_kwh = 0.0
    sensor._discharge_ac_kwh = sensor._discharge_dc_kwh = 0.0
    sensor.coordinator = SimpleNamespace(
        data={
            "battery_power": -450.0,       # AC-side on Hoymiles
            "battery_dc_power": -500.0,    # V x I
            "ac_delivered_power": -450.0,
            "solar_power": 0.0,
        },
        capabilities=SimpleNamespace(has_mppt_pv=False),
    )
    sensor._last_mono = None
    sensor._accumulate()
    sensor._last_mono -= 360.0
    sensor._accumulate()

    assert sensor._discharge_dc_kwh == pytest.approx(0.05, abs=1e-3)
    assert sensor._discharge_ac_kwh == pytest.approx(0.045, abs=1e-3)


@pytest.mark.parametrize("model", [
    ZENDURE_MODEL_SOLARFLOW_800_PLUS,
    ZENDURE_MODEL_4000MIX_PRO,
])
def test_zendure_pv_keeps_lifetime_counter_efficiency(model):
    """#556: Zendure reports identical AC and cell power, so integrating the two
    planes reads 100%; its PV capability must not switch efficiency off the
    cumulative counters."""
    coordinator = SimpleNamespace(
        name="Zendure",
        device_key="zendure_1",
        capabilities=ZendureLocalDriver("192.168.1.100", model=model).capabilities,
    )
    sensor = MarstekVenusEfficiencySensor(coordinator, {
        "key": "round_trip_efficiency_total",
        "dependency_keys": {
            "charge": "total_charging_energy",
            "discharge": "total_discharging_energy",
        },
    })

    assert sensor._integrate_mode is False


class _AnkerCoordinator(SimpleNamespace):
    """Capabilities stay live, as on the real coordinator (the SKU can change)."""

    @property
    def capabilities(self):
        return self.driver.capabilities


def _anker_sensor(product_code, **data):
    driver = AnkerModbusDriver("1.2.3.4", 502, 1, client=AsyncMock())
    driver._set_product_code(product_code)
    coordinator = _AnkerCoordinator(
        name="Anker", device_key="anker_1", driver=driver, data=dict(data)
    )
    sensor = MarstekVenusEfficiencySensor(coordinator, {
        "key": "round_trip_efficiency_total",
        "dependency_keys": {
            "charge": "total_charging_energy",
            "discharge": "total_discharging_energy",
        },
    })
    sensor._accumulate()  # seeds the baselines
    return sensor


def _run(sensor, seconds, **data):
    """Feed one reading held for ``seconds``, in 300 s samples (under the gap limit)."""
    sensor.coordinator.data.update(data)
    for _ in range(int(seconds // 300)):
        sensor._last_mono -= 300.0
        sensor._accumulate()


def test_anker_without_pv_measures_the_round_trip_at_the_ac_port():
    """#706: on a Max AC every kWh in and out crosses the port (AC Power);
    the SOC change settles the endpoints."""
    sensor = _anker_sensor(
        "DMWH", ac_power=0, battery_soc=20, battery_total_energy=5.0
    )
    assert sensor._integrate_mode is False

    _run(sensor, 1800, ac_power=-5000)       # half the charge
    assert sensor.native_value is None       # under one battery's worth
    _run(sensor, 1800, battery_soc=100)      # SOC 20 -> 100: 4 kWh kept
    assert sensor._charge_ac_kwh == pytest.approx(5.0)
    assert sensor.native_value == pytest.approx(80.0)

    _run(sensor, 3600, ac_power=-10)         # small draw: no floor without PV
    _run(sensor, 3600, ac_power=3600, battery_soc=20)

    assert sensor._charge_ac_kwh == pytest.approx(5.01)
    assert sensor._discharge_ac_kwh == pytest.approx(3.6)
    assert sensor._stored_kwh == pytest.approx(0.0)
    assert sensor.native_value == pytest.approx(3.6 / 5.01 * 100, abs=0.01)
    assert sensor.extra_state_attributes["method"] == "ac_port_v2"


def test_the_recorder_stores_no_new_attributes_on_each_poll():
    """#1144: the kWh buckets move on every poll, so each state stored its own
    attributes row (211 MB in two weeks)."""
    from homeassistant.components.recorder.db_schema import StateAttributes

    sensor = _anker_sensor(
        "DMWH", ac_power=-5000, battery_soc=20, battery_total_energy=5.0
    )

    def poll():
        _run(sensor, 300)
        live = sensor.extra_state_attributes
        state = State("sensor.anker_round_trip_efficiency_total", "80", live, state_info={
            "unrecorded_attributes": sensor._unrecorded_attributes
        })
        event = SimpleNamespace(data={"new_state": state})
        return live, StateAttributes.shared_attrs_bytes_from_event(event, None)

    live_1, recorded_1 = poll()
    live_2, recorded_2 = poll()

    assert live_1["charge_ac_kwh"] != live_2["charge_ac_kwh"]
    assert recorded_1 == recorded_2


def test_a_poll_of_a_few_wh_leaves_the_attributes_as_they_were():
    """#1144: every attribute change is a new state, one per poll at 0.0001 kWh."""
    sensor = _anker_sensor(
        "DMWH", ac_power=-1000, battery_soc=20, battery_total_energy=5.0
    )

    def poll():
        sensor._last_mono -= 1.5
        sensor._accumulate()
        return sensor.extra_state_attributes

    assert poll() == poll()
    assert sensor._charge_ac_kwh > 0  # the energy is still counted


def test_anker_without_pv_takes_the_direction_from_ac_power():
    """#1010: on a Max AC 10208 stays positive while charging, so every kWh was
    booked as discharge; without PV the port is AC Power (10008)."""
    sensor = _anker_sensor(
        "DMWH", ac_power=0, ac_port_power=0, battery_soc=20, battery_total_energy=5.0
    )

    _run(sensor, 3600, ac_power=-5000, ac_port_power=5000)  # grid charge
    _run(sensor, 3600, ac_power=4000, ac_port_power=4000)   # discharge

    assert sensor._charge_ac_kwh == pytest.approx(5.0)
    assert sensor._discharge_ac_kwh == pytest.approx(4.0)


def test_anker_without_pv_skips_a_gap_on_both_sides():
    sensor = _anker_sensor(
        "DMWH", ac_power=-5000, battery_soc=20, battery_total_energy=5.0
    )
    sensor.coordinator.data["battery_soc"] = 60
    sensor._last_mono -= 700.0  # HA stalled: neither the AC nor the SOC move is booked
    sensor._accumulate()

    assert sensor._charge_ac_kwh == 0.0
    assert sensor._stored_kwh == 0.0


def test_anker_above_100_percent_reads_unknown():
    """A wrong 10208 sign or a counter fault must not come back as 100 %."""
    sensor = _anker_sensor("DMWH", battery_total_energy=5.0)
    sensor._charge_ac_kwh, sensor._discharge_ac_kwh = 5.0, 6.0

    assert sensor.native_value is None


def test_anker_with_pv_compares_the_port_with_the_counters_while_pv_is_idle():
    """#706: a Solarbank 4 / Max charges its cells from the panels too, so each
    leg is 10208 against 10262/10264 with PV idle; the 2.0.0 mode compared
    10008 with itself and read 100 %."""
    sensor = _anker_sensor(
        "DN7M", ac_port_power=0, solar_power=0, battery_power=0, battery_soc=50,
        total_charging_energy=100.0, total_discharging_energy=200.0,
    )
    assert sensor._integrate_mode is False

    # Night discharge: 5 kWh out of the port, 6 kWh off the counter.
    for _ in range(12):
        data = sensor.coordinator.data
        _run(sensor, 300, ac_port_power=5000, battery_power=-5000,
             total_discharging_energy=data["total_discharging_energy"] + 0.5)
    assert sensor._discharge_dc_kwh == pytest.approx(6.0)
    assert sensor.native_value == pytest.approx((5 / 6) ** 2 * 100, abs=0.01)

    # Sun charging the cells, then the battery idle while the unit draws from
    # the grid, then port standby: none is booked, not even later.
    _run(sensor, 3600, solar_power=800, ac_port_power=500, battery_power=300,
         total_charging_energy=103.0)
    _run(sensor, 3600, solar_power=0, ac_port_power=-30, battery_power=0)
    _run(sensor, 600, ac_port_power=-15, battery_power=40, total_charging_energy=103.1)
    assert sensor._charge_dc_kwh == 0.0
    assert sensor._charge_ac_kwh == 0.0

    # Grid charge with PV idle: 6 kWh in, 5.4 kWh onto the counter.
    for _ in range(12):
        data = sensor.coordinator.data
        _run(sensor, 300, ac_port_power=-6000, battery_power=5400,
             total_charging_energy=data["total_charging_energy"] + 0.45)
    assert sensor._charge_dc_kwh == pytest.approx(5.4)
    assert sensor.native_value == pytest.approx(0.9 * (5 / 6) * 100, abs=0.01)


def test_anker_with_pv_ignores_a_garbled_counter_jump():
    sensor = _anker_sensor(
        "DN7M", ac_port_power=5000, solar_power=0, battery_power=-5000,
        total_charging_energy=100.0, total_discharging_energy=200.0,
    )
    _run(sensor, 300, total_discharging_energy=200.5)
    _run(sensor, 300, total_discharging_energy=900.0)

    assert sensor._discharge_dc_kwh == pytest.approx(0.5)


async def test_anker_does_not_restore_the_2_0_0_or_2_0_1b1_buckets(monkeypatch):
    """2.0.0 stored Anker buckets with AC equal to DC (~100 %), and 2.0.1b1 booked
    a Max AC's charge as discharge (#1010): start over."""
    monkeypatch.setattr(CoordinatorEntity, "async_added_to_hass", AsyncMock())
    buckets = {"charge_ac_kwh": 9.0, "charge_dc_kwh": 9.0,
               "discharge_ac_kwh": 8.0, "discharge_dc_kwh": 8.0}

    for attributes in (buckets, {**buckets, "method": "ac_port"}):
        sensor = _anker_sensor("DN7M")
        sensor.async_get_last_state = AsyncMock(
            return_value=State("sensor.x", "100", attributes)
        )
        await sensor.async_added_to_hass()
        assert sensor._charge_ac_kwh == 0.0

    sensor = _anker_sensor("DN7M")
    sensor.async_get_last_state = AsyncMock(return_value=State(
        "sensor.x", "80", {**buckets, "method": "ac_port_v2", "stored_kwh": 1.5}
    ))
    await sensor.async_added_to_hass()
    assert sensor._charge_ac_kwh == 9.0
    assert sensor._stored_kwh == 1.5
