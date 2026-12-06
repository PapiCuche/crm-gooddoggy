# Fase 5 — Libro de escenarios de `A1` (prioridad comercial, Motor A)

- **Work item:** #1293 (F5-10v). Serie [ADR-050](../adr/ADR-050-sales-priority-motor-a.md) (`release:sales-intelligence`), plan en [phase-5.md](phase-5.md#serie-f5-10--sales-intelligence-motor-a-adr-050).
- **Para qué:** que el propietario valide **en papel y antes de R0** las señales, los pesos, las categorías y las frases de `A1` (ADR-050 §2 a §4), y que F5-10a (#1186) y F5-10b (#1188) usen estos mismos escenarios como prueba de tabla.
- **No implementa nada** ni cambia `A1`: los pesos y umbrales son los de D-SI-1. Lo que parezca mal ordenado va a las preguntas del final, como insumo para `A2`.
- **Todo es ficticio:** «Cliente A», «Vendedor 1», `COT-000001`, `OPP-000001`, `C-01` (conversación), `T-01` (tarea), `V-01` (variante) y la fecha base son inventados. No hay ningún nombre, número, dominio ni id real.

> **Puntaje para ordenar el trabajo; no es una probabilidad de compra.** Esa frase acompaña a cada resultado de este libro, igual que en la pantalla (ADR-050 §4).

## Cómo leer un escenario

Cada escenario da los **hechos** (lo que está guardado), el **`now`** del cálculo y las **señales** que salen de ADR-050 §2 (código, fuente, `at`, puntos). El **resultado** sigue §3 y §4: puntaje, categoría, nivel de intención, confianza, `next_recompute_at`, las dos señales del titular y el titular en es-PE. **Por qué** da la suma, el desempate y el tope.

La fecha base es el **martes 2026-03-10**. Todas las horas son de **Lima** (`America/Lima`, UTC−05:00, sin horario de verano): «10:00» es 15:00 UTC. Con ADR-050 §2 y §3 y las convenciones de abajo, dos revisores llegan al mismo resultado.

## Convenciones del libro

ADR-050 fija las señales, los puntos y los umbrales. Las convenciones **C** cubren lo que el ADR no precisa; F5-10a y F5-10b las confirman o las cambian, y si cambian una, actualizan este libro en el mismo PR. Las que pueden discutirse están también en «Huecos técnicos» (T1 a T11).

- **C1. Reloj.** `now` es el instante del cálculo (el motor no lee el reloj, §1). «Hoy» es el día local de Lima (`Organization.timezone`). Las duraciones se miden exactas, en minutos.
- **C2. Bordes.** «Desde X» y «≤ X» incluyen el borde:
  - `UNANSWERED` vale 40 cuando `now − at ≥ 2 h`;
  - `FOLLOW_UP_OVERDUE` vale 35 cuando `now − due_at ≥ 48 h`;
  - `QUOTE_EXPIRING` existe cuando `valid_until − now ≤ 48 h` y la cotización sigue vigente (`valid_until > now`);
  - una ventana «hace ≤ N» se cumple con `now − at ≤ N`.

  Vencido es estricto: `due_at < now` (§2). La próxima acción vence con `next_action_at ≤ now` (§2). Estancada: `now − last_activity_at ≥ 3 días`.

- **C3. `at` de cada señal.** El ADR fija dos; el resto es convención del libro (T4):

  | Código                                     | `at`                                     | Origen     |
  | ------------------------------------------ | ---------------------------------------- | ---------- |
  | `UNANSWERED`                               | `last_inbound_at`                        | ADR-050 §2 |
  | `QUOTE_SENT_AWAITING`                      | `sent_at`                                | ADR-050 §2 |
  | `REPLY_FAILED`                             | hora de la respuesta que falló           | C3         |
  | `HUMAN_REQUESTED`                          | `human_requested_at`                     | C3         |
  | `QUOTE_IN_PREPARATION`                     | `created_at` de la cotización            | C3         |
  | `QUOTE_EXPIRING`                           | `valid_until` (puede ser futura)         | C3         |
  | `QUOTE_ACCEPTED_OPEN`                      | `accepted_at`                            | C3         |
  | `QUOTE_EXPIRED_RECENT`                     | `valid_until`                            | C3         |
  | `QUOTE_DECLINED_RECENT`                    | `rejected_at`                            | C3         |
  | `PAYMENT_PENDING`                          | `created_at` de la tarea                 | C3         |
  | `FOLLOW_UP_OVERDUE`, `FOLLOW_UP_DUE_TODAY` | `due_at`                                 | C3         |
  | `OPPORTUNITY_NEXT_ACTION_DUE`              | `next_action_at`                         | C3         |
  | `OPPORTUNITY_ADVANCED`                     | `changed_at` del historial de etapas     | C3         |
  | `OPPORTUNITY_HIGH_PROBABILITY`             | `updated_at` de la oportunidad           | C3         |
  | `OPPORTUNITY_STALE`                        | `last_activity_at`                       | C3         |
  | `STOCK_BACK`                               | instante en que el disponible pasó a > 0 | C3         |

- **C4. Una señal por código** y contacto: la de más puntos; empate, la de `at` más reciente (§2).
- **C5. Tareas.** Una tarea que vence hoy y ya pasó su hora es `FOLLOW_UP_OVERDUE`, no `FOLLOW_UP_DUE_TODAY`: «para hoy» exige `due_at ≥ now` en el día local de `now` (T5). Una tarea sin `due_at` no da ninguna de las dos. `FOLLOW_UP_OVERDUE` vale para **cualquier** tarea abierta, también la de cobro (`COLLECTION`): es la lectura literal de §2 (pregunta P3).
- **C6. Puntaje y categoría.** Puntaje = suma de los puntos acotada a 0–100. Categoría por el puntaje (`ALTA` ≥ 60; `MEDIA` 30–59; `BAJA` 1–29); con solo señales negativas, `BAJA` aunque el puntaje sea 0; sin señales, `SIN_DATOS` (§3).
- **C7. Intención.** Suma **sin acotar** de las señales `INTENCION` (la negativa resta): `ALTA` ≥ 35; `MEDIA` 15–34; `BAJA` 1–14 o negativa; `SIN_DATOS` sin ninguna señal `INTENCION` (§3).
- **C8. Confianza.** Solo cuentan las señales **positivas**, y «tipo de fuente» es `source_type` (conversación, cotización, oportunidad, tarea, variante) (T10):
  - `ALTA`: dos o más positivas de dos o más tipos;
  - `MEDIA`: dos o más positivas de un solo tipo, o exactamente una con `now − at < 24 h` (un `at` futuro cuenta como menos de 24 h, T11);
  - `BAJA`: lo demás, también solo negativas;
  - nula con `SIN_DATOS`.
- **C9. Titular.** Las dos señales con más puntos (§4); empate, la de `at` más reciente; si también empatan en `at`, el orden de la tabla de §2 (T8). Si hay menos de dos positivas, entra la negativa (lectura literal, T9).
  - Forma: «{Etiqueta}: {frase 1}, y {frase 2}» (el ejemplo de §4); con una sola señal, «{Etiqueta}: {frase 1}». Las demás señales van como etiquetas.
  - Etiquetas: «Alta prioridad» (§4); «Media prioridad», «Baja prioridad» y, sin señales, «Sin datos para priorizar» son provisionales del libro (P7).
  - Siempre con la frase fija «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **C10. Parámetros de las frases** (provisionales; F5-10a los fija en `es-PE.json`, P4):
  - `{tiempo}`: menos de 60 min → «N min»; menos de 24 h → «N h»; desde 24 h → «N días» («1 día»). Siempre truncado.
  - `{cuándo}`: «hoy a las HH:MM», «mañana a las HH:MM» o «el DD/MM a las HH:MM».
  - `{días}`: días completos. `{número}`: `COT-…` u `OPP-…`.
- **C11. `next_recompute_at`.** El menor instante **estrictamente posterior** a `now` entre los candidatos de los hechos que ya cumplen sus condiciones que no dependen del tiempo (estado, tipo), aunque ese instante no cambie el resultado visible. Nulo si no queda ninguno. Candidatos:
  - conversación sin responder: `last_inbound_at + 2 h`;
  - cotización por enviar: `created_at + 7 días`;
  - cotización `SENT`/`VIEWED`: `valid_until − 48 h` y `valid_until`;
  - aceptada con la oportunidad `OPEN` o sin ella: `accepted_at + 14 días`;
  - vencida sin revisión posterior: `valid_until + 7 días`;
  - rechazada: `rejected_at + 14 días`;
  - tarea abierta con `due_at`: el inicio del día local de `due_at`, `due_at` y `due_at + 48 h`;
  - oportunidad `OPEN`: `next_action_at`, cambio de etapa + 7 días, `last_activity_at + 3 días`, vuelta del stock + 72 h;
  - con exactamente una señal positiva: su `at + 24 h`, cuando la confianza baja de `MEDIA` a `BAJA` (T6).
- **C12. Quién mira.** Cada escenario se calcula con **todas** las señales, como lo guarda la fila y lo ve el alcance `ORGANIZATION`. E23 muestra el recálculo para un vendedor `OWN` (§8, D-SI-5 (a)).

---

## Escenarios

### E01 · Sin señales

**Cliente A.** `now` 10/03 10:00. Sin conversación abierta, cotización, tarea ni oportunidad.

| Señal   | Fuente | `at` | Puntos |
| ------- | ------ | ---- | ------ |
| ninguna | —      | —    | —      |

- **Resultado:** puntaje 0 · `SIN_DATOS` · intención `SIN_DATOS` · confianza nula · `next_recompute_at` nulo.
- **Titular:** «Sin datos para priorizar» (C9, provisional). «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** sin señales no hay suma ni categoría (§3). Con poco uso de cotizaciones, tareas y oportunidades, este será el caso más común; es honesto, no un error (ADR-050, «Consequences»).

### E02 · Solo `QUOTE_DECLINED_RECENT`

**Cliente B.** `now` 10/03 10:00. `COT-000002` rechazada por el cliente el 07/03 09:00.

| Señal                   | Fuente       | `at`        | Puntos |
| ----------------------- | ------------ | ----------- | ------ |
| `QUOTE_DECLINED_RECENT` | `COT-000002` | 07/03 09:00 | −20    |

- **Resultado:** puntaje 0 · `BAJA` · intención `BAJA` · confianza `BAJA` · `next_recompute_at` 21/03 09:00.
- **Titular:** `QUOTE_DECLINED_RECENT`. «Baja prioridad: rechazó una cotización hace 3 días». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** la suma −20 se acota a 0. Con solo señales negativas la categoría es `BAJA`, no `SIN_DATOS` (C6). La intención suma −20: negativa, `BAJA` (C7). Sin positivas, confianza `BAJA` (C8). Hace 3 días y 1 h → «3 días». La ventana de 14 días termina el 21/03 09:00.

### E03 · Pregunta D-SI-1 (a): cotización aceptada sin venta cerrada

**Cliente C.** `now` 10/03 10:00. `COT-000003` aceptada el 09/03 16:00, sin oportunidad.

| Señal                 | Fuente       | `at`        | Puntos |
| --------------------- | ------------ | ----------- | ------ |
| `QUOTE_ACCEPTED_OPEN` | `COT-000003` | 09/03 16:00 | 35     |

- **Resultado:** puntaje 35 · `MEDIA` · intención `ALTA` · confianza `MEDIA` · `next_recompute_at` 10/03 16:00.
- **Titular:** `QUOTE_ACCEPTED_OPEN`. «Media prioridad: aceptó la cotización y falta cerrar la venta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** 35 está en 30–59. La intención 35 llega justo a `ALTA` (≥ 35). Una sola positiva de hace 18 h → `MEDIA`; a las 16:00 cumple 24 h y pasa a `BAJA` (C11). La ventana de 14 días acaba el 23/03 16:00. Comparar con E04.

### E04 · Pregunta D-SI-1 (b): sin respuesta desde 2 h

**Cliente D.** `now` 10/03 10:00. `C-04` sin responder; el último mensaje del cliente llegó a las 08:00.

| Señal        | Fuente | `at`        | Puntos |
| ------------ | ------ | ----------- | ------ |
| `UNANSWERED` | `C-04` | 10/03 08:00 | 40     |

- **Resultado:** puntaje 40 · `MEDIA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` 11/03 08:00.
- **Titular:** `UNANSWERED`. «Media prioridad: escribió hace 2 h y todavía espera respuesta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** a 2 h exactas ya vale 40 (C2). `UNANSWERED` es `URGENCIA`: no hay intención. Una sola positiva de hace 2 h → `MEDIA` hasta las 08:00 del día siguiente. **En la lista, Cliente D (40) va antes que Cliente C (35, E03):** es el punto que D-SI-1 pidió validar (P1).

### E05 · `UNANSWERED` a 1 h 59 min

**Cliente E.** `now` 10/03 10:00. `C-05` sin responder desde las 08:01.

| Señal        | Fuente | `at`        | Puntos |
| ------------ | ------ | ----------- | ------ |
| `UNANSWERED` | `C-05` | 10/03 08:01 | 30     |

- **Resultado:** puntaje 30 · `MEDIA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` 10/03 10:01.
- **Titular:** `UNANSWERED`. «Media prioridad: escribió hace 1 h y todavía espera respuesta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** 1 h 59 min < 2 h → 30, justo el borde inferior de `MEDIA`. A las 10:01 cumple 2 h (E06). «1 h» sale de truncar 1 h 59 min (C10, P4).

### E06 · `UNANSWERED` a 2 h (el mismo cliente, un minuto después)

**Cliente E** (E05). `now` 10/03 10:01.

| Señal        | Fuente | `at`        | Puntos |
| ------------ | ------ | ----------- | ------ |
| `UNANSWERED` | `C-05` | 10/03 08:01 | 40     |

- **Resultado:** puntaje 40 · `MEDIA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` 11/03 08:01.
- **Titular:** `UNANSWERED`. «Media prioridad: escribió hace 2 h y todavía espera respuesta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** `now − at` = 2 h → 40 (C2). El barredor lo recalcula gracias al `next_recompute_at` de E05. Lo siguiente que cambia solo es la confianza, a las 24 h.

### E07 · `QUOTE_EXPIRING` justo en 48 h

**Cliente F.** `now` 10/03 10:00. `COT-000007` enviada el 08/03 15:00, vigente hasta el 12/03 10:00.

| Señal                 | Fuente       | `at`        | Puntos |
| --------------------- | ------------ | ----------- | ------ |
| `QUOTE_SENT_AWAITING` | `COT-000007` | 08/03 15:00 | 20     |
| `QUOTE_EXPIRING`      | `COT-000007` | 12/03 10:00 | 20     |

- **Resultado:** puntaje 40 · `MEDIA` · intención `MEDIA` · confianza `MEDIA` · `next_recompute_at` 12/03 10:00.
- **Titular:** `QUOTE_EXPIRING`, `QUOTE_SENT_AWAITING`. «Media prioridad: su cotización vence el 12/03 a las 10:00, y tiene una cotización enviada sin respuesta (COT-000007)». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** faltan 48 h exactas → `QUOTE_EXPIRING` entra (≤ 48 h, C2). 20 + 20 = 40. Solo `QUOTE_SENT_AWAITING` es `INTENCION`: 20 → `MEDIA`. Dos positivas de la misma cotización → `MEDIA` (C8). Empate a 20 en el titular: gana el `at` más reciente, el `valid_until` (C3, C9). El 12/03 10:00 deja de estar vigente y salen las dos.

### E08 · Un minuto antes de la ventana de 48 h

**Cliente F** (E07). `now` 10/03 09:59.

| Señal                 | Fuente       | `at`        | Puntos |
| --------------------- | ------------ | ----------- | ------ |
| `QUOTE_SENT_AWAITING` | `COT-000007` | 08/03 15:00 | 20     |

- **Resultado:** puntaje 20 · `BAJA` · intención `MEDIA` · confianza `BAJA` · `next_recompute_at` 10/03 10:00.
- **Titular:** `QUOTE_SENT_AWAITING`. «Baja prioridad: tiene una cotización enviada sin respuesta (COT-000007)». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** faltan 48 h 1 min → todavía no vence «pronto». Una sola positiva de hace 1 día 18 h 59 min → `BAJA`. A las 10:00 entra `QUOTE_EXPIRING` y el cliente pasa a `MEDIA` (E07).

### E09 · `FOLLOW_UP_DUE_TODAY` a las 23:59 de Lima

**Cliente G.** `now` 10/03 10:00. Tarea `T-09` (seguimiento) abierta que vence el 10/03 23:59 (en UTC ya es el 11/03 04:59).

| Señal                 | Fuente | `at`        | Puntos |
| --------------------- | ------ | ----------- | ------ |
| `FOLLOW_UP_DUE_TODAY` | `T-09` | 10/03 23:59 | 10     |

- **Resultado:** puntaje 10 · `BAJA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` 10/03 23:59.
- **Titular:** `FOLLOW_UP_DUE_TODAY`. «Baja prioridad: tiene un seguimiento para hoy». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** vence dentro del día local de Lima aunque en UTC ya sea otro día (C1). Una sola positiva con `at` futuro → `MEDIA` (C8, T11). El próximo cambio es su `due_at`: justo después de las 23:59 pasa a vencida (25, C5; el borde está en T3).

### E10 · Seguimiento que vence a las 00:00 del día siguiente

**Cliente H.** `now` 10/03 10:00. Tarea `T-10` (seguimiento) que vence el 11/03 00:00.

| Señal   | Fuente | `at` | Puntos |
| ------- | ------ | ---- | ------ |
| ninguna | —      | —    | —      |

- **Resultado:** puntaje 0 · `SIN_DATOS` · intención `SIN_DATOS` · confianza nula · `next_recompute_at` 11/03 00:00.
- **Titular:** «Sin datos para priorizar». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** las 00:00 del 11/03 ya son el día siguiente en Lima: hoy no vence. El inicio de ese día y el `due_at` coinciden, y ese es el próximo cambio. Sin señales, la fila derivada no existe (§5): ver T7.

### E11 · Cambio de día local

**Cliente I.** Tarea `T-11` (llamada) que vence el 11/03 09:00. Dos momentos:

| `now`       | Señal                 | Fuente | `at`        | Puntos |
| ----------- | --------------------- | ------ | ----------- | ------ |
| 10/03 23:59 | ninguna               | —      | —           | —      |
| 11/03 00:00 | `FOLLOW_UP_DUE_TODAY` | `T-11` | 11/03 09:00 | 10     |

- **Resultado a las 23:59:** puntaje 0 · `SIN_DATOS` · intención `SIN_DATOS` · confianza nula · `next_recompute_at` 11/03 00:00. Titular: «Sin datos para priorizar».
- **Resultado a las 00:00:** puntaje 10 · `BAJA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` 11/03 09:00. Titular: «Baja prioridad: tiene un seguimiento para hoy».
- En los dos: «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** a las 23:59 de Lima (04:59 UTC del 11/03) el día local aún es el 10: la tarea no es «para hoy». A las 00:00 cambia el día local y entra la señal. Lo siguiente es el `due_at` (09:00), cuando pasa a vencida.

### E12 · `FOLLOW_UP_OVERDUE` a 24 h

**Cliente J.** `now` 10/03 10:00. Tarea `T-12` (seguimiento) abierta que venció el 09/03 10:00.

| Señal               | Fuente | `at`        | Puntos |
| ------------------- | ------ | ----------- | ------ |
| `FOLLOW_UP_OVERDUE` | `T-12` | 09/03 10:00 | 25     |

- **Resultado:** puntaje 25 · `BAJA` · intención `SIN_DATOS` · confianza `BAJA` · `next_recompute_at` 11/03 10:00.
- **Titular:** `FOLLOW_UP_OVERDUE`. «Baja prioridad: un seguimiento venció hace 1 día». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** vencida hace 24 h → 25 (los 35 llegan a las 48 h). La confianza ya es `BAJA`: «menos de 24 h» no incluye las 24 h exactas (C8). A las 48 h, el 11/03 10:00, sube a 35.

### E13 · `FOLLOW_UP_OVERDUE` a 48 h

**Cliente K.** `now` 10/03 10:00. Tarea `T-13` (seguimiento) abierta que venció el 08/03 10:00.

| Señal               | Fuente | `at`        | Puntos |
| ------------------- | ------ | ----------- | ------ |
| `FOLLOW_UP_OVERDUE` | `T-13` | 08/03 10:00 | 35     |

- **Resultado:** puntaje 35 · `MEDIA` · intención `SIN_DATOS` · confianza `BAJA` · `next_recompute_at` nulo.
- **Titular:** `FOLLOW_UP_OVERDUE`. «Media prioridad: un seguimiento venció hace 2 días». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** 48 h exactas → 35 (C2). Ninguna regla cambia ya con el tiempo: la tarea sigue vencida hasta que alguien la cierre (un evento).

### E14 · Tope a 100

**Cliente L.** `now` 10/03 10:00.

- `C-14` sin responder desde las 07:00; a las 07:05 se anotó que pidió una persona.
- `COT-000014` aceptada el 08/03 12:00, con `OPP-000014` abierta (probabilidad 40, última actividad el 08/03 12:00).
- Tarea `T-14a` de cobro sin fecha, creada el 08/03 12:00.
- Tarea `T-14b` (seguimiento) que venció el 09/03 18:00.

| Señal                 | Fuente       | `at`        | Puntos |
| --------------------- | ------------ | ----------- | ------ |
| `UNANSWERED`          | `C-14`       | 10/03 07:00 | 40     |
| `HUMAN_REQUESTED`     | `C-14`       | 10/03 07:05 | 25     |
| `QUOTE_ACCEPTED_OPEN` | `COT-000014` | 08/03 12:00 | 35     |
| `PAYMENT_PENDING`     | `T-14a`      | 08/03 12:00 | 30     |
| `FOLLOW_UP_OVERDUE`   | `T-14b`      | 09/03 18:00 | 25     |

- **Resultado:** puntaje 100 · `ALTA` · intención `ALTA` · confianza `ALTA` · `next_recompute_at` 11/03 12:00.
- **Titular:** `UNANSWERED`, `QUOTE_ACCEPTED_OPEN`. «Alta prioridad: escribió hace 3 h y todavía espera respuesta, y aceptó la cotización y falta cerrar la venta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Etiquetas:** «tiene un cobro pendiente», «pidió que lo atienda una persona», «un seguimiento venció hace 16 h».
- **Por qué:** 40 + 25 + 35 + 30 + 25 = 155 → **tope 100**. Intención 35 + 30 = 65 → `ALTA`. Positivas de conversación, cotización y tarea → `ALTA`. El próximo cambio es el 11/03 12:00, cuando `OPP-000014` cumple 3 días sin actividad y entra `OPPORTUNITY_STALE` (aunque el puntaje siga en 100). La vencida sube a 35 el 11/03 18:00. Ver P5.

### E15 · Empate de señales en el titular

**Cliente M.** `now` 10/03 10:00. `C-15` sin responder desde las 09:20; a las 09:22 se anotó que pidió una persona. Tarea `T-15` (seguimiento) que vencía hoy a las 08:00.

| Señal               | Fuente | `at`        | Puntos |
| ------------------- | ------ | ----------- | ------ |
| `UNANSWERED`        | `C-15` | 10/03 09:20 | 30     |
| `HUMAN_REQUESTED`   | `C-15` | 10/03 09:22 | 25     |
| `FOLLOW_UP_OVERDUE` | `T-15` | 10/03 08:00 | 25     |

- **Resultado:** puntaje 80 · `ALTA` · intención `SIN_DATOS` · confianza `ALTA` · `next_recompute_at` 10/03 11:20.
- **Titular:** `UNANSWERED`, `HUMAN_REQUESTED`. «Alta prioridad: escribió hace 40 min y todavía espera respuesta, y pidió que lo atienda una persona». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Etiquetas:** «un seguimiento venció hace 2 h».
- **Por qué:** 30 + 25 + 25 = 80. El segundo puesto empata a 25: gana `HUMAN_REQUESTED` (09:22, más reciente que 08:00). La tarea vence hoy pero ya pasó su hora: es vencida, no «para hoy» (C5). A las 11:20 la espera llega a 2 h y el puntaje sube a 90.

### E16 · `HUMAN_REQUESTED` que puede venir del copiloto (D-SI-3)

**Cliente N.** `now` 10/03 09:30. `C-16` sin responder desde las 09:00. A las 09:10 alguien del equipo pidió un borrador al copiloto y el detector anotó que el cliente pidió una persona (el motivo queda en la conversación y la prioridad no lo usa).

| Señal             | Fuente | `at`        | Puntos |
| ----------------- | ------ | ----------- | ------ |
| `UNANSWERED`      | `C-16` | 10/03 09:00 | 30     |
| `HUMAN_REQUESTED` | `C-16` | 10/03 09:10 | 25     |

- **Resultado:** puntaje 55 · `MEDIA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` 10/03 11:00.
- **Titular:** `UNANSWERED`, `HUMAN_REQUESTED`. «Media prioridad: escribió hace 30 min y todavía espera respuesta, y pidió que lo atienda una persona». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** 30 + 25 = 55. Las dos positivas son de la misma conversación → `MEDIA`. **`HUMAN_REQUESTED` puede venir del copiloto:** `human_requested_at` lo fija una acción del equipo o el detector de texto del copiloto (`ai_agents/detectors.py`). Motor A no lee el texto, pero esa huella sí pesa (D-SI-3). La frase nunca dice el motivo (`UPSET`, §2). A las 11:00 la espera llega a 2 h (65, `ALTA`).

### E17 · Dos cotizaciones por enviar: una señal por código

**Cliente O.** `now` 10/03 10:00. `COT-000017` en borrador desde el 08/03 09:00 y `COT-000018` en borrador desde el 09/03 09:00.

| Señal                  | Fuente       | `at`        | Puntos |
| ---------------------- | ------------ | ----------- | ------ |
| `QUOTE_IN_PREPARATION` | `COT-000018` | 09/03 09:00 | 20     |

- **Resultado:** puntaje 20 · `BAJA` · intención `MEDIA` · confianza `BAJA` · `next_recompute_at` 15/03 09:00.
- **Titular:** `QUOTE_IN_PREPARATION`. «Baja prioridad: tiene una cotización por enviar (COT-000018)». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** una señal por código: empate a 20, gana la más reciente (C4). No suma 40. Una sola positiva de hace 25 h → `BAJA`. El 15/03 09:00 `COT-000017` sale de su ventana de 7 días: es el próximo candidato aunque no cambie lo visible (C11).

### E18 · Respuesta fallida

**Cliente P.** `now` 10/03 10:30. `C-18`: el cliente escribió a las 08:00 y la respuesta de las 08:30 terminó `FAILED`.

| Señal          | Fuente | `at`        | Puntos |
| -------------- | ------ | ----------- | ------ |
| `UNANSWERED`   | `C-18` | 10/03 08:00 | 40     |
| `REPLY_FAILED` | `C-18` | 10/03 08:30 | 15     |

- **Resultado:** puntaje 55 · `MEDIA` · intención `SIN_DATOS` · confianza `MEDIA` · `next_recompute_at` nulo.
- **Titular:** `UNANSWERED`, `REPLY_FAILED`. «Media prioridad: escribió hace 2 h y todavía espera respuesta, y tu última respuesta no le llegó». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** una respuesta que falla deja la conversación sin responder (F7b-14, #1102), con `at` en el mensaje del cliente: 2 h 30 min → 40. 40 + 15 = 55. Ya no queda ningún umbral de tiempo.

### E19 · El ejemplo de ADR-050 §4

**Cliente Q.** `now` 10/03 10:00. `C-19` sin responder desde las 07:00; `COT-000123` en borrador desde las 07:30.

| Señal                  | Fuente       | `at`        | Puntos |
| ---------------------- | ------------ | ----------- | ------ |
| `UNANSWERED`           | `C-19`       | 10/03 07:00 | 40     |
| `QUOTE_IN_PREPARATION` | `COT-000123` | 10/03 07:30 | 20     |

- **Resultado:** puntaje 60 · `ALTA` · intención `MEDIA` · confianza `ALTA` · `next_recompute_at` 17/03 07:30.
- **Titular:** `UNANSWERED`, `QUOTE_IN_PREPARATION`. «Alta prioridad: escribió hace 3 h y todavía espera respuesta, y tiene una cotización por enviar (COT-000123)». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** 40 + 20 = 60, justo el umbral de `ALTA`. Es el titular de §4, letra por letra. La frase no dice que el cliente «pidió» una cotización: Motor A solo sabe que hay una por enviar.

### E20 · Oportunidad: tercer desempate

**Cliente R.** `now` 10/03 10:00. `OPP-000020` abierta: probabilidad 70, próxima acción el 09/03 15:00 y última actividad y última edición el 06/03 10:00.

| Señal                          | Fuente       | `at`        | Puntos |
| ------------------------------ | ------------ | ----------- | ------ |
| `OPPORTUNITY_NEXT_ACTION_DUE`  | `OPP-000020` | 09/03 15:00 | 15     |
| `OPPORTUNITY_HIGH_PROBABILITY` | `OPP-000020` | 06/03 10:00 | 10     |
| `OPPORTUNITY_STALE`            | `OPP-000020` | 06/03 10:00 | 10     |

- **Resultado:** puntaje 35 · `MEDIA` · intención `BAJA` · confianza `MEDIA` · `next_recompute_at` nulo.
- **Titular:** `OPPORTUNITY_NEXT_ACTION_DUE`, `OPPORTUNITY_HIGH_PROBABILITY`. «Media prioridad: la próxima acción de OPP-000020 ya venció, y su oportunidad tiene probabilidad alta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Etiquetas:** «su oportunidad lleva 4 días sin actividad».
- **Por qué:** 15 + 10 + 10 = 35. Solo `OPPORTUNITY_HIGH_PROBABILITY` es `INTENCION`: 10 → `BAJA`. Tres positivas de la misma oportunidad → `MEDIA`. El segundo puesto empata en puntos y en `at`: decide el orden de la tabla de §2 (C9). «Probabilidad alta» es el campo `probability` que fija el vendedor en la oportunidad, no el puntaje (P8).

### E21 · Oportunidad que avanzó, con una señal futura

**Cliente S.** `now` 10/03 10:00. `OPP-000021` abierta (probabilidad 30) pasó a una etapa posterior el 08/03 16:00; esa es también su última actividad.

| Señal                  | Fuente       | `at`        | Puntos |
| ---------------------- | ------------ | ----------- | ------ |
| `OPPORTUNITY_ADVANCED` | `OPP-000021` | 08/03 16:00 | 10     |

- **Resultado:** puntaje 10 · `BAJA` · intención `BAJA` · confianza `BAJA` · `next_recompute_at` 11/03 16:00.
- **Titular:** `OPPORTUNITY_ADVANCED`. «Baja prioridad: su oportunidad avanzó de etapa». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** una sola positiva de hace 42 h → `BAJA`. El 11/03 16:00 cumple 3 días sin actividad y entra `OPPORTUNITY_STALE` (20, `BAJA`); el avance sale de su ventana el 15/03 16:00.

### E22 · Cotización vencida hace poco

**Cliente T.** `now` 10/03 10:00. `COT-000022` vencida (`EXPIRED`) con `valid_until` el 08/03 23:59, sin revisión posterior emitida.

| Señal                  | Fuente       | `at`        | Puntos |
| ---------------------- | ------------ | ----------- | ------ |
| `QUOTE_EXPIRED_RECENT` | `COT-000022` | 08/03 23:59 | 10     |

- **Resultado:** puntaje 10 · `BAJA` · intención `BAJA` · confianza `BAJA` · `next_recompute_at` 15/03 23:59.
- **Titular:** `QUOTE_EXPIRED_RECENT`. «Baja prioridad: su cotización venció hace poco». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** dentro de los 7 días. Una sola positiva de hace 34 h → `BAJA`. Sale de la ventana el 15/03 23:59.

### E23 · Una señal que un vendedor `OWN` no ve (D-SI-5 (a))

**Cliente U.** `now` 10/03 10:00. `C-23` asignada a **Vendedor 1**, sin responder desde las 07:00. `COT-000023` vista (`VIEWED`), enviada el 05/03 11:00 y vigente hasta el 11/03 18:00; la lleva **Vendedor 2** y queda fuera del alcance `OWN` de Vendedor 1 en `quotes.view`.

| Señal                 | Fuente       | `at`        | Puntos |
| --------------------- | ------------ | ----------- | ------ |
| `UNANSWERED`          | `C-23`       | 10/03 07:00 | 40     |
| `QUOTE_SENT_AWAITING` | `COT-000023` | 05/03 11:00 | 20     |
| `QUOTE_EXPIRING`      | `COT-000023` | 11/03 18:00 | 20     |

- **Resultado guardado** (lo que ve un Supervisor con alcance `ORGANIZATION`): puntaje 80 · `ALTA` · intención `MEDIA` · confianza `ALTA` · `next_recompute_at` 11/03 18:00.
- **Titular:** «Alta prioridad: escribió hace 3 h y todavía espera respuesta, y su cotización vence mañana a las 18:00». Etiqueta: «tiene una cotización enviada sin respuesta (COT-000023)». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»

**Lo que ve Vendedor 1** (`sales_priority.view` con alcance `OWN`): la fila es visible por su conversación (§8), pero la explicación se recalcula con `engine` sobre la única señal que ve: puntaje 40 · `MEDIA` · intención `SIN_DATOS` · confianza `MEDIA`. Titular: «Media prioridad: escribió hace 3 h y todavía espera respuesta». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»

- **Por qué:** 40 + 20 + 20 = 80. En el titular guardado, el empate a 20 lo gana `QUOTE_EXPIRING` (`at` más reciente). Vendedor 1 no ve ni el 80, ni `ALTA`, ni `COT-000023`. Por D-SI-5 (a) tampoco recibe el orden por el puntaje guardado, los filtros sobre lo guardado (`category`, `intent`, `pending_quote`, `overdue_followup`, `waiting`) ni la insignia del Inbox: con ellos podría inferir que existe una cotización que no puede ver.

### E24 · Volvió el stock (F5-10i)

**Cliente V.** `now` 10/03 10:00. `OPP-000024` abierta (probabilidad 40, última actividad el 09/03 11:00) con la variante `V-24`, cuyo disponible local pasó de 0 a 3 el 09/03 12:00.

| Señal        | Fuente | `at`        | Puntos |
| ------------ | ------ | ----------- | ------ |
| `STOCK_BACK` | `V-24` | 09/03 12:00 | 15     |

- **Resultado:** puntaje 15 · `BAJA` · intención `MEDIA` · confianza `MEDIA` · `next_recompute_at` 10/03 12:00.
- **Titular:** `STOCK_BACK`. «Baja prioridad: volvió el stock de un producto que le interesa». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** dentro de las 72 h, solo con inventario local (ADR-028). Intención 15 → `MEDIA`. Una sola positiva de hace 22 h → `MEDIA` hasta las 12:00 de hoy. Después vienen `OPPORTUNITY_STALE` (12/03 11:00) y el fin de la ventana (12/03 12:00). Esta señal llega en F5-10i (#1197), no en F5-10b.

### E25 · Cotización aceptada con la oportunidad ya ganada

**Cliente W.** `now` 10/03 10:00. `COT-000025` aceptada el 09/03 16:00; su oportunidad `OPP-000025` está ganada (`WON`).

| Señal   | Fuente | `at` | Puntos |
| ------- | ------ | ---- | ------ |
| ninguna | —      | —    | —      |

- **Resultado:** puntaje 0 · `SIN_DATOS` · intención `SIN_DATOS` · confianza nula · `next_recompute_at` nulo.
- **Titular:** «Sin datos para priorizar». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** `QUOTE_ACCEPTED_OPEN` exige la oportunidad `OPEN` o ninguna: aquí la venta ya se cerró. La oportunidad ganada no da candidatos de tiempo (C11). Comparar con E03.

### E26 · Cobro vencido: dos señales de la misma tarea

**Cliente X.** `now` 10/03 10:00. Tarea `T-26` de cobro (`COLLECTION`), creada el 05/03 10:00 y vencida el 09/03 10:00.

| Señal               | Fuente | `at`        | Puntos |
| ------------------- | ------ | ----------- | ------ |
| `PAYMENT_PENDING`   | `T-26` | 05/03 10:00 | 30     |
| `FOLLOW_UP_OVERDUE` | `T-26` | 09/03 10:00 | 25     |

- **Resultado:** puntaje 55 · `MEDIA` · intención `MEDIA` · confianza `MEDIA` · `next_recompute_at` 11/03 10:00.
- **Titular:** `PAYMENT_PENDING`, `FOLLOW_UP_OVERDUE`. «Media prioridad: tiene un cobro pendiente, y un seguimiento venció hace 1 día». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** §2 aplica «vencida» a cualquier tarea abierta, también a la de cobro (C5): 30 + 25 = 55. Intención 30 → `MEDIA`. Dos positivas de la misma tarea → `MEDIA`. A las 48 h sube a 65 (`ALTA`). Ver P3.

### E27 · Rechazó una cotización y vuelve a escribir

**Cliente Y.** `now` 10/03 10:00. `C-27` sin responder desde las 07:30. `COT-000027` rechazada por el cliente el 05/03 09:00.

| Señal                   | Fuente       | `at`        | Puntos |
| ----------------------- | ------------ | ----------- | ------ |
| `UNANSWERED`            | `C-27`       | 10/03 07:30 | 40     |
| `QUOTE_DECLINED_RECENT` | `COT-000027` | 05/03 09:00 | −20    |

- **Resultado:** puntaje 20 · `BAJA` · intención `BAJA` · confianza `MEDIA` · `next_recompute_at` 11/03 07:30.
- **Titular:** `UNANSWERED`, `QUOTE_DECLINED_RECENT`. «Baja prioridad: escribió hace 2 h y todavía espera respuesta, y rechazó una cotización hace 5 días». «Puntaje para ordenar el trabajo; no es una probabilidad de compra.»
- **Por qué:** 40 − 20 = 20 → `BAJA`. Intención −20 → `BAJA`. Una sola positiva de hace 2 h 30 min → `MEDIA`. Con una sola positiva, el titular toma la negativa como segunda señal (C9, T9). Ver P2.

---

## Resumen para la prueba de tabla

Con alcance `ORGANIZATION` (todas las señales). «—» es nulo.

| ID   | `now`       | Puntaje | Categoría   | Intención   | Confianza | `next_recompute_at` | Señales del titular                                           |
| ---- | ----------- | ------- | ----------- | ----------- | --------- | ------------------- | ------------------------------------------------------------- |
| E01  | 10/03 10:00 | 0       | `SIN_DATOS` | `SIN_DATOS` | —         | —                   | —                                                             |
| E02  | 10/03 10:00 | 0       | `BAJA`      | `BAJA`      | `BAJA`    | 21/03 09:00         | `QUOTE_DECLINED_RECENT`                                       |
| E03  | 10/03 10:00 | 35      | `MEDIA`     | `ALTA`      | `MEDIA`   | 10/03 16:00         | `QUOTE_ACCEPTED_OPEN`                                         |
| E04  | 10/03 10:00 | 40      | `MEDIA`     | `SIN_DATOS` | `MEDIA`   | 11/03 08:00         | `UNANSWERED`                                                  |
| E05  | 10/03 10:00 | 30      | `MEDIA`     | `SIN_DATOS` | `MEDIA`   | 10/03 10:01         | `UNANSWERED`                                                  |
| E06  | 10/03 10:01 | 40      | `MEDIA`     | `SIN_DATOS` | `MEDIA`   | 11/03 08:01         | `UNANSWERED`                                                  |
| E07  | 10/03 10:00 | 40      | `MEDIA`     | `MEDIA`     | `MEDIA`   | 12/03 10:00         | `QUOTE_EXPIRING`, `QUOTE_SENT_AWAITING`                       |
| E08  | 10/03 09:59 | 20      | `BAJA`      | `MEDIA`     | `BAJA`    | 10/03 10:00         | `QUOTE_SENT_AWAITING`                                         |
| E09  | 10/03 10:00 | 10      | `BAJA`      | `SIN_DATOS` | `MEDIA`   | 10/03 23:59         | `FOLLOW_UP_DUE_TODAY`                                         |
| E10  | 10/03 10:00 | 0       | `SIN_DATOS` | `SIN_DATOS` | —         | 11/03 00:00         | —                                                             |
| E11a | 10/03 23:59 | 0       | `SIN_DATOS` | `SIN_DATOS` | —         | 11/03 00:00         | —                                                             |
| E11b | 11/03 00:00 | 10      | `BAJA`      | `SIN_DATOS` | `MEDIA`   | 11/03 09:00         | `FOLLOW_UP_DUE_TODAY`                                         |
| E12  | 10/03 10:00 | 25      | `BAJA`      | `SIN_DATOS` | `BAJA`    | 11/03 10:00         | `FOLLOW_UP_OVERDUE`                                           |
| E13  | 10/03 10:00 | 35      | `MEDIA`     | `SIN_DATOS` | `BAJA`    | —                   | `FOLLOW_UP_OVERDUE`                                           |
| E14  | 10/03 10:00 | 100     | `ALTA`      | `ALTA`      | `ALTA`    | 11/03 12:00         | `UNANSWERED`, `QUOTE_ACCEPTED_OPEN`                           |
| E15  | 10/03 10:00 | 80      | `ALTA`      | `SIN_DATOS` | `ALTA`    | 10/03 11:20         | `UNANSWERED`, `HUMAN_REQUESTED`                               |
| E16  | 10/03 09:30 | 55      | `MEDIA`     | `SIN_DATOS` | `MEDIA`   | 10/03 11:00         | `UNANSWERED`, `HUMAN_REQUESTED`                               |
| E17  | 10/03 10:00 | 20      | `BAJA`      | `MEDIA`     | `BAJA`    | 15/03 09:00         | `QUOTE_IN_PREPARATION`                                        |
| E18  | 10/03 10:30 | 55      | `MEDIA`     | `SIN_DATOS` | `MEDIA`   | —                   | `UNANSWERED`, `REPLY_FAILED`                                  |
| E19  | 10/03 10:00 | 60      | `ALTA`      | `MEDIA`     | `ALTA`    | 17/03 07:30         | `UNANSWERED`, `QUOTE_IN_PREPARATION`                          |
| E20  | 10/03 10:00 | 35      | `MEDIA`     | `BAJA`      | `MEDIA`   | —                   | `OPPORTUNITY_NEXT_ACTION_DUE`, `OPPORTUNITY_HIGH_PROBABILITY` |
| E21  | 10/03 10:00 | 10      | `BAJA`      | `BAJA`      | `BAJA`    | 11/03 16:00         | `OPPORTUNITY_ADVANCED`                                        |
| E22  | 10/03 10:00 | 10      | `BAJA`      | `BAJA`      | `BAJA`    | 15/03 23:59         | `QUOTE_EXPIRED_RECENT`                                        |
| E23  | 10/03 10:00 | 80      | `ALTA`      | `MEDIA`     | `ALTA`    | 11/03 18:00         | `UNANSWERED`, `QUOTE_EXPIRING`                                |
| E24  | 10/03 10:00 | 15      | `BAJA`      | `MEDIA`     | `MEDIA`   | 10/03 12:00         | `STOCK_BACK`                                                  |
| E25  | 10/03 10:00 | 0       | `SIN_DATOS` | `SIN_DATOS` | —         | —                   | —                                                             |
| E26  | 10/03 10:00 | 55      | `MEDIA`     | `MEDIA`     | `MEDIA`   | 11/03 10:00         | `PAYMENT_PENDING`, `FOLLOW_UP_OVERDUE`                        |
| E27  | 10/03 10:00 | 20      | `BAJA`      | `BAJA`      | `MEDIA`   | 11/03 07:30         | `UNANSWERED`, `QUOTE_DECLINED_RECENT`                         |

E23 con alcance `OWN` (Vendedor 1): 40 · `MEDIA` · `SIN_DATOS` · `MEDIA` · `UNANSWERED`.

## Preguntas para el propietario (insumo para `A2`, sin cambiar `A1`)

`A1` no cambia (D-SI-1): si un caso le parece mal ordenado, la respuesta se guarda para revisarla con datos reales en `A2`.

- **P1 (E03 y E04, D-SI-1).** Un cliente que aceptó una cotización y todavía no cerró la venta (35) queda **debajo** de uno que escribió hace 2 h (40). Los dos son `MEDIA`; ninguno llega solo a `ALTA`. ¿Le parece bien ese orden?
- **P2 (E27).** Un cliente que rechazó una cotización hace 5 días y vuelve a escribir queda en `BAJA` (20) aunque espera respuesta desde hace 2 h 30 min. ¿Debería pesar menos el rechazo cuando el cliente vuelve a escribir?
- **P3 (E26).** Un cobro vencido cuenta dos veces: «cobro pendiente» (30) y «un seguimiento venció» (25). ¿Le parece bien? ¿Se entiende «seguimiento» para una tarea de cobro?
- **P4 (E05).** Para 1 h 59 min, la frase dice «escribió hace 1 h». ¿Prefiere «hace 1 h 59 min», «hace casi 2 h» o está bien así?
- **P5 (E14).** Con el tope, varios clientes muy distintos pueden quedar en 100, y la lista los desempata por un identificador interno, sin un criterio que el equipo vea. ¿Es aceptable en `A1`?
- **P6 (E09 y E11).** Un seguimiento «para hoy» suma solo 10 (`BAJA`): queda debajo de cualquier cliente que acaba de escribir (30). ¿Es lo que espera?
- **P7 (C9).** ADR-050 solo fija «Alta prioridad». ¿Le sirven «Media prioridad», «Baja prioridad» y «Sin datos para priorizar»?
- **P8 (E20).** La frase «su oportunidad tiene probabilidad alta» (la probabilidad que puso el vendedor) aparece junto a «no es una probabilidad de compra». ¿Se entiende o confunde al equipo?

## Huecos técnicos para F5-10a y F5-10b

No son preguntas para el propietario ni cambian `A1`: ADR-050 no los precisa y el código tiene que decidirlos. Cada uno está resuelto aquí con una convención y ningún escenario depende de los dos primeros.

- **T1.** Puntaje 0 con señales positivas y negativas (10 − 20 → 0): §3 no da categoría (no es 1–29 ni «solo negativas»).
- **T2.** Intención con suma 0 y alguna señal `INTENCION` (20 − 20): §3 tampoco la cubre.
- **T3.** Bordes que se cruzan «justo después»: en `at + N` exacto una ventana «hace ≤ N» se sigue cumpliendo (C2), y en el `due_at` exacto la tarea todavía no está vencida (`due_at < now` es estricto). Un recálculo en ese mismo instante deja el resultado igual; conviene recalcular justo después (E09, E11).
- **T4.** El `at` de las señales que §2 no fija (C3).
- **T5.** «Para hoy» y «vencida» son excluyentes en este libro (C5). Las tareas `is_all_day` se tratan por su `due_at`, como cualquier otra.
- **T6.** `next_recompute_at` incluye `due_at + 48 h` (de 25 a 35) y `at + 24 h` (cambio de confianza), que la lista de §3 no nombra pero son reglas que cambian solas (C11).
- **T7.** Un contacto sin señales con un cambio futuro (E10, E11 a las 23:59) no tiene fila (§5): el barredor no lo ve y la señal aparece con el siguiente evento o la reconciliación diaria. Es para F5-10d1 y F5-10d2.
- **T8.** El tercer desempate del titular por el orden de la tabla de §2 (C9, E20).
- **T9.** La negativa entra en el titular si hay menos de dos positivas (C9, E02 y E27).
- **T10.** «Tipo de fuente» de la confianza es `source_type`, no la fila concreta (C8).
- **T11.** Un `at` futuro cuenta como «menos de 24 h» en la confianza (C8, E09).
