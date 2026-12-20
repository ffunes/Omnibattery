# evcc

evcc charges the car; Omnibattery plans the battery around evcc's plan. Omnibattery copies the hours evcc will charge in, keeps that share of the **Maximum grid import** free in them and charges the battery before or after them, by price.

## Do I need it?

**Use it if** evcc controls your wallbox and you use predictive charging with **Maximum grid import**. Without it, the battery plan does not know evcc's plan and can book the same cheap hours.

**You do not need it if** you want Omnibattery itself to control the wallbox: use the [managed EV charger](ev-chargers.md) instead. Never configure both for the same wallbox.

## Before you start

- The [ha-evcc](https://github.com/marq24/ha-evcc) integration installed and connected to evcc.
- Home Assistant can reach evcc at the address ha-evcc uses. Omnibattery reads evcc's plan from evcc itself every 30 seconds; evcc asks no password for it.
- The wallbox measured by your grid meter: only a device with **Consumption is included in home consumption sensor** reserves grid import.

## How to set it up

1. Open **Settings → Devices & services → Omnibattery → Configure → Excluded devices**, enable **Configure special devices**, and add the wallbox as an [excluded device](excluded-devices.md), with its power sensor.
2. Fill in:

| Field | Entity |
|---|---|
| **End of the planned load (optional)** | `sensor.evcc_<loadpoint>_plan_projected_end` |
| **Presence entity for the remaining demand (optional)** | `binary_sensor.evcc_<loadpoint>_connected` |
| **Maximum charging power (W)** | Optional. Leave it empty to use evcc's power; a figure caps it. |
| **Expected remaining demand (kWh)** | Optional. `sensor.evcc_<loadpoint>_charge_remaining_energy` lets the plan estimate the hours while evcc does not answer, together with a **Maximum charging power**. |

The `evcc` at the start of each entity is the title of the ha-evcc integration entry, so it may differ.

## How it works

- **evcc's slots, as they are.** Each slot of evcc's plan is reserved at evcc's maximum power for the loadpoint, capped at **Maximum charging power** if you entered one. A split plan keeps the hours between its slots free.
- **Time evcc still needs past its last price.** evcc charges it right before its target time, and Omnibattery reserves it there.
- **evcc re-plans:** Omnibattery reads the plan again every 30 seconds and rebuilds the battery plan when the reservation moves by 2 kWh or more. See [Dynamic Pricing](predictive-charging/dynamic-pricing.md#automatic-re-evaluation).
- **evcc does not answer:** the last plan read keeps counting for up to 60 minutes. After that, with **Maximum charging power** and **Expected remaining demand** set, the hours are estimated as for any [planned load](excluded-devices.md#planned-load); without them, nothing is reserved and the status reads `no_slots`.
- **No plan, or the car unplugged:** the end reads `unknown` and nothing is reserved.

What each evcc mode means for the battery plan:

| evcc mode | Battery plan |
|---|---|
| A plan with a target time | evcc's slots are copied |
| Solar (`pv`) or min + solar (`minpv`) | Nothing is reserved in advance. **Device – Solar Surplus** and **Dynamic Power Control** decide who takes the sun in real time; see [Load exclusion](../features/load-exclusion.md) |
| Fast (`now`) | Nothing is reserved in advance; the **Maximum grid import** still limits the battery's grid charge in real time |
| Off | Nothing is reserved |

## One controller per battery

evcc can also control a home battery, for example with its Marstek Venus E template, which writes the battery's mode registers. Omnibattery must be the only one that commands the battery:

- In evcc, keep the battery's discharge lock and grid charging off.
- Better still, let evcc only read the battery, or leave it out of evcc.

## What you will see

- **Device – Status** of the wallbox shows `planned_window_source`: `evcc` when the slots come from evcc, `estimate` when they are estimated.
- **Predictive Charging Active** lists what the last plan reserved in its `planned_loads` attribute, with the same `source`.
- The [daily operation timeline](../features/daily-operation-timeline.md) draws the reserved kWh as **Planned load**.

## Without ha-evcc

Any entity whose state is the end of the plan and that carries evcc's plan in its attributes works too. A REST sensor on evcc's plan, with `1` the loadpoint's number in evcc:

```yaml
rest:
  - resource: http://EVCC_ADDRESS:7070/api/loadpoints/1/plan
    scan_interval: 30
    sensor:
      - name: "evcc plan end"
        unique_id: evcc_plan_end_1
        device_class: timestamp
        value_template: >
          {% set slots = value_json.plan or [] %}
          {{ slots[-1].end if slots else none }}
        json_attributes:
          - plan
          - power
          - duration
          - planTime
```

Select it as **End of the planned load (optional)**.

## If it does not work

| Symptom | Likely cause | What to check |
|---|---|---|
| `planned_window_source` reads `estimate`, or `planned_window_status` reads `no_slots` | Home Assistant cannot reach evcc at ha-evcc's address, or no loadpoint title matches the entity | The log line `evcc: no single loadpoint of … matches …`. Two loadpoints with the same title cannot be told apart: rename one in evcc |
| Nothing is reserved | No plan, the car unplugged, or the device is outside the main meter | `planned_window_status` on **Device – Status** |
| More is reserved than the car draws | evcc's power is the loadpoint's maximum, and a car may charge slower or taper near full | Enter the car's real power as **Maximum charging power** |
