# Dyness AquaVolt

!!! note "Probado en una batería"
    La carga, la descarga, el reposo y el control automático han funcionado en una AquaVolt con el firmware 17.0.269-10.238 y un límite de potencia de 800 W. Si la tuya tiene otro firmware o un límite mayor, vigila las primeras órdenes y cuenta lo que veas en la [discusión #1061](https://github.com/ffunes/Omnibattery/discussions/1061).

Omnibattery controla la Dyness AquaVolt por Modbus, a través del puerto EMS (RS485) de la batería. Entre la batería y Home Assistant va una pasarela RS485 a Modbus TCP. Omnibattery debe ser el **único que escribe** en la batería.

## Antes de empezar

- Conecta una pasarela RS485 a Modbus TCP (Elfin EW11 o similar) al puerto EMS de la batería. El cableado está en [maarteng70/dyness-aquavolt-modbus](https://github.com/maarteng70/dyness-aquavolt-modbus).
- Pon la pasarela en modo **Modbus TCP**, no en modo transparente (RTU sin convertir).
- Asigna a la pasarela una dirección IP local fija y comprueba que Home Assistant llega a su puerto TCP (normalmente `502`).
- Quita o deja en solo lectura todo lo demás que escriba en la batería por Modbus: otra integración, un paquete Modbus de Home Assistant o un script.
- No uses nunca el modo **Stop** del fabricante. Deja la batería en un fallo que solo se quita desenchufándola cinco minutos. Omnibattery no lo escribe nunca.

## Cómo añadirla

1. Abre **Ajustes → Dispositivos y servicios → Añadir integración** y selecciona **Omnibattery**.
2. Elige **Dyness AquaVolt** como marca de batería.
3. Introduce un **Nombre**, la **dirección IP** de la pasarela, su **Puerto Modbus TCP** y el **ID de esclavo Modbus** de la batería (normalmente `1`).
4. Completa los límites comunes e introduce la **capacidad nominal** de la batería en kWh. La batería no la comunica.

Para comprobar la conexión, el asistente lee la potencia nominal de la batería (registro de retención `1`). Ese valor es el techo de la potencia máxima de carga y descarga.

## Quién controla la batería

Omnibattery envía una orden de carga, descarga o reposo con el modo de potencia EMS de la batería y la repite cada 20 segundos. La batería mantiene la última orden hasta que recibe otra: en el firmware 17.0.269-10.238 una orden no caduca. Si Home Assistant se para o la pasarela pierde la conexión, la batería sigue cargando o descargando a la última potencia hasta que Omnibattery vuelve o la batería se llena o se vacía.

Al desactivar o quitar Omnibattery, la batería queda en reposo (0 W). Sigue así hasta que tú le pongas otro modo.

Los límites de SOC los aplica Omnibattery por software. No se escriben en la batería, y los límites de SOC propios de la batería no actúan mientras sigue estas órdenes.

La carga y la descarga manuales de Omnibattery usan las mismas órdenes, así que también se renuevan.

## Qué verás

El controlador muestra el SOC, la potencia y la tensión de la batería, la temperatura del pack y el SoH. Un sensor **Power Setpoint**, desactivado por defecto, muestra la orden leída de la batería. Omnibattery calcula la energía cargada y descargada a partir de la potencia medida.

No se leen la entrada solar, las tensiones de celda, la corriente de la batería, las alarmas ni los contadores de energía de la propia batería.

## Si no funciona

| Síntoma | Qué comprobar |
|---|---|
| Falla la prueba de conexión | Dirección IP y puerto de la pasarela, que la pasarela esté en Modbus TCP, el ID de esclavo y el cableado RS485 del puerto EMS |
| La orden se acepta pero la potencia no cambia | Que nada más escriba en la batería, y el modo de funcionamiento y los límites de potencia en la app de Dyness |
| La batería sigue cargando o descargando con Home Assistant parado | Es lo esperado: la batería mantiene la última orden hasta que recibe otra. Arranca Home Assistant de nuevo o ponle tú otro modo a la batería |
| La batería marca un fallo EMS y deja de responder | Otra herramienta escribió el modo Stop: desenchufa la batería cinco minutos |
