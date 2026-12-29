# Zonneplan Nexus (Solis S6-EH3P10K-H-ZP)

Omnibattery controls the Zonneplan Nexus directly through the Solis inverter's local Modbus TCP interface. Omnibattery must be the **only battery controller**. The original Zonneplan control dongle must be **physically removed from the inverter before this integration is enabled**. Do not run Zonneplan Powerplay control or any other controller alongside Omnibattery.

## Before you start

- Confirm that your inverter is the **Solis S6-EH3P10K-H-ZP** used with the Zonneplan Nexus.
- Enable the inverter's local Modbus TCP interface and confirm Home Assistant can reach its IP address on TCP port `502`.
- Check the Modbus slave ID configured on the inverter (commonly `1`).
- Give the inverter a stable local IP address.
- Physically remove the Zonneplan dongle from the inverter. Disabling an app setting or merely stopping Powerplay is not sufficient.
- Ensure no other Modbus client is writing control registers; Omnibattery must be the sole writer.
- Make a Home Assistant backup before handing over battery control.

If you want to keep the Zonneplan dongle and continue using Powerplay, do **not** use this native driver. Choose **Other battery via Home Assistant entities** instead.

## Add the battery

1. Open **Settings → Devices & services → Add integration** and select **Omnibattery**.
2. Select **Zonneplan Nexus (Solis)** as the battery brand.
3. Enter a name, inverter IP address, Modbus TCP port and slave ID.
4. Complete the common maximum/minimum SOC and power limits.

The driver probes input register `33139` (battery SOC) to verify connectivity. It does not need Zonneplan cloud credentials.

## Control ownership

Omnibattery sends signed power targets directly over local Modbus TCP using the Solis RC force registers. Positive targets mean charge; negative targets mean discharge. Non-zero commands set the force mode, charge/discharge wattage and a one-minute RC timeout. Some firmware has no RC timeout register: the driver then logs a warning once and works without it, so a force command does not expire on its own if Omnibattery stops sending commands. The driver refreshes the active command periodically so an unchanged target does not expire while Omnibattery is running. Commands are sent only by Omnibattery; the Zonneplan dongle is not part of this control path.

**Zero/idle behaviour:** a zero-watt target writes force mode `0` (None) and leaves the charge- and discharge-wattage registers unchanged. On Nexus units with the dongle removed, the battery then stays at 0 W: in testing it held its SOC for hours while the house imported from the grid. The Zonneplan dongle must remain physically removed.

## Telemetry

The driver exposes battery SOC and power, battery voltage/current, BMS voltage/current and charge/discharge current limits, SOH, grid and inverter active power, and the integration's `internal_temperature` metric.

The BMS current limits are used as live charge/discharge ceilings. Battery power is signed using the inverter's current-direction register. The current-direction register is an internal dependency, not a separate entity.

Zonneplan disconnects the inverter's PV inputs, so nothing else feeds the battery: the power it charges or discharges is what crosses the inverter's AC port.

Several adjacent load registers are intentionally not exposed until their actual widths and signedness are confirmed.

## Zonneplan export bonus

Zonneplan pays [no sun bonus (Zonnebonus)](https://www.zonneplan.nl/energie/zonnebonus) on export from its own home battery, because that battery already earns grid revenue. Its page does not say whether this still holds once the dongle is removed; ask Zonneplan if it matters to you.

Omnibattery does not make this exception. With **Apply Zonneplan export bonus** on, daylight export from the Nexus is valued with the bonus, just like solar export, so the plan may sell from the battery at a price you do not get. If you want the plan to be cautious, leave the option off; solar export is then valued without the bonus too.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Connection test fails | IP address, TCP port 502, slave ID, Modbus TCP enablement and network reachability |
| Battery power has the wrong sign | Confirm the direction register's 0=charging / 1=discharging semantics on your firmware |
| A command is accepted but power does not change | Check that Omnibattery is the only Modbus writer, the inverter operating mode, BMS current limits and RC timeout |
| The battery charges or discharges on its own at a zero target | Check that the Zonneplan dongle is removed, that no other Modbus client writes the force registers, and the inverter operating mode |

## Hardware validation

The driver implementation follows the register map and write order used by the existing Solis Modbus integration. Charge, discharge and zero/idle commands have been checked on Nexus units with the dongle removed. On first use, compare the commanded power with the measured battery power and SOC. The Zonneplan dongle must be physically removed; do not treat a disabled Powerplay setting as an alternative.
