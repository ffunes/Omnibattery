"""Learned sustained charge power per battery (#1021).

The planner books grid-charge slots at each battery's configured charge power.
A battery that holds less over a whole run, derated by the Temperature Charge
Limit or by its own BMS in the cold (#978), then ends the plan short: the night
of 8 Dec 2026 booked 19 quarters for 14.17 kWh, the Zendure held 1.8 of its
2.4 kW and the fleet ended 2.9 kWh short.

This learner records the power a battery delivers while it is asked for its
full power during a grid charge, and gives the planner the median of the last
runs. Only time at the full command counts: a battery the executor paces to its
quarter's target (0 W once met) or caps for another reason (grid import cap,
phase limit) would otherwise learn the pacing, book more quarters, be paced
more and spiral down. The top band below the charge ceiling, where the BMS
tapers, and the seconds a command needs to ramp are left out too.

Until ``CHARGE_POWER_LEARN_MIN_RUNS`` runs are recorded the planner keeps the
configured power. The learned value never exceeds the configured power and
never falls below ``CHARGE_POWER_LEARN_FLOOR_RATIO`` of it. A changed charge
power setting starts the learning over; a device ceiling that moves with
telemetry only clamps it.

The delivered power is the AC port's where the driver measures it, else the
cells'. The cells see the charge after the inverter's losses, so such a battery
learns a few percent below its AC power and books slightly more slots, the safe
side.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
import statistics
from typing import Any

from homeassistant.helpers.storage import Store

from ..const import (
    CHARGE_POWER_LEARN_FLOOR_RATIO,
    CHARGE_POWER_LEARN_FULL_TOLERANCE_RATIO,
    CHARGE_POWER_LEARN_FULL_TOLERANCE_W,
    CHARGE_POWER_LEARN_MAX_SAMPLE_GAP_S,
    CHARGE_POWER_LEARN_MIN_RUN_S,
    CHARGE_POWER_LEARN_MIN_RUNS,
    CHARGE_POWER_LEARN_RUN_GAP_S,
    CHARGE_POWER_LEARN_RUNS_KEPT,
    CHARGE_POWER_LEARN_SETTLE_S,
    CHARGE_POWER_LEARN_STORAGE_KEY,
    CHARGE_POWER_LEARN_STORAGE_VERSION,
    CHARGE_POWER_LEARN_TOP_BAND_PCT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChargeSample:
    """One control cycle's view of a battery during a grid charge."""

    commanded_w: float
    """The charge set-point the battery was last given (0 when not charging)."""
    limit_w: float
    """The most the controller may command it now (temperature limit, software
    taper and driver limit applied; not a time slot's power override)."""
    delivered_w: float | None
    """Charge power it delivers, unsigned; None without a reading."""
    soc: float | None
    ceiling_soc: float | None
    in_taper_zone: bool = False
    """Its top cell is in the top-of-charge taper zone."""


def is_full_command(commanded_w: float, limit_w: float) -> bool:
    """Whether ``commanded_w`` asks for the battery's full power ``limit_w``."""
    if commanded_w <= 0.0 or limit_w <= 0.0:
        return False
    return commanded_w >= limit_w - _tolerance(limit_w)


def _tolerance(power_w: float) -> float:
    return max(
        CHARGE_POWER_LEARN_FULL_TOLERANCE_W,
        CHARGE_POWER_LEARN_FULL_TOLERANCE_RATIO * power_w,
    )


def in_top_band(soc: float | None, ceiling_soc: float | None) -> bool:
    """Whether ``soc`` is in the band below the ceiling where the BMS tapers."""
    if soc is None:
        return True
    ceiling = 100.0 if ceiling_soc is None else float(ceiling_soc)
    return float(soc) >= min(ceiling, 100.0) - CHARGE_POWER_LEARN_TOP_BAND_PCT


@dataclass
class _Run:
    qualifying_s: float = 0.0
    energy_ws: float = 0.0
    last_sample_at: datetime | None = None
    ceiling_w: float | None = None


@dataclass
class _BatteryState:
    run: _Run | None = None
    last_active_at: datetime | None = None
    command_w: float = 0.0
    command_since: datetime | None = None
    runs: list[dict[str, Any]] = field(default_factory=list)
    setting_w: float | None = None


class ChargePowerLearner:
    """Per-battery sustained charge power, learned during grid charges."""

    def __init__(self, hass: Any, entry_id: str) -> None:
        self._store: Store | None = (
            Store(
                hass,
                CHARGE_POWER_LEARN_STORAGE_VERSION,
                f"{DOMAIN}.{entry_id}.{CHARGE_POWER_LEARN_STORAGE_KEY}",
            )
            if hass is not None
            else None
        )
        self._states: dict[str, _BatteryState] = {}

    async def async_setup(self) -> None:
        """Load the recorded runs."""
        if self._store is None:
            return
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return
        for key, entry in stored.items():
            if not isinstance(entry, dict):
                continue
            stored_runs = entry.get("runs")
            runs = [
                run
                for run in (stored_runs if isinstance(stored_runs, list) else [])
                if isinstance(run, dict) and _positive(run.get("w"))
            ][-CHARGE_POWER_LEARN_RUNS_KEPT:]
            setting = entry.get("setting_w")
            self._states[key] = _BatteryState(
                runs=runs,
                setting_w=float(setting) if _positive(setting) else None,
            )

    def _data(self) -> dict[str, Any]:
        return {
            key: {"setting_w": state.setting_w, "runs": list(state.runs)}
            for key, state in self._states.items()
            if state.runs or state.setting_w is not None
        }

    def _schedule_save(self) -> None:
        if self._store is not None:
            self._store.async_delay_save(self._data, 1.0)

    def _state(self, key: str) -> _BatteryState:
        return self._states.setdefault(key, _BatteryState())

    def observe(
        self,
        key: str,
        now: datetime,
        *,
        slot_active: bool,
        setting_w: float,
        sample: ChargeSample | None,
        ceiling_w: float | None = None,
    ) -> float | None:
        """Feed one control cycle; return a run's power when this closes one.

        ``setting_w`` is the battery's charge power setting; a change starts
        the learning over. ``ceiling_w`` is its present ceiling, which a device
        limit set elsewhere can lower: a run is kept with the lowest it saw,
        and is not used once the ceiling is higher again. ``sample`` is None
        for a battery that is not part of the automatic fleet this cycle
        (manual, observed, without data).
        """
        state = self._state(key)
        if _positive(setting_w) and state.setting_w != float(setting_w):
            if state.setting_w is not None and state.runs:
                _LOGGER.info(
                    "Learned charge power of %s starts over: charge power "
                    "setting changed from %.0f W to %.0f W",
                    key, state.setting_w, float(setting_w),
                )
                self._states[key] = state = _BatteryState()
            state.setting_w = float(setting_w)
            self._schedule_save()

        # A new command needs time to ramp; the few watts the temperature limit
        # moves it by do not. Measured from the command the settle started at,
        # so a command ramped up in small steps restarts it too.
        commanded = max(0.0, float(sample.commanded_w)) if sample is not None else 0.0
        if state.command_since is None or abs(commanded - state.command_w) > _tolerance(
            max(commanded, state.command_w)
        ):
            state.command_since = now
            state.command_w = commanded

        if slot_active:
            state.last_active_at = now
            if state.run is None:
                state.run = _Run()
        run = state.run
        if run is None:
            return None

        if slot_active and sample is not None and self._qualifies(state, sample, now):
            delivered = float(sample.delivered_w)  # type: ignore[arg-type]
            previous = run.last_sample_at
            if previous is not None:
                elapsed = (now - previous).total_seconds()
                if 0.0 < elapsed <= CHARGE_POWER_LEARN_MAX_SAMPLE_GAP_S:
                    run.qualifying_s += elapsed
                    run.energy_ws += elapsed * delivered
            run.last_sample_at = now
            if _positive(ceiling_w):
                run.ceiling_w = (
                    float(ceiling_w)
                    if run.ceiling_w is None
                    else min(run.ceiling_w, float(ceiling_w))
                )
        else:
            run.last_sample_at = None

        if (
            not slot_active
            and state.last_active_at is not None
            and (now - state.last_active_at).total_seconds() >= CHARGE_POWER_LEARN_RUN_GAP_S
        ):
            return self._close_run(key, state, now)
        return None

    @staticmethod
    def _qualifies(state: _BatteryState, sample: ChargeSample, now: datetime) -> bool:
        if sample.delivered_w is None:
            return False
        if not is_full_command(sample.commanded_w, sample.limit_w):
            return False
        if sample.in_taper_zone or in_top_band(sample.soc, sample.ceiling_soc):
            return False
        since = state.command_since
        return since is not None and (now - since).total_seconds() >= CHARGE_POWER_LEARN_SETTLE_S

    def _close_run(self, key: str, state: _BatteryState, now: datetime) -> float | None:
        run = state.run
        state.run = None
        state.last_active_at = None
        if run is None or run.qualifying_s < CHARGE_POWER_LEARN_MIN_RUN_S:
            return None
        power_w = run.energy_ws / run.qualifying_s
        record: dict[str, Any] = {
            "w": round(power_w),
            "minutes": round(run.qualifying_s / 60.0),
            "at": now.isoformat(),
        }
        if run.ceiling_w is not None:
            record["ceiling_w"] = round(run.ceiling_w)
        state.runs.append(record)
        del state.runs[:-CHARGE_POWER_LEARN_RUNS_KEPT]
        self._schedule_save()
        _LOGGER.info(
            "Charge power of %s over a %.0f min grid charge at full command: "
            "%.0f W (%d runs recorded)",
            key, run.qualifying_s / 60.0, power_w, len(state.runs),
        )
        return power_w

    def learned_w(self, key: str, configured_w: float) -> float | None:
        """The power to plan ``key`` with, or None while too few runs exist.

        ``configured_w`` is the battery's present ceiling, the clamp's top. A
        run learned under a clearly lower ceiling says nothing about it.
        """
        state = self._states.get(key)
        if state is None or not _positive(configured_w):
            return None
        configured = float(configured_w)
        powers = [
            float(run["w"])
            for run in state.runs[-CHARGE_POWER_LEARN_RUNS_KEPT:]
            if not _positive(run.get("ceiling_w"))
            or float(run["ceiling_w"]) >= configured - _tolerance(configured)
        ]
        if len(powers) < CHARGE_POWER_LEARN_MIN_RUNS:
            return None
        return min(
            configured,
            max(CHARGE_POWER_LEARN_FLOOR_RATIO * configured, statistics.median(powers)),
        )

    def summary(self, coordinators: Any) -> dict[str, dict[str, Any]]:
        """Per battery name: the power planned with, the learned power and runs."""
        result: dict[str, dict[str, Any]] = {}
        for coordinator in coordinators or ():
            try:
                key = coordinator.device_key
                planned = planning_power_w(self, coordinator)
                configured = float(
                    getattr(coordinator, "effective_max_charge_power", None)
                    or coordinator.max_charge_power
                )
            except (AttributeError, TypeError, ValueError):
                continue
            learned = self.learned_w(key, configured)
            result[getattr(coordinator, "name", key)] = {
                "planning_w": round(planned),
                "learned_w": round(learned) if learned is not None else None,
                "runs": self.runs(key),
            }
        return result

    def runs(self, key: str) -> list[dict[str, Any]]:
        """The recorded runs of ``key``, oldest first."""
        state = self._states.get(key)
        return list(state.runs) if state is not None else []


def planning_power_w(learner: Any, coordinator: Any) -> float:
    """The charge power to book future slots of ``coordinator`` with.

    Its configured power (``effective_max_charge_power``), or the learned power
    when ``learner`` has one and it is lower.
    """
    configured = getattr(coordinator, "effective_max_charge_power", None)
    if configured is None:
        configured = coordinator.max_charge_power
    configured = float(configured)
    if not isinstance(learner, ChargePowerLearner):
        return configured
    try:
        learned = learner.learned_w(coordinator.device_key, configured)
    except (AttributeError, TypeError, ValueError):
        return configured
    if learned is None:
        return configured
    return min(configured, float(round(learned)))


def _positive(value: Any) -> bool:
    try:
        return float(value) > 0.0
    except (TypeError, ValueError):
        return False
