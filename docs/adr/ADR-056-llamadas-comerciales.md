# ADR-056: Llamadas comerciales: primero la WhatsApp Business Calling API, telefonía con WebRTC solo tras una prueba aprobada, ninguna llamada saliente comercial sin consentimiento `PHONE` y ninguna grabación sin aviso

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** propuesto por el programa autónomo (ADR-015) para la decisión del propietario del producto. **No lo decide el programa autónomo:** contrata un tercero con datos personales (voz y números), tiene costo por minuto y obligaciones legales. Mientras esté `Proposed` no se implementa nada, no se crea ninguna cuenta y no se activa la Calling API en ningún número.
- **Número:** ADR-056, asignado por el orquestador del programa porque varios ADR se redactan en paralelo (ADR-054 y ADR-055 quedan para ellos).
- **Work items:** F7d-00 ([#1297](https://github.com/PapiCuche/crm-gooddoggy/issues/1297), este ADR y la investigación). Fase posterior (`release:later`); los cortes se planifican solo si el propietario lo acepta.
- **Investigación:** [docs/research/llamadas-comerciales.md](../research/llamadas-comerciales.md) (fuentes consultadas el 2026-12-06, con URL y marca de verificación).
- **Related:** [ADR-001](ADR-001-multi-tenancy.md), [ADR-002](ADR-002-postgresql-rls.md), [ADR-008](ADR-008-object-storage.md) (grabaciones), [ADR-010](ADR-010-messaging-policy.md) (consentimientos), [ADR-011](ADR-011-observability-and-logs.md) (registros sin datos personales), [ADR-029](ADR-029-whatsapp-cloud-api-channel.md), [ADR-032](ADR-032-whatsapp-coexistence.md), [ADR-035](ADR-035-instagram-messenger-channels.md), [ADR-039](ADR-039-tiktok-channel.md), [ADR-040](ADR-040-social-ingress-key-per-account.md) (patrón de webhooks firmados), [ADR-046](ADR-046-shared-host-variant.md).

## Context

1. **Las API de mensajería no dan llamadas.** Las de WhatsApp (Cloud API), Instagram, Messenger y TikTok que usa el CRM solo mueven mensajes. Las únicas API de llamadas oficiales son aparte:
   - **WhatsApp Business Calling API** (sobre Cloud API): las llamadas que inicia el usuario están donde esté Cloud API; las que inicia la empresa, en todos los países salvo EE. UU., Canadá, Egipto, Vietnam y Nigeria (Perú no está excluido). Exige el número en Cloud API («not the WhatsApp Business app»), el webhook `calls`, el permiso `whatsapp_business_messaging`, un **límite de mensajería de al menos 2 000 destinatarios únicos por día** y las llamadas activadas en el número. Medios por WebRTC (SIP opcional). Para llamar, la empresa necesita el **permiso de llamada del usuario** (como mucho 1 solicitud al día y 2 por semana; el permiso se revoca solo tras 4 llamadas seguidas sin contestar). **Las llamadas que inicia el usuario son gratis**; las de la empresa se cobran por pulsos de 6 s según el país, con tarifario en soles desde el 2026-04-01 (importe de Perú **no verificado**). Meta ofrece grabación nativa, gratis por ahora, con anuncio hablado a los dos participantes y descarga durante 7 días.
   - **Messenger Calling API:** solo páginas de 41 países; **Perú no está**.
   - **Instagram y TikTok:** sin API de llamadas documentada.
2. **WhatsApp aún no está al alcance.** El número de prueba está bloqueado (`131031`) y el real entra por coexistencia (ADR-032, `Accepted` el 2026-12-05). La página de la Calling API no menciona la coexistencia: **si funciona en un número en coexistencia no está verificado**.
3. **Telefonía para Perú** (USD; detalle, fuentes y marcas en la investigación):

   | Proveedor                      | Números PE                          | Número/mes     | Entrante/min                      | Saliente móvil PE/min             | WebRTC/min    | Nota                                  |
   | ------------------------------ | ----------------------------------- | -------------- | --------------------------------- | --------------------------------- | ------------- | ------------------------------------- |
   | Twilio                         | 0800 confirmado; Lima no verificado | 135,00 (0800)  | 0,3986 (0800)                     | 0,0740                            | 0,0040        | Caro con número peruano               |
   | Telnyx                         | Locales                             | desde 13,50    | 0,002 + tarifa PE (no verificada) | 0,002 + tarifa PE (no verificada) | 0,002         | Grabación 0,002/min                   |
   | Plivo                          | Sin entrante en Perú                | no verificado  | —                                 | 0,0330                            | 0,0033        | Descartado para entrante              |
   | Zadarma                        | Lima, ciudades y 0800               | 5,00           | gratis                            | 0,02                              | no verificado | Solo empresas en Perú, con documentos |
   | Vonage, Infobip, troncal local | no verificado                       | por cotización | no verificado                     | no verificado                     | no verificado | —                                     |

   Caso ejemplo (2 agentes, 1 número, 1 000 min salientes a móviles, 500 entrantes, 50 % grabado): Twilio ≈ US$417; Telnyx ≈ US$21 más la tarifa de Perú; Zadarma ≈ US$25 más WebRTC; Plivo ≈ US$36 sin entrante.

4. **Marco legal peruano (insumo para la asesoría, no asesoría):**
   - Constitución, art. 2 inc. 10: secreto e inviolabilidad de las comunicaciones.
   - **Ley 32323** (publicada el 2025-05-09), que modifica el art. 58.1 e) del Código de Protección y Defensa del Consumidor: prohíbe llamadas, centros de llamada y telemercadeo para promover productos o servicios, con la **única excepción** del consumidor que, por iniciativa propia, contactó al proveedor y dio su consentimiento libre, previo, informado, expreso e inequívoco de ser contactado por teléfono; revocable con efecto inmediato; su vulneración es **infracción muy grave**.
   - Ley 29733 y su Reglamento (D.S. 016-2024-JUS): número y voz son datos personales; aviso al titular (responsable, finalidad, derechos). El art. 26 del Reglamento permite una única llamada para pedir el consentimiento publicitario; una lectura publicada sostiene que la Ley 32323 lo habría derogado tácitamente (no oficial).
   - Grabación por una de las partes: comúnmente aceptada con aviso; **no verificado** frente a los arts. 161–162 del Código Penal.
5. **El CRM ya tiene el registro de consentimientos.** `contact_consents` (ADR-010 §2.7, F7-08) guarda por contacto, canal (incluido `PHONE`) y propósito un estado `GRANTED` o `REVOKED` con su fuente y evidencia; sin fila, el consentimiento es desconocido.

## Decision (propuesta)

1. **Orden de los canales.**
   - (a) **WhatsApp Calling API** primero, cuando el número real esté en Cloud API, tenga el límite de 2 000 destinatarios por día y se confirme que la Calling API funciona en coexistencia. Es el canal que ya usan los clientes, sus llamadas son gratis y la llamada cae en el mismo contacto y la misma conversación del Inbox.
   - (b) **Telefonía (troncal SIP o API de voz con WebRTC)** para números peruanos, solo después de una prueba aprobada por el propietario entre **Zadarma y Telnyx** (comprobar tarifa de Perú y cargos de operador, SDK WebRTC, API de registros, webhooks firmados y anuncio de grabación). Twilio solo si se quiere un 0800; Plivo descartado para entrante; troncal local descartada para el primer corte (exige centralita y servidor WebRTC propios).
2. **Registro de llamadas.** Una tabla `calls` propia de la organización (FORCE RLS, política por organización, FK compuestas con `organization_id`, permisos por columna como sus hermanas, entrada en `TENANT_TABLES`): dirección, canal (`WHATSAPP_CALL`, `PSTN`), `contact_id`, `conversation_id` opcional, `agent_user_id`, propósito, inicio, contestada, fin, duración, resultado, id del proveedor, marca de aviso de grabación y clave del objeto de la grabación (ADR-008). Se escribe solo desde webhooks firmados e idempotentes por id del proveedor (patrón de ADR-029 y ADR-040). Números enmascarados en logs y auditoría solo con ids (ADR-011). Permisos `calls.view` y `calls.make` con alcance; escuchar una grabación, permiso propio.
3. **Requisito: consentimiento `PHONE` antes de cualquier llamada saliente comercial.** Antes de marcar una llamada saliente con propósito comercial (`MARKETING`, `PROMOTIONS`, `FOLLOW_UP` o `ALL_PROACTIVE`), por telefonía **o por la WhatsApp Calling API**, el CRM comprueba en el servidor, justo antes de pedir la llamada al proveedor, que existe una fila de `contact_consents` del contacto con **canal `PHONE`, estado `GRANTED`** y ese propósito (o `ALL_PROACTIVE`), con su fuente y evidencia. Sin esa fila, la llamada no sale (`CONSENT_MISSING`) y el botón queda deshabilitado con el motivo. Una revocación en `PHONE` o `ANY` para ese propósito o `ALL_PROACTIVE` gana siempre (`CONSENT_REVOKED`) y rige en el acto, como en ADR-010 §2.7. En WhatsApp hace falta además el permiso de llamada de Meta: uno no sustituye al otro. Solo queda fuera **devolver una llamada que el cliente acaba de iniciar** (propósito de atención, no comercial). La «llamada única para pedir consentimiento» del Reglamento **no** se implementa mientras la asesoría no confirme que sigue vigente.
4. **Grabación apagada por omisión.** Si el propietario la enciende: aviso al inicio de cada llamada (responsable, finalidad y cómo seguir sin grabar; en WhatsApp, el anuncio nativo de Meta con la finalidad), marca de aviso en la fila, retención fija decidida por el propietario con borrado automático, descarga a nuestro almacenamiento (ADR-008) antes de que caduque en el proveedor, acceso con permiso propio y auditoría. Ninguna grabación ni transcripción va a la IA sin otro ADR.
5. **Nada se contrata** ni se activa (proveedor, número, Calling API) hasta que el propietario acepte este ADR, elija el proveedor y apruebe el costo de una prueba.

## Alternatives considered

| Alternativa                                                | Por qué no                                                                                                  |
| ---------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| Esperar llamadas de Instagram o TikTok                     | No hay API de llamadas documentada                                                                          |
| Messenger Calling                                          | Perú no está en la lista de países                                                                          |
| Solo Twilio                                                | Sin número local de Lima confirmado y con un 0800 caro (US$135/mes más US$0,40/min entrante)                |
| Plivo                                                      | No admite llamadas entrantes en Perú                                                                        |
| Troncal SIP de un operador local                           | Exige operar una centralita y un servidor WebRTC propios; precio por cotización                             |
| Centralita física o softphone fuera del CRM                | Sin historial ligado al contacto ni control de consentimiento                                               |
| Usar el permiso de llamada de WhatsApp como consentimiento | El permiso de Meta no prueba el consentimiento expreso que pide la Ley 32323 ni queda en `contact_consents` |
| Grabar siempre                                             | Riesgo legal y de datos sin necesidad demostrada                                                            |

## Consequences

- El historial de llamadas vive junto al cliente y a la conversación, y el consentimiento se comprueba en el servidor antes de marcar.
- La Calling API depende de resolver el número de WhatsApp (bloqueo, coexistencia y límite de 2 000 por día).
- Un proveedor de telefonía es un tercero más con datos personales: entra en el aviso de privacidad y en el inventario de encargados.
- La investigación caduca: los precios y las reglas de Meta se vuelven a consultar al planificar el primer corte.

## Decisiones requeridas del propietario

| #      | Decisión                                                      | Recomendación                                                               |
| ------ | ------------------------------------------------------------- | --------------------------------------------------------------------------- |
| D-LL-1 | Cuándo                                                        | `release:later`, después de R1 y con el número de WhatsApp resuelto         |
| D-LL-2 | Primero WhatsApp Calling o líneas telefónicas                 | WhatsApp Calling                                                            |
| D-LL-3 | Prueba pagada de un proveedor (Zadarma o Telnyx)              | No ahora; cuando se planifique la fase, con tope de gasto                   |
| D-LL-4 | Grabación por omisión y retención                             | Apagada; si se enciende, aviso al inicio y retención corta (p. ej. 30 días) |
| D-LL-5 | Revisión legal (Ley 32323, Ley 29733 y Reglamento, grabación) | Con la asesoría antes del primer corte                                      |
