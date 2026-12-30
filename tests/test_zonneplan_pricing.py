"""Zonneplan provider contract and downstream pricing regression tests."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.omnibattery.const import DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED
from custom_components.omnibattery.pricing import calculations
from custom_components.omnibattery.pricing.engine import PricingManager

# EPEX 0.10 plus the purchase fee without VAT, plus 10%
DAYLIGHT_2027 = (0.10 + 0.02 / 1.21) * 1.10


def entry(start="2999-01-01T12:00:00", end="2999-01-01T12:15:00", amount=3579015, excluded=None):
    result = dict(start_date=start, end_date=end, price_tax_included={"amount": amount})
    if excluded is not None:
        result["price_tax_excluded"] = {"amount": excluded}
    return result


@pytest.mark.parametrize("minutes", [15, 60])
def test_explicit_intervals_and_tax_inclusive_scale(minutes):
    start = datetime(2999, 1, 1, 12)
    slots = calculations.parse_zonneplan_prices({"forecast": [entry(start, start + timedelta(minutes=minutes))]})
    assert slots[0].price == pytest.approx(0.3579015)
    assert slots[0].end - slots[0].start == timedelta(minutes=minutes)


def test_legacy_datetime_and_gaps():
    slots = calculations.parse_zonneplan_prices({"forecast": [
        {"datetime": "2999-01-01T12:00:00", "electricity_price": 0},
        {"start_date": "2999-01-01T15:00:00", "electricity_price": -100000},
    ]})
    assert [s.price for s in slots] == [0, -0.01]
    assert slots[0].end == datetime(2999, 1, 1, 13)
    assert slots[-1].end == datetime(2999, 1, 1, 16)


@pytest.mark.parametrize("bad", [None, "bad", {}, entry(amount=None), entry(amount="nan"), entry(amount="inf"), entry(amount=True), entry(end=None), entry(end="2999-01-01T11:00:00")])
def test_bad_entries_do_not_discard_valid_prices(bad):
    assert len(calculations.parse_zonneplan_prices({"forecast": [bad, entry()]})) == 1


@pytest.mark.parametrize("forecast", [None, {}, "[]", 123])
def test_invalid_forecast(forecast):
    assert calculations.parse_zonneplan_prices({"forecast": forecast}) == []


def test_reject_gas_sensor():
    assert calculations.parse_zonneplan_prices({"unit_of_measurement": "€/m³", "forecast": [entry()]}) == []


def test_sort_deduplicate_and_keep_negative_price():
    early = entry(amount=-100000)
    late = entry("2999-01-01T13:00:00", "2999-01-01T13:15:00", 0)
    slots = calculations.parse_zonneplan_prices({"forecast": [late, early, early]})
    assert [s.price for s in slots] == [-0.01, 0]
    selected = calculations.select_cheapest_slots_by_duration(slots, 0.25, None)
    assert selected == [slots[0]]


def test_local_timezone_conversion(monkeypatch):
    monkeypatch.setattr(dt_util, "DEFAULT_TIME_ZONE", ZoneInfo("Europe/Amsterdam"))
    slot = calculations.parse_zonneplan_prices({"forecast": [entry("2026-09-10T15:00:00Z", "2026-09-10T15:15:00Z")]})[0]
    assert slot.start == datetime(2026, 9, 10, 17)
    assert slot.end == datetime(2026, 9, 10, 17, 15)


def test_live_modern_hourly_forecast_entry(monkeypatch):
    """Real modern hourly sensor forecast observed on 2026-09-13."""
    monkeypatch.setattr(dt_util, "DEFAULT_TIME_ZONE", ZoneInfo("Europe/Amsterdam"))
    forecast_entry = {
        "start_date": "2026-09-12T21:00:00+02:00",
        "end_date": "2026-09-12T22:00:00+02:00",
        "price_tax_included": {"amount": 3733562},
        "price_tax_excluded": {"amount": 2625081},
        "tariff_group": "normal",
        "sustainability_score": {"permille": 566},
    }
    slot = calculations.parse_prices_for_integration("zonneplan", {"forecast": [forecast_entry]})[0]
    assert slot.start == datetime(2026, 9, 12, 21)
    assert slot.end == datetime(2026, 9, 12, 22)
    assert slot.price == pytest.approx(0.3733562)


def test_clock_rollback_never_emits_negative_duration(monkeypatch):
    monkeypatch.setattr(dt_util, "DEFAULT_TIME_ZONE", ZoneInfo("Europe/Amsterdam"))
    assert calculations.parse_zonneplan_prices({"forecast": [entry("2026-10-25T02:45:00+02:00", "2026-10-25T02:00:00+01:00")]}) == []


def test_engine_dispatch_and_current_state_no_double_scaling():
    controller = SimpleNamespace(price_integration_type="zonneplan", price_sensor="sensor.tariff")
    state = SimpleNamespace(state="0.3579015", attributes={"forecast": [entry()]})
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller)
    assert manager._get_current_price() == pytest.approx(0.3579015)
    slots = manager._parse_price_data(horizon_end=datetime(2999, 1, 2))
    assert len(slots) == 1
    assert slots[0].price == pytest.approx(0.3579015)


def test_shared_dispatch_and_stringified_forecast():
    attrs = {"forecast": [entry()]}
    assert calculations.parse_prices_for_integration("zonneplan", attrs) == calculations.parse_zonneplan_prices(attrs)
    assert calculations.stringified_price_attrs("zonneplan", {"forecast": "[]"}) == ["forecast"]


def test_zonneplan_bare_epex_derivation():
    # At EPEX 0.10: price_tax_excluded is 1.21 * 0.10 + 0.02 = 0.141
    assert calculations.zonneplan_bare_epex(0.141) == pytest.approx(0.10)
    # At EPEX 0.00: price_tax_excluded is 0.02
    assert calculations.zonneplan_bare_epex(0.02) == pytest.approx(0.00)
    # At EPEX -0.02: price_tax_excluded is 1.21 * (-0.02) + 0.02 = -0.0042
    assert calculations.zonneplan_bare_epex(-0.0042) == pytest.approx(-0.02)


@pytest.mark.parametrize(
    "year, epex, sun_bonus, expected",
    [
        (2027, 0.01, False, (0.01 + 0.02 / 1.21) / 2),  # raised to the minimum
        (2027, 0.05, False, 0.05),  # already above it
        (2027, -0.001, False, -0.001),  # no minimum at negative prices
        (2027, 0.01, True, (0.01 + 0.02 / 1.21) * 1.10),
        (2029, 0.0, False, 0.01 / 1.21),
        (2030, 0.01, False, 0.01),  # the minimum has ended
    ],
)
def test_statutory_minimum_export_price(year, epex, sun_bonus, expected):
    price = calculations.zonneplan_export_price(epex, datetime(year, 1, 1), sun_bonus=sun_bonus)
    assert price == pytest.approx(expected)


@pytest.mark.parametrize("explicit_export_type", [None, "zonneplan"])
@pytest.mark.parametrize("bonus_enabled, expected_export_price", [(False, 0.100), (True, DAYLIGHT_2027)])
def test_independent_export_curve_uses_shared_dispatch(
    explicit_export_type, bonus_enabled, expected_export_price
):
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type=explicit_export_type,
        zonneplan_export_bonus_enabled=bonus_enabled,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    # EPEX 0.10: price_tax_excluded = 0.141 (1410000), price_tax_included = 0.2518481 (2518481)
    states = {
        "sensor.import": SimpleNamespace(state="0.3579015", attributes={"forecast": [entry()]}),
        "sensor.export": SimpleNamespace(
            state="0.1", attributes={"forecast": [entry(amount=2518481, excluded=1410000)]}
        ),
    }
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=states.get)), controller)
    assert manager.get_future_export_price_slots(datetime(2999, 1, 2))[0].price == pytest.approx(
        expected_export_price
    )
    assert controller._price_data_status == "ok"
    assert manager.get_future_price_slots(datetime(2999, 1, 2))[0].price == pytest.approx(0.3579015)


@pytest.mark.parametrize(
    "start, end, expected",
    [
        ("2999-01-01T07:00:00", "2999-01-01T07:15:00", 0.100),
        ("2999-01-01T12:00:00", "2999-01-01T12:15:00", DAYLIGHT_2027),
        ("2999-01-01T19:00:00", "2999-01-01T19:15:00", 0.100),
    ],
)
def test_export_bonus_only_applies_between_sunrise_and_sunset(start, end, expected):
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=True,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    state = SimpleNamespace(
        state="0.2", attributes={"forecast": [entry(start, end, 2518481, excluded=1410000)]}
    )
    manager = PricingManager(
        SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller
    )
    assert manager.get_future_export_price_slots(datetime(2999, 1, 2))[0].price == pytest.approx(expected)


@pytest.mark.parametrize(
    "excl_amount, expected",
    [
        (79000, (-0.01 + 0.02 / 1.21) * 1.10),  # EPEX -0.01: positive with the fee -> plus 10%
        (-42000, -0.02 + 0.02 / 1.21),  # EPEX -0.02: negative with the fee -> only the fee
        (-163000, -0.03 + 0.02 / 1.21),  # EPEX -0.03: idem
    ],
)
def test_only_the_fee_is_refunded_when_epex_plus_fee_is_negative(excl_amount, expected):
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=True,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    state = SimpleNamespace(
        state="0", attributes={"forecast": [entry(amount=1000000, excluded=excl_amount)]}
    )
    manager = PricingManager(
        SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller
    )
    assert manager.get_future_export_price_slots(datetime(2999, 1, 2))[0].price == pytest.approx(expected)


def test_battery_export_curve_receives_bonus_in_daylight_and_bare_epex_at_night():
    """Battery export gets the daylight sun bonus (#997); night export stays bare EPEX."""
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=True,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    day_slot = entry("2999-01-01T12:00:00", "2999-01-01T12:15:00", amount=2518481, excluded=1410000)
    night_slot = entry("2999-01-01T22:00:00", "2999-01-01T22:15:00", amount=2518481, excluded=1410000)
    state = SimpleNamespace(
        state="0.2", attributes={"forecast": [day_slot, night_slot]}
    )
    manager = PricingManager(
        SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller
    )
    horizon = datetime(2999, 1, 2)
    # Both solar and battery export receive the bonus during sun hours
    assert manager.get_future_export_price_slots(horizon)[0].price == pytest.approx(DAYLIGHT_2027)
    # Night export receives bare EPEX (0.100)
    assert manager.get_future_export_price_slots(horizon)[1].price == pytest.approx(0.100)


def test_pre_2027_export_curve_uses_tax_inclusive_net_metering_base():
    """Through 31 Dec 2026, export is valued at the tax-inclusive rate under net metering."""
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=True,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    # 2026-09-12 12:00 (daytime in 2026) and 22:00 (nighttime in 2026)
    day_slot = entry("2026-09-12T12:00:00", "2026-09-12T12:15:00", 2518481, excluded=1410000)
    night_slot = entry("2026-09-12T22:00:00", "2026-09-12T22:15:00", 2518481, excluded=1410000)
    state = SimpleNamespace(
        state="0.2518481",
        attributes={"forecast": [day_slot, night_slot]},
    )
    manager = PricingManager(
        SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller
    )
    manager._now = lambda: datetime(2026, 9, 12, 11, 0)
    horizon = datetime(2026, 9, 13)
    # In daylight, export receives tax_included + bonus uplift: 0.2518481 + 0.032 = 0.2838481
    assert manager.get_future_export_price_slots(horizon)[0].price == pytest.approx(0.2838481)
    # At night, export receives tax_included directly under net metering with no bonus
    assert manager.get_future_export_price_slots(horizon)[1].price == pytest.approx(0.2518481)


def test_legacy_entries_without_tax_excluded_keep_price_without_bonus():
    """Legacy entries without price_tax_excluded keep their price with no bonus."""
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=True,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    legacy = entry("2999-01-01T12:00:00", "2999-01-01T12:15:00", amount=2518481, excluded=None)
    state = SimpleNamespace(state="0.25", attributes={"forecast": [legacy]})
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller)

    slots = manager.get_future_export_price_slots(datetime(2999, 1, 2))
    assert len(slots) == 1
    # Keeps original price_tax_included with no bonus added
    assert slots[0].price == pytest.approx(0.2518481)


@pytest.mark.parametrize("bonus, expected", [(False, [0.2518481, 0.100]), (True, [0.2838481, DAYLIGHT_2027])])
def test_the_older_hourly_sensor_switches_to_bare_epex_too(bonus, expected):
    """*Current electricity tariff* lists the tax-excluded price under another name."""
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=bonus,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    forecast = [
        {"start_date": f"{day}T12:00:00", "electricity_price": 2518481, "electricity_price_excl_tax": 1410000}
        for day in ("2026-12-31", "2027-01-01")
    ]
    state = SimpleNamespace(state="0.25", attributes={"forecast": forecast})
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller)
    manager._now = lambda: datetime(2026, 12, 31, 10, 0)

    slots = manager.get_future_export_price_slots(datetime(2027, 1, 2))
    assert [slot.price for slot in slots] == pytest.approx(expected)


def test_new_year_eve_transition_from_net_metering_to_bare_epex():
    """Slots before 2027-01-01 use tax-inclusive base; slots from 2027-01-01 use bare EPEX."""
    controller = SimpleNamespace(
        price_integration_type="zonneplan", price_sensor="sensor.import",
        export_price_sensor="sensor.export", export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=False,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=lambda _day: 8.0, calculate_sunset=lambda _day: 18.0
        ),
        _price_data_status="ok",
    )
    slot_2026 = entry("2026-12-31T23:45:00", "2027-01-01T00:00:00", 2518481, excluded=1410000)
    slot_2027 = entry("2027-01-01T00:00:00", "2027-01-01T00:15:00", 2518481, excluded=1410000)
    state = SimpleNamespace(state="0.25", attributes={"forecast": [slot_2026, slot_2027]})
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller)
    manager._now = lambda: datetime(2026, 12, 31, 23, 0)

    slots = manager.get_future_export_price_slots(datetime(2027, 1, 2))
    assert len(slots) == 2
    # 2026 slot: net-metered tax-included base
    assert slots[0].price == pytest.approx(0.2518481)
    # 2027 slot: bare EPEX base
    assert slots[1].price == pytest.approx(0.100)


def test_missing_export_sensor_falls_back_to_import_without_export_bonus():
    controller = SimpleNamespace(
        price_integration_type="zonneplan",
        price_sensor="sensor.import",
        export_price_sensor=None,
        export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=True,
        _price_data_status="ok",
    )
    state = SimpleNamespace(
        state="0.3579015", attributes={"forecast": [entry()]}
    )
    manager = PricingManager(
        SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller
    )

    import_slots = manager.get_future_price_slots(datetime(2999, 1, 2))
    export_slots = manager.get_future_export_price_slots(datetime(2999, 1, 2))

    assert export_slots == import_slots
    assert export_slots[0].price == pytest.approx(0.3579015)


def test_shared_export_selector_and_validation():
    from custom_components.omnibattery.config_flow import _price_integration_export_options, _validate_price_sensor

    assert "zonneplan" in _price_integration_export_options()
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _: SimpleNamespace(attributes={"forecast": [entry()]})))
    assert _validate_price_sensor(hass, "sensor.export", "zonneplan", allow_service_cache=False) is None


@pytest.mark.parametrize("options", [False, True])
@pytest.mark.parametrize("export_type", ["zonneplan", "nordpool", None])
async def test_zonneplan_export_bonus_shown_only_for_a_zonneplan_export_curve(
    options, export_type
):
    """The bonus is picked on the screen after the providers, and only when the
    export curve is Zonneplan: the engine ignores it otherwise."""
    from custom_components.omnibattery.config_flow import (
        MarstekVenusConfigFlow,
        OptionsFlowHandler,
    )

    config_entry = SimpleNamespace(entry_id="test", data={}, options={})
    flow = OptionsFlowHandler(config_entry) if options else MarstekVenusConfigFlow()
    flow.handler = "test"
    flow.hass = SimpleNamespace(
        async_create_task=lambda coro, _name=None: coro.close(),
        config_entries=SimpleNamespace(async_get_known_entry=lambda _: config_entry),
        states=SimpleNamespace(get=lambda _: None),
    )
    first = await flow.async_step_dynamic_pricing_config()
    assert "zonneplan_export_bonus_enabled" not in {
        marker.schema for marker in first["data_schema"].schema
    }

    user_input = {"price_integration_type": "nordpool"}
    if export_type:
        user_input["export_price_integration_type"] = export_type
    form = await flow.async_step_dynamic_pricing_config(user_input)
    fields = {marker.schema: marker for marker in form["data_schema"].schema}
    if export_type == "zonneplan":
        assert fields["zonneplan_export_bonus_enabled"].default() is False
    else:
        assert "zonneplan_export_bonus_enabled" not in fields


@pytest.mark.parametrize("options", [False, True])
async def test_switching_export_provider_keeps_selection_after_validation_error(options):
    from custom_components.omnibattery.config_flow import (
        MarstekVenusConfigFlow,
        OptionsFlowHandler,
    )

    config_entry = SimpleNamespace(
        entry_id="test",
        data={
            "price_integration_type": "nordpool",
            "price_sensor": "sensor.import",
            "export_price_sensor": "sensor.export",
            "export_price_integration_type": "nordpool",
        },
        options={},
    )
    flow = OptionsFlowHandler(config_entry) if options else MarstekVenusConfigFlow()
    if not options:
        flow.config_data.update(config_entry.data)
    flow.handler = config_entry.entry_id
    states = {
        "sensor.import": SimpleNamespace(
            state="0.1",
            attributes={
                "raw_today": [
                    {
                        "start": datetime.now(),
                        "end": datetime.now() + timedelta(hours=1),
                        "value": 0.1,
                    }
                ]
            },
        ),
        "sensor.export": SimpleNamespace(state="0.1", attributes={}),
        "sensor.forecast": SimpleNamespace(
            state="5", attributes={"unit_of_measurement": "kWh"}
        ),
    }
    flow.hass = SimpleNamespace(
        async_create_task=lambda coro, _name=None: coro.close(),
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda _: config_entry,
        ),
        states=SimpleNamespace(get=states.get),
    )

    await flow.async_step_dynamic_pricing_config(
        {
            "price_integration_type": "nordpool",
            "export_price_integration_type": "zonneplan",
            "solar_forecast_sensor": "sensor.forecast",
        }
    )
    form = await flow.async_step_dynamic_pricing_provider(
        {"price_sensor": "sensor.import", "export_price_sensor": "sensor.export"}
    )

    assert form["type"] == "form"
    assert form["step_id"] == "dynamic_pricing_provider"
    assert form["errors"]["export_price_sensor"] == "no_price_data"
    schema = form["data_schema"].schema
    fields = {marker.schema: marker for marker in schema}
    assert fields["price_sensor"].description == {"suggested_value": "sensor.import"}
    assert fields["export_price_sensor"].description == {
        "suggested_value": "sensor.export"
    }
    assert fields["zonneplan_export_bonus_enabled"].default() is (
        DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED
    )
    assert flow.config_data["export_price_integration_type"] == "zonneplan"


def test_parse_error_logs_offending_entry(caplog):
    bad = entry(amount="invalid-amount")
    with caplog.at_level("DEBUG"):
        assert calculations.parse_zonneplan_prices({"forecast": [bad]}) == []
    assert "invalid-amount" in caplog.text


@pytest.mark.parametrize("options", [False, True])
@pytest.mark.parametrize("valid", [False, True])
@pytest.mark.parametrize("bonus_enabled", [None, False, True])
async def test_setup_and_options_validate_and_save_zonneplan(options, valid, bonus_enabled):
    from custom_components.omnibattery.config_flow import MarstekVenusConfigFlow, OptionsFlowHandler

    config_entry = SimpleNamespace(entry_id="test", data={}, options={})
    flow = OptionsFlowHandler(config_entry) if options else MarstekVenusConfigFlow()
    if options:
        config_entry.data["price_integration_type"] = "zonneplan"
    else:
        flow.config_data["price_integration_type"] = "zonneplan"
    flow.handler = "test"
    flow.hass = SimpleNamespace(
        async_create_task=lambda coro, _name=None: coro.close(),
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda _: config_entry,
            async_update_entry=lambda *args, **kwargs: None,
            async_reload=AsyncMock(),
        ),
        states=SimpleNamespace(get=lambda _: SimpleNamespace(
            attributes={"forecast": [entry()]} if valid else {"forecast": [{"garbage": 1}]},
        )),
    )
    form = await flow.async_step_dynamic_pricing_config()
    selector = next(value for marker, value in form["data_schema"].schema.items() if marker.schema == "price_integration_type")
    assert "zonneplan" in selector.config["options"]
    await flow.async_step_dynamic_pricing_config(
        {"price_integration_type": "zonneplan", "export_price_integration_type": "zonneplan"}
    )
    user_input = {"price_sensor": "sensor.tariff", "export_price_sensor": "sensor.tariff"}
    if bonus_enabled is not None:
        user_input["zonneplan_export_bonus_enabled"] = bonus_enabled
    result = await flow.async_step_dynamic_pricing_provider(user_input)
    if valid:
        assert flow.config_data["price_integration_type"] == "zonneplan"
        assert flow.config_data["price_sensor"] == "sensor.tariff"
        # HA fills the selector default; a direct call without it stores nothing.
        assert flow.config_data.get(
            "zonneplan_export_bonus_enabled", DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED
        ) is (
            DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED
            if bonus_enabled is None
            else bonus_enabled
        )
        assert result.get("errors", {}) == {}
    else:
        assert result["errors"]["price_sensor"] == "no_price_data"


@pytest.mark.parametrize("bonus_enabled, day_expected", [(True, DAYLIGHT_2027), (False, 0.100)])
def test_zonneplan_export_ignores_return_price_and_memoizes_sun_times(bonus_enabled, day_expected):
    """Derive bare EPEX, ignore return_price, and memoize sunrise/sunset per date."""
    sunrise_calls = []
    sunset_calls = []

    def calc_sunrise(day):
        sunrise_calls.append(day)
        return 8.0

    def calc_sunset(day):
        sunset_calls.append(day)
        return 18.0

    controller = SimpleNamespace(
        price_integration_type="zonneplan",
        price_sensor="sensor.import",
        export_price_sensor="sensor.export",
        export_price_integration_type="zonneplan",
        zonneplan_export_bonus_enabled=bonus_enabled,
        _consumption_tracker=SimpleNamespace(
            calculate_sunrise=calc_sunrise,
            calculate_sunset=calc_sunset,
        ),
        _price_data_status="ok",
    )
    # Intentionally set return_price to 0.120 at night (epex + 0.02) as zonneplan_one 2026.12.0 does:
    # Omnibattery must still use bare EPEX (0.100) at night.
    day_1 = entry("2999-01-01T12:00:00", "2999-01-01T12:15:00", amount=2518481, excluded=1410000)
    day_1.update(return_price=0.132, bonus_active=True)
    day_2 = entry("2999-01-01T12:15:00", "2999-01-01T12:30:00", amount=2518481, excluded=1410000)
    day_2.update(return_price=0.132, bonus_active=True)
    night = entry("2999-01-01T22:00:00", "2999-01-01T22:15:00", amount=2518481, excluded=1410000)
    night.update(return_price=0.120, bonus_active=False)

    state = SimpleNamespace(
        state="0.2518481",
        attributes={"forecast": [day_1, day_2, night]},
    )
    manager = PricingManager(SimpleNamespace(states=SimpleNamespace(get=lambda _: state)), controller)
    slots = manager.get_future_export_price_slots(datetime(2999, 1, 2))
    assert [s.price for s in slots] == pytest.approx([day_expected, day_expected, 0.100])
    # Memoized per date: 1 sunrise + 1 sunset call across all 3 slots on 2999-01-01.
    if bonus_enabled:
        assert len(sunrise_calls) == 1
        assert len(sunset_calls) == 1


def test_zonneplan_2026_12_standalone_epex_and_return_sensors_rejected():
    """Standalone current_epex_price / current_return_price lack forecast and are rejected."""
    from custom_components.omnibattery.config_flow import _validate_price_sensor

    for attrs in (
        {"next_quarter": 0.10, "unit_of_measurement": "€/kWh"},
        {"bonus_active": True, "next_quarter": 0.132, "unit_of_measurement": "€/kWh"},
    ):
        hass = SimpleNamespace(states=SimpleNamespace(get=lambda _, a=attrs: SimpleNamespace(attributes=a)))
        assert _validate_price_sensor(hass, "sensor.zonneplan_current_epex_price", "zonneplan") == "no_price_data"
