"""Excluded-device fields shared by the initial and options flows."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.config_flow import (
    MarstekVenusConfigFlow,
    OptionsFlowHandler,
)
from custom_components.omnibattery.tracking.consumption_profile import (
    ConsumptionProfileTracker,
)


def _schema_defaults(result) -> dict[str, object]:
    """Return the pre-filled values (default or suggested) keyed by field name."""
    values = {}
    for marker in result["data_schema"].schema:
        suggested = (getattr(marker, "description", None) or {}).get("suggested_value")
        if suggested is not None:
            values[marker.schema] = suggested
        elif callable(marker.default):
            values[marker.schema] = marker.default()
    return values


def _schema_fields(result) -> set[str]:
    """Return every field name exposed by a flow form."""
    return {marker.schema for marker in result["data_schema"].schema}


def _options_flow(entry: SimpleNamespace) -> OptionsFlowHandler:
    """Initialize an options flow as Home Assistant's flow manager does."""
    flow = OptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda entry_id: (
                entry if entry_id == entry.entry_id else None
            )
        )
    )
    flow.handler = entry.entry_id
    return flow


async def test_initial_flow_exposes_and_saves_excluded_device_controls():
    flow = MarstekVenusConfigFlow()

    form = await flow.async_step_add_excluded_device()
    defaults = _schema_defaults(form)

    assert defaults["dynamic_power_control"] is False
    assert defaults["cover_home_when_active"] is False
    assert "activity_sensor" in _schema_fields(form)

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "activity_sensor": "binary_sensor.ev_charging",
            "dynamic_power_control": True,
            "cover_home_when_active": True,
        }
    )

    assert flow.excluded_devices[0]["dynamic_power_control"] is True
    assert flow.excluded_devices[0]["cover_home_when_active"] is True
    assert flow.excluded_devices[0]["activity_sensor"] == "binary_sensor.ev_charging"
    # Always written, so the one-time EV-type Repair clears after any save.
    assert flow.excluded_devices[0]["is_ev_charger"] is False


async def test_options_flow_restores_and_saves_ev_charger_type():
    entry = SimpleNamespace(
        entry_id="test-entry",
        data={
            "excluded_devices": [
                {"power_sensor": "sensor.wallbox_power", "is_ev_charger": True}
            ]
        },
    )
    flow = _options_flow(entry)

    form = await flow.async_step_add_excluded_device()
    assert _schema_defaults(form)["is_ev_charger"] is True

    await flow.async_step_add_excluded_device(
        {"power_sensor": "sensor.wallbox_power", "is_ev_charger": False}
    )
    assert flow.excluded_devices[0]["is_ev_charger"] is False


async def test_options_flow_restores_and_saves_excluded_device_controls():
    entry = SimpleNamespace(
        entry_id="test-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "activity_sensor": "binary_sensor.ev_charging",
                    "dynamic_power_control": True,
                    "cover_home_when_active": True,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    form = await flow.async_step_add_excluded_device()
    defaults = _schema_defaults(form)

    assert defaults["dynamic_power_control"] is True
    assert defaults["cover_home_when_active"] is True
    assert defaults["activity_sensor"] == "binary_sensor.ev_charging"

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "activity_sensor": "binary_sensor.ev_charging",
            "dynamic_power_control": True,
            "cover_home_when_active": True,
        }
    )

    assert flow.excluded_devices[0]["dynamic_power_control"] is True
    assert flow.excluded_devices[0]["cover_home_when_active"] is True
    assert flow.excluded_devices[0]["activity_sensor"] == "binary_sensor.ev_charging"


async def test_options_flow_prefills_legacy_no_telemetry_sensor():
    entry = SimpleNamespace(
        entry_id="legacy-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.ev_state",
                    "ev_charger_no_telemetry": True,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    form = await flow.async_step_add_excluded_device()

    assert _schema_defaults(form)["activity_sensor"] == "sensor.ev_state"


async def test_no_telemetry_accepts_only_dedicated_activity_sensor():
    flow = MarstekVenusConfigFlow()

    form = await flow.async_step_add_excluded_device()
    validated = form["data_schema"](
        {
            "activity_sensor": "binary_sensor.ev_charging",
            "ev_charger_no_telemetry": True,
        }
    )

    await flow.async_step_add_excluded_device(validated)

    assert flow.excluded_devices[0]["power_sensor"] is None
    assert flow.excluded_devices[0]["activity_sensor"] == "binary_sensor.ev_charging"


async def test_no_telemetry_legacy_power_sensor_is_promoted_to_activity_sensor():
    flow = MarstekVenusConfigFlow()

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.ev_state",
            "ev_charger_no_telemetry": True,
        }
    )

    assert flow.excluded_devices[0]["power_sensor"] == "sensor.ev_state"
    assert flow.excluded_devices[0]["activity_sensor"] == "sensor.ev_state"


async def test_telemetry_device_requires_power_sensor():
    flow = MarstekVenusConfigFlow()

    result = await flow.async_step_add_excluded_device(
        {"activity_sensor": "binary_sensor.ev_charging"}
    )

    assert result["errors"] == {"power_sensor": "missing_power_sensor"}
    assert flow.excluded_devices == []


async def test_dynamic_power_control_requires_activity_sensor():
    flow = MarstekVenusConfigFlow()

    result = await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "dynamic_power_control": True,
        }
    )

    assert result["errors"] == {"activity_sensor": "missing_activity_sensor"}
    assert flow.excluded_devices == []


async def test_no_telemetry_device_requires_an_activity_or_legacy_sensor():
    flow = MarstekVenusConfigFlow()

    result = await flow.async_step_add_excluded_device(
        {"ev_charger_no_telemetry": True}
    )

    assert result["errors"] == {"activity_sensor": "missing_activity_sensor"}
    assert flow.excluded_devices == []


async def test_options_flow_keeps_fields_that_have_no_form_field():
    """Re-saving must not reset the Enabled switch or the Exclusion % slider."""
    entry = SimpleNamespace(
        entry_id="runtime-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "enabled": False,
                    "exclusion_pct": 60,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    await flow.async_step_add_excluded_device(
        {"power_sensor": "sensor.wallbox_power"}
    )

    assert flow.excluded_devices[0]["enabled"] is False
    assert flow.excluded_devices[0]["exclusion_pct"] == 60


async def test_options_flow_does_not_hand_runtime_fields_to_a_replacement():
    """Swapping the device at a position must not inherit its disabled state."""
    entry = SimpleNamespace(
        entry_id="replacement-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "enabled": False,
                    "exclusion_pct": 60,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    await flow.async_step_add_excluded_device(
        {"power_sensor": "sensor.heat_pump_power"}
    )

    assert flow.excluded_devices[0]["power_sensor"] == "sensor.heat_pump_power"
    assert flow.excluded_devices[0].get("enabled", True) is True
    assert "exclusion_pct" not in flow.excluded_devices[0]


async def test_options_flow_keeps_runtime_fields_when_only_activity_sensor_is_added():
    """The device is unchanged, so its Enabled state must survive the edit."""
    entry = SimpleNamespace(
        entry_id="activity-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "enabled": False,
                    "exclusion_pct": 60,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "activity_sensor": "binary_sensor.ev_charging",
            "dynamic_power_control": True,
        }
    )

    assert flow.excluded_devices[0]["activity_sensor"] == "binary_sensor.ev_charging"
    assert flow.excluded_devices[0]["enabled"] is False
    assert flow.excluded_devices[0]["exclusion_pct"] == 60


async def test_options_flow_keeps_runtime_fields_when_power_sensor_is_added():
    """Adding telemetry does not replace an activity-identified device."""
    entry = SimpleNamespace(
        entry_id="power-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": None,
                    "activity_sensor": "binary_sensor.ev_charging",
                    "ev_charger_no_telemetry": True,
                    "enabled": False,
                    "exclusion_pct": 60,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "activity_sensor": "binary_sensor.ev_charging",
        }
    )

    assert flow.excluded_devices[0]["power_sensor"] == "sensor.wallbox_power"
    assert flow.excluded_devices[0]["activity_sensor"] == "binary_sensor.ev_charging"
    assert flow.excluded_devices[0]["enabled"] is False
    assert flow.excluded_devices[0]["exclusion_pct"] == 60


def _profile_fingerprint(entry: SimpleNamespace) -> str:
    """Fingerprint the 28-day consumption profile reports source changes with."""
    profile = ConsumptionProfileTracker.__new__(ConsumptionProfileTracker)
    profile._aggregate_cache = {}
    profile._level_cache = {}
    profile._aggregate_cache_date = None
    profile._config_entry = entry
    profile._hass = SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Madrid"))
    return profile.configuration_fingerprint()


async def test_resaving_a_device_unchanged_is_not_a_source_change():
    """A no-op pass through the options flow must not read as a new source."""
    entry = SimpleNamespace(
        entry_id="profile-entry",
        data={
            "consumption_sensor": "sensor.grid",
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "included_in_consumption": True,
                    "enabled": False,
                    "exclusion_pct": 60,
                }
            ],
        },
    )
    before = _profile_fingerprint(entry)

    flow = _options_flow(entry)
    form = await flow.async_step_add_excluded_device()
    await flow.async_step_add_excluded_device(_schema_defaults(form))

    resaved = SimpleNamespace(
        entry_id=entry.entry_id,
        data={**entry.data, "excluded_devices": flow.excluded_devices},
    )
    assert _profile_fingerprint(resaved) == before

    changed = SimpleNamespace(
        entry_id=entry.entry_id,
        data={**entry.data, "excluded_devices": [
            {**flow.excluded_devices[0], "exclusion_pct": 40}
        ]},
    )
    assert _profile_fingerprint(changed) != before


async def test_initial_flow_saves_remaining_demand_sensor():
    flow = MarstekVenusConfigFlow()

    form = await flow.async_step_add_excluded_device()
    assert "remaining_demand_sensor" in _schema_fields(form)

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "remaining_demand_sensor": "sensor.evcc_charge_remaining_energy",
        }
    )

    assert (
        flow.excluded_devices[0]["remaining_demand_sensor"]
        == "sensor.evcc_charge_remaining_energy"
    )


async def test_initial_flow_stores_no_remaining_demand_sensor_by_default():
    flow = MarstekVenusConfigFlow()

    await flow.async_step_add_excluded_device({"power_sensor": "sensor.wallbox_power"})

    assert flow.excluded_devices[0]["remaining_demand_sensor"] is None


async def test_options_flow_prefills_remaining_demand_sensor():
    entry = SimpleNamespace(
        entry_id="claim-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "remaining_demand_sensor": "sensor.evcc_charge_remaining_energy",
                }
            ]
        },
    )
    flow = _options_flow(entry)

    form = await flow.async_step_add_excluded_device()

    assert (
        _schema_defaults(form)["remaining_demand_sensor"]
        == "sensor.evcc_charge_remaining_energy"
    )


async def test_options_flow_can_clear_remaining_demand_sensor():
    """Clearing the field must survive the merge with the stored device."""
    entry = SimpleNamespace(
        entry_id="claim-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.wallbox_power",
                    "remaining_demand_sensor": "sensor.evcc_charge_remaining_energy",
                    "enabled": False,
                }
            ]
        },
    )
    flow = _options_flow(entry)

    await flow.async_step_add_excluded_device({"power_sensor": "sensor.wallbox_power"})

    assert flow.excluded_devices[0]["remaining_demand_sensor"] is None
    # The switch-only key still survives the same merge.
    assert flow.excluded_devices[0]["enabled"] is False


async def test_options_flow_can_clear_prefilled_sensors_through_the_form():
    """A cleared selector must stay cleared once the form schema validates it (#975).

    The frontend drops a cleared optional field; a voluptuous default would put
    the stored sensor back, so the device could never lose it.
    """
    entry = SimpleNamespace(
        entry_id="clear-entry",
        data={
            "excluded_devices": [
                {
                    "power_sensor": "sensor.ev_power",
                    "activity_sensor": "sensor.smartevse_state",
                    "remaining_demand_sensor": "sensor.ev_remaining",
                    "remaining_demand_presence_sensor": "binary_sensor.ev_plugged",
                }
            ]
        },
    )
    flow = _options_flow(entry)

    form = await flow.async_step_add_excluded_device()
    submitted = form["data_schema"]({"power_sensor": "sensor.ev_power"})
    await flow.async_step_add_excluded_device(submitted)

    device = flow.excluded_devices[0]
    assert device["power_sensor"] == "sensor.ev_power"
    assert device["activity_sensor"] is None
    assert device["remaining_demand_sensor"] is None
    assert device["remaining_demand_presence_sensor"] is None


def _two_stored_devices(entry_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        entry_id=entry_id,
        data={
            "excluded_devices": [
                {"power_sensor": "sensor.ev_power", "enabled": True},
                {
                    "power_sensor": "sensor.heat_pump_power",
                    "enabled": False,
                    "exclusion_pct": 60,
                },
            ]
        },
    )


async def test_options_flow_removes_the_first_of_two_devices():
    """Removing device 1 must show device 2 next and keep its own settings."""
    flow = _options_flow(_two_stored_devices("remove-first"))

    form = await flow.async_step_add_excluded_device()
    assert "remove_device" in _schema_fields(form)
    more = await flow.async_step_add_excluded_device(
        form["data_schema"]({"power_sensor": "sensor.ev_power", "remove_device": True})
    )
    assert flow.excluded_devices == []
    assert _schema_defaults(more)["add_more"] is True

    form = await flow.async_step_add_more_excluded_devices({"add_more": True})
    assert form["description_placeholders"]["device_num"] == "2"
    assert _schema_defaults(form)["power_sensor"] == "sensor.heat_pump_power"
    more = await flow.async_step_add_excluded_device(
        form["data_schema"](_schema_defaults(form))
    )

    assert [d["power_sensor"] for d in flow.excluded_devices] == ["sensor.heat_pump_power"]
    assert flow.excluded_devices[0]["enabled"] is False
    assert flow.excluded_devices[0]["exclusion_pct"] == 60
    assert _schema_defaults(more)["add_more"] is False


async def test_options_flow_removes_the_last_device():
    flow = _options_flow(_two_stored_devices("remove-last"))

    form = await flow.async_step_add_excluded_device()
    await flow.async_step_add_excluded_device(form["data_schema"](_schema_defaults(form)))
    form = await flow.async_step_add_more_excluded_devices({"add_more": True})
    more = await flow.async_step_add_excluded_device(
        form["data_schema"]({"remove_device": True})
    )

    assert [d["power_sensor"] for d in flow.excluded_devices] == ["sensor.ev_power"]
    assert _schema_defaults(more)["add_more"] is False


async def test_new_device_form_has_no_remove_toggle():
    flow = _options_flow(SimpleNamespace(entry_id="new-device", data={}))
    assert "remove_device" not in _schema_fields(await flow.async_step_add_excluded_device())

    initial = MarstekVenusConfigFlow()
    assert "remove_device" not in _schema_fields(
        await initial.async_step_add_excluded_device()
    )


async def test_options_flow_legacy_device_without_the_field_round_trips():
    entry = SimpleNamespace(
        entry_id="legacy-claim-entry",
        data={"excluded_devices": [{"power_sensor": "sensor.wallbox_power"}]},
    )
    flow = _options_flow(entry)

    form = await flow.async_step_add_excluded_device()
    assert "remaining_demand_sensor" not in _schema_defaults(form)

    await flow.async_step_add_excluded_device({"power_sensor": "sensor.wallbox_power"})

    assert flow.excluded_devices[0]["remaining_demand_sensor"] is None


async def test_initial_flow_saves_presence_sensor():
    flow = MarstekVenusConfigFlow()

    form = await flow.async_step_add_excluded_device()
    assert "remaining_demand_presence_sensor" in _schema_fields(form)

    await flow.async_step_add_excluded_device(
        {
            "power_sensor": "sensor.wallbox_power",
            "remaining_demand_sensor": "sensor.evcc_charge_remaining_energy",
            "remaining_demand_presence_sensor": "binary_sensor.evcc_connected",
        }
    )

    assert (
        flow.excluded_devices[0]["remaining_demand_presence_sensor"]
        == "binary_sensor.evcc_connected"
    )


async def test_initial_flow_stores_no_presence_sensor_by_default():
    flow = MarstekVenusConfigFlow()

    await flow.async_step_add_excluded_device({"power_sensor": "sensor.wallbox_power"})

    assert flow.excluded_devices[0]["remaining_demand_presence_sensor"] is None


# --- Planned window (evcc and any scheduled load) -----------------------------

PLANNED = {
    "planned_start_sensor": "sensor.evcc_wallbox_plan_projected_start",
    "planned_end_sensor": "sensor.evcc_wallbox_plan_projected_end",
    "planned_energy_sensor": "sensor.evcc_wallbox_plan_energy",
    "planned_power_w": 11000.0,
    "planned_slots_entity": "sensor.evcc_wallbox_plan_slots",
}


@pytest.fixture(params=["initial", "options"])
def device_flow(request):
    """Both flows, the options one editing a stored device without the fields."""
    if request.param == "initial":
        return MarstekVenusConfigFlow()
    return _options_flow(
        SimpleNamespace(
            entry_id="planned-entry",
            data={"excluded_devices": [{"power_sensor": "sensor.wallbox_power"}]},
        )
    )


def _planned(*keys: str, **extra) -> dict:
    return {
        "power_sensor": "sensor.wallbox_power",
        **{key: PLANNED[key] for key in keys},
        **extra,
    }


@pytest.mark.parametrize(
    ("submitted", "errors"),
    [
        (
            _planned("planned_start_sensor", "planned_energy_sensor", "planned_power_w"),
            {"planned_end_sensor": "planned_window_incomplete"},
        ),
        (
            _planned("planned_end_sensor", "planned_energy_sensor", "planned_power_w"),
            {"planned_start_sensor": "planned_window_incomplete"},
        ),
        (
            _planned("planned_start_sensor", "planned_end_sensor", "planned_energy_sensor"),
            {"planned_power_w": "planned_window_needs_power"},
        ),
        (
            _planned("planned_slots_entity"),
            {"planned_power_w": "planned_window_needs_power"},
        ),
        (
            _planned("planned_start_sensor", "planned_end_sensor", "planned_power_w"),
            {"planned_energy_sensor": "planned_window_needs_energy"},
        ),
        (
            _planned("planned_start_sensor", "planned_end_sensor", "planned_slots_entity",
                     "planned_power_w"),
            {"planned_energy_sensor": "planned_window_needs_energy"},
        ),
    ],
    ids=["start-only", "end-only", "window-no-power", "slots-no-power",
         "window-no-energy", "window-and-slots-no-energy"],
)
async def test_planned_window_errors(device_flow, submitted, errors):
    result = await device_flow.async_step_add_excluded_device(submitted)

    assert result["errors"] == errors
    assert device_flow.excluded_devices == []


@pytest.mark.parametrize(
    "submitted",
    [
        _planned(*PLANNED),
        # The remaining demand is an energy source too.
        _planned("planned_start_sensor", "planned_end_sensor", "planned_power_w",
                 remaining_demand_sensor="sensor.evcc_charge_remaining_energy"),
        # Exact slots need no energy figure.
        _planned("planned_slots_entity", "planned_power_w"),
    ],
    ids=["all-five", "window-with-remaining-demand", "slots-with-power"],
)
async def test_planned_window_valid_save_stores_the_fields(device_flow, submitted):
    await device_flow.async_step_add_excluded_device(submitted)

    device = device_flow.excluded_devices[0]
    for key in PLANNED:
        assert device[key] == submitted.get(key), key


async def test_planned_fields_default_to_none(device_flow):
    form = await device_flow.async_step_add_excluded_device()
    assert set(PLANNED) <= _schema_fields(form)
    assert not set(PLANNED) & set(_schema_defaults(form))

    await device_flow.async_step_add_excluded_device(_planned())

    assert all(device_flow.excluded_devices[0][key] is None for key in PLANNED)


def _stored_planned_device(entry_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        entry_id=entry_id,
        data={
            "excluded_devices": [
                {"power_sensor": "sensor.wallbox_power", "enabled": False, **PLANNED}
            ]
        },
    )


async def test_options_flow_prefills_planned_fields():
    flow = _options_flow(_stored_planned_device("planned-prefill"))

    form = await flow.async_step_add_excluded_device()

    defaults = _schema_defaults(form)
    assert {key: defaults[key] for key in PLANNED} == PLANNED


async def test_options_flow_can_clear_planned_fields_through_the_form():
    """Cleared fields must stay cleared across the merge with the stored device."""
    flow = _options_flow(_stored_planned_device("planned-clear"))

    form = await flow.async_step_add_excluded_device()
    submitted = form["data_schema"]({"power_sensor": "sensor.wallbox_power"})
    await flow.async_step_add_excluded_device(submitted)

    device = flow.excluded_devices[0]
    assert all(device[key] is None for key in PLANNED)
    assert device["enabled"] is False


async def test_options_flow_resaves_planned_fields_unchanged():
    flow = _options_flow(_stored_planned_device("planned-resave"))

    form = await flow.async_step_add_excluded_device()
    await flow.async_step_add_excluded_device(form["data_schema"](_schema_defaults(form)))

    assert {key: flow.excluded_devices[0][key] for key in PLANNED} == PLANNED


COMPONENT = Path(__file__).parents[1] / "custom_components" / "omnibattery"
PLANNED_ERRORS = (
    "planned_window_incomplete",
    "planned_window_needs_power",
    "planned_window_needs_energy",
)


@pytest.mark.parametrize(
    "name", ["strings.json"] + [f"translations/{lang}.json" for lang in
                                ("ca", "de", "en", "es", "fr", "nl")]
)
def test_planned_fields_and_errors_are_translated(name):
    texts = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
    for section in ("config", "options"):
        step = texts[section]["step"]["add_excluded_device"]
        for key in PLANNED:
            assert step["data"][key], (section, key)
            assert step["data_description"][key], (section, key)
        assert (
            step["data_description"]["planned_start_sensor"]
            == step["data_description"]["planned_end_sensor"]
        )
        for key in PLANNED_ERRORS:
            assert texts[section]["error"][key], (section, key)
        # The managed-charger twin check lives on another branch.
        assert "planned_window_managed_charger" not in texts[section]["error"]
