# Zonneplan Nexus (Solis S6-EH3P10K-H-ZP)

Omnibattery controla el Zonneplan Nexus directamente a través de la conexión Modbus TCP local del inversor Solis. Omnibattery debe ser el **único controlador de la batería**. El dongle de control original de Zonneplan debe estar **retirado físicamente del inversor antes de activar esta integración**. No uses el control Powerplay de Zonneplan ni ningún otro controlador a la vez que Omnibattery.

## Antes de empezar

- Comprueba que tu inversor es el **Solis S6-EH3P10K-H-ZP** que usa el Zonneplan Nexus.
- Activa la conexión Modbus TCP local del inversor y comprueba que Home Assistant llega a su dirección IP en el puerto TCP `502`.
- Anota el ID de esclavo Modbus configurado en el inversor (normalmente `1`).
- Asigna al inversor una dirección IP local fija.
- Retira físicamente el dongle de Zonneplan del inversor. No basta con desactivar una opción en la app ni con parar Powerplay.
- Asegúrate de que ningún otro cliente Modbus escribe los registros de control; Omnibattery debe ser el único que escribe.
- Haz una copia de seguridad de Home Assistant antes de cederle el control de la batería.

Si quieres conservar el dongle de Zonneplan y seguir usando Powerplay, **no** uses este controlador nativo. Elige **Other battery via Home Assistant entities**.

## Cómo añadirla

1. Abre **Ajustes → Dispositivos y servicios → Añadir integración** y selecciona **Omnibattery**.
2. Elige **Zonneplan Nexus (Solis)** como marca de batería.
3. Introduce un **Nombre**, la **dirección IP** del inversor, el **Puerto Modbus TCP** y el **ID de esclavo Modbus**.
4. Completa los límites comunes de SOC máximo y mínimo y de potencia.

Para comprobar la conexión, el controlador lee el registro de entrada `33139` (SOC de la batería). No necesita credenciales de la nube de Zonneplan.

## Quién controla la batería

Omnibattery envía objetivos de potencia con signo directamente por Modbus TCP local, con los registros de forzado RC del Solis. Un objetivo positivo es carga y uno negativo, descarga. Los comandos distintos de cero escriben el modo forzado, la potencia de carga o descarga y un tiempo de espera RC de un minuto. Algunos firmwares no tienen el registro de tiempo de espera RC: el controlador lo avisa una vez en el registro y funciona sin él, así que un comando forzado no caduca solo si Omnibattery deja de enviar comandos. El controlador renueva el comando activo periódicamente, así que un objetivo que no cambia no caduca mientras Omnibattery está en marcha. Solo Omnibattery envía comandos; el dongle de Zonneplan no forma parte de este control.

**Reposo a 0 W:** un objetivo de cero vatios escribe el modo forzado `0` (ninguno) y deja sin cambiar los registros de potencia de carga y descarga. En unidades Nexus sin el dongle, la batería se queda entonces en 0 W: en las pruebas mantuvo su SOC durante horas mientras la casa importaba de la red. El dongle de Zonneplan debe seguir retirado físicamente.

## Qué verás

El controlador muestra el SOC y la potencia de la batería, la tensión y corriente de la batería, la tensión y corriente del BMS y sus límites de corriente de carga y descarga, el SoH, la potencia activa de red y del inversor, y la métrica `internal_temperature` de la integración.

Los límites de corriente del BMS se usan como techos de carga y descarga en vivo. El signo de la potencia de la batería sale del registro de sentido de corriente del inversor, que se usa internamente y no aparece como entidad.

Zonneplan desconecta las entradas fotovoltaicas del inversor, así que nada más alimenta la batería: la potencia que carga o descarga es la que pasa por el puerto de CA del inversor.

Algunos registros de carga contiguos no se muestran a propósito hasta confirmar su tamaño y su signo.

## Bonificación de exportación de Zonneplan

Zonneplan [no paga la bonificación solar (Zonnebonus)](https://www.zonneplan.nl/energie/zonnebonus) por la exportación desde su propia batería doméstica, porque esa batería ya obtiene ingresos de la red. Su página no aclara si esto sigue siendo así una vez retirado el dongle; pregúntaselo a Zonneplan si te afecta.

Omnibattery no hace esta excepción. Con la opción de la bonificación de exportación de Zonneplan activada, la exportación diurna del Nexus se valora con la bonificación, igual que la solar, así que el plan puede vender desde la batería a un precio que no recibes. Si prefieres un plan prudente, deja la opción desactivada; la exportación solar se valorará entonces también sin bonificación.

## Si no funciona

| Síntoma | Qué comprobar |
|---|---|
| Falla la prueba de conexión | Dirección IP, puerto TCP 502, ID de esclavo, que Modbus TCP esté activado y que la red llegue al inversor |
| La potencia de la batería tiene el signo cambiado | Que el registro de sentido signifique 0 = carga / 1 = descarga en tu firmware |
| El comando se acepta pero la potencia no cambia | Que Omnibattery sea el único cliente Modbus que escribe, el modo de funcionamiento del inversor, los límites de corriente del BMS y el tiempo de espera RC |
| La batería carga o descarga sola con un objetivo de cero | Que el dongle de Zonneplan esté retirado, que ningún otro cliente Modbus escriba los registros de forzado y el modo de funcionamiento del inversor |

## Validación en hardware

El controlador sigue el mapa de registros y el orden de escritura de la integración Solis Modbus existente. La carga, la descarga y el reposo a cero se han comprobado en unidades Nexus sin el dongle. La primera vez, compara la potencia pedida con la potencia y el SOC medidos de la batería. El dongle de Zonneplan debe estar retirado físicamente; desactivar Powerplay no sirve como alternativa.
