"""Efficiency per power level measured from normal operation (diagnostics only)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery import diagnostics
from custom_components.omnibattery.drivers.marstek import MarstekModbusDriver
from custom_components.omnibattery.drivers.zendure import _pack_power_w
from custom_components.omnibattery.tracking import power_profile
from custom_components.omnibattery.tracking.power_profile import PowerProfile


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


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(power_profile, "monotonic", lambda: now.t)
    return now


def _profile(monkeypatch, store=None) -> PowerProfile:
    store = store or _Store()
    monkeypatch.setattr(power_profile, "Store", lambda *a, **k: store)
    return PowerProfile(None, "entry")


def _battery(**data):
    return SimpleNamespace(device_key="b1", is_available=True, data=data)


def _run(profile, clock, battery, seconds, step=2.0) -> None:
    for _ in range(int(seconds / step)):
        clock.t += step
        profile.sample(battery)


def test_discharge_and_charge_go_to_their_band(monkeypatch, clock):
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(ac_power=560, battery_power=-615), 700)
    _run(profile, clock, _battery(ac_power=-1051, battery_power=978), 100)
    result = profile.diagnostics("b1")

    [row] = result["discharge"]
    assert (row["from_w"], row["ac_w"], row["cells_w"], row["loss_w"]) == (500, 560, 615, 55)
    assert row["efficiency_pct"] == 91.1
    assert row["few_data"] is False
    [row] = result["charge"]
    assert (row["from_w"], row["loss_w"], row["efficiency_pct"]) == (1000, 73, 93.1)
    assert row["few_data"] is True


def test_idle_draw_is_kept_apart(monkeypatch, clock):
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(ac_power=0, battery_power=-9), 120)
    result = profile.diagnostics("b1")
    assert result["idle"]["cells_w"] == 9.0
    assert result["discharge"] == [] and result["charge"] == []


def test_ramps_and_dropouts_are_left_out(monkeypatch, clock):
    """The v3 reads 0 W for a moment every ~123 s; neither side of it counts."""
    profile = _profile(monkeypatch)
    level = _battery(ac_power=800, battery_power=-870)
    _run(profile, clock, level, 60)
    before = profile.diagnostics("b1")["discharge"][0]["minutes"]
    _run(profile, clock, _battery(ac_power=0, battery_power=-9), 4)
    _run(profile, clock, level, 10)
    result = profile.diagnostics("b1")
    assert result["discharge"][0]["minutes"] == before
    assert result["idle"] is None
    _run(profile, clock, level, 60)
    assert profile.diagnostics("b1")["discharge"][0]["minutes"] > before


@pytest.mark.parametrize("extra", [
    {"solar_power": 300},
    {"ac_offgrid_power": 55},
    {"battery_dc_power": None},  # incomplete pack list: never fall back to AC
    {"battery_power": 615},  # opposite directions
])
def test_samples_that_are_not_a_conversion_are_left_out(monkeypatch, clock, extra):
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(**{"ac_power": 560, "battery_power": -615, **extra}), 120)
    assert profile.diagnostics("b1")["discharge"] == []


def test_gap_or_lost_battery_adds_nothing(monkeypatch, clock):
    profile = _profile(monkeypatch)
    battery = _battery(ac_power=560, battery_power=-615)
    _run(profile, clock, battery, 60)
    before = profile.diagnostics("b1")
    clock.t += 3600
    profile.sample(battery)
    battery.is_available = False
    _run(profile, clock, battery, 60)
    assert profile.diagnostics("b1") == before


async def test_totals_survive_a_reload_without_doubling(monkeypatch, clock):
    store = _Store()
    profile = _profile(monkeypatch, store)
    _run(profile, clock, _battery(ac_power=560, battery_power=-615), 700)
    assert len(store.delayed) == 1  # one pending write, not one per sample
    await profile.async_save()

    again = _profile(monkeypatch, store)
    await again.async_load()
    assert again.diagnostics("b1") == profile.diagnostics("b1")


def test_zendure_cell_power_takes_its_sign_from_battery_power():
    packs = [{"power": 330}, {"power": 266}]
    assert _pack_power_w(packs, 2, -559) == -596
    assert _pack_power_w(packs, 2, 650) == 596
    assert _pack_power_w([{"power": 0}, {"power": 0}], 2, 0) == 0
    assert _pack_power_w(packs, 2, 0) is None  # direction unknown
    assert _pack_power_w(packs[:1], 2, -559) is None  # one pack missing
    assert _pack_power_w([{"power": 330}, {}], 2, -559) is None
    assert _pack_power_w([], None, -559) is None


def test_zendure_pack_discharging_into_the_other_is_subtracted():
    """Seen on a 2400 AC+ near full: 399 W from the grid, packs 101 and 461 W."""
    for raw in (-19, 65536 - 19):
        packs = [{"power": 101, "batcur": raw}, {"power": 461, "batcur": 88}]
        assert _pack_power_w(packs, 2, 399) == 360
        assert _pack_power_w(packs, 2, 0) == 360  # the currents give the direction
    packs = [{"power": 330, "batcur": -63}, {"power": 266, "batcur": 0}]
    assert _pack_power_w(packs, 2, -559) == -596


def test_uneven_packs_are_left_out(monkeypatch, clock):
    """One pack's meter error does not average out when it carries most of it."""
    level = {"ac_delivered_power": 1493, "battery_power": 1493, "battery_dc_power": 1501}
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(**level, pack1_power=336, pack2_power=1165), 60)
    assert profile.diagnostics("b1")["charge"] == []
    _run(profile, clock, _battery(**level, pack1_power=680, pack2_power=821), 60)
    assert profile.diagnostics("b1")["charge"] != []


def test_zendure_profile_uses_the_packs(monkeypatch, clock):
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(
        ac_delivered_power=-559, battery_power=-559, battery_dc_power=-596
    ), 60)
    assert profile.diagnostics("b1")["discharge"][0]["efficiency_pct"] == 93.8


@pytest.mark.parametrize("version, measured", [
    ("v2", True), ("v3", True), ("vA", False), ("vD", False),
])
def test_marstek_that_mirrors_the_ac_side_is_not_profiled(version, measured):
    driver = MarstekModbusDriver("192.0.2.1", 502, version, client=AsyncMock())
    assert driver.capabilities.dc_power_measured is measured


@pytest.mark.parametrize("cells_w, credible", [
    (-615, True),
    (-560, False),  # copies the AC side
    (-280, False),  # more out than in: one of two units
    (-1200, False),
])
def test_readings_that_cannot_be_true_are_marked(monkeypatch, clock, cells_w, credible):
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(ac_power=560, battery_power=cells_w), 60)
    assert profile.diagnostics("b1")["discharge"][0]["credible"] is credible


def test_diagnostics_block(monkeypatch, clock):
    profile = _profile(monkeypatch)
    battery = _battery(ac_power=560, battery_power=-615, ems_version=148)
    battery.capabilities = SimpleNamespace(dc_power_measured=True)
    battery.driver = SimpleNamespace(software_version=lambda data: None)
    battery.max_charge_power, battery.max_discharge_power = 2500, 800
    _run(profile, clock, battery, 60)
    controller = SimpleNamespace(_power_profile=profile)

    block = diagnostics._power_profile_info(controller, battery)
    assert block["firmware"] == 148
    assert block["max_discharge_power_w"] == 800
    assert block["discharge"][0]["from_w"] == 500

    battery.capabilities.dc_power_measured = False
    assert diagnostics._power_profile_info(controller, battery) == {}
    assert diagnostics._power_profile_info(SimpleNamespace(), battery) == {}
