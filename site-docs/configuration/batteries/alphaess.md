# AlphaESS SMILE / Zinvolt

Omnibattery controls AlphaESS SMILE storage systems over the local Modbus TCP connection, without the AlphaESS or Zinvolt cloud. Zinvolt-branded units (for example the Zinvolt Base) are AlphaESS SMILE hardware and use the same driver.

## Do I need it?

| Tested hardware | Firmware | Control connection | Solar telemetry |
|---|---|---|---|
| Zinvolt Base with one expansion pack (8.0 kWh, AlphaESS SMILE) | EMS `V1.04.030`, inverter `V1.00.018` | Modbus TCP | No |

**Use it if** your AlphaESS or Zinvolt unit answers Modbus TCP on port `502`. Other SMILE models use the same register map and are expected to work, but have not been tested yet. **Do not add another Modbus client:** the unit accepts only one client session at a time.

## Before you start

- Give each unit a stable local IP address. Every base unit is a separate Modbus device with its own address; an expansion pack is part of its base unit.
- Close any other application that uses the unit's Modbus connection, such as a Modbus-to-MQTT script or another integration.
- Note the Modbus slave ID. Its default is `85`.
- If the unit still reaches the vendor cloud, the cloud can send its own dispatch commands. For fully local control, block the unit's internet access in your router.

## How to add it

1. In the Omnibattery setup flow, choose **AlphaESS SMILE / Zinvolt**.
2. Enter a descriptive **Name** and the unit's **IP Address**.
3. Keep **Modbus Port** at `502` unless the unit uses another port.
4. Keep **Modbus Slave ID** at `85` unless the unit uses another id.
5. Wait for the connection test, then set the power limits and the state-of-charge settings.

**Power limits:** the inverter's AC rating is not readable over Modbus, so set it yourself. The default is `2,000 W` per unit in both directions, which matches Zinvolt units: a Zinvolt Base asked for `2,500 W` delivers `2,000 W`. At runtime Omnibattery also applies the battery's live BMS limits, which depend on SOC and temperature, so the power can stay below what you set.

If your model is rated higher, for example the 10 kW SMILE-G3-T10, you can raise each limit up to `20,000 W`. Updating Omnibattery does not change the limits of a battery you already added: change them yourself in **Configure → Batteries → Change the number of batteries or their settings**. The **Max Charge Power** and **Max Discharge Power** sliders only go up to the highest BMS limit seen so far.

!!! warning "Set no more than your installation allows"
    The form goes up to `20,000 W` for every model, and Omnibattery cannot tell which one you have. Do not set more than the rated power of your inverter, or more than your wiring, circuit breaker and grid connection can carry. Limits above `5,000 W` have not been tested on a real unit yet, so raise them in steps and watch the first charges and discharges.

## What you will see

Automatic control and software **Force Mode**, **Set Charge Power**, and **Set Discharge Power** controls are available. Turn on **Battery Manual Control** before sending manual targets.

The unit reports SOC, SoH, battery and AC power, pack voltage and current, minimum and maximum cell voltage, minimum cell temperature and the hottest cell as **Internal Temperature** (with the pack that holds each extreme), the live BMS charge and discharge limits, lifetime charged and discharged energy, grid voltage, current and frequency, firmware versions, BMS warning and fault codes, and the state of the active dispatch command. **Clock Drift** shows how far the unit's clock differs from Home Assistant's; the unit has no time sync without the cloud.

## If it does not work

| Symptom | Likely cause | What to check |
|---|---|---|
| The wizard cannot connect | Another Modbus client holds the connection, or the address or slave id is wrong | Stop the other client, wait a few seconds, and retry |
| "Connection refused" right after a failed attempt | The unit has few connection slots and frees them slowly | Wait about a minute before retrying |
| The battery follows other commands as well | The vendor cloud still sends dispatch commands | Block the unit's internet access |
| Power stops below the requested value | The live BMS limit or your configured power limit is lower | Check **Max Charge Power** / **Max Discharge Power** and the configured limits |
| Clock Drift is about one hour | The unit's clock was never set after a daylight-saving change | Informational only; control does not depend on the unit's clock |

??? "Advanced details"
    Omnibattery writes a mode-2 (SOC control) dispatch to holding registers `0x0880–0x088A` with function code 16. Each command carries a `120 s` duration and is renewed at least every `45 s`. If Home Assistant or Omnibattery stops, the command expires on its own and the unit returns to its own EMS. On shutdown Omnibattery writes the stop block immediately.

    Omnibattery enforces **Max SOC** and **Min SOC** in software. The dispatch itself targets `100 %` while charging and `10 %` while discharging, so changing the limits or a Weekly Full Charge never has to reach the unit; a `0 W` hold targets the current SOC.

    **Max Charge Power** and **Max Discharge Power** show the highest BMS limits seen. The live limits, which follow SOC and temperature, are applied when Omnibattery shares power between batteries.

    Measured on the tested unit: the AC power settles within ±2 W of the setpoint in both directions down to `50 W`. Dead time is about 1.5–3 s, followed by a ramp of about 90–100 W/s. Conversion losses are roughly 90–100 W plus a few percent, and the unit draws about 15 W while idle.

    **Inverter Efficiency** is the AC/DC conversion efficiency in the current direction, as a ratio of energies over the last minute of steady flow; it is unknown below `200 W` and for the first `45 s` after a change of direction. Measured on the tested units: about 83–88 % discharging and 86–94 % charging, so roughly 75–82 % for a full round trip.

    The lifetime charged and discharged energy counters are BMS counters on the cell side. Their ratio, shown as **Round-Trip Efficiency Total**, is the cell efficiency (about 95 %) and not the AC round trip, so Omnibattery does not use it as the measured round-trip efficiency.

    AlphaESS power registers use positive for discharge. Omnibattery converts them to its own convention: **Battery Power** is positive while charging, and **AC Power** is positive while discharging, like the other drivers.

    For shared runtime controls and system limits, see [Choose your battery connection](index.md).
