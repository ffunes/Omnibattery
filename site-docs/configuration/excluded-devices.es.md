# Configurar una carga grande o un cargador para vehículos eléctricos

Agregue un dispositivo aquí cuando su demanda necesite un tratamiento de batería diferente al del resto de la casa. Esta página cubre los sensores y los campos de configuración; [Cargar exclusión](../features/load-exclusion.md) explica qué comportamiento elegir y qué hace.

## ¿Lo necesito?

**Úselo si** desea agregar una carga grande, como un cargador de vehículo eléctrico (EV), una caja de pared, una bomba de calor o un calentador de inmersión, que la batería debe ignorar total o parcialmente.

**No lo necesita si** la batería debe tratar el dispositivo exactamente como la demanda doméstica normal.

## Antes de empezar

- Para un dispositivo con medidor, prepare un **sensor de potencia del dispositivo** numérico en vatios.
- Para el control dinámico de energía (DPC), también prepare un **Sensor de carga EV/activo del dispositivo** que informa cuando el dispositivo solicita energía.
- Para un cargador de vehículos eléctricos sin telemetría de potencia, prepare ese sensor de actividad en lugar de un sensor de vatios.
- Decide si tu sensor principal de casa/red ya incluye el consumo de este dispositivo.
- Opcional: preparar un sensor de energía para la demanda que aún se espera hoy y una entidad de presencia cuando la carga predictiva deba reservar energía solar para el dispositivo.
- Opcional: prepara una entidad de fecha y hora con el momento en que el dispositivo prevé terminar cuando la carga predictiva deba dejarle libre importación de red. Consulta [Carga prevista](#carga-prevista).

## Cómo activarlo

1. Abra **Configuración → Dispositivos y servicios → Omnibattery → Configurar → Dispositivos excluidos**, habilite **Configurar dispositivos especiales** y agregue un dispositivo.
2. Seleccione **Sensor de energía del dispositivo**. Para un cargador de solo estado, déjelo vacío, seleccione **Dispositivo activo/sensor de carga EV** y habilite **Cargador EV sin telemetría de energía**.
3. Configure **El consumo está incluido en el sensor de consumo del hogar** mediante la prueba siguiente.
4. Seleccione el comportamiento que necesita: **Permitir usar excedente solar (no cargar la batería)**, **El dispositivo tiene control dinámico de energía** o **Cubrir la casa mientras el dispositivo está activo**. Utilice la [guía de comportamiento](../features/load-exclusion.md) antes de combinarlos.
5. Opcional: agregue **Demanda restante prevista (kWh)** y su entidad de presencia, y los campos de la [carga prevista](#carga-prevista), luego guarde el dispositivo.

```text
Main sensor measures the whole home, including this device
→ Enable "Consumption is included in home consumption sensor"

Main sensor measures only the domestic circuit and cannot see this device
→ Leave it disabled
```

![Configurar un dispositivo excluido](../assets/screenshots/configuration/excluded-device-form.png){ width="650" style="display: block; margin: 0 auto;"}

## Carga prevista

Algunos dispositivos eligen sus propias horas: evcc, por ejemplo, carga un coche en las horas más baratas antes de una hora fijada. Si le dices a Omnibattery cuándo prevé terminar el dispositivo, la carga predictiva calcula cuándo consumirá de la red, deja libre esa parte del **Máximo de importación de red** en esos cuartos de hora y carga la batería antes o después, según el precio. El plan de la batería nunca la descarga para el dispositivo ni compra energía para él.

!!! important "Solo dispositivos dentro del contador principal"
    Solo reserva importación de red un dispositivo con **El consumo está incluido en el sensor de consumo del hogar** activado. Un dispositivo fuera del contador principal, o uno marcado como **Cargador VE sin telemetría de potencia**, ignora estos campos.

| Campo | Qué indicar |
|---|---|
| **Fin de la carga prevista (opcional)** | El momento en que el dispositivo prevé haber terminado: un sensor de marca de tiempo, un ayudante de fecha y hora o una entidad `datetime`. Una hora sin zona horaria se lee como hora local de Home Assistant. |
| **Potencia máxima de carga (W)** | La potencia más alta que consume el dispositivo mientras carga, por ejemplo `11000` para un wallbox trifásico de 16 A. Omnibattery no regula la potencia del dispositivo: el dato solo le dice al plan cuántas horas ocupa la carga. Obligatoria si hay fin. |
| **Demanda restante prevista (kWh)** | La energía que al dispositivo le queda por consumir. Obligatoria si hay fin. |

Cómo se coloca la reserva:

- Las horas se **estiman**. Omnibattery divide la energía entre la potencia y toma esa cantidad de los cuartos de hora más baratos entre ahora y el fin, según los precios con los que planifica, a igual precio los más tardíos, y primero los cuartos de hora posteriores al último precio publicado. Si la energía no cabe antes del fin, se reserva todo desde ahora hasta el fin. Con Franjas horarias no hay precios, así que la estimación es un solo bloque pegado al fin. El dispositivo puede planificar de otra forma, por ejemplo con otra tarifa, así que la estimación puede diferir de lo que hace de verdad. Si el dispositivo ya está consumiendo en un cuarto de hora que la estimación dejó fuera, Omnibattery supone que sigue desde ahora hasta completar su energía y vuelve a planificar una vez.
- Un dispositivo con horario fijo, como un temporizador de 14:00 a 16:00, no se coloca en sus propias horas: la estimación lo pone en las horas más baratas antes del fin.
- **Sin dato de energía no hay reserva:** con fin pero sin energía legible, no se reserva nada.
- La reserva es la potencia completa del dispositivo: **Dispositivo – % excluido** no la escala.
- Con **Dispositivo – Excedente Solar** activado, el sol va primero al dispositivo: toma el excedente solar previsto, hasta su potencia máxima, mientras le queden horas de red por delante, y solo el resto de la energía se coloca en las horas más baratas y se reserva de la red. En esas horas de red toma también primero el excedente de cada cuarto de hora. Ese excedente deja de contar para la batería. El sol posterior a su última hora de red no cuenta: para entonces ya ha terminado. Si el dispositivo no aprovecha el sol previsto, la reserva de red vuelve a crecer y el plan se reconstruye. Mientras hay sol previsto, un consumo por debajo de la **Potencia máxima de carga** fuera de sus horas de red se toma por sol; a potencia máxima, por su propio plan. Con el interruptor desactivado, toda la energía se supone de red.
- Precio en tiempo real no tiene plan, así que no reserva nada.

| Situación | Qué pasa |
|---|---|
| El fin lee `unknown` (sin plan) | No se reserva nada |
| El fin no está disponible | El último fin leído sigue contando hasta que pasa, o durante 60 minutos desde esa lectura si es antes; después no se reserva nada |
| El fin ya ha pasado | No se reserva nada |
| Faltan más de 7 días para el fin | No se reserva nada y el registro muestra un aviso |
| La energía es `0`, **Dispositivo – Activo** está desactivado o **Entidad de presencia para la demanda restante (opcional)** indica que el dispositivo no está | No se reserva nada |
| El fin pasa del final del plan | Solo se reserva la parte dentro del plan |

### Receta: evcc

Con la integración de evcc para Home Assistant (ha-evcc), usa las entidades del punto de carga:

| Campo | Entidad |
|---|---|
| **Fin de la carga prevista (opcional)** | `sensor.evcc_<punto_de_carga>_plan_projected_end` |
| **Demanda restante prevista (kWh)** | `sensor.evcc_<punto_de_carga>_charge_remaining_energy` |
| **Potencia máxima de carga (W)** | La potencia máxima del punto de carga, por ejemplo `11000` |
| **Entidad de presencia para la demanda restante (opcional)** | `binary_sensor.evcc_<punto_de_carga>_connected` |

- evcc publica cuándo termina su plan, no sus franjas. Por eso las horas se estiman, no se copian.
- `charge_remaining_energy` cuenta hasta el límite de carga del vehículo, que puede ser más de lo que necesita el plan (un plan al 50% con el límite al 80%). Entonces se reserva más de lo necesario.

### Receta: cualquier carga que elige sus horas más baratas

Para una carga que dejas funcionar en las horas más baratas antes de una hora fijada:

1. En **Ajustes → Dispositivos y servicios → Ayudantes**, crea un ayudante **Fecha y/u hora** con fecha y hora, para el fin.
2. Crea un ayudante de sensor **Plantilla** para la energía, con unidad de medida `kWh`; sin unidad se ignora. Debe marcar `0` cuando no hay nada programado: el mismo sensor reserva también la previsión solar de hoy para el dispositivo. Para una cantidad fija hasta que pase el fin:

    ```jinja
    {{ 2.5 if state_attr('input_datetime.TU_AYUDANTE_DE_FIN', 'timestamp') > as_timestamp(now()) else 0 }}
    ```

3. En el dispositivo excluido, selecciona el ayudante como fin y el sensor como **Demanda restante prevista (kWh)**, e indica la potencia del dispositivo.
4. Ajusta el ayudante cada vez que programes la carga, desde el panel o desde la automatización que la arranca.

Una cifra fija no baja mientras la carga funciona, así que esa cantidad entera sigue reservada en el tiempo que queda hasta el fin. Cuando pasa el fin no se reserva importación de red, y la plantilla de arriba marca `0`, así que tampoco se reserva sol.

## lo que veras

Cada dispositivo guardado expone controles en vivo en el dispositivo del sistema Omnibattery:

| Controlar | Disponibilidad |
|---|---|
| **Dispositivo – Habilitado** | Cada dispositivo configurado |
| **Dispositivo – Excedente solar** | Cada dispositivo configurado; setup determina su estado inicial |
| **Dispositivo – Control dinámico de potencia** | Dispositivos medidos; setup determina su estado inicial |
| **Dispositivo – Portada de portada** | Cada dispositivo configurado; setup determina su estado inicial |
| **Dispositivo – % de exclusión** | Dispositivos medidos; la tarjeta lo muestra solo para dispositivos excluidos, porque no tiene efecto en un dispositivo adicional |
| **Dispositivo – Estado** | Cada dispositivo configurado; qué hace Omnibattery con él ahora mismo |

Estas entidades le permiten pausar o cambiar el comportamiento guardado sin volver a abrir la configuración. Consulte [Cargar exclusión](../features/load-exclusion.md#que-veras) para conocer el efecto de cada control.

Con una carga prevista, **Dispositivo – Estado** muestra también el fin leído y su estado como atributos: `planned_window_end` y `planned_window_status` (`valid`, `no_plan`, `past`, `invalid` o `no_energy`). `valid` significa que el fin se leyó, no que haya algo reservado: un dispositivo desactivado o ausente, o una energía de `0`, también muestra `valid`. La [cronología diaria de operación](../features/daily-operation-timeline.md) dibuja como **Carga prevista** los kWh que se dejan libres en cada cuarto de hora y, con **Dispositivo – Excedente Solar** activado, los que el dispositivo prevé tomar del sol.

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| El formulario requiere un sensor de potencia | El dispositivo está configurado como carga medida | Seleccione un sensor de vatios numérico o habilite **Cargador EV sin telemetría de energía** y proporcione un sensor de actividad |
| El control dinámico de potencia no se puede guardar | Falta el sensor de actividad requerido | Seleccione **Dispositivo activo/sensor de carga EV** |
| La batería compensa la cantidad incorrecta | La opción incluida en el consumo no coincide con el contador principal | Compruebe si cambiar el dispositivo cambia la lectura del sensor principal |
| La batería carga o descarga un momento cada vez que el dispositivo se enciende o se apaga | El sensor de potencia del dispositivo se actualiza más tarde que el contador principal, así que durante un instante se resta la potencia antigua del dispositivo a la lectura nueva del contador | Usa un sensor de potencia que se actualice al menos tan a menudo como el contador principal. Un retraso de una fracción de segundo, como el de un sensor de plantilla, se absorbe; el de un enchufe consultado cada varios segundos, no |
| **Cover Home** no tiene ningún efecto útil | Faltan datos de Solar Surplus o producción solar externa | Habilite Solar Surplus y configure el sensor de producción solar en **Sensores** |
| La carga predictiva reserva energía para un vehículo eléctrico ausente | El sensor de demanda permanece por encima de cero tras la desconexión | Configure **Entidad de presencia para la demanda restante (opcional)** usando una entidad conectada/presente confiable |
| Falta un control de tiempo de ejecución | La definición del dispositivo no habilita ese comportamiento o su entidad está deshabilitada | Vuelva a abrir la configuración del dispositivo y verifique las entidades deshabilitadas del dispositivo Omnibattery |
| La carga prevista no se puede guardar | Falta la potencia o el sensor de energía | Indica **Potencia máxima de carga (W)** y selecciona **Demanda restante prevista (kWh)** |
| No se reserva nada para la carga prevista | Sin plan, sin energía legible, el fin ya pasó o el dispositivo está fuera del contador principal | `planned_window_status` en **Dispositivo – Estado** (no aparece para un dispositivo fuera del contador principal ni para un cargador solo con estado) |
| Los cuartos de hora reservados no coinciden con el plan del propio dispositivo | Solo se conoce el fin, así que las horas se estiman | Si el dispositivo planifica con los mismos precios que Omnibattery |
| Se reserva más energía de la que necesita el dispositivo | El sensor de energía cuenta más que el plan, como la energía restante de evcc, que llega hasta el límite de carga del vehículo | Un sensor de demanda restante con lo que necesita el plan |

??? "Detalles avanzados"
    **Requisitos de campo**

    Omnibattery admite hasta 4 dispositivos especiales configurados. Un dispositivo excluido normal requiere un sensor de potencia numérico. Una nueva configuración de EV de solo estado requiere un sensor de actividad. El control dinámico de energía también requiere un sensor de actividad y es significativo solo con Solar Surplus habilitado. Cover Home requiere Solar Surplus y un sensor externo de producción solar.

    Las entradas EV existentes de solo estado que almacenaron su entidad de estado en **Sensor de potencia del dispositivo** siguen siendo compatibles. La detección de actividad acepta `on` binario y palabras de carga sin distinguir entre mayúsculas y minúsculas.

    **Demanda restante prevista**

    El sensor opcional debe informar energía convertible como `Wh`, `kWh` o `MJ`. Omnibattery lo utiliza sólo cuando **El consumo está incluido en el sensor de consumo del hogar** está habilitado. Se omiten los dispositivos eléctricos estatales porque su demanda ya está representada por la previsión de consumo. El porcentaje de exclusión del tiempo de ejecución escala la cantidad reservada así como la corrección de carga.

    La reserva no puede exceder el resto solar después del margen de seguridad predictivo:

    ```text
    claim = min(expected remaining demand, remaining solar after safety margin)
    solar available to the battery = remaining solar after safety margin - claim
    ```

    Si el valor de la demanda no está disponible, es desconocido, no es numérico o no es una unidad de energía, no se realiza ningún reclamo. La entidad de presencia opcional evita reservar energía solar cuando una integración upstream sigue informando la demanda de un dispositivo desconectado. Valores de estado completo `on`, `true`, `home`, `present`, `connected`/`plugged`/`plugged in` (EN), `verbunden` (DE), `aangesloten`/`aanwezig` (NL), `connesso` (IT), `connecté`/`branché` (FR), `conectado` (ES/PT), `connectat` (CA) y `charging`/`cargando`/`laden` cuentan como presentes. La coincidencia es completa, nunca un fragmento, porque una frase negativa contiene su propia frase positiva: `disconnected` contiene `connected`. Los estados compuestos desconocidos, no disponibles, faltantes y no coincidentes (`Connected, not charging`) cuentan como ausentes; utilice un sensor binario si el estado de un texto es ambiguo. Dejar el campo vacío siempre cuenta como un sensor de demanda válido.

    Los usuarios de evcc pueden seleccionar `sensor.evcc_<loadpoint>_charge_remaining_energy` y vincularlo con `binary_sensor.evcc_<loadpoint>_connected`.

    La reserva se distribuye en proporción a la energía en los intervalos solares restantes de hoy. Una [carga prevista](#carga-prevista) le dice a Omnibattery cuándo consumirá el dispositivo; la energía que coloca no se vuelve a reclamar del sol. El pronóstico de mañana no se reduce en una proyección cruzada a medianoche. La carga predictiva puede volver a planificarse cuando el reclamo cambia en al menos 2 kWh, esperando 15 minutos tras una de esas replanificaciones, luego 30 y luego una hora mientras se sigan encadenando, y de nuevo 15 tras una hora de calma; un reclamo que baja espera siempre solo 15 minutos. Los diagnósticos publican el valor actual como `excluded_demand_claim_kwh` junto con `solar_surplus_kwh` y `solar_available_to_battery_kwh` en **Carga predictiva activa**.

    **Carga prevista**

    La carga prevista estrecha el techo de carga desde red de cada cuarto de hora; nunca se suma al consumo de la casa:

    ```text
    grid charge ≤ Maximum grid import − planned load − household net load
    ```

    Cuando la carga prevista sola llega al Máximo de importación de red, el plan no carga la batería desde la red en ese cuarto de hora y busca otros. En los cuartos de hora con carga prevista, Precio dinámico no planifica venta a precio alto, porque esa energía iría al dispositivo. La predescarga para hacer sitio al sol sí se planifica ahí: sin ella se perdía más sol. Un cambio en el plan del dispositivo puede reconstruir el plan; consulta [Precio dinámico](predictive-charging/dynamic-pricing.md#reevaluacion-automatica).
