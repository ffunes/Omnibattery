"""Connection and reconfigure flow for a Dyness AquaVolt behind an RS485 to Modbus TCP gateway."""
from __future__ import annotations

from typing import Any, Optional

import voluptuous as vol
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.data_entry_flow import FlowResult

from ..const import CONF_SLAVE_ID, DEFAULT_SLAVE_ID
from ..const import CONF_DC_PV_CONNECTED, CONF_FULL_CHARGE_VOLTAGE_TAPER_ENABLED
from homeassistant.helpers.selector import NumberSelector, NumberSelectorConfig, NumberSelectorMode
from .setup import DriverSetup, FlowKind, SetupContext, saved_dc_pv_connected

STEP_CONNECTION = "battery_connection_dyness"
STEP_RECONFIGURE = "reconfigure_battery_dyness"

# Protocol range of the rated power (register 1) and of EMSPowerSet (27512).
# Also the ceiling of a stored battery that has no rated power saved.
RATED_POWER_MAX_W = 60000

async def _probe(host: str, port: int, slave_id: int) -> Optional[int]:
    """Rated power in W, or None when the battery does not answer."""
    from .dyness import DynessModbusDriver
    return await DynessModbusDriver.probe(host, port, slave_id)

def _battery_data(user_input: dict, host: str, port: int, slave: int, rated_w: int) -> dict:
    return {CONF_NAME: user_input[CONF_NAME], CONF_HOST: host,
            CONF_PORT: port, CONF_SLAVE_ID: slave, "brand": "dyness",
            "device_max_charge_power": rated_w, "device_max_discharge_power": rated_w}

def _schema(current: dict, battery_num: int, *, reconfigure: bool):
    return vol.Schema({
        vol.Required(CONF_NAME, default=current.get(CONF_NAME, f"Dyness AquaVolt {battery_num}")): str,
        vol.Required(CONF_HOST, default=current.get(CONF_HOST, "") if reconfigure else ""): str,
        vol.Optional(CONF_PORT, default=current.get(CONF_PORT, 502)): int,
        vol.Required(CONF_SLAVE_ID, default=current.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID)):
            vol.All(vol.Coerce(int), vol.Range(min=1, max=247)),
    })

async def _connection(flow, user_input: dict[str, Any] | None, ctx: SetupContext) -> FlowResult | dict:
    current = ctx.battery or {}
    options = ctx.kind.value == "options"
    battery_num = flow.battery_index + 1
    errors = {}
    if user_input is not None:
        host = user_input[CONF_HOST]
        port = int(user_input.get(CONF_PORT, 502))
        slave = int(user_input.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID))
        rated_w = await _probe(host, port, slave)
        if rated_w is not None:
            return _battery_data(user_input, host, port, slave, rated_w)
        errors["base"] = "cannot_connect"
    return flow.async_show_form(
        step_id=STEP_CONNECTION,
        data_schema=_schema(current, battery_num, reconfigure=options),
        errors=errors,
        description_placeholders={"battery_num": str(battery_num)},
    )

async def _reconfigure(flow, user_input: dict[str, Any] | None, ctx: SetupContext) -> FlowResult | dict:
    current = ctx.battery or {}
    battery_num = flow.battery_index + 1
    errors = {}
    if user_input is not None:
        host = user_input[CONF_HOST]
        port = int(user_input.get(CONF_PORT, 502))
        slave = int(user_input.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID))
        rated_w = await _probe(host, port, slave)
        if rated_w is None:
            errors["base"] = "cannot_connect"
        else:
            old_host, old_port = current.get(CONF_HOST), current.get(CONF_PORT)
            if old_host and old_port and (old_host != host or int(old_port) != port):
                flow._migrate_battery_registry_ids(ctx.entry, old_host, old_port, host, port)
            return _battery_data(user_input, host, port, slave, rated_w)
    return flow.async_show_form(
        step_id=STEP_RECONFIGURE,
        data_schema=_schema(current, battery_num, reconfigure=True),
        errors=errors,
        description_placeholders={"battery_num": str(battery_num)},
    )

class _DynessSetup(DriverSetup):
    async def reprobe(self, hass: Any, battery_config: dict, host: str) -> bool:
        return await _probe(host, int(battery_config.get(CONF_PORT, 502)),
                            int(battery_config.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID))) is not None

    def power_ceilings(self, battery_data: dict) -> tuple[int, int]:
        return (int(battery_data.get("device_max_charge_power") or RATED_POWER_MAX_W),
                int(battery_data.get("device_max_discharge_power") or RATED_POWER_MAX_W))

    def limits_schema(self, battery_data: dict, base_fields: dict, ctx: SetupContext) -> dict:
        fields = dict(base_fields)
        saved = 0.0
        if ctx.kind is FlowKind.OPTIONS and ctx.battery is not None:
            saved = float((ctx.battery | battery_data).get("battery_capacity_kwh", 0.0))
        marker = (
            vol.Required("battery_capacity_kwh", default=saved)
            if ctx.kind is FlowKind.OPTIONS and saved > 0
            else vol.Required("battery_capacity_kwh")
        )
        fields[marker] = NumberSelector(NumberSelectorConfig(
            min=0.01, max=100, step=0.01,
            unit_of_measurement="kWh", mode=NumberSelectorMode.BOX,
        ))
        return fields

    def finalize_limits(self, merged: dict, user_input: dict,
                        battery_data: dict, ctx: SetupContext) -> None:
        from .dyness import DynessModbusDriver

        merged[CONF_DC_PV_CONNECTED] = saved_dc_pv_connected(DynessModbusDriver, merged, user_input)
        merged[CONF_FULL_CHARGE_VOLTAGE_TAPER_ENABLED] = False
        merged["battery_capacity_kwh"] = round(float(user_input.get("battery_capacity_kwh", 0.0)), 2)

DYNESS_SETUP = _DynessSetup(
    steps={STEP_CONNECTION: _connection, STEP_RECONFIGURE: _reconfigure},
    entry_step=STEP_CONNECTION,
    reconfigure_entry_step=STEP_RECONFIGURE,
)
