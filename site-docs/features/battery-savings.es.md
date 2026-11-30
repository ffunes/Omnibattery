# ¿Cuánto me está ahorrando la batería?

La tarjeta **Coste de hoy** compara lo que ha costado la electricidad de hoy con lo que habría costado el mismo día sin batería. El acumulado desde que empezó la cuenta te dice qué parte de la instalación se ha pagado ya sola.

## ¿Lo necesito?

**Úsalo si** tienes una fuente de precios configurada y quieres saber cuánto valen en dinero la batería y las decisiones de Omnibattery.

**No lo necesitas** para operar Omnibattery. Las cifras son informativas; el control no las lee.

## Antes de empezar

- Hace falta una fuente de precios (un sensor de precio, Tibber o la tarifa 2.0TD). Sin ella, la tarjeta y sus entidades no existen.
- No es tu factura. Deja fuera el término fijo, los impuestos que tu fuente de precios no incluya y lo que el peak shaving ahorra en potencia contratada.

## Cómo activarlo

Es automático en cuanto hay una fuente de precios. Si quieres, pon el **Coste de la Instalación** en el dispositivo Omnibattery System para ver qué parte llevas recuperada.

## Qué verás

La tarjeta está en la pestaña Resumen, donde ocupa el sitio de *SOC · hoy* (la cronología diaria ya dibuja el SOC), y las mismas cifras son entidades que puedes usar en automatizaciones y estadísticas.

| Cifra | Entidad | Significado |
|---|---|---|
| Pagado | **Coste de Hoy** | Importación de red al precio de compra, menos exportación al precio de venta. |
| Sin batería | **Coste de Hoy sin Batería** | La misma cuenta devolviendo al contador la potencia de la batería. |
| Ahorro | **Ahorro de Hoy** | La diferencia entre las dos. |
| Desde el… | **Ahorro Acumulado** | La diferencia sumada desde que empezó la cuenta. |

Debajo de las tres cifras, cuatro líneas suman exactamente el ahorro:

| Línea | Cuándo | Importe |
|---|---|---|
| Cubrir la casa con la batería | La batería descarga y la casa habría importado | + kWh × precio de compra |
| Venta a red desde la batería | La batería descarga hacia una exportación | + kWh × precio de venta |
| Carga de red | La batería carga y el contador importa | − kWh × precio de compra |
| Sol guardado (venta a la que se renuncia) | La batería carga con potencia que se habría exportado | − kWh × precio de venta |

### Cómo se calcula

En cada ciclo de control, Omnibattery lee el contador de red y la potencia de las baterías en su puerto AC. Contador más potencia de batería es lo que habría marcado el contador sin batería. Las dos lecturas se valoran al precio de compra y de venta del momento.

- **Las pérdidas van incluidas.** La batería se mide en su puerto AC, así que toma más de lo que devuelve.
- **Las placas conectadas a una batería cuentan como parte de ella.** "Sin batería" es también sin esas placas, y su producción cuenta como ahorro.
- **Precio de venta.** Sin precio de exportación configurado, la exportación se valora al precio de compra, la misma regla que usa el planificador. La tarjeta lo indica.
- **Un día suelto puede engañar.** La energía comprada hoy y usada mañana es gasto hoy y ahorro mañana. La cifra fiable es el acumulado.
- **Retener la batería no tiene línea propia.** Una batería parada no mueve el contador en ese momento; el efecto llega después, cuando la descarga cae en una hora más cara, y está dentro del total.

## Si no funciona

- **La tarjeta no aparece.** No hay fuente de precios, o todavía no se ha contado nada desde el reinicio.
- **"h sin datos hoy".** El tiempo sin precio, sin lectura del contador o con Home Assistant parado no se cuenta en ninguna de las dos cifras.
- **Una batería no responde.** Su parte se deja fuera hasta que vuelve, así que el ahorro queda corto durante ese tiempo.
