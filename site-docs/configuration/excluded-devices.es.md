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
- Opcional: prepara entidades de fecha y hora con el inicio y el fin de la próxima ejecución del dispositivo cuando la carga predictiva deba dejarle libre importación de red. Consulta [Ventana planificada](#ventana-planificada).

## Cómo activarlo

1. Abra **Configuración → Dispositivos y servicios → Omnibattery → Configurar → Dispositivos excluidos**, habilite **Configurar dispositivos especiales** y agregue un dispositivo.
2. Seleccione **Sensor de energía del dispositivo**. Para un cargador de solo estado, déjelo vacío, seleccione **Dispositivo activo/sensor de carga EV** y habilite **Cargador EV sin telemetría de energía**.
3. Configure **El consumo está incluido en el sensor de consumo del hogar** mediante la prueba siguiente.
4. Seleccione el comportamiento que necesita: **Permitir usar excedente solar (no cargar la batería)**, **El dispositivo tiene control dinámico de energía** o **Cubrir la casa mientras el dispositivo está activo**. Utilice la [guía de comportamiento](../features/load-exclusion.md) antes de combinarlos.
5. Opcional: agregue **Demanda restante esperada (kWh)** y su entidad de presencia, y los campos de la [ventana planificada](#ventana-planificada), luego guarde el dispositivo.

```text
Main sensor measures the whole home, including this device
→ Enable "Consumption is included in home consumption sensor"

Main sensor measures only the domestic circuit and cannot see this device
→ Leave it disabled
```

![Configurar un dispositivo excluido](../assets/screenshots/configuration/excluded-device-form.png){ width="650" style="display: block; margin: 0 auto;"}

## Ventana planificada

Algunos dispositivos planifican su propio funcionamiento: evcc, por ejemplo, elige las horas más baratas para cargar un coche. Si le dices a Omnibattery cuándo consumirá el dispositivo de la red y cuánto, la carga predictiva deja libre esa parte del **Máximo de importación de red** en esos cuartos de hora y carga la batería antes o después, según el precio. El plan de la batería nunca la descarga para el dispositivo ni compra energía para él.

!!! important "Solo dispositivos dentro del contador principal"
    Solo reserva importación de red un dispositivo con **El consumo está incluido en el sensor de consumo del hogar** activado. Un dispositivo fuera del contador principal, o uno marcado como **Cargador VE sin telemetría de potencia**, ignora estos campos.

| Campo | Qué indicar |
|---|---|
| **Ventana planificada: inicio (opcional)** y **Ventana planificada: fin (opcional)** | El inicio y el fin de la próxima ejecución del dispositivo: un sensor de marca de tiempo, un ayudante de fecha y hora o una entidad `datetime`. Indica los dos o ninguno. Una hora sin zona horaria se lee como hora local de Home Assistant. |
| **Energía planificada pendiente (kWh, opcional)** | Energía que al dispositivo le queda por consumir dentro de la ventana. Si está vacío o no se puede leer, se usa **Demanda restante prevista (kWh)**. Una ventana necesita uno de los dos. |
| **Potencia durante la ventana planificada (W)** | Lo que consume el dispositivo mientras funciona, por ejemplo `11000` para un wallbox trifásico de 16 A. Obligatoria con una ventana o franjas. |
| **Entidad con las franjas planificadas (opcional)** | Un sensor que lista las franjas exactas. Si su lista es utilizable, se usa en lugar del inicio y el fin. Consulta [Franjas exactas](#franjas-exactas). |

Cómo se coloca la reserva:

- Las **franjas exactas** se reservan tal cual. No necesitan sensor de energía.
- **Solo inicio y fin:** las franjas se **estiman**. Omnibattery divide la energía entre la potencia; si eso llena la ventana, reserva la ventana entera. Si no, toma los cuartos de hora más baratos de la ventana según los precios con los que planifica, a igual precio los más tardíos, y primero los cuartos de hora posteriores al último precio publicado. Con Franjas horarias no hay precios, así que la estimación es un solo bloque pegado al final de la ventana. El dispositivo puede planificar de otra forma, por ejemplo con otra tarifa, así que la estimación puede diferir de lo que hace de verdad. Si el dispositivo ya está consumiendo en un cuarto de hora que la estimación dejó fuera, Omnibattery supone que sigue desde ahora hasta completar su energía y vuelve a planificar una vez.
- **Sin dato de energía no hay reserva:** con inicio y fin pero sin energía legible, no se reserva nada.
- La reserva es la potencia completa del dispositivo: **Dispositivo – % excluido** no la escala.
- Con **Dispositivo – Excedente Solar** activado, el dispositivo toma primero el excedente solar previsto de cada cuarto de hora y solo el resto se reserva de la red. Ese excedente deja de contar para la batería.
- Precio en tiempo real no tiene plan, así que no reserva nada.

| Situación | Qué pasa |
|---|---|
| Inicio y fin leen `unknown` (sin plan) | No se reserva nada |
| Inicio o fin no está disponible, o solo se puede leer uno de los dos | La última ventana leída sigue contando hasta su fin, o durante 60 minutos desde esa lectura si es antes; después no se reserva nada |
| La ventana ya ha empezado | Solo cuenta la parte que queda |
| La ventana ya ha terminado | No se reserva nada |
| El fin es igual o anterior al inicio, o más de 7 días posterior | No se reserva nada y el registro muestra un aviso |
| La energía es `0`, **Dispositivo – Activo** está desactivado o **Entidad de presencia para la demanda restante (opcional)** indica que el dispositivo no está | No se reserva nada |
| La ventana pasa del final del plan | Solo se reserva la parte dentro del plan |

### Receta: evcc

Con la integración de evcc para Home Assistant (ha-evcc), usa las entidades del punto de carga:

| Campo | Entidad |
|---|---|
| **Ventana planificada: inicio (opcional)** | `sensor.evcc_<punto_de_carga>_plan_projected_start` |
| **Ventana planificada: fin (opcional)** | `sensor.evcc_<punto_de_carga>_plan_projected_end` |
| **Energía planificada pendiente (kWh, opcional)** | `sensor.evcc_<punto_de_carga>_charge_remaining_energy`, o déjalo vacío si ese sensor ya es la **Demanda restante prevista (kWh)** |
| **Potencia durante la ventana planificada (W)** | La potencia máxima del punto de carga, por ejemplo `11000` |
| **Entidad de presencia para la demanda restante (opcional)** | `binary_sensor.evcc_<punto_de_carga>_connected` |

- evcc publica solo el primer inicio y el último fin de su plan. Por eso un plan con huecos se estima, no se copia.
- `charge_remaining_energy` cuenta hasta el límite de carga del vehículo, que puede ser más de lo que necesita el plan (un plan al 50% con el límite al 80%). Entonces se reserva más de lo necesario.

### Franjas exactas

Para un dispositivo o script que conoce sus franjas exactas, apunta **Entidad con las franjas planificadas (opcional)** a un sensor con un atributo `slots` o `plan` que contenga una lista como esta:

```yaml
slots:
  - start: "2026-12-12T01:00:00+01:00"
    end: "2026-12-12T02:30:00+01:00"
  - start: "2026-12-12T04:00:00+01:00"
    end: "2026-12-12T05:00:00+01:00"
    power_w: 7400
```

- Cada franja necesita `start` y `end` como fechas ISO con hora. `power_w` o `energy_kwh` por franja son opcionales; sin ellos se aplica **Potencia durante la ventana planificada (W)**. Las demás claves, como el `value` de evcc (un precio), se ignoran.
- Las franjas pasadas se descartan. Si dos franjas se solapan, la anterior se queda con ese tiempo.
- Una lista vacía significa sin plan: no se reserva nada, aunque haya inicio y fin.
- Una lista que no se puede leer, o una entidad no disponible, se ignora, y se usan el inicio y el fin si están configurados.

### Receta: cualquier carga programable

Para una carga que programas tú, como un termo eléctrico con temporizador:

1. En **Ajustes → Dispositivos y servicios → Ayudantes**, crea dos ayudantes **Fecha y/u hora** con fecha y hora, uno para el inicio y otro para el fin.
2. Crea un ayudante de sensor **Plantilla** para la energía, con unidad de medida `kWh`; sin unidad se ignora. Para una cantidad fija, la plantilla es solo el número, por ejemplo `2.5`.
3. En el dispositivo excluido, selecciona los dos ayudantes y el sensor, e indica la potencia del dispositivo.
4. Ajusta los dos ayudantes cada vez que programes la carga, desde el panel o desde la automatización que la arranca.

Una cifra fija no baja mientras la carga funciona, así que esa cantidad entera sigue reservada en lo que queda de ventana. Cuando pasa el fin no se reserva nada, así que no hay nada que borrar después.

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

Con una ventana planificada, **Dispositivo – Estado** muestra también la ventana leída y su estado como atributos: `planned_window_start`, `planned_window_end` y `planned_window_status` (`valid`, `no_plan`, `past`, `invalid` o `no_energy`). `valid` significa que la ventana se leyó, no que haya algo reservado: un dispositivo desactivado o ausente, o una energía de `0`, también muestra `valid`. La [cronología diaria de operación](../features/daily-operation-timeline.md) dibuja como **Carga prevista** los kWh que se dejan libres en cada cuarto de hora.

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| El formulario requiere un sensor de potencia | El dispositivo está configurado como carga medida | Seleccione un sensor de vatios numérico o habilite **Cargador EV sin telemetría de energía** y proporcione un sensor de actividad |
| El control dinámico de potencia no se puede guardar | Falta el sensor de actividad requerido | Seleccione **Dispositivo activo/sensor de carga EV** |
| La batería compensa la cantidad incorrecta | La opción incluida en el consumo no coincide con el contador principal | Compruebe si cambiar el dispositivo cambia la lectura del sensor principal |
| **Cover Home** no tiene ningún efecto útil | Faltan datos de Solar Surplus o producción solar externa | Habilite Solar Surplus y configure el sensor de producción solar en **Sensores** |
| La carga predictiva reserva energía para un vehículo eléctrico ausente | El sensor de demanda permanece por encima de cero tras la desconexión | Configure **Entidad de presencia para la demanda restante (opcional)** usando una entidad conectada/presente confiable |
| Falta un control de tiempo de ejecución | La definición del dispositivo no habilita ese comportamiento o su entidad está deshabilitada | Vuelva a abrir la configuración del dispositivo y verifique las entidades deshabilitadas del dispositivo Omnibattery |
| La ventana planificada no se puede guardar | Solo hay una fecha, o falta la potencia o la energía | Indica inicio y fin juntos, **Potencia durante la ventana planificada (W)**, y **Energía planificada pendiente (kWh, opcional)** o **Demanda restante prevista (kWh)** |
| No se reserva nada para la ventana planificada | Sin plan, sin energía legible, la ventana ya terminó o el dispositivo está fuera del contador principal | `planned_window_status` en **Dispositivo – Estado** (no aparece para un dispositivo fuera del contador principal ni para un cargador solo con estado) |
| Los cuartos de hora reservados no coinciden con el plan del propio dispositivo | Solo se conocen inicio y fin, así que las franjas se estiman | Una [entidad con las franjas exactas](#franjas-exactas) |
| Se reserva más energía de la que necesita el dispositivo | El sensor de energía cuenta más que el plan, como la energía restante de evcc, que llega hasta el límite de carga del vehículo | Un sensor de energía con lo que necesita el plan |

??? "Detalles avanzados"
    **Requisitos de campo**

    Omnibattery admite hasta 4 dispositivos especiales configurados. Un dispositivo excluido normal requiere un sensor de potencia numérico. Una nueva configuración de EV de solo estado requiere un sensor de actividad. El control dinámico de energía también requiere un sensor de actividad y es significativo solo con Solar Surplus habilitado. Cover Home requiere Solar Surplus y un sensor externo de producción solar.

    Las entradas EV existentes de solo estado que almacenaron su entidad de estado en **Sensor de potencia del dispositivo** siguen siendo compatibles. La detección de actividad acepta `on` binario y palabras de carga sin distinguir entre mayúsculas y minúsculas.

    **Demanda restante esperada**

    El sensor opcional debe informar energía convertible como `Wh`, `kWh` o `MJ`. Omnibattery lo utiliza sólo cuando **El consumo está incluido en el sensor de consumo del hogar** está habilitado. Se omiten los dispositivos eléctricos estatales porque su demanda ya está representada por la previsión de consumo. El porcentaje de exclusión del tiempo de ejecución escala la cantidad reservada así como la corrección de carga.

    La reserva no puede exceder el resto solar después del margen de seguridad predictivo:

    ```text
    claim = min(expected remaining demand, remaining solar after safety margin)
    solar available to the battery = remaining solar after safety margin - claim
    ```

    Si el valor de la demanda no está disponible, es desconocido, no es numérico o no es una unidad de energía, no se realiza ningún reclamo. La entidad de presencia opcional evita reservar energía solar cuando una integración upstream sigue informando la demanda de un dispositivo desconectado. Valores de estado completo `on`, `true`, `home`, `present`, `connected`/`plugged`/`plugged in` (EN), `verbunden` (DE), `aangesloten`/`aanwezig` (NL), `connesso` (IT), `connecté`/`branché` (FR), `conectado` (ES/PT), `connectat` (CA) y `charging`/`cargando`/`laden` cuentan como presentes. La coincidencia es completa, nunca un fragmento, porque una frase negativa contiene su propia frase positiva: `disconnected` contiene `connected`. Los estados compuestos desconocidos, no disponibles, faltantes y no coincidentes (`Connected, not charging`) cuentan como ausentes; utilice un sensor binario si el estado de un texto es ambiguo. Dejar el campo vacío siempre cuenta como un sensor de demanda válido.

    Los usuarios de evcc pueden seleccionar `sensor.evcc_<loadpoint>_charge_remaining_energy` y vincularlo con `binary_sensor.evcc_<loadpoint>_connected`.

    La reserva se distribuye en proporción a la energía en los intervalos solares restantes de hoy. Una [ventana planificada](#ventana-planificada) le dice a Omnibattery cuándo consumirá el dispositivo; la energía que coloca no se vuelve a reclamar del sol. El pronóstico de mañana no se reduce en una proyección cruzada a medianoche. La carga predictiva puede volver a planificarse cuando el reclamo cambia en al menos 2 kWh, con al menos 15 minutos entre esas evaluaciones y no más de 4 evaluaciones basadas en reclamo por día. Los diagnósticos publican el valor actual como `excluded_demand_claim_kwh` junto con `solar_surplus_kwh` y `solar_available_to_battery_kwh` en **Carga predictiva activa**.

    **Ventana planificada**

    La carga prevista estrecha el techo de carga desde red de cada cuarto de hora; nunca se suma al consumo de la casa:

    ```text
    grid charge ≤ Maximum grid import − planned load − household net load
    ```

    Cuando la carga prevista sola llega al Máximo de importación de red, el plan no carga la batería desde la red en ese cuarto de hora y busca otros. En los cuartos de hora con carga prevista, Precio dinámico no planifica venta a precio alto, porque esa energía iría al dispositivo. La predescarga para hacer sitio al sol sí se planifica ahí: sin ella se perdía más sol. Un cambio en el plan del dispositivo puede reconstruir el plan; consulta [Precio dinámico](predictive-charging/dynamic-pricing.md#reevaluacion-automatica).
