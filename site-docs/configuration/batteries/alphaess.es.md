# AlphaESS SMILE / Zinvolt

Omnibattery controla los sistemas de almacenamiento AlphaESS SMILE a través de la conexión Modbus TCP local, sin la nube de AlphaESS ni de Zinvolt. Las unidades de la marca Zinvolt (por ejemplo, la Zinvolt Base) son hardware AlphaESS SMILE y usan el mismo controlador.

## ¿Lo necesito?

| Hardware probado | Firmware | Conexión de control | Telemetría solar |
|---|---|---|---|
| Zinvolt Base con un paquete de expansión (8,0 kWh, AlphaESS SMILE) | EMS `V1.04.030`, inversor `V1.00.018` | Modbus TCP | No |

**Úsalo si** tu unidad AlphaESS o Zinvolt responde por Modbus TCP en el puerto `502`. Otros modelos SMILE usan el mismo mapa de registros y deberían funcionar, pero aún no se han probado. **No añadas otro cliente Modbus:** la unidad solo acepta una sesión a la vez.

## Antes de empezar

- Asigna a cada unidad una dirección IP local fija. Cada unidad base es un dispositivo Modbus independiente con su propia dirección; un paquete de expansión forma parte de su unidad base.
- Cierra cualquier otra aplicación que use la conexión Modbus de la unidad, como un script de Modbus a MQTT u otra integración.
- Anota el ID de esclavo Modbus. Su valor predeterminado es `85`.
- Si la unidad sigue conectada a la nube del fabricante, la nube puede enviar sus propios comandos. Para un control totalmente local, bloquea el acceso a internet de la unidad en tu router.

## Cómo añadirla

1. En el asistente de Omnibattery, elige **AlphaESS SMILE / Zinvolt**.
2. Introduce un **Nombre** descriptivo y la **Dirección IP** de la unidad.
3. Deja el **Puerto Modbus** en `502` salvo que la unidad use otro.
4. Deja el **ID de esclavo Modbus** en `85` salvo que la unidad use otro.
5. Espera la prueba de conexión y después ajusta los límites de potencia y el estado de carga.

**Límites de potencia:** la potencia nominal de CA del inversor no se puede leer por Modbus, así que debes indicarla tú. El valor predeterminado es `2.000 W` por unidad en ambos sentidos, que corresponde a las unidades Zinvolt: una Zinvolt Base a la que se piden `2.500 W` entrega `2.000 W`. En funcionamiento, Omnibattery aplica además los límites en vivo del BMS, que dependen del SOC y de la temperatura, así que la potencia puede quedarse por debajo de lo que indiques.

Si tu modelo admite más, por ejemplo el SMILE-G3-T10 de 10 kW, puedes subir cada límite hasta `20.000 W`. Actualizar Omnibattery no cambia los límites de una batería que ya tenías añadida: cámbialos tú en **Configurar → Baterías → Cambiar el número de baterías o sus ajustes**. Los controles **Max Charge Power** y **Max Discharge Power** solo llegan al límite del BMS más alto que se ha visto hasta ahora.

!!! warning "No pongas más de lo que admite tu instalación"
    El formulario llega a `20.000 W` en todos los modelos y Omnibattery no puede saber cuál tienes. No pongas más que la potencia nominal de tu inversor ni más de lo que soporten el cableado, el magnetotérmico y la conexión a la red. Los límites por encima de `5.000 W` aún no se han probado en una unidad real: súbelos poco a poco y vigila las primeras cargas y descargas.

## Qué verás

Están disponibles el control automático y los controles por software **Force Mode**, **Set Charge Power** y **Set Discharge Power**. Activa **Battery Manual Control** antes de enviar objetivos manuales.

La unidad informa del SOC, el SoH, la potencia de batería y de CA, la tensión y corriente del paquete, la tensión mínima y máxima de celda, la temperatura mínima de celda y la celda más caliente como **Internal Temperature** (con el paquete que contiene cada extremo), los límites en vivo del BMS, la energía cargada y descargada total, la tensión, corriente y frecuencia de red, las versiones de firmware, los códigos de aviso y fallo del BMS y el estado del comando de despacho activo. **Clock Drift** muestra la diferencia entre el reloj de la unidad y el de Home Assistant; sin la nube, la unidad no sincroniza la hora.

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| El asistente no puede conectar | Otro cliente Modbus ocupa la conexión, o la dirección o el ID son incorrectos | Detén el otro cliente, espera unos segundos y vuelve a intentarlo |
| "Connection refused" justo después de un intento fallido | La unidad tiene pocas conexiones y las libera despacio | Espera un minuto antes de reintentar |
| La batería también sigue otros comandos | La nube del fabricante sigue enviando comandos | Bloquea el acceso a internet de la unidad |
| La potencia se queda por debajo de lo pedido | El límite del BMS o el límite configurado es menor | Revisa **Max Charge Power** / **Max Discharge Power** y los límites configurados |

??? "Detalles avanzados"
    Omnibattery escribe un despacho en modo 2 (control por SOC) en los registros `0x0880–0x088A` con la función 16. Cada comando lleva una duración de `120 s` y se renueva al menos cada `45 s`. Si Home Assistant u Omnibattery se detienen, el comando caduca solo y la unidad vuelve a su propio EMS. Al apagarse, Omnibattery escribe el bloque de parada de inmediato.

    Omnibattery aplica **Max SOC** y **Min SOC** por software. El despacho apunta a `100 %` al cargar y a `10 %` al descargar; una retención de `0 W` apunta al SOC actual.

    **Max Charge Power** y **Max Discharge Power** muestran los límites del BMS más altos que se han visto. Los límites en vivo, que siguen al SOC y a la temperatura, se aplican cuando Omnibattery reparte la potencia entre baterías.

    Medido en la unidad probada: la potencia de CA se estabiliza a ±2 W de la consigna en ambos sentidos, hasta `50 W`. El tiempo muerto es de unos 1,5–3 s, seguido de una rampa de unos 90–100 W/s.

    **Inverter Efficiency** es el rendimiento de conversión CA/CC en el sentido actual, como cociente de energías durante el último minuto de flujo estable; es desconocido por debajo de `200 W` y durante los primeros `45 s` tras un cambio de sentido. Los contadores de energía total son del BMS, del lado de las celdas: su cociente (**Round-Trip Efficiency Total**, ~95 %) es el rendimiento de las celdas, no el de ida y vuelta en CA.

    Para los controles comunes y los límites del sistema, consulta [Elige la conexión de tu batería](index.md).
