# Solis S6-EH3P10K-H-ZP / Zonneplan Nexus support

This fork is intended to add native Modbus TCP support for the Zonneplan Nexus
battery when paired with the Solis S6-EH3P10K-H-ZP hybrid inverter.

## Implementation status

- [x] Fork checked and writable from the linked GitHub account.
- [x] Feature branch created: `feature/solis-nexus-modbus`.
- [x] Existing Omnibattery driver contract and coordinator integration points inspected.
- [x] Implement the initial Solis Nexus Modbus TCP driver.
- [x] Add the driver to the Omnibattery coordinator and configuration flow.
- [x] Add BMS-derived dynamic charge/discharge ceilings and signed battery-power telemetry.
- [x] Implement bounded RC force charge/discharge writes with a finite timeout and read-back.
- [ ] Run automated regression tests and validate on the actual Nexus firmware.
- [ ] Confirm interaction with the Zonneplan dongle and tune command refresh/timeout behaviour.

The register mapping is taken as authoritative from Pho3niX90/solis_modbus for
the supported S6-EH3P10K-H-ZP. The implementation is committed to the feature
branch only; it has not yet been field-tested on this user's inverter. Do not
merge or enable closed-loop control until commissioning tests have confirmed
the RC command sequence and Zonneplan dongle behaviour.

## Known register candidates

The driver uses the register mapping collected from the
[Pho3niX90/solis_modbus](https://github.com/Pho3niX90/solis_modbus) integration,
which lists the S6-EH3P10K-H-ZP among its supported models. This is the source
of truth for register addresses, data types, scaling and RC force-control semantics.

| Register | Meaning | Decode / scale |
|---:|---|---|
| 33133 | Battery voltage | uint16, 0.1 V |
| 33134 | Battery current | int16, 0.1 A |
| 33135 | Battery current direction | 0 = charging, 1 = discharging |
| 33139 | Battery SOC | uint16, % |
| 33140 | Battery SOH | uint16, % |
| 33141 | BMS battery voltage | uint16, 0.01 V |
| 33142 | BMS battery current | int16, 0.1 A |
| 33143 | BMS charge-current limit | uint16, 0.1 A |
| 33144 | BMS discharge-current limit | uint16, 0.1 A |
| 33149–33150 | Battery power | uint32, W |
| 33157 | Inverting/rectifying power | int16, 10 W |

The integration's semantic power convention is **positive = charging** and
**negative = discharging**. Solis direction values and power signs must be
normalized and cross-checked against live telemetry before use.

## Remote-control registers used by the driver

The existing Solis integration documents these RC force-control registers:

| Register | Meaning |
|---:|---|
| 43135 | RC force mode: 0 none, 1 force charge, 2 force discharge |
| 43136 | RC force-charge power, raw value in 10 W units |
| 43129 | RC force-discharge power, raw value in 10 W units |
| 43282 | RC timeout in minutes |

The driver follows the sequence documented by Pho3niX90/solis_modbus: write
force mode first, then charge/discharge power, then the timeout. The driver
serializes Modbus operations, clamps setpoints to configured limits and BMS
current-derived limits, and reads back the force registers after a command.
This sequence still needs a controlled field test on the Nexus firmware.

Remote Dispatch registers (including 44100–44112) are a separate protocol and
must not be assumed available merely because the inverter has Modbus TCP.

## Safety and commissioning sequence

1. Keep the existing Solis Modbus integration available for comparison during commissioning.
2. Confirm whether the Zonneplan dongle is connected and whether it overwrites RC force registers.
3. Confirm that the configured max charge/discharge values do not exceed the inverter/battery limits.
4. Start with a low-power charge command and confirm register read-back and physical battery response.
5. Repeat for discharge, then verify stop/idle behaviour and timeout recovery.
6. Verify that controller restarts, Modbus disconnects and Zonneplan cloud updates do not leave a stale force command active.

## Omnibattery integration notes

Omnibattery currently exposes a semantic `BatteryDriver` contract, but its
coordinator still contains concrete driver construction and configuration-flow
branches. A Solis driver must therefore be wired into both places and must
provide the platform definitions and every required driver capability/hook.
Simply adding a Python class is not sufficient.

The integration already depends on `pymodbus>=3.8.0`. The Solis driver uses
pymodbus' async TCP client directly and detects the `slave` / `device_id`
argument name. It serializes reads and writes with a driver-local lock; the
existing Marstek transport is intentionally not reused because its timing and
protocol workarounds are model-specific.
