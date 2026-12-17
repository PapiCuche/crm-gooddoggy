# Fase 12 — Correo empresarial de Google (Gmail API)

- **Estado:** [ADR-052](../adr/ADR-052-gmail-business-mailbox.md) publicada como `Proposed` (F12-00, [#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298)). La acepta, o la enmienda, el propietario en F12-ACC ([#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299)). Hasta entonces solo avanzan F12-01 y F12-02, que no tocan Google ni datos reales; el resto de la serie está en `status:blocked`.
- **Objetivo (release propia, `release:correo`, D-F12-13):** una sección «Correo» con un buzón compartido real del negocio (Recibidos, Sin responder, Asignados a mí, Enviados, Borradores y Configuración de correo), conectado por OAuth como app interna de Google Workspace, con solo `gmail.readonly` y `gmail.send`.
- **Numeración:** el roadmap de la fase 0 llamaba «Fase 12» a Instagram y Messenger, que se hicieron en F7b ([phase-7.md](phase-7.md)). La Fase 12 pasa a ser la del correo; la nota está en el [backlog](../fase-0/05-backlog-y-roadmap.md). Si el propietario prefiere otro número (D-F12-13), se renombra aquí.

Los issues llevan la etiqueta `phase:f12` y `release:correo`. **El issue es la fuente de verdad** de cada work item.

## Principios

- **Un módulo propio.** `apps.mail` y una sección «Correo»; el Inbox (`apps.conversations`) y ADR-010 no cambian.
- **Un solo buzón de Workspace por organización, por OAuth.** Nunca contraseñas de Google, IMAP/SMTP ni domain-wide delegation; nunca los buzones de los empleados.
- **Alcances mínimos.** `gmail.readonly` al conectar y `gmail.send` después, con autorización incremental; nada que borre o altere el buzón.
- **El programa no crea recursos de Google.** Proyecto, pantalla de consentimiento Internal, cliente OAuth y Controles de API los hace el propietario (F12-ACC). Ningún ID de cliente, secreto, dirección real ni nombre de proyecto entra al repositorio, que es público.
- **Contenido hostil.** Todo mensaje pasa por el analizador de F12-02; HTML saneado y aislado, imágenes remotas bloqueadas, adjuntos clasificados y analizados antes de servirse.
- **Solo envía una persona.** Sin envíos programados, masivos ni automáticos.
- **Sin IA sobre el correo.** Ningún modelo lee ni envía correo en esta serie.
- **Apagado por omisión.** `MAIL_GMAIL_ENABLED` en falso; encenderlo en producción es clase C de ADR-048, con GO por SHA.
- **CI nunca llama a Google.** Simulador local (F12-01) o dobles.

## Work items

| ID | Issue | Rama | Depende de |
|---|---|---|---|
| F12-00 | [#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298) Publicar ADR-052 (Proposed) y esta fase | `docs/f12-gmail-business-mailbox-adr` | — |
| F12-ACC | [#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299) Decisión del propietario y preparación de Google Cloud/Workspace | `docs/f12-gmail-adr-acceptance` | #1298 |
| F12-01 | [#1300](https://github.com/PapiCuche/crm-gooddoggy/issues/1300) Simulador local de Gmail y del OAuth de Google | `feature/f12-gmail-simulator` | — |
| F12-01b | [#1415](https://github.com/PapiCuche/crm-gooddoggy/issues/1415) Simulador de Gmail, parte 2: buzón, mensajes, historial, adjuntos y envío | `feature/f12-gmail-simulator-mailbox` | #1300 |
| F12-01c | [#1420](https://github.com/PapiCuche/crm-gooddoggy/issues/1420) Excepción de `core.http` para los hosts de Google hacia el simulador (enmienda de ADR-041) | `feature/f12-gmail-simulator-egress` | #1299, #1300 |
| F12-02 | [#1301](https://github.com/PapiCuche/crm-gooddoggy/issues/1301) Analizador MIME puro con corpus hostil | `feature/f12-mail-mime-parser` | — |
| F12-03a | [#1302](https://github.com/PapiCuche/crm-gooddoggy/issues/1302) Base de `apps.mail` y conectar/desconectar por OAuth (API) | `feature/f12-mail-oauth-connect` | #1299, #1300 |
| F12-03b | [#1303](https://github.com/PapiCuche/crm-gooddoggy/issues/1303) Importación inicial acotada de Recibidos y su API de lista | `feature/f12-mail-initial-import` | #1302, #1301 |
| F12-03c | [#1304](https://github.com/PapiCuche/crm-gooddoggy/issues/1304) Sección «Correo» con «Recibidos» y «Configuración de correo» (primer corte) | `feature/f12-mail-inbox-screens` | #1303 |
| F12-04 | [#1305](https://github.com/PapiCuche/crm-gooddoggy/issues/1305) Sincronización incremental, «Enviados», estados de error y reconexión | `feature/f12-mail-incremental-sync` | #1303 |
| F12-05 | [#1306](https://github.com/PapiCuche/crm-gooddoggy/issues/1306) Hilo, HTML saneado, imágenes remotas bloqueadas, leído y búsqueda | `feature/f12-mail-thread-view` | #1305, #1301 |
| F12-06 | [#1307](https://github.com/PapiCuche/crm-gooddoggy/issues/1307) Adjuntos entrantes: clasificador, antivirus y descarga segura | `feature/f12-mail-inbound-attachments` | #1306 |
| F12-07 | [#1308](https://github.com/PapiCuche/crm-gooddoggy/issues/1308) Responder y responder a todos (`gmail.send` incremental) | `feature/f12-mail-reply` | #1306 |
| F12-08 | [#1309](https://github.com/PapiCuche/crm-gooddoggy/issues/1309) Redactar y «Borradores» | `feature/f12-mail-compose-drafts` | #1308 |
| F12-09 | [#1310](https://github.com/PapiCuche/crm-gooddoggy/issues/1310) Adjuntos salientes | `feature/f12-mail-outbound-attachments` | #1308, #1307 |
| F12-10 | [#1311](https://github.com/PapiCuche/crm-gooddoggy/issues/1311) Asignación, «Asignados a mí» y visibilidad por alcance | `feature/f12-mail-assignment` | #1304 |
| F12-11 | [#1312](https://github.com/PapiCuche/crm-gooddoggy/issues/1312) Notas internas | `feature/f12-mail-internal-notes` | #1306 |
| F12-12 | [#1313](https://github.com/PapiCuche/crm-gooddoggy/issues/1313) Vínculos a contactos y oportunidades | `feature/f12-mail-crm-links` | #1306 |
| F12-13 | [#1314](https://github.com/PapiCuche/crm-gooddoggy/issues/1314) Filtro y contador «Sin responder» | `feature/f12-mail-unanswered` | #1305, #1311 |
| F12-14 | [#1315](https://github.com/PapiCuche/crm-gooddoggy/issues/1315) Push con `users.watch` y Pub/Sub (opcional, D-F12-05) | `feature/f12-mail-pubsub-push` | #1305 y F12-ACC con D-F12-05 = B |
| F12-15 | [#1316](https://github.com/PapiCuche/crm-gooddoggy/issues/1316) Retención al desconectar, runbook, aviso de privacidad y E2E (cierra la serie) | `feature/f12-mail-retention-runbook` | #1304 a #1314 |

## Hecho

- **Hecho en F12-01 ([#1300](https://github.com/PapiCuche/crm-gooddoggy/issues/1300)):** primera parte del simulador local de Google en `backend/tests/gmail_sim/` (patrón de ADR-041, solo biblioteca estándar):
  - consentimiento falso con concesión total, parcial (incremental con `include_granted_scopes`) y denegación; `redirect_uri` solo a `localhost` o `127.0.0.1`;
  - `/token` (`authorization_code`, `refresh_token`, `invalid_grant` forzable), `/revoke` y `users/me/profile`;
  - 429 y 5xx por ruta;
  - solo guarda el SHA-256 de los tokens y no registra peticiones.

  `GMAIL_SIMULATOR_URL` entra en `LOCAL_ONLY` (production, migrate y test no arrancan con ella). Perfil `gmail-sim` del compose de desarrollo y [local-stack.md](../runbooks/local-stack.md) §9. La excepción de `core.http` **sigue siendo solo de Graph**: llevar Google al simulador es F12-01c ([#1420](https://github.com/PapiCuche/crm-gooddoggy/issues/1420)), que necesita que el propietario amplíe ADR-041 (#1299). **Pasa a F12-01b ([#1415](https://github.com/PapiCuche/crm-gooddoggy/issues/1415))**, por el tope de 800 líneas: el buzón de fixtures sintéticas, `messages`, `history`, `attachments`, `messages.send` y el script del correo entrante. Sin `apps.mail` ni llamadas reales a Google: ADR-052 sigue `Proposed`.
- **Hecho en F12-02 ([#1301](https://github.com/PapiCuche/crm-gooddoggy/issues/1301), PR [#1338](https://github.com/PapiCuche/crm-gooddoggy/pull/1338)):** `backend/apps/mail/mime.py`, un analizador MIME puro (solo la biblioteca estándar; sin base de datos, red, Django ni logs). `parse(raw)` nunca lanza: devuelve asunto, fecha, `Message-ID`, `In-Reply-To`, `References`, remitente y destinatarios normalizados, texto (tope 128 KiB) y HTML **sin sanear** (tope 512 KiB), metadatos de adjuntos y las marcas `auto_generated`, `truncated` y `malformed`. Topes antes del parser contra bombas de partes, anidación, líneas y cabeceras. `auth` resume SPF, DKIM y DMARC solo de la cabecera `Authentication-Results` más alta de `mx.google.com`. `safe_filename` limpia nombres de adjuntos (rutas, controles, reordenadores, nombres reservados de Windows). Pruebas con un corpus hostil en `backend/tests/test_mail_mime.py`. **No** dice si un adjunto es seguro: el clasificador se movió a F12-06 (#1307).
- **Hecho en F12-00 ([#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298)):** ADR-052 publicada como `Proposed`, su fila en el índice de los ADR, esta fase y la nota de numeración en el backlog.

## Decisiones abiertas

Las responde el propietario en F12-ACC ([#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299)). Opciones y recomendación de cada una en [ADR-052](../adr/ADR-052-gmail-business-mailbox.md#decisiones-requeridas-del-propietario).

| # | Decisión | Recomendación |
|---|---|---|
| D-F12-01 | Arquitectura: módulo `apps.mail` o dentro del Inbox | Módulo propio |
| D-F12-02 | Qué buzón | Un usuario de Workspace existente; `@gmail.com` fuera de alcance |
| D-F12-03 | Proyecto de Google Cloud, consentimiento Internal y cliente web | Los crea el propietario con el runbook |
| D-F12-04 | Controles de API en la consola de Workspace | Confiar solo en este ID de cliente |
| D-F12-05 | Tiempo real: sondeo cada 60 s o Pub/Sub | Sondeo |
| D-F12-06 | Visibilidad del vendedor | Solo los hilos asignados a él |
| D-F12-07 | Adjuntos salientes permitidos | pdf, imágenes, docx, xlsx, pptx, csv y txt; ≤ 25 MB |
| D-F12-08 | Ventana de importación inicial | 90 días de Recibidos y Enviados |
| D-F12-09 | Al desconectar | Solo lectura 30 días y purga auditada |
| D-F12-10 | Momento de los alcances | Incremental |
| D-F12-11 | IA sobre el correo | Ninguna en esta serie |
| D-F12-12 | Aviso de privacidad | Aprobar el texto en F12-15 |
| D-F12-13 | Release y numeración | Release propia (`release:correo`) después de R1 |

## Observaciones

- **Supuesto de partida:** el negocio tiene Google Workspace y el propietario puede crear un proyecto dentro de su organización con consentimiento **Internal**. Si no, D-F12-02 cambia y F12-ACC enmienda ADR-052 antes de cualquier slice que use Google.
- **Pendientes del analizador (de las revisiones de PR #1338):**
  - en F12-03b (#1303): memoria de una cabecera enorme dentro de una parte o de un `message/rfc822`; bajar `RAW_MAX` o el tope de descarga; decodificación de las partes sin codificar de una cabecera con palabras codificadas; quitar la categoría Cf y convertir U+2028/2029 en espacios; y **la cabecera `Authentication-Results` de Gmail ausente** (correo interno o importado), que la ingesta debe cerrar antes de guardar `auth_results`;
  - en F12-06 (#1307): el clasificador de adjuntos y sus pruebas (en el issue), la inspección de zip, las listas de bloqueo completas, los falsos cortes por líneas `--` o por «boundary», los ajustes de `is_auto_generated`, listar un `message/rfc822` como adjunto y marcar `malformed` ante defectos de base64;
  - en F12-03c (#1304): mostrar siempre la dirección real del remitente, nunca solo un nombre que parezca una dirección.
- **Fuentes de Google:** leídas el 2026-12-05 y enlazadas en ADR-052. El coste de Pub/Sub está sin verificar; lo comprueba F12-14 antes de pedir D-F12-05 = B.
