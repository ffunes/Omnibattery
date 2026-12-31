# Varias baterías

Omnibattery coordina todas las baterías configuradas como un sistema, respetando a la vez los límites y controles de cada batería. Elige qué baterías deben participar y reparte la potencia solicitada entre las que son elegibles.

## ¿Lo necesito?

**Úsalo si** tienes más de una batería compatible y quieres un objetivo de red único, límites de potencia coordinados y un control claro sobre qué batería puede cargar o descargar.

**No lo necesitas si** tu instalación tiene una batería. Las entidades agregadas del sistema siguen reflejando esa batería.

## Antes de empezar

- Añade todas las baterías a la misma entrada de configuración de Omnibattery. Una entrada admite hasta **10 baterías**.
- Confirma que cada batería se actualiza de forma fiable e informa de estado de carga (SOC) y potencia.
- Decide si alguna batería necesita control manual o debe excluirse de una dirección.

## Cómo activarlo

1. Abre **Ajustes → Dispositivos y servicios → Omnibattery → Configurar**.
2. Añade o revisa cada batería en la sección de configuración de baterías.
3. Termina el formulario y deja que la integración se recargue.
4. Abre el panel de Omnibattery y revisa **Allow Charge**, **Allow Discharge**, **Manual Battery Control** y, en la tarjeta *Prioridad entre baterías*, **Primary Battery** y **Charge Priority**.

Este comportamiento es automático cuando la entrada de configuración contiene varias baterías; no hay un interruptor independiente para varias baterías.

![Estado de varias baterías en Home Assistant](../assets/screenshots/features/multi-battery-entities.png){ width="700" style="display: block; margin: 0 auto;" }

## Qué verás

**Active Batteries** identifica las baterías que están cargando, descargando, en reposo o bajo control manual. **Non-Responsive Batteries** identifica exclusiones temporales. **Integration Status** expone bloqueadores globales y por batería.

Cada batería tiene **Allow Charge**, **Allow Discharge** y **Manual Battery Control**. Las instalaciones con varias baterías también tienen **Primary Battery**, **Discharge Last** y **Charge Priority**; el panel las muestra, en la tarjeta *Prioridad entre baterías*, cuando las baterías son de distinta marca, modelo o potencia, o cuando alguna ya no está en automático. Los opcionales **System Max Charge Power** y **System Max Discharge Power** limitan la solicitud combinada cuando se configuran límites de potencia del sistema.

La selección automática normalmente prefiere la batería más llena para descargar y la más vacía para cargar. Una batería puede permanecer en reposo mientras trabaja otra; es esperado cuando una unidad puede atender la solicitud con más eficiencia.

## Prioridad entre baterías {#prioridad-entre-baterias}

La tarjeta del panel con este nombre es para instalaciones con baterías de distinta marca, modelo o potencia, o con alguna que solo se lee. Aparece en esos casos, y siempre que alguno de sus ajustes ya no esté en su valor por defecto. Dos baterías iguales en automático no la ven; las entidades siguen existiendo en el dispositivo del sistema.

Con los valores por defecto no hace falta tocar nada: el orden automático ya tiene en cuenta las diferencias entre las baterías.

| Ajuste | En automático o apagado | Cuándo cambiarlo |
|---|---|---|
| **Prioridad de carga** (Charge Priority) | Va primero la batería más vacía y se turnan; consulta [Cómo se reparte una carga](#como-se-reparte-una-carga). | Quieres una batería llena antes que las demás, por ejemplo la que alimenta una salida de respaldo. Va siempre primero y se lleva la mayor parte de la potencia; en días de poco sol las demás pueden no cargar nada |
| **Batería principal** (Primary Battery) | Descarga primero la más llena | Quieres que una batería atienda la casa mientras baste con una sola. Hace más ciclos que las demás |
| **Descargar la última** (Discharge Last) | Ninguna batería se deja para el final | Quieres que una batería, por ejemplo la de respaldo, descargue después de todas las demás. Es un orden, no una reserva: entra cuando la demanda pasa del 95 % de lo que dan las demás, no en el punto de eficiencia que siguen las otras (con baterías de 2500 W, por encima de unos 2375 W con una delante y de 4750 W con dos; sale por debajo del 85 %, pasados 2 minutos), y entonces toma su parte como las demás. Esa parte va según su potencia: una batería grande detrás de otra pequeña lleva la mayor parte de la carga en cuanto entra. También descarga cuando es la única por encima de su mínimo. Si también es la **Batería principal**, manda la principal |
| **Anticipar la demanda real** (Feed the real demand forward) | Apagado | Otro regulador comparte el contador, normalmente un inversor híbrido en autoconsumo, y hace el trabajo antes de que Omnibattery vea una desviación, de modo que una batería no llega a funcionar. Comprueba `feedforward_w` en el interruptor antes de activarlo |
| **Prioridad de carga con baterías no controladas** | Sin prioridad | Solo con una batería a la que Omnibattery no da órdenes. Consulta [Quién carga primero](../configuration/batteries/generic-ha.md#quien-carga-primero) |

### Cómo se reparte una carga {#como-se-reparte-una-carga}

Funciona igual con el excedente solar y con la carga desde la red:

- **Quién va primero**: la batería elegida en **Prioridad de carga**, siempre. Si no hay ninguna, la más vacía. Cuando varias están a menos de 5 puntos de la más vacía, la que lleva más tiempo sin cargar. Mantiene el turno hasta sacarle 10 puntos a otra, también después de reiniciar. Tras 4 horas sin que cargue ninguna batería, el turno se decide de nuevo.
- **Cuántas cargan**: todas las que puedan trabajar dentro de su tramo eficiente, salvo que así se pierda más de 1 punto de eficiencia frente a usar menos. Una batería que entra se queda al menos 2 minutos.
- **Cuánto recibe cada una**: las demás reciben el inicio de su tramo eficiente y la primera el resto, sin salirse del suyo. Cada una recibe al menos 200 W, o su propio límite si es menor.

Nunca se deja excedente solar sin usar por eficiencia: si no cabe en los tramos eficientes, cada batería puede llegar hasta su límite. Durante una compra a la red, cada batería puede llegar siempre hasta su límite, para que la compra termine a tiempo.

| Potencia de carga | Baterías, por orden | Lo que recibe cada una |
|---|---|---|
| 2155 W de excedente | Dos, con tramos que empiezan en 850 W y 1000 W | 1155 W y 1000 W |
| 6000 W de la red | Tres, con límites de 2500, 2500 y 2400 W; el tramo de la tercera empieza en 1000 W | 2500, 2500 y 1000 W |
| 6000 W de la red | Las mismas, pero el tramo de la tercera empieza en 1200 W | 2500, 2300 y 1200 W |

El **tramo eficiente** es donde una batería está a menos de 1 punto de su mejor eficiencia. Omnibattery lo mide mientras la batería trabaja, así que aparece tras unos días de uso, cuando la batería ha hecho 10 ciclos completos en su vida. Hasta entonces, y con las baterías cuyas lecturas no dan una curva fiable (las Hoymiles, por ejemplo), usa un tramo fijo: desde 875 W, o la mitad del límite de la batería cuando este es menor de 1750 W, hasta el límite. Para ver la curva de una batería, su tramo y por qué no se usa, descarga los diagnósticos de la integración y busca `power_profile` → `curve` en esa batería.

### Mantener llena una batería de respaldo {#bateria-de-respaldo}

Para tener una batería lo más llena posible cuando se va la red, elígela en **Prioridad de carga** y en **Descargar la última**. Se llena la primera con el excedente y es la última en atender la casa. Deja la **Batería principal** en automático o elige otra: elegir ahí la de respaldo la vuelve a poner la primera.

Así llega más llena, pero no aparta energía. Un consumo grande, o que las demás lleguen a su mínimo, la sigue descargando.

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| Una batería nunca participa | Dirección desactivada, control manual, prioridad de SOC o un límite | **Active Batteries**, interruptores Allow, modo manual y bloqueadores por batería |
| Una batería desaparece temporalmente | Fallo de comunicación o de potencia entregada | **Non-Responsive Batteries** y **Reparaciones** de Home Assistant |
| La potencia combinada es menor de la esperada | Tope de sistema o límite por batería | Entidades de límite de potencia de sistema y batería |
| Las baterías intercambian roles repetidamente | Ruido del medidor o histéresis de selección cerca de un límite | **PD Control Quality**, valores de SOC y perfil del controlador |
| El control manual de una batería lucha contra el automático | No se activó el control manual | Activa **Manual Battery Control** antes de escribir consignas sin procesar |

Consulta [solución de problemas](../troubleshooting.md) para comprobaciones por síntoma.

??? "Detalles avanzados"
    ## Principio de eficiencia

    Esto es sobre la descarga; para la carga, consulta [Cómo se reparte una carga](#como-se-reparte-una-carga). Basándose en curvas de eficiencia Venus medidas, las baterías se activan solo cuando la potencia total supera el **punto de cruce de eficiencia**: la potencia a la que repartir la carga entre dos baterías es más eficiente que usar solo una. Usar menos baterías a mayor potencia es más eficiente que repartir la misma carga entre todas.

    El punto de cruce (derivado de mediciones externas de η) es 1500 W, el 60 % del máximo físico de 2500 W.

    El umbral de activación se calcula dinámicamente como `crossover_W ÷ configured_max_W`, limitado a [50 %, 95 %]. Esto significa que quien configura un límite de potencia menor por batería activa baterías adicionales más tarde (más cerca de su máximo configurado), lo que refleja correctamente que el rango de operación se mantiene dentro del pico de eficiencia de una sola batería.

    Las siguientes mediciones muestran consumo/salida de potencia CC, potencia CA en el contador (pinza interna) y en el enchufe de pared (pinza externa), y la eficiencia resultante en cada nivel de potencia:

    **Carga**

    | % del máximo | Consigna (W) | CC interna (W) | CA interna (W) | CA externa (W) | η interna | η externa |
    |---:|---:|---:|---:|---:|---:|---:|
    | 3 % | 63 | 41 | 58 | 68 | 70.7 % | 60.3 % |
    | 5 % | 125 | 105 | 123 | 136 | 85.4 % | 77.2 % |
    | 10 % | 250 | 232 | 247 | 262 | 93.9 % | 88.5 % |
    | 15 % | 375 | 357 | 372 | 387 | 96.0 % | 92.2 % |
    | 20 % | 500 | 481 | 497 | 513 | 96.8 % | 93.8 % |
    | 25 % | 625 | 604 | 621 | 639 | 97.3 % | 94.5 % |
    | 30 % | 750 | 727 | 743 | 766 | 97.8 % | 94.9 % |
    | 35 % | 875 | 850 | 871 | 892 | 97.6 % | 95.3 % |
    | 40 % | 1000 | 973 | 995 | 1019 | 97.8 % | 95.5 % |
    | 45 % | 1125 | 1095 | 1120 | 1146 | 97.8 % | 95.5 % |
    | 50 % | 1250 | 1245 | 1271 | 1274 | 98.0 % | 97.7 % |
    | 55 % | 1375 | 1339 | 1369 | 1401 | 97.8 % | 95.6 % |
    | 60 % | 1500 | 1460 | 1494 | 1530 | 97.7 % | 95.4 % |
    | 65 % | 1625 | 1581 | 1618 | 1658 | 97.7 % | 95.4 % |
    | 70 % | 1750 | 1702 | 1743 | 1786 | 97.6 % | 95.3 % |
    | 75 % | 1875 | 1823 | 1868 | 1916 | 97.6 % | 95.1 % |
    | 80 % | 2000 | 1942 | 1992 | 2044 | 97.5 % | 95.0 % |
    | 85 % | 2125 | 2062 | 2117 | 2175 | 97.4 % | 94.8 % |
    | 90 % | 2250 | 2183 | 2242 | 2304 | 97.4 % | 94.7 % |
    | 95 % | 2375 | 2304 | 2366 | 2436 | 97.4 % | 94.6 % |
    | 100 % | 2500 | 2424 | 2491 | 2567 | 97.3 % | 94.4 % |

    **Descarga**

    | % del máximo | Consigna (W) | CC interna (W) | CA interna (W) | CA externa (W) | η interna | η externa |
    |---:|---:|---:|---:|---:|---:|---:|
    | 3 % | 63 | 80 | 63 | 60 | 78.8 % | 75.0 % |
    | 5 % | 125 | 160 | 124 | 118 | 77.5 % | 73.8 % |
    | 10 % | 250 | 284 | 249 | 243 | 87.7 % | 85.6 % |
    | 15 % | 375 | 416 | 373 | 368 | 89.7 % | 88.5 % |
    | 20 % | 500 | 550 | 498 | 494 | 90.5 % | 89.8 % |
    | 25 % | 625 | 685 | 623 | 619 | 90.9 % | 90.4 % |
    | 30 % | 750 | 820 | 747 | 745 | 91.1 % | 90.9 % |
    | 35 % | 875 | 956 | 872 | 870 | 91.2 % | 91.0 % |
    | 40 % | 1000 | 1092 | 997 | 996 | 91.3 % | 91.2 % |
    | 45 % | 1125 | 1230 | 1121 | 1121 | 91.1 % | 91.1 % |
    | 50 % | 1250 | 1369 | 1246 | 1246 | 91.0 % | 91.0 % |
    | 55 % | 1375 | 1507 | 1370 | 1372 | 90.9 % | 91.0 % |
    | 60 % | 1500 | 1647 | 1495 | 1497 | 90.8 % | 90.9 % |
    | 65 % | 1625 | 1789 | 1620 | 1623 | 90.6 % | 90.7 % |
    | 70 % | 1750 | 1931 | 1745 | 1748 | 90.4 % | 90.5 % |
    | 75 % | 1875 | 2073 | 1869 | 1874 | 90.2 % | 90.4 % |
    | 80 % | 2000 | 2218 | 1994 | 1999 | 89.9 % | 90.1 % |
    | 85 % | 2125 | 2362 | 2118 | 2124 | 89.7 % | 89.9 % |
    | 90 % | 2250 | 2508 | 2243 | 2250 | 89.4 % | 89.7 % |
    | 95 % | 2375 | 2654 | 2368 | 2375 | 89.2 % | 89.5 % |
    | 100 % | 2500 | 2801 | 2492 | 2501 | 89.0 % | 89.3 % |

    ## Prioridades de selección

    ### Descarga

    **Mayor SOC primero**: la batería más cargada descarga primero para equilibrar el estado de carga en el sistema. Una **Batería principal** va por delante, y una batería en **Descargar la última** va detrás; esta no sigue el punto de cruce de eficiencia y solo entra por encima del 95 % de la potencia de las demás.

    ### Carga

    **Menor SOC primero, por turnos**: consulta [Cómo se reparte una carga](#como-se-reparte-una-carga).

    ## Histéresis

    Para evitar la activación y desactivación de «ping-pong», en la descarga se aplican tres niveles de histéresis:

    | Histéresis | Valor | Descripción |
    |---|---|---|
    | **SOC** | 5 % | Una batería activa permanece activa hasta que otra la supera en 5% de SOC |
    | **Energía de vida útil** | 2.5 kWh | Desempata el SOC usando energía acumulada de vida útil con ventaja para la batería activa |
    | **Potencia** | 10 pp | Umbral de activación derivado del cruce de eficiencia; desactivación = activación − 10 puntos porcentuales |

    En la carga, una batería sale cuando la potencia baja un 10 % del punto en el que entra.

    ## Reparto de potencia

    Tras seleccionar las baterías activas, la potencia total calculada por el [controlador PD](pd-controller.md) se reparte entre ellas respetando los límites individuales de potencia y SOC: en proporción a esos límites en la descarga, y [por tramo eficiente](#como-se-reparte-una-carga) en la carga. La misma lógica de selección y reparto se aplica siempre que la integración solicita potencia a la flota, no solo durante el control normal de seguimiento de red; incluye carga solar y carga predictiva/desdela red.

    También se pueden configurar topes globales opcionales en **Advanced PD controller** después de activar **Enable system power limits**:

    | Ajuste | Efecto |
    |---|---|
    | `System Max Charge Power` | Limita la potencia de carga combinada de todas las baterías activas |
    | `System Max Discharge Power` | Limita la potencia de descarga combinada de todas las baterías activas |

    Establece cualquiera en `0 W` para desactivar el tope de esa dirección. Estos límites se aplican después de determinar la elegibilidad por batería y antes de repartir la potencia, de modo que una batería puede seguir usando todo su límite individual cuando es la única activa. Si hay varias activas, el total combinado se limita al tope de sistema configurado. Las entidades de control deslizante correspondientes solo se crean cuando está activada la función.

    ## Controles de carga/descarga por batería

    Cada batería expone dos interruptores de software:

    | Interruptor | Efecto |
    |--------|--------|
    | `Allow Charge` | Al desactivarlo, esta batería queda excluida de la carga automática. Puede seguir descargando si `Allow Discharge` está activado. |
    | `Allow Discharge` | Al desactivarlo, esta batería queda excluida de la descarga automática. Puede seguir cargando si `Allow Charge` está activado. |

    Estos interruptores no escriben directamente registros de control Modbus. Solo afectan al controlador PD automático de la integración. Si una batería está activa en la dirección desactivada, la integración envía esa batería a `0 W` y el siguiente ciclo reasigna la potencia entre las baterías elegibles restantes.

    El estado se almacena por batería como `allow_charge` y `allow_discharge`. Los valores ausentes tienen como predeterminado activado, por lo que las instalaciones existentes mantienen su comportamiento tras actualizar.

    ## Control manual por batería

    Cada batería también expone `switch.*_battery_manual_mode`. Al activarlo, Omnibattery primero envía y verifica una orden de `0 W`, borra el modo forzado y las consignas de potencia de software de la integración, y retira esa batería del grupo automático. El estado del interruptor se conserva por batería, de modo que la exclusión sobrevive a un reinicio. La batería sigue siendo consultada y permanece incluida en la telemetría física de batería/red, pero no recibe consignas automáticas de potencia; la gestión de seguridad del driver y del BMS sigue activa.

    Al desactivar el interruptor, la batería conserva el control manual mientras se verifica la orden final de reposo. Solo entonces vuelve al grupo automático y se programa un ciclo de control inmediato. Si falla el traspaso a reposo, el interruptor sigue activado y la batería permanece manual.

    En drivers con registros (Marstek, ESPHome), las entidades sin procesar `Force Mode`, `Set Charge Power` y `Set Discharge Power` escriben directamente los registros del dispositivo, y el bucle de control reafirma esos registros en cada ciclo. Por tanto, escribir en ellas mientras la batería está bajo control automático se rechaza con un error que apunta a Manual Mode, en lugar de aceptarse y revertirse un segundo después. Activar el interruptor global `Manual Mode` o el `Battery Manual Mode` de esa batería libera la protección. Los registros de configuración de batería, como los cortes de SOC y los topes de potencia, no se ven afectados.

    Este control es independiente del interruptor global `Manual Mode`. Por ejemplo, con dos baterías, A puede dejarse en modo manual con una potencia elegida por el usuario mientras B continúa automática. Si B ya está cargando, el controlador PD incluye la carga de red CA medida de A para que B reduzca su propia carga y el contador se mantenga en cero. Cuando las baterías automáticas ya no cargan, la carga de red intencionada de A se excluye de la realimentación para que B no descargue para compensarla. La potencia solar acoplada en CC no se incluye cuando el driver expone una lectura de potencia CA independiente.

    ## Baterías que regulan por su cuenta (NOM)

    Una batería añadida [a través de entidades de Home Assistant](../configuration/batteries/generic-ha.md) con entidad de modo de operación no está en ninguno de los dos grupos: no acepta vatios, solo **NOM** (mantiene su propio contador a 0 W) o **Manual** (reposa). Su **Manual** no es el **Control Manual de Batería** de arriba: ese te cede una batería que sí acepta consignas.

    NOM va primero y las baterías controladas cubren lo que deja, en ambos sentidos. El controlador lee el contador de dos maneras: la carga se decide con la lectura física y la descarga con la lectura menos lo que cargan las baterías que nadie gobierna. Lo que descarga una NOM tampoco cuenta como excedente. Donde ninguna pide su propio sentido, la orden se lleva a 0 W sin cruzar. El límite de importación usa siempre la lectura física.

    NOM se suspende por una carga de red, un dispositivo excluido en marcha, el modo manual global, un flujo opuesto entre baterías, una carga por encima del límite de importación, una importación o exportación a propósito de más de 100 W o una potencia que no se puede leer. Los límites de potencia del sistema y por fase no alcanzan a estas baterías.

    **Active Batteries** e **Integration Status** añaden `controllable_batteries`, `nom_requested_batteries`, `nom_active_batteries`, `nom_suspended_batteries`, `nom_degraded_batteries` y `grid_charge_waiting_for_manual` cuando hay alguna.

    ## Registro unificado de bloqueadores

    Los permisos de carga y descarga se resuelven mediante un registro de bloqueadores en tiempo de ejecución. Los bloqueadores pueden ser globales o aplicarse a una batería. El controlador consulta este registro antes de retornos tempranos por banda muerta y sensor obsoleto, de modo que una orden activa se detiene en cuanto aparece un bloqueador.

    Los bloqueadores globales incluyen retraso de carga solar, reglas de carga/descarga de franjas horarias, control de descarga basado en precios y pausas de cargador VE sin telemetría. Los bloqueadores por batería incluyen los interruptores `Allow Charge` y `Allow Discharge`, SOC máximo, SOC mínimo e histéresis de carga. Otras comprobaciones de disponibilidad como la exclusión por respaldo/fuera de red y por falta de respuesta siguen separadas del registro.

    Los atributos de nivel superior `charge_blocked` y `discharge_blocked` informan del estado efectivo del sistema: pasan a `true` cuando hay un bloqueador global activo o cuando todas las baterías conocidas están bloqueadas en esa dirección. Los detalles por batería siguen visibles en `battery_charge_blockers` y `battery_discharge_blockers`.

    El registro se expone en el sensor de diagnóstico `Integration Status` mediante estos atributos:

    - `charge_blocked`
    - `discharge_blocked`
    - `charge_blockers`
    - `discharge_blockers`
    - `battery_charge_blockers`
    - `battery_discharge_blockers`

    ## Exclusión de batería sin respuesta

    Cuando una batería no entrega de forma constante la potencia ordenada —por ejemplo, por un fallo de comunicación Modbus o una respuesta de autoprotección del firmware— la integración la detecta y la retira temporalmente del grupo activo.

    Una batería se marca como sin respuesta cuando su salida medida es inferior al 10% de la consigna durante **3 ciclos de control consecutivos**. Una vez marcada, entra en una **ventana de exclusión de 5 minutos** en la que no recibe órdenes nuevas y las baterías restantes absorben su parte de carga. Cuando expira la ventana, el contador de fallos se reinicia y la batería vuelve a ser elegible.

    Las negativas a descargar con SOC bajo están exentas. En o por debajo de **20% SOC** (o justo por encima del SOC mínimo configurado), el BMS puede cortar la descarga por sí mismo —por ejemplo, una celda débil que cae bajo carga— aunque el SOC informado siga por encima del mínimo. La batería confirma la orden pero entrega 0 W; se trata como un corte esperado del BMS y no como un fallo, así que sigue en el grupo. Esto refleja el manejo de corte del BMS a SOC alto en el lado de carga.

    Este mecanismo evita que una sola batería defectuosa degrade silenciosamente el rendimiento del sistema sin alarmas ni intervención manual.
