# PLANTILLA · Registro de revisiones, formación, simulacros e incidentes

> **Plantilla genérica en borrador. No es asesoría legal.** Es el formato de los registros que piden las políticas de esta carpeta. **El registro real se lleva fuera de este repositorio**, en `<lugar: hoja de cálculo o documento del propietario>`, porque el repositorio es **público**: aquí nunca se escriben fechas reales, nombres, correos, cuentas, servidores, proveedores ni detalles de un incidente. Las filas de abajo son solo ejemplos de formato con marcadores `<…>`. Índice y estados: [README](README.md).

Reglas comunes:

- Cada fila se escribe el mismo día en que ocurre lo que registra y no se borra; una corrección es una fila nueva que cita la anterior.
- Las personas se identifican por su cargo o por un identificador interno, no por datos de contacto.
- Ninguna fila lleva datos personales de clientes ni secretos.
- `<cargo>` revisa que el registro esté al día en cada revisión anual de las políticas.

## 1. Revisión de privilegios

Al menos una vez al año ([control de acceso §5](politica-control-acceso.md#5-revisión-anual-de-privilegios)).

| Fecha          | Sistema                                             | Revisó    | Cuentas revisadas | Accesos quitados o cambiados | Segundo factor comprobado | Próxima revisión |
| -------------- | --------------------------------------------------- | --------- | ----------------- | ---------------------------- | ------------------------- | ---------------- |
| `<AAAA-MM-DD>` | `<CRM / servidor / base / repositorio / proveedor>` | `<cargo>` | `<n.º>`           | `<resumen sin nombres>`      | `<sí / no, con acción>`   | `<AAAA-MM-DD>`   |

## 2. Formación

Al incorporarse y una vez al año ([política de equipos §4](politica-equipos.md#4-formación)).

| Fecha          | Persona (id interno) | Tipo                    | Temas     | Duración    | Impartida por | Evidencia              |
| -------------- | -------------------- | ----------------------- | --------- | ----------- | ------------- | ---------------------- |
| `<AAAA-MM-DD>` | `<id>`               | `<incorporación/anual>` | `<temas>` | `<minutos>` | `<cargo>`     | `<firma o constancia>` |

## 3. Simulacros

El de incidentes, al menos una vez al año ([respuesta a incidentes §3](politica-respuesta-incidentes.md#3-simulacro-anual)); el de restauración en un servidor real, según [backup-restore.md §7](../runbooks/backup-restore.md#7-el-simulacro), que además guarda en su propio registro el resultado técnico, sin datos.

| Fecha          | Tipo                         | Escenario     | Participantes (cargos) | Resultado                   | Tiempo frente al objetivo    | Acciones (responsable y fecha) |
| -------------- | ---------------------------- | ------------- | ---------------------- | --------------------------- | ---------------------------- | ------------------------------ |
| `<AAAA-MM-DD>` | `<incidente / restauración>` | `<escenario>` | `<cargos>`             | `<qué funcionó, qué falló>` | `<p. ej., 2 h frente a 4 h>` | `<acciones>`                   |

## 4. Revisiones de las políticas

Al menos una vez al año y tras un incidente grave ([seguridad de la información §7](politica-seguridad-informacion.md#7-revisión)).

| Fecha          | Política     | Versión | Cambios     | Aprobó y firmó (cargo) | Próxima revisión |
| -------------- | ------------ | ------- | ----------- | ---------------------- | ---------------- |
| `<AAAA-MM-DD>` | `<política>` | `<n>`   | `<resumen>` | `<cargo>`              | `<AAAA-MM-DD>`   |

## 5. Incidentes

Un índice de los informes, que se guardan aparte ([respuesta a incidentes §2.6](politica-respuesta-incidentes.md#26-cerrar-e-informar)).

| Id     | Detectado      | Cerrado        | Gravedad                | Resumen sin datos personales | Avisos enviados (a quién y cuándo) | Informe en |
| ------ | -------------- | -------------- | ----------------------- | ---------------------------- | ---------------------------------- | ---------- |
| `<id>` | `<AAAA-MM-DD>` | `<AAAA-MM-DD>` | `<alta / media / baja>` | `<resumen>`                  | `<avisos>`                         | `<lugar>`  |

## 6. Escaneos de vulnerabilidades

Para conservar los informes que pide la DSPR ([seguridad de la información §4](politica-seguridad-informacion.md#4-controles)). El escaneo de la aplicación desplegada es **Pendiente** (F7b-TT-D2, [#1277](https://github.com/PapiCuche/crm-gooddoggy/issues/1277)).

| Fecha          | Herramienta     | Alcance     | Hallazgos por gravedad | Corregidos y fecha | Informe en |
| -------------- | --------------- | ----------- | ---------------------- | ------------------ | ---------- |
| `<AAAA-MM-DD>` | `<herramienta>` | `<alcance>` | `<alta/media/baja>`    | `<resumen>`        | `<lugar>`  |

## English summary (for the DSPR)

`<company>` keeps, outside its public code repository, dated records of: the **annual user privilege reviews** (system, reviewer, accounts reviewed, access removed, MFA checked); **security awareness training** on joining and yearly; **incident and restore drills** (at least one incident drill a year, with scenario, result, time against the 4 h RTO and follow-up actions); policy reviews and sign-offs; an index of incident reports; and vulnerability scan reports with their remediation. Rows are append-only and never contain customer personal data or secrets.
