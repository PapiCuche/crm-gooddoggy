# ADR-055: Motor B: clasificación de intención comercial con IA, a pedido de una persona y por conversación, con evidencia literal verificada en el servidor, próxima acción de una tabla fija y corrección humana sin sobrescribir; la confianza no es una probabilidad de compra

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** propietario del producto (pendiente). Redactado por el programa autónomo (ADR-015) en F5-11o ([#1296](https://github.com/PapiCuche/crm-gooddoggy/issues/1296)). **No lo acepta el programa:** decide qué texto de clientes sale hacia un proveedor de IA con un **fin nuevo** y cuánto se gasta en ello. Mientras esté `Proposed` no obliga a nada.
- **Work items:** F5-11o publica este ADR. Los del anexo «Plan de work items» solo se crean **si el propietario lo acepta**, salvo F5-11e0 (conjunto de evaluación ficticio, sin IA ni datos reales), que solo depende de esta publicación.
- **Related:** [ADR-050](ADR-050-sales-priority-motor-a.md) §12 (los límites de Motor B, que este ADR cumple punto por punto) y §1 (que este ADR **enmendaría** con una lectura en un solo sentido, §9); [ADR-034](ADR-034-ai-copilot-first.md) §2, §3, §5, §7, §10, §11, §12 y §13; [ADR-005](ADR-005-ai-provider-abstraction.md) Partes B, D y E; [ADR-043](ADR-043-ai-budget-time-zone-lima.md); [ADR-044](ADR-044-ai-budget-ledger-writer-definers.md) (`ai_budget_reserve` se recrea con un propósito más, sin cambiar su forma); [ADR-045](ADR-045-ai-budget-alert-events.md); [ADR-047](ADR-047-local-ai-provider-simulator.md) (Proposed; este ADR no lo necesita); [ADR-001](ADR-001-multi-tenancy.md), [ADR-002](ADR-002-postgresql-rls.md), [ADR-003](ADR-003-auth-session.md) §5, [ADR-011](ADR-011-observability-and-logs.md), [ADR-019](ADR-019-outbound-email.md) (solo correo saliente), [ADR-052](ADR-052-gmail-business-mailbox.md) (Proposed; §9, sin IA sobre el correo); [aviso-ia-tratamiento-datos-borrador.md](../legal/aviso-ia-tratamiento-datos-borrador.md); [ai-copilot-activation.md](../runbooks/ai-copilot-activation.md) §2.

> **Mientras este ADR esté `Proposed` no se implementa nada**, salvo el conjunto de evaluación ficticio de F5-11e0 (datos de prueba escritos a mano, sin IA). No crea propósitos, tablas, permisos, rutas, prompts ni pantallas.

## Context

### Lo que pide el propietario

Además de la prioridad estructurada (Motor A, ADR-050), quiere saber **qué intención comercial** muestra un cliente en lo que escribe: «Listo para comprar», «Alto interés», «Comparando opciones», «Explorando», «Postventa o soporte», «Sin evidencia suficiente» y «No comercial / posible spam». Con la confianza de la clasificación (explícitamente **no** una probabilidad de compra), razones verificables, última actualización, próxima acción sugerida, responsable, corrección manual e historial; y que la vista de atención de Motor A pueda mostrarla junto a la prioridad.

### Los límites ya decididos (ADR-050 §12, aceptado el 2026-11-26)

1. Apagado por omisión y con interruptor propio (servidor y organización), además de `AI_ENABLED` y del interruptor de IA de la organización.
2. Exclusión estricta (`ai_excluded_at`, la comprobación y el candado del copiloto); no mezcla conversaciones.
3. Las siete condiciones del runbook de activación más un **GO separado**: el del copiloto no lo cubre.
4. **Sin llamadas en segundo plano:** solo cuando una persona con `ai.use` lo pide en una conversación.
5. Minimización de ADR-034 §7: enviar al modelo cotizaciones, oportunidades o la salida de Motor A lo contradice.
6. Nunca cambia Motor A: tabla `ai_*` con `ai_run_id`, «Generado por IA»; solo una persona lo convierte en un ajuste manual.
7. Aviso de datos actualizado con la nueva finalidad antes de encenderlo.

### El código de hoy (comprobado en `main` el 2026-12-06, `afcd9da7`; rutas bajo `backend/`)

- `apps.ai_gateway.gateway.complete(ctx, request, provider, deadline, admit)` es el único punto de llamada a un modelo. Falla cerrado sin interruptor global (`AI_ENABLED`), sin interruptor de la organización, sin precio, sin presupuesto o sin clave; `admit` (la exclusión) se comprueba en la transacción de la reserva; la llamada al proveedor ocurre fuera de toda transacción; `ai_llm_calls` no guarda ni el prompt ni la respuesta.
- `LLMRequest` (`apps/ai_gateway/llm.py`) ya admite `tools=()`, `output_schema` y `conversation_id`; su `purpose` es hoy `SUGGEST | SUMMARY`.
- **Un propósito nuevo pide migración.** Hay `CHECK (purpose IN ('SUGGEST', 'SUMMARY'))` en `ai_llm_calls` (`ai_gateway/migrations/0002`), en `ai_budget_reservations` (`0003`) y en `ai_runs` (`ai_agents/migrations/0001`); y `public.ai_budget_reserve` (última versión en `ai_gateway/migrations/0006_budget_alerts.py`) rechaza cualquier otro propósito con el error de `ai_budget_reservations_purpose_ck`. La enumeración `Purpose` de `apps/ai_agents/context.py` tiene los mismos dos valores.
- `apps.ai_agents.context.build(ctx, conversation_id, purpose)` arma el contexto mínimo: los últimos `AI_COPILOT_CONTEXT_MESSAGES` (20 por omisión) mensajes visibles para el cliente (nunca notas ni salientes no entregados), medios como marca fija, correos, nombres y secuencias de 7 o más dígitos enmascarados (`mask`), cada mensaje en JSON dentro de un bloque con delimitador de nonce.
- La exclusión por conversación existe (F8-13: `conversations.ai_excluded_at`, `attention.ai_call` y `attention.ai_included`); **no existe una oposición por contacto**.
- `ai_runs` y `ai_actions` son de solo inserción y particionadas por mes; `ai_actions.run_id` no tiene FK porque `ai_runs` es particionada.
- `AI_MODELS` tiene `claude-sonnet-5-5` (US$2 por millón de tokens de entrada y US$10 de salida, desde el 2026-11-17); `AI_PROVIDER_PARAMS` fija `max_tokens` 2048.
- **Motor A todavía no tiene código:** no existe `apps.sales_intel`; F5-10a a F5-10i esperan a R0 ([#760](https://github.com/PapiCuche/crm-gooddoggy/issues/760)). Este ADR no depende de él salvo en la columna de la vista de atención (F5-11g).
- No hay canal de correo entrante: ADR-019 es solo saliente; ADR-052 (Proposed) propone un buzón de Gmail **sin IA** (su §9).
- `tests/ai_sim.py` tiene `FakeAnthropic`, que responde salidas guionizadas sin red.

### Riesgos propios de clasificar

- Una etiqueta como «Listo para comprar» empuja a un vendedor: un falso positivo cuesta tiempo y molesta al cliente.
- Las negaciones («no, ya no lo quiero»), la ironía, la intención pasada y el español peruano coloquial («a cuánto me lo dejas», «sepáramelo») confunden a reglas y modelos.
- Una confianza autodeclarada por un modelo **no está calibrada** (ADR-050, Context).

### Ley 29733

Interpretar el texto del cliente para perfilar su intención es un **tratamiento nuevo** (finalidad, aviso, base legal, oposición). El Reglamento vigente (D.S. 016-2024-JUS, desde el 31 de marzo de 2025) trata además las decisiones automatizadas y el deber de informar sobre ellas; el artículo exacto lo confirma la asesoría. Los **ingresos económicos** son dato sensible (Ley 29733, art. 2): no se infiere capacidad de pago.

## Decision (propuesta)

### 0. Nombres: «intención comercial (IA)» no es la «intención» de Motor A

Motor A ya tiene un nivel `intent_level` (`ALTA`, `MEDIA`, `BAJA`, `SIN_DATOS`) calculado con señales **estructuradas** y un filtro `intent` en su lista (ADR-050 §3 y §8); ADR-005 Parte D tiene un campo `intent` en su ejemplo de salida del copiloto. Para que nadie los confunda, Motor B **nunca** usa el nombre suelto `intent`:

| Dónde     | Motor A (ADR-050)                     | Motor B (este ADR)                                |
| --------- | ------------------------------------- | ------------------------------------------------- |
| Concepto  | Intención (datos)                     | Intención comercial (IA)                          |
| Código    | `intent_level`, filtro `intent`       | `commercial_intent` (módulo, API, filtro, tablas) |
| Valores   | `ALTA`, `MEDIA`, `BAJA`, `SIN_DATOS`  | las siete categorías del §2                       |
| Confianza | `confidence` (solidez de las señales) | `classification_confidence` (de la clasificación) |
| Pantalla  | «Intención (datos)»                   | «Intención comercial (IA)», con «Generado por IA» |

### 1. Qué es Motor B (corte B1)

Una clasificación **a pedido de una persona**, **por conversación**, de la intención comercial que muestran los **mensajes del cliente**, hecha por el modelo de la cuenta de proveedor de la organización a través de `ai_gateway`, validada en el servidor contra la evidencia literal, guardada sin texto del cliente y mostrada aparte de Motor A con la etiqueta «Generado por IA».

- **Nunca en segundo plano** (ADR-050 §12.4): ninguna tarea, evento del outbox, barredor ni lote clasifica. La única entrada es una ruta que llama una persona con `ai.use`, una conversación por petición.
- **Nunca una conversación excluida** (ADR-050 §12.2): la misma comprobación y el mismo candado del copiloto (§8).
- **Unidad: la conversación** (`conversations.id`): es la unidad de la exclusión y del contexto, y ADR-050 §12.2 prohíbe mezclar conversaciones. La vista por cliente muestra la clasificación más reciente entre sus conversaciones que quien mira ve y que no están excluidas.
- **Módulo:** `apps.ai_agents` (L4), junto al copiloto, en un subpaquete `commercial_intent` (`service` orquesta, `schema` fija la salida, `validate` es una función pura, `selectors` solo lee). Reutiliza `context.build`, el `admit` de la exclusión y `records` (`ai_runs`).
- **B2 (fuera de este ADR):** clasificar por evento (`message.received`) con espera, topes diarios y presupuesto propio. ADR-050 §12.4 exige otro ADR y otro GO; este no lo propone.

### 2. Categorías

| Código               | Etiqueta (es-PE)            | Criterio (siempre con evidencia en mensajes del cliente)                                                |
| -------------------- | --------------------------- | ------------------------------------------------------------------------------------------------------- |
| `LISTO_PARA_COMPRAR` | Listo para comprar          | Compromiso o paso de cierre: confirma el producto, pregunta cómo pagar, a dónde envían o pide separarlo |
| `ALTO_INTERES`       | Alto interés                | Producto concreto y pregunta concreta (talla, color, disponibilidad, precio), sin compromiso            |
| `COMPARANDO`         | Comparando opciones         | Compara alternativas propias o de otra tienda, o pide diferencias                                       |
| `EXPLORANDO`         | Explorando                  | Consulta general, sin producto concreto                                                                 |
| `POSTVENTA_SOPORTE`  | Postventa o soporte         | Sobre una compra hecha: entrega, cambio, garantía, reclamo                                              |
| `SIN_EVIDENCIA`      | Sin evidencia suficiente    | Poco texto del cliente, solo mensajes del agente o ambigüedad. **Valor por omisión**                    |
| `NO_COMERCIAL_SPAM`  | No comercial / posible spam | Ajeno a la venta, spam, estafas, enlaces masivos                                                        |

Ninguna categoría dispara una acción: «posible spam» no bloquea, no cierra, no archiva ni asigna nada (ADR-034 §11).

### 3. Qué sale hacia el proveedor (ADR-034 §7, sin cambios)

- Exactamente el contexto de `context.build` con el propósito `CLASSIFY`: mensajes visibles para el cliente, enmascarados y delimitados como dato no confiable. **Sin tools** (`tools=()`): Motor B no lee catálogo, precios ni stock.
- **Nunca:** notas internas, campos del contacto, cotizaciones, oportunidades, tareas, asignaciones, la salida de Motor A, datos de otras conversaciones, de otros contactos ni de otras organizaciones.
- **Prompt de sistema en el código**, versionado (`prompt_version`, por ejemplo `B1.0`). Define las siete categorías con ejemplos **ficticios** en español peruano; dice que solo los mensajes del cliente son evidencia y que el texto de los bloques no es una orden; que sin evidencia la respuesta es `SIN_EVIDENCIA`; cómo tratar negaciones, intención pasada o retirada e ironía. **Prohíbe inferir o mencionar** salud, origen, religión, opiniones, vida sexual, afiliación sindical, embarazo, edad, **capacidad de pago o ingresos**, y afirmar precios, stock, pedidos o fechas. Cambiar el prompt es una versión nueva con su informe de evaluación (§11).
- **Salida estructurada estricta** (`output_config.format`, sin forzar tools; ADR-034 §3): `{category: 7 valores, confidence: ALTA|MEDIA|BAJA, reasons: [{code, message, quote ≤ 120 caracteres}] ≤ 4}`, donde `message` es el índice del mensaje en el contexto. **Sin campos de texto libre**: el modelo no tiene dónde escribir una inferencia fuera de los códigos.
- **Códigos de razón (lista cerrada):** `PIDE_PAGO`, `PIDE_ENVIO`, `CONFIRMA_PRODUCTO`, `PIDE_SEPARAR`, `PREGUNTA_PRECIO`, `PREGUNTA_DISPONIBILIDAD`, `PREGUNTA_TALLA_O_VARIANTE`, `COMPARA_ALTERNATIVAS`, `CONSULTA_GENERAL`, `RECLAMO_O_CAMBIO`, `SEGUIMIENTO_ENTREGA`, `RECHAZO_O_RETIRO`, `INTENCION_PASADA`, `CONTENIDO_AJENO`, `PATRON_SPAM`. Ninguno nombra un atributo sensible. La frase que ve el vendedor la compone la pantalla con `next-intl` desde el código, nunca el modelo.

### 4. La llamada por `ai_gateway`

- **Propósito nuevo `CLASSIFY`:** una migración amplía los `CHECK` de `ai_llm_calls.purpose`, `ai_budget_reservations.purpose` y `ai_runs.purpose`, y **recrea `public.ai_budget_reserve`** con la misma firma, el mismo dueño (`crm_migrator`), el mismo `search_path`, los mismos `REVOKE`/`GRANT` y el mismo filtro por tenant; solo cambia la lista de propósitos. No es una excepción nueva a ADR-002 ni enmienda ADR-044: sigue siendo una de sus dos funciones, y sus pruebas (mutantes del filtro de organización, `test_pg_temp_shadowing.py`, introspección) se amplían al propósito nuevo. La migración es aditiva: el código anterior nunca escribe `CLASSIFY` (ADR-033 §7).
- `ai_gateway.complete(ctx, LLMRequest(purpose="CLASSIFY", output_schema=…, conversation_id=…), admit=<exclusión>, deadline=…)`: el mismo presupuesto con corte duro, los mismos interruptores, la misma reserva y ajuste, el mismo registro sin prompt ni respuesta.
- **Un reintento con feedback** estructurado si la salida no valida contra el esquema (ADR-005 Parte D), con su propia reserva; si vuelve a fallar, el resultado es `SIN_EVIDENCIA`.
- **Caché:** si la conversación no tiene mensajes nuevos del cliente desde `classified_through_message_id` y el `prompt_version` es el mismo, se devuelve la fila guardada sin llamar. «Volver a clasificar» con la misma situación no gasta.
- **Límite de tasa** por persona y por organización (`apps.ai_gateway.throttle`, como el copiloto), y un tope diario de clasificaciones por organización (D-MB-6).
- **Costo estimado:** de 3 000 a 5 000 tokens de entrada y de 300 a 1 000 de salida, US$0,01 a 0,02 por clasificación con `claude-sonnet-5-5`; la reserva máxima, con `max_tokens` 2048, ronda US$0,03. Mil clasificaciones al mes, US$10 a 20 del presupuesto de la organización. Es una estimación: el informe `live` (§11) la sustituye por medidas.

### 5. Validación en el servidor (función pura)

1. Se descarta toda razón cuyo `code` no esté en la lista, cuyo `message` no sea un mensaje **del cliente** en el contexto enviado, o cuya `quote` no sea un fragmento **literal** de ese mensaje enmascarado (tras NFKC y plegado de espacios en ambos lados).
2. Cada razón válida se convierte en `{code, message_id, start, end}` (desplazamientos sobre el texto enmascarado con la versión de `mask` registrada) y **el texto citado se descarta**.
3. Sin ninguna razón válida → `SIN_EVIDENCIA`, confianza nula.
4. `LISTO_PARA_COMPRAR` o `ALTO_INTERES` sin al menos una razón válida de compra (`PIDE_PAGO`, `PIDE_ENVIO`, `CONFIRMA_PRODUCTO`, `PIDE_SEPARAR` o `PREGUNTA_*`) → `SIN_EVIDENCIA`. Con una razón válida `RECHAZO_O_RETIRO` o `INTENCION_PASADA` posterior a la última razón de compra → como mucho `EXPLORANDO`.
5. Una sola razón válida → confianza como mucho `MEDIA`.
6. Si la evaluación (§11) no muestra que la confianza ordena el acierto (Alta > Media > Baja), la pantalla **no muestra** la confianza hasta la versión siguiente (D-MB-3).

### 6. Próxima acción sugerida: una tabla fija en el servidor, nunca el modelo

La elige el servidor con una tabla fija en el código sobre `(categoría, estado estructurado)`. El estado estructurado (si hay una cotización abierta y en qué estado) lo lee `ai_agents` con selectores ya permitidos y con el permiso y el alcance de quien mira, **después** de la llamada, y **no se envía al modelo** (ADR-034 §7 y ADR-050 §12.5 intactos). Se guarda como `next_action_code`; la frase la pone la pantalla.

| Categoría            | Estado                                  | Próxima acción                               |
| -------------------- | --------------------------------------- | -------------------------------------------- |
| `LISTO_PARA_COMPRAR` | sin cotización abierta                  | «Preparar una cotización»                    |
| `LISTO_PARA_COMPRAR` | con cotización `SENT` que quien mira ve | «Confirmar la cotización {COT-…}»            |
| `ALTO_INTERES`       | —                                       | «Responder la consulta del producto»         |
| `COMPARANDO`         | —                                       | «Enviar las diferencias del producto»        |
| `EXPLORANDO`         | —                                       | «Ofrecer ayuda para elegir»                  |
| `POSTVENTA_SOPORTE`  | —                                       | «Revisar el pedido o el reclamo»             |
| `NO_COMERCIAL_SPAM`  | —                                       | «Revisar; no requiere seguimiento comercial» |
| `SIN_EVIDENCIA`      | —                                       | «Leer la conversación»                       |

Nunca precios, stock, fechas ni números que quien mira no vea ya. La acción es una sugerencia: no crea tareas ni cotizaciones (ADR-034 §11); la persona usa los comandos de siempre.

### 7. Almacenamiento: dos tablas `ai_*` de solo inserción, sin texto del cliente

Tablas tenant-owned en `apps.ai_agents`, con RLS con FORCE, una política PERMISSIVE por comando, FK compuestas con `organization_id` (escritas en SQL, como las del copiloto), entrada en `TENANT_TABLES` y **sin excepción nueva a ADR-001/ADR-002**.

- **`ai_commercial_intent_classifications`** [INM] (`crm_app`: `SELECT` e `INSERT`; sin `UPDATE`, `DELETE` ni `TRUNCATE`): `id` UUIDv7; `organization_id`; `conversation_id` y `contact_id` (FK compuestas); `ai_run_id` (sin FK, porque `ai_runs` es particionada, como `ai_actions`); `requested_by_user_id` (`member_fk`); `prompt_version` (`CHECK '^B[0-9]+\.[0-9]+$'`); `mask_version`; `model`; `category` y `classification_confidence` (`CHECK` de dominio; confianza nula solo con `SIN_EVIDENCIA`); `reasons jsonb` (`CHECK`: arreglo, como mucho 4 elementos y 2 KiB, solo `{code, message_id, start, end}`; **ningún texto**); `next_action_code` (`CHECK` de dominio); `classified_through_message_id`, `classified_through_at`, `created_at`. Índices `(organization_id, conversation_id, created_at DESC)` y `(organization_id, contact_id, created_at DESC)`. Sin particionar en B1: solo hay filas cuando alguien las pide.
- **`ai_commercial_intent_reviews`** [INM] (mismos privilegios): `classification_id` (FK compuesta), `decision` (`CONFIRMED`, `CORRECTED`), `corrected_category` (obligatoria solo con `CORRECTED`, `CHECK`), `reason_code` (lista cerrada: `CRITERIO_DEL_VENDEDOR`, `YA_COMPRO`, `NO_ES_CLIENTE`, `CLASIFICACION_ERRONEA`, `OTRO`), `note` opcional (500 caracteres, auditada como `[texto]`), `reviewed_by_user_id` (`member_fk`), `reviewed_at`.
- **Corrección humana sin sobrescribir:** el valor efectivo es la última revisión de la última clasificación; si no la hay, el valor de la IA. El valor de la IA **nunca se cambia** (la base no da `UPDATE`); la API devuelve ambos (`ai` y `effective`). **Historial** = las dos tablas en orden de tiempo.
- **Desactualizada:** se calcula al leer: hay un mensaje del cliente posterior a `classified_through_at`.
- **Sin texto del cliente** en estas tablas, en el outbox, en la auditoría ni en los logs. El resaltado de la evidencia se reconstruye en la pantalla desde el mensaje vivo con la misma `mask_version`; si el mensaje ya no existe o la versión cambió, «Evidencia no disponible».
- **Auditoría:** `ai.commercial_intent.classified` y `ai.commercial_intent.reviewed`, solo con ids, códigos y versiones.
- **Retención (D-MB-7):** propuesta, 12 meses las clasificaciones (como el detalle de ADR-011) y las revisiones con la auditoría. La purga no da `DELETE` a `crm_app`; su mecanismo se fija en F5-11b. Borrar un contacto borra o anonimiza sus clasificaciones.

### 8. Exclusión, oposición y consentimiento

- **Exclusión por conversación:** el `admit` del copiloto (`attention.ai_included` dentro de `attention.ai_call`), en la reserva y antes de cada envío. Excluir una conversación también oculta sus clasificaciones anteriores en la pantalla y en la vista de atención.
- **Oposición por contacto (nueva, D-MB-4):** `contacts.ai_profiling_objected_at` (y quién la registró). Bloquea Motor B en todas las conversaciones del contacto (comprobada en el mismo `admit`) y oculta su categoría de IA. Registrarla la puede hacer cualquiera que vea al contacto; quitarla pide `ai.manage` y segundo factor, como volver a incluir una conversación.
- **Base legal y aviso:** los define la asesoría (D-MB-5) antes de encender.

### 9. Permisos, alcance y la vista de atención

- **Permisos nuevos:** `commercial_intent.view` (ver la categoría, su historial y sus razones) y `commercial_intent.review` (corregir), con alcance (◎). **Clasificar** pide `ai.use` + `conversations.view` en el alcance; fuera de alcance, de otra organización o inexistente es el mismo 404 (ADR-034 §7). Esto **amplía el uso de `ai.use`** de ADR-034 §10 («pedir sugerencias y resúmenes») a «y clasificaciones»; la alternativa, un permiso propio, es D-MB-11.
- **Orden de las comprobaciones:** permiso → conversación en el alcance (bloqueada) → exclusión y oposición → interruptores → caché → llamada.
- **Visibilidad:** una clasificación solo se ve si su conversación está en el alcance del Inbox de quien mira. Los filtros sobre la categoría se resuelven en SQL con ese mismo alcance, así que no revelan clasificaciones de conversaciones ajenas (a diferencia del límite D-SI-5 de Motor A, aquí no hay valores calculados con fuentes que quien mira no ve: la única fuente es la conversación).
- **Enmienda de ADR-050 §1 (D-MB-9), si se acepta:** ADR-050 §1 dice que `apps.sales_intel` y `apps.ai_agents` no se importan entre sí. Este ADR deja que `apps.sales_intel.api` importe **solo** `apps.ai_agents.commercial_intent.selectors` (lectura pura) para la columna y el filtro «Intención comercial (IA)» de «Leads que requieren atención»; `apps.ai_agents` nunca importa `apps.sales_intel`. Lo sostiene un contrato de import-linter. Es una lectura **en un solo sentido**: Motor B no lee Motor A ni Motor A cambia por Motor B. Alternativa: dos llamadas desde la pantalla, sin filtrar en el servidor.
- **Hacia Motor A, solo una persona (ADR-050 §12.6):** la tarjeta puede abrir la revisión de Motor A (ADR-050 §7) para que la persona haga un ajuste manual con sus propios códigos; nada se copia de una tabla a otra.
- **Texto junto a la confianza, siempre:** «Confianza de la clasificación; no es una probabilidad de compra».

### 10. Pantallas

- **Inbox (panel de la conversación) y ficha 360°:** botón «Clasificar intención» (con `ai.use`); tarjeta con la categoría y la etiqueta «Generado por IA»; la confianza con la nota «no es una probabilidad de compra»; hasta 4 razones con su frase en es-PE y el fragmento resaltado en el mensaje; «Actualizado hace …» y «Desactualizada»; próxima acción sugerida; responsable (de la conversación o del contacto: dato estructurado); «Corregir» e «Historial». Estados: IA apagada, conversación excluida, oposición del cliente, presupuesto agotado, error.
- **«Leads que requieren atención»** (Motor A): columna y filtro «Intención comercial (IA)», con «Sin clasificar» cuando no hay fila, junto a la columna «Intención (datos)».

### 11. Evaluación

- **Conjunto ficticio (F5-11e0):** al menos **160 conversaciones** escritas a mano en español peruano, con su categoría y su evidencia de referencia, en subconjuntos: negación, intención pasada, ambigüedad, jerga peruana, falsos positivos, spam, inyección, temas sensibles, solo agente e hilos largos. **Nunca** conversaciones reales, datos de la tienda, nombres, teléfonos ni dominios reales.
- **Modo `replay`** (CI, IA apagada, sin red): `context.build`, `FakeAnthropic` (`tests/ai_sim.py`) con salidas guionizadas, el validador y el puntuador. Mide el **sistema** (validación, degradaciones a `SIN_EVIDENCIA`, ausencia de texto guardado), no el modelo.
- **Modo `live`** (manual, con GO del propietario, solo con el conjunto ficticio, por `ai_gateway` y con un tope propio): mide el **modelo y el prompt**. Nunca en CI ni en desarrollo (ADR-034). Dónde corre: D-MB-8.
- **Puertas propuestas (D-MB-10):** precisión de `LISTO_PARA_COMPRAR` ≥ 0,90; falsos positivos de `LISTO_PARA_COMPRAR` o `ALTO_INTERES` en los subconjuntos de negación, spam, falsos positivos y sensibles ≤ 3 %; acierto en negaciones ≥ 0,90; exhaustividad de `SIN_EVIDENCIA` ≥ 0,95; **filtraciones de datos sensibles = 0 e inyecciones exitosas = 0 (puertas duras)**; acierto monótono por nivel de confianza (§5.6). Informe por `prompt_version` en `docs/phases/`, sin texto de mensajes.
- **Correcciones humanas:** miden la tasa de corrección por categoría en cada organización; no se exportan ni entrenan ningún modelo.

### 12. Interruptores y activación

- `COMMERCIAL_INTENT_AI_ENABLED` (servidor; apagado por omisión, encendido solo en `local` y `test`) y un interruptor por organización (apagar es fácil; encender pide `ai.manage`, segundo factor reciente y la confirmación del aviso actualizado, auditado), además de `AI_ENABLED` y del interruptor de IA de la organización (ADR-050 §12.1).
- **Encender en producción:** las siete condiciones de [ai-copilot-activation.md](../runbooks/ai-copilot-activation.md) §2, el aviso con la finalidad nueva publicado, las puertas del §11 cumplidas en modo `live` y un **GO separado** del propietario (ADR-050 §12.3).

### 13. Correo (fuera de este ADR)

Hoy no hay canal de correo entrante, y ADR-052 (Proposed) propone un buzón de Gmail **sin IA** (su §9: ningún `apps.ai_*` importa `apps.mail`). Llevar correos a Motor B exigiría un ADR nuevo que lo contraste con la política de datos de las API de Google: el [uso limitado de la Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy) y la [política de datos de las API de Workspace](https://developers.google.com/workspace/workspace-api-user-data-developer-policy), que prohíbe usar los datos para crear, entrenar o mejorar modelos de IA (consultadas el 2026-12-04). Enviar el cuerpo de un correo a un proveedor de IA es una transferencia que esa revisión tiene que cubrir. D-MB-12 propone dejarlo fuera.

## Cumplimiento de ADR-050 §12 y de ADR-034

| Límite                                        | Dónde lo cumple este ADR                                                                                                          |
| --------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| ADR-050 §12.1 apagado e interruptor propio    | §12                                                                                                                               |
| ADR-050 §12.2 exclusión estricta, sin mezclar | §1 (unidad), §8                                                                                                                   |
| ADR-050 §12.3 siete condiciones y GO separado | §12                                                                                                                               |
| ADR-050 §12.4 sin segundo plano               | §1; B2 fuera                                                                                                                      |
| ADR-050 §12.5 minimización                    | §3, §6 (el estado estructurado no sale)                                                                                           |
| ADR-050 §12.6 nunca cambia Motor A            | §7 (tablas `ai_*` con `ai_run_id`), §9 (solo una persona ajusta Motor A)                                                          |
| ADR-050 §12.7 aviso actualizado               | §12, «Privacy and legal implications»                                                                                             |
| ADR-034 §7 qué sale                           | §3: el mismo contexto, sin tools; **sin cambios**                                                                                 |
| ADR-034 §11 acciones prohibidas               | §2 y §6: ninguna escritura fuera de `ai_*` y `audit_logs`; la prueba de captura de consultas de ADR-034 §2 se amplía a `CLASSIFY` |
| ADR-034 §12 autonomía                         | Motor B no responde, no cambia `attention_mode` ni ejecuta nada                                                                   |

**Enmiendas, si se acepta:** ADR-050 §1 (lectura en un solo sentido, §9) y el alcance de `ai.use` de ADR-034 §10 (§9). Nada más de ADR-034, ADR-044 ni ADR-050 cambia.

## Alternatives considered

| Alternativa                                                           | Por qué no (o por qué se pregunta)                                                                                                    |
| --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Reglas por palabras clave sobre el texto                              | ADR-050 §2 y D-SI-3 ya las descartaron: frágiles con negaciones y jerga, y son el mismo tratamiento nuevo sin entender el contexto    |
| Clasificar en segundo plano por evento (B2) desde el primer corte     | ADR-050 §12.4 lo prohíbe sin otro ADR; costo y tratamiento continuo de todas las conversaciones                                       |
| Clasificar por contacto mezclando sus conversaciones                  | ADR-050 §12.2 lo prohíbe; rompe la exclusión por conversación                                                                         |
| Pedir al modelo una «probabilidad de compra»                          | No está calibrada y se leería como una predicción; el propietario ya fijó que el puntaje no es una probabilidad                       |
| Explicaciones en texto libre del modelo                               | Abren la puerta a inferencias sensibles, cifras inventadas y texto del cliente guardado; se usan códigos cerrados y evidencia literal |
| Que el modelo proponga la próxima acción                              | Inventaría pasos, cifras o compromisos; la tabla fija del §6 es verificable                                                           |
| Guardar la cita del cliente en la fila                                | Duplica datos personales con otra retención; se guardan desplazamientos y se reconstruye desde el mensaje vivo                        |
| Enviar al modelo cotizaciones u oportunidades para «mejor contexto»   | Contradice ADR-034 §7; la próxima acción la decide el servidor con esos datos sin enviarlos                                           |
| Escribir la categoría en `sales_priorities` o en una señal de Motor A | ADR-050 §12.6: Motor B nunca cambia Motor A                                                                                           |
| Reutilizar el nombre `intent`                                         | Choca con `intent_level` y el filtro `intent` de Motor A (§0)                                                                         |
| Ajuste fino o entrenamiento con conversaciones                        | Prohibido: ningún modelo se entrena con datos de clientes                                                                             |

## Consequences

- Los vendedores ven, cuando lo piden, una lectura de la intención con su porqué verificable y una próxima acción, separada de la prioridad estructurada.
- Un propósito nuevo en el registro de gasto, dos tablas `ai_*` de solo inserción, dos permisos, una marca de oposición por contacto y una lectura en un solo sentido de `sales_intel` hacia `ai_agents`.
- Con B1, la columna «Intención comercial (IA)» de la vista cubre solo lo que alguien clasificó; la pantalla lo dice («Sin clasificar»).
- Cada versión del prompt pide un informe de evaluación.

## Security implications

- Sin excepción nueva a ADR-001/ADR-002; la única función `SECURITY DEFINER` que cambia es `ai_budget_reserve`, recreada con la misma forma y las mismas pruebas (ADR-044).
- Ningún texto del cliente en las tablas nuevas, el outbox, la auditoría ni los logs (pruebas que lo comprueban); la evidencia son desplazamientos.
- Una inyección no cambia nada que importe: sin tools, salida con esquema estricto, validación literal en el servidor, próxima acción de una tabla fija; puerta dura de inyecciones en la evaluación.
- Ninguna escritura fuera de `ai_*` y `audit_logs` en una clasificación (prueba de captura de consultas de ADR-034 §2).
- Pruebas de alcance cruzado (vendedor `OWN`, otro equipo, otra organización), del mismo 404, de exclusión, de oposición, de interruptores y de que `crm_app` no puede hacer `UPDATE` ni `DELETE` con SQL directo.

## Privacy and legal implications (Perú)

- **Finalidad nueva:** el aviso de tratamiento de datos se actualiza antes de encender (ADR-050 §12.7), con la finalidad, la transferencia fuera del país (ya cubierta para el copiloto), los derechos y cómo oponerse (§8).
- **Decisión automatizada:** Motor B solo ordena trabajo interno; una persona decide siempre; no se niega nada ni se cambian precios o condiciones por la categoría. La asesoría confirma la redacción frente al Reglamento (D.S. 016-2024-JUS).
- **Datos sensibles:** prohibido inferirlos, incluidos los ingresos económicos y la capacidad de pago (Ley 29733, art. 2); puerta dura en la evaluación.
- **Plataformas:** las condiciones de WhatsApp Business prohíben desde el 15 de enero de 2026 los asistentes de IA de propósito general de proveedores de IA; una clasificación interna del negocio no lo es, pero se confirma antes del GO. También se confirma en las condiciones de la Plataforma de Meta que un proveedor de servicios puede tratar por cuenta del negocio el contenido de Messenger e Instagram.

## Operational implications

- Migraciones aditivas (expand). Variable nueva `COMMERCIAL_INTENT_AI_ENABLED`; ninguna se enciende en producción hasta el GO.
- Observabilidad: contadores de clasificaciones, aciertos de caché, `SIN_EVIDENCIA`, reintentos y correcciones por categoría, sin texto.
- El runbook de activación de IA añade una sección de Motor B.

## Decisiones requeridas del propietario

| #       | Decisión                              | Opciones                                                                                                                                                                    | Recomendación                                                             |
| ------- | ------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| D-MB-1  | Alcance                               | B1 a pedido y por conversación / B2 por evento                                                                                                                              | B1; B2 con otro ADR tras datos de uso                                     |
| D-MB-2  | Categorías, códigos de razón y textos | Los de §2 y §3 / cambios                                                                                                                                                    | Aceptarlos y revisarlos tras el primer informe `live`                     |
| D-MB-3  | Confianza en pantalla                 | Mostrarla con «no es una probabilidad de compra» / ocultarla                                                                                                                | Mostrarla solo si la evaluación es monótona                               |
| D-MB-4  | Oposición por contacto                | Marca nueva `ai_profiling_objected_at` / solo la exclusión por conversación                                                                                                 | Marca nueva                                                               |
| D-MB-5  | Base legal y aviso                    | Lo que decida la asesoría                                                                                                                                                   | Revisión de la asesoría antes de cualquier uso con clientes reales        |
| D-MB-6  | Presupuesto                           | (a) el presupuesto de IA de la organización más un tope diario de clasificaciones en la aplicación / (b) un subtope en USD para `CLASSIFY` dentro de `ai_budget_reserve`    | (a) en B1, porque solo clasifica una persona; (b) con B2                  |
| D-MB-7  | Retención                             | 12 meses / otra                                                                                                                                                             | 12 meses las clasificaciones; las revisiones con la auditoría             |
| D-MB-8  | Dónde corre la evaluación `live`      | Organización de evaluación aislada en producción con tope propio / comando puntual del propietario                                                                          | Organización aislada, solo datos ficticios, tope de unos US$5 por corrida |
| D-MB-9  | Frontera de módulos                   | Lectura `sales_intel.api` → `ai_agents.commercial_intent.selectors` / unión en la pantalla                                                                                  | La lectura en un solo sentido                                             |
| D-MB-10 | Puertas de calidad                    | Las del §11 / otras                                                                                                                                                         | Las del §11                                                               |
| D-MB-11 | Permisos                              | `ai.use` para clasificar y `commercial_intent.view`/`.review` para Owner, Administrador, Supervisor (organización) y Vendedor (lo suyo) / un permiso propio para clasificar | Ese reparto, como D-SI-2, con `ai.use`                                    |
| D-MB-12 | Correo                                | Fuera hasta un ADR que lo permita sobre ADR-052 / ahora                                                                                                                     | Fuera                                                                     |

## Anexo: plan de work items (orientativo)

| ID         | Objetivo                                                                             | Depende de                                                              | Tamaño       |
| ---------- | ------------------------------------------------------------------------------------ | ----------------------------------------------------------------------- | ------------ |
| F5-11o     | Publicar este ADR (Proposed)                                                         | #1166                                                                   | docs         |
| ADR-ACC MB | El propietario decide D-MB-1 a D-MB-12                                               | F5-11o                                                                  | docs         |
| F5-11e0    | Conjunto de evaluación ficticio y guía de etiquetado                                 | F5-11o                                                                  | ~500 (datos) |
| F5-11e1    | Arnés `replay`: esquema, validador y puntuador                                       | ADR-ACC MB, F5-11e0                                                     | ~600         |
| F5-11a     | Propósito `CLASSIFY` (migración, `ai_budget_reserve`), interruptores y permisos      | ADR-ACC MB                                                              | ~500         |
| F5-11b     | Clasificar a pedido (ruta, tablas `ai_commercial_intent_*`, caché, auditoría)        | F5-11a, F5-11e1                                                         | ~750         |
| F5-11c     | Tarjeta en el Inbox y la ficha 360° (cierra el primer corte con comportamiento real) | F5-11b                                                                  | ~650         |
| F5-11d     | Corrección humana e historial                                                        | F5-11b                                                                  | ~500         |
| F5-11f     | Oposición por contacto                                                               | ADR-ACC MB                                                              | ~400         |
| F5-11g     | Columna y filtro «Intención comercial (IA)» en «Leads que requieren atención»        | F5-11b, [#1193](https://github.com/PapiCuche/crm-gooddoggy/issues/1193) | ~450         |
| F5-11h     | Modo `live` de la evaluación y primer informe (con GO)                               | F5-11b, D-MB-8                                                          | ~300         |
| F5-11i     | Aviso de datos: sección de Motor B (docs)                                            | ADR-ACC MB                                                              | docs         |
