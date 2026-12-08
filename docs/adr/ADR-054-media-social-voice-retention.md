# ADR-054: Medios de Instagram y Messenger, notas de voz salientes con conversión, política del navegador y retención de los medios

- **Status:** Accepted (2026-12-06, aceptada por el propietario en el chat de la sesión; texto literal en [#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356): D-MEDIA-01 a D-MEDIA-10 con las condiciones C1 a C9, entre ellas ffmpeg solo en el contenedor `media-convert` con un cambio de infraestructura de clase C, ninguna purga de datos reales hasta verificar su cobertura legal, un ADR propio para la transcripción y ninguna función multimedia nueva activa en producción hasta su release autorizado. No es un GO de despliegue. Registro y condiciones en «Registro de decisiones del propietario (2026-12-06)»)
- **Date:** 2026-12-06
- **Deciders:** propuesto por el programa autónomo (ADR-015 §5) para la decisión del propietario. **No lo acepta el programa:** añade un binario que procesa entradas no confiables, amplía la lista de hosts de ADR-029 §10 y fija cuánto tiempo se guardan los medios de los clientes (D-F7-06). Mientras esté `Proposed` no obliga al código y **ningún corte que dependa de él empieza**: MEDIA-04a, MEDIA-04b, MEDIA-06a, MEDIA-06b, MEDIA-07, MEDIA-08 y MEDIA-10 (§10). Las preguntas al propietario están en «Decisiones requeridas del propietario». **Aceptado por el propietario el 2026-12-06** ([#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356)): ya no está `Proposed` y esos cortes pueden empezar cuando se cierren sus propias dependencias, con las condiciones C1 a C9 del registro; ninguna función multimedia nueva se activa en producción hasta su release autorizado y sus comprobaciones.
- **Número:** ADR-052 (correo) y ADR-053 (entrega continua, fase 2a) ya existen en `main`; este toma el 054.
- **Work items:** MEDIA-00 ([#1263](https://github.com/PapiCuche/crm-gooddoggy/issues/1263), archiva este ADR como `Proposed`), MEDIA-ACC ([#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356), aceptación). La serie completa, en §10 y en [phase-7.md](../phases/phase-7.md) («Serie MEDIA»).
- **Related:** [ADR-008](ADR-008-object-storage.md) (lo amplía en §8), [ADR-010](ADR-010-messaging-policy.md) (no cambia), [ADR-013](ADR-013-platform-audit.md), [ADR-015](ADR-015-autonomous-delivery-program.md), [ADR-029](ADR-029-whatsapp-cloud-api-channel.md) §7 y §10 (amplía §10 en §4), [ADR-033](ADR-033-production-hosting.md) (memoria del servidor), [ADR-035](ADR-035-instagram-messenger-channels.md) §11 (cubre lo que dejó fuera), [ADR-039](ADR-039-tiktok-channel.md) (TikTok, fuera), [ADR-046](ADR-046-shared-host-variant.md), F7-09 y F7-15 en [phase-7.md](../phases/phase-7.md), MEDIA-01 ([#1260](https://github.com/PapiCuche/crm-gooddoggy/issues/1260), PR [#1321](https://github.com/PapiCuche/crm-gooddoggy/pull/1321)), antivirus en producción (F7b-TT-D3, [#1278](https://github.com/PapiCuche/crm-gooddoggy/issues/1278), PR [#1317](https://github.com/PapiCuche/crm-gooddoggy/pull/1317)), F7-15d ([#858](https://github.com/PapiCuche/crm-gooddoggy/issues/858)).

## Context

Los ADR vigentes dejaron tres decisiones abiertas que los cortes de código de la serie MEDIA no pueden tomar en silencio:

1. **Medios de Instagram y Messenger.** ADR-035 §11 los deja «fuera de este ADR». Hoy cada adjunto entrante es `UNSUPPORTED` con una etiqueta fija («Imagen recibida», «Archivo recibido»…), nada se descarga, y la respuesta con un archivo se niega con 409 antes de leer el cuerpo (`limits.NO_MEDIA`). Instagram es el canal que ya está en producción: el agente no ve la foto que manda el cliente.
2. **Notas de voz salientes.** WhatsApp solo las reconoce en Ogg/Opus, Instagram no acepta Ogg y el navegador graba en WebM/Opus o MP4/AAC. Hace falta convertir en el servidor, es decir, un binario nuevo (ffmpeg) que procesa bytes no confiables dentro de la infraestructura.
3. **Retención de los medios.** D-F7-06 (aceptada el 2026-12-05, #739) dice «la media, según la política del negocio», y esa política no está escrita. Los objetos `message-media` y `message-media-out` no caducan y no hay forma de borrar los medios de un contacto.

### Lo que ya existe y este ADR no cambia

Rutas en `main` (2026-12-06):

- **Descarga de WhatsApp** (F7-09): `media.found` → `tasks.fetch_media` → `core.http.download` con `META_MEDIA_HOSTS = ("lookaside.fbsbx.com",)` (`config/settings/base.py`), host exacto, IP pública fijada al conectar, sin redirecciones, tope en flujo y plazo total; el token solo va a esa lista. Tipo por magic bytes (`media.sniff`), `sha256`, blob `message-media`, topes `media.CAPS` (imagen 5 MB, sticker 1 MB, audio y video 16 MB, «a confirmar»).
- **Antivirus** (F7-15, F7-15b, F7-15c; en producción desde F7b-TT-D3): ClamAV detrás de `clamd-relay`, `StreamMaxLength 32M`. Solo se sirve lo `CLEAN` (D-F7-04). En la subida, el archivo se escanea **antes** de guardarse (`outbound_media.prepare`, `SCAN_SLOTS = 4` por proceso); hoy ese escaneo ocurre dentro de la transacción de la vista y F7-15d (#858, abierto) lo saca.
- **Envío por WhatsApp** de JPEG/PNG (5 MB) y PDF (10 MB) (`outbound_media.CAPS`), con el tope de 11 MB del proxy en `/api/*` (`infra/prod/Caddyfile`).
- **Lectura**: URL firmada de 60 s (`api/media.py::EXPIRES`), `private, no-store`, nombre generado, `attachment` salvo `storage.INLINE_TYPES`. MEDIA-01 (PR #1321) añadió `?disposition=inline` para JPEG/PNG/WebP y el origen del almacén en `img-src`, **apagado** hasta que el propietario responda D-MEDIA-04: ningún Compose pasa `STORAGE_PUBLIC_ENDPOINT_URL` al `frontend`.
- **Separación por organización**: claves `org/{org}/{purpose}/YYYY/MM/{uuid}` (`storage.tenant_key`), RLS con FORCE en `files` y `message_attachments`, FKs compuestas, el mismo 404 para lo ajeno, lo inexistente y lo fuera de alcance.
- **Historias de Instagram**: `meta_webhook._no_story_media` quita la URL antes de `ingress.store` (Meta: «must not store or cache», ADR-035 [S13]).
- **Navegador**: `Permissions-Policy: camera=(), geolocation=(), microphone=(), payment=()` (`frontend/next.config.ts`) y una CSP por nonce sin `media-src` (`frontend/src/lib/csp.ts`), así que el `default-src 'self'` bloquea un audio `blob:`.
- **Borrado de un contacto**: `contacts.commands.delete_contact` es un borrado lógico (`deleted_at`) auditado; no toca mensajes ni archivos.

### Lo que dicen los proveedores

Cada afirmación lleva su fuente (lista al final, con la fecha de lectura). Lo que no está en la documentación oficial se marca **SIN VERIFICAR** y no se usa como premisa sin probarlo con una app real en el runbook de activación.

- **Messenger, adjuntos entrantes:** `attachments[].type` es `audio`, `file`, `image` (incluye gif), `sticker`, `video`, `fallback`, `reel`, `ig_reel`, `post`, `ig_post` o `appointment_booking`; los medios traen `payload.url` [M6]. Ni la caducidad de esa URL ni su host aparecen en la página [M6].
- **Instagram, adjuntos entrantes:** tipos `media`, `audio`, `file`, `image` (imagen, gif o sticker), `video`, `share`, `ig_post`, `story_mention`, `ig_reel`, `reel`, `story`, `ig_story`, con `payload.url` [M9]; sin caducidad ni host [M9]. ADR-035 ya citaba que la URL «will not return the media when the content has been deleted or has expired» (SIN VERIFICAR 3 de ADR-035).
- **Attachment Upload API:** `POST /<PAGE_ID>/message_attachments` con el archivo en `filedata`; devuelve `attachment_id`; tipo `image`, `video`, `audio` o `file`; «Max file size is 8 MB for images and 25 MB for all other file types»; «Attachment IDs expire after 90 days»; el id es privado de la página que lo subió [M5]. Para Instagram, el mismo endpoint con `platform=instagram` [M8].
- **Envío por URL:** Messenger admite enviar un adjunto desde una URL [M4]; este ADR no lo usa (§5).
- **Formatos de salida en Instagram:** imagen png/jpeg 8 MB; audio aac, m4a, wav, mp4 25 MB; video mp4, ogg, avi, mov, webm 25 MB; archivo pdf 25 MB [M7]. La página de subida añade gif a la imagen [M8]; se usa la lista más estricta [M7]. **Instagram no acepta audio Ogg.**
- **Formatos de salida en Messenger:** la página de envío nombra «Audio» como tipo pero **no da ninguna lista de formatos** [M4] (SIN VERIFICAR 1).
- **WhatsApp, nota de voz:** «Voice messages require .ogg files encoded with the OPUS codec», «mono input only», `voice: true`, y el icono de reproducción «will only appear if the file is 512KB or smaller»; audio admitido AAC, AMR, MP3, M4A y OGG (solo Opus), 16 MB [M2]. La nota de voz entrante llega con `voice` y `audio/ogg; codecs=opus` [M3]. WebM no está en la lista [M1].
- **Navegadores:** `MediaRecorder.isTypeSupported` dice si el agente de usuario «should be able to successfully record» un tipo [B5]. Chrome graba MP4 desde la 126 [B1]; Safari graba WebM/Opus y reproduce Ogg desde la 18.4 [B2]; Firefox no graba MP4 [B3]; soporte de Opus en [B4].
- **Permisos del navegador:** la lista por omisión de `microphone` es `self`, y con una política que lo bloquea `getUserMedia()` rechaza con `NotAllowedError` [B6]. Sin `media-src`, `<audio>` y `<video>` caen en `default-src` [B7].
- **ffmpeg:** «FFmpeg only provides source code» [F1]; `protocol_whitelist` es una lista de protocolos permitidos y `pipe` lee y escribe por tuberías UNIX [F2]. La Debian estable (trixie) publica `ffmpeg 7:7.1.6-0+deb13u1` desde su repositorio de seguridad [F3].

**SIN VERIFICAR (lista completa; ninguno se usa como premisa):**

1. Qué formatos de audio acepta Messenger. Se envía M4A/AAC, el formato que Instagram documenta [M7].
2. Cuánto dura la URL de un adjunto entrante de Instagram o Messenger. Se descarga en cuanto llega.
3. Qué hosts usan esas URL (se esperan `*.fbcdn.net` y `lookaside.fbsbx.com`; ninguna página oficial lo dice).
4. Que esas URL se descarguen sin token (son URL firmadas por Meta; se confirma con una app real).
5. Si Instagram exige `is_reusable` para usar un `attachment_id` una sola vez [M8].
6. Qué hace WhatsApp con `voice: true` sobre un archivo que no es Ogg/Opus. Nunca se envía esa combinación.

## Decision

### 1. Alcance y qué amplía

- **Cubre** lo que ADR-035 §11 dejó fuera en cuanto a medios: la descarga de los adjuntos entrantes de Instagram y Messenger (§3) y el envío de imagen, PDF y audio (§4). Reacciones, ediciones, comentarios y anuncios siguen fuera, como dice ADR-035 §11.
- **Amplía ADR-029 §10** («los hosts de descarga que la Graph API devuelva, uno a uno») solo para las descargas **sin token** de la CDN de Meta (§3, D-MEDIA-10). La lista con token (`META_MEDIA_HOSTS`) sigue de hosts exactos.
- **Amplía ADR-008**: §8 fija la retención por propósito que ADR-008 dejaba «configurable» (D-CH-4) y la purga; el esquema de claves y la interfaz no cambian. §6 toca la regla de F7-09a3 «la URL nunca va a un `src`», que es de una fase y no de ADR-008, cuya descarga sigue siendo «URL firmada corta tras autorizar».
- **No cambia ADR-010**: un medio o una nota de voz pasa por la misma decisión de política que el texto (ventana, consentimiento, etiqueta `HUMAN_AGENT` solo para personas), al encolar y al despachar.
- **Fuera:** la transcripción (MEDIA-11, su propio ADR), TikTok (ADR-039), el video saliente (D-MEDIA-09), Unified Login.

### 2. Matriz por canal

Estado en `main` el 2026-12-06 y lo que este ADR propone. «Hoy» describe el código; «Propuesto», el corte que lo construye.

| Canal | Entrante | Saliente hoy | Saliente propuesto | Nota de voz saliente |
| --- | --- | --- | --- | --- |
| WhatsApp | Imagen, sticker, audio y video descargados con antivirus; imagen en línea con MEDIA-01 (apagada hasta D-MEDIA-04); audio en línea MEDIA-02; PDF MEDIA-03; video en línea MEDIA-09 | JPEG/PNG 5 MB, PDF 10 MB | Sin cambios (WebP y Office, después) | Ogg/Opus mono, `voice: true` [M2] (MEDIA-06a) |
| Instagram | Etiqueta fija; propuesto: imagen, audio, video y archivo descargados sin token (MEDIA-04a) y vistos en el chat (MEDIA-04b) | 409 | JPEG/PNG y PDF por la Attachment Upload API [M7] [M8] (MEDIA-07) | M4A/AAC [M7] (MEDIA-08) |
| Messenger | Igual que Instagram [M6] | 409 | Imagen y PDF por la Attachment Upload API [M5] (MEDIA-07) | M4A/AAC, SIN VERIFICAR 1 (MEDIA-08) |
| Sandbox | Sin medios entrantes (por diseño) | Imagen y PDF | Sin cambios | Ogg/Opus, como WhatsApp |
| TikTok, correo | Fuera de este ADR (ADR-039; ADR-052) | — | — | — |

Los topes propios quedan **por debajo** de los de Meta: imagen 5 MB y PDF 10 MB de salida (`outbound_media.CAPS`, con el tope de 11 MB del proxy), entrada según `media.CAPS` más el de los documentos (D-MEDIA-05). Un archivo entrante más grande queda `FAILED` y visible, nunca se trunca.

### 3. Descarga de los adjuntos entrantes de Instagram y Messenger (MEDIA-04a)

- **Qué se descarga:** `image` (con gif y sticker), `audio`, `video` y `file`. **No** se descargan `share`, `ig_post`, `post`, `reel`, `ig_reel`, `fallback`, `appointment_booking` (siguen con su etiqueta) ni nada de una historia: `story_mention`, `story`, `ig_story` y `reply_to.story` siguen sin URL desde el analizador, como hoy (Meta: «must not store»).
- **De dónde:** la URL `payload.url` del webhook, que llega en un cuerpo cuya firma ya se verificó (ADR-035 §4). El cliente no elige la URL: la escribe Meta. Se valida antes de guardarla: `https`, puerto 443 o ninguno, sin credenciales ni fragmento, host en la lista de §4, longitud acotada. Una URL que no cumple deja el adjunto `FAILED` con un motivo cerrado y la etiqueta de hoy.
- **Dónde vive la URL mientras se descarga:** sellada en la fila del adjunto con `core.sealed` (un propósito propio, atada a la fila), **nunca** en claro en una tabla, un registro, la auditoría, el outbox ni el navegador. Se borra (`NULL`) en la misma transacción que cierra el adjunto (`DONE`, `FAILED` o `EXPIRED`). El payload de la ingesta sigue el plazo de 90 días de D-F7-06 y su vaciado al cerrar (ADR-035 §8).
- **Cómo:** `core.http.download` **sin cabecera `Authorization` ni ningún token**, con IP pública fijada al conectar, sin redirecciones ni proxies, `Accept-Encoding: identity`, el tope de su clase y el plazo total, el mismo límite por organización (`MEDIA_PER_ORG`). Después, lo mismo que WhatsApp: tipo por magic bytes, `sha256`, blob `message-media`, antivirus, y solo `CLEAN` se sirve.
- **Cuándo:** en cuanto se procesa el webhook, en la cola `media` de `worker-media`, con los reintentos y el `EXPIRED` visible de F7-09 (SIN VERIFICAR 2: la URL puede caducar pronto).
- **La lista de hosts (D-MEDIA-10).** Una lista nueva, `META_CDN_HOSTS`, distinta de `META_MEDIA_HOSTS` (la del token) y **fuera** de `HTTP_ALLOWED_HOSTS`. `core.http.download` nunca envía un token a un host de esta lista; una prueba lo fija.
  - **Opción (a), recomendada: por familia.** Entradas con forma de sufijo (`.fbcdn.net`) o de host exacto (`lookaside.fbsbx.com`). Un sufijo casa solo en límite de etiqueta (`host == sufijo sin el punto` o `host.endswith(sufijo)`), en minúsculas, sin IP literal. Motivo: los nombres de la CDN cambian por región y nodo (SIN VERIFICAR 3), así que una lista exacta falla con cada nodo nuevo. Riesgo que queda: cualquier subdominio de esa familia; todos los controla Meta, la IP sigue fijada y pública, no hay redirecciones ni token, y el contenido es el mismo que el cliente podría mandar de todas formas.
  - **Opción (b): hosts exactos**, añadidos uno a uno por un cambio de configuración revisado, como pide hoy ADR-029 §10. Más estricta y frágil: un nodo nuevo deja el medio `FAILED` (motivo `HOST_NOT_ALLOWED`) hasta el siguiente cambio.
  - Las entradas de la lista se fijan en MEDIA-04a con lo que muestren el simulador y la app real; ninguna se añade sin su prueba.
  - **Decidido el 2026-12-06 (D-MEDIA-10, [#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356)):** opción (a), por familia, con la condición C5 del registro (restricciones estrictas de hosts, validación del destino y protección anti-SSRF; nunca un token a la CDN ni una redirección insegura). La descarga de este apartado sigue sin seguir ninguna redirección.

### 4. Envío de medios a Instagram y Messenger (MEDIA-07, MEDIA-08)

- **Por la Attachment Upload API** [M5] [M8]: el despachador, fuera de la transacción y con el mensaje reclamado (F7-05), lee el blob limpio (`message-media-out`), lo sube en multipart a `POST /<PAGE_ID>/message_attachments` (con `platform=instagram` en Instagram) por `core.http` (`graph.facebook.com`, ya permitido) con el token de la página, recibe el `attachment_id` y envía `POST /<PAGE_ID>/messages` con `attachment.payload.attachment_id`. Un id por mensaje, sin reutilizar (SIN VERIFICAR 5); el id nunca se guarda en claro fuera de la fila del mensaje ni se registra.
- **Nunca por una URL nuestra** que Meta tenga que bajar: la URL firmada dura 60 s y no sabemos cuándo la pide Meta; entregaría a un tercero una URL portadora del almacén y su origen; y abriría el almacén a peticiones que no controlamos. Una prueba fija que el cuerpo del envío nunca lleva `url`.
- **Estados y errores:** una subida que falla **antes** del envío no es ambigua: `FAILED` con un motivo cerrado y se puede reintentar (nada salió). Tras la subida, el envío es el de hoy: sin reintento a ciegas tras un resultado ambiguo (`PROVIDER_UNKNOWN`). Un rechazo del medio por Meta (en WhatsApp `131053`) es el motivo nuevo `MEDIA_REJECTED`, con el número de Meta guardado (F7b-13). La burbuja solo dice «enviado» con el resultado del adaptador o el webhook.
- **Tipos por canal** (una sola tabla, `limits.py`, como F7b-16: el adaptador, el comando, la ruta y el compositor la leen):
  - Instagram: JPEG/PNG, PDF y audio M4A [M7].
  - Messenger: imagen (JPEG/PNG), archivo (solo PDF primero) y audio M4A [M5], este último SIN VERIFICAR 1.
  - El video saliente queda fuera (D-MEDIA-09).
- **Límites de Meta:** audio y video, 10 llamadas por segundo en Instagram (ADR-035 [S1]); el limitador por cuenta queda por debajo.

### 5. Notas de voz salientes (MEDIA-06a, MEDIA-06b, MEDIA-08)

**Formato por canal.**

| Canal | Formato de salida | Envío |
| --- | --- | --- |
| WhatsApp | `audio/ogg`, Opus, **mono**, 48 kHz, ~24 kb/s (`libopus -application voip`): 120 s quedan por debajo de los 512 KB del icono de reproducción [M2] | `POST /<phone_id>/media`, luego `{"type": "audio", "audio": {"id": …, "voice": true}}` [M2] |
| Instagram, Messenger | `audio/mp4` (M4A), AAC-LC mono ~64 kb/s [M7] | Attachment Upload API (§4) con `type=audio` |
| Sandbox | Ogg/Opus, como WhatsApp | — |

`voice: true` solo acompaña a Ogg/Opus (SIN VERIFICAR 6); una prueba lo fija. WebM nunca sale hacia WhatsApp [M1].

**Conversión síncrona en la subida.** `outbound_media.prepare_voice`, junto a `prepare`, en la misma ruta `SendMediaView` y con su mismo contrato (la persona espera; 200 en cola, 413, 415, 422 o 503; nada a medias se guarda):

1. Lectura acotada (`Capped`), tope de entrada de unos 4 MB (120 s de Opus del navegador ≈ 1 MB; AAC de Safari ≈ 2 MB).
2. Tipo de la entrada por magic bytes: WebM (EBML `1A45DFA3`), `OggS` o `ftyp` de MP4/M4A. Otro tipo: 415.
3. **Antivirus de la entrada** (`antivirus.scan`), antes de convertir, porque convertir es analizar bytes no confiables. Sin `CLEAN`, 422 o 503 como hoy.
4. **ffmpeg** con el endurecimiento de abajo. Salida distinta de cero o plazo vencido: 422 `MEDIA_UNREADABLE` (motivo nuevo).
5. Comprobación de la salida: `OggS` con `OpusHead` de 1 canal (WhatsApp) o `ftyp M4A ` (Meta); duración desde la última posición de gránulo de Ogg o desde `mvhd`; más de `VOICE_MAX_SECONDS` + 1 (D-MEDIA-02) o más del tope del canal: 413.
6. **Antivirus de la salida** y después `storage.put` en `message-media-out`. Se cumple literalmente «solo se guarda un blob `CLEAN`».
7. El mensaje `AUDIO` saliente y su archivo, en una transacción (`AUDIO` sale de `INBOUND_ONLY`; `messages_file_ck` admite el `AUDIO` saliente con `NOT VALID` y luego `VALIDATE`, como `0027`/`0028`, aceptando las escrituras de la imagen anterior). La entrada temporal se borra; solo se guarda lo convertido.

F7-15d (#858, sacar el escaneo de la transacción del tenant) aplica igual a la conversión y va antes o junto a MEDIA-06a (dependencia ya declarada en #1267).

**Endurecimiento de ffmpeg** (todo obligatorio en MEDIA-06a, con su prueba):

- Demuxer **forzado** desde el tipo detectado (`-f webm|ogg|mov`), nunca el sondeo automático; `-protocol_whitelist pipe` [F2]; entrada `pipe:0` y salida `pipe:1`; `-nostdin`; solo la primera pista de audio (`-map 0:a:0 -vn -sn -dn`); sin metadatos (`-map_metadata -1`); `-ac 1`; `-t VOICE_MAX_SECONDS`.
- `subprocess` sin shell, con argumentos fijos (nada del cliente en la línea de órdenes), **entorno vacío**, directorio de trabajo temporal propio, `RLIMIT_AS` (256 MB), `RLIMIT_CPU` (10 s), `RLIMIT_NOFILE` y `RLIMIT_FSIZE` pequeños, plazo de 10 s con muerte del grupo de procesos, y su propio semáforo por proceso (`VOICE_SLOTS`, 1 o 2 según la medición de memoria).
- **Lo que esos límites no cubren:** un fallo explotable en un demuxer o un decodificador ejecutaría código con el mismo usuario del backend. Ese proceso podría leer `/proc/<padre>/environ` (el `runtime.env` de producción lleva las credenciales de la base y del almacén y la clave maestra `SECRETS_KEKS`) y abrir conexiones a la base, a Redis y al almacén, que comparten red con el backend. El entorno vacío del hijo no lo impide. Por eso D-MEDIA-01 pregunta también **dónde** corre ffmpeg:
  - **(a) Proceso hijo dentro de `backend`**: lo más simple; el riesgo anterior queda aceptado y escrito.
  - **(b) Contenedor propio `media-convert`, recomendado**: la imagen base fijada por digest más el paquete de Debian; sin `env_file` ni secretos; solo en una red interna compartida con `backend` (sin salida ni DNS de fuera, como `av`); `read_only`, `tmpfs` para el temporal, usuario sin privilegios, `cap_drop: ALL`, `no-new-privileges`, `pids_limit`, `mem_limit` (del orden de 384 MB, a medir) y los mismos límites por proceso dentro. El backend le pasa los bytes ya escaneados por un protocolo mínimo en esa red (como `clamd-relay`; no por `core.http`, que es para salir a Internet) y vuelve a comprobar y escanear la salida. Más trabajo de infraestructura (servicio, digest, healthcheck, `validate.sh`, clase de despliegue C), pero un fallo de ffmpeg no alcanza ningún secreto ni la base.
  - **Decidido el 2026-12-06 (D-MEDIA-01, [#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356)):** opción (b), con la condición C1 del registro. La opción (a) no se usa.
- **Memoria (ADR-033):** hoy `backend` tiene `mem_limit: 768m`. En (a), dos conversiones a 256 MB pueden dejar sin memoria al proceso web; en (b) la memoria queda fuera del backend. MEDIA-06a mide el pico real con 120 s de audio en el stack local reconstruido y ajusta `VOICE_SLOTS` o el límite antes de producción.

**Origen del binario y actualizaciones (D-MEDIA-01).** El proyecto FFmpeg solo publica el código fuente [F1].

- **Recomendado:** el paquete `ffmpeg` de Debian estable, de la misma base `python:3.14.7-slim` fijada por digest que ya usa el backend (o en la imagen de `media-convert`). Las correcciones llegan por el repositorio de seguridad de Debian [F3]; la imagen se reconstruye cuando Debian publica un aviso de `ffmpeg` y en cada subida de la base. La versión instalada queda en el SBOM de la imagen. Añade del orden de decenas de MB a la imagen (a medir).
- **Descartado:** un binario estático de terceros (procedencia y firma ajenas al proyecto y a Debian), compilar ffmpeg nosotros (mantenimiento y parches de seguridad propios), una biblioteca de Python con ffmpeg embebido (el mismo binario sin la cadena de actualizaciones de Debian).

**Alternativas a la conversión en el servidor, descartadas:**

- **Ogg en el navegador** (WebCodecs `AudioEncoder` + un muxer de Ogg en JS): soporte desigual y un muxer propio; el servidor tendría que verificar igual, porque lo del cliente no es confiable.
- **Remux de WebM a Ogg en Python, sin recodificar**: un analizador EBML escrito a mano sobre entrada no confiable; no cubre el AAC de Safari ni garantiza mono.
- **Enviar WebM a WhatsApp o `voice: true` con M4A**: WhatsApp no lo admite [M1] [M2].
- **Conversión asíncrona** (estado `PROCESSING`, barredor, tiempo real): más código y más formas de mostrar un estado falso; convertir 120 s de voz mono cuesta menos de un segundo de CPU.

### 6. Política del navegador (MEDIA-02, MEDIA-06b)

- **Micrófono:** `Permissions-Policy` pasa de `microphone=()` a `microphone=(self)`: solo la propia aplicación, ningún iframe [B6]. La grabación empieza solo con un gesto de la persona, solo en «Responder» (nunca en «Nota interna») y solo si el canal admite notas de voz y la política permite enviar. `camera`, `geolocation` y `payment` siguen en `()`.
- **CSP:** `media-src 'self' blob: <origen del almacén>` e `img-src` con el mismo origen (el que ya añade MEDIA-01). `blob:` es para escuchar la grabación antes de enviarla. El origen sale de `STORAGE_PUBLIC_ENDPOINT_URL` con la misma función `storageOrigin()` (solo `http(s)`, sin credenciales, ruta ni comodines); vacía o inválida, `media-src` queda en `'self' blob:` y la burbuja ofrece «Descargar». Nunca se toca `default-src` ni `connect-src`.
- **La URL firmada en un `src` (D-MEDIA-04).** Revierte la regla de F7-09a3 «la URL nunca va a un `src`». Condiciones si se acepta: 60 s; `referrerPolicy="no-referrer"`; `private, no-store`; `nosniff` en la respuesta del almacén (requisito de despliegue desde F7-09a2); `inline` solo para la lista cerrada (JPEG, PNG, WebP; audio `ogg`, `mp4`, `mpeg`, `aac`; video `mp4` en MEDIA-09), nunca SVG, HTML ni PDF en un `src`; la URL vive solo en el estado del componente y se pide de nuevo una vez al caducar. Si la respuesta es «no», todo sigue con «Descargar» en una pestaña nueva y la CSP no cambia.

### 7. Notas sobre la lectura y la auditoría (D-MEDIA-07)

- Emitir una URL firmada es una lectura de contenido del cliente. Hoy no se audita, como el resto de lecturas (ADR-011). Recomendación: un contador por organización, sin una fila de auditoría por vista.
- Se auditan, solo con ids, tipos y motivos (nunca nombre, clave, URL ni contenido): el veredicto infectado o en error (como hoy), `MEDIA_UNREADABLE` de la conversión y cada lote de la purga (§8).
- **Hecho en MEDIA-12 ([#1393](https://github.com/PapiCuche/crm-gooddoggy/issues/1393)):** el contador por organización de C8 (`media_views`; detalle en docs/phases/phase-7.md). Cuenta URLs firmadas emitidas, no vistas únicas, y no crea filas de auditoría.

### 8. Retención de los medios (MEDIA-10, D-MEDIA-06, D-F7-06)

- **Plazo por propósito**, un valor del despliegue para empezar: `message-media` (lo que manda el cliente) y `message-media-out` (lo que manda el negocio). Propuesta: 365 días cada uno (D-MEDIA-06). Un plazo por organización, dentro de un mínimo y un máximo del despliegue, queda para después (D-CH-4).
- **Purga por lotes auditada:** una tarea periódica de `beat` recorre organización por organización, dentro de su `tenant_scope`, los archivos de esos propósitos más viejos que el plazo y todavía no purgados, en lotes acotados (p. ej. 500) y con un tope de tiempo por pasada.
  - Orden: **primero el blob** (`storage.delete`, idempotente) y **después la fila** (marca de purga, sin clave utilizable; el adjunto pasa a un estado `PURGED`). Si el borrado del blob falla, la fila sigue y la próxima pasada lo reintenta; nunca queda un blob sin fila. El job de reconciliación de ADR-008 encuentra los huérfanos que ya existan.
  - Una entrada de auditoría por lote y organización (`media.purged`) con el propósito y el número de archivos, sin claves ni nombres.
  - El mensaje **no** se borra: el historial sigue, con el texto o la leyenda que tuviera.
- **En el chat tras la purga:** la burbuja dice «Archivo eliminado por antigüedad», sin botón de descarga ni petición de URL; la ruta de la URL responde como a un adjunto no disponible.
- **Al borrar un contacto:** hoy el borrado es lógico. Propuesta: los medios de las conversaciones de un contacto borrado hace más de un plazo de gracia (30 días, para deshacer un error) entran en la misma purga, con la misma auditoría por lote. La transcripción (MEDIA-11) se borrará con su audio.
- **Copias:** si el almacén tiene versionado o copias de seguridad, el borrado real llega cuando caducan; el runbook lo dice y no se afirma un borrado inmediato.
- **Lo que no cambia:** la ingesta, 90 días (D-F7-06); las historias, nunca guardadas.
- **Decidido el 2026-12-06 (D-MEDIA-06, [#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356)):** 365 días para `message-media` y `message-media-out`, purga por lotes auditada y 30 días de gracia para los medios de contactos eliminados, con la condición C2 del registro: pruebas y simulaciones antes de ejecutar borrados productivos, respetar las obligaciones legales de conservación y **no activar la purga de datos reales hasta verificar su cobertura legal**.

### 9. Prohibido en todos los cortes

- Un token hacia un host de `META_CDN_HOSTS`; una URL de Meta o firmada en un registro, la auditoría, el outbox o una respuesta de error; una URL nuestra enviada a Meta.
- Guardar un blob sin `CLEAN`; servir un tipo fuera de la lista en línea; convertir antes del antivirus.
- Ejecutar ffmpeg con el sondeo automático de formato, con otro protocolo que `pipe` o con algo del cliente en la línea de órdenes.
- Mostrar una nota de voz o un medio como «enviado» sin el resultado del canal.

### 10. Plan de la serie MEDIA

| ID | Issue | Depende de | Necesita este ADR aceptado |
| --- | --- | --- | --- |
| MEDIA-01 | [#1260](https://github.com/PapiCuche/crm-gooddoggy/issues/1260) imagen recibida en línea (WhatsApp) | — | No (hecho; encender, D-MEDIA-04) |
| MEDIA-02 | [#1261](https://github.com/PapiCuche/crm-gooddoggy/issues/1261) audio recibido en línea | MEDIA-01 | No (`media-src` según §6, D-MEDIA-04) |
| MEDIA-03 | [#1262](https://github.com/PapiCuche/crm-gooddoggy/issues/1262) PDF recibido por WhatsApp | — | No (tope, D-MEDIA-05) |
| MEDIA-00 | [#1263](https://github.com/PapiCuche/crm-gooddoggy/issues/1263) este ADR | — | — |
| MEDIA-04a | [#1264](https://github.com/PapiCuche/crm-gooddoggy/issues/1264) descarga de Instagram y Messenger | MEDIA-00 | Sí (§3, D-MEDIA-10) |
| MEDIA-04b | [#1265](https://github.com/PapiCuche/crm-gooddoggy/issues/1265) esos medios en el chat | MEDIA-04a, 01, 02 | Sí |
| MEDIA-05 | [#1266](https://github.com/PapiCuche/crm-gooddoggy/issues/1266) el agente ve lo que envió | MEDIA-01 | No |
| MEDIA-06a | [#1267](https://github.com/PapiCuche/crm-gooddoggy/issues/1267) nota de voz a WhatsApp (backend) | MEDIA-00, #858 | Sí (§5, D-MEDIA-01, 02) |
| MEDIA-06b | [#1268](https://github.com/PapiCuche/crm-gooddoggy/issues/1268) grabar y enviar desde el compositor | MEDIA-06a, 02, 05 | Sí (§6) |
| MEDIA-07 | [#1269](https://github.com/PapiCuche/crm-gooddoggy/issues/1269) imagen y PDF a Instagram y Messenger | MEDIA-00, 05 | Sí (§4) |
| MEDIA-08 | [#1270](https://github.com/PapiCuche/crm-gooddoggy/issues/1270) nota de voz M4A a Instagram y Messenger | MEDIA-06b, 07 | Sí |
| MEDIA-09 | [#1271](https://github.com/PapiCuche/crm-gooddoggy/issues/1271) video recibido en línea | MEDIA-02 | No |
| MEDIA-10 | [#1272](https://github.com/PapiCuche/crm-gooddoggy/issues/1272) retención y purga | MEDIA-00 | Sí (§8, D-MEDIA-06) |
| MEDIA-11 | [#1273](https://github.com/PapiCuche/crm-gooddoggy/issues/1273) ADR de transcripción | MEDIA-02 | No (su propio ADR) |

**Ojo con el orquestador:** las dependencias de #1264, #1267, #1269 y #1272 se satisfacen al **cerrar** #1263, es decir, al archivar este ADR como `Proposed`, no al aceptarlo. Hasta que el propietario lo acepte, esos cortes no empiezan aunque aparezcan `status:ready` (lo mismo que hizo ADR-035 con F7b-02).

**Aceptado el 2026-12-06** (MEDIA-ACC, [#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356)): los cortes marcados «Sí» pueden empezar cuando se cierren sus propias dependencias, con las condiciones C1 a C9 del registro. MEDIA-06a incluye el contenedor `media-convert` y es de clase C (C1); MEDIA-10 se construye y se prueba, pero su purga no se activa sobre datos reales hasta verificar su cobertura legal (C2).

## Alternatives considered

| Alternativa | Por qué se descarta |
| --- | --- |
| Seguir con etiquetas fijas en Instagram y Messenger | El agente no ve las fotos y audios del canal que ya está en producción |
| Descargar los adjuntos de Instagram y Messenger con el token, por la Graph API | La URL del webhook ya es directa; mandar el token a la CDN lo expondría a hosts que no son la API (ADR-029 §10) |
| Guardar la URL de la CDN en claro en el adjunto | Es una URL portadora de un medio del cliente; sellada y borrada al cerrar basta |
| Enviar medios a Meta por una URL nuestra | §4: caducidad de 60 s, URL portadora a un tercero, almacén expuesto |
| Conversión en el navegador, remux en Python o asíncrona | §5 |
| ffmpeg dentro de `backend` sin más aislamiento (opción (a) de D-MEDIA-01) | Fue una opción; descartada el 2026-12-06 (C1): un fallo explotable alcanza los secretos y la base (§5) |
| Sin retención (guardar siempre) | Crecimiento sin límite y ninguna vía para borrar los medios de un cliente |
| Regla de ciclo de vida del bucket como único mecanismo | Borra el blob sin tocar la fila ni auditar; deja burbujas rotas. Podría servir como red de seguridad con margen, después |

## Consequences

- Instagram y Messenger muestran y envían imagen, PDF y audio con las mismas garantías que WhatsApp; las notas de voz salen por los tres canales.
- Entra un binario nuevo que procesa entradas no confiables, con su cadena de actualizaciones y, en la opción recomendada, un servicio nuevo en los dos modos de servidor (ADR-046).
- Una lista de hosts por familia, sin token, junto a la lista exacta con token.
- Los medios dejan de crecer sin límite; tras el plazo, el historial muestra «Archivo eliminado por antigüedad».
- Cada corte que depende de este ADR espera a la aceptación (§10).

## Security implications

- **SSRF:** la URL de la CDN viene firmada por Meta en el webhook, se valida antes de guardarse, se descarga sin token, con IP pública fijada, sin redirecciones y con tope y plazo. La familia de hosts (D-MEDIA-10) es una ampliación explícita de ADR-029 §10.
- **Datos personales:** la URL sellada y borrada al cerrar; el `attachment_id`, solo en la fila del mensaje; ningún contenido, nombre, clave ni URL en registros o auditoría.
- **Parser no confiable:** antivirus antes y después, demuxer forzado, `pipe` como único protocolo, límites de recursos y plazo; en la opción recomendada, sin secretos ni red hacia la base.
- **Navegador:** micrófono solo para el propio origen; `media-src` e `img-src` con el origen exacto del almacén; la URL firmada en un `src` solo si se acepta D-MEDIA-04.
- **Purga:** dentro del alcance de cada organización, blob antes que fila, auditada por lote; nunca borra mensajes.
- **Repositorio público:** ningún id de página, cuenta, app ni dato de la tienda en código, pruebas o documentos.

## Operational implications

- Imagen del backend (o de `media-convert`) con `ffmpeg`; reconstrucción con los avisos de seguridad de Debian; la memoria se mide en el stack local antes de producción (ADR-033).
- En la opción (b), un servicio más en `infra/prod/compose.yaml` y en el modo compartido, con su red interna, su healthcheck y `validate.sh`; su despliegue es clase C.
- La purga corre en `beat`; el runbook explica el plazo, las copias del almacén y cómo pausarla.
- El runbook de activación de Instagram y Messenger gana una prueba con una app real: un adjunto de cada tipo, su host (SIN VERIFICAR 3), la descarga sin token (SIN VERIFICAR 4) y un audio M4A a Messenger (SIN VERIFICAR 1).

## Decisiones requeridas del propietario

**Respondidas por el propietario el 2026-12-06** ([#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356)): lo que decidió está en «Registro de decisiones del propietario (2026-12-06)», justo debajo. La tabla queda como se propuso. D-MEDIA-06 completa la parte de medios de D-F7-06 («la media, según la política del negocio»).

| ID | Pregunta | Recomendación | Si la respuesta es «no» |
| --- | --- | --- | --- |
| D-MEDIA-01 | ¿Se añade ffmpeg para convertir las notas de voz? ¿De dónde sale y dónde corre? | Sí: paquete de Debian estable sobre la base fijada, en un contenedor propio sin secretos ni red hacia la base (opción (b) de §5) | Sin conversión no hay notas de voz salientes: MEDIA-06a, 06b y 08 no se hacen; el resto de la serie sigue. Con la opción (a), el riesgo de §5 queda aceptado por escrito |
| D-MEDIA-02 | Duración máxima de una nota de voz | 120 s (queda bajo los 512 KB del icono de WhatsApp [M2]) | Otro valor; por encima de ~170 s a 24 kb/s WhatsApp la manda sin icono de reproducción |
| D-MEDIA-03 | Safari anterior a 18.4 no reproduce Ogg | Solo descarga, sin convertir lo recibido | Convertir cada audio recibido a M4A: CPU y un segundo blob por audio |
| D-MEDIA-04 | ¿La URL firmada del almacén va en el `src` de `<img>` y `<audio>`, con su origen en la CSP? | Sí, con las condiciones de §6 | Todo sigue con «Descargar»; MEDIA-01 queda apagado y MEDIA-02, 04b, 05 y 09 no muestran nada en línea |
| D-MEDIA-05 | Tope de los documentos recibidos | 16 MB, solo PDF primero | Otro tope, siempre por debajo de `StreamMaxLength 32M` de clamd |
| D-MEDIA-06 | Retención de los medios de clientes y del negocio, y borrado al eliminar un contacto | 365 días para `message-media` y `message-media-out`; purga auditada de §8; los medios de un contacto borrado, tras 30 días de gracia | Los medios se guardan sin límite y no hay forma de borrar los de un cliente; MEDIA-10 no se hace |
| D-MEDIA-07 | ¿Se audita cada apertura de un medio? | No por vista; un contador por organización | Una fila de auditoría por URL emitida: más volumen, sin cambiar la seguridad |
| D-MEDIA-08 | ¿Transcripción? | Apagada; se decide en su propio ADR (MEDIA-11) | — |
| D-MEDIA-09 | ¿Video saliente por WhatsApp? | Ahora no (exige H.264/AAC comprobado o recodificado) | Un corte propio con su conversión de video |
| D-MEDIA-10 | ¿Hosts de la CDN de Meta por familia o exactos? | Por familia (opción (a) de §3), sin token | Hosts exactos: cada nodo nuevo de la CDN deja medios `FAILED` hasta un cambio de configuración |

## Registro de decisiones del propietario (2026-12-06)

El propietario aceptó este ADR el 2026-12-06 en el chat de la sesión del programa autónomo; el texto literal está en [#1356](https://github.com/PapiCuche/crm-gooddoggy/issues/1356). El programa no decide: solo registra. **Esta aceptación no es un GO de despliegue y no activa nada en producción.**

| ID | Decisión del propietario (texto literal) |
| --- | --- |
| D-MEDIA-01 | **SÍ.** Autorizar ffmpeg desde paquetes oficiales de Debian, en contenedor independiente `media-convert`, sin secretos, sin acceso directo a la base de datos y con límites de recursos. El cambio de infraestructura será clase C. |
| D-MEDIA-02 | **120 segundos.** Duración máxima de una nota de voz. |
| D-MEDIA-03 | **SOLO DESCARGA.** Para navegadores antiguos incompatibles con Ogg, ofrecer descarga. No convertir todos los audios entrantes. |
| D-MEDIA-04 | **SÍ.** Autorizar imágenes y audios en línea mediante URLs firmadas de 60 segundos, controles de acceso y CSP restringida, exactamente bajo las condiciones de seguridad de ADR-054. |
| D-MEDIA-05 | **16 MB.** Documentos entrantes: solo PDF en el primer corte, con antivirus y validación del tipo real. |
| D-MEDIA-06 | **365 DÍAS.** Retención de `message-media` y `message-media-out`. Purga por lotes auditada, con 30 días de gracia para medios de contactos eliminados. Implementar pruebas y simulaciones antes de ejecutar borrados productivos. Respetar obligaciones legales de conservación y no activar la purga de datos reales hasta verificar su cobertura legal. |
| D-MEDIA-07 | **CONTADOR POR ORGANIZACIÓN.** No crear auditorías individuales para cada visualización, manteniendo auditoría de operaciones de seguridad y purga. |
| D-MEDIA-08 | **TRANSCRIPCIÓN APAGADA.** Preparar ADR independiente para transcripción de audio. |
| D-MEDIA-09 | **VIDEO SALIENTE NO.** No incluir envío de video por WhatsApp en este corte. |
| D-MEDIA-10 | **HOSTS CDN POR FAMILIA.** Aceptar la opción (a) de ADR-054, con las restricciones estrictas de hosts, validación de destino y protección anti-SSRF. Nunca enviar tokens a CDN ni permitir redirecciones inseguras. |

Además, literal: «No activar funciones multimedia nuevas en producción hasta su release autorizado y sus comprobaciones.»

Ninguna respuesta se aparta de la recomendación de la tabla anterior. **Cada fila literal de esta tabla obliga** a los cortes de §10 igual que el resto del ADR; las condiciones C1 a C9 solo detallan lo que dicen, sin sustituirlas ni acotarlas:

- **C1 (D-MEDIA-01; §5).** ffmpeg sale solo de los paquetes oficiales de Debian y corre solo en el contenedor independiente `media-convert` (opción (b) de §5), sin secretos, sin acceso directo a la base de datos y con límites de recursos. La opción (a), ffmpeg dentro de `backend`, no se usa. El cambio de infraestructura es de **clase C** (ADR-048): MEDIA-06a lo declara así.
- **C2 (D-MEDIA-06; §8).** Antes de ejecutar borrados productivos, la purga tiene pruebas y simulaciones. Se respetan las obligaciones legales de conservación. **La purga no se activa sobre datos reales hasta verificar su cobertura legal.** MEDIA-10 se puede construir y probar; activarla sobre datos reales exige esa verificación.
- **C3 (D-MEDIA-08; §1).** La transcripción queda apagada y se decide en un ADR independiente (MEDIA-11, [#1273](https://github.com/PapiCuche/crm-gooddoggy/issues/1273)). Nada de transcripción se construye con este ADR.
- **C4 (D-MEDIA-04; §6).** Las imágenes y los audios en línea, solo exactamente bajo las condiciones de seguridad de §6 (URL firmada de 60 s, controles de acceso, CSP restringida). Ninguna se relaja.
- **C5 (D-MEDIA-10; §3).** Restricciones estrictas de hosts, validación del destino y protección anti-SSRF. Nunca se envía un token a la CDN ni se permite una redirección insegura; §3 (sin redirecciones) sigue vigente.
- **C6 (todas).** Ninguna función multimedia nueva se activa en producción hasta su release autorizado y sus comprobaciones. Eso incluye encender MEDIA-01 en producción (D-MEDIA-04).
- **C7 (D-MEDIA-05; §2).** Los documentos entrantes son solo PDF en el primer corte, con un máximo de 16 MB, con antivirus y validación del tipo real por magic bytes (MEDIA-03).
- **C8 (D-MEDIA-07; §7).** Un contador por organización y ninguna fila de auditoría por vista. La auditoría sigue para las operaciones de seguridad (veredicto infectado o en error, `MEDIA_UNREADABLE`) y para cada lote de la purga.
- **C9 (D-MEDIA-09; §4).** Sin envío de video por WhatsApp en este corte.

**Alcance autorizado ahora:** construir y probar los cortes de §10 que necesitaban este ADR aceptado (MEDIA-04a, MEDIA-04b, MEDIA-06a, MEDIA-06b, MEDIA-07, MEDIA-08 y MEDIA-10) cuando se cierren sus propias dependencias y con C1 a C9. El propietario pidió desbloquear los trabajos de imágenes, documentos, audios y notas de voz que dependen de este ADR; las revisiones y los gates normales siguen igual.

## Fuentes

Leídas el **2026-12-06** salvo donde se indica **2026-12-04** (la investigación de la Línea C).

- [M1] WhatsApp Cloud API, tipos, tamaños y vida de los medios (2026-12-04): https://developers.facebook.com/docs/whatsapp/cloud-api/reference/media
- [M2] WhatsApp Cloud API, mensajes de audio: https://developers.facebook.com/docs/whatsapp/cloud-api/messages/audio-messages
- [M3] WhatsApp, webhook de audio entrante (2026-12-04): https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages/audio/
- [M4] Messenger, envío de mensajes: https://developers.facebook.com/docs/messenger-platform/send-messages/
- [M5] Messenger, Attachment Upload API: https://developers.facebook.com/docs/messenger-platform/send-messages/saving-assets
- [M6] Messenger, webhook `messages`: https://developers.facebook.com/docs/messenger-platform/reference/webhook-events/messages
- [M7] Instagram, Messaging API: https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/messaging-api
- [M8] Instagram, subida de adjuntos: https://developers.facebook.com/documentation/business-messaging/instagram-messaging/features/attachment-upload
- [M9] Instagram, ejemplos de webhooks: https://developers.facebook.com/documentation/instagram-platform/webhooks/examples
- [B1] Chrome 126, MP4 en MediaRecorder (2026-12-04): https://developer.chrome.com/release-notes/126
- [B2] Safari 18.4, MediaRecorder WebM/Opus y Ogg (2026-12-04): https://webkit.org/blog/16574/webkit-features-in-safari-18-4/
- [B3] Firefox sin grabación MP4 (2026-12-04): https://bugzilla.mozilla.org/show_bug.cgi?id=1631143
- [B4] Soporte de Opus (2026-12-04): https://caniuse.com/opus
- [B5] MDN, `MediaRecorder.isTypeSupported()`: https://developer.mozilla.org/en-US/docs/Web/API/MediaRecorder/isTypeSupported_static
- [B6] MDN, `Permissions-Policy: microphone`: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Permissions-Policy/microphone
- [B7] MDN, CSP `media-src`: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/media-src
- [F1] FFmpeg, descarga: https://ffmpeg.org/download.html
- [F2] FFmpeg, protocolos (`protocol_whitelist`, `pipe`): https://ffmpeg.org/ffmpeg-protocols.html
- [F3] Debian trixie, paquete `ffmpeg`: https://packages.debian.org/trixie/ffmpeg
