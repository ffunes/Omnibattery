# How much are the battery and the panels saving me?

The **Savings today** card shows what the battery and the panels saved you today. The costs compare what today's electricity cost with what the same day would have cost with no battery and, when you have a solar production sensor, with no panels either. The battery's saving is booked when it uses its energy: what that energy was worth minus what it cost to store. The running totals since the count began are the figures to set against what the installation cost you.

## Do I need it?

**Use it if** you have a price source configured and want to know what the battery and Omnibattery's decisions are worth in money.

**You do not need it** to operate Omnibattery. The figures are informative; nothing in the control reads them.

## Before you start

- A price source must be configured (a price sensor, Tibber, the 2.0TD tariff, or a fixed tariff by time bands). Without one the card and its entities do not exist.
- This is not your bill. It leaves out the fixed term, any tax your price source does not include, and what peak shaving saves on contracted power.

## How to enable it

It is automatic once a price source is configured. The panels' share appears when a solar production sensor is configured too.

## What you will see

The card is in the Overview tab, where it takes the place of *SOC · today* (the daily operation chart already draws the SOC), and the same figures are entities you can use in automations and statistics.

| Figure | Entity | Meaning |
|---|---|---|
| You have paid / earned | **Cost Today** | Grid import at the buy price, minus export at the sell price. |
| Without battery you would have paid / earned | **Cost Today Without Battery** | The same sum with the battery's power added back to the meter. |
| Without panels or battery you would have paid / earned | **Cost Today Without Solar or Battery** | The house's whole consumption bought from the grid. |
| Battery saving | **Battery Savings Today** | What the battery's discharges were worth, minus what that energy cost to store. |
| Panels saving | **Solar Savings Today** | The cost without panels or battery minus the cost without battery. |
| Since… | **Total Battery Savings**, **Total Solar Savings** | Each saving added up since the count began. |
| By month | **Savings This Month** | Battery plus panels in the current calendar month; its `months` attribute lists every month since the count began. |

A negative cost means you earned money: the card says *You have earned* and shows the amount without a minus sign.

Open **By month** in the card to see each calendar month's saving and what the month cost.

Two lines add up exactly to the battery's saving:

| Line | When | Amount |
|---|---|---|
| Battery covering the house | The battery discharges and the house would have imported | kWh × buy price − what that energy cost |
| Battery sold to the grid | The battery discharges into an export | kWh × sell price − what that energy cost |

Selling below what the energy cost makes the second line negative.

Two lines add up to the panels' saving:

| Line | When | Amount |
|---|---|---|
| Sun used by the house | Production the house consumes | + kWh × buy price |
| Surplus sold | Production the house does not need | + kWh × sell price |

In the Netherlands a third line, **of which tax**, shows under each saving: the part of it that is energy tax you did not pay. It is there with a Zonneplan price sensor, whose forecast carries the tax per slot, and for any other supplier once you set **Energy Tax per kWh (NL)** (the energy tax per kWh with VAT, from your contract). The slider only appears when Home Assistant's country is the Netherlands. It matters most for sun you keep: from 1 January 2027 export is paid without energy tax, so each kWh of sun the house or the battery uses instead of exporting saves the whole tax. A battery charged from the grid pays the tax going in and saves it going out, so its tax part stays near 0.

Under the totals, **Still in the battery** shows what the energy inside cost and has not been used yet. A night charge raises it; the next day's use takes it out and books it against what that energy was worth.

The panels are credited with selling their whole surplus. When the battery stores part of it, the sale given up is what that energy costs when it goes into the battery, so the two savings can be added without counting anything twice.

### How it is calculated

Every control cycle Omnibattery reads the grid meter and the batteries' power at their AC port. Meter plus battery power is what the meter would have read with no battery. Both are priced at the buy and sell price of the moment.

- **Losses are included.** The battery is measured at its AC port, so it takes more than it gives back. Losses, and the power a battery draws while idle, make the energy inside more expensive.
- **Panels wired to a battery count as part of it.** "Without battery" is also without those panels, and their production counts as the battery's saving, not the panels'.
- **Devices the grid sensor does not see count too.** The power of an excluded device with *Consumption is included in home consumption sensor* unticked is added to the meter reading, also while its *Enabled* switch is off; so is a [managed EV charger](../configuration/ev-chargers.md) marked as outside the grid meter. What the battery or the panels give it is a purchase avoided, not a sale.
- **Sell price.** With no export price configured, export is valued at the buy price. The card says so. With Zonneplan, Home Assistant raises a notice until you pick an export price sensor: net metering ends on 1 January 2027, and from then on the buy price values export far too high here. The Dynamic Pricing plan is different: without an export price it values export at 0.
- **Hourly net balance.** With [Hourly net balance](hourly-net-balance.md) on, import and export inside the same civil hour cancel out and only the hour's net is bought or sold, as your meter is settled. Every figure is then worked out on each hour's net energy, so the figures of the hour in progress can go down as well as up. Turn it on if your contract is settled that way, as in Spain; otherwise every instant is priced on its own and the cost comes out too high.
- **Charging books nothing; using the energy does.** What a charge costs (the import at the buy price, the sun at the sale given up) goes into the battery. Each discharge takes out its share, the kWh it delivers over the energy stored (SOC × capacity of the batteries Omnibattery controls), and books the energy's value minus that share. So a day that only charges shows *Paid* above *Without battery* and a saving of 0: on a single day the battery's saving is *Without battery* minus *Paid*, plus the money that went into the battery that day less what came out. The money still inside is the `in_battery` attribute of **Total Battery Savings**.
- **Energy that moves while nothing is counted.** A charge or discharge while there is no price, no meter reading or Home Assistant is stopped is not booked, but the battery's SOC still changes. The money inside is then scaled to the new energy, at the cost per kWh of what was inside, so the next discharge is not booked too high.
- **What was inside when the count began costs nothing.** It was paid for before the count, or counted already, so the first discharges come out slightly in favour, once.
- **Batteries with their own panels.** Their sun goes in at no cost: its production already counts as the battery's saving.
- **Holding the battery has no line of its own.** An idle battery does not move the meter at that moment; the effect shows later, when the discharge lands in a more expensive hour, and is inside the total.

## If it does not work

- **The card does not appear.** No price source is configured, or nothing has been counted yet since the restart.
- **"h without data today".** Time with no price, no meter reading, or Home Assistant stopped is not counted in any figure. While only the solar sensor has no reading, the panels' share pauses and the rest is still counted.
- **A battery is unreachable.** Its share is left out until it returns, so the saving is understated for that time.
