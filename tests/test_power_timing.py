"""Start, reversal and setpoint times measured from normal operation (diagnostics only)."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.omnibattery import ChargeDischargeController, diagnostics
from custom_components.omnibattery.tracking import power_timing
from custom_components.omnibattery.tracking.power_timing import PowerTiming
from tests.test_set_battery_power_skip import _controller, _Coord, _ok


class _Store:
    def __init__(self, saved=None) -> None:
        self.saved = saved
        self.delayed = []

    async def async_load(self):
        return self.saved

    async def async_save(self, data) -> None:
        self.saved = data

    def async_delay_save(self, data_func, delay) -> None:
        self.delayed.append(data_func)


class _House:
    """One battery read every 2 s; ``run`` holds an order while it delivers a power."""

    def __init__(self, monkeypatch, store=None) -> None:
        self.t = 1000.0
        self.store = store or _Store()
        monkeypatch.setattr(power_timing, "monotonic", lambda: self.t)
        monkeypatch.setattr(power_timing, "Store", lambda *a, **k: self.store)
        self.timing = PowerTiming(None, "entry")
        self.battery = SimpleNamespace(
            device_key="b1", is_available=True, _last_update_times={}
        )
        self.delivered = 0.0

    def run(self, order, delivered, seconds, step=2.0) -> None:
        for _ in range(int(seconds / step)):
            self.timing.order(self.battery, order, self.delivered)
            self.t += step
            self.read(delivered)

    def read(self, delivered) -> None:
        self.delivered = delivered
        self.battery._last_update_times[("battery_power",)] = self.t
        self.timing.sample(self.battery, delivered)

    def of(self, way, kind):
        return self.timing.diagnostics("b1")[way][kind]


@pytest.fixture
def house(monkeypatch):
    return _House(monkeypatch)


@pytest.mark.parametrize("sign, way", [(1, "charge"), (-1, "discharge")])
def test_start_with_the_time_it_was_stopped(house, sign, way):
    house.run(sign * 500, sign * 500, 10)
    house.run(0, 0, 120)
    house.run(sign * 500, 0, 14)
    house.run(sign * 600, sign * 600, 2)

    start = house.of(way, "start")
    assert (start["measures"], start["median_s"], start["max_s"]) == (1, 16.0, 16.0)
    assert start["read_interval_s"] == 2.0
    assert start["few_data"] is True
    assert list(start["by_time_stopped"]) == ["1_to_30_min"]
    other = "discharge" if way == "charge" else "charge"
    assert house.of(other, "start")["measures"] == 0
    assert house.of(way, "reversal")["measures"] == 0


def test_a_small_order_starts_at_half_of_it(house):
    house.run(0, 0, 4)
    house.run(60, 20, 4)
    assert house.of("charge", "start")["measures"] == 0
    house.run(60, 31, 2)
    assert house.of("charge", "start")["measures"] == 1


def test_reversal_is_kept_apart(house):
    house.run(-800, -800, 10)
    house.run(700, -800, 4)
    house.run(700, 0, 6)
    house.run(700, 700, 2)
    assert house.of("charge", "reversal")["median_s"] == 12.0
    assert house.of("charge", "start")["measures"] == 0


def test_an_order_given_back_before_the_battery_stopped_is_not_a_start(house):
    house.run(800, 800, 10)
    house.run(0, 800, 2)
    house.run(800, 800, 10)
    assert house.of("charge", "start")["measures"] == 0


def test_setpoint_change(house):
    house.run(1000, 1000, 10)
    house.run(1100, 1000, 10)  # too small to time
    house.run(1100, 1100, 4)
    house.run(2000, 1300, 4)
    house.run(2050, 1850, 2)  # the order may drift within 10 %
    block = house.of("charge", "setpoint")
    assert (block["measures"], block["median_s"]) == (1, 6.0)
    assert house.of("charge", "start")["measures"] == 0


def test_setpoint_change_is_dropped_when_the_order_moves_on(house):
    house.run(1000, 1000, 10)
    house.run(2000, 1300, 2)
    house.run(1850, 1300, 2)  # still counts
    house.run(1700, 1700, 10)  # more than 10 % away, and not a 200 W step
    assert house.of("charge", "setpoint")["measures"] == 0


def test_an_order_withdrawn_before_the_start_counts_nowhere(house):
    house.run(0, 0, 4)
    house.run(500, 0, 10)
    house.run(0, 0, 4)
    house.run(0, 500, 4)
    start = house.of("charge", "start")
    assert (start["measures"], start["not_done_in_60_s"]) == (0, 0)


def test_a_battery_that_never_starts_is_counted_apart(house):
    house.run(0, 0, 4)
    house.run(500, 0, 100)
    start = house.of("charge", "start")
    assert (start["measures"], start["not_done_in_60_s"]) == (0, 1)


@pytest.mark.parametrize("lost", ["gap", "unavailable", "no_power"])
def test_readings_lost_during_the_wait_drop_it(house, lost):
    house.run(0, 0, 4)
    house.run(500, 0, 4)
    if lost == "gap":
        house.t += 31
    else:
        house.battery.is_available = lost != "unavailable"
        house.read(None if lost == "no_power" else 0)
        house.battery.is_available = True
    house.run(500, 500, 10)
    start = house.of("charge", "start")
    assert (start["measures"], start["not_done_in_60_s"]) == (0, 0)


def test_a_tick_without_a_new_power_reading_is_not_a_reading(house):
    house.run(0, 0, 4)
    house.timing.order(house.battery, 500, 0)
    for _ in range(3):
        house.t += 1
        house.timing.sample(house.battery, 0)
    house.t += 1
    house.read(500)
    start = house.of("charge", "start")
    assert (start["median_s"], start["read_interval_s"]) == (4.0, 4.0)


def test_the_first_order_after_a_restart_is_not_timed(house):
    house.run(500, 500, 10)
    assert house.of("charge", "start")["measures"] == 0


async def test_measures_survive_a_reload_and_only_the_last_50_stay(monkeypatch):
    house = _House(monkeypatch)
    for _ in range(55):
        house.run(0, 0, 4)
        house.run(500, 500, 4)
    assert house.of("charge", "start")["measures"] == 50
    assert house.of("charge", "start")["few_data"] is False
    assert len(house.store.delayed) == 1  # one pending write, not one per measure
    await house.timing.async_save()

    again = _House(monkeypatch, house.store)
    await again.timing.async_load()
    assert again.timing.diagnostics("b1") == house.timing.diagnostics("b1")


def _timed_controller(timing):
    ctrl = _controller()
    ctrl._power_timing = timing
    ctrl.manual_mode_enabled = False
    ctrl._non_responsive.batteries = {}
    ctrl._coordinator_delivered_power = ChargeDischargeController._coordinator_delivered_power
    ctrl._is_battery_manual_owned = ChargeDischargeController._is_battery_manual_owned
    ctrl._is_power_untimed = lambda c: ChargeDischargeController._is_power_untimed(ctrl, c)
    return ctrl


def _charging_battery():
    battery = _Coord({"force_mode": 1, "set_charge_power": 500, "set_discharge_power": 0,
                      "battery_power": 500})
    battery.apply_power.return_value = _ok(500)
    return battery


async def test_an_order_is_seen_even_when_the_write_is_skipped():
    timing = MagicMock()
    ctrl, battery = _timed_controller(timing), _charging_battery()
    assert await ChargeDischargeController._set_battery_power(ctrl, battery, 500, 0)
    battery.apply_power.assert_not_awaited()
    timing.order.assert_called_once_with(battery, 500, 500.0)


async def test_a_failing_measurement_never_stops_or_changes_an_order():
    timing = MagicMock()
    timing.order.side_effect = timing.sample.side_effect = RuntimeError("boom")
    ctrl, battery = _timed_controller(timing), _charging_battery()
    assert await ChargeDischargeController._set_battery_power(ctrl, battery, 800, 0)
    timing.order.assert_called_once()
    battery.apply_power.assert_awaited_once()
    assert battery.apply_power.await_args.args == (800,)
    ChargeDischargeController._sample_power_timing(ctrl, battery)
    timing.sample.assert_called_once()


@pytest.mark.parametrize("case", ["global_manual", "battery_manual", "excluded", "rs485_off"])
def test_a_battery_outside_automatic_control_is_not_timed(case):
    timing = MagicMock()
    ctrl, battery = _timed_controller(timing), _charging_battery()
    ChargeDischargeController._sample_power_timing(ctrl, battery)
    timing.sample.assert_called_once()
    if case == "global_manual":
        ctrl.manual_mode_enabled = True
    elif case == "battery_manual":
        battery.battery_manual_mode_enabled = True
    elif case == "excluded":
        ctrl._non_responsive.batteries[battery] = {
            "excluded_at": datetime.now(timezone.utc)
        }
    else:
        battery.rs485_user_disabled = True
    ChargeDischargeController._sample_power_timing(ctrl, battery)
    ChargeDischargeController._time_power_order(ctrl, battery, 500, "automatic")
    timing.sample.assert_called_once()
    timing.order.assert_not_called()
    assert timing.forget.call_count == 2


def test_diagnostics_block(house):
    house.run(0, 0, 4)
    house.run(500, 500, 4)
    battery = house.battery
    battery.capabilities = SimpleNamespace(
        supports_power_setpoint=True, actuator_latency_s=3.0,
        readback_latency_s=None, engage_grace_s=None,
    )
    controller = SimpleNamespace(_power_timing=house.timing)
    block = diagnostics._power_timing_info(controller, battery)
    assert block["declared"] == {
        "actuator_latency_s": 3.0, "readback_latency_s": None, "engage_grace_s": None,
    }
    assert set(block["charge"]) == {"start", "reversal", "setpoint"}
    assert block["charge"]["start"] == {
        "measures": 1, "few_data": True, "median_s": 2.0, "max_s": 2.0,
        "read_interval_s": 2.0, "not_done_in_60_s": 0,
        "by_time_stopped": {},
    }
    battery.capabilities.supports_power_setpoint = False
    assert diagnostics._power_timing_info(controller, battery) == {}
    assert diagnostics._power_timing_info(SimpleNamespace(), battery) == {}
