"""Pure price parsing and slot-selection helpers.

Extracted verbatim from ``ChargeDischargeController`` (module-8 PR1). These are
side-effect-free functions: price-sensor attribute parsers (one per supported
integration) plus the cheap-slot selection / charging-hours math. The controller
keeps thin delegating wrappers so its internal call sites are unchanged.
"""
import heapq
import logging
import math
from datetime import datetime, timedelta

from ..infra.clock import local_now
from . import PriceSlot
from ..const import (
    CHARGE_EFFICIENCY,
    CONF_PREDICTIVE_SAFETY_MARGIN_PCT,
    DEFAULT_PREDICTIVE_SAFETY_MARGIN_PCT,
    DEFAULT_ROUND_TRIP_EFFICIENCY,
    PRICE_INTEGRATION_CKW,
    PRICE_INTEGRATION_ENTSOE,
    PRICE_INTEGRATION_ENERPRICE,
    PRICE_INTEGRATION_ENERGYZERO,
    PRICE_INTEGRATION_BE_ELECTRICITY,
    PRICE_INTEGRATION_EPEX,
    PRICE_INTEGRATION_FRANK_ENERGIE,
    PRICE_INTEGRATION_NORDPOOL,
    PRICE_INTEGRATION_PVPC,
    PRICE_INTEGRATION_ZONNEPLAN,
    BUDGET_THUIS_EXPORT_BONUS_HOURS,
    BUDGET_THUIS_EXPORT_BONUS_PRICE_CAP,
    BUDGET_THUIS_EXPORT_BONUS_RATE,
    DUTCH_NET_METERING_END_DATE,
    ZONNEPLAN_EXPORT_BONUS_FIXED_EUR_PER_KWH,
    ZONNEPLAN_EXPORT_BONUS_RATE,
    ZONNEPLAN_VAT_RATE,
    DUTCH_MINIMUM_EXPORT_END_DATE,
    DUTCH_MINIMUM_EXPORT_SHARE,
)

_LOGGER = logging.getLogger(__name__)

# Attributes each provider exposes as a list of price entries. A template-built
# sensor can render one of these to a plain string, which must be detected
# before parsing rather than silently iterating single characters.
PRICE_LIST_ATTRS = {
    PRICE_INTEGRATION_ZONNEPLAN: ("forecast",),
    PRICE_INTEGRATION_NORDPOOL: ("raw_today", "raw_tomorrow"),
    PRICE_INTEGRATION_CKW: ("prices",),
    PRICE_INTEGRATION_EPEX: ("data",),
    PRICE_INTEGRATION_ENTSOE: ("prices_today", "prices_tomorrow"),
    PRICE_INTEGRATION_ENERPRICE: ("prices_today", "prices_tomorrow"),
    PRICE_INTEGRATION_FRANK_ENERGIE: ("prices",),
    PRICE_INTEGRATION_BE_ELECTRICITY: ("today", "tomorrow"),
}


def normalize_price_slots(slots: list) -> list:
    """Repair the wall-clock slots of a DST night.

    The parsers convert provider times to naive local wall clocks, so:

    - spring forward: the slot before the gap runs to the far side of it
      (hourly 01:00->03:00, 15-min 01:45->03:00) although it lasts one
      nominal step; its end is pulled back to ``start + step``;
    - fall back: the slot before the repeated hour ends before or at its own
      start (02:00->02:00, 02:45->02:00) and the repeated hour's slots start
      a second time; empty or reversed slots and repeated starts are dropped
      (the first occurrence is kept).

    Without this a 0-minute slot made ``select_cheapest_hours`` divide by
    zero, a 2 h slot booked twice the charge its real hour can deliver, and
    repeated starts collided in the maps keyed by ``slot.start``. Slots of an
    ordinary day are returned unchanged.
    """
    if not slots:
        return slots
    durations = [
        slot.end - slot.start for slot in slots if slot.end > slot.start
    ]
    step = min(durations) if durations else None
    result = []
    seen = set()
    changed = False
    for slot in sorted(slots, key=lambda item: item.start):
        if slot.end <= slot.start or slot.start in seen:
            changed = True
            continue
        seen.add(slot.start)
        if step is not None and slot.end - slot.start > step:
            # Only a slot whose end crosses a missing wall-clock hour is
            # longer than the step; a mixed hourly/15-min feed keeps hours.
            nominal_end = slot.start + step
            if (slot.end - slot.start) - step == timedelta(hours=1):
                slot = PriceSlot(slot.start, nominal_end, slot.price)
                changed = True
        result.append(slot)
    if changed:
        _LOGGER.debug("Dynamic pricing: normalized DST price slots")
        return result
    return slots


def stringified_price_attrs(integration_type: str, attrs: dict) -> list[str]:
    """Return the list attributes this sensor exposes as a string."""
    return [
        key
        for key in PRICE_LIST_ATTRS.get(integration_type, ())
        if isinstance(attrs.get(key), str)
    ]


def parse_prices_for_integration(integration_type: str, attrs: dict) -> list:
    """Dispatch to the parser for ``integration_type``.

    Nordpool is the fallback because it was the original provider and existing
    entries may carry an unset type.
    """
    if integration_type == PRICE_INTEGRATION_PVPC:
        return parse_pvpc_prices(attrs)
    if integration_type == PRICE_INTEGRATION_CKW:
        return parse_ckw_prices(attrs)
    if integration_type == PRICE_INTEGRATION_EPEX:
        return parse_epex_prices(attrs)
    if integration_type in (PRICE_INTEGRATION_ENTSOE, PRICE_INTEGRATION_ENERPRICE):
        return parse_entsoe_prices(attrs)
    if integration_type == PRICE_INTEGRATION_ZONNEPLAN:
        return parse_zonneplan_prices(attrs)
    if integration_type == PRICE_INTEGRATION_FRANK_ENERGIE:
        return parse_frank_energie_prices(attrs)
    if integration_type == PRICE_INTEGRATION_ENERGYZERO:
        return parse_energyzero_prices(attrs)
    if integration_type == PRICE_INTEGRATION_BE_ELECTRICITY:
        return parse_be_electricity_prices(attrs)
    return parse_nordpool_prices(attrs)


def normalize_nordpool_hacs_price(value, attrs: dict) -> float:
    """Return a HACS Nordpool price in major currency per kWh.

    HACS applies its ``price_in_cents`` and ``unit`` configuration to the
    sensor state and to every ``raw_today`` / ``raw_tomorrow`` value. Internal
    Omnibattery thresholds use major currency/kWh, so undo those display-scale
    transformations at the provider boundary.
    """
    price = float(value)
    if attrs.get("price_in_cents") is True:
        price /= 100.0

    energy_unit = str(attrs.get("unit") or "kWh").lower()
    if energy_unit == "mwh":
        price /= 1000.0
    elif energy_unit == "wh":
        price *= 1000.0
    return price


def parse_nordpool_prices(attrs: dict) -> list:
    """Parse Nordpool / Energi Data Service price attributes.

    Expected format in raw_today / raw_tomorrow:
        [{"start": datetime, "end": datetime, "value": float}, ...]
    HACS display scaling (cents and MWh/Wh) is normalized to major
    currency/kWh. Returns list[PriceSlot] in local time.
    """
    from homeassistant.util import dt as dt_util

    slots = []
    for key in ("raw_today", "raw_tomorrow"):
        entries = attrs.get(key) or []
        for entry in entries:
            try:
                start = entry.get("start")
                end = entry.get("end")
                value = entry.get("value")
                if start is None or end is None or value is None:
                    continue
                # Template sensors that recalculate Nordpool prices render
                # datetimes as ISO strings.
                if isinstance(start, str):
                    start = datetime.fromisoformat(start)
                if isinstance(end, str):
                    end = datetime.fromisoformat(end)
                # Convert to local datetime if timezone-aware
                if hasattr(start, "tzinfo") and start.tzinfo is not None:
                    start = dt_util.as_local(start).replace(tzinfo=None)
                if hasattr(end, "tzinfo") and end.tzinfo is not None:
                    end = dt_util.as_local(end).replace(tzinfo=None)
                slots.append(
                    PriceSlot(
                        start=start,
                        end=end,
                        price=normalize_nordpool_hacs_price(value, attrs),
                    )
                )
            except Exception as exc:
                _LOGGER.debug("Dynamic pricing: failed to parse Nordpool entry %s: %s", entry, exc)
    return slots


def parse_nordpool_service_prices(response: dict, area: str | None = None) -> list:
    """Parse ``nordpool.get_prices_for_date`` response data.

    The official Home Assistant integration returns one list per market area:
        {"SE3": [{"start": ISO8601, "end": ISO8601, "price": 320.5}, ...]}
    Service prices use currency/MWh, so they are divided by 1000 to match the
    official current-price sensor and Omnibattery thresholds (currency/kWh).
    """
    from datetime import datetime as _dt

    from homeassistant.util import dt as dt_util

    if not response:
        return []

    selected_area = area if area in response else next(iter(response), None)
    if selected_area is None:
        return []
    if area is not None and selected_area != area:
        _LOGGER.warning(
            "Dynamic pricing: Nord Pool response did not contain area %s; using %s",
            area,
            selected_area,
        )

    slots = []
    for entry in response.get(selected_area) or []:
        try:
            start = entry.get("start")
            end = entry.get("end")
            price_val = entry.get("price")
            if start is None or end is None or price_val is None:
                continue
            if isinstance(start, str):
                start = _dt.fromisoformat(start)
            if isinstance(end, str):
                end = _dt.fromisoformat(end)
            if hasattr(start, "tzinfo") and start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if hasattr(end, "tzinfo") and end.tzinfo is not None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            slots.append(
                PriceSlot(start=start, end=end, price=float(price_val) / 1000.0)
            )
        except Exception as exc:
            _LOGGER.debug(
                "Dynamic pricing: failed to parse official Nord Pool entry %s: %s",
                entry,
                exc,
            )
    return slots


def parse_pvpc_prices(attrs: dict) -> list:
    """Parse PVPC (ESIOS REE, Spain) price attributes.

    Expected format: "price_00h", "price_01h", ..., "price_23h" (float, €/kWh)
    for today, plus "price_next_day_00h" ... "price_next_day_23h" for tomorrow
    once PVPC publishes them (around 20:00).
    Returns list[PriceSlot] in local time.
    """
    from datetime import time as _time

    slots = []
    # Home Assistant's date: the attributes are that day's hours (#898).
    today = local_now().date()
    for prefix, target_date in (
        ("price_", today),
        ("price_next_day_", today + timedelta(days=1)),
    ):
        for hour in range(24):
            attr_name = f"{prefix}{hour:02d}h"
            price_val = attrs.get(attr_name)
            if price_val is None:
                continue
            try:
                price = float(price_val)
            except (ValueError, TypeError):
                _LOGGER.debug("Dynamic pricing: failed to parse PVPC attribute %s=%s", attr_name, price_val)
                continue
            start = datetime.combine(target_date, _time(hour=hour, minute=0))
            end = start + timedelta(hours=1)
            slots.append(PriceSlot(start=start, end=end, price=price))
    return slots


def td20_price_slots(
    days, punta: float, llano: float, valle: float, workdays: dict | None = None
) -> list:
    """Hourly slots of a Spanish 2.0TD three-period contract for ``days``.

    Working days: valle 00-08, punta 10-14 and 18-22, llano the rest. Saturdays,
    Sundays and holidays are valle all day. ``workdays`` maps a date to the
    Workday integration's answer; a date it lacks counts as a working day
    unless it is a weekend. Returns list[PriceSlot] in local time, like PVPC.
    """
    from datetime import time as _time

    # ponytail: peninsula/Balearic/Canary clock hours only; Ceuta and Melilla
    # run one hour later and would need their own table.
    slots = []
    for day in days:
        working = day.weekday() < 5 and (workdays or {}).get(day, True)
        for hour in range(24):
            if not working or hour < 8:
                price = valle
            elif 10 <= hour < 14 or 18 <= hour < 22:
                price = punta
            else:
                price = llano
            start = datetime.combine(day, _time(hour=hour))
            slots.append(PriceSlot(start=start, end=start + timedelta(hours=1), price=price))
    return slots


_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def fixed_tariff_price_slots(
    days, bands: list, base_price: float, workdays: dict | None = None
) -> list:
    """Quarter-hour slots of a hand-typed tariff for ``days``: 96 a day, all priced.

    ``bands`` are rows of ``start_time``, ``end_time``, ``days`` and ``price``;
    a quarter outside every row costs ``base_price``. A quarter takes the price
    of the last row holding its start. A row whose start is later than its end
    covers both ends of each of its days (23:00-07:00 is 00:00-07:00 plus
    23:00-24:00), so an end at 00:00 is the end of the day; equal start and end
    is the whole day. ``workdays`` is the Workday answer per date, as in
    ``td20_price_slots``: a holiday on a weekday counts as a Sunday.
    """
    from datetime import time as _time

    rows = []
    for band in bands:
        start = _time.fromisoformat(str(band["start_time"]))
        end = _time.fromisoformat(str(band["end_time"]))
        rows.append((
            start.hour * 60 + start.minute,
            end.hour * 60 + end.minute,
            band.get("days", _WEEKDAY_KEYS),
            band["price"],
        ))
    slots = []
    for day in days:
        holiday = day.weekday() < 5 and not (workdays or {}).get(day, True)
        day_key = "sun" if holiday else _WEEKDAY_KEYS[day.weekday()]
        midnight = datetime.combine(day, _time())
        for minute in range(0, 24 * 60, 15):
            price = base_price
            for start, end, band_days, band_price in rows:
                if day_key in band_days and (
                    start <= minute < end
                    if start < end
                    else start == end or minute < end or minute >= start
                ):
                    price = band_price
            slot_start = midnight + timedelta(minutes=minute)
            slots.append(PriceSlot(slot_start, slot_start + timedelta(minutes=15), price))
    return slots


def parse_ckw_prices(attrs: dict) -> list:
    """Parse CKW (Switzerland) price attributes.

    Expected format in 'prices':
        [{"start": "2026-03-27T00:00+01:00", "end": "2026-03-27T00:15+01:00", "price": 0.2402}, ...]
    96 slots per day (15-minute intervals). Prices in CHF/kWh.
    Returns list[PriceSlot] in local time.
    """
    from homeassistant.util import dt as dt_util
    from datetime import datetime as _dt

    slots = []
    entries = attrs.get("prices") or []
    for entry in entries:
        try:
            start = entry.get("start")
            end = entry.get("end")
            price_val = entry.get("price")
            if price_val is None:
                # Some CKW-derived sensors expose the total price under a
                # generic/value-style key. Values are expected in CHF/kWh.
                price_val = entry.get("value", entry.get("integrated"))
            if start is None or end is None or price_val is None:
                continue
            # Parse ISO 8601 string timestamps if needed
            if isinstance(start, str):
                start = _dt.fromisoformat(start)
            if isinstance(end, str):
                end = _dt.fromisoformat(end)
            # Convert to local naive datetime
            if hasattr(start, "tzinfo") and start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if hasattr(end, "tzinfo") and end.tzinfo is not None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            slots.append(PriceSlot(start=start, end=end, price=float(price_val)))
        except Exception as exc:
            _LOGGER.debug("Dynamic pricing: failed to parse CKW entry %s: %s", entry, exc)
    return slots


def parse_epex_prices(attrs: dict) -> list:
    """Parse EPEX Spot (e.g. aWATTar) price attributes.

    Expected format in 'data':
        [{"start_time": "2026-05-22T00:00:00+02:00",
          "end_time":   "2026-05-22T01:00:00+02:00",
          "price_per_kwh": 0.14977}, ...]
    Hourly slots in EUR/kWh, typically covering today and tomorrow
    once published.
    Returns list[PriceSlot] in local naive time.
    """
    from homeassistant.util import dt as dt_util
    from datetime import datetime as _dt

    slots = []
    entries = attrs.get("data") or []
    for entry in entries:
        try:
            start = entry.get("start_time")
            end = entry.get("end_time")
            price_val = entry.get("price_per_kwh")
            if start is None or end is None or price_val is None:
                continue
            if isinstance(start, str):
                start = _dt.fromisoformat(start)
            if isinstance(end, str):
                end = _dt.fromisoformat(end)
            if hasattr(start, "tzinfo") and start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if hasattr(end, "tzinfo") and end.tzinfo is not None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            slots.append(PriceSlot(start=start, end=end, price=float(price_val)))
        except Exception as exc:
            _LOGGER.debug("Dynamic pricing: failed to parse EPEX entry %s: %s", entry, exc)
    return slots


def _zonneplan_bare_epex_from_entry(entry: dict) -> float | None:
    """Derive bare EPEX in EUR/kWh from the scaled tax-excluded amount.

    The older *Current electricity tariff* sensor lists the same amount as
    ``electricity_price_excl_tax``.
    """
    excl = entry.get("price_tax_excluded")
    amount = excl.get("amount") if isinstance(excl, dict) else entry.get("electricity_price_excl_tax")
    if amount is not None and not isinstance(amount, bool):
        try:
            price_excl = float(amount) / 10_000_000
            if math.isfinite(price_excl):
                return zonneplan_bare_epex(price_excl)
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _parse_zonneplan_slots(
    attrs: dict, *, include_bare_epex: bool = False
) -> list:
    """Shared Zonneplan forecast parser for import and single-pass export curves."""
    from homeassistant.util import dt as dt_util

    if attrs.get("unit_of_measurement", "€/kWh") not in ("€/kWh", "EUR/kWh"):
        return []
    entries = attrs.get("forecast")
    if not isinstance(entries, (list, tuple)):
        return []

    slots = {}
    for entry in entries:
        try:
            start = entry.get("start_date") or entry.get("datetime")
            if isinstance(start, str):
                start = datetime.fromisoformat(start)
            if not isinstance(start, datetime):
                continue
            if "price_tax_included" in entry:
                amount = entry["price_tax_included"]["amount"]
                end = entry.get("end_date")
                if isinstance(end, str):
                    end = datetime.fromisoformat(end)
                if not isinstance(end, datetime):
                    continue
            else:
                amount = entry["electricity_price"]
                # Add elapsed time in UTC across daylight-saving changes.
                end = dt_util.as_utc(start) + timedelta(hours=1) if start.tzinfo else start + timedelta(hours=1)
            if isinstance(amount, bool):
                continue
            price = float(amount) / 10_000_000
            if not math.isfinite(price) or end <= start:
                continue
            if start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if end.tzinfo is not None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            # The shared planner uses naive local times. Omit intervals it
            # cannot represent during a clock rollback rather than inventing
            # a negative duration.
            if end <= start:
                continue
            slot = PriceSlot(start, end, price)
            if include_bare_epex:
                slots[(start, end)] = (slot, _zonneplan_bare_epex_from_entry(entry))
            else:
                slots[(start, end)] = slot
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
            _LOGGER.debug("Dynamic pricing: invalid Zonneplan forecast entry %s: %s", entry, exc)
    key_fn = (lambda item: item[0].start) if include_bare_epex else (lambda slot: slot.start)
    return sorted(slots.values(), key=key_fn)


def parse_zonneplan_prices(attrs: dict) -> list:
    """Parse zonneplan_one hourly, quarter-hourly and legacy forecasts.

    Forecast amounts are tax-inclusive EUR/kWh multiplied by 10,000,000;
    the sensor state is already EUR/kWh and must not be scaled again.
    Modern entries have explicit start_date/end_date. Legacy electricity_price
    entries are hourly, with only datetime/start_date. Never bridge missing
    intervals by inferring an end from the next available price.
    """
    return _parse_zonneplan_slots(attrs)


def parse_zonneplan_export_slots(attrs: dict) -> list[tuple[PriceSlot, float | None]]:
    """Parse Zonneplan forecast entries in a single pass for export pricing.

    Returns ``(PriceSlot, bare_epex)`` pairs sorted by start time, where
    ``PriceSlot.price`` is the tax-inclusive rate and ``bare_epex`` is derived
    from the tax-excluded amount, or ``None`` when that amount is unavailable.
    """
    return _parse_zonneplan_slots(attrs, include_bare_epex=True)


def zonneplan_bare_epex(price_tax_excluded: float) -> float:
    """Derive the bare EPEX day-ahead price in EUR/kWh from Zonneplan's tax-excluded price.

    Zonneplan's ``price_tax_excluded`` attribute excludes government energy tax
    but includes 21% VAT and the €0.02/kWh purchase fee (inkoopvergoeding):
        price_tax_excluded = 1.21 * EPEX + 0.02
    So bare EPEX is:
        EPEX = (price_tax_excluded - 0.02) / 1.21
    """
    return (price_tax_excluded - ZONNEPLAN_EXPORT_BONUS_FIXED_EUR_PER_KWH) / (
        1 + ZONNEPLAN_VAT_RATE
    )


def zonneplan_export_price(bare_epex: float, start: datetime, *, sun_bonus: bool) -> float:
    """What Zonneplan pays per exported kWh from 2027, in EUR/kWh without VAT.

    The sun bonus refunds the purchase fee, without its VAT, and adds 10% while
    EPEX plus that fee is positive. Until 2030 the law sets a minimum of half the
    bare import price; Zonneplan does not apply it at negative market prices.
    """
    with_fee = bare_epex + ZONNEPLAN_EXPORT_BONUS_FIXED_EUR_PER_KWH / (1 + ZONNEPLAN_VAT_RATE)
    price = bare_epex
    if sun_bonus:
        price = with_fee * (1 + ZONNEPLAN_EXPORT_BONUS_RATE) if with_fee > 0 else with_fee
    if start < DUTCH_MINIMUM_EXPORT_END_DATE and bare_epex >= 0:
        price = max(price, with_fee * DUTCH_MINIMUM_EXPORT_SHARE)
    return price


def budget_thuis_export_slots(slots: list[PriceSlot], *, solar: bool) -> list[PriceSlot]:
    """Price bare day-ahead slots the way Budget Thuis pays export from 2027.

    It settles per hour, so the quarters of an hour all get its average. Solar
    export within the month's fixed hours adds 30% of that price, counted over
    at most EUR 0.20 and not at a price of 0 or less; battery export never does.
    """
    hours: dict[datetime, list[PriceSlot]] = {}
    for slot in slots:
        hour = slot.start.replace(minute=0, second=0, microsecond=0)
        hours.setdefault(hour, []).append(slot)
    result = []
    for hour, members in hours.items():
        price = sum(slot.price for slot in members) / len(members)
        first, end = BUDGET_THUIS_EXPORT_BONUS_HOURS[hour.month]
        if (
            solar
            and price > 0
            and hour >= DUTCH_NET_METERING_END_DATE
            and first <= hour.hour < end
        ):
            price += BUDGET_THUIS_EXPORT_BONUS_RATE * min(
                price, BUDGET_THUIS_EXPORT_BONUS_PRICE_CAP
            )
        result.extend(slot._replace(price=price) for slot in members)
    return result


def parse_frank_energie_prices(attrs: dict) -> list:
    """Parse the Frank Energie ``prices`` attribute.

    Expected format:
        prices: [{"from": "2026-09-28T10:00:00+00:00",
                  "till": "2026-09-28T10:15:00+00:00",
                  "price": 0.245}, ...]
    Prices are tax-inclusive major currency/kWh and are not rescaled. Slots may
    be hourly or 15-minute. Returns list[PriceSlot] in local naive time,
    sorted and deduplicated.
    """
    from homeassistant.util import dt as dt_util

    entries = attrs.get("prices")
    if not isinstance(entries, (list, tuple)):
        return []

    slots = {}
    for entry in entries:
        try:
            start = entry["from"]
            end = entry["till"]
            if isinstance(start, str):
                start = datetime.fromisoformat(start)
            if isinstance(end, str):
                end = datetime.fromisoformat(end)
            if not isinstance(start, datetime) or not isinstance(end, datetime):
                continue
            amount = entry["price"]
            if isinstance(amount, bool):
                continue
            price = float(amount)
            if not math.isfinite(price):
                continue
            if start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if end.tzinfo is not None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            if end <= start:
                continue
            slots[(start, end)] = PriceSlot(start, end, price)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
            _LOGGER.debug("Dynamic pricing: invalid Frank Energie entry %s: %s", entry, exc)
    return sorted(slots.values(), key=lambda slot: slot.start)


def parse_energyzero_prices(response: dict) -> list:
    """Parse ``energyzero.get_energy_prices`` response data into local slots.

    Expected response:
        {"prices": [{"start": "2026-10-28T00:00:00+02:00",
                     "end": "2026-10-28T01:00:00+02:00",
                     "price": 0.245, "timestamp": "2026-10-28T00:00:00+02:00"}]}

    The service returns tax-inclusive EUR/kWh prices with explicit interval
    boundaries. ``timestamp`` is informational; the parser uses ``start`` and
    ``end``. Its response is shared by the import and export price curves.
    """
    from homeassistant.util import dt as dt_util

    entries = response.get("prices") if isinstance(response, dict) else None
    if not isinstance(entries, (list, tuple)):
        return []

    slots = {}
    for entry in entries:
        try:
            start = entry.get("start")
            end = entry.get("end")
            amount = entry.get("price")
            if start is None or end is None or amount is None or isinstance(amount, bool):
                continue
            if isinstance(start, str):
                start = datetime.fromisoformat(start)
            if isinstance(end, str):
                end = datetime.fromisoformat(end)
            if not isinstance(start, datetime) or not isinstance(end, datetime):
                continue
            price = float(amount)
            if not math.isfinite(price):
                continue
            if start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            if end.tzinfo is not None:
                end = dt_util.as_local(end).replace(tzinfo=None)
            if end <= start:
                continue
            slots[(start, end)] = PriceSlot(start, end, price)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
            _LOGGER.debug("Dynamic pricing: invalid EnergyZero price entry %s: %s", entry, exc)
    return sorted(slots.values(), key=lambda slot: slot.start)


def parse_entsoe_prices(attrs: dict) -> list:
    """Parse ENTSO-e Transparency Platform prices (HA jaapp integration).

    Expected attributes:
        prices_today / prices_tomorrow:
            [{"time": "2026-05-13 00:00:00+02:00", "price": 0.26027}, ...]
    Slots may be hourly or 15-minute. Each slot's end is inferred from the
    next slot's start time; the last slot inherits the previous delta and
    falls back to 60 minutes when only one entry exists.
    Returns list[PriceSlot] in local naive time, in chronological order.
    """
    from homeassistant.util import dt as dt_util
    from datetime import datetime as _dt, timedelta as _td

    raw = []
    for key in ("prices_today", "prices_tomorrow"):
        entries = attrs.get(key) or []
        for entry in entries:
            try:
                start = entry.get("time")
                price_val = entry.get("price")
                if start is None or price_val is None:
                    continue
                if isinstance(start, str):
                    start = _dt.fromisoformat(start)
                if hasattr(start, "tzinfo") and start.tzinfo is not None:
                    start = dt_util.as_local(start).replace(tzinfo=None)
                raw.append((start, float(price_val)))
            except Exception as exc:
                _LOGGER.debug("Dynamic pricing: failed to parse ENTSO-e entry %s: %s", entry, exc)

    if not raw:
        return []

    raw.sort(key=lambda x: x[0])
    slots = []
    for i, (start, price) in enumerate(raw):
        if i + 1 < len(raw):
            end = raw[i + 1][0]
        elif i > 0:
            end = start + (raw[i][0] - raw[i - 1][0])
        else:
            end = start + _td(hours=1)
        slots.append(PriceSlot(start=start, end=end, price=price))
    return slots


def parse_be_electricity_prices(attrs: dict) -> list:
    """Parse BE Electricity Prices (renaudallard/homeassistant_be_electricity_prices).

    Its ``current_price`` sensor carries every slot of today and tomorrow, at
    the grid the contract settles on (hourly or quarter-hourly), for every kind
    of contract including time-of-use ones such as ENGIE Empower Flextime:
        today / tomorrow:
            [{"start": "2026-10-30T00:00:00+01:00", "energy": ..., "network": ...,
              "taxes": ..., "all_in": 0.2913}, ...]
    The all-in figure is what a household pays, so it is the one used. The
    ``injection_price`` sensor exposes the same arrays with an ``injection``
    key, so pointing the export curve at it works too. Each slot ends where the
    next one starts; the last inherits the previous length (60 min if alone).
    ``tomorrow`` is empty until the supplier's card covers it.
    Returns list[PriceSlot] in local naive time, in chronological order.
    """
    from homeassistant.util import dt as dt_util
    from datetime import datetime as _dt, timedelta as _td

    raw = []
    for key in ("today", "tomorrow"):
        entries = attrs.get(key) or []
        if isinstance(entries, str):
            continue
        for entry in entries:
            try:
                start = entry.get("start")
                price_val = entry.get("all_in")
                if price_val is None:
                    price_val = entry.get("price", entry.get("injection"))
                if start is None or price_val is None:
                    continue
                if isinstance(start, str):
                    start = _dt.fromisoformat(start)
                if getattr(start, "tzinfo", None) is not None:
                    start = dt_util.as_local(start).replace(tzinfo=None)
                raw.append((start, float(price_val)))
            except Exception as exc:
                _LOGGER.debug("Dynamic pricing: failed to parse BE electricity entry %s: %s", entry, exc)

    if not raw:
        return []
    raw.sort(key=lambda x: x[0])
    slots = []
    for i, (start, price) in enumerate(raw):
        if i + 1 < len(raw):
            end = raw[i + 1][0]
        elif i > 0:
            end = start + (raw[i][0] - raw[i - 1][0])
        else:
            end = start + _td(hours=1)
        slots.append(PriceSlot(start=start, end=end, price=price))
    return slots


def parse_tibber_prices(prices_by_home: dict) -> list:
    """Parse the response of the ``tibber.get_prices`` service.

    Unlike the other providers, Tibber prices are not exposed as sensor
    attributes — they come from the ``tibber.get_prices`` service response:
        {"<home name>": [{"start_time": "2026-06-11T00:00:00.000+02:00",
                          "price": 0.3561}, ...]}
    Slots are typically 15-minute. Each slot's end is inferred from the next
    slot's start; the last slot inherits the previous delta (falling back to
    15 minutes). Tomorrow's slots are appended by Tibber after ~13:00.
    Returns list[PriceSlot] in local naive time, chronologically sorted.
    """
    from homeassistant.util import dt as dt_util
    from datetime import datetime as _dt, timedelta as _td

    if not prices_by_home:
        return []

    # Single home is the common case; pick it. With multiple homes Tibber keys
    # each by name and there is no configured selection, so use the first and
    # warn rather than merging conflicting timelines.
    home_names = list(prices_by_home.keys())
    if len(home_names) > 1:
        _LOGGER.warning(
            "Dynamic pricing: Tibber returned %d homes %s — using '%s'",
            len(home_names), home_names, home_names[0],
        )
    entries = prices_by_home.get(home_names[0]) or []

    raw = []
    for entry in entries:
        try:
            start = entry.get("start_time")
            price_val = entry.get("price")
            if start is None or price_val is None:
                continue
            if isinstance(start, str):
                start = _dt.fromisoformat(start)
            if hasattr(start, "tzinfo") and start.tzinfo is not None:
                start = dt_util.as_local(start).replace(tzinfo=None)
            raw.append((start, float(price_val)))
        except Exception as exc:
            _LOGGER.debug("Dynamic pricing: failed to parse Tibber entry %s: %s", entry, exc)

    if not raw:
        return []

    raw.sort(key=lambda x: x[0])
    slots = []
    for i, (start, price) in enumerate(raw):
        if i + 1 < len(raw):
            end = raw[i + 1][0]
        elif i > 0:
            end = start + (raw[i][0] - raw[i - 1][0])
        else:
            end = start + _td(minutes=15)
        slots.append(PriceSlot(start=start, end=end, price=price))
    return slots


def calculate_charging_hours_needed(deficit_kwh: float, max_contracted_power: float, max_charge_capacity: float) -> float:
    """Calculate how many hours of charging are needed to cover deficit.

    Uses the effective charge power: min(ICP limit, total battery charge capacity).
    If ICP > battery capacity, the batteries are the bottleneck and using ICP alone
    would underestimate the number of hours needed.
    """
    effective_power_kw = min(max_contracted_power, max_charge_capacity) / 1000.0
    if effective_power_kw <= 0:
        return 1.0  # Fallback: at least 1 hour if no power info available
    hours = deficit_kwh / (effective_power_kw * CHARGE_EFFICIENCY)
    return math.ceil(hours * 2) / 2  # Round up to nearest 0.5h


def calculate_exact_charging_hours_needed(
    energy_kwh: float,
    max_contracted_power: float,
    max_charge_capacity: float,
) -> float:
    """Return unrounded charging time for an explicit battery-energy target.

    Opportunistic charging may use 15-minute prices, so rounding every request
    to a half-hour would select unnecessary intervals.  Runtime SOC enforcement
    remains authoritative when the final physical slot is longer than needed.
    """
    effective_power_kw = min(max_contracted_power, max_charge_capacity) / 1000.0
    if energy_kwh <= 0 or effective_power_kw <= 0:
        return 0.0
    return energy_kwh / (effective_power_kw * CHARGE_EFFICIENCY)


def fleet_charge_power_kw(
    batteries: list[tuple[float, float]],
    energy_kwh: float,
) -> float | None:
    """Average power at which the fleet charges ``energy_kwh``, or None if unknown.

    ``batteries`` holds ``(room_kwh, charge_power_kw)`` per battery. A slot is
    sized with one fleet power, but a battery that is full stops charging: two
    2.4 kW batteries with 4.25 and 7.18 kWh of room charge at 4.8 kW until the
    first is full and at 2.4 kW after that. Filling both takes as long as the
    slower one alone, 7.18 / 2.4 h, so the fleet averages 11.43 / (7.18 / 2.4)
    = 3.82 kW, not 4.8. Sized at 4.8 kW the slots end with the slower battery
    short. A charge that ends before any battery is full keeps the summed
    power. The charge efficiency scales energy and time alike and cancels.
    """
    charging = sorted(
        (room / power, power)
        for room, power in batteries
        if math.isfinite(room) and math.isfinite(power) and room > 1e-9 and power > 1e-9
    )
    if not charging:
        return None
    rate = sum(power for _full_after, power in charging)
    energy = min(max(0.0, energy_kwh), sum(full_after * power for full_after, power in charging))
    if energy <= 1e-9:
        return rate
    stored = 0.0
    elapsed = 0.0
    for full_after, power in charging:
        step = (full_after - elapsed) * rate
        if stored + step >= energy - 1e-9:
            elapsed += (energy - stored) / rate
            break
        stored += step
        elapsed = full_after
        rate -= power
    return energy / elapsed if elapsed > 0.0 else None


def room_after_drain_kwh(
    batteries: list[tuple[float, float, float]],
    energy_kwh: float,
) -> list[float]:
    """Room each battery has once the fleet has drained to store ``energy_kwh``.

    ``batteries`` holds ``(room_kwh, full_room_kwh, capacity_kwh)``, the full
    room being floor to ceiling. Energy beyond the room now fits only after the
    batteries discharge; each is assumed to lose the same SOC points, which
    keeps an uneven fleet uneven (never sized above its summed power).
    """
    rooms = [max(0.0, room) for room, _full, _cap in batteries]
    fulls = [max(room, full) for room, (_r, full, _cap) in zip(rooms, batteries)]
    drain = max(0.0, min(energy_kwh, sum(fulls)) - sum(rooms))
    open_ = [i for i, (_r, _f, cap) in enumerate(batteries) if cap > 0.0 and rooms[i] < fulls[i]]
    while drain > 1e-9 and open_:
        capacity = sum(batteries[i][2] for i in open_)
        step = min(
            [drain / capacity]
            + [(fulls[i] - rooms[i]) / batteries[i][2] for i in open_]
        )
        for i in open_:
            added = step * batteries[i][2]
            rooms[i] += added
            drain -= added
        open_ = [i for i in open_ if rooms[i] < fulls[i] - 1e-9]
    return rooms


def calculate_planned_grid_charge_kwh(
    deficit_kwh: float,
    battery_headroom_kwh: float,
) -> float:
    """Return the grid energy to schedule, capped by battery headroom.

    The predictive deficit describes how much energy the household is missing,
    but a small or nearly-full battery may not be able to store all of it.
    """
    deficit = max(0.0, deficit_kwh)
    headroom = max(0.0, battery_headroom_kwh)
    return min(headroom, deficit)


def net_of_load_carried_by_grid(
    planned_kwh: float,
    charge_power_kw: float,
    load_kw: float,
    charge_efficiency: float = CHARGE_EFFICIENCY,
) -> float:
    """Battery energy to store when the grid feeds the house during the charge.

    The scalar deficit counts the house load in the charge window as battery
    drain, but the grid carries it while the battery charges (#785). The
    charge stops once stored energy plus carried load reach the deficit:
    ``stored + load * t = planned`` with ``stored = rate * t``.
    """
    planned = max(0.0, planned_kwh)
    rate = max(0.0, charge_power_kw) * max(0.0, charge_efficiency)
    load = max(0.0, load_kw)
    if rate <= 0.0 or load <= 0.0:
        return planned
    return planned * rate / (rate + load)


def schedule_price_summary(
    slots: list,
    effective_power_kw: float,
    slot_energy_targets_kwh: dict | None = None,
) -> tuple[float, float]:
    """Return ``(average_price, estimated_cost)`` for selected slots.

    When per-slot battery energy is known, cost and average are weighted by
    it: slots without energy contribute nothing, and the cost pays for the
    grid energy, i.e. the battery energy plus charging losses (#715).
    Without it, each slot is assumed to run at full power for its whole
    duration.
    """
    if not slots:
        return 0.0, 0.0
    plain_average = sum(slot.price for slot in slots) / len(slots)
    targets = slot_energy_targets_kwh or {}
    if not targets:
        power_kw = max(0.0, effective_power_kw)
        cost = sum(
            slot.price
            * power_kw
            * max(0.0, (slot.end - slot.start).total_seconds() / 3600.0)
            for slot in slots
        )
        return plain_average, cost
    energy = {
        slot: max(0.0, float(targets.get(slot, 0.0) or 0.0)) for slot in slots
    }
    total_kwh = sum(energy.values())
    battery_cost = sum(slot.price * kwh for slot, kwh in energy.items())
    cost = battery_cost / CHARGE_EFFICIENCY
    if total_kwh > 0:
        return battery_cost / total_kwh, cost
    return plain_average, cost


def select_cheapest_blocks(slots: list, hours_needed: float, slot_duration_h: float) -> list:
    """Select cheapest slots using a block strategy for sub-hourly granularity.

    Groups consecutive slots into 1-hour blocks (e.g. 4 × 15-min slots).
    Selects the cheapest block first, then the next cheapest, etc.
    Any remainder hours (e.g. 0.5h) use the cheapest consecutive sub-block
    of the appropriate size from the remaining slots.

    Args:
        slots: list[PriceSlot] already filtered (future + threshold)
        hours_needed: fractional hours of charging needed
        slot_duration_h: duration of each slot in hours (e.g. 0.25 for 15-min)

    Returns:
        Sorted (by start time) list of selected PriceSlot
    """
    if slot_duration_h <= 0:
        # A DST night can leave a 0-minute slot first; never divide by it.
        slot_duration_h = 0.25
    block_size = max(1, round(1.0 / slot_duration_h))  # 4 for 15-min slots
    sorted_slots = sorted(slots, key=lambda s: s.start)
    n = len(sorted_slots)

    full_blocks_needed = int(hours_needed)
    remainder_slots_needed = round((hours_needed - full_blocks_needed) / slot_duration_h)

    def find_cheapest_window(available: list, window_size: int):
        """Return indices (into sorted_slots) of the cheapest time-consecutive window."""
        best_avg = float("inf")
        best_window = None
        for i in range(len(available) - window_size + 1):
            candidate = available[i:i + window_size]
            # Verify slots are time-consecutive (gap <= 1 min tolerance)
            consecutive = all(
                abs((sorted_slots[candidate[j + 1]].start - sorted_slots[candidate[j]].end).total_seconds()) < 60
                for j in range(len(candidate) - 1)
            )
            if not consecutive:
                continue
            avg = sum(sorted_slots[idx].price for idx in candidate) / window_size
            # Prefer lower price; break ties by earlier start time
            if avg < best_avg or (avg == best_avg and best_window is not None and
                    sorted_slots[candidate[0]].start < sorted_slots[best_window[0]].start):
                best_avg = avg
                best_window = list(candidate)
        return best_window

    available = list(range(n))
    selected_indices = []

    # Select full 1-hour blocks
    for block_num in range(full_blocks_needed):
        window = find_cheapest_window(available, block_size)
        if window is None:
            _LOGGER.warning(
                "Dynamic pricing: no consecutive block of %d slots available for block %d/%d, "
                "falling back to cheapest individual slots",
                block_size, block_num + 1, full_blocks_needed
            )
            # Fall back: pick cheapest individual available slots for this block
            by_price = sorted(available, key=lambda i: sorted_slots[i].price)
            take = min(block_size, len(by_price))
            window = by_price[:take]

        selected_indices.extend(window)
        for idx in window:
            available.remove(idx)

    # Select partial block (remainder)
    if remainder_slots_needed > 0 and available:
        window = find_cheapest_window(available, remainder_slots_needed)
        if window is None:
            _LOGGER.warning(
                "Dynamic pricing: no consecutive window of %d slots for remainder, "
                "falling back to cheapest individual slots",
                remainder_slots_needed
            )
            by_price = sorted(available, key=lambda i: sorted_slots[i].price)
            window = by_price[:remainder_slots_needed]
        selected_indices.extend(window)

    hours_accumulated = len(selected_indices) * slot_duration_h
    if hours_accumulated < hours_needed:
        _LOGGER.warning(
            "Dynamic pricing: only %.1fh selected in blocks, needed %.1fh "
            "(threshold may be too low or not enough consecutive slots)",
            hours_accumulated, hours_needed
        )

    _LOGGER.info(
        "Dynamic pricing (block strategy): %d blocks × %d slots + %d remainder slots selected "
        "(%.1fh total, slot_duration=%.2fh)",
        full_blocks_needed, block_size, remainder_slots_needed,
        hours_accumulated, slot_duration_h
    )
    return sorted([sorted_slots[i] for i in selected_indices], key=lambda s: s.start)


def expected_discharge_price(slots: list, hours_needed: float) -> float | None:
    """Average price of the most expensive ``hours_needed`` of the given slots.

    This is the value a stored kWh is expected to realise: energy charged now
    displaces grid import during the priciest part of the slots it can still
    serve.  Pass only slots that start after the charge, or earlier peaks
    justify later charging.

    Symmetry assumption: the discharge window is taken to be as long as the
    charge window. That is an approximation, since discharge rate follows
    household load rather than charge power, but the resulting gate is
    insensitive to it: both sides of the comparison move together when the
    window widens.

    Must be called with the *unfiltered* later slots. The expensive hours are
    by definition above the charge ceiling, so computing this after the
    ``max_price_threshold`` filter would discard exactly the slots it needs.

    Returns None when there is not enough price data to form an estimate.
    """
    if not slots or hours_needed <= 0:
        return None

    by_price = sorted(slots, key=lambda s: s.price, reverse=True)
    total_price = 0.0
    hours = 0.0
    for slot in by_price:
        duration = (slot.end - slot.start).total_seconds() / 3600.0
        if duration <= 0:
            continue
        total_price += slot.price * duration
        hours += duration
        if hours >= hours_needed:
            break

    if hours <= 0:
        return None
    return total_price / hours


def arbitrage_ceiling(
    slots: list,
    hours_needed: float,
    min_arbitrage_margin,
    round_trip_efficiency: float = DEFAULT_ROUND_TRIP_EFFICIENCY,
) -> float | None:
    """Highest charge price that still clears ``min_arbitrage_margin`` per kWh
    when the energy is discharged in ``slots``.

    Returns None when the gate is disabled or when there is no price data to
    estimate the discharge value, in which case the caller falls back to the
    static ceiling alone.

    A margin of zero counts as disabled. A NumberEntity cannot be cleared back
    to "unset" from the UI, so zero has to mean off, otherwise anyone who tried
    the feature would be stuck with a permanently active gate.
    """
    if min_arbitrage_margin is None or min_arbitrage_margin <= 0:
        return None

    expected = expected_discharge_price(slots, hours_needed)
    if expected is None:
        _LOGGER.warning(
            "Dynamic pricing: arbitrage margin enabled but no price data to "
            "estimate discharge value, skipping the margin check"
        )
        return None

    ceiling = expected * round_trip_efficiency - min_arbitrage_margin
    _LOGGER.info(
        "Dynamic pricing: arbitrage ceiling %.4f "
        "(expected discharge %.4f x efficiency %.2f - margin %.4f)",
        ceiling, expected, round_trip_efficiency, min_arbitrage_margin,
    )
    return ceiling


def slot_arbitrage_ceilings(
    slots: list,
    min_arbitrage_margin,
    round_trip_efficiency: float = DEFAULT_ROUND_TRIP_EFFICIENCY,
) -> dict | None:
    """Arbitrage ceiling per charge slot, keyed by ``slot.start``.

    Each slot of stored energy is paired with one later slot whose import it
    displaces (#662): the cheapest charge slots take the priciest later
    slots, and each later slot is sold only once, so the first kWh is valued
    against the evening peak and the seventh against whatever is left. Energy
    can only be sold after it is stored (#649).

    A slot kept by the pairing gets the best value of any later slot as its
    ceiling, which is at or above its own price; a slot left out gets
    ``-inf``. A margin of 0 or None counts only the round-trip losses.
    """
    min_arbitrage_margin = max(0.0, float(min_arbitrage_margin or 0.0))
    ordered = sorted(slots, key=lambda s: s.start)

    def value(slot) -> float:
        return slot.price * round_trip_efficiency - min_arbitrage_margin

    # Max-profit buy-low-sell-high with the undo trick: selling at a slot
    # pushes its value back so a later, better slot can take the sale over.
    # ponytail: one unit per slot whatever its length; a horizon mixing
    # 15-min and hourly slots weighs an hour like a quarter. Weight by
    # duration if mixed providers matter.
    heap: list[tuple[float, int, bool, object]] = []
    bought = set()
    for index, slot in enumerate(ordered):
        if heap and heap[0][0] <= value(slot):
            _, _, is_buy, other = heapq.heappop(heap)
            if is_buy:
                bought.add(other.start)
            heapq.heappush(heap, (value(slot), 2 * index, False, slot))
        heapq.heappush(heap, (slot.price, 2 * index + 1, True, slot))

    ceilings = {}
    best_later = float("-inf")
    for slot in reversed(ordered):
        ceilings[slot.start] = best_later if slot.start in bought else float("-inf")
        if slot.price <= 0:
            # Stored energy that cost nothing (or paid) never loses to an import.
            ceilings[slot.start] = max(ceilings[slot.start], 0.0)
        best_later = max(best_later, value(slot))
    return ceilings


def effective_charge_ceilings(
    slots: list,
    max_price_threshold,
    min_arbitrage_margin=None,
    round_trip_efficiency: float = DEFAULT_ROUND_TRIP_EFFICIENCY,
    now=None,
) -> tuple[dict | None, float | None]:
    """Return ``(slot_ceilings, reported_arbitrage_ceiling)``.

    ``slot_ceilings`` maps ``slot.start`` to the stricter of the static and the
    slot's own arbitrage ceiling, and is None only without price data (callers
    then use the static ``max_price_threshold`` alone). Pass it to
    ``select_cheapest_hours`` / the chronological planner next to the static
    threshold.

    ``reported_arbitrage_ceiling`` is for notifications: the highest finite
    arbitrage ceiling of any remaining slot, i.e. no slot is allowed above it.
    It is None without price data or when no slot has an arbitrage value. It
    constrains nothing when the static ceiling is lower, so callers that explain
    a decision must compare the two.

    ``slots`` must be the unfiltered horizon: the expensive hours the arbitrage
    estimate needs are by definition above the static ceiling.
    """
    if now is None:
        now = local_now()
    future_slots = [s for s in slots if s.end > now]

    min_arbitrage_margin = max(0.0, float(min_arbitrage_margin or 0.0))
    arb = slot_arbitrage_ceilings(
        future_slots, min_arbitrage_margin, round_trip_efficiency
    )
    if not future_slots:
        _LOGGER.warning(
            "Dynamic pricing: no price data to estimate the discharge value, "
            "skipping the per-slot arbitrage ceilings"
        )
        return None, None
    finite = [c for c in arb.values() if c != float("-inf")]
    reported = max(finite) if finite else None
    _LOGGER.info(
        "Dynamic pricing: per-slot arbitrage ceilings, highest %s "
        "(efficiency %.2f, margin %.4f)",
        "none" if reported is None else f"{reported:.4f}",
        round_trip_efficiency, min_arbitrage_margin,
    )
    if max_price_threshold is not None:
        arb = {k: min(v, max_price_threshold) for k, v in arb.items()}
    return arb, reported


def select_cheapest_hours(
    slots: list,
    hours_needed: float,
    max_price_threshold,
    now=None,
    slot_ceilings=None,
) -> list:
    """Filter slots by max_price_threshold, sort by price, return cheapest N.

    For sub-hourly granularity (e.g. 15-min slots) dispatches to
    select_cheapest_blocks to avoid scattered fragmented charging windows.

    Args:
        slots: list[PriceSlot] available in next 24h
        hours_needed: fractional hours of charging needed
        max_price_threshold: optional price ceiling (None disables filtering)
        now: evaluation instant, defaults to the wall clock
        slot_ceilings: optional per-slot ceilings from
            ``effective_charge_ceilings`` (the arbitrage gate); a slot missing
            from the mapping is limited by ``max_price_threshold`` alone

    Returns:
        Sorted (by start time) list of selected PriceSlot
    """
    if now is None:
        now = local_now()

    # Remove past slots
    future_slots = [s for s in slots if s.end > now]

    # Apply price threshold filter
    if max_price_threshold is not None:
        future_slots = [s for s in future_slots if s.price <= max_price_threshold]
        _LOGGER.info(
            "Dynamic pricing: %d slots after price threshold filter (max=%.3f)",
            len(future_slots), max_price_threshold
        )
    if slot_ceilings is not None:
        future_slots = [
            s for s in future_slots
            if s.price <= slot_ceilings.get(s.start, float("inf"))
        ]

    if not future_slots:
        _LOGGER.warning("Dynamic pricing: no slots available after filtering")
        return []

    # Dispatch to block strategy for sub-hourly granularity
    future_slots = [s for s in future_slots if s.end > s.start]
    if not future_slots:
        _LOGGER.warning("Dynamic pricing: no slots available after filtering")
        return []
    slot_duration_h = (future_slots[0].end - future_slots[0].start).total_seconds() / 3600.0
    if slot_duration_h < 0.9:
        return select_cheapest_blocks(future_slots, hours_needed, slot_duration_h)

    # Hourly slots: sort by price, accumulate until hours_needed is met
    sorted_slots = sorted(future_slots, key=lambda s: (s.price, s.start))

    selected = []
    hours_accumulated = 0.0
    for slot in sorted_slots:
        # Only the part still ahead can charge: a slot already running at
        # hh:40 offers 20 minutes, not the hour (as in
        # select_cheapest_slots_by_duration).
        slot_duration = max(
            0.0, (slot.end - max(slot.start, now)).total_seconds() / 3600.0
        )
        selected.append(slot)
        hours_accumulated += slot_duration
        if hours_accumulated >= hours_needed:
            break

    if hours_accumulated < hours_needed:
        _LOGGER.warning(
            "Dynamic pricing: only %.1fh available, needed %.1fh (threshold may be too low)",
            hours_accumulated, hours_needed
        )

    # Return sorted by start time for chronological execution
    return sorted(selected, key=lambda s: s.start)


def select_cheapest_slots_by_duration(
    slots: list,
    hours_needed: float,
    max_price_threshold,
    now=None,
) -> list:
    """Select the cheapest individual intervals until ``hours_needed`` is met.

    Unlike :func:`select_cheapest_hours`, this intentionally does not group
    sub-hourly intervals into one-hour blocks.  Negative-price opportunities
    must consume the most-negative intervals first at both hourly and 15-minute
    granularity.  The threshold comparison is inclusive.
    """
    if now is None:
        now = local_now()
    if hours_needed <= 0:
        return []

    future_slots = [slot for slot in slots if slot.end > now]
    if max_price_threshold is not None:
        future_slots = [
            slot for slot in future_slots if slot.price <= max_price_threshold
        ]

    selected = []
    accumulated_h = 0.0
    for slot in sorted(future_slots, key=lambda item: (item.price, item.start)):
        # A startup/manual evaluation may run inside the current interval.  Only
        # its remaining time can contribute energy toward the SOC target.
        effective_start = max(slot.start, now)
        duration_h = (slot.end - effective_start).total_seconds() / 3600.0
        if duration_h <= 0:
            continue
        selected.append(slot)
        accumulated_h += duration_h
        if accumulated_h >= hours_needed:
            break
    return sorted(selected, key=lambda item: item.start)


# The learned safety margin: how far the day's first solar forecast fell
# short of the sun that came, over the last days.
SOLAR_MARGIN_HISTORY_DAYS = 14
# The margin reads the last usable days of that history only: with all 14 a
# bad week held it for two. The rest is kept so that a day left out (batteries
# full, a late first forecast) does not send it back to the default.
SOLAR_MARGIN_WINDOW_DAYS = 7
SOLAR_MARGIN_MIN_DAYS = 7
SOLAR_MARGIN_PERCENTILE = 0.80
SOLAR_MARGIN_MAX_PCT = 50.0
SOLAR_MARGIN_MIN_FORECAST_KWH = 1.0
SOLAR_MARGIN_MAX_CURTAILED_H = 0.5


def solar_forecast_shortfalls(history) -> list[float]:
    """The % each usable day of ``history`` fell short of its forecast (0 when
    it did not), for its last ``SOLAR_MARGIN_HISTORY_DAYS`` records.

    A day is left out when its forecast was not a whole-day one (``full``),
    was too small to compare, no sun was measured at all (no telemetry is not
    a 100 % miss) or the batteries were full for a while: curtailed sun is not
    a forecast error.
    """
    out = []
    for record in list(history or ())[-SOLAR_MARGIN_HISTORY_DAYS:]:
        try:
            forecast = float(record["forecast_kwh"])
            actual = float(record["actual_kwh"])
            curtailed = float(record.get("curtailed_h") or 0.0)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if (
            not record.get("full")
            or not (math.isfinite(forecast) and math.isfinite(actual))
            or forecast < SOLAR_MARGIN_MIN_FORECAST_KWH
            or actual <= 0.0
            or curtailed >= SOLAR_MARGIN_MAX_CURTAILED_H
        ):
            continue
        out.append(max(0.0, (forecast - actual) / forecast * 100.0))
    return out


def learned_solar_margin_pct(history) -> float | None:
    """The safety margin the last days ask for: the 80th percentile of the
    forecast's shortfall over the last ``SOLAR_MARGIN_WINDOW_DAYS`` usable days,
    a whole % up to 50. None with too few of them.

    A percentile, not the mean: the margin is there for the days the forecast
    misses, and the mean leaves half of them uncovered.
    """
    shortfalls = sorted(solar_forecast_shortfalls(history)[-SOLAR_MARGIN_WINDOW_DAYS:])
    if len(shortfalls) < SOLAR_MARGIN_MIN_DAYS:
        return None
    position = SOLAR_MARGIN_PERCENTILE * (len(shortfalls) - 1)
    low = int(position)
    high = min(low + 1, len(shortfalls) - 1)
    value = shortfalls[low] + (shortfalls[high] - shortfalls[low]) * (position - low)
    return float(round(min(SOLAR_MARGIN_MAX_PCT, value)))


def refresh_solar_safety_margin(controller) -> None:
    """Set the safety margin the controller plans with, and where it is from.

    A stored value is used as given. Without one the learned margin applies,
    and the default only while there are too few days to learn from.

    ``_solar_headroom_margin_pct`` never follows the learned value: the room
    kept before negative-price hours covers sun *above* the forecast, which a
    forecast that falls short does not ask for.
    """
    data = getattr(getattr(controller, "config_entry", None), "data", None) or {}
    stored = data.get(CONF_PREDICTIVE_SAFETY_MARGIN_PCT)
    tracker = getattr(controller, "_consumption_tracker", None)
    learned = learned_solar_margin_pct(getattr(tracker, "_solar_forecast_history", None))
    controller._predictive_safety_margin_learned_pct = learned
    if stored is not None:
        value, source = stored, "configured"
    elif learned is not None:
        value, source = learned, "measured"
    else:
        value, source = DEFAULT_PREDICTIVE_SAFETY_MARGIN_PCT, "default"
    controller._predictive_safety_margin_pct = value
    controller._predictive_safety_margin_source = source
    controller._solar_headroom_margin_pct = (
        stored if stored is not None else DEFAULT_PREDICTIVE_SAFETY_MARGIN_PCT
    )


def solar_safety_margin_kwh(pct, solar_kwh) -> float:
    """The safety margin in kWh: ``pct`` % of ``solar_kwh``.

    ``solar_kwh`` is the forecast sun the caller plans against. No usable sun
    (None, not finite, <= 0) or no usable % means no margin.
    """
    try:
        pct = float(pct or 0.0)
        sun = float(solar_kwh)
    except (TypeError, ValueError):
        return 0.0
    if not (math.isfinite(pct) and math.isfinite(sun)) or pct <= 0.0 or sun <= 0.0:
        return 0.0
    return pct / 100.0 * sun
