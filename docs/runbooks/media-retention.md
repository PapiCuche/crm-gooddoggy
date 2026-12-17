# Retención de medios: cambiar el plazo, simular y comprobar la purga

Cómo funciona la purga de los archivos de los mensajes por antigüedad, cómo se cambia el plazo, cómo se simula y cómo se comprueba. Work item [#1272](https://github.com/PapiCuche/crm-gooddoggy/issues/1272) (MEDIA-10). Diseño: [ADR-054 §8](../adr/ADR-054-media-social-voice-retention.md) (D-MEDIA-06, condición C2). **Este documento no enciende nada.**

- **Repositorio público.** Solo marcadores: `<SLUG>`, `<id>`, `<CRM_ENV_DIR>`. Ningún dominio, clave, nombre ni dato de clientes en el repositorio, un issue, un PR o un chat.

## 0. Lo que no cambia

- **Apagada por omisión.** `MEDIA_PURGE_MODE=off`: la tarea diaria (`conversations.purge_media`, 04:27 UTC) termina sin consultar la base. Ningún Compose de `infra/prod` la enciende.
- **C2 de ADR-054:** la purga **no se enciende sobre datos reales** (`on`) hasta que el propietario verifique su cobertura legal (obligaciones de conservación). Encender `dry_run` en producción también es decisión del propietario (C6) y un cambio de entorno de clase C (ADR-048).
- **Nunca borra mensajes.** Borra el blob del almacén y marca la fila de `files`; el mensaje y su texto siguen. El chat dice «Archivo eliminado por antigüedad», sin botón para descargar.
- **Solo `message-media` (lo que manda el cliente) y `message-media-out` (lo que manda el equipo).** Las cotizaciones, las importaciones y lo demás no caducan con esta purga. La ingesta (`webhook_ingress`) sigue con su purga de 90 días.

## 1. El plazo

- `MEDIA_RETENTION_DAYS`, un valor del despliegue para todas las organizaciones (ADR-054 §8; un plazo por organización queda para después, D-CH-4). Por omisión, **365** (D-MEDIA-06: «365 DÍAS»).
- **Mínimo 365.** Con menos (o más de 36500), el proceso no arranca (`ImproperlyConfigured`); la tarea y sus funciones lo vuelven a comprobar antes de consultar nada. La base también lo exige: `files_purge_guard` no deja reclamar un archivo creado hace 365 días o menos, y `crm_app` no puede cambiar `created_at` (el migrador sí).
- **Cambiarlo** (solo a más días): poner `MEDIA_RETENTION_DAYS` en `<CRM_ENV_DIR>/runtime.env` y volver a desplegar `beat` y los workers. Un plazo menor de 365 exige una decisión nueva del propietario y una migración que cambie la guarda.

## 2. Qué se purga

Un archivo de esos dos propósitos, sin purgar, creado hace más del plazo, sin ningún mensaje que lo use creado dentro del plazo y sin un envío `QUEUED` o `SENDING` que lo use. Una organización a la vez, en su `tenant_scope` (RLS), en tandas de 200, hasta 10 tandas por organización y 10 minutos por pasada; lo que falte, al día siguiente.

1. **Reclamo** (`purge_started_at`, `FOR UPDATE SKIP LOCKED`): desde ese momento el archivo ya no se sirve (la URL firmada responde el 404 único) y el chat lo da por eliminado.
2. **Borrado del blob** (`storage.delete`, idempotente). Si falla, el archivo queda reclamado (sin servirse) y se reintenta pasados 15 minutos, en la siguiente pasada. El registro `media.purge_delete_failed` lleva el id del archivo y la clase del error.
3. **Marca** (`purged_at`) y **una fila de auditoría por tanda**: `media.purged`, actor `SYSTEM`, con el número de archivos, cuántos de cada propósito y sus ids. Nunca la clave, el nombre ni la URL.

Una caída a mitad de tanda nunca deja una fila sin marca sobre un blob ya borrado: el reclamo llega a la base antes que el borrado. Dos pasadas a la vez no reclaman el mismo archivo.

## 3. Simular (`dry_run`)

Con `MEDIA_PURGE_MODE=dry_run` la tarea cuenta, por organización, lo vencido de cada propósito en una transacción de solo lectura y lo registra (`media.purge_simulated` con el id de la organización y los conteos). No borra, no marca y no audita. El resumen de cada pasada es `media.purge_done` (modo y conteos): es la métrica de la purga.

Para probarlo en el stack local ([local-stack.md](local-stack.md)), con datos ficticios:

1. `MEDIA_PURGE_MODE=dry_run` en `infra/env/.env` y volver a levantar el stack (`docker compose -f infra/docker/compose.yaml --env-file infra/env/.env up -d`).
2. Envejecer un archivo de prueba como migrador: `UPDATE files SET created_at = now() - interval '400 days' WHERE id = '<id>';` y lo mismo con `messages.created_at` de su mensaje.
3. Lanzar la tarea sin esperar a las 04:27: `docker compose -f infra/docker/compose.yaml --env-file infra/env/.env exec backend python manage.py shell -c "from apps.conversations.tasks import purge_media; print(purge_media())"`.
4. Esperado: `due` cuenta ese archivo; el chat sigue ofreciéndolo.

## 4. Purgar en local (`on`) y comprobar

Solo en local o en un entorno de prueba con datos ficticios. Con `MEDIA_PURGE_MODE=on`, los pasos 2 y 3 de arriba. Esperado:

- `purged` cuenta ese archivo y el blob ya no está en el almacén (`HEAD` responde 404).
- `SELECT purge_started_at, purged_at FROM files WHERE id = '<id>'` tiene las dos fechas.
- `SELECT metadata FROM audit_logs WHERE action = 'media.purged' ORDER BY occurred_at DESC LIMIT 1` dice cuántos y qué ids.
- En `/o/<SLUG>/inbox` la burbuja dice «Archivo eliminado por antigüedad», sin «Descargar» ni «Abrir».

## 5. Pausar

`MEDIA_PURGE_MODE=off` y volver a desplegar `beat` y los workers. Una tanda en curso termina; lo reclamado y aún sin borrar se retoma cuando vuelva a encenderse (sigue sin servirse mientras tanto).

## 5b. Volver atrás la imagen

**Antes de volver a una imagen anterior a MEDIA-10 cuando ya hubo purgas, `MEDIA_PURGE_MODE=off`.** La imagen anterior no conoce la marca de purga: sus reglas de lectura (`SERVABLE`) firmarían URLs de archivos cuyo blob ya no existe (el navegador recibe un error del almacén en lugar del 404 único, y la burbuja no dice «eliminado por antigüedad»). Las columnas y la guarda quedan en la base y la imagen anterior escribe igual; al volver a esta versión, todo vuelve a leerse bien.

## 6. Copias de seguridad y versionado

- **El borrado no es inmediato en las copias.** El backup nocturno (F1-16, [backup-restore.md](backup-restore.md)) copia cada objeto a `media/` del destino y el servidor no puede borrar allí: la copia de un archivo purgado **sigue en el backup** hasta que el propietario la borre con su credencial de administración (§9 de ese runbook). Con versionado, una versión anterior vive además 30 días (`media-versions`); con Object Lock, hasta que venza el bloqueo.
- Si el almacén de la aplicación tiene versionado, `storage.delete` deja un marcador de borrado y la versión anterior vive hasta que la caduque su propia regla.
- **Restaurar un volcado anterior a una purga** devuelve filas sin marca. Si también se restauran los objetos, vuelven a servirse; la siguiente pasada los purga otra vez (con su auditoría).
- No se usan reglas de ciclo de vida del bucket como mecanismo de la purga: borrarían el blob sin marcar la fila ni auditar.

## 7. Lo que queda fuera

- Los medios de un contacto eliminado tras 30 días de gracia (D-MEDIA-06): [#1421](https://github.com/PapiCuche/crm-gooddoggy/issues/1421).
- El borrado por solicitud de un contacto (derecho de supresión): otro work item, con el flujo de contactos.
- La transcripción (MEDIA-11): no existe todavía; se borrará con su audio.
