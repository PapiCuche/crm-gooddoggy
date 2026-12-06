# Llamadas comerciales: proveedores para Perú, WhatsApp Calling y nota legal

- **Work item:** F7d-00 ([#1297](https://github.com/PapiCuche/crm-gooddoggy/issues/1297)). Fase 7d de [phase-7.md](../phases/phase-7.md), `release:later`.
- **Pregunta:** ¿cómo podría Good Doggy CRM hacer y recibir llamadas de clientes en Perú desde el Inbox o la ficha 360°, cuánto costaría y qué exige la ley peruana antes de llamar o de grabar?
- **Conclusión:** primero la **WhatsApp Business Calling API** cuando el número de la tienda esté en Cloud API con el límite de mensajería exigido (las llamadas que inicia el cliente son gratis); una troncal SIP o API de voz con WebRTC para números peruanos solo después de una prueba aprobada por el propietario entre **Zadarma** y **Telnyx**. Ninguna llamada saliente comercial sin una fila de `contact_consents` en `GRANTED` para el canal `PHONE`, y ninguna grabación sin aviso. Decisión propuesta en [ADR-056](../adr/ADR-056-llamadas-comerciales.md) (`Proposed`).
- **ADRs relacionados:** [ADR-010](../adr/ADR-010-messaging-policy.md), [ADR-029](../adr/ADR-029-whatsapp-cloud-api-channel.md), [ADR-032](../adr/ADR-032-whatsapp-coexistence.md), [ADR-035](../adr/ADR-035-instagram-messenger-channels.md), [ADR-039](../adr/ADR-039-tiktok-channel.md), [ADR-040](../adr/ADR-040-social-ingress-key-per-account.md), [ADR-008](../adr/ADR-008-object-storage.md), [ADR-011](../adr/ADR-011-observability-and-logs.md).

Este documento no contiene ningún número de teléfono, cuenta, dominio, id ni dato de la tienda o de sus clientes. Durante la investigación no se creó ninguna cuenta, no se pidió ningún número, no se contactó a ningún proveedor y no se hizo ninguna prueba pagada. **No es asesoría legal:** la [nota legal](#5-nota-legal-insumo-para-la-asesoría) es un insumo para la asesoría del propietario.

## 0. Cómo leer las marcas y las cifras

| Marca               | Significado                                                                                    |
| ------------------- | ---------------------------------------------------------------------------------------------- |
| **CONFIRMADO**      | Leído en la página oficial del proveedor o de la norma, completa, en la fecha indicada.        |
| **ÍNDICE / PRENSA** | Leído en el texto que indexa el buscador o en una nota de prensa, no en la fuente primaria.    |
| **NO VERIFICADO**   | La página oficial no lo muestra (precio por cotización, selector por JavaScript) o no se leyó. |
| **SUPUESTO**        | Deducción nuestra a partir de lo anterior.                                                     |

- Todas las cifras están en **dólares de EE. UU. (USD)** tal como las publica cada proveedor, sin IGV salvo que la página diga lo contrario (Zadarma dice «including taxes»).
- **Fecha de consulta de todas las fuentes: 2026-12-06.** Los precios cambian: se vuelven a consultar antes de cualquier prueba o contrato.
- Las fuentes numeradas están en [§8](#8-fuentes).

## 1. Qué canales dan llamadas

Las API de **mensajería** que usa hoy el CRM (WhatsApp Cloud API, Messenger, Instagram y TikTok) **no incluyen llamadas**. Solo hay API de llamadas oficiales aparte:

| Canal            | API oficial de llamadas                                                                                                            | Perú                                                                                                                                               | Marca                                       |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------- |
| WhatsApp         | **WhatsApp Business Calling API** (sobre Cloud API) [W1]                                                                           | Llamadas del usuario: donde esté Cloud API. Llamadas de la empresa: todos salvo EE. UU., Canadá, Egipto, Vietnam y Nigeria (Perú no está excluido) | **CONFIRMADO**                              |
| Messenger        | **Messenger Calling API** [M1]                                                                                                     | **No:** solo páginas de 41 países, Perú no está en la lista                                                                                        | **CONFIRMADO**                              |
| Instagram        | Ninguna documentada                                                                                                                | —                                                                                                                                                  | **NO VERIFICADO** (búsqueda sin resultados) |
| TikTok           | Ninguna documentada (la Business Messaging API es solo mensajes, ver [tiktok-business-messaging.md](tiktok-business-messaging.md)) | —                                                                                                                                                  | **NO VERIFICADO** (búsqueda sin resultados) |
| Telefonía (PSTN) | Troncal SIP o API de voz de un proveedor, con WebRTC para el navegador                                                             | Números peruanos según el proveedor ([§3](#3-proveedores-de-telefonía-para-perú))                                                                  | Ver §3                                      |

## 2. WhatsApp Business Calling API

### 2.1 Requisitos (CONFIRMADO [W1])

- El número del negocio está **en Cloud API**, «not the WhatsApp Business app».
- La app está suscrita al campo de webhook `calls` (salvo si se usa SIP) y a los webhooks de mensajería del número, con el permiso `whatsapp_business_messaging`.
- **Límite de mensajería de al menos 2 000 destinatarios únicos por día** (las cuentas sandbox y los números de prueba públicos están exentos).
- Las funciones de llamada activadas en la configuración de llamadas del número.
- Señalización por Graph API y webhooks con **medios WebRTC** (ICE, DTLS, SRTP), o SIP (con WebRTC o SDES) si se habilita expresamente. Códec OPUS (también PCMA y PCMU).

### 2.2 Llamadas de la empresa y permiso del usuario (CONFIRMADO [W1] [W3])

- Para llamar a un cliente, la empresa necesita **su permiso de llamada** (mensaje de solicitud libre o con plantilla, permiso al llamar él con `callback_permission_status`, o permiso permanente desde el perfil del negocio). Sin permiso, la API devuelve el error `138006` [W3].
- Límites por par empresa-usuario en producción: **1 solicitud de permiso al día y 2 por semana**; tras **2** llamadas seguidas sin contestar o rechazadas llega un aviso, y tras **4** sin contestar el permiso se **revoca** solo [W1].
- El modelo de límites por calidad (niveles de 1 000 y 15 000 intentos) solo existe para números de Colombia y México [W3]; no aplica a Perú.
- **El permiso de WhatsApp no sustituye al consentimiento de la ley peruana** ([§5](#5-nota-legal-insumo-para-la-asesoría)): el CRM pide los dos (SUPUESTO, decisión en ADR-056 §3).

### 2.3 Precios

- **«All user-initiated calls are free.»** (CONFIRMADO [W2])
- Las llamadas de la empresa se cobran por duración en **pulsos de 6 s** (el pulso empezado cuenta entero) según el país del número llamado (CONFIRMADO [W2]).
- Hay tarifario en **soles (PEN)** desde el 1 de abril de 2026, con actualizaciones del 1 de julio y del 1 de octubre de 2026 (CONFIRMADO [W2]). **El importe por minuto para Perú está NO VERIFICADO:** los tarifarios son enlaces (CSV y PDF) que la página no expone como texto.
- **Grabación nativa de Meta:** opcional por llamada, **gratis por ahora** («Separate pricing for recording is planned for a future date»), con un **anuncio hablado a los dos participantes** antes de grabar y la finalidad que escribe la empresa (hasta 250 caracteres); quien no consiente cuelga. La grabación se puede descargar durante **7 días** y luego se borra (CONFIRMADO [W4]).

### 2.4 Relación con la coexistencia (ADR-032)

- ADR-032 (`Accepted` el 2026-12-05) conecta el número de la tienda en **coexistencia**: el mismo número sigue en la app WhatsApp Business y entra a Cloud API.
- La página de la Calling API exige «Cloud API, not the WhatsApp Business app» y **no menciona la coexistencia**. **Si la Calling API funciona en un número en coexistencia está NO VERIFICADO**; se comprueba en la consola de Meta antes de planificar el primer corte.
- El número de prueba está bloqueado (`131031`) y el real todavía no alcanza el límite de 2 000 destinatarios por día (SUPUESTO: depende de la calidad y el volumen del número). Hasta resolver las dos cosas, la Calling API no está al alcance.

## 3. Proveedores de telefonía para Perú

Leyenda: «—» = no aplica; **NV** = NO VERIFICADO (la página oficial no lo muestra o el precio es por cotización).

| Proveedor                                | Números peruanos                                                                            | Requisitos                                                                                                              | Entrante / saliente                            | Número / mes                                                                   | Minuto entrante                         | Saliente a móvil PE                     | Saliente a fijo PE (Lima)               | Cargo WebRTC                                           | Grabación y almacenamiento                                         | API de registros                                                         | Fuente         |
| ---------------------------------------- | ------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------- | ------------------------------------------------------------------------------ | --------------------------------------- | --------------------------------------- | --------------------------------------- | ------------------------------------------------------ | ------------------------------------------------------------------ | ------------------------------------------------------------------------ | -------------- |
| **Twilio**                               | 0800 (uso dentro de Perú, entrante y saliente); locales de Lima y móviles **NV**            | NV (la guía de Perú no lista requisitos; saliente «N/A»)                                                                | Sí / sí (identificador local «non-guaranteed») | 0800: **135,00**; local **NV**                                                 | 0800: **0,3986**; local **NV**          | **0,0740**                              | **0,1651**                              | **0,0040** por tramo (Voice SDK)                       | **0,0025**/min; almacenamiento **0,0005**/min-mes                  | Sí (API REST de voz; NV en esta revisión)                                | [T1] [T2]      |
| **Telnyx**                               | Locales («desde 13,50»); nacionales, móviles y 0800 **NV**                                  | NV                                                                                                                      | Sí / sí                                        | Local desde **13,50**                                                          | **0,002** + tarifa SIP de Perú (**NV**) | **0,002** + tarifa SIP de Perú (**NV**) | **0,002** + tarifa SIP de Perú (**NV**) | **0,002**                                              | **0,002**/min; almacenamiento **0**                                | Sí (Voice API; NV en esta revisión)                                      | [X1] [X2]      |
| **Plivo**                                | **Sin entrante** en Perú (locales, móviles y SDK: «Not Supported»); precio de número **NV** | NV                                                                                                                      | **No** / sí                                    | NV                                                                             | —                                       | **0,0330**                              | **0,0125** (Lima)                       | **0,0033** (SDK y SIP, saliente)                       | **0**/min; almacenamiento gratis 90 días, luego **0,0004**/min-mes | NV                                                                       | [P1]           |
| **Zadarma**                              | **Lima (+51 1)**, otras ciudades y 0800 (número asignado al azar)                           | **Solo empresas en Perú:** registro de la empresa, documento de identidad y recibo de servicio de la ciudad (≤ 6 meses) | Sí / sí                                        | Lima **5,00** (sin cargo de alta; incluido en los planes Office y Corporation) | **Gratis**                              | **0,02** (Standard; 0,016 Economy)      | **0,01** (Standard; 0,008 Economy)      | NV (existe un widget WebRTC con clave por API)         | Grabación incluida en la centralita en la nube; almacenamiento NV  | Webhooks al inicio y fin de cada llamada y estadísticas por API (ÍNDICE) | [Z1] [Z2] [Z3] |
| **Vonage**                               | NV                                                                                          | NV                                                                                                                      | NV                                             | NV                                                                             | NV                                      | NV                                      | NV                                      | NV                                                     | NV                                                                 | NV                                                                       | [V1] (403)     |
| **Infobip**                              | NV                                                                                          | NV                                                                                                                      | NV                                             | NV (por cotización)                                                            | NV                                      | NV                                      | NV                                      | NV                                                     | NV                                                                 | NV                                                                       | [I1]           |
| **Troncal SIP local** (operador peruano) | Líneas fijas y 0800 del operador                                                            | Contrato de empresa con el operador (SUPUESTO)                                                                          | Sí / sí (SUPUESTO)                             | NV (por cotización)                                                            | NV                                      | NV                                      | NV                                      | — (hace falta un servidor WebRTC propio o de terceros) | — (la graba la centralita propia)                                  | — (la da la centralita propia)                                           | —              |

Notas de la tabla:

- **Twilio:** los cargos de Voice SDK y SIP son de 0,0040 USD por minuto **en cada sentido**; también lista transcripción a 0,0500/min. La página dice «current as of October 2026» [T1]. Su página de estado registró en agosto de 2026 fallos de llamadas desde números de Twilio hacia redes de Perú (ÍNDICE, [T3]).
- **Telnyx:** los 0,002 USD/min son el cargo de la Voice API, que se suma a la tarifa de troncal SIP por país; la tarifa de Perú y los cargos de operador («Carrier passthrough and taxes vary by destination») no aparecen en el texto de la página, que elige el país con JavaScript [X2] [X3].
- **Plivo:** rural fijo a 0,5030/min; «rates as of May 2026» [P1]. Sin entrante, no sirve para que el cliente llame a la tienda.
- **Zadarma:** el plan Standard factura por segundo y el Economy por minuto [Z2]. Las tarifas incluyen impuestos. El precio de los planes Office y Corporation no se leyó (**NV**). El widget WebRTC no debe ir en un dominio público: cualquiera podría llamar con la cuenta [Z3].
- **Troncal SIP local:** se descarta para el primer corte porque exige operar una centralita y un servidor WebRTC propios, fuera del alcance del servidor compartido (ADR-046).

## 4. Estimación para un caso ejemplo

Caso: **2 agentes** que llaman desde el navegador (WebRTC), **1 número**, **1 000 min salientes a móviles peruanos** y **500 min entrantes** al mes, con el **50 %** de los minutos grabado (750 min). USD al mes, sin impuestos salvo Zadarma.

| Proveedor                | Número | Entrante (500 min)               | Saliente móvil (1 000 min) | WebRTC (1 500 min)     | Grabación (750 min)                       | **Total**                                     |
| ------------------------ | ------ | -------------------------------- | -------------------------- | ---------------------- | ----------------------------------------- | --------------------------------------------- |
| Twilio (0800)            | 135,00 | 199,30                           | 74,00                      | 6,00                   | 1,88 + 0,38 almacenamiento                | **≈ 416,55**                                  |
| Telnyx (local)           | 13,50  | 1,00 + tarifa PE (NV)            | 2,00 + tarifa PE (NV)      | 3,00                   | 1,50                                      | **≈ 21,00 + tarifas de Perú NV**              |
| Plivo                    | NV     | **no admite entrante**           | 33,00                      | 3,30 (solo saliente)   | 0,00                                      | **≈ 36,30 + número NV, sin entrante**         |
| Zadarma (Lima, Standard) | 5,00   | 0,00                             | 20,00                      | NV                     | incluida                                  | **≈ 25,00 + WebRTC NV** (impuestos incluidos) |
| WhatsApp Calling API     | —      | **0,00** (las inicia el cliente) | 1 000 min × tarifa PE (NV) | — (incluido en la API) | 0,00 (grabación nativa, gratis por ahora) | **tarifa de Perú NV**                         |

SUPUESTO: con WhatsApp Calling, si la mayoría de las llamadas las inicia el cliente desde el chat, el costo baja casi a cero; lo que cuesta es llamar la empresa, y eso exige además el permiso del cliente en WhatsApp y el consentimiento del CRM.

## 5. Nota legal (insumo para la asesoría)

**No es asesoría legal.** Resume normas y lecturas públicas para que el propietario las revise con su asesoría antes del primer corte (decisión D-LL-5 de ADR-056).

| Norma                                                                                                                                                                        | Qué dice (resumen)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | Marca                      |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| Constitución, art. 2 inc. 10                                                                                                                                                 | Secreto e inviolabilidad de las comunicaciones y documentos privados.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | Conocido; texto no releído |
| **Ley 32323** (firmada el 2025-05-07, publicada en El Peruano el **2025-05-09**), que modifica el art. 58.1 e) del Código de Protección y Defensa del Consumidor (Ley 29571) | Prohíbe emplear centros de llamada, sistemas de llamado telefónico, SMS o mensajes electrónicos masivos para promover productos y servicios y el telemercadeo «a consumidor alguno, con la única excepción» del consumidor que, «por iniciativa propia, se contacte directamente con el proveedor y manifieste su consentimiento libre, previo, informado, expreso e inequívoco de ser contactado a través de un número telefónico». El consentimiento «puede ser revocado, con efecto inmediato y sin expresión de causa». Su vulneración «es considerada infracción muy grave». Añade el 58.3 (reglas del Estado sobre mensajes y llamadas) y pide normas complementarias en 60 días. | **CONFIRMADO** [L1] [L2]   |
| Ley 29733 (protección de datos personales) y su Reglamento, **D.S. 016-2024-JUS** (vigente desde el 2025-03-31)                                                              | La voz grabada y el número de teléfono son datos personales: informar al titular (responsable, finalidad, derechos) y tratar solo para la finalidad informada. El **art. 26 del Reglamento** permite **una única llamada** para pedir el consentimiento inicial de uso publicitario, con datos de fuente lícita, sin ofrecer productos en esa llamada; tras una negativa no se vuelve a llamar con ese fin.                                                                                                                                                                                                                                                                             | **PRENSA** [L3]            |
| Relación entre la Ley 32323 y el art. 26 del Reglamento                                                                                                                      | Una lectura doctrinaria publicada en El Peruano sostiene que la Ley 32323, de rango legal, habría derogado tácitamente el mecanismo de primer contacto del Reglamento. No es un pronunciamiento oficial.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | **ÍNDICE** [L4]            |
| Aplicación por Indecopi                                                                                                                                                      | Indecopi sanciona llamadas y comunicaciones comerciales sin consentimiento vigente bajo el art. 58.1 e) (resoluciones de 2025 con multas de cientos de UIT).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | **PRENSA / ÍNDICE** [L5]   |
| Grabación por una de las partes                                                                                                                                              | Se suele aceptar cuando una parte graba su propia conversación con aviso; su encaje con los arts. 161–162 del Código Penal (violación e interferencia de comunicaciones) no se verificó.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | **NO VERIFICADO**          |

Lo que esto pide al CRM (SUPUESTO, recogido en ADR-056):

1. **Saliente comercial solo con consentimiento previo y expreso** registrado en `contact_consents` (canal `PHONE`, estado `GRANTED`, con su fuente y su evidencia), obtenido después de que el cliente contactó por su cuenta. Sin fila, no se llama: la «llamada única para pedir consentimiento» del Reglamento **no** se implementa mientras la asesoría no confirme que sigue vigente.
2. **Revocación inmediata:** una revocación en `PHONE` o `ANY` bloquea la siguiente llamada, sin esperar a nada.
3. **Devolver una llamada** que el cliente acaba de hacer (atención, no promoción) no es una llamada comercial; el CRM la distingue por el propósito.
4. **Grabación solo con aviso al inicio** (responsable, finalidad, opción de seguir sin grabar), retención fija y acceso con permiso y auditoría.
5. El proveedor de telefonía es un encargado del tratamiento más: entra en el aviso de privacidad.

## 6. Qué falta verificar antes de un primer corte

- La tarifa de Perú de la WhatsApp Calling API (tarifario PEN en CSV o PDF).
- Si la Calling API funciona en un número en coexistencia (ADR-032).
- La tarifa SIP de Perú y los cargos de operador de Telnyx (consola o ventas).
- El precio de los planes de Zadarma, el cargo del widget WebRTC y el formato de sus webhooks.
- La disponibilidad de números locales de Lima en Twilio y sus requisitos.
- Vonage e Infobip (precios por cotización).
- La lectura de la asesoría sobre la Ley 32323, el art. 26 del Reglamento y la grabación.

## 7. Recomendación

1. **WhatsApp Calling primero**, cuando el número esté en Cloud API, alcance 2 000 destinatarios por día y se confirme la coexistencia. Es el canal que los clientes ya usan, las llamadas que ellos inician son gratis, la grabación nativa trae su propio anuncio y la llamada queda en la misma conversación del Inbox.
2. **Telefonía después**, con una prueba aprobada por el propietario entre **Zadarma** (número de Lima barato y entrante gratis, pero pide documentos de una empresa peruana) y **Telnyx** (API y WebRTC baratos, tarifa de Perú sin verificar). **Twilio** solo si se quiere un 0800 (US$135/mes más US$0,40/min entrante). **Plivo** descartado: no admite entrante en Perú.
3. Nada se contrata ni se activa hasta que el propietario acepte ADR-056.

## 8. Fuentes

Todas consultadas el **2026-12-06**.

- [W1] Meta, WhatsApp Calling API, requisitos, disponibilidad y límites: <https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/>
- [W2] Meta, precios de la Calling API: <https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/pricing/>
- [W3] Meta, llamadas iniciadas por la empresa: <https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/business-initiated-calls>
- [W4] Meta, grabación de llamadas: <https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/call-recording/>
- [M1] Meta, Messenger Calling API (países): <https://developers.facebook.com/documentation/business-messaging/messenger-platform/calling>
- [T1] Twilio, precios de voz para Perú: <https://www.twilio.com/en-us/voice/pricing/pe>
- [T2] Twilio, guía de voz para Perú: <https://www.twilio.com/en-us/guidelines/pe/peru--voice-guidelines---twilio>
- [T3] Twilio, incidente de voz en Perú (agosto de 2026, visto en el buscador): <https://status.twilio.com/incidents/c43qy8xqstjz>
- [X1] Telnyx, números de Perú: <https://telnyx.com/phone-numbers/peru.md>
- [X2] Telnyx, precios de la Voice API: <https://telnyx.com/pricing/call-control/pe>
- [X3] Telnyx, precios de SIP por país (sin tarifa de Perú en el texto): <https://telnyx.com/pricing/elastic-sip/pe>
- [P1] Plivo, precios de voz para Perú: <https://www.plivo.com/voice/pricing/pe/>
- [Z1] Zadarma, números de Lima: <https://zadarma.com/en/tariffs/numbers/peru/lima/>
- [Z2] Zadarma, tarifas de llamadas a Perú: <https://www.zadarma.com/en/tariffs/calls/peru/>
- [Z3] Zadarma, API, webhooks y widget WebRTC (visto en el buscador): <https://zadarma.com/support/api/> y <https://zadarma.com/support/instructions/crm-zadarma/>
- [V1] Vonage, precios de voz (respondió 403): <https://www.vonage.com/communications-apis/voice/pricing/>
- [I1] Infobip, precios (sin cifras de Perú): <https://www.infobip.com/pricing>
- [L1] Ley 32323, texto en El Peruano: <https://busquedas.elperuano.pe/api/visor_html/2397811-2>
- [L2] Ley 32323, ficha con la fecha de publicación: <https://busquedas.elperuano.pe/dispositivo/NL/2397811-2>
- [L3] El Peruano, nuevo Reglamento de la Ley 29733 y llamadas comerciales: <https://elperuano.pe/noticia/267273-llamadas-comerciales-sin-tu-permiso-conozca-el-nuevo-reglamento-que-protege-tus-datos>
- [L4] El Peruano, Ley 32323 y consentimiento expreso (visto en el buscador): <https://elperuano.pe/noticia/273332-protege-tus-datos-ley-no-32323-prohibe-publicidad-sin-tu-consentimiento-expreso>
- [L5] El Peruano, Indecopi sanciona llamadas comerciales sin permiso vigente (visto en el buscador): <https://elperuano.pe/noticia/298682-no-es-no-indecopi-sanciona-las-llamadas-comerciales-sin-permiso-vigente-enterate-aqui>
