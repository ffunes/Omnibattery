"""Simulated charger for EV-charging tests: accepts/rejects, latency, minimum."""
from __future__ import annotations

import asyncio

from custom_components.omnibattery.chargers.base import (
    STATUS_CHARGING,
    STATUS_IDLE,
    STATUS_PLUGGED,
    ChargerCapabilities,
    ChargerCommandResult,
    ChargerDriver,
    ChargerTelemetry,
)


class SimCharger(ChargerDriver):
    def __init__(self, caps: ChargerCapabilities | None = None, *, plugged=True,
                 accept=True, hang=False):
        self.caps = caps or ChargerCapabilities()
        self.plugged = plugged
        self.accept = accept
        self.hang = hang
        self.limit_a = 0.0
        self.paused = True
        self.orders: list[tuple[str, float | None]] = []

    @property
    def power_w(self) -> float:
        if not self.plugged or self.paused or self.limit_a < self.caps.min_current_a:
            return 0.0
        return self.caps.amps_to_w(self.limit_a)

    def capabilities(self):
        return self.caps

    def telemetry(self):
        power = self.power_w
        status = STATUS_IDLE if not self.plugged else (
            STATUS_CHARGING if power > 0 else STATUS_PLUGGED
        )
        return ChargerTelemetry(status=status, power_w=power, limit_a=self.limit_a)

    async def _order(self, name, value):
        self.orders.append((name, value))
        if self.hang:
            await asyncio.sleep(3600)
        return ChargerCommandResult(self.accept)

    async def set_limit(self, current_a):
        result = await self._order("set_limit", current_a)
        if result.accepted:
            self.limit_a = current_a or 0.0
            self.paused = self.limit_a <= 0
        return result

    async def pause(self):
        result = await self._order("pause", None)
        if result.accepted:
            self.paused = True
        return result

    async def resume(self):
        result = await self._order("resume", None)
        if result.accepted:
            self.paused = False
        return result
