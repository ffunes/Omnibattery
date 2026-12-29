"""Cost of the day with and without the battery.

Every control cycle the grid meter (``g``, positive = importing) and the
batteries' AC power (``b``, positive = discharging) give the meter the house
would have had with no battery: ``h = g + b``. Both are priced with the buy and
sell price of the moment.

The battery's saving is booked when it discharges, not when it charges. A
charge adds its cost (the import it took, the sale of sun it gave up) to the
money inside the battery and books nothing. A discharge of ``q`` kWh takes the
share ``q / E`` of that money out (``E``: energy stored, SOC x capacity) and
books what the energy was worth minus that cost. So over any stretch, the
saving is "without battery" minus "paid" plus what went into the battery.

With a solar production sensor there is a third world, the house with neither
panels nor battery (``h`` plus the production), and the difference between it
and ``h`` is what the panels saved.

The AC port is the boundary, so the battery's own losses are already inside
(the port pays for more than ``E`` gains, and ``E`` loses more than the port
gives back: both raise the cost per stored kWh), and panels wired to a battery
count as part of it: "without the battery" is also without them.

With Hourly Net Balance on (Spain's "balance neto horario") the meter is
settled per civil hour: what was imported and exported inside the hour cancels
out and only the net is bought or sold. Each world is then priced on its net
energy of the hour, not instant by instant.

Not the bill: no fixed term, no taxes the price source leaves out, no saving on
contracted power.
"""
from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..const import (
    DOMAIN,
    PRICE_INTEGRATION_FIXED_TARIFF,
    PRICE_INTEGRATION_TD20,
    PRICE_INTEGRATION_TIBBER,
)
from ..infra.clock import local_now
from ..control.residual_load import _battery_ac_power_w as battery_ac_power_w
from ..pricing.engine import _counts_towards_fleet_energy

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# No entry_id in the key: the running total must survive deleting and adding
# the integration again, which gives the entry a new id.
STORE_KEY = f"{DOMAIN}.savings"
STORE_VERSION = 1
DIRECTIONAL_STORE_KEY = f"{DOMAIN}.directional_energy"
DIRECTIONAL_STORE_VERSION = 1
DIRECTIONAL_FLOW_KEYS = (
    "grid_to_battery",
    "solar_to_battery",
    "battery_to_home",
    "battery_to_grid",
)
# The control loop samples every few seconds; the file is written this often.
_SAVE_EVERY_S = 300.0
# Two samples further apart than this are a gap (restart, dead meter), not an
# interval: nothing is known about the power in between.
_MAX_INTERVAL_S = 60.0
# The prices are read again on every sample this long after a quarter begins.
_PRICE_SETTLE_S = 120.0


def _utc_offset(local: datetime) -> timedelta:
    """The UTC offset of a naive Home Assistant local time.

    ``fold`` tells the repeated hour of the autumn change apart, as
    ``local_now()`` keeps it from the aware time it came from.
    """
    offset = local.replace(tzinfo=dt_util.get_default_time_zone()).utcoffset()
    return offset if offset is not None else timedelta(0)


def _real_seconds(start: datetime, end: datetime) -> float:
    """Seconds between two naive local times, across a daylight-saving change.

    Plain subtraction of naive times counts the wall clock: 1 h too many on
    the spring day, 1 h too few on the autumn day.
    """
    return (
        end.replace(tzinfo=timezone.utc) - _utc_offset(end)
        - (start.replace(tzinfo=timezone.utc) - _utc_offset(start))
    ).total_seconds()


class _Charge(NamedTuple):
    """What one battery holds, as it reports it."""

    soc: float
    capacity_kwh: float

    @property
    def kwh(self) -> float:
        return self.capacity_kwh * self.soc / 100.0


def _positive(value: Any, *, or_zero: bool = False) -> float | None:
    """``value`` as a finite number above 0 (or 0 itself), else None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or (number == 0 and not or_zero):
        return None
    return number


def has_price_source(controller: Any) -> bool:
    """Whether a price is configured: a sensor, or a provider that needs none."""
    return bool(getattr(controller, "price_sensor", None)) or getattr(
        controller, "price_integration_type", None
    ) in (PRICE_INTEGRATION_TD20, PRICE_INTEGRATION_TIBBER, PRICE_INTEGRATION_FIXED_TARIFF)


class TradePrices(NamedTuple):
    """Prices of the moment, in currency/kWh."""

    buy: float
    sell_solar: float
    sell_battery: float


@dataclass
class Tally:
    """Money of a period.

    The four battery lines add up to the saving, which is ``without - paid``
    plus what went into the battery in the period. ``bare - without`` equals
    the two solar lines.
    """

    paid: float = 0.0
    without: float = 0.0
    # With neither panels nor battery. Equal to ``without`` with no solar sensor.
    bare: float = 0.0
    # Battery discharge that replaced grid import, minus what that energy cost.
    home_cover: float = 0.0
    # Battery discharge that went out to the grid, minus what that energy cost.
    grid_sale: float = 0.0
    # Battery charge that was imported (-). Only in totals from before the
    # saving was booked at discharge: a charge now goes into the battery.
    grid_charge: float = 0.0
    # Battery charge that would have been exported, the sale given up (-).
    # Same: only in older totals.
    stored_sun: float = 0.0
    # Production the house used: import the panels avoided (+).
    solar_self: float = 0.0
    # Production the house did not need: what it sells for with no battery (+).
    solar_export: float = 0.0

    @property
    def saving(self) -> float:
        """What the battery saved: the sum of its lines.

        Equal to ``without - paid`` in totals from before the saving was booked
        at discharge, so they carry on without a jump.
        """
        return self.home_cover + self.grid_sale + self.grid_charge + self.stored_sun

    @property
    def solar_saving(self) -> float:
        """What the panels saved.

        The sum of its two lines, not ``bare - without``: totals stored before
        the panels were told apart have a ``without`` and no ``bare``.
        """
        return self.solar_self + self.solar_export

    def add(self, other: Tally) -> None:
        for field in fields(self):
            setattr(self, field.name, getattr(self, field.name) + getattr(other, field.name))

    def minus(self, other: Tally) -> Tally:
        return Tally(
            **{f.name: getattr(self, f.name) - getattr(other, f.name) for f in fields(self)}
        )

    @classmethod
    def from_dict(cls, data: Any) -> Tally:
        tally = cls()
        if isinstance(data, dict):
            for field in fields(cls):
                try:
                    setattr(tally, field.name, float(data.get(field.name, 0.0)))
                except (TypeError, ValueError):
                    pass
        return tally


def split_energy(prev_w: float, curr_w: float, hours: float) -> tuple[float, float]:
    """Import and export kWh of one interval (trapezoid, split at a zero crossing)."""
    if (prev_w >= 0) == (curr_w >= 0):
        kwh = (prev_w + curr_w) / 2000.0 * hours
        return (kwh, 0.0) if kwh >= 0 else (0.0, -kwh)
    first_h = hours * abs(prev_w) / (abs(prev_w) + abs(curr_w))
    first = prev_w / 2000.0 * first_h
    second = curr_w / 2000.0 * (hours - first_h)
    return max(first, 0.0) + max(second, 0.0), max(-first, 0.0) + max(-second, 0.0)


class DirectionalEnergy(NamedTuple):
    """Four directional battery flows over an interval (kWh) or instant (W)."""

    grid_to_battery: float
    solar_to_battery: float
    battery_to_home: float
    battery_to_grid: float


def _directional_flows(
    imp: float, exp: float, imp_wo: float, exp_wo: float
) -> DirectionalEnergy:
    """Derive the four non-negative directional flows from real vs no-battery totals."""
    less_import = imp_wo - imp
    more_export = exp - exp_wo
    return DirectionalEnergy(
        grid_to_battery=max(-less_import, 0.0),
        solar_to_battery=max(-more_export, 0.0),
        battery_to_home=max(less_import, 0.0),
        battery_to_grid=max(more_export, 0.0),
    )


def directional_battery_energy(
    grid_prev_w: float,
    grid_curr_w: float,
    battery_prev_w: float,
    battery_curr_w: float,
    hours: float,
) -> DirectionalEnergy:
    """Split one interval into (grid->battery, solar->battery, battery->home, battery->grid) kWh."""
    imp, exp = split_energy(grid_prev_w, grid_curr_w, hours)
    imp_wo, exp_wo = split_energy(
        grid_prev_w + battery_prev_w, grid_curr_w + battery_curr_w, hours
    )
    return _directional_flows(imp, exp, imp_wo, exp_wo)


def directional_battery_power(grid_w: float, battery_w: float) -> DirectionalEnergy:
    """Split instantaneous grid and battery AC power (W) into four non-negative flows."""
    without_w = grid_w + battery_w
    return _directional_flows(
        max(grid_w, 0.0),
        max(-grid_w, 0.0),
        max(without_w, 0.0),
        max(-without_w, 0.0),
    )


def read_grid_power_w(hass: HomeAssistant, controller: Any) -> float | None:
    """Grid power in watts (+ import, - export) including unmetered loads, or None."""
    # Off-grid mode: no grid; the alternate meter is not a grid reading.
    if getattr(controller, "offgrid_mode_enabled", False):
        return None
    sensor_id = getattr(controller, "consumption_sensor", None)
    if not sensor_id:
        return None
    grid_w = controller._apply_meter_transform(hass.states.get(sensor_id))
    if grid_w is None:
        return None
    loads = getattr(controller, "_external_loads", None)
    if loads is not None:
        grid_w += loads.unmetered_power_w()
    grid_w = float(grid_w)
    return grid_w if math.isfinite(grid_w) else None


def _sum_battery_ac_power_w(
    controller: Any, *, only_fleet: bool
) -> tuple[float, bool]:
    """Sum battery AC power (+ discharging) across coordinators."""
    total = 0.0
    partial = False
    for coordinator in getattr(controller, "coordinators", ()):
        if only_fleet and not _counts_towards_fleet_energy(controller, coordinator):
            continue
        power = battery_ac_power_w(coordinator)
        if power is None or not math.isfinite(power):
            partial = True
        else:
            total += power
    return total, partial


def read_directional_power_w(
    hass: HomeAssistant, controller: Any
) -> DirectionalEnergy | None:
    """Instantaneous directional battery flows in watts, or None when grid is absent."""
    grid_w = read_grid_power_w(hass, controller)
    if grid_w is None:
        return None
    battery_w, _ = _sum_battery_ac_power_w(controller, only_fleet=False)
    return directional_battery_power(grid_w, battery_w)


def interval_tally(
    grid_prev_w: float,
    grid_curr_w: float,
    battery_prev_w: float,
    battery_curr_w: float,
    hours: float,
    prices: TradePrices,
    solar_prev_w: float = 0.0,
    solar_curr_w: float = 0.0,
    in_battery: float = 0.0,
    stored_kwh: float | None = None,
) -> tuple[Tally, float]:
    """Price one interval in every world: real, no battery, and no panels either.

    ``in_battery`` is the money paid for what the batteries hold and
    ``stored_kwh`` the energy they hold, at the start of the interval. Returns
    the interval's money and what the batteries hold after it.
    """
    imp, exp = split_energy(grid_prev_w, grid_curr_w, hours)
    imp_wo, exp_wo = split_energy(
        grid_prev_w + battery_prev_w, grid_curr_w + battery_curr_w, hours
    )
    flows = _directional_flows(imp, exp, imp_wo, exp_wo)
    tally = Tally(
        paid=imp * prices.buy
        - min(exp, exp_wo) * prices.sell_solar
        - flows.battery_to_grid * prices.sell_battery,
        without=imp_wo * prices.buy - exp_wo * prices.sell_solar,
    )
    # A charge is paid for: the import it took and the sale of sun it gave up.
    # Never clamped: a charge at a negative price lowers it.
    in_battery += (
        flows.grid_to_battery * prices.buy
        + flows.solar_to_battery * prices.sell_solar
    )
    home, sale = flows.battery_to_home, flows.battery_to_grid
    out = home + sale
    if out > 0:
        # Unknown or empty store: the discharge takes all the money with it.
        share = min(1.0, out / stored_kwh) if (stored_kwh or 0.0) > 0 else 1.0
        cost = in_battery * share
        in_battery -= cost
        tally.home_cover = home * (prices.buy - cost / out)
        tally.grid_sale = sale * (prices.sell_battery - cost / out)
    imp_bare, exp_bare = split_energy(
        grid_prev_w + battery_prev_w + solar_prev_w,
        grid_curr_w + battery_curr_w + solar_curr_w,
        hours,
    )
    tally.bare = imp_bare * prices.buy - exp_bare * prices.sell_solar
    tally.solar_self = (imp_bare - imp_wo) * prices.buy
    tally.solar_export = (exp_wo - exp_bare) * prices.sell_solar
    return tally, in_battery


@dataclass
class _NetHour:
    """The civil hour in progress under hourly net balance.

    Not stored: after a restart the part already booked stays as it was and
    the rest of the hour nets on its own.
    """

    start: datetime
    # The hour's UTC offset: the autumn change repeats 02:00 with another one,
    # and that second hour is settled on its own.
    offset: timedelta = timedelta(0)
    # What the batteries held when the hour began: money and kWh.
    in_battery: float = 0.0
    stored_kwh: float | None = None
    seconds: float = 0.0
    # Price x seconds, for the hour's time-weighted prices.
    buy_s: float = 0.0
    sell_solar_s: float = 0.0
    sell_battery_s: float = 0.0
    # Net kWh (import positive) of the real meter, with no battery, and with
    # neither panels nor battery.
    net: float = 0.0
    net_without: float = 0.0
    net_bare: float = 0.0
    # What this hour has put into the totals so far.
    booked: Tally | None = None

    def add(
        self, grid_w: float, battery_w: float, solar_w: float, seconds: float, prices: TradePrices
    ) -> tuple[Tally, float]:
        """Add one interval (mean powers); return what it changes in the hour's
        money and what the batteries hold now."""
        self.seconds += seconds
        self.buy_s += prices.buy * seconds
        self.sell_solar_s += prices.sell_solar * seconds
        self.sell_battery_s += prices.sell_battery * seconds
        kwh = seconds / 3_600_000.0
        self.net += grid_w * kwh
        self.net_without += (grid_w + battery_w) * kwh
        self.net_bare += (grid_w + battery_w + solar_w) * kwh
        mean = TradePrices(
            self.buy_s / self.seconds,
            self.sell_solar_s / self.seconds,
            self.sell_battery_s / self.seconds,
        )
        # The hour's net energies as one hour at constant power: the same sum
        # as an interval, on what is left after the hour cancels out.
        grid = self.net * 1000.0
        battery = (self.net_without - self.net) * 1000.0
        solar = (self.net_bare - self.net_without) * 1000.0
        # From the hour's start every time, so an hour that turns from charge
        # to discharge puts the battery's money back where it was.
        settled, in_battery = interval_tally(
            grid, grid, battery, battery, 1.0, mean, solar, solar,
            self.in_battery, self.stored_kwh,
        )
        delta = settled.minus(self.booked or Tally())
        self.booked = settled
        return delta, in_battery


class SavingsTracker:
    """Running cost of today and of all time, with and without the battery."""

    def __init__(self, hass: HomeAssistant, controller: Any) -> None:
        self._hass = hass
        self._controller = controller
        self._store: Store = Store(hass, STORE_VERSION, STORE_KEY)
        self.today = Tally()
        self.total = Tally()
        # Money paid for what the batteries hold: charges add to it, discharges
        # take their share out. 0 when first counted: what was inside then was
        # paid for in the old cash count, or before any count.
        self.in_battery = 0.0
        # Each battery's charge at the last counted sample, by device key. After
        # a pause it tells what moved while nothing was counted, and it stands
        # in for a reading that is missing for a moment.
        self._charges: dict[str, _Charge] = {}
        # Nothing was counted since those charges (restart, no price, no meter).
        self._after_pause = True
        # Calendar months, "YYYY-MM" -> Tally, kept for good: the month by
        # month figures are what a payback sum is made of.
        self.months: dict[str, Tally] = {}
        self.today_date: str | None = None
        # When today's count began: midnight, or the first sample of a day the
        # tracker started in.
        self.today_started: datetime | None = None
        self.since: str | None = None
        self.covered_s = 0.0
        # Counted with a battery left out because it was unreachable.
        self.partial_s = 0.0
        # monotonic, grid W, battery W, solar W, charge per battery
        self._last: tuple[float, float, float, float, dict[str, _Charge]] | None = None
        self._prices: TradePrices | None = None
        self._prices_quarter: datetime | None = None
        self._last_save_mono = monotonic()
        self._net_hour: _NetHour | None = None

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def async_load(self) -> None:
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001 - a bad file must not stop setup
            _LOGGER.exception("Could not load the savings totals")
            return
        if not isinstance(data, dict):
            return
        self.total = Tally.from_dict(data.get("total"))
        try:
            self.in_battery = float(data.get("in_battery") or 0.0)
        except (TypeError, ValueError):
            self.in_battery = 0.0
        charges = data.get("charges")
        if isinstance(charges, dict):
            for key, value in charges.items():
                try:
                    self._charges[str(key)] = _Charge(float(value[0]), float(value[1]))
                except (IndexError, KeyError, TypeError, ValueError):
                    pass
        self.since = data.get("since")
        months = data.get("months")
        if isinstance(months, dict):
            self.months = {str(key): Tally.from_dict(value) for key, value in months.items()}
        elif self.since:
            # A total stored before the months were kept: it belongs to the
            # month the count began in (those builds lived for one day).
            self.months = {str(self.since)[:7]: Tally.from_dict(data.get("total"))}
        if data.get("today_date") == local_now().date().isoformat():
            self.today = Tally.from_dict(data.get("today"))
            self.today_date = data["today_date"]
            self.covered_s = float(data.get("covered_s") or 0.0)
            self.partial_s = float(data.get("partial_s") or 0.0)
            try:
                self.today_started = datetime.fromisoformat(data["today_started"])
            except (KeyError, TypeError, ValueError):
                self.today_started = None

    def _data(self) -> dict:
        return {
            "since": self.since,
            "total": asdict(self.total),
            # Written with the total: the two move together.
            "in_battery": self.in_battery,
            "charges": {key: list(charge) for key, charge in self._charges.items()},
            "months": {key: asdict(tally) for key, tally in self.months.items()},
            "today_date": self.today_date,
            "today_started": self.today_started.isoformat() if self.today_started else None,
            "today": asdict(self.today),
            "covered_s": round(self.covered_s, 1),
            "partial_s": round(self.partial_s, 1),
        }

    async def async_save(self) -> None:
        await self._store.async_save(self._data())

    # ------------------------------------------------------------------
    # Sampling
    # ------------------------------------------------------------------

    def _current_prices(self, now: datetime) -> TradePrices | None:
        """Prices of the moment, read once per quarter hour (no price changes faster).

        Read on every sample in the first minutes of a quarter too: a price
        sensor's state can turn a little after the quarter begins, and the
        first read would otherwise keep the old price for the whole quarter.
        """
        quarter = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
        if (
            quarter != self._prices_quarter
            or self._prices is None
            or (now - quarter).total_seconds() < _PRICE_SETTLE_S
        ):
            self._prices_quarter = quarter
            try:
                prices = self._controller._pricing_mgr.current_trade_prices()
                self._prices = TradePrices(*prices) if prices else None
            except Exception:  # noqa: BLE001 - a price fault must not break control
                _LOGGER.debug("Prices for the savings count unavailable", exc_info=True)
                self._prices = None
        return self._prices

    def _battery_power_w(self) -> tuple[float, bool]:
        """Fleet AC power (+ discharging) and whether a battery had to be left out.

        An unreachable battery keeps its last reading for ever; counting it would
        book a saving that is not happening. A battery with its own panels and
        no AC reading is left out too: its cell power is the sun, not the port.
        A battery the plan leaves out (read-only, #823) is part of the house:
        its trades are in both worlds and cancel out of the saving.
        """
        return _sum_battery_ac_power_w(self._controller, only_fleet=True)

    def _read_charges(self) -> dict[str, _Charge]:
        """Charge of the batteries the saving counts, by device key.

        The same batteries as the power. Not the System Stored Energy sensor:
        that one counts observed batteries too. An unreachable battery keeps its
        last reading (its data is never cleared): what it held is still paid for.
        A SOC or capacity missing for a moment is the last counted one; a
        battery that never reported them is left out.
        """
        charges = {}
        for coordinator in getattr(self._controller, "coordinators", ()):
            if not _counts_towards_fleet_energy(self._controller, coordinator):
                continue
            key = str(getattr(coordinator, "device_key", None) or id(coordinator))
            data = coordinator.data or {}
            capacity = _positive(
                getattr(coordinator, "battery_capacity_kwh", 0) or data.get("battery_total_energy")
            )
            soc = _positive(data.get("battery_soc"), or_zero=True)
            known = self._charges.get(key)
            if known is not None:
                soc = known.soc if soc is None else soc
                capacity = capacity or known.capacity_kwh
            if soc is not None and capacity:
                charges[key] = _Charge(soc, capacity)
        return charges

    def _follow_uncounted_energy(self, charges: dict[str, _Charge]) -> None:
        """Move the battery's money with energy that moved during a pause.

        A charge while nothing was counted (no price, no meter, Home Assistant
        stopped) is never booked, yet the battery holds it: the next discharge
        would spread the old money over more kWh and book too much saving. The
        uncounted energy takes the cost per kWh of what was inside; a discharge
        takes its share out the same way.

        Only a change of SOC is energy: a corrected capacity counts on both
        sides. A SOC of 0 where there was charge is as likely a battery still
        starting up as an empty one, so ``charges`` keeps the last one there:
        an empty battery's money goes out with its next discharge.
        """
        before = after = 0.0
        for key, charge in charges.items():
            known = self._charges.get(key)
            if known is not None and charge.soc <= 0 < known.soc:
                charge = charges[key] = charge._replace(soc=known.soc)
            after += charge.kwh
            # A battery seen for the first time: nothing is known to have moved.
            before += charge.kwh if known is None else charge._replace(soc=known.soc).kwh
        if before <= 0 or after == before:
            return
        moved = self.in_battery * (after / before - 1.0)
        self.in_battery += moved
        hour = self._net_hour
        if hour is not None:
            # The hour in progress is settled from its start every time, so the
            # start moves: what the hour has netted so far stays.
            hour.in_battery += moved
            if hour.stored_kwh is not None:
                hour.stored_kwh = max(0.0, hour.stored_kwh + after - before)

    @property
    def has_solar(self) -> bool:
        """Whether the panels can be told apart: a production sensor is configured."""
        return bool(getattr(self._controller, "solar_production_sensor", None))

    def _solar_w(self) -> float | None:
        """Production of the panels on the house side, in watts; 0 with no sensor,
        None when the sensor has no usable reading.

        Panels wired to a battery are not here: they are behind its AC port and
        count as part of the battery.
        """
        if not self.has_solar:
            return 0.0
        ctrl = self._controller
        power_kw = ctrl._consumption_tracker._read_power_kw(ctrl.solar_production_sensor)
        return None if power_kw is None else max(0.0, power_kw) * 1000.0

    @property
    def net_balance(self) -> bool:
        """Whether the meter is settled per hour (Hourly Net Balance is on)."""
        return bool(getattr(self._controller, "hourly_balance_enabled", False))

    def sample(self, now: datetime | None = None) -> None:
        """Book the interval since the last sample. Called every control cycle."""
        now = now or local_now()
        today = now.date().isoformat()
        if self.today_date != today:
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            # A count already running rolls over at midnight; a fresh one
            # starts now, so the hours before it are not "without data".
            self.today_started = midnight if self.today_date is not None else now
            self.today = Tally()
            self.today_date = today
            self.covered_s = 0.0
            self.partial_s = 0.0
        ctrl = self._controller
        grid_w = read_grid_power_w(self._hass, ctrl)
        prices = self._current_prices(now)
        if grid_w is None or prices is None:
            self._last = None
            self._after_pause = True
            if getattr(ctrl, "offgrid_mode_enabled", False):
                # No grid: what goes in is own sun, with no sale given up.
                self._charges = self._read_charges()
            return
        battery_w, partial = self._battery_power_w()
        solar_w = self._solar_w()
        if solar_w is None:
            # No production reading (many inverters go unavailable at night):
            # only the panels' share pauses, the battery's is still counted.
            solar_w = 0.0
            partial = True
        mono = monotonic()
        last, self._last = self._last, (mono, grid_w, battery_w, solar_w, self._read_charges())
        if last is None:
            return
        seconds = mono - last[0]
        if not 0 < seconds <= _MAX_INTERVAL_S:
            self._after_pause = True
            return
        charges = last[4]
        if self._after_pause:
            self._follow_uncounted_energy(charges)
            self._after_pause = False
        self._charges = self._last[4]
        stored_kwh = sum(charge.kwh for charge in charges.values()) if charges else None
        if self.net_balance:
            hour = now.replace(minute=0, second=0, microsecond=0)
            offset = _utc_offset(now)
            if (
                self._net_hour is None
                or self._net_hour.start != hour
                or self._net_hour.offset != offset
            ):
                self._net_hour = _NetHour(hour, offset, self.in_battery, stored_kwh)
            tally, self.in_battery = self._net_hour.add(
                (last[1] + grid_w) / 2.0,
                (last[2] + battery_w) / 2.0,
                (last[3] + solar_w) / 2.0,
                seconds,
                prices,
            )
        else:
            self._net_hour = None
            tally, self.in_battery = interval_tally(
                last[1], grid_w, last[2], battery_w, seconds / 3600.0, prices, last[3], solar_w,
                self.in_battery, stored_kwh,
            )
        self.today.add(tally)
        self.total.add(tally)
        self.months.setdefault(today[:7], Tally()).add(tally)
        self.covered_s += seconds
        if partial:
            self.partial_s += seconds
        if self.since is None:
            self.since = today
        # Not a delayed save on every sample: each call would push the write
        # back, and the file would only be written on a clean shutdown.
        if mono - self._last_save_mono >= _SAVE_EVERY_S:
            self._last_save_mono = mono
            self._store.async_delay_save(self._data, 0)

    def hours_without_data(self, now: datetime | None = None) -> float:
        """Hours of today that could not be counted (no price, no meter, restart)."""
        if self.today_started is None:
            return 0.0
        elapsed = _real_seconds(self.today_started, now or local_now())
        return max(0.0, elapsed - self.covered_s) / 3600.0


class DirectionalEnergyTracker:
    """Cumulative directional battery energy (kWh) for Home Assistant's Energy dashboard.

    Always integrates the per-interval physical flows across all batteries
    (including observed/read-only units), without needing a price source or
    applying Hourly Net Balance.
    """

    def __init__(self, hass: HomeAssistant, controller: Any) -> None:
        self._hass = hass
        self._controller = controller
        self._store: Store = Store(
            hass, DIRECTIONAL_STORE_VERSION, DIRECTIONAL_STORE_KEY
        )
        self.totals: dict[str, float] = {key: 0.0 for key in DIRECTIONAL_FLOW_KEYS}
        # monotonic, grid W, battery W
        self._last: tuple[float, float, float] | None = None
        self._last_save_mono = monotonic()

    async def async_load(self) -> None:
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001 - a bad file must not stop setup
            _LOGGER.exception("Could not load directional battery energy totals")
            return
        if not isinstance(data, dict):
            return
        for key in DIRECTIONAL_FLOW_KEYS:
            try:
                value = float(data[key])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(value) and value >= 0.0:
                self.totals[key] = value

    def _data(self) -> dict[str, float]:
        return dict(self.totals)

    async def async_save(self) -> None:
        await self._store.async_save(self._data())

    def sample(self) -> None:
        """Accumulate the interval since the last sample. Called every control cycle."""
        ctrl = self._controller
        grid_w = read_grid_power_w(self._hass, ctrl)
        if grid_w is None:
            self._last = None
            return
        battery_w, _ = _sum_battery_ac_power_w(ctrl, only_fleet=False)
        mono = monotonic()
        last, self._last = self._last, (mono, grid_w, battery_w)
        if last is None:
            return
        seconds = mono - last[0]
        if not 0 < seconds <= _MAX_INTERVAL_S:
            return
        flows = directional_battery_energy(
            last[1], grid_w, last[2], battery_w, seconds / 3600.0
        )
        for key, kwh in zip(DIRECTIONAL_FLOW_KEYS, flows):
            self.totals[key] += kwh
        if mono - self._last_save_mono >= _SAVE_EVERY_S:
            self._last_save_mono = mono
            self._store.async_delay_save(self._data, 0)
