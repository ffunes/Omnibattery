"""Read solar forecast sensors with an explicit forecast horizon.

``solar_forecast_sensor`` is the legacy whole-day (``today``) value.  Newer
providers also expose a ``remaining today`` value.  Keeping the distinction in
one place prevents callers from accidentally subtracting production twice.
"""
from __future__ import annotations

import logging
import math
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from time import monotonic
from collections.abc import Sequence
from typing import Any, Literal
from zoneinfo import ZoneInfo

from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .infra.clock import local_now
from .const import (
    CONF_SOLAR_FORECAST_REMAINING_SENSOR,
    CONF_SOLAR_FORECAST_SENSOR,
    T_START_FALLBACK_HOUR,
)


_LOGGER = logging.getLogger(__name__)

ForecastSource = Literal["remaining", "today"]
_FORECAST_EPSILON_KWH = 1e-9
# A local read of the provider's own data, no API call. Short, so a forecast
# fetched late in a cheap window still re-plans inside it (2026-12-04).
ENERGY_FORECAST_REFRESH_S = 300.0
ENERGY_FORECAST_RETRY_S = 60.0


@dataclass(frozen=True)
class SolarForecastPeriod:
    """A dated, energy-valued period supplied by a forecast provider.

    The planner deliberately accepts periods rather than positional arrays.
    A timestamp is the only safe way to align a provider curve across partial
    ranges and daylight-saving transitions.
    """

    start: datetime
    end: datetime
    energy_kwh: float
    # Absolute start/end, converted once: the planner sums every period over
    # every interval, and ``datetime.timestamp()`` on an aware value was most
    # of a re-plan's time (about 1.5 million calls on a two-array forecast).
    start_ts: float = field(init=False, repr=False, compare=False)
    end_ts: float = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.start, datetime)
            or not isinstance(self.end, datetime)
            or self.start.tzinfo is None
            or self.end.tzinfo is None
        ):
            raise ValueError("solar forecast periods require aware timestamps")
        start_ts = self.start.timestamp()
        end_ts = self.end.timestamp()
        if end_ts <= start_ts:
            raise ValueError("solar forecast period must have positive duration")
        object.__setattr__(self, "start_ts", start_ts)
        object.__setattr__(self, "end_ts", end_ts)
        try:
            energy = float(self.energy_kwh)
        except (TypeError, ValueError) as exc:
            raise ValueError("solar forecast period energy must be numeric") from exc
        if not math.isfinite(energy) or energy < 0.0:
            raise ValueError("solar forecast period energy must be finite and non-negative")
        object.__setattr__(self, "energy_kwh", energy)


@dataclass(frozen=True)
class SolarForecast:
    """A normalized solar forecast and the horizon it represents."""

    kwh: float
    source: ForecastSource
    sensor: str
    periods: tuple[SolarForecastPeriod, ...] = ()
    conversion: str = "none"

    @property
    def remaining_kwh(self) -> float:
        """Normalized future energy consumed by all control decisions."""
        return self.kwh

    @property
    def diagnostic_source(self) -> str:
        """Stable diagnostic label distinguishing the migration paths."""
        return "remaining_sensor" if self.source == "remaining" else "today_legacy"


@dataclass(frozen=True)
class SolarForecastInput:
    """Consumer-facing solar contract with an optional normalized curve."""

    remaining_kwh: float
    source: str
    temporal_shape: tuple[float, ...] | None = None
    periods: tuple[SolarForecastPeriod, ...] | None = None
    original_source: str | None = None
    conversion: str = "none"
    horizon: str = "remaining"

    def __post_init__(self) -> None:
        """Keep the normalized contract finite even with a loose sensor value."""
        try:
            value = float(self.remaining_kwh)
        except (TypeError, ValueError):
            value = 0.0
        object.__setattr__(
            self,
            "remaining_kwh",
            value if math.isfinite(value) and value >= 0.0 else 0.0,
        )
        if self.periods is not None:
            object.__setattr__(self, "periods", tuple(self.periods))

    def normalized_shape(self) -> list[float] | None:
        """Return a shape whose values sum exactly to ``remaining_kwh``."""
        if self.temporal_shape is None:
            return None
        values = []
        for value in self.temporal_shape:
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                parsed = 0.0
            values.append(parsed if math.isfinite(parsed) and parsed >= 0.0 else 0.0)
        total = math.fsum(values)
        if total <= 0.0:
            return [0.0] * len(values)
        factor = max(0.0, self.remaining_kwh) / total
        normalized = [value * factor for value in values]
        if normalized:
            normalized[-1] += max(0.0, self.remaining_kwh) - math.fsum(normalized)
        return normalized


def get_configured_solar_forecast_sensor(
    controller: Any,
    source: ForecastSource,
) -> str | None:
    """Return the effective configured entity for a forecast horizon.

    The controller keeps a runtime copy of these values, but an options update
    can briefly leave that copy behind the config entry.  Read the persisted
    entry first so horizon selection cannot silently fall back to the daily
    legacy path while the remaining-today sensor is configured.
    """
    if source == "remaining":
        key = CONF_SOLAR_FORECAST_REMAINING_SENSOR
        attribute = "solar_forecast_remaining_sensor"
    else:
        key = CONF_SOLAR_FORECAST_SENSOR
        attribute = "solar_forecast_sensor"

    config_entry = getattr(controller, "config_entry", None)
    if config_entry is not None:
        has_persisted_config = False
        for config in (
            getattr(config_entry, "data", None),
            getattr(config_entry, "options", None),
        ):
            if config is None:
                continue
            has_persisted_config = True
            if key not in config:
                continue
            value = config.get(key)
            return value if value else None
        # A real config entry is authoritative even when the key is absent.
        # This prevents a stale runtime attribute from resurrecting a sensor
        # that was cleared in the options flow.
        if has_persisted_config:
            return None

    # Small unit-test doubles and lightweight consumers may not carry a config
    # entry; preserve their existing runtime-only contract.
    value = getattr(controller, attribute, None)
    return value if value else None


def normalize_solar_forecast_config(data: dict[str, Any]) -> dict[str, Any]:
    """Keep at most one persisted solar forecast horizon.

    A configured remaining-today sensor supersedes ``today``. Empty values are
    removed rather than stored as config keys, which lets Repairs distinguish a
    real legacy configuration from a cleared field.
    """
    normalized = dict(data)
    remaining = normalized.get(CONF_SOLAR_FORECAST_REMAINING_SENSOR)
    if remaining:
        normalized.pop(CONF_SOLAR_FORECAST_SENSOR, None)
    else:
        normalized.pop(CONF_SOLAR_FORECAST_REMAINING_SENSOR, None)
        if not normalized.get(CONF_SOLAR_FORECAST_SENSOR):
            normalized.pop(CONF_SOLAR_FORECAST_SENSOR, None)
    return normalized


def _state_kwh(state: Any) -> float | None:
    """Return a finite non-negative sensor state in kWh, converting Wh."""
    if state is None or getattr(state, "state", None) in ("unknown", "unavailable"):
        return None
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    unit = str(getattr(state, "attributes", {}).get("unit_of_measurement", "kWh")).strip().lower()
    if unit == "wh":
        value /= 1000.0
    elif unit != "kwh":
        return None
    return value


def _parse_period_timestamp(value: Any) -> datetime | None:
    """Parse one explicit provider timestamp, rejecting naive values."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _period_energy_kwh(raw: dict[str, Any]) -> float | None:
    """Read an explicitly unit-labelled period energy value."""
    if "energy_kwh" in raw:
        candidate = raw["energy_kwh"]
    elif "energy_wh" in raw:
        candidate = raw["energy_wh"]
        try:
            return float(candidate) / 1000.0
        except (TypeError, ValueError):
            return None
    elif "energy" in raw:
        candidate = raw["energy"]
        unit = str(raw.get("unit", raw.get("energy_unit", ""))).strip().lower()
        if unit == "wh":
            try:
                return float(candidate) / 1000.0
            except (TypeError, ValueError):
                return None
        if unit != "kwh":
            return None
    else:
        return None
    try:
        value = float(candidate)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0.0 else None


def _extract_forecast_periods(state: Any) -> tuple[SolarForecastPeriod, ...]:
    """Adapt the small set of explicit period schemas supported by the contract.

    A bare list of numbers is intentionally ignored.  Providers can expose
    their own adapter later, but positional values cannot be made DST-safe.
    """
    attributes = getattr(state, "attributes", {}) or {}
    raw_periods = None
    for key in ("solar_forecast_periods", "forecast_periods", "periods"):
        if key in attributes:
            raw_periods = attributes[key]
            break
    if not isinstance(raw_periods, (list, tuple)):
        return ()

    parsed: list[SolarForecastPeriod] = []
    for raw in raw_periods:
        if not isinstance(raw, dict):
            return ()
        start = _parse_period_timestamp(
            raw.get("start", raw.get("start_time", raw.get("period_start")))
        )
        end = _parse_period_timestamp(
            raw.get("end", raw.get("end_time", raw.get("period_end")))
        )
        energy = _period_energy_kwh(raw)
        if start is None or end is None or energy is None:
            return ()
        try:
            parsed.append(SolarForecastPeriod(start, end, energy))
        except ValueError:
            return ()
    return tuple(parsed)


async def _async_entry_wh_hours(hass: Any, entry_id: str) -> dict:
    """Return the Energy platform ``wh_hours`` of one forecast config entry."""
    try:
        config_entry = hass.config_entries.async_get_entry(entry_id)
        if config_entry is None:
            return {}
        integration = await async_get_integration(hass, config_entry.domain)
        platform = await integration.async_get_platform("energy")
        data = await platform.async_get_solar_forecast(hass, entry_id)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Energy dashboard solar forecast unavailable: %s", err)
        return {}
    wh_hours = data.get("wh_hours") if isinstance(data, dict) else None
    return wh_hours if isinstance(wh_hours, dict) else {}


async def async_fetch_energy_solar_forecast(hass: Any, sensor: str | None) -> dict:
    """Return the Energy dashboard ``wh_hours``, summed over its solar forecasts.

    Every integration HA offers as an Energy dashboard forecast (Solcast,
    Forecast.Solar, Open-Meteo...) implements ``energy.async_get_solar_forecast``.
    A multi-array setup lists one forecast entry per array in the Energy
    dashboard (#558), so they are summed as the dashboard does. Without any,
    the integration behind the configured sensor is used. Anything else
    yields ``{}``.
    """
    entry_ids: list[str] = []
    try:
        from homeassistant.components.energy.data import async_get_manager

        prefs = (await async_get_manager(hass)).data or {}
        # HA 2027.1 renamed energy_sources to sources, and a solar source
        # became type "production" of resource "electricity".
        entry_ids = list(dict.fromkeys(
            entry_id
            for source in prefs.get("sources", prefs.get("energy_sources", ()))
            if source.get("type") == "solar"
            or (source.get("resource") == "electricity" and source.get("type") == "production")
            for entry_id in source.get("config_entry_solar_forecast") or ()
        ))
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Energy dashboard preferences unavailable: %s", err)
    if not entry_ids:
        try:
            entry = er.async_get(hass).async_get(sensor) if sensor else None
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Energy dashboard solar forecast unavailable: %s", err)
            entry = None
        if entry is None or not entry.config_entry_id:
            return {}
        entry_ids = [entry.config_entry_id]

    # Keyed by aware datetime: the same instant in different string forms
    # (offsets, "Z") across providers is one period.
    total: dict[datetime, float] = {}
    for entry_id in entry_ids:
        for timestamp, wh in (await _async_entry_wh_hours(hass, entry_id)).items():
            start = _parse_period_timestamp(timestamp)
            try:
                wh = float(wh)
            except (TypeError, ValueError):
                continue
            if start is not None:
                total[start] = total.get(start, 0.0) + wh
    return {start.isoformat(): wh for start, wh in total.items()}


def wh_period_ends(starts: list[datetime]) -> list[datetime]:
    """Return the end of each sorted ``wh_hours`` period start.

    A period runs until the next key, so Forecast.Solar's off-grid sunrise and
    sunset keys give short edge periods instead of shrinking every period
    (#855). Providers omit zero periods (Solcast), so a gap longer than the
    most common one (ties: the shortest) ends after that typical length.
    """
    gaps = Counter(b - a for a, b in zip(starts, starts[1:]) if b > a)
    typical = (
        max(gaps, key=lambda gap: (gaps[gap], -gap.total_seconds()))
        if gaps
        else timedelta(hours=1)
    )
    ends = []
    for index, start in enumerate(starts):
        following = starts[index + 1] if index + 1 < len(starts) else None
        if following is not None and start < following <= start + typical:
            ends.append(following)
        else:
            ends.append(start + typical)
    return ends


def periods_from_wh_hours(wh_hours: dict) -> tuple[SolarForecastPeriod, ...]:
    """Turn Energy dashboard ``wh_hours`` into dated periods.

    Keys are period starts; see :func:`wh_period_ends` for period lengths.
    """
    entries = []
    for timestamp, wh in wh_hours.items():
        start = _parse_period_timestamp(timestamp)
        try:
            energy = float(wh) / 1000.0
        except (TypeError, ValueError):
            continue
        if start is not None and math.isfinite(energy) and energy >= 0.0:
            entries.append((start, energy))
    entries.sort(key=lambda entry: entry[0].timestamp())
    ends = wh_period_ends([start for start, _ in entries])
    return tuple(
        SolarForecastPeriod(start, end, energy)
        for (start, energy), end in zip(entries, ends)
    )


def _energy_dashboard_periods(
    hass: Any,
    controller: Any,
    sensor: str,
) -> tuple[SolarForecastPeriod, ...]:
    """Return cached Energy dashboard periods for ``sensor``, refreshing in background.

    The read path is synchronous, so a stale cache schedules a fetch and the
    current (possibly empty) cache is returned meanwhile.
    """
    cache = getattr(controller, "_energy_solar_forecast", None)
    cached = cache is not None and cache[0] == sensor
    create_task = getattr(hass, "async_create_task", None)
    task = getattr(controller, "_energy_solar_fetch_task", None)
    if (
        callable(create_task)
        and (not cached or monotonic() - cache[1] >= ENERGY_FORECAST_REFRESH_S)
        and (task is None or task.done())
    ):
        async def _refresh() -> None:
            periods = periods_from_wh_hours(
                await async_fetch_energy_solar_forecast(hass, sensor)
            )
            if not periods and cached and cache[2]:
                # A transient empty fetch must not wipe good periods for the
                # whole refresh interval (#817): keep them, retry sooner.
                retry_at = monotonic() - ENERGY_FORECAST_REFRESH_S + ENERGY_FORECAST_RETRY_S
                controller._energy_solar_forecast = (sensor, retry_at, cache[2])
                return
            controller._energy_solar_forecast = (sensor, monotonic(), periods)

        controller._energy_solar_fetch_task = create_task(_refresh())
    return cache[2] if cached else ()


def without_solar_off_hours(
    controller: Any,
    periods: tuple[SolarForecastPeriod, ...],
) -> tuple[SolarForecastPeriod, ...]:
    """``periods`` without the sun of the hours the price keeps the inverter off.

    The sun is removed, not moved: an off stretch stays in the forecast as a
    period of 0 kWh, so the forecast still covers it. The same tuple comes back
    when nothing changes.
    """
    read = getattr(getattr(controller, "_pricing_mgr", None), "solar_off_windows", None)
    windows = read() if callable(read) else ()
    kept: list[SolarForecastPeriod] = []
    changed = False
    for period in periods:
        off = [
            (max(start, period.start_ts), min(end, period.end_ts))
            for start, end in windows
            if start < period.end_ts and end > period.start_ts
        ]
        if not off:
            kept.append(period)
            continue
        changed = True
        edges = sorted({period.start_ts, period.end_ts, *(ts for span in off for ts in span)})
        for start, end in zip(edges, edges[1:]):
            share = (end - start) / (period.end_ts - period.start_ts)
            dark = any(first <= start and end <= last for first, last in off)
            kept.append(SolarForecastPeriod(
                datetime.fromtimestamp(start, period.start.tzinfo),
                datetime.fromtimestamp(end, period.end.tzinfo),
                0.0 if dark else period.energy_kwh * share,
            ))
    return tuple(kept) if changed else periods


def read_solar_forecast_kwh(
    hass: Any,
    controller: Any,
    *,
    update_controller: bool = True,
    now: datetime | float | None = None,
) -> SolarForecast | None:
    """Read the preferred forecast: remaining first, legacy today second.

    An unavailable remaining sensor deliberately falls back to the configured
    legacy sensor during the migration.  A valid remaining value is never
    transformed; consumers can rely on it already being the future horizon.
    The one exception is the sun of the hours the price keeps the inverter off
    (D#719), taken out here so that every consumer plans with the same sun.
    """
    candidates = (
        (
            "remaining",
            get_configured_solar_forecast_sensor(controller, "remaining"),
        ),
        ("today", get_configured_solar_forecast_sensor(controller, "today")),
    )
    for source, sensor in candidates:
        if not sensor:
            continue
        state = hass.states.get(sensor)
        value = _state_kwh(state)
        if value is not None:
            dated = _extract_forecast_periods(state) or _energy_dashboard_periods(
                hass, controller, sensor
            )
            periods = without_solar_off_hours(controller, dated)
            if periods is not dated:
                # The total loses the same share, over the hours it stands for.
                since = now if source == "remaining" else 0.0
                total = _remaining_period_energy_today(hass, controller, dated, since)
                if total > _FORECAST_EPSILON_KWH:
                    value *= (
                        _remaining_period_energy_today(hass, controller, periods, since)
                        / total
                    )
            forecast = SolarForecast(
                value,
                source,
                sensor,
                periods=periods,
                conversion="none",
            )
            # Most control callers retain the source for diagnostics. Dashboard
            # projections use the same adapter read-only, so they can refresh
            # the live value without changing controller-owned runtime state.
            if update_controller:
                controller.solar_forecast_source = source
                controller.solar_forecast_diagnostic_source = forecast.diagnostic_source
                controller.solar_forecast_periods = forecast.periods
            return forecast
    if update_controller:
        controller.solar_forecast_source = None
        controller.solar_forecast_diagnostic_source = None
        controller.solar_forecast_periods = ()
    return None


def _controller_local_date(controller: Any) -> date:
    """Return today's local date without requiring a Home Assistant object."""
    profile = getattr(getattr(controller, "_consumption_tracker", None), "solar_profile", None)
    if profile is not None:
        today = getattr(profile, "_today", None)
        if callable(today):
            try:
                value = today()
                if isinstance(value, datetime):
                    return value.date()
                if isinstance(value, date):
                    return value
            except Exception:  # noqa: BLE001
                pass
    return local_now().date()


def solar_forecast_local_timezone(
    hass: Any,
    controller: Any,
    now: datetime | None = None,
):
    """Return the timezone used to interpret local forecast horizons."""
    profile = getattr(
        getattr(controller, "_consumption_tracker", None),
        "solar_profile",
        None,
    )
    timezone = getattr(profile, "_timezone", None)
    if callable(timezone):
        try:
            value = timezone()
            if value is not None:
                return value
        except Exception:  # noqa: BLE001 - timezone fallback must remain safe
            pass

    configured = getattr(getattr(hass, "config", None), "time_zone", None)
    if configured:
        try:
            return ZoneInfo(str(configured))
        except (KeyError, ValueError):
            pass
    if isinstance(now, datetime) and now.tzinfo is not None:
        return now.tzinfo
    return dt_util.get_default_time_zone()


# Sorted start index per forecast tuple, for the per-interval sums below. A
# forecast read is an immutable tuple that every interval of a re-plan sums
# again; with an eight-day, two-array forecast that is thousands of periods
# per interval. Keyed by id() and checked by identity, so a new forecast
# simply gets a new entry; a few entries cover every tuple in use at once.
_PERIOD_INDEX: dict[int, tuple[tuple, list[float], list[int], float]] = {}
_PERIOD_INDEX_SIZE = 8
_PERIOD_INDEX_MIN = 64


def _period_index(
    periods: tuple[SolarForecastPeriod, ...],
) -> tuple[tuple, list[float], list[int], float]:
    entry = _PERIOD_INDEX.get(id(periods))
    if entry is not None and entry[0] is periods:
        return entry
    order = sorted(range(len(periods)), key=lambda index: periods[index].start_ts)
    starts = [periods[index].start_ts for index in order]
    longest = max(period.end_ts - period.start_ts for period in periods)
    entry = (periods, starts, order, longest)
    if len(_PERIOD_INDEX) >= _PERIOD_INDEX_SIZE:
        _PERIOD_INDEX.clear()
    _PERIOD_INDEX[id(periods)] = entry
    return entry


def solar_forecast_period_energy_between(
    periods: tuple[SolarForecastPeriod, ...] | list[SolarForecastPeriod] | None,
    start: datetime,
    end: datetime,
    *,
    timezone: Any = None,
) -> float:
    """Return period energy overlapping one explicit horizon.

    Period energy is prorated by absolute-time overlap. Naive boundaries are
    local wall-clock values and therefore require the caller's local timezone.
    """
    if timezone is None:
        timezone = start.tzinfo or end.tzinfo or dt_util.get_default_time_zone()
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone)
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    if end_ts <= start_ts:
        return 0.0

    return max(0.0, period_overlap_energy(periods or (), start_ts, end_ts))


def period_overlap_energy(
    periods: Sequence[SolarForecastPeriod], start_ts: float, end_ts: float
) -> float:
    """Energy the periods put between two absolute timestamps, prorated.

    A tuple of more than a few periods is looked up through a sorted start
    index: only periods that start before ``end_ts`` and less than the
    longest period before ``start_ts`` can overlap. They are visited in their
    original order, so the sum is the same, bit for bit, as a full scan.
    """
    candidates: Sequence[SolarForecastPeriod] = periods
    if isinstance(periods, tuple) and len(periods) >= _PERIOD_INDEX_MIN:
        _ref, starts, order, longest = _period_index(periods)
        first = bisect_left(starts, start_ts - longest)
        last = bisect_left(starts, end_ts)
        candidates = [periods[index] for index in sorted(order[first:last])]
    energy = 0.0
    for period in candidates:
        period_start = period.start_ts
        period_end = period.end_ts
        overlap = min(end_ts, period_end) - max(start_ts, period_start)
        if overlap > 0.0:
            energy += period.energy_kwh * overlap / (period_end - period_start)
    return energy


def _remaining_period_energy_today(
    hass: Any,
    controller: Any,
    periods: tuple[SolarForecastPeriod, ...],
    now: datetime | float | None,
) -> float:
    """Return dated provider energy still expected before local midnight."""
    timezone = solar_forecast_local_timezone(
        hass,
        controller,
        now if isinstance(now, datetime) else None,
    )
    if isinstance(now, datetime):
        local_now = (
            now.replace(tzinfo=timezone)
            if now.tzinfo is None
            else now.astimezone(timezone)
        )
    else:
        midnight = datetime.combine(
            _controller_local_date(controller),
            time.min,
            tzinfo=timezone,
        )
        local_now = midnight + timedelta(hours=_current_hour(controller, now))
    day_end = datetime.combine(
        local_now.date() + timedelta(days=1),
        time.min,
        tzinfo=timezone,
    )
    return solar_forecast_period_energy_between(
        periods,
        local_now,
        day_end,
        timezone=timezone,
    )


def _current_hour(controller: Any, now: datetime | float | None) -> float:
    if isinstance(now, datetime):
        return now.hour + now.minute / 60.0 + now.second / 3600.0
    if now is not None:
        try:
            value = float(now)
            if math.isfinite(value):
                return value
        except (TypeError, ValueError):
            pass
    try:
        value = getattr(controller, "_solar_forecast_now_hour")
        value = float(value)
        if math.isfinite(value):
            return value
    except (AttributeError, TypeError, ValueError):
        pass
    current = local_now()
    return current.hour + current.minute / 60.0


def read_remaining_solar_kwh(
    hass: Any,
    controller: Any,
    *,
    now: datetime | float | None = None,
    update_controller: bool = True,
) -> SolarForecastInput:
    """Return one normalized ``remaining`` budget for every caller.

    ``remaining`` sensors are passed through untouched.  A legacy ``today``
    sensor is converted once using the best reliable evidence available, and
    the conversion is carried on the result so downstream code cannot infer
    the horizon a second time.
    """
    forecast = read_solar_forecast_kwh(
        hass,
        controller,
        update_controller=update_controller,
        now=now,
    )
    if forecast is None:
        if update_controller:
            controller.solar_forecast_source = "fallback"
            controller.solar_forecast_diagnostic_source = "fallback"
        return SolarForecastInput(
            0.0,
            "fallback",
            periods=None,
            original_source=None,
            conversion="unsafe_zero",
        )

    # Some providers roll the scalar ``remaining today`` state a few minutes
    # after midnight while their explicitly dated periods already contain the
    # new day's production. A numeric zero is normally valid, but it must not
    # erase positive, timestamped evidence inside today's remaining horizon.
    period_remaining = _remaining_period_energy_today(
        hass,
        controller,
        forecast.periods,
        now,
    )
    if forecast.kwh <= _FORECAST_EPSILON_KWH and period_remaining > _FORECAST_EPSILON_KWH:
        if update_controller:
            controller.solar_forecast_conversion = "dated_periods_zero_scalar"
            controller.solar_forecast_diagnostic_source = forecast.diagnostic_source
        return SolarForecastInput(
            period_remaining,
            forecast.diagnostic_source,
            periods=forecast.periods,
            original_source=(
                "remaining" if forecast.source == "remaining" else "today_legacy"
            ),
            conversion="dated_periods_zero_scalar",
        )

    if forecast.source == "remaining":
        result = SolarForecastInput(
            forecast.kwh,
            forecast.diagnostic_source,
            periods=forecast.periods or None,
            original_source="remaining",
            conversion="none",
        )
        if update_controller:
            controller.solar_forecast_conversion = "none"
        return result

    # A whole-day scalar has already assigned part of its energy to elapsed
    # hours.  Subtracting actual production makes any cloudy/optimistic morning
    # reappear as fictional energy at sunset. Prefer dated provider periods;
    # otherwise map the total through the remaining part of the solar curve.
    if forecast.periods:
        remaining = period_remaining
        conversion = "dated_periods"
    else:
        tracker = getattr(controller, "_consumption_tracker", None)
        t_start = getattr(controller, "_solar_t_start", None)
        current_hour = _current_hour(controller, now)
        remaining = None
        conversion = ""
        if t_start is not None and tracker is not None:
            try:
                t_end = tracker.estimate_t_end()
                fraction_done = tracker.get_solar_fraction_done(
                    current_hour, float(t_start), float(t_end)
                )
                remaining = forecast.kwh * max(0.0, 1.0 - float(fraction_done))
                conversion = "temporal_fraction"
            except (AttributeError, TypeError, ValueError, ZeroDivisionError):
                remaining = None
        if remaining is None:
            if current_hour < T_START_FALLBACK_HOUR:
                remaining = forecast.kwh
                conversion = "pre_solar"
            else:
                remaining = 0.0
                conversion = "unsafe_zero"

    if update_controller:
        controller.solar_forecast_conversion = conversion
        controller.solar_forecast_diagnostic_source = "today_legacy"
    return SolarForecastInput(
        remaining,
        "today_legacy",
        periods=forecast.periods or None,
        original_source="today_legacy",
        conversion=conversion,
    )
