# Elfin EW11 gateway settings

An Elfin EW11 connects a battery's RS-485 port to your Wi-Fi network, so Omnibattery can reach the battery through Modbus TCP. The settings on this page were tested by the Omnibattery maintainer on a Marstek Venus E v2 and a Venus E v3.

## When to use these settings

**Use them if** your Marstek Venus reaches Home Assistant through an Elfin EW11 and you see read errors, batteries marked unavailable, or commands that are not applied. **You do not need them if** the battery is connected straight to the network through its own Ethernet or Wi-Fi port.

Other RS-485-to-TCP gateways have equivalent options, but only the EW11 was tested. Batteries of other brands may need different serial values.

## Serial port settings

Open the gateway's web page and select **Serial Port Settings**.

| Setting | Value |
|---|---|
| **Baud Rate** | `115200` |
| **Data Bit** | `8` |
| **Stop Bit** | `1` |
| **Parity** | `None` |
| **Buffer Size** | `512` |
| **Gap Time** | `50` |
| **Flow Control** | `Half Duplex` |
| **Cli** | `Disable` |
| **Protocol** | `Modbus` |

Set the gateway's Modbus timeout to a custom value of `200 ms` instead of automatic.

## Communication settings

Select **Communication Settings**.

| Setting | Value |
|---|---|
| **Protocol** | `Tcp Server` |
| **Local Port** | `502` |
| **Buffer Size** | `512` |
| **Keep Alive** | `60 s` |
| **Timeout** | `300 s` |
| **Max Accept** | `3` |
| **Security** | `Disable` |
| **Route** | `Uart` |

Save the changes and restart the gateway.

## Connect Omnibattery

1. Give the gateway a fixed IP address in your router.
2. In the Omnibattery setup flow, choose **Marstek Venus** and enter the gateway's address as **Host IP**, with **Modbus port** `502`.
3. Tick **Reached through an RS485 gateway**. It makes polling faster on a Venus E v3. On a gateway shared by several batteries, untick it again if reads start failing.

See [Marstek Venus](../configuration/batteries/marstek.md) for the rest of the form.

## If it does not work

| Symptom | Likely cause | What to check |
|---|---|---|
| The wizard reports **Cannot connect** | The address or the port is wrong, or the gateway is not a TCP server | The gateway's IP address, **Protocol** `Tcp Server` and **Local Port** `502` |
| The log shows `received pdu without a corresponding request` or transaction ID mismatches | The gateway sent a late or repeated answer | **Protocol** `Modbus` in the serial port settings and the Modbus timeout of `200 ms` |
| The battery is marked unavailable from time to time | The gateway loses its Wi-Fi link | The Wi-Fi signal where the gateway is installed |

If the errors continue with these settings, see [Troubleshooting](../troubleshooting.md).
