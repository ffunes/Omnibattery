# How much is the battery saving me?

The **Cost today** card compares what today's electricity cost with what the same day would have cost with no battery. The running total since the count began tells you how much of the installation has paid for itself.

## Do I need it?

**Use it if** you have a price source configured and want to know what the battery and Omnibattery's decisions are worth in money.

**You do not need it** to operate Omnibattery. The figures are informative; nothing in the control reads them.

## Before you start

- A price source must be configured (a price sensor, Tibber, or the 2.0TD tariff). Without one the card and its entities do not exist.
- This is not your bill. It leaves out the fixed term, any tax your price source does not include, and what peak shaving saves on contracted power.

## How to enable it

It is automatic once a price source is configured. Optionally, set **Installation Cost** on the Omnibattery System device to see the share already paid back.

## What you will see

The card is in the Overview tab, where it takes the place of *SOC · today* (the daily operation chart already draws the SOC), and the same figures are entities you can use in automations and statistics.

| Figure | Entity | Meaning |
|---|---|---|
| Paid | **Cost Today** | Grid import at the buy price, minus export at the sell price. |
| Without battery | **Cost Today Without Battery** | The same sum with the battery's power added back to the meter. |
| Saved | **Savings Today** | The difference between the two. |
| Since… | **Total Savings** | The difference added up since the count began. |

Below the three figures, four lines add up exactly to the saving:

| Line | When | Amount |
|---|---|---|
| Battery covering the house | The battery discharges and the house would have imported | + kWh × buy price |
| Battery sold to the grid | The battery discharges into an export | + kWh × sell price |
| Grid charging | The battery charges and the meter imports | − kWh × buy price |
| Sun stored (sale given up) | The battery charges with power that would have been exported | − kWh × sell price |

### How it is calculated

Every control cycle Omnibattery reads the grid meter and the batteries' power at their AC port. Meter plus battery power is what the meter would have read with no battery. Both are priced at the buy and sell price of the moment.

- **Losses are included.** The battery is measured at its AC port, so it takes more than it gives back.
- **Panels wired to a battery count as part of it.** "Without battery" is also without those panels, and their production counts as saving.
- **Sell price.** With no export price configured, export is valued at the buy price, the same rule the planner uses. The card says so.
- **A single day can mislead.** Energy bought today and used tomorrow is a cost today and a saving tomorrow. The running total is the figure to trust.
- **Holding the battery has no line of its own.** An idle battery does not move the meter at that moment; the effect shows later, when the discharge lands in a dearer hour, and is inside the total.

## If it does not work

- **The card does not appear.** No price source is configured, or nothing has been counted yet since the restart.
- **"h without data today".** Time with no price, no meter reading, or Home Assistant stopped is not counted in either figure.
- **A battery is unreachable.** Its share is left out until it returns, so the saving is understated for that time.
