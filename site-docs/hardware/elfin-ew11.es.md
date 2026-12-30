# Ajustes de la pasarela Elfin EW11

Una Elfin EW11 conecta el puerto RS-485 de la batería a tu red wifi, para que Omnibattery pueda acceder a la batería mediante Modbus TCP. El mantenedor de Omnibattery ha probado los ajustes de esta página en una Marstek Venus E v2 y una Venus E v3.

## Cuándo usar estos ajustes

**Úsalos si** tu Marstek Venus llega a Home Assistant a través de una Elfin EW11 y ves errores de lectura, baterías marcadas como no disponibles u órdenes que no se aplican. **No los necesitas si** la batería está conectada directamente a la red por su propio puerto Ethernet o wifi.

Otras pasarelas de RS-485 a TCP tienen opciones equivalentes, pero solo se ha probado la EW11. Las baterías de otras marcas pueden necesitar otros valores de puerto serie.

## Ajustes del puerto serie

Abre la página web de la pasarela y selecciona **Serial Port Settings**.

| Ajuste | Valor |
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

Fija el tiempo de espera Modbus de la pasarela en un valor personalizado de `200 ms`, en lugar de automático.

## Ajustes de comunicación

Selecciona **Communication Settings**.

| Ajuste | Valor |
|---|---|
| **Protocol** | `Tcp Server` |
| **Local Port** | `502` |
| **Buffer Size** | `512` |
| **Keep Alive** | `60 s` |
| **Timeout** | `300 s` |
| **Max Accept** | `3` |
| **Security** | `Disable` |
| **Route** | `Uart` |

Guarda los cambios y reinicia la pasarela.

## Conectar Omnibattery

1. Asigna a la pasarela una dirección IP fija en tu router.
2. En el asistente de Omnibattery, elige **Marstek Venus** e introduce la dirección de la pasarela como **Host IP**, con **Puerto Modbus** `502`.
3. Marca **Conectada a través de una pasarela RS485**. Acelera el sondeo en una Venus E v3. Si varias baterías comparten la pasarela, desmárcala de nuevo si empiezan a fallar las lecturas.

Consulta [Marstek Venus](../configuration/batteries/marstek.md) para el resto del formulario.

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| El asistente indica **Cannot connect** | La dirección o el puerto son incorrectos, o la pasarela no es un servidor TCP | La dirección IP de la pasarela, **Protocol** `Tcp Server` y **Local Port** `502` |
| El registro muestra `received pdu without a corresponding request` o desajustes de ID de transacción | La pasarela envió una respuesta tardía o repetida | **Protocol** `Modbus` en los ajustes del puerto serie y el tiempo de espera Modbus de `200 ms` |
| La batería aparece como no disponible de vez en cuando | La pasarela pierde el enlace wifi | La señal wifi en el lugar donde está la pasarela |

Si los errores continúan con estos ajustes, consulta [Solución de problemas](../troubleshooting.md).
