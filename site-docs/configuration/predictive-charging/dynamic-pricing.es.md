# Carga predictiva con precios futuros

Precio dinámico lee un calendario de precios futuros y compra el déficit energético calculado en los periodos más baratos que aún pueden entregarlo a tiempo. También puede proteger la energía almacenada, gestionar la exportación solar y vender energía seleccionada durante periodos caros.

## ¿Lo necesito?

**Úsalo si…** tu proveedor publica precios por intervalos para hoy y el futuro y quieres que Omnibattery elija cuándo cargar.

**No lo necesitas si…** tu tarifa tiene periodos baratos fijos que se repiten y solo quieres cargar en ellos; usa [Franja horaria](time-slot.md). Para que el plan tenga en cuenta los precios de una tarifa así, usa aquí la fuente [Tarifa fija por franjas](#tarifa-fija-por-franjas), o la **Tarifa 2.0TD** para el contrato español de tres tramos. Si tu fuente solo expone el precio vigente ahora, usa [Precio en tiempo real](real-time-price.md).

## Antes de empezar

- Configura una fuente compatible: **Nordpool**, **PVPC**, **CKW**, **EPEX Spot**, **ENTSO-e**, **EnerPrice** (Países Bajos, todo incluido), **EnergyZero**, **Zonneplan**, **Frank Energie**, **Tibber**, **BE Electricity Prices** (Bélgica), **Tarifa 2.0TD** (España, contrato de precio fijo en tres tramos) o **Tarifa fija por franjas** (cualquier contrato con precios fijos por horas).
- Selecciona la entidad de precio actual del proveedor salvo que uses Tibber. Tibber usa el servicio `tibber.get_prices` de la integración oficial y no necesita sensor de precio. La Tarifa 2.0TD tampoco: sus precios se escriben a mano. Lo mismo vale para la Tarifa fija por franjas.
- **Solo Tarifa 2.0TD (España):** instala la integración [Workday](https://www.home-assistant.io/integrations/workday/) de Home Assistant y configúrala solo con el país **España**, sin provincia, y añade *Viernes Santo* en **Quitar festivos**. Omnibattery la usa para tratar los festivos nacionales como valle todo el día; sin ella solo lo son los sábados y domingos.
- La previsión solar es opcional. Una previsión de energía restante mejora la replanificación diurna y evita contar la solar ya producida. **Venta a precio alto** en *Solo excedente* o superior necesita que la integración de previsión configurada proporcione previsiones al panel de Energía de Home Assistant, como Solcast o Forecast.Solar.
- Decide si necesitas una fuente de precio de exportación. Es opcional. Con ella, el plan valora cada kWh exportado a esa curva, y **Retención de excedente por precio** y **Venta a precio alto** también la usan. Sin ella, el plan valora la exportación a 0 y esas dos usan el precio de importación. Con balance neto, elige también tu proveedor y tu sensor de importación como fuente de exportación; no es posible con Tibber ni con la integración oficial de Nord Pool.

## Cómo activarlo

1. Abre **Ajustes → Dispositivos y servicios → Omnibattery → Configurar** y elige **Precio dinámico** como modo de carga predictiva.
2. Selecciona **Tipo de integración de precios** y después **Sensor de precio de electricidad**. Deja el sensor vacío para Tibber y para Tarifa 2.0TD.
   Con **Tarifa 2.0TD** aparece un segundo formulario: escribe el **precio punta**, **llano** y **valle** de tu contrato (€/kWh, con impuestos), el **precio del excedente** si tienes compensación (opcional) y elige la **entidad Workday** (opcional).
   Con **Tarifa fija por franjas** también aparece un segundo formulario: escribe tus franjas (inicio, fin, días y precio) y el **precio del resto del día**; el **precio del excedente** y la **entidad Workday** son opcionales. Consulta [Tarifa fija por franjas](#tarifa-fija-por-franjas).
3. Selecciona una previsión solar opcional y, si hace falta, un sensor de precio de exportación/inyección y su tipo de integración.
4. Termina el formulario y confirma que **Carga predictiva** está activada en la pestaña **Control** de Omnibattery.
5. Deja desactivados los controles de precio opcionales hasta que el horario básico se comporte como esperas; activa solo la política que corresponda a tu objetivo.

![Configura una fuente de precios futuros](../../assets/screenshots/configuration/predictive-charging/dynamic-pricing-form.png){ width="650" style="display: block; margin: 0 auto;" }

!!! note "Elección de sensor específica del proveedor"
    Para **BE Electricity Prices** (Bélgica), elige su sensor **Current price**. Lista cada franja de hoy y mañana al precio todo incluido para cualquier contrato, también los de franjas horarias como ENGIE Empower Flextime, así que Dynamic Pricing funciona sin plantilla. Para la curva de exportación, elige su sensor **Injection price** con el mismo tipo.
    Para Zonneplan, elige **Current quarter hourly electricity tariff** para un contrato de cuarto de hora o **Current hourly electricity tariff** para un contrato horario. También se admite el antiguo **Current electricity tariff**. Para Nord Pool, elige una entidad de la integración oficial o el sensor de HACS; Omnibattery detecta el formato.

    Para **EnerPrice** (Países Bajos, v2.7.9 o posterior), elige **EnerPrice (NL, all-in)** y el sensor **All-in price for external integrations**. No hace falta cuenta ni token de ENTSO-e. Los precios ya incluyen los costes del proveedor y los impuestos configurados en EUR/kWh; no añadas IVA ni conviertas a céntimos de nuevo. Si te pagan la inyección, EnerPrice 2.7.10 o posterior tiene también el sensor **Export price for external integrations**: elige **EnerPrice (NL, all-in)** como proveedor de exportación y selecciónalo. Las configuraciones existentes que seleccionaron ENTSO-e siguen funcionando; cambiar a EnerPrice es opcional y utiliza el mismo formato de precios.

## Tarifa fija por franjas

Para un contrato cuyo precio solo depende de la hora: día/noche, discriminación horaria, Economy 7, Octopus Go, heures creuses, dal/normaal y similares. Escribes las horas y los precios, Omnibattery genera con ellos la curva de precios de hoy y de mañana, y el plan decide cuándo compensa cargar de la red. A diferencia de [Franja horaria](time-slot.md), una franja barata no es una orden de cargar: si la diferencia de precio no cubre las pérdidas de la batería, el plan no carga.

- Una franja tiene hora de inicio, hora de fin, sus días y un precio. Solo la franja 1 es obligatoria; hay cuatro.
- **Precio del resto del día** se aplica a todas las horas que quedan fuera de las franjas.
- Si dos franjas se pisan, gana la que está más abajo en el formulario.
- Una franja puede cruzar la medianoche: de 23:00 a 07:00 cubre las 00:00–07:00 y las 23:00–24:00 de cada día marcado.
- Un fin a las 00:00 es el final del día. El mismo inicio y fin es el día entero.
- Los precios cambian en los cuartos de hora: una franja que empieza a las 09:10 cuenta desde las 09:15.
- Los precios se escriben en la moneda de Home Assistant, con impuestos. El **precio del excedente** es un solo número para todo el día.
- Con una **entidad Workday**, un festivo entre semana se cobra como un domingo. Sin ella solo cuenta el calendario.

Tres ejemplos. Las horas son orientativas: usa las de tu contrato.

| Tarifa | Precio del resto del día | Franjas |
|---|---|---|
| Día/noche (Economy 7, Octopus Go, heures creuses) | Precio de día | **1:** precio de noche, todos los días, 00:30–07:30 |
| Tarifa baja de noche y todo el fin de semana (dal/normaal, día/noche belga) | Precio bajo | **1:** precio normal, de lunes a viernes, 07:00–23:00 |
| Tres precios (Italia F1/F2/F3) | Precio F3 | **1:** precio F2, de lunes a sábado, 07:00–23:00<br>**2:** precio F1, de lunes a viernes, 08:00–19:00 |

No cubre: precios que cambian con la estación (edita las franjas al cambiar de estación), un precio de excedente por franja ni las tarifas cuyo precio se anuncia la víspera, como Tempo.

## Qué verás

**Carga predictiva activa** muestra si se necesita carga, los periodos seleccionados, sus cuotas de energía y cualquier déficit no cubierto. Omnibattery elige el periodo elegible más barato que ocurre antes de cada necesidad proyectada, por lo que puede omitir el periodo más barato absoluto si llega demasiado tarde.

Un calendario visible puede ser informativo. Cuando la energía almacenada y la solar prevista ya cubren la demanda, `selected_hours` puede seguir mostrando periodos baratos útiles mientras `charging_needed` permanece en falso. Alcanzar un objetivo de carga desde red también deja disponible la carga con excedente solar; no bloquea la batería frente a la solar posterior.

El plan se reconstruye cuando nueva información cambia el horizonte restante: antes de periodos seleccionados, al final del día solar, tras una caída importante de SOC, tras una revisión importante de previsión solar, cuando llegan los precios de mañana, cuando cambia un ajuste relevante, cuando una carga grande excluida cambia cuánta solar prevista queda para la batería o cuando se mueve la [carga prevista](../excluded-devices.md#carga-prevista) de un dispositivo excluido. Pulsa **Reevaluar carga predictiva** para reconstruirlo inmediatamente.

Los controles opcionales de la pestaña **Control** resuelven problemas distintos:

| Objetivo | Control | Resultado |
|---|---|---|
| Llenar el espacio disponible de batería cuando los precios de importación son negativos | **Carga oportunista con precio negativo** | Añade periodos con precio negativo que cumplan la condición incluso sin un déficit energético normal |
| Conservar energía de batería mientras el precio actual es barato | **Descarga basada en precio** | Bloquea la descarga ordinaria hasta que el precio supera su umbral activo |
| Evitar perder solar cuando se penaliza la exportación | **Predescarga inteligente / Antilimitación de producción** | Crea espacio de batería antes de periodos de riesgo solar previsto |
| Planificar con un inversor que se apaga solo cuando el precio de exportación es negativo | **Solar apagada con precio de inyección negativo** (Ajustes avanzados) | No espera producción solar en esos periodos, así que el plan compra en otros lo que la casa necesita |
| Exportar solar ahora y absorberla después cuando el valor de inyección es inferior | **Retención de excedente por precio** | Pausa la carga por excedente fuera de los periodos seleccionados de menor precio de exportación |
| Guardar energía almacenada para periodos de demanda doméstica más caros | El propio plan (sin ajuste) | Retiene la batería donde la red es más barata que el uso posterior de la batería |
| Exigir un diferencial de compra/venta que merezca la pena | **Margen mínimo de arbitraje** | Rechaza operaciones de carga o exportación cuyo diferencial no cubra pérdidas y el margen seleccionado |
| Vender energía que la solar de mañana puede reponer durante un pico de precio que cumpla la condición | **Venta a precio alto** → *Solo excedente* | Exporta energía de batería que la solar prevista de mañana puede reponer tras cubrir la vivienda hasta el amanecer |
| Vender también energía que la vivienda necesitará después y recomprarla | **Venta a precio alto** → *Excedente + arbitraje* | Exporta energía solo cuando compensa tras las pérdidas de ciclo completo y el margen. Con precios de exportación, el plan también puede comprar energía barata para venderla después |

## Si no funciona

| Síntoma | Causa probable | Qué comprobar |
|---|---|---|
| No aparece ningún horario | Los precios futuros no están disponibles o se eligió la entidad de proveedor incorrecta | `price_data_status`, integración del proveedor y atributos del sensor de precio |
| Aparecen periodos baratos pero no empieza la carga | El calendario es informativo, no queda déficit o ya se cumplió la cuota por periodo | `charging_needed`, `slot_energy_targets_kwh` y SOC objetivo de batería |
| Se omitió el periodo más barato | Ocurre después del plazo energético, supera el techo de precio o no cumple el margen de arbitraje | `energy_deadlines`, controles de precio activos y `total_shortfall_kwh` |
| El horario informa de un déficit no cubierto | Los periodos elegibles no pueden suministrar suficiente energía antes de necesitarla | Techo de precio, potencia de carga, capacidad de batería y límites de fase y Máximo de importación de red |
| Faltan periodos más baratos de mañana | El proveedor aún no los ha publicado o se permite que termine el periodo activo antes de replanificar | Datos del proveedor y **Reevaluar carga predictiva** tras su publicación |
| Una función de precio está activada pero inactiva | No están disponibles su previsión, perfil, precio de exportación, capacidad de batería o lectura de red requeridos | Sensor binario de estado de la función y atributo de motivo |
| El excedente solar se exporta inesperadamente | **Retención de excedente por precio** seleccionó un periodo posterior de absorción más barato | **Estado de retención de excedente por precio** y su próxima hora de liberación |
| La batería no descarga | **Descarga basada en precio**, una retención del plan (**Estado de reserva de descarga**), franjas horarias de funcionamiento u otro bloqueo de descarga están activos | **Estado de integración**, sensores de estado de funciones y [franjas horarias de funcionamiento](../time-slots.md) |
| **Venta a precio alto** en *Solo excedente* no vende | La previsión solar de mañana no puede reponer ni una parte del excedente, la integración de previsión no proporciona previsiones al panel de Energía o no existe un periodo de exportación rentable | **Estado de venta a precio alto**, su atributo de motivo, la previsión solar de mañana y los precios de exportación |

??? "Detalles avanzados"
    ### Normalización de fuentes de precio

    Omnibattery admite **Nordpool**, **PVPC**, **CKW**, **EPEX Spot**, **ENTSO-e**, **EnerPrice** (Países Bajos, todo incluido), **EnergyZero**, **Zonneplan**, **Frank Energie**, **Tibber**, **BE Electricity Prices**, **Tarifa 2.0TD** y **Tarifa fija por franjas**. Los analizadores de proveedores normalizan los periodos de precios fechados al mismo horario local.

    Frank Energie necesita la [integración HACS de Frank Energie](https://github.com/HiDiHo01/home-assistant-frank_energie). Lee el atributo `prices` del sensor elegido (`from`, `till`, `price`), incluido mañana cuando está disponible. Los precios ya están en moneda principal/kWh con impuestos incluidos y no se reescalan. Usa el sensor de precio all-in para importación, por ejemplo `sensor.frank_energie_electricity_prices_current_electricity_price_all_in`, y el sensor con impuestos y margen para exportación, por ejemplo `sensor.frank_energie_electricity_prices_current_electricity_price_including_tax_and_markup`. Los periodos pueden ser horarios o cuartohorarios.
    EnergyZero llama a `energyzero.get_energy_prices` para hoy y mañana usando la entidad eléctrica seleccionada, su entrada de integración, el tipo de precio de mercado/todo incluido y el intervalo horario/cuarto horario. Los precios incluyen IVA y ya están en EUR/kWh. Si los precios de mañana aún no están disponibles, se conservan los de hoy.

    Zonneplan lee el atributo `forecast` del sensor elegido, incluido mañana cuando está disponible. Los importes de previsión se dividen por 10.000.000 para obtener moneda principal/kWh con impuestos incluidos; el estado actual del sensor ya está en moneda principal/kWh. Se conservan los precios negativos y cero. Las entradas modernas conservan límites de periodo explícitos; las entradas heredadas usan periodos de una hora. Para la curva de exportación, el precio EPEX puro se deriva de `price_tax_excluded` (`(price_tax_excluded - 0.02) / 1.21`) a partir del 1 de enero de 2027 (fin de la compensación neta holandesa / *salderingsregeling*). La exportación diurna (tanto solar como de batería) recibe la bonificación solar de Zonneplan cuando está activada: la tarifa de compra sin IVA (0,0165 €) más un 10% sobre EPEX y esa tarifa, o solo la tarifa cuando la suma es negativa. La exportación nocturna recibe el precio EPEX puro. Hasta 2030 la exportación vale al menos el 50% de EPEX más la tarifa, el mínimo legal, salvo que EPEX sea negativo. Los periodos anteriores a 2027 conservan la base con impuestos incluidos del balance neto.

    Hay dos [reglas de la bonificación de Zonneplan](https://www.zonneplan.nl/energie/zonnebonus) que no se tienen en cuenta. Zonneplan paga la bonificación por un máximo de 7.500 kWh exportados por año natural, mientras que Omnibattery la aplica sin límite: si exportas más, los precios a partir de ese punto son demasiado altos. Zonneplan tampoco paga la bonificación por la exportación desde su propia batería doméstica; consulta [Zonneplan Nexus](../batteries/solis-nexus.md#bonificacion-de-exportacion-de-zonneplan).

    Una entidad Nord Pool de HACS se lee desde `raw_today` y `raw_tomorrow`. Si `price_in_cents` es verdadero, Omnibattery convierte el calendario y el precio en vivo a moneda principal/kWh. Para una entidad oficial de Nord Pool, resuelve el área de mercado, llama a `nordpool.get_prices_for_date`, convierte moneda/MWh a moneda/kWh y actualiza la caché cada hora.

    Tibber llama a `tibber.get_prices`, almacena en caché los precios de hoy y los de mañana una vez publicados y actualiza la caché cada hora. La integración oficial de Tibber debe estar ya configurada.

    Tarifa 2.0TD (España) no lee ningún sensor: genera los tramos horarios de hoy y mañana a partir del reloj y de los tres precios que has escrito. En días laborables, valle de 00 a 08, punta de 10 a 14 y de 18 a 22, y llano el resto; sábados, domingos y festivos son valle todo el día. Los festivos se consultan cada día a la integración Workday con `workday.check_date` para hoy y mañana (el sensor de Workday solo conoce el día en curso). Configura Workday con el país España y sin provincia: con provincia, los festivos autonómicos y locales se tomarían por valle sin serlo. Workday también marca el Viernes Santo, que en la 2.0TD no es valle por no tener fecha fija: quítalo en **Quitar festivos** de Workday o ese día el plan lo tratará como valle. Si la entidad Workday falta o no responde, solo los fines de semana cuentan como valle. Las horas son las de península, Baleares y Canarias; Ceuta y Melilla (una hora más tarde) no están contempladas.

    La Tarifa fija por franjas tampoco lee ningún sensor: genera los tramos de cuarto de hora de hoy y mañana a partir del reloj, las franjas y el precio del resto del día, así que el plan siempre tiene precios hasta el final de mañana. Los festivos se consultan a la integración Workday de la misma forma, para hoy y mañana; un festivo que cae en sábado sigue siendo sábado. Si la entidad Workday falta o no responde, solo cuenta el calendario.

    El planificador usa horas locales de reloj. Durante la transición de horario de verano (DST) de otoño, los periodos locales repetidos no pueden representarse por separado; se omite un periodo cuyo final local precede al inicio. Revisa el horario los días de cambio de hora.

    ### Plan cronológico diario

    A las 00:05 locales, Omnibattery:

    1. Proyecta consumo de la vivienda, solar y energía utilizable de batería en intervalos de 15 minutos hasta el próximo amanecer local. El amanecer se limita a 00:00–12:00; si no puede calcularse, el horizonte termina a medianoche.
    2. Obtiene los periodos de precio disponibles hasta ese horizonte.
    3. Detecta cuándo la energía acumulada alcanzaría el SOC mínimo y reserva los periodos elegibles más baratos que pueden entregar cada requisito antes de su plazo.
    4. Calcula el precio medio diario sobre el horizonte disponible.
    5. Asigna a cada periodo seleccionado una cuota de energía; solo la energía sin un plazo anterior se optimiza libremente por precio.

    «Más barato» significa más barato entre los periodos que pueden cumplir el requisito a tiempo. La proyección limita la energía almacenada a la capacidad utilizable de la flota, por lo que la solar que no cabe no se arrastra como energía ficticia. Un plan parcial sigue siendo ejecutable, pero registra si el filtro de precio o la capacidad física de los periodos causó los kWh no cubiertos.

    Solo la solar restante de hoy entra en el horizonte de control. La demanda doméstica posterior a medianoche se incluye hasta el amanecer, cuando puede empezar la producción de mañana. **Margen de seguridad de previsión solar** se resta una vez de esa previsión. Es una parte del sol previsto (10 % por defecto), así que un día parcial o un horizonte de dos días cede su propia parte; sin previsión solar no hay margen. El anti-vertido guarda esa parte del sol de cada franja de precio negativo como hueco extra, hasta lo que la batería puede cargar en la franja. Es un control en vivo, no un campo de formulario.

    Si faltan precios a las 00:05, la evaluación se reintenta a intervalos de 15 minutos durante la primera hora, hasta cuatro reintentos. Si Home Assistant arranca después de la evaluación diaria y no existe plan, reconstruye el horizonte restante tras un retraso de arranque de 15 segundos.

    ### Reevaluación automática

    El plan diario puede reconstruirse mediante estos eventos:

    - **Antes de un periodo seleccionado:** una hora antes de un futuro periodo seleccionado, Omnibattery comprueba el balance restante. Elimina silenciosamente el periodo si ahora basta la energía o lo confirma mediante notificación si persiste el déficit. Los periodos consecutivos no se reconsideran mientras el anterior está cargando.
    - **Evaluación de final del día:** cuando se ha detectado el inicio solar, se ejecuta aproximadamente 1,5 horas antes del final de producción estimado; en caso contrario usa las 16:00. Reconstruye el plan del horizonte restante, igual que las demás reconstrucciones.
    - **Caída de SOC:** el plan se reconstruye cuando el SOC de la flota cae tres puntos porcentuales por debajo de lo que proyectaba para el final del cuarto de hora en curso; así también detecta una carga planificada que no ocurrió. Sin proyección, un plan cronológico se reconstruye tras caer cinco puntos desde la última media de flota evaluada, y un plan alternativo no cronológico tras 30 puntos. Una subida de SOC no lo activa.
    - **Revisión de previsión solar:** una previsión con periodos fechados (Solcast, Forecast.Solar, Open-Meteo...) reconstruye el plan cuando el resto de hoy y mañana difieren al menos 0,1 kWh, hora a hora, de la previsión con la que se hizo el plan, con un periodo de espera de 30 minutos. Una previsión sin periodos fechados necesita un cambio de al menos 1,5 kWh en cualquier dirección, tras eliminar la solar medida desde la lectura guardada. Un sensor no disponible no se trata como una previsión desplomada.
    - **Reclamación solar de dispositivo excluido:** un cambio importante en una carga excluida, como una sesión de vehículo eléctrico, reconstruye el plan porque ese dispositivo cambia cuánta solar prevista queda para la batería.
    - **Carga prevista de dispositivo excluido:** el plan se reconstruye cuando la [carga prevista](../excluded-devices.md#carga-prevista) de un dispositivo se mueve 2 kWh o más, contados cuarto de hora a cuarto de hora sobre los cuartos que quedan por venir, así que también cuenta un plan que se desplaza sin cambiar su total. Tras una de estas reconstrucciones la siguiente espera 15 minutos, luego 30 y luego una hora mientras se sigan encadenando, y vuelve a 15 tras una hora de calma. Un plan que solo se acorta o desaparece espera siempre solo 15 minutos. Mientras el dispositivo informa del mismo fin y la misma energía que cuando se hizo el plan, su reserva se queda donde el plan la puso: un dispositivo que no ha empezado cuando se estimaba no reconstruye el plan mientras espera, solo cuando empieza.
    - **Precios de mañana:** los precios recién publicados reconstruyen el horizonte restante una vez al día. Si hay un periodo de carga seleccionado en curso, la reconstrucción espera hasta que termine.
    - **Ajustes relevantes:** los cambios de SOC mínimo/máximo de batería, **Margen de seguridad de previsión solar** o **SOC mínimo garantizado** reconstruyen el plan en el siguiente ciclo de control.

    Las referencias diarias se reinician a medianoche. Las protecciones en ejecución, control manual, estado de respaldo, permisos de franjas horarias, disponibilidad de batería y límites de SOC siguen siendo autoritativos durante cada reconstrucción.

    **Reevaluar carga predictiva** reconstruye inmediatamente el horizonte restante de Precio dinámico. No crea un plan de varios días: una reconstrucción de tarde cubre el periodo restante hasta el próximo amanecer, mientras que el siguiente plan diario normal se construye a las 00:05.

    ### Carga oportunista con precio negativo

    Esta función opcional selecciona independientemente periodos de importación horarios o de cuarto de hora cuyo precio normalizado sea inferior a cero. Calcula la energía de batería necesaria para alcanzar el SOC máximo configurado de cada batería y toma primero los periodos más negativos. No se requiere previsión solar.

    Cada periodo seleccionado registra `deficit`, `negative_price` o `combined` como su propósito. En `selected_hours`, un periodo de déficit que el plan carga mientras la carga completa semanal sigue pendiente aparece como `weekly_full`. Un periodo de déficit con precio positivo conserva el objetivo normal de déficit. En un periodo combinado, se aplica el mayor de los objetivos de déficit y oportunidad. La carga se detiene en el SOC máximo configurado de cada batería y se eliminan los periodos solo de oportunidad no usados.

    Durante una ventana de riesgo de limitación de producción, la carga oportunista solo puede usar el espacio de batería que queda después de reservar espacio para la solar esperada:

    ```text
    opportunistic space = current free space − remaining solar reserve
    ```

    Un requisito de SOC mínimo garantizado es la excepción de seguridad. La falta de datos solares hace que la antilimitación de producción falle de forma segura, pero no cancela una oportunidad válida de precio de importación negativo. Máximo de importación de red, límites de batería, control manual, estado de respaldo, disponibilidad y demás bloqueos de seguridad siguen aplicándose.

    ### Predescarga inteligente / Antilimitación de producción

    Esta función opcional no controla un inversor solar. Encuentra periodos donde el precio de **exportación** es igual o inferior a **Umbral de precio de inyección negativo** (el de importación si no hay sensor de precio de exportación) y el excedente solar previsto supera el consumo de la vivienda. Antes del primer periodo de riesgo, selecciona los periodos elegibles de mayor valor para predescargar hasta que exista suficiente espacio de batería, sujeto a suelos de SOC, reservas, límites de potencia y bloqueos.

    Con sensor de precio de exportación, la predescarga la decide el propio plan de Precio Dinámico, junto con la carga de red y las demás decisiones: cuándo descargar y cuánto, hasta el sol de mañana cuando sus precios están publicados. Solo hace el hueco que necesita el sol del riesgo, contando lo que la casa gastará antes del riesgo, nunca por debajo de la reserva, nunca dentro de un periodo de riesgo y nunca con un precio de exportación de la batería igual o inferior al umbral; no compra energía antes de un riesgo solo para descargarla. En esos periodos la batería también puede dejar de cargar y exportar el excedente solar, para mantener libre ese espacio. La notificación del plan lista esos periodos («Making room for the sun») y `curtailment_status` muestra los periodos de riesgo y de descarga del plan con `decided_by: plan`. Sin sensor de precio de exportación, la predescarga funciona como se describe a continuación.

    El umbral de inyección negativa predeterminado es 0 moneda/kWh. **SOC más bajo de predescarga** añade un suelo; su valor predeterminado es 20%, mientras que un valor de 0 usa los suelos existentes de las baterías. Los periodos de riesgo se agrupan en bloques de aproximadamente una hora para reducir cambios repetidos.

    La exportación es automática: la batería puede exportar hasta la potencia de descarga de la flota, solo para crear el espacio calculado.

    Durante un periodo de riesgo, el objetivo neto de red se limita a cero para que la batería pueda cubrir el consumo de la vivienda sin exportación deliberada. Siguen prevaleciendo SOC mínimo y mínimo garantizado, franjas horarias de funcionamiento, control manual, estado de respaldo, baterías no disponibles y protección de capacidad. La falta de precios, previsión, SOC, capacidad o datos de red elimina la anulación y el bloqueo.

    `curtailment_status` informa de estado, motivo, siguiente periodo de riesgo, espacio necesario/actual, descarga planificada, déficit no cubierto, objetivos de batería, periodos seleccionados y objetivo de exportación activo. Los atributos para automatización incluyen `protected_window_active`, `headroom_deficit_kwh`, `inverter_curtailment_required`, `charge_limit_reason` y `charge_limit_reasons`. Los diagnósticos también exponen `solar_reserve_remaining_kwh`, `current_free_space_kwh` y `opportunistic_space_available_kwh`.

    `active_export_target_w` es el objetivo de la batería, no una orden universal para un inversor solar. Una automatización de inversor debe aplicar y después restaurar su propio límite.

    ### Solar apagada con precio de inyección negativo

    Algunos inversores solares, o la automatización que los controla, apagan los paneles del todo mientras exportar cuesta dinero. Sin esta opción el plan sigue contando con ese sol. Para activarla, abre la pestaña **Control**, muestra los **Ajustes avanzados** en la tarjeta de carga predictiva y enciende **Solar apagada con precio de inyección negativo**. Viene desactivada.

    Un periodo cuenta como apagado cuando su precio de exportación es igual o inferior a **Umbral de precio de inyección negativo** (el de importación si no hay sensor de precio de exportación), la misma regla que la predescarga inteligente. Su sol previsto pasa a 0: se quita, no se mueve a otras horas. El plan, las notificaciones, la gráfica *Operación diaria* y todas las funciones de precio usan entonces esa misma previsión, y la predescarga inteligente no hace hueco para ese sol. Los periodos sin precio publicado conservan su sol hasta que se conoce el precio; entonces el plan se reconstruye una vez.

    Límites:

    - **Déjala apagada si tu inversor solo deja de exportar.** Sigue alimentando la casa y puede cargar la batería, así que ese sol es real.
    - No apaga el inversor; eso lo hace el propio inversor o tu automatización.
    - Los paneles conectados directamente a una batería pueden seguir produciendo en esas horas, y el plan tampoco cuenta ese sol.
    - Necesita una previsión solar con horas, como Solcast, Forecast.Solar u Open-Meteo. Con una previsión que solo da un total, el sol de hoy se queda como está. Si añades esa previsión al panel de Energía de Home Assistant, Omnibattery obtiene las horas.
    - Las horas con el inversor apagado no entran en la forma solar aprendida, y un día con media hora o más de ellas no entra en el **Margen de seguridad de previsión solar** aprendido. Los días aprendidos antes de activarla se quedan hasta que otros más nuevos los sustituyen.

    ### Retención de excedente por precio

    Esta función opcional decide cuándo absorber excedente solar bajo una tarifa de exportación dinámica. Estima el objetivo diario de energía restante de la batería, distribuye solar y consumo esperados entre futuros periodos de precio y selecciona los periodos de menor precio de exportación que pueden absorber ese objetivo. Un periodo de precio bajo sin excedente disponible no se selecciona solo por ser barato.

    Fuera de los periodos seleccionados añade el bloqueo de carga `surplus_price_hold`. La carga de batería se limita a 0 W y el excedente se exporta, mientras que la descarga de batería para autoconsumo sigue disponible.

    La retención se libera en un periodo de absorción seleccionado, tras el plazo solar, una vez alcanzado el objetivo, cuando los periodos restantes no pueden cubrir el objetivo o cuando el mejor ahorro restante es inferior a **Ahorro mínimo de retención de excedente**. Ese control tiene por defecto 0,02 moneda/kWh. El objetivo sigue el SOC en vivo en cada ciclo, y el plan se reconstruye cada cinco minutos y durante las reconstrucciones normales de Precio dinámico.

    La falta de precios, previsión, SOC/capacidad utilizable o entradas finitas libera la retención. El retraso de carga, un periodo activo de carga desde red, carga con precio negativo, antilimitación de producción, carga completa semanal, protección de picos, pausa de vehículo eléctrico, control manual, control de franjas horarias y una batería en su suelo de SOC también la liberan.

    **Sensor de precio de exportación/inyección** es opcional. Cuando falta, se reutiliza la curva de importación. Con Tarifa 2.0TD o Tarifa fija por franjas, el **precio del excedente** hace de curva de exportación plana sin necesidad de sensor; déjalo vacío si no tienes compensación. Un sensor de exportación configurado tiene prioridad sobre ese precio. Tibber no puede suministrar la curva de exportación porque su caché de servicio pertenece a la fuente de importación. Un sensor de exportación fallido no plantea el problema de reparación del precio de importación.

    **Estado de retención de excedente por precio** informa de estado, motivo, objetivo diario, capacidad de absorción restante, plazo, próxima liberación, periodos seleccionados y sus precios, y la fuente de curva. **Estado de integración** informa de `surplus_price_hold` mientras está activa.

    ### Descarga basada en precio y umbral de descarga separado

    **Descarga basada en precio** comprueba el precio actual en cada ciclo de control. Si está por encima de su umbral, se permite la descarga PD normal; en o por debajo del umbral, la descarga se bloquea y se congela el estado del controlador.

    Precio dinámico usa **Techo de precio de carga** cuando está configurado; de lo contrario usa la media diaria calculada sobre el horizonte de planificación actual. Si no existe ninguno, este bloqueo no actúa. El umbral máximo también impide la carga desde red a precios superiores.

    **Umbral de precio de descarga** puede abrir una banda de precio inactiva. Debe estar en o por encima del techo de carga:

    ```text
    price ≥ discharge threshold                   → discharge allowed
    charge ceiling < price < discharge threshold → neither grid charge nor discharge
    price ≤ charge ceiling                        → discharge blocked; cheap grid charge may run
    ```

    Deja vacío el umbral de descarga separado para usar el umbral máximo de precio en ambas decisiones. La carga por excedente solar sigue disponible en la banda inactiva. Las franjas horarias de funcionamiento y el permiso de precio deben permitir ambos la descarga; consulta [franjas horarias de funcionamiento](../time-slots.md).

    ### Retener la batería para una hora más cara

    El plan puede retener la batería en un periodo: la red alimenta la casa allí y la energía almacenada se guarda para un periodo más caro posterior. Lo hace siempre que el plan entero cuesta menos, contando las pérdidas de ida y vuelta, y nunca en empate; no hay interruptor ni ahorro mínimo (#888). Un periodo retenido puede seguir a una carga en el mismo periodo, para que la energía comprada allí no se gaste al precio al que se compró. Cada retención nueva le cuesta 1 céntimo al planificador (nunca se muestra en el coste), así que no alterna entre retener y cubrir por diferencias de precio pequeñas.

    Cuando el plan lo hace el planificador anterior (un respaldo, ver el aviso del planificador), no se retiene nada. El control manual, la antilimitación de producción, una franja manual y la protección de picos sueltan la retención; el límite de importación de red y la protección de emergencia la ignoran.

    **Estado de reserva de descarga** está activo mientras el plan retiene una batería, con el periodo retenido (`held_slot`), dónde acaba el tramo de periodos retenidos (`held_until`), las baterías retenidas y la protección que soltó una retención (`release_reason`). **Estado de integración** informa de `price_reserve_hold` mientras una batería está retenida.

    ### Margen mínimo de arbitraje y eficiencia de ciclo completo

    El **Margen mínimo de arbitraje** rechaza un periodo de carga salvo que el valor esperado de descarga futura cubra las pérdidas de conversión y el margen seleccionado:

    ```text
    expected_discharge_price × round_trip_efficiency − charge_price ≥ margin
    ```

    Vacío o 0 significa ningún beneficio sobre las pérdidas: decide solo la eficiencia de ida y vuelta. Se aplica además de **Techo de precio de carga**, y prevalece el techo más estricto. Filtra el plan de las 00:05 y cada reconstrucción posterior, incluida la evaluación de final del día. La energía necesaria para **SOC mínimo garantizado** es la excepción: solo la limita **Techo de precio de carga**.

    `expected_discharge_price` se calcula por kWh almacenado, no para todo el déficit. Los periodos de carga más baratos se emparejan con los periodos posteriores más caros, y cada periodo posterior cuenta una sola vez. Así, el primer kWh se compara con el pico de la tarde y el último con la hora más barata que sustituiría. La energía que la vivienda necesita en un momento dado se compara con el precio de importación en ese momento. Si importar entonces cuesta menos que cargar antes con las pérdidas del ciclo, esa energía se deja a la red y aparece como `cheaper_to_import_kwh` en lugar de como déficit. Si ningún periodo cumple, `chronological_plan_reason` vale `price_threshold` y `cheapest_rejected_slot` muestra el periodo más barato con el techo que no alcanzó.

    **Eficiencia de ciclo completo** representa la eficiencia marginal de energía de CA a CA; valores inferiores requieren un diferencial bruto mayor. Hasta que fijes un valor, la integración usa la eficiencia que mide en tus baterías (media ponderada por capacidad), cuando una batería tiene historial suficiente: al menos 50 ciclos equivalentes con una relación vitalicia entre 0,75 y 0,95 o, en Venus A/D, ambos tramos de carga y descarga muestreados; el control deslizante muestra entonces ese valor, con la etiqueta *medido*. Sin una medición válida usa 0,85. Mover el control deslizante fija un valor que se usa siempre tal cual, 0,85 incluido. Para volver al valor medido, toca el valor en la tarjeta y elige **Usar la medida**, o llama a la acción `omnibattery.use_measured_round_trip_efficiency`. Las instalaciones que tenían 0,85 guardado siguen usando el valor medido. El valor en uso y su origen aparecen como `round_trip_efficiency_used` y `round_trip_efficiency_source` en el diagnóstico de carga predictiva.

    El mismo margen mínimo se aplica a **Venta a precio alto**, de manera que las decisiones de compra y venta usan una sola preferencia de riesgo económico.

    ### Venta a precio alto

    Un selector, desactivado por defecto y disponible solo con **Precio dinámico**, fija cuánta energía almacenada se puede vender en periodos de exportación caros. Cada nivel incluye el anterior:

    - **Desactivada**: no se vende nada.
    - **Solo excedente**: vende la energía que la vivienda no necesitará antes del amanecer y que la solar de mañana puede reponer. Nunca te hace comprar de la red.
    - **Excedente + arbitraje**: vende también energía que la vivienda necesitará después y la recompra de la red cuando sale más barato. Con precios de exportación, también puede comprar de la red solo para vender después.

    En ningún nivel se vende energía en un periodo de precio en el que la [carga prevista](../excluded-devices.md#carga-prevista) de un dispositivo excluido reserva importación de red: esa energía iría al dispositivo.

    #### Excedente + arbitraje

    La forma de decidir de este nivel depende de si Omnibattery conoce tus precios de exportación. En ambos casos, la exportación nunca cruza el suelo de SOC de una batería.

    **Con precios de exportación** (un sensor de precio de exportación, o el precio del excedente de la Tarifa 2.0TD o de la Tarifa fija por franjas), el plan de Precio dinámico decide las ventas junto con la carga de red y las retenciones. Busca el menor coste total con los precios que conoce, contando las pérdidas de ciclo completo. Por eso puede cargar de la red en un periodo barato y vender esa energía en uno caro, aunque la vivienda no la necesite después. Nunca vende en un periodo con un precio de exportación de 0 o inferior.

    Para la energía que se compra y luego se vende, el **Margen mínimo de arbitraje** cuenta dos veces: una por kWh comprado y otra por kWh vendido. Por ejemplo, con una compra a 0,10 €/kWh, una eficiencia de ciclo completo del 85 % y un margen de 0,05 €/kWh, vender a 0,21 €/kWh no cumple la condición, pero vender a 0,26 €/kWh sí. Con el margen vacío o a 0, basta una pequeña ganancia además de las pérdidas. Para no comprar nunca de la red para una venta, elige *Solo excedente*.

    **Sin precios de exportación**, las ventas se valoran al precio de importación y siguen las reglas de abajo. Este nivel vende entonces energía almacenada en un periodo caro que cumple la condición solo cuando sigue ahorrando dinero tras comprar de la red la demanda de la vivienda que esa energía habría cubierto. No vende energía sin demanda doméstica posterior; sobre esa energía deciden las reglas de *Solo excedente*.

    Cuando la previsión indica que la batería se agotará antes del amanecer y el plan no retiene la batería (lo hizo el planificador anterior), Omnibattery compara el precio de exportación con los últimos periodos de demanda de la vivienda que se comprarían de la red por la venta. Empieza por el último periodo antes del amanecer y se detiene en la primera venta que no compensaría. Por ejemplo, si la batería iba a durar hasta las 05:00, vender a las 18:00 hace que se agote algo antes, hacia las 04:00. Lo que se vuelve a comprar es la demanda de 04:00 a 05:00, así que la venta se compara con ese precio, no con el periodo caro de las 20:00, que la batería sigue cubriendo.

    Si la previsión indica que la batería durará hasta el amanecer, o el plan puede retenerla, se mantiene la regla conservadora: el precio de exportación debe superar el precio de importación posterior más alto, más el **Margen mínimo de arbitraje**. El periodo de exportación que cumple la condición y tiene el precio más alto recibe primero energía. La exportación deliberada neta a red usa el límite efectivo de descarga de la flota; no existe un control separado de límite de exportación con precio alto.

    #### Solo excedente

    Este nivel vende energía de batería que la vivienda no necesitará antes del amanecer de mañana, pero solo cuando la solar prevista para mañana puede reponerla.

    Su presupuesto de exportación parte de la energía utilizable de batería y reserva después lo necesario para el consumo previsto de la vivienda hasta el amanecer, contando con la previsión solar menos el **Margen de seguridad de previsión solar**. El coste de vender es el ingreso de exportación que se deja de percibir mañana mientras la solar rellena la batería, no el precio pagado originalmente para cargarla. Solo vende cuando el precio de exportación actual es superior al precio de exportación más alto previsto durante la recarga de mañana, ajustado por la **Eficiencia de ciclo completo** y el **Margen mínimo de arbitraje**.

    Con una tarifa de inyección plana nunca vende: vender ahora y recargar después solo perdería energía en el ciclo de batería. Cuando la solar de mañana no puede reponer todo el excedente, por ejemplo porque la casa tira de la batería por la mañana antes de que salga el sol, vende solo la mayor parte que la solar todavía puede reponer y guarda el resto. Solo permanece inactiva cuando ni una venta pequeña podría reponerse. Usa la previsión de mañana de la integración solar ya configurada en Omnibattery; no hace falta configurar otro sensor, pero esa integración debe proporcionar previsiones al panel de Energía de Home Assistant.

    El plan se reconstruye cada cinco minutos y la retirada se comprueba en cada ciclo de control. Cobertura de precio ausente, un periodo caducado, antilimitación de producción, protección de capacidad, carga completa semanal, un periodo activo de carga desde red, control manual, control de franjas horarias, un contador de red no válido o cualquier bloqueo de descarga detienen ambas políticas de exportación. Bajar el selector elimina la política retirada en el siguiente ciclo de control.

    **Estado de venta a precio alto** informa de estado, motivo, potencia objetivo, demanda posterior protegida, energía utilizable, energía asignada y asignaciones por periodo con sus umbrales. Sus diagnósticos de exportación de excedente incluyen `trigger_1_budget_kwh`, `refill_price`, `trigger_1_reason`, `surplus_export_enabled` y `surplus_kwh` para cada periodo.

    ### Atributos de diagnóstico

    El sensor binario `predictive_charging_active` expone:

    | Atributo | Significado |
    |---|---|
    | `charging_needed` | Si el balance restante requiere carga desde red |
    | `selected_hours` | Periodos y precios seleccionados; pueden ser informativos cuando no hace falta carga |
    | `average_price` | Precio medio sobre el perfil evaluado |
    | `estimated_cost` | Coste de carga estimado |
    | `evaluation_time` | Hora de la última evaluación completada, también si el plan no cambió o no tiene franjas de carga. La tarjeta *Operación diaria* también la muestra |
    | `price_data_status` | Resultado de fuente de precio como `ok (N slots)`, `sensor_unavailable`, `no_slots` o `not_evaluated` |
    | `chronological_planning_active` | Si la planificación consciente de plazos produjo el horario |
    | `chronological_source` / `solar_timeline_source` | Fuentes de tiempo de demanda de la vivienda y solar |
    | `earliest_projected_depletion` | Primer cruce de SOC mínimo proyectado sin carga desde red |
    | `deadline_required_kwh` / `flexible_required_kwh` | Energía vinculada a plazos y energía optimizada libremente por precio |
    | `deadline_shortfall_kwh` / `total_shortfall_kwh` | Energía urgente y total que los periodos elegibles no pueden entregar |
    | `energy_deadlines` | Requisitos acumulados y plazos ISO locales |
    | `slot_energy_targets_kwh` / `slot_deadlines` | Cuotas y plazos por periodo |
    | `energy_horizon_end` | Límite del próximo amanecer o medianoche si no puede calcularse |
    | `learned_charge_power` | Por batería: la potencia de carga con la que se reservan los periodos (`planning_w`), la que mantuvo en sus últimas cargas desde la red (`learned_w`, vacía hasta que cuenten 3) y cuántas se registraron (`runs`) |
    | `planning_horizon_reason` | Por qué el plan se extendió o no más allá del próximo amanecer: `extended`, `no_price_slots`, `no_tomorrow_prices`, `solar_profile_off`, `no_tomorrow_solar_periods` (sin previsión fechada para mañana, ni del sensor ni del panel de Energía), `no_consumption_profile` o `daily_evaluation` |
    | `overnight_consumption_kwh` | Demanda doméstica prevista posterior a medianoche hasta el límite |

    Los periodos de cada batería se reservan con la potencia que mantuvo en sus últimas cargas desde la red, cuando es al menos un 10 % menor que su potencia de carga configurada: la mediana de las últimas 7, ponderada por su duración, una vez registradas 3 de los últimos 30 días, y nunca por debajo del 20 % de la configurada. Sin 3 cargas así, por ejemplo tras un mes sin cargar desde la red, vuelve a aplicarse la potencia configurada. Una carga cuenta solo mientras se pide a la batería su potencia máxima, fuera del último 5 % por debajo de su techo de carga; el tiempo en que se dosifica hasta el objetivo de un periodo no cuenta, ni el tiempo en control manual. Las cargas desde la red de día y de noche cuentan igual; la carga solar no. El plan cuenta con que el excedente solar se cargue a la potencia configurada: un excedente variable, casi siempre por debajo de la potencia máxima, calienta menos las baterías que horas de carga desde la red. Una batería que se calienta hasta el límite de carga por temperatura durante la noche, o a la que su BMS frena con frío, se planifica con la potencia que realmente mantiene. Solo cuentan las cargas con la potencia de carga actual de la batería: cambiarla reinicia el registro, y volver al valor anterior recupera las cargas de antes.

    Las notificaciones usan el mismo límite de planificación y muestran la demanda nocturna por separado. La notificación del plan termina con la hora en que se calculó ese plan; no se vuelve a enviar mientras las revisiones posteriores lo dejen igual. La cronología solar fechada prefiere periodos del proveedor, después un perfil solar local maduro y después una curva de luz diurna sinusoidal; una fuente no válida pasa atómicamente a la siguiente.
