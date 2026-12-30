"""#990: fast-changing attributes stay out of the Recorder."""
from __future__ import annotations

import pytest

from custom_components.omnibattery.binary_sensor import (
    CurtailmentStatusSensor,
    TemperatureChargeLimitStatusSensor,
)
from custom_components.omnibattery.select import ChargePrioritySelect
from custom_components.omnibattery.sensor import (
    ActiveBatteriesSensor,
    ChargeDelaySensor,
    ConsumptionProfileCaptureSensor,
    ConsumptionProfileSensor,
    ExcludedDeviceStatusSensor,
    IntegrationStatusSensor,
    MarstekVenusSensor,
    ThreePhaseProtectionSensor,
)
from custom_components.omnibattery.sensors.aggregate_sensors import (
    MarstekVenusAggregateSensor,
    PdControlQualitySensor,
)
from custom_components.omnibattery.sensors.balance_sensors import CellDeltaSensor
from custom_components.omnibattery.sensors.calculated_sensors import (
    CumulativeDailyEnergySensor,
    MarstekVenusEfficiencySensor,
)
from custom_components.omnibattery.sensors.hourly_balance_sensors import NetBalanceSensor
from custom_components.omnibattery.sensors.savings_sensors import SavingsSensor
from custom_components.omnibattery.switch import PrimaryFeedforwardSwitch

# The Recorder keeps these even under MATCH_ALL; naming one would drop it.
_KEPT_BY_RECORDER = {"device_class", "state_class", "unit_of_measurement", "friendly_name"}


@pytest.mark.parametrize(
    ("cls", "expected"),
    [
        (IntegrationStatusSensor, {"*", "previous_power_w", "hourly_balance_net_kwh"}),
        (ThreePhaseProtectionSensor, {"*", "phases"}),
        (ConsumptionProfileSensor, {"*", "interval_profile_kwh"}),
        (ConsumptionProfileCaptureSensor, {"*", "interval_capture_kwh"}),
        (MarstekVenusAggregateSensor, {"raw_balance_w"}),
        (PdControlQualitySensor, {"rms_error_w", "metric_age_s"}),
        (CellDeltaSensor, {"history", "packs_mV"}),
        (NetBalanceSensor, {"*", "imp_wh", "exp_wh", "remaining_min"}),
        (ActiveBatteriesSensor, {"*"}),
        (CurtailmentStatusSensor, {"evaluation_time", "risk_slots"}),
        (TemperatureChargeLimitStatusSensor, {"batteries"}),
        (SavingsSensor, {"home_cover", "solar_self", "in_battery"}),
        (ChargePrioritySelect, {"order"}),
        (PrimaryFeedforwardSwitch, {"feedforward_w"}),
        # #1144
        (MarstekVenusEfficiencySensor, {"charge_ac_kwh", "discharge_dc_kwh", "stored_kwh"}),
        (CumulativeDailyEnergySensor, {"backup_charging_energy", "backup_discharging_energy"}),
        (MarstekVenusSensor, {"hardware_charging_energy", "backup_discharging_energy"}),
        (ExcludedDeviceStatusSensor, {"power_w", "adjustment_w"}),
        (ChargeDelaySensor, {"remaining_consumption_kwh", "net_solar_kwh"}),
    ],
)
def test_fast_changing_attributes_are_not_recorded(cls, expected):
    unrecorded = cls._unrecorded_attributes

    assert expected <= unrecorded
    assert not unrecorded & _KEPT_BY_RECORDER


def test_daily_reset_date_is_still_recorded():
    assert "reset_date" not in MarstekVenusAggregateSensor._unrecorded_attributes


def test_total_sensors_keep_last_reset_for_statistics():
    # A total sensor's statistics read last_reset from the recorded states.
    assert "*" not in SavingsSensor._unrecorded_attributes
    assert "last_reset" not in SavingsSensor._unrecorded_attributes
