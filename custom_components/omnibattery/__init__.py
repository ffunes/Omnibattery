"""The Omnibattery integration."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
# ponytail: the `datetime` platform submodule overwrites the package-level name
# `datetime` once HA loads it; runtime code uses this alias, annotations stay.
from datetime import datetime as _datetime
from typing import Any, Optional, Sequence

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    Platform,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
)
from homeassistant.core import CoreState, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import event as event_helpers
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

import voluptuous as vol
from pymodbus.exceptions import ConnectionException

from .infra.clock import local_now
from .const import (
    DOMAIN,
    NOTIFICATION_ID_PREFIX,
    CONF_ENABLE_PREDICTIVE_CHARGING,
    CONF_VACATION_MODE_ENABLED,
    CONF_CHARGING_TIME_SLOT,
    CONF_SOLAR_FORECAST_SENSOR,
    CONF_SOLAR_FORECAST_REMAINING_SENSOR,
    CONF_HOUSEHOLD_CONSUMPTION_SENSOR,
    CONF_SOLAR_PRODUCTION_SENSOR,
    CONF_SOLAR_PROFILE_MODE,
    SOLAR_PROFILE_MODES,
    DEFAULT_SOLAR_PROFILE_MODE,
    normalize_solar_profile_mode,
    CONF_MAX_CONTRACTED_POWER,
    CONF_OFFGRID_POWER_SENSOR,
    CONF_OFFGRID_METER_INVERTED,
    CONF_OFFGRID_MODE_ENABLED,
    CONF_OFFGRID_GRID_FORMER,
    CONF_THREE_PHASE_ENABLED,
    CONF_PHASE_1_CURRENT_SENSOR,
    CONF_PHASE_2_CURRENT_SENSOR,
    CONF_PHASE_3_CURRENT_SENSOR,
    CONF_BATTERY_PHASE,
    PHASE_THREE_PHASE,
    CONF_BATTERY_VERSION,
    CONF_DC_PV_CONNECTED,
    normalize_battery_phase,
    DEFAULT_THREE_PHASE_ENABLED,
    DEFAULT_BASE_CONSUMPTION_KWH,
    SOC_REEVALUATION_THRESHOLD,
    FLOOR_HYSTERESIS_PCT,
    CONF_ENABLE_WEEKLY_FULL_CHARGE,
    CONF_WEEKLY_FULL_CHARGE_DAY,
    CONF_ENABLE_WEEKLY_FULL_CHARGE_DELAY,
    CONF_WEEKLY_FULL_CHARGE_SKIP_DELAY,
    DEFAULT_WEEKLY_FULL_CHARGE_SKIP_DELAY,
    CONF_ENABLE_CHARGE_DELAY,
    CONF_DELAY_SAFETY_MARGIN_MIN,
    DEFAULT_DELAY_SAFETY_MARGIN_MIN,
    CONF_ENABLE_TEMP_CHARGE_LIMIT,
    DEFAULT_ENABLE_TEMP_CHARGE_LIMIT,
    CONF_TEMP_CHARGE_LIMIT_C,
    DEFAULT_TEMP_CHARGE_LIMIT_C,
    CONF_TEMP_CHARGE_LIMIT_BAND_C,
    DEFAULT_TEMP_CHARGE_LIMIT_BAND_C,
    CONF_TEMP_CHARGE_LIMIT_FLOOR_PCT,
    DEFAULT_TEMP_CHARGE_LIMIT_FLOOR_PCT,
    CONF_TEMP_LIMIT_APPLY_DISCHARGE,
    DEFAULT_TEMP_LIMIT_APPLY_DISCHARGE,
    CONF_CHARGE_DELAY_BALANCE_DEADBAND_KWH,
    DEFAULT_CHARGE_DELAY_BALANCE_DEADBAND_KWH,
    CONF_DELAY_SOC_SETPOINT_ENABLED,
    DEFAULT_DELAY_SOC_SETPOINT_ENABLED,
    CONF_DELAY_SOC_SETPOINT,
    DEFAULT_DELAY_SOC_SETPOINT,
    DELAY_SOC_SETPOINT_HYSTERESIS,
    DELAY_SAFETY_FACTOR,
    T_START_FALLBACK_HOUR,
    EVENING_REEVAL_HOURS_BEFORE_TEND,
    EVENING_REEVAL_FALLBACK_HOUR,
    CONF_PD_KP,
    CONF_PD_KD,
    CONF_PD_DEADBAND,
    CONF_PD_MAX_POWER_CHANGE,
    CONF_PD_DIRECTION_HYSTERESIS,
    DEFAULT_PD_KP,
    DEFAULT_PD_KD,
    DEFAULT_PD_DEADBAND,
    DEFAULT_PD_MAX_POWER_CHANGE,
    DEFAULT_PD_DIRECTION_HYSTERESIS,
    CONF_PD_MIN_CHARGE_POWER,
    CONF_PD_MIN_DISCHARGE_POWER,
    DEFAULT_PD_MIN_CHARGE_POWER,
    DEFAULT_PD_MIN_DISCHARGE_POWER,
    CONF_PD_RELAY_COOLDOWN,
    DEFAULT_PD_RELAY_COOLDOWN,
    RELAY_COOLDOWN_HOLD_POWER,
    CONF_PD_MIN_CYCLE_INTERVAL,
    DEFAULT_PD_MIN_CYCLE_INTERVAL,
    CONF_TARGET_GRID_POWER,
    DEFAULT_TARGET_GRID_POWER,
    CONF_NO_PD_MODE_ENABLED,
    CONF_CHARGE_PRIORITY,
    DEFAULT_CHARGE_PRIORITY,
    CONF_OBSERVED_CHARGE_PRIORITY,
    DEFAULT_OBSERVED_CHARGE_PRIORITY,
    CONF_PRIMARY_BATTERY,
    DEFAULT_PRIMARY_BATTERY,
    CONF_DISCHARGE_LAST_BATTERY,
    DEFAULT_DISCHARGE_LAST_BATTERY,
    CONF_PRIMARY_FEEDFORWARD_ENABLED,
    DEFAULT_PRIMARY_FEEDFORWARD_ENABLED,
    CONF_NO_PD_COMMAND_DELAY,
    DEFAULT_NO_PD_MODE_ENABLED,
    DEFAULT_NO_PD_COMMAND_DELAY,
    DEFAULT_GRID_FILTER_TAU,
    CONF_ENABLE_SYSTEM_POWER_LIMITS,
    CONF_SYSTEM_MAX_CHARGE_POWER,
    CONF_SYSTEM_MAX_DISCHARGE_POWER,
    DEFAULT_ENABLE_SYSTEM_POWER_LIMITS,
    DEFAULT_SYSTEM_MAX_CHARGE_POWER,
    DEFAULT_SYSTEM_MAX_DISCHARGE_POWER,
    CONF_CAPACITY_PROTECTION_ENABLED,
    CONF_GRID_IMPORT_WINDOW_15MIN,
    CONF_CAPACITY_PROTECTION_EXCLUDED_DEVICES,
    CONF_CAPACITY_PROTECTION_SOC_THRESHOLD,
    DEFAULT_CAPACITY_PROTECTION_SOC,
    CONF_MANUAL_MODE_ENABLED,
    CONF_BATTERY_MANUAL_MODE_ENABLED,
    CONF_PREDICTIVE_CHARGING_OVERRIDDEN,
    CONF_PREDICTIVE_CHARGING_MODE,
    CONF_PRICE_SENSOR,
    CONF_PRICE_INTEGRATION_TYPE,
    CONF_MAX_PRICE_THRESHOLD,
    CONF_DISCHARGE_PRICE_THRESHOLD,
    CONF_MAX_PRICE_THRESHOLD_ENABLED,
    CONF_DISCHARGE_PRICE_THRESHOLD_ENABLED,
    effective_price_threshold,
    CONF_MIN_ARBITRAGE_MARGIN,
    CONF_ROUND_TRIP_EFFICIENCY,
    DEFAULT_ROUND_TRIP_EFFICIENCY,
    CONF_SMART_PREDISCHARGE_ENABLED,
    CONF_NEGATIVE_INJECTION_THRESHOLD,
    CONF_PREDISCHARGE_RESERVE_SOC,
    CONF_PREDISCHARGE_EXPORT_MODE,
    PREDISCHARGE_EXPORT_MODE_AUTOMATIC,
    DEFAULT_SMART_PREDISCHARGE_ENABLED,
    DEFAULT_NEGATIVE_INJECTION_THRESHOLD,
    DEFAULT_PREDISCHARGE_RESERVE_SOC,
    CONF_NEGATIVE_PRICE_CHARGING_ENABLED,
    DEFAULT_NEGATIVE_PRICE_CHARGING_ENABLED,
    CONF_SOLAR_OFF_NEGATIVE_PRICE_ENABLED,
    DEFAULT_SOLAR_OFF_NEGATIVE_PRICE_ENABLED,
    CONF_SURPLUS_PRICE_HOLD_ENABLED,
    DEFAULT_SURPLUS_PRICE_HOLD_ENABLED,
    CONF_HIGH_PRICE_DISCHARGE_ENABLED,
    DEFAULT_HIGH_PRICE_DISCHARGE_ENABLED,
    CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED,
    DEFAULT_HIGH_PRICE_SURPLUS_EXPORT_ENABLED,
    CONF_HIGH_PRICE_DISCHARGE_MAX_POWER,
    default_high_price_discharge_max_power,
    CONF_SURPLUS_HOLD_MIN_SAVING,
    DEFAULT_SURPLUS_HOLD_MIN_SAVING,
    CONF_EXPORT_PRICE_SENSOR,
    CONF_EXPORT_PRICE_INTEGRATION_TYPE,
    CONF_ZONNEPLAN_EXPORT_BONUS_ENABLED,
    DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED,
    CONF_TD20_PRICE_PUNTA,
    CONF_TD20_PRICE_LLANO,
    CONF_TD20_PRICE_VALLE,
    CONF_TD20_EXPORT_PRICE,
    CONF_TD20_WORKDAY_ENTITY,
    CONF_FIXED_TARIFF_BANDS,
    CONF_FIXED_TARIFF_BASE_PRICE,
    CONF_AVERAGE_PRICE_SENSOR,
    CONF_DP_PRICE_DISCHARGE_CONTROL,
    CONF_RT_PRICE_DISCHARGE_CONTROL,
    CONF_PRICE_DISCHARGE_CONTROL,
    PREDICTIVE_MODE_TIME_SLOT,
    PREDICTIVE_MODE_DYNAMIC_PRICING,
    PREDICTIVE_MODE_REALTIME_PRICE,
    PRICE_INTEGRATION_NORDPOOL,
    PRICE_INTEGRATION_PVPC,
    PRICE_INTEGRATION_CKW,
    PRICE_INTEGRATION_EPEX,
    PRICE_INTEGRATION_ENTSOE,
    CONF_METER_INVERTED,
    CONF_PREDICTIVE_SAFETY_MARGIN_KWH,
    CONF_PREDICTIVE_SAFETY_MARGIN_PCT,
    CONF_PREDICTIVE_GRID_CHARGE_MARGIN_PCT,
    CONF_PREDICTIVE_MIN_SOC_FLOOR,
    DEFAULT_PREDICTIVE_MIN_SOC_FLOOR,
    CONF_ENABLE_MIN_SOC_FLOOR,
    CONF_ENABLE_HOURLY_BALANCE,
    CONF_HOURLY_BALANCE_TARGET_NET_WH,
    CONF_HOURLY_BALANCE_MAX_OFFSET_W,
    DEFAULT_HOURLY_BALANCE_TARGET_NET_WH,
    DEFAULT_HOURLY_BALANCE_MAX_OFFSET_W,
    BMS_DISCHARGE_CUTOFF_SOC,
    LOW_SOC_REFUSAL_CONFIRM_S,
    PD_READBACK_EVERY_N_WRITES,
    ACK_INEXACT_STREAK_WARN,
    FEEDFORWARD_STEP_FLOOR_W,
    FEEDFORWARD_CONFIRM_RATIO,
    FEEDFORWARD_CANDIDATE_MAX_AGE_S,
    FEEDFORWARD_COOLDOWN_S,
    FEEDFORWARD_PULSE_GUARD_S,
    PD_ZERO_CROSS_MIN_HOLD_S,
    ENGAGE_CAP_GRACE_S,
    ENGAGE_STARTED_W,
    START_READING_MAX_S,
    SLOW_SENSOR_WARNING_INTERVAL_S,
    MAX_SENSOR_STALE_S,
    MAIN_SENSOR_DEAD_S,
    SLOW_SENSOR_WARN_INTERVALS,
    SLOW_SENSOR_RECOVERY_INTERVALS,
    FORECAST_DATA_ISSUE_DELAY_S,
    MISSING_SENSOR_ISSUE_DELAY_S,
    HOT_PATH_READBACK_MAX_LATENCY_S,
    DISCHARGE_ENGAGE_GRACE_S,
    ENGAGE_GRACE_STEP_FACTOR,
    PD_QUALITY_RESTART_GAP_S,
    PD_QUALITY_RESTART_SETTLE_S,
    HIGH_SOC_CHARGE_TAPER_FLOOR,
    HIGH_SOC_CHARGE_TAPER_GRACE_S,
    IDLE_RUNAWAY_POWER_W,
    IDLE_RUNAWAY_GRACE_S,
    DISCHARGE_MIN_SOC_REENTRY_MARGIN,
    MIN_CHARGE_HYSTERESIS_PERCENT,
    EXCLUDED_DEVICE_SETTLE_S,
    DEBUG_CONTROL_LOOP_DETAIL,
)
from .infra.lifecycle import is_reload_pending
from .control.autonomous_mode import GRID_TARGET_W, AutonomousBatteryModeManager
from .control.charge_delay import ChargeDelayManager, _plan_owns_delay
from .control.charge_order import ChargeTurns
from .control import observed_priority, offgrid_former
from .control.residual_load import apply_guards, guards_pending
from .drivers.base import (
    AC_REGISTER_ONLY,
    DELIVERED_AC_POWER_KEY,
    InverterStatus,
    NativeOperatingMode,
    can_take_setpoint,
    has_connected_mppt_pv,
    is_observed,
    is_read_only,
    mppt_power_keys,
    supports_nom_mode,
)
from .drivers.registry import DEFAULT_BRAND, driver_class
from .control.discharge_reserve import DischargeReserveManager
from .control.high_price_discharge import HighPriceDischargeManager
from .control.surplus_price_hold import SurplusPriceHoldManager
from .infra.coordinator import MarstekVenusDataUpdateCoordinator
from .infra.mac_tracking import publishable_macs
from .infra.device_lookup import get_entry_device
from .no_battery import has_batteries, remove_battery_entities
from .infra.read_only import remove_read_only_controls, remove_unused_priority_select
from .notifications import HEALTH, async_dismiss, async_notify, load_categories, text
from .tracking.hourly_balance import HourlyBalanceManager
from .tracking.power_profile import PowerProfile
from .tracking.power_timing import PowerTiming
from .tracking.savings_tracker import (
    DirectionalEnergyTracker,
    SavingsTracker,
    has_price_source,
)
from .tracking.non_responsive_tracker import NonResponsiveTracker
from .tracking.charge_power_learner import (
    ChargePowerLearner,
    ChargeSample,
    planning_power_w,
)
from .tracking.daily_timeline import (
    ACTION_DISCHARGE,
    ACTION_GRID_CHARGE,
    ACTION_SOLAR_CHARGE,
    CONTEXT_CHARGE_DELAY,
    CONTEXT_DYNAMIC_PRICE,
    CONTEXT_HOURLY_BALANCE,
    CONTEXT_BATTERY_HOLD,
    CONTEXT_BATTERY_SALE,
    CONTEXT_NONE,
    CONTEXT_REALTIME_PRICE,
    CONTEXT_SETPOINT,
    CONTEXT_TIME_SLOT,
    DailyOperationTimelineManager,
    GRID_CHARGE_NOT_APPLICABLE,
    GRID_CHARGE_NOT_NEEDED,
    GRID_CHARGE_SCHEDULED,
)
from .control.pack_soc import (
    cell_voltage_profile,
    control_vmax,
    effective_min_soc,
    hardware_reserve_soc,
    soc_vs_ceiling,
)
from .control.weekly_full_charge import WeeklyFullChargeManager
from .control.max_soc_charge import MaxSocChargeManager
from .control.temperature_limit import TemperatureChargeLimitManager
from .control.phase_power_limit import PhasePowerLimiter
from .pricing import (
    DynamicPricingSchedule,
    PriceSlot,
    SLOT_PURPOSE_COMBINED,
    SLOT_PURPOSE_DEFICIT,
    SLOT_PURPOSE_NEGATIVE_PRICE,
    calculations,
)
from .pricing.engine import DynamicPricingEvaluationHorizon, PricingManager


# Predictive charging treats the configured/import ceiling as a regulation
# target.  A much larger, persistent physical overload is still a safety event,
# but it must be confirmed from fresh meter publications before the slot is
# forced through the idle/protection state machine.
_PREDICTIVE_HARD_LIMIT_CONFIRMATIONS = 3
_PREDICTIVE_HARD_LIMIT_MIN_MARGIN_W = 200.0

# Daily Operation classifies an otherwise solar-looking AC charge as grid-fed
# only after the net energy imported while charging exceeds this amount.  A
# quarter-hour energy threshold avoids repainting the source whenever the PD
# controller makes the meter oscillate by a few watts around zero.
_DAILY_OPERATION_GRID_CHARGE_ENERGY_KWH = 0.05  # 50 Wh
# Discharge blocks that keep stored energy for later (Daily Operation's
# "battery held" cells); the others stop the battery for another reason.
_DAILY_OPERATION_HOLD_SOURCES = frozenset(
    {"time_slot_floor_hold", "weekly_refill_hold", "weekly_full_hold", "price_reserve"}
)
# Setpoint overrides that export battery energy on purpose (its "sale" cells).
_DAILY_OPERATION_SALE_SOURCES = frozenset(
    {"high_price_discharge", "curtailment_predischarge"}
)
from .solar_forecast import (
    SolarForecastInput,
    get_configured_solar_forecast_sensor,
    normalize_solar_forecast_config,
    read_remaining_solar_kwh,
    read_solar_forecast_kwh,
)

_LOGGER = logging.getLogger(__name__)

# Charge taper is voltage-only. SOC is deliberately ignored near the top because
# some batteries report unstable SOC values while cell voltage remains reliable.
FULL_CHARGE_TAPER_STEPS = ()


# List of platforms to support.
PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.DATETIME,
]

# Sidebar dashboard panel served with the integration.
PANEL_URL_PATH = "omnibattery"
PANEL_STATIC_PATH = "/omnibattery_static"
PANEL_TITLE = "Omnibattery"
PANEL_ICON = "mdi:home-battery"
_PANEL_REGISTERED_KEY = "_panel_registered"
_STATIC_REGISTERED_KEY = "_panel_static_registered"


def _excluded_devices_panel_config(data: dict, ent_reg) -> list[dict]:
    """Return the excluded-load data the flow diagram needs.

    The entity registry lookup preserves live enable/disable toggles when their
    switch is loaded. The persisted value remains the fallback when a user has
    disabled that switch, in which case Home Assistant deliberately creates no
    state for it.
    """
    from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

    devices = []
    for index, device in enumerate(data.get("excluded_devices", [])):
        enabled_entity = ent_reg.async_get_entity_id(
            "switch",
            DOMAIN,
            f"{SYSTEM_UNIQUE_ID_PREFIX}excluded_device_enabled_{index}",
        )
        devices.append(
            {
                "power_sensor": device.get("power_sensor"),
                "included_in_consumption": device.get(
                    "included_in_consumption", True
                ),
                "enabled": device.get("enabled", True),
                "enabled_entity": enabled_entity,
                "is_ev_charger": device.get("is_ev_charger", False),
                # No-telemetry chargers animate from their state sensor;
                # legacy entries stored it in power_sensor.
                "activity_sensor": device.get("activity_sensor")
                or (
                    device.get("power_sensor")
                    if device.get("ev_charger_no_telemetry")
                    else None
                ),
                "ev_charger_no_telemetry": device.get("ev_charger_no_telemetry", False),
            }
        )
    # Managed chargers feed the diagram's EV node, kept apart from the other
    # excluded loads; their excluded twin (D10) is dropped so the car counts once.
    managed = []
    for charger in data.get("chargers", []):
        sensor = charger.get("power_sensor") or ent_reg.async_get_entity_id(
            "sensor", DOMAIN, f"omnibattery_charger_{charger['charger_key']}_power"
        )
        if sensor:
            managed.append({
                "power_sensor": sensor, "enabled": True,
                "included_in_consumption": not charger.get("outside_grid_meter"),
                # wired before the grid meter: the diagram adds it to the reading
                "outside_grid_meter": bool(charger.get("outside_grid_meter")),
                "enabled_entity": None, "is_ev_charger": True, "activity_sensor": None,
                "ev_charger_no_telemetry": False,
            })
    sensors = {m["power_sensor"] for m in managed}
    return [d for d in devices if d["power_sensor"] not in sensors] + managed


def _check_ev_charger_type_notice(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Ask once to mark EV chargers among excluded devices (dashboard only).

    Devices saved before the field existed lack the key; re-saving the excluded
    devices in the options flow writes it (True or False) and clears the issue.
    """
    issue_id = f"excluded_device_ev_type_{entry.entry_id}"
    if any("is_ev_charger" not in d for d in entry.data.get("excluded_devices", [])):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="excluded_device_ev_type",
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def _has_battery_reported_solar(coordinators) -> bool:
    """Return whether any connected model has an independent PV source."""
    return any(
        bool(
            has_connected_mppt_pv(coordinator)
            or getattr(
                getattr(coordinator, "capabilities", None),
                "has_solar_telemetry",
                False,
            )
        )
        for coordinator in coordinators or ()
    )


def _panel_solar_entity(coordinators, ent_reg, external_entity: str | None) -> str | None:
    """Choose the panel's complete solar source from live model capabilities.

    The system aggregate is preferred only when a connected battery really
    contributes independent PV. If the aggregate entity is not registered yet
    (the first registration happens before platforms finish) or no such battery
    exists, fall back to the configured external sensor.
    """
    if _has_battery_reported_solar(coordinators):
        solar_entity = ent_reg.async_get_entity_id(
            "sensor", DOMAIN, "marstek_venus_system_solar_power"
        )
        if solar_entity:
            return solar_entity
    return external_entity


async def _async_register_frontend_panel(hass: HomeAssistant, entry: ConfigEntry | None = None) -> None:
    """Register (or refresh) the custom sidebar panel.

    Serves the integration's ``frontend`` directory as a static path (once per
    HA run) and (re)registers the ``marstek-venus-panel`` web component as a
    sidebar panel on every setup, so the module URL and config payload refresh
    when the integration reloads. The configured grid/home power sensors are
    forwarded to the panel so the energy-flow diagram can wire its Grid/Home
    nodes without hardcoding.

    The module URL is cache-busted by the JS file's mtime so any edit to the
    dashboard is picked up by the browser after a reload — without needing an
    integration version bump.
    Non-critical: failures are logged but never block integration setup.
    """
    try:
        from pathlib import Path

        from homeassistant.components import frontend, panel_custom
        from homeassistant.components.http import StaticPathConfig

        frontend_dir = Path(__file__).parent / "frontend"
        domain_data = hass.data.setdefault(DOMAIN, {})

        # Static path can only be registered once per HA run.
        if not domain_data.get(_STATIC_REGISTERED_KEY):
            await hass.http.async_register_static_paths(
                [StaticPathConfig(PANEL_STATIC_PATH, str(frontend_dir), cache_headers=False)]
            )
            domain_data[_STATIC_REGISTERED_KEY] = True

        # Cache-bust by the JS file mtime (changes on every edit/deploy); fall
        # back to the integration version if the file can't be stat'd.
        js_file = frontend_dir / "marstek-panel.js"
        try:
            cache_bust = str(int(js_file.stat().st_mtime))
        except Exception:  # noqa: BLE001
            from homeassistant.loader import async_get_integration

            try:
                cache_bust = (await async_get_integration(hass, DOMAIN)).version or "0"
            except Exception:  # noqa: BLE001
                cache_bust = "0"

        panel_config = {"domain": DOMAIN, "title": PANEL_TITLE}
        if entry is not None:
            panel_config["daily_operation_timeline_entity"] = (
                "sensor.omnibattery_daily_operation_timeline"
            )
            from .const import (
                CONF_SOLAR_FORECAST_SENSOR,
                CONF_SOLAR_FORECAST_REMAINING_SENSOR,
                CONF_SOLAR_PRODUCTION_SENSOR,
            )

            data = entry.data
            if not has_batteries(data):
                # The panel hides the battery node, column, rows and tab.
                panel_config["no_batteries"] = True
            # consumption_sensor is the net grid meter (+import / -export) the PD
            # loop regulates — it is the Grid node of the flow diagram.
            if data.get("consumption_sensor"):
                panel_config["grid_entity"] = data["consumption_sensor"]
                # PD convention is +import / -export; if the user's meter is wired
                # the other way the integration negates it (meter_inverted). Forward
                # the flag so the panel applies the same sign to the Grid node and
                # the power-history chart.
                panel_config["grid_inverted"] = bool(data.get(CONF_METER_INVERTED, False))
            # Home node = the integration's derived Home Consumption aggregate sensor
            # (grid + battery AC + solar). The dedicated household sensor was removed
            # from the config flow, so the derived sensor is the single home source.
            # Resolve by the stable unique_id (never changes) instead of a literal
            # entity_id, so the link survives a user "Recreate entity IDs" rename to
            # sensor.omnibattery_home_consumption.
            from homeassistant.helpers import entity_registry as er

            ent_reg = er.async_get(hass)
            panel_config["excluded_devices"] = _excluded_devices_panel_config(
                data, ent_reg
            )
            home_eid = ent_reg.async_get_entity_id(
                "sensor", DOMAIN, "marstek_venus_system_home_consumption"
            )
            if home_eid:
                panel_config["home_entity"] = home_eid
            if data.get(CONF_SOLAR_FORECAST_SENSOR):
                panel_config["solar_forecast_entity"] = data[CONF_SOLAR_FORECAST_SENSOR]
            if data.get(CONF_SOLAR_FORECAST_REMAINING_SENSOR):
                panel_config["solar_forecast_remaining_entity"] = data[
                    CONF_SOLAR_FORECAST_REMAINING_SENSOR
                ]
            # Solar node click target. Use the capabilities of the live
            # coordinators, not the configured brand: Anker model identity is
            # discovered during connect and Solarbank Max AC must use only the
            # configured external sensor. The second panel registration at the
            # end of setup refreshes this payload after all models are known.
            coordinator_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
            coordinators = coordinator_data.get("coordinators", ())
            solar_eid = _panel_solar_entity(
                coordinators,
                ent_reg,
                data.get(CONF_SOLAR_PRODUCTION_SENSOR),
            )
            if solar_eid:
                panel_config["solar_entity"] = solar_eid

        # Remove any previous registration so the module URL / config refresh.
        # warn_if_unknown=False: on first setup after restart the panel isn't
        # registered yet, and HA would log "Removing unknown panel marstek-venus".
        try:
            frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
        except Exception:  # noqa: BLE001 - not registered yet is fine
            pass

        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_URL_PATH,
            webcomponent_name="marstek-venus-panel",
            module_url=f"{PANEL_STATIC_PATH}/marstek-panel.js?v={cache_bust}",
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            require_admin=False,
            config=panel_config,
        )
        domain_data[_PANEL_REGISTERED_KEY] = True
        _LOGGER.info(
            "Registered Marstek Venus sidebar panel at /%s (v=%s)", PANEL_URL_PATH, cache_bust
        )
    except Exception as e:  # noqa: BLE001 - panel is optional, never block setup
        _LOGGER.warning("Could not register Marstek Venus sidebar panel: %s", e)


@callback
def _async_unregister_frontend_panel(hass: HomeAssistant) -> None:
    """Remove the sidebar panel when the last config entry unloads."""
    if not hass.data.get(DOMAIN, {}).get(_PANEL_REGISTERED_KEY):
        return
    try:
        from homeassistant.components import frontend

        frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug("Error removing Marstek Venus panel: %s", e)
    finally:
        hass.data[DOMAIN][_PANEL_REGISTERED_KEY] = False


def _apply_driver_dynamic_limit(
    coordinator, current_limit: int, *, charging: bool = False
) -> int:
    """Narrow a charge or discharge limit to the live headroom the driver reports.

    Only DC-coupled hybrids report one: battery and PV share an inverter there,
    so the reachable discharge power falls as PV rises. Every other driver
    returns None and keeps its static envelope.

    Applied in the control path rather than on the coordinator's power
    properties on purpose — those also drive the user-facing power sliders, and
    a bound that moved with the sun would be unusable.

    ``charging`` asks the driver's ``dynamic_charge_limit_w`` instead. Only the
    Indevolt driver reports one: 0 while it cannot take commands (outside
    Realtime mode), and near full what its BMS takes while it tapers the
    charge. Every other driver returns None.
    """
    driver = getattr(coordinator, "driver", None)
    limiter = getattr(
        driver,
        "dynamic_charge_limit_w" if charging else "dynamic_discharge_limit_w",
        None,
    )
    if limiter is None:
        return current_limit
    try:
        dynamic = limiter(getattr(coordinator, "data", None) or {})
    except Exception:  # a driver must never break the control cycle
        _LOGGER.debug(
            "[%s] dynamic %s limit raised; keeping static limit",
            getattr(coordinator, "name", "?"),
            "charge" if charging else "discharge",
            exc_info=True,
        )
        return current_limit
    if dynamic is None or dynamic >= current_limit:
        return current_limit
    _LOGGER.debug(
        "[%s] %s limit narrowed %dW -> %dW by the driver",
        getattr(coordinator, "name", "?"),
        "charge" if charging else "discharge", current_limit, dynamic,
    )
    return max(0, int(dynamic))


def _floor_passthrough_w(controller, coordinator) -> Optional[int]:
    """Panel power a battery at its discharge floor may still deliver (#848), or None.

    Only at the floor, or in the re-entry band above it while latched: below
    it the panels must recharge it, past the band its normal limits apply. None
    too when the driver offers nothing, the battery already stopped delivering
    or the figure is under the PD's minimum discharge power.
    """
    passthrough_fn = getattr(getattr(coordinator, "driver", None), "floor_passthrough_w", None)
    data = getattr(coordinator, "data", None)
    if passthrough_fn is None or not data:
        return None
    passthrough = passthrough_fn(data)
    if (
        not passthrough
        or passthrough < controller.min_discharge_power
        or getattr(coordinator, "_discharge_refused_soc", None) is not None
    ):
        return None
    # The higher of the block's floor (slot override) and the availability one.
    floor = max(
        controller._effective_discharge_min_soc(coordinator)[0],
        effective_min_soc(coordinator),
    )
    soc = data.get("battery_soc", 0)
    if soc < floor or (
        soc > floor and not getattr(coordinator, "_discharge_min_soc_latched", False)
    ):
        return None
    return passthrough


def _delivered_toward(data: dict, cell_power: float, *, is_charge: bool) -> float:
    """Power (W, unsigned) delivered toward the commanded direction.

    Two independent signals can prove a move command is being followed: the cells
    (``battery_power``) and, on drivers that measure it, the device's own AC port
    (``DELIVERED_AC_POWER_KEY``). They disagree whenever PV feeds the same DC bus
    as the actuator — the battery can export the commanded discharge while its
    cells keep charging from surplus PV, or absorb a commanded charge straight
    from that PV with nothing crossing the AC port (issue #399). Judging on the
    cells alone reads the first case as 0 W out and excludes a healthy battery.

    Take whichever signal shows the command being obeyed. Drivers that publish no
    AC value keep the historical cell-only judgement unchanged.
    """
    sign = 1.0 if is_charge else -1.0
    delivered = sign * float(cell_power)
    ac_power = data.get(DELIVERED_AC_POWER_KEY)
    if ac_power is not None:
        delivered = max(delivered, sign * float(ac_power))
    return max(0.0, delivered)


def _charge_hysteresis_latch_is_stale(coordinator) -> bool:
    """Whether max_soc was raised above the ceiling the hysteresis latched under.

    Such a latch captured a lower, since-raised ceiling (e.g. Target SOC bumped
    back up after a temporary reduction) and must not hold the battery below the
    new target. A latch set below the ceiling by a BMS cutoff or the top-cell
    voltage is not stale: it holds until SOC falls through the hysteresis band,
    like a latch at the ceiling. A latch without a recorded ceiling is judged
    against its base SOC.
    """
    base = coordinator._hysteresis_base_soc
    if base is None:
        return False
    latched_under = getattr(coordinator, "_hysteresis_latch_max_soc", None)
    return coordinator.max_soc > (base if latched_under is None else latched_under)


def _top_cell_stops_charge(coordinator, effective_max_soc) -> bool:
    """Whether the top cell voltage ends a charge to 100%, whatever the SOC.

    Independent of the taper switch, but not of the taper support: a battery
    without one has a BMS that tapers past this voltage on its own (a Zendure
    was seen at 3.61 V at 93% SOC and still charging at 98%), and one high cell
    at 61% would hold it until its SOC fell (issue #884).
    """
    if effective_max_soc < 100:
        return False
    vmax = control_vmax(coordinator)
    return (
        vmax is not None
        and vmax >= cell_voltage_profile(coordinator).pause_v
        and coordinator.traits.supports_voltage_taper
    )


def _pricing_clock_now(controller) -> datetime:
    """Local wall-clock time from the pricing manager's injectable clock.

    Falls back to the system clock for the lightweight controller stand-ins
    used in tests, which carry no pricing manager.
    """
    clock = getattr(getattr(controller, "_pricing_mgr", None), "_now", None)
    return clock() if callable(clock) else local_now()


# Discharge blockers set for money, not for the battery's sake.
ECONOMIC_DISCHARGE_BLOCKERS = frozenset({
    "price_discharge",
    "price_reserve",
    "curtailment_negative_window",
    "weekly_refill_hold",
    "weekly_full_hold",
    "time_slot_floor_hold",
})
# Blockers the grid import cap overrides (#506): economics, schedule, EV.
# Never in here: min SOC, temperature, availability, phase limits, the
# low-SOC latch (none of them are registry blockers), the user's own
# per-battery discharge switch, and curtailment_floor, which guards the
# pre-discharge reserve.
POLICY_DISCHARGE_BLOCKERS = ECONOMIC_DISCHARGE_BLOCKERS | frozenset({
    "time_slot_discharge",
    "ev_pause",
    "ev_charging",
    "excluded_device_dynamic_power_control",
    "nom_telemetry",
    # A managed car is cut first at the cap; above it the battery may help.
    "managed_ev_settling",
})


def _no_batteries(controller) -> bool:
    """A home configured with no batteries: the meter, the prices and the car."""
    entry = getattr(controller, "config_entry", None)
    return not has_batteries(getattr(entry, "data", None) or {})


class ChargeDischargeController:
    """Controller to manage charge/discharge logic for all batteries."""

    def __init__(self, hass: HomeAssistant, coordinators: list[MarstekVenusDataUpdateCoordinator], consumption_sensor: str, config_entry: ConfigEntry):
        """Initialize the controller."""
        self.hass = hass
        self.coordinators = coordinators
        self.config_entry = config_entry
        self.primary_consumption_sensor = consumption_sensor
        self.offgrid_power_sensor = config_entry.data.get(CONF_OFFGRID_POWER_SENSOR)
        self.offgrid_meter_inverted = config_entry.data.get(
            CONF_OFFGRID_METER_INVERTED, False
        )
        self.offgrid_mode_enabled = bool(
            self.offgrid_power_sensor
            and config_entry.data.get(CONF_OFFGRID_MODE_ENABLED, False)
        )
        self.offgrid_grid_former = config_entry.data.get(CONF_OFFGRID_GRID_FORMER)

        # State tracking
        self.previous_sensor = None
        self.previous_power = 0
        self.first_execution = True
        self._phase_safety_pending = False

        # Grid meter options
        self.meter_inverted = config_entry.data.get(CONF_METER_INVERTED, False)
        # Phase protection is deliberately isolated from the global target
        # calculation.  It only constrains automatic battery assignments.
        self._phase_power_limiter = PhasePowerLimiter(hass, config_entry, self)
        # Native mode of the batteries that regulate on their own (NOM).
        self._autonomous_mode_mgr = AutonomousBatteryModeManager(hass, config_entry, self)

        # Load PD controller parameters from config (with backward-compatible defaults)
        self.deadband = config_entry.data.get(CONF_PD_DEADBAND, DEFAULT_PD_DEADBAND)
        self.kp = config_entry.data.get(CONF_PD_KP, DEFAULT_PD_KP)
        self.kd = config_entry.data.get(CONF_PD_KD, DEFAULT_PD_KD)
        self.max_power_change_per_cycle = config_entry.data.get(CONF_PD_MAX_POWER_CHANGE, DEFAULT_PD_MAX_POWER_CHANGE)
        self.direction_hysteresis = config_entry.data.get(CONF_PD_DIRECTION_HYSTERESIS, DEFAULT_PD_DIRECTION_HYSTERESIS)
        self.min_charge_power = config_entry.data.get(CONF_PD_MIN_CHARGE_POWER, DEFAULT_PD_MIN_CHARGE_POWER)
        self.min_discharge_power = config_entry.data.get(CONF_PD_MIN_DISCHARGE_POWER, DEFAULT_PD_MIN_DISCHARGE_POWER)
        # Relay anti-chatter (shut-off dwell). _relay_shutoff_since is stamped the
        # moment the controller first asks the battery to return to idle; the dwell
        # keeps it engaged at minimum power until _relay_cooldown_s elapses from that
        # instant, so the relay doesn't click off as soon as demand falls.
        self._relay_cooldown_s = config_entry.data.get(CONF_PD_RELAY_COOLDOWN, DEFAULT_PD_RELAY_COOLDOWN)
        self._relay_shutoff_since = None
        # Zero-cross hold (direction-flip dwell): stamped on the first cycle that
        # requests the opposite charge/discharge direction; the flip is clamped to
        # 0 until the request persists past the actuator settle window.
        self._zero_cross_since = None
        # Direction of the standing order and when it entered it, for
        # _cap_until_started.
        self._order_sign = 0
        self._order_sign_since = None
        # With several batteries: the demand of the last seconds, and the start of
        # each battery already seen delivering. See _cap_while_one_starts.
        self._recent_demand_w = []
        self._engage_delivered = {}
        # Batteries the others cover for while they start, and until when the
        # hand-over of one that has just started is still settling.
        self._covered_starts = []
        self._start_seen_until = None
        # True when this cycle's 0 W request came from the direction hysteresis
        # suppressing a flip (not from a real idle decision): the armed
        # zero-cross timer must survive it (#849).
        self._flip_hyst_suppressed = False
        # Event-driven cycle rate limit: drop grid-sensor triggers that arrive
        # closer together than this, so fast meters can't flood the Modbus bridge.
        # NOT raised to the slowest actuator's latency: a slow battery (Zendure HTTP)
        # must not throttle the shared loop for the whole fleet — the fast batteries
        # (Marstek) need to track the grid meter's full cadence. Slow-actuator pacing
        # belongs per-battery in the power distribution, not in the loop cadence.
        self._min_cycle_interval_s = config_entry.data.get(CONF_PD_MIN_CYCLE_INTERVAL, DEFAULT_PD_MIN_CYCLE_INTERVAL)
        self._last_cycle_monotonic = 0.0
        # Set by a cycle that found no new meter sample and kept the last command.
        self._cycle_kept_last_command = False
        self._timer_tick_paced = False
        self._background_tasks: set[asyncio.Task] = set()
        self._startup_dynamic_pricing_task: asyncio.Task | None = None
        self._unloading = False
        self.target_grid_power = config_entry.data.get(CONF_TARGET_GRID_POWER, DEFAULT_TARGET_GRID_POWER)
        # No-PD direct-tracking mode (opt-in): see _apply_no_pd_overrides. Overrides
        # are applied at the end of __init__, after the grid filter tau is set below.
        self.no_pd_mode_enabled = config_entry.data.get(CONF_NO_PD_MODE_ENABLED, DEFAULT_NO_PD_MODE_ENABLED)
        # Mixed-fleet control (see control/residual_load.py and control/charge_order.py).
        # Which battery is filled first, which serves the house first, and whether
        # that one is handed the real demand instead of waiting for a grid error.
        self.charge_priority = config_entry.data.get(CONF_CHARGE_PRIORITY, DEFAULT_CHARGE_PRIORITY)
        self.observed_charge_priority = config_entry.data.get(
            CONF_OBSERVED_CHARGE_PRIORITY, DEFAULT_OBSERVED_CHARGE_PRIORITY
        )
        self.primary_battery = config_entry.data.get(CONF_PRIMARY_BATTERY, DEFAULT_PRIMARY_BATTERY)
        self.discharge_last_battery = config_entry.data.get(
            CONF_DISCHARGE_LAST_BATTERY, DEFAULT_DISCHARGE_LAST_BATTERY
        )
        self.primary_feedforward_enabled = config_entry.data.get(
            CONF_PRIMARY_FEEDFORWARD_ENABLED, DEFAULT_PRIMARY_FEEDFORWARD_ENABLED
        )
        # Latched while there is a surplus to spare, so a cloud edge cannot toggle
        # the battery in step with the light.
        self._surplus_guard_latched = False
        # When the surplus that would latch it was first seen (None: not seen).
        self._surplus_guard_since = None
        self._no_pd_command_delay = config_entry.data.get(CONF_NO_PD_COMMAND_DELAY, DEFAULT_NO_PD_COMMAND_DELAY)
        self._no_pd_debounce_unsub = None  # cancel handle for a pending debounced cycle
        self._excluded_settle_unsub = None  # cancel handle for a pending settle wait (#1048)
        self.enable_system_power_limits = config_entry.data.get(
            CONF_ENABLE_SYSTEM_POWER_LIMITS,
            (
                (config_entry.data.get(CONF_SYSTEM_MAX_CHARGE_POWER, DEFAULT_SYSTEM_MAX_CHARGE_POWER) or 0) > 0
                or (config_entry.data.get(CONF_SYSTEM_MAX_DISCHARGE_POWER, DEFAULT_SYSTEM_MAX_DISCHARGE_POWER) or 0) > 0
            ),
        )
        self.system_max_charge_power = config_entry.data.get(CONF_SYSTEM_MAX_CHARGE_POWER, DEFAULT_SYSTEM_MAX_CHARGE_POWER)
        self.system_max_discharge_power = config_entry.data.get(CONF_SYSTEM_MAX_DISCHARGE_POWER, DEFAULT_SYSTEM_MAX_DISCHARGE_POWER)

        # Sensor filtering to avoid reacting to instantaneous spikes. Time-constant
        # EMA (alpha = elapsed/(tau+elapsed)) instead of a fixed N-sample average, so
        # the smoothing time stays constant under the variable event-driven cadence.
        self._grid_filter_tau = DEFAULT_GRID_FILTER_TAU  # seconds; larger = smoother but more lag
        self._grid_filter_ema = None    # filtered grid value (W); None until first sample

        # PID controller state variables (Ki currently disabled)
        self.ki = 0.0          # Integral gain (DISABLED - using pure PD control)
        self.error_integral = 0.0      # Accumulated error
        self.previous_error = 0.0      # Previous error for derivative
        self.dt = 2.0                  # Nominal control loop time (s); used to normalize cadence-dependent terms
        self.integral_decay = 0.90     # Leaky integrator: 10% decay per cycle

        # Derivative low-pass filter: smooth the noisy grid derivative so the D term
        # does not inject sensor/PWM/quantization noise into the output. EMA whose
        # alpha is computed per-cycle from real elapsed time (alpha = dt/(tau+dt)).
        self.derivative_tau = 3.0       # seconds; larger = smoother but more lag
        self.derivative_filtered = 0.0  # filtered derivative state

        # Feedforward step detection state (see _check_feedforward_step)
        self._step_candidate = None              # (baseline_error_w, jump_w, monotonic_ts) awaiting confirmation
        self._last_feedforward_monotonic = None  # monotonic ts of the last feedforward fire
        self._last_feedforward_sign = 0          # sign of the last fired jump (+1/-1)

        # Control-quality metrics surfaced via the system_pd_control_quality sensor
        # so the user can see the effect of the PD profile/sliders. Time-constant
        # EMAs (alpha = dt/(tau+dt)) keep the averaging window constant under the
        # variable event-driven cadence, like the rest of the loop.
        self._pd_quality_tau = 60.0      # seconds; metric averaging window
        self._pd_quality_rms_ema = None  # EMA of error^2 (W^2); sqrt -> RMS error
        self._pd_quality_osc_ema = 0.0   # EMA of error-sign changes per minute
        self._pd_quality_last_ts = None  # monotonic ts of last metric update
        # Separate from _pd_quality_last_ts, which is also bumped on skipped cycles
        # to keep the EMA step small when it resumes. Only this one marks a real
        # advance, so it is what tells the sensor its verdict has gone stale.
        self._pd_quality_last_advance_ts = None
        # Ignore the tracking transient after any setpoint/target step (hourly
        # balance, capacity protection, user target change, ...) so it doesn't
        # inflate RMS/oscillation. Source-agnostic: keys on active_target moving.
        self._pd_quality_step_grace_s = 10.0  # skip the metric this long after a step
        self._pd_quality_settle_until = 0.0   # monotonic deadline; skip while now < this
        self._pd_quality_prev_target = None   # previous active_target for step detection
        # Start of the warm-up after a restart (see PD_QUALITY_RESTART_GAP_S):
        # the end of the settle window until the first reading after it arrives,
        # then that reading's time. None when the metric is not warming up.
        self._pd_quality_warmup_start = None
        # True when the PD has no headroom to reduce the error (battery full while it
        # would charge, empty while it would discharge, or output pinned at the power
        # rail). Surfaced as the "battery_limited" quality state; not a tuning fault.
        self._pd_limited = False
        # True when the direction the grid error demands is not allowed to run
        # (charge delay, time slot, price/EV/solar-surplus block). The residual
        # error is then a muzzled loop, not a tuning fault: the metric skips it
        # and the sensor reports "blocked".
        self._pd_blocked = False
        # Both flags are written only in the PD tail, which many cycles never
        # reach (weekly full charge or predictive charging owning the cycle, max
        # SOC handling, manual mode, ...). Clearing them at the top of the cycle
        # therefore erased a verdict that was still true, while never clearing
        # them latched a stale one for the whole session. Each is instead stamped
        # when set and expires on its own; see pd_blocked / pd_limited.
        self._pd_flag_ttl_s = 60.0
        self._pd_limited_ts = None
        self._pd_blocked_ts = None

        # Measured-power anti-windup (back-calculation): re-anchor the incremental
        # base to the battery's real AC output when commanded power is not being
        # delivered (saturation/ramp lag not captured by the capacity clamp).
        self.saturation_backcalc_threshold = 150.0  # W shortfall to count as saturation
        self.saturation_backcalc_cycles = 3          # sustained cycles before re-anchoring
        self._saturation_cycles = 0
        # Re-anchoring is gated on a REAL limit being active (SOC/taper/blocker/cap):
        # a slow MQTT/HTTP actuator (e.g. Zendure) takes seconds to ramp, and that
        # ramp lag must NOT be mistaken for saturation or the base is yanked down to
        # the lagging measurement every few cycles and the command never reaches the
        # cap. The long fallback below still re-anchors on a sustained shortfall with
        # no known cause (e.g. unmodelled thermal derate), so windup stays bounded.
        self.saturation_backcalc_fallback_s = 15.0   # re-anchor after sustained unexplained shortfall
        self._saturation_shortfall_since = None

        # Oscillation detection for auto-reset
        self.sign_changes = 0           # Count of consecutive sign changes in error
        self.last_error_sign = 0        # Track sign of previous error (1, -1, or 0)
        self.oscillation_threshold = 3  # Reset PID after 3 sign changes

        # Last output sign for directional hysteresis
        self.last_output_sign = 0        # Track last output direction (1=charge, -1=discharge, 0=idle)

        # Stale sensor detection
        self._last_sensor_report_time = None    # datetime of last real sensor publication (HA last_reported)
        self._last_valid_meter_publication = None  # same clock, but read every cycle for health
        self._meter_wait_since = None           # utc time liveness began waiting for a first valid reading
        self._last_sensor_cadence_time = None   # latest publication consumed by the cadence detector
        self._last_control_sample_value = None  # last transformed value consumed by P/D
        self._control_sample_is_new = True      # result of the current control-loop sample
        self._stale_cycles = 0                  # consecutive cycles without a sensor publication
        self._max_sensor_stale_s = MAX_SENSOR_STALE_S
        self._consumption_sensor_issue = None   # invalid/missing state already logged this episode
        self._control_lock = asyncio.Lock()     # serialize control cycle across timer + sensor-event triggers
        self._grid_at_min_soc_last_ts = None     # last accumulation timestamp for grid-at-min-soc kWh integration
        self._slow_sensor_issue_created = False  # slow-sensor repair currently raised
        self._dead_sensor_issue_created = None   # dead-sensor repair raised (None: not checked yet this run)
        self._main_sensor_dead = False          # meter silent past MAIN_SENSOR_DEAD_S
        self._main_sensor_never_reported = False  # dead without a single valid reading in this run
        self._dead_meter_fallback_engaged = False  # automatic batteries stopped for it
        self._slow_sensor_intervals = 0         # consecutive slow sensor intervals
        self._fast_sensor_intervals = 0         # consecutive fast intervals used to clear the repair

        # Normal high-SOC charge protection. These must exist before the first
        # capacity calculation because _battery_power_limit() reads them.
        self._normal_balance_date = dt_util.now().date()
        self._normal_balance_voltage_tapered: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_bms_cutoff_active: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_bms_cutoff_retry_pending: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_bms_cutoff_retry_active: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_bms_cutoff_retry_accept_count: dict[MarstekVenusDataUpdateCoordinator, int] = {}
        self._normal_balance_bms_cutoff_measurement: dict[
            MarstekVenusDataUpdateCoordinator, str
        ] = {}
        self._normal_balance_phases: dict[MarstekVenusDataUpdateCoordinator, str] = {}
        self._normal_balance_measure_started: dict[MarstekVenusDataUpdateCoordinator, datetime] = {}
        self._normal_balance_last_delta_v: dict[MarstekVenusDataUpdateCoordinator, float] = {}
        # SOC recalibration override: keep charging past the taper when the
        # BMS reports a low SOC at the top voltage, until the BMS itself cuts off.
        self._normal_balance_recal_override: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_recal_cutoff_count: dict[MarstekVenusDataUpdateCoordinator, int] = {}
        self._normal_balance_recal_latched: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_recal_retry_pending: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_recal_retry_active: dict[MarstekVenusDataUpdateCoordinator, bool] = {}
        self._normal_balance_recal_first_cutoff_voltage: dict[MarstekVenusDataUpdateCoordinator, float] = {}
        self._max_soc_mgr = MaxSocChargeManager(hass, self)
        self._temp_limit_mgr = TemperatureChargeLimitManager(hass, self)
        # Temperature-based charge derate: settings must load before the first
        # capacity calculation because _battery_power_limit() reads them.
        self.temp_charge_limit_enabled = config_entry.data.get(CONF_ENABLE_TEMP_CHARGE_LIMIT, DEFAULT_ENABLE_TEMP_CHARGE_LIMIT)
        self._temp_charge_limit_c = config_entry.data.get(CONF_TEMP_CHARGE_LIMIT_C, DEFAULT_TEMP_CHARGE_LIMIT_C)
        self._temp_charge_limit_band_c = config_entry.data.get(CONF_TEMP_CHARGE_LIMIT_BAND_C, DEFAULT_TEMP_CHARGE_LIMIT_BAND_C)
        self._temp_charge_limit_floor_pct = config_entry.data.get(CONF_TEMP_CHARGE_LIMIT_FLOOR_PCT, DEFAULT_TEMP_CHARGE_LIMIT_FLOOR_PCT)
        self.temp_limit_apply_discharge = config_entry.data.get(CONF_TEMP_LIMIT_APPLY_DISCHARGE, DEFAULT_TEMP_LIMIT_APPLY_DISCHARGE)

        # Calculate dynamic anti-windup limits based on total system capacity
        self.max_charge_capacity = self._effective_system_capacity(coordinators, is_charging=True)
        self.max_discharge_capacity = self._effective_system_capacity(coordinators, is_charging=False)
        self.planning_charge_capacity = self._effective_system_capacity(
            coordinators, is_charging=True, planning=True
        )
        self.configured_charge_capacity = self.planning_charge_capacity

        # Load sharing state: track which batteries were active last cycle.
        # Active-battery lists stay here (sensor.py/switch.py and the control loop
        # read/mutate them); the wall-clock split holds live in PowerDistribution.
        self._active_discharge_batteries = []
        self._active_charge_batteries = []

        # Non-responsive battery tracking: excludes batteries that ACK commands but don't deliver power
        self._non_responsive = NonResponsiveTracker()
        # Alias to the tracker's internal dict for backward-compat with sensor.py diagnostics
        self._non_responsive_batteries = self._non_responsive.batteries
        # Direction engage grace: sign of the last commanded net power per battery
        # (+1 charge / -1 discharge / 0 idle / None stopped by Manual Mode, so
        # whatever comes next is a fresh start) and the time a move started.
        # Non-delivery is suppressed for the controller default (or the driver's
        # declared engage grace) after either direction flip so a slow inverter is
        # not excluded while it is engaging. See _set_battery_power.
        self._last_commanded_net_sign: dict[MarstekVenusDataUpdateCoordinator, int | None] = {}
        self._charge_engage_started: dict[MarstekVenusDataUpdateCoordinator, datetime] = {}
        self._discharge_engage_started: dict[MarstekVenusDataUpdateCoordinator, datetime] = {}
        # Top-of-charge taper grace: the time a battery was first seen charging
        # at SOC >= HIGH_SOC_CHARGE_TAPER_FLOOR, or with its top cell in the
        # taper zone, without clearing the 10%-of-commanded delivery bar. See
        # _check_non_delivery.
        self._high_soc_taper_started: dict[MarstekVenusDataUpdateCoordinator, datetime] = {}
        # Idle ramp-down grace: the time the commanded direction flipped from a
        # move into idle. The idle-runaway judgment is suppressed for
        # IDLE_RUNAWAY_GRACE_S after the flip so a battery still ramping down
        # (lagging battery_power telemetry) is not mistaken for a runaway.
        self._idle_commanded_started: dict[MarstekVenusDataUpdateCoordinator, datetime] = {}
        # Idle-runaway episode guard: True while a battery commanded idle is still
        # running free (issue #434), so the wake/re-assert fires once per episode
        # instead of every control cycle (which floods the log). Cleared when the
        # battery returns to idle or is commanded to move. See _set_battery_power.
        self._idle_runaway_handled: dict[MarstekVenusDataUpdateCoordinator, bool] = {}

        # Coordinators currently owned by a manual time-slot this cycle.
        # PD/predictive logic must not touch these — _set_battery_power short-circuits.
        self._manual_slot_owned: set = set()

        # Backup cooldown: prevents re-entering PD control right after a grid outage ends.
        # Format: coordinator -> datetime (UTC) until which the battery stays excluded
        self._backup_cooldown_until: dict = {}

        # EV charger no-telemetry state tracking
        self._ev_charging_states: dict[str, bool] = {}  # sensor_id -> is EV currently charging
        self._ev_pause_until: dict[str, Optional[datetime]] = {}  # sensor_id -> pause end time (UTC)
        
        # Predictive Grid Charging state
        self.predictive_charging_enabled = config_entry.data.get(CONF_ENABLE_PREDICTIVE_CHARGING, False)
        self.vacation_mode_enabled = config_entry.data.get(CONF_VACATION_MODE_ENABLED, False)
        load_categories(self.hass, config_entry.data)
        # Predictive charging windows: list of {start_time, end_time, days} dicts.
        # Legacy configs stored a single dict — normalize to a one-element list.
        _raw_slots = config_entry.data.get(CONF_CHARGING_TIME_SLOT, None)
        if isinstance(_raw_slots, dict):
            _raw_slots = [_raw_slots]
        self.charging_time_slots = _raw_slots or []
        self.solar_forecast_sensor = get_configured_solar_forecast_sensor(
            self, "today"
        )
        self.solar_forecast_remaining_sensor = get_configured_solar_forecast_sensor(
            self, "remaining"
        )
        self.solar_forecast_source: str | None = None
        self.solar_forecast_diagnostic_source: str | None = None
        self.solar_production_sensor = config_entry.data.get(CONF_SOLAR_PRODUCTION_SENSOR, None)
        self.solar_profile_mode = normalize_solar_profile_mode(
            config_entry.data.get(CONF_SOLAR_PROFILE_MODE, DEFAULT_SOLAR_PROFILE_MODE)
        )
        self.max_contracted_power = config_entry.data.get(CONF_MAX_CONTRACTED_POWER, 7000)

        # Derived Home Consumption sensor (our own aggregate). Resolved lazily by
        # stable unique_id once the entity exists, and used by ExternalLoads for
        # PV-surplus accounting (#421/#415). Survives a user "recreate entity IDs"
        # rename because the unique_id never changes.
        self.home_consumption_sensor: Optional[str] = None

        # Home consumption accumulator (24-hour integration of adjusted derived
        # home power). Owned by ConsumptionTracker (see consumption_tracker.py);
        # these public attrs remain on the controller so binary_sensor.py and
        # aggregate_sensors.py keep reading them.
        self._household_energy_accumulator = 0.0
        self._household_accumulator_date = None  # date when accumulator was last reset

        # Exact full-day energy totals, integrated from the REAL power sensors
        # (solar_production_sensor / derived home power) at control-loop cadence,
        # reset at local midnight, persisted/restored. Surfaced as the
        # system_daily_solar_energy / system_daily_home_energy sensors.
        self._daily_solar_energy_kwh = 0.0
        self._daily_solar_energy_date = None
        self._daily_home_energy_kwh = 0.0
        self._daily_home_energy_date = None
        # EV chargers' energy today (kWh), from their own power sensors; reset
        # with the home total. Surfaced as system_daily_ev_charger_energy.
        self._daily_ev_energy_kwh = 0.0
        # Exact daily grid import/export (kWh), sign-split from the net consumption
        # meter (+import / -export). Surfaced as system_daily_grid_import_energy /
        # system_daily_grid_export_energy. Shared reset date (one source sensor).
        self._daily_grid_import_energy_kwh = 0.0
        self._daily_grid_export_energy_kwh = 0.0
        self._daily_grid_energy_date = None
        # Stable reference captured by the full-day forecast evaluation. This
        # remains separate from the live remaining forecast used later today.
        self._daily_solar_forecast_initial_kwh = None
        self._daily_solar_forecast_initial_date = None

        # State tracking for predictive charging
        self.grid_charging_active = False  # True when mode is active
        self.last_evaluation_soc = None    # SOC at last check
        self.predictive_charging_overridden = config_entry.data.get(CONF_PREDICTIVE_CHARGING_OVERRIDDEN, False)
        self._grid_charging_initialized = False  # Flag for initialization
        # A predictive slot owns the automatic batteries for its whole lifetime.
        # A demand spike therefore moves it through an idle/settling/protection
        # state instead of yielding to normal PD (whose first sample can still
        # include the just-stopped grid charge).
        self._predictive_charge_suspended_for_demand = False
        self._predictive_demand_state = "charging"
        self._predictive_demand_fresh_samples = 0
        self._predictive_demand_recovery_samples = 0
        self._predictive_demand_transition_monotonic = 0.0
        self._predictive_protection_command_w = 0.0
        self._predictive_protection_reason = None
        self._predictive_hard_limit_samples = 0
        self._predictive_resume_charge_power = None
        # Batteries past their predictive target that may still take solar
        # surplus (issue #470): status info, not a charge blocker.
        self._predictive_solar_only_batteries: dict[str, dict] = {}
        self._last_decision_data = None  # Store last decision for diagnostics
        # Chronological forecast diagnostics survive later balance-only
        # re-evaluations, which replace _last_decision_data wholesale.
        self._last_chronological_diagnostics = None
        self._slot_entry_time = None  # When we first entered the time slot (for 5-min delay)
        self._predictive_charge_target_soc: Optional[dict] = None  # Per-battery grid-only SOC targets {coordinator: target_%}
        self._active_time_slot_quota_kwh: Optional[float] = None
        self._time_slot_floor_kwh: Optional[float] = None
        self._time_slot_chronological_plan = None
        self._time_slot_chronological_preview_date = None
        # Local date of the decision in force: Time Slot and Real-Time Price
        # plan only until midnight, so a window or cheap run still going after
        # midnight is re-evaluated for the new day.
        self._time_slot_eval_date = None
        self._time_slot_eval_at = None
        self._realtime_eval_date = None
        # Snapshot of the deficit-only target at entry to a typed dynamic-price
        # slot.  If a combined slot later loses its opportunistic purpose, this
        # avoids rebasing the same planned deficit on top of energy already stored.
        self._predictive_deficit_target_soc: Optional[dict] = None

        # Real-time Price Mode state
        self.average_price_sensor = config_entry.data.get(CONF_AVERAGE_PRICE_SENSOR, None)
        self._realtime_price_charging: bool = False  # True while actively charging in this mode

        # Dynamic Pricing Mode state
        self.predictive_charging_mode = config_entry.data.get(CONF_PREDICTIVE_CHARGING_MODE, PREDICTIVE_MODE_TIME_SLOT)
        self.price_sensor = config_entry.data.get(CONF_PRICE_SENSOR, None)
        self.price_integration_type = config_entry.data.get(CONF_PRICE_INTEGRATION_TYPE, PRICE_INTEGRATION_NORDPOOL)
        self.td20_price_punta = config_entry.data.get(CONF_TD20_PRICE_PUNTA)
        self.td20_price_llano = config_entry.data.get(CONF_TD20_PRICE_LLANO)
        self.td20_price_valle = config_entry.data.get(CONF_TD20_PRICE_VALLE)
        self.td20_export_price = config_entry.data.get(CONF_TD20_EXPORT_PRICE)
        self.td20_workday_entity = config_entry.data.get(CONF_TD20_WORKDAY_ENTITY)
        self.fixed_tariff_bands = config_entry.data.get(CONF_FIXED_TARIFF_BANDS)
        self.fixed_tariff_base_price = config_entry.data.get(CONF_FIXED_TARIFF_BASE_PRICE)
        self.max_price_threshold = effective_price_threshold(
            config_entry.data, CONF_MAX_PRICE_THRESHOLD, CONF_MAX_PRICE_THRESHOLD_ENABLED
        )
        self.discharge_price_threshold = effective_price_threshold(
            config_entry.data, CONF_DISCHARGE_PRICE_THRESHOLD, CONF_DISCHARGE_PRICE_THRESHOLD_ENABLED
        )
        self.min_arbitrage_margin = config_entry.data.get(CONF_MIN_ARBITRAGE_MARGIN, None)
        # None = measured (no fixed value set); see effective_round_trip_efficiency.
        self.round_trip_efficiency = config_entry.data.get(CONF_ROUND_TRIP_EFFICIENCY)
        self.smart_predischarge_enabled = config_entry.data.get(
            CONF_SMART_PREDISCHARGE_ENABLED, DEFAULT_SMART_PREDISCHARGE_ENABLED
        )
        self.negative_injection_threshold = config_entry.data.get(
            CONF_NEGATIVE_INJECTION_THRESHOLD, DEFAULT_NEGATIVE_INJECTION_THRESHOLD
        )
        self.predischarge_reserve_soc = config_entry.data.get(
            CONF_PREDISCHARGE_RESERVE_SOC, DEFAULT_PREDISCHARGE_RESERVE_SOC
        )
        # The deliberate-export policy is not configurable: anti-curtailment
        # always runs in "automatic", where the planner may use the fleet's own
        # discharge power but never selects more than the headroom it actually
        # needs. The ceiling a slider used to set is the one the batteries can
        # already deliver, so the slider could only ever disagree with the
        # system-wide discharge cap. The 0 W limit is what "not custom" means to
        # the pure planner (see pricing/curtailment.normalize_export_mode).
        self.predischarge_export_mode = PREDISCHARGE_EXPORT_MODE_AUTOMATIC
        self.predischarge_export_limit_w = 0.0
        self.negative_price_charging_enabled = config_entry.data.get(
            CONF_NEGATIVE_PRICE_CHARGING_ENABLED,
            DEFAULT_NEGATIVE_PRICE_CHARGING_ENABLED,
        )
        self.solar_off_negative_price_enabled = config_entry.data.get(
            CONF_SOLAR_OFF_NEGATIVE_PRICE_ENABLED,
            DEFAULT_SOLAR_OFF_NEGATIVE_PRICE_ENABLED,
        )
        self.surplus_price_hold_enabled = config_entry.data.get(
            CONF_SURPLUS_PRICE_HOLD_ENABLED, DEFAULT_SURPLUS_PRICE_HOLD_ENABLED
        )
        self.surplus_hold_min_saving = config_entry.data.get(
            CONF_SURPLUS_HOLD_MIN_SAVING, DEFAULT_SURPLUS_HOLD_MIN_SAVING
        )
        self.high_price_discharge_enabled = config_entry.data.get(
            CONF_HIGH_PRICE_DISCHARGE_ENABLED, DEFAULT_HIGH_PRICE_DISCHARGE_ENABLED
        )
        self.high_price_surplus_export_enabled = config_entry.data.get(
            CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED, DEFAULT_HIGH_PRICE_SURPLUS_EXPORT_ENABLED
        )
        # Not a stored setting: the export ceiling is the fleet's own discharge
        # power, already narrowed by the system-wide cap. See the const helper.
        self.high_price_discharge_max_power_w = default_high_price_discharge_max_power(
            config_entry.data
        )
        # Optional export/feed-in curve. Unset means "use the import curve",
        # which is what net metering makes correct.
        self.export_price_sensor = config_entry.data.get(CONF_EXPORT_PRICE_SENSOR, None)
        self.export_price_integration_type = config_entry.data.get(
            CONF_EXPORT_PRICE_INTEGRATION_TYPE, None
        )
        self.zonneplan_export_bonus_enabled = config_entry.data.get(
            CONF_ZONNEPLAN_EXPORT_BONUS_ENABLED,
            DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED,
        )
        # Single switch backing both DP and RT gating (they are mutually exclusive
        # modes). dp_price_discharge_control / rt_price_discharge_control stay
        # available as read-only properties below so pricing/engine.py, which reads
        # whichever one matches the active mode, needed no changes.
        self.price_discharge_control: bool = config_entry.data.get(CONF_PRICE_DISCHARGE_CONTROL, False)
        self._dp_daily_avg_price: Optional[float] = None  # Computed from price slots in _evaluate_dynamic_pricing
        self._dp_arbitrage_ceiling: Optional[float] = None  # Set per Dynamic Pricing evaluation (#649)
        self._dp_planning_end: Optional[datetime] = None  # Extended planning horizon of the last evaluation (#710)
        # Tibber is service-based (no price sensor): the engine polls tibber.get_prices
        # and caches the parsed slots here.
        # 2.0TD: {date: is_workday} answers of workday.check_date, see the engine.
        self._td20_workdays: dict = {}
        self._tibber_price_slots: list = []
        self._tibber_prices_fetched_at: Optional[datetime] = None
        # The official Nord Pool integration exposes the daily profile through
        # nordpool.get_prices_for_date rather than raw_today sensor attributes.
        self._nordpool_price_slots: list = []
        self._nordpool_prices_fetched_at: Optional[datetime] = None
        self._nordpool_price_source_key: Optional[tuple] = None
        self._energyzero_price_slots: dict[
            tuple[str, str, str], list[PriceSlot]
        ] = {}
        self._energyzero_prices_fetched_at: dict[
            tuple[str, str, str], datetime
        ] = {}

        # Price-based discharge control flag (set each cycle by pricing handlers, consumed by PD section)
        self._price_based_discharge_blocked: bool = False
        # Solar surplus excluded device flag (set each cycle by calculate_adjustment, consumed by PD section)
        self._solar_surplus_discharge_blocked: bool = False
        self._global_charge_blockers: dict[str, dict] = {}
        self._global_discharge_blockers: dict[str, dict] = {}
        self._battery_charge_blockers: dict[MarstekVenusDataUpdateCoordinator, dict[str, dict]] = {}
        self._battery_discharge_blockers: dict[MarstekVenusDataUpdateCoordinator, dict[str, dict]] = {}
        self._dynamic_pricing_schedule: Optional[DynamicPricingSchedule] = None
        self._dynamic_pricing_evaluated_date = None
        self._current_price_slot_active = False
        self._dp_eval_retry_count = 0  # Retry counter if tomorrow prices not available at 23:00
        self._dp_eval_retry_at = None  # When the deferred daily evaluation was last tried
        self._dp_held_slots: set = set()  # Booked slots a charge block is holding (starts)
        self._predictive_dispatch_errors = 0  # Consecutive failed predictive steps
        self._dp_pre_evaluated_slots: dict = {}  # slot.start (datetime) → should_charge (bool)
        self._dp_pre_evaluated_purposes: dict = {}  # slot.start → effective typed purpose
        self._dp_completed_slots: set = set()  # slot.start values completed in this plan
        self._predictive_target_decision = None  # decision the live deficit target was sized from
        self._dp_spent_decision = None  # that decision once a slot charged to it (see engine)
        self._active_dynamic_slot_purpose: Optional[str] = None
        self._price_data_status = "not_evaluated"
        self._price_health_last_check = None      # monotonic ts of last health poll
        self._price_data_bad_since = None         # monotonic ts price parsing started failing
        self._price_data_issue_created = False    # at most one Repairs creation per controller run
        self._price_data_issue_cleared = False    # first healthy check clears an issue persisted from an earlier run
        self._solar_forecast_bad_since = None     # monotonic ts the forecast sensor became unreadable
        self._solar_forecast_issue_created = False
        self._solar_forecast_issue_cleared = False
        self._solar_forecast_migration_issue_created = False
        self._missing_sensors_since = None     # monotonic ts a configured sensor entity went missing
        self._missing_sensors_reported = None  # entity ids named by the current Repairs issue
        # The issue is persistent, so one raised before a restart is restored as
        # active while _missing_sensors_reported starts empty. Without this flag
        # the first healthy check had nothing to clear it against.
        self._missing_sensors_issue_cleared = False
        self._dp_evening_reevaluated_date = None  # Prevent multiple evening re-evaluations per day
        self._dp_last_eval_at = None  # when the last DP (re)eval finished, plan changed or not (D#1105)
        self._dp_last_eval_soc = None  # avg SOC at last DP (re)eval; SOC-drop reeval reference (#411)
        self._dp_eval_projection = None  # ((time, delta_kwh), ...) the published plan projects from the last eval
        self._dp_eval_projection_capacity_kwh = 0.0  # fleet kWh converting that projection to SOC points
        self._dp_eval_rows = None  # ((start, end, solar, house, delta_kwh), ...) the optimizer plan's quarters, for the panel
        self._dp_planned_loads = ()  # PlannedLoad list the last control plan (DP or Time Slot) reserved
        self._dp_planned_basis = None  # (horizon end, price slots, solar surplus) they were estimated on; None: no plan yet
        self._dp_planned_overruns = ()  # (start, end) where house + planned load pass the import cap
        self._dp_planned_load_reeval_at = None  # last planned-load-driven re-evaluation (its wait starts here)
        self._dp_planned_load_reeval_step = 0  # which REEVAL_BACKOFF_MIN wait follows it
        self._dp_last_eval_excluded_claim_kwh = None  # excluded-device solar claim at last DP (re)eval (#341)
        self._dp_excluded_demand_reeval_at = None  # last claim-driven re-evaluation (its wait starts here)
        self._dp_excluded_demand_reeval_step = 0  # which REEVAL_BACKOFF_MIN wait follows it
        self._dp_last_eval_solar_remaining_kwh = None  # remaining solar forecast at last DP (re)eval
        self._dp_last_eval_solar_produced_kwh = None  # solar produced when that forecast was read
        self._dp_last_eval_solar_periods = None  # dated forecast periods at last DP (re)eval
        self._dp_price_publication_reeval_date = None  # day tomorrow's prices already triggered a replan
        self._dp_solar_forecast_reeval_at = None  # last forecast-driven re-evaluation (cooldown)
        self._dp_config_dirty = False  # a balance knob moved; rebuild on the next DP cycle
        self._predictive_balance_fingerprint = None  # seeded once the coordinators exist
        # Smart pre-discharge is runtime-only.  Plans are rebuilt after restart;
        # no plan or override is persisted in Home Assistant storage.
        self._curtailment_plan = None
        self._curtailment_runtime_status = "disabled"
        self._curtailment_runtime_reason = "disabled"
        self._curtailment_active = False
        self._curtailment_active_export_target_w = 0.0
        self._curtailment_solar_reserve_remaining_kwh = 0.0
        self._curtailment_opportunistic_space_kwh = 0.0
        self._curtailment_opportunistic_charge_reason = "not_calculated"
        self._curtailment_opportunistic_charge_limit_w = 0.0
        self._curtailment_opportunity_limited = False
        self._curtailment_opportunistic_target_soc = None
        self._curtailment_last_evaluation = None
        self._curtailment_last_planned_headroom_kwh = None
        self._curtailment_last_auto_replan = None
        self._pricing_mgr = PricingManager(hass, self)
        self._surplus_hold_mgr = SurplusPriceHoldManager(hass, self)
        self._high_price_discharge_mgr = HighPriceDischargeManager(hass, self)
        self._discharge_reserve_mgr = DischargeReserveManager(hass, self)
        # Per-cycle cache of the reserve, refreshed by the discharge blocker pass.

        # Consumption history for dynamic base consumption (7-day rolling average)
        # Owned by ConsumptionTracker; the list lives on the controller so
        # binary_sensor.py can read it as part of predictive_charging_active attrs.
        self._daily_consumption_history = []  # List of (date, consumption_kwh)

        # Grid import accumulator when batteries are at min_soc during discharge window
        self._daily_grid_at_min_soc_kwh = 0.0
        self._grid_at_min_soc_sensor = None  # Reference to HA sensor entity for state push

        # Manual mode state
        self.manual_mode_enabled = config_entry.data.get(CONF_MANUAL_MODE_ENABLED, False)

        # Setpoint offset registry (reference = 0 W grid flow)
        # - Additive offsets: summed to form the base target
        # - Absolute overrides: highest priority wins, replaces additive sum
        self._setpoint_offsets: dict[str, float] = {
            "user_target": self.target_grid_power,  # user's preference from config
        }
        self._setpoint_overrides: dict[str, tuple[int, float]] = {}  # source → (priority, value_w)

        self._rate_limiter_was_active = False
        self._rate_limiter_last_direction = 0
        self._rate_limiter_last_logged_change: float | None = None

        # Capacity Protection Mode state
        self.grid_import_window_enabled = ChargeDischargeController._grid_import_window_setting(
            self, config_entry.data
        )
        self.capacity_protection_enabled = config_entry.data.get(CONF_CAPACITY_PROTECTION_ENABLED, False)
        self.capacity_protection_soc_threshold = config_entry.data.get(CONF_CAPACITY_PROTECTION_SOC_THRESHOLD, DEFAULT_CAPACITY_PROTECTION_SOC)
        self._capacity_protection_active = False  # True while either peak-shaving mode intervenes
        self._excluded_included_adjustment = 0.0  # Tracks excluded device adjustment for included_in_consumption devices
        self._capacity_protection_status = {
            "active": False,
            "avg_soc": None,
            "soc_threshold": self.capacity_protection_soc_threshold,
            "estimated_house_load": None,
            "action": "idle",  # disabled, idle, shaving, conserving, charging
            "original_target": None,
            "adjusted_target": None,
        }
        self._capacity_protection_force_idle = False

        # Weekly Full Charge state
        self.weekly_full_charge_enabled = config_entry.data.get(CONF_ENABLE_WEEKLY_FULL_CHARGE, False)
        self.weekly_full_charge_day = config_entry.data.get(CONF_WEEKLY_FULL_CHARGE_DAY, "sun")
        self.weekly_full_charge_complete = False  # True when the weekly charge to 100% has completed
        self.last_checked_weekday = None  # Track day transitions for reset logic
        self.weekly_full_charge_registers_written = False  # True when register 44000 set to 100%
        self._weekly_charge_needs_restore = False  # True when day changed mid-charge and hardware restore is pending
        self._weekly_charge_saved_max_soc: dict[str, int] = {}  # coordinator.name → original max_soc before writing 100%

        # Unified Charge Delay state
        # Backward compat: new key takes priority, fallback to old keys
        self.charge_delay_enabled = config_entry.data.get(
            CONF_ENABLE_CHARGE_DELAY,
            config_entry.data.get(CONF_ENABLE_WEEKLY_FULL_CHARGE_DELAY, False)
        )
        self._delay_safety_margin_h = config_entry.data.get(CONF_DELAY_SAFETY_MARGIN_MIN, DEFAULT_DELAY_SAFETY_MARGIN_MIN) / 60.0
        self._charge_delay_balance_deadband_kwh = config_entry.data.get(CONF_CHARGE_DELAY_BALANCE_DEADBAND_KWH, DEFAULT_CHARGE_DELAY_BALANCE_DEADBAND_KWH)
        self._delay_soc_setpoint_enabled = config_entry.data.get(CONF_DELAY_SOC_SETPOINT_ENABLED, DEFAULT_DELAY_SOC_SETPOINT_ENABLED)
        self._delay_soc_setpoint = config_entry.data.get(CONF_DELAY_SOC_SETPOINT, DEFAULT_DELAY_SOC_SETPOINT)
        self._weekly_full_charge_skip_delay = config_entry.data.get(
            CONF_WEEKLY_FULL_CHARGE_SKIP_DELAY, DEFAULT_WEEKLY_FULL_CHARGE_SKIP_DELAY
        )
        # Share of the forecast sun each planner gives up (see
        # pricing.calculations.solar_safety_margin_kwh).
        # The stored value, else the learned one (refreshed again once the
        # tracker has loaded its history and every time a day closes).
        calculations.refresh_solar_safety_margin(self)
        self._predictive_min_soc_floor: float = config_entry.data.get(CONF_PREDICTIVE_MIN_SOC_FLOOR, DEFAULT_PREDICTIVE_MIN_SOC_FLOOR)
        # Backward-compat default: if the key is absent but floor > 0 was stored, keep it active.
        self._predictive_min_soc_floor_enabled: bool = config_entry.data.get(
            CONF_ENABLE_MIN_SOC_FLOOR,
            CONF_PREDICTIVE_MIN_SOC_FLOOR in config_entry.data and config_entry.data[CONF_PREDICTIVE_MIN_SOC_FLOOR] > 0,
        )
        self._charge_delay_unlocked = False       # True when delay has been unlocked today
        self._delay_setpoint_reached = False      # True once SOC first reached the setpoint
        self._charge_delay_mgr = ChargeDelayManager(hass, config_entry, self)
        self._balance_monitor = None  # Set from async_setup_entry after monitor is created
        # Learned sustained charge power per battery (#1021); set from
        # async_setup_entry once its store is loaded.
        self._charge_power_learner: ChargePowerLearner | None = None

        # Hourly Net Balance
        self.hourly_balance_enabled = config_entry.data.get(CONF_ENABLE_HOURLY_BALANCE, False)
        self._hourly_balance_mgr: HourlyBalanceManager | None = (
            HourlyBalanceManager(hass, config_entry, self)
            if CONF_ENABLE_HOURLY_BALANCE in config_entry.data else None
        )
        self._charge_delay_last_date = None       # For daily reset
        self._charge_delay_forecast_cache = None  # Last forecast value used for balance check
        self._charge_delay_forecast_source_cache = None
        self._charge_delay_forecast_conversion_cache = None
        self._charge_delay_profile_source_cache = None
        self._charge_delay_balance_needs_charge = True  # Cached balance result (conservative default)
        self._forecast_unavailable_since = None   # monotonic ts when a configured forecast sensor first read unavailable
        self._forecast_grace_s = 300              # hold the delay through forecast blips / HA-startup sensor loading before unlocking
        self._solar_t_start = None
        self._delay_last_log_time = 0           # Throttle logging to every 5 minutes
        self._force_full_charge = False         # Manual trigger via button, resets on day change

        # Unified status dict for the ChargeDelaySensor (read-only by sensor)
        self._charge_delay_status = {
            "state": "Disabled" if not self.charge_delay_enabled else "Idle",
            "target_soc": None,
            "forecast_kwh": None,
            "solar_t_start": None,
            "solar_t_end": None,
            "energy_needed_kwh": None,
            "remaining_solar_kwh": None,
            "remaining_consumption_kwh": None,
            "net_solar_kwh": None,
            "consumption_forecast_source": "legacy_daily",
            "profile_coverage_ratio": 0.0,
            "profile_days": 0,
            "profile_fallback_reason": None,
            "solar_forecast_source": None,
            "solar_forecast_diagnostic_source": None,
            "charge_time_h": None,
            "estimated_unlock_time": None,
            "projected_unlock_time": None,
            "estimated_setpoint_time": None,
            "unlock_reason": None,
            "safety_margin_min": int(self._delay_safety_margin_h * 60),
            "soc_setpoint": self._delay_soc_setpoint if self._delay_soc_setpoint_enabled else None,
        }

        # Minimal status dict for WeeklyFullChargeSensor (charge state only, not delay)
        self._weekly_charge_status = {
            "state": "Disabled" if not self.weekly_full_charge_enabled else "Idle",
        }

        # Weekly full charge management (owns its own Store internally)
        self._weekly_charge_mgr = WeeklyFullChargeManager(hass, config_entry, self)
        # Backward-compat alias to the manager's underlying Store
        self._store = self._weekly_charge_mgr.store

        # ConsumptionTracker owns its own Stores (consumption history, accumulators,
        # solar T_start). Set from async_setup_entry after the controller exists.
        self._consumption_tracker = None
        self._savings_tracker = None
        self._directional_energy = None
        self._power_profile = None
        self._charge_turns = None
        self._power_timing = None
        self._accumulation_frozen = False
        self._daily_operation_timeline = None
        self.daily_operation_timeline = None
        self._daily_operation_last_runtime_at: datetime | None = None
        self._daily_operation_grid_energy_date = None
        self._daily_operation_grid_energy_kwh = [0.0] * 96
        self._daily_operation_grid_energy_observed = [False] * 96
        self._daily_operation_last_decision_signature = None
        self._daily_operation_last_projection_signature = None
        self._daily_operation_last_projection_monotonic = 0.0

        # Apply no-PD direct-tracking overrides last, so they win over the PD params
        # loaded above (and the grid filter tau just set).
        self._apply_no_pd_overrides()

        _LOGGER.info("PD Controller initialized (user-configurable): Kp=%.2f, Ki=%.2f, Kd=%.2f, "
                     "Deadband=±%dW, Filter τ=%.1fs, Hysteresis=%dW, MaxChange=%dW/cycle, Limits: ±%dW",
                     self.kp, self.ki, self.kd,
                     self.deadband, self._grid_filter_tau, self.direction_hysteresis,
                     self.max_power_change_per_cycle, self.max_discharge_capacity)

        _LOGGER.info("Predictive Grid Charging: %s (ICP limit: %dW)",
                     "ENABLED" if self.predictive_charging_enabled else "DISABLED",
                     self.max_contracted_power if self.predictive_charging_enabled else 0)

        _LOGGER.info("Weekly Full Charge: %s (day: %s)",
                     "ENABLED" if self.weekly_full_charge_enabled else "DISABLED",
                     self.weekly_full_charge_day.upper() if self.weekly_full_charge_enabled else "N/A")

        _LOGGER.info("Charge Delay: %s (safety margin: %d min)",
                     "ENABLED" if self.charge_delay_enabled else "DISABLED",
                     int(self._delay_safety_margin_h * 60))

        _LOGGER.info("Capacity Protection: %s (SOC threshold: %d%%, grid import cap: %dW)",
                     "ENABLED" if self.capacity_protection_enabled else "DISABLED",
                     self.capacity_protection_soc_threshold,
                     self.max_contracted_power)

        _LOGGER.info("Hourly Net Balance: %s",
                     "ENABLED" if self.hourly_balance_enabled else "DISABLED")

    @property
    def dp_price_discharge_control(self) -> bool:
        """Back-compat alias for the merged price_discharge_control switch."""
        return self.price_discharge_control

    @property
    def rt_price_discharge_control(self) -> bool:
        """Back-compat alias for the merged price_discharge_control switch."""
        return self.price_discharge_control

    @property
    def predictive_charging_overridden(self) -> bool:
        """Predictive charging is paused: by the user, or by off-grid mode (no grid)."""
        return bool(
            getattr(self, "predictive_charging_user_overridden", False)
            or getattr(self, "offgrid_mode_enabled", False)
        )

    @predictive_charging_overridden.setter
    def predictive_charging_overridden(self, value: bool) -> None:
        self.predictive_charging_user_overridden = bool(value)

    @property
    def solar_curtailment_active(self) -> bool:
        """Daylight in which the price keeps the inverter off (D#719).

        The learned solar shape and safety margin leave that time out.
        """
        now = dt_util.now()
        if not any(
            start <= now.timestamp() < end
            for start, end in self._pricing_mgr.solar_off_windows()
        ):
            return False
        sunrise = self._consumption_tracker.calculate_sunrise()
        sunset = self._consumption_tracker.calculate_sunset()
        hour = now.hour + now.minute / 60
        return sunrise is not None and sunset is not None and sunrise <= hour < sunset

    @property
    def consumption_sensor(self) -> str:
        """Return the meter currently feeding control and derived statistics."""
        if self.offgrid_mode_enabled and self.offgrid_power_sensor:
            return self.offgrid_power_sensor
        return self.primary_consumption_sensor

    @property
    def consumption_sensor_ids(self) -> list[str]:
        """Return every meter that may become active without an entry reload."""
        return list(
            dict.fromkeys(
                sensor
                for sensor in (
                    self.primary_consumption_sensor,
                    self.offgrid_power_sensor,
                )
                if sensor
            )
        )

    def _reset_consumption_source_tracking(self) -> None:
        """Start a clean sample series after selecting a different meter."""
        self._grid_filter_ema = None
        self._last_sensor_report_time = None
        self._last_valid_meter_publication = None
        self._meter_wait_since = None
        self._last_sensor_cadence_time = None
        self._last_control_sample_value = None
        self._control_sample_is_new = True
        self._stale_cycles = 0
        self._consumption_sensor_issue = None

        tracker = getattr(self, "_consumption_tracker", None)
        if tracker is not None:
            tracker._daily_home_last_time = None
            tracker._daily_home_last_power_kw = None
            tracker._daily_grid_last_time = None
            tracker._daily_grid_last_power_kw = None

        hourly = getattr(self, "_hourly_balance_mgr", None)
        if hourly is not None:
            hourly._last_sample_monotonic = None
            hourly._last_grid_w = None

        directional = getattr(self, "_directional_energy", None)
        if directional is not None:
            directional._last = None

    def set_offgrid_mode(self, enabled: bool) -> None:
        """Select the alternate meter without changing any battery setting."""
        enabled = bool(enabled and self.offgrid_power_sensor)
        if enabled == self.offgrid_mode_enabled:
            return
        self.offgrid_mode_enabled = enabled
        # Left behind, the island target would make the grid export.
        getattr(self, "_setpoint_overrides", {}).pop("offgrid_former", None)
        self._reset_consumption_source_tracking()

    def _offgrid_former(self, *, in_island: bool = True):
        """The designated grid-forming battery, or None.

        By default only while off-grid mode is on: that is when its rule
        replaces the grid target and it leaves the automatic pool.
        """
        key = getattr(self, "offgrid_grid_former", None)
        if not key or (in_island and not getattr(self, "offgrid_mode_enabled", False)):
            return None
        return next(
            (c for c in self.coordinators if getattr(c, "device_key", None) == key),
            None,
        )

    def _offgrid_former_limits(self, former):
        """(t_charge, t_discharge, ceiling) for the former's SOC; None while unreadable."""
        soc = (getattr(former, "data", None) or {}).get("battery_soc")
        if soc is None or not former.is_available:
            return None
        state = getattr(self, "_offgrid_former_state", None)
        if state is None:
            state = self._offgrid_former_state = offgrid_former.FormerState()
        state.phase = offgrid_former.next_phase(
            state.phase, float(soc), float(getattr(former, "max_soc", None) or 100)
        )
        return offgrid_former.limits(
            state.phase,
            former.max_charge_power,
            self.min_charge_power,
            self.min_discharge_power,
            self.deadband,
        )

    def offgrid_solar_ceiling(self):
        """(ceiling W, phase) to copy to an external solar limiter, or None.

        Follows the former's SOC with the island on or off.
        """
        former = ChargeDischargeController._offgrid_former(self, in_island=False)
        limits = (
            None if former is None
            else ChargeDischargeController._offgrid_former_limits(self, former)
        )
        if limits is None:
            return None
        return limits[2], self._offgrid_former_state.phase

    def _offgrid_former_target(self, limits, reading):
        """Register this cycle's island target; return it with the command bounds."""
        state = self._offgrid_former_state
        target, low, high = offgrid_former.decide(
            state, time.monotonic(), reading, self.previous_power, limits[0], limits[1],
            gated=state.phase == offgrid_former.PHASE_NORMAL,
            min_charge_w=self.min_charge_power,
            deadband_w=self.deadband,
        )
        direction = "idle" if low == high else "charge" if high > 0 else "discharge"
        if (state.phase, direction) != state.mode:
            # A new target is not a load step: no derivative kick out of it.
            state.mode = (state.phase, direction)
            self.previous_error = reading - target
            self.derivative_filtered = 0.0
        self.set_setpoint_override("offgrid_former", target, priority=20)
        return target, low, high

    async def _offgrid_former_stop(self) -> None:
        """Blind island (meter or former unreadable): supports to 0 W, not their last command."""
        await self._stop_all_batteries_for_block("off-grid former")
        state = getattr(self, "_offgrid_former_state", None)
        if state is not None:
            state.mode = None

    def _schedule_charge_delay_state_save(self) -> None:
        """Persist charge delay latch state (delegates to ChargeDelayManager)."""
        self._charge_delay_mgr.schedule_save()

    @staticmethod
    def _daily_operation_float(value: Any, default: float = 0.0) -> float:
        """Return a finite float for the dashboard boundary."""
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return default
        return parsed if math.isfinite(parsed) else default

    def _daily_operation_mode(self) -> str:
        """Return the stable mode name used by the timeline contract."""
        raw = str(getattr(self, "predictive_charging_mode", "normal") or "normal")
        normalized = raw.strip().lower().replace("-", "_").replace(" ", "_")
        if normalized in {PREDICTIVE_MODE_DYNAMIC_PRICING, "dynamic"}:
            return "dynamic_pricing"
        if normalized in {PREDICTIVE_MODE_REALTIME_PRICE, "real_time_price", "realtime"}:
            return "realtime_price"
        if normalized in {PREDICTIVE_MODE_TIME_SLOT, "timeslot"}:
            return "time_slot"
        return normalized or "normal"

    def _daily_operation_accumulate_grid_charge_energy(
        self,
        now: datetime,
        grid_power_w: float,
        duration_s: float,
        *,
        charging: bool,
    ) -> float | None:
        """Return net grid energy observed while charging in this quarter-hour.

        Import is positive and export is negative, so short PD oscillations
        cancel as energy instead of changing the charge source sample by
        sample.  The 96 wall-clock bins deliberately mirror the timeline; both
        occurrences of a repeated DST hour therefore contribute to the same
        displayed cell.
        """
        local_date = now.date()
        if getattr(self, "_daily_operation_grid_energy_date", None) != local_date:
            self._daily_operation_grid_energy_date = local_date
            self._daily_operation_grid_energy_kwh = [0.0] * 96
            self._daily_operation_grid_energy_observed = [False] * 96

        index = now.hour * 4 + now.minute // 15
        energy = getattr(self, "_daily_operation_grid_energy_kwh", None)
        observed = getattr(self, "_daily_operation_grid_energy_observed", None)
        if not isinstance(energy, list) or len(energy) != 96:
            energy = [0.0] * 96
            self._daily_operation_grid_energy_kwh = energy
        if not isinstance(observed, list) or len(observed) != 96:
            observed = [False] * 96
            self._daily_operation_grid_energy_observed = observed

        if (
            charging
            and math.isfinite(grid_power_w)
            and math.isfinite(duration_s)
            and duration_s > 0.0
        ):
            energy[index] += grid_power_w * min(duration_s, 60.0) / 3_600_000.0
            observed[index] = True

        return energy[index] if observed[index] else None

    def _daily_operation_delay_unlock(self, now: datetime) -> datetime | None:
        """Return today's runtime delay boundary as a local datetime."""
        raw = (getattr(self, "_charge_delay_status", {}) or {}).get(
            "estimated_unlock_time"
        )
        if raw is None or raw == "":
            return None
        candidate = raw if isinstance(raw, _datetime) else None
        if candidate is None:
            text = str(raw).strip()
            try:
                candidate = _datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                try:
                    hour_text, minute_text = text.split(":", 1)
                    candidate = now.replace(
                        hour=int(hour_text),
                        minute=int(minute_text),
                        second=0,
                        microsecond=0,
                    )
                except (TypeError, ValueError):
                    return None
        if candidate.tzinfo is None:
            return candidate.replace(tzinfo=now.tzinfo)
        return (
            candidate.astimezone(now.tzinfo)
            if now.tzinfo is not None
            else candidate
        )

    @staticmethod
    def _daily_operation_weekly_delay_bypass(controller: Any) -> bool:
        """Return whether weekly full charge bypasses the solar delay."""
        weekly_override = getattr(controller, "_balance_monitor_overrides_delay", None)
        if not callable(weekly_override):
            return False
        try:
            return bool(weekly_override())
        except Exception:  # noqa: BLE001 - the timeline must not gate control
            _LOGGER.debug(
                "Weekly charge-delay override check failed",
                exc_info=True,
            )
            return False

    def _daily_operation_delay_active(self) -> bool:
        """Return whether Charge Delay is currently blocking grid charging."""
        if ChargeDischargeController._daily_operation_weekly_delay_bypass(self):
            return False
        if (
            not getattr(self, "charge_delay_enabled", False)
            or getattr(self, "_charge_delay_unlocked", False)
        ):
            return False
        state = str(
            (getattr(self, "_charge_delay_status", {}) or {}).get("state", "")
        ).strip().lower()
        return state.startswith("delayed") or state in {
            "waiting for forecast",
            "waiting for solar",
        }

    def _daily_operation_setpoint_enabled(self) -> bool:
        """Return whether the Charge Delay SOC setpoint is actually in effect.

        The setpoint is a sub-feature of Charge Delay: the controller ignores it
        when the delay is off (``is_charge_delayed`` returns early), so the
        timeline must not paint the setpoint marker either.
        """
        return bool(
            getattr(self, "charge_delay_enabled", False)
            and getattr(self, "_delay_soc_setpoint_enabled", False)
        )

    def _daily_operation_hourly_balance_context(self, action_mask: int) -> int:
        """Classify a measured action driven by the hourly net-balance offset.

        The physical action remains a grid charge or battery discharge. The
        hourly-balance context only explains the active setpoint correction;
        future projections deliberately do not use it because the future grid
        signal is not known.
        """
        manager = getattr(self, "_hourly_balance_mgr", None)
        if (
            manager is None
            or not getattr(self, "hourly_balance_enabled", False)
            or not (action_mask & (ACTION_GRID_CHARGE | ACTION_DISCHARGE))
        ):
            return CONTEXT_NONE

        try:
            status = manager.get_status_dict()
        except Exception:  # noqa: BLE001 - timeline classification is optional
            return CONTEXT_NONE
        if not isinstance(status, dict) or status.get("in_active_slot") is False:
            return CONTEXT_NONE

        try:
            offset_w = float(status.get("offset_w", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            return CONTEXT_NONE
        if not math.isfinite(offset_w) or abs(offset_w) <= 10.0:
            return CONTEXT_NONE

        # Positive offset asks the PD controller to import/charge; negative
        # offset asks it to export/discharge. Do not label an unrelated solar
        # charge as hourly-balance grid charging when no grid action was seen.
        if offset_w > 0.0 and action_mask & ACTION_GRID_CHARGE:
            return CONTEXT_HOURLY_BALANCE
        if offset_w < 0.0 and action_mask & ACTION_DISCHARGE:
            return CONTEXT_HOURLY_BALANCE
        return CONTEXT_NONE

    @staticmethod
    def _daily_operation_capture(profile: Any, source: str) -> Any:
        """Adapt a profile's bounded live capture without exposing its object."""
        if profile is None:
            return None
        capture = profile
        method = getattr(profile, "current_day_capture", None)
        if callable(method):
            try:
                capture = method()
            except Exception:  # noqa: BLE001 - telemetry must never stop control
                return None
        if isinstance(capture, dict):
            result = dict(capture)
            result.setdefault("source", source)
            return result
        return capture

    def _daily_operation_runtime_decision(
        self, now: datetime, *, sample_duration_s: float = 0.0
    ) -> dict[str, Any]:
        """Build one measured controller decision for the open quarter-hour."""
        mode = self._daily_operation_mode()
        predictive_enabled = bool(getattr(self, "predictive_charging_enabled", False))
        context_mask = CONTEXT_NONE
        if predictive_enabled:
            if mode == "dynamic_pricing":
                context_mask |= CONTEXT_DYNAMIC_PRICE
            elif mode == "time_slot":
                context_mask |= CONTEXT_TIME_SLOT
            elif mode == "realtime_price":
                context_mask |= CONTEXT_REALTIME_PRICE

        grid_active = bool(
            getattr(self, "grid_charging_active", False)
            or getattr(self, "_realtime_price_charging", False)
        )
        solar_power_w = None
        tracker = getattr(self, "_consumption_tracker", None)
        read_solar = getattr(tracker, "_read_total_solar_power_kw", None)
        if callable(read_solar):
            try:
                solar_power_kw = self._daily_operation_float(read_solar(), math.nan)
                if math.isfinite(solar_power_kw):
                    solar_power_w = max(0.0, solar_power_kw * 1000.0)
            except Exception:  # noqa: BLE001 - classification is diagnostic only
                solar_power_w = None
        solar_measured = solar_power_w is not None and solar_power_w > 10.0
        # Prefer the raw transformed grid sample integrated immediately before
        # this timeline refresh. ``previous_sensor`` is the fallback used by
        # lightweight tests and installations without the accumulator.
        raw_grid_power_kw = self._daily_operation_float(
            getattr(tracker, "_daily_grid_last_power_kw", None), math.nan
        )
        grid_power_w = (
            raw_grid_power_kw * 1000.0
            if math.isfinite(raw_grid_power_kw)
            else self._daily_operation_float(
                getattr(self, "previous_sensor", None), math.nan
            )
        )
        total_capacity = 0.0
        total_stored = 0.0
        for coordinator in getattr(self, "coordinators", ()):
            data = getattr(coordinator, "data", None) or {}
            capacity = self._daily_operation_float(
                data.get("battery_total_energy"), math.nan
            )
            soc = self._daily_operation_float(data.get("battery_soc"), math.nan)
            if math.isfinite(capacity) and capacity > 0.0 and math.isfinite(soc):
                total_capacity += capacity
                total_stored += capacity * max(0.0, min(100.0, soc)) / 100.0
        system_soc = (
            total_stored / total_capacity * 100.0 if total_capacity > 0.0 else None
        )
        total_power = 0.0
        charge_power = 0.0
        discharge_power = 0.0
        measured = False
        positive_batteries = 0
        negative_batteries = 0
        action_mask = 0
        direct_solar_charge = False
        external_ac_charge = False
        explicit_grid_charge = False
        ac_grid_draw_with_direct_pv = False
        for coordinator in getattr(self, "coordinators", ()):
            if self._is_battery_manual_owned(coordinator):
                continue
            delivered = self._coordinator_delivered_power(coordinator)
            if delivered is None:
                continue
            parsed = self._daily_operation_float(delivered, math.nan)
            if not math.isfinite(parsed):
                continue

            # AC power alone misses DC-coupled PV charging on Venus A/D and
            # aggregate-PV devices. Mirror the system battery-cell sensor:
            # cell power = AC-side battery flow + direct PV, with positive
            # meaning that energy is entering the cells.
            data = getattr(coordinator, "data", None) or {}
            capabilities = getattr(coordinator, "capabilities", None)
            has_mppt = has_connected_mppt_pv(coordinator)
            has_aggregate_pv = bool(
                getattr(capabilities, "has_solar_telemetry", False)
            )
            direct_pv_w = 0.0
            if has_mppt:
                for key in mppt_power_keys(coordinator):
                    value = self._daily_operation_float(data.get(key), math.nan)
                    if math.isfinite(value) and value >= 0.0:
                        direct_pv_w += value
            elif has_aggregate_pv:
                value = self._daily_operation_float(
                    data.get("solar_power"), math.nan
                )
                if math.isfinite(value) and value >= 0.0:
                    direct_pv_w = value

            cell_power = parsed
            register_w = coordinator.driver.ac_contribution_w(data, AC_REGISTER_ONLY)
            ac_power = self._daily_operation_float(
                None if register_w is None else -register_w, math.nan
            )
            if math.isfinite(ac_power) and (has_mppt or has_aggregate_pv):
                offgrid_power = 0.0
                if coordinator.driver.inverter_status(data) is InverterStatus.BACKUP:
                    candidate = self._daily_operation_float(
                        data.get("ac_offgrid_power"), math.nan
                    )
                    if math.isfinite(candidate):
                        offgrid_power = candidate
                # Only MPPT PV is added: Anker SB4's ac_power is the negated pack
                # power, which already includes its aggregate PV (#738).
                cell_power = -ac_power - offgrid_power + (
                    direct_pv_w if has_mppt else 0.0
                )

            measured = True
            total_power += cell_power
            if cell_power > 10.0:
                charge_power += cell_power
                positive_batteries += 1
                if direct_pv_w > 10.0:
                    direct_solar_charge = True
                else:
                    external_ac_charge = True
                ac_draws_from_grid = math.isfinite(ac_power) and ac_power < -10.0
                if grid_active and (
                    not math.isfinite(ac_power) or ac_draws_from_grid
                ):
                    explicit_grid_charge = True
                if direct_pv_w > 10.0 and ac_draws_from_grid:
                    ac_grid_draw_with_direct_pv = True
            elif cell_power < -10.0:
                discharge_power += -cell_power
                negative_batteries += 1
                action_mask |= ACTION_DISCHARGE

        if measured and charge_power > 10.0:
            net_grid_energy_kwh = (
                ChargeDischargeController._daily_operation_accumulate_grid_charge_energy(
                    self,
                    now,
                    grid_power_w,
                    sample_duration_s,
                    charging=True,
                )
            )
            material_grid_energy = (
                net_grid_energy_kwh is not None
                and net_grid_energy_kwh > _DAILY_OPERATION_GRID_CHARGE_ENERGY_KWH
            )
            if direct_solar_charge:
                action_mask |= ACTION_SOLAR_CHARGE
            if external_ac_charge:
                if solar_measured and not grid_active and not material_grid_energy:
                    action_mask |= ACTION_SOLAR_CHARGE
                else:
                    action_mask |= ACTION_GRID_CHARGE
            # Direct DC PV and an AC draw can coexist. Only report the AC side
            # as grid-fed once its accumulated net import is material; an
            # instantaneous positive meter sample is no longer sufficient.
            if explicit_grid_charge or (
                ac_grid_draw_with_direct_pv and material_grid_energy
            ):
                action_mask |= ACTION_GRID_CHARGE
        elif measured:
            ChargeDischargeController._daily_operation_accumulate_grid_charge_energy(
                self,
                now,
                grid_power_w,
                sample_duration_s,
                charging=False,
            )

        runtime_source = "runtime_measured" if measured else "runtime_command"
        if not measured:
            total_power = self._daily_operation_float(
                getattr(self, "previous_power", 0.0), 0.0
            )
            if total_power > 10.0:
                charge_power = total_power
                net_grid_energy_kwh = (
                    ChargeDischargeController._daily_operation_accumulate_grid_charge_energy(
                        self,
                        now,
                        grid_power_w,
                        sample_duration_s,
                        charging=True,
                    )
                )
                material_grid_energy = (
                    net_grid_energy_kwh is not None
                    and net_grid_energy_kwh > _DAILY_OPERATION_GRID_CHARGE_ENERGY_KWH
                )
                if solar_measured and not grid_active and not material_grid_energy:
                    action_mask |= ACTION_SOLAR_CHARGE
                else:
                    action_mask |= ACTION_GRID_CHARGE
            elif total_power < -10.0:
                discharge_power = -total_power
                action_mask |= ACTION_DISCHARGE

        context_mask |= ChargeDischargeController._daily_operation_hourly_balance_context(
            self, action_mask
        )
        # Idle because the integration keeps the stored energy for later. The
        # price reserve is set on each battery, not on the system.
        if not action_mask and any(
            _DAILY_OPERATION_HOLD_SOURCES & set(blocks)
            for blocks in (
                getattr(self, "_global_discharge_blockers", None) or {},
                *(getattr(self, "_battery_discharge_blockers", None) or {}).values(),
            )
        ):
            context_mask |= CONTEXT_BATTERY_HOLD

        # Discharging under an order to export. The sample that crosses into a
        # quarter still carries the last quarter's order, so it marks nothing.
        overrides = getattr(self, "_setpoint_overrides", None) or {}
        source = max(overrides, key=lambda key: overrides[key][0], default=None)
        if (
            action_mask & ACTION_DISCHARGE
            and source in _DAILY_OPERATION_SALE_SOURCES
            and overrides[source][1] < 0.0
            and not getattr(self, "manual_mode_enabled", False)
            and now.minute % 15 * 60 + now.second >= sample_duration_s
        ):
            context_mask |= CONTEXT_BATTERY_SALE

        weekly_charge_bypasses_delay = (
            ChargeDischargeController._daily_operation_weekly_delay_bypass(self)
        )
        delay_active = self._daily_operation_delay_active()
        setpoint_enabled = (
            ChargeDischargeController._daily_operation_setpoint_enabled(self)
        )
        setpoint_reached = bool(getattr(self, "_delay_setpoint_reached", False))
        setpoint_active = (
            setpoint_enabled
            and not setpoint_reached
            and not weekly_charge_bypasses_delay
        )
        if delay_active:
            context_mask |= CONTEXT_CHARGE_DELAY
        if setpoint_active and action_mask & (ACTION_SOLAR_CHARGE | ACTION_GRID_CHARGE):
            context_mask |= CONTEXT_SETPOINT

        latest_decision = getattr(self, "_last_decision_data", None) or {}
        if not isinstance(latest_decision, dict):
            latest_decision = {}
        selected_schedule = getattr(self, "_dynamic_pricing_schedule", None)
        has_selected_schedule = bool(
            selected_schedule is not None
            and getattr(selected_schedule, "selected_slots", ())
        )
        explicit_should_charge = latest_decision.get("should_charge")
        if mode == "time_slot" and "aggregate_should_charge" in latest_decision:
            explicit_should_charge = latest_decision["aggregate_should_charge"]
        if action_mask & ACTION_GRID_CHARGE:
            grid_decision = GRID_CHARGE_SCHEDULED
        elif (
            predictive_enabled
            and mode in {"dynamic_pricing", "time_slot"}
            and not has_selected_schedule
            and explicit_should_charge is False
        ):
            grid_decision = GRID_CHARGE_NOT_NEEDED
        else:
            grid_decision = GRID_CHARGE_NOT_APPLICABLE

        status = getattr(self, "_charge_delay_status", {}) or {}
        slot = getattr(self, "_active_dynamic_price_slot", None)
        if slot is None:
            slot = getattr(self, "_active_charging_slot", None)
            if callable(slot):
                try:
                    slot = slot()
                except Exception:  # noqa: BLE001
                    slot = None
        slot_label = None
        if isinstance(slot, dict):
            slot_label = slot.get("id") or slot.get("name")
            if slot_label is None:
                slot_label = (
                    f"{slot.get('start_time', '')}-{slot.get('end_time', '')}"
                )
        elif slot is not None:
            start = getattr(slot, "start", None)
            end = getattr(slot, "end", None)
            if start is not None and end is not None:
                slot_label = f"{start.isoformat()}-{end.isoformat()}"

        return {
            "mode": mode,
            "source": runtime_source,
            "action_mask": action_mask,
            "context_mask": context_mask,
            "hourly_balance_active": bool(context_mask & CONTEXT_HOURLY_BALANCE),
            "grid_charge_decision": grid_decision,
            "charge_power_w": charge_power,
            "discharge_power_w": discharge_power,
            "soc_pct": system_soc,
            "delay_active": delay_active,
            "setpoint_active": setpoint_active,
            "delay_until": status.get("estimated_unlock_time") if delay_active else None,
            "slot": slot_label,
            "simultaneous": bool(
                (positive_batteries and negative_batteries)
                or action_mask.bit_count() > 1
            ),
        }

    def _daily_operation_battery_inputs(self) -> list[Any]:
        """Return safe battery snapshots for the pure future projection."""
        from .pricing.daily_timeline import BatteryProjectionInput

        # A pending weekly full charge lifts the ceiling to 100%, the same
        # ceiling every planner charge path uses (_charge_ceiling_soc).
        weekly_pending = ChargeDischargeController._weekly_full_charge_pending(self)
        # The plan's floor (#941): peak shaving's SOC band is a peak reserve,
        # not normal-load energy, so a held battery's line stays flat (#1067).
        # shortcut: before sunrise the plan lets the band cover forecast load
        # above the import limit and the chart does not; pass the plan's hold
        # here if a forecast interval ever averages above that limit.
        result = []
        for index, coordinator in enumerate(getattr(self, "coordinators", ())):
            manual_owned = self._is_battery_manual_owned(coordinator)
            data = getattr(coordinator, "data", None) or {}
            capacity = self._daily_operation_float(data.get("battery_total_energy"), 0.0)
            soc = self._daily_operation_float(data.get("battery_soc"), 0.0)
            if capacity <= 0.0:
                continue
            charge_limit = self._daily_operation_float(
                getattr(coordinator, "max_charge_power", None)
                or data.get("max_charge_power"),
                0.0,
            )
            discharge_limit = self._daily_operation_float(
                getattr(coordinator, "max_discharge_power", None)
                or data.get("max_discharge_power"),
                0.0,
            )
            result.append(
                BatteryProjectionInput(
                    key=str(getattr(coordinator, "name", None) or f"battery_{index}"),
                    stored_kwh=capacity * max(0.0, min(100.0, soc)) / 100.0,
                    capacity_kwh=capacity,
                    min_soc_pct=self._daily_operation_float(
                        ChargeDischargeController._planning_floor_soc(
                            self, coordinator
                        ),
                        0.0,
                    ),
                    max_soc_pct=(
                        100.0
                        if weekly_pending
                        and not ChargeDischargeController._weekly_skips(self, coordinator)
                        else self._daily_operation_float(
                            getattr(coordinator, "max_soc", 100.0), 100.0
                        )
                    ),
                    charge_power_w=max(0.0, charge_limit),
                    discharge_power_w=max(0.0, discharge_limit),
                    can_charge=not manual_owned,
                    can_discharge=not manual_owned,
                    charge_locked=bool(
                        getattr(coordinator, "enable_charge_hysteresis", False)
                        and getattr(coordinator, "_hysteresis_active", False)
                    ),
                    charge_hysteresis_pct=self._daily_operation_float(
                        getattr(coordinator, "charge_hysteresis_percent", 0.0), 0.0
                    ),
                )
            )
        return result

    def _daily_operation_build_projection(self, now: datetime) -> dict[str, Any] | None:
        """Build the dashboard projection from the existing authoritative planner."""
        from .const import CHARGE_EFFICIENCY
        from .pricing import PriceSlot
        from .pricing.chronological import SlotAllocation
        from .tracking.daily_projection import (
            DailyOperationProjectionRequest,
            build_daily_operation_projection,
        )
        mode = self._daily_operation_mode()
        if bool(getattr(self, "manual_mode_enabled", False)):
            # Global manual mode bypasses the automatic controller entirely.
            # Future battery flows are unknowable from the automatic plan, so
            # publish no invented projection rather than a conflicting one.
            return {
                "intervals": [],
                "mode": mode,
                "stale": False,
                "sources": {"operation_plan": "manual_mode"},
            }
        if mode == "realtime_price":
            return {
                "intervals": [],
                "mode": mode,
                "stale": False,
                "sources": {"operation_plan": "realtime_runtime_only"},
            }

        tracker = getattr(self, "_consumption_tracker", None)
        planner = getattr(self, "_pricing_mgr", None)
        if tracker is None or planner is None:
            return None

        base_decision_data = dict(getattr(self, "_last_decision_data", None) or {})
        base_decision_data.update(
            getattr(self, "_last_chronological_diagnostics", None) or {}
        )
        decision_data = dict(base_decision_data)
        raw_slots = []
        schedule = getattr(self, "_dynamic_pricing_schedule", None)
        # The 00:05 evaluation also publishes a purely informational cheap-hour
        # calendar when no charge is needed.  Runtime never executes it (the
        # slot purpose resolver gates on ``charging_needed``), so the timeline
        # must not paint it as planned grid charge either.
        if schedule is not None and not getattr(schedule, "charging_needed", True):
            schedule = None
        # Off or paused, predictive charging buys nothing, but its saved
        # windows and its last schedule are still there (#1160).
        grid_plan_runs = getattr(
            self, "predictive_charging_enabled", False
        ) and not getattr(self, "predictive_charging_overridden", False)
        if not grid_plan_runs:
            schedule = None
        local_midnight = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        extension_hours = ChargeDischargeController._daily_operation_extension_hours(
            self, now
        )
        projection_horizon_end = local_midnight + timedelta(hours=extension_hours)
        if mode == "dynamic_pricing" and schedule is not None:
            raw_slots = list(getattr(schedule, "selected_slots", ()) or ())
        elif mode == "time_slot" and grid_plan_runs:
            try:
                # The dashboard deliberately looks beyond today's control
                # horizon.  Keep the normal Time Slot helper unchanged for
                # runtime control, but materialize known configured windows
                # through the end of this read-only preview.
                preview_slots = getattr(
                    planner, "_time_slot_price_slots_for_horizon", None
                )
                if callable(preview_slots):
                    raw_slots = list(preview_slots(now, projection_horizon_end))
                else:
                    # Compatibility with lightweight planners used by older
                    # tests and external custom extensions.
                    raw_slots = list(planner._time_slot_price_slots(now))
            except (AttributeError, TypeError, ValueError):
                raw_slots = []

        def projection_datetime(value: datetime) -> datetime:
            """Align a control-calendar wall time with the dashboard clock."""
            if now.tzinfo is None:
                return value.replace(tzinfo=None)
            if value.tzinfo is None:
                return value.replace(tzinfo=now.tzinfo)
            return value.astimezone(now.tzinfo)

        slot_pairs: list[tuple[Any, PriceSlot]] = []
        for raw_slot in raw_slots:
            start = getattr(raw_slot, "start", None)
            end = getattr(raw_slot, "end", None)
            if not isinstance(start, _datetime) or not isinstance(end, _datetime):
                continue
            slot_pairs.append(
                (
                    raw_slot,
                    PriceSlot(
                        projection_datetime(start),
                        projection_datetime(end),
                        getattr(raw_slot, "price", 0.0),
                    ),
                )
            )
        slots = [slot for _raw_slot, slot in slot_pairs]

        # Time Slot: a window that has not opened yet is planned by the
        # control when it opens, against its own horizon (the next sunrise
        # after that). The plan must reach it to know what the window will
        # keep; the display stops where it did.
        # ponytail: not while a window is open, whose charge this longer plan
        # would size for the later one too, nor without dated sun for
        # tomorrow. A window the plan does not reach is drawn held whole.
        plan_horizon_end = projection_horizon_end
        preview_horizon = getattr(planner, "time_slot_preview_horizon", None)
        if (
            mode == "time_slot"
            and callable(preview_horizon)
            and not any(slot.start <= now < slot.end for slot in slots)
        ):
            try:
                horizons = [
                    preview_horizon(now, slot.start)
                    for slot in slots
                    if slot.start > now
                ]
                plan_horizon_end = max(
                    [projection_horizon_end]
                    + [projection_datetime(h) for h in horizons if h is not None]
                )
            except (AttributeError, TypeError, ValueError):
                plan_horizon_end = projection_horizon_end

        try:
            projection_builder = getattr(
                planner, "build_extended_chronological_projection", None
            )
            if not callable(projection_builder):
                raise RuntimeError("extended chronological projection unavailable")
            projection_result = projection_builder(
                now=now,
                slots=tuple(slots),
                base_decision_data=base_decision_data,
                price_ceiling=getattr(self, "max_price_threshold", None),
                horizon_end=plan_horizon_end,
            )
            plan = projection_result.plan
            # These are projection-local diagnostics. They are deliberately
            # merged only into the private view copy, never controller state.
            decision_data.update(dict(projection_result.diagnostics))
        except Exception as exc:  # noqa: BLE001 - dashboard projection is optional
            _LOGGER.debug("Daily operation timeline projection failed: %s", exc)
            return {
                "intervals": [],
                "mode": mode,
                "stale": True,
                "stale_reason": f"projection: {type(exc).__name__}",
                "sources": {"operation_plan": "projection_error"},
            }
        if plan is None:
            return None

        allocations = list(getattr(plan, "allocations", ()) or ())
        if mode == "dynamic_pricing" and schedule is not None:
            # The selected schedule and its stored-energy targets are the
            # authoritative grid plan. The diagnostic plan above only supplies
            # the forecast curve and never replaces these targets.
            allocations = []
            targets = getattr(schedule, "slot_energy_targets_kwh", {}) or {}
            deadlines = getattr(schedule, "slot_deadlines", {}) or {}
            kinds = getattr(schedule, "slot_plan_kinds", {}) or {}
            for raw_slot, slot in slot_pairs:
                target = self._daily_operation_float(targets.get(raw_slot), 0.0)
                if target <= 0.0:
                    duration_h = max(0.0, (slot.end - slot.start).total_seconds() / 3600.0)
                    target = (
                        min(
                            self._daily_operation_float(
                                getattr(self, "max_contracted_power", 0.0), 0.0
                            ),
                            self._daily_operation_float(
                                getattr(
                                    self,
                                    "planning_charge_capacity",
                                    getattr(self, "max_charge_capacity", 0.0),
                                ),
                                0.0,
                            ),
                        )
                        / 1000.0
                        * duration_h
                        * CHARGE_EFFICIENCY
                    )
                elif slot.start <= now < slot.end:
                    # The projection starts now and charges the slot's
                    # quota from there, so only what is left of it.
                    target = max(
                        0.0,
                        target
                        - ChargeDischargeController._charged_in_slot(self, raw_slot),
                    )
                if target > 0.0:
                    allocations.append(
                        SlotAllocation(
                            slot,
                            target,
                            (
                                projection_datetime(deadlines[raw_slot])
                                if isinstance(deadlines.get(raw_slot), _datetime)
                                else None
                            ),
                            kinds.get(raw_slot, "scheduled"),
                        )
                    )

        battery_inputs = self._daily_operation_battery_inputs()
        system_charge_power_w = None
        system_discharge_power_w = None
        if bool(getattr(self, "enable_system_power_limits", False)):
            configured_charge = self._daily_operation_float(
                getattr(self, "system_max_charge_power", None), 0.0
            )
            configured_discharge = self._daily_operation_float(
                getattr(self, "system_max_discharge_power", None), 0.0
            )
            if configured_charge > 0.0:
                system_charge_power_w = configured_charge
            if configured_discharge > 0.0:
                system_discharge_power_w = configured_discharge
        setpoint_enabled = (
            ChargeDischargeController._daily_operation_setpoint_enabled(self)
        )
        setpoint_reached = bool(getattr(self, "_delay_setpoint_reached", False))
        target_soc_pct = None
        solar_t_end = None
        if setpoint_enabled:
            target_getter = getattr(tracker, "get_today_target_soc", None)
            if callable(target_getter):
                try:
                    target_soc_pct = self._daily_operation_float(
                        target_getter(), None
                    )
                except Exception:  # noqa: BLE001 - dashboard projection is optional
                    target_soc_pct = None
            t_end_getter = getattr(tracker, "estimate_t_end", None)
            if callable(t_end_getter):
                try:
                    t_end_h = self._daily_operation_float(t_end_getter(), None)
                    if t_end_h is not None:
                        solar_t_end = now.replace(
                            hour=0,
                            minute=0,
                            second=0,
                            microsecond=0,
                        ) + timedelta(hours=t_end_h)
                except Exception:  # noqa: BLE001 - dashboard projection is optional
                    solar_t_end = None
        weekly_charge_bypasses_delay = (
            ChargeDischargeController._daily_operation_weekly_delay_bypass(self)
        )
        delay_active = self._daily_operation_delay_active()
        delay_state = str(
            (getattr(self, "_charge_delay_status", {}) or {}).get("state", "")
        ).strip().lower()
        delay_planned = not weekly_charge_bypasses_delay and (
            delay_active
            or (
                setpoint_enabled
                and not setpoint_reached
                and delay_state == "charging to setpoint"
            )
        )
        runtime_delay_unlock = (
            self._daily_operation_delay_unlock(now) if delay_planned else None
        )
        has_selected_schedule = bool(
            schedule is not None and getattr(schedule, "selected_slots", ())
        )
        operation_plan_source = (
            "dynamic_schedule" if mode == "dynamic_pricing" and schedule is not None
            else "time_slot" if mode == "time_slot" and slots
            else "profile_projection"
        )
        evaluated_at = (
            getattr(self, "_dp_last_eval_at", None)
            or getattr(schedule, "evaluation_time", None)
            if mode == "dynamic_pricing"
            else now
        )
        dto = build_daily_operation_projection(
            DailyOperationProjectionRequest(
                now=now,
                # The plan's intervals with the sun before the safety margin.
                plan_intervals=tuple(
                    getattr(plan, "shown_intervals", None)
                    or getattr(plan, "intervals", ())
                    or ()
                ),
                house_forecast=getattr(plan, "house_forecast", None) or {},
                allocations=tuple(allocations),
                battery_inputs=tuple(battery_inputs),
                mode=mode,
                decision_data=dict(decision_data),
                predictive_charging_enabled=bool(
                    getattr(self, "predictive_charging_enabled", False)
                ),
                has_selected_schedule=has_selected_schedule,
                setpoint_enabled=setpoint_enabled,
                setpoint_reached=setpoint_reached,
                weekly_charge_bypasses_delay=weekly_charge_bypasses_delay,
                weekly_full_charge_tomorrow=(
                    ChargeDischargeController._weekly_full_charge_tomorrow(self, now)
                ),
                delay_active=delay_active,
                delay_planned=delay_planned,
                delay_unlock=runtime_delay_unlock,
                charge_delay_enabled=bool(
                    getattr(self, "charge_delay_enabled", False)
                ),
                setpoint_soc_pct=self._daily_operation_float(
                    getattr(self, "_delay_soc_setpoint", None), 0.0
                ),
                target_soc_pct=target_soc_pct,
                solar_t_end=solar_t_end,
                safety_margin_h=self._daily_operation_float(
                    getattr(self, "_delay_safety_margin_h", None), None
                ),
                system_charge_power_w=system_charge_power_w,
                system_discharge_power_w=system_discharge_power_w,
                operation_plan_source=operation_plan_source,
                plan_evaluated_at=evaluated_at,
                extension_hours=extension_hours,
                reserve_floor=ChargeDischargeController._daily_operation_reserve_floor(
                    self, plan
                ),
            )
        )
        return ChargeDischargeController._daily_operation_mark_sales(
            self,
            ChargeDischargeController._daily_operation_plan_overlay(
                self, dto, now, battery_inputs
            ),
        )

    def _daily_operation_mark_sales(
        self, dto: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Mark the quarters in which the plan exports battery energy on purpose.

        High-Price Sale and Smart Pre-Discharge, each from the optimizer's
        orders or, where it gives none, from the module's own plan (the
        surplus-only sale; pre-discharge without export prices).
        """
        if not dto or getattr(
            self, "predictive_charging_mode", None
        ) != PREDICTIVE_MODE_DYNAMIC_PRICING:
            return dto
        from .pricing.curtailment import EXPORT_MODE_SELF_CONSUMPTION

        try:
            sales: Any = ()
            room: Any = {}
            windows: list[tuple[datetime, datetime]] = []
            if self._high_price_discharge_mgr.feature_enabled():
                sales = getattr(self, "_dp_plan_sales", None)
                if sales is None:
                    sales = ()
                    own = self._high_price_discharge_mgr.plan
                    windows += [(a.start, a.end) for a in getattr(own, "allocations", ())]
            if self._pricing_mgr._smart_predischarge_enabled():
                orders = self._pricing_mgr._plan_room()
                if orders is not None:
                    room = orders.orders
                elif self._pricing_mgr._curtailment_export_settings()[0] != EXPORT_MODE_SELF_CONSUMPTION:
                    own = self._curtailment_plan
                    windows += [
                        (s.start, s.end)
                        for s in getattr(own, "selected_discharge_slots", ())
                        if s.export_allowed
                    ]
            previous = 0.0
            for start, end, _solar, _house, delta, _sun in self._dp_eval_rows or ():
                # Only while the battery gives energy: a sale can run on the
                # sun alone, and making room stops at the slot's level.
                if delta < previous - 1e-6 and (
                    any(s.start <= start < s.end for s in sales)
                    or any(
                        s.start <= start < s.end and previous > level + 1e-6
                        for s, (_kw, level) in room.items()
                    )
                ):
                    windows.append((start, end))
                previous = delta
            # Every clock here is local wall time, some of them naive.
            spans = [(a.replace(tzinfo=None), b.replace(tzinfo=None)) for a, b in windows]
            for item in (*dto["intervals"], *dto["extended_intervals"]):
                end = item["end"].replace(tzinfo=None)
                # A held battery sells nothing: the sale's own guard stops it.
                if not item["context_mask"] & CONTEXT_BATTERY_HOLD and any(
                    a < end <= b for a, b in spans
                ):
                    item["context_mask"] |= CONTEXT_BATTERY_SALE
        except Exception as exc:  # noqa: BLE001 - dashboard projection is optional
            _LOGGER.debug("Daily operation sale marks failed: %s", exc)
        return dto

    def _daily_operation_plan_overlay(
        self,
        dto: dict[str, Any] | None,
        now: datetime,
        battery_inputs: Sequence[Any] = (),
    ) -> dict[str, Any] | None:
        """With the optimizer planning, the panel draws the published plan.

        Only while it still owns the control (predictive charging on, Dynamic
        Pricing, last plan from the optimizer): a stale plan never draws after
        a mode switch. Anything missing or failing keeps the projection.
        """
        from .tracking.daily_projection import overlay_plan_rows

        rows = getattr(self, "_dp_eval_rows", None)
        start_kwh, capacity = getattr(self, "_dp_eval_anchor", None) or (0.0, 0.0)
        floor_kwh, top_kwh = getattr(self, "_dp_eval_bounds", None) or (0.0, capacity)
        # The line starts at the live stored energy: the projection's battery
        # snapshot, on the anchor's convention (every battery, every capacity).
        # A fleet that changed since the evaluation keeps the plan's anchor.
        if battery_inputs and abs(
            sum(b.capacity_kwh for b in battery_inputs) - capacity
        ) < 1e-6:
            start_kwh = sum(b.stored_kwh for b in battery_inputs)
        if (
            not dto
            or not dto.get("intervals")
            or not rows
            or capacity <= 0.0
            or not getattr(self, "predictive_charging_enabled", False)
            or getattr(self, "predictive_charging_overridden", False)
            or getattr(self, "predictive_charging_mode", None)
            != PREDICTIVE_MODE_DYNAMIC_PRICING
            or (getattr(self, "_last_decision_data", None) or {}).get("planner")
            != "optimizer"
        ):
            return dto
        tz = rows[0][1].tzinfo
        aligned = (lambda value: value.replace(tzinfo=None)) if tz is None else (
            lambda value: value.astimezone(tz) if value.tzinfo else value.replace(tzinfo=tz)
        )
        try:
            plain = {
                key: [dict(item, end=aligned(item["end"])) for item in dto.get(key) or ()]
                for key in ("intervals", "extended_intervals")
            }
            drawn = overlay_plan_rows(
                plain,
                rows,
                start_kwh=start_kwh,
                capacity_kwh=capacity,
                efficiency=float(getattr(self, "_dp_eval_efficiency", None) or 1.0),
                now=aligned(now),
                floor_kwh=floor_kwh,
                top_kwh=top_kwh,
            )
        except Exception as exc:  # noqa: BLE001 - dashboard projection is optional
            _LOGGER.debug("Daily operation plan overlay failed: %s", exc)
            return dto
        if not drawn["intervals"] and not drawn["extended_intervals"]:
            return dto
        # Back on the dashboard clock.
        for key in ("intervals", "extended_intervals"):
            originals = {aligned(item["end"]): item["end"] for item in dto.get(key) or ()}
            for item in drawn[key]:
                item["end"] = originals[item["end"]]
        return dict(dto, **drawn)

    def _daily_operation_extension_hours(self, now: datetime) -> int:
        """Hours after midnight the timeline shows: as far as the plan reaches.

        At least the next morning, at most the whole next day: the latest of
        the predictive planner's energy horizon, the discharge reserve's
        horizon and, with dynamic pricing, the last published price slot,
        rounded up to the full hour. With the optimizer planning Dynamic
        Pricing the drawn cells stop at the plan's last price, so before
        tomorrow's prices are out the part after midnight stays empty.
        """
        from .tracking.daily_timeline import (
            EXTENDED_HORIZON_HOURS,
            EXTENDED_MAX_HORIZON_HOURS,
        )

        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
            days=1
        )
        ends: list[Any] = [
            (getattr(self, "_last_decision_data", None) or {}).get("energy_horizon_end")
        ]
        # Once tomorrow's prices are out the chart shows them in full, even
        # while the plan itself still ends at sunrise.
        price_slots = getattr(
            getattr(self, "_pricing_mgr", None), "price_slots_between", None
        )
        if (
            callable(price_slots)
            and getattr(self, "predictive_charging_mode", None)
            == PREDICTIVE_MODE_DYNAMIC_PRICING
        ):
            # Price slots are on local wall clock, like the planner.
            start = midnight.replace(tzinfo=None)
            try:
                slots = price_slots(
                    start, start + timedelta(hours=EXTENDED_MAX_HORIZON_HOURS)
                )
                ends.append(max((slot.end for slot in slots or ()), default=None))
            except Exception:  # noqa: BLE001 - dashboard projection is optional
                pass
        hours = EXTENDED_HORIZON_HOURS
        for end in ends:
            if isinstance(end, str):
                try:
                    end = _datetime.fromisoformat(end)
                except ValueError:
                    continue
            if not isinstance(end, _datetime):
                continue
            # The planner works on local wall clock; align it with ``now``.
            if end.tzinfo is None and now.tzinfo is not None:
                end = end.replace(tzinfo=now.tzinfo)
            elif end.tzinfo is not None and now.tzinfo is None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            elif end.tzinfo is not None:
                end = end.astimezone(now.tzinfo)
            hours = max(hours, math.ceil((end - midnight).total_seconds() / 3600.0))
        return int(min(EXTENDED_MAX_HORIZON_HOURS, hours))

    def _daily_operation_reserve_floor(self, plan=None):
        """What the battery keeps at a later slot, for the projection, or None.

        The hold between weekly charge blocks keeps everything where it
        applies; the Dynamic Pricing plan's holds decide elsewhere.
        """
        reserve_fn = None
        weekly_fn = None
        manager = getattr(self, "_discharge_reserve_mgr", None)
        holds = getattr(self, "_dp_plan_holds", None)
        active = getattr(manager, "dynamic_pricing_active", None)
        if callable(active) and active():
            # The optimizer's holds (#888): everything stored is kept in a
            # held slot, nothing elsewhere; none from the previous allocator.
            holds = holds or ()
            # The projection's intervals are local aware; price slots may be
            # naive local (same handling as the reserve module's projection).
            hold_tz = next((s.start.tzinfo for s in holds), None)

            def held(start, usable_kwh, _free_kwh):
                if hold_tz is None and start.tzinfo is not None:
                    start = start.replace(tzinfo=None)
                elif hold_tz is not None and start.tzinfo is None:
                    start = start.replace(tzinfo=hold_tz)
                return usable_kwh if any(s.start <= start < s.end for s in holds) else 0.0

            reserve_fn = held
        weekly_hold = getattr(
            getattr(self, "_pricing_mgr", None), "weekly_refill_hold_fn", None
        )
        if callable(weekly_hold):
            try:
                weekly_fn = weekly_hold()
            except Exception:  # noqa: BLE001 - dashboard projection is optional
                weekly_fn = None
        # Time Slot: inside a window the battery spends only what is above
        # the energy the control keeps there (None keeps everything).
        keeps = tuple(getattr(plan, "window_keeps", None) or ())
        if weekly_fn is None and not keeps:
            return reserve_fn

        def floor(start, usable_kwh, free_kwh):
            held = weekly_fn(start, usable_kwh, free_kwh) if weekly_fn else None
            if held is not None:
                return held
            for window_start, window_end, keep in keeps:
                if window_start <= start < window_end:
                    return usable_kwh if keep is None else keep
            return reserve_fn(start, usable_kwh, free_kwh) if reserve_fn else None

        return floor

    def _daily_operation_update_prices(self, manager, current: datetime) -> None:
        """Give the timeline the prices of today and the extended horizon."""
        update = getattr(manager, "update_prices", None)
        pricing = getattr(self, "_pricing_mgr", None)
        if not callable(update) or pricing is None:
            return
        if getattr(self, "predictive_charging_mode", None) != PREDICTIVE_MODE_DYNAMIC_PRICING:
            update([])
            return
        day_start = _datetime.combine(current.date(), _datetime.min.time())
        try:
            slots = pricing.price_slots_between(day_start, day_start + timedelta(hours=48))
            update(slots, pricing.export_price_slots_for(slots))
        except Exception:  # noqa: BLE001 - display data must not block the projection
            _LOGGER.debug("Daily operation timeline price update failed", exc_info=True)

    def _daily_operation_update_planned_load(self, manager) -> None:
        """Give the timeline the planned loads (evcc) the last plan reserved."""
        update = getattr(manager, "update_planned_load", None)
        if not callable(update):
            return
        # The loads outlive the plan (a mode switch, manual mode): drawn only under one.
        planning = (
            getattr(self, "predictive_charging_enabled", False)
            and not getattr(self, "manual_mode_enabled", False)
            and getattr(self, "predictive_charging_mode", None)
            in (PREDICTIVE_MODE_DYNAMIC_PRICING, PREDICTIVE_MODE_TIME_SLOT)
        )
        update((getattr(self, "_dp_planned_loads", None) or ()) if planning else ())

    def _refresh_daily_operation_timeline(
        self, *, now: datetime | None = None, force_projection: bool = False
    ) -> None:
        """Refresh actual telemetry and the throttled projection boundary."""
        manager = getattr(self, "_daily_operation_timeline", None)
        if manager is None:
            return
        current = now if isinstance(now, _datetime) else dt_util.now()
        normalize_time = getattr(manager, "as_local_datetime", None)
        if callable(normalize_time):
            try:
                current = normalize_time(current)
            except Exception:  # noqa: BLE001 - the timeline must not gate control
                _LOGGER.debug(
                    "Daily operation timeline timestamp normalization failed",
                    exc_info=True,
                )
        begin_batch = getattr(manager, "begin_update_batch", None)
        end_batch = getattr(manager, "end_update_batch", None)
        batching = callable(begin_batch) and callable(end_batch)
        if batching:
            begin_batch()
        try:
            tracker = getattr(self, "_consumption_tracker", None)
            manager.refresh_actual_partial(
                consumption_capture=self._daily_operation_capture(
                    getattr(tracker, "consumption_profile", None), "derived_home"
                ),
                solar_capture=self._daily_operation_capture(
                    getattr(tracker, "solar_profile", None), "solar_telemetry"
                ),
                now=current,
            )

            last_at = self._daily_operation_last_runtime_at
            elapsed = (
                max(0.0, (current - last_at).total_seconds())
                if isinstance(last_at, _datetime)
                else 0.0
            )
            sample_duration_s = min(elapsed, 60.0)
            decision = self._daily_operation_runtime_decision(
                current, sample_duration_s=sample_duration_s
            )
            if (
                decision["action_mask"]
                or decision["context_mask"]
                or elapsed > 0.0
            ):
                manager.record_runtime_decision(
                    decision,
                    at=current,
                    duration_s=sample_duration_s,
                    simultaneous=decision.get("simultaneous", False),
                )
            self._daily_operation_last_runtime_at = current

            schedule = getattr(self, "_dynamic_pricing_schedule", None)
            selected = getattr(schedule, "selected_slots", ()) if schedule is not None else ()
            schedule_signature = tuple(
                (
                    str(getattr(slot, "start", "")),
                    str(getattr(slot, "end", "")),
                    self._daily_operation_float(
                        (getattr(schedule, "slot_energy_targets_kwh", {}) or {}).get(slot),
                        0.0,
                    ),
                )
                for slot in selected or ()
            )
            projection_signature = (
                self._daily_operation_mode(),
                schedule_signature,
                bool(getattr(self, "_charge_delay_unlocked", False)),
                bool(getattr(self, "_delay_setpoint_reached", False)),
                ChargeDischargeController._daily_operation_weekly_delay_bypass(self),
                current.date().isoformat(),
            )
            monotonic_now = time.monotonic()
            should_project = (
                force_projection
                or projection_signature != self._daily_operation_last_projection_signature
                or monotonic_now - self._daily_operation_last_projection_monotonic >= 60.0
            )
            projection = None
            if should_project:
                ChargeDischargeController._daily_operation_update_prices(
                    self, manager, current
                )
                ChargeDischargeController._daily_operation_update_planned_load(
                    self, manager
                )
                projection = self._daily_operation_build_projection(current)
                self._daily_operation_last_projection_signature = projection_signature
                self._daily_operation_last_projection_monotonic = monotonic_now
                if projection is None:
                    projection = {
                        "intervals": [],
                        "mode": self._daily_operation_mode(),
                        "stale": True,
                        "stale_reason": "projection_unavailable",
                        "sources": {"operation_plan": "unavailable"},
                    }

            setpoint = {
                "enabled": (
                    ChargeDischargeController._daily_operation_setpoint_enabled(self)
                ),
                "target_soc": self._daily_operation_float(
                    getattr(self, "_delay_soc_setpoint", None), 0.0
                ),
                "reached": bool(getattr(self, "_delay_setpoint_reached", False)),
                "source": "charge_delay",
            }
            delay = dict(getattr(self, "_charge_delay_status", {}) or {})
            delay["enabled"] = bool(getattr(self, "charge_delay_enabled", False))
            delay["unlocked"] = bool(getattr(self, "_charge_delay_unlocked", False))
            weekly_delay_bypassed = (
                ChargeDischargeController._daily_operation_weekly_delay_bypass(self)
            )
            if weekly_delay_bypassed:
                # The control cycle refreshes the diary before the charge-delay
                # handler runs. Publish the weekly override immediately so a
                # stale delayed state cannot paint the current cell.
                delay["state"] = "Skipped - Full Charge Day"
                delay["estimated_unlock_time"] = None
                delay["unlock_time"] = None
                delay["weekly_full_charge_bypasses_delay"] = True
            if projection is not None:
                delay_projection = projection.pop("_delay_projection", None)
                if isinstance(delay_projection, dict) and not weekly_delay_bypassed:
                    projected_unlock = delay_projection.get("estimated_unlock_at")
                    if delay.get("estimated_unlock_time") is None:
                        delay["estimated_unlock_time"] = projected_unlock
                    # A runtime clock is authoritative once the solar decision
                    # exists.  Before that (during SOC-setpoint charging), make
                    # the purely projected milestones explicit rather than
                    # presenting them as a completed delay decision.
                    status = self._charge_delay_status
                    if status.get("state") == "Charging to setpoint":
                        status["projected_unlock_time"] = projected_unlock
                        status["estimated_setpoint_time"] = delay_projection.get(
                            "setpoint_reached_at"
                        )
                        delay["projected_unlock_time"] = projected_unlock
                        delay["estimated_setpoint_time"] = status[
                            "estimated_setpoint_time"
                        ]
                manager.rebuild_future_projection(
                    projection,
                    now=current,
                    mode=projection.get("mode", self._daily_operation_mode()),
                    evaluated_at=projection.get("plan_evaluated_at"),
                    stale=projection.get("stale", False),
                    stale_reason=projection.get("stale_reason"),
                )
                manager.update_runtime_metadata(
                    setpoint=setpoint,
                    delay=delay,
                    freshness={"state": "fresh", "updated_at": current.isoformat()},
                    sources=projection.get("sources"),
                    stale=projection.get("stale", False),
                    stale_reason=projection.get("stale_reason"),
                )
            else:
                manager.update_runtime_metadata(
                    setpoint=setpoint,
                    delay=delay,
                    freshness={"state": "fresh", "updated_at": current.isoformat()},
                )
        except Exception as exc:  # noqa: BLE001 - never interrupt battery control
            _LOGGER.debug("Daily operation timeline refresh failed: %s", exc, exc_info=True)
            try:
                manager.rebuild_future_projection(
                    {
                        "intervals": [],
                        "mode": self._daily_operation_mode(),
                        "stale": True,
                        "stale_reason": f"runtime: {type(exc).__name__}",
                        "sources": {"operation_plan": "runtime_error"},
                    },
                    now=current,
                )
                manager.update_runtime_metadata(
                    freshness={"state": "stale", "updated_at": current.isoformat()},
                    stale=True,
                    stale_reason=f"runtime: {type(exc).__name__}",
                )
            except Exception:  # noqa: BLE001 - diagnostics remain optional
                _LOGGER.debug(
                    "Unable to mark daily operation timeline stale", exc_info=True
                )
        finally:
            if batching:
                end_batch()

    def _configured_system_limit(self, is_charging: bool) -> int:
        """Return the optional system-wide power limit for the direction.

        0 means disabled, preserving the legacy behavior where only per-battery
        limits define total system capacity.
        """
        if not self.enable_system_power_limits:
            return 0

        raw_limit = (
            self.system_max_charge_power if is_charging
            else self.system_max_discharge_power
        )
        try:
            limit = int(raw_limit or 0)
        except (TypeError, ValueError):
            limit = 0
        return max(0, limit)

    def _effective_system_capacity(
        self,
        batteries: list,
        is_charging: bool,
        *,
        planning: bool = False,
        learned: bool = True,
    ) -> int:
        """Return available capacity after applying the optional global cap.

        ``planning`` sums each battery's configured ceiling, or the power it
        held over its recent grid charges when lower (#1021), instead of this
        cycle's limit: temperature derate, top-of-charge taper, driver
        telemetry and the active slot's ceiling describe now, not the slot a
        planner books for later. A battery that takes no setpoint (observed)
        cannot carry a booked charge, so it is left out. ``learned=False``
        keeps every battery at its configured ceiling.
        """
        batteries = [
            coordinator for coordinator in batteries
            if not getattr(coordinator, CONF_BATTERY_MANUAL_MODE_ENABLED, False)
            and not (planning and is_observed(coordinator))
        ]
        total_capacity = sum(
            (
                self.planning_charge_power_w(c)
                if learned
                else int(round(planning_power_w(None, c)))
            )
            if planning
            else self._battery_power_limit(c, is_charging)
            for c in batteries
        )
        system_limit = self._configured_system_limit(is_charging)
        if system_limit > 0:
            return min(total_capacity, system_limit)
        return total_capacity

    def planning_charge_power_w(self, coordinator) -> int:
        """Charge power to book future slots of ``coordinator`` with (#1021).

        The configured power (``effective_max_charge_power``), or the power the
        battery has held over its recent grid charges when lower: a battery
        derated during its own run (Temperature Charge Limit, a cold BMS) holds
        less than configured for the whole night. Not this cycle's limit: that
        describes now, not the slot booked for later (#984).
        """
        return int(round(
            planning_power_w(getattr(self, "_charge_power_learner", None), coordinator)
        ))

    def _observe_charge_power(self) -> None:
        """Feed the charge power learner one sample per battery (#1021).

        A sample counts only while a grid-charge slot runs and the battery is
        asked for its full power; the learner leaves out ramps and the top band.
        Runs ahead of every control path, so it never raises into the cycle.
        """
        learner = getattr(self, "_charge_power_learner", None)
        if learner is None:
            return
        now = dt_util.utcnow()
        slot_active = bool(getattr(self, "_current_price_slot_active", False))
        refresh = False
        for coordinator in self.coordinators:
            try:
                sample = None
                data = coordinator.data
                if (
                    slot_active
                    and data
                    and ChargeDischargeController._charge_power_sampled(self, coordinator)
                ):
                    sample = self._charge_power_sample(coordinator, data, now)
                ceiling = getattr(
                    coordinator, "effective_max_charge_power", coordinator.max_charge_power
                )
                if learner.observe(
                    coordinator.device_key,
                    now,
                    slot_active=slot_active,
                    sample=sample,
                    ceiling_w=float(ceiling),
                ) is not None:
                    refresh = True
            except Exception:  # noqa: BLE001 - must not gate control
                _LOGGER.debug(
                    "[%s] Charge power learning skipped this cycle",
                    getattr(coordinator, "name", "?"),
                    exc_info=True,
                )
        if refresh:
            self._refresh_effective_system_capacities()

    def _charge_power_sampled(self, coordinator) -> bool:
        """Whether ``coordinator`` follows the automatic charge command now.

        ``commanded_charge_power`` is the last command the controller wrote;
        it goes stale while something else drives the battery or the write is
        skipped (manual mode or a manual time slot, RS485 control off, the
        backup function, a battery excluded as non-responsive), and kept data
        of an unreachable battery is stale too.
        """
        non_responsive = getattr(self, "_non_responsive", None)
        manual_slot_owned = getattr(self, "_manual_slot_owned", ())
        return not (
            getattr(self, "manual_mode_enabled", False)
            or not getattr(coordinator, "is_available", True)
            or not getattr(coordinator, "last_update_success", True)
            or getattr(coordinator, "rs485_user_disabled", False)
            or self._is_battery_manual_owned(coordinator)
            or coordinator in manual_slot_owned
            or ChargeDischargeController._backup_function_seen(self, coordinator)
            or (non_responsive is not None and non_responsive.is_excluded(coordinator))
        )

    def _backup_function_seen(self, coordinator) -> bool:
        """``_is_backup_function_active`` without its side effects (read only)."""
        driver = getattr(coordinator, "driver", None)
        on_backup = getattr(driver, "on_backup_power", None)
        if callable(on_backup) and coordinator.data is not None and on_backup(coordinator.data):
            return True
        cooldown_until = getattr(self, "_backup_cooldown_until", {}).get(coordinator)
        return bool(cooldown_until and dt_util.utcnow() < cooldown_until)

    def _charge_power_sample(self, coordinator, data: dict, now) -> ChargeSample:
        """This cycle's charge command, limit and delivery of ``coordinator``."""
        commanded = float(getattr(coordinator, "commanded_charge_power", 0) or 0)
        battery_power = data.get("battery_power")
        delivered = None
        if battery_power is not None:
            try:
                delivered = _delivered_toward(data, float(battery_power), is_charge=True)
            except (TypeError, ValueError):
                delivered = None
        # A slow inverter is still ramping within its engage grace.
        engage_started = self._charge_engage_started.get(coordinator)
        grace_s = getattr(coordinator.capabilities, "engage_grace_s", None)
        if grace_s is None:
            grace_s = DISCHARGE_ENGAGE_GRACE_S
        if engage_started is not None and (now - engage_started).total_seconds() < grace_s:
            delivered = None
        try:
            soc = float(data.get("battery_soc"))
        except (TypeError, ValueError):
            soc = None
        vmax = control_vmax(coordinator)
        profile = cell_voltage_profile(coordinator)
        return ChargeSample(
            commanded_w=commanded,
            # Without the time slot's power override: a command capped by it
            # is not the battery's full power.
            limit_w=float(self._battery_charge_limit_before_slot(coordinator)),
            delivered_w=delivered,
            soc=soc,
            # The ceiling the battery charges to: 100 % during a Weekly or
            # Force Full Charge, so the top band is the last points below 100,
            # not the five below max_soc it has already passed.
            ceiling_soc=ChargeDischargeController._charge_ceiling_soc(self, coordinator),
            # Every new command waits out the driver's engage grace too.
            settle_s=float(grace_s),
            # The software taper stays latched down to its exit voltage.
            in_taper_zone=bool(
                getattr(self, "_normal_balance_voltage_tapered", {}).get(coordinator)
            )
            or (
                vmax is not None
                and profile is not None
                and vmax >= profile.taper_entry_v
            ),
        )

    @staticmethod
    def _is_battery_manual_owned(coordinator) -> bool:
        """Return whether an individual battery is outside automatic control.

        A Zendure running its SOC calibration (#799) ignores setpoints and
        charges on its own, so it is treated like a manual battery: out of the
        pool, out of non-delivery tracking, and its charge handled by the
        manual grid-feedback policy (never fed by the other batteries). A
        battery that takes no setpoint at all (observed) is outside for good.
        """
        return (
            bool(getattr(coordinator, CONF_BATTERY_MANUAL_MODE_ENABLED, False))
            or is_observed(coordinator)
            or coordinator.driver.is_self_managed(
                getattr(coordinator, "data", None) or {}
            )
        )

    def _sync_calibration_ownership(self) -> None:
        """Hand a battery over/back when its SOC calibration starts or ends."""
        calibrating = getattr(self, "_calibrating_batteries", None)
        if calibrating is None:
            calibrating = self._calibrating_batteries = set()
        for coordinator in self.coordinators:
            now = coordinator.driver.is_self_managed(
                getattr(coordinator, "data", None) or {}
            )
            if now == (coordinator in calibrating):
                continue
            if now:
                calibrating.add(coordinator)
                # The zero delivery during calibration is not a fault.
                self._non_responsive.clear(coordinator)
                _LOGGER.info(
                    "[%s] SOC calibration started - out of automatic control",
                    coordinator.name,
                )
            else:
                calibrating.discard(coordinator)
                _LOGGER.info(
                    "[%s] SOC calibration finished - back to automatic control",
                    coordinator.name,
                )
            self._reset_battery_ownership_state(coordinator)

    @staticmethod
    def _counts_towards_fleet_energy(coordinator) -> bool:
        """Whether this battery's stored energy belongs in the fleet's planning.

        Today the answer is the same as commandability, and deliberately so. An
        observed battery's kilowatt-hours are real and do cover household load,
        but every caller of this reasons about energy it can *place*: predictive
        charging turns a deficit into a grid purchase sized by the fleet's
        headroom and splits it across batteries, and peak shaving reserves room
        it intends to hold back. Folding in capacity that cannot be filled or
        released on command makes both plan for a battery that will never carry
        the share, and the commandable ones come up short.

        Counting the stored half without the headroom half is the better answer
        and a larger change; it is a separate step, not a default to slide in
        here. Note this is *planning* energy only -- the system SOC, capacity
        and stored-energy aggregates count an observed battery, because those
        describe the installation rather than the plan.
        """
        return can_take_setpoint(coordinator)

    def _get_automatic_batteries(self) -> list:
        """Return the batteries available to automatic planning and control."""
        return [
            coordinator for coordinator in self.coordinators
            if not ChargeDischargeController._is_battery_manual_owned(coordinator)
        ]

    def _reset_battery_ownership_state(
        self, coordinator, *, reset_controller_state: bool = True
    ) -> None:
        """Remove one battery from transient automatic-control ownership state.

        An ownership transition must not reset the shared PD command: doing so
        makes the next cycle stop every automatic battery before the controller
        computes its replacement allocation. The incremental dynamics are
        reset so the controller can settle after the pool changes.
        """
        for active in (
            getattr(self, "_active_charge_batteries", []),
            getattr(self, "_active_discharge_batteries", []),
        ):
            while coordinator in active:
                active.remove(coordinator)

        manual_slots = getattr(self, "_manual_slot_owned", None)
        if manual_slots is not None:
            manual_slots.discard(coordinator)

        power_distribution = getattr(self, "_power_distribution", None)
        if power_distribution is not None:
            for attr in ("_charge_selection_hold_until", "_discharge_selection_hold_until"):
                holds = getattr(power_distribution, attr, None)
                if holds is not None:
                    holds.pop(coordinator, None)

        phase_limiter = getattr(self, "_phase_power_limiter", None)
        if phase_limiter is not None:
            for attr in ("_planned", "_limited_batteries"):
                state = getattr(phase_limiter, attr, None)
                if state is not None:
                    state.pop(coordinator, None)

        for attr in (
            "_last_commanded_net_sign",
            "_charge_engage_started",
            "_discharge_engage_started",
            "_high_soc_taper_started",
            "_idle_commanded_started",
            "_idle_runaway_handled",
        ):
            state = getattr(self, attr, None)
            if state is not None:
                state.pop(coordinator, None)

        bms_cutoff_state = getattr(self, "_normal_balance_bms_cutoff_active", None)
        if bms_cutoff_state is not None:
            bms_cutoff_state.pop(coordinator, None)
        for attr in (
            "_normal_balance_bms_cutoff_retry_pending",
            "_normal_balance_bms_cutoff_retry_active",
            "_normal_balance_bms_cutoff_retry_accept_count",
        ):
            retry_state = getattr(self, attr, None)
            if retry_state is not None:
                retry_state.pop(coordinator, None)
        bms_cutoff_measurement = getattr(
            self, "_normal_balance_bms_cutoff_measurement", None
        )
        if bms_cutoff_measurement is not None:
            bms_cutoff_measurement.pop(coordinator, None)

        weekly_manager = getattr(self, "_weekly_charge_mgr", None)
        cutoff_counts = getattr(weekly_manager, "_bms_cutoff_counts", None)
        if cutoff_counts is not None:
            cutoff_counts.pop(getattr(coordinator, "name", coordinator), None)
            # Accept older/test state keyed directly by coordinator identity.
            cutoff_counts.pop(coordinator, None)

        if not reset_controller_state:
            return

        # Reset the incremental dynamics after an ownership transition, but
        # retain the live aggregate command and filtered meter value. Zeroing
        # either makes unrelated automatic batteries stop for one cycle before
        # the controller computes their replacement allocation.
        for attr, value in (
            ("previous_error", 0.0),
            ("error_integral", 0.0),
            ("derivative_filtered", 0.0),
            ("last_error_sign", 0),
            ("last_output_sign", 0),
            ("sign_changes", 0),
            ("_zero_cross_since", None),
            ("_flip_hyst_suppressed", False),
            ("_relay_shutoff_since", None),
            ("_saturation_cycles", 0),
            ("_saturation_shortfall_since", None),
        ):
            if hasattr(self, attr):
                setattr(self, attr, value)

    async def _set_battery_manual_mode(self, coordinator, enabled: bool) -> None:
        """Enter or leave individual manual control with a verified idle handoff.

        With RS485 control off by the user nothing is written (the battery runs
        under its own app), so idle counts as already reached.
        """
        async with self._control_lock:
            if enabled:
                # Persist ownership before touching the network. A restart in
                # the middle of the handoff must keep the battery excluded from
                # automatic control.
                coordinator.battery_manual_mode_enabled = True
                coordinator.persist_battery_config(
                    CONF_BATTERY_MANUAL_MODE_ENABLED, True
                )
                self._reset_battery_ownership_state(
                    coordinator, reset_controller_state=False
                )
                coordinator.manual_force_mode = "None"
                coordinator.manual_set_charge_power = 0
                coordinator.manual_set_discharge_power = 0
                coordinator.persist_battery_config("manual_force_mode", "None")
                coordinator.persist_battery_config("manual_set_charge_power", 0)
                coordinator.persist_battery_config("manual_set_discharge_power", 0)

                idle_ok = getattr(
                    coordinator, "rs485_user_disabled", False
                ) or await self._set_battery_power(
                    coordinator,
                    0,
                    0,
                    bypass_blockers=True,
                    force_write=True,
                    owner="battery_manual",
                )
                if not idle_ok:
                    _LOGGER.error(
                        "[%s] Individual manual mode enabled but safe idle could not be verified",
                        coordinator.name,
                    )
                    raise HomeAssistantError(
                        f"Could not place {coordinator.name} in safe idle"
                    )
                await coordinator.async_request_refresh()
                return

            # Keep ownership asserted while the final zero-power command is
            # acknowledged, so an automatic cycle cannot race the handoff.
            coordinator.battery_manual_mode_enabled = True
            idle_ok = getattr(
                coordinator, "rs485_user_disabled", False
            ) or await self._set_battery_power(
                coordinator,
                0,
                0,
                bypass_blockers=True,
                force_write=True,
                owner="battery_manual",
            )
            if not idle_ok:
                _LOGGER.error(
                    "[%s] Individual manual mode remains enabled: safe idle failed",
                    coordinator.name,
                )
                raise HomeAssistantError(
                    f"Could not leave {coordinator.name} safely idle"
                )

            coordinator.manual_force_mode = "None"
            coordinator.manual_set_charge_power = 0
            coordinator.manual_set_discharge_power = 0
            coordinator.persist_battery_config("manual_force_mode", "None")
            coordinator.persist_battery_config("manual_set_charge_power", 0)
            coordinator.persist_battery_config("manual_set_discharge_power", 0)
            await coordinator.async_request_refresh()
            coordinator.battery_manual_mode_enabled = False
            coordinator.persist_battery_config(
                CONF_BATTERY_MANUAL_MODE_ENABLED, False
            )
            self._reset_battery_ownership_state(coordinator)
            self.schedule_control_cycle()

    def _refresh_effective_system_capacities(self) -> None:
        """Refresh cached capacities used by PD anti-windup diagnostics."""
        self.max_charge_capacity = self._effective_system_capacity(
            self.coordinators,
            is_charging=True,
        )
        self.max_discharge_capacity = self._effective_system_capacity(
            self.coordinators,
            is_charging=False,
        )
        self.planning_charge_capacity = self._effective_system_capacity(
            self.coordinators,
            is_charging=True,
            planning=True,
        )
        self.configured_charge_capacity = self._effective_system_capacity(
            self.coordinators,
            is_charging=True,
            planning=True,
            learned=False,
        )

    def _clamp_to_system_capacity(self, power: float, batteries: list, is_charging: bool) -> float:
        """Clamp a positive direction-specific power request to available capacity."""
        return min(power, self._effective_system_capacity(batteries, is_charging))

    def _normal_balance_reset_if_new_day(self) -> None:
        """Delegate daily reset of top-of-charge state (weekly_full_charge calls this)."""
        self._max_soc_mgr.reset_if_new_day()

    def _refresh_normal_balance_blocks(self) -> None:
        """Delegate top-of-charge protection blockers to MaxSocChargeManager."""
        self._max_soc_mgr.refresh_blocks()

    def get_max_soc_charge_status(self) -> dict:
        """Return top-of-charge diagnostics for the integration status sensor."""
        return self._max_soc_mgr.get_status()

    def _pd_house_demand_present(self) -> bool:
        """Return True when the PD input indicates household/grid demand."""
        consumption_state = self.hass.states.get(self.consumption_sensor)
        sensor_raw = self._apply_meter_transform(consumption_state)
        if sensor_raw is None:
            return False
        active_target = self.compute_active_target()
        return sensor_raw > active_target + self.deadband

    def _slot_manual_direction_for(self, slot: dict | None, coordinator) -> tuple[str, int] | None:
        """Return (direction, power_w) when `slot` is a valid manual single-direction
        slot for `coordinator`, or None.
        """
        if not slot or slot.get("mode") != "manual":
            return None
        if not slot.get("power_override_enabled"):
            return None
        allow_c = bool(slot.get("allow_charge"))
        allow_d = bool(slot.get("allow_discharge"))
        if allow_c and allow_d:
            return None  # ambiguous: degrade to PD
        limits = self._slot_battery_limits(slot, coordinator)
        if allow_d:
            val = limits.get("max_discharge_power_w")
            if val is None:
                return None
            return ("discharge", int(val))
        if allow_c:
            val = limits.get("max_charge_power_w")
            if val is None:
                return None
            return ("charge", int(val))
        return None

    async def _try_apply_manual_slot(self) -> None:
        """Drive batteries with an active manual time slot directly, bypassing PD.

        Manual slots take a battery off the PD/predictive control path for the
        cycle. Safety blockers (min/max SOC and EV pause) still
        apply — if a safety block is set, the manual write is skipped.
        """
        self._manual_slot_owned = set()
        if ChargeDischargeController._offgrid_former(self) is not None:
            # A fixed-power slot would charge from, or discharge into, the former.
            return
        for coord in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coord):
                continue
            if not coord.is_available:
                continue
            if self._is_backup_function_active(coord):
                continue
            if coord.rs485_user_disabled:
                continue

            slot = self._get_active_slot(coord, "any")
            manual = self._slot_manual_direction_for(slot, coord)
            if manual is None:
                if slot and slot.get("mode") == "manual" \
                   and bool(slot.get("allow_charge")) and bool(slot.get("allow_discharge")):
                    _LOGGER.warning(
                        "[%s] Manual slot has both charge and discharge allowed — falling back to PD",
                        coord.name,
                    )
                continue
            direction, power = manual

            charge_blockers = self.get_charge_blockers(coord)
            discharge_blockers = self.get_discharge_blockers(coord)
            # Time-slot blockers don't apply against the slot that owns the battery.
            charge_safety = {k: v for k, v in charge_blockers.items() if k != "time_slot_charge"}
            # ``price_reserve`` is economic and is released for a slot-owned
            # battery anyway; leaving it in would stop the slot from ever
            # taking ownership, so the release could never happen.
            discharge_safety = {
                k: v
                for k, v in discharge_blockers.items()
                if k not in ("time_slot_discharge", "price_reserve")
            }
            if direction == "charge" and charge_safety:
                _LOGGER.debug(
                    "[%s] Manual slot charge skipped — safety blockers: %s",
                    coord.name, ", ".join(charge_safety.keys()),
                )
                continue
            if direction == "discharge" and discharge_safety:
                _LOGGER.debug(
                    "[%s] Manual slot discharge skipped — safety blockers: %s",
                    coord.name, ", ".join(discharge_safety.keys()),
                )
                continue

            if direction == "charge" and not ChargeDischargeController._grid_charge_ready(
                self, "manual_slot"
            ):
                _LOGGER.debug(
                    "[%s] Manual slot charge waits for the autonomous batteries", coord.name
                )
                continue

            net = power if direction == "charge" else -power
            result = await coord.apply_power(net)

            # Failure = writes rejected (not ok) or the confirmation read never
            # followed (feedback_timeout, ok but flagged) — same set the old
            # atomic write reported as None.
            if not result.ok or result.failure_reason is not None:
                _LOGGER.warning("[%s] Manual slot write failed", coord.name)
                continue

            self._manual_slot_owned.add(coord)
            _LOGGER.debug(
                "[%s] Manual slot active: direction=%s power=%dW",
                coord.name, direction, power,
            )

    def _is_manual_slot_owned(self, coordinator) -> bool:
        return coordinator in self._manual_slot_owned

    def _apply_slot_power_ceiling(self, coordinator, is_charging: bool, current_limit: int) -> int:
        """Cap the per-battery power limit with the active slot's power override (PD mode only)."""
        slot = self._get_active_slot(coordinator, "charge" if is_charging else "discharge")
        if not slot or not slot.get("power_override_enabled"):
            return current_limit
        if slot.get("mode") == "manual":
            return current_limit
        limits = self._slot_battery_limits(slot, coordinator)
        key = "max_charge_power_w" if is_charging else "max_discharge_power_w"
        val = limits.get(key)
        if val is None:
            return current_limit
        try:
            return min(int(current_limit), int(val))
        except (TypeError, ValueError):
            return current_limit

    def _battery_power_limit(self, coordinator, is_charging: bool) -> int:
        """Return the effective per-battery power limit for the current cycle."""
        if not is_charging:
            limit = self._temp_limit_mgr.apply_discharge_limit(
                coordinator,
                getattr(
                    coordinator,
                    "effective_max_discharge_power",
                    coordinator.max_discharge_power,
                ),
            )
            limit = _apply_driver_dynamic_limit(coordinator, limit)
            # At its floor a battery may only pass its panels through (#848).
            passthrough = _floor_passthrough_w(self, coordinator)
            if passthrough is not None:
                limit = min(limit, passthrough)
            return self._apply_slot_power_ceiling(coordinator, False, limit)

        return self._apply_slot_power_ceiling(
            coordinator,
            True,
            ChargeDischargeController._battery_charge_limit_before_slot(self, coordinator),
        )

    def _passes_panels_through(self, coordinator) -> bool:
        """Whether the battery is at its floor and gives only its panels (#848)."""
        return _floor_passthrough_w(self, coordinator) is not None

    def _battery_charge_limit_before_slot(self, coordinator) -> int:
        """This cycle's charge limit without the active time slot's power override.

        The configured ceiling under the driver's dynamic limit, the software
        top-of-charge taper and the temperature charge limit.
        """
        limit = getattr(
            coordinator,
            "effective_max_charge_power",
            coordinator.max_charge_power,
        )
        if coordinator.data is None:
            return limit
        limit = _apply_driver_dynamic_limit(coordinator, limit, charging=True)
        limit = self._max_soc_mgr.apply_charge_taper(coordinator, limit)
        return self._temp_limit_mgr.apply_temperature_limit(coordinator, limit)

    def _apply_no_pd_overrides(self):
        """Read the grid sensor raw while no-PD direct-tracking mode is active.

        The control law itself is swapped in _run_control_cycle (raw deadbeat
        `new_power = previous - error`, one cycle, gain 1) — not via the PD gains.
        The only runtime parameter no-PD touches is the grid EMA smoothing time
        constant: drop it to 0 (raw, unsmoothed sensor) when on, restore the
        default when off. Deadband, min charge/discharge power, relay min-ON dwell
        and grid setpoint are reused unchanged.

        Idempotent: called after every parameter (re)load in __init__ and
        update_pd_parameters, so toggling the mode flips behaviour cleanly.
        """
        # The grid filter is a SHARED signal feeding one loop, so it is NOT widened
        # to the slowest actuator: doing so smooths the spike away for the fast
        # batteries too. Slow-actuator pacing belongs per-battery in distribution.
        self._grid_filter_tau = 0.0 if self.no_pd_mode_enabled else DEFAULT_GRID_FILTER_TAU

    def predictive_balance_fingerprint(self) -> tuple:
        """The user-set inputs the predictive energy balance is built on.

        Compared before and after a config-entry update so that a knob which
        moves the balance invalidates the plan, while the many unrelated writes
        that also land in entry data — shadow selects, manual force mode,
        capability detection at startup — do not. Battery capacity is telemetry,
        not a setting, so it is deliberately absent.

        Both what the plan buys (the balance knobs) and which slots it picks
        (charge ceiling, arbitrage margin, round-trip efficiency, the
        pre-discharge plan) count, as does the weekly full charge: a moved day
        or a switched-off run must not leave the old weekly slots booked. The
        efficiency is the configured value; the measured one drifts on its own.

        So do the switches and limits the evaluation itself reads: the
        Discharge Reserve (it decides whether stored energy is kept for dearer
        hours when slots are picked), peak shaving and the contracted power
        (they cap the charge rate the slots are sized with), the system power
        limits, Vacation Mode (the consumption forecast), Charge Delay, and the
        Smart Pre-Discharge and Negative-Price Charging switches, whose slots
        would otherwise stay in the calendar after switching off, and the
        switch that takes the sun out of the hours the inverter is off. Price-based
        discharge control and its discharge price threshold count too: the
        plan projects the battery idle in every interval priced at or below
        the threshold. So do the fleet-wide No-Discharge Time Slots, which the
        plan projects as an idle battery whenever one is switched or edited
        outside the options flow. Per-battery power limits are left out: some drivers
        write them straight to the device, without an entry update.

        Settings read live every cycle (minimum savings, High-Price Sale)
        need no re-plan and stay out.
        ``test_replan_inputs.py`` sorts every config-backed controller setting
        into one of these groups.
        """

        def _rounded(value):
            return None if value is None else round(float(value), 4)

        no_discharge_slots = getattr(
            getattr(self, "config_entry", None), "data", {}
        ).get("no_discharge_time_slots", []) or []
        if isinstance(no_discharge_slots, dict):
            no_discharge_slots = [no_discharge_slots]

        return (
            round(float(self._predictive_safety_margin_pct or 0.0), 3),
            round(float(self._predictive_min_soc_floor or 0.0), 3),
            bool(self._predictive_min_soc_floor_enabled),
            _rounded(getattr(self, "max_price_threshold", None)),
            _rounded(getattr(self, "min_arbitrage_margin", None)),
            _rounded(getattr(self, "round_trip_efficiency", None)),
            _rounded(getattr(self, "negative_injection_threshold", None)),
            _rounded(getattr(self, "predischarge_reserve_soc", None)),
            bool(getattr(self, "weekly_full_charge_enabled", False)),
            getattr(self, "weekly_full_charge_day", None),
            bool(getattr(self, "capacity_protection_enabled", False)),
            _rounded(getattr(self, "max_contracted_power", None)),
            bool(getattr(self, "enable_system_power_limits", False)),
            _rounded(getattr(self, "system_max_charge_power", None)),
            _rounded(getattr(self, "system_max_discharge_power", None)),
            bool(getattr(self, "vacation_mode_enabled", False)),
            bool(getattr(self, "charge_delay_enabled", False)),
            bool(getattr(self, "smart_predischarge_enabled", False)),
            bool(getattr(self, "negative_price_charging_enabled", False)),
            bool(getattr(self, "solar_off_negative_price_enabled", False)),
            _rounded(getattr(self, "discharge_price_threshold", None)),
            bool(getattr(self, "dp_price_discharge_control", False)),
            tuple(
                (
                    slot.get("start_time"),
                    slot.get("end_time"),
                    tuple(sorted(slot.get("days") or [])),
                    bool(slot.get("enabled", True)),
                    bool(slot.get("allow_discharge", False)),
                )
                for slot in no_discharge_slots
                if slot.get("battery_scope", "all") == "all" or slot.get("allow_discharge")
            ),
            tuple(
                (
                    getattr(c, "device_key", None),
                    getattr(c, "min_soc", None),
                    getattr(c, "max_soc", None),
                )
                for c in self.coordinators
            ),
        )

    def invalidate_predictive_plan(self, reason: str) -> None:
        """Force the next control cycle to rebuild the predictive charge plan.

        A plan decided against grid charging on the old value of a knob the user
        has since moved — a raised max SOC, a raised guaranteed floor, a larger
        margin — used to stand until the next scheduled evaluation, and time
        slot mode has no manual rebuild to fall back on at all.

        Time slot re-enters its own initial-evaluation path by clearing the SOC
        reference; dynamic pricing consumes the flag on its next cycle. Real-time
        price needs neither: it reads the ``_dp_config_dirty_at`` stamp to drop
        its cached "not needed" decision.
        """
        if _no_batteries(self):
            return  # no battery, no plan to rebuild (the car's own plan calls this)
        self.last_evaluation_soc = None
        self._dp_config_dirty = True
        self._dp_config_dirty_at = time.monotonic()
        _LOGGER.info("Predictive plan invalidated: %s", reason)

    def update_pd_parameters(self):
        """Re-read PD controller parameters from config_entry.data (hot-reload)."""
        old_consumption_sensor = self.consumption_sensor
        self.offgrid_power_sensor = self.config_entry.data.get(CONF_OFFGRID_POWER_SENSOR)
        self.offgrid_meter_inverted = self.config_entry.data.get(
            CONF_OFFGRID_METER_INVERTED, False
        )
        self.offgrid_mode_enabled = bool(
            self.offgrid_power_sensor
            and self.config_entry.data.get(CONF_OFFGRID_MODE_ENABLED, False)
        )
        self.offgrid_grid_former = self.config_entry.data.get(CONF_OFFGRID_GRID_FORMER)
        # Re-registered by the next cycle if the island rule still applies.
        getattr(self, "_setpoint_overrides", {}).pop("offgrid_former", None)
        if self.consumption_sensor != old_consumption_sensor:
            self._reset_consumption_source_tracking()
        self.meter_inverted = self.config_entry.data.get(CONF_METER_INVERTED, False)
        self.vacation_mode_enabled = self.config_entry.data.get(
            CONF_VACATION_MODE_ENABLED, False
        )
        load_categories(self.hass, self.config_entry.data)
        if self._phase_power_limiter is not None:
            self._phase_power_limiter.refresh_config()
            self._phase_power_limiter.update_manual_mode_warning(
                self.config_entry.entry_id,
                bool(self.config_entry.data.get(CONF_MANUAL_MODE_ENABLED, False)),
            )
        old_pricing_mode = self.predictive_charging_mode
        old_smart_predischarge = self.smart_predischarge_enabled
        old_curtailment_config = (
            self.negative_injection_threshold,
            self.predischarge_reserve_soc,
            self._solar_headroom_margin_pct,
        )
        old_negative_price_enabled = self.negative_price_charging_enabled
        # Update weekly full charge settings; reset completion state if day changed
        new_weekly_day = self.config_entry.data.get(CONF_WEEKLY_FULL_CHARGE_DAY, "sun")
        new_weekly_enabled = self.config_entry.data.get(CONF_ENABLE_WEEKLY_FULL_CHARGE, False)
        day_changed = new_weekly_day != self.weekly_full_charge_day
        feature_disabled = self.weekly_full_charge_enabled and not new_weekly_enabled
        if day_changed or feature_disabled:
            self._weekly_charge_mgr.reset_run(
                f"day changed from {self.weekly_full_charge_day.upper()} to {new_weekly_day.upper()}"
                if day_changed else "feature disabled"
            )
        self.weekly_full_charge_enabled = new_weekly_enabled
        self.weekly_full_charge_day = new_weekly_day

        self.deadband = self.config_entry.data.get(CONF_PD_DEADBAND, DEFAULT_PD_DEADBAND)
        self.kp = self.config_entry.data.get(CONF_PD_KP, DEFAULT_PD_KP)
        self.kd = self.config_entry.data.get(CONF_PD_KD, DEFAULT_PD_KD)
        self.max_power_change_per_cycle = self.config_entry.data.get(CONF_PD_MAX_POWER_CHANGE, DEFAULT_PD_MAX_POWER_CHANGE)
        self.direction_hysteresis = self.config_entry.data.get(CONF_PD_DIRECTION_HYSTERESIS, DEFAULT_PD_DIRECTION_HYSTERESIS)
        self.min_charge_power = self.config_entry.data.get(CONF_PD_MIN_CHARGE_POWER, DEFAULT_PD_MIN_CHARGE_POWER)
        self.min_discharge_power = self.config_entry.data.get(CONF_PD_MIN_DISCHARGE_POWER, DEFAULT_PD_MIN_DISCHARGE_POWER)
        self._relay_cooldown_s = self.config_entry.data.get(CONF_PD_RELAY_COOLDOWN, DEFAULT_PD_RELAY_COOLDOWN)
        self._min_cycle_interval_s = self.config_entry.data.get(CONF_PD_MIN_CYCLE_INTERVAL, DEFAULT_PD_MIN_CYCLE_INTERVAL)
        self.target_grid_power = self.config_entry.data.get(CONF_TARGET_GRID_POWER, DEFAULT_TARGET_GRID_POWER)
        self.enable_system_power_limits = self.config_entry.data.get(
            CONF_ENABLE_SYSTEM_POWER_LIMITS,
            (
                (self.config_entry.data.get(CONF_SYSTEM_MAX_CHARGE_POWER, DEFAULT_SYSTEM_MAX_CHARGE_POWER) or 0) > 0
                or (self.config_entry.data.get(CONF_SYSTEM_MAX_DISCHARGE_POWER, DEFAULT_SYSTEM_MAX_DISCHARGE_POWER) or 0) > 0
            ),
        )
        self.system_max_charge_power = self.config_entry.data.get(CONF_SYSTEM_MAX_CHARGE_POWER, DEFAULT_SYSTEM_MAX_CHARGE_POWER)
        self.system_max_discharge_power = self.config_entry.data.get(CONF_SYSTEM_MAX_DISCHARGE_POWER, DEFAULT_SYSTEM_MAX_DISCHARGE_POWER)
        self._refresh_effective_system_capacities()
        self._setpoint_offsets["user_target"] = self.target_grid_power
        # No-PD direct-tracking: re-read flags and (re)apply/release the overrides.
        # Must run after the PD params above are reloaded so the override wins.
        self.no_pd_mode_enabled = self.config_entry.data.get(CONF_NO_PD_MODE_ENABLED, DEFAULT_NO_PD_MODE_ENABLED)
        self.charge_priority = self.config_entry.data.get(CONF_CHARGE_PRIORITY, DEFAULT_CHARGE_PRIORITY)
        self.observed_charge_priority = self.config_entry.data.get(
            CONF_OBSERVED_CHARGE_PRIORITY, DEFAULT_OBSERVED_CHARGE_PRIORITY
        )
        self.primary_battery = self.config_entry.data.get(CONF_PRIMARY_BATTERY, DEFAULT_PRIMARY_BATTERY)
        self.discharge_last_battery = self.config_entry.data.get(
            CONF_DISCHARGE_LAST_BATTERY, DEFAULT_DISCHARGE_LAST_BATTERY
        )
        self.primary_feedforward_enabled = self.config_entry.data.get(
            CONF_PRIMARY_FEEDFORWARD_ENABLED, DEFAULT_PRIMARY_FEEDFORWARD_ENABLED
        )
        self._no_pd_command_delay = self.config_entry.data.get(CONF_NO_PD_COMMAND_DELAY, DEFAULT_NO_PD_COMMAND_DELAY)
        self._apply_no_pd_overrides()
        self.max_contracted_power = self.config_entry.data.get(CONF_MAX_CONTRACTED_POWER, 7000)
        self._delay_safety_margin_h = self.config_entry.data.get(CONF_DELAY_SAFETY_MARGIN_MIN, DEFAULT_DELAY_SAFETY_MARGIN_MIN) / 60.0
        self._charge_delay_status["safety_margin_min"] = int(self._delay_safety_margin_h * 60)
        new_balance_deadband = self.config_entry.data.get(CONF_CHARGE_DELAY_BALANCE_DEADBAND_KWH, DEFAULT_CHARGE_DELAY_BALANCE_DEADBAND_KWH)
        if new_balance_deadband != self._charge_delay_balance_deadband_kwh:
            # Force the balance check to recompute with the new tolerance on the
            # next cycle (it is otherwise cached until the forecast value moves).
            self._charge_delay_forecast_cache = None
            self._charge_delay_forecast_source_cache = None
            self._charge_delay_forecast_conversion_cache = None
            self._charge_delay_profile_source_cache = None
        self._charge_delay_balance_deadband_kwh = new_balance_deadband
        self._delay_soc_setpoint_enabled = self.config_entry.data.get(CONF_DELAY_SOC_SETPOINT_ENABLED, DEFAULT_DELAY_SOC_SETPOINT_ENABLED)
        self._delay_soc_setpoint = self.config_entry.data.get(CONF_DELAY_SOC_SETPOINT, DEFAULT_DELAY_SOC_SETPOINT)
        # Temperature-based charge derate
        self.temp_charge_limit_enabled = self.config_entry.data.get(CONF_ENABLE_TEMP_CHARGE_LIMIT, DEFAULT_ENABLE_TEMP_CHARGE_LIMIT)
        self._temp_charge_limit_c = self.config_entry.data.get(CONF_TEMP_CHARGE_LIMIT_C, DEFAULT_TEMP_CHARGE_LIMIT_C)
        self._temp_charge_limit_band_c = self.config_entry.data.get(CONF_TEMP_CHARGE_LIMIT_BAND_C, DEFAULT_TEMP_CHARGE_LIMIT_BAND_C)
        self._temp_charge_limit_floor_pct = self.config_entry.data.get(CONF_TEMP_CHARGE_LIMIT_FLOOR_PCT, DEFAULT_TEMP_CHARGE_LIMIT_FLOOR_PCT)
        self.temp_limit_apply_discharge = self.config_entry.data.get(CONF_TEMP_LIMIT_APPLY_DISCHARGE, DEFAULT_TEMP_LIMIT_APPLY_DISCHARGE)
        self._weekly_full_charge_skip_delay = self.config_entry.data.get(
            CONF_WEEKLY_FULL_CHARGE_SKIP_DELAY, DEFAULT_WEEKLY_FULL_CHARGE_SKIP_DELAY
        )
        calculations.refresh_solar_safety_margin(self)
        self._predictive_min_soc_floor = self.config_entry.data.get(CONF_PREDICTIVE_MIN_SOC_FLOOR, DEFAULT_PREDICTIVE_MIN_SOC_FLOOR)
        self._predictive_min_soc_floor_enabled = self.config_entry.data.get(CONF_ENABLE_MIN_SOC_FLOOR, self._predictive_min_soc_floor_enabled)
        self._charge_delay_status["soc_setpoint"] = self._delay_soc_setpoint if self._delay_soc_setpoint_enabled else None
        self.charge_delay_enabled = self.config_entry.data.get(
            CONF_ENABLE_CHARGE_DELAY,
            self.config_entry.data.get(CONF_ENABLE_WEEKLY_FULL_CHARGE_DELAY, False)
        )
        self.solar_forecast_sensor = get_configured_solar_forecast_sensor(
            self, "today"
        )
        self.solar_forecast_remaining_sensor = get_configured_solar_forecast_sensor(
            self, "remaining"
        )
        self.solar_production_sensor = self.config_entry.data.get(CONF_SOLAR_PRODUCTION_SENSOR, None)
        self.solar_profile_mode = normalize_solar_profile_mode(
            self.config_entry.data.get(CONF_SOLAR_PROFILE_MODE, DEFAULT_SOLAR_PROFILE_MODE)
        )
        self.predictive_charging_mode = self.config_entry.data.get(CONF_PREDICTIVE_CHARGING_MODE, PREDICTIVE_MODE_TIME_SLOT)
        self.price_sensor = self.config_entry.data.get(CONF_PRICE_SENSOR, None)
        self.price_integration_type = self.config_entry.data.get(CONF_PRICE_INTEGRATION_TYPE, PRICE_INTEGRATION_NORDPOOL)
        self.td20_price_punta = self.config_entry.data.get(CONF_TD20_PRICE_PUNTA)
        self.td20_price_llano = self.config_entry.data.get(CONF_TD20_PRICE_LLANO)
        self.td20_price_valle = self.config_entry.data.get(CONF_TD20_PRICE_VALLE)
        self.td20_export_price = self.config_entry.data.get(CONF_TD20_EXPORT_PRICE)
        self.td20_workday_entity = self.config_entry.data.get(CONF_TD20_WORKDAY_ENTITY)
        self.fixed_tariff_bands = self.config_entry.data.get(CONF_FIXED_TARIFF_BANDS)
        self.fixed_tariff_base_price = self.config_entry.data.get(CONF_FIXED_TARIFF_BASE_PRICE)
        self.max_price_threshold = effective_price_threshold(
            self.config_entry.data, CONF_MAX_PRICE_THRESHOLD, CONF_MAX_PRICE_THRESHOLD_ENABLED
        )
        self.discharge_price_threshold = effective_price_threshold(
            self.config_entry.data, CONF_DISCHARGE_PRICE_THRESHOLD, CONF_DISCHARGE_PRICE_THRESHOLD_ENABLED
        )
        self.min_arbitrage_margin = self.config_entry.data.get(CONF_MIN_ARBITRAGE_MARGIN, None)
        self.round_trip_efficiency = self.config_entry.data.get(CONF_ROUND_TRIP_EFFICIENCY)
        self.smart_predischarge_enabled = self.config_entry.data.get(
            CONF_SMART_PREDISCHARGE_ENABLED, DEFAULT_SMART_PREDISCHARGE_ENABLED
        )
        self.negative_injection_threshold = self.config_entry.data.get(
            CONF_NEGATIVE_INJECTION_THRESHOLD, DEFAULT_NEGATIVE_INJECTION_THRESHOLD
        )
        self.predischarge_reserve_soc = self.config_entry.data.get(
            CONF_PREDISCHARGE_RESERVE_SOC, DEFAULT_PREDISCHARGE_RESERVE_SOC
        )
        self.negative_price_charging_enabled = self.config_entry.data.get(
            CONF_NEGATIVE_PRICE_CHARGING_ENABLED,
            DEFAULT_NEGATIVE_PRICE_CHARGING_ENABLED,
        )
        self.solar_off_negative_price_enabled = self.config_entry.data.get(
            CONF_SOLAR_OFF_NEGATIVE_PRICE_ENABLED,
            DEFAULT_SOLAR_OFF_NEGATIVE_PRICE_ENABLED,
        )
        new_curtailment_config = (
            self.negative_injection_threshold,
            self.predischarge_reserve_soc,
            self._solar_headroom_margin_pct,
        )
        new_negative_price_enabled = self.negative_price_charging_enabled
        old_surplus_hold_config = (
            self.surplus_price_hold_enabled,
            self.export_price_sensor,
            self.export_price_integration_type,
            self.zonneplan_export_bonus_enabled,
        )
        self.surplus_price_hold_enabled = self.config_entry.data.get(
            CONF_SURPLUS_PRICE_HOLD_ENABLED, DEFAULT_SURPLUS_PRICE_HOLD_ENABLED
        )
        self.surplus_hold_min_saving = self.config_entry.data.get(
            CONF_SURPLUS_HOLD_MIN_SAVING, DEFAULT_SURPLUS_HOLD_MIN_SAVING
        )
        self.high_price_discharge_enabled = self.config_entry.data.get(
            CONF_HIGH_PRICE_DISCHARGE_ENABLED, DEFAULT_HIGH_PRICE_DISCHARGE_ENABLED
        )
        self.high_price_surplus_export_enabled = self.config_entry.data.get(
            CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED, DEFAULT_HIGH_PRICE_SURPLUS_EXPORT_ENABLED
        )
        self.high_price_discharge_max_power_w = default_high_price_discharge_max_power(
            self.config_entry.data
        )
        self.export_price_sensor = self.config_entry.data.get(CONF_EXPORT_PRICE_SENSOR, None)
        self.export_price_integration_type = self.config_entry.data.get(
            CONF_EXPORT_PRICE_INTEGRATION_TYPE, None
        )
        self.zonneplan_export_bonus_enabled = self.config_entry.data.get(
            CONF_ZONNEPLAN_EXPORT_BONUS_ENABLED,
            DEFAULT_ZONNEPLAN_EXPORT_BONUS_ENABLED,
        )
        # A stale plan built against the old price curve, or one left behind by
        # a feature that was just switched off, must never keep charging blocked.
        if (
            old_pricing_mode != self.predictive_charging_mode
            or old_surplus_hold_config != (
                self.surplus_price_hold_enabled,
                self.export_price_sensor,
                self.export_price_integration_type,
                self.zonneplan_export_bonus_enabled,
            )
            or not self.surplus_price_hold_enabled
            or self.predictive_charging_mode != PREDICTIVE_MODE_DYNAMIC_PRICING
        ):
            if self._surplus_hold_mgr is not None:
                self._surplus_hold_mgr.clear("mode_or_configuration_changed")
        self.grid_import_window_enabled = ChargeDischargeController._grid_import_window_setting(
            self, self.config_entry.data
        )
        self.capacity_protection_enabled = self.config_entry.data.get(CONF_CAPACITY_PROTECTION_ENABLED, False)
        self.capacity_protection_soc_threshold = self.config_entry.data.get(CONF_CAPACITY_PROTECTION_SOC_THRESHOLD, DEFAULT_CAPACITY_PROTECTION_SOC)

        if (
            old_pricing_mode != self.predictive_charging_mode
            or old_smart_predischarge != self.smart_predischarge_enabled
            or old_curtailment_config != new_curtailment_config
            or self.predictive_charging_mode != PREDICTIVE_MODE_DYNAMIC_PRICING
            or not self.smart_predischarge_enabled
        ):
            self._pricing_mgr.clear_curtailment_runtime(
                "mode_or_configuration_changed"
            )

        if (
            old_pricing_mode != self.predictive_charging_mode
            or old_negative_price_enabled != new_negative_price_enabled
            or self.predictive_charging_mode != PREDICTIVE_MODE_DYNAMIC_PRICING
        ):
            self._pricing_mgr.clear_negative_price_runtime(
                "mode_or_configuration_changed"
            )

        # Hourly balance: ON→OFF cleans up offset; flag change is enough for async_process to react
        new_hb_enabled = self.config_entry.data.get(CONF_ENABLE_HOURLY_BALANCE, False)
        if self.hourly_balance_enabled and not new_hb_enabled:
            if self._hourly_balance_mgr is not None:
                self._hourly_balance_mgr.clear_offset()
            else:
                self.remove_setpoint_offset("hourly_balance")
            _LOGGER.info("Hourly Net Balance: DISABLED via hot-reload")
        elif not self.hourly_balance_enabled and new_hb_enabled:
            _LOGGER.info("Hourly Net Balance: ENABLED via hot-reload")
        self.hourly_balance_enabled = new_hb_enabled

        _LOGGER.info(
            "PD parameters hot-reloaded: Kp=%.2f, Kd=%.2f, deadband=%d, max_change=%d, "
            "hysteresis=%d, min_charge=%d, min_discharge=%d, system_limits=%s, system_max_charge=%d, "
            "system_max_discharge=%d",
            self.kp, self.kd, self.deadband, self.max_power_change_per_cycle,
            self.direction_hysteresis, self.min_charge_power, self.min_discharge_power,
            self.enable_system_power_limits,
            self.system_max_charge_power, self.system_max_discharge_power,
        )

    def _update_pd_quality_metrics(self, error: float, sign_changed: bool, active_target: float, pd_limited: bool) -> None:
        """Update control-quality EMAs (grid-error RMS and oscillation rate).

        Called once per active PD cycle (skipped when the controller is paused by
        restrictions). Uses real monotonic elapsed time so the averaging window is
        constant under the variable event-driven cadence.

        A setpoint/target step (hourly balance, capacity protection, a user target
        change, ...) makes the error spike while the battery ramps to the new target;
        that transient is skipped through a short grace window so it doesn't inflate
        the metric. Detection is source-agnostic: it keys on active_target moving.

        After a long gap (the PD was not in control: a grid-charge slot, the weekly
        full charge, manual mode, ...) the stored numbers describe the situation
        before the gap, and the batteries are still running the previous command
        when the PD takes over. The metric then starts over: it skips the hand-over
        through the same settle window, and weighs the readings after it equally
        until they cover one metric window. Until then it reports no RMS, so the
        sensor shows "collecting_data" instead of a verdict on a few seconds.

        While the PD is battery-limited (no headroom to reduce the error) the residual
        error is not a tuning fault, so the metric is skipped too — the sensor reports
        the "battery_limited" state instead.
        """
        now = time.monotonic()
        if (
            self._pd_quality_prev_target is not None
            and abs(active_target - self._pd_quality_prev_target) > max(self.deadband, 20.0)
        ):
            self._pd_quality_settle_until = now + self._pd_quality_step_grace_s
        self._pd_quality_prev_target = active_target
        if (
            self._pd_quality_last_ts is not None
            and now - self._pd_quality_last_ts > PD_QUALITY_RESTART_GAP_S
        ):
            self._pd_quality_settle_until = max(
                self._pd_quality_settle_until, now + PD_QUALITY_RESTART_SETTLE_S
            )
            self._pd_quality_rms_ema = None
            self._pd_quality_osc_ema = 0.0
            self._pd_quality_warmup_start = self._pd_quality_settle_until

        if pd_limited or now < self._pd_quality_settle_until:
            # Keep the timestamp fresh so the EMA resumes smoothly (small dt) instead
            # of seeing one huge gap that would snap it to the post-step value.
            self._pd_quality_last_ts = now
            return

        if self._pd_quality_last_ts is None:
            self._pd_quality_last_ts = now
            self._pd_quality_last_advance_ts = now
            self._pd_quality_rms_ema = error * error
            return
        dt = now - self._pd_quality_last_ts
        self._pd_quality_last_ts = now
        if dt <= 0:
            return
        self._pd_quality_last_advance_ts = now
        tau = self._pd_quality_tau
        if self._pd_quality_warmup_start is not None and self._pd_quality_rms_ema is not None:
            # Restart warm-up: the window grows with the data, so every reading
            # since the restart weighs the same until a full window is covered.
            warm_s = now - self._pd_quality_warmup_start
            if warm_s >= tau:
                self._pd_quality_warmup_start = None
            else:
                tau = warm_s
        alpha = dt / (tau + dt)
        sq = error * error
        if self._pd_quality_rms_ema is None:
            self._pd_quality_rms_ema = sq
            if self._pd_quality_warmup_start is not None:
                self._pd_quality_warmup_start = now
        else:
            self._pd_quality_rms_ema += alpha * (sq - self._pd_quality_rms_ema)
        # Oscillation rate in events/min: the instantaneous rate for this gap is
        # (60/dt) when a sign change occurred this cycle, 0 otherwise; smoothed.
        inst_per_min = (60.0 / dt) if sign_changed else 0.0
        self._pd_quality_osc_ema += alpha * (inst_per_min - self._pd_quality_osc_ema)

    def _set_pd_limited(self, value: bool) -> None:
        """Set the battery-limited flag and stamp it for the TTL."""
        self._pd_limited = value
        self._pd_limited_ts = time.monotonic() if value else None

    def _set_pd_blocked(self, value: bool) -> None:
        """Set the demand-blocked flag and stamp it for the TTL."""
        self._pd_blocked = value
        self._pd_blocked_ts = time.monotonic() if value else None

    def _pd_flag_live(self, value: bool, stamped_at: float | None) -> bool:
        """Return True while a set flag is still within its TTL."""
        if not value or stamped_at is None:
            return False
        return (time.monotonic() - stamped_at) <= self._pd_flag_ttl_s

    @property
    def pd_limited(self) -> bool:
        """Battery-limited, as long as a cycle confirmed it recently."""
        return self._pd_flag_live(self._pd_limited, self._pd_limited_ts)

    @property
    def pd_blocked(self) -> bool:
        """Demand-blocked, as long as a cycle confirmed it recently."""
        return self._pd_flag_live(self._pd_blocked, self._pd_blocked_ts)

    @property
    def pd_quality_rms_error(self) -> float | None:
        """RMS of the grid-control error over the metric window (W), or None.

        None also while the metric restarts after a long gap and its fresh
        readings don't cover one metric window yet.
        """
        if self._pd_quality_rms_ema is None:
            return None
        if (
            self._pd_quality_warmup_start is not None
            and time.monotonic() - self._pd_quality_warmup_start < self._pd_quality_tau
        ):
            return None
        return math.sqrt(max(0.0, self._pd_quality_rms_ema))

    @property
    def pd_quality_age_s(self) -> float | None:
        """Seconds since the quality metric last advanced, or None if never.

        The metric only advances on cycles where the loop is genuinely in
        control; a long age means the EMAs describe a situation that is hours
        old and must not be presented as a live verdict. Skipped cycles bump
        _pd_quality_last_ts (the EMA anchor) but not the advance timestamp, so
        this measures the age of the numbers rather than of the last call.
        """
        if self._pd_quality_last_advance_ts is None:
            return None
        return max(0.0, time.monotonic() - self._pd_quality_last_advance_ts)

    @property
    def pd_quality_oscillation_per_min(self) -> float:
        """Smoothed error-sign-change rate (events/min); a hunting indicator."""
        return self._pd_quality_osc_ema

    def _make_block_record(self, registry: dict, source: str, reason: str, details: dict | None) -> dict:
        """Build a blocker record, preserving the original activation time."""
        existing = registry.get(source)
        return {
            "reason": reason,
            "details": details or {},
            "since": existing.get("since") if existing else dt_util.utcnow(),
        }

    def _serialize_blockers(self, registry: dict[str, dict]) -> dict:
        """Return blockers with JSON/state-attribute friendly values."""
        return {
            source: {
                "reason": record.get("reason"),
                "details": dict(record.get("details") or {}),
                "since": record["since"].isoformat() if record.get("since") else None,
            }
            for source, record in registry.items()
        }

    @staticmethod
    def _format_blockers_for_log(blockers: dict) -> str:
        """Return a compact one-line blocker summary for logs."""
        if not blockers:
            return "none"

        parts = []
        for source, record in blockers.items():
            reason = record.get("reason") or source
            details = record.get("details") or {}
            detail_text = ",".join(
                f"{key}={value}"
                for key, value in details.items()
                if value is not None
            )
            if detail_text:
                parts.append(f"{source}:{reason}({detail_text})")
            else:
                parts.append(f"{source}:{reason}")
        return ";".join(parts)

    def _format_setpoint_summary_for_log(self) -> str:
        """Return current target contributors in a compact form."""
        offsets = ",".join(
            f"{source}={value:.1f}W"
            for source, value in self._setpoint_offsets.items()
        ) or "none"
        overrides = {
            source: {"priority": priority, "value": round(value, 1)}
            for source, (priority, value) in self._setpoint_overrides.items()
        }
        if self._setpoint_overrides:
            active_source, (_, active_value) = max(
                self._setpoint_overrides.items(),
                key=lambda item: item[1][0],
            )
            override = f"{active_source}={active_value:.1f}W"
        else:
            override = "none"
        return f"offsets={offsets} active_override={override} overrides={overrides or 'none'}"

    def _should_log_rate_limiter(self, requested_change_w: float) -> bool:
        """Return True when rate limiting newly matters enough to log."""
        direction = 1 if requested_change_w > 0 else -1
        previous_change = self._rate_limiter_last_logged_change
        change_threshold = max(250.0, self.max_power_change_per_cycle * 0.25)

        should_log = (
            not self._rate_limiter_was_active
            or direction != self._rate_limiter_last_direction
            or previous_change is None
            or abs(requested_change_w - previous_change) >= change_threshold
        )

        self._rate_limiter_was_active = True
        self._rate_limiter_last_direction = direction
        if should_log:
            self._rate_limiter_last_logged_change = requested_change_w
        return should_log

    def _clear_rate_limiter_state(self) -> None:
        """Mark the rate limiter as inactive so the next clamp is logged once."""
        self._rate_limiter_was_active = False
        self._rate_limiter_last_direction = 0
        self._rate_limiter_last_logged_change = None

    def _block_registry(self, is_charging: bool, coordinator=None) -> dict:
        """Return the mutable blocker registry for a direction and scope."""
        if coordinator is None:
            return self._global_charge_blockers if is_charging else self._global_discharge_blockers
        registries = self._battery_charge_blockers if is_charging else self._battery_discharge_blockers
        return registries.setdefault(coordinator, {})

    def _set_operation_block(self, is_charging: bool, source: str, reason: str, details: dict | None = None, coordinator=None) -> None:
        registry = self._block_registry(is_charging, coordinator)
        old = registry.get(source)
        registry[source] = self._make_block_record(registry, source, reason, details)
        if old is None:
            scope = "global" if coordinator is None else coordinator.name
            _LOGGER.debug(
                "%s block added [%s]: %s",
                "Charge" if is_charging else "Discharge",
                scope,
                self._format_blockers_for_log({source: registry[source]}),
            )

    def _remove_operation_block(self, is_charging: bool, source: str, coordinator=None) -> None:
        if coordinator is None:
            registry = self._global_charge_blockers if is_charging else self._global_discharge_blockers
        else:
            registries = self._battery_charge_blockers if is_charging else self._battery_discharge_blockers
            registry = registries.get(coordinator)
            if registry is None:
                return
        removed = registry.pop(source, None)
        if removed is not None:
            scope = "global" if coordinator is None else coordinator.name
            _LOGGER.debug(
                "%s block removed [%s]: %s",
                "Charge" if is_charging else "Discharge",
                scope,
                self._format_blockers_for_log({source: removed}),
            )
        if coordinator is not None and not registry:
            registries.pop(coordinator, None)

    def set_charge_block(self, source: str, reason: str, details: dict | None = None, coordinator=None) -> None:
        """Register or update a charge blocker."""
        self._set_operation_block(True, source, reason, details, coordinator)

    def remove_charge_block(self, source: str, coordinator=None) -> None:
        """Remove a charge blocker."""
        self._remove_operation_block(True, source, coordinator)

    def set_discharge_block(self, source: str, reason: str, details: dict | None = None, coordinator=None) -> None:
        """Register or update a discharge blocker."""
        self._set_operation_block(False, source, reason, details, coordinator)

    def remove_discharge_block(self, source: str, coordinator=None) -> None:
        """Remove a discharge blocker."""
        self._remove_operation_block(False, source, coordinator)

    def is_charge_blocked(self, coordinator=None) -> bool:
        """Return True if charge is blocked globally or for the given battery."""
        if self._global_charge_blockers:
            return True
        return bool(coordinator is not None and self._battery_charge_blockers.get(coordinator))

    def is_discharge_blocked(
        self, coordinator=None, *, ignore_economic: bool = False, ignore_policy: bool = False
    ) -> bool:
        """Return True if discharge is blocked globally or for the given battery.

        While the grid import cap is engaged against a policy block, policy
        blockers give way on their own (#506), so every caller (the early
        return, availability, the command guard) sees the same answer.
        """
        ignored = (
            POLICY_DISCHARGE_BLOCKERS
            if ignore_policy or getattr(self, "_cap_overrides_policy", False)
            else ECONOMIC_DISCHARGE_BLOCKERS if ignore_economic else frozenset()
        )
        global_blockers = {
            k: v for k, v in self._global_discharge_blockers.items() if k not in ignored
        }
        if global_blockers:
            return True
        if coordinator is None:
            return False
        blockers = {
            k: v
            for k, v in self._battery_discharge_blockers.get(coordinator, {}).items()
            if k not in ignored
        }
        if self._capacity_protection_overrides_curtailment():
            return bool(
                set(blockers) - {"curtailment_negative_window"}
            )
        return bool(blockers)

    def _capacity_protection_overrides_curtailment(self) -> bool:
        """Whether the priority-10 capacity-safety path may use the battery."""
        return bool(
            getattr(self, "_capacity_protection_active", False)
            or "capacity_protection" in getattr(self, "_setpoint_overrides", {})
        )

    def get_charge_blockers(self, coordinator=None) -> dict:
        """Return charge blockers for the requested scope."""
        if coordinator is None:
            return self._serialize_blockers(self._global_charge_blockers)
        merged = dict(self._global_charge_blockers)
        merged.update(self._battery_charge_blockers.get(coordinator, {}))
        return self._serialize_blockers(merged)

    def discharge_held_for_later(self) -> bool:
        """A plan hold keeps stored energy for later: the house buys now."""
        if _DAILY_OPERATION_HOLD_SOURCES & set(self._global_discharge_blockers):
            return True
        return any(
            _DAILY_OPERATION_HOLD_SOURCES & set(blocks)
            for blocks in self._battery_discharge_blockers.values()
        )

    def get_discharge_blockers(self, coordinator=None) -> dict:
        """Return discharge blockers for the requested scope."""
        if coordinator is None:
            return self._serialize_blockers(self._global_discharge_blockers)
        merged = dict(self._global_discharge_blockers)
        merged.update(self._battery_discharge_blockers.get(coordinator, {}))
        if getattr(self, "_cap_overrides_policy", False):
            # Suspended while the grid import cap needs the battery (#506).
            merged = {k: v for k, v in merged.items() if k not in POLICY_DISCHARGE_BLOCKERS}
        if self._capacity_protection_overrides_curtailment():
            # Capacity protection owns priority 10 and must remain able to
            # shave a peak even while the solar window guard is active.
            merged.pop("curtailment_negative_window", None)
        return self._serialize_blockers(merged)

    def get_battery_charge_blockers(self) -> dict:
        """Return per-battery charge blockers for diagnostics."""
        return {
            coordinator.name: self._serialize_blockers(blockers)
            for coordinator, blockers in self._battery_charge_blockers.items()
            if blockers
        }

    def get_battery_discharge_blockers(self) -> dict:
        """Return per-battery discharge blockers for diagnostics."""
        return {
            coordinator.name: self._serialize_blockers(blockers)
            for coordinator, blockers in self._battery_discharge_blockers.items()
            if blockers
        }

    def _known_batteries_for_block_summary(self) -> list:
        """Return batteries with enough data to summarize effective blockers."""
        return [
            coordinator
            for coordinator in self.coordinators
            if coordinator.data is not None
            and coordinator.is_available
            and not ChargeDischargeController._is_battery_manual_owned(coordinator)
        ]

    def is_charge_effectively_blocked(self) -> bool:
        """Return True when no known battery can currently accept charge."""
        if self._global_charge_blockers:
            return True
        batteries = self._known_batteries_for_block_summary()
        return bool(batteries) and all(
            self.is_charge_blocked(coordinator) for coordinator in batteries
        )

    def is_discharge_effectively_blocked(self) -> bool:
        """Return True when no known battery can currently discharge."""
        if self._global_discharge_blockers:
            return True
        batteries = self._known_batteries_for_block_summary()
        return bool(batteries) and all(
            self.is_discharge_blocked(coordinator) for coordinator in batteries
        )

    def _slot_battery_key(self, coordinator) -> str | None:
        """Return 'battery_<N>' for this coordinator's index, or None if unknown."""
        try:
            idx = self.coordinators.index(coordinator)
        except ValueError:
            return None
        return f"battery_{idx + 1}"

    def _slot_battery_limits(self, slot: dict, coordinator) -> dict:
        """Return per-battery override values from `slot['battery_limits']` for this coord."""
        bkey = self._slot_battery_key(coordinator)
        if bkey is None:
            return {}
        return slot.get("battery_limits", {}).get(bkey) or {}

    def _slot_applies_to_battery(self, slot: dict, coordinator) -> bool:
        """Return True if `slot.battery_scope` matches this coordinator (or is 'all')."""
        scope = slot.get("battery_scope", "all")
        if scope == "all":
            return True
        bkey = self._slot_battery_key(coordinator)
        if bkey is None:
            return False
        return scope == bkey

    @staticmethod
    def _slot_time_matches(slot: dict, now_time) -> bool:
        """Return True if the current local time falls within the slot's window.

        Supports midnight crossing when start_time > end_time (e.g. 22:00–06:00).
        """
        from datetime import time as dt_time
        try:
            start = dt_time.fromisoformat(slot["start_time"])
            end = dt_time.fromisoformat(slot["end_time"])
        except Exception as e:
            _LOGGER.error("Error parsing time slot: %s", e)
            return False
        if start <= end:
            return start <= now_time <= end
        # Midnight crossing: matches if outside the [end, start] gap.
        return now_time >= start or now_time <= end

    def _is_time_slot_allowed(self, coordinator, is_charging: bool) -> bool:
        """Per-battery, per-direction whitelist check for time slots.

        Behaviour:
          - No slots configured → allowed.
          - No slot for this battery has `allow_<direction>=True` → whitelist
            inactive for that direction → allowed.
          - Otherwise: allowed only if the current time matches a slot whose
            `allow_<direction>=True`, scope applies, and day matches.
        """
        from datetime import datetime

        all_slots = self.config_entry.data.get("no_discharge_time_slots", [])
        slots = [s for s in all_slots if s.get("enabled", True)]
        if not slots:
            return True

        field = "allow_charge" if is_charging else "allow_discharge"
        relevant = [s for s in slots if self._slot_applies_to_battery(s, coordinator)]
        if not any(s.get(field, False) for s in relevant):
            return True

        now = local_now()
        current_time = now.time()
        current_day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][now.weekday()]

        for slot in relevant:
            if not slot.get(field, False):
                continue
            if current_day not in slot.get("days", []):
                continue
            if self._slot_time_matches(slot, current_time):
                return True
        return False

    def _refresh_time_slot_blocks(self) -> None:
        """Update per-battery charge/discharge blockers from the configured slots."""
        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                self.remove_charge_block("time_slot_charge", coordinator=coordinator)
                self.remove_discharge_block("time_slot_discharge", coordinator=coordinator)
                continue
            if self._is_time_slot_allowed(coordinator, True):
                self.remove_charge_block("time_slot_charge", coordinator=coordinator)
            else:
                self.set_charge_block(
                    "time_slot_charge",
                    "time_slot",
                    {"direction": "charge", "battery": coordinator.name},
                    coordinator=coordinator,
                )

            if self._is_time_slot_allowed(coordinator, False):
                self.remove_discharge_block("time_slot_discharge", coordinator=coordinator)
            else:
                self.set_discharge_block(
                    "time_slot_discharge",
                    "time_slot",
                    {"direction": "discharge", "battery": coordinator.name},
                    coordinator=coordinator,
                )

    def _refresh_user_battery_blocks(self) -> None:
        """Update per-battery blockers from the software allow switches."""
        for coordinator in self.coordinators:
            if getattr(coordinator, "allow_charge", True):
                self.remove_charge_block("user_battery_charge_disabled", coordinator=coordinator)
            else:
                self.set_charge_block(
                    "user_battery_charge_disabled",
                    "user_disabled",
                    {"battery": coordinator.name},
                    coordinator=coordinator,
                )

            if getattr(coordinator, "allow_discharge", True):
                self.remove_discharge_block("user_battery_discharge_disabled", coordinator=coordinator)
            else:
                self.set_discharge_block(
                    "user_battery_discharge_disabled",
                    "user_disabled",
                    {"battery": coordinator.name},
                    coordinator=coordinator,
                )

    def _weekly_full_charge_unlocked(self) -> bool:
        """Return True when charging to 100% should bypass configured max SOC.

        ``_weekly_delay_released``: Dynamic Pricing's optimizer plans the solar
        delay of this run (its exports keep 100 % reachable). Its own flag,
        cleared only when the run is no longer pending: the delay module's
        unlock resets at midnight, inside the run's night after."""
        weekly_charge_active = self._weekly_charge_mgr.is_active()
        if not weekly_charge_active:
            self._weekly_delay_released = False
        return weekly_charge_active and (
            not self.charge_delay_enabled
            or self._charge_delay_unlocked
            or self._balance_monitor_overrides_delay()
            or getattr(self, "_weekly_delay_released", False)
        )

    def _weekly_full_charge_tomorrow(self, now: datetime) -> bool:
        """Return True when tomorrow is the configured weekly full charge day."""
        from .const import WEEKDAY_MAP

        if not getattr(self, "weekly_full_charge_enabled", False):
            return False
        target = WEEKDAY_MAP.get(getattr(self, "weekly_full_charge_day", None))
        if target is None or (now.weekday() + 1) % 7 != target:
            return False
        # Not when every battery will skip it (full in the last 3 days).
        fleet_skips = getattr(getattr(self, "_weekly_charge_mgr", None), "fleet_skips", None)
        return not (callable(fleet_skips) and fleet_skips())

    def _weekly_full_charge_pending(self) -> bool:
        """Return True while a weekly full charge still has to reach 100% today."""
        manager = getattr(self, "_weekly_charge_mgr", None)
        return manager is not None and manager.is_active()

    def _weekly_skips(self, coordinator) -> bool:
        """Return True for a battery this week's full charge leaves out."""
        skips = getattr(getattr(self, "_weekly_charge_mgr", None), "skips", None)
        return callable(skips) and bool(skips(coordinator))

    def _weekly_100_for(self, coordinator) -> bool:
        """Return True while a pending weekly charge takes this battery to 100%."""
        return ChargeDischargeController._weekly_full_charge_pending(
            self
        ) and not ChargeDischargeController._weekly_skips(self, coordinator)

    def _weekly_full_charge_gap_kwh(self, coordinators) -> float:
        """Return the energy gap to 100% of the batteries a pending weekly charge fills."""
        if not ChargeDischargeController._weekly_full_charge_pending(self):
            return 0.0
        return sum(
            max(
                0.0,
                (100.0 - float(c.data.get("battery_soc", 0) or 0.0)) / 100.0
                * float(c.data.get("battery_total_energy", 0) or 0.0),
            )
            for c in coordinators
            if not ChargeDischargeController._weekly_skips(self, c)
        )

    def _charge_ceiling_soc(self, coordinator) -> float:
        """Return the SOC every charge path may plan against.

        Normally the configured ``max_soc``. While a weekly full charge is
        running the ceiling is 100%, so the energy balance, the predictive grid
        targets and the dispatch limits all size the same cycle instead of the
        planner stopping at max_soc and the weekly routine waiting for solar
        that may never arrive. A battery the run skips keeps its max_soc.
        """
        if ChargeDischargeController._weekly_100_for(self, coordinator):
            return 100.0
        return float(coordinator.max_soc)

    def _slot_charge_soc_max(self, coordinator) -> Optional[int]:
        """Return the active charge slot's SOC ceiling override, or None."""
        slot = self._get_active_slot(coordinator, "charge")
        if not slot or not slot.get("soc_override_enabled"):
            return None
        slot_max = self._slot_battery_limits(slot, coordinator).get("soc_max")
        if slot_max is None:
            return None
        try:
            return max(12, min(100, int(slot_max)))
        except (TypeError, ValueError):
            return None

    def _effective_charge_max_soc(
        self, coordinator, weekly_100_unlocked: bool, *, ignore_predictive_target: bool = False
    ) -> tuple[float, str]:
        """Return the current per-battery charge ceiling and the source of that ceiling.

        ``ignore_predictive_target`` returns the ceiling that applies to solar
        surplus: the predictive target only limits grid energy (issue #470).
        """
        # A predictive grid-charge target must stop at its explicit target even
        # when a weekly-full-charge window happens to overlap. On the weekly day
        # that target is itself sized to 100%, so the two no longer disagree.
        ceiling = ChargeDischargeController._charge_ceiling_soc(self, coordinator)
        # The slot ceiling has to fold into `ceiling` here rather than sit in a
        # branch below: a predictive grid charge returns on its own target and
        # never reached the slot branch, so a Time Slot that explicitly capped
        # charging was silently ignored for the whole window. Weekly full charge
        # still wins, as it did when the slot branch was ordered after it.
        slot_cap = ChargeDischargeController._slot_charge_soc_max(self, coordinator)
        if slot_cap is not None and not ChargeDischargeController._weekly_100_for(self, coordinator):
            ceiling = min(ceiling, slot_cap)

        if (
            self.grid_charging_active
            and self._predictive_charge_target_soc is not None
            and not ignore_predictive_target
        ):
            per_battery_target = self._predictive_charge_target_soc.get(coordinator)
            if per_battery_target is not None:
                return min(ceiling, per_battery_target), "predictive_target"

        if weekly_100_unlocked and not ChargeDischargeController._weekly_skips(self, coordinator):
            return 100, "weekly_full_charge"

        if slot_cap is not None:
            return slot_cap, "slot_soc_override"

        return coordinator.max_soc, "max_soc"

    def _effective_discharge_min_soc(self, coordinator) -> tuple[float, str]:
        """Return the current per-battery discharge floor and the source of that floor."""
        floor, source = coordinator.min_soc, "min_soc"
        slot = self._get_active_slot(coordinator, "discharge")
        if slot and slot.get("soc_override_enabled"):
            limits = self._slot_battery_limits(slot, coordinator)
            slot_min = limits.get("soc_min")
            if slot_min is not None:
                try:
                    floor, source = max(12, min(100, int(slot_min))), "slot_soc_override"
                except (TypeError, ValueError):
                    pass
        # The hardware's own reserve (Huawei backup power SOC) is a floor no
        # setting of ours can lower, so it wins over a lower minimum or slot.
        reserve = hardware_reserve_soc(coordinator)
        if reserve > floor:
            return reserve, "hardware_reserve"
        return floor, source

    def _refresh_battery_charge_limit_blocks(self) -> None:
        """Expose max-SOC and hysteresis charge availability as per-battery blockers."""
        weekly_100_unlocked = self._weekly_full_charge_unlocked()

        for coordinator in self.coordinators:
            self._predictive_solar_only_batteries.pop(coordinator.name, None)
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                self.remove_charge_block("max_soc", coordinator=coordinator)
                self.remove_charge_block("charge_hysteresis", coordinator=coordinator)
                self.remove_charge_block("bms_cutoff_retry", coordinator=coordinator)
                continue
            if coordinator.data is None:
                self.remove_charge_block("max_soc", coordinator=coordinator)
                self.remove_charge_block("charge_hysteresis", coordinator=coordinator)
                self.remove_charge_block("bms_cutoff_retry", coordinator=coordinator)
                continue

            current_soc = coordinator.data.get("battery_soc", 0)

            retry_pending = getattr(
                self, "_normal_balance_bms_cutoff_retry_pending", {}
            ).get(coordinator, False)
            if retry_pending:
                # A first Venus A/D refusal is provisional. Keep the battery
                # idle while the top cell relaxes; the retry path re-opens it
                # once the cell reaches the configured relaxation voltage.
                coordinator._hysteresis_active = False
                coordinator._hysteresis_base_soc = None
                self.remove_charge_block("max_soc", coordinator=coordinator)
                self.remove_charge_block("charge_hysteresis", coordinator=coordinator)
                self.set_charge_block(
                    "bms_cutoff_retry",
                    "bms_cutoff_retry",
                    {
                        "battery": coordinator.name,
                        "state": "waiting_for_relaxation",
                        "retry_voltage": cell_voltage_profile(coordinator).recal_retry_v,
                        "soc": current_soc,
                    },
                    coordinator=coordinator,
                )
                continue
            self.remove_charge_block("bms_cutoff_retry", coordinator=coordinator)

            if weekly_100_unlocked and not self._weekly_skips(coordinator):
                if coordinator.enable_charge_hysteresis and coordinator._hysteresis_active:
                    _LOGGER.debug("%s: Overriding hysteresis for weekly full charge", coordinator.name)
                coordinator._hysteresis_active = False
                coordinator._hysteresis_base_soc = None
                self.remove_charge_block("max_soc", coordinator=coordinator)
                self.remove_charge_block("charge_hysteresis", coordinator=coordinator)
                continue

            effective_max_soc, max_soc_source = self._effective_charge_max_soc(
                coordinator,
                weekly_100_unlocked,
            )
            # A coupled-pack battery is full when its *least* full pack reaches
            # the ceiling; its aggregate gets there while the last pack is still
            # filling (issue #350). Equals current_soc without pack telemetry.
            ceiling_soc = soc_vs_ceiling(coordinator, current_soc)

            should_charge_to_bms = getattr(self, "_should_charge_to_bms_cutoff", None)
            if should_charge_to_bms is not None and should_charge_to_bms(
                coordinator, effective_max_soc
            ):
                # Venus A/D can have coupled packs whose top-voltage telemetry
                # represents only the first pack. Keep the tapered charge alive
                # until the BMS itself confirms the cutoff.
                coordinator._hysteresis_active = False
                coordinator._hysteresis_base_soc = None
                self.remove_charge_block("max_soc", coordinator=coordinator)
                self.remove_charge_block("charge_hysteresis", coordinator=coordinator)
                continue

            if self._normal_balance_recal_override.get(coordinator):
                # SOC recalibration: don't let top-voltage hysteresis stop the
                # charge before the BMS cutoff.
                if coordinator.enable_charge_hysteresis and coordinator._hysteresis_active:
                    _LOGGER.debug("%s: Overriding hysteresis for SOC recalibration", coordinator.name)
                coordinator._hysteresis_active = False
                coordinator._hysteresis_base_soc = None
                self.remove_charge_block("max_soc", coordinator=coordinator)
                self.remove_charge_block("charge_hysteresis", coordinator=coordinator)
                continue

            bms_cutoff = self._weekly_charge_mgr.is_battery_full(coordinator)

            # Issue #470: reaching the predictive target only ends the grid
            # charge; below its normal ceiling the battery still takes solar
            # surplus, so report that instead of a charge blocker.
            solar_only = (
                max_soc_source == "predictive_target"
                and not bms_cutoff
                and ceiling_soc >= effective_max_soc
                and ceiling_soc < self._effective_charge_max_soc(
                    coordinator, weekly_100_unlocked, ignore_predictive_target=True
                )[0]
            )
            if solar_only:
                self._predictive_solar_only_batteries[coordinator.name] = {
                    "soc": current_soc,
                    "predictive_target": effective_max_soc,
                }
            at_ceiling = (ceiling_soc >= effective_max_soc and not solar_only) or bms_cutoff

            if coordinator.enable_charge_hysteresis:
                # Activate hysteresis when cell voltage hits the BMS cutoff threshold,
                # regardless of whether the charge tapper feature is enabled (but
                # not on a battery that has no tapper).
                # Uses effective_max_soc so slot/predictive overrides are respected.
                taper_at_top_voltage = _top_cell_stops_charge(
                    coordinator, effective_max_soc
                )
                # Clear a stale latch so charge can resume toward the raised
                # target; a genuine top-of-charge re-arms immediately below.
                if _charge_hysteresis_latch_is_stale(coordinator):
                    coordinator._hysteresis_active = False
                    coordinator._hysteresis_base_soc = None

                if ceiling_soc >= coordinator.max_soc or bms_cutoff or taper_at_top_voltage:
                    coordinator._hysteresis_active = True
                    if coordinator._hysteresis_base_soc is None:
                        # Base stays the aggregate: it answers "how far must the
                        # whole battery fall before recharging", not "is it full".
                        coordinator._hysteresis_base_soc = current_soc
                        coordinator._hysteresis_latch_max_soc = coordinator.max_soc

                hysteresis_base = (
                    coordinator._hysteresis_base_soc
                    if coordinator._hysteresis_base_soc is not None
                    else coordinator.max_soc
                )
                charge_threshold = hysteresis_base - coordinator.charge_hysteresis_percent

                if current_soc < charge_threshold:
                    coordinator._hysteresis_active = False
                    coordinator._hysteresis_base_soc = None

                if coordinator._hysteresis_active:
                    if at_ceiling:
                        self.set_charge_block(
                            "max_soc",
                            "max_soc",
                            {
                                "battery": coordinator.name,
                                "soc": current_soc,
                                "max_soc": coordinator.max_soc,
                                "effective_max_soc": effective_max_soc,
                                "source": max_soc_source,
                                "bms_cutoff": bms_cutoff,
                            },
                            coordinator=coordinator,
                        )
                    else:
                        self.remove_charge_block("max_soc", coordinator=coordinator)
                    self.set_charge_block(
                        "charge_hysteresis",
                        "hysteresis",
                        {
                            "battery": coordinator.name,
                            "soc": current_soc,
                            "max_soc": coordinator.max_soc,
                            "threshold": charge_threshold,
                            "base_soc": hysteresis_base,
                            "hysteresis_percent": coordinator.charge_hysteresis_percent,
                            "bms_cutoff": bms_cutoff,
                        },
                        coordinator=coordinator,
                    )
                    continue

            self.remove_charge_block("charge_hysteresis", coordinator=coordinator)

            if at_ceiling:
                self.set_charge_block(
                    "max_soc",
                    "max_soc",
                    {
                        "battery": coordinator.name,
                        "soc": current_soc,
                        "max_soc": coordinator.max_soc,
                        "effective_max_soc": effective_max_soc,
                        "source": max_soc_source,
                        "bms_cutoff": bms_cutoff,
                        **({"min_pack_soc": ceiling_soc} if ceiling_soc != current_soc else {}),
                    },
                    coordinator=coordinator,
                )
            else:
                self.remove_charge_block("max_soc", coordinator=coordinator)

    def _should_charge_to_bms_cutoff(self, coordinator, effective_max_soc: float) -> bool:
        """Return whether a top-voltage battery must remain charge-eligible."""
        manager = getattr(self, "_max_soc_mgr", None)
        should_charge = getattr(manager, "should_charge_to_bms_cutoff", None)
        if should_charge is None:
            return False
        return bool(should_charge(coordinator, effective_max_soc))

    def _refresh_battery_discharge_limit_blocks(self) -> None:
        """Expose min-SOC discharge availability as per-battery blockers."""
        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                self.remove_discharge_block("min_soc", coordinator=coordinator)
                continue
            if coordinator.data is None:
                self.remove_discharge_block("min_soc", coordinator=coordinator)
                continue

            current_soc = coordinator.data.get("battery_soc", 0)
            floor_soc, min_soc_source = self._effective_discharge_min_soc(coordinator)
            # The aggregate, also on a coupled-pack battery: its BMS rotates
            # packs and stops on the total, not on the first pack (issue #545).
            # Panels passing through keep it out of the block (#848).
            if current_soc <= floor_soc and not _floor_passthrough_w(self, coordinator):
                self.set_discharge_block(
                    "min_soc",
                    "min_soc",
                    {
                        "battery": coordinator.name,
                        "soc": current_soc,
                        "min_soc": coordinator.min_soc,
                        "effective_min_soc": floor_soc,
                        "source": min_soc_source,
                    },
                    coordinator=coordinator,
                )
            else:
                self.remove_discharge_block("min_soc", coordinator=coordinator)

    def _refresh_price_reserve_blocks(self) -> None:
        """Hold the battery in the slots the Dynamic Pricing plan holds (#888).

        Deliberately a blocker of its own rather than a raised ``min_soc``: the
        configured floor is read back by the curtailment snapshot builder. As
        an economic blocker it stops PD from discharging without moving any
        planner's idea of the battery; peak shaving and the other protections
        ignore it.
        """
        holds = getattr(self, "_dp_plan_holds", None)
        manager = getattr(self, "_discharge_reserve_mgr", None)
        now = _pricing_clock_now(self)
        # The reserve's own guards: manual control, anti-curtailment and
        # peak shaving spend the battery on purpose.
        guard = getattr(manager, "_release_guard", None)
        released = guard() if callable(guard) else None
        # A slot charged to its end that is done early (the house drew less
        # than forecast, or the battery was full) holds what is left of it: the
        # plan never discharged there (#1075).
        schedule = getattr(self, "_dynamic_pricing_schedule", None)
        done = getattr(self, "_dp_completed_slots", None) or ()
        # No holds (the previous allocator planned, D2) or another mode: none.
        planned = (
            holds | {s for s in getattr(schedule, "slot_charge_to_end", ()) if s.start in done}
            if holds is not None and manager is not None and manager.dynamic_pricing_active()
            else ()
        )
        slot = next((s for s in planned if s.start <= now < s.end), None)
        held = slot is not None and released is None
        slot_owned = getattr(self, "_is_manual_slot_owned", None)
        blocked = []
        for coordinator in self.coordinators:
            if (
                held
                and coordinator.data
                and getattr(coordinator, "is_available", True)
                and not ChargeDischargeController._is_battery_manual_owned(coordinator)
                and not (callable(slot_owned) and slot_owned(coordinator))
            ):
                self.set_discharge_block(
                    "price_reserve",
                    "price_reserve",
                    {"battery": coordinator.name, "origin": "plan"},
                    coordinator=coordinator,
                )
                blocked.append(coordinator.name)
            else:
                self.remove_discharge_block("price_reserve", coordinator=coordinator)
        # The status sensor's view: the held slot and where its run ends.
        until = slot.end if slot is not None else None
        starts = {s.start: s for s in planned}
        while until in starts:
            until = starts[until].end
        # Every run of held slots not yet over, as the daily chart draws them
        # (the old reserve's reserved_slots showed the future too).
        runs = []
        for s in sorted(planned, key=lambda s: s.start):
            if s.end <= now:
                continue
            if runs and runs[-1][1] == s.start:
                runs[-1][1] = s.end
            else:
                runs.append([s.start, s.end])
        self._plan_hold_status = {
            "held_batteries": blocked,
            "held_slot": slot.start.isoformat() if slot is not None else None,
            "held_until": until.isoformat() if until is not None else None,
            "release_reason": released if slot is not None else None,
            "upcoming_holds": [
                {"start": start.isoformat(), "end": end.isoformat()} for start, end in runs
            ],
        }

    def _refresh_ev_blocks(self) -> None:
        """Update EV charger blockers from no-telemetry charger state."""
        ev_pause_active, ev_charging_active = self._external_loads.check_ev_charger_state()
        if ev_pause_active:
            self.set_charge_block("ev_pause", "ev_pause", {"duration": "5_min"})
            self.set_discharge_block("ev_pause", "ev_pause", {"duration": "5_min"})
        else:
            self.remove_charge_block("ev_pause")
            self.remove_discharge_block("ev_pause")

        if ev_charging_active:
            self.set_discharge_block("ev_charging", "ev_charging")
        else:
            self.remove_discharge_block("ev_charging")

    def _refresh_managed_ev_blocks(self) -> None:
        """Blockers from managed chargers (own sources, never ``ev_pause``)."""
        manager = getattr(self, "_ev_charging_mgr", None)
        policies = list(manager.policies.values()) if manager is not None else []
        charge = [p.key for p in policies if p.block_battery_charge]
        discharge = [p.key for p in policies if p.block_battery_discharge]
        if charge:
            self.set_charge_block(
                "managed_ev_solar_priority", "managed_ev_solar_priority",
                {"chargers": ",".join(charge)},
            )
        else:
            self.remove_charge_block("managed_ev_solar_priority")
        if discharge:
            self.set_discharge_block(
                "managed_ev_settling", "managed_ev_settling",
                {"chargers": ",".join(discharge)},
            )
        else:
            self.remove_discharge_block("managed_ev_settling")

    def _refresh_dynamic_power_control_block(self) -> None:
        """Let self-regulating excluded loads react before battery operation."""
        status = self._external_loads.refresh_dynamic_power_control()
        details = {
            "phases": status["phases"],
            "hold_remaining_s": status["hold_remaining_s"],
            "yield_remaining_s": status["yield_remaining_s"],
        }
        if status["charge_blocked"]:
            self.set_charge_block(
                "excluded_device_dynamic_power_control",
                "dynamic_power_control",
                {
                    "devices": ",".join(status["blocked_devices"]),
                    **details,
                },
            )
        else:
            self.remove_charge_block("excluded_device_dynamic_power_control")

        if status["discharge_blocked"]:
            self.set_discharge_block(
                "excluded_device_dynamic_power_control",
                "dynamic_power_control",
                {
                    "devices": ",".join(status["discharge_blocked_devices"]),
                    **details,
                },
            )
        else:
            self.remove_discharge_block("excluded_device_dynamic_power_control")

    def _refresh_nom_telemetry_block(self) -> None:
        """No discharge while a NOM battery's power cannot be read."""
        manager = getattr(self, "_autonomous_mode_mgr", None)
        blind = manager.blind_batteries() if manager is not None else []
        if blind:
            self.set_discharge_block(
                "nom_telemetry",
                "autonomous_battery_telemetry_lost",
                {"batteries": ",".join(c.name for c in blind)},
            )
        else:
            self.remove_discharge_block("nom_telemetry")

    def _refresh_operation_blockers(self) -> None:
        """Refresh all runtime operation blockers for the current control cycle."""
        if (
            self.charge_delay_enabled
            and self._charge_delay_mgr.is_charge_delayed()
        ):
            self.set_charge_block(
                "charge_delay",
                "charge_delay",
                {"state": self._charge_delay_status.get("state")},
            )
        else:
            self.remove_charge_block("charge_delay")

        if self.charge_delay_enabled:
            self._charge_delay_mgr.refresh_setpoint_blocks()

        self._refresh_time_slot_blocks()
        self._apply_price_discharge_block()
        # Smart pre-discharge is evaluated only in dynamic-pricing mode and
        # registers its negative-window/floor guards centrally before PD runs.
        pricing_mgr = getattr(self, "_pricing_mgr", None)
        if pricing_mgr is not None:
            pricing_mgr.refresh_curtailment_runtime()
        self._refresh_ev_blocks()
        self._refresh_managed_ev_blocks()
        # Price-aware surplus absorption guards on both the curtailment runtime
        # status and the ev_pause blocker, so it runs after both are current.
        # Reading a stale registry released the hold for a whole cycle whenever
        # EV pause lifted.
        self._refresh_surplus_price_hold_block()
        self._refresh_dynamic_power_control_block()
        ChargeDischargeController._refresh_nom_telemetry_block(self)
        self._refresh_user_battery_blocks()
        self._refresh_normal_balance_blocks()
        self._refresh_battery_charge_limit_blocks()
        self._refresh_battery_discharge_limit_blocks()
        self._refresh_price_reserve_blocks()
        # Last: the deliberate-export setpoint guards on the blocker registry
        # every line above has just rebuilt, so it must read it complete.
        self._high_price_discharge_mgr.refresh_override()
        self._price_based_discharge_blocked = "price_discharge" in self._global_discharge_blockers

    def _refresh_surplus_price_hold_block(self) -> None:
        """Let PV surplus export while cheaper feed-in hours are still ahead.

        With the charge blocker set, no battery is available in the charge
        direction, so PD clamps to 0 W and the surplus flows to the grid.
        """
        manager = getattr(self, "_surplus_hold_mgr", None)
        if manager is None:
            return
        exports = getattr(self, "_dp_plan_exports", None)
        if exports is not None and (manager.feature_enabled() or _plan_owns_delay(self)):
            # The 2.0.0 optimizer chose the exports (step 6), through the same
            # blocker and the module's own guards (not its selected-slot and
            # at-floor ones: the plan weighed both). Decided once per slot:
            # only while the battery is on the plan's own track (whole-percent
            # reading within 2 points of the projection, which it truncates);
            # behind it, or without a projection, the surplus is stored.
            now = _pricing_clock_now(self)
            slot = next((s for s in exports if s.start <= now < s.end), None)
            export = False
            if slot is not None and manager._release_guard(for_plan=True) is None:
                decided = getattr(self, "_dp_export_decision", None)
                if decided is None or decided[0] != slot.start:
                    decided = (slot.start, ChargeDischargeController._on_plan_track(self))
                    self._dp_export_decision = decided
                export = decided[1]
            if export:
                self.set_charge_block(
                    "surplus_price_hold", "surplus_price_hold", {"origin": "plan"}
                )
            else:
                self.remove_charge_block("surplus_price_hold")
            return
        if manager.is_hold_active():
            status = manager.get_status()
            self.set_charge_block(
                "surplus_price_hold",
                "surplus_price_hold",
                {
                    "state": status.get("state"),
                    "reason": status.get("reason"),
                    "next_release_at": status.get("next_release_at"),
                },
            )
        else:
            self.remove_charge_block("surplus_price_hold")

    def _on_plan_track(self) -> bool:
        """Whether the fleet SOC reading is within 2 points of the plan's projection."""
        pricing = getattr(self, "_pricing_mgr", None)
        projected = getattr(pricing, "projected_soc_now", None)
        projected = projected() if callable(projected) else None
        coords = [
            c for c in self.coordinators
            if c.data
            and not getattr(c, "battery_manual_mode_enabled", False)
            and ChargeDischargeController._counts_towards_fleet_energy(c)
        ]
        if projected is None or not coords:
            return False
        current = sum(float(c.data.get("battery_soc", 0) or 0) for c in coords) / len(coords)
        return current >= projected - 2.0

    def _is_operation_allowed(self, is_charging: bool) -> bool:
        """Return True if the refreshed blocker registry allows this operation."""
        return not (self.is_charge_blocked() if is_charging else self.is_discharge_blocked())

    def _operation_blockers_for_log(self, is_charging: bool) -> str:
        """Return the actual global blocker keys for an operation log."""
        blockers = self.get_charge_blockers() if is_charging else self.get_discharge_blockers()
        return ", ".join(blockers) or "unknown"

    def _pd_demand_blocked(self, error: float, commanded_power: float) -> bool:
        """Return True when the loop cannot act on what the grid error demands.

        The cycle's own restriction check keys on the *commanded* power, which is
        already 0 once a previous cycle was blocked: a blocked charge demand then
        reads as "not charging", the discharge direction is checked instead, and
        the loop counts as active while it cannot act at all. The demand direction
        comes from the error sign (error < 0 = export = charge demand) and does
        not decay, so it is what the quality metric must key on.

        A closed gate alone is not enough, though. While discharging into house
        load with charging blocked, an export error is answered by discharging
        *less* — the loop has headroom in the direction it is already running, and
        its tracking there is a fair tuning verdict. Only when the command carries
        no such headroom (0 W, or already running into the blocked direction) is
        the loop truly muzzled.
        """
        if abs(error) <= self.deadband:
            return False
        demand_is_charging = error < 0
        # Effective = global blockers OR every PD-owned battery blocked, so a
        # per-battery block (charge hysteresis, limits) on all of them counts.
        blocked = (
            self.is_charge_effectively_blocked()
            if demand_is_charging
            else self.is_discharge_effectively_blocked()
        )
        if not blocked:
            return False
        demand_sign = 1 if demand_is_charging else -1
        # Opposite-signed command = room to move toward the demand without
        # entering the blocked direction.
        return commanded_power * demand_sign >= 0

    def _get_active_slot(self, coordinator=None, direction: str = "any") -> dict | None:
        """Return the active slot for a battery/direction, or None.

        Args:
            coordinator: per-battery filter. If None, ignore battery_scope.
            direction: "charge", "discharge", or "any". When "charge"/"discharge",
                only slots with `allow_<direction>=True` are considered.
        """
        from datetime import datetime

        slots = self.config_entry.data.get("no_discharge_time_slots", [])
        if not slots:
            return None

        now = local_now()
        current_time = now.time()
        current_day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][now.weekday()]

        for slot in slots:
            if not slot.get("enabled", True):
                continue
            if coordinator is not None and not self._slot_applies_to_battery(slot, coordinator):
                continue
            if direction == "charge" and not slot.get("allow_charge", False):
                continue
            if direction == "discharge" and not slot.get("allow_discharge", False):
                continue
            if current_day not in slot.get("days", []):
                continue
            if self._slot_time_matches(slot, current_time):
                return slot
        return None

    def _is_grid_at_min_soc_discharge_window(self) -> bool:
        """Return whether unmet demand belongs to a manual discharge window.

        A disabled or charge-only timeslot must not restrict the Grid at Min SOC
        accumulator. Only an enabled slot that explicitly allows discharge
        changes the default full-day scope.
        """
        slots = self.config_entry.data.get("no_discharge_time_slots", [])
        enabled_discharge_slots = [
            slot
            for slot in slots
            if slot.get("enabled", True) and slot.get("allow_discharge", False)
        ]
        if not enabled_discharge_slots:
            return True
        return any(
            self._get_active_slot(coordinator, "discharge") is not None
            for coordinator in self.coordinators
        )

    def _get_available_batteries(
        self,
        is_charging: bool,
        include_operation_blocks: bool = True,
        *,
        protection_discharge: bool = False,
        ignore_predictive_target: bool = False,
    ) -> list:
        """Get list of available batteries for the current operation.
        
        For charging with hysteresis:
          1. Battery charges normally until reaching max_soc
          2. Once max_soc is reached, hysteresis activates
          3. Battery won't charge again until SOC drops below (max_soc - hysteresis_percent)
          4. When SOC drops below threshold, hysteresis deactivates and charging resumes
        
        For discharging: only checks min_soc
        """
        available_batteries = []
        former = ChargeDischargeController._offgrid_former(self)
        for coordinator in self.coordinators:
            if coordinator.data is None or coordinator is former:
                continue

            # Individual manual mode is an ownership boundary, not an
            # operation blocker. Exclude it before availability and blocker
            # evaluation so planning cannot select or classify it as automatic.
            if getattr(coordinator, CONF_BATTERY_MANUAL_MODE_ENABLED, False):
                _LOGGER.debug(
                    "%s: Skipping - individual manual mode owns this battery",
                    coordinator.name,
                )
                continue

            # Skip batteries that are unreachable
            if not coordinator.is_available:
                _LOGGER.debug("%s: Skipping - battery unreachable (failures: %d)",
                             coordinator.name, coordinator._consecutive_failures)
                continue

            # Skip batteries excluded due to non-responsive behavior
            if self._non_responsive.is_excluded(coordinator):
                _LOGGER.debug("%s: Skipping - excluded due to non-responsive behavior", coordinator.name)
                continue

            # Skip batteries with backup function active (they manage themselves autonomously)
            if self._is_backup_function_active(coordinator):
                _LOGGER.debug("%s: Skipping - backup function is active", coordinator.name)
                continue

            # Skip batteries that take no power command at all. Unlike every
            # other reason in this loop this one is permanent and comes from the
            # device, not from a user choice or a transient fault, so it is
            # checked before the blockers that assume a commandable battery.
            if is_observed(coordinator):
                _LOGGER.debug(
                    "%s: Skipping - this battery accepts no power command",
                    coordinator.name,
                )
                continue

            # Skip batteries the user excluded from integration control: RS485 control
            # disabled means the battery is driven by the official app / its own logic.
            if coordinator.rs485_user_disabled:
                _LOGGER.debug("%s: Skipping - RS485 control disabled by user", coordinator.name)
                continue

            if self._is_manual_slot_owned(coordinator):
                _LOGGER.debug("%s: Skipping - manual time slot owns this battery", coordinator.name)
                continue

            if include_operation_blocks and is_charging:
                charge_blockers = self.get_charge_blockers(coordinator)
                if charge_blockers:
                    _LOGGER.debug(
                        "%s: Skipping charge - blocked by %s",
                        coordinator.name,
                        ", ".join(charge_blockers.keys()),
                    )
                    continue

            if include_operation_blocks and not is_charging:
                discharge_blocked = (
                    # Slot protection is the grid import cap: it overrides
                    # policy too (#506), never physics or the user.
                    self.is_discharge_blocked(coordinator, ignore_policy=True)
                    if protection_discharge
                    else self.is_discharge_blocked(coordinator)
                )
                if discharge_blocked:
                    _LOGGER.debug(
                        "%s: Skipping discharge - blocked by %s",
                        coordinator.name,
                        ", ".join(self.get_discharge_blockers(coordinator).keys()),
                    )
                    continue

            current_soc = coordinator.data.get("battery_soc", 0)
            
            if is_charging:
                # Check if weekly full charge is active AND 100% is actually unlocked
                # (not for a battery this week's run skips)
                weekly_100_unlocked = (
                    self._weekly_full_charge_unlocked()
                    and not self._weekly_skips(coordinator)
                )

                # Determine effective max SOC (respects slot/predictive overrides)
                effective_max_soc, max_soc_source = self._effective_charge_max_soc(
                    coordinator,
                    weekly_100_unlocked,
                    ignore_predictive_target=ignore_predictive_target,
                )

                should_charge_to_bms = getattr(self, "_should_charge_to_bms_cutoff", None)
                charge_to_bms_cutoff = bool(
                    should_charge_to_bms is not None
                    and should_charge_to_bms(coordinator, effective_max_soc)
                )
                # Judged on the least full pack for a coupled-pack battery, so a
                # finished first pack cannot end the charge (issue #350).
                # Identical to current_soc without pack telemetry.
                ceiling_soc = soc_vs_ceiling(coordinator, current_soc)

                # Update hysteresis state if enabled
                if coordinator.enable_charge_hysteresis:
                    if weekly_100_unlocked:
                        # Force-disable hysteresis during weekly full charge.
                        if coordinator._hysteresis_active:
                            _LOGGER.debug(
                                "%s: Overriding hysteresis for weekly full charge",
                                coordinator.name,
                            )
                        coordinator._hysteresis_active = False
                        coordinator._hysteresis_base_soc = None
                    elif self._normal_balance_recal_override.get(coordinator):
                        # SOC recalibration: bypass top-voltage hysteresis so the
                        # charge continues to the BMS cutoff.
                        if coordinator._hysteresis_active:
                            _LOGGER.debug(
                                "%s: Overriding hysteresis for SOC recalibration",
                                coordinator.name,
                            )
                        coordinator._hysteresis_active = False
                        coordinator._hysteresis_base_soc = None
                    elif charge_to_bms_cutoff:
                        # Venus A/D may report 100% as soon as the first coupled
                        # pack is full. Do not let that or the 3.60 V top-cell
                        # reading block the remaining packs before BMS cutoff.
                        if coordinator._hysteresis_active:
                            _LOGGER.debug(
                                "%s: Continuing tapered charge until Venus A/D BMS cutoff",
                                coordinator.name,
                            )
                        coordinator._hysteresis_active = False
                        coordinator._hysteresis_base_soc = None
                    else:
                        # Normal hysteresis logic
                        _taper_at_top = _top_cell_stops_charge(
                            coordinator, effective_max_soc
                        )
                        # Clear a stale latch so charge resumes toward the
                        # raised target; a genuine top re-arms below.
                        if _charge_hysteresis_latch_is_stale(coordinator):
                            coordinator._hysteresis_active = False
                            coordinator._hysteresis_base_soc = None

                        if ceiling_soc >= coordinator.max_soc or _taper_at_top:
                            coordinator._hysteresis_active = True
                            # Capture the actual SOC that triggered hysteresis (may be 100% after full charge)
                            if coordinator._hysteresis_base_soc is None:
                                coordinator._hysteresis_base_soc = current_soc
                                coordinator._hysteresis_latch_max_soc = coordinator.max_soc

                        # Use actual peak SOC as threshold base (handles post-full-charge case)
                        hysteresis_base = coordinator._hysteresis_base_soc if coordinator._hysteresis_base_soc else coordinator.max_soc
                        charge_threshold = hysteresis_base - coordinator.charge_hysteresis_percent
                        if current_soc < charge_threshold:
                            coordinator._hysteresis_active = False
                            coordinator._hysteresis_base_soc = None

                        if coordinator._hysteresis_active:
                            _LOGGER.debug("%s: Skipping charge - Hysteresis active (SOC %.1f%%, threshold: %.1f%%, base: %.1f%%)",
                                         coordinator.name, current_soc, charge_threshold, hysteresis_base)
                            continue

                if max_soc_source == "weekly_full_charge":
                    _LOGGER.debug("%s: Weekly Full Charge active - effective_max_soc=100%% (configured: %d%%)",
                                 coordinator.name, coordinator.max_soc)
                elif max_soc_source == "predictive_target":
                    # Predictive grid charging: per-battery target so each battery
                    # charges only the portion solar cannot cover for its individual gap
                    per_battery_target = self._predictive_charge_target_soc.get(coordinator)
                    _LOGGER.debug(
                        "%s: Predictive grid charging - effective_max_soc=%.1f%% "
                        "(target=%.1f%%, configured=%d%%)",
                        coordinator.name, effective_max_soc,
                        per_battery_target, coordinator.max_soc,
                    )

                # BMS cutoff detection: counter is maintained by tick_bms_cutoff() which
                # runs unconditionally at the top of handle_registers() each cycle.
                # is_battery_full() is shared with handle_registers() and prepares
                # provisional Venus A/D retries before reporting a battery full.
                # A retry keeps the one-shot 200 W command eligible until the
                # second cutoff; the normal SOC-recalibration path does the same.
                normal_recal_active = self._normal_balance_recal_override.get(
                    coordinator, False
                )
                if (
                    self._weekly_charge_mgr.is_battery_full(coordinator)
                    and not normal_recal_active
                    and not charge_to_bms_cutoff
                ):
                    if coordinator.enable_charge_hysteresis and not coordinator._hysteresis_active:
                        coordinator._hysteresis_active = True
                        if coordinator._hysteresis_base_soc is None:
                            coordinator._hysteresis_base_soc = current_soc
                            coordinator._hysteresis_latch_max_soc = coordinator.max_soc
                        _LOGGER.debug(
                            "%s: BMS cutoff at %d%% — activating hysteresis",
                            coordinator.name, current_soc,
                        )
                    else:
                        _LOGGER.debug(
                            "%s: BMS cutoff at %d%% — skipping charge allocation",
                            coordinator.name, current_soc,
                        )
                    continue

                # Only charge if below effective max SOC
                if ceiling_soc < effective_max_soc or charge_to_bms_cutoff:
                    available_batteries.append(coordinator)
            else:  # discharging
                # MIN-SOC RE-ENTRY HYSTERESIS: after emptying to min_soc the
                # resting SOC rebounds 1-2% (cell relaxation) and would re-admit
                # the battery for a sliver of discharge — relay ping-pong and
                # micro-cycles at the worst SOC region. Latch the exclusion at
                # min_soc; release only after a real recovery margin.
                # A battery that stopped delivering above min_soc (see
                # _check_non_delivery) is held out the same way, from the SOC
                # it stopped at.
                refused_soc = getattr(coordinator, "_discharge_refused_soc", None)
                if (
                    refused_soc is not None
                    and current_soc >= refused_soc + DISCHARGE_MIN_SOC_REENTRY_MARGIN
                ):
                    coordinator._discharge_refused_soc = refused_soc = None
                min_soc_floor = effective_min_soc(coordinator)
                if current_soc <= min_soc_floor:
                    coordinator._discharge_min_soc_latched = True
                elif current_soc >= min_soc_floor + DISCHARGE_MIN_SOC_REENTRY_MARGIN:
                    coordinator._discharge_min_soc_latched = False
                if _floor_passthrough_w(self, coordinator):
                    # Its panels, capped in _battery_power_limit (#848).
                    available_batteries.append(coordinator)
                elif current_soc > min_soc_floor:
                    if getattr(coordinator, "_discharge_min_soc_latched", False):
                        _LOGGER.debug(
                            "%s: Skipping discharge - min-SOC re-entry hysteresis "
                            "(SOC %.1f%%, releases at %.1f%%)",
                            coordinator.name, current_soc,
                            min_soc_floor + DISCHARGE_MIN_SOC_REENTRY_MARGIN,
                        )
                    elif refused_soc is not None:
                        _LOGGER.debug(
                            "%s: Skipping discharge - stopped delivering at SOC "
                            "%.1f%% (releases at %.1f%%)",
                            coordinator.name, refused_soc,
                            refused_soc + DISCHARGE_MIN_SOC_REENTRY_MARGIN,
                        )
                    else:
                        available_batteries.append(coordinator)
        
        return available_batteries

    # -------------------------------------------------------------------------
    # Non-responsive battery detection helpers
    # -------------------------------------------------------------------------

    def _is_backup_function_active(self, coordinator) -> bool:
        """Return True while the battery must stay out of automatic control
        because a grid outage has it feeding its backup output.

        The outage is the driver's explicit signal (``on_backup_power``), which
        only Huawei reports. The battery stays excluded for 5 minutes after the
        outage ends, to avoid sending write commands right after the grid
        comes back.
        """
        if coordinator.data is None:
            return False

        now = dt_util.utcnow()

        if not coordinator.driver.on_backup_power(coordinator.data):
            cooldown_until = self._backup_cooldown_until.get(coordinator)
            if cooldown_until and now < cooldown_until:
                remaining = int((cooldown_until - now).total_seconds() / 60)
                _LOGGER.debug(
                    "%s: Backup cooldown active — %d min remaining before re-entering PD control",
                    coordinator.name, remaining
                )
                return True
            # Cooldown expired (or was never set) — allow PD control
            self._backup_cooldown_until.pop(coordinator, None)
            return False

        # Grid outage: refresh the cooldown window so it starts counting from
        # the last reading that reported it.
        _LOGGER.debug(
            "%s: Grid outage — feeding the backup output, excluding from PD control",
            coordinator.name,
        )
        self._backup_cooldown_until[coordinator] = now + timedelta(minutes=5)
        return True

    @property
    def non_responsive_battery_names(self) -> list[str]:
        """Return names of batteries excluded or currently unreachable."""
        names: list[str] = []
        for name in self._non_responsive.excluded_names():
            if name not in names:
                names.append(name)

        for coordinator in self.coordinators:
            if (
                not coordinator.is_available
                and not getattr(coordinator, "_is_shutting_down", False)
                and getattr(coordinator, "_consecutive_failures", 0) > 0
                and coordinator.name not in names
            ):
                names.append(coordinator.name)

        return names

    # -------------------------------------------------------------------------


    def _apply_meter_transform(self, state) -> float | None:
        """Read and transform a grid meter state.

        Handles:
        - Auto kW detection: if unit_of_measurement is 'kW', multiplies by 1000.
        - Inverted sign: applies the setting belonging to the active meter.

        Returns the value in Watts with correct sign convention, or None on error.
        """
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            return None
        unit = state.attributes.get("unit_of_measurement", "W")
        if unit == "kW":
            value *= 1000.0
        offgrid_active = bool(
            getattr(self, "offgrid_mode_enabled", False)
            and getattr(self, "offgrid_power_sensor", None)
        )
        meter_inverted = (
            getattr(self, "offgrid_meter_inverted", False)
            if offgrid_active
            else getattr(self, "meter_inverted", False)
        )
        if meter_inverted:
            value = -value
        return value

    def _log_consumption_sensor_issue(self, state) -> None:
        """Log a grid-meter problem once until the sensor becomes valid again."""
        sensor_state = None if state is None else state.state
        if getattr(self, "_consumption_sensor_issue", None) == self.consumption_sensor:
            return
        self._consumption_sensor_issue = self.consumption_sensor

        if state is None:
            _LOGGER.warning("Consumption sensor %s not found", self.consumption_sensor)
        elif sensor_state in ("unknown", "unavailable"):
            _LOGGER.debug(
                "Consumption sensor %s is %s; pausing automatic control",
                self.consumption_sensor,
                sensor_state,
            )
        else:
            _LOGGER.warning(
                "Could not parse consumption sensor %s state: %s",
                self.consumption_sensor,
                sensor_state,
            )

    def _balance_monitor_overrides_delay(self) -> bool:
        """Return True when the weekly full charge should bypass the solar charge delay today."""
        return self._weekly_full_charge_skip_delay and self._weekly_charge_mgr.is_active()

    # -------------------------------------------------------------------------
    # Setpoint offset management
    #
    # Reference = 0 W (zero grid flow). Two layers:
    #
    #   1. Additive offsets (_setpoint_offsets):
    #      Summed to form the default target.
    #      Use for preferences that compose with each other.
    #      Examples:
    #        "user_target" = -50 W  (slight export preference from config)
    #        "hourly_balance" = +200 W  (shift to compensate hourly deficit)
    #
    #   2. Absolute overrides (_setpoint_overrides):
    #      Each has a priority (int). When any override is active, the one
    #      with the highest priority wins and REPLACES the additive sum.
    #      Use for modes that need full control of the target.
    #      Examples:
    #        "capacity_protection" (pri=10) → 2000 W  (peak shaving limit)
    #        "hourly_balance"      (pri=5)  → -1500 W (compensate surplus)
    #
    # Resolution:
    #   active_target = highest-priority override  (if any override exists)
    #                 | sum(additive offsets)       (otherwise)
    # -------------------------------------------------------------------------

    def compute_active_target(self) -> float:
        """Compute the effective PD target from offsets and overrides."""
        if self._setpoint_overrides:
            # Highest priority override wins
            source, (_, value) = max(self._setpoint_overrides.items(), key=lambda x: x[1][0])
            return value
        return sum(self._setpoint_offsets.values())

    def compute_active_target_excluding(self, excluded_source: str) -> float:
        """Compute the active target while ignoring one override source."""
        overrides = {
            source: override
            for source, override in self._setpoint_overrides.items()
            if source != excluded_source
        }
        if overrides:
            source, (_, value) = max(overrides.items(), key=lambda x: x[1][0])
            return value
        return sum(self._setpoint_offsets.values())

    def set_setpoint_offset(self, source: str, offset_w: float) -> None:
        """Register or update an additive offset (summed with others)."""
        old = self._setpoint_offsets.get(source)
        self._setpoint_offsets[source] = offset_w
        if old != offset_w:
            _LOGGER.debug("Setpoint offset '%s': %s → %.0fW",
                          source, f"{old:.0f}W" if old is not None else "None", offset_w)

    def remove_setpoint_offset(self, source: str) -> None:
        """Remove an additive offset. No-op if not present."""
        removed = self._setpoint_offsets.pop(source, None)
        if removed is not None:
            _LOGGER.debug("Setpoint offset '%s' removed (was %.0fW)", source, removed)

    def set_setpoint_override(self, source: str, value_w: float, priority: int = 0) -> None:
        """Register an absolute override. Highest priority wins over all offsets."""
        old = self._setpoint_overrides.get(source)
        self._setpoint_overrides[source] = (priority, value_w)
        old_str = f"{old[1]:.0f}W (pri={old[0]})" if old else "None"
        _LOGGER.debug("Setpoint override '%s': %s → %.0fW (pri=%d)",
                      source, old_str, value_w, priority)

    def remove_setpoint_override(self, source: str) -> None:
        """Remove an absolute override. No-op if not present."""
        removed = self._setpoint_overrides.pop(source, None)
        if removed is not None:
            _LOGGER.debug("Setpoint override '%s' removed (was %.0fW, pri=%d)",
                          source, removed[1], removed[0])

    def get_setpoint_offset(self, source: str) -> float:
        """Return the current additive offset for *source*, or 0.0 if not set."""
        return self._setpoint_offsets.get(source, 0.0)

    def clear_all_setpoint_offsets(self) -> None:
        """Remove all additive offsets and overrides."""
        if self._setpoint_offsets:
            _LOGGER.debug("Clearing all setpoint offsets: %s", dict(self._setpoint_offsets))
            self._setpoint_offsets.clear()
        if self._setpoint_overrides:
            _LOGGER.debug("Clearing all setpoint overrides: %s",
                          {k: v[1] for k, v in self._setpoint_overrides.items()})
            self._setpoint_overrides.clear()

    def _capacity_protection_coordinators(self) -> list:
        """Batteries whose SOC may drive the peak-shaving decision.

        A battery the control loop cannot move - unavailable or cooling down
        in ``_non_responsive`` - keeps its last SOC in ``data`` while
        delivering nothing. Averaging that stale value in held the fleet
        average above the threshold while the remaining battery drained past
        it (#803), so only batteries that can actually discharge count here,
        mirroring the pool the control path selects. A battery that takes no
        power command at all is out for the same reason: peak shaving cannot
        call on its charge.
        """
        is_excluded = getattr(
            getattr(self, "_non_responsive", None), "is_excluded", None
        )
        eligible = []
        for coordinator in self.coordinators:
            if not coordinator.data:
                continue
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            if not ChargeDischargeController._counts_towards_fleet_energy(coordinator):
                continue
            if not getattr(coordinator, "is_available", True):
                continue
            if callable(is_excluded) and is_excluded(coordinator):
                continue
            eligible.append(coordinator)
        return eligible

    def _grid_import_window_setting(self, data) -> bool:
        """The window switch's stored value, or the country default (#506)."""
        from .tracking.consumption_tracker import grid_import_window_default

        if CONF_GRID_IMPORT_WINDOW_15MIN in data:
            return bool(data[CONF_GRID_IMPORT_WINDOW_15MIN])
        config = getattr(getattr(self, "hass", None), "config", None)
        return grid_import_window_default(getattr(config, "country", None))

    def _grid_import_cap_w(self) -> float:
        """Grid import ceiling for real-time discharge decisions (#506).

        The configured ``max_contracted_power``; with the 15-min window on and
        the quarter trusted, the import the rest of the quarter may still draw
        (it can be 0 or well above the configured value). Whether the cap is on
        at all is the configured value > 0, never this one. Planners read
        ``max_contracted_power`` directly; grid charging uses
        ``_grid_charge_cap_w``.
        """
        cap = float(getattr(self, "max_contracted_power", 0) or 0)
        tracker = getattr(self, "_consumption_tracker", None)
        if (
            cap <= 0
            or not getattr(self, "grid_import_window_enabled", False)
            or not getattr(tracker, "window_valid", False)
        ):
            return cap
        from .tracking.consumption_tracker import grid_window_cap_w

        return grid_window_cap_w(
            cap, tracker.window_quarter, tracker.window_sample_at, tracker.window_import_kwh
        )

    def _grid_charge_cap_w(self) -> float:
        """Grid import ceiling for grid charging: never above the configured
        value, whatever budget the quarter has left (planners expect it)."""
        return min(
            ChargeDischargeController._grid_import_cap_w(self),
            float(getattr(self, "max_contracted_power", 0) or 0),
        )

    def _apply_capacity_protection(
        self, sensor_actual: float, active_target: float
    ) -> tuple[float, float]:
        """Apply the grid import cap and the SOC reserve (#506).

        The cap is a ceiling, never a target: the physical grid target is
        ``min(normal target + hidden excluded load, cap)``. Above the SOC
        threshold (or with the reserve off) only the excess above the cap is
        handed back to the controller, so a battery covering the whole house
        keeps doing so. Below the threshold the reserve holds the battery and
        covers only the load above the cap.
        """
        cap = ChargeDischargeController._grid_import_cap_w(self)
        configured = float(getattr(self, "max_contracted_power", 0) or 0)
        status = self._capacity_protection_status
        reserve_holding = False
        avg_soc = None
        if self.capacity_protection_enabled:
            # Stale SOC from a battery that cannot answer stays in ``data`` and
            # used to be averaged in here (#803): the fleet average sat above
            # the threshold while the remaining battery drained past it.
            coordinators_with_data = self._capacity_protection_coordinators()
            if coordinators_with_data:
                avg_soc = (
                    sum(c.data.get("battery_soc", 0) for c in coordinators_with_data)
                    / len(coordinators_with_data)
                )
            else:
                # No battery can respond: assume full so the reserve stays idle
                # rather than acting on SOC it cannot influence.
                avg_soc = 100
            reserve_holding = self._is_capacity_protection_soc_limited()
        # Decide on the target without this feature's own override, or a
        # previous cycle's hold would read as the normal target.
        active_target = self.compute_active_target_excluding("capacity_protection")
        original_target = active_target
        # Reconstruct from AC telemetry co-incident with the grid meter.  A
        # command can lag by several seconds (and predictive historically uses
        # the inverse sign), so ``previous_power`` is a last-resort fallback,
        # never the preferred source for a peak-safety decision.
        measured_power = None
        measured_reader = getattr(self, "_measured_battery_power", None)
        if callable(measured_reader):
            measured_power = measured_reader()
        battery_power = (
            measured_power if measured_power is not None else self.previous_power
        )
        # Physical house load: excluded devices are on the meter too, and so is
        # the charge of the batteries this controller does not command.
        hidden = max(0.0, self._excluded_included_adjustment) + max(
            0.0, getattr(self, "_uncommanded_charge_w", 0.0)
        )
        estimated_house_load = sensor_actual + hidden - battery_power
        over_cap = configured > 0 and estimated_house_load > cap
        # Charge ordered but not read yet: a Venus v3 is read every 4-5 s, and for
        # that long a start on the meter looks like house load (#1157).
        unread_charge = (
            max(0.0, self.previous_power - battery_power)
            if self.previous_power > 0 else 0.0
        )
        # A battery that may not discharge only because of policy (price, time
        # slot, EV) is held back too, once the batteries that are free cannot
        # keep the real meter under the cap on their own (#506).
        policy_held = configured > 0 and ChargeDischargeController._discharge_held_by_policy(
            self, estimated_house_load - cap
        )
        held = reserve_holding or policy_held
        status["excluded_peak_excess"] = 0
        action = "idle" if self.capacity_protection_enabled else "disabled"
        active = False

        shaving = held and over_cap
        if held and not over_cap and getattr(self, "_cap_shave_engaged", False):
            # Exit hysteresis: keep the shave until the house is clearly under
            # the cap for two fresh samples, so a load hovering at the cap does
            # not flip between shaving and a forced idle.
            release = cap - max(200.0, 2.0 * float(getattr(self, "deadband", 0) or 0))
            if estimated_house_load > release:
                self._cap_release_samples = 0
                shaving = True
            elif getattr(self, "_control_sample_is_new", True):
                self._cap_release_samples = getattr(self, "_cap_release_samples", 0) + 1
                shaving = self._cap_release_samples < 2
            else:
                shaving = True
        if not shaving:
            self._cap_release_samples = 0
        self._cap_shave_engaged = shaving
        self._cap_overrides_policy = shaving and policy_held
        # Read by the control cycle's discharge clamp (#1030).
        self._reserve_blocks_discharge = reserve_holding and not shaving

        if shaving:
            # The reserve or a policy block holds the battery: cover only the
            # load above the cap, against the real meter (excluded devices
            # included).
            sensor_actual += hidden
            # Inside the release band hold the meter instead: the cap as a
            # target would make the battery charge from the grid up to it.
            value = cap if over_cap else min(cap, sensor_actual)
            self.set_setpoint_override("capacity_protection", value, priority=10)
            active_target = self.compute_active_target()
            _LOGGER.info(
                "Grid import cap ACTIVE (%s): house_load=%.0fW, cap=%.0fW -> target=%.0fW",
                "policy block overridden" if policy_held else "reserve",
                estimated_house_load, cap, active_target,
            )
            action, active = "shaving", True
        elif reserve_holding and estimated_house_load - unread_charge > active_target:
            # Below the cap but above the normal target: hold the current grid
            # level and stop any existing battery command immediately.
            sensor_actual += hidden
            self.set_setpoint_override("capacity_protection", sensor_actual, priority=10)
            active_target = self.compute_active_target()
            # The target now equals the meter, so the deadband would keep a
            # battery that is still discharging: stop again while one we can
            # write to is, not only while our last command was a move (#1030).
            if self.previous_power != 0 or any(
                (ChargeDischargeController._coordinator_delivered_power(c) or 0)
                <= -IDLE_RUNAWAY_POWER_W
                and c.is_available
                and not c.rs485_user_disabled
                and not ChargeDischargeController._is_battery_manual_owned(c)
                and not self._is_manual_slot_owned(c)
                and not self._is_backup_function_active(c)
                for c in self.coordinators
            ):
                self._capacity_protection_force_idle = True
            _LOGGER.info(
                "Capacity Protection ACTIVE: SOC=%.1f%%, threshold=%d%%, house_load=%.0fW <= cap=%.0fW -> idle (target=%.0fW)",
                avg_soc, self.capacity_protection_soc_threshold,
                estimated_house_load, cap, active_target,
            )
            action, active = "conserving", True
        else:
            self.remove_setpoint_override("capacity_protection")
            active_target = self.compute_active_target()
            # Normal control keeps its target; hand back only the share of the
            # physical target (target + hidden excluded load) above the cap.
            # With the target at zero and nothing hidden this is nothing: the
            # battery keeps covering the whole house. Also while it charges, up
            # to the configured cap: aiming past it left the contracted-power
            # clamp to regulate alone, and it swings (#1157).
            charge_cap = min(cap, configured)
            limit = charge_cap if estimated_house_load <= charge_cap else cap
            excess = max(0.0, active_target + hidden - limit) if configured > 0 else 0.0
            sensor_actual += excess
            if reserve_holding:
                # Solar surplus: normal charging, SOC still below the threshold.
                action, active = "charging", True
            elif over_cap:
                if excess > 0:
                    status["excluded_peak_excess"] = round(excess)
                    _LOGGER.info(
                        "Grid import cap ACTIVE: target=%.0fW, excluded=%.0fW, excess=%.0fW, cap=%.0fW",
                        active_target, hidden, excess, cap,
                    )
                    action, active = "shaving", True

        # Observability (#506): what the battery must deliver to keep the meter
        # under the cap, what it delivers, and one warning per episode the
        # meter stays above it. Best effort: a peak bigger than the battery,
        # or a battery a physical limit or the user holds back, goes through.
        requested = max(0.0, estimated_house_load - cap) if configured > 0 else 0.0
        delivered = max(0.0, -battery_power)
        shortfall = requested - delivered  # physical import above the cap
        tracker = getattr(self, "_consumption_tracker", None)
        window = (
            configured > 0
            and getattr(self, "grid_import_window_enabled", False)
            and getattr(tracker, "window_valid", False)
        )
        # Without batteries nothing here could have covered it: the car's own
        # limit is what keeps the import down, so there is nothing to warn of.
        warn = not _no_batteries(self)
        if window:
            # The bill is the quarter's mean: one warning per quarter whose
            # budget is spent, not per instant above a moving cap.
            if (
                warn
                and tracker.window_import_kwh * 3.6e6 > configured * 900.0
                and getattr(self, "_cap_warned_quarter", None) != tracker.window_quarter
            ):
                self._cap_warned_quarter = tracker.window_quarter
                _LOGGER.warning(
                    "Grid import cap: the 15-min budget of %.0fW is spent "
                    "(%.3f kWh imported this quarter)",
                    configured, tracker.window_import_kwh,
                )
        elif shortfall > max(100.0, float(getattr(self, "deadband", 0) or 0)):
            since = getattr(self, "_cap_shortfall_since", None)
            now = time.monotonic()
            if since is None:
                self._cap_shortfall_since = now
            elif warn and now - since >= 30 and not getattr(self, "_cap_shortfall_warned", False):
                self._cap_shortfall_warned = True
                _LOGGER.warning(
                    "Grid import cap: could not keep the grid import under %.0fW "
                    "(the battery had to deliver %.0fW, it delivered %.0fW)",
                    cap, requested, delivered,
                )
        elif shortfall <= 0:
            self._cap_shortfall_since = None
            self._cap_shortfall_warned = False

        self._capacity_protection_active = active
        status.update({
            "grid_import_cap_active": action == "shaving",
            "cap_requested_w": round(requested),
            "cap_delivered_w": round(delivered),
            "window_valid": bool(window),
            "window_import_kwh": round(tracker.window_import_kwh, 3) if window else None,
            "window_cap_w": round(cap) if window else None,
            "active": active,
            "avg_soc": round(avg_soc, 1) if avg_soc is not None else None,
            "estimated_house_load": round(estimated_house_load) if active else None,
            "action": action,
            "original_target": original_target,
            "adjusted_target": active_target,
            "soc_threshold": self.capacity_protection_soc_threshold,
        })
        return active_target, sensor_actual

    def _release_grid_import_cap(self) -> None:
        """Drop the cap's engagement on a cycle that never evaluates it.

        Manual mode, a charging predictive slot, a dead meter and the max-SOC
        measurement return before _apply_capacity_protection; without this the
        policy override (and its status) would stay latched. A single
        unreadable sample keeps it: releasing would stop a covering battery
        while the meter is blind.
        """
        self._cap_overrides_policy = False
        self._reserve_blocks_discharge = False
        self._cap_shave_engaged = False
        self._cap_release_samples = 0
        status = getattr(self, "_capacity_protection_status", None)
        if isinstance(status, dict):
            status.update(
                {"grid_import_cap_active": False, "cap_requested_w": 0, "cap_delivered_w": 0}
            )

    def _discharge_held_by_policy(self, excess_w: float) -> bool:
        """True when a battery blocked only by policy is needed for ``excess_w``.

        Needed means the batteries with no blocker at all cannot cover the
        load above the cap on their own. Once engaged it holds through the
        exit hysteresis, so a mixed fleet may share the excess instead of
        leaving it to the free battery until the house drops.
        """
        global_blockers = set(getattr(self, "_global_discharge_blockers", {}) or {})
        per_battery = getattr(self, "_battery_discharge_blockers", {}) or {}
        if not global_blockers and not per_battery:
            return False
        policy_only, free = False, []
        for coordinator in self._capacity_protection_coordinators():
            blockers = global_blockers | set(
                per_battery.get(coordinator, {}) if per_battery else {}
            )
            if not blockers:
                free.append(coordinator)
            elif blockers <= POLICY_DISCHARGE_BLOCKERS:
                policy_only = True
        if not policy_only:
            return False
        if getattr(self, "_cap_overrides_policy", False):
            return True
        free_w = self._effective_system_capacity(free, False) if free else 0.0
        return excess_w > free_w

    def _is_capacity_protection_soc_limited(self) -> bool:
        """Return True when peak shaving should be active based on current SOC."""
        if not self.capacity_protection_enabled:
            return False
        # Same pool as _apply_capacity_protection: a non-responsive battery's
        # last SOC must not keep this "still holding?" check False (#803).
        coordinators_with_data = self._capacity_protection_coordinators()
        if not coordinators_with_data:
            return False
        avg_soc = (
            sum(c.data.get("battery_soc", 0) for c in coordinators_with_data)
            / len(coordinators_with_data)
        )
        # A threshold no SOC can rise above is a "peaks only" switch (#843): it
        # holds a full battery too, instead of releasing it at equality (#913).
        avg_max_soc = (
            sum(float(c.max_soc) for c in coordinators_with_data)
            / len(coordinators_with_data)
        )
        threshold = self.capacity_protection_soc_threshold
        return avg_soc < threshold or threshold >= avg_max_soc

    def _planning_floor_soc(self, coordinator) -> float:
        """Lowest SOC that may cover normal load in an energy plan (#627).

        Below the peak-shaving threshold the battery only covers load above
        the limit, so the band between ``min_soc`` and the threshold is a
        peak reserve, not energy for normal consumption. A threshold at or
        above ``max_soc`` reserves the whole battery: that is a "peaks only"
        switch set for some hours (#843), not a reserve, so the plan keeps
        ``min_soc``.
        """
        floor = effective_min_soc(coordinator)
        if getattr(self, "capacity_protection_enabled", False):
            threshold = getattr(self, "capacity_protection_soc_threshold", None)
            if threshold is not None and float(threshold) < float(coordinator.max_soc):
                floor = max(floor, float(threshold))
        return floor

    def reset_pid_state(self):
        """Manually reset PID controller state. Useful when system is unstable."""
        _LOGGER.warning("PID: MANUAL RESET requested - clearing all PID state variables")
        _LOGGER.info("PID: Previous state - integral=%.1fW (%.1f%%), previous_error=%.1fW, sign_changes=%d",
                    self.error_integral, 
                    (abs(self.error_integral) / max(self.max_charge_capacity, self.max_discharge_capacity)) * 100,
                    self.previous_error, self.sign_changes)
        
        self.error_integral = 0.0
        self.previous_error = 0.0
        self.sign_changes = 0
        self.last_error_sign = 0
        self.last_output_sign = 0
        self.previous_power = 0
        self._grid_filter_ema = None
        self.first_execution = True  # Force re-initialization on next cycle
        
        _LOGGER.info("PID: State reset complete - system will re-initialize on next control cycle")

    async def _startup_dynamic_pricing_evaluation(self) -> None:
        """Delegates to PricingManager.startup_evaluation (scheduled from async_setup_entry)."""
        try:
            await self._pricing_mgr.startup_evaluation()
        finally:
            self._dp_startup_pending = False

    async def _should_activate_grid_charging(
        self,
        *,
        consumption_override_kwh: float | None = None,
        solar_forecast_override_kwh: float | None = None,
    ) -> dict:
        """
        Evaluate whether to activate grid charging using energy balance approach.

        Formula: charge if (usable_energy + solar_forecast) < consumption

        ``consumption_override_kwh`` and ``solar_forecast_override_kwh`` allow a
        caller to evaluate a shorter horizon, such as the energy still needed
        before midnight. The normal daily evaluation leaves both unset.

        Where:
        - usable_energy = stored_energy - cutoff_energy
        - stored_energy = (avg_soc / 100) × total_capacity
        - cutoff_energy = (min_soc / 100) × total_capacity
        The hardware discharge cutoff is used directly with no safety margin.

        Returns:
            dict with 12 fields:
                "should_charge": bool,
                "solar_forecast_kwh": float | None,
                "stored_energy_kwh": float,
                "usable_energy_kwh": float,
                "cutoff_energy_kwh": float,
                "effective_min_soc": float,
                "avg_soc": float,
                "avg_consumption_kwh": float,
                "total_available_kwh": float,
                "energy_deficit_kwh": float,
                "days_in_history": int,
                "reason": str
        """
        # Legacy entries can retain ``enabled=True`` alongside the runtime
        # override set by the former pause-only switch. Treat that state as
        # disabled here too: the UI and the pricing paths already do, and an
        # unset forecast sensor must never reach hass.states.get().
        if (
            not self.predictive_charging_enabled
            or self.predictive_charging_overridden
        ):
            return {
                "should_charge": False,
                "solar_forecast_kwh": None,
                "stored_energy_kwh": 0,
                "usable_energy_kwh": 0,
                "cutoff_energy_kwh": 0,
                "effective_min_soc": 0,
                "avg_soc": 0,
                "avg_consumption_kwh": 0,
                "total_available_kwh": 0,
                "energy_deficit_kwh": 0,
                "days_in_history": 0,
                "reason": "Predictive charging disabled"
            }

        # Guard against empty or invalid coordinators
        coordinators_with_data = [
            c for c in self.coordinators
            if c.data
            and not ChargeDischargeController._is_battery_manual_owned(c)
            and ChargeDischargeController._counts_towards_fleet_energy(c)
        ]
        if not coordinators_with_data:
            # Observed and manual batteries have data, they are just not ours.
            commandable = not self.coordinators or any(
                not ChargeDischargeController._is_battery_manual_owned(c)
                for c in self.coordinators
            )
            if commandable:
                _LOGGER.error("No battery coordinators with valid data for predictive charging evaluation")
            return {
                "should_charge": False,
                "solar_forecast_kwh": None,
                "stored_energy_kwh": 0,
                "usable_energy_kwh": 0,
                "cutoff_energy_kwh": 0,
                "effective_min_soc": 0,
                "avg_soc": 0,
                "avg_consumption_kwh": 0,
                "total_available_kwh": 0,
                "energy_deficit_kwh": 0,
                "days_in_history": 0,
                "reason": (
                    "No battery data available" if commandable else "no_controllable_battery"
                ),
            }

        # === STEP 3: Calculate Energy Balance ===
        # Get battery configuration
        total_capacity_kwh = sum(c.data.get("battery_total_energy", 0) or 0 for c in coordinators_with_data)
        if total_capacity_kwh <= 0:
            _LOGGER.error(
                "Invalid total battery capacity (%.2f kWh) - cannot evaluate predictive charging",
                total_capacity_kwh
            )
            return {
                "should_charge": False,
                "solar_forecast_kwh": None,
                "stored_energy_kwh": 0,
                "usable_energy_kwh": 0,
                "cutoff_energy_kwh": 0,
                "effective_min_soc": 0,
                "avg_soc": 0,
                "avg_consumption_kwh": 0,
                "total_available_kwh": 0,
                "energy_deficit_kwh": 0,
                "days_in_history": 0,
                "reason": f"Invalid battery capacity: {total_capacity_kwh:.2f} kWh"
            }
        battery_headroom_kwh = sum(
            max(
                0.0,
                (
                    ChargeDischargeController._charge_ceiling_soc(self, c)
                    - (c.data.get("battery_soc", c.max_soc) or 0)
                ) / 100.0
                * (c.data.get("battery_total_energy", 0) or 0),
            )
            for c in coordinators_with_data
        )
        avg_soc = sum(c.data.get("battery_soc", 0) for c in coordinators_with_data) / len(coordinators_with_data)

        # Get min_soc from coordinators (use max if mixed configs for safety).
        # Peak shaving's SOC band is a peak reserve, not normal-load energy (#627).
        min_soc_values = [
            ChargeDischargeController._planning_floor_soc(self, c)
            for c in coordinators_with_data
        ]
        min_soc = max(min_soc_values) if min_soc_values else 20  # Default 20% if unavailable

        # Calculate energy components
        stored_energy_kwh = sum(
            max(0.0, float(c.data.get("battery_soc", 0) or 0.0)) / 100.0
            * float(c.data.get("battery_total_energy", 0) or 0.0)
            for c in coordinators_with_data
        )
        cutoff_energy_kwh = sum(
            max(0.0, ChargeDischargeController._planning_floor_soc(self, c)) / 100.0
            * float(c.data.get("battery_total_energy", 0) or 0.0)
            for c in coordinators_with_data
        )
        usable_energy_kwh = sum(
            max(
                0.0,
                (float(c.data.get("battery_soc", 0) or 0.0) - ChargeDischargeController._planning_floor_soc(self, c))
                / 100.0
                * float(c.data.get("battery_total_energy", 0) or 0.0),
            )
            for c in coordinators_with_data
        )
        cutoff_soc = min_soc  # Actual hardware cutoff, no safety margin

        # Guaranteed minimum SOC floor (#417): the whole-day balance can read
        # zero deficit on a solar-positive day, yet the battery still hits the
        # hardware floor in the morning before solar ramps up. If avg SOC is
        # below the user's floor, force a deficit sized to reach it so the
        # scheduler charges regardless of the daily balance. Applied via max()
        # at each deficit branch below; flows through to the per-battery target
        # SOC and the dynamic-pricing slot sizing unchanged. 0 = disabled.
        # Trigger only when SOC drops (floor - margin) below the floor, so tiny dips
        # at the boundary don't re-fire every cycle (relay churn).
        # Band: soc < (floor - margin) triggers; charges up to floor.
        # The hysteresis gates the *trigger* only. Sizing the deficit from the
        # triggering battery alone left every other battery under the floor, so
        # the fleet average never cleared the band and the slot re-fired about
        # once an hour (eight short charges in a single night).
        floor_deficit_kwh = 0.0
        if self._predictive_min_soc_floor_enabled and self._predictive_min_soc_floor > 0:
            floor = float(self._predictive_min_soc_floor)
            socs = {
                c: float(c.data.get("battery_soc", 0) or 0.0)
                for c in coordinators_with_data
            }
            if any(soc < floor - FLOOR_HYSTERESIS_PCT for soc in socs.values()):
                floor_deficit_kwh = sum(
                    max(
                        0.0,
                        (floor - soc)
                        / 100.0
                        * float(c.data.get("battery_total_energy", 0) or 0.0),
                    )
                    for c, soc in socs.items()
                )

        # Weekly full charge (#404): the balance below answers "will I run out
        # of battery", never "is the battery full", so a weekly 100% day never
        # produced a deficit and nothing charged unless the sun happened to
        # cover it. Size the gap to 100% here; each deficit branch nets out the
        # solar surplus it expects and takes the larger of the two demands, so
        # the grid only buys what the sun will not deliver. Zero when the
        # weekly cycle is off, not today, or already complete.
        weekly_gap_kwh = ChargeDischargeController._weekly_full_charge_gap_kwh(
            self, coordinators_with_data
        )

        # Get dynamic consumption forecast.  The normal 00:05 evaluation uses
        # the full-day average; a pre-slot re-evaluation may provide the
        # remaining consumption for the current day instead.
        consumption_scope = "daily"
        profile_forecast = None
        profile_energy_horizon_end = None
        if consumption_override_kwh is None:
            profile = getattr(
                getattr(self, "_consumption_tracker", None),
                "consumption_profile",
                None,
            )
            if profile is not None:
                try:
                    profile_now = dt_util.now()
                    profile_timezone = getattr(profile, "_timezone", lambda: None)()
                    if profile_timezone is not None:
                        profile_now = (
                            profile_now.astimezone(profile_timezone)
                            if profile_now.tzinfo is not None
                            else profile_now.replace(tzinfo=profile_timezone)
                        )
                    elif profile_now.tzinfo is None:
                        profile_now = profile_now.replace(tzinfo=dt_util.UTC)
                    profile_start = profile_now.replace(
                        hour=0,
                        minute=0,
                        second=0,
                        microsecond=0,
                    )
                    profile_energy_horizon_end = self._pricing_mgr.energy_horizon_end(
                        profile_start
                    )
                    profile_forecast = self._consumption_tracker.forecast_consumption_between(
                        profile_start,
                        profile_energy_horizon_end,
                        fallback="legacy_daily",
                    )
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("Predictive evaluation: daily profile failed: %s", exc)
                    profile_forecast = None
                    profile_energy_horizon_end = None
            if profile_forecast is not None and (
                profile_forecast.mature or profile_forecast.source == "vacation_baseline"
            ):
                avg_consumption_kwh = profile_forecast.energy_kwh
                consumption_scope = (
                    "daily_vacation_baseline"
                    if profile_forecast.source == "vacation_baseline"
                    else "daily_profile"
                )
            else:
                avg_consumption_kwh = await self._consumption_tracker.get_dynamic_base_consumption()
                avg_consumption_kwh = max(
                    0.0, avg_consumption_kwh + getattr(profile_forecast, "extra_kwh", 0.0)
                )
        else:
            try:
                avg_consumption_kwh = max(0.0, float(consumption_override_kwh))
                consumption_scope = "remaining"
            except (TypeError, ValueError):
                avg_consumption_kwh = await self._consumption_tracker.get_dynamic_base_consumption()
        days_in_history = (
            profile_forecast.total_days
            if profile_forecast is not None and profile_forecast.mature
            else len(self._daily_consumption_history)
        )

        # === STEP 4: Get Solar Forecast ===
        # Use the live sensor value directly for the daily evaluation.  A
        # pre-slot re-evaluation can provide the remaining solar explicitly so
        # energy already produced today is not counted again.
        solar_forecast_kwh = None
        solar_forecast_input = None
        if solar_forecast_override_kwh is not None:
            try:
                solar_forecast_kwh = max(0.0, float(solar_forecast_override_kwh))
            except (TypeError, ValueError):
                solar_forecast_kwh = None

        forecast_state = None
        forecast_source = None
        forecast_diagnostic_source = None
        if solar_forecast_kwh is None:
            try:
                solar_forecast_input = read_remaining_solar_kwh(
                    self.hass,
                    self,
                    now=dt_util.now(),
                )
            except (AttributeError, TypeError, ValueError):
                solar_forecast_input = None
            # Lightweight callers from the legacy public method contract do
            # not own the daily accumulator/profile state. Preserve their
            # historical full-day reading; real controllers always have the
            # state above and therefore use the normalized adapter path.
            if (
                solar_forecast_input is not None
                and solar_forecast_input.conversion == "unsafe_zero"
                and not hasattr(self, "_daily_solar_energy_date")
                and not hasattr(
                    getattr(self, "_consumption_tracker", None),
                    "solar_profile",
                )
            ):
                legacy_forecast = read_solar_forecast_kwh(self.hass, self)
                if legacy_forecast is not None:
                    solar_forecast_input = SolarForecastInput(
                        legacy_forecast.kwh,
                        legacy_forecast.diagnostic_source,
                        periods=legacy_forecast.periods or None,
                        original_source="today_legacy",
                        conversion="compat_full_day",
                    )
            if solar_forecast_input is not None and solar_forecast_input.source != "fallback":
                solar_forecast_kwh = solar_forecast_input.remaining_kwh
                forecast_source = solar_forecast_input.original_source or solar_forecast_input.source
                forecast_diagnostic_source = solar_forecast_input.source
                raw_forecast = read_solar_forecast_kwh(self.hass, self)
                if raw_forecast is not None:
                    forecast_state = self.hass.states.get(raw_forecast.sensor)
        if (
            solar_forecast_kwh is not None
            and consumption_override_kwh is None
            and solar_forecast_override_kwh is None
        ):
            tracker = getattr(self, "_consumption_tracker", None)
            capture = getattr(tracker, "capture_daily_solar_forecast", None)
            if callable(capture):
                capture(solar_forecast_kwh)
        if solar_forecast_kwh is None:
            # Conservative mode: assume zero solar, compare usable vs consumption
            total_available_kwh = usable_energy_kwh
            # No forecast means no expected surplus, so the weekly gap enters
            # whole - consistent with this branch assuming zero solar.
            energy_deficit_kwh = max(
                avg_consumption_kwh - total_available_kwh,
                floor_deficit_kwh,
                weekly_gap_kwh,
            )
            should_charge = energy_deficit_kwh > 0
            planned_grid_charge_kwh = calculations.calculate_planned_grid_charge_kwh(
                energy_deficit_kwh,
                battery_headroom_kwh,
            )

            _LOGGER.warning(
                "Solar forecast unavailable - using conservative mode:\n"
                "  Battery: %.2f kWh stored (%.1f%% SOC), %.2f kWh usable (cutoff: %.1f%%, locked: %.2f kWh)\n"
                "  Consumption: %.2f kWh expected\n"
                "  → Decision: %s (deficit: %.2f kWh)",
                stored_energy_kwh, avg_soc, usable_energy_kwh, min_soc, cutoff_energy_kwh,
                avg_consumption_kwh,
                "ACTIVATE CHARGING" if should_charge else "NO CHARGING NEEDED",
                energy_deficit_kwh
            )

            return {
                "should_charge": should_charge,
                "solar_forecast_kwh": None,
                "solar_remaining_raw_kwh": None,
                # No sun forecast, no margin.
                "solar_safety_margin_kwh": 0.0,
                "solar_remaining_effective_kwh": 0.0,
                # No solar to claim in conservative mode; the key stays present
                # so consumers never have to special-case a missing value.
                "excluded_demand_claim_kwh": 0.0,
                "solar_available_to_battery_kwh": 0.0,
                "stored_energy_kwh": stored_energy_kwh,
                "usable_energy_kwh": usable_energy_kwh,
                "cutoff_energy_kwh": cutoff_energy_kwh,
                "effective_min_soc": cutoff_soc,
                "avg_soc": avg_soc,
                "avg_consumption_kwh": avg_consumption_kwh,
                "total_available_kwh": total_available_kwh,
                "energy_deficit_kwh": energy_deficit_kwh,
                "planned_grid_charge_kwh": planned_grid_charge_kwh,
                "days_in_history": days_in_history,
                "consumption_scope": consumption_scope,
                "consumption_forecast_source": (
                    profile_forecast.source
                    if profile_forecast is not None and (
                        profile_forecast.mature
                        or profile_forecast.source == "vacation_baseline"
                    )
                    else "legacy_daily"
                ),
                "profile_coverage_ratio": (
                    profile_forecast.coverage_ratio
                    if profile_forecast is not None and (
                        profile_forecast.mature
                        or profile_forecast.source == "vacation_baseline"
                    )
                    else 0.0
                ),
                "profile_days": (
                    profile_forecast.total_days
                    if profile_forecast is not None and (
                        profile_forecast.mature
                        or profile_forecast.source == "vacation_baseline"
                    )
                    else 0
                ),
                "profile_fallback_reason": (
                    None
                    if profile_forecast is not None and profile_forecast.mature
                    else getattr(profile_forecast, "fallback_reason", "profile_not_mature")
                ),
                "solar_forecast_source": forecast_diagnostic_source
                or getattr(self, "solar_forecast_diagnostic_source", None),
                "solar_forecast_diagnostic_source": forecast_diagnostic_source
                or getattr(self, "solar_forecast_diagnostic_source", None),
                "weekly_full_charge_active": weekly_gap_kwh >= energy_deficit_kwh > 0,
                # Consumers (the per-battery stop target) need to know the floor
                # is the binding constraint here too, not only in the balanced
                # branch below.
                "floor_deficit_kwh": floor_deficit_kwh,
                "floor_active": (
                    floor_deficit_kwh > 0
                    and floor_deficit_kwh > avg_consumption_kwh - total_available_kwh
                ),
                "reason": f"Solar unavailable - conservative mode ({'charge' if should_charge else 'safe'})"
            }

        # === STEP 6: Calculate Energy Balance and Decide ===
        # Apply the safety margin once to the solar budget before any temporal
        # shape is constructed from the remaining total. It is a share of that
        # sun, so a horizon spanning two days gives up the share of each.
        safety_margin_kwh = calculations.solar_safety_margin_kwh(
            self._predictive_safety_margin_pct, solar_forecast_kwh
        )
        solar_remaining_effective_kwh = max(0.0, solar_forecast_kwh - safety_margin_kwh)
        # Excluded devices that the home sensor already sees (an EV charger on
        # solar surplus, say) consume part of that forecast themselves. Reserve
        # their expected remaining demand so the battery is not planned against
        # sunshine another load is going to take. The claim is capped at the
        # available solar: anything beyond it is grid energy that already sits
        # inside the consumption forecast, so adding it would count twice.
        external_loads = getattr(self, "_external_loads", None)
        claim_request_kwh = 0.0
        if external_loads is not None:
            claim_request_kwh = external_loads.claimable_solar_demand_kwh() or 0.0
        excluded_demand_claim_kwh = min(max(0.0, claim_request_kwh), solar_remaining_effective_kwh)
        solar_available_to_battery_kwh = solar_remaining_effective_kwh - excluded_demand_claim_kwh
        total_available_kwh = usable_energy_kwh + solar_available_to_battery_kwh
        base_deficit_kwh = avg_consumption_kwh - total_available_kwh
        # Only the solar left over after the house is served can fill the pack,
        # so the weekly cycle buys the rest of its gap and no more. Energy
        # already stored does not count: it is below the gap, not inside it.
        weekly_deficit_kwh = max(
            0.0,
            weekly_gap_kwh
            - max(0.0, solar_available_to_battery_kwh - avg_consumption_kwh),
        )
        energy_deficit_kwh = max(base_deficit_kwh, floor_deficit_kwh, weekly_deficit_kwh)
        should_charge = energy_deficit_kwh > 0
        floor_active = floor_deficit_kwh > 0 and floor_deficit_kwh > base_deficit_kwh
        weekly_active = weekly_deficit_kwh > 0 and weekly_deficit_kwh >= energy_deficit_kwh

        _LOGGER.info(
            "Predictive Grid Charging Evaluation (Energy Balance):\n"
            "  Battery Status:\n"
            "    - Total capacity: %.2f kWh\n"
            "    - Current SOC: %.1f%% (%.2f kWh stored)\n"
            "    - Discharge cutoff: %.1f%% (%.2f kWh locked)\n"
            "    - Usable reserve: %.2f kWh (above cutoff)\n"
            "  Energy Balance:\n"
            "    - Solar forecast: %.2f kWh\n"
            "    - Consumption forecast: %.2f kWh (%d-day avg)\n"
            "    - Safety margin: %.2f kWh\n"
            "    - Excluded device claim: %.2f kWh\n"
            "    - Total available: %.2f kWh (usable + solar)\n"
            "    - Energy deficit: %.2f kWh (consumption + margin - available)\n"
            "  → Decision: %s",
            total_capacity_kwh,
            avg_soc, stored_energy_kwh,
            min_soc, cutoff_energy_kwh,
            usable_energy_kwh,
            solar_remaining_effective_kwh,
            avg_consumption_kwh, days_in_history,
            safety_margin_kwh,
            excluded_demand_claim_kwh,
            total_available_kwh,
            energy_deficit_kwh,
            "ACTIVATE CHARGING" if should_charge else "NO CHARGING NEEDED"
        )

        # === STEP 7: Return Complete Decision Data ===
        # Grid-only charge split: how much comes from grid vs solar
        _gap_to_max_kwh = battery_headroom_kwh
        # Cap at battery headroom: only this much solar can actually land in the
        # battery, so the "solar will charge the remaining X" line can't quote a
        # figure larger than the pack (e.g. 12.94 kWh into a 5.12 kWh battery).
        solar_surplus_kwh = max(0.0, min(solar_available_to_battery_kwh - avg_consumption_kwh, _gap_to_max_kwh))
        planned_grid_charge_kwh = calculations.calculate_planned_grid_charge_kwh(
            energy_deficit_kwh,
            _gap_to_max_kwh,
        )

        return {
            # Only the profile path actually planned to the sunrise horizon; a
            # daily average covers a calendar day and says nothing about it.
            "energy_horizon_end": (
                profile_energy_horizon_end
                if consumption_scope in ("daily_profile", "daily_vacation_baseline")
                else None
            ),
            "should_charge": should_charge,
            "solar_forecast_kwh": solar_forecast_kwh,
            "solar_remaining_raw_kwh": solar_forecast_kwh,
            "solar_safety_margin_kwh": safety_margin_kwh,
            "solar_remaining_effective_kwh": solar_remaining_effective_kwh,
            "excluded_demand_claim_kwh": round(excluded_demand_claim_kwh, 3),
            "solar_available_to_battery_kwh": round(solar_available_to_battery_kwh, 3),
            "stored_energy_kwh": stored_energy_kwh,
            "usable_energy_kwh": usable_energy_kwh,
            "cutoff_energy_kwh": cutoff_energy_kwh,
            "effective_min_soc": cutoff_soc,
            "avg_soc": avg_soc,
            "avg_consumption_kwh": avg_consumption_kwh,
            "total_available_kwh": total_available_kwh,
            "energy_deficit_kwh": energy_deficit_kwh,
            "planned_grid_charge_kwh": planned_grid_charge_kwh,
            "days_in_history": days_in_history,
            "solar_surplus_kwh": solar_surplus_kwh,
            "floor_active": floor_active,
            "floor_deficit_kwh": floor_deficit_kwh,
            "weekly_full_charge_active": weekly_active,
            "consumption_scope": consumption_scope,
            "consumption_forecast_source": (
                profile_forecast.source
                if profile_forecast is not None and (
                    profile_forecast.mature
                    or profile_forecast.source == "vacation_baseline"
                )
                else "legacy_daily"
            ),
            "profile_coverage_ratio": (
                profile_forecast.coverage_ratio
                if profile_forecast is not None and (
                    profile_forecast.mature
                    or profile_forecast.source == "vacation_baseline"
                )
                else 0.0
            ),
            "profile_days": (
                profile_forecast.total_days
                if profile_forecast is not None and (
                    profile_forecast.mature
                    or profile_forecast.source == "vacation_baseline"
                )
                else 0
            ),
            "profile_fallback_reason": (
                None
                if profile_forecast is not None and profile_forecast.mature
                else getattr(profile_forecast, "fallback_reason", "profile_not_mature")
            ),
            "solar_forecast_source": forecast_source or getattr(self, "solar_forecast_source", None),
            "solar_forecast_diagnostic_source": (
                forecast_diagnostic_source
                or getattr(self, "solar_forecast_diagnostic_source", None)
            ),
            "solar_forecast_original_source": (
                solar_forecast_input.original_source
                if solar_forecast_input is not None
                else None
            ),
            "solar_forecast_conversion": (
                solar_forecast_input.conversion
                if solar_forecast_input is not None
                else "none"
            ),
            "solar_forecast_periods": (
                solar_forecast_input.periods
                if solar_forecast_input is not None
                else None
            ),
            "consumption_source": "derived (grid + battery AC + solar)",
            "reason": (
                f"Guaranteed minimum SOC: charging {energy_deficit_kwh:.2f} kWh "
                f"to reach {self._predictive_min_soc_floor:.0f}% (current avg {avg_soc:.0f}%)"
                if floor_active else
                f"Weekly full charge: charging {energy_deficit_kwh:.2f} kWh "
                f"to reach 100% (current avg {avg_soc:.0f}%)"
                if weekly_active else
                f"Energy deficit: {energy_deficit_kwh:.2f} kWh "
                f"(available: {total_available_kwh:.2f} kWh < consumption: {avg_consumption_kwh:.2f} kWh"
                + (f" + margin: {safety_margin_kwh:.2f} kWh" if safety_margin_kwh > 0 else "") + ")"
                if should_charge else
                f"Sufficient energy: {total_available_kwh:.2f} kWh available "
                f"≥ {avg_consumption_kwh:.2f} kWh consumption"
                + (f" + {safety_margin_kwh:.2f} kWh margin" if safety_margin_kwh > 0 else "")
            )
        }

    @staticmethod
    def _time_in_window(t, start, end) -> bool:
        """True if t falls in [start, end], handling overnight (start > end) windows."""
        if start <= end:
            return start <= t <= end
        return t >= start or t <= end

    def _slots_for_day(self, day_name: str):
        """(start, end) dt_time pairs for charging windows active on the given weekday."""
        from datetime import time as dt_time
        pairs = []
        for slot in self.charging_time_slots:
            if day_name not in slot.get("days", []):
                continue
            try:
                pairs.append((
                    dt_time.fromisoformat(slot["start_time"]),
                    dt_time.fromisoformat(slot["end_time"]),
                ))
            except Exception as e:
                _LOGGER.error("Error parsing predictive charging time slot: %s", e)
        return pairs

    def _active_charging_slot(self):
        """Return the charging window dict we are currently inside, or None."""
        from datetime import time as dt_time
        now = _pricing_clock_now(self)
        current_time = now.time()
        current_day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][now.weekday()]
        for slot in self.charging_time_slots:
            if current_day not in slot.get("days", []):
                continue
            try:
                start_time = dt_time.fromisoformat(slot["start_time"])
                end_time = dt_time.fromisoformat(slot["end_time"])
            except Exception as e:
                _LOGGER.error("Error parsing predictive charging time slot: %s", e)
                continue
            if self._time_in_window(current_time, start_time, end_time):
                return slot
        return None

    def _check_time_window(self) -> bool:
        """True if now falls inside any configured charging window (respecting per-window days)."""
        return self._active_charging_slot() is not None



    def _is_in_predictive_charging_slot(self) -> bool:
        """Check if we're currently within the predictive charging time slot."""
        if not self.predictive_charging_enabled or not self.charging_time_slots:
            return False

        # Check manual override
        if self.predictive_charging_overridden:
            return False

        return self._check_time_window()

    def _compute_deficit_target_soc(
        self,
        planned_kwh: float | None = None,
        *,
        log: bool = True,
        window_hours: float | None = None,
        to_slot_end: bool = False,
        weekly_to_top: bool = False,
    ) -> Optional[dict]:
        """Calculate per-battery grid-only SOC targets for a forecast deficit.

        Each battery's share of grid charge is proportional to its gap to max_soc,
        so batteries with a larger gap get more grid charge and batteries that are
        already near max_soc rely mostly on solar.

          total_gap     = Σ (max_soc_i - soc_i) / 100 × capacity_i
          solar_surplus = max(0, solar_forecast - consumption_forecast)
          grid_charge   = max(0, total_gap - solar_surplus)
          share_i       = (gap_i / total_gap) × grid_charge
          target_soc_i  = min(max_soc_i, soc_i + share_i / capacity_i × 100)

        With ``window_hours`` (what is left of a chronological slot), a share
        is capped at what the battery can charge in that time and the rest
        goes to the batteries with time to spare. Otherwise the one with the
        smaller gap reached its share early and stopped, while the other could
        not charge its larger share before the slot ended.

        While a weekly full charge is pending, the batteries it takes to 100 %
        are served first and a battery it skips gets what is left: the plan
        counts the charge done once their gap is bought. ``weekly_to_top``
        (a slot charged to its end) fills that gap whatever the quota.

        Returns dict {coordinator: target_soc_%} or None if data is insufficient
        (callers fall back to max_soc behaviour when None is returned).
        """
        decision_data = self._last_decision_data
        # The pricing engine uses this to tell whether a charge has already
        # spent the decision a later slot would otherwise be sized from.
        self._predictive_target_decision = decision_data
        # A slot quota (planned_kwh) is the slot's own calendar share: it does
        # not depend on whichever decision was published last.
        if not decision_data and planned_kwh is None:
            return None

        coordinators_with_data = [
            c for c in self.coordinators
            if c.data
            and not ChargeDischargeController._is_battery_manual_owned(c)
            and ChargeDischargeController._counts_towards_fleet_energy(c)
        ]
        if not coordinators_with_data:
            return None

        # Per-battery gap to the charge ceiling (kWh); 100% on a weekly day.
        gaps: dict = {}
        for c in coordinators_with_data:
            capacity = c.data.get("battery_total_energy", 0) or 0
            current_soc = c.data.get("battery_soc", 0)
            ceiling = ChargeDischargeController._charge_ceiling_soc(self, c)
            gaps[c] = max(0.0, (ceiling - current_soc) / 100.0 * capacity)

        total_gap_kwh = sum(gaps.values())
        if total_gap_kwh <= 0:
            return None

        # Charge only the calculated grid-energy shortfall — the same
        # ``energy_deficit_kwh`` the scheduler used to size the cheap slots
        # (engine: hours_needed = deficit / power). Sizing the stop-SOC off the
        # raw gap-to-max instead made the target collapse to max_soc whenever
        # there was no solar surplus (consumption ≥ solar: winter/cloudy/
        # overnight), so charging filled the battery for the whole slot instead
        # of stopping at the deficit. The deficit already nets out solar and the
        # additive safety margin. #409
        energy_deficit_kwh = max(0.0, (decision_data or {}).get("energy_deficit_kwh", 0.0))
        planned_grid_charge_kwh = planned_kwh
        if planned_grid_charge_kwh is None:
            planned_grid_charge_kwh = decision_data.get("planned_grid_charge_kwh")
        if planned_grid_charge_kwh is None:
            planned_grid_charge_kwh = calculations.calculate_planned_grid_charge_kwh(
                energy_deficit_kwh,
                total_gap_kwh,
            )
        weekly = {
            c: gap for c, gap in gaps.items()
            if ChargeDischargeController._weekly_100_for(self, c)
        }
        weekly_gap_kwh = sum(weekly.values())
        if weekly_to_top:
            planned_grid_charge_kwh = max(planned_grid_charge_kwh, weekly_gap_kwh)
        grid_charge_kwh = min(total_gap_kwh, max(0.0, planned_grid_charge_kwh))

        # When the guaranteed floor is what asked for this charge, it is also
        # the stop condition. The proportional split above spreads the floor
        # deficit over every battery by gap-to-ceiling, so a battery under the
        # floor stopped short of it and the slot re-triggered within the hour.
        floor_soc = 0.0
        if (decision_data or {}).get("floor_active") and getattr(
            self, "_predictive_min_soc_floor_enabled", False
        ):
            floor_soc = float(getattr(self, "_predictive_min_soc_floor", 0.0) or 0.0)

        def split(gaps: dict, kwh: float) -> dict:
            total = sum(gaps.values())
            if total <= 0:
                return dict.fromkeys(gaps, 0.0)
            if window_hours is not None:
                return ChargeDischargeController._shares_within_window(
                    self, gaps, kwh, window_hours
                )
            return {c: (gap / total) * kwh for c, gap in gaps.items()}

        if weekly and len(weekly) < len(gaps):
            first_kwh = min(grid_charge_kwh, weekly_gap_kwh)
            shares = split(weekly, first_kwh)
            shares.update(split(
                {c: gap for c, gap in gaps.items() if c not in weekly},
                grid_charge_kwh - first_kwh,
            ))
        else:
            shares = split(gaps, grid_charge_kwh)

        targets: dict = {}
        for c in coordinators_with_data:
            capacity = c.data.get("battery_total_energy", 0) or 0
            current_soc = c.data.get("battery_soc", 0)
            ceiling = ChargeDischargeController._charge_ceiling_soc(self, c)
            if capacity <= 0:
                targets[c] = ceiling
                continue
            share_kwh = shares[c]
            # A slot planned to charge until it ends asks each battery one SOC
            # step more, so its whole-percent target is not reached early.
            step = 1.0 if to_slot_end else 0.0
            if weekly and c not in weekly and share_kwh < 0.01:
                # The weekly charge skips it and the slot leaves it nothing.
                share_kwh = step = 0.0
            target = min(ceiling, current_soc + (share_kwh / capacity) * 100.0 + step)
            if floor_soc:
                target = min(ceiling, max(target, floor_soc))
            targets[c] = max(target, current_soc)  # never go below current SOC

        _LOGGER.log(
            logging.INFO if log else logging.DEBUG,
            "Predictive charging: per-battery grid-only targets "
            "(deficit=%.2f kWh, grid_charge=%.2f kWh / total_gap=%.2f kWh): %s",
            energy_deficit_kwh, grid_charge_kwh, total_gap_kwh,
            {c.name: f"{v:.1f}%" for c, v in targets.items()},
        )
        return targets

    def _shares_within_window(
        self, gaps: dict, grid_charge_kwh: float, window_hours: float
    ) -> dict:
        """Split ``grid_charge_kwh`` by gap, each share within what fits in time.

        A battery's share is capped at what it charges in ``window_hours`` at
        its present power limit (taper and temperature included), and the
        excess goes to the others by gap. What no battery can take in time is
        spread back over the gaps, so every battery then charges to the end of
        the window and the slot's shortfall is still counted from the targets.
        """
        from .const import CHARGE_EFFICIENCY

        total_gap_kwh = sum(gaps.values())
        by_gap = {c: (gap / total_gap_kwh) * grid_charge_kwh for c, gap in gaps.items()}
        caps: dict = {}
        for c, gap in gaps.items():
            try:
                power_w = float(ChargeDischargeController._battery_power_limit(self, c, True))
            except (AttributeError, TypeError, ValueError):
                # Lightweight controller stand-ins: the plain split by gap.
                return by_gap
            caps[c] = min(gap, max(0.0, power_w) / 1000.0 * window_hours * CHARGE_EFFICIENCY)

        shares = dict.fromkeys(gaps, 0.0)
        remaining = grid_charge_kwh
        open_batteries = {c for c in gaps if caps[c] > 0}
        while remaining > 1e-9 and open_batteries:
            weight = sum(gaps[c] for c in open_batteries)
            full = [
                c for c in open_batteries if remaining * gaps[c] / weight >= caps[c]
            ]
            if not full:
                for c in open_batteries:
                    shares[c] += remaining * gaps[c] / weight
                remaining = 0.0
                break
            for c in full:
                shares[c] = caps[c]
                remaining -= caps[c]
                open_batteries.discard(c)

        if remaining > 1e-9:
            room = {c: gaps[c] - shares[c] for c in gaps}
            total_room = sum(room.values())
            if total_room > 0:
                for c in gaps:
                    shares[c] += min(room[c], remaining * room[c] / total_room)
        return shares

    def _compute_opportunistic_target_soc(self) -> Optional[dict]:
        """Return each battery's charge ceiling as the opportunity ceiling."""
        transient_targets = getattr(
            self, "_curtailment_opportunistic_target_soc", None
        )
        targets = {}
        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            if coordinator.data is None or not getattr(coordinator, "is_available", True):
                continue
            target = ChargeDischargeController._charge_ceiling_soc(self, coordinator)
            if isinstance(transient_targets, dict):
                target = min(
                    target,
                    float(transient_targets.get(coordinator, target)),
                )
            # A guaranteed minimum SOC remains a safety exception: the solar
            # reserve may not prevent the battery from reaching that floor.
            if getattr(self, "_predictive_min_soc_floor_enabled", False):
                try:
                    current_soc = float(coordinator.data.get("battery_soc", 0.0) or 0.0)
                    floor = float(getattr(self, "_predictive_min_soc_floor", 0.0) or 0.0)
                    if current_soc < floor:
                        target = max(target, floor)
                except (AttributeError, TypeError, ValueError):
                    pass
            targets[coordinator] = target
        return targets or None

    def _charged_in_slot(self, slot) -> float:
        """Stored energy charged since ``slot`` started, from each battery's SOC then.

        The targets are recomputed whenever the grid charge is re-initialised
        in the middle of a slot (a battery missed a read, demand protection
        paused the charge). Adding the slot's whole energy to the SOC reached by
        then asked the batteries for more than the slot was planned for, and a
        slot that had delivered its energy was then logged as not delivered.

        The count starts again with every newly published schedule: a replan
        rebuilds the slot's quota from the current SOC, so it is already net of
        what was charged. The evening pass merging into the same schedule keeps
        the slot's quota as it was, and the count with it.
        """
        schedule = getattr(self, "_dynamic_pricing_schedule", None)
        # The schedule object itself, not id(): a freed schedule's id can be
        # reused by a later one and would inherit its count.
        key = (slot.start, slot.end)
        state = getattr(self, "_slot_charge_baseline", None)
        if not state or state[0] != key or state[1] is not schedule:
            state = (key, schedule, {})
            self._slot_charge_baseline = state
        baseline = state[2]
        charged = 0.0
        for coordinator in getattr(self, "coordinators", None) or ():
            data = getattr(coordinator, "data", None)
            if not data:
                continue
            if not can_take_setpoint(coordinator):
                # Its own charging delivers nothing of the slot's quota.
                continue
            try:
                soc = float(data.get("battery_soc"))
                capacity = float(data.get("battery_total_energy") or 0.0)
            except (TypeError, ValueError):
                continue
            # A battery first seen during the slot counts from then on.
            start = baseline.setdefault(coordinator, soc)
            charged += max(0.0, soc - start) / 100.0 * max(0.0, capacity)
        return charged

    def _compute_predictive_target_soc(self, *, log: bool = True) -> Optional[dict]:
        """Return the SOC target authorized by the active typed price slot.

        Deficit targets remain authoritative in ordinary slots.  The
        opportunistic target is introduced only while a slot is explicitly
        marked ``negative_price`` or ``combined`` by the pricing calendar.
        """
        purpose = getattr(self, "_active_dynamic_slot_purpose", None)
        # Call the helpers through the class so this method remains usable in
        # the lightweight controller stand-ins used by the planning tests.
        planned_kwh = None
        window_hours = None
        to_slot_end = False
        weekly_to_top = False
        if getattr(self, "predictive_charging_mode", None) == PREDICTIVE_MODE_TIME_SLOT:
            planned_kwh = getattr(self, "_active_time_slot_quota_kwh", None)
        schedule = getattr(self, "_dynamic_pricing_schedule", None)
        if (
            planned_kwh is None
            and schedule is not None
            and getattr(schedule, "chronological_planning_active", False)
        ):
            now = _pricing_clock_now(self)
            active_slot = next(
                (slot for slot in schedule.selected_slots if slot.start <= now < slot.end),
                None,
            )
            if active_slot is not None:
                planned_kwh = schedule.slot_energy_targets_kwh.get(active_slot)
                window_hours = max(0.0, (active_slot.end - now).total_seconds() / 3600.0)
                to_slot_end = active_slot in getattr(schedule, "slot_charge_to_end", ())
                if to_slot_end and ChargeDischargeController._weekly_full_charge_pending(self):
                    # A pending weekly charge's slot charged to its end runs to
                    # its end or to 100 %: the plan's quota, from a battery
                    # behind the plan, stopped it short of the top.
                    weekly_to_top = True
                    planned_kwh = planned_kwh or 0.0
                if planned_kwh is not None:
                    planned_kwh = max(
                        0.0,
                        float(planned_kwh)
                        - ChargeDischargeController._charged_in_slot(self, active_slot),
                    )
        deficit_targets = ChargeDischargeController._compute_deficit_target_soc(
            self,
            planned_kwh=planned_kwh,
            log=log,
            window_hours=window_hours,
            to_slot_end=to_slot_end,
            weekly_to_top=weekly_to_top,
        )
        self._predictive_deficit_target_soc = (
            deficit_targets
            if purpose in {SLOT_PURPOSE_DEFICIT, SLOT_PURPOSE_COMBINED}
            else None
        )
        if purpose not in {SLOT_PURPOSE_NEGATIVE_PRICE, SLOT_PURPOSE_COMBINED}:
            return deficit_targets

        opportunistic_targets = ChargeDischargeController._compute_opportunistic_target_soc(
            self
        )
        if purpose == SLOT_PURPOSE_NEGATIVE_PRICE:
            return opportunistic_targets
        if not opportunistic_targets:
            return deficit_targets
        if not deficit_targets:
            return opportunistic_targets

        combined = {}
        for coordinator in set(deficit_targets) | set(opportunistic_targets):
            targets = [
                mapping[coordinator]
                for mapping in (deficit_targets, opportunistic_targets)
                if coordinator in mapping
            ]
            combined[coordinator] = min(
                ChargeDischargeController._charge_ceiling_soc(self, coordinator),
                max(targets),
            )
        return combined

    async def _suspend_predictive_grid_charging_for_demand(
        self, *, grid_power: float, target_power: float,
        reason: str = "demand_protection",
    ) -> None:
        """Stop predictive charging before considering any protective discharge.

        The price slot deliberately keeps ownership.  In particular, do not let
        the ordinary PD controller use a meter sample which still contains the
        previous charge command as household demand.
        """
        already_suspended = getattr(
            self, "_predictive_charge_suspended_for_demand", False
        )
        self._predictive_charge_suspended_for_demand = True
        self._predictive_demand_state = "settling_after_charge"
        self._predictive_demand_fresh_samples = 0
        self._predictive_demand_recovery_samples = 0
        if not already_suspended:
            self._predictive_demand_transition_monotonic = time.monotonic()
        self._predictive_protection_command_w = 0.0
        self._predictive_protection_reason = None
        self._predictive_hard_limit_samples = 0
        self._predictive_resume_charge_power = None
        # Keep the predictive mode owning this slot.  grid_charging_active is
        # historical naming; it means predictive slot active, not necessarily a
        # physical charge command.
        self.grid_charging_active = True
        self._grid_charging_initialized = False
        self.previous_power = 0
        self.previous_error = 0
        self.derivative_filtered = 0.0
        # Do not use the predictive controller's initialization sentinel while
        # the slot is deliberately idle.
        self.first_execution = False
        self.error_integral = 0.0
        self.last_output_sign = 0
        self.sign_changes = 0
        self._active_discharge_batteries = []
        self._active_charge_batteries = []

        if not already_suspended:
            _LOGGER.info(
                "Predictive: %s (grid %.1fW, target %.1fW); stopping predictive "
                "charge and waiting for meter settling",
                reason,
                grid_power,
                target_power,
            )

        # Remove the predictive charging command before any protective decision.
        # This leaves a safe idle state while the meter and inverter settle.
        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            await self._set_battery_power(coordinator, 0, 0)

    def _predictive_charge_ceiling(self) -> float:
        """Return the import ceiling used while a predictive slot is active."""
        return ChargeDischargeController._grid_charge_cap_w(self)

    def _predictive_min_charge_power(
        self, available_batteries: list, max_battery_charge: float
    ) -> float:
        """Return the smallest positive predictive charge command.

        Predictive control has an inverted internal sign convention (negative
        means charging), while device writes use positive charge watts.  The
        floor combines the user's existing PD minimum with the driver's
        reliable operating floor.  Drivers without a declared floor still get
        a small non-zero command so a normal PD zero crossing cannot turn a
        predictive slot into an idle command.
        """
        try:
            configured_floor = max(
                0.0, float(getattr(self, "min_charge_power", 0.0) or 0.0)
            )
        except (TypeError, ValueError):
            configured_floor = 0.0

        hardware_floor = 0.0
        for coordinator in available_batteries:
            capabilities = getattr(coordinator, "capabilities", None)
            try:
                hardware_floor = max(
                    hardware_floor,
                    float(getattr(capabilities, "min_charge_power_w", 0) or 0),
                )
            except (TypeError, ValueError):
                continue

        # 100 W is the existing relay-cooldown hold. It is only a fallback for drivers
        # that do not publish a hardware floor; the available battery capacity
        # remains the final cap.
        floor = max(configured_floor, hardware_floor, float(RELAY_COOLDOWN_HOLD_POWER))
        return min(max(0.0, float(max_battery_charge)), floor)

    def _predictive_hard_limit_confirmed(
        self,
        *,
        sensor_filtered: float,
        target_power: float,
        has_fresh_publication: bool,
        sensor_within_stale_tolerance: bool,
    ) -> bool:
        """Confirm a real sustained import/peak emergency.

        ``target_power`` is a regulation target, so crossing it is not enough
        to stop predictive charging.  The hard path only counts fresh samples
        where the estimated physical household load exceeds the relevant hard
        ceiling by a substantial margin.  Battery AC power is removed when
        available so the charge command itself is not mistaken for household
        demand.  Missing battery telemetry remains fail-safe after the same
        confirmation window: a persistent severe import is still protected.
        """
        if not sensor_within_stale_tolerance:
            # A silent meter breaks the streak instead of carrying an old
            # overload toward a hard stop.
            self._predictive_hard_limit_samples = 0
            return False
        if not has_fresh_publication:
            # A timer pass between two publications is no evidence either way.
            # Resetting here kept a meter slower than the 2 s timer from ever
            # confirming (#1075).
            return False

        measured = self._measured_battery_power()
        physical_base_load = (
            sensor_filtered - measured if measured is not None else sensor_filtered
        )
        trigger = max(float(self.deadband), 50.0)
        hard_margin = max(3.0 * trigger, _PREDICTIVE_HARD_LIMIT_MIN_MARGIN_W)
        emergency = physical_base_load > ChargeDischargeController._grid_import_cap_w(self) + hard_margin
        # The house alone above the grid import cap is not an emergency: it only
        # needs the charge handed over, so it is judged against the ordinary
        # trigger and confirmed faster (#683).
        # A charge already at idle leaves the house alone on the meter: once
        # stopping it was not enough, the same trigger applies whatever the
        # reserve switch says, or up to the hard margin stays imported (#1075).
        peak = (
            self.capacity_protection_enabled or self.previous_power >= 0
        ) and physical_base_load > target_power + trigger

        if not (emergency or peak):
            self._predictive_hard_limit_samples = 0
            return False

        required_samples = (
            _PREDICTIVE_HARD_LIMIT_CONFIRMATIONS if emergency else 2
        )
        self._predictive_hard_limit_samples = (
            getattr(self, "_predictive_hard_limit_samples", 0) + 1
        )
        if self._predictive_hard_limit_samples < required_samples:
            _LOGGER.debug(
                "Predictive: hard-limit candidate %.1fW (target %.1fW, "
                "sample %d/%d); continuing positive charge modulation",
                physical_base_load,
                target_power,
                self._predictive_hard_limit_samples,
                required_samples,
            )
            return False

        _LOGGER.warning(
            "Predictive: confirmed hard demand protection after %d fresh samples "
            "(physical load %.1fW, target %.1fW, margin %.1fW)",
            self._predictive_hard_limit_samples,
            physical_base_load,
            target_power,
            hard_margin,
        )
        return True

    def _predictive_demand_settle_window_s(self) -> float:
        """Return the minimum wait before post-command telemetry is trusted."""
        slowest_readback_s = 0.0
        for coordinator in self.coordinators:
            capabilities = getattr(coordinator, "capabilities", None)
            if capabilities is None:
                continue
            latency_s = getattr(capabilities, "readback_latency_s", None)
            if latency_s is None:
                latency_s = getattr(capabilities, "actuator_latency_s", 0.0)
            try:
                slowest_readback_s = max(slowest_readback_s, float(latency_s))
            except (TypeError, ValueError):
                continue
        return max(PD_ZERO_CROSS_MIN_HOLD_S, 2.0 * slowest_readback_s)

    def _reset_predictive_demand_runtime(self) -> None:
        """Clear transient predictive demand protection at a slot boundary."""
        self._predictive_charge_suspended_for_demand = False
        self._predictive_demand_state = "charging"
        self._predictive_demand_fresh_samples = 0
        self._predictive_demand_recovery_samples = 0
        self._predictive_demand_transition_monotonic = 0.0
        self._predictive_protection_command_w = 0.0
        self._predictive_protection_reason = None
        self._predictive_hard_limit_samples = 0
        self._predictive_resume_charge_power = None
        status = getattr(self, "_capacity_protection_status", None)
        if isinstance(status, dict) and status.get("action") in {
            "peak_shaving", "emergency", "settling", "idle"
        }:
            self._capacity_protection_active = False
            status.update({"active": False, "action": "idle"})

    def _handle_predictive_dispatch_error(self) -> None:
        """Log a failed predictive step and leave the batteries to PD control."""
        errors = getattr(self, "_predictive_dispatch_errors", 0) + 1
        self._predictive_dispatch_errors = errors
        if errors == 1:
            _LOGGER.exception(
                "Predictive charging failed; releasing the slot to normal control"
            )
        else:
            _LOGGER.debug(
                "Predictive charging failed again (%d in a row)", errors, exc_info=True
            )
        try:
            self._clear_predictive_runtime("predictive_error")
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Clearing predictive runtime failed", exc_info=True)
            self.grid_charging_active = False
            self._grid_charging_initialized = False

    def _clear_predictive_runtime(self, reason: str) -> None:
        """Release all live predictive ownership without unloading the entry.

        The master switch is a runtime control. Disabling it must leave the
        controller in the same safe state that an entry unload used to provide,
        while retaining the registered entities and timers needed for a later
        live enable.
        """
        self._pricing_mgr.clear_curtailment_runtime(reason)
        self._pricing_mgr.clear_negative_price_runtime(reason)
        self._reset_predictive_demand_runtime()
        self.grid_charging_active = False
        self._grid_charging_initialized = False
        self._current_price_slot_active = False
        self._realtime_price_charging = False
        self._active_dynamic_slot_purpose = None
        self._active_dynamic_price_slot = None
        self._predictive_charge_target_soc = None
        self._predictive_deficit_target_soc = None
        self._curtailment_opportunistic_target_soc = None
        self._curtailment_opportunity_limited = False
        self._slot_charge_baseline = None
        self.first_execution = True

    def _set_predictive_protection_status(self, active: bool, action: str, **details) -> None:
        """Publish a non-stale diagnostic status for predictive protection."""
        self._capacity_protection_active = active
        status = getattr(self, "_capacity_protection_status", None)
        if isinstance(status, dict):
            status.update({"active": active, "action": action, **details})

    async def _handle_predictive_demand_protection(
        self, *, sensor_filtered: float, has_new_control_sample: bool,
        allow_charge_resume: bool = True,
        sensor_within_stale_tolerance: bool = True,
    ) -> None:
        """Run the idle -> settle -> peak/emergency state for a predictive slot.

        Commands and measured AC power use the normal controller convention
        (+charge / -discharge).  The legacy predictive incremental state uses
        the inverse convention, so it is reset to zero at the boundary and is
        never used to infer household load here.
        """
        state = getattr(self, "_predictive_demand_state", "settling_after_charge")
        measured = self._measured_battery_power()
        settled_w = max(float(self.deadband), 50.0)

        # A watchdog tick must never reinterpret an old grid value after the
        # battery command has changed.  In particular, subtracting a newly
        # ramped discharge from an old grid sample would manufacture additional
        # household load and ratchet the protection command upward.
        if not sensor_within_stale_tolerance:
            if state in {"peak_shaving", "emergency_discharge"}:
                for coordinator in self.coordinators:
                    if not ChargeDischargeController._is_battery_manual_owned(coordinator):
                        await self._set_battery_power(coordinator, 0, 0)
                self._predictive_demand_state = "settling_after_discharge"
                self._predictive_demand_transition_monotonic = time.monotonic()
                self._predictive_demand_fresh_samples = 0
                self._predictive_protection_command_w = 0.0
                self.previous_power = 0
            self._set_predictive_protection_status(False, "settling")
            return

        if state in {"settling_after_charge", "settling_after_discharge"}:
            # Some drivers do not expose AC telemetry. Two fresh grid samples
            # after the latency window are still safer than immediately
            # reversing a charge command.
            physically_idle = measured is None or abs(measured) <= settled_w
            if not physically_idle:
                # Publications observed while the old command is still visible
                # do not count as post-idle evidence.
                self._predictive_demand_fresh_samples = 0
            transition_at = getattr(
                self, "_predictive_demand_transition_monotonic", 0.0
            )
            settle_elapsed_s = time.monotonic() - transition_at
            latency_elapsed = (
                transition_at > 0.0
                and settle_elapsed_s >= self._predictive_demand_settle_window_s()
            )
            if physically_idle and latency_elapsed and has_new_control_sample:
                self._predictive_demand_fresh_samples += 1
            if (
                self._predictive_demand_fresh_samples < 2
                or not physically_idle
                or not latency_elapsed
            ):
                self.previous_power = 0
                self._set_predictive_protection_status(False, "settling")
                return
            state = "holding_idle"
            self._predictive_demand_state = state
            self._predictive_demand_fresh_samples = 0

        # Within the normal stale tolerance an unchanged watchdog sample keeps
        # the current idle/protection command, but cannot recalculate it. A real
        # meter publication (even with the same numeric value) is required.
        if not has_new_control_sample:
            return

        ceiling = self._predictive_charge_ceiling()
        physical_base_load = (
            sensor_filtered - measured if measured is not None else sensor_filtered
        )
        trigger = max(float(self.deadband), 50.0)
        emergency = physical_base_load > ChargeDischargeController._grid_import_cap_w(self) + trigger
        peak = self.capacity_protection_enabled and physical_base_load > ceiling + trigger
        if emergency or peak:
            # Both read the real meter, excluded devices included (#949).
            peak_requested = max(0.0, physical_base_load - ceiling) if peak else 0.0
            emergency_requested = (
                max(0.0, physical_base_load - ChargeDischargeController._grid_import_cap_w(self))
                if emergency else 0.0
            )
            requested = max(peak_requested, emergency_requested)
            available = self._get_available_batteries(
                is_charging=False, protection_discharge=True
            )
            capacity = self._effective_system_capacity(available, is_charging=False)
            requested = min(requested, capacity)
            selected = self._power_distribution._select_batteries_for_operation(
                requested, available, is_charging=False
            )
            allocation = self._power_distribution._distribute_power_by_limits(
                requested, selected, is_charging=False
            )
            allocated = sum(allocation.values())
            for coordinator in self.coordinators:
                power = allocation.get(coordinator, 0)
                await self._set_battery_power(
                    coordinator, 0, power,
                    # The cap overrides policy, never physics or the user.
                    ignore_discharge_blockers=POLICY_DISCHARGE_BLOCKERS,
                )
            self._predictive_protection_command_w = allocated
            self._predictive_protection_reason = "emergency" if emergency else "peak_shaving"
            self._predictive_demand_state = (
                "emergency_discharge" if emergency else "peak_shaving"
            )
            self.previous_power = 0
            self._set_predictive_protection_status(
                bool(peak or emergency), self._predictive_protection_reason,
                estimated_house_load=round(physical_base_load),
            )
            return

        # Do not restart on a single near-limit reading.  First command idle,
        # wait for its measured effect, then require two headroom samples.
        if state in {"peak_shaving", "emergency_discharge"}:
            for coordinator in self.coordinators:
                if not ChargeDischargeController._is_battery_manual_owned(coordinator):
                    await self._set_battery_power(coordinator, 0, 0)
            self._predictive_demand_state = "settling_after_discharge"
            self._predictive_demand_transition_monotonic = time.monotonic()
            self._predictive_demand_fresh_samples = 0
            self._predictive_protection_command_w = 0.0
            self.previous_power = 0
            self._set_predictive_protection_status(False, "settling")
            return

        resume_threshold = ceiling - max(200.0, 2.0 * float(self.deadband))
        if sensor_filtered <= resume_threshold and has_new_control_sample:
            self._predictive_demand_recovery_samples += 1
        elif has_new_control_sample:
            self._predictive_demand_recovery_samples = 0
        if not allow_charge_resume:
            self._set_predictive_protection_status(False, "idle")
            return
        if self._predictive_demand_recovery_samples >= 2:
            physical_base_load = (
                sensor_filtered - measured if measured is not None else sensor_filtered
            )
            self._reset_predictive_demand_runtime()
            # _reset_predictive_demand_runtime clears transient protection state;
            # preserve a calculated positive request for the next cycle. This
            # re-enters from measured headroom, not from the battery rail.
            self._predictive_resume_charge_power = max(
                0.0,
                ceiling - physical_base_load - max(float(self.deadband), 50.0),
            )
            self._grid_charging_initialized = False
            self.previous_power = 0
            self.previous_error = 0
            self.derivative_filtered = 0.0
            self.first_execution = True
            _LOGGER.info("Predictive: stable headroom recovered; resuming charge")

    def _grid_charge_ready(self, source: str) -> bool:
        """Whether the autonomous batteries let a grid charge run (see the manager)."""
        manager = getattr(self, "_autonomous_mode_mgr", None)
        return manager is None or bool(manager.grid_charge_ready(source))

    async def _handle_predictive_grid_charging(self):
        """
        Handle predictive grid charging mode.

        Target: regulate grid import toward the predictive ceiling while keeping
        the battery in a positive charging state. A confirmed hard overload still
        hands control to demand protection.
        """
        if not ChargeDischargeController._grid_charge_ready(self, "predictive"):
            # Before the meter sample is consumed: normal control runs on it.
            self._grid_charge_waiting = True
            self._grid_charging_initialized = False
            return

        consumption_state = self.hass.states.get(self.consumption_sensor)
        sensor_raw = self._apply_meter_transform(consumption_state)
        if sensor_raw is None:
            self._log_consumption_sensor_issue(consumption_state)
            return
        self._consumption_sensor_issue = None

        # Cadence-independent time bases (this loop runs event-driven too). The stored
        # timestamp is shared with the main loop; exactly one of the two runs per cycle.
        sensor_report_time, sensor_elapsed_s, is_stale = self._track_sensor_report(
            consumption_state, sensor_raw
        )
        has_new_control_sample = getattr(self, "_control_sample_is_new", True)
        has_fresh_publication = not is_stale
        if is_stale:
            self._stale_cycles = getattr(self, "_stale_cycles", 0) + 1
        else:
            self._stale_cycles = 0
        base_dt = sensor_elapsed_s if (sensor_elapsed_s and sensor_elapsed_s > 0) else self.dt
        real_dt = max(1.0, min(base_dt, 30.0))
        scale_dt = max(0.1, min(base_dt, 30.0))

        # Apply sensor filtering (shared time-constant EMA).
        sensor_filtered = self._filter_grid_sample(
            sensor_raw, 0.0 if not has_new_control_sample else sensor_elapsed_s
        )
        sensor_within_stale_tolerance = (
            sensor_report_time is None
            or self._sensor_is_within_stale_tolerance(sensor_report_time)
        )

        charge_blocked = self.is_charge_blocked()
        if getattr(self, "_predictive_charge_suspended_for_demand", False):
            await self._handle_predictive_demand_protection(
                sensor_filtered=sensor_filtered,
                # Settling needs distinct meter publications, not distinct
                # numeric values. A stable 3 kW value reported twice is the
                # evidence required to distinguish a settled overload from a
                # stale command-inclusive sample; a timer-only repeat is not.
                has_new_control_sample=not is_stale,
                allow_charge_resume=not charge_blocked,
                sensor_within_stale_tolerance=sensor_within_stale_tolerance,
            )
            return
        if charge_blocked:
            _LOGGER.debug(
                "Predictive charging paused by charge blockers: %s",
                ", ".join(self.get_charge_blockers().keys()),
            )
            await self._suspend_predictive_grid_charging_for_demand(
                grid_power=sensor_filtered,
                target_power=self._predictive_charge_ceiling(),
                reason="explicit_charge_block",
            )
            return
        
        # Establish the typed per-battery ceiling before availability is
        # evaluated.  This prevents a battery that already reached its
        # opportunistic target from receiving even the first control-cycle
        # command while another battery still needs charge.
        if (
            not self._grid_charging_initialized
            or self._predictive_charge_target_soc is None
        ):
            self._predictive_charge_target_soc = self._compute_predictive_target_soc()

        # Get available batteries (respecting the active target and max_soc)
        available_batteries = self._get_available_batteries(is_charging=True)
        if not available_batteries:
            # An empty pool only means "target reached" when no automatic
            # battery is merely out of comms. A battery that is unreachable or
            # excluded as non-responsive (e.g. EMS V150 stalls, #623) may still
            # need charge: hold the slot and re-initialise when it returns.
            comm_down = [
                c.name
                for c in self.coordinators
                if not getattr(c, CONF_BATTERY_MANUAL_MODE_ENABLED, False)
                and can_take_setpoint(c)
                and not c.rs485_user_disabled
                and (
                    c.data is None
                    or not c.is_available
                    or self._non_responsive.is_excluded(c)
                )
            ]
            if comm_down:
                _LOGGER.debug(
                    "Predictive charging held: no battery available, waiting for %s",
                    ", ".join(comm_down),
                )
                self._grid_charging_initialized = False
                return
            _LOGGER.info(
                "Predictive charging complete: all batteries reached their active SOC target"
            )
            self.grid_charging_active = False
            self._grid_charging_initialized = False
            self.first_execution = True
            return
        
        # Calculate max available charging power from batteries
        max_battery_charge = self._effective_system_capacity(
            available_batteries,
            is_charging=True,
        )
        minimum_charge_power = self._predictive_min_charge_power(
            available_batteries,
            max_battery_charge,
        )
        
        # Capacity protection supplies the predictive regulation target. A normal
        # target overshoot is handled by the incremental PD; only a confirmed
        # hard overload below enters the demand-protection state machine.
        # ERROR: target - sensor_actual (INVERTED for predictive mode)
        # Positive error = importing LESS than target → increase charging
        # Negative error = importing MORE than target → reduce charging
        
        target_power = self._predictive_charge_ceiling()
        error = target_power - sensor_filtered  # INVERTED: target - sensor
        
        # PD Control with modified target
        if not self._grid_charging_initialized:
            # Initialize for grid charging mode (first time entering). A
            # legitimate return from hard protection may provide a calculated
            # resume power; only a fresh slot with no such context starts at
            # the available maximum.
            self.previous_error = error
            self.derivative_filtered = 0.0  # drop any derivative carried from the main loop
            # Timer passes no longer clear it, so a slot must not inherit it.
            self._predictive_hard_limit_samples = 0
            self._predictive_slot_start_monotonic = 0.0
            self._predictive_floor_released = False
            resume_charge = getattr(self, "_predictive_resume_charge_power", None)
            if resume_charge is not None:
                try:
                    resume_charge = max(0.0, float(resume_charge))
                except (TypeError, ValueError):
                    resume_charge = 0.0
                initial_charge = min(
                    max_battery_charge,
                    max(minimum_charge_power, resume_charge),
                )
                self._predictive_resume_charge_power = None
                initialization_reason = "calculated resume"
            else:
                # Start with the headroom the house leaves under the ceiling,
                # not the whole ceiling on top of the house (#683). Battery
                # power is + charge / - discharge, so grid - battery is the
                # house; without telemetry the grid reading is the estimate.
                measured = self._measured_battery_power()
                house = (
                    sensor_filtered - measured
                    if measured is not None
                    else sensor_filtered
                )
                headroom = max(0.0, target_power - house)
                initial_charge = min(
                    max_battery_charge, max(minimum_charge_power, headroom)
                )
                initialization_reason = "new slot"
                self._predictive_slot_start_monotonic = time.monotonic()
            self.previous_power = -initial_charge
            self._predictive_surplus_power = 0.0
            self._grid_charging_initialized = True
            self.first_execution = False  # Mark as initialized to avoid conflicts
            _LOGGER.info(
                "Initialized predictive charging: target=%dW, initial_charge=%dW (%s)",
                target_power,
                abs(self.previous_power),
                initialization_reason,
            )
        
        slot_start = getattr(self, "_predictive_slot_start_monotonic", 0.0)
        if slot_start and (
            time.monotonic() - slot_start < self._predictive_demand_settle_window_s()
        ):
            # Meter samples right after the first command still show the load
            # without it; do not integrate PD against them (#683).
            has_new_control_sample_for_pd = False
        else:
            has_new_control_sample_for_pd = has_new_control_sample
        if not has_new_control_sample_for_pd:
            # A stale-safety pass may still clamp the existing order to the
            # currently available capacity, but it must not integrate P or D.
            P = 0.0
            D = 0.0
            pd_adjustment = 0.0
            new_power_raw = self.previous_power
        else:
            # Calculate derivative over real elapsed time, low-pass filtered (see main loop).
            error_derivative_raw = (error - self.previous_error) / real_dt
            d_alpha = real_dt / (self.derivative_tau + real_dt)
            self.derivative_filtered += d_alpha * (error_derivative_raw - self.derivative_filtered)

            # PD terms. P is applied incrementally (integral action), so scale it by elapsed
            # time normalized to the nominal dt to keep tuning cadence-independent. Cap the
            # multiplier to the discrete stability bound (kp * ratio <= 1) so a slow sensor's
            # large elapsed value can't apply an open-loop step that oscillates rail-to-rail.
            p_scale = scale_dt / self.dt
            if self.kp > 0:
                p_scale = min(p_scale, max(1.0, 1.0 / self.kp))
            P = self.kp * error * p_scale
            D = self.kd * self.derivative_filtered
            pd_adjustment = P + D

            # Calculate new charging power (incremental)
            # If error > 0 (importing too little) -> increase charging (adjustment is positive -> previous_power becomes more negative)
            # If error < 0 (importing too much) -> reduce charging (adjustment is negative -> previous_power becomes less negative)
            new_power_raw = self.previous_power - pd_adjustment
        
        # Apply rate limiter (per-cycle cap scaled to a constant W/s under variable cadence)
        max_change = self.max_power_change_per_cycle * (scale_dt / self.dt)
        power_change = new_power_raw - self.previous_power
        if abs(power_change) > max_change:
            sign = 1 if power_change > 0 else -1
            clamped_change = sign * max_change
            new_power = self.previous_power + clamped_change
            _LOGGER.debug("Predictive: Rate limiter active (change: %.1fW → %.1fW)",
                        power_change, new_power - self.previous_power)
        else:
            new_power = new_power_raw
        
        # The configured ceiling is a regulation target, not an immediate idle
        # trigger. A normal overshoot continues through the incremental PD and
        # is kept at a positive charge floor below. Only a substantial physical
        # overload confirmed by fresh samples enters hard demand protection.
        if self._predictive_hard_limit_confirmed(
            sensor_filtered=sensor_filtered,
            target_power=target_power,
            has_fresh_publication=has_fresh_publication,
            sensor_within_stale_tolerance=sensor_within_stale_tolerance,
        ):
            await self._suspend_predictive_grid_charging_for_demand(
                grid_power=sensor_filtered,
                target_power=target_power,
                reason="confirmed_hard_limit",
            )
            return

        # A numerically unchanged publication must not integrate P/D again, but
        # it is independent fresh evidence for hard-limit confirmation. While a
        # confirmation streak is active, re-assert the current positive charge
        # command; otherwise keep the existing no-op behavior for repeated values.
        if not has_new_control_sample and sensor_within_stale_tolerance:
            if (
                getattr(self, "_predictive_hard_limit_samples", 0) == 0
                or not has_fresh_publication
            ):
                _LOGGER.debug(
                    "Predictive charging: meter publication has no new transformed "
                    "value; maintaining last command %.1fW",
                    self.previous_power,
                )
                if self._phase_power_limiter.enabled:
                    self._phase_power_limiter.keep_last_orders()
                return
            _LOGGER.debug(
                "Predictive charging: fresh unchanged overload publication; "
                "maintaining positive charge while hard-limit confirmation continues"
            )

        # Clamp normal predictive output to a positive charge floor. The
        # internal sign remains negative for charging; _set_battery_power below
        # receives the positive magnitude. Re-apply the rate limit to the floor
        # so a zero-crossing cannot create a larger reverse step than the PD
        # limiter permits.
        floor_trigger = max(float(self.deadband), 50.0)
        if (
            getattr(self, "_predictive_floor_released", False)
            and has_fresh_publication
            and sensor_within_stale_tolerance
            and sensor_filtered <= target_power - minimum_charge_power + floor_trigger
        ):
            # Back under the ceiling by enough for the floor to fit again.
            self._predictive_floor_released = False
        elif sensor_filtered > target_power + floor_trigger:
            self._predictive_floor_released = True

        if minimum_charge_power <= 0:
            new_power = 0.0
        elif (
            getattr(self, "_predictive_floor_released", False)
            and new_power > -minimum_charge_power
        ):
            # Already above the ceiling: the floor only adds import (#683).
            # Walk down to idle within the rate limit, never into discharge.
            new_power = min(0.0, self.previous_power + max_change)
        elif new_power > -minimum_charge_power:
            # A reduction of internal predictive charge moves the negative
            # value towards zero.  Use the positive-direction ramp boundary
            # and keep the result no closer to zero than the charge floor;
            # subtracting max_change here would move farther into charge and
            # then let the floor clamp create a full-size step to the minimum.
            ramp_floor = self.previous_power + max_change
            limited_floor = min(-minimum_charge_power, ramp_floor)
            if limited_floor != new_power:
                _LOGGER.debug(
                    "Predictive: keeping positive charge floor %.1fW "
                    "after PD zero crossing (internal %.1fW -> %.1fW)",
                    abs(limited_floor),
                    new_power,
                    limited_floor,
                )
            new_power = limited_floor

        # Clamp to battery limits (negative = charging)
        if new_power < -max_battery_charge:
            _LOGGER.debug("Predictive: Clamping charge to max available: %dW", max_battery_charge)
            new_power = -max_battery_charge
        
        _LOGGER.debug(
            "Predictive Grid Charging: Grid=%.1fW, Target=%dW, Error=%.1fW, P=%.1fW, D=%.1fW, "
            "Adjustment=%.1fW, PrevPower=%.1fW, NewCharge=%dW",
            sensor_filtered, target_power, error, P, D, pd_adjustment, self.previous_power, abs(new_power)
        )

        # Select batteries via load sharing, then distribute power
        selected_batteries = self._power_distribution._select_batteries_for_operation(abs(new_power), available_batteries, is_charging=True)
        power_allocation = self._power_distribution._distribute_power_by_limits(abs(new_power), selected_batteries, is_charging=True)

        total_allocated = sum(power_allocation.values())
        _LOGGER.debug("Predictive: Setting charge to %dW total across %d batteries: %s",
                    total_allocated, len([c for c, p in power_allocation.items() if p > 0]),
                    {c.name: p for c, p in power_allocation.items()})

        # Write every battery retained by the phase-capped distribution plan.
        allocated_batteries = {
            coordinator
            for coordinator, power in power_allocation.items()
            if power > 0
        }
        for coordinator, power in power_allocation.items():
            if power <= 0:
                continue
            await self._set_battery_power(coordinator, power, 0)

        # Issue #470: a battery past its predictive target may still absorb
        # measured export up to its normal ceiling. Only the predictive target
        # is relaxed (every other blocker and ceiling still applies) and the
        # command walks down on import, so it never draws grid energy.
        surplus_batteries = [
            coordinator
            for coordinator in self._get_available_batteries(
                is_charging=True, ignore_predictive_target=True
            )
            if coordinator not in available_batteries
        ]
        surplus_power = 0.0
        if surplus_batteries:
            surplus_power = getattr(self, "_predictive_surplus_power", 0.0)
            if has_new_control_sample_for_pd:
                surplus_power += min(-self.kp * sensor_filtered * p_scale, max_change)
            surplus_power = max(0.0, min(
                surplus_power,
                self._effective_system_capacity(surplus_batteries, is_charging=True),
            ))
            if surplus_power < self.deadband:
                surplus_power = 0.0
            surplus_allocation = self._power_distribution._distribute_power_by_limits(
                surplus_power,
                self._power_distribution.select_for_surplus(surplus_power, surplus_batteries),
                is_charging=True,
            )
            for coordinator, power in surplus_allocation.items():
                if power <= 0:
                    continue
                allocated_batteries.add(coordinator)
                await self._set_battery_power(coordinator, power, 0)
            if surplus_power > 0:
                _LOGGER.info(
                    "Predictive: absorbing %.0fW solar surplus on batteries past "
                    "their predictive target: %s",
                    surplus_power,
                    {c.name: p for c, p in surplus_allocation.items()},
                )
        self._predictive_surplus_power = surplus_power

        # Set all other batteries to 0 (non-available + available-but-not-selected)
        for coordinator in self.coordinators:
            if coordinator not in allocated_batteries:
                await self._set_battery_power(coordinator, 0, 0)
        
        # Update state
        self.previous_power = (
            -total_allocated
            if self._phase_power_limiter.enabled
            else new_power
        )
        self.previous_error = error
        self.previous_sensor = sensor_filtered

    def _log_power_command_plan(
        self,
        *,
        phase: str,
        grid_w: float,
        target_w: float,
        previous_power_w: float,
        requested_power_w: float,
        is_charging: bool,
        available_batteries: list,
        selected_batteries: list,
        power_allocation: dict,
        operation_restricted: bool = False,
    ) -> None:
        """Log one compact control decision before per-battery writes."""
        mode = "charge" if is_charging else ("discharge" if requested_power_w < 0 else "idle")
        selected_names = [coordinator.name for coordinator in selected_batteries]
        allocation = {
            coordinator.name: int(power)
            for coordinator, power in power_allocation.items()
        }
        charge_blocks = self._format_blockers_for_log(self.get_charge_blockers())
        discharge_blocks = self._format_blockers_for_log(self.get_discharge_blockers())
        setpoints = self._format_setpoint_summary_for_log()

        _LOGGER.debug(
            "Power plan [%s]: mode=%s grid=%.1fW target=%.1fW error=%.1fW "
            "prev=%.1fW request=%.1fW allocated=%dW available=%d selected=%s "
            "allocation=%s restricted=%s charge_blocks=%s discharge_blocks=%s setpoints=%s",
            phase,
            mode,
            grid_w,
            target_w,
            grid_w - target_w,
            previous_power_w,
            requested_power_w,
            sum(allocation.values()),
            len(available_batteries),
            selected_names,
            allocation,
            operation_restricted,
            charge_blocks,
            discharge_blocks,
            setpoints,
        )

    def _log_low_power_delivery(
        self,
        coordinator: MarstekVenusDataUpdateCoordinator,
        *,
        command: str,
        commanded_power: float,
        actual_power: float,
    ) -> None:
        """Log a compact diagnostic when ACK succeeds but delivered power is low."""
        data = coordinator.data or {}
        actual_abs = abs(actual_power)
        threshold = max(25.0, commanded_power * 0.10)

        if commanded_power < 100 or actual_abs >= threshold:
            return

        _LOGGER.debug(
            "[%s] Power delivery low: command=%s commanded=%dW actual=%dW "
            "threshold=%.0fW soc=%s%% min_soc=%d%% max_soc=%d%% inverter=%s",
            coordinator.name,
            command,
            int(commanded_power),
            actual_power,
            threshold,
            data.get("battery_soc"),
            coordinator.min_soc,
            coordinator.max_soc,
            data.get("inverter_state"),
        )

    async def _apply_software_manual_setpoints(self, global_mode: bool = True) -> None:
        """Assert the per-battery manual setpoint for drivers without manual
        registers (Zendure/Anker) while global or individual manual mode is active.

        Register-based batteries (Marstek) are driven by the user's own register
        writes; they are only re-asserted when the polled direction no longer
        matches the stored intent (a V150 v3 drops forced mode to None/0 W during
        a Modbus stall, issue #477). Charge/Discharge setpoints of software
        drivers are re-asserted every cycle; _set_battery_power's
        skip-if-unchanged guard avoids redundant writes.

        Idle (None) does not reassert 0 W: Manual Mode turn-on already idles
        once, and reasserting would force Anker Third-Party Control every cycle
        — fighting Solix app modes the user may select while paused.

        A software manual charge is still held under the grid import cap
        (#506): the allowed power is worked out again every cycle from the
        stored setpoint, which itself is never lowered. Manual discharge is
        never forced. ponytail: register batteries (Marstek) are driven by the
        user's own register writes, which the integration does not hold a copy
        of, so their manual charge is not clamped.
        """
        manual = [
            coordinator for coordinator in self.coordinators
            if can_take_setpoint(coordinator)
            and (
                global_mode
                or getattr(coordinator, CONF_BATTERY_MANUAL_MODE_ENABLED, False)
            )
        ]
        allowance = ChargeDischargeController._manual_charge_allowance(
            self, [c for c in manual if c.needs_software_manual_control]
        )
        for coordinator in manual:
            # Raw flag: a calibrating battery is manual-owned but has no manual
            # setpoint to assert.
            individual_mode = bool(
                getattr(coordinator, CONF_BATTERY_MANUAL_MODE_ENABLED, False)
            )
            if not coordinator.needs_software_manual_control:
                await self._reassert_register_manual_intent(coordinator)
                continue
            mode = coordinator.manual_force_mode
            charge_w = coordinator.manual_set_charge_power
            if mode == "Charge" and allowance is not None:
                charge_w = min(charge_w, allowance)
                allowance -= charge_w
            owner = "battery_manual" if individual_mode else "automatic"
            if mode == "Charge":
                kwargs = {"bypass_blockers": True}
                if individual_mode:
                    kwargs["owner"] = owner
                await self._set_battery_power(coordinator, charge_w, 0, **kwargs)
            elif mode == "Discharge":
                kwargs = {"bypass_blockers": True}
                if individual_mode:
                    kwargs["owner"] = owner
                await self._set_battery_power(
                    coordinator, 0, coordinator.manual_set_discharge_power, **kwargs
                )
            else:
                # Idle: leave device alone (no 0 W reassert / no mode force).
                self._last_commanded_net_sign[coordinator] = None

    def _manual_charge_allowance(self, manual: list) -> float | None:
        """Grid charge the given manual batteries may draw under the import cap.

        Marginal model, like the automatic charge clamp: the meter minus what
        these batteries charge now is the rest of the house (other manual
        batteries included). None when there is no cap or no meter reading.
        """
        cap = ChargeDischargeController._grid_charge_cap_w(self)
        if float(getattr(self, "max_contracted_power", 0) or 0) <= 0 or not manual:
            return None
        grid = self._apply_meter_transform(self.hass.states.get(self.consumption_sensor))
        if grid is None:
            return None
        charging = 0.0
        for coordinator in manual:
            power = self._coordinator_delivered_power(coordinator)
            if power is None:
                power = self._manual_battery_commanded_power(coordinator)
            charging += max(0.0, float(power or 0.0))
        return max(0.0, cap - grid + charging)

    @staticmethod
    async def _reassert_register_manual_intent(coordinator) -> None:
        """Rewrite a register battery's manual Charge/Discharge if it slipped.

        Only the direction is compared, not the watts: apply_power clamps to the
        live ceiling, so a watt comparison could rewrite forever. Idle intent is
        never asserted, and a battery the user handed back to its app (RS485 off)
        or that is unreachable is left alone.
        """
        mode = coordinator.manual_force_mode
        if mode == "Charge":
            intended = int(coordinator.manual_set_charge_power)
        elif mode == "Discharge":
            intended = -int(coordinator.manual_set_discharge_power)
        else:
            return
        if (
            intended == 0
            or not coordinator.is_available
            or coordinator.rs485_user_disabled
        ):
            return
        current = coordinator.driver.net_power_from_data(coordinator.data or {})
        if current is None or (current != 0 and (current > 0) == (intended > 0)):
            return
        # A battery that keeps refusing must not hog the v3 single TCP slot.
        now = time.monotonic()
        if now - getattr(coordinator, "_manual_reassert_ts", 0.0) < 30:
            return
        coordinator._manual_reassert_ts = now
        _LOGGER.warning(
            "[%s] Manual %s %dW lost on the battery (reads %dW) - re-asserting",
            coordinator.name, mode, abs(intended), current,
        )
        await coordinator.apply_power(intended)

    async def _set_battery_power(
        self,
        coordinator: MarstekVenusDataUpdateCoordinator,
        charge_power: float,
        discharge_power: float,
        ignore_charge_blockers: set[str] | None = None,
        ignore_discharge_blockers: set[str] | None = None,
        bypass_blockers: bool = False,
        force_write: bool = False,
        preserve_non_responsive_episode: bool = False,
        owner: str = "automatic",
    ) -> bool:
        """Set charge/discharge power for a single battery with ACK verification.

        ``force_write`` bypasses the bus-load skip-write so the command is always
        written, even when the battery's set-points already match — used by the
        non-responsive recovery to re-pin a battery that has slipped its control.

        ``preserve_non_responsive_episode`` marks the recovery path's internal
        standby write. It must not turn the following discharge command into a
        new episode that clears the existing failure count and wake budget.

        Returns True if command was acknowledged, False otherwise.
        """
        # First, and deliberately not conditioned on ``owner``: a battery that
        # accepts no power command must never be written to by any caller, for
        # any reason, including an idle 0 W. Every other guard below answers
        # "not right now"; this one answers "there is nothing to write to".
        if not can_take_setpoint(coordinator):
            _LOGGER.debug(
                "[%s] Skipping power write - this battery accepts no power command",
                getattr(coordinator, "name", coordinator),
            )
            return False

        if owner == "automatic" and ChargeDischargeController._is_battery_manual_owned(
            coordinator
        ):
            _LOGGER.debug(
                "[%s] Skipping automatic power write - individual manual mode owns this battery",
                getattr(coordinator, "name", coordinator),
            )
            return False

        if owner == "automatic" and coordinator is ChargeDischargeController._offgrid_former(self):
            # It is the island's slack bus: its power is whatever the rest leaves.
            return False

        # Skip if battery is unreachable
        if not coordinator.is_available:
            _LOGGER.debug(
                "[%s] Skipping power write - battery unreachable (failures: %d)",
                coordinator.name, coordinator._consecutive_failures
            )
            return False

        # Skip if backup function is active (battery manages itself autonomously)
        if self._is_backup_function_active(coordinator):
            _LOGGER.debug(
                "[%s] Skipping power write - backup function is active",
                coordinator.name
            )
            return False

        # Skip if the user disabled RS485 control (battery driven by the official
        # app / its own logic — must stay out of all PD power writes).
        if coordinator.rs485_user_disabled:
            _LOGGER.debug(
                "[%s] Skipping power write - RS485 control disabled by user",
                coordinator.name
            )
            return False

        # Skip if a manual time slot already commanded this coord this cycle.
        if owner == "automatic" and self._is_manual_slot_owned(coordinator):
            _LOGGER.debug(
                "[%s] Skipping power write - manual time slot owns this battery",
                coordinator.name
            )
            return False

        # Enforce the live per-battery ceilings at the final controller write
        # boundary too. Most automatic paths are already allocated below these
        # limits, but software-manual and recovery paths deliberately bypass
        # normal blockers and can otherwise carry an old/persisted setpoint.
        try:
            charge_limit = max(
                0,
                int(
                    getattr(
                        coordinator,
                        "effective_max_charge_power",
                        coordinator.max_charge_power,
                    )
                ),
            )
            discharge_limit = max(
                0,
                int(
                    getattr(
                        coordinator,
                        "effective_max_discharge_power",
                        coordinator.max_discharge_power,
                    )
                ),
            )
            original_charge_power = charge_power
            original_discharge_power = discharge_power
            charge_power = min(charge_power, charge_limit)
            discharge_power = min(discharge_power, discharge_limit)
            if (
                charge_power != original_charge_power
                or discharge_power != original_discharge_power
            ):
                _LOGGER.debug(
                    "[%s] Power command capped to configured limits: charge=%.0fW "
                    "discharge=%.0fW (limits: %dW/%dW)",
                    coordinator.name,
                    charge_power,
                    discharge_power,
                    charge_limit,
                    discharge_limit,
                )
        except (AttributeError, TypeError, ValueError):
            # Lightweight third-party/test coordinators may not expose the
            # optional live limits; the driver still enforces its hardware cap.
            pass

        if bypass_blockers:
            charge_blockers = {}
            discharge_blockers = {}
        else:
            if charge_power > 0:
                charge_blockers = self.get_charge_blockers(coordinator)
                if ignore_charge_blockers:
                    charge_blockers = {
                        source: block
                        for source, block in charge_blockers.items()
                        if source not in ignore_charge_blockers
                    }
            else:
                charge_blockers = {}

            if discharge_power > 0:
                discharge_blockers = self.get_discharge_blockers(coordinator)
                if ignore_discharge_blockers:
                    discharge_blockers = {
                        source: block
                        for source, block in discharge_blockers.items()
                        if source not in ignore_discharge_blockers
                    }
            else:
                discharge_blockers = {}

        if charge_power > 0 and charge_blockers:
            _LOGGER.debug(
                "[%s] Charge command suppressed by blockers: %s",
                coordinator.name,
                ", ".join(charge_blockers.keys()),
            )
            charge_power = 0

        if discharge_power > 0 and discharge_blockers:
            _LOGGER.debug(
                "[%s] Discharge command suppressed by blockers: %s",
                coordinator.name,
                ", ".join(discharge_blockers.keys()),
            )
            discharge_power = 0

        # Clear any legacy balance hold that may have been restored from storage.
        if not bypass_blockers and coordinator.balance_hold and discharge_power > 0:
            _LOGGER.debug("[%s] Legacy balance hold active - discharge suppressed", coordinator.name)
            discharge_power = 0

        # Last automatic guard: active-balance, predictive stop/restart and
        # other specialized routes all converge here.  The normal distributor
        # registers its full allocation as a plan, so this check cannot consume
        # the phase budget twice; direct automatic commands are capped against
        # the other batteries' current orders.
        phase_limiter = getattr(self, "_phase_power_limiter", None)
        if owner == "automatic" and phase_limiter is not None and phase_limiter.enabled:
            charge_power, discharge_power = phase_limiter.limit_single_command(
                coordinator,
                charge_power,
                discharge_power,
            )

        # Determine expected force mode (used in log messages below)
        if charge_power > 0:
            expected_force_mode = 1  # Charge
        elif discharge_power > 0:
            expected_force_mode = 2  # Discharge
        else:
            expected_force_mode = 0  # None

        # Translate the control decision into one signed net power for the
        # brand-agnostic driver: +charge / -discharge / 0 = idle. charge_power and
        # discharge_power are mutually exclusive here, so the sign maps 1:1 to
        # expected_force_mode.
        if charge_power > 0:
            net_power = int(charge_power)
        elif discharge_power > 0:
            net_power = -int(discharge_power)
        else:
            net_power = 0

        # Engage-grace bookkeeping: stamp the moment either commanded direction
        # starts so non-delivery detection below can give a slow inverter time to
        # engage before judging it. Done before the skip-write short-circuit so
        # the flip is seen even on a cycle that skips the write, and the tracker is
        # reset so a stale count from a prior session cannot carry over.
        net_sign = 1 if net_power > 0 else -1 if net_power < 0 else 0
        if (
            not preserve_non_responsive_episode
            and net_sign == 1
            and self._last_commanded_net_sign.get(coordinator) != 1
        ):
            self._charge_engage_started[coordinator] = dt_util.utcnow()
            # A stale taper timestamp from a prior charge session must not
            # survive into this one: a battery that tapered near 100% SOC,
            # then idled/discharged for a while (still reporting SOC >= the
            # taper floor) before charging again would otherwise walk straight
            # into "past the grace" on the very first low-power reading of the
            # new session.
            self._high_soc_taper_started.pop(coordinator, None)
            self._non_responsive.clear(coordinator, delivering=False)
        if (
            not preserve_non_responsive_episode
            and net_sign == -1
            and self._last_commanded_net_sign.get(coordinator) != -1
        ):
            self._discharge_engage_started[coordinator] = dt_util.utcnow()
            self._non_responsive.clear(coordinator, delivering=False)
            coordinator._low_soc_refusal_started = None
            coordinator._low_soc_standby_wake_done = False
        # A large step up within the same direction restarts only its engage
        # clock: the battery was following the smaller command and needs time to
        # ramp. The non-responsive episode, the taper clock and the low-SOC
        # refusal clock carry on, so a stall that outlasts the grace still counts.
        if (
            not preserve_non_responsive_episode
            and net_sign != 0
            and self._last_commanded_net_sign.get(coordinator) == net_sign
        ):
            is_charge = net_sign == 1
            previous_command = getattr(
                coordinator,
                "commanded_charge_power" if is_charge else "commanded_discharge_power",
                0,
            ) or 0
            previous_power = (coordinator.data or {}).get("battery_power")
            if (
                previous_command > 0
                and abs(net_power) >= ENGAGE_GRACE_STEP_FACTOR * previous_command
                and previous_power is not None
                and _delivered_toward(
                    coordinator.data, float(previous_power), is_charge=is_charge
                ) >= 0.10 * previous_command
            ):
                engage_times = (
                    self._charge_engage_started
                    if is_charge
                    else self._discharge_engage_started
                )
                engage_times[coordinator] = dt_util.utcnow()
                _LOGGER.debug(
                    "[%s] %s command stepped up %dW -> %dW — restarting the "
                    "engage grace",
                    coordinator.name, "Charge" if is_charge else "Discharge",
                    previous_command, abs(net_power),
                )
        # Mirror stamp for the opposite transition: a flip from a move into idle
        # starts the ramp-down grace for the idle-runaway judgment below. A
        # battery idle from the start (no prior commanded move) gets no grace —
        # there is no ramp-down to wait out, and a genuine runaway found at
        # startup (the original #434 case) should trip immediately.
        if (
            not preserve_non_responsive_episode
            and net_sign == 0
            and self._last_commanded_net_sign.get(coordinator, 0) != 0
        ):
            self._idle_commanded_started[coordinator] = dt_util.utcnow()
        if not preserve_non_responsive_episode:
            self._last_commanded_net_sign[coordinator] = net_sign
        if net_sign != 0:
            # Commanding a move ends any idle-runaway episode.
            self._idle_runaway_handled.pop(coordinator, None)

        # Record the live commanded setpoint so the manual sliders / force_mode
        # select can mirror it (parity with the Marstek register entities).
        # Done before the skip-write short-circuit so it tracks intent even when
        # the battery is already in the commanded state.
        coordinator.commanded_charge_power = net_power if net_power > 0 else 0
        coordinator.commanded_discharge_power = -net_power if net_power < 0 else 0
        ChargeDischargeController._time_power_order(self, coordinator, net_power, owner)

        # Bus-load reduction: skip the atomic write+readback when the battery is
        # already in the commanded state. coordinator.driver.net_power_from_data()
        # derives the current net from brand-native telemetry keys (Marstek:
        # force_mode + set_charge/discharge_power; Zendure: ac_mode +
        # input/output_limit), which coordinator.data keeps fresh via polling and
        # write readbacks. External writers and BMS reverts self-correct on the
        # next poll.
        #
        # For a move command we additionally require the battery to actually be
        # delivering in the requested direction (polled battery_power within the
        # same 10% tolerance the non-responsive tracker uses). If a battery silently
        # stops while its set-points still match (the v3 non-responsive failure
        # mode), delivery drops and we fall through to a real write so the tracker
        # keeps seeing it.
        data = coordinator.data or {}
        readback_latency_s = getattr(
            coordinator.capabilities, "readback_latency_s", None
        )
        if readback_latency_s is None:
            readback_latency_s = coordinator.capabilities.actuator_latency_s
        hot_path_readback = (
            readback_latency_s <= HOT_PATH_READBACK_MAX_LATENCY_S
        )
        current_net = coordinator.driver.net_power_from_data(data)
        if not force_write and current_net is not None and current_net == net_power:
            skip_write = True
            if net_power == 0:
                # Commanded idle but the battery is actually discharging means it
                # has slipped out of RS485 forced mode into its own internal logic
                # (a v3 reverts to its app mode and can export to grid this way —
                # issue #434). The matching standby set-points are not trustworthy:
                # fall through to a real standby write so the battery is pinned back
                # to idle instead of running free.
                #
                # Only a *discharge* (export) is a runaway. Charging while idle is
                # harmless — on a DC-coupled vA/vD the battery_power register lumps
                # in the DC PV feeding the bus (see BATTERY_CELL_POWER_SENSOR_
                # DEFINITIONS), so a unit resting at idle while absorbing its own
                # solar reads positive; forcing standby there would dump that PV to
                # grid. Sign: + charge / - discharge.
                batt_power = data.get("battery_power")
                # Ramp-down grace: right after a discharge→idle flip the
                # set-points already read standby while battery_power telemetry
                # still shows the old discharge (actuator settle + poll grain).
                # Judging runaway there re-asserts RS485 on every ordinary
                # transition — suppress until the grace expires.
                idle_cmd_at = self._idle_commanded_started.get(coordinator)
                in_rampdown_grace = (
                    idle_cmd_at is not None
                    and (dt_util.utcnow() - idle_cmd_at).total_seconds()
                    < IDLE_RUNAWAY_GRACE_S
                )
                if (
                    not in_rampdown_grace
                    and batt_power is not None
                    and float(batt_power) <= -IDLE_RUNAWAY_POWER_W
                ):
                    skip_write = False
                    # Wake/re-assert only once per runaway episode. A v3 that
                    # dropped forced mode ignores register writes over the live
                    # socket, so re-asserting every ~2 s cycle just floods the log
                    # without recovering — _attempt_wake escalates to a fresh
                    # reconnect (restart-equivalent) if the re-assert doesn't take,
                    # the same recovery the discharge non-delivery path uses. Later
                    # cycles keep pinning standby via the fall-through write below.
                    if (
                        coordinator.capabilities.has_rs485_control
                        and not coordinator.rs485_user_disabled
                        and not self._idle_runaway_handled.get(coordinator, False)
                    ):
                        self._idle_runaway_handled[coordinator] = True
                        _LOGGER.warning(
                            "[%s] Commanded idle but discharging %.0fW — re-asserting "
                            "RS485 control and forcing standby",
                            coordinator.name, abs(float(batt_power)),
                        )
                        await self._attempt_wake(coordinator)
                        return True
                else:
                    # Back at genuine idle — end the episode so a future runaway
                    # re-arms the wake.
                    self._idle_runaway_handled.pop(coordinator, None)
            elif net_power < 0 and abs(net_power) >= 100:
                batt_power = data.get("battery_power")
                skip_write = (
                    batt_power is not None
                    and _delivered_toward(data, float(batt_power), is_charge=False)
                    >= 0.10 * abs(net_power)
                )
                # Slow actuators (Zendure HTTP) never read back per-write, so the
                # ACK-path non-delivery detection further down never runs for them.
                # This poll-time judgment on the freshly polled battery_power is the
                # only place a silently stalled registerless battery in a pool
                # surfaces — feed the tracker here so it is EXCLUDED, not just
                # re-commanded forever (the write below still re-asserts as a nudge).
                # A delivering (skip_write) cycle must reach it too: it is the only
                # thing that clears the tracker, so without it isolated 0 W samples
                # pile up across a long steady run into an exclusion, and an
                # excluded battery that is delivering stays excluded.
                if batt_power is not None and (skip_write or not hot_path_readback):
                    await self._check_non_delivery(
                        coordinator, abs(net_power), float(batt_power), attempt=0,
                        direction="discharge",
                    )
            elif net_power > 0 and net_power >= 100:
                batt_power = data.get("battery_power")
                skip_write = (
                    batt_power is not None
                    and _delivered_toward(data, float(batt_power), is_charge=True)
                    >= 0.10 * net_power
                )
                if batt_power is not None and (skip_write or not hot_path_readback):
                    await self._check_non_delivery(
                        coordinator, net_power, float(batt_power), attempt=0,
                        direction="charge",
                    )
            if skip_write:
                # The battery already sits at the commanded set-points: the link
                # works, so a spell opened by a write glitch ends here (#945).
                self._non_responsive.record_write_ok(coordinator)
                # Polled set-points match the commanded values exactly — this is
                # the deferred settled verification a tolerance-only ACK left
                # pending (see the readback branch below).
                coordinator._ack_inexact_streak = 0
                _LOGGER.debug(
                    "[%s] Power write skipped - already at force=%d charge=%dW "
                    "discharge=%dW",
                    coordinator.name, expected_force_mode,
                    int(charge_power), int(discharge_power),
                )
                return True

        # A real write that changes the commanded power is about to be issued below:
        # arm the transient burst poll so the delivered-power reading refreshes
        # faster while the actuator ramps to the new setpoint (see
        # start_burst_poll / group_scan_interval_s in infra/coordinator.py).
        if current_net != net_power:
            coordinator.start_burst_poll()

        # Bus-load / latency reduction: only read back (verify ACK + run non-delivery
        # detection) every Nth real write, and never on the hot path for a slow
        # actuator — its readback needs a multi-second settle (Zendure: ~2.5 s) that
        # would block the shared control loop while it holds the lock. Option-B skips
        # above don't reach here, so the cadence is measured in actual writes;
        # write-only cycles skip the readback and its settle delay. HTTP drivers
        # therefore never run ACK-based non-delivery detection here; the skip-write
        # block above runs the same judgment at poll time for slow actuators so a
        # stalled registerless battery is still excluded from the pool.
        write_count = getattr(coordinator, "_pd_write_count", 0)
        coordinator._pd_write_count = write_count + 1
        read_back = (
            (write_count % PD_READBACK_EVERY_N_WRITES) == 0
            and hot_path_readback
        )

        # Attempt the setpoint + verify, with one retry on failure.
        # last_fail_reason carries the most specific failure category seen across
        # both attempts so the non-responsive tracker can surface *why*.
        last_fail_reason: str | None = None
        for attempt in range(2):
            result = await coordinator.apply_power(net_power, read_back=read_back)

            if not result.ok:
                last_fail_reason = result.failure_reason or "comm_failure"
                if not coordinator._is_shutting_down:
                    _LOGGER.warning(
                        "[%s] Power write/feedback failed (attempt %d/2, reason=%s)",
                        coordinator.name, attempt + 1, last_fail_reason
                    )
                continue

            # The write went through: a spell that only comms failures opened
            # ends here, whatever power was commanded (#945).
            self._non_responsive.record_write_ok(coordinator)

            # Write-only cycle: no readback this cycle, so no ACK check or
            # non-delivery detection. The write itself succeeded.
            if not read_back:
                _LOGGER.debug(
                    "[%s] Power write (no readback this cycle): force=%d charge=%dW "
                    "discharge=%dW",
                    coordinator.name, expected_force_mode,
                    int(charge_power), int(discharge_power),
                )
                return True

            if result.confirmed:
                # Deferred exact verification: a tolerance-only ACK (exact=False)
                # means the echo was still ramping when read. Settled state is
                # proven by an exact echo here or by the poll comparison in the
                # skip-write block above (both reset the streak). A long streak
                # of tolerance-only ACKs with neither means the write chain lags
                # beyond what the settle window ever covers — surface it once.
                if result.exact:
                    coordinator._ack_inexact_streak = 0
                else:
                    streak = getattr(coordinator, "_ack_inexact_streak", 0) + 1
                    coordinator._ack_inexact_streak = streak
                    if streak == ACK_INEXACT_STREAK_WARN:
                        _LOGGER.warning(
                            "[%s] %d consecutive power ACKs confirmed only within "
                            "tolerance — the set-point echo keeps lagging the "
                            "write. Commands are being delivered, but check the "
                            "RS485 bridge serial settings (baud, packing/gap time).",
                            coordinator.name, streak,
                        )
                actual_power = result.battery_power_w
                _LOGGER.debug(
                    "[%s] Power ACK: force=%d charge=%dW discharge=%dW battery=%sW",
                    coordinator.name,
                    expected_force_mode,
                    int(charge_power),
                    int(discharge_power),
                    actual_power,
                )
                if charge_power > 0 and actual_power is not None:
                    self._log_low_power_delivery(
                        coordinator,
                        command="charge",
                        commanded_power=charge_power,
                        actual_power=actual_power,
                    )
                elif discharge_power > 0 and actual_power is not None:
                    self._log_low_power_delivery(
                        coordinator,
                        command="discharge",
                        commanded_power=discharge_power,
                        actual_power=actual_power,
                    )
                # Detect non-responsive battery: ACK ok but not delivering power in
                # the commanded direction. Register drivers reach this only on a
                # readback cycle; slow actuators run the same judgment at poll time
                # (see skip-write block). Skip when delivered power is unknown.
                if (
                    max(charge_power, discharge_power) >= 100
                    and not (charge_power > 0 and discharge_power > 0)
                    and actual_power is not None
                ):
                    direction = "charge" if charge_power > 0 else "discharge"
                    await self._check_non_delivery(
                        coordinator,
                        max(charge_power, discharge_power),
                        actual_power,
                        attempt=attempt,
                        direction=direction,
                    )
                return True

            # Readback happened but the set-points did not match (mismatch), or the
            # confirmation read never followed (feedback_timeout). Both retryable.
            last_fail_reason = result.failure_reason or "ack_mismatch"
            if attempt == 0:
                # On a driver whose readback lags the write (Zendure HTTP echoes the
                # previous limit for ~2 s), a first-attempt mismatch is expected
                # echo/engage latency that the retry resolves — log it at debug, not
                # warning, so it does not read as a fault. Register drivers, whose
                # readback is immediate, keep the warning.
                _log = (
                    _LOGGER.warning
                    if coordinator.driver.capabilities.setpoint_confirm_reliable
                    else _LOGGER.debug
                )
                if result.failure_reason == "feedback_timeout":
                    _log(
                        "[%s] Power feedback read failed (attempt 1/2), retrying.",
                        coordinator.name,
                    )
                else:
                    echo = result.applied or {}
                    _log(
                        "[%s] Power command not ACK'd (attempt 1/2), retrying. "
                        "requested(force=%d charge=%dW discharge=%dW) "
                        "readback(force=%s charge=%sW discharge=%sW battery=%sW)",
                        coordinator.name,
                        expected_force_mode,
                        int(charge_power),
                        int(discharge_power),
                        echo.get("force_mode"),
                        echo.get("set_charge_power"),
                        echo.get("set_discharge_power"),
                        echo.get("battery_power"),
                    )

        # Both attempts failed at the Modbus/ACK level — feed the tracker so the
        # diagnostic sensor can report the specific reason (and so repeated comms
        # failures eventually exclude the battery, same as non-delivery).
        if not coordinator._is_shutting_down:
            self._non_responsive.record_comm_failure(
                coordinator, last_fail_reason or "comm_failure"
            )
            _LOGGER.error(
                "[%s] Power command failed after 2 attempts (reason=%s). "
                "Battery may not have received command.",
                coordinator.name, last_fail_reason or "comm_failure"
            )
        return False

    async def _check_non_delivery(
        self,
        coordinator,
        commanded_power,
        actual_power,
        *,
        attempt,
        direction: str = "discharge",
    ) -> None:
        """Judge a move command that delivers ~0 W and feed the tracker.

        Applies direction engage-grace and legitimate BMS cutoff exemptions,
        then records a non-delivery (excluding the battery once the tracker's
        threshold is crossed) or clears it when power is flowing.

        Called from the per-write readback path (register drivers, fresh ACK
        power) and, for slow actuators whose per-write readback is skipped, from
        the poll-time delivery check using the last polled battery_power — so a
        silently stalled registerless battery in a pool is excluded, not
        re-commanded forever.
        """
        is_charge = direction == "charge"
        delivered_power = _delivered_toward(
            coordinator.data or {}, actual_power, is_charge=is_charge
        )
        if delivered_power >= 0.10 * commanded_power:
            self._high_soc_taper_started.pop(coordinator, None)
            self._non_responsive.clear(coordinator)
            coordinator._low_soc_refusal_started = None
            coordinator._low_soc_standby_wake_done = False
            return
        engage_times = (
            self._charge_engage_started
            if is_charge
            else self._discharge_engage_started
        )
        engage_started = engage_times.get(coordinator)
        engage_grace_s = getattr(coordinator.capabilities, "engage_grace_s", None)
        if engage_grace_s is None:
            engage_grace_s = DISCHARGE_ENGAGE_GRACE_S
        within_engage_grace = (
            engage_started is not None
            and (dt_util.utcnow() - engage_started).total_seconds()
            < engage_grace_s
        )
        if within_engage_grace:
            # A slow inverter (Zendure HTTP) takes seconds to reverse into
            # discharge from charge/idle — up to ~20-30 s on a cold
            # charge→discharge transition — or to ramp after a large step up.
            # 0 W out this soon after the direction flip or step is engage
            # latency, not a fault; give it time before judging. A flip
            # already reset the tracker; a step leaves its count in place.
            _LOGGER.debug(
                "[%s] No %s delivered yet but within %ds engage "
                "grace — inverter still engaging, not a fault",
                coordinator.name, direction, engage_grace_s,
            )
            return
        if is_charge:
            weekly_mgr = getattr(self, "_weekly_charge_mgr", None)
            if (
                weekly_mgr is not None
                and weekly_mgr.is_battery_full(coordinator)
            ):
                _LOGGER.debug(
                    "[%s] No charge delivered because the BMS full-charge "
                    "cutoff is active — not a fault",
                    coordinator.name,
                )
                self._high_soc_taper_started.pop(coordinator, None)
                self._non_responsive.clear(coordinator)
                return
            # Top-of-charge tail: the last stretch before 100% often tapers hard
            # (CC/CV tail current) well before is_battery_full() above fires or
            # tick_bms_cutoff() confirms a cutoff (which needs power <= 10 W
            # *and* Standby). Observed on a Huawei LUNA2000: 48-189 W of a
            # 7000 W command for ~15 minutes while SOC climbed 99% -> 100%,
            # inverter never in Standby - genuinely still charging, just at a
            # reduced tail current below the 10%-of-commanded bar above.
            # Bounded by HIGH_SOC_CHARGE_TAPER_GRACE_S: a battery that gets
            # physically stuck in this band rather than tapering to completion
            # still surfaces as a fault, just later.
            #
            # A BMS that tapers on cell voltage starts earlier than that: a
            # Zendure SolarFlow 2400 AC+ reached 3.61 V at 93% SOC and from
            # there fell from 1700 W to 190 W at 97% and 110 W at 98% of a
            # 2300-2400 W command, while it cooled by 7 K, and was excluded
            # twice on the way to 100%. So the top cell in the taper zone opens
            # the same grace, as it arms tick_bms_cutoff(). The zone's entry
            # voltage is the gate, not the top voltage: the cell relaxes as the
            # current falls (3.63 V -> 3.53 V over that taper).
            current_soc = coordinator.data.get("battery_soc", 0) if coordinator.data else 0
            vmax = control_vmax(coordinator)
            in_taper_zone = (
                vmax is not None
                and vmax >= cell_voltage_profile(coordinator).taper_entry_v
            )
            if current_soc >= HIGH_SOC_CHARGE_TAPER_FLOOR or in_taper_zone:
                now = dt_util.utcnow()
                taper_started = self._high_soc_taper_started.setdefault(coordinator, now)
                taper_elapsed_s = (now - taper_started).total_seconds()
                if taper_elapsed_s < HIGH_SOC_CHARGE_TAPER_GRACE_S:
                    _LOGGER.debug(
                        "[%s] Low charge power (%.0fW of %.0fW commanded) at "
                        "SOC %.1f%%, top cell %s V — top-of-charge taper "
                        "(%.0fs of %ds grace), not a fault",
                        coordinator.name, delivered_power, commanded_power,
                        current_soc, vmax, taper_elapsed_s,
                        HIGH_SOC_CHARGE_TAPER_GRACE_S,
                    )
                    self._non_responsive.clear(coordinator)
                    return
                _LOGGER.debug(
                    "[%s] Still only %.0fW of %.0fW commanded after %.0fs at "
                    "SOC %.1f%% — past the top-of-charge taper grace, judging "
                    "as a fault",
                    coordinator.name, delivered_power, commanded_power,
                    taper_elapsed_s, current_soc,
                )
            else:
                self._high_soc_taper_started.pop(coordinator, None)
        # ACK'd but no power: separate a battery sitting in standby
        # (likely dropped RS485 control) from one that is awake but
        # still refusing.
        is_standby = (
            coordinator.driver.inverter_status(coordinator.data or {})
            is InverterStatus.STANDBY
        )
        # Skip non-responsive recording when the BMS is legitimately
        # refusing discharge: either at/near the configured min-SOC, or
        # anywhere below the low-SOC protective floor where the BMS may
        # cut discharge on its own (e.g. a weak cell sagging under load)
        # even though the reported SOC is still above min_soc. 0W output
        # is then expected behaviour, not a fault. Low-SOC counterpart to
        # the high-SOC BMS-cutoff handling.
        current_soc = coordinator.data.get("battery_soc", 100) if coordinator.data else 100
        bms_cutoff_floor = max(effective_min_soc(coordinator) + 1, BMS_DISCHARGE_CUTOFF_SOC)
        if not is_charge and current_soc <= bms_cutoff_floor:
            _LOGGER.debug(
                "[%s] No discharge delivered but SOC=%.1f%% is in the BMS "
                "low-SOC cutoff range (min_soc=%d%%, floor=%d%%) — not a fault",
                coordinator.name, current_soc, coordinator.min_soc, bms_cutoff_floor,
            )
            # Comms and battery are fine, just protecting itself.
            self._non_responsive.clear(coordinator)
            # A battery parked in Standby may instead be stuck (a short AC
            # interruption leaves it there with RS485 still reading enabled,
            # #720), which looks the same as a cutoff. Give it the one-shot
            # standby wake once per refusal episode before judging it empty:
            # a real cutoff costs one reconnect, a stuck one is recovered.
            if is_standby and not getattr(
                coordinator, "_low_soc_standby_wake_done", False
            ):
                coordinator._low_soc_standby_wake_done = True
                coordinator._low_soc_refusal_started = dt_util.utcnow()
                await self._attempt_wake(coordinator, is_standby=True)
                return
            # Not a fault, but not a battery to keep asking either: a device
            # that stops above min_soc (its own cutoff set higher in the app, a
            # BMS stopping early) was otherwise commanded for hours while the
            # house imported (#408, #545). Once the refusal outlasts a pack
            # hand-off, treat the battery as empty at this SOC.
            # A clock older than twice the window was not kept running by
            # consecutive refusals (sub-100 W discharge is never judged, so a
            # delivery in between may not have reset it): start over.
            now = dt_util.utcnow()
            started = getattr(coordinator, "_low_soc_refusal_started", None)
            elapsed = (now - started).total_seconds() if started else None
            if elapsed is None or elapsed > 2 * LOW_SOC_REFUSAL_CONFIRM_S:
                coordinator._low_soc_refusal_started = now
            elif elapsed >= LOW_SOC_REFUSAL_CONFIRM_S:
                coordinator._low_soc_refusal_started = None
                coordinator._discharge_refused_soc = current_soc
                _LOGGER.info(
                    "[%s] Battery stopped delivering at SOC %.1f%% — out of the "
                    "discharge pool until it recovers to %.1f%%",
                    coordinator.name, current_soc,
                    current_soc + DISCHARGE_MIN_SOC_REENTRY_MARGIN,
                )
            return
        # Reaching the top voltage during the previous charge is not an exemption
        # here. The discharge engage grace above covers the legitimate transition
        # out of BMS-full standby; once it expires, a battery that still ACKs the
        # discharge set-point but remains in standby is genuinely not delivering
        # and must reach the wake/reconnect recovery path (issue #26).
        reason_prefix = "charge_" if is_charge else ""
        reason = (
            f"{reason_prefix}standby_no_delivery"
            if is_standby
            else f"{reason_prefix}non_delivery"
        )
        outcome = self._non_responsive.record_non_delivery(
            coordinator, commanded_power, delivered_power,
            reason=reason, retry_attempted=attempt > 0,
        )
        # First threshold-cross: a one-shot wake nudge (reconnect/re-assert), but
        # the tracker resets the fail counter instead of excluding — the battery
        # stays in the pool so the very next real PD cycle proves whether the
        # wake worked, instead of paying a 5-minute cooldown for nothing if it
        # did. Only a second consecutive threshold-cross in the same episode
        # (post-wake) actually excludes it, and that one gets no further wake
        # (no-op on drivers without RS485 control, e.g. Zendure).
        if outcome == "wake":
            woke = await self._attempt_wake(coordinator, is_standby=is_standby)
            self._non_responsive.set_wake_attempted(coordinator, woke)

    async def _attempt_wake(self, coordinator, *, is_standby: bool = False) -> bool:
        """Re-assert RS485 control (or toggle it) on an unresponsive battery.

        A battery that ACKs power commands but delivers ~0 W has usually dropped its
        RS485 forced mode and reverted to its own internal logic (a v3 in internal
        logic can export to grid on its own — issue #434). The safe recovery for
        that case is to re-enable RS485 without a disable step and force a real
        standby write, since disabling first hands control to the internal logic
        we are trying to override, opening an export window.

        When the battery is already sitting in ``inverter_state == standby``
        (``is_standby``), that risk doesn't apply — it isn't running any internal
        logic to hand control to. A plain re-assert is a no-op if the BMS already
        believes RS485 is enabled and is simply stuck (exactly the reported case:
        RS485 reads enabled, yet discharge never engages). Users confirm only an
        HA restart or a manual command recovers it, and a restart's fix is the
        fresh TCP connection (see ``async_reconnect_fresh``), not a register
        toggle — so go straight to that restart-equivalent here rather than
        guessing with a toggle. Skipped when the user has disabled RS485 control.
        Returns True if the re-enable succeeded.
        """
        if ChargeDischargeController._is_battery_manual_owned(coordinator):
            return False
        if coordinator.rs485_user_disabled:
            return False
        if not coordinator.capabilities.has_rs485_control:
            return False
        if is_standby:
            _LOGGER.info(
                "[%s] Non-delivery (standby) — reconnecting fresh "
                "(restart-equivalent)", coordinator.name,
            )
            ok = await coordinator.async_reconnect_fresh()
            await self._set_battery_power(
                coordinator, 0, 0, bypass_blockers=True, force_write=True,
                preserve_non_responsive_episode=True,
            )
            return ok and getattr(
                coordinator, "_last_rs485_reenable_success", True
            ) is not False
        _LOGGER.info(
            "[%s] Non-delivery — re-asserting RS485 control + forcing standby",
            coordinator.name,
        )
        ok = await coordinator.set_rs485_control(True)
        # A v3 that dropped forced mode at the BMS full-charge cutoff ACKs this
        # write over the existing socket but ignores it (register still reads
        # disabled) — only a fresh TCP connection makes it accept control, which
        # is why an HA restart recovers the battery. If the re-assert didn't
        # take, do that restart-equivalent here. Read error (None) is left to the
        # read-failure health path; only a definitive "still disabled" escalates.
        reconnected = False
        if await coordinator.rs485_control_enabled() is False:
            _LOGGER.warning(
                "[%s] RS485 re-assert didn't take over the live connection — "
                "reconnecting fresh (restart-equivalent)", coordinator.name,
            )
            ok = await coordinator.async_reconnect_fresh()
            reconnected = True
        await self._set_battery_power(
            coordinator, 0, 0, bypass_blockers=True, force_write=True,
            preserve_non_responsive_episode=True,
        )
        if reconnected and getattr(
            coordinator, "_last_rs485_reenable_success", True
        ) is False:
            return False
        return ok

    # =========================================================================
    # DYNAMIC PRICING / REAL-TIME PRICE: delegators to PricingManager
    # =========================================================================

    def _is_in_dynamic_pricing_slot(self) -> bool:
        """Delegates to PricingManager (read by binary_sensor.py)."""
        return self._pricing_mgr.is_in_dynamic_pricing_slot()

    async def _handle_dynamic_pricing_predictive_charging(self) -> None:
        """Delegates to PricingManager.handle_dynamic_pricing_predictive_charging."""
        await self._pricing_mgr.handle_dynamic_pricing_predictive_charging()

    async def _handle_realtime_price_predictive_charging(self) -> None:
        """Delegates to PricingManager.handle_realtime_price_predictive_charging."""
        await self._pricing_mgr.handle_realtime_price_predictive_charging()

    # =========================================================================
    # TIME SLOT: delegator to PricingManager
    # =========================================================================

    async def _handle_time_slot_predictive_charging(self) -> None:
        """Delegates to PricingManager.handle_time_slot_predictive_charging."""
        await self._pricing_mgr.handle_time_slot_predictive_charging()

    def _apply_price_discharge_block(self) -> None:
        """Delegates to PricingManager.apply_price_discharge_block (called every control cycle)."""
        self._pricing_mgr.apply_price_discharge_block()
        self._pricing_mgr.apply_weekly_refill_hold()
        self._pricing_mgr.apply_time_slot_floor_hold()

    async def _stop_all_batteries_for_block(self, direction: str) -> None:
        """Stop all battery commands after a global operation block becomes active."""
        _LOGGER.debug("ChargeDischargeController: stopping all batteries due to %s block", direction)
        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            await self._set_battery_power(coordinator, 0, 0)
        self.previous_power = 0
        self._active_discharge_batteries = []
        self._active_charge_batteries = []

    async def _stop_blocked_active_batteries(self) -> bool:
        """Stop batteries that were active before a per-battery block appeared."""
        stopped = False
        for coordinator in list(self._active_charge_batteries):
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            if self.is_charge_blocked(coordinator):
                await self._set_battery_power(coordinator, 0, 0)
                if coordinator in self._active_charge_batteries:
                    self._active_charge_batteries.remove(coordinator)
                stopped = True
        for coordinator in list(self._active_discharge_batteries):
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            if self.is_discharge_blocked(coordinator):
                await self._set_battery_power(coordinator, 0, 0)
                if coordinator in self._active_discharge_batteries:
                    self._active_discharge_batteries.remove(coordinator)
                stopped = True
        return stopped

    def _time_power_order(self, coordinator, net_power, owner) -> None:
        """Tell the response-time measurement about an order; it may never affect it."""
        timing = getattr(self, "_power_timing", None)
        if timing is None:
            return
        try:
            if owner != "automatic" or self._is_power_untimed(coordinator):
                timing.forget(coordinator)
            else:
                timing.order(
                    coordinator, net_power, self._coordinator_delivered_power(coordinator)
                )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[%s] Could not time an order", coordinator.name, exc_info=True)

    def _sample_power_timing(self, coordinator) -> None:
        """Give the response-time measurement the latest reading of a battery."""
        try:
            if self._is_power_untimed(coordinator):
                self._power_timing.forget(coordinator)
            else:
                self._power_timing.sample(
                    coordinator, self._coordinator_delivered_power(coordinator)
                )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("[%s] Could not time a battery", coordinator.name, exc_info=True)

    def _is_power_untimed(self, coordinator) -> bool:
        """Whether the battery is not following automatic orders right now."""
        # Read without is_excluded(), which ends an expired exclusion.
        excluded = self._non_responsive.batteries.get(coordinator, {}).get("excluded_at")
        return bool(
            self.manual_mode_enabled
            or excluded is not None
            or coordinator.rs485_user_disabled
            or self._is_battery_manual_owned(coordinator)
            or coordinator.driver.on_backup_power(coordinator.data or {})
        )

    @staticmethod
    def _coordinator_delivered_power(coordinator):
        """Measured delivery for one battery in controller convention (+charge/-discharge).

        Marstek exposes ``ac_power`` (+discharge/-charge), so it is negated.
        Registerless drivers (e.g. Zendure) never populate ``ac_power``; they publish
        their AC port as ``DELIVERED_AC_POWER_KEY`` (+charge/-discharge). That comes
        before ``battery_power``, which is cell-side and includes the device's own
        DC PV: with sun it reads a charge the grid never sees, so the PD re-anchored
        to it and commanded grid charge while the house imported (#634).
        ``battery_power`` stays the last fallback so the controller never reads the
        battery as 0 W. Returns None when nothing is reported (e.g. after a restart).
        """
        data = getattr(coordinator, "data", None)
        if not data:
            return None
        try:
            return coordinator.driver.ac_contribution_w(data)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _manual_battery_commanded_power(coordinator) -> float:
        """Return a manual battery's signed setpoint as a fallback measurement."""
        mode = getattr(coordinator, "manual_force_mode", "None")
        if mode == "Charge":
            value = getattr(coordinator, "manual_set_charge_power", 0)
            if not value:
                value = getattr(coordinator, "commanded_charge_power", 0)
            sign = 1
        elif mode == "Discharge":
            value = getattr(coordinator, "manual_set_discharge_power", 0)
            if not value:
                value = getattr(coordinator, "commanded_discharge_power", 0)
            sign = -1
        else:
            charge = getattr(coordinator, "commanded_charge_power", 0) or 0
            discharge = getattr(coordinator, "commanded_discharge_power", 0) or 0
            if charge or discharge:
                try:
                    return float(charge) - float(discharge)
                except (TypeError, ValueError):
                    return 0.0

            data = getattr(coordinator, "data", None) or {}
            driver = getattr(coordinator, "driver", None)
            net_power_from_data = getattr(driver, "net_power_from_data", None)
            if callable(net_power_from_data):
                try:
                    value = net_power_from_data(data)
                except (TypeError, ValueError, KeyError):
                    value = None
                if value is not None:
                    try:
                        return float(value)
                    except (TypeError, ValueError):
                        return 0.0

            return driver.forcible_power_from_data(data)

        try:
            return sign * max(0.0, float(value or 0))
        except (TypeError, ValueError):
            return 0.0

    def _manual_battery_power_for_grid_feedback(self) -> float:
        """Return uncommanded batteries' signed AC contribution to the grid meter.

        Prefer measured AC-side power, which excludes DC-coupled solar on drivers
        that expose it; fall back to the manual setpoint only when no delivered-
        power telemetry is available. The control loop uses this contribution
        conditionally: while automatic batteries are charging it remains visible
        so they can reduce their charge to keep the meter at zero; once automatic
        charging is idle, a manual grid charge is excluded so it cannot trigger an
        automatic discharge.

        An *observed* battery counts here for the same reason a manual one does,
        and the consequence of leaving it out is the sharper of the two: its
        charging reaches the meter as import, and without this term the regulator
        reads that import as house load and discharges the batteries it does
        command straight into it. Battery-to-battery, paid for twice.

        Its power is only ever taken from the measurement. The commanded-power
        fallback reconstructs a setpoint this integration issued, and for a
        battery it never commands there is nothing to reconstruct.
        """
        return sum(
            power
            for _, power in ChargeDischargeController._uncommanded_battery_powers(self)
        )

    def _uncommanded_battery_powers(self) -> list:
        """(battery, signed AC power, + charge) of each one not under control."""
        powers = []
        # In island the meter IS the former's port: counting it again doubles it.
        former = ChargeDischargeController._offgrid_former(self)
        for coordinator in self.coordinators:
            if coordinator is former:
                continue
            observed = is_observed(coordinator)
            if not observed and not ChargeDischargeController._is_battery_manual_owned(
                coordinator
            ):
                continue
            if supports_nom_mode(coordinator) and not coordinator.is_available:
                # Its last power stays in ``data`` for as long as it is lost. It
                # is either resting in Manual or blocking every discharge.
                continue
            measured = ChargeDischargeController._coordinator_delivered_power(
                coordinator
            )
            if observed:
                power = measured
            else:
                power = (
                    measured
                    if measured is not None
                    else ChargeDischargeController._manual_battery_commanded_power(
                        coordinator
                    )
                )
            try:
                if power is not None and math.isfinite(float(power)):
                    powers.append((coordinator, float(power)))
            except (TypeError, ValueError):
                continue
        return powers

    def _without_uncommanded_charge(self, grid_w: float, target_w: float) -> float:
        """Grid reading as the automatic batteries must act on it.

        Two views of the meter, one per direction: charging is decided on the
        physical reading, so only the surplus the uncommanded batteries left is
        taken; discharging on the reading less what those batteries charge, so
        that charge never becomes a discharge. Where neither asks for its own
        direction the running command is walked back to 0 W: ``target +
        previous_power`` is the reading at which the controller lands there.
        Without that middle value a charge would turn straight into a discharge
        when the surplus ends, and a battery filling from its own PV, which
        leaves the meter at zero, would read as an export nobody makes.

        What an observed battery discharges is no surplus either, with or without
        a mode entity: a NOM one holds the meter at zero under a load step, and
        one run by its operator sells into the grid; without counting it a charge
        from the sun would go on out of its cells. Only while its telemetry is
        live: a lost one's last discharge would hide the sun for good.
        """
        powers = ChargeDischargeController._uncommanded_battery_powers(self)
        charging = sum(max(0.0, power) for _, power in powers)
        giving = sum(
            max(0.0, -power) for c, power in powers if is_observed(c) and c.is_available
        )
        if charging <= 0 and giving <= 0:
            return grid_w
        adjusted = max(
            grid_w - charging, min(grid_w + giving, target_w + self.previous_power)
        )
        if adjusted != grid_w:
            _LOGGER.debug(
                "Grid %.0fW read as %.0fW: batteries not under control charge %.0fW, "
                "discharge %.0fW", grid_w, adjusted, charging, giving,
            )
        return adjusted

    def _observed_priority_shift(
        self, now: float, error_w: float, import_w: float, allowed: bool = True
    ) -> float:
        """This cycle's offer to or from the observed batteries (control/observed_priority.py).

        ``allowed`` False is a cycle the rule sits out: the offer comes off.
        """
        mode = getattr(self, "observed_charge_priority", observed_priority.NONE)
        state = getattr(self, "_observed_priority_state", None)
        if state is None:
            if mode == observed_priority.NONE:
                return 0.0
            state = self._observed_priority_state = observed_priority.PriorityState()
        manager = getattr(self, "_autonomous_mode_mgr", None)
        # Only the ones that can answer: readable, and not resting in Manual.
        observed = [
            (c, power)
            for c, power in ChargeDischargeController._uncommanded_battery_powers(self)
            if is_observed(c) and c.is_available and not (
                supports_nom_mode(c) and manager is not None
                and manager.effective(c) is not NativeOperatingMode.NOM
            )
        ]

        def _mean_soc(batteries):
            socs = [
                float(soc)
                for soc in ((getattr(c, "data", None) or {}).get("battery_soc") for c in batteries)
                if soc is not None
            ]
            return sum(socs) / len(socs) if socs else None

        lead = None
        if observed and allowed:
            lead = observed_priority.leader(
                state,
                mode,
                _mean_soc([c for c, _ in observed]),
                _mean_soc(
                    [c for c in self.coordinators if can_take_setpoint(c) and c.is_available]
                ),
            )
        shift = observed_priority.shift(
            state, now, lead, error_w, import_w, self.previous_power,
            sum(max(0.0, power) for _, power in observed),
            deadband_w=self.deadband, min_charge_w=self.min_charge_power,
        )
        if shift != state.shift_w:
            if not shift and state.shift_w and lead is not None and now < state.retry_at:
                _LOGGER.info(
                    "Charge priority (%s): the %.0fW offered were not taken, trying again in %.0fs",
                    lead, abs(state.shift_w), state.retry_at - now,
                )
            # A new offer is not a load step: no derivative kick out of it.
            self.previous_error += shift - state.shift_w
            state.shift_w = shift
        return shift

    def _measured_battery_power(self):
        """Aggregate measured automatic-battery power in controller convention.

        Controller convention is + charge / - discharge. Uses the AC-side power (what
        the grid meter sees, excludes DC PV on vA/vD) where available. Manual
        batteries are omitted because their output is not part of the automatic
        controller's command. Returns None if no automatic battery reports a value
        (e.g. right after a restart).
        """
        total = 0.0
        seen = False
        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            delivered = self._coordinator_delivered_power(coordinator)
            if delivered is None:
                continue
            total += delivered
            seen = True
        return total if seen else None

    def _delivered_power_reliable(self) -> bool:
        """False when any automatic battery's delivered-power telemetry lags reality (#522)."""
        return all(
            getattr(getattr(c, "capabilities", None), "delivered_power_reliable", True)
            for c in self.coordinators
            if not ChargeDischargeController._is_battery_manual_owned(c)
        )

    def _backcalc_is_saturated(self, is_charging: bool) -> bool:
        """Return True when the command shortfall is explained by real limits.

        Re-anchoring the incremental base to measured power is only correct when
        the batteries genuinely cannot deliver more — every active battery is
        blocked, at its power cap, or not reporting. If any active battery is
        unblocked and still has headroom below its own limit, the shortfall is
        most likely actuator ramp lag (slow MQTT/HTTP drivers ramp over seconds),
        and re-anchoring would starve the command before the device finishes
        ramping.
        """
        phase_limiter = getattr(self, "_phase_power_limiter", None)
        if phase_limiter is not None and getattr(phase_limiter, "enabled", False):
            # A phase envelope is a real actuator limit just like a battery's
            # own rail.  Treat an invalid phase as saturated too: that phase is
            # intentionally held at 0 W until telemetry recovers, otherwise the
            # incremental PD base would wind up behind the safety stop.
            try:
                snapshots = phase_limiter.all_snapshots()
            except (AttributeError, TypeError, ValueError):
                snapshots = {}
            for phase, snapshot in snapshots.items():
                phase_batteries = [
                    coordinator
                    for coordinator in self.coordinators
                    if phase in phase_limiter._battery_phases(coordinator)
                    and not ChargeDischargeController._is_battery_manual_owned(coordinator)
                ]
                if not phase_batteries:
                    continue
                if snapshot.get("reason") == "not_configured":
                    # An intentionally empty phase has no envelope to saturate;
                    # its batteries follow the normal controller limits.
                    continue
                if snapshot.get("degraded"):
                    return True
                budget_key = "charge_budget_w" if is_charging else "discharge_budget_w"
                budget = float(snapshot.get(budget_key) or 0)
                commanded = sum(
                    max(
                        0.0,
                        float(
                            getattr(
                                coordinator,
                                "commanded_charge_power"
                                if is_charging
                                else "commanded_discharge_power",
                                0,
                            )
                            or 0
                        ),
                    )
                    * (1 / 3 if phase_limiter._battery_phase(coordinator) == PHASE_THREE_PHASE else 1)
                    for coordinator in phase_batteries
                )
                if commanded >= budget - self.saturation_backcalc_threshold:
                    return True

        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            if not coordinator.data:
                continue
            blocked = (
                self.is_charge_blocked(coordinator)
                if is_charging
                else self.is_discharge_blocked(coordinator)
            )
            if blocked:
                continue
            limit = self._battery_power_limit(coordinator, is_charging)
            if limit <= 0:
                continue
            delivered_signed = self._coordinator_delivered_power(coordinator)
            if delivered_signed is None:
                # Unknown delivery: cannot prove saturation — assume ramp lag.
                return False
            delivered = delivered_signed if is_charging else -delivered_signed
            if delivered < limit - self.saturation_backcalc_threshold:
                return False
        return True

    def _resolve_home_consumption_sensor(self) -> Optional[str]:
        """Resolve & cache the derived Home Consumption entity_id by stable unique_id.

        Resolved lazily because the aggregate entity is created after the
        controller is constructed; retries each cycle until it appears, then
        caches. Used by ExternalLoads for PV-surplus accounting (#421/#415).
        """
        if not self.home_consumption_sensor:
            from homeassistant.helpers import entity_registry as er
            self.home_consumption_sensor = er.async_get(self.hass).async_get_entity_id(
                "sensor", DOMAIN, "marstek_venus_system_home_consumption"
            )
        return self.home_consumption_sensor

    def _filter_grid_sample(self, sensor_raw, elapsed_s):
        """Time-constant EMA on the grid sample (replaces the fixed 2-sample average).

        alpha = elapsed/(tau+elapsed) keeps the smoothing time constant regardless of
        the variable event-driven cadence. The first sample seeds the filter directly.
        elapsed_s == 0 (a stale recalculation, no new data) leaves the value unchanged;
        elapsed_s None (callers that don't track elapsed) falls back to the nominal dt.

        Adaptive collapse: the EMA is tuned to smooth sensor noise (tens of W), not
        to react to a genuine load step (a kettle/EV charger swinging kW). When the
        raw sample deviates from the current EMA by more than the step threshold,
        it is not noise — smoothing it would only add multi-second lag to a real
        step — so the EMA snaps straight to the raw value (alpha = 1) instead of
        blending.
        """
        if self._grid_filter_ema is None:
            self._grid_filter_ema = sensor_raw
        elif elapsed_s is None or elapsed_s > 0:
            step_threshold = max(3 * self.deadband, 200.0)
            if abs(sensor_raw - self._grid_filter_ema) > step_threshold:
                self._grid_filter_ema = sensor_raw
            else:
                dt = elapsed_s if (elapsed_s is not None and elapsed_s > 0) else self.dt
                alpha = dt / (self._grid_filter_tau + dt)
                self._grid_filter_ema += alpha * (sensor_raw - self._grid_filter_ema)
        return self._grid_filter_ema

    @callback
    def schedule_control_cycle(self, now=None):
        """Launch a control cycle as a config-entry background task.

        Timer and state-change trackers run their callbacks as HA-tracked
        tasks, and HA startup waits for tracked tasks before wrapping up. A
        cycle stuck in Modbus retries against a slow gateway would block the
        whole bootstrap ("Something is blocking Home Assistant..."), delaying
        every integration set up after this one. Background tasks are exempt
        from the startup gate and are still cancelled on entry unload.
        """
        if getattr(self, "_unloading", False):
            return
        coroutine = self.async_update_charge_discharge(now)
        create = getattr(self, "_create_entry_background_task", None)
        if callable(create):
            create(coroutine, "omnibattery_control_cycle")
        else:
            self.config_entry.async_create_background_task(
                self.hass, coroutine, "omnibattery_control_cycle"
            )

    def _create_entry_background_task(
        self, coroutine, name: str
    ) -> asyncio.Task | None:
        """Create and retain an entry-owned task until it has finished."""
        if getattr(self, "_unloading", False):
            close = getattr(coroutine, "close", None)
            if callable(close):
                close()
            return None
        create = getattr(self.config_entry, "async_create_background_task", None)
        task = None
        if callable(create):
            try:
                task = create(self.hass, coroutine, name)
            except TypeError:
                task = create(coroutine, name)
        else:
            create = getattr(self.hass, "async_create_task", None)
            if callable(create):
                try:
                    task = create(coroutine, name=name)
                except TypeError:
                    task = create(coroutine)
            else:
                try:
                    task = asyncio.get_running_loop().create_task(coroutine, name=name)
                except TypeError:
                    task = asyncio.get_running_loop().create_task(coroutine)
        if isinstance(task, asyncio.Task):
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
            return task
        close = getattr(coroutine, "close", None)
        if callable(close):
            close()
        return None

    async def async_stop_background_tasks(self) -> None:
        """Stop entry-owned control/pricing tasks before hardware teardown."""
        self._unloading = True
        self._cancel_no_pd_debounced_run()
        self._cancel_excluded_settle_run()
        current = asyncio.current_task()
        tasks = {
            task
            for task in self._background_tasks
            if task is not current and not task.done()
        }
        if self._startup_dynamic_pricing_task is not None:
            task = self._startup_dynamic_pricing_task
            if task is not current and not task.done():
                tasks.add(task)
            self._startup_dynamic_pricing_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()

        # Entry-owned persistence tasks above are deliberately cancelled so an
        # old runtime cannot write after unload. Flush their managers directly
        # now, while this generation still owns the final coherent state.
        for manager in (self._charge_delay_mgr, self._weekly_charge_mgr):
            flush = getattr(manager, "async_flush_state", None)
            if callable(flush):
                await flush()

    async def async_update_charge_discharge(self, now=None, *, settled=False):
        """Run one control cycle, guarded against overlapping triggers.

        Invoked by both the periodic safety timer and the consumption-sensor
        state-change event. If a cycle is already running, the overlapping
        trigger is skipped: the in-flight cycle already reads the current state,
        so re-entering would only risk concurrent Modbus writes.
        """
        if getattr(self, "_unloading", False):
            return
        # Excluded-device settle (#1048): a sensor event waits a moment before
        # its cycle, so an excluded-device sensor derived from the grid meter (a
        # template) has caught up when calculate_adjustment() reads it. Events
        # inside the wait collapse into its single run. The periodic safety
        # timer is never deferred.
        # shortcut: an event landing just before the wait ends is read at once,
        # so a meter (or unsynchronised phase sensors) publishing faster than the
        # wait can still meet a stale excluded value; restart the wait per event
        # if that shows up, at the cost of a slower loop on those meters.
        if (
            now is None
            and not settled
            and ChargeDischargeController._has_active_metered_excluded_devices(self)
        ):
            if getattr(self, "_excluded_settle_unsub", None) is None:
                self._excluded_settle_unsub = async_call_later(
                    self.hass, EXCLUDED_DEVICE_SETTLE_S, self._fire_excluded_settle_run
                )
            return
        # No-PD command delay (debounce): on a sensor event, defer the cycle by
        # the configured delay and collapse any further events in that window into
        # the single deferred run, which reads the latest sensor value at fire time.
        # Replaces the rate-limit throttle below while active. The periodic safety
        # timer (now is a datetime) is never deferred.
        if now is None and self.no_pd_mode_enabled and self._no_pd_command_delay > 0:
            self._schedule_no_pd_debounced_run()
            return
        # Event-driven rate limit: drop a consumption-sensor trigger that lands
        # within _min_cycle_interval_s of the last cycle, so a fast-publishing
        # meter can't flood slow Modbus bridges (e.g. Elfin EW11) with write
        # bursts. The periodic safety timer (now is a datetime) always runs, to
        # keep the time-based subsystems going; inside this window it only keeps
        # the last command (see _timer_tick_paced). 0 = disabled.
        if now is None and self._min_cycle_interval_s > 0:
            elapsed = time.monotonic() - self._last_cycle_monotonic
            if elapsed < self._min_cycle_interval_s:
                if DEBUG_CONTROL_LOOP_DETAIL:
                    _LOGGER.debug(
                        "Event trigger throttled: %.2fs since last cycle < %.2fs min interval",
                        elapsed, self._min_cycle_interval_s,
                    )
                return
        if self._control_lock.locked():
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug("Control cycle already running; skipping overlapping trigger.")
            return
        async with self._control_lock:
            previous_cycle_monotonic = self._last_cycle_monotonic
            # Safety-timer pacing (#654): a tick inside the user's pacing window
            # (No-PD Command Delay, else PD Min Cycle Interval), or while an
            # excluded-device settle wait is pending (#1048), still runs the
            # structural/safety review, but keeps the last command instead of
            # acting on a fresh meter sample. Otherwise a fast meter turns the
            # 2 s timer into a command every tick, defeating both settings.
            pace_s = (
                self._no_pd_command_delay
                if self.no_pd_mode_enabled and self._no_pd_command_delay > 0
                else self._min_cycle_interval_s
            )
            self._timer_tick_paced = now is not None and (
                (pace_s > 0 and time.monotonic() - previous_cycle_monotonic < pace_s)
                or getattr(self, "_excluded_settle_unsub", None) is not None
            )
            self._last_cycle_monotonic = time.monotonic()
            self._cycle_kept_last_command = False
            await self._run_control_cycle(now)
            # A safety-timer tick that found no new meter sample and kept the
            # last command gives PD Min Cycle Interval back, so it doesn't hold
            # off the next meter update. A tick that acted on a new sample
            # still counts: with a fast meter it usually does, and leaving it
            # out would let ticks add cycles on top of the paced meter updates.
            if now is not None and self._cycle_kept_last_command:
                self._last_cycle_monotonic = previous_cycle_monotonic

    def _has_active_metered_excluded_devices(self) -> bool:
        """Return whether any enabled excluded device has a numeric power sensor."""
        entry = getattr(self, "config_entry", None)
        data = getattr(entry, "data", None) or {}
        return any(
            device.get("enabled", True)
            and not device.get("ev_charger_no_telemetry", False)
            and bool(device.get("power_sensor"))
            for device in (data.get("excluded_devices") or [])
        )

    def ev_power_sensors(self) -> list[str]:
        """Return the power sensors the flow diagram's EV node adds up now."""
        from homeassistant.helpers import entity_registry as er

        return [
            device["power_sensor"]
            for device in _excluded_devices_panel_config(
                self.config_entry.data, er.async_get(self.hass)
            )
            if device["is_ev_charger"] and device["enabled"] and device["power_sensor"]
        ]

    @callback
    def _fire_excluded_settle_run(self, _now) -> None:
        """Launch the cycle a sensor event asked for, now that the wait is over."""
        self._excluded_settle_unsub = None
        if getattr(self, "_unloading", False):
            return
        coroutine = self.async_update_charge_discharge(settled=True)
        create = getattr(self, "_create_entry_background_task", None)
        if callable(create):
            create(coroutine, "omnibattery_control_cycle")
        else:
            self.config_entry.async_create_background_task(
                self.hass, coroutine, "omnibattery_control_cycle"
            )

    def _cancel_excluded_settle_run(self) -> None:
        """Cancel any pending excluded-device settle wait (e.g. on unload)."""
        unsub = getattr(self, "_excluded_settle_unsub", None)
        if unsub is not None:
            unsub()
            self._excluded_settle_unsub = None

    def _schedule_no_pd_debounced_run(self):
        """Arm a one-shot deferred control cycle for the no-PD command delay.

        If a deferred run is already pending, do nothing: it will read the latest
        sensor value when it fires, so events arriving inside the window collapse
        into that single run (one command per delay window, on fresh data).
        """
        if self._no_pd_debounce_unsub is not None:
            return
        self._no_pd_debounce_unsub = async_call_later(
            self.hass, self._no_pd_command_delay, self._fire_no_pd_debounced_run
        )

    @callback
    def _fire_no_pd_debounced_run(self, _now):
        """Launch the deferred no-PD control cycle (called by async_call_later).

        Sync callback + background task for the same reason as
        schedule_control_cycle: async_call_later would otherwise run the cycle
        as a startup-tracked task.
        """
        self._no_pd_debounce_unsub = None
        if getattr(self, "_unloading", False):
            return
        coroutine = self._run_no_pd_debounced_cycle()
        create = getattr(self, "_create_entry_background_task", None)
        if callable(create):
            create(coroutine, "omnibattery_no_pd_cycle")
        else:
            self.config_entry.async_create_background_task(
                self.hass, coroutine, "omnibattery_no_pd_cycle"
            )

    async def _run_no_pd_debounced_cycle(self):
        """Run the deferred no-PD control cycle."""
        # #654: a safety-timer tick may have acted since this run was armed.
        # Wait out the rest of its window so commands stay spaced by the delay.
        remaining = self._no_pd_command_delay - (
            time.monotonic() - self._last_cycle_monotonic
        )
        if remaining > 0.01:  # tolerance: the re-armed timer fires at ~0 remaining
            if self._no_pd_debounce_unsub is None:
                self._no_pd_debounce_unsub = async_call_later(
                    self.hass, remaining, self._fire_no_pd_debounced_run
                )
            return
        if self._control_lock.locked():
            return
        async with self._control_lock:
            self._timer_tick_paced = False
            self._last_cycle_monotonic = time.monotonic()
            await self._run_control_cycle()

    def _cancel_no_pd_debounced_run(self):
        """Cancel any pending deferred no-PD cycle (e.g. on mode-off / unload)."""
        if self._no_pd_debounce_unsub is not None:
            self._no_pd_debounce_unsub()
            self._no_pd_debounce_unsub = None

    async def _apply_phase_safety_review(self) -> None:
        """Re-limit already-running automatic commands after a phase event.

        This is used when the main grid sensor is unavailable or stale enough to
        take the normal control path out early.  It never computes a new Grid 0
        target; it only replays the currently commanded direction through the
        phase-aware distributor.
        """
        limiter = self._phase_power_limiter
        if limiter is None or not limiter.enabled or not hasattr(self, "_power_distribution"):
            return

        requested_by_direction: dict[bool, dict[Any, float]] = {
            True: {},
            False: {},
        }
        # Capture both directions before issuing any writes. Writing the first
        # direction must not erase the second direction's live intent.
        for is_charging in (True, False):
            for coordinator in self.coordinators:
                if ChargeDischargeController._is_battery_manual_owned(coordinator):
                    continue
                charge = getattr(coordinator, "commanded_charge_power", 0) or 0
                discharge = getattr(coordinator, "commanded_discharge_power", 0) or 0
                value = charge if is_charging else discharge
                # Measured power only stands for an order not known yet (a restart).
                # After an order of 0 W it is a ramp-down or the battery's own
                # recharge to its min SOC, and not ours to order (#1134).
                if value <= 0 and self._last_commanded_net_sign.get(coordinator) is None:
                    delivered = self._coordinator_delivered_power(coordinator)
                    if delivered is not None and (
                        delivered > 0 if is_charging else delivered < 0
                    ):
                        value = abs(delivered)
                if value > 0:
                    requested_by_direction[is_charging][coordinator] = float(value)

        if not any(requested_by_direction.values()):
            self._phase_safety_pending = False
            return

        allocations: dict[bool, dict[Any, float]] = {True: {}, False: {}}
        for is_charging, requested in requested_by_direction.items():
            if not requested:
                continue
            allocations[is_charging] = self._power_distribution._distribute_power_by_limits(
                sum(requested.values()),
                list(requested),
                is_charging,
            )

        for coordinator in self.coordinators:
            if ChargeDischargeController._is_battery_manual_owned(coordinator):
                continue
            await self._set_battery_power(
                coordinator,
                allocations[True].get(coordinator, 0),
                allocations[False].get(coordinator, 0),
            )

        self.previous_power = self._signed_power_from_allocations(
            sum(allocations[True].values()),
            sum(allocations[False].values()),
        )
        self._phase_safety_pending = False

    def _signed_power_from_allocations(
        self, charging_power: float, discharging_power: float
    ) -> float:
        """Return allocated power using the active controller sign convention.

        Normal control stores charging as positive and discharging as negative.
        Predictive grid charging uses the opposite sign for its incremental
        state, so a phase-safety replay must preserve that convention or the
        next predictive cycle interprets an active charge as a discharge.
        """
        if self.grid_charging_active and not getattr(self, "_grid_charge_waiting", False):
            if charging_power > 0:
                return -charging_power
            return -discharging_power
        return charging_power - discharging_power

    def _compute_no_pd_new_power(self, error):
        """No-PD direct-tracking control law: deadbeat 1:1 load tracking.

        The grid meter reading already includes the battery's ACTUAL output, so
        reconstruct the home load from measured power and command it directly:
        home = grid - measured = sensor_actual - measured, new = target - home,
        which collapses to new = measured - error. No integral, derivative,
        smoothing, rate limiter or hysteresis.

        Anchoring to MEASURED power (not the last command) is what makes the
        deadbeat stable across the inverter ramp + meter latency. A previous_power
        anchor assumes the battery is already at the last command; during the
        multi-second ramp it isn't, so every mid-ramp sample attributes the
        still-uncovered error to the load, doubles the correction, overshoots, and
        the loop oscillates rail-to-rail. Measured power is co-incident with the
        grid reading (both physical AC measurements), so the reconstruction holds
        at any point in the ramp. Falls back to previous_power only when no battery
        reports delivered power yet (e.g. just after a restart).
        """
        measured = self._measured_battery_power()
        base = measured if measured is not None else self.previous_power
        return base - error

    def _check_feedforward_step(self, error):
        """Two-sample load-step detector for the one-shot feedforward (PD mode).

        A kettle/oven-sized load step takes ~13 s to cover through the incremental
        P term (Kp=0.35 corrects ~35% per nominal cycle) and raising Kp globally
        reintroduces hunting. Instead, when this returns True the caller commands
        ONE deadbeat cycle (measured - error, the no-PD law) and the PD resumes
        fine adjustment from the new operating point.

        Detection (2 samples, both compared against the pre-step baseline):
        an error jump beyond max(5*deadband, FEEDFORWARD_STEP_FLOOR_W) arms a
        candidate; it fires only if the NEXT sample still shows the deviation
        (same sign, >= FEEDFORWARD_CONFIRM_RATIO of the jump). A single-sample
        excursion is a meter spike and is rejected. The threshold sits above the
        adaptive filter's collapse threshold (3*deadband/200W) on purpose: the
        filter merely passes a step through, the feedforward acts on it.

        Anti-hunting guards:
        - Cooldown: at most one fire per FEEDFORWARD_COOLDOWN_S, covering the
          actuator ramp (3-6 s) so the correction transient cannot re-trigger.
        - Pulse guard: a confirmed step of OPPOSITE sign within
          FEEDFORWARD_PULSE_GUARD_S of the last fire is a pulsing load
          (induction hob) — do not fire; the slow PD averaging such loads out
          is the desired behavior.
        - A candidate older than FEEDFORWARD_CANDIDATE_MAX_AGE_S (deadband or
          blocked cycles in between) is stale and cannot confirm.
        """
        now = time.monotonic()
        candidate = self._step_candidate
        self._step_candidate = None
        if candidate is not None:
            baseline, jump, armed_ts = candidate
            deviation = error - baseline
            if (
                now - armed_ts <= FEEDFORWARD_CANDIDATE_MAX_AGE_S
                and (deviation > 0) == (jump > 0)
                and abs(deviation) >= FEEDFORWARD_CONFIRM_RATIO * abs(jump)
            ):
                sign = 1 if jump > 0 else -1
                last_ts = self._last_feedforward_monotonic
                if last_ts is not None and now - last_ts < FEEDFORWARD_COOLDOWN_S:
                    _LOGGER.debug(
                        "Feedforward: confirmed %.0fW step suppressed by cooldown (%.1fs < %.0fs)",
                        jump, now - last_ts, FEEDFORWARD_COOLDOWN_S,
                    )
                    return False
                if (
                    last_ts is not None
                    and sign != self._last_feedforward_sign
                    and now - last_ts < FEEDFORWARD_PULSE_GUARD_S
                ):
                    _LOGGER.debug(
                        "Feedforward: opposite-sign %.0fW step %.1fs after last fire - pulsing load, letting PD average it",
                        jump, now - last_ts,
                    )
                    return False
                self._last_feedforward_monotonic = now
                self._last_feedforward_sign = sign
                return True
        jump = error - self.previous_error
        if abs(jump) > max(5 * self.deadband, FEEDFORWARD_STEP_FLOOR_W):
            self._step_candidate = (self.previous_error, jump, now)
            _LOGGER.debug(
                "Feedforward: %.0fW error jump armed as step candidate (awaiting confirmation)",
                jump,
            )
        return False

    def _compute_pd_new_power(self, error, sensor_elapsed_s, stale_safety_recalc):
        """Incremental PD control law: anti-windup re-anchor, optional integral,
        filtered derivative, P/I/D terms, rate limiter and directional hysteresis.

        Returns the new commanded power in watts (+charge / -discharge). The shared
        tail (min power, relay dwell, restrictions, distribution) runs in
        _run_control_cycle for both modes. Bypassed entirely by no-PD
        direct-tracking mode, which commands raw deadbeat (previous - error).
        """
        # ANTI-WINDUP (back-calculation): the incremental loop assumes the batteries
        # delivered exactly the last commanded power. When they can't (SOC/voltage
        # taper, ramp lag, internal derating not captured by the capacity clamp),
        # previous_power drifts past reality and the integral-like P term winds up,
        # causing an overshoot/export spike when load later drops. Re-anchor the
        # increment base to the MEASURED AC power once under-delivery is sustained
        # (a single cycle may just be scan-interval lag). The sign guard prevents a
        # transient near-zero reading from flipping direction, and we only ever clamp
        # the base DOWN toward reality, never inflate it.
        measured_power = self._measured_battery_power()
        shortfall_active = (
            measured_power is not None
            and self.previous_power != 0
            and (self.previous_power > 0) == (measured_power >= 0)
            and abs(self.previous_power) - abs(measured_power) > self.saturation_backcalc_threshold
        )
        if shortfall_active:
            saturated = self._backcalc_is_saturated(self.previous_power > 0)
            if self._saturation_shortfall_since is None:
                self._saturation_shortfall_since = dt_util.utcnow()
            sustained_s = (
                dt_util.utcnow() - self._saturation_shortfall_since
            ).total_seconds()
            # Fast path: a real limit is active, so the shortfall is genuine
            # saturation — re-anchor after a few cycles. Slow path: no known
            # limit (likely actuator ramp lag), so only re-anchor after a long
            # sustained shortfall as a windup safety net for unmodelled derate.
            # The slow path is skipped when the telemetry itself lags (Anker,
            # #522): the "shortfall" is then a stale reading, and re-anchoring
            # to it yanks the command back every ~15 s and makes the loop hunt.
            if saturated:
                self._saturation_cycles += 1
            else:
                self._saturation_cycles = 0
            if (
                saturated and self._saturation_cycles >= self.saturation_backcalc_cycles
            ) or (
                sustained_s >= self.saturation_backcalc_fallback_s
                and self._delivered_power_reliable()
            ):
                _LOGGER.debug(
                    "PD anti-windup: re-anchoring base %.0fW -> measured %.0fW "
                    "(shortfall %.0fW, saturated=%s, sustained %.0fs)",
                    self.previous_power, measured_power,
                    abs(self.previous_power) - abs(measured_power),
                    saturated, sustained_s,
                )
                self.previous_power = measured_power
                self._saturation_cycles = 0
                self._saturation_shortfall_since = None
        else:
            self._saturation_cycles = 0
            self._saturation_shortfall_since = None

        # Note: Oscillation detection moved to end of method (after checking restrictions)
        # This prevents false positives when controller is paused by time slot restrictions

        # Only process integral if Ki > 0 (integral is enabled)
        if self.ki > 0:
            # DIRECTIONAL RESET: If integral is working AGAINST the current error, it's obsolete
            # Example: integral is positive (wants to charge) but error is negative (should discharge)
            # This means the integral accumulated from old conditions and must be cleared
            integral_sign = 1 if self.error_integral > 0 else (-1 if self.error_integral < 0 else 0)
            error_sign = 1 if error > 0 else (-1 if error < 0 else 0)
            
            if integral_sign != 0 and error_sign != 0 and integral_sign != error_sign:
                # Integral and error have opposite signs - integral is working against the error
                _LOGGER.error("PID DIRECTIONAL CONFLICT: Integral=%.1fW (%s) but Error=%.1fW (%s) - RESETTING integral!",
                            self.error_integral, "charge" if integral_sign > 0 else "discharge",
                            error, "charge" if error_sign > 0 else "discharge")
                self.error_integral = 0.0
                self.sign_changes = 0  # Reset oscillation counter too
            
            # LEAKY INTEGRATOR: Apply decay before adding new error
            # This prevents the integral from growing unbounded and helps it "forget" old errors
            self.error_integral *= self.integral_decay
            
            # Calculate potential new integral value
            new_integral = self.error_integral + error * self.dt
            
            # CONDITIONAL INTEGRATION (Anti-windup):
            # Only accumulate integral if we're NOT saturated at the limits
            # This prevents integral windup when output is already at maximum
            is_saturated_positive = new_integral > self.max_charge_capacity
            is_saturated_negative = new_integral < -self.max_discharge_capacity
            
            if is_saturated_positive:
                self.error_integral = self.max_charge_capacity
                _LOGGER.warning("PID anti-windup: Integral SATURATED at max charge capacity +%dW (not accumulating)", 
                              self.max_charge_capacity)
            elif is_saturated_negative:
                self.error_integral = -self.max_discharge_capacity
                _LOGGER.warning("PID anti-windup: Integral SATURATED at max discharge capacity -%dW (not accumulating)", 
                              self.max_discharge_capacity)
            else:
                # Not saturated, safe to accumulate
                self.error_integral = new_integral
                _LOGGER.debug("PID: Integral updated to %.1fW (within limits)", self.error_integral)
        else:
            # Integral disabled - ensure it stays at zero
            self.error_integral = 0.0
        
        # Time bases for the cadence-dependent terms. The derivative keeps a 1 s floor
        # (dividing by a sub-second dt would amplify noise into a spike); the P-term and
        # rate-limiter scaling use a smaller floor so they stay accurate for sub-second
        # sensors (a 1 s floor there would over-weight fast cadences).
        if stale_safety_recalc:
            # Safety valve: suppress derivative to avoid spike from stale data
            real_dt = self.dt
            scale_dt = self.dt
            error_derivative = 0.0
            self.derivative_filtered = 0.0  # drop stale derivative state
        else:
            base_dt = sensor_elapsed_s if (sensor_elapsed_s and sensor_elapsed_s > 0) else self.dt
            real_dt = max(1.0, min(base_dt, 30.0))
            scale_dt = max(0.1, min(base_dt, 30.0))
            error_derivative_raw = (error - self.previous_error) / real_dt
            # Low-pass the derivative: differentiating a barely-filtered grid signal
            # (2-sample moving average) amplifies PWM/quantization noise, which the D
            # term would otherwise inject into the output. EMA with a real-time alpha.
            d_alpha = real_dt / (self.derivative_tau + real_dt)
            self.derivative_filtered += d_alpha * (error_derivative_raw - self.derivative_filtered)
            error_derivative = self.derivative_filtered
        
        # PID terms
        # The P term is applied incrementally (new_power -= P) every cycle, so it acts
        # as integral action whose effective rate scales with cycle frequency. The loop
        # is now event-driven (variable cadence, ~1 s) rather than a fixed 2 s timer, so
        # scale by real elapsed time normalized to the nominal dt — this keeps the
        # per-second correction, and therefore the tuning, independent of cadence.
        # Cap the cadence multiplier on the incremental (integral-like) P term so the
        # effective per-update gain (kp * ratio) stays within the discrete stability
        # bound. Scaling P up by elapsed/dt is only valid while the loop closes between
        # samples; for a slow sensor the sample interval IS the feedback dead time, so an
        # uncapped step is applied open-loop and oscillates rail-to-rail (Keff > 1).
        p_scale = scale_dt / self.dt
        if self.kp > 0:
            p_scale = min(p_scale, max(1.0, 1.0 / self.kp))
        if stale_safety_recalc:
            p_scale = 0.0  # hold command; no fresh grid data to integrate (see above)
        P = self.kp * error * p_scale
        I = self.ki * self.error_integral
        D = self.kd * error_derivative
        
        # Calculate ADJUSTMENT to apply to current power (incremental control)
        # P term responds to current error
        # D term dampens rapid changes
        pd_adjustment = P + I + D
        
        # Apply adjustment to previous power to get new target
        new_power_raw = self.previous_power - pd_adjustment  # Minus because we're correcting the imbalance
        
        # RATE LIMITER: Prevent abrupt changes that cause overshoot. The configured
        # value is a per-cycle cap calibrated for the nominal dt; scale by real elapsed
        # time so the effective ramp rate (W/s) stays constant under the variable
        # event-driven cadence (otherwise faster cycles would multiply the ramp rate).
        max_change = self.max_power_change_per_cycle * (scale_dt / self.dt)
        power_change = new_power_raw - self.previous_power
        if abs(power_change) > max_change:
            # Clamp the change to maximum allowed rate
            sign = 1 if power_change > 0 else -1
            new_power = self.previous_power + (sign * max_change)
            if self._should_log_rate_limiter(power_change):
                _LOGGER.info(
                    "PD rate limiter: requested_change=%.1fW limit=+/-%.0fW applied_change=%.1fW",
                    power_change,
                    max_change,
                    new_power - self.previous_power,
                )
        else:
            self._clear_rate_limiter_state()
            new_power = new_power_raw
        
        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("PD: Adjustment=%.1fW, Previous power=%.1fW, New target=%.1fW",
                         pd_adjustment, self.previous_power, new_power)
        
        # DIRECTIONAL HYSTERESIS: Prevent rapid switching between charge/discharge
        # If we're changing direction, the new power must overcome the hysteresis threshold
        current_output_sign = 1 if new_power > 0 else (-1 if new_power < 0 else 0)
        self._flip_hyst_suppressed = False
        
        if self.last_output_sign != 0 and current_output_sign != 0:
            if self.last_output_sign != current_output_sign:
                # Direction is changing - check if it overcomes hysteresis.
                # The grid error is checked too: after a suppressed flip the
                # increment base is 0, so |new_power| is just the kp-scaled error
                # and understates the demand — gating on it alone would either
                # block small flips forever (dead zone up to hysteresis/kp) or,
                # with the sign memory zeroed, not at all. The error is the
                # physical demand signal and does not decay across cycles.
                if (
                    abs(new_power) < self.direction_hysteresis
                    and abs(error) < self.direction_hysteresis
                ):
                    _LOGGER.info("PD: Direction change suppressed by hysteresis - output=%.1fW, error=%.1fW < threshold=%dW, staying at 0W",
                                new_power, error, self.direction_hysteresis)
                    new_power = 0
                    current_output_sign = 0
                    self._flip_hyst_suppressed = True
                else:
                    _LOGGER.info("PD: Direction change ALLOWED - output=%.1fW or error=%.1fW > threshold=%dW",
                                abs(new_power), abs(error), self.direction_hysteresis)
        # Log control output
        if self.ki > 0:
            # Calculate integral utilization percentage for monitoring
            if self.error_integral > 0:  # Integral is positive (charging direction)
                integral_percent = (self.error_integral / self.max_charge_capacity) * 100 if self.max_charge_capacity > 0 else 0
            elif self.error_integral < 0:  # Integral is negative (discharging direction)
                integral_percent = (abs(self.error_integral) / self.max_discharge_capacity) * 100 if self.max_discharge_capacity > 0 else 0
            else:
                integral_percent = 0
            
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug("ChargeDischargeController: PD Control - Grid=%.1fW, P=%.1fW, I=%.1fW (%.0f%%), D=%.1fW, Adjustment=%.1fW, New=%.1fW",
                              error, P, I, integral_percent, D, pd_adjustment, new_power)
        else:
            # Integral disabled - simpler log
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug("ChargeDischargeController: PD Control - Grid=%.1fW, P=%.1fW, D=%.1fW, Adjustment=%.1fW, New=%.1fW",
                              error, P, D, pd_adjustment, new_power)
        return new_power

    def _apply_min_power(self, new_power, error):
        """MINIMUM POWER CHECK: avoid inefficient low-power operation.

        A sub-minimum PD output cannot simply be zeroed: zeroing also resets
        ``previous_power``, so the incremental loop restarts from 0 every cycle
        and a steady sub-minimum demand never accumulates up to the minimum —
        a dead zone up to ~minimum/kp where the load is never covered at all.

        Instead, engage AT the minimum when the grid error is large enough that
        the resulting over-correction lands inside the deadband (error >=
        minimum - deadband): that is a stable point the deadband then holds.
        Smaller errors stay idle (also stable) rather than bouncing on/off
        around the minimum. Larger errors bootstrap normal incremental ramping
        from the minimum on the next cycle.
        """
        min_charge = self.min_charge_power
        min_discharge = self.min_discharge_power
        if new_power > 0 and min_charge > 0 and new_power < min_charge:
            if -error >= min_charge - self.deadband:
                _LOGGER.debug("PD: Charge power %.1fW below minimum %dW, engaging at minimum (error=%.1fW)",
                              new_power, min_charge, error)
                return min_charge
            _LOGGER.debug("PD: Charge power %.1fW below minimum %dW, setting to idle",
                          new_power, min_charge)
            return 0
        if new_power < 0 and min_discharge > 0 and abs(new_power) < min_discharge:
            if error >= min_discharge - self.deadband:
                _LOGGER.debug("PD: Discharge power %.1fW below minimum %dW, engaging at minimum (error=%.1fW)",
                              abs(new_power), min_discharge, error)
                return -min_discharge
            _LOGGER.debug("PD: Discharge power %.1fW below minimum %dW, setting to idle",
                          abs(new_power), min_discharge)
            return 0
        return new_power

    def _apply_relay_dwell(self, new_power, error, stale_recalc=False):
        """RELAY ANTI-CHATTER (shut-off dwell).

        When the controller decides to send the battery back to idle, keep it
        engaged at minimum power (never above the power already flowing) for at
        least ``_relay_cooldown_s`` seconds first, so
        the relay doesn't click off the moment demand falls and back on when it
        returns. The dwell is timed from the instant idle was FIRST requested
        (``_relay_shutoff_since``), not from when the battery engaged, so it always
        delivers the full hold even after a long active run.

        Only the active->idle transition is gated; charge<->discharge flips keep the
        relay engaged anyway. A large imbalance bypasses the hold (cost-capped: we
        only hold while the over/under-shoot stays small, ~3x deadband), so a sudden
        real load isn't left on the grid. The cap measures imbalance BEYOND the power
        the battery was already handling: at shut-off the grid swings by
        ~previous_power (the battery's own delivery now reads as grid export/import),
        so comparing raw error would trip the cap on every shut-off above ~3x deadband
        and skip the hold entirely.

        EXCEPTION to the bypass: a zero that comes from a zero-cross-suppressed
        flip (``_zero_cross_since`` armed) is not a real idle decision — the PD
        wants the OPPOSITE direction, and once the flip passes the settle window
        the relay stays engaged in that direction anyway. Bypassing there dropped
        the relay for exactly the settle window on every direction swing (constant
        chatter under a volatile adjusted sensor, e.g. an excluded A/C riding solar
        clouds), so a suppressed flip always holds: the wrong-direction cost is
        min power for at most the settle window.

        ``stale_recalc`` marks a pass without a new meter sample: its command is
        the frozen previous one (the held minimum), not a fresh "active" decision,
        so an armed timer must survive it (same trap as #117 in the zero-cross hold).

        Returns the (possibly held) power and manages the dwell timer as a side effect.
        """
        if stale_recalc and self._relay_shutoff_since is not None:
            return new_power
        suppressed_flip = self._zero_cross_since is not None
        wants_idle = (
            self._relay_cooldown_s > 0
            and new_power == 0
            and self.previous_power != 0
            and (
                suppressed_flip
                or abs(error) - abs(self.previous_power)
                < max(self.deadband * 3, RELAY_COOLDOWN_HOLD_POWER)
            )
        )
        if not wants_idle:
            # Battery is active (or a large imbalance bypassed the hold): re-arm.
            self._relay_shutoff_since = None
            return new_power

        if self._relay_shutoff_since is None:
            self._relay_shutoff_since = dt_util.utcnow()
        held_s = (dt_util.utcnow() - self._relay_shutoff_since).total_seconds()
        if held_s >= self._relay_cooldown_s:
            # Dwell satisfied; let the battery fall to idle and re-arm for next time.
            self._relay_shutoff_since = None
            return new_power

        # Select the minimum power required to hold the current direction.
        requested_hold_w = (
            self.min_charge_power
            if self.previous_power > 0
            else self.min_discharge_power
        ) or RELAY_COOLDOWN_HOLD_POWER

        # Never hold above the power already flowing.
        capped_hold_w = min(requested_hold_w, abs(self.previous_power))

        # Preserve the direction of the previous power flow.
        held_power = capped_hold_w if self.previous_power > 0 else -capped_hold_w

        _LOGGER.debug(
            "Relay cooldown: holding %s engaged at %.0fW "
            "(previous=%.0fW, requested=%.0fW, elapsed=%.0f/%.0fs)",
            "charge" if held_power > 0 else "discharge",
            abs(held_power),
            self.previous_power,
            requested_hold_w,
            held_s,
            self._relay_cooldown_s,
        )

        return held_power

    def _cap_until_started(self, new_power, error):
        """While the battery has not started, the PD order may not grow past the demand.

        A Zendure 2400 AC+ sent from idle to charge reads 0 W for 10-18 s before
        it starts. The incremental law integrates the export all that time and
        winds the order up to the rating; the battery then starts at it against a
        few hundred watts of surplus, the import kicks the order back to idle,
        and the next start is slow again: a cycle every ~20 s. Capped at the
        deadbeat value (measured - error, the feedforward's order) it can still
        grow to the real demand, only not past it. Not before ENGAGE_CAP_GRACE_S:
        a battery that starts normally has not shown power yet on lagging
        telemetry, and capping it then only slowed it.

        A battery that has started but still reads 0 W leaves the meter near
        balance, and the deadbeat near 0 with it: capping there cut a right order.
        So not on telemetry known to trail (Anker, #522), nor while the meter asks
        to take back part of the order, which only a started battery explains.

        shortcut: a started battery read 2 s late with its order still short of
        the demand is cut for a moment; one sample cannot tell it from a wound-up
        order, so use the meter's history if a slow-polled battery shows it.
        The fleet's summed power decides here. With several batteries charging
        one may deliver while another starts: see _cap_while_one_starts. On a
        discharge the ceiling in the mixed-fleet guards already does that job.
        """
        sign = (self.previous_power > 0) - (self.previous_power < 0)
        if len(self.coordinators) > 1 and new_power > 0:
            # Kept before the second one joins: its first seconds need it.
            now = dt_util.utcnow()
            measured = getattr(self, "_measured_battery_power", lambda: None)()
            self._recent_demand_w = [
                (at, demand) for at, demand in getattr(self, "_recent_demand_w", ())
                if (now - at).total_seconds() <= (
                    START_READING_MAX_S
                    if ChargeDischargeController._charge_readings_trail(self)
                    else ENGAGE_CAP_GRACE_S
                )
            ] + ([] if measured is None else [(now, measured - error)])
        if sign != getattr(self, "_order_sign", 0):
            self._order_sign = sign
            self._order_sign_since = dt_util.utcnow()
        if sign == 0 or (new_power > 0) - (new_power < 0) != sign:
            return new_power
        charging = [
            c for c in self.coordinators
            if (getattr(c, "commanded_charge_power", 0) or 0) > 0
            and not ChargeDischargeController._is_battery_manual_owned(c)
            and c not in getattr(self, "_manual_slot_owned", ())
        ] if sign > 0 and len(self.coordinators) > 1 else []
        if len(charging) > 1:
            return ChargeDischargeController._cap_while_one_starts(
                self, new_power, error, charging
            )
        if (
            not self._delivered_power_reliable()
            or 0 < self.previous_power * error < self.previous_power ** 2
        ):
            return new_power
        age_s = (dt_util.utcnow() - self._order_sign_since).total_seconds()
        if not ENGAGE_CAP_GRACE_S <= age_s < DISCHARGE_ENGAGE_GRACE_S:
            return new_power
        measured = self._measured_battery_power()
        if measured is None or sign * measured >= min(
            ENGAGE_STARTED_W, 0.5 * abs(self.previous_power)
        ):
            return new_power
        deadbeat = measured - error
        capped = min(new_power, max(deadbeat, 0.0)) if sign > 0 else max(new_power, min(deadbeat, 0.0))
        if capped != new_power:
            _LOGGER.debug(
                "PD: battery not started (%.0fW measured %.1fs after the order), "
                "capping %.0fW at the demand %.0fW",
                measured, age_s, new_power, capped,
            )
        return capped

    def _cap_while_one_starts(self, new_power, error, charging):
        """_cap_until_started for several charging batteries, judged one by one.

        A Zendure starting next to a Venus that covers the whole surplus leaves
        the meter near balance with its order still pending, so neither the
        summed power nor the meter tells it has not started. While any battery
        is starting, the total order may not pass the largest demand of the last
        ENGAGE_CAP_GRACE_S; one sample would cut a right order whenever the
        meter moves before the readings do.
        """
        if not self._delivered_power_reliable() or not self._recent_demand_w:
            return new_power
        now = dt_util.utcnow()
        until = getattr(self, "_start_seen_until", None)
        if until is not None and now < until:
            return self.previous_power  # the hand-over is still settling
        starting = [
            c for c in charging if ChargeDischargeController._is_battery_starting(self, c)
        ]
        covered = [c for c in getattr(self, "_covered_starts", ()) if c in charging]
        if covered and (
            error >= 0.5 * sum(c.commanded_charge_power for c in covered)
            or any(c not in starting for c in covered)
        ):
            # It has started: its reading says so, or the meter jumped by the share
            # that was pending and the reading is on the way. The others give that
            # share back (see _cover_starting_share), so the total is already right.
            self._start_seen_until = now + timedelta(seconds=max(
                ENGAGE_CAP_GRACE_S,
                *(c.capabilities.readback_latency_s or 0.0 for c in covered),
            ))
            return self.previous_power
        if not starting:
            return new_power
        capped = min(new_power, max(0.0, *(demand for _at, demand in self._recent_demand_w)))
        if capped != new_power:
            _LOGGER.debug(
                "PD: %s not started, capping %.0fW at the demand %.0fW",
                ", ".join(c.name for c in starting), new_power, capped,
            )
        return capped

    def _charge_readings_trail(self) -> bool:
        """Whether a charging battery that has started reads far from its order.

        A Venus v3 is read every 2-4 s: for that long after an order the meter has
        moved and its reading has not, so measured - error is not the demand.
        """
        for coordinator in self.coordinators:
            order = getattr(coordinator, "commanded_charge_power", 0) or 0
            if (
                ChargeDischargeController._is_battery_manual_owned(coordinator)
                or coordinator in getattr(self, "_manual_slot_owned", ())
                or order <= 0
                or ChargeDischargeController._is_battery_starting(self, coordinator)
            ):
                continue
            delivered = self._coordinator_delivered_power(coordinator)
            if delivered is not None and abs(delivered - order) > max(100.0, 0.2 * order):
                return True
        return False

    def _start_readings_trail(self) -> bool:
        """Whether a deadbeat order would use a reading a start has left behind.

        From the moment one of several charging batteries is seen to start until
        the others read what they were told to give back.
        """
        until = getattr(self, "_start_seen_until", None)
        if until is None:
            return False
        now = dt_util.utcnow()
        return now < until or (
            (now - until).total_seconds() < START_READING_MAX_S
            and ChargeDischargeController._charge_readings_trail(self)
        )

    def _cover_starting_share(self, allocation, headroom_w) -> dict:
        """Let the charging batteries cover the share of one still starting.

        The split hands a starting battery its share at once, and the others drop
        by it: ~1 kW went to the grid for the 12-17 s a Zendure takes. They keep
        carrying it, inside their limits and ``headroom_w``, until it starts. The
        PD's total stays the demand, so nothing winds up meanwhile.
        """
        until = getattr(self, "_start_seen_until", None)
        if (
            not self._delivered_power_reliable()
            or until is not None and dt_util.utcnow() < until
        ):
            return allocation
        active = [c for c, power in allocation.items() if power > 0]
        starting = [
            c for c in active if ChargeDischargeController._is_battery_starting(self, c)
        ]
        spare = {
            c: max(0.0, self._battery_power_limit(c, True) - allocation[c])
            for c in active if c not in starting
        }
        total_spare = sum(spare.values())
        cover = min(sum(allocation[c] for c in starting), total_spare, headroom_w)
        if cover <= 0:
            return allocation
        self._covered_starts = starting
        return allocation | {
            c: allocation[c] + int(cover * room / total_spare / 5) * 5
            for c, room in spare.items()
        }

    def _is_battery_starting(self, coordinator) -> bool:
        """Whether a battery ordered to charge has yet to deliver since it began.

        A slow actuator counts from its first order. Any other battery gets the
        grace first: it normally delivers within it.
        """
        delivered = self._coordinator_delivered_power(coordinator)
        if delivered is None:
            return False
        capabilities = coordinator.capabilities
        slow = capabilities.actuator_latency_s > HOT_PATH_READBACK_MAX_LATENCY_S
        since = getattr(self, "_charge_engage_started", {}).get(coordinator)
        order = coordinator.commanded_charge_power
        if order <= 0 or since is None:
            return slow and delivered < ENGAGE_STARTED_W
        silent = delivered < min(ENGAGE_STARTED_W, 0.5 * order)
        age_s = (dt_util.utcnow() - since).total_seconds()
        if age_s < max(ENGAGE_CAP_GRACE_S, capabilities.readback_latency_s or 0.0):
            return slow and silent
        if not silent:
            # A short dip to 0 W later on is not another start.
            self._engage_delivered[coordinator] = since
            return False
        engage_grace_s = capabilities.engage_grace_s
        if engage_grace_s is None:
            engage_grace_s = DISCHARGE_ENGAGE_GRACE_S
        return age_s < engage_grace_s and self._engage_delivered.get(coordinator) != since

    def _apply_zero_cross_hold(self, new_power, error, stale_recalc=False):
        """ZERO-CROSS HOLD (direction-flip dwell).

        On a downward load step the discharging battery keeps delivering its old
        setpoint for the actuator settle time (~3-6 s measured), so the grid shows
        a transient export of hundreds of watts. The incremental PD (request =
        previous + Kp*error...) crosses zero on that transient and, if charging is
        allowed, emits a real charge command — assigned to another battery while
        the assignment loop zeroes the discharger. Result: 0 W discharge with the
        house importing, then the PD swings back — ping-pong every 1-3 min. The
        direction hysteresis (magnitude-based, ~60 W) cannot stop a -500/-1500 W
        transient, and the relay dwell only gates active->idle, not flips.

        Gate: the first cycle that requests the OPPOSITE direction to
        ``last_output_sign`` is clamped to 0 and arms ``_zero_cross_since``; the
        flip only passes once the opposite-direction request has persisted for the
        settle window. A transient export collapses back to the previous direction
        within a couple of cycles and re-arms the timer; a legitimate sustained
        surplus flips after the window (a few seconds' delay, harmless). Requests
        of 0 or of the previous direction pass through untouched and re-arm.

        Runs on every control path (PD, feedforward, no-PD) and BEFORE the
        min-power floor, so a suppressed flip can never be bootstrapped up to
        pd_min_charge_power; the relay dwell downstream then decides whether the
        previous battery holds at minimum power or drops to 0.

        ``stale_recalc`` marks the safety recalculation that runs on a silent
        sensor: its 0 W command is the frozen previous command, not a fresh idle
        decision, so the armed timer must survive it.
        """
        requested_sign = 1 if new_power > 0 else (-1 if new_power < 0 else 0)
        # Consume once: no-PD paths never reach _compute_pd_new_power, so a flag
        # left over from an earlier PD cycle must not survive into them.
        hyst_suppressed, self._flip_hyst_suppressed = self._flip_hyst_suppressed, False
        if stale_recalc and requested_sign == 0 and self._zero_cross_since is not None:
            # Issue #117: on a sensor slower than the stale window, every
            # stale recalc in between cleared the timer, so the flip re-armed at
            # 0.0s on each fresh sample and could never accumulate the window.
            return new_power
        if (
            requested_sign == 0
            and self._zero_cross_since is not None
            and hyst_suppressed
        ):
            # Issue #849: the 0 W is the direction hysteresis suppressing a
            # sub-threshold flip, not an idle decision. Clearing the timer here
            # made ALLOWED/suppressed cycles alternate and never reach the window.
            return new_power
        if (
            self.last_output_sign == 0
            or requested_sign == 0
            or requested_sign == self.last_output_sign
        ):
            self._zero_cross_since = None
            return new_power

        # Window: at least the fixed floor, stretched for slow actuators (2x
        # latency ~= command->ramp + telemetry grain; Zendure 3.0 s -> 6 s).
        latency_s = max(
            (c.capabilities.actuator_latency_s for c in self.coordinators),
            default=0.0,
        )
        window_s = max(PD_ZERO_CROSS_MIN_HOLD_S, 2.0 * latency_s)

        now = dt_util.utcnow()
        if self._zero_cross_since is None:
            self._zero_cross_since = now
        held_s = (now - self._zero_cross_since).total_seconds()
        if held_s >= window_s:
            self._zero_cross_since = None
            _LOGGER.info(
                "PD zero-cross hold: %s request persisted %.1fs >= %.1fs, allowing direction flip (%.0fW)",
                "charge" if requested_sign > 0 else "discharge",
                held_s, window_s, new_power,
            )
            return new_power
        _LOGGER.info(
            "PD zero-cross hold: suppressing %s->%s flip (%.0fW, error=%.0fW) while actuator settles (%.1fs/%.1fs)",
            "charge" if self.last_output_sign > 0 else "discharge",
            "charge" if requested_sign > 0 else "discharge",
            new_power, error, held_s, window_s,
        )
        return 0

    def _check_solar_forecast_health(self):
        """Raise one repair per run when the solar forecast stays unreadable.

        Every consumer degrades quietly on its own: the charge delay unlocks for the
        rest of the day, ``_should_activate_grid_charging`` switches to conservative
        mode and books grid slots as if the day had no sun, and
        ``_remaining_solar_today_kwh`` simply returns 0. So a dead forecast sensor
        costs money without ever surfacing anywhere the user looks.

        Only a sensor that IS configured can be broken; leaving it unset is a
        deliberate choice that merely disables the features above. The delay is long
        enough to ride out a provider outage or the midnight rollover gap that
        ``_forecast_grace_s`` already covers for the delay latch itself.
        """
        issue_id = f"solar_forecast_unusable_{self.config_entry.entry_id}"

        forecast = read_solar_forecast_kwh(self.hass, self)
        usable = forecast is not None
        remaining_sensor = get_configured_solar_forecast_sensor(self, "remaining")
        today_sensor = get_configured_solar_forecast_sensor(self, "today")
        configured = bool(remaining_sensor or today_sensor)

        if usable or not configured:
            self._solar_forecast_bad_since = None
            if not self._solar_forecast_issue_cleared:
                self._solar_forecast_issue_cleared = True
                self._solar_forecast_issue_created = False
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        mono = time.monotonic()
        if self._solar_forecast_bad_since is None:
            self._solar_forecast_bad_since = mono
            return
        if (
            self._solar_forecast_issue_created
            or mono - self._solar_forecast_bad_since < FORECAST_DATA_ISSUE_DELAY_S
        ):
            return

        self._solar_forecast_issue_created = True
        self._solar_forecast_issue_cleared = False
        _LOGGER.warning(
            "Solar forecast sensor %s unreadable for over %.0f minutes - charge delay, "
            "grid-charge decisions and remaining-solar estimates are running blind",
            remaining_sensor or today_sensor, FORECAST_DATA_ISSUE_DELAY_S / 60,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="solar_forecast_unusable",
            translation_placeholders={
                "sensor": remaining_sensor or today_sensor,
                "minutes": f"{FORECAST_DATA_ISSUE_DELAY_S / 60:.0f}",
            },
        )

    def _check_solar_forecast_migration(self) -> None:
        """Nudge legacy whole-day forecast users towards the remaining sensor.

        The legacy sensor remains a supported fallback throughout the migration;
        this Repair is informational and never changes the configured forecast or
        affects control.  Always delete the stable issue id when it no longer
        applies so a config-flow update resolves it immediately.
        """
        issue_id = f"solar_forecast_remaining_recommended_{self.config_entry.entry_id}"
        legacy_sensor = get_configured_solar_forecast_sensor(self, "today")
        remaining_sensor = get_configured_solar_forecast_sensor(self, "remaining")
        if legacy_sensor and not remaining_sensor:
            if not getattr(self, "_solar_forecast_migration_issue_created", False):
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    is_persistent=True,
                    issue_domain=DOMAIN,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="solar_forecast_remaining_recommended",
                    translation_placeholders={"sensor": legacy_sensor},
                )
                self._solar_forecast_migration_issue_created = True
            return

        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._solar_forecast_migration_issue_created = False

    def _check_missing_configured_sensors(self) -> None:
        """Name configured sensors whose entity does not exist (#419).

        The options flow keeps a stored sensor when the entity picker could not
        render it, so a reference to a deleted or renamed entity would otherwise
        be invisible and unclearable: this issue is what makes it actionable.
        The delay rides out a restart, when the integration that provides the
        entity may not have finished setting up yet.
        """
        issue_id = f"configured_sensor_missing_{self.config_entry.entry_id}"
        missing = sorted(
            entity
            for entity in (
                self.config_entry.data.get(key)
                for key in (
                    "consumption_sensor",
                    CONF_OFFGRID_POWER_SENSOR,
                    CONF_SOLAR_PRODUCTION_SENSOR,
                    CONF_SOLAR_FORECAST_SENSOR,
                    CONF_SOLAR_FORECAST_REMAINING_SENSOR,
                )
            )
            if entity and self.hass.states.get(entity) is None
        )

        if not missing:
            self._missing_sensors_since = None
            if (
                self._missing_sensors_reported is not None
                or not self._missing_sensors_issue_cleared
            ):
                self._missing_sensors_reported = None
                self._missing_sensors_issue_cleared = True
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        mono = time.monotonic()
        if self._missing_sensors_since is None:
            self._missing_sensors_since = mono
            return
        if (
            self._missing_sensors_reported == missing
            or mono - self._missing_sensors_since < MISSING_SENSOR_ISSUE_DELAY_S
        ):
            return

        self._missing_sensors_reported = missing
        self._missing_sensors_issue_cleared = False
        _LOGGER.warning(
            "Configured sensor(s) %s do not exist in Home Assistant - Omnibattery "
            "keeps the stored reference; pick a replacement in the options flow",
            ", ".join(missing),
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="configured_sensor_missing",
            translation_placeholders={"sensors": ", ".join(missing)},
        )

    @staticmethod
    def _sensor_report_time(sensor_state):
        """Return the publication timestamp available on a Home Assistant state."""
        if sensor_state is None:
            return None
        return (
            getattr(sensor_state, "last_reported", None)
            or getattr(sensor_state, "last_updated", None)
        )

    def _observe_sensor_cadence(self, sensor_report_time):
        """Feed one actual sensor publication into the slow-sensor detector.

        The control loop is deliberately allowed to run slower than the grid meter
        (battery I/O can occupy it for several seconds).  Therefore cadence must be
        measured from state publications, not from the times at which the control loop
        happens to sample ``hass.states``.  The state-change callback calls this for
        every publication; the control loop also calls it as a fallback.  The timestamp
        makes the two paths idempotent.
        """
        if sensor_report_time is None:
            return None

        previous_report_time = getattr(
            self, "_last_sensor_cadence_time", None
        )
        if previous_report_time == sensor_report_time:
            return None
        self._last_sensor_cadence_time = sensor_report_time

        if previous_report_time is None:
            return None

        sensor_elapsed_s = (
            sensor_report_time - previous_report_time
        ).total_seconds()
        if sensor_elapsed_s > 0:
            ChargeDischargeController._check_sensor_cadence(
                self, sensor_elapsed_s
            )
            return sensor_elapsed_s
        return None

    def _track_control_sample(self, sensor_value):
        """Record whether the transformed meter value is new for control.

        ``last_reported`` answers whether the meter is alive, not whether the
        incremental controller has a new measurement to act on.  The transformed
        value is the only meter input used by the controller, so it is also the
        appropriate fingerprint: changes to unrelated state attributes do not
        reapply P/D, while unit changes that alter the transformed value still do.
        """
        previous_value = getattr(self, "_last_control_sample_value", None)
        is_new = previous_value is None or sensor_value != previous_value
        self._last_control_sample_value = sensor_value
        self._control_sample_is_new = is_new
        return is_new

    def _track_sensor_report(self, sensor_state, sensor_value=None):
        """Track real sensor publications, including unchanged state reports.

        Home Assistant leaves ``last_updated`` unchanged when an integration
        republishes the same state and attributes. ``last_reported`` still advances,
        so it is the correct source for cadence and stale-data health. The fallback
        keeps compatibility with State-like objects from older Home Assistant versions.

        ``sensor_value`` is optional to preserve the helper's State-like test/API
        compatibility. Production control paths pass the value returned by
        ``_apply_meter_transform`` so health tracking and control freshness remain
        separate.
        """
        sensor_report_time = ChargeDischargeController._sensor_report_time(
            sensor_state
        )
        previous_report_time = self._last_sensor_report_time
        self._last_sensor_report_time = sensor_report_time
        is_stale = (
            previous_report_time is not None
            and sensor_report_time == previous_report_time
        )
        sensor_elapsed_s = (
            (sensor_report_time - previous_report_time).total_seconds()
            if previous_report_time is not None and sensor_report_time is not None
            else None
        )
        ChargeDischargeController._observe_sensor_cadence(
            self, sensor_report_time
        )
        if sensor_value is not None:
            ChargeDischargeController._track_control_sample(self, sensor_value)
        return sensor_report_time, sensor_elapsed_s, is_stale

    def _observe_consumption_report(self, event):
        """Record a state publication for health without scheduling control.

        ``EVENT_STATE_REPORTED`` is intentionally cadence-only. A changed state
        still schedules through its separate callback; repeated P1 publications
        are consumed here and by the watchdog without re-running incremental P/D.
        """
        entity_id = event.data.get("entity_id")
        if entity_id and entity_id != self.consumption_sensor:
            return None
        new_state = event.data.get("new_state")
        report_time = ChargeDischargeController._sensor_report_time(new_state)
        if report_time is None:
            report_time = event.data.get("last_reported")
        return self._observe_sensor_cadence(report_time)

    def _check_sensor_cadence(self, sensor_elapsed_s):
        """Raise a repair while the main sensor cadence is slow, clear it when it recovers.

        Slow sensors remain supported up to the stale tolerance. The repair is
        guidance about control quality, not a rejection of the sensor. Only positive,
        real update intervals reach the debounce; watchdog ticks report 0 and must
        not reset its streak.

        Debounced over consecutive intervals: a single long gap is far more likely to be
        an outage or a restart than the configured cadence, because the stored sensor
        timestamp is not advanced while the sensor reads unavailable, so the first sample
        after any downtime measures the whole gap.

        The repair describes the sensor as it behaves now, so a cadence that recovers
        must clear it: SLOW_SENSOR_RECOVERY_INTERVALS consecutive fast intervals delete
        the issue, whether it was created in this run or persisted from an earlier one.
        Creating needs only SLOW_SENSOR_WARN_INTERVALS, so the asymmetry is the
        hysteresis that keeps a sensor hovering around the threshold from churning
        create/delete. Each transition acts once per streak.

        A repair persisted from an earlier run is cleared by the same recovery streak,
        so it survives roughly SLOW_SENSOR_RECOVERY_INTERVALS publications into a new
        run before disappearing.
        """
        if sensor_elapsed_s is None or sensor_elapsed_s <= 0:
            return

        issue_id = f"slow_main_sensor_{self.config_entry.entry_id}"
        if sensor_elapsed_s < SLOW_SENSOR_WARNING_INTERVAL_S:
            self._slow_sensor_intervals = 0
            self._fast_sensor_intervals += 1
            if self._fast_sensor_intervals == SLOW_SENSOR_RECOVERY_INTERVALS:
                self._slow_sensor_issue_created = False
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        self._fast_sensor_intervals = 0
        self._slow_sensor_intervals += 1
        if (
            self._slow_sensor_intervals < SLOW_SENSOR_WARN_INTERVALS
            or self._slow_sensor_issue_created
        ):
            return
        self._slow_sensor_issue_created = True
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="slow_main_sensor",
            translation_placeholders={
                "sensor": self.consumption_sensor,
                "observed_interval": f"{sensor_elapsed_s:.0f}",
                "warning_interval": f"{SLOW_SENSOR_WARNING_INTERVAL_S:.0f}",
                "stale_limit": f"{MAX_SENSOR_STALE_S:.0f}",
            },
        )

    def _check_main_sensor_liveness(self, now=None):
        """Raise a repair while the main grid sensor has stopped publishing.

        The slow-sensor repair next door is publication-driven, so it can only
        describe a meter that still speaks. A meter that stops entirely produces
        no further publications and therefore never reaches it - the one failure
        that matters most is the one that says nothing (issue #452).

        Both flavours land here, which is why this is judged on the age of the
        last real publication rather than on the sensor's current state:

        * unavailable/unknown/missing - ``_apply_meter_transform`` returns None
          and the cycle returns early, logging once at debug.
        * frozen on a valid value - a wedged P1 bridge, or a template sensor
          whose inputs stopped moving. Nothing is logged at all, because from
          the state machine's point of view the entity is perfectly healthy.

        In both cases the meter's own last publication stops advancing. A meter
        that has not published a usable reading at all in this run has no
        publication to age, so its age counts from when this check started
        waiting for one, once Home Assistant has finished starting. A crash
        skips the unload that idles the batteries, and most brands hold the
        last command on their own, so without this a meter that never comes
        back would leave that command running with no repair raised. Past
        MAX_SENSOR_STALE_S the stale safety recalculation zeroes the P scale and
        the derivative, so the loop holds its last command; past
        MAIN_SENSOR_DEAD_S this check sets ``_main_sensor_dead`` and
        ``_apply_dead_meter_fallback`` stops automatic control, so the exposure
        is bounded in time rather than only by the SOC blockers.

        Called before every early return in the cycle, for the same reason the
        other health checks are: manual mode, a block or a predictive handler
        taking ownership must not starve it, or an issue raised earlier could
        never be cleared.
        """
        if not self.consumption_sensor:
            self._main_sensor_dead = False
            return
        issue_id = f"dead_main_sensor_{self.config_entry.entry_id}"

        report_time = self._live_sensor_report_time()
        waiting = report_time is None
        if waiting:
            # Never a usable reading in this run. While Home Assistant is still
            # starting, the integration behind the meter may simply not be set
            # up yet; after that, the wait itself is the age. Once started it
            # keeps counting, so a shutdown cannot release the fallback.
            if (
                self._meter_wait_since is None
                and self.hass.state == CoreState.running
            ):
                self._meter_wait_since = (
                    now if isinstance(now, _datetime) else dt_util.utcnow()
                )
            report_time = self._meter_wait_since
        age_s = (
            self._sensor_age_seconds(report_time, now)
            if report_time is not None
            else 0.0
        )

        if age_s < MAIN_SENSOR_DEAD_S:
            self._main_sensor_dead = False
            # Not known yet on the first check: the issue is persistent, so one
            # raised before a restart is restored as active, and only this check
            # would ever clear it.
            if self._dead_sensor_issue_created is not False:
                self._dead_sensor_issue_created = False
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        self._main_sensor_dead = True
        self._main_sensor_never_reported = waiting
        if self._last_valid_meter_publication is None and not waiting:
            # Pin the age to the tracked read time: the fallback clears that
            # timestamp, and without a high-water mark the age would collapse
            # to 0 and release the fallback the very next cycle.
            self._last_valid_meter_publication = report_time
        if self._dead_sensor_issue_created:
            return
        self._dead_sensor_issue_created = True
        # Raised ahead of the fallback in the same cycle, so previous_power is
        # still the command that ran blind. Without a reading in this run there
        # is no such command to name: what may still be running is whatever the
        # battery was told before the restart. The warning log belongs to the
        # fallback, which is what actually acts on it.
        placeholders = {
            "sensor": self.consumption_sensor,
            "minutes": f"{age_s / 60:.0f}",
        }
        if waiting:
            translation_key = "dead_main_sensor_since_start"
        else:
            translation_key = "dead_main_sensor"
            placeholders["power"] = f"{abs(self.previous_power):.0f}"
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )

    async def _apply_dead_meter_fallback(self) -> bool:
        """Stop automatic control while the main grid sensor is dead.

        ``_check_main_sensor_liveness`` decides; this acts. Holding the last
        command against a house nobody is reading is bounded only by the SOC
        blockers, so once the meter has been silent for MAIN_SENSOR_DEAD_S every
        automatic battery goes to 0W and stays there until it publishes again.
        An immediate stop rather than a ramp: the command has already run blind
        for minutes, and the operation blocks stop the same way.

        The caller places this after manual mode, manual slots and max-SOC
        balancing, which are not driven by the meter, and before predictive
        dispatch: a predictive grid charge regulates its import ceiling on the
        meter too, so it is released rather than left charging blind.
        ``_set_battery_power`` already skips batteries a user owns.

        Entering resets the controller the way a restart would: no PD state,
        filter or sample timestamp survives the outage, so the first reading
        after recovery goes through the first-execution initialisation instead
        of integrating a gap of minutes as one sample.

        Returns True while the fallback owns the cycle.
        """
        if not self._main_sensor_dead:
            if self._dead_meter_fallback_engaged:
                self._dead_meter_fallback_engaged = False
                _LOGGER.info(
                    "Grid sensor %s is publishing again - resuming automatic control",
                    self.consumption_sensor,
                )
            return False

        if not self._dead_meter_fallback_engaged:
            self._dead_meter_fallback_engaged = True
            if self._main_sensor_never_reported:
                _LOGGER.warning(
                    "Grid sensor %s has not published a valid reading in the %.0f "
                    "minutes since Home Assistant started - stopping automatic "
                    "battery control, in case a battery still runs a command from "
                    "before the restart, until it reports",
                    self.consumption_sensor, MAIN_SENSOR_DEAD_S / 60,
                )
            else:
                _LOGGER.warning(
                    "Grid sensor %s has not published for over %.0f minutes - stopping "
                    "automatic battery control (command was %.0fW) until it reports again",
                    self.consumption_sensor, MAIN_SENSOR_DEAD_S / 60, self.previous_power,
                )
            if self.grid_charging_active:
                self._clear_predictive_runtime("dead_meter")
            self.error_integral = 0.0
            self.previous_error = 0.0
            self.derivative_filtered = 0.0
            self.sign_changes = 0
            self.last_error_sign = 0
            self.previous_sensor = None
            self._zero_cross_since = None
            self._clear_rate_limiter_state()
            self._grid_filter_ema = None
            self._last_sensor_report_time = None
            self._last_control_sample_value = None
            self._control_sample_is_new = True
            self._stale_cycles = 0
            self.first_execution = True

        # Re-asserted every cycle: the bus-load skip makes repeats free, and a
        # battery that was unreachable when the fallback engaged still gets it.
        for coordinator in self.coordinators:
            await self._set_battery_power(coordinator, 0, 0)
        self.previous_power = 0
        self.last_output_sign = 0
        self._active_discharge_batteries = []
        self._active_charge_batteries = []
        self._phase_safety_pending = False
        return True

    def _live_sensor_report_time(self):
        """Return when the meter itself last published, not when we last read it.

        ``_last_sensor_report_time`` is written by the two control paths that
        reach the grid read. Every cycle that returns earlier - manual mode, an
        operation block, a predictive handler that owns the cycle without
        reaching its own read - leaves it untouched, so it ages while a
        perfectly healthy meter keeps publishing every second. Judging liveness
        on it therefore reports the controller's own early returns as a dead
        meter: a P1 reading once a second raised this repair after five minutes
        of price-blocked discharge.

        The entity's ``last_reported`` is the meter's own clock, so it answers
        the question this repair asks. It counts only while the state still
        transforms to a reading: ``unavailable``/``unknown`` keeps being
        republished, and treating that as a publication would hide exactly the
        silence this check exists to name.

        A valid reading therefore stamps its own high-water mark, which is what
        the ``unavailable`` branch falls back to. Reaching for the tracked read
        time there would re-open this same bug from the other side: a two-second
        meter reload during a half-hour block would inherit that frozen
        timestamp and report half an hour of silence. This check runs on every
        cycle ahead of the early returns, so the high-water mark keeps up with
        the meter whatever the control path does.
        """
        state = self.hass.states.get(self.consumption_sensor)
        if self._apply_meter_transform(state) is None:
            # Nothing usable right now: report when it was last usable.
            return self._last_valid_meter_publication or self._last_sensor_report_time
        published = self._sensor_report_time(state)
        if published is None:
            return self._last_valid_meter_publication or self._last_sensor_report_time
        previous = self._last_valid_meter_publication
        if previous is None or published > previous:
            self._last_valid_meter_publication = published
        return self._last_valid_meter_publication

    def _sensor_age_seconds(self, sensor_report_time, now=None):
        """Return the real age of the current grid sample."""
        reference_time = now if isinstance(now, _datetime) else dt_util.utcnow()
        return max(0.0, (reference_time - sensor_report_time).total_seconds())

    def _sensor_is_within_stale_tolerance(self, sensor_report_time, now=None):
        """Return whether the latest grid sample must remain authoritative."""
        return (
            ChargeDischargeController._sensor_age_seconds(
                self, sensor_report_time, now
            )
            <= self._max_sensor_stale_s
        )

    async def async_on_homeassistant_stop(self) -> None:
        """Rest NOM and flush the daily accumulators when Home Assistant stops.

        Home Assistant does not unload the entries when it stops, so without
        this the restart reloads the last throttled (~5 min) save and the daily
        TOTAL_INCREASING sensors step backwards (#956). Accumulation is frozen
        first, so nothing is counted after the save.
        """
        self._accumulation_frozen = True
        try:
            if ChargeDischargeController._offgrid_former(self) is not None:
                # In island the supports would keep their last command through
                # the restart, against a former nobody regulates for.
                for coordinator in self.coordinators:
                    await self._set_battery_power(coordinator, 0, 0)
            await self._autonomous_mode_mgr.async_rest_all()
        finally:
            if self._consumption_tracker is not None:
                await self._consumption_tracker.async_save_all()
            directional = getattr(self, "_directional_energy", None)
            if directional is not None:
                await directional.async_save()

    async def _run_control_cycle(self, now=None):
        """Update the charge/discharge power of the batteries."""
        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("ChargeDischargeController: async_update_charge_discharge started.")

        # === SHUTDOWN CHECK (absolute priority) ===
        # Skip all operations if any coordinator is shutting down (integration unloading)
        if any(c._is_shutting_down for c in self.coordinators):
            return
        # Before every early return below: they are the exits that skip the
        # slot's own stop (#955).
        reconcile_card = getattr(self._pricing_mgr, "reconcile_slot_start_card", None)
        if reconcile_card is not None:
            await reconcile_card()
        ChargeDischargeController._sync_calibration_ownership(self)
        self._phase_power_limiter.begin_cycle()
        self._phase_power_limiter.update_degraded_warning()
        # A battery at 100% SOC or a confirmed BMS cutoff (is_battery_full())
        # stops being commanded to charge (see _get_available_batteries below)
        # and therefore never reaches _check_non_delivery's charge path again -
        # the only place that clears the non-responsive tracker via the
        # BMS-full exemption. Without this, a battery that tapered through a
        # brief non-delivery episode on its way to full stays "degraded"
        # forever once idle-full, and a battery_not_delivering Repair it
        # already raised never resolves on its own. Runs ahead of
        # update_repairs() so a battery that just became full this cycle
        # clears before the Repair check below reads it.
        #
        # Gated on the *last recorded reason* being charge-side: a full battery
        # is still a live discharge candidate, and clearing unconditionally
        # would wipe a genuine discharge non-delivery (standby_no_delivery,
        # issue #26) or comms failure (record_comm_failure) every cycle,
        # before it ever reaches exclusion or a Repair of its own.
        weekly_mgr = getattr(self, "_weekly_charge_mgr", None)
        if weekly_mgr is not None:
            for coordinator in self.coordinators:
                if (
                    weekly_mgr.is_battery_full(coordinator)
                    and self._non_responsive.last_reason(coordinator, "").startswith("charge_")
                ):
                    self._non_responsive.clear(coordinator)
        self._non_responsive.update_repairs(
            self.hass,
            getattr(self.config_entry, "entry_id", "") or "",
            self.coordinators,
        )
        # A meter that stopped publishing freezes the command, and neither the
        # slow-sensor repair nor the invalid-state log can see that. Must sit
        # ahead of the manual-mode / block / predictive early returns below.
        self._check_main_sensor_liveness(now)

        # === HOUSEHOLD CONSUMPTION ACCUMULATION ===
        # Run before manual mode check so samples are never lost
        if self._consumption_tracker is not None and not getattr(
            self, "_accumulation_frozen", False
        ):
            self._consumption_tracker.handle_accumulator_daily_reset()
            await self._consumption_tracker.accumulate_household_consumption()
            # Exact full-day totals from the real power sensors (panel "Energía hoy")
            self._consumption_tracker.handle_daily_energy_reset()
            await self._consumption_tracker.accumulate_daily_solar_energy()
            await self._consumption_tracker.accumulate_daily_home_energy()
            await self._consumption_tracker.accumulate_daily_ev_energy()
            await self._consumption_tracker.accumulate_daily_grid_energy()
            self._consumption_tracker.maybe_save_accumulators()
            savings = getattr(self, "_savings_tracker", None)
            if savings is not None:
                savings.sample()
            directional = getattr(self, "_directional_energy", None)
            if directional is not None:
                directional.sample()

        # The timeline is a diagnostic boundary. It observes the completed
        # telemetry/profile work and never gates or alters the control cycle.
        refresh_timeline = getattr(self, "_refresh_daily_operation_timeline", None)
        if callable(refresh_timeline):
            refresh_timeline(now=now or dt_util.now())

        # === BALANCE MONITOR ===
        # Run before manual mode and PD control checks so readings are never gated
        # by deadband, stale sensor, or any other early return in the control loop.
        if self._balance_monitor is not None:
            for coordinator in self.coordinators:
                await self._balance_monitor.async_process(coordinator)

        # === LEARNED CHARGE POWER (#1021) ===
        # Ahead of the early returns too: a grid-charge slot runs through them.
        observe_charge_power = getattr(self, "_observe_charge_power", None)
        if callable(observe_charge_power):
            observe_charge_power()

        # === PRICE FEED HEALTH ===
        # Slow-timer poll that raises/clears the price-data repair. Like the
        # accumulators above it must not sit behind an early return: manual mode,
        # a max-SOC charge taking ownership or a price-independent predictive mode
        # would otherwise starve it, and a persistent issue raised earlier could
        # never be cleared. Self-throttled, so running it every cycle is cheap.
        self._pricing_mgr.maybe_check_price_data_health()
        if _no_batteries(self):
            # No battery plan asks for them (it is what refreshes them with
            # batteries): the car's price slots are kept fresh here.
            await self._pricing_mgr._maybe_refresh_service_prices()

        # === NATIVE MODE OF AUTONOMOUS BATTERIES ===
        # Ahead of every path that can command power and of every early return.
        self._grid_charge_waiting = False
        autonomous_mode_mgr = getattr(self, "_autonomous_mode_mgr", None)
        if autonomous_mode_mgr is not None:
            await autonomous_mode_mgr.async_reconcile()
        # === MANAGED EV CHARGERS ===
        # Ahead of manual mode and every early return: the car keeps its own
        # control, and its policy must be current before the blockers and the
        # PD read it (docs/plans/ocpp-ev-charging §7.2). No I/O here.
        ev_mgr = getattr(self, "_ev_charging_mgr", None)
        if ev_mgr is not None:
            try:
                ev_mgr.prepare_cycle()
            except Exception:  # noqa: BLE001 - a charger bug must never stop the batteries
                _LOGGER.exception("EV charging cycle failed; batteries continue without its policy")
                ev_mgr.policies = {}

        # === MANUAL MODE CHECK (highest priority) ===
        # If manual mode is enabled, skip all automatic control logic
        if self.manual_mode_enabled:
            self._pricing_mgr.clear_curtailment_runtime("manual_mode")
            # This path returns before _refresh_operation_blockers(), so the
            # hold's charge blocker would otherwise stay latched for the whole
            # manual session.
            if self._surplus_hold_mgr is not None:
                self._surplus_hold_mgr.clear("manual_mode")
            # Likewise the plan's hold (#888): its guard releases it here, so
            # the block, the status sensor and holding_now do not stay latched.
            if self._discharge_reserve_mgr is not None:
                ChargeDischargeController._refresh_price_reserve_blocks(self)
            _LOGGER.debug("Manual Mode active - skipping automatic control")
            # Register-based drivers (Marstek) obey the user's force_mode /
            # set_*_power register writes directly, so we just freeze the
            # controller. Drivers controlled only via apply_setpoint (Zendure)
            # have no such registers — assert their stored manual setpoint here.
            await self._apply_software_manual_setpoints()
            # Do not set batteries to 0 - preserve user's manual settings
            # Do not update PD state - freeze controller state
            self._phase_safety_pending = False
            ChargeDischargeController._release_grid_import_cap(self)
            return

        # Individual manual batteries remain under their own software setpoints
        # while the rest of the fleet continues through automatic planning.
        apply_manual_setpoints = getattr(self, "_apply_software_manual_setpoints", None)
        if apply_manual_setpoints is not None:
            await apply_manual_setpoints(global_mode=False)

        # === WEEKLY FULL CHARGE REGISTER MANAGEMENT ===
        # Handle register writes and completion detection BEFORE predictive charging
        # This ensures weekly charge works regardless of active control mode
        await self._weekly_charge_mgr.handle_registers()

        # === CHARGE DELAY: Daily reset and solar detection ===
        self._charge_delay_mgr.handle_daily_reset_and_eval()

        # Refresh all operation blockers before mode dispatch and PD early returns.
        # This makes charge/discharge permission a shared registry instead of a
        # collection of independent flags and one-off checks.
        self._refresh_operation_blockers()

        # Manual time slots take ownership of their batteries before any other
        # control logic runs. Owned batteries are skipped by PD/predictive.
        await self._try_apply_manual_slot()

        # Phase staleness is caused by the passage of time, so it cannot depend
        # on receiving another phase event. Check it on every safety cycle and
        # enforce the current envelope before predictive/max-SOC early returns
        # can preserve an old command while Grid 0 is unavailable.
        if (
            self._phase_power_limiter.enabled
            and (
                self._phase_safety_pending
                or self._phase_power_limiter.has_degraded_phase()
            )
        ):
            await self._apply_phase_safety_review()

        if await self._max_soc_mgr.handle_measurement():
            ChargeDischargeController._release_grid_import_cap(self)
            self.previous_power = 0
            self.previous_sensor = None
            self.previous_error = 0
            self.last_output_sign = 0
            self.sign_changes = 0
            self._active_discharge_batteries = []
            self._active_charge_batteries = []
            return

        # A dead meter stops automatic control before predictive dispatch, so a
        # grid charge cannot keep importing against a ceiling nobody is reading.
        if await self._apply_dead_meter_fallback():
            ChargeDischargeController._release_grid_import_cap(self)
            return

        # === Predictive Grid Charging Logic (mode dispatch) ===
        # Every mode plans a battery's charge: without one there is no plan.
        if self.predictive_charging_enabled and not _no_batteries(self):
            try:
                if self.predictive_charging_mode == PREDICTIVE_MODE_DYNAMIC_PRICING:
                    await self._handle_dynamic_pricing_predictive_charging()
                    # Dynamic pricing falls through to normal PD control when not in a slot;
                    # it only returns early when actively charging.
                elif self.predictive_charging_mode == PREDICTIVE_MODE_REALTIME_PRICE:
                    await self._handle_realtime_price_predictive_charging()
                else:
                    # Default: time slot mode. Its handler always returns early
                    # from its own logic, so we only reach here when outside the
                    # slot (normal PD control).
                    await self._handle_time_slot_predictive_charging()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - control must survive a planner bug
                # An error here used to abort the whole cycle, blockers
                # included, so an active slot left the batteries on their last
                # charge command with nothing regulating it. Release the slot
                # and fall through to the blockers and normal PD control.
                self._handle_predictive_dispatch_error()
            else:
                self._predictive_dispatch_errors = 0
            # A charge that waits for an autonomous battery to rest has not
            # started: the command is still normal control's.
            if self.grid_charging_active and not self._grid_charge_waiting:
                # The hour's balance keeps measuring: what the charge buys is
                # deliberate, not something to export afterwards (#958).
                balance = getattr(self, "_hourly_balance_mgr", None)
                if balance is not None:
                    try:
                        await balance.async_process(grid_charge=True)
                    except Exception:  # noqa: BLE001 - the charge must keep its cycle
                        _LOGGER.debug("Hourly balance failed during a grid charge", exc_info=True)
                ChargeDischargeController._release_grid_import_cap(self)
                return

        # === Operation blockers: enforce BEFORE deadband / stale early-returns ===
        # Without this guard the deadband and stale-sensor paths could keep a
        # command alive after a feature or user switch blocked that direction.
        if self.previous_power > 0 and self.is_charge_blocked():
            _LOGGER.debug(
                "ChargeDischargeController: Charge block active - stopping charge (was %.0fW)",
                abs(self.previous_power),
            )
            await self._stop_all_batteries_for_block("charge")
            return

        if self.previous_power < 0 and self.is_discharge_blocked():
            _LOGGER.debug(
                "ChargeDischargeController: Discharge block active - stopping discharge (was %.0fW)",
                abs(self.previous_power),
            )
            await self._stop_all_batteries_for_block("discharge")
            return

        blocked_active_changed = await self._stop_blocked_active_batteries()

        # === Continue with normal PD control ===
        # Before the grid-sensor read: a missing grid sensor returns below, and
        # that is precisely a case this issue has to name.
        self._check_missing_configured_sensors()
        consumption_state = self.hass.states.get(self.consumption_sensor)
        sensor_raw = self._apply_meter_transform(consumption_state)
        # Island with a designated grid former: its rule replaces the grid target.
        former = ChargeDischargeController._offgrid_former(self)
        former_limits = (
            None if former is None
            else ChargeDischargeController._offgrid_former_limits(self, former)
        )
        if former is None:
            getattr(self, "_setpoint_overrides", {}).pop("offgrid_former", None)
        elif sensor_raw is None or former_limits is None:
            await ChargeDischargeController._offgrid_former_stop(self)
            if sensor_raw is not None:
                return
        if sensor_raw is None:
            self._log_consumption_sensor_issue(consumption_state)
            if self._phase_safety_pending:
                await self._apply_phase_safety_review()
            return
        self._consumption_sensor_issue = None

        # Detect real sensor publications, even when the numeric value is unchanged.
        previous_report_time = self._last_sensor_report_time
        sensor_report_time, sensor_elapsed_s, is_stale = (
            self._track_sensor_report(consumption_state, sensor_raw)
        )
        has_new_control_sample = getattr(self, "_control_sample_is_new", True)
        # A report timestamp drives health/cadence. Only a new transformed value
        # drives the cadence-dependent filter, derivative, P scaling and limiter.

        # Same cadence, different failure: a configured solar-forecast sensor that
        # stops reading. Cheap state lookup, so no extra throttle.
        self._check_solar_forecast_health()

        # Generic safety recalc on a silent sensor must re-evaluate structural state
        # (SOC/limits/blockers) but must NOT integrate the P term: the grid error is
        # already-acted-on stale data, so a factor-1 P push every 2s tick winds up and
        # ramps the command rail-to-rail on sensors slower than the watchdog (~30s).
        stale_safety_recalc = False
        capacity_protection_must_recheck = (
            self.previous_power < 0
            and self._is_capacity_protection_soc_limited()
        )
        sensor_age_s = (
            self._sensor_age_seconds(sensor_report_time, now)
            if sensor_report_time is not None
            else None
        )
        sensor_within_stale_tolerance = (
            sensor_report_time is None
            or self._sensor_is_within_stale_tolerance(sensor_report_time, now)
        )

        if former is not None and not sensor_within_stale_tolerance:
            await ChargeDischargeController._offgrid_former_stop(self)
            return

        if is_stale and not has_new_control_sample:
            self._stale_cycles += 1
        else:
            self._stale_cycles = 0

        paced_tick = has_new_control_sample and getattr(self, "_timer_tick_paced", False)
        if not self.first_execution and (not has_new_control_sample or paced_tick):
            # last_reported may advance on an identical P1 publication. That is
            # fresh health data, but it is not a new feedback sample for the
            # incremental P/D law. Structural checks above have already run; keep
            # the command unless stale safety or a structural transition requires
            # the downstream limits/availability path to review it.
            if (
                sensor_within_stale_tolerance
                and not capacity_protection_must_recheck
                and not blocked_active_changed
                and not self._phase_safety_pending
                # A quiet meter is not evidence the guards have nothing to do:
                # it can read on target precisely because another regulator is
                # carrying the load. See control/residual_load.guards_pending.
                and not guards_pending(self, sensor_raw)
            ):
                if DEBUG_CONTROL_LOOP_DETAIL:
                    _LOGGER.debug(
                        "ChargeDischargeController: No new control sample (age %.1fs/%s), maintaining last command %.1fW",
                        sensor_age_s if sensor_age_s is not None else 0.0,
                        f"{self._max_sensor_stale_s:.1f}s" if sensor_age_s is not None else "unknown age",
                        self.previous_power,
                    )
                if paced_tick:
                    # Leave the sample unconsumed so the next unpaced cycle
                    # still sees it as new and acts on it, with its elapsed
                    # measured from the last consumed report (not 0, which
                    # would freeze the EMA on the old value).
                    self._last_control_sample_value = None
                    self._last_sensor_report_time = previous_report_time
                self._cycle_kept_last_command = True
                if self._phase_power_limiter.enabled:
                    self._phase_power_limiter.keep_last_orders()
                return
            # A paced tick that a safety condition needs reviewed runs a normal
            # cycle on its fresh sample: protections never wait for pacing.
            stale_safety_recalc = not paced_tick
            if paced_tick:
                pass
            elif capacity_protection_must_recheck:
                _LOGGER.debug(
                    "ChargeDischargeController: No new control sample but peak shaving is SOC-limited; reviewing discharge %.1fW",
                    self.previous_power,
                )
            elif sensor_age_s is not None and not sensor_within_stale_tolerance:
                _LOGGER.debug(
                    "ChargeDischargeController: Sensor stale for %.1fs. Safety recalculation.",
                    sensor_age_s,
                )
        # Smooth instantaneous spikes with a time-constant EMA (advances only on a real
        # update; a stale recalculation passes elapsed 0 and keeps the last value).
        sensor_filtered = self._filter_grid_sample(
            sensor_raw, 0.0 if not has_new_control_sample else sensor_elapsed_s
        )

        active_target = self.compute_active_target()

        sensor_actual = sensor_filtered

        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("Sensor: raw=%.1fW, filtered=%.1fW", sensor_raw, sensor_filtered)

        # Adjust for excluded/additional devices before dynamic setpoint decisions.
        # Positive adjustment = reduce battery discharge (excluded devices)
        # Negative adjustment = increase battery discharge (additional devices not in home sensor)
        self._resolve_home_consumption_sensor()
        excluded_adjustment = self._external_loads.calculate_adjustment()
        if excluded_adjustment != 0:
            if _no_batteries(self):
                pass  # the correction stays; there is no battery demand to report
            elif excluded_adjustment > 0:
                _LOGGER.info("Reducing battery demand by %.1fW (excluded devices)", excluded_adjustment)
            else:
                _LOGGER.info("Increasing battery demand by %.1fW (additional devices)", abs(excluded_adjustment))
            sensor_actual -= excluded_adjustment

        # HOURLY NET BALANCE: Update setpoint offset based on current-hour net energy.
        # Runs before capacity protection so the offset is already in _setpoint_offsets
        # when compute_active_target() is called; CP override wins automatically.
        if self._hourly_balance_mgr is not None:
            await self._hourly_balance_mgr.async_process()
            active_target = self.compute_active_target()

        former_low = former_high = None
        if former_limits is not None:
            # No grid to leave an excluded load on: the former would carry it alone.
            sensor_actual = sensor_filtered
            active_target, former_low, former_high = (
                ChargeDischargeController._offgrid_former_target(
                    self, former_limits, sensor_actual
                )
            )
            if former_low == former_high:
                # An explicit 0 W, not the deadband's "keep the last command": a
                # support may still run one (a discharge entering "full", an
                # order from before a restart or a measurement hold).
                await self._stop_all_batteries_for_block("off-grid idle")

        # After the excluded-device correction, which belongs to both views: taken
        # afterwards the two corrections could add up to an export nobody makes.
        physical = sensor_actual
        sensor_actual = ChargeDischargeController._without_uncommanded_charge(
            self, sensor_actual, active_target
        )
        # The guards below rebuild the meter from every battery's power, so they
        # get this back: with it removed they would subtract it twice. The import
        # cap gets it back too: the meter it protects carries that charge.
        uncommanded_charge = physical - sensor_actual
        self._uncommanded_charge_w = uncommanded_charge
        # What is left of that charge in the reading; none once the import cap
        # asks for it to be covered.
        charging = sum(
            max(0.0, power)
            for _, power in ChargeDischargeController._uncommanded_battery_powers(self)
        )
        uncommanded_left = max(0.0, charging - uncommanded_charge)

        # GRID IMPORT CAP + SOC RESERVE (#506): keep the physical import under
        # the cap, and below the reserve threshold discharge only above it. This must run
        # before deadband and first-execution handling, otherwise a previous
        # hourly-balance discharge can be kept alive by an early return.
        before_cap = sensor_actual
        if former_limits is None:
            active_target, sensor_actual = self._apply_capacity_protection(sensor_actual, active_target)
        else:
            # No grid to cap: its reserve and forced idle would hold the supports.
            self._setpoint_overrides.pop("capacity_protection", None)
            self._capacity_protection_force_idle = False
            self._reserve_blocks_discharge = False
            self._cap_overrides_policy = False
        if sensor_actual > before_cap:
            uncommanded_left = 0.0

        if self._capacity_protection_force_idle:
            self._capacity_protection_force_idle = False
            _LOGGER.info(
                "Capacity Protection conserving capacity: stopping existing battery command"
            )
            for coordinator in self.coordinators:
                await self._set_battery_power(coordinator, 0, 0)
            self.previous_power = 0
            self.previous_sensor = sensor_actual
            self.previous_error = 0
            self.last_output_sign = 0
            self.sign_changes = 0
            self._active_discharge_batteries = []
            self._active_charge_batteries = []
            return

        # WHO CHARGES FIRST, an observed battery or the fleet: an offer on the
        # reading. Not in off-grid mode, where the meter is one the observed
        # battery does not follow (and a former, if named, leads), nor while the
        # import cap asks for cover, nor under a target away from 0 W: that is
        # an import or an export made on purpose.
        offer = ChargeDischargeController._observed_priority_shift(
            self, (now or dt_util.utcnow()).timestamp(),
            sensor_actual - active_target, physical - active_target,
            allowed=(
                not getattr(self, "offgrid_mode_enabled", False)
                and sensor_actual == before_cap
                and abs(active_target) <= GRID_TARGET_W
            ),
        )
        sensor_actual += offer
        # The guards rebuild the physical meter, and the offer is not on it.
        uncommanded_charge -= offer

        # CRITICAL: Check deadband on the automatic-control sensor before the
        # external-load and capacity-protection adjustments below.
        # Deadband is centered around the active target grid power
        # Skip on first_execution: controller hasn't initialized yet; returning here keeps
        # first_execution=True forever when the grid happens to be balanced at startup.
        if (
            not self.first_execution
            and not blocked_active_changed
            and not self._phase_safety_pending
            and abs(sensor_actual - active_target) < self.deadband
            and not guards_pending(self, sensor_actual + uncommanded_charge)
        ):
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug(
                    "ChargeDischargeController: Filtered sensor %.1fW within deadband of target %dW (+/-%dW), no action.",
                    sensor_actual,
                    active_target,
                    self.deadband,
                )
            
            # Reset integral when within deadband to prevent accumulation (only if Ki > 0)
            if self.ki > 0 and self.error_integral != 0.0:
                _LOGGER.info("PD: Resetting integral term (was %.1fW) - system is balanced within deadband", 
                           self.error_integral)
                self.error_integral = 0.0
                self.sign_changes = 0  # Reset oscillation counter
            
            # Update previous_sensor for next cycle
            self.previous_sensor = sensor_actual
            # Keep the derivative reference current while idling in the deadband, so
            # leaving it does not compute Δerror against a stale pre-deadband error
            # over one sample (a derivative kick). Drop the filtered derivative too.
            self.previous_error = sensor_actual - active_target
            self.derivative_filtered = 0.0
            # Drop any armed zero-cross timer: reaching the deadband ends the flip
            # streak, so a much later flip must start its own settle window instead
            # of inheriting a stale timestamp that would let it pass instantly.
            self._zero_cross_since = None
            # Feed the quality metric here too: time on target is part of how
            # well the loop controls. Without it the metric only averages the
            # cycles outside the deadband and overstates the error.
            self._update_pd_quality_metrics(
                sensor_actual - active_target, False, active_target, False
            )
            # NOTE: Do NOT clear load sharing state here. Batteries keep executing
            # their last command during deadband, so the active battery lists must
            # remain accurate for the diagnostic sensor.
            if await self._power_distribution._rebalance_expired_load_sharing_hold(
                grid_w=sensor_actual,
                target_w=active_target,
            ):
                _LOGGER.debug(
                    "Load sharing: expired wall-clock hold released while within deadband"
                )
            return
        
        if len(self.coordinators) == 0:
            _LOGGER.debug("ChargeDischargeController: No batteries configured.")
            return

        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("ChargeDischargeController: sensor_actual=%fW, previous_sensor=%s, previous_power=%fW",
                          sensor_actual, self.previous_sensor, self.previous_power)

        # FIRST EXECUTION: Initialize with sensor reading
        if self.first_execution:
            _LOGGER.info("ChargeDischargeController: First execution - initializing with sensor value: %fW (target: %dW)", sensor_actual, active_target)
            self.previous_sensor = sensor_actual
            # Initial power counteracts the difference from target grid power
            self.previous_power = -(sensor_actual - active_target)
            if self.previous_power < 0 and getattr(self, "_reserve_blocks_discharge", False):
                self.previous_power = 0  # the reserve holds: no discharge to start from
            self.derivative_filtered = 0.0  # drop any derivative carried across a mode change
            self.first_execution = False

            # Get available batteries and set initial power
            is_charging = self.previous_power > 0

            # Check time slot restrictions BEFORE sending any power to batteries
            operation_allowed = self._is_operation_allowed(is_charging)
            if not operation_allowed:
                if is_charging:
                    _LOGGER.debug(
                        "ChargeDischargeController: First execution - Charging NOT ALLOWED by blockers [%s], starting at 0W",
                        self._operation_blockers_for_log(True),
                    )
                else:
                    _LOGGER.debug(
                        "ChargeDischargeController: First execution - Discharging NOT ALLOWED by blockers [%s], starting at 0W",
                        self._operation_blockers_for_log(False),
                    )
                self.previous_power = 0
                is_charging = False
                # Initialize PD state at 0
                self.error_integral = 0.0
                self.previous_error = -(sensor_actual - active_target)
                self.last_output_sign = 0
                self.sign_changes = 0
                self._active_discharge_batteries = []
                self._active_charge_batteries = []
                # Set all batteries to 0
                for coordinator in self.coordinators:
                    await self._set_battery_power(coordinator, 0, 0)
                return

            # Check price-based discharge block (e.g. RT price mode: cheap price blocks discharge)
            if (
                not is_charging
                and self._price_based_discharge_blocked
                and not getattr(self, "_cap_overrides_policy", False)
            ):
                _LOGGER.debug(
                    "ChargeDischargeController: First execution - Discharging NOT ALLOWED by blockers [%s] (price-based control), starting at 0W",
                    self._operation_blockers_for_log(False),
                )
                self.previous_power = 0
                self.error_integral = 0.0
                self.previous_error = -(sensor_actual - active_target)
                self.last_output_sign = 0
                self.sign_changes = 0
                self._active_discharge_batteries = []
                self._active_charge_batteries = []
                for coordinator in self.coordinators:
                    await self._set_battery_power(coordinator, 0, 0)
                return

            available_batteries = self._get_available_batteries(is_charging)

            if not available_batteries:
                _LOGGER.debug("ChargeDischargeController: No available batteries for initial setup.")
                self._active_discharge_batteries = []
                self._active_charge_batteries = []
                return

            if self.previous_power != 0:
                limit = self._effective_system_capacity(available_batteries, is_charging)
                if is_charging and self.previous_power > limit:
                    self.previous_power = limit
                elif not is_charging and abs(self.previous_power) > limit:
                    self.previous_power = -limit

            # Select batteries via load sharing, then distribute power
            selected_batteries = self._power_distribution._select_batteries_for_operation(abs(self.previous_power), available_batteries, is_charging)
            power_allocation = self._power_distribution._distribute_power_by_limits(abs(self.previous_power), selected_batteries, is_charging)
            requested_initial_power = self.previous_power
            assigned_initial_power = sum(power_allocation.values())
            if self._phase_power_limiter.enabled:
                self.previous_power = (
                    assigned_initial_power if is_charging else -assigned_initial_power
                )

            self._log_power_command_plan(
                phase="initial",
                grid_w=sensor_actual,
                target_w=active_target,
                previous_power_w=0,
                requested_power_w=requested_initial_power,
                is_charging=is_charging,
                available_batteries=available_batteries,
                selected_batteries=selected_batteries,
                power_allocation=power_allocation,
            )

            allocated_batteries = {
                coordinator
                for coordinator, power in power_allocation.items()
                if power > 0
            }
            for coordinator, power in power_allocation.items():
                if power <= 0:
                    continue
                if is_charging:
                    await self._set_battery_power(coordinator, power, 0)
                else:
                    await self._set_battery_power(coordinator, 0, power)

            # Set all other batteries to 0 (non-available + available-but-not-selected)
            for coordinator in self.coordinators:
                if coordinator not in allocated_batteries:
                    await self._set_battery_power(coordinator, 0, 0)

            # Reset PD state for clean start (CRITICAL: clear saturated integral)
            self.error_integral = 0.0
            self.previous_error = -(sensor_actual - active_target)
            self.last_output_sign = 1 if self.previous_power > 0 else (-1 if self.previous_power < 0 else 0)
            self.sign_changes = 0
            self._phase_safety_pending = False
            _LOGGER.info("PD state initialized: previous_error=%.1fW, last_output_sign=%d, integral=0 (cleared)",
                        self.previous_error, self.last_output_sign)

            return

        # SUBSEQUENT EXECUTIONS: Continue with PD control
        # Deadband was already checked on filtered sensor before compensation
        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("ChargeDischargeController: sensor_actual=%fW, UPDATING BATTERIES!",
                          sensor_actual)
        self._refresh_effective_system_capacities()
        
        # PD CONTROLLER: Calculate adjustment based on grid imbalance relative to target
        # error > 0: grid power above target → need to discharge more / charge less
        # error < 0: grid power below target → need to charge more / discharge less
        # active_target was calculated before deadband check (reuse it here)
        error = sensor_actual - active_target

        feedforward_fired = False
        if not has_new_control_sample:
            # Safety/structural checks below may still clamp or stop this command,
            # but the incremental controller must not integrate a repeated sample.
            new_power = self.previous_power
        elif self.no_pd_mode_enabled:
            new_power = self._compute_no_pd_new_power(error)
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug(
                    "No-PD direct tracking: error=%.1fW, previous=%.1fW, new=%.1fW",
                    error, self.previous_power, new_power,
                )
        elif (
            not stale_safety_recalc
            # The deadbeat anchors on measured power; a lagging reading (#522)
            # would turn it into a wrong-sized kick, so the PD covers the step.
            and self._delivered_power_reliable()
            and self._check_feedforward_step(error)
            and not ChargeDischargeController._start_readings_trail(self)
        ):
            # Confirmed load step: one deadbeat cycle (measured - error), then the
            # PD resumes fine adjustment. Skips the rate limiter on purpose (a
            # 400W/s clamp would forfeit the burst response) but keeps the
            # directional hysteresis. Runs in the same position as the PD law, so
            # every downstream blocker (time slots, price, EV, capacity) still applies.
            feedforward_fired = True
            new_power = self._compute_no_pd_new_power(error)
            ff_sign = 1 if new_power > 0 else (-1 if new_power < 0 else 0)
            if (
                self.last_output_sign != 0
                and ff_sign != 0
                and ff_sign != self.last_output_sign
                and abs(new_power) < self.direction_hysteresis
                and abs(error) < self.direction_hysteresis
            ):
                new_power = 0
            # Re-anchor derivative state so the next PD cycle doesn't turn the step
            # into a derivative kick (same pattern as the deadband exit above).
            self.previous_error = error
            self.derivative_filtered = 0.0
            _LOGGER.info(
                "PD feedforward: confirmed load step, deadbeat command %.1fW (error=%.1fW, measured-anchored)",
                new_power, error,
            )
        else:
            new_power = self._compute_pd_new_power(
                error, sensor_elapsed_s, stale_safety_recalc
            )
            # The meter says which way the order may move, and the derivative
            # does not push it the other way: with one direction blocked the
            # base sits at 0, and a load switching off ordered a grid charge
            # mid-import, a surplus dropping a discharge into the export (#633).
            # Not for the deadbeat orders above: they follow the measured power,
            # and held back here a feedforward spent its one shot.
            if error > 0:
                new_power = min(new_power, max(self.previous_power, 0.0))
            elif error < 0:
                new_power = max(new_power, min(self.previous_power, 0.0))
            new_power = ChargeDischargeController._cap_until_started(self, new_power, error)
        if charging > 0:
            # Neither the derivative nor a battery still ramping may carry the
            # command past what the meter asks to discharge: beyond it lies the
            # charge of a battery nobody commands.
            new_power = max(
                new_power, min(0.0, self.previous_power - error + uncommanded_left)
            )
        # MIXED-FLEET GUARDS: floor the command at the demand another regulator
        # may already be hiding, refuse a discharge into a surplus, and cap a
        # discharge at what the house actually left uncovered. All three measure
        # against the active target rather than zero, so a deliberate negative
        # target (curtailment predischarge, a negative pd_target_grid_power) is a
        # demand they serve rather than one they cancel. Applied here, before
        # every downstream blocker, so time slots, price and capacity limits keep
        # the last word over them.
        guarded = apply_guards(self, new_power, sensor_actual + uncommanded_charge)
        if guarded != new_power:
            # One line per acting cycle. The guards themselves log their reasoning
            # at debug: they are also run over the standing command by
            # guards_pending, so an INFO inside them would print twice.
            _LOGGER.info(
                "Mixed-fleet guards: %.0fW -> %.0fW (target %.0fW)",
                new_power, guarded, self.compute_active_target(),
            )
        new_power = guarded
        if former_low is not None:
            # After the guards: their feedforward floor may not flip a support
            # charge into a discharge towards the former.
            new_power = min(max(new_power, former_low), former_high)

        # ZERO-CROSS HOLD: a charge<->discharge flip must survive the actuator
        # settle window before it becomes a real opposite-direction command (see
        # _apply_zero_cross_hold). Must run before _apply_min_power so a clamped
        # flip cannot be raised to the minimum charge power.
        new_power = self._apply_zero_cross_hold(
            new_power, error, stale_recalc=stale_safety_recalc
        )

        # Final commanded direction (feeds last_output_sign at end of cycle). In the
        # PD path the hysteresis inside _compute_pd_new_power already zeroed new_power
        # for a suppressed direction change, so recomputing from new_power matches.
        current_output_sign = 1 if new_power > 0 else (-1 if new_power < 0 else 0)
        
        # Note: last_output_sign and previous_error will be updated at the end of the method
        # This is done conditionally based on whether the operation is restricted by time slots

        new_power = self._apply_min_power(new_power, error)

        new_power = self._apply_relay_dwell(
            new_power, error, stale_recalc=stale_safety_recalc
        )

        # Below the reserve threshold the battery may take a surplus but only a
        # cap shave may discharge it. A battery just stopped still reads as
        # charging for a poll, which the reserve check takes for solar covering
        # the house, and normal control then discharged (#1030). A plain clamp:
        # the PD state keeps tracking, so the charge side stays live.
        if new_power < 0 and getattr(self, "_reserve_blocks_discharge", False):
            new_power = 0

        # Determine if charging or discharging (before applying restrictions)
        is_charging = new_power > 0
        
        # Check if the operation is allowed based on time slots
        operation_restricted = not self._is_operation_allowed(is_charging)
        if operation_restricted:
            if is_charging:
                _LOGGER.debug(
                    "ChargeDischargeController: Charging NOT ALLOWED by blockers [%s] - controller paused",
                    self._operation_blockers_for_log(True),
                )
            else:
                _LOGGER.debug(
                    "ChargeDischargeController: Discharging NOT ALLOWED by blockers [%s] - controller paused",
                    self._operation_blockers_for_log(False),
                )
            new_power = 0
            is_charging = False  # Reset since we're forcing to 0
            self._active_discharge_batteries = []
            self._active_charge_batteries = []

        # Policy (price, EV, solar-surplus device) gives way while the grid
        # import cap needs the battery (#506); it never forces a charge.
        cap_override = getattr(self, "_cap_overrides_policy", False)

        # Check price-based discharge control (set each cycle by pricing mode handlers)
        if (
            not operation_restricted
            and self._price_based_discharge_blocked
            and not is_charging
            and not cap_override
        ):
            _LOGGER.debug(
                "ChargeDischargeController: Discharging NOT ALLOWED by blockers [%s] (price-based control) - controller paused",
                self._operation_blockers_for_log(False),
            )
            new_power = 0
            self._active_discharge_batteries = []
            self._active_charge_batteries = []
            operation_restricted = True  # Freeze PD state downstream (same as timeslot restriction)

        # Check EV charger no-telemetry: 5-min full pause then discharge-block mode
        if not operation_restricted:
            ev_pause_active, ev_charging_active = self._external_loads.check_ev_charger_state()
            if cap_override and new_power < 0:
                pass  # the cap's discharge goes on; the pause still blocks charging
            elif ev_pause_active:
                _LOGGER.info(
                    "ChargeDischargeController: EV charger detected – 5-minute battery pause, forcing 0W"
                )
                new_power = 0
                is_charging = False
                self._active_discharge_batteries = []
                self._active_charge_batteries = []
                operation_restricted = True  # Freeze PD state during pause
            elif ev_charging_active and new_power < 0:
                # EV is charging (pause expired) – block discharge, solar charging still allowed
                _LOGGER.info(
                    "ChargeDischargeController: EV charging active – blocking battery discharge"
                )
                new_power = 0
                self._active_discharge_batteries = []
                operation_restricted = True

        # Solar surplus excluded device active: battery may charge but must not discharge.
        # Discharge would cause oscillation because the device adjustment flips sign with
        # previous_power — there is no stable fixed point when device_power > solar_surplus.
        if (
            not operation_restricted
            and self._solar_surplus_discharge_blocked
            and new_power < 0
            and not cap_override
        ):
            _LOGGER.info(
                "ChargeDischargeController: Solar surplus excluded device active – blocking battery discharge"
            )
            new_power = 0
            self._active_discharge_batteries = []
            operation_restricted = True

        # Get available batteries (after checking restrictions to determine correct operation mode)
        available_batteries = self._get_available_batteries(is_charging)
        
        # Apply limits: calculate max total power based on AVAILABLE batteries (not all coordinators)
        # This ensures we only compare against batteries that can actually participate
        if available_batteries:
            max_total_discharge = self._effective_system_capacity(
                available_batteries,
                is_charging=False,
            )
            max_total_charge = self._effective_system_capacity(
                available_batteries,
                is_charging=True,
            )
        else:
            # No batteries available, use zero limits
            max_total_discharge = 0
            max_total_charge = 0
        
        # Clamp new_power to realistic limits (only if not already restricted to 0)
        # Convention: new_power > 0 = charging, new_power < 0 = discharging
        if not operation_restricted and new_power != 0:
            if new_power > max_total_charge:
                new_power = max_total_charge
            elif new_power < -max_total_discharge:
                new_power = -max_total_discharge

        # ICP CONTRACTED-POWER CLAMP: cap battery charging so the projected grid
        # import stays at or below the contracted power, preventing the main breaker
        # from tripping. Uses the real meter reading (sensor_filtered), not the
        # excluded-devices/capacity-protection-adjusted sensor_actual, because the
        # breaker sees total grid flow. Marginal model: shifting battery power by
        # (new_power - previous_power) shifts grid by the same amount (more charge =
        # more import). Only limits charging; never forces a discharge.
        import_cap = ChargeDischargeController._grid_charge_cap_w(self)
        if float(getattr(self, "max_contracted_power", 0) or 0) > 0 and new_power > 0:
            charge_import_cap = import_cap - sensor_filtered + self.previous_power
            if new_power > charge_import_cap:
                clamped = max(0.0, charge_import_cap)
                _LOGGER.info(
                    "ICP clamp: limiting charge %.0fW -> %.0fW (grid %.0fW, cap %.0fW)",
                    new_power, clamped, sensor_filtered, import_cap,
                )
                new_power = clamped

        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("ChargeDischargeController: sensor_actual=%fW, previous_power=%fW, new_power=%fW (available: %d batteries)",
                         sensor_actual, self.previous_power, new_power, len(available_batteries))

        # GRID-AT-MIN-SOC ACCUMULATOR: track grid import that the battery couldn't cover
        # Conditions:
        #   - All reachable batteries are at/below min_soc (system truly depleted for discharge)
        #   - Not intentionally grid-charging (predictive/dynamic pricing)
        #   - Within a discharge window (inside a timeslot, or no timeslots configured)
        #   - Grid is importing (sensor_actual > 0)
        discharge_available = self._get_available_batteries(
            is_charging=False,
            include_operation_blocks=False,
        )
        has_reachable = any(
            c.is_available for c in self.coordinators if can_take_setpoint(c)
        )
        all_at_min_soc = (len(discharge_available) == 0) and has_reachable
        # Off-grid mode: the meter is the island's grid former, not a grid import.
        if (
            all_at_min_soc
            and not self.grid_charging_active
            and sensor_actual > 0
            and not getattr(self, "offgrid_mode_enabled", False)
        ):
            if self._is_grid_at_min_soc_discharge_window():
                # Cycle cadence is now variable (event- and timer-driven), so integrate
                # over the real elapsed time since the last accumulation instead of a
                # fixed step. A gap (>10s) means the condition was inactive in between;
                # treat it as a fresh start so we never count energy across the gap.
                now_ts = dt_util.utcnow()
                last_ts = self._grid_at_min_soc_last_ts
                self._grid_at_min_soc_last_ts = now_ts
                if last_ts is not None and (now_ts - last_ts).total_seconds() <= 10.0:
                    dt_s = (now_ts - last_ts).total_seconds()
                    interval_kwh = sensor_actual * dt_s / 3_600_000
                    self._daily_grid_at_min_soc_kwh += interval_kwh
                    if self._grid_at_min_soc_sensor:
                        self._grid_at_min_soc_sensor.async_write_ha_state()
                    _LOGGER.debug(
                        "Grid-at-min-soc: +%.4f kWh (grid=%.0fW, dt=%.1fs), daily total=%.3f kWh",
                        interval_kwh, sensor_actual, dt_s, self._daily_grid_at_min_soc_kwh,
                    )
                    # Persist to Store periodically so reloads don't lose the day's accumulation
                    if self._consumption_tracker is not None:
                        await self._consumption_tracker.maybe_save_grid_at_min_soc_history()

        if not available_batteries:
            # NOTE: this path ends the cycle before the end-of-cycle PD state update,
            # so last_output_sign stays latched at the last real flow direction. That
            # is deliberate: the battery may still be ramping down (or the 0W write may
            # not have landed on an unreachable battery), so the next flip must still
            # prove itself against the zero-cross settle window. Issue #117 was the
            # settle timer being cleared underneath that latch, not the latch itself.
            _LOGGER.debug("ChargeDischargeController: No available batteries, setting all to 0.")
            for coordinator in self.coordinators:
                await self._set_battery_power(coordinator, 0, 0)
            self.previous_power = 0
            self.previous_sensor = sensor_actual
            # The base restarts from 0, so the derivative restarts too: a frozen
            # previous_error re-fed the same stale step every blocked cycle and
            # wound D up into a grid charge while importing.
            self.previous_error = error
            self.derivative_filtered = 0.0
            self._active_discharge_batteries = []
            self._active_charge_batteries = []
            # No battery can act: demand outside the deadband is battery-limited, not
            # a tuning fault (surfaced as "battery_limited", keeps the metric clean).
            self._set_pd_limited(abs(error) > self.deadband)
            # Everything is at 0 W here, so there is no headroom in any direction.
            self._set_pd_blocked(self._pd_demand_blocked(error, 0))
            return
        
        # Select batteries via load sharing, then distribute power
        selected_batteries = self._power_distribution._select_batteries_for_operation(abs(new_power), available_batteries, is_charging)
        requested_distributed_power = new_power
        power_allocation = self._power_distribution._distribute_power_by_limits(abs(new_power), selected_batteries, is_charging)
        assigned_power = sum(power_allocation.values())
        # Each battery's share is rounded to 5 W, so up to 2.5 W per battery can
        # go missing without any phase cap; a real cap always cuts whole 5 W steps.
        phase_limited = self._phase_power_limiter.enabled and (
            assigned_power + 2.5 * len(selected_batteries) + 1
            < abs(requested_distributed_power)
        )
        self._covered_starts = []
        if self._phase_power_limiter.enabled:
            new_power = assigned_power if is_charging else -assigned_power
        elif is_charging and len(selected_batteries) > 1 and not self.no_pd_mode_enabled:
            headroom = max_total_charge - assigned_power
            if float(getattr(self, "max_contracted_power", 0) or 0) > 0:
                # Both deliver for a moment when it starts: not past the breaker.
                headroom = min(
                    headroom,
                    import_cap - sensor_filtered - assigned_power
                    + (self._measured_battery_power() or 0.0),
                )
            power_allocation = ChargeDischargeController._cover_starting_share(
                self, power_allocation, headroom
            )

        self._log_power_command_plan(
            phase=(
                "track" if self.no_pd_mode_enabled
                else "feedforward" if feedforward_fired
                else "pd"
            ),
            grid_w=sensor_actual,
            target_w=active_target,
            previous_power_w=self.previous_power,
            requested_power_w=requested_distributed_power,
            is_charging=is_charging,
            available_batteries=available_batteries,
            selected_batteries=selected_batteries,
            power_allocation=power_allocation,
            operation_restricted=operation_restricted,
        )

        # Write to selected batteries
        allocated_batteries = {
            coordinator
            for coordinator, power in power_allocation.items()
            if power > 0
        }
        for coordinator, power in power_allocation.items():
            if power <= 0:
                continue
            if is_charging:
                await self._set_battery_power(coordinator, power, 0)
            else:
                await self._set_battery_power(coordinator, 0, power)

        # Set all other batteries to 0 (non-available + available-but-not-selected)
        for coordinator in self.coordinators:
            if coordinator not in allocated_batteries:
                await self._set_battery_power(coordinator, 0, 0)
        
        # Update state for next cycle
        self.previous_power = new_power
        self.previous_sensor = sensor_actual
        self._phase_safety_pending = False
        current_output_sign = 1 if new_power > 0 else (-1 if new_power < 0 else 0)
        
        # CRITICAL: Only update PD controller state if NOT restricted by time slots
        # This prevents false oscillation warnings when controller is paused
        if not operation_restricted:
            # Controller is active - perform oscillation detection and update state
            
            # OSCILLATION DETECTION: Detect if system is oscillating (frequent sign changes)
            # Key principle: Only track oscillations OUTSIDE deadband
            # - Inside deadband: System is stable, fluctuations are acceptable
            # - Outside deadband: Controller is active, sign changes indicate instability
            error_outside_deadband = abs(error) > self.deadband
            sign_changed = False  # captured for the control-quality oscillation metric

            if error_outside_deadband:
                # Error is outside deadband - controller is actively trying to correct
                current_error_sign = 1 if error > 0 else (-1 if error < 0 else 0)

                # Only count sign changes when BOTH current and previous errors were outside deadband
                if current_error_sign != 0 and self.last_error_sign != 0:
                    if current_error_sign != self.last_error_sign:
                        # Sign changed while outside deadband - potential oscillation
                        self.sign_changes += 1
                        sign_changed = True
                        
                        # If too many consecutive sign changes, reset PID to stabilize
                        if self.sign_changes >= self.oscillation_threshold:
                            _LOGGER.debug("PID: Oscillation detected (grid swinging ±%.1fW). Resetting PID state.",
                                          abs(error))
                            self.error_integral = 0.0
                            self.previous_error = 0.0
                            self.sign_changes = 0
                            # Don't return, allow proportional control to continue
                    else:
                        # Same sign, reset counter (system is stable in one direction)
                        if self.sign_changes > 0:
                            _LOGGER.debug("PID: Error sign stable outside deadband, resetting oscillation counter (was %d)", 
                                         self.sign_changes)
                            self.sign_changes = 0
                
                # Update last_error_sign only when outside deadband
                self.last_error_sign = current_error_sign
            else:
                # Inside deadband - reset oscillation counter if any
                # This prevents false positives from small fluctuations within tolerance
                if self.sign_changes > 0:
                    _LOGGER.debug("PID: Back inside deadband (error=%.1fW < ±%dW), resetting oscillation counter (was %d)", 
                                 error, self.deadband, self.sign_changes)
                    self.sign_changes = 0
                # Note: last_error_sign is NOT updated when inside deadband
                # This ensures we only track sign changes that matter (outside deadband)
            # Battery-limited: the PD commanded the most it can in the needed
            # direction but the error persists (battery full/empty, or surplus beyond
            # the charge/discharge rate). Not a tuning fault — flag it so the metric
            # skips it and the sensor reports "battery_limited".
            pd_limited = abs(error) > self.deadband and (
                (error < 0 and new_power >= max_total_charge - 1)
                or (error > 0 and new_power <= -max_total_discharge + 1)
            )
            pd_limited = pd_limited or phase_limited
            self._set_pd_limited(pd_limited)
            # The demand direction can be blocked while the commanded power is 0,
            # which leaves this branch "unrestricted" even though the loop is
            # muzzled. Skip the metric there too, else a blocked charge demand
            # (charge delay + solar surplus) scores as sluggish tuning.
            self._set_pd_blocked(self._pd_demand_blocked(error, new_power))
            # An order of 0 W with the error outside the deadband is a wait set by
            # the user (direction hysteresis, minimum power), not slow tuning.
            waiting = new_power == 0 and error_outside_deadband
            self._update_pd_quality_metrics(
                error, sign_changed, active_target,
                pd_limited or self._pd_blocked or waiting,
            )
            self.previous_error = error
            # Keep the last direction of flow across idle cycles so directional
            # hysteresis still applies to the next flip. Zeroing it here made the
            # hysteresis one-shot: a suppressed flip cleared the memory, so the
            # very next cycle allowed any tiny opposite-direction command through.
            if current_output_sign != 0:
                self.last_output_sign = current_output_sign
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug("ChargeDischargeController: PD state updated - previous_error=%.1fW, error_sign=%d, output_sign=%d",
                             self.previous_error, self.last_error_sign, self.last_output_sign)
        else:
            # Controller is paused by restrictions - DO NOT update oscillation tracking
            # This prevents false oscillation detection from natural load fluctuations
            self._set_pd_blocked(True)
            # The order is 0 here, so the derivative restarts with it: a frozen
            # previous_error kept feeding D the same old step, and the first
            # real export released it as a charge several times its size (#633).
            self.previous_error = error
            self.derivative_filtered = 0.0
            if DEBUG_CONTROL_LOOP_DETAIL:
                _LOGGER.debug("ChargeDischargeController: PD state FROZEN (restricted) - error tracking paused to prevent false oscillation warnings")
        
        if DEBUG_CONTROL_LOOP_DETAIL:
            _LOGGER.debug("ChargeDischargeController: async_update_charge_discharge finished.")


async def _restore_consumption_history(hass: HomeAssistant, entry: ConfigEntry, controller: ChargeDischargeController) -> None:
    """Restore daily consumption history from previous session."""
    from datetime import date
    from homeassistant.util import dt as dt_util
    
    if CONF_ENABLE_PREDICTIVE_CHARGING not in entry.data:
        return  # Predictive charging was never configured; no history needed
    
    # Try to get the predictive charging binary sensor entity
    entity_id = f"binary_sensor.predictive_charging_active"
    state = hass.states.get(entity_id)
    
    if state is None or not state.attributes:
        _LOGGER.debug("No previous predictive charging state found for history restoration")
        return

    if state.attributes.get("consumption_history_scope") != "full_day_home":
        _LOGGER.info(
            "Skipping legacy windowed consumption history restoration; "
            "Recorder backfill will rebuild full-day totals"
        )
        return
    
    # Extract history from attributes
    history_data = state.attributes.get("daily_consumption_history", [])
    
    if not history_data:
        _LOGGER.debug("No consumption history found in previous session")
        return
    
    try:
        # Convert stored data back to list of tuples with date objects
        controller._daily_consumption_history = [
            (date.fromisoformat(date_str), round(consumption, 2))
            for date_str, consumption in history_data
        ]
        
        _LOGGER.info(
            "Restored consumption history: %d days (oldest: %s, newest: %s)",
            len(controller._daily_consumption_history),
            controller._daily_consumption_history[0][0] if controller._daily_consumption_history else "N/A",
            controller._daily_consumption_history[-1][0] if controller._daily_consumption_history else "N/A"
        )
    except Exception as e:
        _LOGGER.warning("Failed to restore consumption history: %s", e)
        controller._daily_consumption_history = []


def _migrate_time_slots_v2_to_v3(old_slots: list[dict]) -> list[dict]:
    """Convert legacy slots ({start, end, days, apply_to_charge}) to v3 schema.

    Preserves existing behaviour: apply_to_charge=False slot → discharge whitelist
    only. apply_to_charge=True slot → both directions whitelisted.
    """
    from .const import (
        DEFAULT_SLOT_MODE,
        SLOT_BATTERY_SCOPE_ALL,
    )

    new_slots: list[dict] = []
    for s in old_slots or []:
        if not isinstance(s, dict):
            continue
        apply_to_charge = bool(s.get("apply_to_charge", False))
        new_slots.append({
            "start_time": s.get("start_time", "00:00:00"),
            "end_time": s.get("end_time", "00:00:00"),
            "days": s.get("days", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]),
            "enabled": s.get("enabled", True),
            "battery_scope": SLOT_BATTERY_SCOPE_ALL,
            "allow_charge": apply_to_charge,
            "allow_discharge": True,
            "soc_override_enabled": False,
            "power_override_enabled": False,
            "battery_limits": {},
            "mode": DEFAULT_SLOT_MODE,
        })
    return new_slots


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old entry versions.

    v1 -> v2: add port to unique_ids and device identifiers.
    v2 -> v3: expand time slots from {apply_to_charge} to per-direction tick schema.
    v3 -> v4: lower PD defaults (Kp 0.65->0.35, Kd 0.5->0.3) for installs still on
              the old defaults, to curb overshoot under the cadence-independent loop.
    v4 -> v5: re-enable cell voltage sensors that the integration disabled before
              they were switched to enabled_by_default. Only re-enables entities
              disabled by the integration, leaving user-disabled ones untouched.
    v5 -> v6: drop the legacy household_consumption_sensor key. It was removed from
              the config flow; home consumption is now always derived (grid +
              battery AC + solar). Leaving it in data let it keep driving consumption
              calculations on old installs.
    v6 -> v7: fix the Home Consumption aggregate sensor from the incorrect
              marstek_venus_system_system_home_consumption (double "system") to
              marstek_venus_system_home_consumption. Renames both the unique_id
              and the registry entity_id (the entity_id is not derived from the
              unique_id, so it must be renamed explicitly).
    v7 -> v8: charge hysteresis is now mandatory. Per battery: force
              enable_charge_hysteresis=True; batteries that already had it enabled
              keep their configured percent; batteries that had it off (or unset)
              get the MIN_CHARGE_HYSTERESIS_PERCENT floor. Any value is clamped up
              to the floor so SOC drift can't shrink the deadband into chatter.
    v8 -> v9: re-key system-level entity unique_ids off the config entry_id and
              onto a stable "marstek_venus_system_" prefix, and heal the duplicate
              entities the Omnibattery domain migration created (orphan + `_2`).
    v9 -> v10: rename config entry title to "Omnibattery".
    v10 -> v11: add the disabled-by-default three-phase protection schema and
                normalize an empty battery phase on existing batteries.
    v11 -> v12: distinguish MPPT-capable Venus A/D hardware from installations
                that actually have panels connected; preserve existing behaviour.
    v12 -> v13: merge the dp_price_discharge_control / rt_price_discharge_control
                switches (DP and RT predictive modes are mutually exclusive, so
                two entities backed the same behaviour) into one
                price_discharge_control. Re-keys whichever entity matches the
                config's active mode onto the new unique_id (entity_id and
                history untouched); if both exist (a past mode switch left one
                stale), the other is deleted rather than left orphaned.
    v13 -> v14: drop predictive_grid_charge_margin_pct. It inflated the deficit
                *after* it was computed, so it scaled inversely to the solar
                risk it claimed to hedge; the kWh safety margin haircuts the
                solar forecast itself, which is where that risk lives. The key
                is removed and its number entity deleted rather than left
                orphaned. A hand-set safety margin is never rewritten.
    v14 -> v15: drop the pre-discharge / high-price export power knobs. Both
                asked for what the system-wide discharge limit already caps, so
                a per-feature slider could only contradict it. The keys are
                removed with their number entities, and the 0% pre-discharge
                reserve the old flow wrote to every entry is dropped so installs
                that never enabled pre-discharge reach the new default.
    v15 -> v16: merge the two high-price switches into the high_price_sale
                select; arbitrage-only folds into surplus + arbitrage.
    v16 -> v17: one grid import cap (#506). Peak shaving's own limit folds into
                max_contracted_power (the lower of the two when peak shaving was
                on); the limit key and its number entity are removed.
    v17 -> v18: the backup offgrid threshold is removed from every battery,
                with its number entity.
    v18 -> v19: the Discharge Reserve switch and its minimum saving are gone:
                Dynamic Pricing holds the battery whenever the plan is cheaper
                (#888). Their keys and both entities are removed.
    v19 -> v20: the solar safety margin turns from kWh into a % of the
                forecast sun. A stored 0 becomes 0 %; any other value takes
                the default. The kWh number entity is removed.
    v20 -> v21: a stored round-trip efficiency of exactly the default (0.85)
                meant "use the measured value"; that is now the absent key, so
                the key is dropped and a stored 0.85 from then on is a fixed
                value.
    v21 -> v22: the Peak Shaving for excluded devices switch is removed
                (#949); its key and entity go.
    """
    if entry.version >= 22:
        return True

    new_data = dict(entry.data)

    if entry.version < 2:
        from homeassistant.helpers import entity_registry as er
        from homeassistant.helpers import device_registry as dr

        pairs: list[tuple[str, int]] = []
        for battery in entry.data.get("batteries", []):
            host = battery.get(CONF_HOST)
            port = battery.get(CONF_PORT)
            if host is not None and port is not None:
                pairs.append((host, port))

        if not pairs:
            _LOGGER.error("Cannot migrate to v2: no batteries with host/port in entry.data")
            return False

        new_prefixes = {f"{h}_{p}_" for h, p in pairs}

        @callback
        def _update_unique_id(entity_entry):
            uid = entity_entry.unique_id
            if not uid or any(uid.startswith(np) for np in new_prefixes):
                return None
            for h, p in pairs:
                old_prefix = f"{h}_"
                if uid.startswith(old_prefix):
                    return {"new_unique_id": f"{h}_{p}_" + uid[len(old_prefix):]}
            return None

        await er.async_migrate_entries(hass, entry.entry_id, _update_unique_id)

        dev_reg = dr.async_get(hass)
        for h, p in pairs:
            device = get_entry_device(dev_reg, (DOMAIN, h), entry.entry_id)
            if device:
                dev_reg.async_update_device(device.id, new_identifiers={(DOMAIN, f"{h}_{p}")})

        _LOGGER.info("Marstek: migrated config entry to version 2 (unique_ids now include port)")

    if entry.version < 3:
        old_slots = entry.data.get("no_discharge_time_slots", []) or []
        new_slots = _migrate_time_slots_v2_to_v3(old_slots)
        new_data["no_discharge_time_slots"] = new_slots
        _LOGGER.info(
            "Marstek: migrated config entry to version 3 (expanded %d time slot(s) to per-direction schema)",
            len(new_slots),
        )

    if entry.version < 4:
        # Lower the PD defaults to reduce overshoot. Only migrate installs still on
        # the OLD defaults (or that never set Kp/Kd); hand-tuned values are left
        # untouched. Require BOTH Kp and Kd to match the old defaults so a user who
        # customized only one is treated as tuned.
        OLD_DEFAULT_PD_KP = 0.65
        OLD_DEFAULT_PD_KD = 0.5
        on_old_kp = abs(float(new_data.get(CONF_PD_KP, OLD_DEFAULT_PD_KP)) - OLD_DEFAULT_PD_KP) < 1e-9
        on_old_kd = abs(float(new_data.get(CONF_PD_KD, OLD_DEFAULT_PD_KD)) - OLD_DEFAULT_PD_KD) < 1e-9
        if on_old_kp and on_old_kd:
            new_data[CONF_PD_KP] = DEFAULT_PD_KP
            new_data[CONF_PD_KD] = DEFAULT_PD_KD
            _LOGGER.info(
                "Marstek: migrated config entry to version 4 (PD defaults Kp->%.2f, Kd->%.2f)",
                DEFAULT_PD_KP, DEFAULT_PD_KD,
            )
        else:
            _LOGGER.info(
                "Marstek: config entry to version 4 (PD gains hand-tuned, left as Kp=%s, Kd=%s)",
                new_data.get(CONF_PD_KP), new_data.get(CONF_PD_KD),
            )

    if entry.version < 5:
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
        targets = ("_max_cell_voltage", "_min_cell_voltage")
        count = 0
        for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            if (
                ent.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                and ent.unique_id.endswith(targets)
            ):
                ent_reg.async_update_entity(ent.entity_id, disabled_by=None)
                count += 1
        _LOGGER.info(
            "Marstek: migrated config entry to version 5 "
            "(re-enabled %d integration-disabled cell voltage sensor(s))",
            count,
        )

    if entry.version < 6:
        if new_data.pop(CONF_HOUSEHOLD_CONSUMPTION_SENSOR, None) is not None:
            _LOGGER.info(
                "Marstek: migrated config entry to version 6 "
                "(removed legacy household_consumption_sensor; home consumption is "
                "now always derived from grid + battery AC + solar)"
            )

    if entry.version < 7:
        from homeassistant.helpers import entity_registry as er

        @callback
        def _fix_home_consumption_uid(entity_entry):
            if entity_entry.unique_id == "marstek_venus_system_system_home_consumption":
                return {"new_unique_id": "marstek_venus_system_home_consumption"}
            return None

        await er.async_migrate_entries(hass, entry.entry_id, _fix_home_consumption_uid)

        # Renaming the unique_id does not change the registry entity_id (HA keeps
        # them separate), so rename it explicitly too — otherwise the entity keeps
        # the double-"system" id and the dashboard Home node stays unavailable.
        # Skip if the target id is already taken (e.g. the user renamed it by hand).
        ent_reg = er.async_get(hass)
        old_eid = "sensor.marstek_venus_system_system_home_consumption"
        new_eid = "sensor.marstek_venus_system_home_consumption"
        if ent_reg.async_get(old_eid) is not None and ent_reg.async_get(new_eid) is None:
            ent_reg.async_update_entity(old_eid, new_entity_id=new_eid)

        _LOGGER.info(
            "Marstek: migrated config entry to version 7 "
            "(fixed Home Consumption sensor unique_id + entity_id: removed duplicate 'system' prefix)"
        )

    if entry.version < 8:
        migrated_batteries = []
        for battery in new_data.get("batteries", []):
            nb = dict(battery)
            was_enabled = nb.get("enable_charge_hysteresis", False)
            nb["enable_charge_hysteresis"] = True
            # Preserve a previously-configured percent; otherwise apply the floor.
            pct = nb.get("charge_hysteresis_percent") if was_enabled else MIN_CHARGE_HYSTERESIS_PERCENT
            try:
                pct = int(pct)
            except (TypeError, ValueError):
                pct = MIN_CHARGE_HYSTERESIS_PERCENT
            nb["charge_hysteresis_percent"] = max(MIN_CHARGE_HYSTERESIS_PERCENT, pct)
            migrated_batteries.append(nb)
        new_data["batteries"] = migrated_batteries
        _LOGGER.info(
            "Marstek: migrated config entry to version 8 "
            "(charge hysteresis now mandatory; min %d%%, configured values preserved)",
            MIN_CHARGE_HYSTERESIS_PERCENT,
        )

    if entry.version < 9:
        # System-level entities used to key their unique_id on the config
        # entry_id (`f"{entry.entry_id}_{key}"`). The Omnibattery domain
        # migration creates a NEW config entry (new entry_id), so those
        # unique_ids changed and HA registered duplicates: the old entities
        # became orphans (device_id None, stale entry_id prefix) while the new
        # ones got bumped to `_2` entity_ids. The dashboard (which matches by
        # translation_key) then grabbed the dead orphan and rendered blanks.
        #
        # Fix: re-key these unique_ids to a STABLE prefix ("marstek_venus_system_",
        # matching the aggregate sensors so future entry recreation can't churn
        # them) and heal any duplicates. The entry_id is either a 26-char ULID
        # (current HA) or a 32-char lowercase hex (`uuid4().hex`, older installs
        # that migrate 2.0.x -> 3.0.0), so the logical key is everything after the
        # first `<entry_id>_`. Per-battery entities key on device_key (host_port)
        # and aggregates already use the stable prefix, so neither matches the
        # entry_id pattern and both are left untouched.
        import re as _re
        from homeassistant.helpers import entity_registry as er

        STABLE = "marstek_venus_system_"
        _entry_key = _re.compile(r"^(?:[0-9A-Z]{26}|[0-9a-f]{32})_(.+)$")

        ent_reg = er.async_get(hass)
        by_key: dict[str, list] = {}
        for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            m = _entry_key.match(ent.unique_id)
            if m:
                by_key.setdefault(m.group(1), []).append(ent)

        healed = 0
        for key, cands in by_key.items():
            new_uid = f"{STABLE}{key}"

            # Keeper = the entity to preserve: prefer one bound to the device
            # AND on the current entry_id (the live `_2` in the already-migrated
            # case), then any device-bound one (fresh-migrant moved entity),
            # else current-entry, else first.
            keeper = next(
                (c for c in cands
                 if c.device_id and c.unique_id.startswith(entry.entry_id + "_")),
                None,
            ) or next((c for c in cands if c.device_id), None) \
              or next((c for c in cands if c.unique_id.startswith(entry.entry_id + "_")), None) \
              or cands[0]

            # Delete the duplicate orphan(s); the first one holds the clean
            # (non-suffixed) entity_id the keeper should reclaim.
            clean_eid = None
            for o in cands:
                if o is keeper:
                    continue
                if clean_eid is None:
                    clean_eid = o.entity_id
                ent_reg.async_remove(o.entity_id)

            update: dict = {}
            if not ent_reg.async_get_entity_id(keeper.domain, DOMAIN, new_uid):
                update["new_unique_id"] = new_uid
            if (clean_eid and clean_eid != keeper.entity_id
                    and ent_reg.async_get(clean_eid) is None):
                update["new_entity_id"] = clean_eid
            if update:
                ent_reg.async_update_entity(keeper.entity_id, **update)
                healed += 1

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 9 "
            "(re-keyed %d system entity unique_id(s) to stable prefix; "
            "removed post-rebrand duplicates)",
            healed,
        )

    if entry.version < 10:
        _LOGGER.info("Omnibattery: migrated config entry to version 10 (renamed title to Omnibattery)")

    if entry.version < 11:
        # Never infer or enable a physical phase layout during migration.  Empty
        # assignments are normalized so a later activation can collect them in
        # one atomic options-flow step.
        new_data[CONF_THREE_PHASE_ENABLED] = DEFAULT_THREE_PHASE_ENABLED
        new_data["batteries"] = [
            {
                **dict(battery),
                CONF_BATTERY_PHASE: normalize_battery_phase(
                    battery.get(CONF_BATTERY_PHASE)
                ),
            }
            for battery in new_data.get("batteries", [])
        ]
        _LOGGER.info(
            "Omnibattery: migrated config entry to version 11 "
            "(three-phase protection disabled; battery phases normalized)",
        )

    if entry.version < 12:
        new_data["batteries"] = [
            {
                **dict(battery),
                CONF_DC_PV_CONNECTED: bool(
                    battery.get(
                        CONF_DC_PV_CONNECTED,
                        battery.get(CONF_BATTERY_VERSION) in ("vA", "vD"),
                    )
                ),
            }
            for battery in new_data.get("batteries", [])
        ]
        _LOGGER.info(
            "Omnibattery: migrated config entry to version 12 "
            "(recorded whether Venus A/D MPPT panels are connected)",
        )

    if entry.version < 13:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        mode = new_data.get(CONF_PREDICTIVE_CHARGING_MODE)
        dp_value = new_data.pop(CONF_DP_PRICE_DISCHARGE_CONTROL, None)
        rt_value = new_data.pop(CONF_RT_PRICE_DISCHARGE_CONTROL, None)
        if mode == PREDICTIVE_MODE_DYNAMIC_PRICING and dp_value is not None:
            merged_enabled = bool(dp_value)
        elif mode == PREDICTIVE_MODE_REALTIME_PRICE and rt_value is not None:
            merged_enabled = bool(rt_value)
        else:
            merged_enabled = bool(dp_value) or bool(rt_value)
        new_data[CONF_PRICE_DISCHARGE_CONTROL] = merged_enabled

        old_uids = (
            f"{SYSTEM_UNIQUE_ID_PREFIX}dp_price_discharge_control",
            f"{SYSTEM_UNIQUE_ID_PREFIX}rt_price_discharge_control",
        )
        new_uid = f"{SYSTEM_UNIQUE_ID_PREFIX}price_discharge_control"
        ent_reg = er.async_get(hass)
        candidates = [
            ent for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
            if ent.unique_id in old_uids
        ]
        removed_duplicate = False
        if candidates:
            # Prefer the entity matching the currently-active mode as the
            # keeper, so its entity_id (and history) survive untouched; a
            # past mode switch may have left the other one stale.
            keeper = next(
                (c for c in candidates if (
                    (mode == PREDICTIVE_MODE_DYNAMIC_PRICING and c.unique_id.endswith("dp_price_discharge_control"))
                    or (mode == PREDICTIVE_MODE_REALTIME_PRICE and c.unique_id.endswith("rt_price_discharge_control"))
                )),
                candidates[0],
            )
            for cand in candidates:
                if cand is not keeper:
                    ent_reg.async_remove(cand.entity_id)
                    removed_duplicate = True
            if not ent_reg.async_get_entity_id(keeper.domain, DOMAIN, new_uid):
                ent_reg.async_update_entity(keeper.entity_id, new_unique_id=new_uid)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 13 "
            "(merged dp/rt price-discharge-control switches into price_discharge_control%s)",
            "; removed stale duplicate from a past mode switch" if removed_duplicate else "",
        )

    if entry.version < 14:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        new_data.pop(CONF_PREDICTIVE_GRID_CHARGE_MARGIN_PCT, None)

        removed_uid = f"{SYSTEM_UNIQUE_ID_PREFIX}{CONF_PREDICTIVE_GRID_CHARGE_MARGIN_PCT}"
        ent_reg = er.async_get(hass)
        entity_id = ent_reg.async_get_entity_id("number", DOMAIN, removed_uid)
        if entity_id:
            ent_reg.async_remove(entity_id)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 14 "
            "(removed predictive_grid_charge_margin_pct; superseded by the "
            "solar-forecast safety margin)",
        )

    if entry.version < 15:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        # Export power is no longer a knob: anti-curtailment and high-price
        # discharge both use the fleet's own discharge power (already capped by
        # the system-wide discharge limit, which is the knob for exporting less).
        dropped = (
            "predischarge_max_export_power_w",
            CONF_PREDISCHARGE_EXPORT_MODE,
            CONF_HIGH_PRICE_DISCHARGE_MAX_POWER,
        )
        for key in dropped:
            new_data.pop(key, None)

        ent_reg = er.async_get(hass)
        for key in dropped:
            entity_id = ent_reg.async_get_entity_id(
                "number", DOMAIN, f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
            )
            if entity_id:
                ent_reg.async_remove(entity_id)

        # The old flow wrote a 0% reserve to every entry, including the vast
        # majority that never enabled pre-discharge.  Drop it so those reach
        # the new 20% default instead of an anti-curtailment that may empty the
        # fleet for a forecast that never arrives.
        if not new_data.get(CONF_SMART_PREDISCHARGE_ENABLED) and not new_data.get(
            CONF_PREDISCHARGE_RESERVE_SOC
        ):
            new_data.pop(CONF_PREDISCHARGE_RESERVE_SOC, None)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 15 "
            "(dropped the export-power knobs; discharge power is now the limit)",
        )

    if entry.version < 16:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        # The two high-price switches became one select (off / surplus /
        # surplus + arbitrage). Arbitrage alone has no option: fold it into the
        # full rung so the select shows what actually runs.
        if new_data.get(CONF_HIGH_PRICE_DISCHARGE_ENABLED):
            new_data[CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED] = True

        ent_reg = er.async_get(hass)
        for key in ("high_price_discharge", "high_price_surplus_export"):
            entity_id = ent_reg.async_get_entity_id(
                "switch", DOMAIN, f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
            )
            if entity_id:
                ent_reg.async_remove(entity_id)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 16 "
            "(high-price switches merged into the high_price_sale select)",
        )

    if entry.version < 17:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        # One grid import cap (#506): peak shaving's own limit folds into the
        # contracted power. The lower of the two when peak shaving was on (the
        # user chose that number; falling short is what trips a breaker).
        # Literals: the limit's constants are gone, these were its defaults.
        limit = new_data.pop("capacity_protection_limit", 2500)
        cap = new_data.get(CONF_MAX_CONTRACTED_POWER, 7000)
        if new_data.get(CONF_CAPACITY_PROTECTION_ENABLED) and limit and limit > 0:
            cap = min(cap, limit) if cap and cap > 0 else limit
        new_data[CONF_MAX_CONTRACTED_POWER] = cap

        ent_reg = er.async_get(hass)
        entity_id = ent_reg.async_get_entity_id(
            "number", DOMAIN, f"{SYSTEM_UNIQUE_ID_PREFIX}capacity_protection_limit"
        )
        if entity_id:
            ent_reg.async_remove(entity_id)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 17 "
            "(one grid import cap: %sW)", cap,
        )

    if entry.version < 18:
        from homeassistant.helpers import entity_registry as er

        # The backup offgrid threshold is gone: the backup exclusion follows
        # the inverter's outage state, not the load on the port.
        new_data["batteries"] = [
            {k: v for k, v in battery.items() if k != "backup_offgrid_threshold"}
            for battery in new_data.get("batteries", [])
        ]
        ent_reg = er.async_get(hass)
        for registered in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            if registered.domain == "number" and registered.unique_id.endswith(
                "_backup_offgrid_threshold"
            ):
                ent_reg.async_remove(registered.entity_id)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 18 "
            "(backup offgrid threshold removed)",
        )

    new_options = dict(entry.options)
    if entry.version < 19:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        # Literals: the constants are gone with the switch (#888).
        for key in ("discharge_reserve_enabled", "discharge_reserve_min_saving"):
            new_data.pop(key, None)
            new_options.pop(key, None)
        # By unique_id: installs carry marstek_venus_* and omnibattery_* ids.
        ent_reg = er.async_get(hass)
        for domain, key in (("switch", "discharge_reserve"),
                            ("number", "discharge_reserve_min_saving")):
            entity_id = ent_reg.async_get_entity_id(
                domain, DOMAIN, f"{SYSTEM_UNIQUE_ID_PREFIX}{key}"
            )
            if entity_id:
                ent_reg.async_remove(entity_id)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 19 "
            "(Discharge Reserve switch and minimum saving removed)",
        )

    if entry.version < 20:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        _migrate_safety_margin_to_pct(new_data)
        ent_reg = er.async_get(hass)
        entity_id = ent_reg.async_get_entity_id(
            "number", DOMAIN, f"{SYSTEM_UNIQUE_ID_PREFIX}{CONF_PREDICTIVE_SAFETY_MARGIN_KWH}"
        )
        if entity_id:
            ent_reg.async_remove(entity_id)

        _LOGGER.info(
            "Omnibattery: migrated config entry to version 20 "
            "(solar safety margin is now a %% of the forecast sun)",
        )

    if entry.version < 21:
        if new_data.get(CONF_ROUND_TRIP_EFFICIENCY) == DEFAULT_ROUND_TRIP_EFFICIENCY:
            new_data.pop(CONF_ROUND_TRIP_EFFICIENCY)
        _LOGGER.info(
            "Omnibattery: migrated config entry to version 21 "
            "(round-trip efficiency 0.85 now means the measured value only when unset)",
        )

    if entry.version < 22:
        from homeassistant.helpers import entity_registry as er
        from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX

        # #949: the grid import cap always counts excluded devices, so their
        # Peak Shaving switch is gone.
        new_data.pop(CONF_CAPACITY_PROTECTION_EXCLUDED_DEVICES, None)
        ent_reg = er.async_get(hass)
        entity_id = ent_reg.async_get_entity_id(
            "switch", DOMAIN,
            f"{SYSTEM_UNIQUE_ID_PREFIX}{CONF_CAPACITY_PROTECTION_EXCLUDED_DEVICES}",
        )
        if entity_id:
            ent_reg.async_remove(entity_id)
        _LOGGER.info(
            "Omnibattery: migrated config entry to version 22 "
            "(Peak Shaving for excluded devices switch removed)",
        )

    hass.config_entries.async_update_entry(
        entry,
        title="Omnibattery",
        data=new_data,
        options=new_options,
        version=22,
    )
    return True


def _migrate_safety_margin_to_pct(data: dict) -> None:
    """v20: drop the kWh safety margin; a stored 0 stays 0 %.

    Any other kWh value has no fixed sun to turn it into a %, so it gives
    way to the default (the key is left unset).
    """
    kwh = data.pop(CONF_PREDICTIVE_SAFETY_MARGIN_KWH, None)
    try:
        if kwh is not None and float(kwh) == 0.0:
            data[CONF_PREDICTIVE_SAFETY_MARGIN_PCT] = 0.0
    except (TypeError, ValueError):
        pass


def _device_owns_initial_config(brand: str) -> bool:
    """Return whether setup must preserve configuration stored by the device."""
    return driver_class(brand).TRAITS.device_owns_initial_config


_LEGACY_ACTIVE_BALANCE_PREFIX = "active_balance_mode_"
_LEGACY_ACTIVE_BALANCE_MARKERS = (
    "active_balance_mode_enabled",
    "active_balance_mode_started_ts",
    "active_balance_mode_phase",
    "active_balance_mode_saved_max_soc",
)


def _legacy_active_balance_keys(battery_config: dict) -> set[str]:
    """Return persisted keys owned by the removed integrated balance runner."""
    return {
        key for key in battery_config
        if isinstance(key, str) and key.startswith(_LEGACY_ACTIVE_BALANCE_PREFIX)
    }


def _legacy_active_balance_is_running(battery_config: dict) -> bool:
    """Return whether legacy data indicates an interrupted active-balance run."""
    return any(
        bool(battery_config.get(key))
        for key in _LEGACY_ACTIVE_BALANCE_MARKERS
        if key != "active_balance_mode_saved_max_soc"
    ) or battery_config.get("active_balance_mode_saved_max_soc") is not None


def _legacy_active_balance_entity_id(hass: HomeAssistant, coordinator) -> str | None:
    """Resolve the old per-battery switch entity from its stable unique ID."""
    from homeassistant.helpers import entity_registry as er

    return er.async_get(hass).async_get_entity_id(
        "switch",
        DOMAIN,
        f"{coordinator.device_key}_active_balance_mode",
    )


async def _dismiss_legacy_active_balance_notifications(
    hass: HomeAssistant, coordinator, battery_config: dict | None = None
) -> None:
    """Dismiss notifications emitted by the removed integrated runner."""
    notification_ids = {
        f"marstek_active_balance_mode_{suffix}_{coordinator.device_key}"
        for suffix in ("start", "result")
    }
    # Later releases added the run timestamp (and, for results, the reason) to
    # the notification ID.  The timestamp is still in the legacy config when
    # an interrupted run is migrated, so dismiss those IDs too.
    if battery_config:
        started_ts = battery_config.get("active_balance_mode_started_ts")
        if started_ts:
            sanitized_device = "".join(
                char if char.isalnum() else "_"
                for char in str(coordinator.device_key)
            ).strip("_") or "unknown"
            sanitized_ts = "".join(
                char if char.isalnum() else "_" for char in str(started_ts)
            ).strip("_") or "unknown"
            notification_ids.add(
                f"{NOTIFICATION_ID_PREFIX}marstek_active_balance_mode_start_"
                f"{sanitized_device}_{sanitized_ts}"
            )
            reason = battery_config.get("active_balance_mode_completion_reason")
            if reason:
                sanitized_reason = "".join(
                    char if char.isalnum() else "_" for char in str(reason)
                ).strip("_") or "unknown"
                notification_ids.add(
                    f"{NOTIFICATION_ID_PREFIX}marstek_active_balance_mode_result_"
                    f"{sanitized_device}_{sanitized_ts}_{sanitized_reason}"
                )

    for notification_id in notification_ids:
        await async_dismiss(hass, notification_id)


async def _async_migrate_legacy_active_balance(
    hass: HomeAssistant,
    entry: ConfigEntry,
    controller,
    coordinators: list,
) -> None:
    """Remove the old active-balance state after a safe manual handoff.

    A stale, inactive record is metadata-only and can be removed immediately.
    An interrupted run is different: it may have left a temporary 100% charge
    cutoff behind. The battery is therefore acquired through the existing manual
    ownership path, idled and verified, restored, and released before its legacy
    keys and entity are deleted. Failures deliberately retain both the legacy
    record and manual ownership so setup can retry without guessing the hardware
    state.
    """
    if not coordinators:
        return

    original_data = entry.data
    batteries = [dict(item) for item in original_data.get("batteries", [])]
    data_changed = False

    for coordinator in coordinators:
        index = next(
            (
                idx
                for idx, battery in enumerate(batteries)
                if battery.get(CONF_HOST) == coordinator.host
                and battery.get(CONF_PORT) == coordinator.port
                and battery.get("slave_id", 1) == coordinator.slave_id
            ),
            None,
        )
        if index is None:
            continue

        battery = batteries[index]
        legacy_keys = _legacy_active_balance_keys(battery)
        old_entity_id = _legacy_active_balance_entity_id(hass, coordinator)
        if not legacy_keys and not old_entity_id:
            continue

        legacy_notification_config = dict(battery)
        active = _legacy_active_balance_is_running(battery)
        if active and not getattr(coordinator, "is_available", True):
            # An interrupted run is handed off through the hardware (idle,
            # verify, restore), which an unreachable battery cannot do: the
            # failure path would latch manual mode into the entry and freeze the
            # battery once it returns. Keep the legacy record and migrate it on
            # the reload that follows the battery answering again.
            _LOGGER.info(
                "[%s] Deferring the integrated active-balance handoff: the battery is unreachable",
                coordinator.name,
            )
            continue
        if not active:
            for key in legacy_keys:
                battery.pop(key, None)
            if old_entity_id:
                from homeassistant.helpers import entity_registry as er

                er.async_get(hass).async_remove(old_entity_id)
            await _dismiss_legacy_active_balance_notifications(
                hass, coordinator, legacy_notification_config
            )
            data_changed = data_changed or bool(legacy_keys)
            _LOGGER.info(
                "[%s] Removed stale integrated active-balance state",
                coordinator.name,
            )
            continue

        already_manual = bool(
            getattr(coordinator, CONF_BATTERY_MANUAL_MODE_ENABLED, False)
        )
        acquired_manual = False
        try:
            # Re-enter the ownership path even when another manual owner is
            # already present.  The old runner may have left a non-zero
            # hardware command behind, and the ownership helper is the one
            # place that performs the verified zero-power handoff.
            await controller._set_battery_manual_mode(coordinator, True)
            acquired_manual = not already_manual

            battery[CONF_BATTERY_MANUAL_MODE_ENABLED] = True
            battery["manual_force_mode"] = "None"
            battery["manual_set_charge_power"] = 0
            battery["manual_set_discharge_power"] = 0

            saved_max_soc = battery.get("active_balance_mode_saved_max_soc")
            if saved_max_soc is not None:
                try:
                    saved_max_soc_f = float(saved_max_soc)
                except (TypeError, ValueError) as err:
                    raise HomeAssistantError(
                        f"Invalid legacy max SOC {saved_max_soc!r}"
                    ) from err
                if not math.isfinite(saved_max_soc_f) or not 12 <= saved_max_soc_f <= 100:
                    raise HomeAssistantError(
                        f"Legacy max SOC out of range: {saved_max_soc!r}"
                    )
                restored_max_soc = int(round(saved_max_soc_f))
                coordinator.max_soc = restored_max_soc
                if coordinator.capabilities.hardware_soc_cutoff:
                    cutoff_ok = await coordinator.set_charge_cutoff(restored_max_soc)
                    if not cutoff_ok:
                        raise HomeAssistantError(
                            f"Could not restore charge cutoff to {restored_max_soc}%"
                        )
                battery["max_soc"] = restored_max_soc

            if acquired_manual:
                await controller._set_battery_manual_mode(coordinator, False)
                battery[CONF_BATTERY_MANUAL_MODE_ENABLED] = False
                battery["manual_force_mode"] = "None"
                battery["manual_set_charge_power"] = 0
                battery["manual_set_discharge_power"] = 0

            for key in legacy_keys:
                battery.pop(key, None)
            if old_entity_id:
                from homeassistant.helpers import entity_registry as er

                er.async_get(hass).async_remove(old_entity_id)
            await _dismiss_legacy_active_balance_notifications(
                hass, coordinator, legacy_notification_config
            )
            data_changed = True
            _LOGGER.info(
                "[%s] Migrated interrupted integrated active-balance state safely",
                coordinator.name,
            )
        except Exception as err:
            # The manual flag is the safety boundary. Keep it asserted even if
            # restoring the cutoff or releasing the ownership failed.
            coordinator.battery_manual_mode_enabled = True
            battery[CONF_BATTERY_MANUAL_MODE_ENABLED] = True
            battery["manual_force_mode"] = "None"
            battery["manual_set_charge_power"] = 0
            battery["manual_set_discharge_power"] = 0
            data_changed = True
            await async_notify(
                hass,
                HEALTH,
                (
                    f"{NOTIFICATION_ID_PREFIX}active_balance_migration_"
                    f"{coordinator.device_key}"
                ),
                text(hass, "migration.title", name=coordinator.name),
                text(hass, "migration.message", error=err),
            )
            _LOGGER.error(
                "[%s] Could not migrate integrated active-balance state; "
                "manual ownership retained: %s",
                coordinator.name,
                err,
            )

    if data_changed:
        new_data = dict(entry.data)
        new_data["batteries"] = batteries
        hass.config_entries.async_update_entry(entry, data=new_data)


SERVICE_EXCLUDE_CONSUMPTION_DAYS = "exclude_consumption_days"
SERVICE_SET_EXTRA_CONSUMPTION = "set_extra_consumption"
SERVICE_USE_MEASURED_ROUND_TRIP_EFFICIENCY = "use_measured_round_trip_efficiency"
SERVICE_USE_MEASURED_SOLAR_SAFETY_MARGIN = "use_measured_solar_safety_margin"
ATTR_START_DATE = "start_date"
ATTR_END_DATE = "end_date"
ATTR_DATE = "date"
ATTR_ENERGY_KWH = "energy_kwh"
ATTR_TOTAL_KWH = "total_kwh"
ATTR_START_TIME = "start_time"
ATTR_END_TIME = "end_time"

EXCLUDE_CONSUMPTION_DAYS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_START_DATE): cv.date,
        vol.Optional(ATTR_END_DATE): cv.date,
    }
)

SET_EXTRA_CONSUMPTION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DATE): cv.date,
        vol.Optional(ATTR_ENERGY_KWH): vol.All(
            vol.Coerce(float), vol.Range(min=-100, max=100)
        ),
        # Not 0: it would plan for an empty house, and in the other field it removes.
        vol.Optional(ATTR_TOTAL_KWH): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=200)
        ),
        vol.Optional(ATTR_START_TIME): cv.time,
        vol.Optional(ATTR_END_TIME): cv.time,
    }
)


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the domain-wide actions once, on the first entry setup."""
    if hass.services.has_service(DOMAIN, SERVICE_EXCLUDE_CONSUMPTION_DAYS):
        return

    from .tracking.consumption_tracker import VACATION_RETENTION_DAYS

    async def _async_exclude_consumption_days(call: ServiceCall) -> None:
        """Keep unrepresentative days out of the learned consumption."""
        start_date = call.data[ATTR_START_DATE]
        end_date = call.data.get(ATTR_END_DATE, start_date)
        if end_date < start_date:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="exclude_days_invalid_range",
            )
        today = dt_util.now().date()
        if (today - end_date).days > VACATION_RETENTION_DAYS:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="exclude_days_too_old",
                translation_placeholders={"days": str(VACATION_RETENTION_DAYS)},
            )
        for data in list(hass.data.get(DOMAIN, {}).values()):
            controller = data.get("controller") if isinstance(data, dict) else None
            tracker = getattr(controller, "_consumption_tracker", None)
            if tracker is None:
                continue
            await tracker.async_exclude_dates(start_date, end_date)
            invalidate = getattr(controller, "invalidate_predictive_plan", None)
            if callable(invalidate):
                invalidate("consumption days excluded")

    hass.services.async_register(
        DOMAIN,
        SERVICE_EXCLUDE_CONSUMPTION_DAYS,
        _async_exclude_consumption_days,
        schema=EXCLUDE_CONSUMPTION_DAYS_SCHEMA,
    )

    async def _async_set_extra_consumption(call: ServiceCall) -> None:
        """Expect more or less household energy on one day; learning keeps the real load."""
        is_total = ATTR_TOTAL_KWH in call.data
        if is_total == (ATTR_ENERGY_KWH in call.data):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="extra_consumption_one_value",
            )
        now = dt_util.now()
        day = call.data[ATTR_DATE]
        if is_total and (
            day <= now.date() or ATTR_START_TIME in call.data or ATTR_END_TIME in call.data
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="total_consumption_whole_day",
            )
        midnight = _datetime.min.time()
        start = _datetime.combine(
            day, call.data.get(ATTR_START_TIME, midnight), tzinfo=now.tzinfo
        )
        end = _datetime.combine(
            day, call.data.get(ATTR_END_TIME, midnight), tzinfo=now.tzinfo
        )
        if end <= start:
            end += timedelta(days=1)  # until midnight, or a dinner that runs past it
        if end <= now:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="extra_consumption_past",
            )
        if ATTR_START_TIME not in call.data:
            start = max(start, now)  # today: all of it is still to come
        for data in list(hass.data.get(DOMAIN, {}).values()):
            controller = data.get("controller") if isinstance(data, dict) else None
            tracker = getattr(controller, "_consumption_tracker", None)
            if tracker is None:
                continue
            await tracker.async_set_extra_consumption(
                start,
                end,
                call.data[ATTR_TOTAL_KWH if is_total else ATTR_ENERGY_KWH],
                is_total=is_total,
            )
            controller.invalidate_predictive_plan("extra consumption changed")

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_EXTRA_CONSUMPTION,
        _async_set_extra_consumption,
        schema=SET_EXTRA_CONSUMPTION_SCHEMA,
    )

    async def _async_use_measured_round_trip_efficiency(call: ServiceCall) -> None:
        """Drop a fixed round-trip efficiency: the measured one applies again.

        A number entity cannot be cleared, so this is the way back from a
        fixed value (the panel's value editor calls it). The entry update
        re-reads the settings and re-plans like any other change.
        """
        for entry in hass.config_entries.async_entries(DOMAIN):
            if CONF_ROUND_TRIP_EFFICIENCY not in entry.data:
                continue
            data = dict(entry.data)
            data.pop(CONF_ROUND_TRIP_EFFICIENCY)
            hass.config_entries.async_update_entry(entry, data=data)
            _LOGGER.info("Round-trip efficiency follows the measured value again")

    hass.services.async_register(
        DOMAIN,
        SERVICE_USE_MEASURED_ROUND_TRIP_EFFICIENCY,
        _async_use_measured_round_trip_efficiency,
    )

    async def _async_use_measured_solar_safety_margin(call: ServiceCall) -> None:
        """Drop a fixed solar safety margin: the learned one applies again.

        Same way back as the efficiency: the panel's value editor calls it.
        """
        for entry in hass.config_entries.async_entries(DOMAIN):
            if CONF_PREDICTIVE_SAFETY_MARGIN_PCT not in entry.data:
                continue
            data = dict(entry.data)
            data.pop(CONF_PREDICTIVE_SAFETY_MARGIN_PCT)
            hass.config_entries.async_update_entry(entry, data=data)
            _LOGGER.info("Solar safety margin follows the learned value again")

    hass.services.async_register(
        DOMAIN,
        SERVICE_USE_MEASURED_SOLAR_SAFETY_MARGIN,
        _async_use_measured_solar_safety_margin,
    )


async def _setup_batteries_per_link(batteries, setup_battery):
    """Run ``setup_battery(index, config)`` for every battery, concurrently per link.

    Startup then costs the slowest battery, not the sum of all of them (#560:
    four proxied batteries held HA ~70 s). Batteries behind the same link (a
    gateway with several slave ids, a single-slot V3/EW11B port, one serial
    port) stay sequential: concurrent connects would fight over the one TCP
    slot and stretch the retry ladder. Returns coordinators in config order.
    """
    links: dict[tuple, list] = {}
    for battery_index, battery_config in enumerate(batteries):
        link = driver_class(battery_config.get("brand", DEFAULT_BRAND)).link_key(battery_config)
        links.setdefault(link, []).append((battery_index, battery_config))

    ready: dict = {}

    async def _setup_link(members):
        for battery_index, battery_config in members:
            ready[battery_index] = await setup_battery(battery_index, battery_config)

    results = await asyncio.gather(
        *(_setup_link(members) for members in links.values()),
        return_exceptions=True,
    )
    failure = next((r for r in results if isinstance(r, BaseException)), None)
    if failure is not None:
        # The other links kept connecting while one failed; release them so the
        # setup retry does not find their single TCP slots still held.
        for coordinator in ready.values():
            with contextlib.suppress(Exception):
                await coordinator.disconnect()
        raise failure
    return [ready[i] for i in sorted(ready)]


def _setup_evcc_plan_reader(hass: HomeAssistant, entry: ConfigEntry, external_loads) -> None:
    """Poll evcc's own plans when a planned end is an entity of ha-evcc.

    Checked on each poll, not once: ha-evcc may load after Omnibattery.
    """
    from .infra.evcc_plan import POLL_INTERVAL, EvccPlanReader, is_evcc_entity

    ends = [
        device.get("planned_end_sensor")
        for device in entry.data.get("excluded_devices", [])
        if device.get("planned_end_sensor")
    ]
    if not ends:
        return
    reader = EvccPlanReader(hass)
    external_loads.evcc_plans = reader

    async def _poll(_now=None) -> None:
        await reader.async_refresh([end for end in ends if is_evcc_entity(hass, end)])

    entry.async_on_unload(async_track_time_interval(hass, _poll, POLL_INTERVAL))
    entry.async_create_background_task(hass, _poll(), "omnibattery_evcc_plan")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Omnibattery from a config entry.

    A setup that raises or is cancelled after a battery connected is never
    unloaded, so its connections stayed open. A Marstek v3 or a single-slot
    bridge (EW11B) accepts one Modbus TCP client, and that orphaned one refused
    every later setup and reload until Home Assistant restarted. Each battery
    coordinator is released here before the failure is passed on.
    """
    opened: list = []
    try:
        return await _async_setup_entry(hass, entry, opened)
    except BaseException:
        for coordinator in opened:
            with contextlib.suppress(Exception):
                coordinator.set_shutting_down(True)
                await coordinator.disconnect()
        raise


async def _async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, opened: list) -> bool:
    """Set up the entry; every battery coordinator created is added to ``opened``."""
    _async_register_services(hass)
    from .chargers.websocket import async_register_charger_websocket

    async_register_charger_websocket(hass)
    hass.data.setdefault(DOMAIN, {})

    # Entries saved by early transition builds could contain both horizons.
    # Remaining-today is the persisted contract now; leave untouched legacy-only
    # entries alone, but clean the redundant whole-day value during setup.
    normalized_forecast_data = normalize_solar_forecast_config(dict(entry.data))
    if normalized_forecast_data != dict(entry.data):
        hass.config_entries.async_update_entry(entry, data=normalized_forecast_data)

    # Register the sidebar dashboard panel (once per HA instance, non-blocking).
    await _async_register_frontend_panel(hass, entry)

    # Backfill feature enable keys no longer written by the config/options flows.
    # The feature switch/slider entities are gated on key *presence*, so entries
    # predating a feature need the key for its dashboard controls to exist. A
    # missing key means the feature was never enabled → backfill False (no
    # behavior change); system power limits keep their legacy value-derived
    # default.
    _backfill = {
        _key: False
        for _key in (
            CONF_ENABLE_CHARGE_DELAY,
            CONF_DELAY_SOC_SETPOINT_ENABLED,
            CONF_ENABLE_TEMP_CHARGE_LIMIT,
            CONF_CAPACITY_PROTECTION_ENABLED,
            CONF_ENABLE_HOURLY_BALANCE,
            CONF_HIGH_PRICE_DISCHARGE_ENABLED,
            CONF_HIGH_PRICE_SURPLUS_EXPORT_ENABLED,
            CONF_SURPLUS_PRICE_HOLD_ENABLED,
        )
        if _key not in entry.data
    }
    if CONF_ENABLE_SYSTEM_POWER_LIMITS not in entry.data:
        _backfill[CONF_ENABLE_SYSTEM_POWER_LIMITS] = (
            (entry.data.get(CONF_SYSTEM_MAX_CHARGE_POWER, 0) or 0) > 0
            or (entry.data.get(CONF_SYSTEM_MAX_DISCHARGE_POWER, 0) or 0) > 0
        )
    if _backfill:
        hass.config_entries.async_update_entry(entry, data={**entry.data, **_backfill})
        _LOGGER.info("Backfilled feature enable keys: %s", _backfill)

    # Persist a copy of the config so a full integration delete stays recoverable
    # (see config_backup.py). Survives a config-entry deletion that the seamless
    # domain migration cannot, because it can't grab a deleted entry.
    from .config_backup import async_save_config_backup
    await async_save_config_backup(hass)

    # Load the per-serial synthetic-energy backup once, domain-level, before the
    # platforms set up their entities (so the sensors find it cached, no race).
    from .synthetic_energy_backup import async_get_backup
    await async_get_backup(hass)
    from .backup_discharge_store import async_get_backup_discharge_store
    backup_discharge_store = await async_get_backup_discharge_store(hass)

    # A MAC shared by several batteries belongs to a Modbus gateway, not to a
    # battery; publishing it would merge them into one registry device.
    entry_macs = publishable_macs(entry.data["batteries"])

    async def _setup_battery(battery_index, battery_config):
        coordinator = MarstekVenusDataUpdateCoordinator(
            hass,
            battery_config,
            consumption_sensor=entry.data["consumption_sensor"],
            backup_discharge_store=backup_discharge_store,
            backup_discharge_store_key=f"{entry.entry_id}:{battery_index}",
            mac=entry_macs[battery_index],
        )
        # Physical phase is metadata for the safety limiter only.  It is never
        # used as an input to the global Grid 0 controller.
        coordinator.phase = normalize_battery_phase(
            battery_config.get(CONF_BATTERY_PHASE)
        )

        # Restore persisted RS485 user preference and store entry reference for future persistence
        coordinator._config_entry = entry
        coordinator.rs485_user_disabled = battery_config.get("rs485_user_disabled", False)
        coordinator.battery_manual_mode_enabled = bool(
            battery_config.get(CONF_BATTERY_MANUAL_MODE_ENABLED, False)
        )
        coordinator.battery_capacity_kwh = battery_config.get("battery_capacity_kwh", 0.0)
        # Restore the user's configured ceilings into the normalized coordinator
        # model. ``effective_max_*`` then applies the physical/device cap without
        # destroying the value selected by the user.
        coordinator.configured_max_charge_power = battery_config.get(
            "user_max_charge_power",
            battery_config.get("max_charge_power", coordinator.configured_max_charge_power),
        )
        coordinator.configured_max_discharge_power = battery_config.get(
            "user_max_discharge_power",
            battery_config.get("max_discharge_power", coordinator.configured_max_discharge_power),
        )

        # Software manual-control + charge-ceiling state (Zendure-class drivers).
        coordinator.manual_force_mode = battery_config.get("manual_force_mode", "None")
        coordinator.manual_set_charge_power = min(
            battery_config.get("manual_set_charge_power", 0),
            coordinator.effective_max_charge_power,
        )
        coordinator.manual_set_discharge_power = min(
            battery_config.get("manual_set_discharge_power", 0),
            coordinator.effective_max_discharge_power,
        )
        # Seed the live display from the persisted manual targets until the first
        # control cycle refreshes them.
        coordinator.commanded_charge_power = coordinator.manual_set_charge_power
        coordinator.commanded_discharge_power = coordinator.manual_set_discharge_power
        coordinator._shadow_selects = {
            k[len("shadow_select_"):]: v
            for k, v in battery_config.items()
            if k.startswith("shadow_select_")
        }

        opened.append(coordinator)

        # Connect and fetch initial data
        try:
            connected = await coordinator.connect()
            if not connected:
                # V3 batteries / Modbus bridges (e.g. EW11B) accept only one TCP
                # connection; the slot from the previous session may not be released
                # yet on restart. Retry with escalating delays before giving up.
                for _delay in (2.0, 5.0, 10.0):
                    _LOGGER.warning(
                        "Initial connection to %s failed, retrying in %.0fs...",
                        coordinator.host, _delay,
                    )
                    await asyncio.sleep(_delay)
                    connected = await coordinator.connect()
                    if connected:
                        break
        except Exception as e:
            # A driver whose connect() raises (an HTTP session, an entity lookup)
            # is no different from one returning False: the battery is not there.
            _LOGGER.warning(
                "Connecting to %s at %s:%s raised %s",
                battery_config[CONF_NAME], coordinator.host, coordinator.port, e,
            )
            # A close on a link that never came up can raise in its own right
            # (an MQTT publish, a second client). Letting that escape would put
            # the entry in ERROR with no retry, which is the failure this whole
            # branch exists to avoid.
            with contextlib.suppress(Exception):
                await coordinator.disconnect()
            connected = False

        if not connected:
            # A battery that does not answer is set up unreachable instead of
            # failing the config entry. Raising ConfigEntryNotReady here tore the
            # whole system down over one switched-off battery: every other
            # battery, the controller and the dashboard went with it, and the
            # entry stayed in a setup-retry loop for as long as the device stayed
            # off. This battery instead starts unreachable, and the coordinator
            # reloads the entry once the device answers (the connect-time entity
            # definitions and the initial hardware configuration write can only
            # be redone by re-running setup) — see the coordinator's
            # _schedule_setup_reload_if_deferred.
            _LOGGER.warning(
                "Battery %s at %s:%s did not answer during setup; it starts unreachable "
                "and the integration reloads once it responds",
                battery_config[CONF_NAME], coordinator.host, coordinator.port,
            )
            coordinator.reload_entry_when_reachable = True
            # _consecutive_failures is what every consumer gates on to tell an
            # unreachable battery from an idle one (non_responsive_battery_names,
            # the non_responsive_batteries sensor, diagnostics). A battery that
            # never answered starts counted, so it is visibly unreachable before
            # the first poll instead of looking healthy until then.
            coordinator._consecutive_failures = 1
            # Every consumer of coordinator.data assumes setup ran a first
            # refresh, so hand them the same empty snapshot a battery whose reads
            # all failed produces. Assigned rather than pushed through
            # async_set_updated_data: nothing was read, so this is not an update.
            coordinator.data = {}
            return coordinator

        try:
            # Enable RS485 Control Mode first (required to apply configuration changes)
            # Only done during integration setup/reload, not repeated during runtime
            # Skip if the user explicitly disabled RS485 via the switch.
            if is_read_only(coordinator):
                # Its own app runs it: no control to take, no limits to write.
                _LOGGER.info("%s is read-only: nothing is written to it at setup", battery_config[CONF_NAME])
            elif coordinator.rs485_user_disabled:
                _LOGGER.info("Skipping RS485 enable for %s (user disabled)", battery_config[CONF_NAME])
            else:
                _LOGGER.info("Enabling RS485 Control Mode for %s (only on initial setup)", battery_config[CONF_NAME])
                if coordinator.capabilities.has_rs485_control:
                    await coordinator.set_rs485_control(True)
                    await asyncio.sleep(0.1)

            # Write initial configuration values to the battery: hardware SOC
            # cut-offs (v2 only) + max charge/discharge power caps. The driver
            # owns which registers exist for this version and the scaling.
            #
            # Registerless drivers (Zendure) are skipped: their SOC limits live
            # in device flash and are written directly by the soc_set/min_soc
            # number entities, which do NOT round-trip through battery_config.
            # So battery_config still holds the config-flow defaults (max_soc=100,
            # min_soc=12); re-asserting them here would clobber the user's
            # device-set values on every restart and re-arm the full-charge
            # taper/hysteresis machinery. The device is the source of truth and
            # the coordinator syncs soc_set/min_soc back from the poll.
            if is_read_only(coordinator):
                pass  # read-only (logged above): its limits are its own app's
            elif _device_owns_initial_config(coordinator.brand):
                _LOGGER.info("Skipping initial SOC config write for %s (registerless driver; device flash holds the user values)",
                           battery_config[CONF_NAME])
            else:
                max_charge_power = int(battery_config["max_charge_power"])
                max_discharge_power = int(battery_config["max_discharge_power"])

                _LOGGER.info("Writing initial configuration for %s (%s): max_soc=%d%%, min_soc=%d%%, max_charge=%dW, max_discharge=%dW",
                           battery_config[CONF_NAME], coordinator.battery_version or coordinator.brand,
                           battery_config["max_soc"], battery_config["min_soc"],
                           max_charge_power, max_discharge_power)

                await coordinator.apply_config(
                    max_soc_pct=battery_config["max_soc"],
                    min_soc_pct=battery_config["min_soc"],
                    max_charge_power_w=max_charge_power,
                    max_discharge_power_w=max_discharge_power,
                )

            # Manually trigger first refresh and wait for it
            await coordinator.async_request_refresh()
            # Give a moment for the data to be processed
            await asyncio.sleep(0.5)
        except Exception as e:
            # Disconnect on any setup error
            await coordinator.disconnect()
            raise ConfigEntryNotReady(f"Failed to set up {coordinator.host}: {e}") from e

        return coordinator

    coordinators = await _setup_batteries_per_link(entry.data["batteries"], _setup_battery)

    # Set up the charge/discharge controller BEFORE storing in hass.data
    # This allows the controller to register itself in hass.data[DOMAIN]["pid_controller"]
    controller = ChargeDischargeController(hass, coordinators, entry.data["consumption_sensor"], entry)
    # This is advisory only and is evaluated at setup and after option updates,
    # independently of grid-sensor health or the control loop.
    controller._check_solar_forecast_migration()
    _check_ev_charger_type_notice(hass, entry)
    predictive_configured = CONF_ENABLE_PREDICTIVE_CHARGING in entry.data

    from .tracking.consumption_tracker import ConsumptionTracker
    consumption_tracker = ConsumptionTracker(hass, entry, controller)
    controller._consumption_tracker = consumption_tracker
    # Calculated sensors that need a short Recorder recovery query (currently
    # the daily counter migration) must use the same entry-owned coordinator
    # as profile and legacy backfills. Attach it before platform setup starts.
    for coordinator in coordinators:
        coordinator._omnibattery_backfill_coordinator = (
            consumption_tracker._backfill_coordinator
        )
    await consumption_tracker.load_vacation_state()
    daily_operation_timeline = DailyOperationTimelineManager(
        hass, entry, controller
    )
    controller._daily_operation_timeline = daily_operation_timeline
    controller.daily_operation_timeline = daily_operation_timeline

    from .infra.external_loads import ExternalLoads
    controller._external_loads = ExternalLoads(hass, entry, controller)
    _setup_evcc_plan_reader(hass, entry, controller._external_loads)

    # Managed EV chargers (docs/plans/ocpp-ev-charging). Absent key = feature
    # off, so an entry without chargers runs exactly as before (EV-8). An
    # offline charger never blocks setup.
    if entry.data.get("chargers"):
        from .chargers.setup import async_build_charger_drivers, check_duplicate_excluded
        from .control.ev_charging import EVChargingManager

        check_duplicate_excluded(hass, entry)

        controller._ev_charging_mgr = EVChargingManager(
            hass, entry, controller, await async_build_charger_drivers(hass, entry)
        )
        controller._external_loads.ev_manager = controller._ev_charging_mgr

    from .control.power_distribution import PowerDistribution
    controller._power_distribution = PowerDistribution(hass, entry, controller)
    controller._phase_power_limiter.update_manual_mode_warning(
        entry.entry_id,
        controller.manual_mode_enabled,
    )

    # Remove the former integrated active-balance runner only after all
    # coordinators and the manual ownership path are ready. Interrupted legacy
    # runs are migrated with a verified zero-power handoff before their state is
    # discarded.
    await _async_migrate_legacy_active_balance(hass, entry, controller, coordinators)

    # Restore daily consumption history: try Store first (survives reloads), then binary sensor fallback
    loaded = await consumption_tracker.load_consumption_history()
    if not loaded:
        await _restore_consumption_history(hass, entry, controller)
        # If restored from binary sensor, migrate to Store for future reloads
        if controller._daily_consumption_history:
            await consumption_tracker.save_consumption_history()

    # If no history was restored from either source, initialize with default values
    if not controller._daily_consumption_history:
        consumption_tracker.initialize_history_with_defaults()
        await consumption_tracker.save_consumption_history()

    # Restore the independent 15-minute profile after the legacy daily history
    # is available.  A corrupt or incompatible profile is isolated and never
    # prevents the integration from starting.
    await consumption_tracker.load_consumption_profile()
    await consumption_tracker.load_solar_profile()

    # Restore household and solar accumulators from persistent storage
    await consumption_tracker.load_accumulators()
    await consumption_tracker.load_daily_energy()

    # Cost of the day with and without the battery: only with a price source.
    if has_price_source(controller):
        controller._savings_tracker = SavingsTracker(hass, controller)
        await controller._savings_tracker.async_load()

    # Directional battery flows for Home Assistant's Energy dashboard (no prices needed).
    if has_batteries(entry.data):
        controller._directional_energy = DirectionalEnergyTracker(hass, controller)
        await controller._directional_energy.async_load()

    # Whose turn it is to charge first.
    if len(coordinators) > 1:
        controller._charge_turns = ChargeTurns(hass, entry.entry_id)
        await controller._charge_turns.async_load()

    # Efficiency per power level, for the charge split and the diagnostics download.
    profiled = [c for c in coordinators if c.capabilities.dc_power_measured]
    if profiled:
        controller._power_profile = PowerProfile(hass, entry.entry_id)
        await controller._power_profile.async_load()
        for coordinator in profiled:
            entry.async_on_unload(coordinator.async_add_listener(
                partial(controller._power_profile.sample, coordinator)
            ))

    # Response times, for the diagnostics download only.
    timed = [c for c in coordinators if can_take_setpoint(c)]
    if timed:
        controller._power_timing = PowerTiming(hass, entry.entry_id)
        await controller._power_timing.async_load()
        for coordinator in timed:
            entry.async_on_unload(coordinator.async_add_listener(
                partial(controller._sample_power_timing, coordinator)
            ))

    # Restore weekly charge completion state from previous session
    await controller._weekly_charge_mgr.load_state()
    await controller._charge_delay_mgr.load_state()
    # Restore solar T_start if not already restored by weekly charge state (date-based check)
    if controller._solar_t_start is None:
        await consumption_tracker.load_solar_t_start()

    # Learned sustained charge power per battery (#1021), before the first plan
    # and before the control timer starts.
    charge_power_learner = ChargePowerLearner(hass, entry.entry_id)
    await charge_power_learner.async_setup()
    controller._charge_power_learner = charge_power_learner
    controller._refresh_effective_system_capacities()

    # Restore the canonical predictive diagnostics through the pricing flow,
    # before Daily Operation consumes them.  The dashboard is strictly a
    # read-only view and must never use a refresh to rebuild control state.
    startup_now = dt_util.now()
    # The plan is the battery's: without one only the price source is used.
    plans_battery = predictive_configured and has_batteries(entry.data)
    if (
        plans_battery
        and controller.predictive_charging_enabled
        and not controller.predictive_charging_overridden
    ):
        await controller._pricing_mgr.async_refresh_chronological_diagnostics(
            now=startup_now
        )

    # Restore the current-day operation diary only after the profile and charge-delay
    # state are available, then seed the dashboard with the first authoritative view.
    await daily_operation_timeline.async_load()
    controller._refresh_daily_operation_timeline(
        now=startup_now, force_projection=True
    )

    # Set before the control loop starts: until the startup evaluation ends,
    # High-Price Sale must not sell from its own plan (#1000). True exactly
    # when that evaluation is scheduled below.
    controller._dp_startup_pending = bool(
        plans_battery
        and controller.predictive_charging_mode == PREDICTIVE_MODE_DYNAMIC_PRICING
        and controller.predictive_charging_enabled
        and not controller.predictive_charging_overridden
    )

    # Set up the control safety timer and store unsub callbacks for manual cancellation during unload.
    # Each unsub is registered twice: stored in hass.data so async_unload_entry can cancel
    # the timers early (before platform teardown), and via entry.async_on_unload so HA cleans
    # up on setup failure. The state-change tracker's unsub raises on a second call
    # (list.remove(x): x not in list), so wrap every unsub to be call-once.
    def _call_once(unsub):
        done = False

        def _wrapped():
            nonlocal done
            if not done:
                done = True
                unsub()

        return _wrapped

    unsub_control = _call_once(async_track_time_interval(
        hass, controller.schedule_control_cycle, timedelta(seconds=2.0)
    ))
    entry.async_on_unload(unsub_control)

    # Event-driven control: also run the control cycle the instant the grid
    # consumption sensor publishes a new value, so PD reacts at the sensor's
    # native cadence instead of waiting for the next safety-timer tick. The
    # state-reported listener also covers publications whose value and attributes
    # are unchanged. The timer above stays as a watchdog (runs the time-based
    # subsystems and forces a safety recalculation if the sensor goes silent).
    # Overlapping triggers are serialized by the controller's _control_lock.
    @callback
    def _on_consumption_changed(event):
        if event.data.get("entity_id") != controller.consumption_sensor:
            return
        # Record the publication before scheduling control.  A cycle can be busy
        # with battery I/O when the next meter update arrives; measuring cadence
        # only when that cycle eventually samples hass.states would turn a fast P1
        # into a false 65-second sensor.
        controller._observe_consumption_report(event)
        # Do not forward the Event as `now`; the handler expects datetime|None.
        controller.schedule_control_cycle()

    unsub_consumption = _call_once(async_track_state_change_event(
        hass, controller.consumption_sensor_ids, _on_consumption_changed
    ))
    entry.async_on_unload(unsub_consumption)

    # Newer Home Assistant versions emit EVENT_STATE_REPORTED for a publication
    # that leaves the state unchanged. Use it for exact cadence tracking only:
    # last_reported is health data, not a new feedback sample for the incremental
    # controller. Older versions simply keep the changed-state listener and the
    # control-loop fallback above.
    unsub_consumption_reported = None
    track_state_report_event = getattr(
        event_helpers, "async_track_state_report_event", None
    )
    if track_state_report_event is not None:
        @callback
        def _on_consumption_reported(event):
            controller._observe_consumption_report(event)

        unsub_consumption_reported = _call_once(track_state_report_event(
            hass, controller.consumption_sensor_ids, _on_consumption_reported
        ))
        entry.async_on_unload(unsub_consumption_reported)

    # Phase meters are safety inputs only. Their events trigger an immediate
    # review but deliberately do not enter the main-sensor cadence detector or
    # alter sensor_actual / active_target / Grid 0. Subscribe even when the
    # protection switch is currently off so enabling it from the dashboard does
    # not require an integration reload; the limiter ignores them while off.
    #
    # They schedule the cycle exactly like the grid-meter event does (no `now`),
    # so CONF_PD_MIN_CYCLE_INTERVAL paces them too. Passing a timestamp marked
    # them as the periodic safety timer, which is never gated - three phase
    # sensors on a 1 Hz P1 meter then drove several ungated control cycles per
    # second, each one a set-point write burst, and on a slow bridge (ESPHome
    # modbus_controller, Elfin EW11) the queue overflowed and the writes never
    # reached the battery (issue #452). Nothing is lost by pacing them:
    # _phase_safety_pending stays set until a cycle services it, and the 2 s
    # safety timer runs ungated regardless.
    phase_sensors = list(
        dict.fromkeys(
            entry.data.get(key)
            for key in (
                CONF_PHASE_1_CURRENT_SENSOR,
                CONF_PHASE_2_CURRENT_SENSOR,
                CONF_PHASE_3_CURRENT_SENSOR,
            )
            if entry.data.get(key)
        )
    )
    unsub_phase = None
    unsub_phase_reported = None
    if phase_sensors:
        @callback
        def _on_phase_sensor_changed(_event):
            controller._phase_safety_pending = True
            controller.schedule_control_cycle()

        unsub_phase = _call_once(
            async_track_state_change_event(
                hass,
                phase_sensors,
                _on_phase_sensor_changed,
            )
        )
        entry.async_on_unload(unsub_phase)

        if track_state_report_event is not None:
            @callback
            def _on_phase_sensor_reported(event):
                controller._phase_safety_pending = True
                controller.schedule_control_cycle()

            unsub_phase_reported = _call_once(
                track_state_report_event(
                    hass,
                    phase_sensors,
                    _on_phase_sensor_reported,
                )
            )
            entry.async_on_unload(unsub_phase_reported)

    # Set up hourly balance manager if enabled
    if controller._hourly_balance_mgr is not None:
        await controller._hourly_balance_mgr.async_setup()

    # Set up balance monitor. This is always enabled so users always get
    # battery health history from top-voltage balance measurements.
    from .tracking.balance_monitor import BalanceMonitor
    balance_monitor = BalanceMonitor(hass, entry, controller)
    await balance_monitor.async_setup()
    for coordinator in coordinators:
        await balance_monitor.async_restore_coordinator(coordinator)
    controller._balance_monitor = balance_monitor

    from .tracking.blueprint_measurement import (
        async_register_blueprint_balance_measurement_listener,
    )
    unsub_blueprint_measurement = _call_once(
        async_register_blueprint_balance_measurement_listener(
            hass,
            coordinators,
            balance_monitor,
        )
    )
    entry.async_on_unload(unsub_blueprint_measurement)

    hass.data[DOMAIN][entry.entry_id] = {
        "coordinators": coordinators,
        "controller": controller,
        "daily_operation_timeline": daily_operation_timeline,
        "unsub_control": unsub_control,
        "unsub_consumption": unsub_consumption,
        "unsub_consumption_reported": unsub_consumption_reported,
        "unsub_phase": unsub_phase,
        "unsub_phase_reported": unsub_phase_reported,
        "unsub_blueprint_measurement": unsub_blueprint_measurement,
        "balance_monitor": balance_monitor,
    }

    # Listen for config entry updates so config entities refresh their state
    async def _async_update_listener(hass: HomeAssistant, updated_entry: ConfigEntry) -> None:
        """Handle config entry updates (from Options Flow or config entities)."""
        if is_reload_pending(hass, updated_entry.entry_id) or getattr(
            controller, "_unloading", False
        ):
            _LOGGER.debug(
                "Ignoring stale config update callback for entry %s",
                updated_entry.entry_id,
            )
            return
        _LOGGER.debug("Config entry updated, hot-reloading controller parameters")
        if controller:
            controller.update_pd_parameters()
            controller._check_solar_forecast_migration()
            # Per-battery SOC limits are written straight onto the coordinator
            # and persisted through this same entry update, so the fingerprint
            # covers them as well as the predictive margins and the floor.
            fingerprint = controller.predictive_balance_fingerprint()
            if (
                controller._predictive_balance_fingerprint is not None
                and fingerprint != controller._predictive_balance_fingerprint
            ):
                controller.invalidate_predictive_plan("configuration changed")
            controller._predictive_balance_fingerprint = fingerprint
            tracker = getattr(controller, "_consumption_tracker", None)
            reconcile_vacation = getattr(tracker, "async_reconcile_vacation_mode", None)
            if callable(reconcile_vacation):
                await reconcile_vacation()
            profile = getattr(tracker, "consumption_profile", None)
            if profile is not None and profile.invalidate_if_configuration_changed():
                tracker.start_consumption_profile_backfill()
            solar_profile = getattr(tracker, "solar_profile", None)
            if solar_profile is not None:
                solar_profile.refresh_mode(getattr(controller, "solar_profile_mode", None))
                if solar_profile.invalidate_if_configuration_changed():
                    tracker.start_solar_profile_backfill()
            if (
                has_batteries(updated_entry.data)
                and controller.predictive_charging_enabled
                and not controller.predictive_charging_overridden
            ):
                diagnostic_now = dt_util.now()
                await controller._pricing_mgr.async_refresh_chronological_diagnostics(
                    now=diagnostic_now
                )
                controller._refresh_daily_operation_timeline(
                    now=diagnostic_now,
                    force_projection=True,
                )
        # Keep the recovery copy in sync with the latest options.
        from .config_backup import async_save_config_backup
        await async_save_config_backup(hass)

    # Seed the balance fingerprint now the coordinators exist, so the first
    # config change after startup is compared against the running values rather
    # than treated as the seed and silently ignored.
    controller._predictive_balance_fingerprint = controller.predictive_balance_fingerprint()

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    # Home Assistant does not unload the entries when it stops, and a battery
    # left in NOM would go on regulating with nobody watching the excluded
    # devices. Setup restores the user's choice.
    async def _on_homeassistant_stop(_event):
        await controller.async_on_homeassistant_stop()

    entry.async_on_unload(_call_once(
        hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _on_homeassistant_stop)
    ))

    # Schedule daily consumption capture at 23:55 local time every day
    # This captures the day's battery discharge energy before the sensor resets at midnight local
    # Also needed for weekly full charge delay (to estimate remaining consumption)
    needs_consumption_capture = predictive_configured or controller.charge_delay_enabled
    if needs_consumption_capture:
        entry.async_on_unload(
            async_track_time_change(
                hass, consumption_tracker.capture_daily_consumption, hour=23, minute=55, second=0
            )
        )
        _LOGGER.info("Daily consumption capture scheduled at 23:55 local time")

    # Schedule midnight reset for the grid-at-min-soc daily accumulator
    entry.async_on_unload(
        async_track_time_change(
            hass, consumption_tracker.reset_daily_grid_at_min_soc, hour=0, minute=0, second=5
        )
    )

    # Per-device entities are keyed by index: a removed excluded device leaves
    # the last index's entities behind. Drop them before the platforms add
    # the current ones.
    from .infra.excluded_device_entities import async_remove_orphaned_entities

    for _entity_id in async_remove_orphaned_entities(hass, entry):
        _LOGGER.info("Removed %s: its excluded device no longer exists", _entity_id)
    # The last battery is gone: so is every entity that described or commanded one.
    for _entity_id in remove_battery_entities(hass, entry):
        _LOGGER.info("Removed %s: no batteries are configured", _entity_id)
    for _entity_id in remove_read_only_controls(hass, entry, coordinators):
        _LOGGER.info("Removed %s: its battery is read-only", _entity_id)
    for _entity_id in remove_unused_priority_select(hass, coordinators):
        _LOGGER.info("Removed %s: no battery is observed next to a commanded one", _entity_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Refresh once the platforms have populated the entity registry. On a fresh
    # install the early registration above cannot yet resolve the per-device
    # Enabled switches; this second pass supplies their final (rename-safe) IDs
    # so runtime toggles immediately override the persisted panel fallback.
    await _async_register_frontend_panel(hass, entry)

    # Replace default consumption data with real recorder data
    # On reload HA is already running, so backfill immediately;
    # on fresh boot, wait for homeassistant_started so the recorder is ready
    needs_recorder_backfill = needs_consumption_capture or bool(
        getattr(consumption_tracker, "_legacy_accumulator_rebuild_pending", False)
    )
    if needs_recorder_backfill:
        # Only warn for entries that use history recovery. Configured predictive
        # charging still qualifies while its runtime switch is off.
        from .tracking.recorder_health import async_setup_recorder_health

        async_setup_recorder_health(hass, entry, controller)

        if hass.state == CoreState.running:
            await consumption_tracker.startup_backfill_consumption()
            _LOGGER.info("Startup consumption backfill executed immediately (reload)")
        else:
            async def _on_homeassistant_started(_event):
                await consumption_tracker.startup_backfill_consumption()

            entry.async_on_unload(
                hass.bus.async_listen(
                    "homeassistant_started", _on_homeassistant_started
                )
            )
            _LOGGER.info("Startup consumption backfill scheduled for after HA fully started")

    # Dynamic pricing: schedule daily evaluation at 00:05 and run startup catch-up
    if (
        plans_battery
        and controller.predictive_charging_mode == PREDICTIVE_MODE_DYNAMIC_PRICING
    ):
        async def _daily_pricing_evaluation(_now):
            # The scheduled 00:05 run is the sole full-day forecast.  Every
            # later rebuild must use the live remainder to avoid counting
            # already-consumed energy again.
            if (
                not controller.predictive_charging_enabled
                or controller.predictive_charging_overridden
            ):
                _LOGGER.debug(
                    "Dynamic pricing: daily evaluation skipped while predictive charging is disabled"
                )
                return
            await controller._pricing_mgr.evaluate_dynamic_pricing_now(
                horizon=DynamicPricingEvaluationHorizon.DAILY,
            )

        entry.async_on_unload(
            async_track_time_change(
                hass, _daily_pricing_evaluation, hour=0, minute=5, second=0
            )
        )
        _LOGGER.info("Dynamic pricing: daily evaluation scheduled at 00:05 local time")
        if controller._dp_startup_pending:
            controller._startup_dynamic_pricing_task = controller._create_entry_background_task(
                controller._startup_dynamic_pricing_evaluation(),
                "omnibattery_dynamic_pricing_startup",
            )
            _LOGGER.info("Dynamic pricing: startup evaluation task scheduled")

    return True


# Longest an unanswering battery may hold an unload: one connection attempt plus
# the stop, with room for one retry inside the driver.
_UNREACHABLE_STOP_TIMEOUT_S = 10.0


async def _async_stop_unreachable(coordinator) -> bool:
    """Try once to idle a battery whose last poll failed; False if it did not confirm."""
    async def _stop() -> bool:
        driver = coordinator.driver
        if not driver.connected and not await driver.connect():
            return False
        return await coordinator.standby()

    try:
        return bool(await asyncio.wait_for(_stop(), _UNREACHABLE_STOP_TIMEOUT_S))
    except TimeoutError:
        return False


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""

    data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if data:
        coordinators = data.get("coordinators", [])
        controller = data.get("controller")
        tracker = getattr(controller, "_consumption_tracker", None)

        # Stop producers first. Set the guard synchronously before removing
        # trackers so a callback already queued by HA cannot create a new task
        # while the entry is being torn down.
        if controller is not None:
            controller._unloading = True

        # Cancel periodic timers/callbacks before waiting for long work. The
        # coordinator owns its 1.5-second update interval; there is no second
        # explicit refresh loop.
        for key in (
            "unsub_control",
            "unsub_consumption",
            "unsub_consumption_reported",
            "unsub_phase",
            "unsub_phase_reported",
            "unsub_blueprint_measurement",
        ):
            if unsub := data.get(key):
                unsub()

        # Invalidate lifecycle generations and await every task that can still
        # touch the entry before any platform/hardware teardown starts.
        if controller is not None:
            stop_tasks = getattr(controller, "async_stop_background_tasks", None)
            if callable(stop_tasks):
                await stop_tasks()
        if tracker is not None:
            stop_tracker = getattr(tracker, "async_stop_background_work", None)
            if callable(stop_tracker):
                await stop_tracker()
        if controller is not None:
            # Remove the opt-in runtime override/blockers before the control
            # timer and entities disappear.  The plan itself is never persisted.
            controller._pricing_mgr.clear_curtailment_runtime("unload")
            controller._pricing_mgr.clear_negative_price_runtime("unload")
            controller._high_price_discharge_mgr.clear_runtime("unload")
            ev_mgr = getattr(controller, "_ev_charging_mgr", None)
            if ev_mgr is not None:
                await ev_mgr.async_shutdown()

            mode_manager = getattr(controller, "_autonomous_mode_mgr", None)
            if mode_manager is not None:
                mode_manager.clear_issues()

        # Set shutdown flag on all coordinators to suppress expected errors.
        for coordinator in coordinators:
            coordinator.set_shutting_down(True)

        # Give callbacks owned by older HA versions a short chance to observe
        # the shutdown flag after their entry task has been cancelled.
        await asyncio.sleep(0.3)

    # Unload platforms (removes entities)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Write shutdown registers and disconnect (no more interference from timers)
    if data := hass.data.get(DOMAIN, {}).get(entry.entry_id):
        coordinators = data.get("coordinators", [])

        _LOGGER.info("Shutting down integration - stopping all battery operations")
        for coordinator in coordinators:
            try:
                # A read-only battery was never taken: nothing to hand back.
                if is_read_only(coordinator):
                    continue

                # One failed poll is enough to look unreachable, and the battery
                # may still be running the last power order: it gets a short,
                # bounded stop below. One that was never read took no order
                # (a battery with a native mode is switched through its own entity,
                # which answers even when its telemetry does not).
                unreachable = (
                    not coordinator._is_connected and not supports_nom_mode(coordinator)
                )
                if unreachable and not coordinator.data:
                    _LOGGER.info(
                        "Skipping shutdown writes for %s - device never answered",
                        coordinator.name,
                    )
                    continue

                # Skip batteries feeding their backup port during a grid outage
                if coordinator.data and coordinator.driver.on_backup_power(
                    coordinator.data
                ):
                    _LOGGER.info("%s: Skipping shutdown writes - grid outage, feeding the backup output", coordinator.name)
                    continue

                # Set all power commands to 0 (idle) via the driver. standby()
                # paces its own writes — the client's inter-message pacing is
                # suppressed during shutdown.
                _LOGGER.info("Setting %s to standby mode", coordinator.name)
                if unreachable and not await _async_stop_unreachable(coordinator):
                    _LOGGER.warning(
                        "%s did not confirm the final stop: it may keep running its "
                        "last power order. Check it, and stop it from its own app "
                        "if needed",
                        coordinator.name,
                    )
                    continue
                idle = unreachable or await coordinator.standby()
                if not idle and supports_nom_mode(coordinator):
                    # Nobody is left to retry it: say so where it can be seen.
                    _LOGGER.error(
                        "%s: could not be confirmed in Manual while unloading",
                        coordinator.name,
                    )
                    mode_manager = getattr(
                        data.get("controller"), "_autonomous_mode_mgr", None
                    )
                    if mode_manager is not None:
                        mode_manager.raise_unconfirmed(coordinator)

                # Disable RS485 Control Mode (return control to battery's internal logic)
                _LOGGER.info("Disabling RS485 control mode for %s", coordinator.name)
                if coordinator.capabilities.has_rs485_control:
                    await coordinator.set_rs485_control(False)
                    await asyncio.sleep(0.1)

                _LOGGER.info("%s: Shutdown complete - all control registers reset", coordinator.name)
            except Exception as e:
                _LOGGER.error("Error shutting down battery %s: %s", coordinator.name, e)

        # Disconnect from all coordinators. One driver failing to close must
        # not skip the others, nor the persistence below.
        results = await asyncio.gather(
            *[c.disconnect() for c in coordinators], return_exceptions=True
        )
        for coordinator, result in zip(coordinators, results):
            if isinstance(result, BaseException):
                _LOGGER.error(
                    "Error disconnecting %s: %r", coordinator.name, result
                )

        controller = data.get("controller")

        async def _persist(label: str, step) -> None:
            try:
                await step()
            except Exception:  # noqa: BLE001 - keep saving the rest
                _LOGGER.exception("Error saving %s on unload", label)

        # Persist hourly balance state
        if controller and controller._hourly_balance_mgr is not None:
            await _persist(
                "hourly balance", controller._hourly_balance_mgr.async_unload
            )

        # Persist all throttled accumulators (consumption history + grid-at-min-soc,
        # daily solar/home/grid energy totals, household/solar accumulators) so a
        # reload doesn't revert these TOTAL_INCREASING sensors to the last throttled
        # (~5 min) save, which would step their values backwards and spam the log.
        if controller and controller._consumption_tracker is not None:
            await _persist(
                "consumption tracker",
                controller._consumption_tracker.async_save_all,
            )

        savings = getattr(controller, "_savings_tracker", None)
        if savings is not None:
            await _persist("savings", savings.async_save)

        directional = getattr(controller, "_directional_energy", None)
        if directional is not None:
            await _persist("directional energy", directional.async_save)

        power_profile = getattr(controller, "_power_profile", None)
        if power_profile is not None:
            await _persist("battery power profile", power_profile.async_save)

        charge_turns = getattr(controller, "_charge_turns", None)
        if charge_turns is not None:
            await _persist("charge turns", charge_turns.async_save)

        power_timing = getattr(controller, "_power_timing", None)
        if power_timing is not None:
            await _persist("battery response times", power_timing.async_save)

        if controller:
            timeline = getattr(controller, "_daily_operation_timeline", None)
            if timeline is not None:
                await _persist("daily operation timeline", timeline.async_shutdown)

        if unload_ok:
            hass.data[DOMAIN].pop(entry.entry_id, None)

    # Remove the sidebar panel only when no config entries remain, and only
    # once the platforms really unloaded (a failed unload keeps the entry).
    remaining = [
        e for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id != entry.entry_id
    ]
    if unload_ok and not remaining:
        _async_unregister_frontend_panel(hass)
        hass.services.async_remove(DOMAIN, SERVICE_EXCLUDE_CONSUMPTION_DAYS)
        hass.services.async_remove(DOMAIN, SERVICE_SET_EXTRA_CONSUMPTION)
        hass.services.async_remove(DOMAIN, SERVICE_USE_MEASURED_ROUND_TRIP_EFFICIENCY)
        hass.services.async_remove(DOMAIN, SERVICE_USE_MEASURED_SOLAR_SAFETY_MARGIN)

    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow removal of stale battery devices via the HA UI.

    Returns True when the device is not associated with any currently
    configured battery, letting the user delete orphaned devices left
    behind after the battery count was reduced or a battery's host/port
    changed.
    """
    from .const import CONF_SLAVE_ID, DEFAULT_SLAVE_ID
    from .infra.mac_tracking import device_key_for

    active_identifiers: set[tuple[str, str]] = {(DOMAIN, "marstek_venus_system")}
    for battery in config_entry.data.get("batteries", []):
        host = battery.get(CONF_HOST)
        port = battery.get(CONF_PORT)
        if host and port:
            # Must match MarstekVenusDataUpdateCoordinator.device_key: slave id 1
            # keeps the historical {host}_{port} form, others get a suffix.
            slave_id = battery.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID)
            device_key = device_key_for(host, port, slave_id)
            active_identifiers.add((DOMAIN, device_key))

    return not (device_entry.identifiers & active_identifiers)
