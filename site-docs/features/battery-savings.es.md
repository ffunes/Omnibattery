# ¿Cuánto me están ahorrando la batería y las placas?

La tarjeta **Ahorro de hoy** muestra lo que te han ahorrado hoy la batería y las placas. Sale de comparar lo que ha costado la electricidad de hoy con lo que habría costado el mismo día sin batería y, si tienes sensor de producción solar, también sin placas. Los acumulados desde que empezó la cuenta son las cifras que puedes comparar con lo que te costó la instalación.

## ¿Lo necesito?

**Úsalo si** tienes una fuente de precios configurada y quieres saber cuánto valen en dinero la batería y las decisiones de Omnibattery.

**No lo necesitas** para operar Omnibattery. Las cifras son informativas; el control no las lee.

## Antes de empezar

- Hace falta una fuente de precios (un sensor de precio, Tibber o la tarifa 2.0TD). Sin ella, la tarjeta y sus entidades no existen.
- No es tu factura. Deja fuera el término fijo, los impuestos que tu fuente de precios no incluya y lo que el peak shaving ahorra en potencia contratada.

## Cómo activarlo

Es automático en cuanto hay una fuente de precios. La parte de las placas aparece cuando además hay un sensor de producción solar configurado.

## Qué verás

La tarjeta está en la pestaña Resumen, donde ocupa el sitio de *SOC · hoy* (la cronología diaria ya dibuja el SOC), y las mismas cifras son entidades que puedes usar en automatizaciones y estadísticas.

| Cifra | Entidad | Significado |
|---|---|---|
| Pagado | **Coste de Hoy** | Importación de red al precio de compra, menos exportación al precio de venta. |
| Sin batería | **Coste de Hoy sin Batería** | La misma cuenta devolviendo al contador la potencia de la batería. |
| Sin placas ni batería | **Coste de Hoy sin Placas ni Batería** | Todo el consumo de la casa comprado a la red. |
| Ahorro de la batería | **Ahorro de la Batería Hoy** | *Sin batería* menos *Pagado*. |
| Ahorro de las placas | **Ahorro de las Placas Hoy** | *Sin placas ni batería* menos *Sin batería*. |
| Desde el… | **Ahorro Acumulado de la Batería**, **Ahorro Acumulado de las Placas** | Cada ahorro sumado desde que empezó la cuenta. |
| Por meses | **Ahorro de Este Mes** | Batería más placas en el mes natural en curso; su atributo `months` lista cada mes desde que empezó la cuenta. |

Abre **Por meses** en la tarjeta para ver el ahorro de cada mes natural y lo que costó el mes.

Cuatro líneas suman exactamente el ahorro de la batería:

| Línea | Cuándo | Importe |
|---|---|---|
| Cubrir la casa con la batería | La batería descarga y la casa habría importado | + kWh × precio de compra |
| Venta a red desde la batería | La batería descarga hacia una exportación | + kWh × precio de venta |
| Carga de red | La batería carga y el contador importa | − kWh × precio de compra |
| Sol guardado (venta a la que se renuncia) | La batería carga con potencia que se habría exportado | − kWh × precio de venta |

Dos líneas suman el ahorro de las placas:

| Línea | Cuándo | Importe |
|---|---|---|
| Sol consumido en casa | Producción que la casa consume | + kWh × precio de compra |
| Excedente vendido | Producción que la casa no necesita | + kWh × precio de venta |

A las placas se les apunta la venta de todo su excedente. Cuando la batería guarda una parte, la venta a la que se renuncia es la línea *Sol guardado* de la batería, así que los dos ahorros se pueden sumar sin contar nada dos veces.

### Cómo se calcula

En cada ciclo de control, Omnibattery lee el contador de red y la potencia de las baterías en su puerto AC. Contador más potencia de batería es lo que habría marcado el contador sin batería. Las dos lecturas se valoran al precio de compra y de venta del momento.

- **Las pérdidas van incluidas.** La batería se mide en su puerto AC, así que toma más de lo que devuelve.
- **Las placas conectadas a una batería cuentan como parte de ella.** "Sin batería" es también sin esas placas, y su producción cuenta como ahorro de la batería, no de las placas.
- **Los dispositivos que el sensor de red no ve también cuentan.** La potencia de un dispositivo excluido con *El consumo está incluido en el sensor de consumo del hogar* desmarcado se suma a la lectura del contador, también con su interruptor *Activo* apagado. Lo que la batería o las placas le dan es compra evitada, no una venta.
- **Precio de venta.** Sin precio de exportación configurado, la exportación se valora al precio de compra, la misma regla que usa el planificador. La tarjeta lo indica.
- **Balance neto horario.** Con el [balance neto horario](hourly-net-balance.md) activado, lo importado y lo exportado dentro de la misma hora se compensan y solo se compra o se vende el neto de la hora, como liquida tu contador. Todas las cifras se calculan entonces sobre la energía neta de cada hora, así que las de la hora en curso pueden bajar además de subir. Actívalo si tu contrato se liquida así, como en España; si no, cada instante se valora por separado y el coste sale más alto de la cuenta.
- **Un día suelto puede engañar.** La energía comprada hoy y usada mañana es gasto hoy y ahorro mañana. La cifra fiable es el acumulado.
- **Retener la batería no tiene línea propia.** Una batería parada no mueve el contador en ese momento; el efecto llega después, cuando la descarga cae en una hora más cara, y está dentro del total.

## Si no funciona

- **La tarjeta no aparece.** No hay fuente de precios, o todavía no se ha contado nada desde el reinicio.
- **"h sin datos hoy".** El tiempo sin precio, sin lectura del contador o con Home Assistant parado no se cuenta en ninguna cifra. Si solo falta la lectura de las placas, se para la parte de las placas y el resto se sigue contando.
- **Una batería no responde.** Su parte se deja fuera hasta que vuelve, así que el ahorro queda corto durante ese tiempo.
