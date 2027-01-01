# Elige la conexión de tu batería

Elige la vía que coincida con tu batería y con cómo está conectada a Home Assistant. Omnibattery puede coordinar hasta diez baterías compatibles, incluidas instalaciones con varias marcas.

## Elige una marca de batería

| Lo que tienes | Lo que necesitas | Selecciona en el asistente | Guía de configuración |
|---|---|---|---|
| AlphaESS SMILE o Zinvolt Base | Modbus TCP, un cliente cada vez | **AlphaESS SMILE / Zinvolt** | [AlphaESS SMILE / Zinvolt](alphaess.md) |
| Anker SOLIX Solarbank Max AC, 4 E5000 Pro o XE AC | Modbus TCP y Third-Party Control activados | **Anker SOLIX Solarbank Max AC / 4 E5000 Pro** (también detecta XE AC) | [Anker SOLIX](anker.md) |
| APsystems EZHI | Local Mode activado en la app AP EasyPower | **APsystems EZHI** | [APsystems EZHI](apsystems-ezhi.md) |
| Dyness AquaVolt | Una pasarela RS485 a Modbus TCP en el puerto EMS de la batería | **Dyness AquaVolt** | [Dyness AquaVolt](dyness.md) |
| Hoymiles MS-A2 o HiBattery compatible | MQTT configurado en Home Assistant y el ID completo del dispositivo | **Hoymiles MQTT** | [Hoymiles MQTT](hoymiles.md) |
| Huawei SUN2000 con LUNA2000 | Un extremo Modbus TCP y Huawei Solar o escrituras Modbus directas | **Huawei SUN2000 + LUNA2000** | [Huawei](huawei.md) |
| Indevolt SolidFlex o PowerFlex | La API local activada y el modo Tiempo real elegido en la app de Indevolt | **Indevolt SolidFlex / PowerFlex** | [Indevolt](indevolt.md) |
| Marstek Venus conectada directamente o mediante una pasarela Modbus | Una conexión Ethernet, RS-485 o USB accesible | **Marstek Venus** | [Marstek](marstek.md) |
| Marstek Venus conectada mediante un puente LilyGo | El firmware ESPHome compatible y su dispositivo en Home Assistant | **Marstek via LilyGo RS485 (ESPHome)** | [ESPHome / LilyGo](esphome-lilygo.md) |
| Sessy Home Battery | Un dongle Sessy accesible y sus credenciales | **Sessy** | [Sessy](sessy.md) |
| Sessy Plus | La Sessy Plus en la red local y sus credenciales locales | **Sessy** | [Sessy Plus](sessy.md#sessy-plus) |
| Zendure SolarFlow 800, 800 Plus, 800 Pro, 800 Pro 2, 1600 AC+, 2400 AC Pro/+, 3000 Mix AC+, 4000 Mix AC+ o 4000 Mix Pro | La dirección IP local del dispositivo y HEMS desactivado | **Zendure SolarFlow** | [Zendure](zendure.md) |
| Zonneplan Nexus con Solis S6-EH3P10K-H-ZP | Modbus TCP local activado en el inversor; retira físicamente el dongle de control de Zonneplan | **Zonneplan Nexus (Solis)** | [Zonneplan Nexus](solis-nexus.md) |
| Cualquier otra batería que ya lea otra integración de Home Assistant | Sus sensores de estado de carga y potencia, y su capacidad en kWh | **Other battery via Home Assistant entities** | [Otras baterías](generic-ha.md) |

![Selector de marca de batería](../../assets/screenshots/configuration/battery-brand-form.png){ width="650" style="display: block; margin: 0 auto;" }

La opción LilyGo es una vía de conexión independiente para una batería Marstek. Elígela solo cuando ESPHome ya exponga el puente como dispositivo en Home Assistant.

## Añade cada batería

1. Abre **Ajustes → Dispositivos y servicios → Añadir integración** y selecciona **Omnibattery**. En una instalación existente, abre Omnibattery y elige **Configurar**.
2. Elige el número de unidades de batería de la instalación. **0** significa sin baterías: Omnibattery gestiona entonces solo un [cargador VE](../ev-chargers.md#without-batteries). En una instalación existente, 0 elimina todas las baterías, sus dispositivos y sus entidades.
3. Selecciona la marca o vía de conexión de la primera batería.
4. Sigue su guía de configuración y repite los pasos de marca y conexión para cada unidad restante.
5. Completa los límites comunes de potencia y estado de carga.

![Deslizador de número de baterías](../../assets/screenshots/configuration/battery-slider.png){ width="650" style="display: block; margin: 0 auto;" }

![Formulario de configuración de batería](../../assets/screenshots/configuration/battery-config-form.png){ width="650" style="display: block; margin: 0 auto;" }

### Añadir, cambiar o eliminar una batería más adelante

En una instalación existente, **Configurar → Baterías** abre este menú:

![Menú Baterías de la configuración de Omnibattery](../../assets/screenshots/configuration/battery-add-change-form.png){ width="650" style="display: block; margin: 0 auto;" }

- **Añadir una batería** solo pregunta por la nueva.
- **Cambiar el número de baterías o sus ajustes** recorre tus baterías una a una. Si bajas el número, se eliminan las últimas.
- **Eliminar una batería** borra la que elijas, con su dispositivo y sus entidades. Solo aparece con dos o más baterías; si tienes una, pon el número a **0**.

## Ajustes comunes

| Ajuste | Qué cambia |
|---|---|
| **Name** | Identifica la batería en Home Assistant y en el panel de Omnibattery. |
| **Read-only (monitor only)** | Omnibattery lee la batería y nunca le envía órdenes. Consulta [batería de solo lectura](#bateria-de-solo-lectura). |
| **Max charge power** / **Max discharge power** | Limita lo que Omnibattery puede solicitar. Un límite de hardware comunicado por el dispositivo puede reducir el valor efectivo. |
| **Max SOC** / **Min SOC** | Establece el límite superior de carga y el límite inferior de descarga. SOC significa estado de carga. |
| **Charge hysteresis** | Evita ciclos rápidos tras llegar la batería a su límite superior. El mínimo es del 2%; consulta la [histéresis de carga](#histeresis-de-carga). |
| **Nominal capacity** | Activa los cálculos de energía almacenada y eficiencia cuando la batería no comunica su capacidad. |

La integración crea controles en tiempo de ejecución para los límites de estado de carga y potencia, así que puedes ajustarlos sin volver a ejecutar el asistente de configuración. **Battery Manual Control** reserva una batería para tus propias órdenes de carga, descarga o reposo; consulta el [control manual en una instalación con varias baterías](../../features/multi-battery.md#control-manual-por-bateria).

## Batería de solo lectura

Activa **Solo lectura** cuando a la batería la controla su propia aplicación u otra integración y solo quieres verla en Omnibattery. Hay dos sitios: el interruptor **Solo lectura** al final de **Controles** en la tarjeta de la batería, que pregunta antes de cambiar nada, y la casilla **Read-only (monitor only)** del formulario de configuración. Todas las marcas de la tabla de arriba tienen los dos; **Other battery via Home Assistant entities** siempre es de solo lectura.

Una batería de solo lectura:

- conserva sus sensores y su tarjeta en el panel, que muestra la etiqueta *Solo lectura*, y cuenta en el consumo de la casa;
- no recibe ninguna orden: ni de potencia, ni cambios de control o de modo, ni límites al arrancar o parar Home Assistant;
- de sus entidades de número, selector, interruptor y botón conserva solo el interruptor **Solo lectura**, y el modelo de su dispositivo termina en *(read-only)*;
- queda fuera del reparto de potencia, de los planes y del ahorro, como cualquier [batería que Omnibattery no puede controlar](generic-ha.md).

En los dos casos la integración se recarga, lo que tarda unos segundos. Si Omnibattery estaba controlando la batería, le envía una última parada (0 W) antes de aplicar el cambio; después vuelve a poner la batería en su propio modo desde su aplicación (la estrategia en una Sessy, por ejemplo). Una Anker queda en *Self Consumption*, porque su app no puede salir de *Third-Party Control*; elige otro modo en la app si lo prefieres.

!!! note "Una sola conexión a la vez"
    Algunas baterías aceptan una única conexión local: una Marstek Venus v3 o una AlphaESS, por ejemplo. Mientras Omnibattery lee una de ellas, otra integración no puede leerla por esa misma conexión. La aplicación del fabricante sigue funcionando.

## Histéresis de carga

Cuando una batería llega a su límite superior, Omnibattery anota el SOC de ese momento y deja de cargarla. La carga solo se reanuda cuando el SOC baja **por debajo** de ese valor menos la histéresis. Con un SOC máximo del 90% y el 2% predeterminado, la batería vuelve a cargar solo cuando su SOC está por debajo del 88%.

El mínimo del 2% es deliberado y no se puede reducir. Cerca del tope, el SOC que comunica la batería oscila y suele cambiar a saltos de un punto entero. Con un margen menor, ese ruido bastaría para reanudar la carga una y otra vez en el límite superior. Cada reanudación activa y desactiva el relé de la batería; evitar esos ciclos continuos reduce su desgaste y preserva la vida útil de la batería.

!!! note "Autoconsumo en el tope"
    Algunas baterías, como algunos modelos de Anker, consumen un poco de su propia energía en reposo. Una vez llenas, su SOC puede bajar poco a poco del 90% al 88% sin descargar hacia la vivienda. Es lo esperado: la batería sigue dentro de la banda de histéresis y Omnibattery no la recarga. Si quieres que termine el día más alta, sube el **SOC máximo** en lugar de intentar quitar la histéresis.

## Si la vía de batería no está clara

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| Tu modelo no aparece en la tabla | El driver podría admitir una familia aún no documentada, o el modelo podría no ser compatible | Compara el nombre exacto del modelo con la página de marca correspondiente antes de configurarlo |
| El asistente no puede conectarse | Falta una opción del producto, protocolo local, dirección o credencial | Completa la lista **Antes de empezar** de la página de la marca |
| La batería se conecta pero ignora órdenes | El modo de gestión energética del fabricante sigue teniendo el control | Comprueba el ajuste específico de la app de la marca y **Battery Manual Control** |
| Un límite es menor de lo previsto | La envolvente detectada del dispositivo es menor que el límite de software configurado | Comprueba la tabla del modelo y el límite comunicado por la batería |

??? "Detalles avanzados"
    Omnibattery solicita cada batería por separado, por lo que pueden mezclarse marcas compatibles en una instalación. Los límites individuales de cada batería siempre se aplican incluso cuando están configurados límites de carga o descarga a nivel del sistema. Establecer cualquiera de los límites del sistema en `0 W` desactiva ese límite.

    Los límites de potencia y estado de carga en tiempo de ejecución se conservan y restauran después de reiniciar Home Assistant. **Battery Manual Control** primero verifica un objetivo en reposo, saca la batería del grupo automático y también restaura ese control tras el reinicio.

    Una carga en la salida de respaldo de una batería no cambia cómo la controla Omnibattery. Para alimentar una casa entera desde la salida de respaldo, saca esa batería del control automático con **Battery Manual Control**. La excepción es un inversor Huawei que informa de que pasa a off-grid: queda fuera del control automático durante el corte y `5 min` después de que vuelva la red.

    Configuración relacionada:

    - [Franjas horarias](../time-slots.md) controla cuándo las baterías pueden cargar o descargar.
    - [Carga predictiva](../predictive-charging/index.md) puede programar la carga desde la red.
    - [Gestión de varias baterías](../../features/multi-battery.md) explica el reparto de potencia y el control manual.
