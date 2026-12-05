# ADR-053: Enmienda a ADR-048: preautorización permanente de la fase 2a (A1 y A2), identidad propia del programa, ritmo, auditoría, suspensión y revocación

- **Status:** Proposed
- **Date:** 2026-12-05
- **Deciders:** propuesto por un agente del programa autónomo para la decisión del propietario. **No lo decide el programa autónomo:** cambia quién inicia un despliegue de producción (ADR-033 §7, ADR-048 §3) y añade prohibiciones al programa (ADR-015 §3, ADR-048 §12), así que queda fuera de lo que ADR-015 §5 deja decidir al programa. Mientras esté `Proposed` no obliga a nada.
- **Vigencia:** aunque se acepte, **nada de lo que describe entra en vigor** hasta que la habilitación de cada fase quede registrada por el procedimiento de ADR-048 §1 (y §6 de este ADR). **No cambia ni relaja ninguna condición de entrada de ADR-048:** todo lo que añade es más estricto. Hasta esa habilitación rige la fase vigente, hoy la **fase 0**: cada despliegue necesita el mensaje exacto del propietario `GO DESPLIEGUE CRM <SHA de 40 caracteres>`.
- **Número:** ADR-052 está reservado para el correo empresarial ([#1298](https://github.com/PapiCuche/crm-gooddoggy/issues/1298)) y todavía no está publicado; este ADR toma el 053 y deja libre el 052.
- **Work items:** F1-21 ([#1326](https://github.com/PapiCuche/crm-gooddoggy/issues/1326), publicar este ADR como `Proposed`), F1-21-ACC ([#1327](https://github.com/PapiCuche/crm-gooddoggy/issues/1327), decisión del propietario) y F1-21a a F1-21i (#1328 a #1336), en el anexo «Plan de work items». Para la fase 1 sigue el plan de ADR-048 (F1-20a a F1-20j, checklist [#1198](https://github.com/PapiCuche/crm-gooddoggy/issues/1198)) más F1-20k ([#1325](https://github.com/PapiCuche/crm-gooddoggy/issues/1325)).
- **Related:** [ADR-048](ADR-048-continuous-delivery-policy.md) (lo enmienda en los puntos de §1; no cambia sus condiciones de entrada), [ADR-015](ADR-015-autonomous-delivery-program.md) §1, §2, §3 y §5, [ADR-033](ADR-033-production-hosting.md) §6.2, §7 y §8, [ADR-046](ADR-046-shared-host-variant.md), [ADR-034](ADR-034-ai-copilot-first.md), [ADR-049](ADR-049-internal-follow-up-automations.md), [ADR-050](ADR-050-sales-priority-motor-a.md), [ADR-028](ADR-028-store-data-connectors.md), [continuous-delivery.md](../runbooks/continuous-delivery.md)

## Context

### Lo que decidió el propietario el 2026-12-05

En la sesión del 2026-12-05 el propietario escribió, literalmente, en su mensaje «POLÍTICA DE DESPLIEGUE AUTOMÁTICO»:

> Autorizo preparar e implementar la transición hacia Continuous Delivery fase 2a de ADR-048, con preautorización permanente para los releases elegibles. Esta decisión expresa mi preferencia y autorización para diseñar esa política. No habilita inmediatamente el modo `auto` ni sustituye las verificaciones, condiciones de entrada y habilitaciones productivas exigidas por ADR-048.

Y describió la política que quiere cuando la fase 2a esté habilitada de forma legítima. El resumen quedó registrado en inglés en [#1166](https://github.com/PapiCuche/crm-gooddoggy/issues/1166) el 2026-12-05; aquí va traducido:

- **A1 y A2:** automáticos, sin aprobación por release.
- **A3:** fase 2b, solo cuando se cumplan sus requisitos de ADR-048.
- **B:** aprobación explícita por release en GitHub.
- **C:** operador y GO exacto por SHA (fase 0).
- **Límites:** ventana de lunes a jueves de 10:00 a 16:00 en `America/Lima`, sin feriados ni fechas congeladas; como mucho 2 despliegues automáticos por día, con al menos 2 h entre ellos, y ninguno en las 2 h siguientes a un release manual; nunca con un incidente que bloquee, con la otra aplicación del servidor sin salud, con un backup en curso o sin la evidencia exigida.
- **Ante un fallo:** se para la línea y nunca se reanuda sola; vuelta atrás automática solo donde ADR-048 lo permite y es seguro.
- **Lo que un release de código nunca autoriza:** conectar números, proveedores nuevos, enviar datos a terceros, activar la IA o automatizaciones comerciales.
- **Lo que esta decisión no hace:** no cambia las condiciones de entrada de ADR-048, no habilita la fase 1 ni la 2a y no es un GO de despliegue.

Esta decisión **no es una habilitación**. El propietario la escribió en la sesión; el registro de #1166 lo publicó un agente con la cuenta del propietario, porque hoy los agentes usan esa cuenta (ver «Identidad» abajo). Por eso ese comentario sirve como constancia de la decisión, nunca como habilitación de una fase (ADR-048 §1; runbook `continuous-delivery.md` §0).

### Dónde estamos (2026-12-05)

- **Fase 0 vigente.** Producción está en `fa9175a7` (desplegado el 2026-12-05). Contiene el código de F1-20b a F1-20e2 y el de F1-20i, pero **no** el de F1-20e3 ([#1241](https://github.com/PapiCuche/crm-gooddoggy/issues/1241), PR #1257). Las unidades del agente del servidor no están instaladas y nada de la fase 1 está habilitado.
- **Fase 1 implementada y verificada en un entorno seguro** (F1-20a a F1-20i, #1167 a #1175; endurecimiento F1-20e3, #1241). Faltan sus bloqueos de habilitación: [#1253](https://github.com/PapiCuche/crm-gooddoggy/issues/1253) (Docker Engine 29), el umbral de 5xx de [#1256](https://github.com/PapiCuche/crm-gooddoggy/issues/1256) (decisión del propietario), un GO de fase 0 de un SHA que contenga todo el código de la fase 1, F1-20k (#1325) y el checklist #1198 (al que el análisis del 2026-12-05 añadió casillas).
- **Identidad.** El repositorio solo tiene un colaborador, la cuenta del propietario, que es administradora. Los agentes trabajan con esa cuenta. No existe el entorno `production` ni las variables `CD_APPROVERS` y `CD_RELEASE_ENABLED`. El ruleset de `main` exige `secret scanning (gitleaks)`, `PR governance (trusted)` y `backend gate`, sin actores con bypass; ni `deploy class` ni `frontend` son obligatorios.
- **Etiqueta `incident`.** [#1247](https://github.com/PapiCuche/crm-gooddoggy/issues/1247) (un incidente de la política de GitHub, no de producción) está abierto con la etiqueta `incident`: mientras siga así, `cd-preflight.sh` bloquea.

### El cambio de fondo que trae la fase 2a

En la fase 2a, **un squash merge del programa autónomo a `main` de un cambio A1 o A2 es, en la práctica, un despliegue a producción sin que nadie lo apruebe por release.** Los controles pasan a ser: los diez gates de ADR-015 §2, el clasificador (que falla cerrado), la evidencia que el agente del servidor recalcula y las condiciones del servidor. Por eso este ADR pone el peso en tres cosas que ADR-048 dejaba para «cuando se planifique la fase 2»: quién puede escribir en `main`, cómo se suspende y se revoca, y qué queda registrado.

## Decision

### 1. Qué enmienda y cómo

- Enmienda ADR-048 **solo** en: §3 (detalle de la fase 2a y su habilitación), §5 (evidencia de un release automático), §6 (hora de inicio y vuelta atrás en la fase 2), §7 (condiciones adicionales de la fase 2a), §9 (suspensión, revocación y recuperación), §10 (registro en GitHub obligatorio en la fase 2a), §11 (permisos del token y modo `auto`), §12 (prohibiciones nuevas) y §2.1 (rutas sensibles nuevas).
- **No cambia ni relaja ninguna condición de entrada de ADR-048** (§3 fila «1», enmienda E1, §3.1). Todo lo que añade es **más estricto**. Si un punto de este ADR pareciera rebajar una condición de ADR-048, prevalece ADR-048.
- **La habilitación sigue el procedimiento de ADR-048 §1:** cada fase entra en vigor solo cuando el propietario la habilita de forma expresa y queda registrada en el issue de la decisión. Ni la aceptación de este ADR, ni un work item mergeado, ni el paso del tiempo, ni un texto del repositorio la sustituyen.
- ADR-048 no se reescribe: al aceptarse este ADR, su línea de estado y el índice remiten aquí, como ADR-036 hace con ADR-015.

### 2. Alcance de la preautorización permanente (fase 2a)

Cuando la fase 2a esté **habilitada** (§6), y solo mientras lo siga:

| Clase | Fase 2a | Quién aprueba | Ventana |
| --- | --- | --- | --- |
| **A1** (solo frontend) | Automático | Nadie por release: lo cubre esta preautorización | §5 de este ADR |
| **A2** (backend sin migraciones) | Automático | Igual | §5 |
| **A3** (migraciones de expansión) | Un clic, como en la fase 1. Automático solo en la fase 2b, tras sus requisitos de ADR-048 (4 semanas de 2a sin vuelta atrás no prevista, decisión expresa del propietario) y tras #1207 | El propietario, por release | La de la fase 1 |
| **B** | Un clic, siempre (ADR-048 §2) | El propietario, por release, en el entorno `production` | La de la fase 1 |
| **C** | Fase 0: operador y `GO DESPLIEGUE CRM <SHA>` | El propietario, por mensaje en la sesión | Lunes a jueves, la acordada |

- **Elegible** = el rango entero `(REVISION en marcha, cabeza de main]` es A1 o A2, recalculado por el agente con 0 errores, y pasan todas las comprobaciones de §4 y §5. Un solo commit B, C o no clasificable en el rango hace que **nada** del rango sea automático (ADR-048 §5: nunca se despliega un commit intermedio). Ese rango sigue el camino del clic o de la fase 0.
- **Un release de código nunca autoriza, en ningún caso** (aunque el código llegue a producción):
  - conectar un número de WhatsApp, una página, una cuenta o un buzón, ni cambiar de modo de coexistencia;
  - activar un proveedor nuevo o enviar datos a un tercero nuevo (un host nuevo en la allowlist de `core/http.py` ya es B; una credencial nueva en `/etc/crm/*.env` ya es C);
  - encender la IA (`AI_ENABLED`, interruptores de ADR-034), automatizaciones comerciales (ADR-049, `AUTOMATIONS_ENABLED`), la prioridad comercial (ADR-050, `SALES_INTEL_ENABLED`) o cualquier interruptor de servidor u organización.

  Todo eso sigue siendo una operación del propietario fuera de cualquier despliegue, con su runbook y su autorización propia. Un release que cambie el **valor por omisión** de uno de esos interruptores es como mínimo B (§9).

### 3. Identidad y permisos

**3.1 Identidad propia del programa (requisito de la fase 1, ya en ADR-048 §4; aquí se concreta).**

- Los agentes del programa trabajan con una identidad propia y **nunca** con la cuenta, la sesión de `gh` ni un token del propietario. Opciones (decisión D-2A-02):
  - **GitHub App** del propietario instalada solo en este repositorio. Tokens de instalación de 1 h. Permisos: `Contents: write` (ramas y merge por PR), `Pull requests: write`, `Issues: write`, `Actions: write` solo si hace falta lanzar `release.yml` (`workflow_dispatch`), `Workflows: write` solo si el programa sigue cambiando archivos de `.github/workflows/`, y `Actions: read`, `Checks: read`, `Metadata: read`. **Sin** `Administration`, `Environments`, `Secrets`, `Variables`, `Deployments: write` ni acceso a otros repositorios.
  - **Cuenta de máquina** colaboradora con rol `Write` (nunca `Maintain` ni `Admin`), con 2FA propio. Antes de elegirla hay que comprobar qué tipo de token puede usar sobre un repositorio de otra cuenta personal (los tokens de grano fino tienen límites ahí); un token clásico con `repo` da más de lo necesario y no se usa.
- La identidad del programa **no es revisora** del entorno `production`, **no está** en `CD_APPROVERS`, no es administradora y no puede cambiar rulesets, entornos, variables ni secretos.
- La cuenta del propietario tiene 2FA activo. El suplente nominal, si existe, también, con su propia cuenta.
- Los merges a `main` los hace esa identidad. Con «Prevent self-review», el propietario no lanza `release.yml`: lo lanza la identidad del programa o el operador.
- Mientras el token del propietario siga en una sesión de agente, **no hay fase 1, ni 1a, ni 2a**: un clic o un comentario de esa cuenta no prueba que lo hizo el propietario.

**3.2 Token del servidor.** Además de lo que fija ADR-048 decisión 4 (lectura de `Actions`, `Contents`, `Deployments`, `Issues` y `Metadata`; 90 días):

- `Pull requests: read`, para comprobar que cada commit del rango entró por un PR mergeado a `main` (§4).
- `Deployments: write` pasa a ser **obligatorio en la fase 2a** (en la fase 1 sigue siendo opcional): es el registro público de lo que se despliega sin aprobación (§8). Con él, un token filtrado solo puede escribir estados falsos; el agente nunca acepta como autorización un registro que no creó `github-actions[bot]` desde `release.yml`, ni los suyos propios.
- Lo crea y lo rota el propietario. Nunca lo ve un agente del programa.

### 4. Evidencia exigida a un release automático (amplía ADR-048 §5 y §7)

El agente no tiene una tupla aprobada: toma la cabeza de `origin/main` y la recalcula entera. Despliega solo si **todo** esto se cumple, comprobado por él mismo con datos de GitHub y del servidor:

1. Todo lo que ya exige ADR-048 §7 (CI verde en el rango, procedencia, `main`, backup, disco, memoria, carga, la otra aplicación del servidor, producción sana, locks, incidente, ventana, clase).
2. **Clase:** el clasificador del checkout del SHA da A1 o A2 sobre `(REVISION, SHA]`, con 0 errores, y coincide con el `deploy class` de CI en el SHA.
3. **Sin atajos a `main`:** cada commit del rango está asociado a un PR mergeado a `main` (`GET /commits/{sha}/pulls`). Un push directo, aunque el ruleset lo impida hoy, bloquea.
4. **Imágenes:** exactamente un run de `images.yml` por `push` en `main` para el SHA, en `success`, con su artefacto `release-env` sin caducar, y atestaciones verificadas (`verify_attestations.py`).
5. **Compatibilidad:** el check de compatibilidad con la imagen anterior (F1-21c) en `success` en el SHA. En A1 y A2 el esquema no cambia; aun así el check tiene que existir y pasar: sin él, no hay despliegue automático.
6. **Estabilidad de la cabeza:** la cabeza de `main` no cambió en los últimos 15 min y no hay un run de `images.yml` en curso para un commit posterior. Si `main` avanza durante las comprobaciones, se empieza de nuevo en el ciclo siguiente.
7. **Sin reverts** del rango en `main` (también el formato de squash de GitHub, `Reverts owner/repo#N`).
8. **Ritmo** (§5) y la **marca de habilitación** del servidor (§7) válidos.

Si falta cualquier pieza, o una llamada a GitHub falla, **no despliega** (falla cerrado) y avisa una vez por SHA y motivo.

### 5. Ventana, calendario y ritmo (precisa ADR-048 §3.1 y §6)

- **Ventana de la fase 2:** de lunes a jueves, de 10:00 a 16:00 en `America/Lima` (UTC−5 fija). Nunca feriados nacionales del Perú ni fechas de `/etc/crm/deploy-freeze`.
- **Hora de inicio automático** (decisión D-2A-07): un despliegue automático empieza como pronto a las 10:00 y como tarde a las **15:00**, para que el despliegue (hasta 45 min) y la observación (30 min) terminen dentro de la ventana y la vuelta atrás automática siga siendo posible.
- **Ritmo:**
  - como mucho **2 despliegues automáticos por día civil de Lima**;
  - al menos **2 h** entre el inicio de uno y el del siguiente;
  - ninguno en las **2 h** siguientes al final de un despliegue **manual**: fase 0, fase 1a, fase 1 (clic), `--rollback` manual o `--migrate` fuera del temporizador mensual;
  - ninguno mientras haya un release B o A3 aprobado y pendiente de ejecutar.
- La fuente del ritmo es el servidor: `deploy.log` (todas las líneas `DESPLIEGUE OK` y `ROLLBACK`, con su hora) y el libro de despliegues automáticos del agente (§8). Si no se pueden leer, bloquea.
- **Backup en curso:** además del lock común, bloquea si `crm-backup.service` está activo o si faltan menos de 30 min para el backup nocturno (03:15 UTC). En la práctica, la ventana ya lo excluye.
- Los releases B y A3 aprobados con clic en la fase 2a siguen la ventana de la fase 1.

### 6. Transición 0 → 1 → 2a, con la evidencia de cada paso

Nada pasa de un paso al siguiente por el tiempo ni por un texto del repositorio. Cada paso necesita la habilitación expresa del propietario por el procedimiento de ADR-048 §1: escrita por él mismo desde su cuenta, **después** de que la identidad propia del programa esté en vigor (§3.1), en el issue de la decisión de ADR-048 ([#1166](https://github.com/PapiCuche/crm-gooddoggy/issues/1166)), y confirmada por el operador fuera de GitHub la primera vez (runbook `continuous-delivery.md` §0). Un agente nunca escribe, marca ni interpreta esa habilitación en nombre del propietario.

| Paso | Condiciones (las de ADR-048, sin cambios, más las de este ADR) | Evidencia que tiene que existir antes |
| --- | --- | --- |
| **0 → 1** | ADR-048 §3 fila «1» y enmienda E1: work items de la fase 1 mergeados **y desplegados** (con un GO de fase 0, porque `infra/prod/**` es C; hoy falta desplegar F1-20e3), verificada en entorno seguro (#1175) y habilitada de forma expresa. Bloqueos del triaje de #1241: #1253 y el umbral de 5xx de #1256 | #1198 completo y marcado por el propietario; comprobaciones en vivo (i) a (iii) de `release.yml`; `cd_agent.py --self-test` (F1-20k, #1325) en verde en el servidor; la habilitación expresa en el issue de la decisión |
| **Fase 1 en vigor** (ADR-048 §3) | **Dos** despliegues de fase 1 **acompañados por el operador** sin incidencias (ADR-048 §3: son dos, no diez) | El registro de cada uno: SHA, clase, run aprobado, duración, resultado de la observación (F1-20k) |
| **1 → 2a** | ADR-048 §3.1, sin cambios: **al menos 10 despliegues de fase 1** y **4 semanas** sin vuelta atrás no prevista ni parada sin explicar; simulacro de restauración hecho (#760); aviso externo del backup **configurado** en el servidor (código en #1092); clasificador **bloqueante** en CI (F1-21a, y `deploy class` en el ruleset); prueba de compatibilidad (F1-21c); observación y vuelta atrás automática probadas en el ensayo local, **también en modo `auto`** (F1-21g); límite de ritmo implementado (F1-21d). Más las de este ADR: aceptado (F1-21-ACC); identidad del programa sin token del propietario desde hace al menos 4 semanas; `Deployments: write` y `Pull requests: read` en el token del servidor; la otra aplicación del servidor usa el lock común (D-2A-05); versiones de Docker y Compose registradas tras el ensayo | Informe de criterios de §3.1 (F1-21h) con los 10 despliegues y las 4 semanas; registro del simulacro de #760; prueba del aviso externo (un `backup.missing` simulado que llega al propietario); evidencia del ensayo de la fase 2a (F1-21g); el checklist del propietario de la fase 2a (F1-21i, #1336) marcado por él; la habilitación expresa de la fase 2a en el issue de la decisión |
| **2a en vigor** | El operador, por orden del propietario, pone `MODE=auto` en `/etc/crm/cd.conf` y escribe la marca de habilitación `/etc/crm/cd-auto` (§7) | La línea de `deploy.log` del cambio de modo y la marca con la referencia al comentario de habilitación |
| **2a → 2b** | Fuera de este ADR: decisión expresa del propietario tras 4 semanas de 2a sin vuelta atrás no prevista (ADR-048 §3) y #1207 cerrado | Otra enmienda o una decisión registrada |

### 7. Suspensión, revocación y recuperación (amplía ADR-048 §1 y §9)

**Marca de habilitación del servidor.** `/etc/crm/cd-auto`, de `root`, `0644`, sin escritura de grupo ni otros. Una línea con la fecha UTC de la habilitación y el enlace al comentario del propietario. La escribe el operador por orden expresa del propietario. El agente solo despliega en automático si `MODE=auto` **y** la marca existe, es válida y es **posterior** a la última parada de la línea y al último `--resume` de `deploy.log`.

**Suspensión inmediata** (cualquiera de estas, sin esperar a nadie más):

- Una parada de la línea (ADR-048 §9) por cualquier causa. **Devuelve el sistema a la fase 1** (ADR-048 §3.1): como la marca de habilitación queda anterior a la parada, el modo automático no vuelve aunque se quite `cd-halted`.
- Un issue abierto con la etiqueta `stop-the-line` o `incident`. Lo puede abrir el propietario desde el móvil, el operador o el propio programa: parar es siempre seguro. **Cerrarlo o quitarle la etiqueta solo lo decide el propietario.**
- `MODE=approve` u `off` en `/etc/crm/cd.conf`, o `systemctl stop crm-cd-agent.timer`.
- Revocar el token del servidor en GitHub: el agente deja de sondear y no despliega nada.
- Un aviso del vigilante, de la observación o de `backup.missing`.

**Revocación de la preautorización.** El propietario la revoca con solo indicarlo, por cualquier canal (ADR-048 §1). Desde ese momento:

1. El operador pone `MODE=approve` (o `off`) y borra `/etc/crm/cd-auto`, y lo anota en `deploy.log` (`--resume` no se usa para esto).
2. Se registra en el issue de la decisión. Volver a la fase 2a exige una habilitación expresa nueva (§6).
3. Un release automático que ya empezó termina su despliegue y su observación (ADR-048 §6); no empieza ninguno más.

**Recuperación tras una parada.** Nunca automática:

1. El agente deja la marca `cd-halted` con el motivo y avisa con prioridad alta (ADR-048 §10).
2. El propietario lee el motivo; el operador investiga con el runbook. Si la vuelta atrás automática no era segura (enmienda E2), producción sigue con el release nuevo y el operador decide con el propietario.
3. Solo el propietario, o el operador por orden expresa suya, quita la marca con `deploy.sh --resume "<motivo>"`.
4. El siguiente despliegue es de **fase 1, acompañado por el operador** (ADR-048 §9).
5. Para volver a la fase 2a: causa explicada por escrito en el issue de la decisión, ese despliegue de fase 1 sin incidencias, y una habilitación expresa nueva del propietario con una marca `/etc/crm/cd-auto` nueva.

**Vuelta atrás automática en la fase 2a.** La misma regla de ADR-048 §9 y enmienda E2: solo clases A, solo dentro de la observación de 30 min, solo a `release.env.previous` igual a la base, solo dentro de la ventana de la fase 2 y nunca restaurando un volcado. Si no se cumple, para la línea sin volver atrás.

### 8. Auditoría (amplía ADR-048 §10 y §11)

- **Libro de despliegues automáticos** del agente: `/var/lib/crm-cd/auto-ledger`, de `root`, solo se añade. Una línea por intento: hora, SHA, base, clase, huella, run de imágenes, resultado de cada comprobación, unidad de systemd y resultado. Sin secretos, entornos ni datos de clientes.
- **Registro público en GitHub:** por cada despliegue automático, el agente crea un registro de despliegue con `task: crm-auto` y le pone sus estados (`in_progress`, `success`, `failure`, `inactive` tras una vuelta atrás). El agente nunca acepta un `crm-auto` como autorización.
- **Resumen semanal** obligatorio en la fase 2a (desplegados, bloqueados por condición, vueltas atrás, paradas), por el canal de avisos (#1256).
- **Informe de criterios** (F1-21h): calcula desde el registro de GitHub y `deploy.log` lo que exige ADR-048 §3.1 y §3 (fila 2b), para que el propietario decida con datos.
- El programa deja en el PR del merge, como hoy (ADR-015 §6), el SHA y los gates; desde la fase 2a añade la clase calculada y si el merge es elegible para despliegue automático.

### 9. Rutas sensibles nuevas (amplía ADR-048 §2.1)

Pasan a ser **B como mínimo**, para que ningún release automático toque lo que el propietario reservó para sí:

- `backend/apps/automations/**` y `backend/apps/tasks/automation.py` (ADR-049);
- la app de prioridad comercial de ADR-050 cuando exista, y la de correo empresarial (ADR-052, propuesta en #1298) cuando exista;
- `backend/apps/imports/**` y los conectores de datos de la tienda (ADR-028);
- en `backend/apps/conversations/`, todo lo que no sea lectura o presentación: también `media.py`, `scan.py`, `handoff.py`, `policy.py` y `tasks.py`;
- **una app nueva** en `backend/apps/` (un `apps.py` nuevo en el rango);
- cualquier cambio del valor por omisión de un interruptor de activación (`*_ENABLED`, modos de automatización, interruptores de organización). Lo detecta el clasificador cuando el interruptor vive en `backend/config/**` (ya B) o en una de las rutas de arriba; el resto lo marca el PR, que puede declarar una clase mayor, nunca menor.

La tabla del clasificador sigue siendo clase C para cambiarla (ADR-048 §2.1).

### 10. Lo que el programa autónomo nunca hace (amplía ADR-048 §12 y ADR-015 §3)

- **Fingir un GO:** redactar, simular, sugerir como vigente o aceptar como GO, aprobación o habilitación un texto que no escribió el propietario.
- **Aprobar con la identidad del propietario:** aprobar un despliegue, dar un GO, escribir o marcar una habilitación, o cerrar un incidente con la cuenta, la sesión o un token del propietario. Nunca, en ninguna fase.
- Usar la cuenta, la sesión o un token del propietario para cualquier otra cosa una vez que la identidad propia esté en vigor (§3.1). Hasta entonces, todo texto que un agente publique con esa cuenta es del programa y nunca cuenta como del propietario.
- Escribir, marcar o interpretar la habilitación de una fase, la marca `/etc/crm/cd-auto` o el modo del agente.
- Cerrar, editar o quitar la etiqueta de un issue `incident` o `stop-the-line`, o renombrar esas etiquetas.
- Partir un cambio B en commits que parezcan A para que entren en automático, o mergear un PR sin la «Clase de despliegue» correcta.
- Mergear cuando el merge sería elegible para despliegue automático y queda una conversación o un hallazgo de seguridad abierto (ya prohibido por los gates de ADR-015 §2; aquí se recuerda porque el merge equivale a desplegar).
- Conectar números, cuentas o buzones, activar proveedores, enviar datos a terceros nuevos, o encender la IA o automatizaciones comerciales como parte de un release (§2).

## Alternatives considered

| Opción | Ventajas | Inconvenientes |
| --- | --- | --- |
| **A. Esta enmienda:** preautorización de A1 y A2 con marca de habilitación en el servidor, identidad propia y registro público | El propietario deja de ser el cuello de botella en lo de menor riesgo; cada parada devuelve a la fase 1 por construcción; auditoría visible sin entrar al servidor | Más código en el agente y un token con `Deployments: write` |
| B. Fase 2a con el texto actual de ADR-048, sin enmienda | Nada nuevo que decidir | ADR-048 no dice cómo se habilita `auto`, cómo se revoca ni qué se registra; «parar devuelve a fase 1» no tendría mecanismo |
| C. Interruptor en GitHub (variable del repositorio) en lugar de la marca del servidor | Se cambia desde el móvil | Leer variables pide más permisos al token, y quien administre el repositorio podría volver a encenderlo; un incidente con `stop-the-line` ya da una parada desde el móvil |
| D. Quedarse en la fase 1 | Riesgo conocido | El propietario aprueba cada cambio de texto o de estilo |

## Consequences

- Cuando la fase 2a esté habilitada, el squash merge del programa de un cambio A1 o A2 puede llegar a producción en horas, sin aprobación por release.
- La revisión posterior del mantenedor (ADR-015, «Consequences») deja de ser previa al despliegue para A1 y A2: un revert por PR llega a producción como cualquier otro release.
- La «Clase de despliegue» del PR y el check `deploy class` pasan a ser obligatorios (F1-21a).
- Un solo cambio B o C en `main` detiene todos los despliegues automáticos hasta que ese rango se despliegue por su camino. Conviene mergear los B juntos y aprobarlos pronto.
- El primer despliegue tras cualquier parada vuelve a ser de fase 1 con operador.

## Security implications

- **ADR-033 §6.2 no cambia:** CI no tiene secretos de producción ni acceso al servidor. El agente sigue siendo un proceso del servidor que solo hace salidas HTTPS.
- **El riesgo nuevo es `main`:** quien pueda mergear un A1 o A2 en `main` puede desplegar. Lo acotan el ruleset (checks obligatorios, sin bypass), la identidad propia del programa sin permisos de administración, la revisión adversarial de ADR-015 §2, el clasificador que falla cerrado y la comprobación de PR por commit (§4).
- **La identidad del propietario deja de estar en las sesiones de agentes.** Hasta que eso pase no hay fase 1 ni 2a: es la condición de mayor peso de todo el plan.
- Un token del servidor filtrado (lectura, más `Deployments: write`) no despliega: el agente no se fía de registros que no creó `github-actions[bot]` desde `release.yml`, y en automático solo despliega lo que recalcula.
- En el servidor compartido nada cambia respecto de ADR-046: el agente no abre puertos, no entra en las redes de la otra aplicación del servidor y solo lee su salud.

## Operational implications

- `continuous-delivery.md` gana una parte de la fase 2a: habilitar, suspender, revocar, recuperar, leer el libro y el registro de GitHub (F1-21f).
- El propietario mantiene `/etc/crm/deploy-freeze` (campañas, días de venta fuerte, operaciones de la otra aplicación del servidor) y responde los avisos de alta prioridad.
- El operador comprueba cada año la lista de feriados de `cd-preflight.sh` y registra las versiones de Docker y Compose después de cada ensayo; un cambio de versión en el servidor bloquea el modo automático hasta repetir el ensayo (D-2A-09).

## Decisiones requeridas del propietario

Sin responder. Las responde el propietario en F1-21-ACC ([#1327](https://github.com/PapiCuche/crm-gooddoggy/issues/1327)); responderlas tampoco habilita ninguna fase (§6).

| # | Decisión | Opciones | Recomendación |
| --- | --- | --- | --- |
| D-2A-01 | Alcance de la preautorización | §2 (A1 y A2 automáticos; A3 con clic hasta 2b; B con clic; C en fase 0) / otro | §2, tal como lo pidió el 2026-12-05 |
| D-2A-02 | Identidad del programa | GitHub App solo en este repositorio / cuenta de máquina con rol `Write` / mover el repositorio a una organización | GitHub App: permisos por repositorio y tokens de 1 h. Si se elige cuenta de máquina, comprobar antes qué token puede usar |
| D-2A-03 | Permisos del token del servidor en la fase 2a | Añadir `Pull requests: read` y hacer obligatorio `Deployments: write` / no | Sí |
| D-2A-04 | Suspensión y revocación | §7 (marca `/etc/crm/cd-auto`, `stop-the-line` desde el móvil, `MODE`) / variable en GitHub | §7 |
| D-2A-05 | Lock común con la otra aplicación del servidor como requisito de la 2a | Requisito (más estricto que ADR-048 decisión 9) / no | Requisito: sin él, un despliegue automático puede coincidir con uno de la otra aplicación. Solo se le entrega el contrato de `infra/prod/README.md`; el cambio en su repositorio lo autoriza el propietario aparte |
| D-2A-06 | Rutas sensibles nuevas (§9) | Aceptar / cambiar la lista | Aceptar |
| D-2A-07 | Hora de inicio automático | 10:00–15:00 dentro de la ventana de 10:00–16:00 / 10:00–16:00 | 10:00–15:00 |
| D-2A-08 | Qué cuenta como «release manual» para el ritmo | §5 (fase 0, 1a, 1, `--rollback` y `--migrate` manuales) / solo fase 0 | §5 |
| D-2A-09 | Versiones de Docker y Compose fijadas | Bloquear si difieren de las ensayadas / solo avisar | Bloquear |
| D-2A-10 | Revisión de la política | A las 4 semanas de 2a y con la revisión de la tabla del clasificador (2027-02-26) / otra | Las dos |

## Anexo: plan de work items

Creados el 2026-12-05 con la etiqueta `phase:f1`. Tamaño estimado en líneas relevantes (tope 800, `.github/scripts/pr_governance.py`); se confirma en cada PR. Ningún work item instala, habilita ni cambia nada en el servidor, en el entorno `production`, en las variables ni en el ruleset: eso es del propietario.

| ID | Issue | Objetivo | Depende de | Tamaño |
| --- | --- | --- | --- | --- |
| F1-20k | [#1325](https://github.com/PapiCuche/crm-gooddoggy/issues/1325) | Habilitación de la fase 1: `cd_agent.py --self-test` y procedimiento con el registro de los dos despliegues acompañados | #1175 | ~450 |
| F1-21 | [#1326](https://github.com/PapiCuche/crm-gooddoggy/issues/1326) | Publicar este ADR como `Proposed` | — | Solo documentación |
| F1-21-ACC | [#1327](https://github.com/PapiCuche/crm-gooddoggy/issues/1327) | Decisión del propietario: aceptar este ADR (D-2A-01 a D-2A-10) | #1326 | Solo documentación |
| F1-21a | [#1328](https://github.com/PapiCuche/crm-gooddoggy/issues/1328) | `deploy class` bloqueante en CI y «Clase de despliegue» obligatoria en el PR | #1326 (lo autoriza la decisión del 2026-12-05; no habilita nada) | ~350 |
| F1-21b | [#1329](https://github.com/PapiCuche/crm-gooddoggy/issues/1329) | Rutas sensibles nuevas (§9) en la tabla del clasificador | #1327, #1207 | ~300 |
| F1-21c | [#1330](https://github.com/PapiCuche/crm-gooddoggy/issues/1330) | Prueba de compatibilidad con la imagen anterior en CI | #1326 | ~600 |
| F1-21d | [#1331](https://github.com/PapiCuche/crm-gooddoggy/issues/1331) | `cd-preflight.sh --phase 2`: ventana, hora de inicio, ritmo, backup en curso y versiones de Docker | #1326 | ~450 |
| F1-21e | [#1332](https://github.com/PapiCuche/crm-gooddoggy/issues/1332) | Agente, modo `auto`: elegir y verificar la cabeza de `main` (sin ejecutar) | #1327, #1330, #1331 | ~700 |
| F1-21f | [#1333](https://github.com/PapiCuche/crm-gooddoggy/issues/1333) | Agente, modo `auto`: ejecutar, marca de habilitación, vuelta a la fase 1 tras una parada, libro, registro en GitHub, avisos y runbook | #1332, #1256 | ~750 |
| F1-21g | [#1334](https://github.com/PapiCuche/crm-gooddoggy/issues/1334) | Ensayo de la fase 2a en un entorno seguro, con evidencia para el propietario | #1333, #1253 | ~600 |
| F1-21h | [#1335](https://github.com/PapiCuche/crm-gooddoggy/issues/1335) | Informe de los criterios de entrada de §3.1 | #1325, #1256 | ~350 |
| F1-21i | [#1336](https://github.com/PapiCuche/crm-gooddoggy/issues/1336) | Checklist del propietario de la fase 2a (no es un work item) | #1327, #1334, #1335, #760, #1198 | Checklist |

Camino crítico hacia la 2a: #1198 + #1253 + #1256 → GO de fase 0 de un SHA con todo el código de la fase 1 → habilitación de la fase 1 (F1-20k) → 10 despliegues y 4 semanas → (F1-21a, F1-21c, F1-21d → F1-21e → F1-21f → F1-21g) en paralelo → #760 y aviso externo → F1-21h → F1-21i → habilitación expresa de la 2a.
