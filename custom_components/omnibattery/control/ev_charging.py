"""EV charging coordinated with the batteries (docs/plans/ocpp-ev-charging).

``EVChargingManager`` is the only writer of charger setpoints. Each control
cycle ``prepare_cycle()`` (no I/O, called before the blockers and every PD
early return) decides the current per charger and publishes a
``ManagedLoadPolicy`` that ``ExternalLoads`` folds into the PD input. Orders go
out in their own task, never under ``controller._control_lock``.

The decision itself is ``decide()``: a pure function of ``CycleInputs``.
"""
from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from ..chargers.base import (
    CHARGING_POWER_W,
    ChargerCapabilities,
    ChargerDriver,
    ChargerTelemetry,
    STATUS_FAULT,
    STATUS_IDLE,
)
from ..no_battery import has_batteries
from ..notifications import EV_PLAN, category_enabled, language, notify
from ..notifications.plan import format_ev_plan_notification

_LOGGER = logging.getLogger(__name__)

CONF_CHARGERS = "chargers"

MODE_OFF = "off"
MODE_FAST = "fast"
MODE_SOLAR = "solar"
MODE_SOLAR_MIN = "solar_min"
MODE_CHEAP = "cheap"
MODE_SCHEDULED = "scheduled"
MODES = (MODE_OFF, MODE_FAST, MODE_SOLAR, MODE_SOLAR_MIN, MODE_CHEAP, MODE_SCHEDULED)

PRIORITY_CAR = "car_first"
PRIORITY_BATTERY = "battery_first"
PRIORITY_BATTERY_UNTIL = "battery_until"
PRIORITIES = (PRIORITY_CAR, PRIORITY_BATTERY, PRIORITY_BATTERY_UNTIL)

# Every reason decide() can report (the control-status enum sensor's options).
REASONS = (
    "starting", "offline", "fault", "no_vehicle", "off", "target_reached", "no_target", "limit", "import_limit",
    "grid_stale", "phase_limit", "fast", "negative_price", "planned",
    "waiting_cheap_slot", "solar", "solar_min", "telemetry_incomplete",
    "solar_deficit_hold", "waiting_surplus", "surplus_confirming", "guarantee_departure",
    "settling", "resume_hold", "kept_on",
)

# Starting constants (plan §3); tune with hardware evidence, not user options.
MIN_COMMAND_INTERVAL = timedelta(seconds=5)
MAX_STEP_UP_A = 2.0
SOLAR_START_HOLD = timedelta(seconds=60)
SOLAR_STOP_HOLD = timedelta(seconds=120)
# A car we paused mid-charge waits this long before the next resume, in
# every mode: some cars fault on fast start-stop (#1077). Pauses never wait.
RESUME_HOLD = timedelta(seconds=60)
# Export bias so latency and meter error do not import for the car.
SOLAR_MARGIN_W = 100.0
# Battery telemetry lags its AC output by ~3-6 s (measured on v3 and Zendure):
# a raise has settled only after the car's latency plus that lag.
BATTERY_TELEMETRY_LAG_S = 6.0
SOC_HYSTERESIS_PCT = 2.0  # same floor as battery charge hysteresis (#561)
COMMAND_TIMEOUT_S = 10.0
MAX_BACKOFF = timedelta(minutes=5)
REPLAN_EVERY = timedelta(hours=1)
UNPLUG_GRACE = timedelta(seconds=60)
RENEW_EVERY = timedelta(minutes=10)  # under the 15-minute OCPP profile validity  # also catches tomorrow's prices
REPAIR_AFTER_FAILURES = 5
DEFAULT_DEPARTURE_HOUR = 8  # Cheapest hours with no departure set
MAX_VEHICLES = 3
# How long before the departure a charger is kept on past a target under 100 %.
KEEP_ON_BEFORE_DEPARTURE = timedelta(minutes=60)
# Re-plan only after a material SOC change has remained stable.
SOC_REPLAN_DELTA_PCT = 3.0
SOC_REPLAN_HOLD = timedelta(seconds=30)


def vehicles_of(cfg: dict) -> list[dict]:
    """The charger's cars: name, soc_sensor, capacity_kwh, connected_sensor, target_soc.

    A record from before the Cars screen kept one car's SOC sensor, capacity
    and target on the charger itself: that is car 1 until the screen is saved.
    """
    if "vehicles" in cfg:
        return list(cfg["vehicles"] or [])
    if not (cfg.get("soc_sensor") or cfg.get("vehicle_capacity_kwh")):
        return []
    car = {"soc_sensor": cfg.get("soc_sensor"), "capacity_kwh": cfg.get("vehicle_capacity_kwh")}
    if "target_soc" in cfg:
        car["target_soc"] = cfg["target_soc"]
    return [car]


def vehicle_target_kind(index: int) -> str:
    """Entity kind of a car's SOC target: by position, car 1 keeps the old id."""
    return "target_soc" if index == 0 else f"target_soc_{index + 1}"


def _utc(moment: datetime) -> datetime:
    """The pricing engine's clock (slots, plan rows, sales) is naive local
    time (``local_now``); the car's is aware UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(moment)


@dataclass(frozen=True)
class ManagedLoadPolicy:
    key: str
    measured_power_w: float
    exclude_from_battery_w: float     # what the PD must ignore
    block_battery_charge: bool        # car-first ramp/settle
    block_battery_discharge: bool     # car and house cannot be told apart
    settle_until: datetime | None
    reason: str
    # A charger outside the grid meter: its power, which the PD gets added to
    # the reading (measured_power_w is then 0: the home sensor never had it).
    unseen_w: float = 0.0


@dataclass(frozen=True)
class CycleInputs:
    now: datetime
    telemetry: ChargerTelemetry
    caps: ChargerCapabilities
    mode: str                         # resolved: never MODE_SCHEDULED
    priority: str                     # resolved: car_first | battery_first
    limit_a: float | None = None      # slot / user ceiling
    grid_w: float | None = None       # import +, None = stale/missing
    battery_w: float | None = None    # Σ battery discharge + (DC PV removed), None = unreadable
    battery_absorb_w: float = 0.0     # what the batteries could take now
    site_cap_w: float | None = None   # None = no import limit; 0 = quarter spent
    phase_headroom_a: float | None = None
    planned_w: float = 0.0            # grid power the planner booked for now
    max_surplus: bool = False         # negative import price: take all you can
    safe_current_a: float | None = None  # D11, used when the meter is stale
    battery_ac_w: float | None = None    # batteries at the AC bus, discharge +
    target_reached: bool = False         # the energy / SOC target is met: every mode stops
    keep_on: bool = False                # ... unless the charger stays on past it (D#1071)
    battery_shaving: bool = False        # their discharge is peak shaving, not self-consumption
    vehicle_phases: int | None = None     # vehicle capability; None preserves charger default


@dataclass
class ChargerState:
    """Per-charger memory between cycles."""
    surplus_since: datetime | None = None
    deficit_since: datetime | None = None
    sent_a: float | None = None        # last accepted order (0 = paused)
    sent_at: datetime | None = None
    paused: bool = False               # the last accepted order was a pause
    paused_at: datetime | None = None  # when our pause stopped a running order
    resumed_at: datetime | None = None  # our last start order
    auth_released: bool = False        # this session's stop was lifted so it can be authorised
    reached: tuple[int | None, float] | None = None  # the _target() met in this session
    settle_until: datetime | None = None
    in_flight: bool = False
    failures: int = 0
    retry_at: datetime | None = None
    battery_until_on: bool = False     # battery_until hysteresis latch
    supply_on: bool = False            # battery->car hysteresis latch
    target_a: float = 0.0
    reason: str = "starting"
    budget_w: float | None = None
    mode: str | None = None
    priority: str | None = None
    slot_id: str | None = None
    planned_at: datetime | None = None
    planned_soc_pct: float | None = None
    soc_change_since: datetime | None = None
    unplugged_since: datetime | None = None
    offline_since: datetime | None = None
    controlled: bool | None = None     # None until the first cycle
    counts: dict[str, int] = field(default_factory=dict)


def available_surplus_w(inp: CycleInputs) -> float | None:
    """PV surplus the car may take, never battery energy (plan §2.3).

    surplus = car + battery charge − grid import. A discharging battery
    subtracts, so it can never show up as surplus (EV-6).
    """
    if inp.grid_w is None or inp.battery_w is None:
        return None
    surplus = inp.telemetry.drawing_w - inp.battery_w - inp.grid_w - SOLAR_MARGIN_W
    if inp.priority == PRIORITY_BATTERY:
        surplus -= inp.battery_absorb_w
    return surplus


def _floor_step(amps: float, step: float) -> float:
    return math.floor(amps / step + 1e-9) * step if step > 0 else amps


def effective_phases(charger_phases: int, vehicle_phases: int | None) -> int:
    """Phases available to this vehicle: neither side can provide more than it supports."""
    charger = max(1, int(charger_phases))
    vehicle = charger if vehicle_phases is None else max(1, int(vehicle_phases))
    return min(charger, vehicle)


def decide(inp: CycleInputs, state: ChargerState) -> tuple[float, str]:
    """Target current for this cycle (0 = pause) and why. Layers only reduce."""
    caps, tel, now = inp.caps, inp.telemetry, inp.now
    phases = effective_phases(caps.phases, inp.vehicle_phases)
    if not tel.online:
        return 0.0, "offline"
    if tel.status == STATUS_FAULT:
        return 0.0, "fault"
    if not tel.plugged:
        state.surplus_since = state.deficit_since = None
        return 0.0, "no_vehicle"
    if inp.mode == MODE_OFF:
        return 0.0, "off"
    if inp.target_reached:
        state.surplus_since = state.deficit_since = None
        if not inp.keep_on:
            return 0.0, "target_reached"

    measured_a = caps.w_to_amps(tel.drawing_w, phases)
    # Grid watts to amps at the car's measured voltage: live, 27 A drew
    # 5,994 W (222 V), not the 6,210 W of the nominal 230 V.
    # For one phase, derive the voltage from the car's current. On three
    # phases current_a is the busiest phase, so keep the nominal voltage.
    volts = caps.nominal_voltage_v
    if phases == 1 and tel.current_a and tel.drawing_w > CHARGING_POWER_W:
        measured_v = tel.drawing_w / tel.current_a
        if 200.0 <= measured_v <= 250.0:  # a glitch or a mismatched sample
            volts = measured_v

    def grid_amps(watts: float) -> float:
        return watts / (volts * phases)

    ceiling = caps.max_current_a
    reason = ""
    if not tel.power_known:
        # §9 missing power: never raise on a car we cannot see.
        ceiling, reason = (state.sent_a or 0.0), "telemetry_incomplete"
    if inp.limit_a is not None and inp.limit_a < ceiling:
        ceiling, reason = inp.limit_a, "limit"
    # Site import limit: the car is the first actuator to give way.
    if inp.site_cap_w is not None:
        if inp.grid_w is None:
            # Meter past its stale tolerance: never raise, and drop to the
            # safe current (§9).
            safe = caps.min_current_a if inp.safe_current_a is None else inp.safe_current_a
            ceiling, reason = min(ceiling, measured_a, safe), "grid_stale"
        else:
            # What the grid carries besides the car. A battery covering the
            # house leaves the car that room; one shaving the peak does not
            # (the car gives way first, or it would drain the reserve into
            # the car), nor does its grid charge (§6.2). Never below 0: a
            # battery past the house is not room for the car either.
            base_w = inp.grid_w - tel.drawing_w
            if inp.battery_ac_w is not None:
                base_w += inp.battery_ac_w if inp.battery_shaving else min(0.0, inp.battery_ac_w)
            room = grid_amps(inp.site_cap_w - max(0.0, base_w))
            if room < ceiling:
                ceiling, reason = room, "import_limit"
    if inp.phase_headroom_a is not None and inp.phase_headroom_a < ceiling:
        ceiling, reason = inp.phase_headroom_a, "phase_limit"

    surplus_w = available_surplus_w(inp)
    surplus_a = None if surplus_w is None else caps.w_to_amps(surplus_w, phases)
    # The plan books amps at the nominal voltage: read back at the measured
    # one, its minimum fell under min_current_a above the nominal (#1077).
    planned_a = caps.w_to_amps(inp.planned_w, phases)
    if inp.target_reached:  # kept on: whatever the mode, all the limits allow
        want, why = ceiling, "kept_on"
    elif inp.mode == MODE_FAST or (inp.max_surplus and inp.mode != MODE_OFF):
        want, why = ceiling, "fast" if inp.mode == MODE_FAST else "negative_price"
    elif inp.mode == MODE_CHEAP:
        want = planned_a
        why = "planned" if want > 0 else "waiting_cheap_slot"
    elif inp.mode in (MODE_SOLAR, MODE_SOLAR_MIN) and surplus_a is None:
        want, why = 0.0, "telemetry_incomplete"
        if inp.mode == MODE_SOLAR_MIN:
            want, why = caps.min_current_a, "solar_min"
    elif inp.mode in (MODE_SOLAR, MODE_SOLAR_MIN):
        want, why = surplus_a, "solar"
        if inp.mode == MODE_SOLAR_MIN:
            want, why = max(want, caps.min_current_a), "solar_min"
        elif want < caps.min_current_a:
            # Hold the minimum through short dips; start only on lasting surplus.
            state.surplus_since = None
            charging = (state.sent_a or 0) >= caps.min_current_a
            if charging:
                state.deficit_since = state.deficit_since or now
                if now - state.deficit_since < SOLAR_STOP_HOLD:
                    want, why = caps.min_current_a, "solar_deficit_hold"
                else:
                    want, why = 0.0, "waiting_surplus"
            else:
                want, why = 0.0, "waiting_surplus"
        else:
            state.deficit_since = None
            if (state.sent_a or 0) < caps.min_current_a:
                state.surplus_since = state.surplus_since or now
                if now - state.surplus_since < SOLAR_START_HOLD:
                    want, why = 0.0, "surplus_confirming"
        if inp.planned_w > 0 and planned_a > want:
            want, why = planned_a, "guarantee_departure"
    else:
        want, why = 0.0, "off"

    if want >= ceiling:
        want, why = ceiling, reason or why
    elif (
        inp.mode in (MODE_SOLAR, MODE_SOLAR_MIN)
        and state.sent_a
        and want < state.sent_a
        and surplus_w is not None
        and (
            surplus_w + SOLAR_MARGIN_W >= caps.amps_to_w(state.sent_a, phases)
            or (state.settle_until is not None and now < state.settle_until)
        )
    ):
        # Solar-only reductions, hysteresis in watts: keep the current while
        # the sun (without the margin) still covers what the car draws, and
        # while the last raise settles. Raising needs the next step plus the
        # margin. Meter noise and the battery's telemetry lag otherwise
        # saw-tooth the car; a band in amps let a 3-phase car import ~600 W.
        # Limits above (import, phase, slot) and the stop hold cut at once.
        want = state.sent_a
    want = _floor_step(min(want, caps.max_current_a), caps.current_step_a)
    if want < caps.min_current_a:
        return 0.0, why
    if state.sent_a == 0 and state.paused_at is not None and now - state.paused_at < RESUME_HOLD:
        return 0.0, "resume_hold"
    if inp.target_reached:
        why = "kept_on"  # why it is on matters more than which limit cuts it
    # Ramp: up at most MAX_STEP_UP_A per order, and not again until the last
    # raise has settled (the battery telemetry lags; raising on it hunts).
    # Down at once.
    base = state.sent_a if state.sent_a and state.sent_a >= caps.min_current_a else caps.min_current_a
    if state.sent_a and want > state.sent_a and state.settle_until and now < state.settle_until:
        return state.sent_a, "settling"
    if want > base + MAX_STEP_UP_A:
        want = base + MAX_STEP_UP_A
    return want, why


def managed_policy(
    key: str,
    inp: CycleInputs,
    state: ChargerState,
    *,
    battery_supply: bool,
    controlled: bool,
) -> ManagedLoadPolicy:
    """What the battery PD must do about this car (plan §7.1).

    Only the part of the car that solar does not cover is excluded, so the
    battery neither feeds the car (EV-2) nor charges with the solar the car is
    taking: exclude = car − max(0, surplus before car and battery).
    """
    car_w = inp.telemetry.drawing_w
    if battery_supply:
        return ManagedLoadPolicy(key, car_w, 0.0, False, False, None, "battery_supply")
    surplus_w = None
    if inp.grid_w is not None and inp.battery_w is not None:
        surplus_w = car_w - inp.battery_w - inp.grid_w
        if inp.priority == PRIORITY_BATTERY:
            surplus_w -= inp.battery_absorb_w
    exclude = car_w if surplus_w is None else max(0.0, car_w - max(0.0, surplus_w))
    # Without battery telemetry, or with a plugged car of unknown power, house
    # and car cannot be separated: the battery must not discharge (EV-2).
    unknown_car = inp.telemetry.plugged and not inp.telemetry.power_known
    block_discharge = (surplus_w is None and car_w > 0) or unknown_car
    settling = state.settle_until is not None and inp.now < state.settle_until
    block_charge = (
        controlled
        and inp.priority == PRIORITY_CAR
        and inp.mode in (MODE_SOLAR, MODE_SOLAR_MIN)
        and settling
    )
    reason = "settling" if block_charge else ("unseparable" if block_discharge else "excluded")
    return ManagedLoadPolicy(
        key, car_w, exclude, block_charge, block_discharge, state.settle_until, reason
    )


def resolve_priority(
    priority: str, soc: float | None, until_pct: float, state: ChargerState
) -> str:
    """battery_until -> battery_first below X %, car_first above (2 % hysteresis)."""
    if priority != PRIORITY_BATTERY_UNTIL:
        return priority
    if soc is not None:
        if soc >= until_pct:
            state.battery_until_on = True
        elif soc < until_pct - SOC_HYSTERESIS_PCT:
            state.battery_until_on = False
    return PRIORITY_CAR if state.battery_until_on else PRIORITY_BATTERY


def battery_supply_allowed(
    enabled: bool, soc: float | None, reserve_pct: float, state: ChargerState, *, hps_active: bool
) -> bool:
    """Battery -> car only above the house reserve, never during high-price sale."""
    if not enabled or soc is None or hps_active:
        state.supply_on = False
        return False
    if soc > reserve_pct + SOC_HYSTERESIS_PCT:
        state.supply_on = True
    elif soc <= reserve_pct:
        state.supply_on = False
    return state.supply_on


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def time_in_window(now_local: datetime, days: list[str], start: str, end: str) -> bool:
    """Weekly window that may cross midnight; days name the start day."""
    def _minutes(text: str) -> int:
        parts = [int(p) for p in str(text).split(":")[:2]]  # HH:MM[:SS] (#447)
        return parts[0] * 60 + parts[1]

    s, e = _minutes(start), _minutes(end)
    m = now_local.hour * 60 + now_local.minute
    today = WEEKDAYS[now_local.weekday()]
    yesterday = WEEKDAYS[(now_local.weekday() - 1) % 7]
    if s <= e:
        return today in days and s <= m < e
    return (today in days and m >= s) or (yesterday in days and m < e)


def active_slot(slots: list[dict], now_local: datetime) -> dict | None:
    for slot in slots or []:
        if slot.get("enabled", True) and time_in_window(
            now_local, slot.get("days", list(WEEKDAYS)), slot["start"], slot["end"]
        ):
            return slot
    return None


def slots_overlap(a: dict, b: dict) -> bool:
    """True when two weekly windows share any minute (checked per minute of week)."""
    def minutes(slot: dict) -> set[int]:
        out: set[int] = set()
        base = datetime(2024, 1, 1)  # a Monday
        for m in range(7 * 24 * 60):
            t = base + timedelta(minutes=m)
            if time_in_window(t, slot.get("days", list(WEEKDAYS)), slot["start"], slot["end"]):
                out.add(m)
        return out
    # ponytail: brute force over 10 080 minutes, fine for a handful of slots in a flow.
    return bool(minutes(a) & minutes(b))


class EVChargingManager:
    """Owns every managed charger: decisions, policies and orders."""

    def __init__(self, hass, entry, controller, drivers: dict[str, ChargerDriver]) -> None:
        self.hass = hass
        self.entry = entry
        self.controller = controller
        self.drivers = drivers
        self.states: dict[str, ChargerState] = {key: ChargerState() for key in drivers}
        self.policies: dict[str, ManagedLoadPolicy] = {}
        self.plans: dict[str, Any] = {}
        self._tasks: set[asyncio.Task] = set()
        self._listeners: list = []
        self._telemetry: dict[str, ChargerTelemetry] = {}
        self._vehicle: dict[str, int | None] = {}
        self._manual_vehicle: dict[str, int] = {}
        self._notified: dict[str, tuple] = {}
        self._booked: dict[str, tuple] = {}
        self._energy_at: dict[str, datetime] = {}
        # Our own count of the session. No key until the charger has once said
        # "no car": an unknown text reads as a car, so one that never says it
        # would never end a session, and a reached target would stop every
        # later charge.
        self._session_kwh: dict[str, float | None] = {}

    # -- configuration -------------------------------------------------
    def config(self, key: str) -> dict:
        for charger in self.entry.data.get(CONF_CHARGERS, []):
            if charger.get("charger_key") == key:
                return charger
        return {}

    def add_listener(self, callback):
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback)

    def telemetry(self, key: str) -> ChargerTelemetry | None:
        return self._telemetry.get(key)

    def on_config_changed(self, key: str) -> None:
        """A knob changed: drop dynamic state, re-plan, decide again now."""
        state = self.states.get(key)
        if state is not None:
            state.surplus_since = state.deficit_since = None
            state.retry_at = None
        self.replan(key)
        self._notify()
        schedule = getattr(self.controller, "schedule_control_cycle", None)
        if callable(schedule):
            schedule()

    def next_departure(self, cfg: dict, now: datetime) -> datetime | None:
        """D12: the one-shot override if still ahead, else the weekly calendar."""
        override = cfg.get("next_departure")
        if override:
            moment = dt_util.parse_datetime(override)
            if moment is not None and moment > now:
                return moment
        local = dt_util.as_local(now)
        departures = cfg.get("departures") or {}
        for offset in range(8):
            day = local + timedelta(days=offset)
            text = departures.get(WEEKDAYS[day.weekday()])
            if not text:
                continue
            hour, minute = (int(p) for p in str(text).split(":")[:2])
            moment = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if moment > local:
                return moment
        return None

    def vehicle_index(self, cfg: dict, key: str) -> int | None:
        """Which car is on the charger: the one whose "connected" sensor says
        so while the charger has a car plugged in. None when no car says so,
        or more than one: no car's SOC is trusted then (the wrong one could
        stop the charge early), and the kWh target is what is left."""
        cars = vehicles_of(cfg)
        if len(cars) == 1 and not cars[0].get("connected_sensor"):
            return 0  # from before the Cars screen: assumed, as it always was
        tel = self._telemetry.get(key)
        if tel is None or not tel.plugged:
            return None
        manual = self._manual_vehicle.get(key)
        if manual is not None and manual < len(cars):
            return manual  # picked by hand for this session: detection got it wrong
        from ..infra.external_loads import _PRESENT_STATES

        def connected(car: dict) -> bool:
            state = self.hass.states.get(car.get("connected_sensor") or "")
            return state is not None and str(state.state).strip().lower() in _PRESENT_STATES

        found = [i for i, car in enumerate(cars) if connected(car)]
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _vehicle_phases(cfg: dict, index: int | None, caps: ChargerCapabilities) -> int:
        """Configured phases for the identified car; old records inherit the charger."""
        cars = vehicles_of(cfg)
        if index is None or index >= len(cars):
            return caps.phases
        try:
            phases = int(cars[index].get("vehicle_phases", caps.phases))
        except (TypeError, ValueError):
            return caps.phases
        return phases if phases in (1, 3) else caps.phases

    def select_vehicle(self, key: str, index: int) -> None:
        """The user says which car is on the charger. Holds until it is
        unplugged; with nothing plugged in there is no session to hold it."""
        tel = self._telemetry.get(key)
        if tel is None or not tel.plugged:
            return
        self._manual_vehicle[key] = index
        self.on_config_changed(key)
        self._notify()

    def _remember_vehicle(self, key: str, index: int) -> None:
        """Kept in the charger's record: the dashboard shows the last car's
        SOC once it is unplugged, also after a restart."""
        chargers = [
            {**c, "last_vehicle": index} if c.get("charger_key") == key else c
            for c in self.entry.data.get(CONF_CHARGERS, [])
        ]
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_CHARGERS: chargers}
        )

    def session_energy_kwh(self, key: str) -> float | None:
        """The car's session so far: the charger's own reading if it has one,
        else our count of the measured power. None = unknown."""
        tel = self._telemetry.get(key)
        reading = None if tel is None else tel.session_energy_kwh
        count = self._session_kwh.get(key)
        caps = self.drivers[key].capabilities()
        if reading is not None or count is None or caps.has_session_energy or not caps.reports_presence:
            return reading
        return round(count, 2)

    def restore_session_energy(self, key: str, kwh: float) -> None:
        """The count from before a restart: the sensor's last value. It may come
        before or after the first cycles."""
        # shortcut: a car swapped for another while HA was off inherits the
        # count, compare the car itself if chargers ever identify it.
        # max, not a sum: renaming the entity adds it, and restores it, again.
        self._session_kwh[key] = max(self._session_kwh.get(key) or 0.0, kwh)
        self.states[key].planned_at = None  # a plan made without it booked too much

    def vehicle_soc(self, cfg: dict, key: str) -> float | None:
        """Return a valid SOC for the identified vehicle, or None if unavailable."""
        index = self.vehicle_index(cfg, key)
        cars = vehicles_of(cfg)
        if index is None or index >= len(cars):
            return None
        entity_id = cars[index].get("soc_sensor")
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        try:
            value = float(state.state)
        except (AttributeError, TypeError, ValueError):
            return None
        return value if math.isfinite(value) and 0.0 <= value <= 100.0 else None

    def _target(self, cfg: dict, key: str) -> tuple[int | None, float]:
        """D3: (car, its % target) only with the car's SOC and capacity; else
        (None, kWh to add)."""
        index = self.vehicle_index(cfg, key)
        car = {} if index is None else vehicles_of(cfg)[index]
        if car.get("capacity_kwh") and self.vehicle_soc(cfg, key) is not None:
            # 80: what the slider shows before anyone moves it.
            return index, float(car.get("target_soc", 80))
        return None, float(cfg.get("target_kwh") or 0)

    def _target_held(self, cfg: dict, key: str) -> bool:
        """A target reached with "keep charger on" stays reached until the car is
        unplugged or the user changes it: heating the cabin takes 100 % to 99 %,
        and a new plan for that 1 % would pause the car."""
        reached = self.states[key].reached
        if reached is None or not cfg.get("keep_on_after_target"):
            return False
        tel = self._telemetry.get(key)
        if tel is not None and tel.plugged and not tel.presence_confirmed:
            return False  # a charger that cannot say the car left would hold it for ever
        # shortcut: a car that left and came back while the charger was offline
        # is still held, compare its SOC with the target if that ever happens.
        index, target = reached
        if index is None:
            return self._target(cfg, key) == reached
        # From the setup: the car's own sensors may give nothing for a while.
        cars = vehicles_of(cfg)
        return (
            self.vehicle_index(cfg, key) in (None, index)
            and index < len(cars)
            and float(cars[index].get("target_soc", 80)) == target
        )

    def _keep_on(self, cfg: dict, key: str, now: datetime) -> bool:
        """Whether the charger stays on with its target reached. At 100 % the car
        itself decides when it is full; past any other target it could go on
        charging at any price, so only just before the departure."""
        reached = self.states[key].reached
        if reached is None or not cfg.get("keep_on_after_target"):
            return False
        index, target = reached
        if index is not None and target >= 100:
            return True
        departure = self.next_departure(cfg, now)
        return departure is not None and departure - now <= KEEP_ON_BEFORE_DEPARTURE

    def energy_needed_kwh(self, cfg: dict, key: str) -> float | None:
        """What is left to the target. None = no target (0 kWh): the car
        charges until it is full."""
        if self._target_held(cfg, key):
            return 0.0
        index, target = self._target(cfg, key)
        if index is not None:
            capacity = float(vehicles_of(cfg)[index]["capacity_kwh"])
            return max(0.0, (target - self.vehicle_soc(cfg, key)) / 100 * capacity)
        if target <= 0:
            return None
        return max(0.0, target - (self.session_energy_kwh(key) or 0.0))

    def replan(self, key: str, now: datetime | None = None) -> None:
        """Rebuild the grid plan for Cheap mode or a guaranteed departure,
        only with a car on the charger."""
        from ..pricing.ev_planner import START_COST, plan_ev_charge

        now = now or dt_util.utcnow()
        cfg = self.config(key)
        driver = self.drivers.get(key)
        mode, _, _ = self._resolve_mode(cfg, now) if cfg else (MODE_OFF, None, None)
        departure = self.next_departure(cfg, now) if cfg else None
        if departure is None and mode == MODE_CHEAP:
            # No departure: without a deadline Cheapest hours would never
            # charge (no plan, 0 A for ever). The next 08:00 stands in.
            departure = dt_util.as_local(now).replace(
                hour=DEFAULT_DEPARTURE_HOUR, minute=0, second=0, microsecond=0)
            if departure <= now:
                departure += timedelta(days=1)
        tel = self._telemetry.get(key)
        # No car on the charger, no plan: nothing booked, shown or notified.
        if driver is None or departure is None or tel is None or not tel.plugged or not (
            mode == MODE_CHEAP or cfg.get("guarantee_departure")
        ):
            self.plans.pop(key, None)
            self._plan_changed(key)
            return
        from ..pricing import PriceSlot

        pricing = getattr(self.controller, "_pricing_mgr", None)
        try:
            slots = pricing.get_future_price_slots(
                horizon_end=dt_util.as_local(departure).replace(tzinfo=None)
            ) if pricing else []
        except Exception:  # noqa: BLE001 - no prices = provisional empty plan
            slots = []
        slots = [PriceSlot(_utc(s.start), _utc(s.end), s.price) for s in slots]
        caps = driver.capabilities()
        vehicle = self.vehicle_index(cfg, key)
        phases = effective_phases(caps.phases, self._vehicle_phases(cfg, vehicle, caps))
        # ponytail: no solar credit before departure (conservative); the hourly
        # re-plan shrinks the booking as the sun charges the car. Upgrade path:
        # the daily-operation timeline's projected surplus.
        self.plans[key] = plan_ev_charge(
            slots,
            # No target: nothing to book (the amount is never guessed).
            energy_kwh=self.energy_needed_kwh(cfg, key) or 0.0,
            max_power_w=caps.amps_to_w(
                min(caps.max_current_a, cfg.get("limit_a") or caps.max_current_a), phases
            ),
            min_power_w=caps.amps_to_w(caps.min_current_a, phases),
            now=now,
            departure=departure,
            # The battery's charge price ceiling, when one is set by hand:
            # one price for what the grid may cost, not one per device.
            max_price=getattr(self.controller, "max_price_threshold", None),
            margin_w=self._import_margin_w(key),
            exclude=self._sale_windows(),
            start_cost=START_COST,
            running=tel.drawing_w > CHARGING_POWER_W,
        )
        self._plan_changed(key)
        self._notify_plan(key, cfg, now)

    def _plan_changed(self, key: str) -> None:
        """D7-a: the battery plan reads the car's booking; re-plan it when the
        booking moves, or both would count on the same import room."""
        plan = self.plans.get(key)
        booking = () if plan is None else tuple((q.start, round(q.power_w)) for q in plan.quarters)
        if booking == self._booked.get(key, ()):
            return
        self._booked[key] = booking
        timeline = getattr(self.controller, "_daily_operation_timeline", None)
        if timeline is not None:
            timeline.ev_plan_changed()
        invalidate = getattr(self.controller, "invalidate_predictive_plan", None)
        if callable(invalidate):
            invalidate("EV charging plan changed")

    def _notify_plan(self, key: str, cfg: dict, now: datetime) -> None:
        """The car's plan as a notification, only when it changes (plan §6.1)."""
        plan = self.plans.get(key)
        if plan is None or not category_enabled(self.hass, EV_PLAN):
            return
        signature = (tuple((q.start, round(q.power_w)) for q in plan.quarters),
                     round(plan.uncovered_kwh, 1))
        if signature == self._notified.get(key):
            return
        self._notified[key] = signature
        pricing = getattr(self.controller, "_pricing_mgr", None)
        title, message, category = format_ev_plan_notification(
            cfg.get("name") or key,
            plan,
            unit=getattr(pricing, "_get_price_unit", lambda: "€/kWh")(),
            now=dt_util.as_local(now),
            lang=language(self.hass),
        )
        notify(self.hass, category, f"omnibattery_ev_plan_{key}", title, message)

    def claimable_solar_kwh(self) -> float | None:
        """Sun the car still expects to take (plan §6.1): only car-first solar
        modes with a vehicle plugged; battery-first claims nothing. None when
        no charger can claim, so callers keep today's behaviour."""
        total = None
        for key in self.drivers:
            cfg, state = self.config(key), self.states.get(key)
            tel = self._telemetry.get(key)
            if not cfg or state is None or tel is None:
                continue
            total = total or 0.0
            if (
                tel.plugged
                and tel.presence_confirmed
                and state.priority == PRIORITY_CAR
                and state.mode in (MODE_SOLAR, MODE_SOLAR_MIN)
            ):
                total += self.energy_needed_kwh(cfg, key) or 0.0
        return total

    def reserve_import(self, intervals: list) -> list:
        """Mark the car's booked grid energy on each interval (D7-a): it
        narrows the battery's import ceiling there and is never house load."""
        from dataclasses import replace as _replace

        quarters = [q for plan in self.plans.values() for q in plan.quarters]
        if not quarters:
            return intervals
        out = []
        for item in intervals:
            start, end = _utc(item.start), _utc(item.end)
            kwh = sum(
                q.power_w / 1000.0
                * max(0.0, (min(q.end, end) - max(q.start, start)).total_seconds()) / 3600
                for q in quarters
            )
            if kwh > 0:
                item = _replace(item, reserved_import_kwh=item.reserved_import_kwh + kwh)
            out.append(item)
        return out

    def _sale_windows(self) -> list[tuple[datetime, datetime]]:
        """High-Price Sale windows (optimizer sales and the module's own plan):
        the car never books grid there (plan §6.2)."""
        ctrl = self.controller
        windows = [(s.start, s.end) for s in (getattr(ctrl, "_dp_plan_sales", None) or ())]
        hps = getattr(ctrl, "_high_price_discharge_mgr", None)
        plan = getattr(hps, "plan", None)
        windows += [(a.start, a.end) for a in getattr(plan, "allocations", ()) or ()]
        return [(_utc(a), _utc(b)) for a, b in windows]

    def _import_margin_w(self, key: str) -> dict[datetime, float] | None:
        """Per-quarter import room for the car: the cap minus the house's net
        import the battery plan projects. Its rows carry ``house_forecast``,
        the house before the car's reservation, so nothing is added back."""
        ctrl = self.controller
        cap = float(getattr(ctrl, "max_contracted_power", 0) or 0)
        rows = getattr(ctrl, "_dp_eval_rows", None)
        if cap <= 0 or not rows:
            return None
        margin = {}
        for start, end, solar_kwh, load_kwh, *_ in rows:
            hours = (end - start).total_seconds() / 3600
            if hours > 0:
                margin[_utc(start)] = max(0.0, cap - max(0.0, (load_kwh - solar_kwh) / hours * 1000))
        return margin

    def plan_attributes(self, key: str) -> dict | None:
        plan = self.plans.get(key)
        return None if plan is None else plan.as_attributes()

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001 - one entity must not stop the cycle
                _LOGGER.exception("Charger entity update failed")

    # -- inputs ----------------------------------------------------------
    def _battery_w(self) -> float | None:
        """Σ battery AC discharge (+) with DC-coupled PV removed (D16)."""
        from ..drivers.base import has_connected_mppt_pv, mppt_power_keys
        from .residual_load import _battery_ac_power_w

        total = 0.0
        coordinators = list(getattr(self.controller, "coordinators", []) or [])
        if not coordinators:
            return self._no_battery_w()
        for coordinator in coordinators:
            ac = _battery_ac_power_w(coordinator)
            if ac is None:
                return None
            if has_connected_mppt_pv(coordinator):
                data = coordinator.data or {}
                ac -= sum(float(data.get(k) or 0.0) for k in mppt_power_keys(coordinator))
            total += ac
        return total

    def _battery_ac_w(self) -> float | None:
        """Σ battery AC power (+ discharge), no DC-PV correction: what the
        grid meter sees of them."""
        from .residual_load import _battery_ac_power_w

        coordinators = list(getattr(self.controller, "coordinators", []) or [])
        values = [_battery_ac_power_w(c) for c in coordinators]
        if not values:
            return self._no_battery_w()
        if any(v is None for v in values):
            return None
        return float(sum(values))

    def _no_battery_w(self) -> float | None:
        """Battery power of an empty fleet: 0 W in a home configured without
        batteries, unknown otherwise (a battery that cannot be read blocks
        Solar, as it must)."""
        return None if has_batteries(self.entry.data) else 0.0

    def _grid_w(self) -> float | None:
        """Raw meter, import +; None when stale (never the PD's adjusted figure:
        that one already has this car's exclusion taken out)."""
        ctrl = self.controller
        state = self.hass.states.get(getattr(ctrl, "consumption_sensor", None) or "")
        value = ctrl._apply_meter_transform(state)
        if value is None:
            return None
        reported = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
        if reported is not None and not ctrl._sensor_is_within_stale_tolerance(reported):
            return None
        return value

    def _battery_absorb_w(self) -> float:
        """What the batteries could charge right now (plan §4.2).

        0 under any global charge block (a delay is a block, not a limit, so
        the car gets the surplus while the battery is held back).
        """
        ctrl = self.controller
        if ctrl.is_charge_blocked():
            return 0.0
        total = 0.0
        for coordinator in ctrl._get_available_batteries(is_charging=True):
            data = coordinator.data or {}
            total += float(
                data.get("effective_max_charge_power")
                or getattr(coordinator, "max_charge_power", 0)
                or 0
            )
        cap = float(getattr(ctrl, "system_max_charge_power", 0) or 0)
        return min(total, cap) if cap > 0 else total

    def _system_soc(self) -> float | None:
        stored = capacity = 0.0
        for coordinator in getattr(self.controller, "coordinators", []) or []:
            data = coordinator.data or {}
            try:
                cap = float(data.get("battery_total_energy"))
                soc = float(data.get("battery_soc"))
            except (TypeError, ValueError):
                continue
            if cap > 0 and math.isfinite(soc):
                capacity += cap
                stored += cap * soc / 100.0
        return stored / capacity * 100.0 if capacity > 0 else None

    def _phase_headroom_a(
        self, cfg: dict, tel: ChargerTelemetry, caps, active_phases: int | None = None
    ) -> float | None:
        limiter = getattr(self.controller, "_phase_power_limiter", None)
        if limiter is None or not limiter.enabled:
            return None
        phases = ("l1", "l2", "l3") if caps.phases == 3 else (cfg.get("phase"),)
        car_a = (
            tel.current_a if tel.current_a is not None
            else caps.w_to_amps(tel.drawing_w, active_phases)
        )
        headroom = None
        for phase in phases:
            if phase not in limiter.phase_values:
                continue
            snap = limiter.phase_snapshot(phase)
            if not snap.get("configured"):
                continue
            if snap.get("reading_a") is None:
                room = min(caps.min_current_a, car_a)  # degraded: never raise
            else:
                # base_a: the phase without its batteries, so the car is
                # cut before a battery covers it.
                base = snap.get("base_a")
                base = snap["reading_a"] if base is None else base
                room = snap["limit_a"] - (base - car_a)
            headroom = room if headroom is None else min(headroom, room)
        return headroom

    def _resolve_mode(self, cfg: dict, now: datetime) -> tuple[str, float | None, str | None]:
        mode = cfg.get("mode", MODE_OFF)
        limit = None
        slot_id = None
        if mode == MODE_SCHEDULED:
            slot = active_slot(cfg.get("time_slots", []), dt_util.as_local(now))
            if slot is None:
                return MODE_OFF, None, None
            mode = slot.get("mode", MODE_OFF)
            limit = slot.get("limit_a")
            slot_id = slot.get("slot_id")
        return mode, limit, slot_id

    def _planned_w(self, key: str, now: datetime) -> float:
        plan = self.plans.get(key)
        if not plan:
            return 0.0
        for quarter in plan.quarters:
            if quarter.start <= now < quarter.end:
                return quarter.power_w
        return 0.0

    # -- the cycle -------------------------------------------------------
    def prepare_cycle(self, now: datetime | None = None) -> None:
        """Decide every charger and publish policies. Fast, no I/O."""
        now = now or dt_util.utcnow()
        grid_w = self._grid_w()
        battery_w = self._battery_w()
        battery_ac_w = self._battery_ac_w()
        soc = self._system_soc()
        hps_mgr = getattr(self.controller, "_high_price_discharge_mgr", None)
        hps = hps_mgr is not None and hps_mgr.get_status().get("state") == "active"
        cap = self._import_cap_w()
        policies: dict[str, ManagedLoadPolicy] = {}
        for key, driver in self.drivers.items():
            cfg = self.config(key)
            state = self.states.setdefault(key, ChargerState())
            if not cfg or not cfg.get("enabled", True):
                continue
            tel = driver.telemetry()
            previous = self._telemetry.get(key)
            self._telemetry[key] = tel
            # The car left: its plan and its session count go. Not on a blip of
            # the status (a Trydan reports "Available" for seconds between
            # transactions): dropping and rebuilding the booking would re-plan
            # the batteries twice.
            gone = state.unplugged_since is not None and now - state.unplugged_since >= UNPLUG_GRACE
            if gone or (tel.status == STATUS_IDLE and key not in self._session_kwh):
                self._session_kwh[key] = 0.0 if tel.power_known else None
            if gone:
                state.reached = None
            self._record_energy(key, tel, now)
            caps = driver.capabilities()
            self._check_phase(key, cfg, caps)
            mode, slot_limit, slot_id = self._resolve_mode(cfg, now)
            # Wired before the grid meter: the import is the reading plus the
            # car, and a charging battery is house load to it (the battery's
            # own import clamp cannot see this car to give way).
            outside = bool(cfg.get("outside_grid_meter"))
            plugged_now = tel.plugged and (previous is None or not previous.plugged)
            if not tel.plugged:
                self._manual_vehicle.pop(key, None)  # a pick by hand lasts one session
            if tel.plugged:
                state.unplugged_since = None
            elif tel.status == STATUS_IDLE:  # offline or in fault is not "no car"
                state.unplugged_since = state.unplugged_since or now
            if plugged_now:
                # A new session runs on the charger's default: re-assert ours.
                state.sent_a = state.sent_at = None
                state.auth_released = False
            wants_plan = mode == MODE_CHEAP or bool(cfg.get("guarantee_departure"))
            stale = state.planned_at is None or now - state.planned_at >= REPLAN_EVERY
            # the car was identified, or it is another one: the amount changed
            vehicle = self.vehicle_index(cfg, key)
            vehicle_phases = self._vehicle_phases(cfg, vehicle, caps)
            phases = effective_phases(caps.phases, vehicle_phases)
            new_car = self._vehicle.get(key, vehicle) != vehicle
            self._vehicle[key] = vehicle
            if vehicle is not None and cfg.get("last_vehicle") != vehicle:
                self._remember_vehicle(key, vehicle)
            current_soc = self.vehicle_soc(cfg, key)
            # The car's cloud may publish SOC after plug-in / HA restart: the
            # first valid value counts as a change. A change rebuilds the plan
            # only once it has held for the full hold.
            soc_moved = (
                tel.plugged and wants_plan and current_soc is not None
                and (
                    state.planned_soc_pct is None
                    or abs(current_soc - state.planned_soc_pct) >= SOC_REPLAN_DELTA_PCT
                )
            )
            state.soc_change_since = (state.soc_change_since or now) if soc_moved else None
            plan_now = (
                plugged_now
                or (tel.plugged and wants_plan and (stale or new_car))
                or (key in self.plans and (gone or not wants_plan))
                or (soc_moved and now - state.soc_change_since >= SOC_REPLAN_HOLD)
            )
            if plan_now:
                state.planned_at = now
                self.replan(key, now)
                state.planned_soc_pct = current_soc
                state.soc_change_since = None
            priority = self._effective_priority(cfg, soc, state)
            need = self.energy_needed_kwh(cfg, key)
            target_reached = need is not None and need <= 0
            if tel.plugged and not self._target_held(cfg, key):
                state.reached = self._target(cfg, key) if target_reached else None
            inputs = CycleInputs(
                now=now,
                telemetry=tel,
                caps=caps,
                mode=mode,
                priority=priority,
                limit_a=min(
                    (a for a in (slot_limit, cfg.get("limit_a")) if a is not None), default=None
                ),
                grid_w=grid_w + tel.drawing_w if outside and grid_w is not None else grid_w,
                battery_w=battery_w,
                battery_absorb_w=self._battery_absorb_w() if priority == PRIORITY_BATTERY else 0.0,
                site_cap_w=cap,
                phase_headroom_a=self._phase_headroom_a(cfg, tel, caps, phases),
                planned_w=self._planned_w(key, now) if (
                    mode == MODE_CHEAP or cfg.get("guarantee_departure")
                ) else 0.0,
                max_surplus=self._negative_import_price(),
                vehicle_phases=vehicle_phases,
            )
            inputs = replace(
                inputs, safe_current_a=cfg.get("safe_current_a"),
                battery_ac_w=max(0.0, battery_ac_w) if outside and battery_ac_w is not None
                else battery_ac_w,
                target_reached=target_reached,
                keep_on=self._keep_on(cfg, key, now),
                battery_shaving=bool(getattr(self.controller, "_capacity_protection_active", False)),
            )
            target, reason = decide(inputs, state)
            if need is None and reason == "waiting_cheap_slot":
                reason = "no_target"  # no cheap hour is coming: say what is missing
            state.target_a, state.reason = target, reason
            policy_inputs = inputs
            if tel.online:
                state.offline_since = None
            elif previous is not None and previous.drawing_w > 0:
                # Lost link with power flowing: keep its power in the PD until
                # the settle window ends, or the PD sees a false step (§9).
                state.offline_since = state.offline_since or now
                if now - state.offline_since < timedelta(seconds=caps.latency_s):
                    policy_inputs = replace(inputs, telemetry=previous)
                    self._telemetry[key] = previous
            surplus = available_surplus_w(inputs)
            state.budget_w = surplus
            controlled = bool(cfg.get("control_enabled", False))
            supply = battery_supply_allowed(
                bool(cfg.get("battery_supply", False)),
                soc,
                float(cfg.get("home_reserve_soc", 50)),
                state,
                hps_active=hps,
            )
            policy = managed_policy(
                key, policy_inputs, state, battery_supply=supply, controlled=controlled
            )
            if outside:
                # House and car are never mixed up in the reading.
                policy = replace(policy, measured_power_w=0.0, unseen_w=policy.measured_power_w,
                                 block_battery_discharge=False)
            policies[key] = policy
            if controlled != state.controlled:
                self._hand_over(key, driver, controlled, first=state.controlled is None)
                state.controlled = controlled
            elif controlled and tel.online:
                # Offline: no orders and no state change (an unavailable
                # entity "accepts" a call that does nothing).
                self._check_drift(key, tel, caps, now)
                self._maybe_send(key, driver, caps, target, now)
            state.slot_id, state.mode, state.priority = slot_id, mode, priority
        self.policies = policies
        self._notify()

    def _import_cap_w(self) -> float | None:
        """The import ceiling the batteries' grid charge obeys (#506): on when
        configured > 0; the live value may be 0 (the 15-minute quarter is
        spent) and never exceeds the configured one. None = no cap."""
        ctrl = self.controller
        configured = float(getattr(ctrl, "max_contracted_power", 0) or 0)
        if configured <= 0:
            return None
        live = getattr(ctrl, "_grid_charge_cap_w", None)
        if callable(live):
            try:
                return max(0.0, min(configured, float(live())))
            except Exception:  # noqa: BLE001 - fall back to the configured cap
                pass
        return configured

    def _record_energy(self, key: str, tel: ChargerTelemetry, now: datetime) -> None:
        """Feed the session count and the daily-operation chart's car series (plan §8)."""
        last = self._energy_at.get(key)
        self._energy_at[key] = now
        if last is None or not tel.power_known:
            return
        seconds = min(60.0, max(0.0, (now - last).total_seconds()))  # no gap extrapolation
        kwh = tel.drawing_w * seconds / 3_600_000
        if tel.plugged and key in self._session_kwh:
            self._session_kwh[key] = (self._session_kwh[key] or 0.0) + kwh
        timeline = getattr(self.controller, "_daily_operation_timeline", None)
        if timeline is not None:
            timeline.record_ev_energy(now, kwh)

    def _effective_priority(self, cfg: dict, soc: float | None, state: ChargerState) -> str:
        weekly = getattr(self.controller, "_weekly_charge_mgr", None)
        plan = self.plans.get(cfg.get("charger_key"))
        if cfg.get("guarantee_departure") and plan is not None and getattr(plan, "at_risk", False):
            return PRIORITY_CAR  # D15: the car wins over the weekly charge
        if weekly is not None and weekly.is_active():
            return PRIORITY_BATTERY
        return resolve_priority(
            cfg.get("priority", PRIORITY_BATTERY),
            soc,
            float(cfg.get("battery_until_pct", 80)),
            state,
        )

    def _negative_import_price(self) -> bool:
        pricing = getattr(self.controller, "_pricing_mgr", None)
        getter = getattr(pricing, "_get_current_price", None)
        if not callable(getter):
            return False
        try:
            price = getter()
        except Exception:  # noqa: BLE001 - a price glitch must not stop control
            return False
        return price is not None and price < 0

    # -- orders ------------------------------------------------------------
    def _hand_over(self, key, driver, controlled: bool, *, first: bool) -> None:
        """Take or give back the charger when Omnibattery control toggles.

        Giving back removes Omnibattery's limit (and its safe default), so a
        charger left in monitor mode is never capped or paused by us.
        """
        state = self.states[key]
        state.sent_a = state.sent_at = state.retry_at = None
        state.failures, state.paused = 0, False
        if first and not controlled:
            coro = driver.release_on_start()
        else:
            coro = driver.take_control() if controlled else driver.release()
        task = self.hass.async_create_task(self._guarded(key, coro))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _guarded(self, key, coro) -> None:
        try:
            await asyncio.wait_for(coro, COMMAND_TIMEOUT_S)
        except Exception as err:  # noqa: BLE001 - best effort, logged
            _LOGGER.warning("Charger %s hand-over failed: %s", key, err)

    def _check_drift(self, key, tel: ChargerTelemetry, caps, now: datetime) -> None:
        """Another actor moved our limit: log it and re-assert after settling
        (not on every sample), by forgetting what we sent (§9)."""
        state = self.states[key]
        if state.in_flight or state.sent_a is None or state.sent_at is None:
            return
        settle = timedelta(seconds=caps.latency_s)
        since = now - state.sent_at
        if since < settle:
            return
        # Paused but drawing: our pause is not what rules the charger. A reading
        # from inside the settle window proves nothing (a Zaptec re-reads its
        # power 7 and 15 s after an order, #1077). A sensor that publishes on
        # change has nothing newer to give: three windows of it count too.
        paused_but_drawing = (
            state.sent_a == 0
            and tel.drawing_w > CHARGING_POWER_W
            and (
                tel.sampled_at is None
                or tel.sampled_at - state.sent_at >= settle
                or since >= 3 * settle
            )
        )
        # shortcut: the limit's own reading time is unknown, so a number that
        # trails our order past latency_s is still logged as moved and the limit
        # sent once more (harmless); add its sample time to ChargerTelemetry if
        # that warning becomes noise.
        moved = (
            state.sent_a > 0
            and tel.limit_a is not None
            and abs(tel.limit_a - state.sent_a) >= caps.current_step_a
        )
        if not (paused_but_drawing or moved):
            return
        state.counts["drift"] = state.counts.get("drift", 0) + 1
        if moved:
            _LOGGER.warning(
                "Charger %s limit moved to %.0f A outside Omnibattery (sent %.0f A); re-asserting",
                key, tel.limit_a, state.sent_a,
            )
        else:
            _LOGGER.warning(
                "Charger %s still draws %.0f W after its pause; re-asserting", key, tel.drawing_w
            )
        state.sent_a = None

    def _maybe_send(self, key, driver, caps, target: float, now: datetime) -> None:
        state = self.states[key]
        if state.in_flight:
            return
        if target == state.sent_a:
            # Same order: only renew a running limit, so a bounded profile
            # (OCPP TxProfile) never lapses and a failed renewal is counted.
            # A pause (0 A) is renewed too: an expired OCPP profile would
            # hand the car to the safe default and charge it from the grid.
            if state.sent_at is None or now - state.sent_at < RENEW_EVERY:
                return
        reduction = state.sent_a is not None and target < state.sent_a
        if not reduction:
            # Slow (cloud) wallboxes get fewer orders: half their latency.
            interval = max(MIN_COMMAND_INTERVAL, timedelta(seconds=caps.latency_s / 2))
            if state.sent_at is not None and now - state.sent_at < interval:
                return
            if state.retry_at is not None and now < state.retry_at:
                return
        state.in_flight = True
        task = self.hass.async_create_task(self._send(key, driver, caps, target, now))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, key, driver, caps, target: float, now: datetime) -> None:
        """One order; ``now`` is the cycle clock, so intervals stay on one clock."""
        state = self.states[key]
        try:
            if target <= 0 and not state.auth_released and driver.stop_blocks_authorization():
                # A stop left by the last session keeps this one from being
                # authorised (D#1136): lift it, once per session. The car starts
                # when it is authorised, and the pause it then ignores is sent again.
                result = await asyncio.wait_for(driver.resume(), COMMAND_TIMEOUT_S)
                state.auth_released = result.accepted
            elif target <= 0:
                result = await asyncio.wait_for(driver.pause(), COMMAND_TIMEOUT_S)
            else:
                # A car that is charging needs no resume, and a Zaptec rejects
                # one (#1077). After a pause of ours it always goes out, even
                # one the drift check forgot: the readings may trail, and a
                # missed resume is a car left paused.
                tel = self._telemetry.get(key)
                charging = tel is not None and tel.drawing_w > CHARGING_POWER_W
                # A start the charger refused is repeated while it still reads
                # stopped, as its limit is accepted all the same (D#1136).
                refused = (
                    not charging
                    and state.resumed_at is not None
                    and now - state.resumed_at >= RENEW_EVERY
                    and driver.stopped()
                )
                if state.paused or (state.sent_a is None and not charging) or refused:
                    state.resumed_at = now
                    await asyncio.wait_for(driver.resume(), COMMAND_TIMEOUT_S)
                result = await asyncio.wait_for(driver.set_limit(target), COMMAND_TIMEOUT_S)
        except asyncio.TimeoutError:
            result = None
            state.counts["timeout"] = state.counts.get("timeout", 0) + 1
        except Exception as err:  # noqa: BLE001 - CallError, closed socket...: a rejection
            result = None
            state.counts["error"] = state.counts.get("error", 0) + 1
            _LOGGER.warning("Charger %s order failed: %s", key, err)
        finally:
            state.in_flight = False
        if result is not None and result.accepted:
            raised = state.sent_a is None or target > state.sent_a
            if target <= 0 and state.sent_a:  # not a renewal: those keep the hold
                state.paused_at = now
            state.sent_a, state.sent_at = target, now
            state.paused = target <= 0
            state.failures, state.retry_at = 0, None
            if raised:
                state.settle_until = now + timedelta(
                    seconds=caps.latency_s + BATTERY_TELEMETRY_LAG_S
                )
            self._clear_repair(key)
        else:
            if result is not None:
                state.counts["rejected"] = state.counts.get("rejected", 0) + 1
            state.failures += 1
            state.retry_at = now + min(MAX_BACKOFF, MIN_COMMAND_INTERVAL * 2 ** state.failures)
            if state.failures >= REPAIR_AFTER_FAILURES:
                self._raise_repair(key)
        schedule = getattr(self.controller, "schedule_control_cycle", None)
        if callable(schedule):
            schedule()

    def _check_phase(self, key: str, cfg: dict, caps: ChargerCapabilities) -> None:
        """Repair while no phase limit can apply to a single-phase charger."""
        limiter = getattr(self.controller, "_phase_power_limiter", None)
        if limiter is not None and limiter.enabled and caps.phases == 1 and not cfg.get("phase"):
            self._raise_repair(key, "charger_phase_missing",
                               {"entry_id": self.entry.entry_id, "charger_key": key})
        else:
            self._clear_repair(key, "charger_phase_missing")

    def _raise_repair(
        self, key: str, issue: str = "charger_commands_failing", fix_data: dict | None = None
    ) -> None:
        from homeassistant.helpers import issue_registry as ir

        ir.async_create_issue(
            self.hass, "omnibattery", f"{issue}_{key}",
            is_fixable=fix_data is not None, data=fix_data, severity=ir.IssueSeverity.WARNING,
            translation_key=issue,
            translation_placeholders={"charger": self.config(key).get("name", key)},
        )

    def _clear_repair(self, key: str, issue: str = "charger_commands_failing") -> None:
        from homeassistant.helpers import issue_registry as ir

        ir.async_delete_issue(self.hass, "omnibattery", f"{issue}_{key}")

    # -- reporting -----------------------------------------------------------
    def status(self, key: str) -> dict[str, Any]:
        state = self.states.get(key)
        if state is None:
            return {}
        policy = self.policies.get(key)
        cfg = self.config(key)
        cars = vehicles_of(cfg)
        index = self.vehicle_index(cfg, key)
        car = {} if index is None else cars[index]
        tel = self._telemetry.get(key)
        last = cfg.get("last_vehicle")
        last_car = car or (cars[last] if isinstance(last, int) and last < len(cars) else {})
        need = self.energy_needed_kwh(cfg, key)
        return {
            "charger_key": key,
            "mode": state.mode,
            "priority": state.priority,
            "slot": state.slot_id,
            "time_slots": [dict(s) for s in (cfg.get("time_slots") or [])],
            "min_current_a": cfg.get("min_current_a", 6),
            "max_current_a": cfg.get("max_current_a", 16),
            "reason": state.reason,
            "target_a": state.target_a,
            "sent_a": state.sent_a,
            "budget_w": None if state.budget_w is None else round(state.budget_w),
            "controlled": bool(cfg.get("control_enabled", False)),
            # the panel's ring: the car's SOC sensor is config, not a charger entity
            "vehicle_soc_entity": car.get("soc_sensor"),
            "vehicle": car.get("name"),
            # a car is plugged in and no car, or more than one, says it is connected
            "vehicle_unknown": bool(cars and index is None and tel is not None and tel.plugged),
            # the dashboard: the car on the charger, or the last one that was
            "last_vehicle": last_car.get("name"),
            "last_vehicle_soc_entity": last_car.get("soc_sensor"),
            "last_vehicle_capacity_kwh": last_car.get("capacity_kwh"),
            # the panel's time left: None = no target, the car charges until it is full
            "energy_needed_kwh": None if need is None else round(need, 2),
            "target_soc": car.get("target_soc", 80) if car else None,
            "failures": state.failures,
            "counts": dict(state.counts),
            "policy": None if policy is None else {
                "exclude_from_battery_w": round(policy.exclude_from_battery_w),
                "block_battery_charge": policy.block_battery_charge,
                "block_battery_discharge": policy.block_battery_discharge,
                "reason": policy.reason,
            },
        }

    async def async_shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for key, driver in self.drivers.items():
            if not self.config(key):  # removed: no later cycle clears it
                self._clear_repair(key, "charger_phase_missing")
            state = self.states.get(key)
            # D11: a controlled charger is left at its safe current.
            safe = self.config(key).get("safe_current_a") if state and state.controlled else None
            try:
                await asyncio.wait_for(driver.async_close(safe), COMMAND_TIMEOUT_S)
            except Exception as err:  # noqa: BLE001 - shutdown goes on
                _LOGGER.warning("Charger %s close failed: %s", key, err)
