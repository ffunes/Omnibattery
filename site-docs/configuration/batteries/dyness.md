# Dyness AquaVolt

!!! warning "Not yet verified on hardware"
    This driver follows the Dyness protocol document and the notes of one AquaVolt owner. Nobody has run it on a real battery yet. Watch the first charge, discharge and idle commands, and report what you see in [discussion #1061](https://github.com/ffunes/Omnibattery/discussions/1061).

Omnibattery controls the Dyness AquaVolt over Modbus, through the battery's EMS port (RS485). An RS485 to Modbus TCP gateway sits between the battery and Home Assistant. Omnibattery must be the **only one writing** to the battery.

## Before you start

- Wire an RS485 to Modbus TCP gateway (Elfin EW11 or similar) to the battery's EMS port. See [maarteng70/dyness-aquavolt-modbus](https://github.com/maarteng70/dyness-aquavolt-modbus) for the wiring.
- Set the gateway to **Modbus TCP**, not to transparent (raw RTU) mode.
- Give the gateway a stable local IP address and confirm Home Assistant can reach it on its TCP port (normally `502`).
- Remove or set to read-only anything else that writes to the battery over Modbus: another integration, a Home Assistant Modbus package or a script.
- In the Dyness app, set the battery's own minimum and maximum SOC equal to or wider than the limits you give Omnibattery.
- Never use the manufacturer's **Stop** mode. It leaves the battery in a fault that only clears after unplugging it for five minutes. Omnibattery never writes it.

## Add the battery

1. Open **Settings → Devices & services → Add integration** and select **Omnibattery**.
2. Select **Dyness AquaVolt** as the battery brand.
3. Enter a **Name**, the gateway's **IP address**, its **Modbus TCP port** and the battery's **Modbus slave ID** (normally `1`).
4. Complete the common limits and enter the battery's **Nominal capacity** in kWh. The battery does not report it.

To check the connection, the wizard reads the battery's rated power (holding register `1`). That value is the ceiling of the maximum charge and discharge power.

## Control ownership

Omnibattery sends a charge, discharge or idle command through the battery's EMS power mode and repeats it every 20 seconds. Each command is valid for one minute. If Home Assistant stops or the gateway loses the connection, the command expires and the battery returns to the mode it was in before, about a minute later.

SOC limits are enforced by Omnibattery in software. They are not written to the battery.

Manual charge and discharge from Omnibattery use the same commands, so they are refreshed too.

## Telemetry

The driver exposes battery SOC, power and voltage, pack temperature and SOH. A **Power Setpoint** sensor, disabled by default, shows the command read back from the battery. Omnibattery calculates charge and discharge energy from the measured power.

Solar input, cell voltages, battery current, alarms and the battery's own energy counters are not read.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Connection test fails | Gateway IP address and port, gateway set to Modbus TCP, slave ID and the RS485 wiring on the EMS port |
| A command is accepted but power does not change | That nothing else writes to the battery, and the operation mode and SOC limits in the Dyness app |
| The battery charges or discharges on its own | That Home Assistant and the gateway are running: without a fresh command the battery returns to its own mode after a minute |
| The battery reports an EMS fault and stops responding | Another tool wrote the Stop mode: unplug the battery for five minutes |
