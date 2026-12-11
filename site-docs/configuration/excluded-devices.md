# Configure a large load or EV charger

Add a device here when its demand needs different battery treatment from the rest of the home. This page covers the sensors and setup fields; [Load exclusion](../features/load-exclusion.md) explains which behavior to choose and what it does.

## Do I need it?

**Use it if** you want to add a large load, such as an electric vehicle (EV) charger, wallbox, heat pump, or immersion heater, that the battery should ignore fully or partly.

**You do not need it if** the battery should treat the device exactly like ordinary household demand.

## Before you start

- For a metered device, prepare a numeric **Device power sensor** in watts.
- For dynamic power control (DPC), also prepare a **Device active / EV charging sensor** that reports when the device requests power.
- For an EV charger without power telemetry, prepare that activity sensor instead of a watt sensor.
- Decide whether your main home/grid sensor already includes this device's consumption.
- Optional: prepare an energy sensor for demand still expected today and a presence entity when predictive charging should reserve solar for the device.
- Optional: prepare date and time entities with the start and end of the device's next run when predictive charging should keep grid import free for it. See [Planned window](#planned-window).

## How to enable it

1. Open **Settings → Devices & services → Omnibattery → Configure → Excluded devices**, enable **Configure special devices**, and add a device.
2. Select **Device power sensor**. For a state-only charger, leave it empty, select **Device active / EV charging sensor**, and enable **EV charger without power telemetry**.
3. Set **Consumption is included in home consumption sensor** using the test below.
4. Select the behavior you need: **Allow to use solar surplus (do not charge battery)**, **Device has dynamic power control**, or **Cover home while device is active**. Use the [behavior guide](../features/load-exclusion.md) before combining them.
5. Optional: add **Expected remaining demand (kWh)** and its presence entity, and the [planned window](#planned-window) fields, then save the device.

```text
Main sensor measures the whole home, including this device
→ Enable "Consumption is included in home consumption sensor"

Main sensor measures only the domestic circuit and cannot see this device
→ Leave it disabled
```

![Configure an excluded device](../assets/screenshots/configuration/excluded-device-form.png){ width="650" style="display: block; margin: 0 auto;"}

## Planned window

Some devices plan their own run: evcc, for example, picks the cheapest hours for a car charge. Tell Omnibattery when the device will draw from the grid and how much, and predictive charging keeps that share of the **Maximum grid import** free in those quarter hours and charges the battery before or after them, by price. The battery plan never discharges the battery for the device and never buys energy for it.

!!! important "Only devices in the main meter"
    Only a device with **Consumption is included in home consumption sensor** enabled reserves grid import. A device outside the main meter, or one marked **EV charger without power telemetry**, ignores these fields.

| Field | What to enter |
|---|---|
| **Planned window: start (optional)** and **Planned window: end (optional)** | The start and end of the device's next run: a timestamp sensor, a date-and-time helper or a `datetime` entity. Set both or neither. A time without a time zone is read as Home Assistant's local time. |
| **Planned energy still to draw (kWh, optional)** | Energy the device still has to draw inside the window. When it is empty or unreadable, **Expected remaining demand (kWh)** is used. A window needs one of the two. |
| **Power during the planned window (W)** | What the device draws while it runs, for example `11000` for a three-phase 16 A wallbox. Required with a window or slots. |
| **Entity with the planned slots (optional)** | A sensor that lists the exact slots. When its list is usable, it is used instead of start and end. See [Exact slots](#exact-slots). |

How the reservation is placed:

- **Exact slots** are reserved as they are. They need no energy sensor.
- **Start and end only:** the slots are **estimated**. Omnibattery divides the energy by the power; if that fills the window, it reserves the whole window. Otherwise it takes the cheapest quarter hours of the window by the prices it plans with, the later ones on a tie, and quarter hours after the last published price first. With Time Slots there are no prices, so the estimate is one block against the end of the window. The device may plan differently, for example with another tariff, so the estimate can differ from what it really does. If the device is already drawing in a quarter hour the estimate left out, Omnibattery assumes it carries on from now until it has its energy, and plans again once.
- **No energy figure, no reservation:** with start and end but no readable energy, nothing is reserved.
- The reservation is the device's full power: **Device – Exclusion %** does not scale it.
- With **Solar Surplus** on, the device takes the forecast solar surplus of each quarter hour first, and only the rest is reserved from the grid. That surplus no longer counts for the battery.
- Real-Time Price has no plan, so it reserves nothing.

| Situation | What happens |
|---|---|
| Start and end read `unknown` (no plan) | Nothing is reserved |
| Start or end is unavailable, or only one of them can be read | The last window read keeps counting until its end, or for 60 minutes after that reading if sooner; then nothing is reserved |
| The window has already started | Only the part still to come counts |
| The window is over | Nothing is reserved |
| The end is at or before the start, or more than 7 days after it | Nothing is reserved, and the log shows one warning |
| The energy is `0`, **Device – Enabled** is off, or **Presence entity for the remaining demand (optional)** reports the device absent | Nothing is reserved |
| The window runs past the end of the plan | Only the part inside the plan is reserved |

### Recipe: evcc

With the evcc integration for Home Assistant (ha-evcc), use the entities of the loadpoint:

| Field | Entity |
|---|---|
| **Planned window: start (optional)** | `sensor.evcc_<loadpoint>_plan_projected_start` |
| **Planned window: end (optional)** | `sensor.evcc_<loadpoint>_plan_projected_end` |
| **Planned energy still to draw (kWh, optional)** | `sensor.evcc_<loadpoint>_charge_remaining_energy`, or leave it empty if that sensor is already the **Expected remaining demand (kWh)** |
| **Power during the planned window (W)** | The loadpoint's maximum power, for example `11000` |
| **Presence entity for the remaining demand (optional)** | `binary_sensor.evcc_<loadpoint>_connected` |

- evcc publishes only the first start and the last end of its plan. A plan with gaps is therefore estimated, not copied.
- `charge_remaining_energy` counts up to the vehicle's charge limit, which can be more than the plan needs (a plan to 50% with a limit of 80%). Then more is reserved than needed.

### Exact slots

For a device or script that knows its exact slots, point **Entity with the planned slots (optional)** at a sensor with a `slots` or `plan` attribute that holds a list like this:

```yaml
slots:
  - start: "2026-12-12T01:00:00+01:00"
    end: "2026-12-12T02:30:00+01:00"
  - start: "2026-12-12T04:00:00+01:00"
    end: "2026-12-12T05:00:00+01:00"
    power_w: 7400
```

- Each slot needs `start` and `end` as ISO dates with time. `power_w` or `energy_kwh` per slot is optional; without them, **Power during the planned window (W)** applies. Other keys, such as evcc's `value` (a price), are ignored.
- Past slots are dropped. Where two slots overlap, the earlier one keeps the time.
- An empty list means no plan: nothing is reserved, even with start and end set.
- A list that cannot be read, or an unavailable entity, is ignored, and start and end are used if they are configured.

### Recipe: any schedulable load

For a load you schedule yourself, such as a water heater on a timer:

1. In **Settings → Devices & services → Helpers**, create two **Date and/or time** helpers with date and time, one for the start and one for the end.
2. Create a **Template** sensor helper for the energy, with unit of measurement `kWh`; without a unit it is ignored. For a fixed amount the template is just the number, for example `2.5`.
3. In the excluded device, select the two helpers and the sensor, and enter the device's power.
4. Set the two helpers each time you schedule the load, from the dashboard or from the automation that starts it.

A fixed figure does not go down while the load runs, so that whole amount stays reserved in what is left of the window. Once the end has passed nothing is reserved, so there is nothing to clear afterwards.

## What you will see

Each saved device exposes live controls on the Omnibattery system device:

| Control | Availability |
|---|---|
| **Device – Enabled** | Every configured device |
| **Device – Solar Surplus** | Every configured device; setup determines its initial state |
| **Device – Dynamic Power Control** | Metered devices; setup determines its initial state |
| **Device – Cover Home** | Every configured device; setup determines its initial state |
| **Device – Exclusion %** | Metered devices; the card shows it only for excluded devices, because it has no effect on an additional device |
| **Device – Status** | Every configured device; what Omnibattery does with it right now |

These entities let you pause or change the saved behavior without reopening setup. See [Load exclusion](../features/load-exclusion.md#what-you-will-see) for the effect of each control.

With a planned window, **Device – Status** also shows the window read and its state as attributes: `planned_window_start`, `planned_window_end` and `planned_window_status` (`valid`, `no_plan`, `past`, `invalid` or `no_energy`). `valid` means the window was read, not that something is reserved: a device that is off or absent, or an energy of `0`, also shows `valid`. The [daily operation timeline](../features/daily-operation-timeline.md) draws the kWh kept free in each quarter hour as **Planned load**.

## If it does not work

| Symptom | Likely cause | What to check |
|---|---|---|
| The form requires a power sensor | The device is configured as a metered load | Select a numeric watt sensor, or enable **EV charger without power telemetry** and provide an activity sensor |
| Dynamic Power Control cannot be saved | Its required activity sensor is missing | Select **Device active / EV charging sensor** |
| The battery compensates the wrong amount | The included-in-consumption choice does not match the main meter | Check whether switching the device changes the main sensor reading |
| **Cover Home** has no useful effect | Solar Surplus or external solar-production data is missing | Enable Solar Surplus and configure the solar production sensor under **Sensors** |
| Predictive charging reserves energy for an absent EV | The demand sensor stays above zero after disconnection | Configure **Presence entity for the remaining demand (optional)** using a reliable connected/present entity |
| A runtime control is missing | The device definition does not enable that behavior, or its entity is disabled | Reopen the device configuration and check the Omnibattery device's disabled entities |
| The planned window cannot be saved | Only one date is set, or the power or the energy is missing | Set start and end together, **Power during the planned window (W)**, and **Planned energy still to draw (kWh, optional)** or **Expected remaining demand (kWh)** |
| Nothing is reserved for the planned window | No plan, no readable energy, the window is over, or the device is outside the main meter | `planned_window_status` on **Device – Status** (missing for a device outside the main meter or a state-only charger) |
| The reserved quarter hours differ from the device's own plan | Only start and end are known, so the slots are estimated | An [entity with the exact slots](#exact-slots) |
| More energy is reserved than the device needs | The energy sensor counts more than the plan, as evcc's remaining energy does up to the vehicle's charge limit | An energy sensor with what the plan needs |

??? "Advanced details"
    **Field requirements**

    Omnibattery supports up to 4 configured special devices. A normal excluded device requires a numeric power sensor. A new state-only EV configuration requires an activity sensor. Dynamic Power Control also requires an activity sensor and is meaningful only with Solar Surplus enabled. Cover Home requires Solar Surplus and an external solar-production sensor.

    Existing state-only EV entries that stored their status entity in **Device power sensor** remain supported. Activity detection accepts binary `on` and charging words case-insensitively.

    **Expected remaining demand**

    The optional sensor must report convertible energy such as `Wh`, `kWh`, or `MJ`. Omnibattery uses it only when **Consumption is included in home consumption sensor** is enabled. State-only EV devices are skipped because their demand is already represented by the consumption forecast. The runtime exclusion percentage scales the reserved amount as well as the load correction.

    The reservation cannot exceed solar remaining after the predictive safety margin:

    ```text
    claim = min(expected remaining demand, remaining solar after safety margin)
    solar available to the battery = remaining solar after safety margin - claim
    ```

    If the demand value is unavailable, unknown, non-numeric, or not an energy unit, no claim is made. The optional presence entity avoids reserving solar when an upstream integration keeps reporting demand for a disconnected device. Whole-state values `on`, `true`, `home`, `present`, `connected`/`plugged`/`plugged in` (EN), `verbunden` (DE), `aangesloten`/`aanwezig` (NL), `connesso` (IT), `connecté`/`branché` (FR), `conectado` (ES/PT), `connectat` (CA), and `charging`/`cargando`/`laden` count as present. The match is on the whole state, never a fragment, because a negative phrasing contains its own positive one — `disconnected` contains `connected`. Unknown, unavailable, missing, and unmatched compound states (`Connected, not charging`) count as absent; use a binary sensor if a text state is ambiguous. Leaving the field empty always counts a valid demand sensor.

    evcc users can select `sensor.evcc_<loadpoint>_charge_remaining_energy` and pair it with `binary_sensor.evcc_<loadpoint>_connected`.

    The reservation is spread in proportion to the energy in today's remaining solar intervals. A [planned window](#planned-window) tells Omnibattery when the device will consume; the energy it places is not claimed from the sun again. Tomorrow's forecast is not reduced in a cross-midnight projection. Predictive charging may re-plan when the claim changes by at least 2 kWh, with at least 15 minutes between those evaluations and no more than 4 claim-driven evaluations per day. Diagnostics publish the current value as `excluded_demand_claim_kwh` alongside `solar_surplus_kwh` and `solar_available_to_battery_kwh` on **Predictive Charging Active**.

    **Planned window**

    The planned load narrows the grid-charge ceiling of each quarter hour; it is never added to household consumption:

    ```text
    grid charge ≤ Maximum grid import − planned load − household net load
    ```

    When the planned load alone reaches the Maximum grid import, the plan does not grid-charge the battery in that quarter hour and looks for others. In quarter hours with a planned load, Dynamic Pricing plans no high-price sale, because that energy would go to the device. A pre-discharge to make room for solar is still planned there: without it more solar was lost. A change in the device's plan can rebuild the plan; see [Dynamic Pricing](predictive-charging/dynamic-pricing.md#automatic-re-evaluation).
