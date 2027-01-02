"""AlphaESS / Zinvolt config flow: host/port/slave step, live-coordinator reuse, power limits.

Imports only ``drivers.setup``, ``const`` and Home Assistant. ``alphaess.py``
imports ``ALPHAESS_SETUP`` from here to set ``AlphaEssModbusDriver.SETUP``, so
this module cannot import ``alphaess.py`` at the top (cycle): everything that
needs it imports it inside the function.

Unlike Anker, the power limits stay user inputs. The unit reports live BMS
limits (0x012C/0x012D), but those follow SOC and temperature and say nothing
about the inverter's AC rating, which is not readable over Modbus and differs
per SMILE model. The driver applies the BMS limits at runtime; the user sets
the AC rating here, starting from the Zinvolt figure.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from ..const import (
    CONF_DC_PV_CONNECTED,
    CONF_FULL_CHARGE_VOLTAGE_TAPER_ENABLED,
    CONF_SLAVE_ID,
    DOMAIN,
)
from .setup import DriverSetup, FlowKind, SetupContext, saved_dc_pv_connected

_LOGGER = logging.getLogger(__name__)

STEP_CONNECTION = "battery_connection_alphaess"
STEP_RECONFIGURE = "reconfigure_battery_alphaess"

ALPHAESS_DEFAULT_SLAVE_ID = 85
# Upper bound of the power sliders and the driver's static envelope: the largest
# SMILE-G3, the 20 kW T20 (#1092). The dispatch encoding allows less than 32000.
ALPHAESS_MAX_POWER_W = 20000
# Default per-unit AC limit offered at setup: the Zinvolt rating. Other SMILE
# models can be raised up to the ceiling above.
ALPHAESS_DEFAULT_POWER_W = 2000

_POWER_KEYS = ("max_charge_power", "max_discharge_power")


def _alphaess_apply_probe_caps(battery_data: dict, caps: dict) -> None:
    """Store the BMS limits seen by the probe (informational, not the configured limit)."""
    for key in ("device_max_charge_power", "device_max_discharge_power"):
        if key in caps:
            battery_data[key] = int(caps[key])


def _alphaess_power_ceilings(battery_data: dict) -> tuple[int, int]:
    """Slider ceilings: the static envelope, never the SOC-dependent BMS limits."""
    _ = battery_data
    return ALPHAESS_MAX_POWER_W, ALPHAESS_MAX_POWER_W


def _seed_power_defaults(data: dict, stored: dict | None) -> None:
    """Default the power limits a new battery starts with; a stored AlphaESS keeps its own.

    The limits of another brand's battery in this slot were for another inverter,
    the slider's (``user_*``) included: the form would offer them for this one.
    """
    stored = stored or {}
    replaces_other_brand = bool(stored) and stored.get("brand") != "alphaess"
    for key in _POWER_KEYS:
        if replaces_other_brand or key not in stored:
            data.setdefault(key, ALPHAESS_DEFAULT_POWER_W)
        if replaces_other_brand and f"user_{key}" in stored:
            data[f"user_{key}"] = ALPHAESS_DEFAULT_POWER_W


async def _validate_alphaess_connection(
    hass: Any,
    entry_id: str,
    host: str,
    port: int,
    slave_id: int,
) -> tuple[bool, dict[str, int]]:
    """Validate an AlphaESS connection without a second Modbus client.

    The unit accepts one Modbus TCP client. While the entry's coordinator holds
    that connection a probe would be refused, so a healthy coordinator for the
    same endpoint counts as proof of connectivity. A changed or unavailable
    endpoint still receives a normal probe.
    """
    from .alphaess import AlphaEssModbusDriver  # local: alphaess.py imports this module

    entry_data = getattr(hass, "data", {}).get(DOMAIN, {}).get(entry_id, {})
    for coordinator in entry_data.get("coordinators", []):
        if (
            getattr(coordinator, "brand", None) == "alphaess"
            and getattr(coordinator, "host", None) == host
            and int(getattr(coordinator, "port", 502)) == port
            and int(getattr(coordinator, "slave_id", ALPHAESS_DEFAULT_SLAVE_ID)) == slave_id
            and bool(getattr(coordinator, "is_available", False))
        ):
            data = getattr(coordinator, "data", None) or {}
            caps: dict[str, int] = {}
            for src, dst in (
                ("max_charge_power", "device_max_charge_power"),
                ("max_discharge_power", "device_max_discharge_power"),
            ):
                value = data.get(src)
                if isinstance(value, (int, float)) and int(value) > 0:
                    caps[dst] = int(value)
            _LOGGER.info(
                "Reusing active AlphaESS coordinator for connection validation at %s:%s slave %s",
                host, port, slave_id,
            )
            return True, caps

    return await AlphaEssModbusDriver.probe(host, port, slave_id)


def _slave_selector():
    return vol.All(
        NumberSelector(NumberSelectorConfig(min=1, max=247, step=1, mode=NumberSelectorMode.BOX)),
        vol.Coerce(int),
    )


async def _connection(flow, user_input: dict[str, Any] | None, ctx: SetupContext) -> FlowResult | dict:
    """Add (config flow) or edit (options flow) an AlphaESS SMILE / Zinvolt unit."""
    from .alphaess import AlphaEssModbusDriver  # local: alphaess.py imports this module

    errors = {}
    options = ctx.kind is FlowKind.OPTIONS
    battery_num = flow.battery_index + 1

    try:
        if user_input is not None:
            host = user_input[CONF_HOST]
            port = int(user_input.get(CONF_PORT, 502))
            slave_id = int(user_input.get(CONF_SLAVE_ID, ALPHAESS_DEFAULT_SLAVE_ID))
            if options:
                ok, caps = await _validate_alphaess_connection(
                    flow.hass, flow.config_entry.entry_id, host, port, slave_id
                )
            else:
                ok, caps = await AlphaEssModbusDriver.probe(host, port, slave_id)
            if not ok:
                errors["base"] = "cannot_connect"
            else:
                data = {
                    CONF_NAME: user_input[CONF_NAME],
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_SLAVE_ID: slave_id,
                    "brand": "alphaess",
                }
                _alphaess_apply_probe_caps(data, caps)
                _seed_power_defaults(data, ctx.battery if options else None)
                if not options:
                    return data
                flow._current_battery_data.update(data)
                return await flow.async_step_battery_limits()

        current = ctx.battery if options else None
        if current is not None:
            defaults = {
                CONF_NAME: current.get(CONF_NAME, f"AlphaESS {battery_num}"),
                CONF_HOST: current.get(CONF_HOST, ""),
                CONF_PORT: current.get(CONF_PORT, 502),
                CONF_SLAVE_ID: current.get(CONF_SLAVE_ID, ALPHAESS_DEFAULT_SLAVE_ID),
            }
        else:
            defaults = {
                CONF_NAME: f"AlphaESS {battery_num}",
                CONF_HOST: "",
                CONF_PORT: 502,
                CONF_SLAVE_ID: ALPHAESS_DEFAULT_SLAVE_ID,
            }
    except Exception as e:
        if not options:
            raise
        _LOGGER.error("Error in options flow battery_connection_alphaess step: %s", e, exc_info=True)
        return flow.async_abort(reason="unknown_error")

    host_field = (
        vol.Required(CONF_HOST, default=defaults[CONF_HOST]) if defaults[CONF_HOST]
        else vol.Required(CONF_HOST)
    )
    return flow.async_show_form(
        step_id=STEP_CONNECTION,
        data_schema=vol.Schema({
            vol.Required(CONF_NAME, default=defaults[CONF_NAME]): str,
            host_field: str,
            vol.Optional(CONF_PORT, default=defaults[CONF_PORT]): int,
            vol.Required(CONF_SLAVE_ID, default=defaults[CONF_SLAVE_ID]): _slave_selector(),
        }),
        errors=errors,
        description_placeholders={"battery_num": str(battery_num)},
    )


async def _reconfigure(flow, user_input: dict[str, Any] | None, ctx: SetupContext) -> FlowResult | dict:
    """Update connection settings for an AlphaESS battery during reconfiguration."""
    entry = ctx.entry
    current = ctx.battery or {}
    battery_num = flow.battery_index + 1
    errors = {}

    if user_input is not None:
        new_host = user_input[CONF_HOST]
        new_port = int(user_input.get(CONF_PORT, 502))
        slave_id = int(user_input.get(CONF_SLAVE_ID, ALPHAESS_DEFAULT_SLAVE_ID))
        ok, _ = await _validate_alphaess_connection(
            flow.hass, entry.entry_id, new_host, new_port, slave_id
        )
        if not ok:
            errors["base"] = "cannot_connect"
        else:
            old_host = current.get(CONF_HOST)
            old_port = current.get(CONF_PORT)
            # Only a host/port change migrates the registry ids, as for Anker.
            if old_host and old_port and (old_host != new_host or old_port != new_port):
                flow._migrate_battery_registry_ids(entry, old_host, old_port, new_host, new_port)
            return {
                CONF_NAME: user_input[CONF_NAME],
                CONF_HOST: new_host,
                CONF_PORT: new_port,
                CONF_SLAVE_ID: slave_id,
                "brand": "alphaess",
            }

    defaults = {
        CONF_NAME: current.get(CONF_NAME, f"AlphaESS {battery_num}"),
        CONF_HOST: current.get(CONF_HOST, ""),
        CONF_PORT: current.get(CONF_PORT, 502),
        CONF_SLAVE_ID: current.get(CONF_SLAVE_ID, ALPHAESS_DEFAULT_SLAVE_ID),
    }
    return flow.async_show_form(
        step_id=STEP_RECONFIGURE,
        data_schema=vol.Schema({
            vol.Required(CONF_NAME, default=defaults[CONF_NAME]): str,
            vol.Required(CONF_HOST, default=defaults[CONF_HOST]): str,
            vol.Required(CONF_PORT, default=defaults[CONF_PORT]): int,
            vol.Required(CONF_SLAVE_ID, default=defaults[CONF_SLAVE_ID]): _slave_selector(),
        }),
        errors=errors,
        description_placeholders={"battery_num": str(battery_num)},
    )


class _AlphaEssSetup(DriverSetup):
    async def reprobe(self, hass: Any, battery_config: dict, host: str) -> bool:
        from .alphaess import AlphaEssModbusDriver  # local: alphaess.py imports this module

        port = battery_config.get(CONF_PORT, 502)
        slave_id = battery_config.get(CONF_SLAVE_ID, ALPHAESS_DEFAULT_SLAVE_ID)
        _LOGGER.info("Probing AlphaESS at %s:%s slave %s", host, port, slave_id)
        result, _ = await AlphaEssModbusDriver.probe(host, port, slave_id)
        return result

    def power_ceilings(self, battery_data: dict) -> tuple[int, int]:
        return _alphaess_power_ceilings(battery_data)

    def finalize_limits(
        self, merged: dict, user_input: dict, battery_data: dict, ctx: SetupContext
    ) -> None:
        from .alphaess import AlphaEssModbusDriver

        merged[CONF_DC_PV_CONNECTED] = saved_dc_pv_connected(AlphaEssModbusDriver, merged, user_input)
        merged[CONF_FULL_CHARGE_VOLTAGE_TAPER_ENABLED] = False


ALPHAESS_SETUP = _AlphaEssSetup(
    steps={STEP_CONNECTION: _connection, STEP_RECONFIGURE: _reconfigure},
    entry_step=STEP_CONNECTION,
    reconfigure_entry_step=STEP_RECONFIGURE,
)
