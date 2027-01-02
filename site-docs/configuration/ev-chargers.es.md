# Cargador VE gestionado (beta)

Omnibattery puede gobernar un wallbox junto con las baterías: fija la corriente de carga según el excedente solar, las horas baratas o un horario, e impide que la batería alimente al coche. Es distinto de un [dispositivo excluido](excluded-devices.md), que Omnibattery solo observa.

!!! warning "Beta: el control viene apagado"
    Tras la configuración el cargador queda en **modo monitor**: el panel muestra la corriente que Omnibattery *aplicaría*, pero no envía órdenes. Activa **Control Omnibattery** solo después de observarlo un tiempo con tu cargador.

## ¿Lo necesito?

**Úsalo si** quieres que el coche cargue con el excedente solar, en las horas más baratas antes de una salida o con un horario semanal, sin que la batería se vacíe en el coche.

**No lo necesitas si** otro sistema (evcc, la app del wallbox) ya controla la corriente. En ese caso añade el wallbox como [dispositivo excluido](excluded-devices.md); con evcc, consulta [evcc](evcc.md). Nunca configures los dos para el mismo wallbox: Omnibattery crea un aviso en Reparaciones e ignora el excluido.

## Sin baterías {#without-batteries}

Omnibattery también funciona sin ninguna batería, para gestionar el cargador solo con el sensor de red. En el asistente de configuración pon **Número de baterías** a **0**: el asistente solo pregunta entonces si quieres configurar un origen de precios, y termina. Añade después el cargador en **Configurar → Cargadores VE**. Para añadir una batería más adelante, elige **Configurar → Baterías → Añadir una batería**.

| Qué funciona | Cómo |
|---|---|
| **Solar** y **Solar + mínimo** | Con la exportación que ve el sensor de red: no hace falta sensor solar ni previsión. Sin paneles, Solar espera y Solar + mínimo carga al mínimo |
| **Horas baratas** y **Garantizar salida** | Necesitan un origen de precios: marca **Configurar un origen de precios** en el asistente, o abre **Configurar → Precios**. Sirve cualquier proveedor de Precios Dinámicos, incluida la tarifa fija por franjas |
| **Rápido** y **Programado** | Igual que con baterías |
| Importación máxima de red y límites por fase | El coche se recorta para no superarlos, igual que con baterías |
| Consumo de casa y energía del día | Con el sensor de red más el sensor de producción solar. Con paneles ese sensor hace falta: sin él, el consumo de la casa no se puede saber mientras el medidor exporta. El coste del día necesita un origen de precios |

Lo que no hay:

- No hay entidades de batería, ni pestaña Baterías, ni batería en el panel; tampoco franjas horarias, carga predictiva, carga completa semanal ni el resto de funciones de batería. El cargador no tiene **Prioridad del excedente**, **La batería puede alimentar al coche** ni **SOC de reserva para la casa**.
- Los precios salen solo de Precios Dinámicos. Time Slot y Precio en tiempo real son formas de cargar una batería y no dan al coche un precio por hora. Sin origen de precios, Horas baratas no reserva nada.
- Poner el número de baterías a 0 en una instalación que las tenía elimina las baterías, sus dispositivos y sus entidades, y apaga las funciones de batería que seguirían actuando: modo manual, carga completa semanal, retraso de carga, el techo de precio de carga y la carga predictiva en modo Time Slot o Precio en tiempo real.

## Antes de empezar

Omnibattery no habla el protocolo propio de cada marca de cargador. Llega al cargador por uno de estos dos caminos, y lo primero es saber cuál te sirve:

| | **OCPP 1.6J (servidor propio)** | **Entidades de otra integración** |
|---|---|---|
| Cuándo sirve | El cargador habla OCPP 1.6J | El cargador tiene una integración de Home Assistant que deja fijar la corriente de carga |
| Qué instalas antes | Nada | Esa integración, con el cargador ya funcionando en ella |
| Qué haces en el alta | Poner en el cargador la dirección que enseña el alta | Elegir el dispositivo del cargador y revisar las entidades que rellena Omnibattery |
| Qué sustituye | Cualquier otro servidor OCPP: un cargador apunta a uno solo | Nada: la integración sigue funcionando |

**Elige OCPP** si el cargador lo ofrece y ningún otro sistema lo usa: Omnibattery habla con él directamente, sin otra integración por medio. **Elige entidades** en los demás casos. Un cargador sin OCPP y sin una integración que fije la corriente no se puede gestionar: añádelo como [dispositivo excluido](excluded-devices.md).

- **Con OCPP**, Omnibattery pasa a ser el servidor del cargador. El alta enseña la dirección que hay que poner en el cargador como servidor OCPP (`ws://<IP de Home Assistant>:9000/`) y reconoce al cargador cuando llama.
- **Con entidades**, la integración debe dar la entidad `number` de corriente de carga y un sensor de potencia en W. Opcional: interruptor de carga, sensor de estado, sensor de corriente y sensor de energía de la sesión. Sin este último, Omnibattery cuenta la sesión a partir de la potencia medida, para parar en un objetivo en kWh; para eso necesita el sensor de estado (ver [Límites](#limites)). Sin interruptor, la entidad de corriente debe aceptar 0 A; si no, el cargador no puede pausar.

Anota también las fases del cargador, su corriente máxima y, si es monofásico y tienes activada la [protección trifásica](three-phase.md), su fase.

### Qué integraciones sirven

| Integración | ¿Sirve? | Por qué |
|---|---|---|
| **V2C**, **Wallbox**, **Peblar**, **Zaptec**, **Alfen** | Sí | Omnibattery rellena sus entidades por las claves de la propia integración, sin adivinar nada |
| La integración OCPP de HACS y cualquier otra con una entidad de corriente y un sensor de potencia | Sí | Omnibattery propone las entidades por su nombre |
| **go-e**, **OpenEVSE** | No | Arrancan y paran la carga con un selector, no con un interruptor, y su entidad de corriente no acepta 0 A |
| **Easee**, **Ohme**, **KEBA**, **myenergi Zappi** | No | No tienen ninguna entidad para fijar la corriente de carga (diciembre de 2026). Usa OCPP si tu cargador lo ofrece |

Cuando sirve, el formulario enseña las entidades ya rellenas: revísalas antes de guardar. Ninguna de las cinco integraciones de la primera fila se ha probado todavía en un cargador real, así que cuéntanos en la discusión de Feature Ideas cómo va la tuya.

- **V2C**: su único interruptor pausa la sesión (encendido = en pausa). Omnibattery lo rellena y lo maneja al revés.
- **Zaptec**: elige el dispositivo del *cargador*, no el de la instalación. La corriente que cambia Omnibattery es *Charger max current*; *Available current* es de la instalación. Si el tuyo pide autorización, autoriza al enchufar como siempre: el coche arranca unos segundos y Omnibattery lo para hasta su hora.

## Cómo activarlo

1. Abre **Ajustes → Dispositivos y servicios → Omnibattery → Configurar → Cargadores VE**.
2. Elige la conexión. Con entidades, elige también el dispositivo del cargador: Omnibattery rellena sus entidades en la pantalla siguiente para que las revises; déjalo vacío para elegirlas a mano. Después escribe un nombre y el resto de campos. Con OCPP, la pantalla siguiente enseña la dirección que hay que poner en el cargador: ponla, pulsa **Mirar otra vez** hasta que aparezca el cargador y después **Continuar**. Su **ID del punto de carga** sale ya rellenado; también puedes escribirlo, exactamente como lo envía el cargador. Si quieres, añade una contraseña (HTTP Basic). Cada campo lleva su ayuda debajo.
3. Pon las fases y la corriente máxima. Si has elegido el dispositivo del cargador, la máxima sale con lo que admite el cargador; si no, empieza en 16 A. Compruébala: no debe superar lo que aguantan el cable y el magnetotérmico, y el **Máximo de importación de red** no los protege. Con la [protección trifásica](three-phase.md) configurada, el formulario pide también la fase de un cargador monofásico. Si activas la protección más tarde, un aviso en **Ajustes → Reparaciones** te la pide y la guarda: hasta entonces el coche no respeta ningún límite de fase.
4. **El cargador está fuera de la pinza de red**: márcalo si el sensor de red con el que regula Omnibattery no ve el consumo del cargador (por ejemplo, un cargador conectado antes de la pinza). Omnibattery suma entonces el coche a la lectura para el límite de importación y los modos solares, y deja de restarlo de los datos de la casa. El diagrama de flujos, la gráfica *Potencias* y la importación y exportación de red del día muestran como red la lectura más el coche.
5. Guarda: el cargador queda añadido, y Omnibattery solo lo observa hasta que actives su control. Una entidad en otra unidad se rechaza, igual que un cargador nuevo cuya entidad de corriente o de potencia no da ningún valor en ese momento. Desde entonces, **Cargadores VE** enseña arriba el estado y la potencia del cargador.
6. Abre la pestaña **Coche** del panel y elige el **modo de carga**. *Horas baratas* necesita además un objetivo.
7. Cuando la corriente que muestra tenga sentido, activa **Control Omnibattery**. Con el modo en *Apagado*, activarlo pausa el coche.
8. Opcional: abre **Cargadores VE → Coches** y añade tus coches, para objetivos en % en vez de kWh (ver [Coches](#coches)).
9. Para el modo Programado, abre **Cargadores VE → Franjas programadas** y añade franjas (días, inicio, fin, modo y límite de corriente opcional). Pueden cruzar medianoche y no pueden solaparse.
10. Opcional: abre **Cargadores VE → Horas de salida** y pon la hora habitual de salida de cada día de la semana (vacío = ninguna). *Horas baratas* planifica para esa hora.

### Ajustes avanzados

**Cargadores VE → Ajustes avanzados** tiene los valores que casi nadie necesita cambiar:

| Ajuste | Por defecto | Qué es |
|---|---|---|
| **Corriente mínima** | 6 A | La más baja a la que puede cargar. Un cargador nuevo la toma de su entidad de corriente, si esta la indica |
| **Corriente segura** | 6 A | La que mantiene el cargador si pierde a Omnibattery (OCPP) o cuando Omnibattery se detiene. Con un límite de importación puesto, es también lo máximo que recibe el coche mientras el sensor de red no da lecturas. Siempre entre la mínima y la máxima |
| **Tensión nominal** | 230 V | Por fase, para convertir entre vatios y amperios |
| **Latencia orden→potencia** | 10 s | Cuánto tarda el coche en seguir una corriente nueva. Los wallbox en la nube son más lentos |
| **Conector OCPP** | 1 | Solo OCPP: cámbialo si el cargador tiene más de una toma |
| **Puerto del servidor OCPP** | 9000 | Solo OCPP: cámbialo también en el cargador |

## Qué verás

Una pestaña **Coche** en el panel de Omnibattery, entre Baterías y Control, y un dispositivo por cargador. Cada opción de la tarjeta se explica sola e indica su valor por defecto: pasa el ratón por su nombre, o tócalo en el móvil. Mientras el coche carga, la tarjeta dice cuánto falta para su objetivo a la potencia actual. El dispositivo tiene:

| Entidad | Para qué |
|---|---|
| **Modo de carga** | Apagado, Rápido, Solar, Solar + mínimo, Horas baratas, Programado. Para parar el coche, elige **Apagado**: si lo paras en la app del cargador mientras el modo quiere cargar, Omnibattery puede volver a arrancarlo a los 10 minutos, más o menos |
| **Coche en el cargador** | El coche detectado; cambia solo. Elige otro si la detección falla: la elección dura hasta que se desenchufa. Solo se muestra con un coche enchufado |
| **Prioridad del excedente** | Coche primero, Batería primero, Batería hasta X % |
| **Control Omnibattery** | Apagado = solo monitor; encendido = Omnibattery envía órdenes |
| **Límite de corriente** | Un tope que puedes mover mientras el coche carga; una bajada se aplica al momento. En el máximo del cargador no limita nada |
| **Energía a añadir** / **SOC objetivo: _coche_** (uno por coche) | La carga se detiene al alcanzarlo, en todos los modos, salvo que [mantengas el cargador encendido](#cargador-encendido-tras-el-objetivo); cuenta desde que enchufas hasta que desenchufas. **0 kWh = sin objetivo**: el coche carga hasta llenarse. Horas baratas y Garantizar salida reservan las horas necesarias y nunca una por encima del **techo de precio de carga** de la batería, si lo has fijado a mano. Sin objetivo no reservan nada: Horas baratas no carga y el estado del control indica «Falta el objetivo de carga» |
| **Próxima salida** | Sustituye una vez a la salida semanal. Sin ninguna salida, Horas baratas planifica hasta las próximas 08:00 |
| **Garantizar salida** | En modos solares, reserva las horas baratas que falten para llegar al objetivo |
| **Mantener el cargador encendido tras el objetivo** | Desactivado por defecto. Activado: el coche puede climatizarse o terminar de cargar una vez alcanzado el objetivo (ver [Cargador encendido tras el objetivo](#cargador-encendido-tras-el-objetivo)) |
| **La batería puede alimentar al coche** + **SOC de reserva para la casa** | Deja que la batería cargue el coche por encima de la reserva |
| **Estado del control** | Por qué la corriente es la que es (esperando excedente, límite de importación, hora planificada…); sus atributos llevan el plan |

## Coches

**Cargadores VE → Coches** guarda hasta 3 coches que usan el cargador. Las pantallas van una detrás de otra: primero cada coche guardado, para cambiarlo o marcar **Eliminar este coche**, y después **Añadir otro coche** para uno nuevo. Desmárcalo para guardar.

Cada coche tiene un **nombre**, su **sensor de SOC**, la **capacidad de su batería** y un **sensor de 'conectado'**: el sensor del propio coche que indica que está enchufado, de la integración del coche. Con un cargador trifásico, también puedes configurar las **Fases** del coche (1 o 3); esta opción no se muestra con un cargador monofásico. Cada coche tiene su propio deslizador de **SOC objetivo** en la tarjeta del coche (80 % hasta que lo muevas). Los cálculos de potencia usan el menor número de fases entre el cargador y el coche.

Omnibattery solo usa el SOC y el objetivo de un coche mientras el cargador tiene un coche enchufado **y** el sensor de ese coche dice que está conectado:

- **Lo dice exactamente un coche**: ese es el coche que está en el cargador. La tarjeta muestra su nombre y su SOC.
- **No lo dice ninguno** (el coche de una visita, o la nube del coche va con retraso) **o lo dice más de uno** (otro está enchufado en otro sitio): la tarjeta muestra **Coche no identificado**. No se usa el SOC de ningún coche, porque el equivocado podría cortar la carga antes de tiempo. El cargador sigue cargando según su modo, con **Energía a añadir** como único objetivo; con 0 kWh, Horas baratas no reserva nada.

El plan de carga se rehace cuando se identifica el coche o cambia, y cuando su SOC se aleja al menos 3 puntos porcentuales del valor con el que se hizo el plan y se mantiene así 30 segundos. Esto también detecta un sensor de SOC que empieza a estar disponible después de conectar el coche o de reiniciar Home Assistant. Los cambios breves o menores del SOC no rehacen el plan. Con un solo coche cuya integración no tenga ese sensor, elige el sensor **Coche enchufado** del propio cargador. Un coche configurado antes de existir esta pantalla sigue funcionando igual y aparece como coche 1: ponle nombre y sensor de 'conectado' la primera vez que abras la pantalla.

## Cargador encendido tras el objetivo

Activa **Mantener el cargador encendido tras el objetivo** si el coche se climatiza antes de salir, o si aún admite algo de potencia cuando ya marca el 100 %. Al alcanzar el objetivo, el cargador sigue encendido en todos los modos, *Horas baratas* incluido, con la corriente más alta que permitan los límites. El **Estado del control** indica entonces «Objetivo alcanzado, cargador encendido».

| Objetivo | Cuánto tiempo sigue encendido |
|---|---|
| **SOC objetivo** del 100 % | Hasta que desenchufas el coche: es el propio coche quien decide cuándo está lleno |
| Un **SOC objetivo** menor, o **Energía a añadir** | Solo durante los 60 minutos antes de la próxima salida (**Próxima salida** u **Horas de salida**). Sin ninguna salida, la carga se detiene en el objetivo, como siempre |

!!! warning "Con un objetivo por debajo del 100 %, pon el mismo límite en el coche"
    Durante esa hora el coche puede seguir cargando por encima del objetivo, cueste lo que cueste la red en ese momento. Pon el límite de carga del propio coche en el mismo valor, o lo hará.

- El objetivo cuenta como alcanzado hasta que desenchufas el coche o cambias el objetivo, aunque la climatización baje su SOC. Al reiniciar Home Assistant se vuelve a comprobar: un coche al 99 % carga primero ese 1 % según su modo.
- El máximo de importación de red, los límites de fase y el **Límite de corriente** siguen valiendo, y la batería no alimenta al coche salvo que esté activado **La batería puede alimentar al coche**. El modo *Apagado*, una franja en *Apagado* y el **Control Omnibattery** apagado siguen mandando.
- Con la conexión por entidades y sin sensor de estado, Omnibattery no sabe cuándo se va el coche: el objetivo cuenta como alcanzado solo mientras lo diga el SOC o la energía de la sesión.

## Cómo se comporta

- **Solar** carga solo con excedente real: una batería descargando nunca cuenta como sol. Arranca tras un minuto de excedente por encima de la corriente mínima y para tras dos minutos por debajo. **Solar + mínimo** carga siempre al menos al mínimo.
- **Coche primero** da el excedente al coche y la batería toma lo que sobra; **Batería primero** carga antes la batería; **Batería hasta X %** cambia en X % (histéresis del 2 %). El día de la carga completa semanal fuerza Batería primero; una salida en riesgo fuerza Coche primero.
- **Horas baratas** junta la carga en los menos tramos posibles: una diferencia de precio de décimas de céntimo no compensa otro arranque.
- El coche es lo primero que se recorta al llegar al **Máximo de importación de red** y a los límites de fase.
- La energía del coche no entra en el consumo aprendido de la casa, y sus horas reservadas dejan menos margen de importación a la carga de red de la batería.

## Límites

- Sin sensor de energía de la sesión, la cuenta propia de Omnibattery empieza cuando ha visto el cargador sin coche: la primera vez, un coche que ya estaba enchufado no se cuenta hasta que lo vuelvas a enchufar. Vuelve a 0 cuando el coche lleva un minuto desenchufado y se conserva al reiniciar Home Assistant, así que un coche cambiado por otro con Home Assistant apagado hereda la cuenta. Sin potencia medida no hay cuenta, y la carga no para al llegar a **Energía a añadir**.
- Un solo cargador. Sin cambio 1↔3 fases: un coche trifásico necesita unos 4,1 kW de excedente para arrancar en modo Solar.
- Con la conexión por entidades, lo que hace el cargador cuando falta Omnibattery depende de su integración.
- Sigue en beta. Se ha desarrollado con un V2C Trydan por OCPP; hay usuarios que lo usan también con cargadores SmartEVSE, Zaptec y Alfen a través de sus integraciones. Cuenta tu modelo de cargador y los resultados en la discusión de Feature Ideas.
