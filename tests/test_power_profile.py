"""Efficiency per power level measured from normal operation (diagnostics only)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery import diagnostics
from custom_components.omnibattery.const import PACK_DC_POWER_KEYS
from custom_components.omnibattery.drivers.anker import AnkerModbusDriver
from custom_components.omnibattery.drivers.hoymiles import HoymilesMqttDriver
from custom_components.omnibattery.drivers.marstek import MarstekModbusDriver
from custom_components.omnibattery.drivers.zendure import _pack_power_w
from custom_components.omnibattery.tracking import power_profile
from custom_components.omnibattery.tracking.power_profile import PowerProfile, fixed_band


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
    {"battery_dc_power": None},  # incomplete pack list: never fall back to AC
    {"battery_power": 615},  # opposite directions
])
def test_samples_that_are_not_a_conversion_are_left_out(monkeypatch, clock, extra):
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(**{"ac_power": 560, "battery_power": -615, **extra}), 120)
    assert profile.diagnostics("b1")["discharge"] == []


@pytest.mark.parametrize("version, state, port, counted", [
    ("v3", 2, 82, True),  # grid up: the port takes its power from the grid
    ("v3", 4, 82, False),  # grid down: from the cells
    ("v3", 2, -300, False),  # island: it charges the cells
    ("v2", 2, 82, False),  # not known where it comes from
])
def test_a_backup_load_fed_by_the_grid_does_not_stop_the_measurement(
    monkeypatch, clock, version, state, port, counted
):
    """Venus 1, 2026-12-31: 870 W taken, 828 W into the cells, 82 W on the port."""
    profile = _profile(monkeypatch)
    battery = _battery(
        ac_power=-870, battery_power=828, ac_offgrid_power=port, inverter_state=state
    )
    battery.driver = MarstekModbusDriver("192.0.2.1", 502, version, client=AsyncMock())
    _run(profile, clock, battery, 120)
    rows = profile.diagnostics("b1")["charge"]
    assert [(row["from_w"], row["efficiency_pct"]) for row in rows] == (
        [(800, 95.2)] if counted else []
    )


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


@pytest.mark.parametrize("version", ["v2", "v3", "vEMax", "vA", "vD"])
def test_every_marstek_is_profiled(version):
    driver = MarstekModbusDriver("192.0.2.1", 502, version, client=AsyncMock())
    assert driver.capabilities.dc_power_measured is True


@pytest.mark.parametrize("product_code, measured", [
    ("DN7M", True),    # with solar panels: the pack and the port are metered apart
    ("DMWH", False),   # Max AC: battery_power is the port
])
def test_only_anker_with_panels_is_profiled(product_code, measured):
    driver = AnkerModbusDriver("192.0.2.1", 502)
    driver._set_product_code(product_code)
    assert driver.capabilities.dc_power_measured is measured


def test_anker_uses_its_port_and_not_the_copy(monkeypatch, clock):
    # ac_power is battery_power with the sign changed there.
    data = {"ac_power": 600, "battery_power": -600, "ac_port_power": 560}
    profile = _profile(monkeypatch)
    _run(profile, clock, _battery(**data), 60)
    assert profile.diagnostics("b1")["discharge"][0]["efficiency_pct"] == 93.3


async def test_venus_ad_pack_power_from_voltage_and_current():
    reads = {
        34000: (5200 << 16) | (0x10000 - 118),  # 52.00 V, -11.8 A: discharging
        34100: 5210 << 16,                      # idle, but it is there
        34200: 0,                               # no pack
    }

    async def _read(register, data_type="uint16", count=None, sensor_key=None):
        return reads.get(register)

    client = AsyncMock()
    client.async_read_register = AsyncMock(side_effect=_read)
    driver = MarstekModbusDriver("192.0.2.1", 502, "vD", client=client)
    for _ in range(3):  # the slots that do not answer are written off
        snapshot = await driver.read_telemetry(list(PACK_DC_POWER_KEYS))

    assert snapshot["dc_power_pack_1"] == -613.6
    assert snapshot["dc_power_pack_2"] == 0
    assert snapshot["dc_power_pack_3"] is None
    polled = {key for group in driver.read_groups for key in group.keys}
    assert polled & set(PACK_DC_POWER_KEYS) == {"dc_power_pack_1", "dc_power_pack_2"}
    assert "battery_soc_pack_3" in polled  # its own probe decides that one


def test_venus_ad_cells_are_the_sum_of_the_packs(monkeypatch, clock):
    data = {
        "ac_power": 560, "battery_power": -560,  # the copy
        "dc_power_pack_1": -613.6, "dc_power_pack_2": 0.0, "dc_power_pack_3": None,
    }
    profile = _profile(monkeypatch)
    battery = _battery(**data)
    _run(profile, clock, battery, 34)
    assert profile.diagnostics("b1")["discharge"] == []  # packs are read every 30 s
    _run(profile, clock, battery, 60)
    [row] = profile.diagnostics("b1")["discharge"]
    assert (row["cells_w"], row["efficiency_pct"]) == (614, 91.3)

    # The packs did not answer: the copy is not used instead.
    empty = _profile(monkeypatch)
    _run(empty, clock, _battery(ac_power=560, battery_power=-560, dc_power_pack_1=None), 90)
    assert empty.diagnostics("b1")["discharge"] == []

    # Its solar panels come in through the MPPT inputs.
    sunny = _profile(monkeypatch)
    _run(sunny, clock, _battery(**data, mppt2_power=300), 90)
    assert sunny.diagnostics("b1")["discharge"] == []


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


# Efficiency curves: (band, mean AC W, efficiency %), rounded from two real units.
VENUS = [(500, 540, 91), (600, 700, 92.5), (1000, 1120, 94), (1500, 1550, 94), (1750, 1895, 94)]
ZENDURE = [
    (600, 695, 89.9), (800, 909, 94.5), (1000, 1095, 96.0), (1200, 1371, 96.4),
    (1500, 1610, 95.7), (1750, 1848, 95.7), (2000, 2128, 94.9), (2300, 2384, 94.1),
]
DISCHARGE = [(500, 550, 90), (1000, 1100, 93), (1500, 1600, 93)]


def _totals(way, rows, minutes=30):
    """The stored totals of these bands."""
    totals = {}
    for band, watts, pct in rows:
        ac = watts * minutes * 60 / 3_600_000
        cells = ac * pct / 100 if way == "charge" else ac * 100 / pct
        totals[str(band)] = [minutes * 60, ac, cells]
    return totals


def _measured(monkeypatch, charge=VENUS, discharge=DISCHARGE, *, limit=2500, returned=860):
    """A profile with these curves, and its battery with an 86 % lifetime round trip."""
    profile = _profile(monkeypatch)
    profile._data["b1"] = {
        "charge": _totals("charge", charge),
        "discharge": _totals("discharge", discharge),
    }
    battery = _battery(
        total_charging_energy=1000, total_discharging_energy=returned, battery_total_energy=5,
        battery_soc=50,
    )
    battery.capabilities = SimpleNamespace(dc_power_measured=True)
    battery.max_charge_power = battery.max_discharge_power = limit
    return profile, battery


@pytest.mark.parametrize("curve, band", [
    # Half way from 92.5 % to 94 % is 93.25 %: one point under the best is just before.
    (VENUS, (840, 2500)),
    (ZENDURE, (1021, 1953)),  # it falls again at high power
    ([(1000, 1050, 94), (1200, 1300, 94), (1500, 1600, 94)], (1050, 2500)),  # nothing below
])
def test_band_is_where_the_curve_loses_at_most_one_point(monkeypatch, curve, band):
    profile, battery = _measured(monkeypatch, curve)
    assert profile.unusable_reason(battery, True) is None
    assert profile.efficient_band(battery, True) == pytest.approx(band, abs=1)


def test_band_stays_under_a_limit_lowered_by_the_user(monkeypatch):
    """The best is then what it can still reach: 92.9 % at 800 W."""
    profile, battery = _measured(monkeypatch, limit=800)
    start, end = profile.efficient_band(battery, True)
    assert 540 < start < 700
    assert end == 800


@pytest.mark.parametrize("limit, is_charging, start", [
    (2500, True, 875), (2500, False, 750), (800, True, 400), (800, False, 400),
])
def test_fixed_band_without_a_curve(monkeypatch, limit, is_charging, start):
    profile, battery = _measured(monkeypatch, [], [], limit=limit)
    assert fixed_band(limit, is_charging) == (start, limit)
    assert profile.unusable_reason(battery, is_charging) == "few_bands"
    assert profile.efficient_band(battery, is_charging) == (start, limit)
    assert profile.efficiency_at(battery, is_charging, 1000) is None


def test_band_with_few_minutes_is_ignored(monkeypatch):
    profile, battery = _measured(monkeypatch)
    before = profile.efficient_band(battery, True)
    # Would be the best one, and is not even credible.
    profile._data["b1"]["charge"] |= _totals("charge", [(2000, 2100, 99.5)], minutes=9)
    assert profile.unusable_reason(battery, True) is None
    assert profile.efficient_band(battery, True) == before


@pytest.mark.parametrize("curve", [
    VENUS[-2:],  # two bands
    [(300, 350, 88), (400, 450, 90), (500, 550, 91), (600, 700, 92.5)],  # up to 700 W of 2500
])
def test_too_few_bands_to_find_the_best(monkeypatch, curve):
    profile, battery = _measured(monkeypatch, curve)
    assert profile.unusable_reason(battery, True) == "few_bands"
    assert profile.efficient_band(battery, True) == (875, 2500)
    assert profile.unusable_reason(battery, False) is None  # the other way has its own


@pytest.mark.parametrize("pct", [99.5, 45])
def test_one_band_that_cannot_be_true_discards_the_battery(monkeypatch, pct):
    profile, battery = _measured(monkeypatch, [*VENUS, (2000, 2100, pct)])
    for is_charging in (True, False):
        assert profile.unusable_reason(battery, is_charging) == "not_credible"
        assert profile.efficiency_at(battery, is_charging, 1000) is None
    assert profile.efficient_band(battery, True) == (875, 2500)


def test_a_real_loss_at_low_power_does_not_discard_the_battery(monkeypatch):
    """A Venus v3 charging at 63 W stores 28: true, and no share is that small."""
    profile, battery = _measured(monkeypatch)
    profile._data["b1"]["charge"] |= _totals("charge", [(50, 63, 45)], minutes=12)
    assert profile.unusable_reason(battery, True) is None
    assert profile.efficiency_at(battery, True, 60) == pytest.approx(0.45)  # still in the curve
    row = profile.diagnostics("b1")["charge"][0]
    assert (row["from_w"], row["credible"]) == (50, True)

    profile._data["b1"]["charge"] |= _totals("charge", [(200, 240, 45)], minutes=12)
    assert profile.unusable_reason(battery, True) == "not_credible"


@pytest.mark.parametrize("returned, reason", [
    (900, None), (790, None), (770, "off_reference"), (920, "off_reference"),
    (500, "no_reference"),  # its own sensor is not trusted either
])
def test_curve_must_agree_with_the_lifetime_round_trip(monkeypatch, returned, reason):
    """The curve gives 93.5 % x 92.5 % = 86.5 %, weighted by energy.

    It may be further above than below: the cells lose about 4 points more.
    """
    profile, battery = _measured(monkeypatch, returned=returned)
    assert profile.unusable_reason(battery, True) == reason
    assert profile.unusable_reason(battery, False) == reason


@pytest.mark.parametrize("cycles, soc, returned, reason", [
    (0.5, 50, 0.3, None),  # nothing to compare with yet: the curve is used as it is
    (9.9, 50, 0.5, None),
    (10, 50, 0.5, "no_reference"),
    (10, 0, 0.89, None),
    (10, 100, 0.79, None),  # the same battery, full: what it holds is not lost
    (10, 50, 0.76, "off_reference"),
])
def test_the_curve_is_compared_from_ten_cycles(monkeypatch, cycles, soc, returned, reason):
    profile, battery = _measured(monkeypatch)
    battery.data |= {
        "battery_soc": soc,
        "total_charging_energy": 5 * cycles,
        "total_discharging_energy": 5 * cycles * returned,
    }
    assert profile.unusable_reason(battery, True) == reason


def test_a_new_battery_without_ac_counters_does_not_use_its_curve_either(monkeypatch):
    """AlphaESS: its counters never give a round trip, with few cycles or many."""
    profile, battery = _measured(monkeypatch)
    battery.capabilities.lifetime_counters_ac = False
    battery.data["total_charging_energy"] = 5
    assert profile.unusable_reason(battery, True) == "no_reference"


def test_curve_of_one_way_only_has_nothing_to_compare(monkeypatch):
    profile, battery = _measured(monkeypatch, discharge=[])
    assert profile.unusable_reason(battery, True) == "no_reference"


def test_hoymiles_is_not_profiled(monkeypatch):
    """Its cell reading is minutes old, so it is paired with another power."""
    driver = HoymilesMqttDriver(None, "device")
    assert driver.capabilities.dc_power_measured is False
    # Totals saved by an earlier version do not count.
    profile, battery = _measured(monkeypatch)
    battery.capabilities = driver.capabilities
    assert profile.unusable_reason(battery, True) == "not_measured"
    assert profile.efficient_band(battery, True) == (875, 2500)


@pytest.mark.parametrize("watts, efficiency", [
    (100, 0.91), (540, 0.91), (620, 0.9175), (1120, 0.94), (2500, 0.94),
])
def test_efficiency_between_bands_and_beyond_them(monkeypatch, watts, efficiency):
    profile, battery = _measured(monkeypatch)
    assert profile.efficiency_at(battery, True, watts) == pytest.approx(efficiency)


def test_diagnostics_show_the_curve_and_why_it_is_not_used(monkeypatch):
    profile, battery = _measured(monkeypatch, VENUS[-2:])
    battery.driver = SimpleNamespace(software_version=lambda data: "1")
    block = diagnostics._power_profile_info(SimpleNamespace(_power_profile=profile), battery)
    assert block["curve"] == {
        "charge": {"usable": False, "reason": "few_bands", "band_w": [875, 2500]},
        "discharge": {"usable": True, "reason": None, "band_w": [917, 2500]},
        "round_trip_pct": 86.9,
        "reference_pct": 86.0,
    }
    # The only band measured both ways: 94 % x 93 %.
    assert block["round_trip"] == [{"from_w": 1500, "efficiency_pct": 87.4, "few_data": False}]
