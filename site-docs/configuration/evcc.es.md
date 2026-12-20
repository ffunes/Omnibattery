# evcc

evcc carga el coche; Omnibattery planifica la batería alrededor del plan de evcc. Omnibattery copia las horas en las que evcc va a cargar, deja libre esa parte del **Máximo de importación de red** en ellas y carga la batería antes o después, según el precio.

## ¿Lo necesito?

**Úsalo si** evcc controla tu wallbox y usas la carga predictiva con **Máximo de importación de red**. Sin esto, el plan de la batería no conoce el plan de evcc y puede reservar las mismas horas baratas.

**No lo necesitas si** quieres que sea Omnibattery quien controle el wallbox: usa el [cargador VE gestionado](ev-chargers.md). Nunca configures los dos para el mismo wallbox.

## Antes de empezar

- La integración [ha-evcc](https://github.com/marq24/ha-evcc) instalada y conectada a evcc.
- Home Assistant llega a evcc en la dirección que usa ha-evcc. Omnibattery lee el plan del propio evcc cada 30 segundos; evcc no pide contraseña para ello.
- El wallbox medido por tu contador de red: solo reserva importación de red un dispositivo con **El consumo está incluido en el sensor de consumo del hogar**.

## Cómo configurarlo

1. Abre **Configuración → Dispositivos y servicios → Omnibattery → Configurar → Dispositivos excluidos**, activa **Configurar dispositivos especiales** y añade el wallbox como [dispositivo excluido](excluded-devices.md), con su sensor de potencia.
2. Rellena:

| Campo | Entidad |
|---|---|
| **Fin de la carga prevista (opcional)** | `sensor.evcc_<punto_de_carga>_plan_projected_end` |
| **Entidad de presencia para la demanda restante (opcional)** | `binary_sensor.evcc_<punto_de_carga>_connected` |
| **Potencia máxima de carga (W)** | Opcional. Déjala vacía para usar la potencia de evcc; una cifra la limita. |
| **Demanda restante prevista (kWh)** | Opcional. `sensor.evcc_<punto_de_carga>_charge_remaining_energy` permite estimar las horas mientras evcc no responde, junto con una **Potencia máxima de carga**. |

El `evcc` del principio de cada entidad es el título de la entrada de la integración ha-evcc, así que puede ser otro.

## Cómo funciona

- **Las franjas de evcc, tal cual.** Cada franja del plan de evcc se reserva a la potencia máxima de evcc para el punto de carga, limitada a la **Potencia máxima de carga** si la indicaste. Un plan partido deja libres las horas entre sus franjas.
- **El tiempo que evcc aún necesita después de su último precio.** evcc lo carga justo antes de su hora objetivo, y Omnibattery lo reserva ahí.
- **evcc replanifica:** Omnibattery vuelve a leer el plan cada 30 segundos y rehace el plan de la batería cuando la reserva se mueve 2 kWh o más. Consulta [Precios dinámicos](predictive-charging/dynamic-pricing.md#reevaluacion-automatica).
- **evcc no responde:** el último plan leído sigue contando hasta 60 minutos. Después, con **Potencia máxima de carga** y **Demanda restante prevista**, las horas se estiman como en cualquier [carga prevista](excluded-devices.md#carga-prevista); sin ellas, no se reserva nada y el estado lee `no_slots`.
- **Sin plan, o con el coche desenchufado:** el fin lee `unknown` y no se reserva nada.

Qué supone cada modo de evcc para el plan de la batería:

| Modo de evcc | Plan de la batería |
|---|---|
| Un plan con hora objetivo | Se copian las franjas de evcc |
| Solar (`pv`) o mín. + solar (`minpv`) | No se reserva nada por adelantado. **Solar Surplus** y **Dynamic Power Control** del dispositivo deciden en tiempo real quién se lleva el sol; consulta [Exclusión de cargas](../features/load-exclusion.md) |
| Rápido (`now`) | No se reserva nada por adelantado; el **Máximo de importación de red** sigue limitando en tiempo real la carga de la batería desde la red |
| Apagado | No se reserva nada |

## Un solo controlador por batería

evcc también puede controlar una batería de casa, por ejemplo con su plantilla Marstek Venus E, que escribe los registros de modo de la batería. Omnibattery tiene que ser el único que da órdenes a la batería:

- En evcc, deja desactivados el bloqueo de descarga de la batería y la carga desde la red.
- Mejor aún, que evcc solo lea la batería, o déjala fuera de evcc.

## Qué verás

- El **Dispositivo – Estado** del wallbox muestra `planned_window_source`: `evcc` cuando las franjas vienen de evcc, `estimate` cuando se estiman.
- **Carga predictiva activa** lista lo que reservó el último plan en su atributo `planned_loads`, con el mismo `source`.
- La [cronología diaria de operación](../features/daily-operation-timeline.md) dibuja los kWh reservados como **Carga prevista**.

## Sin ha-evcc

También vale cualquier entidad cuyo estado sea el fin del plan y que lleve el plan de evcc en sus atributos. Un sensor REST sobre el plan de evcc, con `1` el número del punto de carga en evcc:

```yaml
rest:
  - resource: http://DIRECCION_DE_EVCC:7070/api/loadpoints/1/plan
    scan_interval: 30
    sensor:
      - name: "evcc plan end"
        unique_id: evcc_plan_end_1
        device_class: timestamp
        value_template: >
          {% set slots = value_json.plan or [] %}
          {{ slots[-1].end if slots else none }}
        json_attributes:
          - plan
          - power
          - duration
          - planTime
```

Selecciónalo como **Fin de la carga prevista (opcional)**.

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| `planned_window_source` lee `estimate`, o `planned_window_status` lee `no_slots` | Home Assistant no llega a evcc en la dirección de ha-evcc, o ningún título de punto de carga encaja con la entidad | La línea del registro `evcc: no single loadpoint of … matches …`. Dos puntos de carga con el mismo título no se pueden distinguir: cambia el nombre de uno en evcc |
| No se reserva nada | Sin plan, el coche desenchufado, o el dispositivo está fuera del contador principal | `planned_window_status` en **Dispositivo – Estado** |
| Se reserva más de lo que consume el coche | La potencia de evcc es la máxima del punto de carga, y un coche puede cargar más despacio o bajar al llegar a lleno | Indica la potencia real del coche como **Potencia máxima de carga** |
