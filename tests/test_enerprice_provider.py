"""EnerPrice's import and export feeds are selectable without an ENTSO-e workaround."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.omnibattery.config_flow import (
    _price_integration_export_options,
    _price_integration_options,
    _validate_price_sensor,
)
from custom_components.omnibattery.const import (
    PRICE_INTEGRATION_ENERPRICE,
    PRICE_INTEGRATION_ENTSOE,
)
from custom_components.omnibattery.pricing import calculations
from custom_components.omnibattery.pricing.engine import PricingManager
from tests.test_predictive_flow_is_sensors_only import _flow_with_states


SENSOR = "sensor.enerprice_external_all_in_price"


def _attrs(step_minutes=60, tomorrow=True):
    start = datetime.fromisoformat("2026-12-12T00:00:00+01:00")
    count = 24 * 60 // step_minutes
    rows = [
        {"time": (start + timedelta(minutes=i * step_minutes)).isoformat(),
         "price": (-0.12, 0.0, 0.345)[i % 3]}
        for i in range(count * (2 if tomorrow else 1))
    ]
    return {"prices_today": rows[:count], "prices_tomorrow": rows[count:]}


def _state(attrs):
    return SimpleNamespace(state="0.999", attributes=attrs)


def _hass(states):
    return SimpleNamespace(states=SimpleNamespace(get=states.get))


@pytest.mark.parametrize("options", [False, True])
@pytest.mark.parametrize("provider", [PRICE_INTEGRATION_ENERPRICE, PRICE_INTEGRATION_ENTSOE])
@pytest.mark.parametrize("export_provider", [PRICE_INTEGRATION_ENERPRICE, PRICE_INTEGRATION_ENTSOE])
async def test_setup_and_options_save_provider_and_independent_export(options, provider, export_provider):
    """The new choice and an existing ENTSO-e setup both retain their selected sensors."""
    states = {
        SENSOR: _state(_attrs()),
        "sensor.export": _state({"prices_today": [{"time": "2026-12-12T00:00:00+01:00", "price": 0.03}]}),
    }
    flow = _flow_with_states({}, states, options)
    flow._pricing_finish = AsyncMock(return_value={"type": "create_entry"})
    result = await flow.async_step_dynamic_pricing_config({
        "price_integration_type": provider,
        "export_price_integration_type": export_provider,
    })
    assert result["step_id"] == "dynamic_pricing_provider"
    await flow.async_step_dynamic_pricing_provider({
        "price_sensor": SENSOR, "export_price_sensor": "sensor.export",
    })
    flow._pricing_finish.assert_awaited_once()
    assert flow.config_data["price_integration_type"] == provider
    assert flow.config_data["price_sensor"] == SENSOR
    assert flow.config_data["export_price_integration_type"] == export_provider
    assert flow.config_data["export_price_sensor"] == "sensor.export"


@pytest.mark.parametrize("options", [False, True])
async def test_wrong_sensor_keeps_the_form_open(options):
    flow = _flow_with_states({}, {SENSOR: _state({"raw_today": [0.2]})}, options)
    flow._pricing_finish = AsyncMock()
    await flow.async_step_dynamic_pricing_config({"price_integration_type": PRICE_INTEGRATION_ENERPRICE})
    result = await flow.async_step_dynamic_pricing_provider({"price_sensor": SENSOR})
    assert result["errors"] == {"price_sensor": "no_price_data"}
    flow._pricing_finish.assert_not_awaited()


def test_enerprice_serves_both_curves_and_is_localized_in_every_language():
    assert PRICE_INTEGRATION_ENERPRICE in _price_integration_options()
    assert PRICE_INTEGRATION_ENERPRICE in _price_integration_export_options()
    assert PRICE_INTEGRATION_ENTSOE in _price_integration_export_options()
    root = Path(__file__).parents[1] / "custom_components" / "omnibattery"
    for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["selector"]["price_integration_type"]["options"]["enerprice"] == "EnerPrice (NL, all-in)"
        for flow in ("config", "options"):
            assert "EnerPrice" in data[flow]["step"]["dynamic_pricing_provider"]["data_description"]["price_sensor"]


@pytest.mark.parametrize("attrs", [{}, {"prices_today": []}, {"prices_today": "[]"}])
def test_validation_rejects_missing_or_stringified_data(attrs):
    assert _validate_price_sensor(_hass({SENSOR: _state(attrs)}), SENSOR, PRICE_INTEGRATION_ENERPRICE) == "no_price_data"


def test_validation_reports_missing_entity():
    assert _validate_price_sensor(_hass({}), SENSOR, PRICE_INTEGRATION_ENERPRICE) == "sensor_not_found"


@pytest.mark.parametrize("step_minutes", [15, 60])
@pytest.mark.parametrize("tomorrow", [False, True])
def test_feed_reuses_entsoe_slots_without_rescaling(step_minutes, tomorrow):
    attrs = _attrs(step_minutes, tomorrow)
    slots = calculations.parse_prices_for_integration(PRICE_INTEGRATION_ENERPRICE, attrs)
    assert slots == calculations.parse_prices_for_integration(PRICE_INTEGRATION_ENTSOE, attrs)
    assert len(slots) == 24 * 60 // step_minutes * (2 if tomorrow else 1)
    assert all(slot.end - slot.start == timedelta(minutes=step_minutes) for slot in slots)
    assert [s.price for s in slots[:3]] == [-0.12, 0.0, 0.345]
    assert _validate_price_sensor(_hass({SENSOR: _state(attrs)}), SENSOR, PRICE_INTEGRATION_ENERPRICE) is None


def test_stringified_guard_covers_both_calendar_attributes():
    assert calculations.stringified_price_attrs(PRICE_INTEGRATION_ENERPRICE, {
        "prices_today": "[]", "prices_tomorrow": "[]",
    }) == ["prices_today", "prices_tomorrow"]


@pytest.mark.parametrize("provider", [PRICE_INTEGRATION_ENERPRICE, PRICE_INTEGRATION_ENTSOE])
@pytest.mark.parametrize("index, expected", [(0, -0.12), (1, 0.0), (2, 0.345)])
def test_current_price_uses_active_interval_instead_of_stale_state(provider, index, expected):
    manager = PricingManager(
        _hass({SENSOR: _state(_attrs())}),
        SimpleNamespace(price_integration_type=provider, price_sensor=SENSOR),
    )
    now = dt_util.as_local(datetime.fromisoformat("2026-12-12T00:00:00+01:00")).replace(tzinfo=None)
    manager._now = lambda: now + timedelta(hours=index, minutes=5)
    assert manager._get_current_price() == expected


@pytest.mark.parametrize("attrs, state_value, expected_status", [
    (_attrs(tomorrow=False), "0.2", None),
    ({"prices_today": "[]", "prices_tomorrow": []}, "0.2", "bad_format"),
    ({"prices_today": [], "prices_tomorrow": []}, "0.2", "no_slots"),
    (_attrs(), "unavailable", "sensor_unavailable"),
])
def test_runtime_calendar_and_health_use_the_enerprice_format(attrs, state_value, expected_status):
    state = _state(attrs)
    state.state = state_value
    manager = PricingManager(
        _hass({SENSOR: state}),
        SimpleNamespace(price_integration_type=PRICE_INTEGRATION_ENERPRICE, price_sensor=SENSOR),
    )
    slots = manager._parse_sensor_price_slots(SENSOR, PRICE_INTEGRATION_ENERPRICE)
    assert manager._last_sensor_parse_status == expected_status
    if expected_status is None:
        assert len(slots) == 24
        assert [s.price for s in slots[:3]] == [-0.12, 0.0, 0.345]
    else:
        assert slots == []


def test_export_curve_reads_the_enerprice_export_sensor():
    """Zero and negative feed-in prices survive as they are (#1073)."""
    manager = PricingManager(
        _hass({SENSOR: _state(_attrs()), "sensor.export": _state(_attrs())}),
        SimpleNamespace(
            price_integration_type=PRICE_INTEGRATION_ENERPRICE, price_sensor=SENSOR,
            export_price_integration_type=PRICE_INTEGRATION_ENERPRICE,
            export_price_sensor="sensor.export",
        ),
    )
    now = dt_util.as_local(datetime.fromisoformat("2026-12-12T00:05:00+01:00")).replace(tzinfo=None)
    manager._now = lambda: now
    slots = manager.get_future_export_price_slots(now + timedelta(hours=3))
    assert [s.price for s in slots[:3]] == [-0.12, 0.0, 0.345]
