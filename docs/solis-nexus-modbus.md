# Solis / Zonneplan Nexus Modbus support

## Target hardware

Initial target: Solis S6-EH3P10K-H-ZP supplied as a Zonneplan Nexus 20 kWh system.

This work is intentionally staged. The first milestone is read-only identification and telemetry. Remote control must not be enabled until the exact firmware/register addressing and the interaction with the Zonneplan dongle have been verified on the target installation.

## Current implementation status

- [x] Dedicated feature branch: `feature/solis-nexus-modbus`
- [ ] Read-only Modbus TCP connection and inverter identification
- [ ] Validate register addressing (zero-based vs one-based), unit/slave ID and scaling
- [ ] Map telemetry into Omnibattery logical keys
- [ ] Add configuration flow and device entities
- [ ] Add guarded control support after hardware validation
- [ ] Add tests and documentation

## Candidate telemetry map

The following addresses are candidates collected from the existing Pho3niX90/solis_modbus integration for the S6-EH3P10K-H-ZP. They are not yet treated as validated for every Nexus firmware revision.

| Register | Meaning | Conversion |
|---:|---|---|
| 33133 | Battery voltage | raw / 10 V |
| 33134 | Battery current | signed raw / 10 A |
| 33135 | Battery current direction | 0 = charging, 1 = discharging |
| 33139 | Battery SOC | percent |
| 33140 | Battery SOH | percent |
| 33141 | BMS battery voltage | raw / 100 V |
| 33142 | BMS battery current | signed raw / 10 A |
| 33143 | BMS charge-current limit | raw / 10 A |
| 33144 | BMS discharge-current limit | raw / 10 A |
| 33149–33150 | Battery power | 32-bit value; validate word order and sign |
| 33157 | Inverting/rectifying power | signed raw × 10 W |

Omnibattery's internal convention is positive = charging and negative = discharging. Solis direction/power values must be normalized at the driver boundary.

## Candidate remote-control registers — NOT ENABLED

These are documented by the existing Solis integration, but must not be written until verified against the Nexus firmware and dongle behaviour:

- 43135: RC force mode (0 = none, 1 = force charge, 2 = force discharge)
- 43136: RC force-charge power, raw watts / 10
- 43129: RC force-discharge power, raw watts / 10
- 43282: RC timeout in minutes

The Solis integration indicates that force mode must be enabled before the power and timeout writes. Other Nexus-specific projects describe a different write sequence. Do not mix protocols: confirm the correct sequence against the actual inverter firmware first.

## Safety and validation gates

1. Read-only connection; no register writes.
2. Compare SOC, battery power, voltage and current with Home Assistant's existing Solis integration.
3. Confirm unit ID, register offset, word order, signedness and scaling.
4. Determine whether the Zonneplan dongle overwrites remote-control registers while connected.
5. Only then implement a low-power, short-timeout control test with readback and a reliable stop path.
6. Never use stale setpoints after reconnect or restart; fail closed on communication errors.

The Home Assistant integration already declares `pymodbus>=3.8.0`, so no extra dependency is expected for Modbus TCP.
