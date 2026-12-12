# Managed EV charger (beta)

Omnibattery can drive one wallbox together with the batteries: it sets the charging current from solar surplus, cheap hours or a schedule, and keeps the battery from feeding the car. This differs from an [excluded device](excluded-devices.md), which Omnibattery only observes.

!!! warning "Beta: control is off by default"
    After setup the charger runs in **monitor mode**: the dashboard shows the current Omnibattery *would* apply, but no order is sent. Turn on **Omnibattery control** only after watching it for a while with your charger.

## Do I need it?

**Use it if** you want the car to charge from solar surplus, in the cheapest hours before a departure, or on a weekly schedule, without the battery emptying into the car.

**You do not need it if** another system (evcc, the wallbox's own app) already controls the current. Then add the wallbox as an [excluded device](excluded-devices.md) instead. Never configure both for the same wallbox: Omnibattery raises a Repair and ignores the excluded entry.

## Before you start

Choose how Omnibattery talks to the charger:

- **Entities of another integration** (go-e, Easee, Wallbox, Zaptec, the OCPP integration from HACS…): prepare the charging-current `number` entity and a power sensor in W. Optional: a charging switch, a status sensor, a current sensor and a session-energy sensor. Without a switch, the current entity must accept 0 A, or the charger cannot pause.
- **OCPP 1.6J (built-in server)**: Omnibattery becomes the charger's backend. In the charger's settings, set the OCPP server URL to `ws://<Home Assistant IP>:9000/<charge point ID>`. A charger points to one backend only, so this replaces any other OCPP server.

Also note the charger's phases, its minimum and maximum current, and, for a single-phase charger with [three-phase protection](three-phase.md) on, its phase.

## How to enable it

1. Open **Settings → Devices & services → Omnibattery → Configure → EV chargers**.
2. Pick the backend. With entities, also pick the charger's device: Omnibattery fills in its entities on the next screen for you to check; leave it empty to pick them by hand. Then enter a name and the remaining fields. For OCPP, enter the **charge point ID** exactly as the charger sends it, and optionally a password (HTTP Basic) and another port.
3. Set phases, minimum, maximum and **safe current**: the current the charger keeps if it loses Omnibattery (OCPP) or when Omnibattery stops.
4. Set **order-to-power latency**: how long the car takes to follow a new current (10 s by default; cloud wallboxes are slower).
5. Optional: car SOC sensor and battery capacity, to set targets in % instead of kWh.
6. Next step: the usual departure time for each weekday (leave a day empty for none).
7. For the Scheduled mode, open **EV chargers → Scheduled slots** and add slots (days, start, end, mode, optional current limit). Slots may cross midnight and may not overlap.

## What you will see

A **Car** tab in the Omnibattery panel and a device per charger with:

| Entity | Purpose |
|---|---|
| **Charging mode** | Off, Fast, Solar, Solar + minimum, Cheapest hours, Scheduled |
| **Surplus priority** | Car first, Battery first, Battery up to X % |
| **Omnibattery control** | Off = monitor only; on = Omnibattery sends orders |
| **Energy to add** / **Target vehicle SOC** | Target for Cheapest hours and Guarantee departure |
| **Next departure** | Overrides the weekly departure once |
| **Guarantee departure** | In Solar modes, books the cheap hours still needed to reach the target |
| **Maximum price** | No grid charging above it |
| **Battery can feed the car** + **House reserve SOC** | Lets the battery charge the car above the reserve |
| **Control status** | Why the current is what it is (waiting for surplus, import limit, planned hour…); its attributes hold the plan |

## How it behaves

- **Solar** charges only from real surplus: a discharging battery never counts as sun. It starts after a minute of surplus above the minimum current and stops after two minutes below it. **Solar + minimum** always charges at least the minimum.
- **Car first** gives the surplus to the car and lets the battery take what is left; **Battery first** charges the battery first; **Battery up to X %** switches at X % (2 % hysteresis). A Weekly full charge day forces Battery first; a departure at risk forces Car first.
- The car is the first thing cut at the **maximum grid import** and at the phase limits.
- The car's energy stays out of the learned house consumption, and its booked hours leave less import room for the battery's grid charge.

## Limits

- One charger. No 1↔3 phase switching: a three-phase car needs about 4.1 kW of surplus to start in Solar mode.
- With the entities backend, what the charger does when Omnibattery is gone depends on its integration.
- Not validated on real hardware yet: report your charger model and results in the Feature Ideas discussion.
