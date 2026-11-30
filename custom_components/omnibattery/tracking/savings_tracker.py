"""Cost of the day with and without the battery.

Every control cycle the grid meter (``g``, positive = importing) and the
batteries' AC power (``b``, positive = discharging) give the meter the house
would have had with no battery: ``h = g + b``. Both are priced with the buy and
sell price of the moment; the difference is what the battery saved.

With a solar production sensor there is a third world, the house with neither
panels nor battery (``h`` plus the production), and the difference between it
and ``h`` is what the panels saved.

The AC port is the boundary, so the battery's own losses are already inside
(it takes more than it gives back), and panels wired to a battery count as part
of it: "without the battery" is also without them.

Under hourly net settlement (Spain's "balance neto horario") the meter is
settled per civil hour: what was imported and exported inside the hour cancels
out and only the net is bought or sold. Each world is then priced on its net
energy of the hour, not instant by instant.

Not the bill: no fixed term, no taxes the price source leaves out, no saving on
contracted power.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.helpers.storage import Store

from ..const import DOMAIN, PRICE_INTEGRATION_TD20, PRICE_INTEGRATION_TIBBER
from ..infra.clock import local_now
from ..control.residual_load import _battery_ac_power_w as battery_ac_power_w

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# No entry_id in the key: the running total must survive deleting and adding
# the integration again, which gives the entry a new id.
STORE_KEY = f"{DOMAIN}.savings"
STORE_VERSION = 1
# The control loop samples every few seconds; the file is written this often.
_SAVE_EVERY_S = 300.0
# Two samples further apart than this are a gap (restart, dead meter), not an
# interval: nothing is known about the power in between.
_MAX_INTERVAL_S = 60.0


def has_price_source(controller: Any) -> bool:
    """Whether a price is configured: a sensor, or a provider that needs none."""
    return bool(getattr(controller, "price_sensor", None)) or getattr(
        controller, "price_integration_type", None
    ) in (PRICE_INTEGRATION_TD20, PRICE_INTEGRATION_TIBBER)


class TradePrices(NamedTuple):
    """Prices of the moment, in currency/kWh."""

    buy: float
    # Zonneplan pays its sun bonus for solar export only, so what the battery
    # adds to the export is worth less than what the panels export.
    sell_solar: float
    sell_battery: float


@dataclass
class Tally:
    """Money of a period.

    ``without - paid`` equals the four battery lines, ``bare - without`` the
    two solar ones.
    """

    paid: float = 0.0
    without: float = 0.0
    # With neither panels nor battery. Equal to ``without`` with no solar sensor.
    bare: float = 0.0
    # Battery discharge that replaced grid import (+).
    home_cover: float = 0.0
    # Battery discharge that went out to the grid (+).
    grid_sale: float = 0.0
    # Battery charge that was imported (-).
    grid_charge: float = 0.0
    # Battery charge that would have been exported: the sale given up (-).
    stored_sun: float = 0.0
    # Production the house used: import the panels avoided (+).
    solar_self: float = 0.0
    # Production the house did not need: what it sells for with no battery (+).
    solar_export: float = 0.0

    @property
    def saving(self) -> float:
        """What the battery saved."""
        return self.without - self.paid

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


def interval_tally(
    grid_prev_w: float,
    grid_curr_w: float,
    battery_prev_w: float,
    battery_curr_w: float,
    hours: float,
    prices: TradePrices,
    solar_prev_w: float = 0.0,
    solar_curr_w: float = 0.0,
) -> Tally:
    """Price one interval in every world: real, no battery, and no panels either."""
    imp, exp = split_energy(grid_prev_w, grid_curr_w, hours)
    imp_wo, exp_wo = split_energy(
        grid_prev_w + battery_prev_w, grid_curr_w + battery_curr_w, hours
    )
    less_import = imp_wo - imp
    more_export = exp - exp_wo
    tally = Tally(
        paid=imp * prices.buy
        - min(exp, exp_wo) * prices.sell_solar
        - max(more_export, 0.0) * prices.sell_battery,
        without=imp_wo * prices.buy - exp_wo * prices.sell_solar,
    )
    if less_import >= 0:
        tally.home_cover = less_import * prices.buy
    else:
        tally.grid_charge = less_import * prices.buy
    if more_export >= 0:
        tally.grid_sale = more_export * prices.sell_battery
    else:
        tally.stored_sun = more_export * prices.sell_solar
    imp_bare, exp_bare = split_energy(
        grid_prev_w + battery_prev_w + solar_prev_w,
        grid_curr_w + battery_curr_w + solar_curr_w,
        hours,
    )
    tally.bare = imp_bare * prices.buy - exp_bare * prices.sell_solar
    tally.solar_self = (imp_bare - imp_wo) * prices.buy
    tally.solar_export = (exp_wo - exp_bare) * prices.sell_solar
    return tally


@dataclass
class _NetHour:
    """The civil hour in progress under hourly net balance.

    Not stored: after a restart the part already booked stays as it was and
    the rest of the hour nets on its own.
    """

    start: datetime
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
    ) -> Tally:
        """Add one interval (mean powers) and return what it changes in the hour's money."""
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
        settled = interval_tally(grid, grid, battery, battery, 1.0, mean, solar, solar)
        delta = settled.minus(self.booked or Tally())
        self.booked = settled
        return delta


class SavingsTracker:
    """Running cost of today and of all time, with and without the battery."""

    def __init__(self, hass: HomeAssistant, controller: Any) -> None:
        self._hass = hass
        self._controller = controller
        self._store: Store = Store(hass, STORE_VERSION, STORE_KEY)
        self.today = Tally()
        self.total = Tally()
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
        # monotonic, grid W, battery W, solar W
        self._last: tuple[float, float, float, float] | None = None
        self._prices: TradePrices | None = None
        self._prices_quarter: datetime | None = None
        self._last_save_mono = monotonic()
        self._net_hour: _NetHour | None = None
        # Hourly settlement: True/False once decided, None while nobody has.
        # Its own setting, not the Hourly Net Balance control: that one is
        # switched off for part of the day by people whose meter still nets.
        self.net_balance_setting: bool | None = None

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
        self.since = data.get("since")
        setting = data.get("net_balance")
        self.net_balance_setting = setting if isinstance(setting, bool) else None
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
            "net_balance": self.net_balance_setting,
            "total": asdict(self.total),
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
        """Prices of the moment, read once per quarter hour (no price changes faster)."""
        quarter = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
        if quarter != self._prices_quarter or self._prices is None:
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
        """
        total = 0.0
        partial = False
        for coordinator in getattr(self._controller, "coordinators", ()):
            power = battery_ac_power_w(coordinator)
            if power is None:
                partial = True
            else:
                total += power
        return total, partial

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
        """Whether the meter is settled per hour.

        Undecided, it turns on for good the first time the Hourly Net Balance
        control is seen on: whoever uses that control has such a meter.
        """
        if self.net_balance_setting is None and getattr(
            self._controller, "hourly_balance_enabled", False
        ):
            self.net_balance_setting = True
        return bool(self.net_balance_setting)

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
        grid_w = ctrl._apply_meter_transform(self._hass.states.get(ctrl.consumption_sensor))
        prices = self._current_prices(now)
        if grid_w is None or prices is None:
            self._last = None
            return
        battery_w, partial = self._battery_power_w()
        solar_w = self._solar_w()
        if solar_w is None:
            # No production reading (many inverters go unavailable at night):
            # only the panels' share pauses, the battery's is still counted.
            solar_w = 0.0
            partial = True
        mono = monotonic()
        last, self._last = self._last, (mono, grid_w, battery_w, solar_w)
        if last is None:
            return
        seconds = mono - last[0]
        if not 0 < seconds <= _MAX_INTERVAL_S:
            return
        if self.net_balance:
            hour = now.replace(minute=0, second=0, microsecond=0)
            if self._net_hour is None or self._net_hour.start != hour:
                self._net_hour = _NetHour(hour)
            tally = self._net_hour.add(
                (last[1] + grid_w) / 2.0,
                (last[2] + battery_w) / 2.0,
                (last[3] + solar_w) / 2.0,
                seconds,
                prices,
            )
        else:
            self._net_hour = None
            tally = interval_tally(
                last[1], grid_w, last[2], battery_w, seconds / 3600.0, prices, last[3], solar_w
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
        elapsed = ((now or local_now()) - self.today_started).total_seconds()
        return max(0.0, elapsed - self.covered_s) / 3600.0
