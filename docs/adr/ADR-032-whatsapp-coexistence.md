# ADR-032: Coexistencia de la app WhatsApp Business con la Cloud API (un solo número en el teléfono y en Good Doggy)

- **Status:** Accepted (2026-12-05, decisión del propietario registrada en [#739](https://github.com/PapiCuche/crm-gooddoggy/issues/739): acepta este ADR tal como está en `main` 0324329, con D-COEX-01 a D-COEX-10 según el paquete del 2026-12-04 y dos enmiendas, E1 en D-COEX-01 y E2 en D-COEX-02. Autoriza construir #740 a #747 contra el simulador. **No autoriza conectar el número de la tienda:** eso necesita la firma del propietario en [#748](https://github.com/PapiCuche/crm-gooddoggy/issues/748). No es un GO de despliegue. Registro y enmiendas en «Registro de decisiones del propietario (2026-12-05)»)
- **Date:** 2026-11-13
- **Deciders:** propuesto por el programa autónomo (ADR-015 §5) para la decisión del propietario. Mientras esté `Proposed` no obliga al código y ningún work item de coexistencia empieza (todos dependen del issue de aceptación, F7-13b, #739). Las preguntas que necesitan respuesta del propietario están en §13. **Aceptado por el propietario el 2026-12-05** ([#739](https://github.com/PapiCuche/crm-gooddoggy/issues/739)): ya no está `Proposed` y los work items F7-13c a F7-13j pueden empezar contra el simulador; el número de la tienda sigue sin conectarse hasta la firma del propietario en [#748](https://github.com/PapiCuche/crm-gooddoggy/issues/748).
- **Work items:** F7-13a #738 (archiva este ADR), F7-13b #739 (aceptación), F7-13c #740, F7-13d #741, F7-13e #742, F7-13f #743, F7-13g #744, F7-13h #745, F7-13i #746, F7-13j #747, F7-13k #748.
- **Related:** ADR-001, ADR-002 §3.3, ADR-003, ADR-008, ADR-010, ADR-011, ADR-012 §6–7, ADR-015, ADR-022, ADR-029 (todo el canal; responde a su D-F7-02 y mantiene D-F7-01), `docs/architecture/tenancy-context.md` §5, `docs/architecture/security-boundaries.md` B1, [phase-7.md](../phases/phase-7.md)

## Context

El propietario quiere **un solo número** para la tienda, usado a la vez en la **app WhatsApp Business del teléfono** y en **Good Doggy CRM**:

- En la app del teléfono se quedan los estados, las llamadas y las respuestas manuales que alguien quiera dar desde ahí.
- En Good Doggy se gestionan las conversaciones, los vendedores, la IA y las campañas.
- La conexión se hace con el **Embedded Signup** de Meta en su modo de coexistencia, después de comprobar los requisitos y permisos oficiales.
- Los mensajes y eventos compatibles se sincronizan **sin duplicados**.
- Se respetan la arquitectura, la seguridad, el aislamiento entre organizaciones y las políticas de mensajería.
- **Kommo no se integra**: ya no se usa.
- **El número de producción no se activa nunca sin la autorización expresa del propietario.**

ADR-029 (Proposed) deja sus preguntas abiertas en [phase-7.md](../phases/phase-7.md) (§14), y allí la decisión D-F7-02 plantea la coexistencia como opción («coexistir con la app de WhatsApp Business si Meta lo permite para ese número») y recomienda un número nuevo para el piloto. Este ADR estudia esa opción con la documentación oficial vigente y propone cómo encajarla sin cambiar el dominio.

### Lo que ya existe y este ADR no cambia

| Pieza | Dónde | Estado |
| --- | --- | --- |
| Cuenta de canal `WHATSAPP` (`external_account_id` = `phone_number_id`, `external_parent_id` = WABA, inmutables), credencial cifrada (ADR-022), conectar con token pegado y rotar con MFA reciente; desconectar con `channels.manage` | `apps.conversations.accounts`, `credentials`, F7-02a…e | Construido |
| Webhook `POST /webhooks/meta/`: firma sobre el cuerpo crudo, tope de cuerpo `BODY_MAX` = 3 MiB, 5000 ítems y 8 MiB por ítem (F7-11b), esquema estricto, una fila de `webhook_ingress` por ítem con clave de deduplicación | `meta_webhook.py`, `ingress.py`, F7-03a…c | Construido |
| Enrutado del tenant por `resolve_channel_account('WHATSAPP', phone_number_id)` (`SECURITY DEFINER`) y cruce obligatorio `entry.id == external_parent_id` | `ingress.route`, F7-03c | Construido |
| Hoy, todo campo distinto de `messages` se guarda como ítem `other` sin número y queda `IGNORED` (`NO_NUMBER`) con el payload vaciado | `meta_webhook._change`, `ingress.route` | Construido: con coexistencia, los ecos y el historial **se perderían en silencio** si se activara hoy |
| Mensajes entrantes de texto, no soportados y medios; contacto por teléfono E.164 con `pg_advisory_xact_lock`, sin índice único; tope de contactos nuevos por minuto | `inbound.py`, F7-04a/b, F7-09a | Construido |
| Un mensaje entrante sin `from` (un cliente que llega solo con su BSUID) se cierra `IGNORED` con `BAD_PHONE`, el mismo código que un teléfono mal formado: sin contacto, sin mensaje, con el payload vaciado y sin registro propio | `inbound.receive`, `ingress.route` | Construido; medirlo por separado es F7-14 (#749) |
| `messages`: `direction`, `sender_type` (`CONTACT`, `USER`, `AI_AGENT`, `SYSTEM`), `external_message_id` único por (organización, cuenta), `provider_timestamp`, `delivery_status` obligatorio en lo saliente y que solo avanza; `messages_unsupported_ck` deja `UNSUPPORTED`, `AUDIO` y `VIDEO` solo para lo entrante (`INBOUND_ONLY`); `messages_file_ck` exige `file_id` en una `IMAGE` saliente y en todo `DOCUMENT`; `MEDIA_KINDS` (adjuntos que se descargan) excluye los documentos hasta que haya antivirus | `models.Message` | Construido |
| Política (`policy.evaluate`): ventana anclada en `last_inbound_at`, contacto bloqueado, baja (`CONSENT_REVOKED` solo para lo proactivo) | F7-05a, F7-08b | Construido |
| Consentimientos con historial inmutable y palabras de baja/alta | `apps.contacts.consents`, F7-08a/b | Construido |
| Estados de entrega por webhook; un estado de un mensaje desconocido queda `IGNORED` tras tres intentos («un número que también se usa desde la app del teléfono recibe estados de mensajes que el CRM no envió», ADR-029 §8) | F7-06a | Construido |
| Simulador de Meta (webhooks firmados y Graph API falsa), versión de fixtures `v23.0` | `backend/tests/meta_sim`, F7-01 | Construido |
| CSP estricta por nonce (`frame-src 'none'`, `connect-src 'self'`) y `Cross-Origin-Opener-Policy: same-origin` en todo el frontend | `frontend/src/lib/csp.ts`, `frontend/next.config.ts` | Construido |

### Lo que dice Meta (fuentes primarias, leídas el 2026-11-13)

Cada afirmación lleva su fuente. Lo que no se pudo comprobar está marcado **SIN VERIFICAR** y no se usa como premisa sin una prueba con una app de pruebas.

**Alta (onboarding) por Embedded Signup.** [S1]

- La coexistencia se llama «onboarding de usuarios de la app WhatsApp Business». Requisitos: la app del teléfono en la versión **2.24.17 o superior**; quien integra «ya debe ser **Solution Partner o Tech Provider**»; saber usar la Cloud API; un webhook capaz de recibir los eventos; y usar Embedded Signup con registro de la sesión. [S1]
- Se activa con `featureType: "whatsapp_business_app_onboarding"` en `extras` y `sessionInfoVersion: "3"`. En la v5 viene activado por omisión (se desactiva con `features: [{name: "whatsapp_business_app_onboarding", enabled: false}]`). Al terminar llega el evento `FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING` (tipo `WA_EMBEDDED_SIGNUP`) con `data.waba_id`. [S1] [S5]
- **No se registra el número** (ya está registrado en la app): se sigue el alta normal de Tech Provider saltando el paso `register`. [S1]
- Embedded Signup usa **Facebook Login for Business** y el **SDK de JavaScript** (`https://connect.facebook.net/en_US/sdk.js`), con un `config_id`; el dominio de la página debe estar en «Allowed domains» y «Valid OAuth redirect URIs» y tener **HTTPS** con certificado válido. El código intercambiable dura **30 segundos**. El ejemplo oficial filtra los mensajes con `event.origin.endsWith('facebook.com')`. [S5]
- **Las versiones v2 y v3 de Embedded Signup quedaron obsoletas el 15 de octubre de 2026**; hay que usar la v4 (la página de coexistencia ya menciona la v5). [S3] [S5]
- Tras el flujo (servidor a servidor): intercambiar el código por el **token de negocio** con `GET /oauth/access_token` (`client_id`, `client_secret`, `code`); suscribir la app al WABA con `POST /<WABA_ID>/subscribed_apps`; registrar el número (no en coexistencia); el cliente añade un método de pago en WhatsApp Manager. «Haz todas estas peticiones de servidor a servidor». [S4]
- Comprobación opcional: `GET /<PHONE_NUMBER_ID>?fields=is_on_biz_app,platform_type` → `is_on_biz_app: true` y `platform_type: "CLOUD_API"`. [S1]

**Sincronizaciones de una sola vez.** [S1]

- Contactos: `POST /<PHONE_NUMBER_ID>/smb_app_data` con `"sync_type": "smb_app_state_sync"`. Historial: el mismo endpoint con `"sync_type": "history"`.
- **Las dos deben hacerse dentro de las 24 horas siguientes al alta**; si no, el negocio tiene que desconectarse y repetir el flujo. **Cada una solo puede ejecutarse una vez.**
- Si el negocio no acepta compartir el historial, llega un webhook `history` con el error `2593109`.
- Se recomienda que el negocio tenga la app abierta durante la sincronización.

**Webhooks que añade la coexistencia.** `messages` exige `whatsapp_business_messaging`; los cuatro campos nuevos exigen `whatsapp_business_management` (inferido: [S10] asigna ese permiso a «todos los demás webhooks» sin nombrarlos uno por uno). Los cuerpos pueden medir **hasta 3 MB**; Meta reintenta **hasta 7 días** y puede duplicar. [S10]

| Campo | Qué trae | Forma | Fuente |
| --- | --- | --- | --- |
| `smb_message_echoes` | Mensajes que el negocio envía **desde la app o un dispositivo acompañante** después del alta, y sus ediciones y eliminaciones | `value.message_echoes[]`: `from` (el número del negocio), `to` (opcional), `to_user_id`, `id`, `timestamp`, `type` y el objeto del tipo; `value.contacts[]` con `wa_id` (opcional) y `user_id`. Tipos: `text`, `image`, `video`, `document`, `revoke`, `edit` (con `original_message_id`) | [S6] |
| `history` | Mensajes enviados y recibidos en los **180 días** anteriores al alta, sin grupos | `value.history[]`: `metadata` (`phase` 0/1/2 = día 0–1, 1–90, 90–180; `chunk_order`; `progress`, 100 = terminado) y `threads[]` (`id`, `context` con `wa_id`, `user_id`, `username`) con `messages[]` (`from`, `from_user_id`, `id`, `timestamp`, `type`, objeto del tipo, `history_context.status`: `delivered`, `error`, `pending`, `played`, `read`, `sent`). Sin `to`: si `from` es el número del negocio, lo envió el negocio. Los trozos pueden llegar desordenados (`chunk_order`). «Un solo webhook podría describir miles de mensajes». Los medios **no traen id**; llegan en webhooks aparte y **solo** los de los 14 días previos al alta | [S7] [S1] |
| `smb_app_state_sync` | Contactos de la libreta de la app: los actuales (al pedir la sincronización) y los que el negocio añade, edita o quita después | `value.state_sync[]`: `type: "contact"`, `contact` (`full_name`, `first_name`, `phone_number`, `user_id`, `username`), `action` (`add` también es «editado», o `remove`), `metadata.timestamp` | [S8] |
| `account_update` | Ciclo de vida: `PARTNER_ADDED`, `PARTNER_REMOVED` (con `disconnection_info.reason` e `initiated_by`), `ACCOUNT_OFFBOARDED`, `ACCOUNT_RECONNECTED` | `waba_info.waba_id`, `phone_number` (número visible), sin `metadata.phone_number_id` | [S9] |

**Identidad sin teléfono (BSUID).** Desde abril de 2026 los webhooks traen `user_id` (id del usuario por cartera de negocio, «BSUID»). Con los nombres de usuario de WhatsApp (despliegue gradual en 2026), `wa_id`, `from` o `to` **pueden faltar**: el teléfono solo se incluye si hubo un mensaje o una llamada en los últimos 30 días o si el usuario está en la libreta del negocio. Entonces el BSUID es el único identificador; cambia si el usuario cambia de número. [S13] [S6] [S7] [S8]

**Lo que cambia en el teléfono después del alta.** [S1]

| En la app | Después del alta |
| --- | --- |
| Chats 1:1 | Siguen; se reflejan en ambos sentidos entre la app y la Cloud API. Editar y eliminar, admitidos |
| Contactos | Se pueden sincronizar los que tienen WhatsApp |
| Grupos | No se sincronizan |
| Mensajes temporales | Se **desactivan** en todos los chats 1:1 |
| Ver una vez, ubicación en tiempo real | Se **desactivan** en los chats 1:1 |
| Listas de difusión | Las existentes quedan **de solo lectura**; no se crean nuevas |
| Llamadas de voz y video, herramientas de empresa, perfil, canales | Sin cambio en la app; **no** pasan a la Cloud API |
| Dispositivos acompañantes | Se **desvinculan** todos al hacer el alta; se pueden volver a vincular salvo WhatsApp para Windows y WearOS |

- Rendimiento fijo de **20 mensajes por segundo** para un número en coexistencia. [S1]
- Los mensajes enviados desde la app **siguen siendo gratis** y **no abren, no alargan ni afectan las ventanas** de la Cloud API ni su precio. [S1]
- Desconexión: el negocio la hace en la app (**Ajustes > Cuenta > Business Platform > Desconectar cuenta**); llega `account_update` con `PARTNER_REMOVED`. **No se puede usar la API de desregistro** en un número en coexistencia. Motivos de desconexión del sistema: el teléfono principal inactivo **unos 14 días**, un acompañante inactivo unos 30 días, cambio de número, reinstalación en otro dispositivo, paso a la app de consumo, o una sanción. [S1] [S9]

**Tech Provider.** Exige la **verificación del negocio**, una app de Meta con el caso de uso de WhatsApp, y **App Review** (ajustes de la app, dos videos: un mensaje enviado desde la app y recibido en WhatsApp, y la creación de una plantilla) para obtener **acceso avanzado** a `whatsapp_business_messaging` y `whatsapp_business_management`; sin él, las llamadas a cuentas de otra cartera dan el error `200`. Los clientes añaden una tarjeta. [S2] Con la app en modo Live, en Embedded Signup solo aparecen los permisos aprobados para acceso avanzado. [S3] Embedded Signup pide `whatsapp_business_management`, `whatsapp_business_messaging` y, para el crédito de un Solution Partner, `business_management`. [S3]

**Precios.** Desde el 1 de julio de 2025 Meta cobra por mensaje; la ventana de atención de 24 h se abre con cada mensaje o llamada del usuario; los mensajes de servicio fueron gratis desde el 1 de noviembre de 2024 y vuelven a cobrarse desde el 1 de octubre de 2026, con **1.000 mensajes de servicio entregados gratis al mes** por número; las plantillas de utilidad dentro de la ventana también dejaron de ser gratis el 1 de octubre de 2026. [S11] _Esto matiza ADR-029, que da por gratuitas las respuestas dentro de la ventana: lo revisa F7-12, no este ADR._

**Modelo de cuentas nuevo.** Meta separa «cuenta de WhatsApp» y «cuenta de mensajería»; en coexistencia **convierte el WABA existente** en una cuenta de mensajería compatible. Fase 1 (2.º semestre de 2026): sin cambios de código, `waba_id` pasa a ser el id de la cuenta de mensajería. Fase 3 (1.er semestre de 2028): las API que usan el `phone_number_id` en la ruta pasarán a usar el id de la cuenta de WhatsApp. [S12]

**SIN VERIFICAR** (no se usa como premisa):

1. Países o regiones donde la coexistencia no está disponible. La página oficial no lista ninguno; guías de terceros antiguas excluían la UE, el Reino Unido y otros, y una de 2026 dice que se levantaron. Hay que confirmarlo para **el país del número de la tienda** en el propio flujo.
2. Un tiempo mínimo de uso previo del número en la app (terceros dicen 7 días; Meta no lo dice).
3. Si un mensaje enviado **por la Cloud API** genera también un `smb_message_echoes` (la referencia solo nombra la app y los acompañantes). El diseño deduplica igual (§4).
4. Si Meta envía `statuses` de los mensajes que el negocio manda desde la app.
5. Si una app cuya **misma cartera** es dueña del WABA puede hacer el alta de coexistencia **sin** ser Tech Provider (con acceso estándar). La página de coexistencia exige Tech Provider o Solution Partner sin excepción.
6. La caducidad del token de negocio que devuelve el intercambio.
7. Los orígenes exactos de `postMessage` del flujo y si el popup necesita `window.opener` (afecta a `Cross-Origin-Opener-Policy`).
8. El cuerpo exacto de `smb_app_data` además de `sync_type` (por ejemplo, `messaging_product`) y su respuesta.
9. Si desde el CRM hay una forma de «desconectar» un número en coexistencia distinta de quitar la suscripción del WABA (`DELETE /<WABA_ID>/subscribed_apps`).
10. La fecha concreta de los nombres de usuario y cuándo dejará de llegar el teléfono en la práctica.

## Decision

### 1. Alcance y principios

1. **Solo vías oficiales**, como ADR-029 §1: Cloud API de Meta, Embedded Signup oficial y la app WhatsApp Business oficial del teléfono. Sin WhatsApp Web, sin bibliotecas no oficiales, **sin Kommo** ni otro CRM intermedio.
2. **La coexistencia es un modo de la misma cuenta de canal**, no una plataforma nueva: `platform = WHATSAPP`, el mismo adaptador, el mismo webhook, el mismo enrutado y la misma política. Columna nueva en `channel_accounts`: `connection_mode` (`CLOUD_API` por omisión | `COEXISTENCE`), fijada al conectar e inmutable como `platform`.
3. **Reparto de funciones** (lo que dice Meta, no una preferencia): llamadas, estados, grupos, listas de difusión y herramientas de empresa se quedan en el teléfono; los chats 1:1 se reflejan en los dos lados.
4. **Nada de lo que se haga en el teléfono pasa por la política del CRM**: ya se envió. El CRM lo registra, lo muestra y avisa si choca con una baja (§6).
5. **Una app de Meta por despliegue** (D-F7-01 de ADR-029) se mantiene: la app del despliegue pasa a ser Tech Provider y la tienda es la cartera que se conecta por Embedded Signup. El app secret sigue solo en el entorno.
6. **Todo se prueba contra el simulador** (ADR-029 §11). Ninguna prueba, ningún CI y ningún desarrollo llama a Meta. **El número de producción solo se conecta con la autorización escrita del propietario** (F7-13k).

### 2. Alta por Embedded Signup en modo coexistencia

**Backend (F7-13d).** Ruta nueva bajo `/api/v1/o/<slug>/channels/whatsapp/embedded-signup/` con `channels.manage`, MFA reciente (D-F7-11), límite de tasa (F7-02e) y CSRF. Recibe `code`, `waba_id`, `phone_number_id`, el tipo de evento (`FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING` o `FINISH`) y las dos elecciones de sincronización (§8, §9). Todo lo del navegador es **dato no confiable**. En un solo comando:

1. Valida formatos (como `connect_whatsapp`) y que el código llegue dentro de su vida (30 s; si no, error claro y se repite el flujo).
2. Intercambia el código por el token **en el servidor**, por `core.http` (allowlist `graph.facebook.com`, sin redirecciones), con `META_APP_ID` y el primer secreto de `META_APP_SECRETS`. La URL lleva el `client_secret` en la query: **ni la URL ni la respuesta se registran nunca**; una prueba lo comprueba sobre los registros, la auditoría y el outbox.
3. Con ese token, lee el número y comprueba que pertenece al WABA (el mismo `graph.phone_number` de F7-02c) y, en coexistencia, que `is_on_biz_app` sea `true` y `platform_type` `CLOUD_API`. Si no cuadra, no guarda nada.
4. Suscribe la app al WABA (`POST /<WABA_ID>/subscribed_apps`).
5. Guarda la cuenta `PENDING` con `connection_mode`, la credencial cifrada (ADR-022, propósito `channel.access_token`) y `coexistence_onboarded_at`. **No llama a `register`** en coexistencia.
6. Encola las sincronizaciones elegidas (§8, §9) en una tarea con su propio estado en la cuenta (`contacts_sync_state`, `history_sync_state`: `NOT_REQUESTED`, `REQUESTED`, `DECLINED`, `IN_PROGRESS`, `COMPLETE`, `EXPIRED`) y plazo de 24 h desde el alta. Cada petición se hace **una sola vez** (Meta no permite más): se marca `REQUESTED` en la base **antes** de llamar, y un fallo ambiguo no se reintenta a ciegas; se muestra para que el propietario decida.
7. Audita `channel.connected` con ids y el modo, nunca con valores. La cuenta pasa a `CONNECTED` con el primer evento firmado, como hoy.

Ajustes nuevos, sin secretos: `META_APP_ID` y `META_EMBEDDED_SIGNUP_CONFIG_ID` (los entrega la API de configuración al frontend; no son `NEXT_PUBLIC_*` ni se compilan). La conexión manual con token pegado (F7-02c) sigue para `CLOUD_API`; **no** sirve para coexistencia.

**Pantalla (F7-13e).** Un botón «Conectar con la app WhatsApp Business» en la pantalla de canales (F7-07b) que:

- Carga el SDK de Meta **solo en esa ruta**, con el nonce de la CSP.
- Excepción de cabeceras **solo para esa ruta** y documentada en `security-boundaries.md` B1: `frame-src` y `connect-src` con los orígenes de Meta que el flujo necesite, y `Cross-Origin-Opener-Policy: same-origin-allow-popups` si se confirma que el popup necesita `window.opener` (SIN VERIFICAR 7). El resto del frontend no cambia.
- Acepta `postMessage` **solo** de una lista exacta de orígenes `https://` de Meta (nunca `endsWith('facebook.com')`, que acepta dominios ajenos), con el tipo `WA_EMBEDDED_SIGNUP`, y envía el código al backend en el acto (vive 30 s).
- Antes de abrir el flujo, muestra lo que cambia en el teléfono (tabla del Context), pide las dos elecciones de sincronización y, si el propietario no ha autorizado conectar un número real (F7-13k), solo permite números de prueba en entornos que no son `production`.

### 3. Webhook: los campos nuevos (F7-13f)

- **Suscripción:** la app se suscribe a `messages`, `smb_message_echoes`, `history`, `smb_app_state_sync` y `account_update`.
- **Tope de cuerpo:** `BODY_MAX` pasa de 1 MiB al máximo documentado (**3 MB**, se usa 3 MiB) y el proxy de producción a un valor algo mayor. Se mantienen la firma antes de parsear, la profundidad y los textos acotados.
- **Ítems y claves** (siempre `INSERT … ON CONFLICT DO NOTHING`):

| Campo | Ítem de `webhook_ingress` | Clave |
| --- | --- | --- |
| `smb_message_echoes` | Uno por eco (`kind = echo`) | `wa:echo:{id}` |
| `history` | **Uno por trozo** (`kind = history`), no por mensaje: un trozo puede traer miles | `wa:history:{phone_number_id}:{phase}:{chunk_order}:{sha256[:32]}` |
| `history` con `errors` (`2593109`) | Uno (`kind = history_declined`) | `wa:history:{phone_number_id}:declined` |
| `smb_app_state_sync` | Uno por contacto y acción (`kind = contact_sync`) | `wa:contact:{user_id}:{action}:{timestamp}` |
| `account_update` | Uno por evento (`kind = account`) | `wa:account_update:{sha256[:32]}` (como hoy) |

- Los límites por lista (`MAX_ROWS`, `MAX_ITEMS`) siguen para los ecos y los contactos. El trozo de historial se valida en su procesador (F7-13j), no en la petición, con su propio tope por trozo.
- **Enrutado:** ecos, historial y contactos traen `metadata.phone_number_id` y usan `resolve_channel_account` con el cruce obligatorio del WABA, igual que `messages`. Además, el procesador exige que la cuenta resuelta tenga `connection_mode = COEXISTENCE`: un eco o un historial para una cuenta `CLOUD_API` queda `IGNORED` y alerta.
- **`account_update` no trae `phone_number_id`.** Se enruta con una función `SECURITY DEFINER` nueva y mínima, `resolve_channel_accounts_by_parent('WHATSAPP', waba_id)` (ADR-002 §3.3: propietario explícito, `search_path` fijo con `pg_temp`, argumentos tipados, solo cuentas vivas, retorno `(organization_id, channel_account_id)` y nada más, como `resolve_channel_account`). Si el WABA aparece en más de una organización, el ítem queda `IGNORED` y alerta (no debería pasar nunca). Conocida la organización, el número visible del evento filtra sus cuentas **dentro de `tenant_scope` de esa organización** (lectura normal con RLS, no en la función), y solo entre las cuentas que devolvió la función.
- **Desconexión desde el teléfono:** `PARTNER_REMOVED` o `ACCOUNT_OFFBOARDED` no desconectan a ciegas (un evento forjado con el secreto robado podría apagar el canal de otra organización): la cuenta pasa a `DEGRADED` con un código nuevo (`APP_DISCONNECTED`), se encola una comprobación de salud y **solo** si la Graph API confirma que el número ya no está en coexistencia o el token ya no vale, pasa a `DISCONNECTED`. `ACCOUNT_RECONNECTED` también se confirma antes de volver a `CONNECTED`. Se avisa a quien tenga `channels.manage`.
- **Desconectar desde el CRM** en coexistencia: deja la cuenta `DISCONNECTED`, **no** llama al desregistro (Meta lo prohíbe) y quita la suscripción del WABA si Meta lo admite (SIN VERIFICAR 9). La pantalla explica que la desconexión real se hace en la app del teléfono.

### 4. Ecos: lo que el negocio envía desde la app (F7-13g y F7-13h)

**Modelo.** Sin tabla nueva. Cambios en `messages` (cada migración con su funcionalidad):

- `sender_type` admite `BUSINESS_APP`: «una persona del negocio desde la app del teléfono», sin usuario del CRM (`sender_user_id` nulo; las restricciones `messages_contact_ck` y `messages_sender_user_ck` lo permiten tal cual). La columna hoy es `varchar(8)` y `BUSINESS_APP` mide 12: la migración la amplía a 16 y amplía `messages_sender_ck`.
- Columna `origin` (`CRM` por omisión | `PHONE_APP` | `HISTORY`): de dónde entró el mensaje al CRM. `CRM` es lo escrito en el CRM o recibido en vivo por `messages`; `PHONE_APP`, un eco; `HISTORY`, la importación (§8).
- `messages_unsupported_ck` se amplía solo para `origin` `PHONE_APP` o `HISTORY`, y `messages_file_ck` solo para `PHONE_APP` (abajo, «Tipos»): lo escrito en el CRM sigue con las reglas de hoy.

**Un eco** se registra como `direction = OUTBOUND`, `sender_type = BUSINESS_APP`, `origin = PHONE_APP`, `external_message_id = id`, `provider_timestamp` = `timestamp` acotado a «ahora», y `delivery_status = SENT` (ya salió; si llegan estados, avanzan por el mismo `advance_delivery`).

**Sin duplicados:**

- La ingesta deduplica por `wa:echo:{id}`; el mensaje, por el índice único `(organization_id, channel_account, external_message_id)`. Un eco repetido o de un mensaje que ya existe (por ejemplo, si la Cloud API también emitiera ecos de sus envíos, SIN VERIFICAR 3) no escribe nada.
- **Carrera con un envío del CRM:** si la cuenta tiene mensajes `SENDING` en esa conversación y el eco trae un id desconocido, el ítem falla de forma transitoria y se reintenta con la espera de ADR-029 §4 (los primeros intentos cubren la carrera, como los estados de F7-06a); después se crea. Así un eco nunca se adelanta a guardar el id de un envío del CRM y rompe el índice único.
- El contacto se busca por el teléfono de `to` / `contacts[].wa_id` con el mismo bloqueo de `inbound.py`. **Si no hay teléfono** (usuario con nombre de usuario, solo `to_user_id`), el eco queda `IGNORED` con el motivo `NO_PHONE` y una métrica, hasta que exista la identidad por BSUID (§12). No se crea un contacto vacío.
- La conversación: la abierta de ese contacto en esa cuenta o, si no hay, una nueva con `open_conversation` (el cliente escribió desde el teléfono a alguien sin hilo en el CRM).

**Política:** un eco **no** pasa por `MessagingPolicyService` (ya se envió), **no** cambia `last_inbound_at` (la ventana sigue anclada en el cliente; Meta confirma que la app no la afecta), **no** dispara palabras de baja ni la IA, y **no** genera notificaciones de mensaje nuevo del cliente. Si el contacto está bloqueado o tiene una baja que alcanza a WhatsApp, el eco se guarda igual, se marca en el chat («enviado desde el teléfono a un cliente dado de baja») y se cuenta en una métrica y en la auditoría con ids: el CRM no puede impedir lo que se hace en el teléfono, pero lo deja a la vista.

**Atribución:** **no** se atribuye a ningún vendedor (ni al asignado): el CRM no sabe quién tenía el teléfono. El chat dice «Enviado desde la app del teléfono». La conversación pasa a `WAITING_CUSTOMER` como con una respuesta del CRM, sin cambiar la asignación (D-COEX-04).

**Tipos (F7-13g):** `text` y los tipos que el corte no entiende. `messages_unsupported_ck` se amplía para admitir `UNSUPPORTED` saliente **solo** con `origin` `PHONE_APP` o `HISTORY` (un vendedor sigue sin poder enviarlo). **(F7-13h):** `image` y `video` con el flujo de descarga de medios de F7-09a (el eco trae el id del medio: adjunto con `external_media_id`, sin `file_id`). Hoy el código lo impide, y F7-13h lo cambia solo para `origin = PHONE_APP`: `messages_file_ck` exige `file_id` en una `IMAGE` saliente (se amplía para admitirla sin `file_id` con ese origen) y `messages_unsupported_ck` deja `VIDEO` solo para lo entrante (se amplía igual). Un `document` del teléfono **no** entra en el primer corte: `messages_file_ck` prohíbe todo `DOCUMENT` sin `file_id` y `MEDIA_KINDS` excluye los documentos hasta que haya antivirus (D-F7-04); el eco se guarda como `UNSUPPORTED` con la etiqueta fija «Documento enviado desde el teléfono» y pasa a ser un documento descargable cuando exista el antivirus. Además, `edit` cambia el cuerpo mostrado de un mensaje `PHONE_APP` y guarda el original en su historial de cambios del propio mensaje; `revoke` lo marca como eliminado (el cuerpo se sustituye por una frase fija) sin borrar la fila. Un `edit` o `revoke` de un mensaje que no es del teléfono o de otra cuenta se ignora con métrica.

> **Nota (F7-13d17, [#1406](https://github.com/PapiCuche/crm-gooddoggy/issues/1406), 2026-12-08):** la regla de la carrera no garantiza que el eco espere al cierre del envío del CRM. Lo deja registrar con el mismo `wamid` en dos casos: si el envío sigue `SENDING` pasados los intentos de la carrera (solo con el barredor de `SENDING` parado), o si el `to` del eco no es una forma del teléfono del contacto. Los dos necesitan además que la Cloud API mande ecos de sus propios envíos (SIN VERIFICAR 3). Desde F7-13d17, el cierre del envío no falla: si el eco ya tiene el id, el envío queda `SENT` sin él, y el id y los estados siguen en el eco: hay dos burbujas. La del CRM se queda en `SENT`, un solo check, salvo que la respuesta del envío dijera entregado. Los estados posteriores y los `edit` y `revoke` del teléfono solo cambian el eco. Las respuestas citadas del cliente no se enlazan hoy con ningún mensaje (la ingesta no lee `context`). Lo que lista o cuenta los salientes ve las dos hasta que se decida #1407. Esta regla no cambia. Queda abierta una **decisión del propietario**: que el eco espere, en cualquier intento, a los envíos de la cuenta reclamados antes de que llegara ([#1407](https://github.com/PapiCuche/crm-gooddoggy/issues/1407)).

### 5. Mensajes entrantes en vivo

Los entrantes de un número en coexistencia siguen llegando por `messages` y se procesan **sin cambios** (F7-04, F7-09a). Si el negocio responde desde el teléfono, el eco aparece en el mismo hilo.

### 6. Consentimiento y baja

- Lo que envía el CRM sigue igual: ventana, bloqueo y baja en el servidor (ADR-010, F7-05a, F7-08b).
- Lo que envía el teléfono **no** se bloquea (no se puede), pero se marca y se cuenta (§4). La pantalla de canales recuerda que las bajas registradas en el CRM **no** se aplican en la app del teléfono.
- Un `STOP` que el cliente escribe llega por `messages` y revoca como hoy, venga de donde venga la conversación.
- Historial: §8 y D-COEX-05.
- Contactos de la libreta: no conceden ningún consentimiento.

### 7. Contactos de la libreta del teléfono (F7-13i)

- Cada `state_sync` `add` busca el contacto por teléfono normalizado con el bloqueo de `inbound.py`. Recomendación (D-COEX-03): **solo** se enriquece o se crea el contacto si ese número tiene o tuvo una conversación en esa cuenta (en vivo o en el historial importado); los demás se ignoran con métrica. Así no entran al CRM los contactos personales que haya en el teléfono del negocio.
- El nombre de la libreta es dato no confiable (se sanea y se acota como el nombre de perfil, ADR-029 §5) y **solo** rellena el nombre si el contacto del CRM no tiene uno escrito por una persona; **nunca** sobrescribe un dato editado en el CRM ni se usa para buscar o fusionar.
- `remove` **nunca** borra un contacto del CRM: se ignora con métrica.
- Sin teléfono (solo `user_id`): `IGNORED` con `NO_PHONE` (§12).
- Origen de un contacto creado así: `IMPORT`.

### 8. Historial (F7-13j)

- **Se pide solo si el propietario lo elige en el alta** (D-COEX-02): son hasta 6 meses de conversaciones de clientes reales, se pide una sola vez y dentro de 24 h.
- Cada trozo se procesa en orden de `chunk_order` dentro de su fase; un trozo que llega antes que el anterior espera (fallo transitorio) hasta un plazo, y después se procesa igual (los mensajes llevan su `timestamp`). `progress` se guarda en la cuenta (`history_sync_state`, porcentaje) y la pantalla lo muestra.
- **Dónde va:** cada hilo importado crea una conversación propia `RESOLVED`, sin asignación, sin SLA, sin IA y sin notificaciones, con sus mensajes `origin = HISTORY` ordenados por `provider_timestamp`. La conversación en vivo del mismo contacto no se toca; el chat enlaza «historial anterior a la conexión».
- **Dirección:** si `from` es el número del negocio, `OUTBOUND` con `sender_type = BUSINESS_APP` y `delivery_status` según `history_context.status` (`sent` → `SENT`; `delivered` → `DELIVERED`; `read` y `played` → `READ`, porque `played` es un audio escuchado y no hay estado propio; `error` → `FAILED` con el código propio `PROVIDER_REJECTED`; `pending` → `SENT`); si no, `INBOUND` de `CONTACT`.
- **Sin duplicados:** por el mismo índice único de `external_message_id` (un mensaje del día del alta que también llegó en vivo no se repite) y por la clave de cada trozo.
- **Nunca** cambia `last_inbound_at` de una conversación en vivo ni abre ventana (conservador: la ventana solo la abren los entrantes en vivo).
- **Sin confirmaciones ni palabras de baja automáticas** en lo importado; ver D-COEX-05.
- Contactos: se crean con origen `IMPORT` bajo el bloqueo por teléfono, con un tope propio por importación (no el tope por minuto del entrante en vivo), y se ignoran los hilos sin teléfono (§12).
- Medios del historial: sin id no se pueden bajar; se guardan como `UNSUPPORTED` (así no tocan `messages_file_ck`) y se muestran con la etiqueta fija del tipo («Imagen del historial, no disponible»). Bajar los de los últimos 14 días es opcional y queda fuera del primer corte (D-COEX-10).
- `2593109` (el negocio no compartió el historial) deja `history_sync_state = DECLINED`, visible, sin error.

### 9. Rendimiento y salud

- El limitador por cuenta de F7-05c usa como techo el **rendimiento fijo de 20 mensajes por segundo** de la coexistencia, muy por debajo como hoy.
- La comprobación de salud (F7-06b) lee además `is_on_biz_app` y `platform_type` en las cuentas `COEXISTENCE` y avisa si el número salió de la coexistencia. La pantalla recuerda que el teléfono principal no debe quedar inactivo **unos 14 días** (Meta desconecta).

### 10. Aislamiento entre organizaciones

- El tenant **siempre** sale de la función de enrutado (`resolve_channel_account` o la nueva por WABA), nunca del payload; el cruce `entry.id == external_parent_id` es obligatorio para todos los campos nuevos (prueba por campo: «evento firmado para un número de otra organización»).
- `user_id`, `to_user_id`, `from_user_id`, `phone_number`, `full_name` y los textos son datos personales: se guardan solo en el payload de la ingesta (que se vacía al procesarse, ADR-029 §3) y en las tablas del tenant; nunca en registros, métricas ni auditoría.
- Un eco, un trozo o un contacto solo escriben en la cuenta resuelta; un `edit` o `revoke` solo toca mensajes de esa cuenta.

> **Nota (F7-13d11, [#1389](https://github.com/PapiCuche/crm-gooddoggy/issues/1389)):** el `wamid` de Meta es `wamid.` + base64 de un registro con el teléfono del cliente. Desde F7-13d11 la clave de la ingesta de un mensaje, un estado o un eco no lo lleva en claro: `wa:msg:<D>`, `wa:status:<D>:<estado>` y `wa:echo:<D>`, con `D` un HMAC con clave del servidor (`core.sealed.digest`, como el BSUID de F7-13d4). La migración `0097` reconoce un reenvío de un evento guardado con la clave anterior. Las filas de esas clases recibidas hace más de 8 días pasan a `wa:<clase>:legacy:<id de la fila>` (`0098`); el job de migraciones no tiene las claves (ADR-022 §6), así que las de 8 días o menos, y las que guarde la imagen anterior en un despliegue o una vuelta atrás, **siguen mostrando el `wamid` en la clave** hasta F7-13d13 ([#1394](https://github.com/PapiCuche/crm-gooddoggy/issues/1394)) o la purga. Un reenvío que la base no reconoce (el de un evento guardado con `D` cuando vuelve a servir la imagen anterior, o a través de una rotación de la clave maestra, ADR-022 §5) entra otra vez y se procesa, y no se aplica dos veces (mensaje y eco por `external_message_id`, estado monotónico). `messages.external_id` sigue con el `wamid` en claro (#1392).

> **Nota (F7-13d12, [#1392](https://github.com/PapiCuche/crm-gooddoggy/issues/1392)): el `wamid` en claro en `messages`.** La columna se llama `messages.external_message_id` (los issues la llaman `messages.external_id`). Guarda en claro el `wamid` de cada mensaje de WhatsApp entrante, saliente aceptado, eco e importado (este con el prefijo `hist:`); `messages.edits[].id` guarda el `wamid` del `edit` o `revoke` del teléfono. Si Meta mantiene la forma de sus ejemplos (probado en F7-13d10 con un `wamid` sintético; Meta no documenta el formato como contrato), quien lea esas columnas obtiene el teléfono del cliente sin ninguna clave. **Por qué sigue en claro:** el estado de un saliente, el eco (y su deduplicación frente a un envío del CRM), el `edit` y el `revoke`, la idempotencia del entrante y del historial y el índice único `messages_external_uq` buscan el mensaje por ese valor exacto. **Lo que lo protege hoy:** RLS con FORCE de la organización; ninguna respuesta de la API, evento en tiempo real, evento del outbox ni fila de auditoría lo lleva, y ninguna llamada de registro lo escribe (revisado en el código el 2026-12-08); el PostgreSQL de producción no registra sentencias, parámetros ni `DETAIL` en su propio log; los backups van cifrados (ADR-033 §8). **Lo que no lo protege:** los permisos de columna (`crm_app` lee todas las columnas de `messages`; los de `UPDATE` solo limitan qué se reescribe); RLS frente a `crm_migrator` (`BYPASSRLS`), el superusuario o un backup descifrado; un error de base de datos cuyo texto lo lleve (en un contexto sin RLS: superusuario, `crm_migrator` o una tabla sin RLS) o una excepción de la aplicación llegaría sin tapar a los registros de la aplicación y al reporte de errores, porque `core.redaction` no tenía un patrón para el `wamid` (lo añade F7-13d15); con `crm_app`, PostgreSQL omite los valores en el `DETAIL` de `messages` por la RLS (probado en PostgreSQL 18 en F7-13d15); y el código no tiene purga, retención ni anonimización de mensajes (borrar un contacto es lógico y no toca sus mensajes), así que el `wamid` dura lo que dura la fila. Las opciones, la recomendación (mantenerlo en claro, que es lo aceptado) y la decisión abierta D-WAMID-01 están en «Nota de F7-13d12 (2026-12-08)», más abajo.

### 11. Simulador (F7-13c)

El simulador construye y firma los cuatro campos nuevos (con los casos sin teléfono, desordenados, repetidos y el `2593109`) y la Graph API falsa responde a `oauth/access_token`, `subscribed_apps`, `smb_app_data`, `?fields=is_on_biz_app,platform_type` y sus errores. Las fixtures se marcan con la versión que se verifique al implementar (hoy `v23.0`; el ejemplo de la página de implementación usa la `v27.0` [S5]): subir la versión es una revisión del contrato (D-F7-08).

### 12. Fuera de este ADR

- **Identidad por BSUID** (clientes sin teléfono en los webhooks): afecta también al entrante de F7-04 y merece su propio ADR o enmienda, después de medir cuántos mensajes llegan sin teléfono (F7-14, #749). Hasta entonces, coexistencia ignora con métrica lo que llega sin teléfono.
- **Campañas** por WhatsApp: siguen dependiendo de las plantillas (F7-10) y del consentimiento; la coexistencia no las cambia.
- **Llamadas y estados**: se quedan en el teléfono (no hay API en coexistencia).
- **Grupos**: no se sincronizan.
- **Kommo**: no se integra.

### 13. Decisiones que necesitan al propietario

**Respondidas por el propietario el 2026-12-05** ([#739](https://github.com/PapiCuche/crm-gooddoggy/issues/739)): lo que decidió está en «Registro de decisiones del propietario (2026-12-05)», justo debajo. La tabla queda como se propuso.

| ID | Pregunta | Recomendación | Bloquea |
| --- | --- | --- | --- |
| D-COEX-01 | ¿La app del despliegue se convierte en **Tech Provider** (verificación del negocio, App Review con dos videos, acceso avanzado a `whatsapp_business_management` y `whatsapp_business_messaging`) o se usa un Solution Partner? | Tech Provider con la app propia: mantiene D-CH-1 (sin intermediario) y D-F7-01. Empezar ya la verificación del negocio; mientras, todo se construye contra el simulador | F7-13k (y probar con una app real) |
| D-COEX-02 | ¿Importar el historial de 6 meses? Se pide una sola vez y dentro de 24 h del alta | Sí, solo si el aviso de privacidad lo cubre; si no, no pedirlo (no se puede pedir después) | F7-13j, F7-13k |
| D-COEX-03 | ¿Qué contactos de la libreta del teléfono entran al CRM? | Solo los que tienen o tuvieron conversación en la cuenta | F7-13i |
| D-COEX-04 | ¿Cómo cuenta una respuesta desde el teléfono? | Sin vendedor atribuido; la conversación pasa a `WAITING_CUSTOMER`; no cambia la asignación | F7-13g |
| D-COEX-05 | ¿Qué hacer con un `STOP` o `ALTA` del historial? | Aplicar la última palabra de cada contacto en orden cronológico, sin enviar confirmación, con la evidencia del mensaje importado, salvo que el CRM ya tenga un cambio de consentimiento posterior | F7-13j |
| D-COEX-06 | ¿Quién responde dónde? Dos personas pueden contestar a la vez (CRM y teléfono) | Los vendedores en Good Doggy; el teléfono para llamadas, estados y excepciones; el chat muestra los ecos en tiempo real | F7-13k (operación) |
| D-COEX-07 | El número: primero uno de prueba en coexistencia (otro teléfono con la app Business) y después el de la tienda | Sí; **el número de la tienda solo con autorización escrita del propietario** y en la ventana que él elija | F7-13k |
| D-COEX-08 | Aceptar lo que se pierde en el teléfono: mensajes temporales, ver una vez, ubicación en tiempo real, listas de difusión nuevas, acompañantes Windows y WearOS | Aceptar, informando al equipo antes del alta | F7-13k |
| D-COEX-09 | Precios: lo enviado desde el teléfono es gratis; lo del CRM sigue el precio por mensaje vigente (1.000 de servicio gratis al mes por número) | Revisar el coste con el volumen real antes de activar | F7-13k |
| D-COEX-10 | ¿Bajar los medios del historial de los últimos 14 días? | No en el primer corte | F7-13j |
| — | ADR-029 sigue `Proposed` | Aceptar ADR-029 (o decidir sobre él) a la vez o antes que este | F7-13b |

## Registro de decisiones del propietario (2026-12-05)

El propietario aceptó este ADR el 2026-12-05 en el chat de la sesión del programa autónomo, el mismo día que [ADR-029](ADR-029-whatsapp-cloud-api-channel.md); el texto literal está en [#739](https://github.com/PapiCuche/crm-gooddoggy/issues/739), junto con los valores del paquete del 2026-12-04. **Esta aceptación no es un GO de despliegue.**

| ID | Decisión del propietario |
| --- | --- |
| D-COEX-01 | Tech Provider propio. Un BSP solo como plan B, con un ADR propio y si de verdad acorta la activación (enmienda E1). |
| D-COEX-02 | Historial de hasta 6 meses (180 días), solo con cobertura legal y autorización específica del propietario el día del alta (enmienda E2). |
| D-COEX-03 | Solo los contactos relacionados con conversaciones, minimizados. |
| D-COEX-04 | Los mensajes enviados desde el teléfono no se atribuyen a ningún vendedor. |
| D-COEX-05 | Se respeta la última preferencia válida de consentimiento u oposición, sin mensajes automáticos. |
| D-COEX-06 | Los vendedores trabajan en el CRM; el teléfono queda para estados, llamadas y excepciones. |
| D-COEX-07 | Ensayo con un número aparte antes de conectar el número comercial. |
| D-COEX-08 | Se muestran las limitaciones de la app y se obtiene su aceptación. |
| D-COEX-09 | Presupuesto y precios vigentes confirmados antes de la conexión real. |
| D-COEX-10 | Sin medios históricos en el primer corte. |

**Alcance autorizado ahora:** construir y probar F7-13c a F7-13j ([#740](https://github.com/PapiCuche/crm-gooddoggy/issues/740) a [#747](https://github.com/PapiCuche/crm-gooddoggy/issues/747)) **solo contra el simulador**; nada llama a Meta. **No autoriza conectar el número de la tienda:** eso necesita la firma del propietario en F7-13k ([#748](https://github.com/PapiCuche/crm-gooddoggy/issues/748)).

### Enmiendas al texto propuesto

- **E1 (D-COEX-01; «Alternatives considered», fila del Solution Partner).** Un BSP no es una salida por defecto si Meta no aprueba la app como Tech Provider: solo entra como plan B, con un ADR propio y si de verdad acorta la activación.
- **E2 (D-COEX-02; §8).** Además de que el aviso de privacidad lo cubra, pedir el historial exige cobertura legal y la autorización específica del propietario el mismo día del alta. Sin esa autorización, el historial no se pide (y no se puede pedir después).

## Registro de decisiones del propietario (2026-12-06): plazos de las sincronizaciones

El propietario decidió en el chat de la sesión del programa autónomo los dos plazos que cierran las sincronizaciones de una sola vez de §2.6, §7 y §8. El texto literal está en [este comentario de #1364](https://github.com/PapiCuche/crm-gooddoggy/issues/1364#issuecomment-7462298340). **No cambia ninguna otra decisión de este ADR ni es un GO de despliegue.**

| Plazo | Decisión del propietario | Ajuste (valor por omisión) |
| --- | --- | --- |
| Una petición `REQUESTED` (libreta o historial) sin datos | `EXPIRED` a los **7 días** de la petición | `META_COEX_SYNC_WAIT_DAYS` (7) |
| Una importación `IN_PROGRESS` que Meta deja a medias | `EXPIRED` a los **30 días** de la petición original | `META_COEX_SYNC_RUN_DAYS` (30) |

Además pidió: una pasada propia, independiente de la comprobación de salud; el estado `EXPIRED` para lo vencido; pruebas de las transiciones; rechazar con seguridad los trozos que lleguen tarde; aislamiento por organización; una auditoría sin contenido personal; y que una sincronización de una sola vez nunca quede abierta para siempre ni se vuelva a pedir a ciegas, porque Meta solo la admite una vez. Lo implementa F7-13d6 ([#1364](https://github.com/PapiCuche/crm-gooddoggy/issues/1364)): la tarea `conversations.close_stale_syncs` corre cada hora y la migración `0089` añade el paso `IN_PROGRESS` → `EXPIRED` a las guardias de la base.

## Notas de verificación de F7-13c (2026-12-05)

Al construir el simulador ([#740](https://github.com/PapiCuche/crm-gooddoggy/issues/740)) se releyeron [S1], [S4]–[S9] el 2026-12-05. Esta nota **no cambia ninguna decisión**: registra dónde la documentación actual difiere del Context o resuelve un SIN VERIFICAR, para que lo tengan en cuenta los work items que la citan. Cambiar una decisión por esto exige una revisión de este ADR.

| Tema | Lo que dicen hoy las fuentes | Afecta a |
| --- | --- | --- |
| Vida del código de Embedded Signup | 5 minutos, no 30 s [S5] | F7-13d (§2.1) |
| SIN VERIFICAR 8 (`smb_app_data`) | El cuerpo es `{"messaging_product": "whatsapp", "sync_type": …}` y la respuesta trae `messaging_product` y `request_id`; la página no da el error de una segunda petición ni el de pasadas 24 h [S1] | F7-13d |
| SIN VERIFICAR 6 (token) | La respuesta del intercambio es `access_token` y `token_type`, sin `expires_in`; no hay error documentado para un código caducado o usado [S4] | F7-13d |
| `account_update` | Sin `phone_number` ni `metadata` en los eventos de socio: `phone_number` solo aparece en eventos de un número (llamadas). `PARTNER_*` traen `waba_info` (`waba_id`, `owner_business_id`) y su `entry.id` es una cartera del socio, no el WABA, en los ejemplos de [S9]; SIN CONFIRMAR; `ACCOUNT_OFFBOARDED` y `ACCOUNT_RECONNECTED` traen solo `event`, sin `waba_info`. `disconnection_info.reason`: `ACCOUNT_DISCONNECTED`, `BUSINESS_DOWNGRADE`, `CHANGE_NUMBER`, `COMPANION_INACTIVITY`, `PRIMARY_INACTIVITY`, `USER_RE_REGISTERED`; `initiated_by`: `USER`, `SYSTEM` [S9] | F7-13f (§3: el filtro por número visible y el cruce con `entry.id` no aplican tal cual) |
| `history` | `history_context.status` va en mayúsculas (`DELIVERED`, `ERROR`, `PENDING`, `PLAYED`, `READ`, `SENT`); un medio llega como `type: "media_placeholder"` sin objeto ni id, y su contenido (solo de los últimos 14 días) en otro webhook `history` con `value.messages[]`; el rechazo `2593109` es `history[0].errors[]` sin `metadata` y la página no muestra su sobre [S7] | F7-13f, F7-13j |
| `smb_message_echoes` | Sin ejemplo propio de `image`, `video` ni `document`; el único objeto de medio es el del ejemplo de `edit` (`edit.message` con `context`, `type` e `image`) [S6] | F7-13h |
| Versión de las fixtures | Los ejemplos usan `v27.0` [S5] y `v21.0` [S4]; las fixtures siguen en `v23.0` (D-F7-08) | Revisión de versión |

## Propuesta de revisión de §3/§10 pendiente de decisión del propietario (F7-13f, 2026-12-05)

**No es una decisión tomada.** Al construir el webhook ([#743](https://github.com/PapiCuche/crm-gooddoggy/issues/743)) el enrutado de `account_update` que escribe §3 no se puede aplicar tal cual (ver «Notas de verificación de F7-13c»): los eventos de socio no traen `phone_number` y su `entry.id` es una cartera del socio, no el WABA; `ACCOUNT_OFFBOARDED` y `ACCOUNT_RECONNECTED` traen solo `event`. Lo que el código hace hoy, contra el simulador y sin cuentas en coexistencia en producción (`META_COEXISTENCE_ENABLED` apagado), y lo que se propone aprobar antes de F7-13k ([#748](https://github.com/PapiCuche/crm-gooddoggy/issues/748)):

| Texto aceptado | Propuesta (implementada en F7-13f) |
| --- | --- |
| §3: «el número visible del evento filtra sus cuentas» | Sin filtro por número (no viene): el evento alcanza a **todas** las cuentas vivas en coexistencia de ese WABA en la única organización que lo tiene, y cada una se confirma por separado con la Graph API |
| §3/§10: cruce `entry.id == external_parent_id` para todos los campos nuevos | En `account_update`, el WABA es `waba_info.waba_id`. Un `PARTNER_*` sin `waba_info` se descarta: su `entry.id` **nunca** enruta. Solo `ACCOUNT_OFFBOARDED` y `ACCOUNT_RECONNECTED` usan `entry.id` (SIN CONFIRMAR que sea el WABA) |
| §3: `resolve_channel_accounts_by_parent` con «solo cuentas vivas» | Devuelve las vivas de WhatsApp de cualquier modo, hasta 101 (más de 100 se trata como ambiguo, nunca se trunca en silencio): así un WABA que esté en dos organizaciones (también `CLOUD_API` en una y `COEXISTENCE` en otra, el hueco de [#1324](https://github.com/PapiCuche/crm-gooddoggy/issues/1324)) queda `IGNORED` (`WABA_AMBIGUOUS`) y alerta. Desde F7-13d3 (#1324) la base lo impide (`channel_accounts_waba_owner_ex`, cualquier modo); el `IGNORED` queda como defensa |
| §3: clave `wa:contact:{user_id}:{action}:{timestamp}` | `wa:contact:{phone_number_id}:{HMAC(user_id)[:32]}:{action}:{timestamp}`: §10 prohíbe el BSUID fuera del payload (la clave sale en el listado de la ingesta) y, como en ADR-040, la clave es por cuenta. Desde F7-13d4 ([#1360](https://github.com/PapiCuche/crm-gooddoggy/issues/1360)) el resumen es un HMAC con una clave del servidor derivada de `SECRETS_KEKS` (ADR-022), no un `sha256` sin sal |
| §3: clave de `account_update` `wa:account_update:{sha256[:32]}` «como hoy» | `wa:account_update:{waba}:{entry.time}:{sha256[:32]}` (el WABA del enrutado; `entry.time` entero acotado; si falta o no vale, la hora de recepción en segundos desde F7-13d3: lo peor es un duplicado inofensivo, nunca un evento perdido). Como hoy, la unicidad de la clave es global y dura 90 días: `ACCOUNT_OFFBOARDED` y `ACCOUNT_RECONNECTED` solo traen `{"event": …}`, así que el evento de otra organización, o un segundo `PARTNER_REMOVED` del mismo WABA tras volver, se perdía como duplicado (revisión independiente de #1341) |
| §3: clave del rechazo del historial `wa:history:{phone_number_id}:declined` | `…:declined:{entry.time}`: un segundo rechazo no se pierde. `entry.time` en el sobre de `history` es SIN CONFIRMAR: el ejemplo de Meta [S7] no muestra el sobre, así que en la práctica puede faltar; entonces vale la hora de recepción (F7-13d3), no `0` |
| §7: la libreta «enriquece el nombre si el contacto no tiene uno escrito por una persona, o crea el contacto con origen `IMPORT`» | **Ni nombre ni contacto nuevo** (F7-13i, [#746](https://github.com/PapiCuche/crm-gooddoggy/issues/746)), por «minimizados» de D-COEX-03: la libreta solo dice si el número tiene o tuvo conversación en la cuenta y lo cuenta; nunca crea, cambia, fusiona ni borra un contacto ni guarda el nombre, el usuario o el BSUID. Un número con conversación siempre tiene su contacto, así que crear solo podría resucitar uno borrado en el CRM. **Opción para el propietario:** rellenar el nombre solo cuando el contacto conserva el que puso el sistema (su teléfono, o el nombre de perfil de WhatsApp si nadie lo editó), nunca uno escrito en el CRM; sería un work item propio |
| §8: «cada hilo importado crea una conversación propia `RESOLVED`» | **`CLOSED`** (F7-13j, [#747](https://github.com/PapiCuche/crm-gooddoggy/issues/747)): `conversations_open_uq` admite una sola conversación no cerrada por contacto y cuenta, así que una `RESOLVED` chocaría con la viva del mismo cliente o la viva la reabriría (72 h) y mezclaría lo importado con lo nuevo. `CLOSED` es terminal: no se reabre, no se responde ni se asigna, y un mensaje nuevo abre (o sigue en) la viva. Sin asignación, sin `last_inbound_at` y fuera de «Sin responder», como pide §8 |
| §3: «se encola una comprobación de salud» | La comprobación de salud de esa cuenta, encolada por el outbox, lee también `is_on_biz_app` mientras la cuenta está en `APP_DISCONNECTED`; `DISCONNECTED` confirmado deja la cuenta viva y con su credencial (un `ACCOUNT_RECONNECTED` confirmado la devuelve). Una cuenta `PENDING` no se degrada (no podría volver) |

Lo que no cambia: el tenant sale solo de las funciones de enrutado, nada se desconecta sin la confirmación de la Graph API, y el desregistro nunca se llama. Si el propietario rechaza la propuesta, `account_update` se desactiva antes de F7-13k.

**Añadido por F7-13d8 ([#1372](https://github.com/PapiCuche/crm-gooddoggy/issues/1372), 2026-12-17), también pendiente de decisión.** El código sigue el texto aceptado de §3 y solo estrecha qué cuenta como confirmación: con la cuenta en `APP_DISCONNECTED`, la desconecta un `is_on_biz_app: false` explícito o un `190`; un campo que falta no se sabe y otro rechazo no cambia nada. Se proponen, sin implementar:

| Texto aceptado | Propuesta |
| --- | --- |
| §3: pasa a `DISCONNECTED` si la Graph API confirma «que el token ya no vale» | Un `190` deja la cuenta en `ERROR` (`TOKEN_INVALID`), como en cualquier otra comprobación de salud (ADR-029 §12), sin el correo de «desconectada desde el teléfono»: un token caducado no dice nada de la app del teléfono |
| §3 y §9 no dicen cuándo se confirma una degradación que vino de la comprobación de salud (F7-13d5, `APP_LEFT`); hoy se encola enseguida, como la de un `account_update` | Confirmarla en la comprobación siguiente (`CHANNEL_HEALTH_INTERVAL_MINUTES` después), para que las dos lecturas no sean del mismo momento |

## Nota de F7-13d12 (2026-12-08): el `wamid` en `messages.external_message_id`

**No cambia ninguna decisión ni el código.** Analiza el riesgo que resume la nota de F7-13d12 en §10 ([#1392](https://github.com/PapiCuche/crm-gooddoggy/issues/1392)) y deja escritas las opciones sin implementarlas. Lo que dice del código se leyó en `main` 13187217.

### Quién necesita el valor

| Lector (`backend/apps/conversations/`) | Qué hace con el `wamid` |
| --- | --- |
| `delivery._find` y `delivery.apply` | Un estado (`statuses[].id`) busca su saliente por igualdad, solo en esa cuenta. Si el envío no llegó a confirmar el id, lo encuentra por `biz_opaque_callback_data` y escribe el `wamid` (reconciliación) |
| `commands.settle_outbound`, con `whatsapp.py` | Escribe el `messages[0].id` de la respuesta del envío |
| `inbound.receive_echo` y `commands.record_echo` | Un eco cuyo id ya está en la cuenta no escribe nada: así no se duplica el eco de un envío del CRM ni un eco repetido |
| `inbound._change` y `commands.change_echo` | `edit` y `revoke` buscan su mensaje por `original_message_id`; el id del cambio queda en `edits[].id` y hace idempotente el cambio |
| `commands.record_inbound` | Idempotente por `messages_external_uq` (`organization_id`, `channel_account_id`, `external_message_id`, solo si no es nulo) |
| `commands.record_history` e `history._pending` | Deduplican lo importado contra lo vivo comparando el id con y sin `hist:` |
| La base | `messages_external_uq`; `messages_hist_prefix_ck` (`0086`) y `messages_history_guard` (`0078`) miran el prefijo `hist:`; `messages_internal_ck` exige el id nulo en una nota |

Todos comparan por igualdad o por prefijo. Ninguno devuelve hoy el `wamid` a Meta: no encontré en `apps/conversations` ningún lector del `context` de una respuesta citada del cliente, ni un envío con `context.message_id`, una marca de leído o una reacción. Una función así necesitaría el valor original. La misma columna guarda el `mid` de Instagram y Messenger y el id de la entrada Sandbox; esta nota trata solo el de WhatsApp.

### Opciones

| | (a) Mantener en claro | (b) Resumen con clave | (c) Columna cifrada |
| --- | --- | --- | --- |
| Qué guarda | El `wamid` tal cual: lo aceptado en ADR-029 §5, §6 y §8 y en §4 y §8 de este ADR | `D = core.sealed.digest(<propósito>, wamid)` (HMAC con clave del servidor, como la clave de la ingesta de F7-13d11) en una columna nueva con su índice único; nada en claro tras contraer | El `wamid` cifrado con `core.sealed.seal` (AES-GCM, ADR-022) **y** el resumen de (b): el cifrado lleva un nonce aleatorio, así que no sirve para buscar ni para el índice único |
| Coste (estimación, no medida) | Ninguno | Los seis lectores de la tabla; una columna y un índice único nuevos (en una tabla grande, el índice en su propia migración no atómica); el equivalente de `messages_hist_prefix_ck` y `messages_history_guard`; un trabajo de la aplicación que rellene el resumen de las filas que ya están (el job de migraciones no tiene las claves, ADR-022 §6); y una contracción posterior. Al menos tres work items en dos o más versiones | Todo lo de (b), más la columna cifrada, cifrar al escribir, el trabajo que vuelve a cifrar al rotar (ADR-022 §5, paso 2) y ampliar ADR-022, escrito para secretos, a un dato personal |
| Estados, ecos, `edit` y `revoke` | Sin cambios | Buscan por `D`; durante la expansión, por `D` o por el valor en claro | Como en (b); el valor original se recupera descifrando |
| Rotación de `SECRETS_KEKS` | No aplica | `digest` usa solo la clave vigente (ADR-022 §5, nota de F7-13d11). Tras rotar, el estado, el eco o el `edit` de un mensaje anterior no lo encuentran, y un entrante que Meta repite ya no se deduplica. Hace falta guardar la versión de la clave con cada resumen y buscar con todas las vivas, o una clave de resumen que no rote (una excepción a ADR-022 §5) | Lo de (b) para el resumen; el cifrado rota con `stale` y volviendo a cifrar |
| Imagen anterior (ADR-033 §7) | Nada que hacer | La imagen anterior solo escribe y busca el valor en claro. Expandir: la nueva escribe los dos y busca por los dos. Contraer (dejar de escribir en claro y vaciarlo) solo cuando ninguna vuelta atrás pueda correr una imagen anterior a la expansión; si no, esa imagen no encuentra los mensajes nuevos: el estado queda `IGNORED` tras sus reintentos, el eco de un envío del CRM se duplica en el chat y un entrante repetido entra dos veces | Como en (b) |
| Contra quién protege | Nadie más que hoy | Quien lee la base sin la clave de la aplicación: el superusuario, `crm_migrator`, un backup descifrado. No protege frente al runtime, que tiene la clave | Como en (b) |
| Lo que se pierde | — | El valor original: una función futura que lo devuelva a Meta (respuesta citada, leído, reacción) ya no puede | — |

### Recomendación: (a)

1. **(b) y (c) ganan poco mientras el teléfono siga en claro al lado.** El mismo teléfono está en `contacts.primary_phone_e164` de la misma organización, con la misma RLS y legible por los mismos roles; quien lee `messages` sin la clave de la aplicación también lee `contacts` y el texto de los mensajes. (b) y (c) solo protegen frente a ese lector, que ya ve el teléfono por otro lado. Vale porque un mensaje de WhatsApp sin teléfono nunca se guarda (`inbound.py`, `NO_PHONE`): al guardarse, el contacto del mensaje tiene ese teléfono; si después se cambia o se vacía, el `wamid` sigue llevando el anterior.
2. **(b) y (c) añaden riesgo de corrección:** la rotación rompe la relación y la deduplicación si no se diseña aparte, y la expansión y la contracción ocupan dos o más versiones, con una vuelta atrás que duplica mensajes si se contrae antes de tiempo.
3. **(b) y (c) cambian texto aceptado** (ADR-029 §5, §6 y §8; §4 y §8 de este ADR): solo los decide el propietario (D-WAMID-01).

El riesgo que queda con (a) no es la lectura dentro del tenant, sino lo que sobrevive a un borrado. Dos condiciones, cada una con su propio work item (esta nota no las aplica):

- **C-WAMID-1.** La retención o la anonimización de mensajes o de contactos, cuando exista (Ley 29733; `docs/architecture/security-boundaries.md` §3; hoy no hay ninguna para `messages`), tiene que vaciar o sustituir también el `external_message_id` de WhatsApp y `edits[].id`, no solo el teléfono del contacto: si no, el teléfono borrado se sigue sacando del `wamid`. Lo mismo vale para un cambio o un vaciado del teléfono del contacto, que hoy ya se puede hacer en el CRM y no toca sus mensajes: si el motivo es quitar el número anterior (por ejemplo, una petición del titular), ese trabajo tiene que cubrirlo también. Sustituirlo solo es seguro cuando ya no van a llegar estados, ecos ni cambios de ese mensaje. Se puede hacer con los permisos de hoy: `crm_app` tiene `UPDATE` de `external_message_id` (`0002`) y de `edits` (`0076`), y no tiene `DELETE` sobre `messages`. Los backups cifrados conservan el `wamid` tras esa anonimización durante su retención (ADR-033 §8.2: 7 diarios, 4 semanales y 6 mensuales).
- **C-WAMID-2** (F7-13d15, [#1404](https://github.com/PapiCuche/crm-gooddoggy/issues/1404)). Un patrón de `core.redaction` para el `wamid` (`wamid.` y su base64). Ninguna llamada de registro lo escribe y el procesador de la ingesta registra solo el tipo de la excepción. Pero un error de base de datos cuyo texto lo lleve (en un contexto sin RLS: superusuario, `crm_migrator` o una tabla sin RLS) o una excepción de la aplicación sí puede llevarlo, y llegaría sin tapar a dos sitios: al registro de error de Celery (`format_exc_info` y luego `redact_event`, `core/observability/logging.py`) y al reporte de errores, si está configurado (`scrub_sentry_event`). El patrón tiene que servir a los dos caminos. **Corrección (F7-13d15):** esta nota ponía como ejemplo el choque de `settle_outbound` (`commands.py`, llamado sin atrapar desde `tasks.py`) con `messages_external_uq` cuando un eco tardío del teléfono ya guardó ese `wamid`. No sirve: con `crm_app`, PostgreSQL omite los valores en el `DETAIL` de `messages` por la RLS, así que ese error no lleva el `wamid` (probado en PostgreSQL 18, en el `INSERT` y en el `UPDATE` de `settle_outbound`).

La recomendación se revisa si aparece un lector fuera de las tablas del tenant (una exportación, la API, el contexto de la IA, la analítica), si el teléfono del contacto deja de guardarse en claro, o si se empieza a guardar un mensaje de WhatsApp sin teléfono (la identidad por BSUID, §12).

### Decisión abierta del propietario

| ID | Pregunta | Recomendación | Bloquea |
| --- | --- | --- | --- |
| D-WAMID-01 | ¿Se mantiene el `wamid` en claro en `messages` (a), o se planifica un resumen con clave (b) o una columna cifrada (c)? | (a), con C-WAMID-1 y C-WAMID-2 | Nada: mientras no responda rige lo aceptado, que es (a) |

## Alternatives considered

| Alternativa | Por qué se descarta |
| --- | --- |
| Un número nuevo solo para la Cloud API (la recomendación de ADR-029 D-F7-02) | No cumple el requisito: la tienda quiere un solo número en el teléfono y en el CRM. Sigue siendo el plan B si Meta no admite la coexistencia para el número |
| Migrar el número a la Cloud API y dejar la app del teléfono | Se pierden la app, las llamadas y los estados del número, que el propietario quiere conservar |
| Un Solution Partner (BSP) que haga el alta | Otro contrato, otro coste y otro punto de falla; contradice D-CH-1. Queda como salida si Meta no aprueba la app como Tech Provider (D-COEX-01) |
| Kommo u otro CRM intermedio | Ya no se usa; añadiría otro procesador de datos de clientes |
| WhatsApp Web, bibliotecas no oficiales, sesiones del teléfono | Prohibidas (ADR-029 §1) |
| Guardar los ecos y el historial en tablas propias, fuera de `messages` | Duplicaría el chat, la búsqueda y la deduplicación; con `origin` y `sender_type` basta |
| Atribuir los ecos al vendedor asignado | Sería falso: el CRM no sabe quién tenía el teléfono |
| Meter el historial en la conversación en vivo | Desordenaría el chat (se ordena por llegada) y podría reabrir ventanas o colas |
| Aceptar `postMessage` de cualquier dominio que termine en `facebook.com` (el ejemplo oficial) | Lo cumple un dominio ajeno (`evilfacebook.com`); se usa una lista exacta |
| Relajar la CSP y el COOP en todo el frontend | Solo la ruta del alta los necesita |

## Consequences

- El mismo número sirve para el teléfono y para Good Doggy; el CRM ve lo que se responde desde el teléfono y, si se elige, los 6 meses anteriores.
- `channel_accounts` gana `connection_mode`, `coexistence_onboarded_at` y el estado de las dos sincronizaciones; `messages`, `origin`, el valor `BUSINESS_APP` (con `sender_type` ampliado a 16 caracteres) `messages_unsupported_ck` ampliado para lo del teléfono y del historial y `messages_file_ck` solo para lo del teléfono; `STATUS_DETAILS`, `APP_DISCONNECTED`. Cada migración llega con su funcionalidad.
- El webhook acepta cuerpos de hasta 3 MiB y una función `SECURITY DEFINER` nueva para enrutar por WABA.
- La app de Meta tiene que pasar a Tech Provider: trámite de Meta, con plazos que no controla el programa.
- Lo que se haga en el teléfono queda fuera de la política del CRM: se ve y se cuenta, no se impide.
- Si el propietario no pide el historial en las primeras 24 h, ya no se puede pedir sin desconectar y repetir el alta.

## Security implications

- **Intercambio del código:** solo en el servidor, con el app secret del entorno; la URL con `client_secret` y la respuesta con el token nunca se registran; el token se cifra al momento (ADR-022) y no vuelve al navegador.
- **Datos del navegador** (`waba_id`, `phone_number_id`, evento): no confiables; se verifican contra la Graph API con el token antes de guardar nada.
- **Cabeceras:** la excepción de CSP y COOP se limita a la ruta del alta y se documenta en B1; `postMessage` con lista exacta de orígenes.
- **Webhook:** firma antes de parsear, tope de 3 MiB, enrutado solo por funciones mínimas, cruce del WABA obligatorio, `connection_mode` comprobado; `PARTNER_REMOVED` y `ACCOUNT_RECONNECTED` se confirman con la Graph API antes de cambiar el estado.
- **Datos personales:** el historial y la libreta son datos de clientes y de terceros: se importan solo si el propietario lo elige, el payload se vacía al procesar y nada personal va a registros o métricas.
- **Repositorio público:** ningún número, id de cuenta, nombre ni dato de la tienda en código, pruebas, issues ni documentos; se dice «el número de la tienda».

## Operational implications

- Variables nuevas sin secreto: `META_APP_ID`, `META_EMBEDDED_SIGNUP_CONFIG_ID`. El proxy acepta cuerpos de más de 3 MiB en `/webhooks/meta/`.
- La app de Meta: Tech Provider, Facebook Login for Business con su configuración de Embedded Signup v4 o posterior, dominio con HTTPS en «Allowed domains», y suscripción a los cinco campos del webhook.
- Runbook de alta y de incidencias de coexistencia (F7-13k): checklist del teléfono (versión 2.24.17+, app abierta durante la sincronización, acompañantes), las 24 h de la sincronización, qué hacer si llega `PARTNER_REMOVED`, y la **firma del propietario** antes de conectar el número de la tienda.
- Métricas: ecos por resultado, ecos a clientes dados de baja, trozos de historial y progreso, contactos sincronizados e ignorados, eventos sin teléfono, desconexiones desde el teléfono.

## Fuentes (leídas el 2026-11-13)

- [S1] Onboarding WhatsApp Business app users (coexistence): https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users
- [S2] Become a Tech Provider: https://developers.facebook.com/documentation/business-messaging/whatsapp/solution-providers/get-started-for-tech-providers
- [S3] Embedded Signup overview: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/overview/
- [S4] Onboarding customers as a Tech Provider: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-customers-as-a-tech-provider
- [S5] Embedded Signup implementation: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/implementation
- [S6] Webhook `smb_message_echoes`: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/smb_message_echoes
- [S7] Webhook `history`: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/history
- [S8] Webhook `smb_app_state_sync`: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/smb_app_state_sync
- [S9] Webhook `account_update`: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/account_update
- [S10] Webhooks overview: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview
- [S11] Pricing: https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing
- [S12] Account model evolution, onboarding: https://developers.facebook.com/documentation/business-messaging/whatsapp/account-model-evolution/onboarding/
- [S13] Business-scoped user IDs: https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids

No se encontró en business.whatsapp.com ni en faq.whatsapp.com una página oficial sobre la coexistencia; la ruta de desconexión en la app sale de [S1].
