# Choose your battery connection

Choose the route that matches your battery and the way it is connected to Home Assistant. Omnibattery can coordinate up to ten supported batteries, including mixed-brand installations.

## Choose a battery brand

| What you own | What you need | Select in the wizard | Setup guide |
|---|---|---|---|
| AlphaESS SMILE or Zinvolt Base | Modbus TCP, one client at a time | **AlphaESS SMILE / Zinvolt** | [AlphaESS SMILE / Zinvolt](alphaess.md) |
| Anker SOLIX Solarbank Max AC, 4 E5000 Pro, or XE AC | Modbus TCP and Third-Party Control enabled | **Anker SOLIX Solarbank Max AC / 4 E5000 Pro** (also detects XE AC) | [Anker SOLIX](anker.md) |
| APsystems EZHI | Local Mode enabled in the AP EasyPower app | **APsystems EZHI** | [APsystems EZHI](apsystems-ezhi.md) |
| Dyness AquaVolt | An RS485 to Modbus TCP gateway on the battery's EMS port | **Dyness AquaVolt** | [Dyness AquaVolt](dyness.md) |
| Hoymiles MS-A2 or supported HiBattery | MQTT configured in Home Assistant and the complete device ID | **Hoymiles MQTT** | [Hoymiles MQTT](hoymiles.md) |
| Huawei SUN2000 with LUNA2000 | A Modbus TCP endpoint and either Huawei Solar or direct Modbus writes | **Huawei SUN2000 + LUNA2000** | [Huawei](huawei.md) |
| Indevolt SolidFlex or PowerFlex | The local API enabled and Realtime mode selected in the Indevolt app | **Indevolt SolidFlex / PowerFlex** | [Indevolt](indevolt.md) |
| Marstek Venus connected directly or through a Modbus gateway | A reachable Ethernet, RS-485, or USB connection | **Marstek Venus** | [Marstek](marstek.md) |
| Marstek Venus connected through a LilyGo bridge | The supported ESPHome firmware and its device in Home Assistant | **Marstek via LilyGo RS485 (ESPHome)** | [ESPHome / LilyGo](esphome-lilygo.md) |
| Sessy Home Battery | A reachable Sessy dongle and its credentials | **Sessy** | [Sessy](sessy.md) |
| Zendure SolarFlow 800, 800 Plus, 800 Pro, 800 Pro 2, 1600 AC+, 2400 AC Pro/+, 3000 Mix AC+, 4000 Mix AC+, or 4000 Mix Pro | The device's local IP address and HEMS disabled | **Zendure SolarFlow** | [Zendure](zendure.md) |
| Zonneplan Nexus with Solis S6-EH3P10K-H-ZP | Local Modbus TCP enabled on the inverter; physically remove the Zonneplan control dongle | **Zonneplan Nexus (Solis)** | [Zonneplan Nexus](solis-nexus.md) |
| Any other battery that another Home Assistant integration already reads | Its state-of-charge and power sensors, and its capacity in kWh | **Other battery via Home Assistant entities** | [Other batteries](generic-ha.md) |

![Battery brand selector](../../assets/screenshots/configuration/battery-brand-form.png){ width="650" style="display: block; margin: 0 auto;" }

The LilyGo option is a separate connection route for a Marstek battery. Choose it only when ESPHome already exposes the bridge as a device in Home Assistant.

## Add each battery

1. Open **Settings → Devices & services → Add integration** and select **Omnibattery**. For an existing installation, open Omnibattery and choose **Configure**.
2. Choose the number of battery units in the installation. **0** means no batteries: Omnibattery then manages only an [EV charger](../ev-chargers.md#without-batteries). In an existing installation, 0 removes every battery, its device and its entities.
3. Select the brand or connection route for the first battery.
4. Follow its setup guide, then repeat the brand and connection steps for each remaining unit.
5. Complete the common power and state-of-charge limits.

To add one battery to an existing installation, choose **Configure → Batteries → Add a battery**. Only the new battery is asked for, and the ones already configured stay as they are.

![Number of batteries slider](../../assets/screenshots/configuration/battery-slider.png){ width="650" style="display: block; margin: 0 auto;" }

![Battery configuration form](../../assets/screenshots/configuration/battery-config-form.png){ width="650" style="display: block; margin: 0 auto;" }

### Add, change or remove a battery later

On an existing installation, **Configure → Batteries** opens this menu:

![Batteries menu in the Omnibattery configuration](../../assets/screenshots/configuration/battery-add-change-form.png){ width="650" style="display: block; margin: 0 auto;" }

- **Add a battery** asks only for the new one.
- **Change the number of batteries or their settings** goes through your batteries one by one. If you lower the number, the last ones are removed.
- **Remove a battery** deletes the one you choose, with its device and entities. It appears only with two or more batteries; with one, set the number to **0**.

## Common settings

| Setting | What it changes |
|---|---|
| **Name** | Identifies the battery in Home Assistant and the Omnibattery dashboard. |
| **Read-only (monitor only)** | Omnibattery reads the battery and never sends it a command. See [read-only battery](#read-only-battery). |
| **Max charge power** / **Max discharge power** | Caps what Omnibattery may request. A device-reported hardware limit can reduce the effective value. |
| **Max SOC** / **Min SOC** | Sets the upper charging limit and lower discharging limit. SOC means state of charge. |
| **Charge hysteresis** | Prevents rapid cycling after the battery reaches its upper limit. The minimum is 2%; see [charge hysteresis](#charge-hysteresis). |
| **Nominal capacity** | Enables stored-energy and efficiency calculations when the battery does not report its capacity. |

The integration creates runtime controls for state-of-charge and power limits, so you can adjust them without running the setup flow again. **Battery Manual Control** reserves one battery for your own charge, discharge, or idle commands; see [manual control in a multi-battery installation](../../features/multi-battery.md#manual-control-per-battery).

## Read-only battery

Turn on **Read-only** when the battery's own app or another integration runs it and you only want to see it in Omnibattery. There are two places: the **Read-only** switch at the end of **Controls** on the battery's card, which asks before it changes anything, and the **Read-only (monitor only)** tick in the setup form. Every brand in the table above has both; **Other battery via Home Assistant entities** is always only read.

A read-only battery:

- keeps its sensors and its card on the dashboard, which shows a *Read-only* chip, and is counted in the home consumption;
- gets no command: no power order, no control or mode change, no limits written when Home Assistant starts or stops;
- keeps only the **Read-only** switch of its number, select, switch and button entities, and its device model ends in *(read-only)*;
- is left out of power sharing, the plans and the savings, like any [battery Omnibattery cannot control](generic-ha.md).

Either way the integration reloads, which takes a few seconds. If Omnibattery was controlling the battery, it sends it one last stop (0 W) before the change applies; set the battery back to its own mode in its app afterwards (the strategy on a Sessy, for example). An Anker is left in *Self Consumption*, because its app cannot leave *Third-Party Control*; pick another mode in the app if you want one.

!!! note "One connection at a time"
    Some batteries accept a single local connection: a Marstek Venus v3 or an AlphaESS, for example. While Omnibattery reads one of these, another integration cannot read it over the same connection. The manufacturer's app keeps working.

## Charge hysteresis

When a battery reaches its upper limit, Omnibattery records the SOC at that moment and stops charging it. Charging resumes only when the SOC drops **below** that recorded value minus the hysteresis. With Max SOC 90% and the default 2%, the battery charges again only once its SOC is below 88%.

The minimum of 2% is deliberate and cannot be lowered. Near the top, the SOC a battery reports drifts and often moves in whole-percent steps. With a smaller margin, that noise alone would restart charging over and over at the upper limit. Each restart switches the battery relay on and off; avoiding those repeated cycles reduces relay wear and preserves battery life.

!!! note "Self-consumption at the top"
    Some batteries, such as some Anker models, use a little of their own energy while idle. Once full, their SOC can slowly drift from 90% to 88% without discharging to the home. This is expected: the battery stays inside the hysteresis band and Omnibattery does not top it up. If you want it to end the day higher, raise **Max SOC** instead of trying to remove the hysteresis.

## If the battery route is unclear

| Symptom | Likely cause | What to check |
|---|---|---|
| Your model is absent from the table | The driver may support a family that is not yet documented, or the model may be unsupported | Compare the exact model name with the relevant brand page before configuring it |
| The wizard cannot connect | A product option, local protocol, address, or credential is missing | Complete the brand page's **Before you start** checklist |
| The battery connects but ignores commands | The manufacturer's own energy-management mode still owns control | Check the brand-specific app setting and **Battery Manual Control** |
| A limit is lower than expected | The detected device envelope is lower than the configured software limit | Check the model table and the limit reported by the battery |

??? "Advanced details"
    Omnibattery asks for each battery separately, so supported brands can be mixed in one installation. Individual battery limits always apply even when system-level charge or discharge caps are configured. Setting either system cap to `0 W` disables that cap.

    Runtime power and state-of-charge limits are persisted and restored after a Home Assistant restart. **Battery Manual Control** first verifies an idle target, removes the battery from the automatic pool, and also restores that ownership after restart.

    A load on a battery's backup output does not change how Omnibattery controls it. To run a whole house from the backup output, take that battery out of automatic control with **Battery Manual Control**. A Huawei inverter that reports going off-grid is the exception: it is left out of automatic control during the outage and for `5 min` after the grid is back.

    Related configuration:

    - [Time slots](../time-slots.md) control when batteries may charge or discharge.
    - [Predictive charging](../predictive-charging/index.md) can schedule grid charging.
    - [Multi-battery management](../../features/multi-battery.md) explains power sharing and manual ownership.
