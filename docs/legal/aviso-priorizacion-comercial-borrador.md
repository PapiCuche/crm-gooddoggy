# Aviso sobre la priorización comercial interna: borrador técnico (D-SI-3)

- **Estado:** **BORRADOR** para que el propietario lo revise con su asesoría legal. **No está publicado, no está aprobado** y no debe publicarse tal cual. Nadie lo aprueba ni lo publica en nombre del propietario.
- **Work item:** #1292 (F5-10p). Decisión del propietario D-SI-3 y enmienda E1 de [ADR-050](../adr/ADR-050-sales-priority-motor-a.md) (registro del 2026-11-26, #1166). Sigue el patrón del [borrador del aviso de IA](aviso-ia-tratamiento-datos-borrador.md) ([ADR-034](../adr/ADR-034-ai-copilot-first.md) §13, D-F8-04). Auditoría: [ADR-011](../adr/ADR-011-observability-and-logs.md).
- **Comprobado contra ADR-050** (`Accepted`, 2026-11-26) en `main` `94c9acd1` (2026-12-06). **El código de la serie F5-10 todavía no está en `main`**: espera a R0 (#760, D-SI-4). Por eso la Parte 2 enlaza cada afirmación con la sección de ADR-050 que la sostiene y con el work item que la implementará; las rutas de código se añaden cuando existan. Lo único que ya está en `main` es la anotación de «pidió una persona» que la priorización leerá (fila 10).
- **Interruptor:** hasta que la asesoría revise este texto y el propietario lo publique, `SALES_INTEL_ENABLED` sigue apagado en producción (D-SI-3, E1). Encenderlo es una operación del propietario, no de este documento.

> **Esto no es asesoría legal.** Es un insumo técnico que describe lo que hará el software según el diseño aceptado. Si el texto basta para cumplir la Ley N.º 29733, su reglamento y cualquier otra norma aplicable, lo decide la asesoría legal del propietario. Ningún dato real de la empresa, de clientes, de cuentas ni de dominios aparece aquí: el repositorio es público. Cada dato de la empresa es un marcador «[ASÍ]» que el propietario completa fuera del repositorio.

## Por qué un archivo aparte y no una sección del aviso de IA

1. **La priorización no es IA.** El aviso existente se titula «Aviso sobre el uso de inteligencia artificial»; poner esto dentro haría pensar al cliente que una IA calcula su prioridad, justo lo que el texto tiene que negar.
2. **Se encienden por separado.** El aviso de IA acompaña a `AI_ENABLED` y a la confirmación `notice_confirmed`; este, a `SALES_INTEL_ENABLED` (E1). Pueden publicarse en fechas distintas.
3. **El aviso de IA tiene su propia comprobación** contra otro commit de `main`: su texto cita las filas de su Parte 2 por número («fila 28») y ADR-050 lo enlaza por número de línea. Una sección nueva movería ambas referencias.

Al publicar, la asesoría puede fundir ambos textos en la política de privacidad general; este archivo no lo impide.

## Cómo se usa este documento

1. **Parte 1:** el texto para los clientes. Es lo único que se publica, una vez revisado y con los marcadores resueltos.
2. **Parte 2:** tabla interna. Cada afirmación de la Parte 1 y la sección de ADR-050 que la sostiene. **No se publica.**
3. **Parte 3:** lista de verificación para la asesoría y para el propietario.
4. **Parte 4:** límites conocidos que el texto no puede prometer.

Marcadores:

- «[PENDIENTE: …]»: lo decide la asesoría o el propietario (base legal, plazos, cómo se atiende una oposición, redacción). **No se publica con el marcador.** A diferencia del aviso de IA, aquí «[PENDIENTE]» marca una decisión externa, como pide #1292.
- «[CONFIRMAR: …]»: una frase que depende de código que todavía no está en `main`. Se comprueba contra el código cuando llegue el work item que se cita; si no llega, se quita.
- «[MAYÚSCULAS]»: un dato de la empresa que el propietario completa fuera del repositorio.

---

## Parte 1. Texto del aviso (borrador para clientes)

### Aviso sobre la priorización interna de la atención comercial

Versión «[VERSIÓN]». Vigente desde «[FECHA DE PUBLICACIÓN]».

#### 1. Quién es responsable de tus datos

«[RAZÓN SOCIAL]», con RUC «[RUC]» y domicilio en «[DOMICILIO]» (en adelante, «nosotros»), es responsable del tratamiento de tus datos personales. Este aviso completa nuestra «[POLÍTICA DE PRIVACIDAD GENERAL: enlace]» y explica solo cómo ordenamos internamente el trabajo de atención comercial.

#### 2. Qué es la priorización comercial interna

Nuestro sistema de gestión de clientes calcula, con **reglas fijas**, un orden de trabajo para nuestro equipo: a quién conviene atender primero y por qué. El resultado es un puntaje de 0 a 100, una categoría (alta, media o baja) y una explicación en palabras, por ejemplo «escribió hace 3 h y todavía espera respuesta» o «tiene una cotización por enviar».

**El puntaje sirve para ordenar el trabajo; no es una probabilidad de compra** ni una calificación de tu persona.

Para calcularlo usamos solo hechos que ya están registrados en nuestro sistema sobre nuestra relación contigo:

- **Tus conversaciones con nosotros:** si nos escribiste y todavía esperas respuesta, y desde cuándo; si nuestra última respuesta no te llegó; y si está anotado que pediste que te atienda una persona (punto 3).
- **Tus cotizaciones:** si hay una por enviar, enviada sin respuesta, por vencer, aceptada y sin la venta cerrada, vencida hace poco o rechazada hace poco.
- **Los cobros y seguimientos** que nuestro equipo tiene pendientes contigo, y sus fechas.
- **Las oportunidades de venta** que nuestro equipo registró para ti: si avanzaron de etapa, la probabilidad que les asignó nuestro equipo, si su próxima acción ya venció y si llevan días sin actividad.
- «[CONFIRMAR: solo cuando esté activa la señal de F5-10i (#1197); si no, se quita]» Si volvió a haber stock de un producto de una oportunidad tuya abierta.

De cada hecho usamos **qué es, cuándo ocurrió y, si lo tiene, el número del documento** (por ejemplo, el de una cotización); nunca su contenido.

#### 3. Qué no es

- **No lee tus mensajes.** No usa el texto de tus mensajes ni de nuestras notas internas, los títulos o descripciones de tareas y oportunidades, ni el contenido de fotos, audios o documentos.
- **Una única excepción: si pediste que te atienda una persona.** Usamos solo que esa anotación existe y cuándo se hizo, nunca su motivo. La anotación la hace una persona de nuestro equipo o, cuando usamos el asistente de IA en tu conversación, el propio sistema al detectar el pedido; eso lo explica nuestro «[AVISO SOBRE EL USO DE IA: enlace]».
- **No es inteligencia artificial.** Son reglas fijas: con los mismos datos y en el mismo momento, el resultado es siempre el mismo. No usa ningún modelo de IA y el cálculo no envía tus datos a ningún proveedor.
- **No decide nada sobre ti.** No aprueba ni rechaza pedidos, no cambia precios, descuentos ni condiciones, no modifica tus cotizaciones ni tus datos, no te envía mensajes y no asigna ni cierra conversaciones. Solo ordena una lista de trabajo interna: decide siempre una persona de nuestro equipo, que además puede confirmar, ajustar o descartar la prioridad calculada.
- **No usa datos de otros clientes** para calcular la tuya.

Su efecto es el orden en que nuestro equipo atiende sus pendientes; el cálculo no cambia lo que te ofrecemos.

#### 4. Para qué

Para que nadie que espera respuesta o tiene un trámite pendiente con nosotros (una cotización, un cobro, un seguimiento) quede olvidado, y para atender primero lo más urgente. «[PENDIENTE: el propietario confirma si añade «No usamos la prioridad para publicidad ni la compartimos con terceros» y la asesoría revisa su alcance; ver la Parte 3]».

#### 5. Base del tratamiento

«[PENDIENTE: base de legitimación que indique la asesoría legal para este uso de tus datos]».

#### 6. Qué guardamos y cuánto tiempo

- **El resultado del cálculo:** el puntaje, la categoría y la lista de hechos usados (su código, su fecha y el número o el identificador interno del documento), sin texto libre ni nombres. Se recalcula cuando cambian tus datos o cuando el paso del tiempo cambia una regla, y se borra cuando ya no queda ningún hecho que considerar. «[CONFIRMAR: F5-10d1 (#1189) y F5-10d2 (#1190)]» «[PENDIENTE: si la asesoría pide un plazo máximo además de ese borrado]».
- **Las revisiones de nuestro equipo:** quién confirmó, ajustó o descartó tu prioridad, cuándo, con qué motivo de una lista cerrada y, si la escribe, una nota interna breve. Un ajuste deja de valer solo cuando cambia tu situación o, como mucho, a los 30 días; el registro de la revisión se conserva «[PENDIENTE: plazo de conservación]».
- **El registro de auditoría** de esas revisiones (identificadores, decisión, categoría antes y después, motivo y versión del cálculo; la nota no se copia): «[PENDIENTE: plazo de conservación]».
- **Tus conversaciones, cotizaciones, tareas y oportunidades** se conservan según nuestra «[POLÍTICA DE PRIVACIDAD GENERAL]». Este aviso no lo cambia.

#### 7. Quién ve la prioridad

Solo las personas de nuestro equipo con permiso para verla, y cada una solo la de los clientes que su permiso ya le deja ver. En la explicación, cada persona ve solo los hechos de documentos que ya puede ver.

#### 8. Tus derechos y cómo ejercerlos

De acuerdo con la Ley N.º 29733, Ley de Protección de Datos Personales, y su reglamento, «[PENDIENTE: cita exacta; el vigente sería el D.S. 016-2024-JUS (vigente desde el 31 de marzo de 2025); la asesoría confirma la cita y cualquier número de artículo]», puedes ejercer, entre otros, tus derechos de **información, acceso, rectificación, cancelación, oposición y tratamiento objetivo** «[PENDIENTE: lista completa que fije la asesoría]».

- **Tratamiento objetivo.** La prioridad no decide nada sobre ti y siempre decide una persona (punto 3). «[PENDIENTE: la asesoría confirma si esta priorización interna es o no una «decisión automatizada» en el sentido del reglamento; si lo es, esta frase cambia]». Puedes pedir que una persona de nuestro equipo revise tu prioridad.
- **Rectificación.** Si un hecho está mal (por ejemplo, una cotización que ya respondiste), pídenos que lo corrijamos: la prioridad se recalcula con el dato corregido «[CONFIRMAR: F5-10d2 (#1190)]».
- **Acceso.** Puedes pedirnos qué hechos usamos y cuál fue el resultado «[PENDIENTE: forma y plazo de la respuesta]».
- **Oposición y cancelación.** «[PENDIENTE: cómo se atiende. El diseño aceptado (ADR-050) no tiene hoy una forma de excluir a un cliente de este cálculo; ver la Parte 3 y la Parte 4. No se publica una promesa que el sistema no cumpla]».

Para ejercer tus derechos, escríbenos a «[CORREO DE CONTACTO]» o «[OTRO CANAL DE CONTACTO]», indicando «[REQUISITOS DE LA SOLICITUD]». Te responderemos en «[PLAZOS LEGALES DE RESPUESTA]».

Si consideras que no atendimos tu solicitud, puedes acudir a la Autoridad Nacional de Protección de Datos Personales del Ministerio de Justicia y Derechos Humanos.

#### 9. Cambios a este aviso

Si cambian los hechos que usa la priorización o su finalidad, actualizaremos este aviso y su versión antes de aplicar el cambio. Si algún día usamos inteligencia artificial para interpretar el texto de las conversaciones con este fin, lo diremos aquí antes de empezar. «[PENDIENTE: si un cambio de pesos o umbrales sin hechos nuevos pide una versión nueva del aviso]».

---

## Parte 2. Tabla interna: cada afirmación y lo que la sostiene (no publicar)

«Diseño» significa que lo decide ADR-050 (`Accepted`) y que todavía no hay código en `main` (`94c9acd1`): la columna «Work item» dice cuál lo implementará, y al llegar se añade la ruta y se cambia el estado a «Verificado». Las secciones son de ADR-050 salvo que se diga otra cosa.

| #   | Afirmación (punto del aviso)                                                                                                            | Lo que la sostiene                                                                                                                                                                                                                                               | Work item                       | Estado                                                                                                                                                         |
| --- | --------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Reglas fijas que dan un puntaje de 0 a 100, una categoría y una explicación en palabras (2)                                             | §1 (función pura y determinista), §3 (puntaje y categoría), §4 (explicación en es-PE)                                                                                                                                                                            | F5-10a (#1186), F5-10b (#1188)  | Diseño                                                                                                                                                         |
| 2   | El puntaje ordena el trabajo y no es una probabilidad de compra (2)                                                                     | §1, §4 (la frase fija junto al puntaje); registro del 2026-11-26 («El puntaje de 0 a 100 no es una probabilidad de compra»)                                                                                                                                      | F5-10a, F5-10f1 (#1192)         | Diseño                                                                                                                                                         |
| 3   | Conversaciones: espera de respuesta y desde cuándo, respuesta fallida, pedido de una persona (2)                                        | §2: `UNANSWERED`, `REPLY_FAILED`, `HUMAN_REQUESTED`                                                                                                                                                                                                              | F5-10a                          | Diseño                                                                                                                                                         |
| 4   | Cotizaciones: por enviar, enviada, por vencer, aceptada sin venta, vencida o rechazada hace poco (2)                                    | §2: `QUOTE_IN_PREPARATION`, `QUOTE_SENT_AWAITING`, `QUOTE_EXPIRING`, `QUOTE_ACCEPTED_OPEN`, `QUOTE_EXPIRED_RECENT`, `QUOTE_DECLINED_RECENT`                                                                                                                      | F5-10a                          | Diseño                                                                                                                                                         |
| 5   | Cobros y seguimientos pendientes y sus fechas (2)                                                                                       | §2: `PAYMENT_PENDING`, `FOLLOW_UP_OVERDUE`, `FOLLOW_UP_DUE_TODAY`                                                                                                                                                                                                | F5-10b                          | Diseño                                                                                                                                                         |
| 6   | Oportunidades: avance de etapa, probabilidad asignada por el equipo, próxima acción vencida, días sin actividad (2)                     | §2: `OPPORTUNITY_ADVANCED`, `OPPORTUNITY_HIGH_PROBABILITY` (el campo `probability` que fija el equipo), `OPPORTUNITY_NEXT_ACTION_DUE`, `OPPORTUNITY_STALE`                                                                                                       | F5-10b                          | Diseño                                                                                                                                                         |
| 7   | Stock de un producto de una oportunidad abierta (2)                                                                                     | §2: `STOCK_BACK` (solo inventario local, ADR-028)                                                                                                                                                                                                                | F5-10i (#1197)                  | Diseño; la frase lleva «[CONFIRMAR]» porque es el último corte de la serie                                                                                     |
| 8   | De cada hecho: qué es, cuándo y el número del documento; nunca su contenido (2)                                                         | §2 (código, fuente `{type, id}` y `at`), §4 (la API devuelve códigos y parámetros, nunca frases ni texto libre), §5 (`signals` sin texto libre ni nombres)                                                                                                       | F5-10a, F5-10d1 (#1189)         | Diseño                                                                                                                                                         |
| 9   | No usa el texto de mensajes, notas, títulos, descripciones ni adjuntos (3)                                                              | §2 («Prohibido en Motor A» y reglas por palabras clave descartadas), §4 (los títulos no se muestran), «Security implications» (sin texto de clientes en tablas, outbox, auditoría ni logs); D-SI-3                                                               | F5-10a                          | Diseño                                                                                                                                                         |
| 10  | Excepción: el pedido de una persona; solo que existe y cuándo, nunca el motivo; puede anotarlo el equipo o el sistema del asistente (3) | §2 fila `HUMAN_REQUESTED` («nunca el motivo `UPSET`»), D-SI-3. En `main`: `backend/apps/conversations/attention.py` (`request_human`, que fija `human_requested_at`) y `backend/apps/ai_agents/detectors.py` (el detector del copiloto); punto 2 del aviso de IA | F5-10a (la lectura)             | La anotación: **verificado** en `main` (`94c9acd1`). Que la prioridad no use el motivo: diseño                                                                 |
| 11  | No es IA, es determinista y el cálculo no envía datos a ningún proveedor (3)                                                            | §1 (sin base de datos, sin red, sin reloj propio; mismas entradas y `now`, mismo resultado, con prueba de propiedad); «Consequences» («sin IA y sin salida de datos»); §12 (Motor B apagado)                                                                     | F5-10a                          | Diseño                                                                                                                                                         |
| 12  | No decide, no cambia precios, condiciones, cotizaciones ni datos, no envía mensajes, no asigna ni cierra (3)                            | §1 (`apps.sales_intel` no escribe en ningún otro módulo; contrato `protected` de import-linter), §6 (`refresh_contact` solo hace upsert o borra su fila), «Security implications» (Ley 29733: «una persona decide siempre»)                                      | F5-10a, F5-10d1                 | Diseño                                                                                                                                                         |
| 13  | Una persona puede confirmar, ajustar o descartar la prioridad, sin borrar el cálculo (3)                                                | §7 (`CONFIRMED`, `OVERRIDDEN`, `DISMISSED`; la API devuelve `computed` y `effective`)                                                                                                                                                                            | F5-10g (#1194), F5-10g2 (#1195) | Diseño                                                                                                                                                         |
| 14  | No usa datos de otros clientes (3)                                                                                                      | §2 («Prohibido en Motor A: … datos de otros contactos»); §1 (unidad: el contacto)                                                                                                                                                                                | F5-10a                          | Diseño                                                                                                                                                         |
| 15  | Su efecto es el orden de la atención; el cálculo no cambia lo que se ofrece (3)                                                         | §1 («para ordenar el trabajo»), §8 (lista y orden), fila 12                                                                                                                                                                                                      | F5-10e (#1191), F5-10f1         | Diseño. La segunda mitad depende de que nadie use la prioridad para cambiar condiciones a mano: es un proceso del equipo, no una garantía del código (Parte 4) |
| 16  | Finalidad: que nadie quede olvidado y atender primero lo urgente (4)                                                                    | «Context» (el hueco: nadie ve a quién atender primero y por qué), §1                                                                                                                                                                                             | —                               | Diseño                                                                                                                                                         |
| 17  | El resultado guardado: puntaje, categoría y hechos con código, fecha y número o id; sin texto libre ni nombres (6)                      | §5 (`sales_priorities`: `score`, `category`, `signals` `{code, kind, points, source_type, source_id, at}`, «ni texto libre ni nombres»)                                                                                                                          | F5-10d1                         | Diseño                                                                                                                                                         |
| 18  | Se recalcula por cambios y por el paso del tiempo, y se borra sin hechos (6)                                                            | §5 («una fila sin señales se borra»; «se puede vaciar y reconstruir»), §6 (disparadores del outbox, barredor de umbrales de tiempo y reconciliación)                                                                                                             | F5-10d1, F5-10d2                | Diseño                                                                                                                                                         |
| 19  | Revisiones: quién, cuándo, motivo cerrado, nota breve; el ajuste vale hasta que cambia la situación o 30 días; se conserva (6)          | §7 (`sales_priority_reviews` de solo inserción para `crm_app`; `reason_code` de lista cerrada; `note` opcional de 500 caracteres; `expires_at` ≤ 30 días; caduca al cambiar `basis_hash`)                                                                        | F5-10g                          | Diseño                                                                                                                                                         |
| 20  | Auditoría de las revisiones sin copiar la nota (6)                                                                                      | §7 (`sales_priority.reviewed` con ids, decisión, categoría antes y después, motivo y versión; la nota como `[texto]`); ADR-011                                                                                                                                   | F5-10g                          | Diseño                                                                                                                                                         |
| 21  | Solo la ve quien tiene permiso, solo para los clientes que ya ve, y cada hecho solo si ve su documento (7)                              | §8 (`sales_priority.view` con alcance; alcance de la fila; cada señal filtrada por el permiso y el alcance de su fuente), D-SI-2, D-SI-5 (a)                                                                                                                     | F5-10a, F5-10e                  | Diseño                                                                                                                                                         |
| 22  | Pedir que una persona revise la prioridad (8)                                                                                           | §7 (revisión humana)                                                                                                                                                                                                                                             | F5-10g, F5-10g2                 | Diseño. Quién atiende el pedido es un procedimiento del propietario (Parte 3)                                                                                  |
| 23  | Un dato corregido recalcula la prioridad (8)                                                                                            | §6 (`refresh_contact` es función del estado actual; los eventos de cotizaciones, oportunidades y tareas lo disparan)                                                                                                                                             | F5-10c (#1187), F5-10d2         | Diseño                                                                                                                                                         |
| 24  | Antes de usar IA para interpretar el texto con este fin, se actualiza el aviso (9)                                                      | §12 (Motor B: necesita su propio ADR, un GO separado y, punto 7, el aviso actualizado antes de encenderlo)                                                                                                                                                       | Motor B no tiene work item      | Diseño                                                                                                                                                         |
| 25  | Nada se procesa en producción hasta revisar el aviso (encabezado)                                                                       | D-SI-3 y enmienda E1 (`SALES_INTEL_ENABLED`, apagado por omisión; apagado no hay cálculo, recálculo, barredor, reconciliación ni datos en la API)                                                                                                                | F5-10a (el interruptor)         | Diseño                                                                                                                                                         |

---

## Parte 3. Lista de verificación

**La asesoría legal:**

- [ ] **Base legal** del punto 5 y si hace falta informar o recabar algo en el canal antes de procesar.
- [ ] **¿Es una «decisión automatizada»?** Si la priorización interna lo es en el sentido de la Ley N.º 29733 y del reglamento (D.S. 016-2024-JUS, vigente desde el 31 de marzo de 2025; confirmar la cita y los números de artículo), y qué exige el derecho al tratamiento objetivo. Hechos técnicos para decidirlo:
  - son reglas deterministas sobre hechos ya registrados, sin IA y sin leer el texto (salvo la anotación de la fila 10);
  - no producen por sí mismas ningún efecto sobre el cliente: no cambian precios, condiciones, cotizaciones ni datos, ni envían mensajes (fila 12);
  - **sí ordenan una lista de trabajo:** con un puntaje bajo, un cliente puede ser atendido después que otro. Es el efecto práctico y el texto no debe ocultarlo;
  - una persona puede confirmar, ajustar o descartar la prioridad; el ajuste caduca al cambiar la situación o a los 30 días (fila 19);
  - un hecho (`HUMAN_REQUESTED`) puede venir del análisis automático del texto que hace el copiloto de IA (Parte 4).
- [ ] Si la priorización debe declararse como **perfilado** u otra categoría que la ley nombre, y con qué palabras.
- [ ] **Plazo de `sales_priorities`** (la tabla derivada). Según el diseño se recalcula y se borra cuando no quedan hechos; mientras el cliente tenga una tarea u oportunidad abierta, la fila sigue (algunas señales, como «un seguimiento venció» o «sin actividad», no caducan solas). ¿Basta ese borrado o hace falta un plazo máximo?
- [ ] **Plazo de `sales_priority_reviews`** (las revisiones) y de la auditoría `sales_priority.reviewed`. Por diseño la aplicación solo puede insertar en esa tabla: no hay borrado previsto. Si se fija un plazo, aplicarlo necesita un work item propio.
- [ ] **Cómo se atiende una oposición** (y una cancelación) a este cálculo. El diseño no tiene hoy una exclusión por cliente. Opciones técnicas, para que la asesoría diga cuál basta:
  - (a) una marca por contacto que lo excluya del cálculo y borre su fila: es comportamiento nuevo, necesita un work item y el propietario decide si pide un ADR o una enmienda;
  - (b) que una persona lo descarte (`DISMISSED`): **no equivale** a una oposición, porque el cálculo sigue y el descarte caduca al cambiar la situación o a los 30 días;
  - (c) apagar `SALES_INTEL_ENABLED`: vale para todos los clientes, no para uno;
  - (d) otra que proponga la asesoría;
  - y borrar a mano la fila derivada tampoco basta: el siguiente evento o la reconciliación la vuelven a crear.
- [ ] La **lista completa de derechos** del punto 8, sus plazos de respuesta y los requisitos de la solicitud.
- [ ] Si la **nota libre** de una revisión (hasta 500 caracteres que escribe el equipo, fila 19) pide algo más en el aviso o en el procedimiento interno.
- [ ] Si este texto se publica aparte, dentro de la política general o junto al aviso de IA, y si cambia la **inscripción del banco de datos personales**.
- [ ] Si la frase opcional del punto 4 (publicidad y terceros) puede publicarse tal cual, teniendo en cuenta el alojamiento del propio sistema y otros encargados que ya informe la política general.

**El propietario:**

- [ ] Completar los datos de la empresa y los canales de contacto fuera del repositorio, nunca en un issue ni en un PR.
- [ ] Confirmar o quitar la frase opcional del punto 4.
- [ ] Escribir el procedimiento interno: quién atiende un pedido de acceso, de revisión por una persona o de oposición, y en cuánto tiempo.
- [ ] Decidir dónde se publica (página web, política general, mensaje fijo en los canales).
- [ ] Cuando la serie F5-10 llegue a `main`, rehacer la Parte 2 contra el código (commit exacto) y resolver cada «[CONFIRMAR]». Si F5-10i no está activa, quitar la línea del stock.
- [ ] **Encender `SALES_INTEL_ENABLED` en producción solo después** de la revisión de la asesoría y de la publicación (D-SI-3, E1). Al encenderlo, la reconciliación calcula la prioridad de los clientes existentes con sus hechos actuales.

---

## Parte 4. Lo que el aviso no puede prometer (límites conocidos)

- **`HUMAN_REQUESTED` puede venir del detector del copiloto (D-SI-3).** La anotación «pidió una persona» la fija una acción del equipo o el detector de texto del copiloto (`ai_agents/detectors.py`) cuando alguien usa el asistente en esa conversación. En ese caso, un análisis automático del texto del cliente suma 25 puntos a su prioridad, aunque Motor A nunca lea el texto. El detector tiene los límites que describe la Parte 4 del aviso de IA (puede no detectar un pedido o marcar uno que no lo era) y también marca la molestia (`UPSET`), cuyo motivo la prioridad no usa ni muestra.
- **Los valores guardados solo se muestran con alcance `ORGANIZATION` (D-SI-5 (a)).** El puntaje guardado, el orden de la lista, los filtros sobre lo guardado y la insignia del Inbox se calculan con **todos** los hechos del cliente; por eso solo los recibe quien tiene alcance `ORGANIZATION` en `sales_priority.view` y en los módulos de las señales. Los demás ven una explicación recalculada con los hechos que pueden ver: dos personas del equipo pueden ver puntajes distintos para el mismo cliente. ADR-050 no afirma que mostrar lo guardado a otros alcances sea seguro.
- **No hay exclusión por cliente** en el diseño (Parte 3). El texto no puede prometer que una oposición detiene el cálculo hasta que exista el mecanismo que se decida.
- **El resultado depende de lo que registra el equipo.** Una cotización mal cerrada, una tarea olvidada o una oportunidad sin actualizar cambian el orden. El recálculo no es instantáneo: va por eventos y por un barredor periódico, y la pantalla muestra «Calculado hace …».
- **«No cambia lo que se ofrece» es una regla del sistema, no del equipo.** El cálculo no escribe en cotizaciones ni en precios, pero una persona que ve la prioridad podría tratar distinto a un cliente. Eso lo cubre el procedimiento interno, no el código.
- **Las revisiones no se borran desde la aplicación** (solo inserción) y su nota es texto libre del equipo, que puede contener datos personales.
- **Al encender el interruptor se procesan datos que ya existían.** La reconciliación del despliegue recorre los clientes con conversaciones, cotizaciones, tareas u oportunidades vigentes (E1). Por eso el aviso tiene que estar publicado antes de encenderlo.
