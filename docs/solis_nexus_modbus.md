# Solis S6-EH3P10K-H-ZP / Zonneplan Nexus support

This fork is intended to add native Modbus TCP support for the Zonneplan Nexus
battery when paired with the Solis S6-EH3P10K-H-ZP hybrid inverter.

## Implementation status

- [x] Fork checked and writable from the linked GitHub account.
- [x] Feature branch created: `feature/solis-nexus-modbus`.
- [x] Existing Omnibattery driver contract and coordinator integration points inspected.
- [ ] Read-only connection and register validation against the actual inverter.
- [ ] Implement and test the Solis Nexus telemetry driver.
- [ ] Add the driver to the Omnibattery config flow and coordinator.
- [ ] Validate bounded charge/discharge control on the actual Nexus firmware.
- [ ] Add regression tests and installation instructions.

No control writes are implemented by this documentation change. The battery must
remain under its existing control until the read path and firmware behaviour have
been validated.

## Known register candidates

The following addresses are candidate mappings collected from the
[Pho3niX90/solis_modbus](https://github.com/Pho3niX90/solis_modbus) integration,
which lists the S6-EH3P10K-H-ZP among its supported models. They are **not yet
validated against this particular Nexus inverter/firmware**.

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

## Candidate remote-control registers — do not write until validated

The existing Solis integration documents these RC force-control registers:

| Register | Meaning |
|---:|---|
| 43135 | RC force mode: 0 none, 1 force charge, 2 force discharge |
| 43136 | RC force-charge power, raw value in 10 W units |
| 43129 | RC force-discharge power, raw value in 10 W units |
| 43282 | RC timeout in minutes |

The Solis integration reports that the force mode must be enabled before
writing the related setpoint and timeout. Other Nexus-specific projects describe
a different command sequence. These behaviours may differ by firmware/protocol;
we will not combine them or issue writes until the actual inverter is identified
and read-back behaviour is verified.

Remote Dispatch registers (including 44100–44112) are a separate protocol and
must not be assumed available merely because the inverter has Modbus TCP.

## Safety and commissioning sequence

1. Confirm the inverter IP, TCP port, Modbus unit ID and firmware.
2. Connect with a single, serialized Modbus client.
3. Read candidate telemetry only; do not write any holding registers.
4. Compare SOC, voltage, current and power with the Solis integration and
   Home Assistant sensors over several operating states.
5. Confirm whether the Zonneplan dongle is connected and whether it overwrites
   force-control values. Do not disconnect it as a first step.
6. Only after the read path is proven, implement control with a finite hardware
   timeout, BMS-derived dynamic limits, SOC guardrails, serialized writes,
   read-back, failure handling and safe shutdown behaviour.
7. Start control tests at a low power level and verify actual battery response.

## Omnibattery integration notes

Omnibattery currently exposes a semantic `BatteryDriver` contract, but its
coordinator still contains concrete driver construction and configuration-flow
branches. A Solis driver must therefore be wired into both places and must
provide the platform definitions and every required driver capability/hook.
Simply adding a Python class is not sufficient.

The integration already depends on `pymodbus>=3.8.0`. Its existing
`infra/modbus_client.py` contains compatibility handling for the pymodbus
`slave` / `device_id` argument change and reconnect behaviour. Reuse or extend
that transport rather than introducing an independent Modbus stack.

The Modbus client in this repository is designed around the Marstek device.
Solis/Nexus timing, connection-slot behaviour, register decoding and command
semantics must be kept model-specific; do not copy Marstek timing assumptions.
