"""Brand- and protocol-neutral contract for EV chargers.

``EVChargingManager`` only talks to this contract: modes, priority and site
limits branch on ``ChargerCapabilities``, never on the backend (HA entities or
OCPP). See docs/plans/ocpp-ev-charging/plan.md §2.2.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

# Normalized charger states.
STATUS_UNAVAILABLE = "unavailable"  # backend unreachable / no telemetry
STATUS_IDLE = "idle"                # no vehicle
STATUS_PLUGGED = "plugged"          # vehicle present, not drawing
STATUS_CHARGING = "charging"
STATUS_FAULT = "fault"

# Above this the vehicle is drawing, whatever the status sensor says.
CHARGING_POWER_W = 100.0


@dataclass(frozen=True)
class ChargerCapabilities:
    min_current_a: float = 6.0
    max_current_a: float = 16.0
    current_step_a: float = 1.0
    phases: int = 1
    nominal_voltage_v: float = 230.0
    # 0 A is a pause that keeps the session (otherwise pause = stop/switch off).
    zero_is_pause: bool = True
    # The backend reports whether the charger accepted an order.
    confirms_commands: bool = False
    # Typical delay order -> measured power (settle window).
    latency_s: float = 10.0
    has_session_energy: bool = False
    # The backend can say that no car is plugged in (otherwise one is assumed).
    reports_presence: bool = True

    def amps_to_w(self, amps: float, phases: int | None = None) -> float:
        return amps * self.nominal_voltage_v * (self.phases if phases is None else phases)

    def w_to_amps(self, watts: float, phases: int | None = None) -> float:
        return watts / (self.nominal_voltage_v * (self.phases if phases is None else phases))


@dataclass(frozen=True)
class ChargerTelemetry:
    status: str = STATUS_UNAVAILABLE
    power_w: float | None = None
    current_a: float | None = None
    session_energy_kwh: float | None = None
    # Limit the charger currently applies, if the backend can tell.
    limit_a: float | None = None
    sampled_at: datetime | None = None
    # False when "plugged" is only the default for an unrecognised status:
    # good enough to keep controlling, not to reserve sun for the car.
    presence_confirmed: bool = True

    @property
    def online(self) -> bool:
        return self.status != STATUS_UNAVAILABLE

    @property
    def plugged(self) -> bool:
        return self.status in (STATUS_PLUGGED, STATUS_CHARGING)

    @property
    def power_known(self) -> bool:
        return self.power_w is not None

    @property
    def drawing_w(self) -> float:
        """Measured power, 0 when unknown (never negative)."""
        return max(0.0, self.power_w or 0.0)


@dataclass(frozen=True)
class ChargerCommandResult:
    accepted: bool
    detail: str = ""


class ChargerDriver(ABC):
    """One controllable charger connector."""

    @abstractmethod
    def capabilities(self) -> ChargerCapabilities: ...

    @abstractmethod
    def telemetry(self) -> ChargerTelemetry: ...

    @abstractmethod
    async def set_limit(self, current_a: float | None) -> ChargerCommandResult:
        """Apply a current limit; None removes Omnibattery's own limit."""

    @abstractmethod
    async def pause(self) -> ChargerCommandResult: ...

    @abstractmethod
    async def resume(self) -> ChargerCommandResult: ...

    def stopped(self) -> bool:
        """The charger itself reads as stopped by an order, not just idle."""
        return False

    def stop_blocks_authorization(self) -> bool:
        """A stop order holds a session that is not authorised yet, on a charger
        that cannot ask for authorisation while it is stopped."""
        return False

    async def take_control(self) -> None:
        """Omnibattery control was switched on."""

    async def release(self) -> None:
        """Control switched off: remove Omnibattery's limit."""
        await self.resume()
        await self.set_limit(None)

    async def release_on_start(self) -> None:
        """Starting in monitor mode: nothing of ours to remove by default."""

    async def async_close(self, safe_current_a: float | None = None) -> None:
        """Release backend resources. ``safe_current_a`` is set when
        Omnibattery controlled the charger: leave it there (D11)."""
