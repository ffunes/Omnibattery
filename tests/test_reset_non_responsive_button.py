"""The per-battery reset button retries now a battery flagged non-responsive."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from custom_components.omnibattery import button as button_module
from custom_components.omnibattery.button import ResetNonResponsiveButton
from custom_components.omnibattery.tracking import non_responsive_tracker as tracker_module
from custom_components.omnibattery.tracking.non_responsive_tracker import (
    NonResponsiveTracker,
)
from tests.conftest import FakeCoordinator


async def test_press_returns_the_battery_to_the_pool_and_keeps_the_fault_spell(caplog):
    tracker = NonResponsiveTracker(fail_threshold=3)
    coord = FakeCoordinator(name="BAT1")
    for _ in range(6):  # wake grace round, then the real exclusion
        tracker.record_non_delivery(coord, 300, 0)
    assert tracker.is_excluded(coord) is True
    since = tracker.batteries[coord]["degraded_since"]
    assert since is not None

    controller = SimpleNamespace(_non_responsive=tracker, _control_lock=asyncio.Lock())
    button = ResetNonResponsiveButton(controller, coord)
    button.hass = object()
    with (
        patch.object(button_module, "async_update_entity", AsyncMock()) as refresh,
        caplog.at_level("INFO", logger=tracker_module.__name__),
    ):
        await button.async_press()

    assert tracker.is_excluded(coord) is False
    # A retry proves nothing: the 30 min Repair for a dead battery keeps counting.
    assert tracker.batteries[coord]["degraded_since"] == since
    assert "[BAT1] Manual retry - retrying battery" in [r.getMessage() for r in caplog.records]
    refresh.assert_awaited_once_with(
        button.hass, "sensor.omnibattery_non_responsive_batteries"
    )
