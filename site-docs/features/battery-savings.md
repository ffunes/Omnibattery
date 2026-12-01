# How much are the battery and the panels saving me?

The **Savings today** card shows what the battery and the panels saved you today. It comes from comparing what today's electricity cost with what the same day would have cost with no battery and, when you have a solar production sensor, with no panels either. The running totals since the count began are the figures to set against what the installation cost you.

## Do I need it?

**Use it if** you have a price source configured and want to know what the battery and Omnibattery's decisions are worth in money.

**You do not need it** to operate Omnibattery. The figures are informative; nothing in the control reads them.

## Before you start

- A price source must be configured (a price sensor, Tibber, or the 2.0TD tariff). Without one the card and its entities do not exist.
- This is not your bill. It leaves out the fixed term, any tax your price source does not include, and what peak shaving saves on contracted power.

## How to enable it

It is automatic once a price source is configured. The panels' share appears when a solar production sensor is configured too.

## What you will see

The card is in the Overview tab, where it takes the place of *SOC · today* (the daily operation chart already draws the SOC), and the same figures are entities you can use in automations and statistics.

| Figure | Entity | Meaning |
|---|---|---|
| Paid | **Cost Today** | Grid import at the buy price, minus export at the sell price. |
| Without battery | **Cost Today Without Battery** | The same sum with the battery's power added back to the meter. |
| Without panels or battery | **Cost Today Without Solar or Battery** | The house's whole consumption bought from the grid. |
| Battery saving | **Battery Savings Today** | *Without battery* minus *Paid*. |
| Panels saving | **Solar Savings Today** | *Without panels or battery* minus *Without battery*. |
| Since… | **Total Battery Savings**, **Total Solar Savings** | Each saving added up since the count began. |
| By month | **Savings This Month** | Battery plus panels in the current calendar month; its `months` attribute lists every month since the count began. |

Open **By month** in the card to see each calendar month's saving and what the month cost.

Four lines add up exactly to the battery's saving:

| Line | When | Amount |
|---|---|---|
| Battery covering the house | The battery discharges and the house would have imported | + kWh × buy price |
| Battery sold to the grid | The battery discharges into an export | + kWh × sell price |
| Grid charging | The battery charges and the meter imports | − kWh × buy price |
| Sun stored (sale given up) | The battery charges with power that would have been exported | − kWh × sell price |

Two lines add up to the panels' saving:

| Line | When | Amount |
|---|---|---|
| Sun used by the house | Production the house consumes | + kWh × buy price |
| Surplus sold | Production the house does not need | + kWh × sell price |

The panels are credited with selling their whole surplus. When the battery stores part of it, the sale given up is the battery's *Sun stored* line, so the two savings can be added without counting anything twice.

### How it is calculated

Every control cycle Omnibattery reads the grid meter and the batteries' power at their AC port. Meter plus battery power is what the meter would have read with no battery. Both are priced at the buy and sell price of the moment.

- **Losses are included.** The battery is measured at its AC port, so it takes more than it gives back.
- **Panels wired to a battery count as part of it.** "Without battery" is also without those panels, and their production counts as the battery's saving, not the panels'.
- **Devices the grid sensor does not see count too.** The power of an excluded device with *Consumption is included in home consumption sensor* unticked is added to the meter reading, also while its *Enabled* switch is off. What the battery or the panels give it is a purchase avoided, not a sale.
- **Sell price.** With no export price configured, export is valued at the buy price, the same rule the planner uses. The card says so.
- **Hourly net balance.** With [Hourly net balance](hourly-net-balance.md) on, import and export inside the same civil hour cancel out and only the hour's net is bought or sold, as your meter is settled. Every figure is then worked out on each hour's net energy, so the figures of the hour in progress can go down as well as up. Turn it on if your contract is settled that way, as in Spain; otherwise every instant is priced on its own and the cost comes out too high.
- **A single day can mislead.** Energy bought today and used tomorrow is a cost today and a saving tomorrow. The running total is the figure to trust.
- **Holding the battery has no line of its own.** An idle battery does not move the meter at that moment; the effect shows later, when the discharge lands in a dearer hour, and is inside the total.

## If it does not work

- **The card does not appear.** No price source is configured, or nothing has been counted yet since the restart.
- **"h without data today".** Time with no price, no meter reading, or Home Assistant stopped is not counted in any figure. While only the solar sensor has no reading, the panels' share pauses and the rest is still counted.
- **A battery is unreachable.** Its share is left out until it returns, so the saving is understated for that time.
