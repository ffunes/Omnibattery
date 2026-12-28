# ¿Cuánto me están ahorrando la batería y las placas?

La tarjeta **Ahorro de hoy** muestra lo que te han ahorrado hoy la batería y las placas. Los costes comparan lo que ha costado la electricidad de hoy con lo que habría costado el mismo día sin batería y, si tienes sensor de producción solar, también sin placas. El ahorro de la batería se apunta cuando usa su energía: lo que valió esa energía menos lo que costó guardarla. Los acumulados desde que empezó la cuenta son las cifras que puedes comparar con lo que te costó la instalación.

## ¿Lo necesito?

**Úsalo si** tienes una fuente de precios configurada y quieres saber cuánto valen en dinero la batería y las decisiones de Omnibattery.

**No lo necesitas** para operar Omnibattery. Las cifras son informativas; el control no las lee.

## Antes de empezar

- Hace falta una fuente de precios (un sensor de precio, Tibber, la tarifa 2.0TD o una tarifa fija por franjas). Sin ella, la tarjeta y sus entidades no existen.
- No es tu factura. Deja fuera el término fijo, los impuestos que tu fuente de precios no incluya y lo que el peak shaving ahorra en potencia contratada.

## Cómo activarlo

Es automático en cuanto hay una fuente de precios. La parte de las placas aparece cuando además hay un sensor de producción solar configurado.

## Qué verás

La tarjeta está en la pestaña Resumen, donde ocupa el sitio de *SOC · hoy* (la cronología diaria ya dibuja el SOC), y las mismas cifras son entidades que puedes usar en automatizaciones y estadísticas.

| Cifra | Entidad | Significado |
|---|---|---|
| Has pagado / ganado | **Coste de Hoy** | Importación de red al precio de compra, menos exportación al precio de venta. |
| Sin batería habrías pagado / ganado | **Coste de Hoy sin Batería** | La misma cuenta devolviendo al contador la potencia de la batería. |
| Sin placas ni batería habrías pagado / ganado | **Coste de Hoy sin Placas ni Batería** | Todo el consumo de la casa comprado a la red. |
| Ahorro de la batería | **Ahorro de la Batería Hoy** | Lo que valieron las descargas de la batería, menos lo que costó guardar esa energía. |
| Ahorro de las placas | **Ahorro de las Placas Hoy** | El coste sin placas ni batería menos el coste sin batería. |
| Desde el… | **Ahorro Acumulado de la Batería**, **Ahorro Acumulado de las Placas** | Cada ahorro sumado desde que empezó la cuenta. |
| Por meses | **Ahorro de Este Mes** | Batería más placas en el mes natural en curso; su atributo `months` lista cada mes desde que empezó la cuenta. |

Un coste negativo es dinero que has ganado: la tarjeta dice *Has ganado* y muestra la cifra sin signo menos.

Abre **Por meses** en la tarjeta para ver el ahorro de cada mes natural y lo que costó el mes.

Dos líneas suman exactamente el ahorro de la batería:

| Línea | Cuándo | Importe |
|---|---|---|
| Cubrir la casa con la batería | La batería descarga y la casa habría importado | kWh × precio de compra − lo que costó esa energía |
| Venta a red desde la batería | La batería descarga hacia una exportación | kWh × precio de venta − lo que costó esa energía |

Vender por debajo de lo que costó la energía deja la segunda línea en negativo.

Dos líneas suman el ahorro de las placas:

| Línea | Cuándo | Importe |
|---|---|---|
| Sol consumido en casa | Producción que la casa consume | + kWh × precio de compra |
| Excedente vendido | Producción que la casa no necesita | + kWh × precio de venta |

En los Países Bajos aparece una tercera línea, **de ello, impuestos**, bajo cada ahorro: la parte que es impuesto energético que no pagaste. Está disponible con un sensor de precios de Zonneplan, cuya previsión lleva el impuesto por franja, y con cualquier otro proveedor si configuras **Energy Tax per kWh (NL)** (el impuesto energético por kWh con IVA, según tu contrato). El control solo aparece si el país de Home Assistant es Países Bajos. Importa sobre todo para el sol que te quedas: desde el 1 de enero de 2027 la exportación se paga sin impuesto energético, así que cada kWh de sol que usan la casa o la batería en vez de exportarlo ahorra el impuesto entero. Una batería cargada de la red paga el impuesto al entrar y lo ahorra al salir, así que su parte de impuestos se queda cerca de 0.

Bajo los totales, **Aún en la batería** muestra lo que costó la energía que hay dentro y todavía no se ha usado. Una carga nocturna lo sube; el uso del día siguiente lo saca y lo apunta frente a lo que valía esa energía.

A las placas se les apunta la venta de todo su excedente. Cuando la batería guarda una parte, la venta a la que se renuncia es lo que cuesta esa energía al entrar en la batería, así que los dos ahorros se pueden sumar sin contar nada dos veces.

### Cómo se calcula

En cada ciclo de control, Omnibattery lee el contador de red y la potencia de las baterías en su puerto AC. Contador más potencia de batería es lo que habría marcado el contador sin batería. Las dos lecturas se valoran al precio de compra y de venta del momento.

- **Las pérdidas van incluidas.** La batería se mide en su puerto AC, así que toma más de lo que devuelve. Las pérdidas, y lo que una batería consume en reposo, encarecen la energía que tiene dentro.
- **Las placas conectadas a una batería cuentan como parte de ella.** "Sin batería" es también sin esas placas, y su producción cuenta como ahorro de la batería, no de las placas.
- **Los dispositivos que el sensor de red no ve también cuentan.** La potencia de un dispositivo excluido con *El consumo está incluido en el sensor de consumo del hogar* desmarcado se suma a la lectura del contador, también con su interruptor *Activo* apagado; igual que un [cargador VE gestionado](../configuration/ev-chargers.md) marcado como fuera de la pinza de red. Lo que la batería o las placas le dan es compra evitada, no una venta.
- **Precio de venta.** Sin precio de exportación configurado, la exportación se valora al precio de compra. La tarjeta lo indica. Con Zonneplan, Home Assistant muestra un aviso hasta que elijas un sensor de precio de exportación: el balance neto termina el 1 de enero de 2027 y, a partir de entonces, el precio de compra valora aquí la exportación muy por encima. El plan de precios dinámicos es distinto: sin precio de exportación, la valora a 0.
- **Balance neto horario.** Con el [balance neto horario](hourly-net-balance.md) activado, lo importado y lo exportado dentro de la misma hora se compensan y solo se compra o se vende el neto de la hora, como liquida tu contador. Todas las cifras se calculan entonces sobre la energía neta de cada hora, así que las de la hora en curso pueden bajar además de subir. Actívalo si tu contrato se liquida así, como en España; si no, cada instante se valora por separado y el coste sale más alto de la cuenta.
- **Cargar no apunta nada; usar la energía, sí.** Lo que cuesta una carga (la importación al precio de compra, el sol a la venta a la que se renuncia) entra en la batería. Cada descarga saca su parte, los kWh que entrega entre la energía guardada (SOC × capacidad de las baterías que controla Omnibattery), y apunta lo que vale la energía menos esa parte. Así, un día que solo carga muestra *Pagado* por encima de *Sin batería* y un ahorro de 0: en un día suelto, el ahorro de la batería es *Sin batería* menos *Pagado*, más el dinero que entró en la batería ese día menos el que salió. El dinero que queda dentro es el atributo `in_battery` de **Ahorro Acumulado de la Batería**.
- **Energía que se mueve mientras no se cuenta.** Una carga o descarga sin precio, sin lectura del contador o con Home Assistant parado no se apunta, pero el SOC de la batería cambia igualmente. El dinero de dentro se ajusta entonces a la nueva energía, al coste por kWh de lo que había, para que la siguiente descarga no salga demasiado alta.
- **Lo que había dentro al empezar la cuenta no cuesta nada.** Se pagó antes de contar, o ya estaba contado, así que las primeras descargas salen algo favorecidas, una vez.
- **Baterías con placas propias.** Su sol entra sin coste: su producción ya cuenta como ahorro de la batería.
- **Retener la batería no tiene línea propia.** Una batería parada no mueve el contador en ese momento; el efecto llega después, cuando la descarga cae en una hora más cara, y está dentro del total.

## Si no funciona

- **La tarjeta no aparece.** No hay fuente de precios, o todavía no se ha contado nada desde el reinicio.
- **"h sin datos hoy".** El tiempo sin precio, sin lectura del contador o con Home Assistant parado no se cuenta en ninguna cifra. Si solo falta la lectura de las placas, se para la parte de las placas y el resto se sigue contando.
- **Una batería no responde.** Su parte se deja fuera hasta que vuelve, así que el ahorro queda corto durante ese tiempo.
