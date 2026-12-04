# Automatizaciones internas de seguimiento: encender, simular, revisar, pausar y volver atrás

Cómo se ponen en marcha las dos reglas de seguimiento («Conversación sin responder» y «Cotización sin respuesta»), quién hace cada paso y qué hacer cuando algo falla. Work item [#1184](https://github.com/PapiCuche/crm-gooddoggy/issues/1184) (F11-08b). **Este documento no enciende nada.**

- **Diseño:** [ADR-049](../adr/ADR-049-internal-follow-up-automations.md) (reglas fijas, barrido de estado, solo efectos internos) con las decisiones D-F11-01 a D-F11-07 y las enmiendas E1 a E3. Detalle de cada pieza y de sus límites: [phase-11.md](../phases/phase-11.md).
- **Repositorio público.** Solo hay marcadores: `<SLUG>` (la organización), `<id>`, `<CRM_ENV_DIR>`. Ningún dominio, IP, clave, nombre ni dato de clientes se escribe en el repositorio, en un issue, en un PR ni en un chat.

## 0. Lo que no cambia

- **Nunca escriben al cliente.** Sus únicos efectos son crear y cancelar tareas internas en «Mis tareas» (`source = AUTOMATION`). No envían mensajes ni plantillas, no cambian consentimientos y no cambian el estado de conversaciones, cotizaciones ni oportunidades (ADR-049 §1). El contrato de import-linter impide importar los envíos, los comandos de conversaciones y cotizaciones, los consentimientos y el correo; no cubre `apps.deals`: que las oportunidades no cambian lo vigilan las pruebas con la huella `md5` de sus filas, como las de conversaciones, cotizaciones y mensajes.
- **Sin IA.** Ninguna regla llama a un modelo.
- **Apagadas por omisión.** `AUTOMATIONS_ENABLED=false` y cada regla en `OFF` (sin fila = `OFF`).
- **Encender es lento y apagar es rápido.** `OFF` → `SIMULATE` (al menos 7 días) → revisión del propietario → `ON`. Pausar lo puede hacer un Supervisor, al instante.
- **La regla nunca se apaga sola**, tampoco ante una tormenta (§8): lo decide una persona.

## 1. Quién hace qué

| Rol                                                            | Hace                                                                                                                     | Necesita                                      |
| -------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------- |
| **Propietario** (Owner del CRM)                                | Autoriza encender `AUTOMATIONS_ENABLED` (E3), revisa la semana de `SIMULATE` y autoriza `ON`                             | Owner de la organización                      |
| **Quien despliega**                                            | Pone `AUTOMATIONS_ENABLED` en el entorno del servidor y vuelve a desplegar, **solo con la autorización del propietario** | Acceso al servidor y a su almacén de secretos |
| **Owner o Administrador** (`automations.manage`)               | Cambia el modo y los parámetros, pausa y reanuda                                                                         | —                                             |
| **Supervisor** (`automations.view`, `automations.kill_switch`) | Lee las reglas y el historial y pausa                                                                                    | —                                             |
| **Programa autónomo / equipo técnico**                         | Cambios por PR. **Nunca** enciende `AUTOMATIONS_ENABLED`, pasa una regla a `ON` en producción ni da el GO                | —                                             |

En una organización creada antes de F11-02, los tres permisos solo los tiene el rol Owner (ADR-018 §3). El Owner los concede en `/o/<SLUG>/roles` si quiere que el Administrador o el Supervisor los tengan.

## 2. Los tres interruptores

| Interruptor                  | Dónde                                                     | Quién                                                                                    | Efecto                                                                                                                                         |
| ---------------------------- | --------------------------------------------------------- | ---------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| Global `AUTOMATIONS_ENABLED` | Entorno del servidor (`runtime.env`)                      | Quien despliega, con la autorización del propietario                                     | Apagado, el barrido no consulta la base ni encola nada y la purga del historial tampoco corre. La pantalla dice «Apagadas en todo el sistema». |
| Pausa de la organización     | `/o/<SLUG>/automatizaciones`, «Pausar todas» / «Reanudar» | Pausar: `automations.kill_switch` o `automations.manage`. Reanudar: `automations.manage` | Corta todas las reglas en el siguiente sujeto de la pasada. Auditoría `automation.paused` / `automation.resumed`.                              |
| Modo de la regla             | La misma pantalla, «Modo»                                 | `automations.manage`                                                                     | `OFF`, `SIMULATE` u `ON`. Auditoría `automation.rule.updated` con el antes y el después.                                                       |

Los tres se comprueban al empezar cada pasada y otra vez antes de cada sujeto. El barrido corre cada minuto (`automations.sweep`, beat de 60 s).

## 3. Encender `AUTOMATIONS_ENABLED` (operación del propietario)

Encenderlo en producción es una operación del propietario, no un simple cambio de variable (ADR-049 E3). Con todas las reglas en `OFF`, encenderlo no crea nada: solo deja que una regla en `SIMULATE` se ejecute.

1. **El propietario lo autoriza por escrito** (un comentario suyo en GitHub, sin datos del servidor).
2. **Quien despliega** pone `AUTOMATIONS_ENABLED=true` en `runtime.env`, el entorno de los procesos del runtime en `<CRM_ENV_DIR>` (plantilla: [.env.production.example](../../infra/prod/.env.production.example), donde está vacía), y vuelve a desplegar el release que ya está en marcha (`sudo infra/prod/deploy.sh <release.env>`; [infra/prod/README.md](../../infra/prod/README.md), «Desplegar»). Lo leen el worker, que hace el barrido (beat solo lo programa), y el backend, que lo muestra en la pantalla (`global_enabled`). Encienden `true`, `1`, `yes` u `on`, y apagan `false`, `0`, `no`, `off` o vacío, sin distinguir mayúsculas; cualquier otro valor impide arrancar (`ImproperlyConfigured`).
3. **Comprobar:** en `/o/<SLUG>/automatizaciones` ya no sale «Apagadas en todo el sistema», sino «Activas: las reglas en SIMULATE u ON se revisan cada minuto». En el registro del worker aparece cada minuto `automations.swept` por organización y regla, solo con códigos y conteos.

Apagarlo es lo mismo con `false`: es el respaldo, no el freno rápido (para eso, la pausa, §6).

## 4. De `OFF` a `SIMULATE`

1. En `/o/<SLUG>/automatizaciones`, elegir la regla, «Modo» → «SIMULATE: calcula sin crear tareas», revisar los parámetros y «Guardar cambios».
2. Los valores por omisión (D-F11-03): sin respuesta, aviso a los 15 min y escalado 45 min después; cotización, seguimiento a las 48 h y recordatorio 24 h antes de vencer; como mucho 3 personas por aviso y 20 tareas abiertas por persona; lunes a sábado de 09:00 a 19:00, en la zona horaria de la organización (`organizations.timezone`, `America/Lima` por omisión; F11-11).
3. Desde ese momento corre la cuenta de 7 días (`simulate_since`, con el reloj de la base). Salir de `SIMULATE` la reinicia.
4. En `SIMULATE` el barrido escribe cada ejecución en el historial con sus destinatarios y **no crea ninguna tarea**: lo garantiza el código del barrido, que solo las crea en `ON`; la base, además, rechaza guardar `task_ids` en una ejecución que no sea de `ON` (`automation_runs_simulated_ck`).

## 5. La semana de revisión con el propietario

Al menos 7 días seguidos en `SIMULATE` antes de `ON` (E2). Al final, el propietario revisa en la pantalla, para cada regla:

- [ ] **«Lo que habría hecho en SIMULATE»:** cuántas tareas habría creado y para quién. El texto dice «según las N ejecuciones cargadas desde <fecha>»; si dice «No es el total», pulsar «Cargar más» en el historial hasta que no quede nada o la fecha cubra la semana. Sin `users.view` se ven «Persona 1», «Persona 2».
- [ ] **El reparto por persona** es razonable: nadie recibiría decenas de tareas al día. Si alguien llega al tope, el historial muestra «Omitida · tope de tareas abiertas». En `SIMULATE` hay más de esas que en `ON`: la simulación cuenta las ejecuciones abiertas y `ON` las tareas abiertas, que se liberan al completarlas.
- [ ] **El historial:** «Omitida · sin destinatario» (nadie la puede recibir: en conversaciones, ni la persona asignada, ni un supervisor del equipo, ni quien tenga `conversations.assign` y la vea; en cotizaciones, ni quien tiene la oportunidad ni quien creó la cotización, siendo miembro activo y viéndola con su propio `quotes.view`), «Fallida» o «Descartada» (§8). Un sujeto «sin acceso» es uno que quien mira no puede ver con su alcance: no es un error.
- [ ] **El horario y los minutos** encajan con el equipo.
- [ ] **Las decisiones pendientes** (§11) están respondidas.

Si algo no encaja, cambiar los parámetros sigue en `SIMULATE` y no reinicia la cuenta; volver a `OFF` sí.

## 6. Pasar a `ON`

Requisitos: al menos 7 días seguidos en `SIMULATE` y la autorización del propietario tras la revisión (§5).

1. En la pantalla, la opción «ON: crea tareas» solo se puede elegir cuando ya pasó la fecha de «Podrá pasar a ON …». Hay que marcar «El propietario revisó la simulación y autoriza pasar a ON» (la marca es de la interfaz; la API no la recibe).
2. Si la API todavía no ve los 7 días, responde `SIMULATION_TOO_SHORT` y no cambia nada.
3. En la pasada siguiente, en horario, el barrido crea la tarea real de cada episodio abierto (el modo forma parte de la clave, así que pasar a `ON` crea la tarea una sola vez).
4. **Qué ve el equipo:** en «Mis tareas», la tarea con la marca **«Automática»** y el enlace «Abrir la conversación» o «Abrir la cotización». Quien no puede ver ese sujeto con su propio alcance ve la tarea sin enlace. Cuando la conversación se responde o la cotización deja de esperar, la pasada siguiente cierra la ejecución (`CLOSED` / `RESOLVED`) y cancela la tarea, si nadie la cambió; una tarea que una persona cambió o completó no se toca.

## 7. Pausar y apagado global: lo que hacen y lo que no

- **Pausar** (`/o/<SLUG>/automatizaciones`, «Pausar todas»): corta todas las reglas de la organización en el siguiente sujeto de la pasada. Sin segundo factor. Reanudar pide `automations.manage`.
- **Con la organización pausada o `AUTOMATIONS_ENABLED` apagado no se retira, cierra ni cancela nada** hasta reanudar o encender: las ejecuciones abiertas siguen abiertas y las tareas automáticas siguen en «Mis tareas», también las de conversaciones que ya se respondieron. Al reanudar, las pasadas las cierran y cancelan, como mucho 100 por pasada y regla: con más, hacen falta varias pasadas. Es la semántica de ADR-049 §7 («pausar corta todas las reglas»). **Decisión pendiente del propietario** (§11): confirmar que es lo que quiere antes de `ON`.
- **Regla en `OFF`** (interruptor global encendido y organización sin pausar): cada pasada cierra como `CLOSED` / `RULE_CHANGED` hasta 100 ejecuciones abiertas de la regla (de los dos modos y los dos pasos, también las «Descartada») y cancela sus tareas sin cambios. Con más de 100 hacen falta varias pasadas. **Decisión pendiente** (§11): confirmar que `OFF` cancela las tareas abiertas de `ON`.
- La pausa **no** detiene la purga del historial (§9); el apagado global, sí.

## 8. Cuando algo falla: `DEAD`, tormenta y otros avisos

Todos los logs llevan solo ids, códigos y conteos.

| Log (nivel)                                                                                                                                  | Qué significa                                                                                                                                                                                                        | Qué hacer                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `automations.swept` (INFO)                                                                                                                   | Una pasada por organización y regla, con conteos (`created`, `simulated`, `closed`, `capped`, `failed`, `dead`…; los del escalado, con prefijo `step2_`). Sale una por regla y pasada aunque no haya nada que hacer. | Nada.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `automations.run_dead` (ERROR)                                                                                                               | Una ejecución falló tres veces y queda «Descartada»: no se reintenta. El motivo es el del último fallo, entre otros `LOCK_TIMEOUT`, `DB_ERROR` o `MEMBER_INACTIVE` (un destinatario dejó de ser miembro activo).     | Mirar el motivo en el historial y el registro del worker en ese minuto (bloqueos, base caída). Una «Descartada» sigue bloqueando su sujeto: no vuelve a avisar de ese episodio. Se libera sola cuando el episodio termina: el barrido la cierra como las demás cuando la conversación se responde o la cotización deja de esperar, y la purga la borra a los 180 días; para volver a armar la regla antes, pasarla a `OFF` y esperar a que el historial no tenga abiertas. Desde `OFF` no se puede ir directo a `ON` (la API responde `SIMULATION_TOO_SHORT`): vuelve a `SIMULATE` y necesita otros 7 días antes de `ON` (§12, paso 4). |
| `automations.storm` (ERROR)                                                                                                                  | Una pasada llegó al tope de 100 y la regla escribió 300 ejecuciones o más en unos 170 s (unas tres pasadas).                                                                                                         | **Pausar** la organización y revisar el historial: ¿un parámetro demasiado bajo, un horario que acaba de abrir con mucho acumulado, un error? Ajustar los parámetros (se pueden cambiar sin cambiar el modo; bajar a `SIMULATE` obliga a otros 7 días antes de volver a `ON`) y reanudar. La regla no se apaga sola.                                                                                                                                                                                                                                                                                                                    |
| `automations.close_failed` (ERROR)                                                                                                           | Un cierre (respuesta o `OFF`) no se pudo escribir. No suma intentos; la ejecución pasa detrás de las demás.                                                                                                          | Si se repite con las mismas ejecuciones, revisar la base. Con 100 o más cierres fallando a la vez, ver «reintentos sin turno» (§10).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `automations.many_open_runs` (WARNING)                                                                                                       | La regla tiene más de 10 000 ejecuciones abiertas.                                                                                                                                                                   | Revisar si las conversaciones se están respondiendo; considerar pausar.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `automations.subject_failed` (WARNING); `automations.failure_not_recorded`, `automations.enqueue_failed`, `automations.bad_timezone` (ERROR) | Un fallo al procesar un sujeto (se anota como «Fallida» y se reintenta), al anotar ese fallo, al encolar una organización o una zona horaria de la organización que no se puede abrir (un `ERROR` por organización y pasada, sin el valor; esa organización no crea nada nuevo hasta corregirla, aunque sí cierra lo que terminó).                                                               | Revisar el registro del worker; el barrido siguiente vuelve a ver el mismo estado (se corrige solo). Una zona inválida no: el Owner la cambia con `PATCH /api/v1/o/<SLUG>/organization/` (`organization.manage`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `automations.purge_failed` (ERROR)                                                                                                           | La purga de una organización falló; las demás siguen.                                                                                                                                                                | La del día siguiente lo reintenta.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |

Una pasada que encuentra otra en marcha sale con `skipped_locked`: es normal con beats solapados.

## 9. Retención del historial (180 días)

- `automations.purge_runs`, a diario a las 04:57 UTC, borra las ejecuciones `CLOSED` o `DEAD` con sus tres fechas a más de 180 días, por tandas, y deja en la auditoría una fila `automation.runs_purged` por organización y tanda con los conteos: tandas de 500, como mucho 20 por organización y día (D-F11-07, F11-10).
- Una «Descartada» del episodio en curso no se purga. Las tareas enlazadas no se tocan.
- Con `AUTOMATIONS_ENABLED` apagado no se purga nada; al encenderlo se pone al día por tandas.
- Con una regla en `SIMULATE` más de 180 días, el resumen cuenta desde la ejecución más antigua cargada y dice que no es el total.

## 10. Límites conocidos (documentados, no errores)

- **El horario se mira una vez por pasada** (el reloj de la pasada): cada barrido de una organización lee la hora una vez y hace la pasada de conversaciones y luego la de cotizaciones, cada una de hasta 60 s, y cada sujeto puede esperar además hasta 5 s un bloqueo (`lock_timeout`). Un barrido que lee las 18:59:30 puede crear tareas hasta unos 2 minutos después del cierre del horario.
- **Reintentos sin turno:** cada pasada atiende primero los cierres. Si 100 o más cierres fallan de forma persistente, no queda sitio y los reintentos no corren. Necesita un fallo persistente de la base; se ve por `automations.close_failed` repetido. Mejora posible: un presupuesto propio para los reintentos.
- **Paso 2 viejo (escalado):** si un escalado queda abierto de un episodio anterior (su cierre falló, o la conversación volvió a esperar entre la selección y el cierre), el episodio nuevo no escala hasta que la conversación se responda o la regla pase por `OFF`. Si ese escalado viejo está omitido, sigue reintentándose con su episodio viejo.
- **Una espera que vuelve a empezar** mientras el aviso del episodio anterior sigue abierto no escala hasta la respuesta siguiente (la dirección segura).
- **Pérdida del recordatorio fuera de horario (cotizaciones):** si toda la ventana del recordatorio cae fuera de horario (con lunes a sábado de 09:00 a 19:00 y 24 h, las que vencen entre el domingo 19:00 y el lunes 09:00), no hay recordatorio. El propietario puede subir «Recordar antes de vencer».
- **Purga y episodio (conversaciones):** en un caso raro de reintento fallido de una respuesta, la hora de espera cambia dentro del mismo episodio; la purga puede borrar entonces una «Descartada» y el barrido vuelve a avisar una vez.
- **Tareas que una persona cambió** siguen abiertas tras el cierre y cuentan para el tope por persona hasta que alguien las complete o cancele.
- **Lo que pasa del tope de 100 por pasada** no escribe nada: la pasada siguiente lo vuelve a seleccionar.
- **Pruebas que faltan, con el código del lado seguro** (revisión de #1232): el filtro de cotizaciones del tope por persona en `ON` y la retención de una cotización enviada ya vencida no tienen prueba propia. Si fallaran, una regla avisaría de menos (tope compartido) o guardaría «Descartadas» de más, nunca al revés.

## 11. Decisiones pendientes del propietario (antes de `ON`)

1. Confirmar que pausar o apagar el interruptor global **no retira ni cancela** nada hasta reanudar (§7).
2. Confirmar que pasar una regla a `OFF` **cancela** sus tareas abiertas de `ON` (§7).
3. El texto de ADR-049 §6 sobre lo que pasa del tope de 100 por pasada: hoy no se escribe como «Omitida · tope» (phase-11, F11-05b); el ADR no se ha cambiado.
4. El título fijo de la tarea (plantilla de F11-03), p. ej. «Responder a la conversación CONV-000N», muestra el número de la conversación también a un responsable que no puede verla (p. ej., si alguien le reasigna la tarea): decidir si se acepta o se cambia la plantilla.

## 12. Volver a la imagen anterior (precondiciones)

`deploy.sh` migra mientras la imagen anterior sigue sirviendo, y volver atrás ejecuta la imagen anterior sobre el esquema nuevo (ADR-033 §7). Las imágenes anteriores de esta serie no saben cerrar todo lo que crea la nueva, así que **antes de volver atrás**:

1. **Pasar cada regla a `OFF` en la imagen nueva y esperar al menos una pasada** (un minuto; con más de 100 ejecuciones abiertas, varias), hasta que el historial no muestre ejecuciones abiertas (Hecha, Omitida, Fallida o Descartada sin cerrar). La pasada en `OFF` cierra las ejecuciones y cancela sus tareas.
   - Sin esto, una imagen sin el camino `ON` (anterior a F11-05b) cierra con la regla en `SIMULATE` las ejecuciones de `ON` **sin cancelar sus tareas**, que se quedan abiertas en «Mis tareas».
2. **La regla de cotizaciones, primero y obligatoriamente en la imagen nueva.** Cuando la imagen nueva guardó `max_open_per_user` en «Cotización sin respuesta», la imagen anterior a F11-09 responde 400 a cualquier `PATCH` de esa regla (su validador exige el conjunto exacto de claves): desde la imagen vieja ya no se puede pasar a `OFF`, solo pausar la organización. Además, esa imagen no barre cotizaciones: sus ejecuciones abiertas y sus tareas se quedan como estén.
3. Si ya se volvió atrás sin hacerlo: **pausar la organización** desde la imagen vieja y, al volver a la nueva, pasar las reglas a `OFF` y esperar a que el historial no tenga abiertas; las tareas que hayan quedado abiertas se cancelan a mano en «Mis tareas».
4. Después de volver a la imagen nueva, las reglas siguen en `OFF`: retomar desde §4 (la cuenta de 7 días empieza de nuevo).

## 13. Probarlo en el stack local

Solo con datos ficticios, en el [stack local](local-stack.md).

1. El compose local no pasa `AUTOMATIONS_ENABLED` al runtime (siguen apagadas). Para encenderlas solo en tu equipo, crea fuera del repositorio un archivo de Compose adicional, p. ej. `automations.local.yaml`:

   ```yaml
   services:
     backend: { environment: { AUTOMATIONS_ENABLED: "true" } }
     worker: { environment: { AUTOMATIONS_ENABLED: "true" } }
     beat: { environment: { AUTOMATIONS_ENABLED: "true" } }
   ```

   y arranca con él: `docker compose -f infra/docker/compose.yaml -f <ruta>/automations.local.yaml --env-file infra/env/.env up -d --build`. La pantalla deja de decir «Apagadas en todo el sistema».

2. Crea una organización de prueba con `bootstrap_organization` ([stack local](local-stack.md), §4) y un cliente, y simula que escribe con el `POST …/channels/sandbox/inbound/` ([stack local](local-stack.md), §6, paso 3): abre una conversación sin asignar en el canal de pruebas.
3. En `/o/<SLUG>/automatizaciones`, «Conversación sin responder» en `SIMULATE`, con «Avisar tras» en 1 minuto, todos los días y un horario que incluya la hora actual. En uno o dos minutos el historial muestra una ejecución «Hecha» en `SIMULATE` y «Mis tareas» sigue sin tareas.
4. `ON` pide 7 días en `SIMULATE`. Para probarlo en local, y **solo en una base local de prueba**, se puede adelantar el inicio de la simulación como superusuario de esa base: `UPDATE automation_rules SET simulate_since = now() - interval '8 days' WHERE key = 'conversation.unanswered';`. Nunca en producción.
5. Pasa la regla a `ON` (marca la revisión). En la pasada siguiente, «Mis tareas» muestra «Responder a la conversación <número>» con «Automática» y «Abrir la conversación».
6. Responde la conversación en el Inbox. En la pasada siguiente, el historial muestra la ejecución «ON · Cerrada · resuelta» y la tarea aparece «Cancelada», todavía con «Automática». Una tarea que alguien cambió antes (p. ej., reasignada) sigue abierta.
