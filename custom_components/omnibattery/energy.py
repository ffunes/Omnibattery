"""Shared battery-energy calculations."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .const import DEFAULT_ROUND_TRIP_EFFICIENCY
from .drivers.base import can_take_setpoint


BACKUP_DISCHARGING_ENERGY_KEY = "backup_discharging_energy"
BACKUP_DAILY_DISCHARGING_ENERGY_KEY = "backup_daily_discharging_energy"
EFFECTIVE_TOTAL_DISCHARGING_ENERGY_KEY = "effective_total_discharging_energy"
BACKUP_CHARGING_ENERGY_KEY = "backup_charging_energy"
BACKUP_DAILY_CHARGING_ENERGY_KEY = "backup_daily_charging_energy"
EFFECTIVE_TOTAL_CHARGING_ENERGY_KEY = "effective_total_charging_energy"
_MAX_BACKUP_INTEGRATION_GAP_S = 600.0


def effective_total_discharging_energy(data: dict | None) -> float | None:
    """Return hardware discharge plus software-integrated backup output."""
    return _effective_total(
        data, EFFECTIVE_TOTAL_DISCHARGING_ENERGY_KEY, "total_discharging_energy"
    )


def effective_total_charging_energy(data: dict | None) -> float | None:
    """Return hardware charge plus software-integrated backup-port charge."""
    return _effective_total(
        data, EFFECTIVE_TOTAL_CHARGING_ENERGY_KEY, "total_charging_energy"
    )


def _effective_total(data: dict | None, effective_key: str, raw_key: str) -> float | None:
    if not data:
        return None
    effective = data.get(effective_key)
    if effective is not None:
        try:
            value = float(effective)
        except (TypeError, ValueError):
            pass
        else:
            return value if math.isfinite(value) and value >= 0 else None

    raw = data.get(raw_key)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


@dataclass
class BackupDischargeAccumulator:
    """Integrate driver-normalized discharge omitted by a hardware counter.

    The key fields default to discharge; the charge leg passes its own.
    """

    kwh: float = 0.0
    daily_kwh: float = 0.0
    reset_date: str | None = None
    last_sample_monotonic: float | None = None
    last_sample_active: bool = False
    raw_key: str = "total_discharging_energy"
    backup_key: str = BACKUP_DISCHARGING_ENERGY_KEY
    backup_daily_key: str = BACKUP_DAILY_DISCHARGING_ENERGY_KEY
    effective_key: str = EFFECTIVE_TOTAL_DISCHARGING_ENERGY_KEY

    def observe(
        self,
        *,
        now_monotonic: float,
        power_w: object,
        local_date: str,
    ) -> bool:
        """Consume one driver-normalized power sample and report whether kWh changed."""
        if self.reset_date != local_date:
            self.daily_kwh = 0.0
            self.reset_date = local_date
        last = self.last_sample_monotonic
        self.last_sample_monotonic = now_monotonic
        try:
            power = float(power_w)
        except (TypeError, ValueError, OverflowError):
            self.last_sample_active = False
            return False
        current_sample_active = math.isfinite(power) and power > 0
        previous_sample_active = self.last_sample_active
        self.last_sample_active = current_sample_active
        if last is None:
            return False

        elapsed_s = now_monotonic - last
        if elapsed_s <= 0 or elapsed_s > _MAX_BACKUP_INTEGRATION_GAP_S:
            return False
        # Require both endpoints to be active. This deliberately loses at most
        # one poll interval at each transition rather than attributing energy
        # from an inactive interval. The driver owns the definition of active.
        if not previous_sample_active or not current_sample_active:
            return False

        energy_kwh = power * elapsed_s / 3_600_000.0
        self.kwh += energy_kwh
        self.daily_kwh += energy_kwh
        return True

    def publish(self, data: dict) -> None:
        """Publish raw backup and corrected totals to coordinator data."""
        data[self.backup_key] = self.kwh
        data[self.backup_daily_key] = self.daily_kwh
        raw = data.get(self.raw_key)
        try:
            raw_value = float(raw)
        except (TypeError, ValueError):
            data.pop(self.effective_key, None)
            return
        if not math.isfinite(raw_value) or raw_value < 0:
            data.pop(self.effective_key, None)
            return
        data[self.effective_key] = raw_value + self.kwh


# Measured round-trip efficiency feeding the arbitrage gate / High-Price Sale
# when the user has not set their own value.
MEASURED_EFFICIENCY_MIN = 0.75
MEASURED_EFFICIENCY_MAX = 0.95
MEASURED_EFFICIENCY_MIN_CYCLES = 50.0
# Enough to check an efficiency curve, not to decide what to buy.
CURVE_CHECK_MIN_CYCLES = 10.0


def _lifetime_ac_kwh(coordinator) -> tuple[float, float, float] | None:
    """Return the lifetime (charge, discharge) at the AC side and the capacity, or None."""
    # Battery-side counters (Anker) give the cell efficiency, not the AC
    # round trip the arbitrage needs.
    if not getattr(getattr(coordinator, "capabilities", None), "lifetime_counters_ac", True):
        return None
    data = getattr(coordinator, "data", None) or {}
    try:
        charge = float(effective_total_charging_energy(data))
        capacity = float(data.get("battery_total_energy"))
    except (TypeError, ValueError):
        return None
    discharge = effective_total_discharging_energy(data)
    if discharge is None or capacity <= 0:
        return None
    return charge, discharge, capacity


def too_new_to_check_curve(coordinator) -> bool:
    """Whether its lifetime counters cannot tell yet if the efficiency curve is right."""
    lifetime = _lifetime_ac_kwh(coordinator)
    return lifetime is not None and lifetime[0] / lifetime[2] < CURVE_CHECK_MIN_CYCLES


def measured_battery_efficiency(coordinator, *, for_curve: bool = False) -> float | None:
    """Return one battery's measured round trip (0-1), or None if not trustworthy.

    ``for_curve`` takes it from 10 cycles instead of 50. What the battery holds
    then weighs up to a tenth, so it counts too, as if the first charge had
    started half full.
    """
    sensor = getattr(coordinator, "efficiency_sensor", None)
    capabilities = getattr(coordinator, "capabilities", None)
    # shortcut: the AC-port measure (Anker 10208, #706) is not checked on hardware
    # yet, so it stays out of the arbitrage; let it in once an owner confirms it.
    if getattr(capabilities, "ac_port_metered", False):
        return None
    # Same test as the sensor's integrate mode: a DC-coupled unit's lifetime AC
    # counters are not a round trip, so it only measures through its sensor.
    dual_plane = bool(
        (
            getattr(capabilities, "has_mppt_pv", False)
            or getattr(capabilities, "has_solar_telemetry", False)
        )
        and getattr(capabilities, "independent_power_planes", True)
    )
    if dual_plane:
        if sensor is None:
            return None
        # vA/vD: both integrated legs must exist; one leg is only an estimate.
        charge_eff, discharge_eff = sensor._leg_efficiencies()
        if charge_eff is None or discharge_eff is None:
            return None
        value = charge_eff * discharge_eff
    else:
        lifetime = _lifetime_ac_kwh(coordinator)
        if lifetime is None:
            return None
        charge, discharge, capacity = lifetime
        min_cycles = CURVE_CHECK_MIN_CYCLES if for_curve else MEASURED_EFFICIENCY_MIN_CYCLES
        if charge / capacity < min_cycles:
            return None
        if for_curve:
            soc = coordinator.data.get("battery_soc")
            if soc is None:
                return None
            discharge += capacity * (soc - 50.0) / 100.0
        value = discharge / charge
    if MEASURED_EFFICIENCY_MIN <= value <= MEASURED_EFFICIENCY_MAX:
        return value
    return None


def effective_round_trip_efficiency(controller) -> tuple[float, str]:
    """Return (efficiency, source): configured, measured fleet average, or default.

    A stored value is used as given, 0.85 included. Without one the batteries'
    measured efficiency is used, and the default only while no battery has
    enough history.
    """
    configured = getattr(controller, "round_trip_efficiency", None)
    if configured is not None:
        return configured, "configured"
    weighted = total = 0.0
    for coordinator in getattr(controller, "coordinators", None) or []:
        # An observed battery is left out. This number decides which price
        # spread is worth buying, and the energy bought is round-tripped
        # through the batteries the controller can actually command -- a
        # battery it never charges or discharges must not move the gate those
        # batteries are judged by, however honest its own counters are.
        if not can_take_setpoint(coordinator):
            continue
        value = measured_battery_efficiency(coordinator)
        if value is None:
            continue
        capacity = float((getattr(coordinator, "data", None) or {}).get("battery_total_energy") or 0)
        weighted += value * capacity
        total += capacity
    if total > 0:
        return weighted / total, "measured"
    return DEFAULT_ROUND_TRIP_EFFICIENCY, "default"
