# Managed EV charger (beta)

Omnibattery can drive one wallbox together with the batteries: it sets the charging current from solar surplus, cheap hours or a schedule, and keeps the battery from feeding the car. This differs from an [excluded device](excluded-devices.md), which Omnibattery only observes.

!!! warning "Beta: control is off by default"
    After setup the charger runs in **monitor mode**: the dashboard shows the current Omnibattery *would* apply, but no order is sent. Turn on **Omnibattery control** only after watching it for a while with your charger.

## Do I need it?

**Use it if** you want the car to charge from solar surplus, in the cheapest hours before a departure, or on a weekly schedule, without the battery emptying into the car.

**You do not need it if** another system (evcc, the wallbox's own app) already controls the current. Then add the wallbox as an [excluded device](excluded-devices.md) instead; with evcc, see [evcc](evcc.md). Never configure both for the same wallbox: Omnibattery raises a Repair and ignores the excluded entry.

## Without batteries

Omnibattery also runs with no battery, to manage the charger with only the grid sensor. In the setup wizard set **Number of batteries** to **0**: the wizard then only asks whether to configure a price source, and ends. Add the charger afterwards in **Configure → EV chargers**. To add a battery later, choose **Configure → Batteries → Add a battery**.

| What works | How |
|---|---|
| **Solar** and **Solar + minimum** | From the export the grid sensor sees: no solar sensor or forecast is needed. Without panels, Solar waits and Solar + minimum charges at the minimum |
| **Cheapest hours** and **Guarantee departure** | They need a price source: tick **Configure a price source** in the wizard, or open **Configure → Prices**. Any Dynamic Pricing provider works, the fixed tariff by time bands included |
| **Fast** and **Scheduled** | As with batteries |
| Maximum grid import and phase limits | The car is cut to stay under them, as with batteries |
| Home consumption and the energy of the day | From the grid sensor plus the solar production sensor. With panels that sensor is needed: without it the house's consumption is unknown while the meter exports. The cost of the day needs a price source |

What is not there:

- No battery entities, no Batteries tab and no battery in the panel; no time slots, predictive charging, weekly full charge or any other battery feature. The charger has no **Surplus priority**, **Battery can feed the car** or **House reserve SOC**.
- Prices come from Dynamic Pricing only. Time Slot and Real-Time Price are ways to charge a battery and give the car no price per hour. Without a price source, Cheapest hours books nothing.
- Setting the number of batteries to 0 in an installation that had them removes the batteries, their devices and their entities, and switches off the battery features that would still act: manual mode, weekly full charge, charge delay, the charge price ceiling, and predictive charging in Time Slot or Real-Time Price mode.

## Before you start

Omnibattery does not speak each charger brand's own protocol. It reaches the charger in one of two ways, and the first thing to settle is which one fits yours:

| | **OCPP 1.6J (built-in server)** | **Entities of another integration** |
|---|---|---|
| When it fits | The charger speaks OCPP 1.6J | The charger has a Home Assistant integration that can set the charging current |
| What to install first | Nothing | That integration, with the charger already working in it |
| What you do in the setup | Put the address the setup shows into the charger | Pick the charger's device and check the entities Omnibattery fills in |
| What it replaces | Any other OCPP server: a charger points to one only | Nothing: the integration keeps working |

**Pick OCPP** if the charger offers it and no other system uses it: Omnibattery talks to the charger directly, with no other integration in between. **Pick entities** otherwise. A charger with neither OCPP nor an integration that sets the current cannot be managed: add it as an [excluded device](excluded-devices.md).

- **With OCPP**, Omnibattery becomes the charger's backend. The setup shows the address to put in the charger's settings as its OCPP server (`ws://<Home Assistant IP>:9000/`) and recognises the charger when it calls.
- **With entities**, the integration must give the charging-current `number` entity and a power sensor in W. Optional: a charging switch, a status sensor, a current sensor and a session-energy sensor. Without that last one, Omnibattery counts the session itself from the measured power, to stop at a target in kWh; this needs the status sensor (see [Limits](#limits)). Without a switch, the current entity must accept 0 A, or the charger cannot pause.

Also note the charger's phases, its maximum current, and, for a single-phase charger with [three-phase protection](three-phase.md) on, its phase.

### Which integrations work

| Integration | Works? | Why |
|---|---|---|
| **V2C**, **Wallbox**, **Peblar**, **Zaptec**, **Alfen** | Yes | Omnibattery fills in their entities by the integration's own keys, so nothing is guessed |
| The OCPP integration from HACS and any other with a current entity and a power sensor | Yes | Omnibattery proposes the entities by their names |
| **go-e**, **OpenEVSE** | No | They start and stop the charge with a selector, not a switch, and their current entity does not accept 0 A |
| **Easee**, **Ohme**, **KEBA**, **myenergi Zappi** | No | They have no entity to set the charging current (December 2026). Use OCPP if your charger offers it |

When it works, the form shows the entities already filled in: check them before saving. None of the five integrations in the first row has been checked yet on a real charger, so tell us in the Feature Ideas discussion how yours goes.

- **V2C**: its only switch pauses the session (on = paused). Omnibattery fills it in and drives it the other way round.
- **Zaptec**: pick the *charger* device, not the installation. The current Omnibattery changes is *Charger max current*; *Available current* belongs to the installation. If yours asks for authorisation, authorise after plugging in as always: the car starts for a few seconds and Omnibattery then stops it until its hour.

## How to enable it

1. Open **Settings → Devices & services → Omnibattery → Configure → EV chargers**.
2. Pick the connection. With entities, also pick the charger's device: Omnibattery fills in its entities on the next screen for you to check; leave it empty to pick them by hand. Then enter a name and the remaining fields. For OCPP, the next screen shows the address to set in the charger: put it there, press **Look again** until the charger shows up and then **Continue**. Its **charge point ID** comes filled in; you can also type it, exactly as the charger sends it. Optionally add a password (HTTP Basic). Every field has its own help below it.
3. Set the phases and the maximum current. If you picked the charger's device, the maximum comes filled in with what the charger accepts; otherwise it starts at 16 A. Check it: it must not be higher than the cable and the breaker allow, and **Maximum grid import** does not protect them. With [three-phase protection](three-phase.md) set up, the form also asks for the phase of a single-phase charger. If you turn the protection on later, a notice in **Settings → Repairs** asks for it and saves it: until then no phase limit applies to the car.
4. **The charger is outside the grid meter**: tick it when the grid sensor Omnibattery regulates on does not see the charger's power (for example a charger wired before the meter clamp). Omnibattery then adds the car to the reading for the import limit and the Solar modes, and stops taking it out of the house's figures. The flow diagram, the *Power* chart and the day's grid import and export show the reading plus the car as the grid.
5. Save: the charger is added, and Omnibattery only monitors it until you turn its control on. An entity in the wrong unit is refused, and so is a new charger whose current or power entity gives no value at that moment. From then on, **EV chargers** shows the charger's state and power at the top.
6. Open the **Car** tab of the panel and choose the **charging mode**. *Cheapest hours* also needs a target.
7. When the current it shows makes sense, turn on **Omnibattery control**. With the mode on *Off*, turning it on pauses the car.
8. Optional: open **EV chargers → Cars** and add your cars, to set targets in % instead of kWh (see [Cars](#cars)).
9. For the Scheduled mode, open **EV chargers → Scheduled slots** and add slots (days, start, end, mode, optional current limit). Slots may cross midnight and may not overlap.
10. Optional: open **EV chargers → Departure times** and enter the usual departure time for each weekday (leave a day empty for none). *Cheapest hours* plans for it.

### Advanced settings

**EV chargers → Advanced settings** has the values almost nobody needs to change:

| Setting | Default | What it is |
|---|---|---|
| **Minimum current** | 6 A | The lowest current the charger can charge at. A new charger takes it from its current entity when that gives one |
| **Safe current** | 6 A | The current the charger keeps if it loses Omnibattery (OCPP) or when Omnibattery stops. With an import limit set, also the most the car gets while the grid sensor gives no reading. Always between the minimum and the maximum |
| **Nominal voltage** | 230 V | Per phase, to convert between watts and amps |
| **Order-to-power latency** | 10 s | How long the car takes to follow a new current. Cloud wallboxes are slower |
| **OCPP connector** | 1 | OCPP only: change it if the charger has more than one socket |
| **OCPP server port** | 9000 | OCPP only: change it in the charger too |

## What you will see

A **Car** tab in the Omnibattery panel, between Batteries and Control, and a device per charger. Every option on the card explains itself and states its default: hover its name, or tap it on a phone. While the car charges, the card says how long until its target at the current power. The device has:

| Entity | Purpose |
|---|---|
| **Charging mode** | Off, Fast, Solar, Solar + minimum, Cheapest hours, Scheduled. To stop the car, choose **Off**: if you stop it in the charger's own app while the mode wants to charge, Omnibattery may start it again after about 10 minutes |
| **Car on the charger** | The detected car; it changes on its own. Pick another one if the detection gets it wrong: the pick lasts until the car is unplugged. Shown only with a car plugged in |
| **Surplus priority** | Car first, Battery first, Battery up to X % |
| **Omnibattery control** | Off = monitor only; on = Omnibattery sends orders |
| **Current limit** | A ceiling you can move while the car charges; a cut is applied at once. At the charger's maximum it limits nothing |
| **Energy to add** / **Target SOC: _car_** (one per car) | The charge stops when it is reached, in every mode, unless you [keep the charger on](#charger-on-after-the-target); it counts from plugging in to unplugging. **0 kWh = no target**: the car charges until it is full. Cheapest hours and Guarantee departure book the hours for it and never one above the battery's **Charge price ceiling**, when you have set one by hand. With no target they book nothing: Cheapest hours does not charge and the control status reads "No charge target set" |
| **Next departure** | Overrides the weekly departure once. With no departure at all, Cheapest hours plans up to the next 08:00 |
| **Guarantee departure** | In Solar modes, books the cheap hours still needed to reach the target |
| **Keep charger on after the target** | Off by default. On: the car can warm up or finish charging once the target is reached (see [Charger on after the target](#charger-on-after-the-target)) |
| **Battery can feed the car** + **House reserve SOC** | Lets the battery charge the car above the reserve |
| **Control status** | Why the current is what it is (waiting for surplus, import limit, planned hour…); its attributes hold the plan |

## Cars

**EV chargers → Cars** holds up to 3 cars that use the charger. The screens come one after another: each stored car first, to change it or to tick **Remove this car**, then **Add another car** for a new one. Untick it to save.

Each car has a **name**, its **SOC sensor**, its **battery capacity**, and a **'connected' sensor**: the car's own sensor that says it is plugged in, from the car's integration. With a three-phase charger, you can also set the car's **Phases** (1 or 3); this option is not shown with a single-phase charger. Each car gets its own **Target SOC** slider on the Car card (80 % until you move it). The EV power calculations use the lower of the charger's and the car's phase counts.

Omnibattery uses a car's SOC and target only while the charger has a car plugged in **and** that car's sensor says it is connected:

- **Exactly one car says so**: that is the car on the charger. The card shows its name and its SOC.
- **No car says so** (a guest's car, or the car's cloud is late) **or more than one does** (another one is plugged in somewhere else): the card shows **Car not identified**. No car's SOC is used, because the wrong one could stop the charge early. The charger still charges in its mode, with **Energy to add** as the only target; at 0 kWh, Cheapest hours books nothing.

The charging plan is rebuilt when the car is identified or changes, and when its SOC moves at least 3 percentage points away from the value the plan was made with and stays there for 30 seconds. This also catches an SOC sensor that becomes available after plug-in or a Home Assistant restart. Short-lived or smaller SOC changes do not rebuild the plan. With a single car whose integration has no such sensor, pick the charger's own **Vehicle plugged in** sensor. A car set up before this screen existed keeps working as it did and shows up as car 1: give it a name and a 'connected' sensor the first time you open the screen.

## Charger on after the target

Turn on **Keep charger on after the target** if the car heats or cools itself before you leave, or still takes some power when it already reads 100 %. Once the target is reached, the charger stays on in every mode, *Cheapest hours* included, with the highest current the limits allow. **Control status** then reads "Target reached, charger kept on".

| Target | How long the charger stays on |
|---|---|
| **Target SOC** of 100 % | Until you unplug the car: the car itself decides when it is full |
| A lower **Target SOC**, or **Energy to add** | Only during the 60 minutes before the next departure (**Next departure** or **Departure times**). With no departure set, the charge stops at the target as usual |

!!! warning "With a target below 100 %, set the same limit in the car"
    During that hour the car can go on charging past the target, whatever the grid costs then. Set the car's own charge limit to the same value, or it will.

- The target counts as reached until you unplug the car or change the target, even if the heating lowers its SOC. After a Home Assistant restart it is checked again: a car at 99 % first charges that 1 % in its mode.
- The maximum grid import, the phase limits and **Current limit** still apply, and the battery does not feed the car unless **Battery can feed the car** is on. The *Off* mode, a slot set to *Off* and **Omnibattery control** off still win.
- With the entities connection and no status sensor, Omnibattery cannot tell when the car leaves: the target counts as reached only while the SOC or the session energy says so.

## How it behaves

- **Solar** charges only from real surplus: a discharging battery never counts as sun. It starts after a minute of surplus above the minimum current and stops after two minutes below it. **Solar + minimum** always charges at least the minimum.
- **Car first** gives the surplus to the car and lets the battery take what is left; **Battery first** charges the battery first; **Battery up to X %** switches at X % (2 % hysteresis). A Weekly full charge day forces Battery first; a departure at risk forces Car first.
- **Cheapest hours** keeps the charge in as few stretches as it can: a price difference of tenths of a cent is not worth another start.
- The car is the first thing cut at the **maximum grid import** and at the phase limits.
- The car's energy stays out of the learned house consumption, and its booked hours leave less import room for the battery's grid charge.

## Limits

- Without a session-energy sensor, Omnibattery's own count starts once it has seen the charger with no car: the first time, a car that was already plugged in is not counted until you plug it in again. It goes back to 0 when the car has been unplugged for a minute and is kept when Home Assistant restarts, so a car changed for another while Home Assistant is off inherits the count. With no measured power there is no count, and the charge does not stop at **Energy to add**.
- One charger. No 1↔3 phase switching: a three-phase car needs about 4.1 kW of surplus to start in Solar mode.
- With the entities connection, what the charger does when Omnibattery is gone depends on its integration.
- Still beta. Developed with a V2C Trydan over OCPP; users also run it with SmartEVSE, Zaptec and Alfen chargers through their integrations. Report your charger model and results in the Feature Ideas discussion.
