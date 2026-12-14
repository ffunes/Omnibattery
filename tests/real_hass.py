"""A real Home Assistant for tests that start the whole integration.

The ``hass`` fixture of the HA test plugin is off in the plain ``pytest`` run
(see ``pytest.ini``) and the plugin does not load on Windows at all. This
builds the same in-process Home Assistant without the plugin, so these tests
run everywhere, in the plain run.

Not a test module. Import the fixture by name::

    from tests.real_hass import real_hass  # noqa: F401
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import loader
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_test_home_assistant

DOMAIN = "omnibattery"
GRID = "sensor.grid_power"
LOGGER = "custom_components.omnibattery"


@pytest.fixture
async def real_hass(tmp_path):
    """Home Assistant with custom integrations enabled and no sidebar panel.

    The panel needs the http and frontend components, which the test venv does
    not have: they are marked as loaded and the registration is patched out.
    """
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        hass.data.pop(loader.DATA_CUSTOM_COMPONENTS, None)
        hass.config.components.update({"http", "frontend", "panel_custom"})
        assert await async_setup_component(hass, "persistent_notification", {})
        hass.states.async_set(GRID, "0", {"unit_of_measurement": "W"})
        with patch(f"{LOGGER}._async_register_frontend_panel", AsyncMock()):
            yield hass
            for entry in hass.config_entries.async_entries(DOMAIN):
                await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            await hass.async_stop(force=True)


def notification_ids(hass) -> set[str]:
    """Ids of the persistent notifications now shown."""
    from homeassistant.components import persistent_notification

    return set(persistent_notification._async_get_or_create_notifications(hass))


def repair_ids(hass) -> set[str]:
    """Ids of the integration's open repairs."""
    return {
        issue_id
        for (domain, issue_id) in ir.async_get(hass).issues
        if domain == DOMAIN
    }


def integration_problems(caplog) -> list[str]:
    """The integration's WARNING and ERROR records, and anybody's ERROR.

    Home Assistant itself reports an entity that fails to write its state, a
    platform that fails to set up or a listener that raises.
    """
    import logging

    return [
        f"{record.levelname} {record.name}: {record.getMessage()}"
        for record in caplog.records
        if record.levelno >= logging.ERROR
        or (record.name.startswith(LOGGER) and record.levelno >= logging.WARNING)
    ]
