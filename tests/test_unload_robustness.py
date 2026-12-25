"""One driver failing to close must not abort the rest of the unload.

``asyncio.gather`` without ``return_exceptions`` re-raised the first
disconnect error, so the hourly balance, consumption tracker and daily
timeline were never saved and the entry's ``hass.data`` was left behind.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import custom_components.omnibattery as integration
from custom_components.omnibattery.const import DOMAIN


async def _noop(*_args, **_kwargs):
    return None


def _coordinator(name, *, fails=False):
    async def disconnect():
        if fails:
            raise ConnectionError("socket already gone")
        closed.append(name)

    closed = []
    coordinator = SimpleNamespace(
        name=name,
        _is_connected=False,  # skip the shutdown register writes
        disconnect=disconnect,
        set_shutting_down=lambda _flag: None,
        closed=closed,
    )
    return coordinator


def test_unload_saves_state_when_a_driver_fails_to_close(monkeypatch):
    monkeypatch.setattr(integration.asyncio, "sleep", _noop)
    saved = []

    def _saver(label, *, fails=False):
        async def save():
            if fails:
                raise OSError("disk full")
            saved.append(label)

        return save

    controller = SimpleNamespace(
        _unloading=False,
        async_stop_background_tasks=_noop,
        _pricing_mgr=SimpleNamespace(
            clear_curtailment_runtime=lambda _r: None,
            clear_negative_price_runtime=lambda _r: None,
        ),
        _high_price_discharge_mgr=SimpleNamespace(clear_runtime=lambda _r: None),
        # One persistence step failing must not skip the next ones either.
        _hourly_balance_mgr=SimpleNamespace(async_unload=_saver("hourly", fails=True)),
        _consumption_tracker=SimpleNamespace(
            async_stop_background_work=_noop,
            async_save_all=_saver("tracker"),
        ),
        _daily_operation_timeline=SimpleNamespace(async_shutdown=_saver("timeline")),
    )
    broken = _coordinator("broken", fails=True)
    healthy = _coordinator("healthy")
    entry = SimpleNamespace(entry_id="entry1")
    other_entry = SimpleNamespace(entry_id="entry2")

    async def unload_platforms(_entry, _platforms):
        return True

    hass = SimpleNamespace(
        data={
            DOMAIN: {
                "entry1": {"coordinators": [broken, healthy], "controller": controller}
            }
        },
        config_entries=SimpleNamespace(
            async_unload_platforms=unload_platforms,
            async_entries=lambda _domain: [entry, other_entry],
        ),
    )

    assert asyncio.run(integration.async_unload_entry(hass, entry)) is True

    assert healthy.closed == ["healthy"]
    assert saved == ["tracker", "timeline"]
    assert "entry1" not in hass.data[DOMAIN]


def _unreachable(*, data=None, link_open=True, stop=True, connect=True):
    """A battery whose last poll failed, right before the unload."""
    battery = _coordinator("lost")
    battery.data = {"battery_power": -985} if data is None else data
    battery.capabilities = SimpleNamespace(has_rs485_control=True)
    battery.standby = stop if callable(stop) else AsyncMock(return_value=stop)
    battery.set_rs485_control = AsyncMock(return_value=True)
    battery.driver = SimpleNamespace(
        connected=link_open, connect=AsyncMock(return_value=connect),
        on_backup_power=lambda data: data.get("backup", False),
    )
    return battery


def _unload(monkeypatch, battery):
    monkeypatch.setattr(integration.asyncio, "sleep", _noop)
    entry = SimpleNamespace(entry_id="entry1")
    hass = SimpleNamespace(
        data={DOMAIN: {"entry1": {"coordinators": [battery], "controller": None}}},
        config_entries=SimpleNamespace(
            async_unload_platforms=AsyncMock(return_value=True),
            async_entries=lambda _domain: [entry, SimpleNamespace(entry_id="entry2")],
        ),
    )
    assert asyncio.run(integration.async_unload_entry(hass, entry)) is True
    assert battery.closed == ["lost"]


def test_a_failed_last_poll_does_not_skip_the_final_stop(monkeypatch):
    battery = _unreachable()
    _unload(monkeypatch, battery)
    battery.standby.assert_awaited_once()
    battery.driver.connect.assert_not_awaited()
    battery.set_rs485_control.assert_awaited_once_with(False)


def test_a_closed_link_is_opened_once_for_the_final_stop(monkeypatch):
    battery = _unreachable(link_open=False)
    _unload(monkeypatch, battery)
    battery.driver.connect.assert_awaited_once()
    battery.standby.assert_awaited_once()


@pytest.mark.parametrize("answers", [
    {"stop": False}, {"link_open": False, "connect": False},
])
def test_a_stop_nobody_confirmed_is_said_in_the_log(monkeypatch, caplog, answers):
    battery = _unreachable(**answers)
    _unload(monkeypatch, battery)
    assert "lost" in caplog.text and "last power order" in caplog.text
    battery.set_rs485_control.assert_not_awaited()


def test_a_dead_battery_does_not_hold_the_unload(monkeypatch, caplog):
    async def never():
        await asyncio.Event().wait()

    monkeypatch.setattr(integration, "_UNREACHABLE_STOP_TIMEOUT_S", 0.01)
    _unload(monkeypatch, _unreachable(stop=never))
    assert "last power order" in caplog.text


@pytest.mark.parametrize("data", [{}, {"backup": True}])
def test_never_read_or_feeding_the_backup_port_gets_no_stop(monkeypatch, data):
    battery = _unreachable(data=data)
    _unload(monkeypatch, battery)
    battery.standby.assert_not_awaited()
