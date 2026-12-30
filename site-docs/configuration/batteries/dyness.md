# Dyness AquaVolt

!!! note "Tested on one battery"
    Charge, discharge, idle and automatic control have worked on one AquaVolt with firmware 17.0.269-10.238 and a power limit of 800 W. If yours has another firmware or a higher limit, watch the first commands and report what you see in [discussion #1061](https://github.com/ffunes/Omnibattery/discussions/1061).

Omnibattery controls the Dyness AquaVolt over Modbus, through the battery's EMS port (RS485). An RS485 to Modbus TCP gateway sits between the battery and Home Assistant. Omnibattery must be the **only one writing** to the battery.

## Before you start

- Wire an RS485 to Modbus TCP gateway (Elfin EW11 or similar) to the battery's EMS port. See [maarteng70/dyness-aquavolt-modbus](https://github.com/maarteng70/dyness-aquavolt-modbus) for the wiring.
- Set the gateway to **Modbus TCP**, not to transparent (raw RTU) mode.
- Give the gateway a stable local IP address and confirm Home Assistant can reach it on its TCP port (normally `502`).
- Remove or set to read-only anything else that writes to the battery over Modbus: another integration, a Home Assistant Modbus package or a script.
- Never use the manufacturer's **Stop** mode. It leaves the battery in a fault that only clears after unplugging it for five minutes. Omnibattery never writes it.

## Add the battery

1. Open **Settings → Devices & services → Add integration** and select **Omnibattery**.
2. Select **Dyness AquaVolt** as the battery brand.
3. Enter a **Name**, the gateway's **IP address**, its **Modbus TCP port** and the battery's **Modbus slave ID** (normally `1`).
4. Complete the common limits and enter the battery's **Nominal capacity** in kWh. The battery does not report it.

To check the connection, the wizard reads the battery's rated power (holding register `1`). That value is the ceiling of the maximum charge and discharge power.

## Control ownership

Omnibattery sends a charge, discharge or idle command through the battery's EMS power mode and repeats it every 20 seconds. The battery holds the last command until it gets a new one: on firmware 17.0.269-10.238 a command does not expire. If Home Assistant stops or the gateway loses the connection, the battery keeps charging or discharging at the last power until Omnibattery is back or the battery is full or empty.

When you disable or remove Omnibattery, it leaves the battery in standby (0 W). The battery stays there until you set another mode yourself.

SOC limits are enforced by Omnibattery in software. They are not written to the battery, and the battery's own SOC limits do not act while it follows these commands.

Manual charge and discharge from Omnibattery use the same commands, so they are refreshed too.

## Telemetry

The driver exposes battery SOC, power and voltage, pack temperature and SOH. A **Power Setpoint** sensor, disabled by default, shows the command read back from the battery. Omnibattery calculates charge and discharge energy from the measured power.

Solar input, cell voltages, battery current, alarms and the battery's own energy counters are not read.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Connection test fails | Gateway IP address and port, gateway set to Modbus TCP, slave ID and the RS485 wiring on the EMS port |
| A command is accepted but power does not change | That nothing else writes to the battery, and the operation mode and power limits in the Dyness app |
| The battery keeps charging or discharging with Home Assistant stopped | This is expected: the battery holds the last command until it gets a new one. Start Home Assistant again, or set the battery's mode yourself |
| The battery reports an EMS fault and stops responding | Another tool wrote the Stop mode: unplug the battery for five minutes |
