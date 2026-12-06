# ADR-052: Correo empresarial de Google (Gmail API): un buzón compartido del negocio en una sección «Correo» propia, conectado por OAuth como app interna de Workspace, con solo `gmail.readonly` y `gmail.send`, sincronización por `history.list` y sin IA

- **Status:** Proposed
- **Date:** 2026-12-05
- **Deciders:** propuesto por el programa autónomo (ADR-015) para la decisión del propietario del producto. **No lo decide el programa autónomo:** saca datos de clientes y empleados de un tercero (Google), crea credenciales nuevas y necesita recursos en Google Cloud y en la consola de administración de Google Workspace que solo el propietario puede crear (ADR-015 §3 y §5). Mientras esté `Proposed` no obliga a nada. La aceptación es F12-ACC ([#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299)).
- **Número:** ADR-052 estaba reservado para el correo ([#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298)); ADR-053 (fase 2a de entrega continua) ya tomó el número siguiente.
- **Work items:** F12-00 ([#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298), publicar este ADR como `Proposed`), F12-ACC ([#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299)) y F12-01 a F12-15 (#1300 a #1316), en el anexo «Plan de work items» y en [docs/phases/phase-12.md](../phases/phase-12.md). F12-01 (simulador) y F12-02 (analizador MIME) pueden avanzar antes de la aceptación porque no tocan Google ni datos reales; F12-02 ya está hecho ([#1301](https://github.com/PapiCuche/crm-gooddoggy/issues/1301), PR [#1338](https://github.com/PapiCuche/crm-gooddoggy/pull/1338)).
- **Related:** [ADR-001](ADR-001-multi-tenancy.md), [ADR-002](ADR-002-postgresql-rls.md) (sin excepción nueva), [ADR-007](ADR-007-conversation-assignment.md) (semántica de asignación), [ADR-008](ADR-008-object-storage.md), [ADR-010](ADR-010-messaging-policy.md) (no aplica al correo; ver §1), [ADR-011](ADR-011-observability-and-logs.md), [ADR-012](ADR-012-engineering-runtime-baseline.md) (dependencia nueva `nh3`), [ADR-015](ADR-015-autonomous-delivery-program.md) §3 y §5, [ADR-016](ADR-016-api-list-convention.md), [ADR-018](ADR-018-owner-role-follows-catalog.md), [ADR-019](ADR-019-outbound-email.md) (el correo del sistema no cambia), [ADR-022](ADR-022-secrets-at-rest.md), [ADR-027](ADR-027-external-identity.md) (nunca vincular por correo), [ADR-034](ADR-034-ai-copilot-first.md) (la IA no lee ni envía correo), [ADR-040](ADR-040-social-ingress-key-per-account.md), [ADR-041](ADR-041-local-meta-graph-simulator.md) y [ADR-047](ADR-047-local-ai-provider-simulator.md) (patrón del simulador), [ADR-048](ADR-048-continuous-delivery-policy.md)

## Context

El negocio atiende a clientes también por correo, y hoy ese correo vive fuera del CRM, en Gmail. Nadie ve en el CRM qué correos esperan respuesta, quién los atiende ni con qué cliente u oportunidad tienen que ver. El propietario pide una sección «Correo» con estas vistas:

- Recibidos
- Sin responder
- Asignados a mí
- Enviados
- Borradores
- Configuración de correo

Debe ser un buzón compartido real del negocio. Las condiciones:

- Se conecta **un** buzón de Google elegido por el propietario, por OAuth 2.0.
- Nunca se piden contraseñas de Google.
- No se importan los buzones de los empleados.
- Los tokens van cifrados y nunca llegan al frontend ni a los logs.
- El HTML se sanea y las imágenes remotas no se cargan solas.
- Ninguna IA lee ni envía correo.

### Lo que ya existe y condiciona la decisión (ruta: `backend/`)

- **Correo del sistema.** ADR-019 y `core/mail.py` envían el correo transaccional (invitaciones, MFA, recuperación) por SMTP, en texto plano y a un destinatario. No es un buzón y no recibe nada.
- **El Inbox (`apps.conversations`) es un modelo de chat** con estas invariantes:
  - una conversación abierta por contacto y cuenta;
  - el contacto es obligatorio;
  - mensajes de texto plano de ≤ 4096 caracteres (CHECK `messages_body_ck`) y un adjunto por mensaje;
  - política de mensajería por ventanas de 24 h (ADR-010);
  - ingreso por webhooks firmados.

  WhatsApp, Instagram y Messenger están en producción con ese modelo.
- **El copiloto (ADR-034)** lee `conversations.selectors` para construir su contexto (`apps/ai_agents/context.py`).
- **Piezas reutilizables:**
  - `core.sealed` (AES-256-GCM, una clave por propósito, rotación por job; ADR-022)
  - `core.storage` (ADR-008)
  - `core.antivirus` (ClamAV)
  - `core.http` (allowlist exacta de hosts, descarga en streaming con tope, `never_connected`, y la excepción del simulador local de ADR-041)
  - `core.outbox` y Celery beat
  - `apps.audit`
  - `core.redaction`
  - la verificación MFA reciente (`core/api/step_up.py`)
  - el catálogo de permisos con alcance (`apps/access/catalog.py`, `conversations/scopes.py`)
- **Ya hecho en esta serie: el analizador MIME (F12-02, [#1301](https://github.com/PapiCuche/crm-gooddoggy/issues/1301), PR [#1338](https://github.com/PapiCuche/crm-gooddoggy/pull/1338)).** `backend/apps/mail/mime.py` es puro: solo la biblioteca estándar, sin base de datos, red, Django ni logs. Recibe un mensaje RFC 5322 crudo, siempre hostil, y devuelve una estructura normalizada con topes (mensaje de 50 MiB, texto de 128 KiB, HTML de 512 KiB **sin sanear**, cabeceras, direcciones, partes y anidación acotadas). Nunca lanza: lo que no entiende lo omite y marca `malformed`; lo que pasa de un tope lo corta y marca `truncated`. De los adjuntos solo da metadatos (nombre saneado con `safe_filename`, tipo declarado, tamaño, `content_id`, `inline`): **ningún campo dice si un adjunto es seguro**; el clasificador se movió a F12-06 ([#1307](https://github.com/PapiCuche/crm-gooddoggy/issues/1307)). Las revisiones dejaron pendientes, en sus issues, los puntos de §7 («Lo que queda del analizador»).
- **No hay en el repositorio:**
  - OAuth hacia proveedores (Meta se conecta pegando un token)
  - un saneador de HTML
  - una clasificación de adjuntos peligrosos (va en F12-06)
  - búsqueda de texto en conversaciones

### Lo que dice Google (fuentes oficiales, todas leídas el 2026-12-05)

Cada afirmación lleva su fuente ([S…], lista al final, leídas el **2026-12-05**). Lo que no se pudo comprobar está marcado **SIN VERIFICAR** y no se usa como premisa.

- **Clases de alcance [S1]:** `gmail.readonly`, `gmail.modify`, `gmail.compose`, `gmail.metadata`, `gmail.insert` y `https://mail.google.com/` son **restringidos**; `gmail.send` es **sensible**.
- **Apps externas:** los alcances restringidos exigen la verificación de app OAuth de alcances restringidos [S1] y una evaluación de seguridad anual con el marco CASA [S3].
- **Apps internas:** una app de uso interno, usada solo por personas de la organización de Google Workspace o Cloud Identity, no tiene que completar la verificación OAuth, y no le aplican la pantalla de app no verificada ni el tope de 100 usuarios; puede necesitar la aprobación de un administrador de la organización [S2]. La política de datos de Workspace dice de los requisitos adicionales de los alcances restringidos: «If an app is only used by users within your own organization, then these additional requirements do not apply» [S4].
- **El tipo de usuario Internal** solo existe en proyectos asociados a una organización de Google Cloud y limita la autorización a los miembros de esa organización; quien no lo es recibe el error `org_internal` [S18].
- **Modo «Testing» de una app externa:** las autorizaciones de un usuario de prueba caducan a los 7 días, y con ellas el refresh token [S12][S18].
- **Datos de Gmail e IA:** la política de Workspace prohíbe usar los datos del usuario para crear, entrenar o mejorar un modelo de aprendizaje automático o de IA, salvo un modelo personalizado de ese mismo usuario para la función aprobada [S4].

### Supuesto de partida: Google Workspace y app Internal

Este ADR **supone** que el negocio tiene Google Workspace, que el buzón es un usuario con licencia de esa organización y que el propietario (o un administrador de Workspace) puede crear un proyecto de Google Cloud dentro de la organización y configurar su pantalla de consentimiento como **Internal**. Si alguna de esas tres cosas no se cumple, el diseño de §2 no vale tal cual: lo dice D-F12-02 y, si el propietario elige otra opción, F12-ACC enmienda este ADR antes de cualquier slice que use Google.

## Decision (propuesta)

### 1. Un módulo propio, `apps.mail`, y una sección «Correo» propia

El correo **no** entra en `apps.conversations` como quinta plataforma. Se crea `apps.mail`, con sus tablas, comandos, selectores, API (`/api/v1/mail/...`) y pantallas, y una entrada de navegación «Correo» con el permiso `mail.view`. Reutiliza las piezas de plataforma del contexto, pero no las tablas ni la política del Inbox. El analizador MIME de F12-02 ya vive en ese paquete.

Razones:

1. Las invariantes del Inbox no valen para el correo:
   - hay muchos hilos simultáneos por contacto;
   - hay hilos sin contacto (proveedores, boletines, colegas);
   - los cuerpos son HTML grandes;
   - hay varios adjuntos y destinatarios en copia.
2. Cambiar esas invariantes toca rutas sensibles (clase B, ADR-048 §2.1) que usan canales en producción.
3. Un módulo aparte deja los datos de Gmail **fuera del copiloto por construcción** (§9).
4. El modelo de ingreso es otro: un cursor de historial, no webhooks firmados.

ADR-010 no aplica al correo, que no tiene ventanas, plantillas ni consentimientos por canal. Las reglas de envío del correo son las de §6.

La experiencia sí se comparte: lista, asignación, notas, «Sin responder» y visor de adjuntos reutilizan componentes y textos del Inbox cuando no dependen del canal. Una vista unificada «Todo» queda para después, como unión de solo lectura en el frontend.

`core.mail` (ADR-019) no cambia: el correo del sistema nunca sale por el buzón de Gmail y el buzón nunca envía correo del sistema.

### 2. Un buzón de Google Workspace, conectado por OAuth como app interna

- **Solo Google Workspace en esta serie.** El buzón es un usuario con licencia del Workspace del negocio, por ejemplo `ventas@…`. Un Grupo de Google no es un buzón de usuario y no se conecta.
- **El proyecto de Google Cloud** lo crea el propietario dentro de su organización de Workspace. La pantalla de consentimiento es de tipo **Internal** [S18] y el cliente OAuth es de tipo *Web application*, con una única URI de redirección exacta de producción. Con eso no hace falta la verificación de Google ni la evaluación CASA [S2][S4], y solo cuentas de esa organización pueden conectarse [S18]. **El programa autónomo no crea ningún recurso de Google**: ni proyectos, ni clientes OAuth, ni temas de Pub/Sub, ni cambios en la consola de Workspace.
- **Gmail de consumo (`@gmail.com`) queda fuera de alcance.** Exigiría una de dos cosas:
  - una app externa en modo «Testing», con autorizaciones que caducan a los 7 días, inservible para un buzón vivo [S12][S18];
  - la verificación de alcances restringidos más una evaluación CASA anual [S1][S3].

  Un ADR nuevo puede reabrirlo.
- **Uno por organización.** Como mucho un buzón vivo por organización en esta serie. La dirección es única entre las cuentas vivas de **todas** las organizaciones (lección de ADR-040): un buzón no puede estar conectado en dos organizaciones.
- **Flujo de conexión:**
  - Solo con `mail.manage` y una verificación MFA reciente.
  - El backend genera `state`: aleatorio, de un solo uso, ligado a la sesión, la persona y la organización, y caduca en 10 minutos. Lo guarda en el servidor y redirige a Google con `access_type=offline`, `prompt=consent`, `include_granted_scopes=true` y `login_hint` [S13]. Google recomienda `state` y comprobarlo contra CSRF [S13].
  - PKCE: la guía de apps de servidor web no lo menciona [S13]. **SIN VERIFICAR** que Google lo acepte en ese flujo; F12-03a lo comprueba contra la documentación vigente y lo usa solo si está documentado.
  - El callback lo atiende **solo el backend**. Comprueba `state`, intercambia el código por tokens con `core.http`, comprueba el campo `scope` de la respuesta y rechaza una concesión sin `gmail.readonly`: con el consentimiento granular, la persona puede conceder solo parte de los alcances [S13]. Lee la dirección con `users.getProfile`, nunca de la petición, sella el refresh token y deja la cuenta en `SYNCING_INITIAL`.
  - Se audita `mail.account.connected`.
- **Desconectar:** revoca el token en `https://oauth2.googleapis.com/revoke` [S13], marca la credencial como revocada, detiene la sincronización y aplica la retención de §10. Se audita `mail.account.disconnected`.
- **Domain-wide delegation queda prohibida.** Daría acceso a todos los buzones del dominio, contra la condición de no importar buzones de empleados. También quedan prohibidos IMAP/SMTP con contraseñas de aplicación.

### 3. Alcances mínimos: `gmail.readonly` y `gmail.send`, nada más

| Alcance | Clase [S1] | Para qué | Cuándo se pide |
|---|---|---|---|
| `gmail.readonly` | Restringido | Leer perfil, mensajes, hilos, historial y adjuntos; `users.watch` si llega el push | Al conectar (F12-03a) |
| `gmail.send` | Sensible | Responder, responder a todos, redactar | Con autorización incremental cuando se habilite el envío (F12-07; D-F12-10) |

Nunca se piden:

- `https://mail.google.com/`
- `gmail.modify`
- `gmail.compose`
- `gmail.metadata` (no da el cuerpo y no admite el parámetro de búsqueda `q` [S20])
- `gmail.insert`
- `gmail.settings.*`

Consecuencias:

- **Leído/no leído y borradores son estado del CRM**: no se reflejan en Gmail.
- Si el CRM se ve comprometido, se puede leer y enviar, pero **no borrar ni alterar** el buzón.
- Una concesión sin `gmail.readonly` no conecta. Sin `gmail.send`, el envío se muestra «no autorizado» con el botón «Autorizar envío».
- Si el administrador marca la app como de confianza (*Trusted*), Google no muestra el consentimiento granular y concede todos los alcances pedidos o ninguno [S13]; la comprobación de `scope` se mantiene igual.

### 4. Sincronización por sondeo de `history.list`; Pub/Sub, opcional y después

- **Importación inicial acotada** (D-F12-08, recomendado 90 días). Se usa `messages.list` con `labelIds=INBOX` y, en F12-04, `labelIds=SENT`; SPAM y TRASH nunca se sincronizan. Después, `messages.get(format=raw)`, descargado en streaming con tope. El ritmo se queda por debajo del tope de 6 000 unidades por minuto, usuario y proyecto [S9]: `messages.get` con `format=raw` cuesta 60 unidades y `messages.list` 5 [S9], así que la importación avanza a unas 80 descargas por minuto como mucho. Se guarda el `historyId` más reciente.
- **Sincronización incremental:**
  - Una tarea de beat `mail.sync_due` cada 60 s encola `mail.sync_account` por cuenta activa. Es una `tenant_task` con un candado por cuenta.
  - Llama a `history.list(startHistoryId)`, que cuesta 2 unidades por llamada [S9].
  - Procesa los mensajes añadidos y los cambios de etiqueta INBOX/SENT, y deja de mostrar los borrados.
  - Un `404` significa que `startHistoryId` quedó fuera del historial guardado: hay que hacer una resincronización completa, aquí acotada [S6]. El historial suele durar «at least one week and often longer», pero puede ser menos [S6].
- **Estados de la cuenta:**

  | Estado | Causa |
  |---|---|
  | `SYNCING_INITIAL` | Importación inicial en curso |
  | `ACTIVE` | Sincroniza con normalidad |
  | `RATE_LIMITED` | 429 o 403 de cuota, con backoff exponencial y jitter |
  | `REAUTH_REQUIRED` | `invalid_grant` o `admin_policy_enforced`: revocación, cambio de contraseña con alcances de Gmail, 6 meses sin uso, el tope de 100 refresh tokens por cuenta y cliente, acceso por tiempo caducado, control de sesión del administrador o Gmail restringido por el administrador [S12]; o falta un alcance |
  | `ERROR` | Error con un código |
  | `DISCONNECTED` | Desconectada |

  Cada estado tiene un mensaje en español y una acción en «Configuración de correo», además de un aviso en «Correo». `REAUTH_REQUIRED` avisa al propietario una sola vez (patrón de ADR-045).
- **El tenant sale siempre de la cuenta registrada**, nunca de datos de Google.
- **Push con Pub/Sub (F12-14, solo si el propietario lo decide en D-F12-05):**
  - `users.watch` sobre INBOX y SENT. Google exige llamarlo al menos cada 7 días y recomienda hacerlo a diario [S7].
  - Una suscripción push con un JWT OIDC verificado: firma, `aud`, `iss`, `email` y `email_verified` [S15].
  - Las notificaciones pueden llegar tarde o perderse; Google pide que la app siga funcionando sin ellas y vuelva a `history.list` tras un rato sin avisos [S7]. Por eso el push solo **adelanta** el sondeo y el sondeo se queda.
  - Exige una cuenta de facturación y un endpoint público. El coste de Pub/Sub está **SIN VERIFICAR**: la página de precios [S14] no se pudo leer el 2026-12-05; F12-14 lo comprueba antes de pedir la decisión.

### 5. Modelo de datos

Todo es *tenant-owned*, con FORCE RLS, FKs compuestas, migraciones solo de expansión y UUIDv7.

- **`mail_accounts`**: `email_address` (único entre vivas, global), `status`, `status_detail`, `granted_scopes`, `history_id`, `last_synced_at`, `last_error_at`, `connected_by_user_id`, `version`.
- **`mail_credentials`**: refresh token sellado con `core.sealed` (propósito `mail.oauth_refresh`, dueño `mail_account:<id>`), `last_four` y `revoked_at`. Una viva por cuenta, con `reseal` diario. El token de acceso es de vida corta (`expires_in` [S13]) y solo vive en memoria.
- **`mail_threads`**:
  - `gmail_thread_id` (único por cuenta), `subject`, `snippet`, `participants` (JSONB acotado);
  - `last_message_at`, `last_direction`, `has_attachments`, `is_unread`;
  - asignación (`assigned_user_id`, `assigned_team_id`, `assignment_version`, `assigned_at`);
  - `awaiting_reply_since`, que solo escribe un disparador;
  - `in_inbox`, `in_sent`.
- **`mail_messages`**:
  - `gmail_message_id` (único por cuenta), `rfc_message_id`, `in_reply_to`, `references`;
  - remitente y destinatarios normalizados (CCO solo en salientes), `sent_at`, `direction`;
  - `text_body` (tope 128 KiB) y `html_sanitized` (tope 512 KiB), con las marcas `truncated` y `malformed` que da el analizador;
  - `auto_generated` y `auth_results` (SPF/DKIM/DMARC resumidos, con las reglas de §7);
  - para salientes, `delivery_status` (`QUEUED`, `SENDING`, `SENT`, `FAILED`, `UNKNOWN`) y `queued_by_user_id`.
- **`mail_attachments`**: `filename` saneado, tipo declarado y detectado, `size`, `content_id`, `storage_key`, `scan_status` y `blocked_reason`.
- **`mail_thread_assignments`** (solo inserción), **`mail_notes`**, **`mail_thread_links`** (contacto u oportunidad) y **`mail_drafts`** (por persona, privados).
- **No se guarda el MIME crudo**: se puede volver a pedir a Gmail mientras la cuenta esté conectada.

Los topes de cuerpo son los del analizador de F12-02 (`TEXT_MAX`, `HTML_MAX`); si cambian allí, cambian aquí.

### 6. Envío: responder, responder a todos y redactar

- **Permisos:** `mail.send` con alcance y `gmail.send` concedido.
- **Construcción del mensaje:** se usa `email.message.EmailMessage` (política SMTP) de la biblioteca estándar. El CRM genera su propio `Message-ID`. Las direcciones se validan con RFC 5322 y se rechaza cualquier CR/LF en las cabeceras.
- **Respuestas en el hilo:** llevan `threadId`, `In-Reply-To` y `References` conformes a RFC 2822, y el mismo `Subject` del hilo [S10].
- **Envío:**
  - Se crea `mail_messages` en `QUEUED`, el evento de outbox `mail.message.queued` y la tarea `dispatch_mail`.
  - `dispatch_mail` reclama el mensaje (`SENDING`) y llama a `messages.send` (100 unidades [S9]) fuera de toda transacción.
  - Con éxito, se liquida con el id de Gmail (`SENT`).
  - Un fallo antes de conectar (`core.http.never_connected`) se reintenta.
  - Un fallo ambiguo **no se reenvía nunca a ciegas**: se concilia buscando nuestro `Message-ID` en SENT (`rfc822msgid:`). Si no aparece en el plazo, queda `UNKNOWN` para una persona.
- **Topes:**
  - 100 destinatarios por mensaje, por debajo de los 500 de la Gmail API [S9][S17];
  - un tope diario por cuenta por debajo del límite de envío de Workspace: 2 000 mensajes al día por usuario, 500 en cuentas de prueba [S17];
  - 25 MB de adjuntos por mensaje.

Ningún envío sale sin una persona que pulse «Enviar». No hay envíos programados, masivos ni automáticos en esta serie.

### 7. Lectura segura: HTML saneado, imágenes remotas bloqueadas, adjuntos analizados y autenticación del remitente

- **El analizador** es el de F12-02: todo mensaje pasa por `apps.mail.mime.parse` antes de guardarse; nunca se interpreta el MIME en otro sitio.
- **HTML:**
  - El analizador lo entrega sin sanear. Se sanea en el backend (F12-05) con `nh3` (dependencia nueva, revisión según ADR-012) y una lista blanca: sin `script`, `style` con URLs, formularios, `iframe`, `object` ni `on*`, y con `href` solo `http`, `https` o `mailto` y `rel="noopener noreferrer"`.
  - Se muestra en un `<iframe sandbox>` sin `allow-scripts` ni `allow-same-origin`, siempre con la alternativa de texto plano. La CSP actual no se relaja.
- **Imágenes:**
  - Las remotas no se cargan nunca en esta serie; un aviso «Imágenes remotas bloqueadas» lo indica. Cargarlas requiere un proxy y un ADR propio.
  - Las incrustadas `cid:` se sirven desde el almacenamiento, solo si están limpias.
- **Adjuntos entrantes (F12-06, [#1307](https://github.com/PapiCuche/crm-gooddoggy/issues/1307)):**
  - Se descargan con `attachments.get` en streaming con tope y van al almacenamiento.
  - Un clasificador decide `ALLOWED`, `BLOCKED(motivo)` o `UNSCANNABLE` por bytes mágicos, extensión del nombre saneado y tipo declarado: basta que uno lo delate. Bloquea al menos ejecutables y scripts, imágenes de disco, Office con macros y contenido activo (HTML, SVG). La lista mínima, sus pruebas y los huecos que encontró la revisión de F12-02 están en #1307; F12-06 la completa.
  - Los comprimidos, incluido OOXML, quedan `UNSCANNABLE` hasta que F12-06 los abra con un límite; un zip que no se puede inspeccionar entero tampoco pasa a `ALLOWED`.
  - ClamAV los analiza y solo se sirven en `CLEAN`, siempre como `Content-Disposition: attachment` y con URL firmada de 60 s.
  - Si ClamAV no está disponible, el adjunto queda `PENDING` y no se sirve.
- **Adjuntos salientes:** pasan por una lista blanca (D-F12-07), detección por bytes mágicos, tope y análisis antes de encolar.
- **Suplantación y autenticación del remitente:**
  - Se muestra siempre la dirección real del remitente, nunca solo un nombre visible que parezca una dirección (F12-03c).
  - `auth_results` se toma **solo** de la cabecera `Authentication-Results` más alta cuyo `authserv-id` es el de Gmail (`mx.google.com`), porque Gmail antepone la suya y las de debajo las puede escribir cualquiera. De ella: un método solo cuenta al principio de su cláusula; SPF y DMARC, el primer resultado; DKIM, basta una firma válida; comillas o comentarios sin cerrar, o cualquier duda, dan `none`. Así lo hace ya el analizador.
  - **Riesgo conocido:** si Gmail no añadió su cabecera (correo interno o importado), una escrita por el remitente queda como la más alta y se le creería. La ingesta (F12-03b, [#1303](https://github.com/PapiCuche/crm-gooddoggy/issues/1303)) lo impide antes de guardar `auth_results`.
  - Si SPF, DKIM o DMARC fallan, se muestra un aviso.
- **Lo que queda del analizador** (de sus revisiones; no es nueva decisión, son pendientes en sus issues):
  - en F12-03b (#1303): el coste de memoria de una cabecera enorme dentro de una parte o de un `message/rfc822`, bajar `RAW_MAX` o el tope de descarga, la decodificación de las partes sin codificar de una cabecera que mezcla palabras codificadas, quitar los caracteres de formato (categoría Cf) y convertir U+2028/2029 en espacios, y la cabecera de autenticación ausente;
  - en F12-06 (#1307): la inspección de zip, las listas de bloqueo completas, los falsos cortes por líneas `--` o por la palabra «boundary», los falsos positivos y negativos de `is_auto_generated`, listar un `message/rfc822` como adjunto en vez de descender, y marcar `malformed` ante defectos de base64.

### 8. Permisos, visibilidad y asignación

- **Permisos nuevos en el catálogo:**
  - `mail.view` (con alcance)
  - `mail.send` (con alcance)
  - `mail.note` (con alcance)
  - `mail.assign`
  - `mail.manage` (sensible, con MFA)
- **Plantillas:**
  - Owner: todo.
  - Administrador: todo.
  - Supervisor: `view`, `send` y `note` en `TEAM`, más `assign`.
  - Vendedor: `view`, `send` y `note` en `OWN`.
- **Organizaciones que ya existen:** según ADR-018, solo el rol Owner los recibe; el propietario los concede a los demás roles.
- **Visibilidad (D-F12-06):** `OWN` ve los hilos asignados a la persona; `TEAM` añade los de sus equipos y los no asignados; `ORGANIZATION` lo ve todo.
- **Asignación:** misma semántica que ADR-007. El estado vive en el hilo, el historial (`mail_thread_assignments`) es de solo inserción y hay un único punto de escritura. Es independiente de la asignación del Inbox.
- **Vínculos y notas:**
  - Los vínculos a contactos y oportunidades son **sugerencias** por coincidencia exacta con `primary_email`, y una persona las confirma. Nunca se vincula ni se crea un contacto solo por el `From` (ADR-027 §3).
  - Las notas internas nunca se sincronizan ni se envían.

### 9. Sin IA sobre el correo

En esta serie ningún modelo lee ni envía correo:

- Un contrato `forbidden` de import-linter impide que `apps.ai_*` importe `apps.mail` (F12-03a).
- El contexto del copiloto no cambia.
- Nada de Gmail se usa para crear, entrenar ni mejorar modelos: lo prohíbe la política de datos de Workspace [S4].

Cualquier uso futuro (resúmenes, sugerencias de respuesta) necesita un ADR nuevo que lo contraste con [S4] y [S5], y un aviso de privacidad actualizado.

### 10. Retención, privacidad y auditoría

- **Al desconectar (D-F12-09, recomendado):** los datos quedan en solo lectura durante 30 días. Después hay una purga auditada de cuerpos y adjuntos; los vínculos y las notas se conservan con el asunto y las fechas.
- **Logs:** nunca llevan cuerpos, asuntos, fragmentos, cabeceras ni tokens. Las direcciones van con `[EMAIL]` y las claves nuevas entran en `core.redaction`.
- **Auditoría de:**
  - conectar, desconectar y reconectar;
  - autorizar el envío;
  - enviar;
  - asignar;
  - vincular;
  - descargar un adjunto;
  - purgar.
- **Aviso de privacidad:** la política de datos de Google pide una política de privacidad publicada que documente cómo la app trata los datos del usuario, y limitar su uso a lo declarado allí [S5]; las reglas de *Limited Use* están en [S4] y [S5]. Se actualiza `docs/legal` con el tratamiento del buzón y el cumplimiento de *Limited Use*, y el propietario aprueba el texto (D-F12-12).

### 11. Desarrollo y pruebas sin Google: simulador local

Siguiendo ADR-041 y ADR-047, `backend/tests/gmail_sim/` (F12-01) imita lo siguiente:

- La pantalla de consentimiento (`/o/oauth2/v2/auth`), `/token` y `/revoke`, con concesión total, parcial, denegación e `invalid_grant`.
- La Gmail API usada: `getProfile`, `messages.list`, `messages.get`, `history.list` (incluido el 404), `attachments.get` y `messages.send` (incluido el fallo ambiguo).
- Un buzón de fixtures sintéticas.

`GMAIL_SIMULATOR_URL` solo lo leen los settings `local`; `production`, `migrate` y `test` no arrancan con ella. La excepción de `core.http` (`_simulated`) se amplía a los hosts de Google con la misma política de ADR-041. CI usa el simulador o dobles; ningún job de CI llama a Google.

### 12. Interruptor

`MAIL_GMAIL_ENABLED` está apagado por omisión. Con él apagado:

- No se muestra «Conectar».
- No corre la sincronización.
- No se envía nada.

Encenderlo en producción es una operación del propietario (clase C de ADR-048), junto con `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI` y los hosts `oauth2.googleapis.com` y `gmail.googleapis.com` en `HTTP_ALLOWED_HOSTS`. Ningún identificador de cliente, secreto, dirección real ni nombre de proyecto de Google entra al repositorio, que es público.

## Alternatives considered

1. **El correo como quinta plataforma del Inbox.** Rechazada (§1): rompe invariantes del modelo de chat en producción y metería los datos de Gmail en el contexto de la IA.
2. **Domain-wide delegation con una cuenta de servicio.** Rechazada: da acceso a todos los buzones del dominio, y una clave filtrada expone a toda la organización.
3. **IMAP/SMTP con contraseña de aplicación.** Rechazada: pide una contraseña de Google y no tiene cursor de historial ni ids de hilo.
4. **`gmail.modify` para reflejar leído y archivado en Gmail.** Rechazada por ahora: es más poder (modificar y enviar a la papelera) del que necesita un buzón de equipo, y también es restringido [S1].
5. **Pub/Sub desde el primer corte.** Aplazada: añade facturación, un endpoint público y la verificación de JWT, y el sondeo sigue siendo necesario como respaldo [S7].
6. **App externa verificada con CASA para admitir `@gmail.com`.** Aplazada: verificación de alcances restringidos y evaluación anual [S1][S3] sin necesidad actual. Haría falta si el CRM se vende a otras organizaciones (E20).
7. **API unificada de un tercero (tipo Nylas).** Rechazada: un encargado más con todo el correo del negocio, con su coste y su contrato.

## Consequences

- Hay un módulo nuevo con tablas y permisos propios, sin cambios en el esquema ni en la política del Inbox.
- La experiencia se parece al Inbox, pero el código de dominio es independiente: dos asignaciones y dos «Sin responder». Si mañana se quieren reglas de ADR-049 sobre el correo, será una regla nueva.
- Solo funciona con el Workspace del propietario. Vender el CRM a terceros con su Gmail exigiría verificación y CASA.
- Con solo lectura más envío, no se puede borrar, archivar ni marcar en Gmail desde el CRM, y lo que se lee en el CRM no aparece como leído en Gmail.
- La latencia de llegada es de hasta unos 60 s con el sondeo.
- La importación inicial es lenta a propósito (unas 80 descargas por minuto, §4): 90 días de un buzón con mucho tráfico pueden tardar horas.
- Se añade la dependencia `nh3` en el backend.
- `core.http` gana un segundo simulador.

## Security implications

- **Credenciales:**
  - Un secreto nuevo de despliegue (`GOOGLE_OAUTH_CLIENT_SECRET`).
  - Un refresh token por buzón, sellado con KEK y rotado con `reseal`.
  - Los tokens nunca van en URLs, respuestas de la API, logs ni Sentry.
- **Superficie nueva:**
  - El callback de OAuth: autenticado, con `state` de un solo uso, MFA reciente y redirección exacta.
  - Dos hosts de salida en la allowlist.
  - Ningún endpoint público nuevo mientras no haya push.
- **Contenido no confiable:** HTML (saneado y aislado), adjuntos (clasificador, ClamAV y bloqueo) y cabeceras (con topes y decodificación segura). El analizador MIME ya se prueba con un corpus hostil (F12-02); sus pendientes conocidos están en §7.
- **Autenticación del remitente:** solo cuenta la cabecera de Gmail; el caso sin cabecera de Gmail se cierra en F12-03b antes de mostrar resultados (§7).
- **Tenancy:**
  - RLS con FORCE en todas las tablas.
  - El tenant sale de la cuenta registrada.
  - El buzón es único entre organizaciones.
  - Hay pruebas de aislamiento como `crm_app`.
- **Abuso interno:**
  - Visibilidad con alcance.
  - Envío solo humano, con topes.
  - Auditoría.
  - Desactivar a un miembro corta su acceso.
- **Datos hacia un tercero:** el CRM no envía a Google nada que no sea el correo que una persona manda; ningún dato del buzón sale hacia proveedores de IA (§9).

## Operational implications

- **Beat:** `mail.sync_due` (60 s), `mail.health` (5 min), `mail.reseal` (diaria) y, solo con F12-14, `mail.watch_renew` (diaria).
- **Runbook** (`docs/runbooks/gmail-mailbox.md`, en F12-15):
  - crear el proyecto dentro de la organización y la pantalla de consentimiento Internal [S18];
  - activar la Gmail API y crear el cliente web y su URI;
  - Consola de administración → Seguridad → Control de acceso y datos → Controles de API: si Gmail está restringido, marcar como de confianza este ID de cliente («Manage App Access») o activar «Trust internal apps» [S16];
  - conectar, reconectar (cambio de contraseña, 6 meses sin uso) y desconectar [S12];
  - purga;
  - límites de envío [S17].
- **Coste:**
  - El nivel estándar de la Gmail API no tiene coste y nunca genera cargos en la factura de Google Cloud; solo hay cuotas [S9].
  - Sin Pub/Sub no hay coste en Google Cloud.
  - Con Pub/Sub, el coste está **SIN VERIFICAR** (§4).
  - Una licencia de Workspace si el buzón no existe.
  - El almacenamiento de adjuntos en el bucket actual.
- **Despliegue:** las PRs de la serie tocan rutas sensibles (clase B) y la activación es clase C (ADR-048). Hace falta el GO del propietario por SHA.

## Decisiones requeridas del propietario

**Abiertas.** Las responde el propietario en F12-ACC ([#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299)); hasta entonces ningún slice usa un proyecto real de Google ni datos reales.

| # | Decisión | Opciones | Recomendación |
|---|---|---|---|
| D-F12-01 | Arquitectura | (A) módulo `apps.mail` y sección «Correo» / (B) correo dentro del Inbox | A |
| D-F12-02 | Qué buzón | Usuario de Workspace existente (p. ej. `ventas@…`) / uno nuevo (+1 licencia) / `@gmail.com` | Usuario de Workspace; `@gmail.com` fuera de alcance |
| D-F12-03 | Google Cloud y OAuth | El propietario (o un administrador de Workspace) crea el proyecto en su organización, el consentimiento **Internal** y el cliente web, y entrega el secreto por el canal de variables de entorno | Sí, con el runbook; el programa no crea recursos de Google |
| D-F12-04 | Consola de administración de Workspace | Revisar los Controles de API; si Gmail está restringido, confiar en este ID de cliente o en las apps internas [S16] | Confiar solo en este ID de cliente |
| D-F12-05 | Tiempo real | (A) sondeo cada 60 s / (B) Pub/Sub push (facturación y endpoint público) | A; B solo si 60 s no bastan |
| D-F12-06 | Visibilidad del vendedor | Solo asignados a él / + su equipo / + no asignados (como el Inbox) | Asignados a él; los no asignados, para Supervisor y Administrador |
| D-F12-07 | Adjuntos salientes | pdf e imágenes / + Office sin macros, csv y txt / + zip | pdf, imágenes, docx, xlsx, pptx, csv y txt; ≤ 25 MB |
| D-F12-08 | Ventana de importación inicial | 30 / 90 / 365 días | 90 días de Recibidos y Enviados |
| D-F12-09 | Al desconectar | Solo lectura 30 días y purga / purga inmediata / conservar | Solo lectura 30 días y purga auditada |
| D-F12-10 | Momento de los alcances | Lectura al conectar y envío después (incremental) / ambos al conectar | Incremental |
| D-F12-11 | IA sobre el correo | Ninguna / con un ADR futuro | Ninguna en esta serie |
| D-F12-12 | Aviso de privacidad | Aprobar el texto (tratamiento del buzón y *Limited Use*) | Aprobar en F12-15 |
| D-F12-13 | Release y numeración | Serie F12, `phase:f12`, release propia (`release:correo`) / dentro de R3 | Release propia después de R1 |

## Anexo: plan de work items

Orientativo. Solo F12-00, F12-01 y F12-02 pueden empezar antes de la aceptación: no usan un proyecto real de Google, solo el simulador local o fixtures. Los demás están en `status:blocked` hasta F12-ACC. El tamaño es una estimación en líneas relevantes (tope de `.github/scripts/pr_governance.py`: 800). El estado vivo de cada uno está en su issue y en [docs/phases/phase-12.md](../phases/phase-12.md).

| ID | Issue | Objetivo en una línea | Depende de | Tamaño estimado |
| --- | --- | --- | --- | --- |
| F12-00 | [#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298) | Publicar este ADR (Proposed) y `docs/phases/phase-12.md` | — | docs |
| F12-ACC | [#1299](https://github.com/PapiCuche/crm-gooddoggy/issues/1299) | Aceptación del propietario y checklist de Google | F12-00 | — |
| F12-01 | [#1300](https://github.com/PapiCuche/crm-gooddoggy/issues/1300) | Simulador local de Gmail y OAuth de Google | — | ~650 |
| F12-02 | [#1301](https://github.com/PapiCuche/crm-gooddoggy/issues/1301) | Analizador MIME puro con corpus hostil (hecho, PR #1338) | — | ~600 |
| F12-03a | [#1302](https://github.com/PapiCuche/crm-gooddoggy/issues/1302) | Base de `apps.mail` y conexión/desconexión por OAuth (API) | F12-ACC, F12-01 | ~750 |
| F12-03b | [#1303](https://github.com/PapiCuche/crm-gooddoggy/issues/1303) | Importación inicial acotada y API de «Recibidos» | F12-03a, F12-02 | ~650 |
| F12-03c | [#1304](https://github.com/PapiCuche/crm-gooddoggy/issues/1304) | Sección «Correo»: «Recibidos» y «Configuración de correo» (cierra el primer corte) | F12-03b | ~700 |
| F12-04 | [#1305](https://github.com/PapiCuche/crm-gooddoggy/issues/1305) | Sincronización incremental, «Enviados», estados de error y reconexión | F12-03b | ~750 |
| F12-05 | [#1306](https://github.com/PapiCuche/crm-gooddoggy/issues/1306) | Hilo, HTML saneado, imágenes remotas bloqueadas, leído y búsqueda | F12-04, F12-02 | ~800 |
| F12-06 | [#1307](https://github.com/PapiCuche/crm-gooddoggy/issues/1307) | Adjuntos entrantes: clasificador, antivirus, bloqueo y descarga segura | F12-05 | ~650 |
| F12-07 | [#1308](https://github.com/PapiCuche/crm-gooddoggy/issues/1308) | Responder y responder a todos | F12-05 | ~800 |
| F12-08 | [#1309](https://github.com/PapiCuche/crm-gooddoggy/issues/1309) | Redactar y «Borradores» | F12-07 | ~600 |
| F12-09 | [#1310](https://github.com/PapiCuche/crm-gooddoggy/issues/1310) | Adjuntos salientes | F12-07, F12-06 | ~600 |
| F12-10 | [#1311](https://github.com/PapiCuche/crm-gooddoggy/issues/1311) | Asignación y «Asignados a mí» | F12-03c | ~700 |
| F12-11 | [#1312](https://github.com/PapiCuche/crm-gooddoggy/issues/1312) | Notas internas | F12-05 | ~400 |
| F12-12 | [#1313](https://github.com/PapiCuche/crm-gooddoggy/issues/1313) | Vínculos a contactos y oportunidades | F12-05 | ~650 |
| F12-13 | [#1314](https://github.com/PapiCuche/crm-gooddoggy/issues/1314) | «Sin responder» | F12-04, F12-10 | ~550 |
| F12-14 | [#1315](https://github.com/PapiCuche/crm-gooddoggy/issues/1315) | Push con Pub/Sub (opcional, D-F12-05) | F12-04 | ~650 |
| F12-15 | [#1316](https://github.com/PapiCuche/crm-gooddoggy/issues/1316) | Retención al desconectar, runbook, aviso de privacidad y E2E (cierra la serie) | todos | ~600 |

## Referencias

Fuentes oficiales de Google, todas leídas el **2026-12-05**. La numeración sigue la del borrador, que citan los issues de la serie; los huecos son fuentes que no hicieron falta.

- [S1] Gmail API, *Choose Gmail API scopes*: https://developers.google.com/workspace/gmail/api/auth/scopes
- [S2] Google Cloud Help, *When is verification not needed*: https://support.google.com/cloud/answer/13464323
- [S3] Google Cloud Help, *Security assessment*: https://support.google.com/cloud/answer/13465431
- [S4] *Google Workspace API User Data and Developer Policy*: https://developers.google.com/workspace/workspace-api-user-data-developer-policy
- [S5] *Google API Services User Data Policy*: https://developers.google.com/terms/api-services-user-data-policy
- [S6] Gmail API, *Synchronize clients with Gmail*: https://developers.google.com/workspace/gmail/api/guides/sync
- [S7] Gmail API, *Push notifications*: https://developers.google.com/workspace/gmail/api/guides/push
- [S9] Gmail API, *Usage limits*: https://developers.google.com/workspace/gmail/api/reference/quota
- [S10] Gmail API, *Manage threads*: https://developers.google.com/workspace/gmail/api/guides/threads
- [S12] Google Identity, *Using OAuth 2.0 to access Google APIs* (refresh token expiration): https://developers.google.com/identity/protocols/oauth2
- [S13] Google Identity, *Using OAuth 2.0 for web server applications*: https://developers.google.com/identity/protocols/oauth2/web-server
- [S14] *Pub/Sub pricing*: https://cloud.google.com/pubsub/pricing (no se pudo leer el contenido el 2026-12-05; lo que depende de ella está **SIN VERIFICAR**)
- [S15] Pub/Sub, *Authenticate push subscriptions*: https://docs.cloud.google.com/pubsub/docs/authenticate-push-subscriptions
- [S16] Google Workspace Admin Help, *Control which apps access Google Workspace data*: https://knowledge.workspace.google.com/admin/apps/control-which-apps-access-google-workspace-data
- [S17] Google Workspace Admin Help, *Gmail sending limits in Google Workspace*: https://knowledge.workspace.google.com/admin/gmail/gmail-sending-limits-in-google-workspace
- [S18] Google Cloud Help, *Manage app audience* (tipo de usuario Internal/External y modo «Testing»): https://support.google.com/cloud/answer/15549945
- [S20] Gmail API, `users.messages.list`: https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list
