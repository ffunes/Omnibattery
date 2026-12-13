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
- Optional: prepare a date and time entity with the moment the device plans to be done when predictive charging should keep grid import free for it. See [Planned load](#planned-load).

## How to enable it

1. Open **Settings → Devices & services → Omnibattery → Configure → Excluded devices**, enable **Configure special devices**, and add a device.
2. Select **Device power sensor**. For a state-only charger, leave it empty, select **Device active / EV charging sensor**, and enable **EV charger without power telemetry**.
3. Set **Consumption is included in home consumption sensor** using the test below.
4. Select the behavior you need: **Allow to use solar surplus (do not charge battery)**, **Device has dynamic power control**, or **Cover home while device is active**. Use the [behavior guide](../features/load-exclusion.md) before combining them.
5. Optional: add **Expected remaining demand (kWh)** and its presence entity, and the [planned load](#planned-load) fields, then save the device.

```text
Main sensor measures the whole home, including this device
→ Enable "Consumption is included in home consumption sensor"

Main sensor measures only the domestic circuit and cannot see this device
→ Leave it disabled
```

![Configure an excluded device](../assets/screenshots/configuration/excluded-device-form.png){ width="650" style="display: block; margin: 0 auto;"}

## Planned load

Some devices pick their own hours: evcc, for example, charges a car in the cheapest hours before a set time. Tell Omnibattery when the device plans to be done, and predictive charging works out when it will draw from the grid, keeps that share of the **Maximum grid import** free in those quarter hours and charges the battery before or after them, by price. The battery plan never discharges the battery for the device and never buys energy for it.

!!! important "Only devices in the main meter"
    Only a device with **Consumption is included in home consumption sensor** enabled reserves grid import. A device outside the main meter, or one marked **EV charger without power telemetry**, ignores these fields.

| Field | What to enter |
|---|---|
| **End of the planned load (optional)** | The moment the device plans to have finished: a timestamp sensor, a date-and-time helper or a `datetime` entity. A time without a time zone is read as Home Assistant's local time. |
| **Maximum charging power (W)** | The highest power the device draws while it charges, for example `11000` for a three-phase 16 A wallbox. Omnibattery does not control the device's power: the figure only tells the plan how many hours the charge takes. Required with an end. |
| **Expected remaining demand (kWh)** | The energy the device still has to draw. Required with an end. |

How the reservation is placed:

- The hours are **estimated**. Omnibattery divides the energy by the power and takes that many of the cheapest quarter hours between now and the end, by the prices it plans with, the later ones on a tie, and quarter hours after the last published price first. If the energy does not fit before the end, everything from now to the end is reserved. With Time Slots there are no prices, so the estimate is one block against the end. The device may plan differently, for example with another tariff, so the estimate can differ from what it really does. If the device is already drawing in a quarter hour the estimate left out, Omnibattery assumes it carries on from now until it has its energy, and plans again once.
- A device on a fixed timetable, such as a timer from 14:00 to 16:00, is not placed at its own hours: the estimate puts it in the cheapest hours before the end.
- **No energy figure, no reservation:** with an end but no readable energy, nothing is reserved.
- The reservation is the device's full power: **Device – Exclusion %** does not scale it.
- With **Device – Solar Surplus** on, the sun goes to the device first: it takes the forecast solar surplus, up to its maximum power, while it still has grid hours ahead, and only the rest of the energy is placed in the cheapest hours and reserved from the grid. In those grid hours it also takes each quarter hour's surplus first. That surplus no longer counts for the battery. Sun after its last grid hour does not count: by then it is done. If the device does not use the forecast sun, the grid reservation grows back and the plan is rebuilt. While sun is forecast, a draw below the **Maximum charging power** outside its grid hours is taken as sun; at maximum power, as its own plan. With the switch off, all the energy is assumed to come from the grid.
- Real-Time Price has no plan, so it reserves nothing.

| Situation | What happens |
|---|---|
| The end reads `unknown` (no plan) | Nothing is reserved |
| The end is unavailable | The last end read keeps counting until it passes, or for 60 minutes after that reading if sooner; then nothing is reserved |
| The end has passed | Nothing is reserved |
| The end is more than 7 days away | Nothing is reserved, and the log shows one warning |
| The energy is `0`, **Device – Enabled** is off, or **Presence entity for the remaining demand (optional)** reports the device absent | Nothing is reserved |
| The end is past the end of the plan | Only the part inside the plan is reserved |

### Recipe: evcc

With the evcc integration for Home Assistant (ha-evcc), use the loadpoint's entities:

| Field | Entity |
|---|---|
| **End of the planned load (optional)** | `sensor.evcc_<loadpoint>_plan_projected_end` |
| **Expected remaining demand (kWh)** | `sensor.evcc_<loadpoint>_charge_remaining_energy` |
| **Maximum charging power (W)** | The loadpoint's maximum power, for example `11000` |
| **Presence entity for the remaining demand (optional)** | `binary_sensor.evcc_<loadpoint>_connected` |

- evcc publishes when its plan ends, not its slots. The hours are therefore estimated, not copied.
- `charge_remaining_energy` counts up to the vehicle's charge limit, which can be more than the plan needs (a plan to 50% with a limit of 80%). Then more is reserved than needed.

### Recipe: any load that picks its cheapest hours

For a load you let run in the cheapest hours before a set time:

1. In **Settings → Devices & services → Helpers**, create a **Date and/or time** helper with date and time, for the end.
2. Create a **Template** sensor helper for the energy, with unit of measurement `kWh`; without a unit it is ignored. It must read `0` when nothing is scheduled: the same sensor also reserves today's solar forecast for the device. For a fixed amount until the end passes:

    ```jinja
    {{ 2.5 if state_attr('input_datetime.YOUR_END_HELPER', 'timestamp') > as_timestamp(now()) else 0 }}
    ```

3. In the excluded device, select the helper as the end and the sensor as **Expected remaining demand (kWh)**, and enter the device's power.
4. Set the helper each time you schedule the load, from the dashboard or from the automation that starts it.

A fixed figure does not go down while the load runs, so that whole amount stays reserved in the time left before the end. Once the end has passed no grid import is reserved, and the template above reads `0`, so no solar is reserved either.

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

With a planned load, **Device – Status** also shows the end read and its state as attributes: `planned_window_end` and `planned_window_status` (`valid`, `no_plan`, `past`, `invalid` or `no_energy`). `valid` means the end was read, not that something is reserved: a device that is off or absent, or an energy of `0`, also shows `valid`. The [daily operation timeline](../features/daily-operation-timeline.md) draws as **Planned load** the kWh kept free in each quarter hour and, with **Device – Solar Surplus** on, those the device plans to take from the sun.

## If it does not work

| Symptom | Likely cause | What to check |
|---|---|---|
| The form requires a power sensor | The device is configured as a metered load | Select a numeric watt sensor, or enable **EV charger without power telemetry** and provide an activity sensor |
| Dynamic Power Control cannot be saved | Its required activity sensor is missing | Select **Device active / EV charging sensor** |
| The battery compensates the wrong amount | The included-in-consumption choice does not match the main meter | Check whether switching the device changes the main sensor reading |
| The battery charges or discharges briefly each time the device switches on or off | The device's power sensor updates later than the main meter, so for a moment the old device power is subtracted from the new meter reading | Use a power sensor that updates at least as often as the main meter. A delay of a fraction of a second, such as a template sensor, is absorbed; a plug polled every few seconds is not |
| **Cover Home** has no useful effect | Solar Surplus or external solar-production data is missing | Enable Solar Surplus and configure the solar production sensor under **Sensors** |
| Predictive charging reserves energy for an absent EV | The demand sensor stays above zero after disconnection | Configure **Presence entity for the remaining demand (optional)** using a reliable connected/present entity |
| A runtime control is missing | The device definition does not enable that behavior, or its entity is disabled | Reopen the device configuration and check the Omnibattery device's disabled entities |
| The planned load cannot be saved | The power or the energy sensor is missing | Enter **Maximum charging power (W)** and select **Expected remaining demand (kWh)** |
| Nothing is reserved for the planned load | No plan, no readable energy, the end has passed, or the device is outside the main meter | `planned_window_status` on **Device – Status** (missing for a device outside the main meter or a state-only charger) |
| The reserved quarter hours differ from the device's own plan | Only the end is known, so the hours are estimated | Whether the device plans with the same prices as Omnibattery |
| More energy is reserved than the device needs | The energy sensor counts more than the plan, as evcc's remaining energy does up to the vehicle's charge limit | A remaining-demand sensor with what the plan needs |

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

    The reservation is spread in proportion to the energy in today's remaining solar intervals. A [planned load](#planned-load) tells Omnibattery when the device will consume; the energy it places is not claimed from the sun again. Tomorrow's forecast is not reduced in a cross-midnight projection. Predictive charging may re-plan when the claim changes by at least 2 kWh, waiting 15 minutes after such a re-plan, then 30, then an hour while they keep coming, and 15 again after a calm hour; a claim that shrinks always waits just 15 minutes. Diagnostics publish the current value as `excluded_demand_claim_kwh` alongside `solar_surplus_kwh` and `solar_available_to_battery_kwh` on **Predictive Charging Active**.

    **Planned load**

    The planned load narrows the grid-charge ceiling of each quarter hour; it is never added to household consumption:

    ```text
    grid charge ≤ Maximum grid import − planned load − household net load
    ```

    When the planned load alone reaches the Maximum grid import, the plan does not grid-charge the battery in that quarter hour and looks for others. In quarter hours with a planned load, Dynamic Pricing plans no high-price sale, because that energy would go to the device. A pre-discharge to make room for solar is still planned there: without it more solar was lost. A change in the device's plan can rebuild the plan; see [Dynamic Pricing](predictive-charging/dynamic-pricing.md#automatic-re-evaluation).
