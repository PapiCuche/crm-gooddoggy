# Fase 1 — Infraestructura base

- **Estado:** en curso
- **Issue maestro:** [#13](https://github.com/PapiCuche/crm-gooddoggy/issues/13)
- **Objetivo:** un esqueleto de backend y frontend ejecutable en local con Docker, cuyo kernel (`core`) garantice aislamiento de tenant (RLS incluido), identificadores, numeración, outbox, auditoría, almacenamiento de objetos y observabilidad, con CI completo. **Sin usuarios reales, RBAC ni dominio de negocio.**

## Work items

Cada work item es un issue con el alcance completo (Incluye / No incluye / criterios / validaciones). Este documento solo los ordena; **el issue es la fuente de verdad**.

| ID | Issue | Rama | Depende de | Estado inicial |
|---|---|---|---|---|
| F1-01 | PR #2 | `feature/f1-engineering-versions` | — | ✅ Mergeado (ADR-012) |
| F1-02 | [#4](https://github.com/PapiCuche/crm-gooddoggy/issues/4) Backend skeleton | `feature/f1-backend-skeleton` | F1-01, A-02 (#15) | `status:blocked` |
| F1-03 | [#5](https://github.com/PapiCuche/crm-gooddoggy/issues/5) DB roles + RLS core | `feature/f1-db-roles-rls-core` | #4, #18, #20 + gate `backend gate` | `status:blocked` |
| F1-04 | [#6](https://github.com/PapiCuche/crm-gooddoggy/issues/6) Tenancy entrypoints | `feature/f1-tenancy-entrypoints` | #5 | `status:blocked` |
| F1-05 | [#7](https://github.com/PapiCuche/crm-gooddoggy/issues/7) UUIDv7 + organization sequences | `feature/f1-ids-sequences` | #6 | `status:blocked` |
| F1-06 | [#8](https://github.com/PapiCuche/crm-gooddoggy/issues/8) Outbox + audit | `feature/f1-outbox-audit` | #7 | `status:blocked` |
| F1-07 | [#9](https://github.com/PapiCuche/crm-gooddoggy/issues/9) Observability | `feature/f1-observability` | #6 | `status:blocked` |
| F1-08 | [#10](https://github.com/PapiCuche/crm-gooddoggy/issues/10) Object storage + HTTP allowlist | `feature/f1-object-storage` | #7 | `status:blocked` |
| F1-09 | [#11](https://github.com/PapiCuche/crm-gooddoggy/issues/11) Frontend skeleton | `feature/f1-frontend-skeleton` | #4 | `status:blocked` |
| F1-10 | [#12](https://github.com/PapiCuche/crm-gooddoggy/issues/12) Local stack | `feature/f1-local-stack` | #4 … #11 | `status:blocked` |
| F1-11 | [#752](https://github.com/PapiCuche/crm-gooddoggy/issues/752) ADR-033 producción (Proposed) | `docs/f1-adr-033-production-hosting` | — | Hecho en F1-11 (#752) |
| F1-19 | [#792](https://github.com/PapiCuche/crm-gooddoggy/issues/792) ADR-036 gate remoto (Proposed) | `docs/f1-adr-remote-gates` | — | Hecho en F1-19 (#792) |

Previos transversales: [#3](https://github.com/PapiCuche/crm-gooddoggy/issues/3) A-01 Project delivery automation → [#15](https://github.com/PapiCuche/crm-gooddoggy/issues/15) A-02 Harden trusted PR governance. **F1-02 no empieza hasta que A-02 esté mergeado.**

**Automatización (A-04, #20):** las dependencias de #5–#12 están normalizadas a `- #N`, y #5 tiene además el gate `required-check:backend gate`. El orquestador `work-item-dependencies` pasa a `status:ready` cada issue cuando se cumplen sus dependencias y gates. El Builder arranca con `continuar`.

**Velocidad del programa (ADR-015).** Hecho en F1-19 (#792): [ADR-036](../adr/ADR-036-remote-full-gate.md) (`Proposed`) propone ejecutar el gate 5 de ADR-015 (`make check`) en un job remoto efímero `full gate` sobre el SHA exacto del PR, con la evidencia en ese check run, en lugar del Mac del mantenedor. No cambia workflows, rulesets ni ADR-015: lo acepta o lo rechaza el propietario, y la implementación es un work item aparte.

## Serie R0 — producción

- **Hecho en F1-11 (#752):** [ADR-033](../adr/ADR-033-production-hosting.md) (`Proposed`) propone un servidor Linux con Docker Compose, neutral de proveedor, con los requisitos del servidor, la topología, los secretos, el despliegue por digest, los backups (RPO 24 h, RTO 4 h) y las decisiones del propietario. Lo acepta o lo cambia el propietario en F1-12 (#753); después siguen F1-13 a F1-18 (#754–#758, #760), con F2-127 (#759) en la misma serie. Al aceptarse responde D10-H y D-F7-03.
- **Hecho en F1-14 (#755):** `/health/ready` comprueba la base (`SELECT 1`), Redis (`PING` al broker y a la capa de canales; sin URL, `fail`) y el almacenamiento (`HEAD` del bucket, sin escribir), Redis y almacenamiento con 1 s y sin reintentos, y PostgreSQL con 3 s para conectar (`connect_timeout` de todo el proceso: un host que no contesta ya no cuelga a nadie); la resolución DNS no queda acotada y el `HEAD` exige `s3:ListBucket`; responde `checks.database`, `checks.redis` y `checks.storage` sin hosts ni errores (el tipo de la excepción solo va al log) y guarda el resultado 5 s por proceso (desde que termina, con un cerrojo), así que una ráfaga de sondas cuesta una comprobación por proceso y ventana. Apagada la entrada Sandbox, `/api/schema/` tampoco la anuncia. `/health/live` sigue sin dependencias y es el `HEALTHCHECK` de las imágenes. **Requisito de despliegue:** el proxy de producción no publica `/health/*` (como `infra/docker/proxy/Caddyfile`; anotado en #754). `SANDBOX_INBOUND_ENABLED` (apagado por omisión, encendido en `local` y `test`; `production` no arranca con él): apagado, `POST …/channels/sandbox/inbound/` no resuelve (la misma respuesta que una ruta desconocida, sin vista, sesión ni cuerpo) y `ensure_sandbox_account` no crea la cuenta. La imagen del frontend se construye por omisión con `CRM_BUILD_PROFILE=production` (solo `production` o `development`; otro valor no construye, y CI lo comprueba): quita `src/app/demo` de la copia del build y `scripts/check-no-demo.mjs` hace fallar el build si la salida de `next build` tiene una ruta `/demo`; la prueba de humo exige 404 en `/demo`. El stack local (`compose`, perfil `development`) y `pnpm dev` conservan `/demo`. Las cuentas Sandbox que ya existan no se tocan.
- **Hecho en F1-15b (#856):** endurecer el despliegue. Cada PR que toca una imagen la construye y la prueba como `images.yml` (`images-pr.yml`, sin credenciales ni publicar; no es requerido), y `images.yml` solo da `release.env` si la configuración subida es la de la imagen probada. Las bases y el `# syntax=` de los Dockerfile van por digest, y `validate.sh` rechaza un `FROM` sin él. `release.env` lleva `REVISION`, y `deploy.sh` exige el checkout de `infra/prod` en ese commit (o `--allow-revision-mismatch`). El volcado previo arranca antes `postgres` y `redis` de la versión en marcha: nunca se migra sin volcado. El backup nocturno comparte el lock de `deploy.sh`. `crm-migrate.timer` (`deploy.sh --migrate`) mantiene las particiones de auditoría cada mes. `smoke.sh` y la puerta llevan plazos en cada llamada y dicen por qué fallan.
- **Hecho en F1-16 (#757):** backups de producción en `infra/prod/backup/` ([runbook](../runbooks/backup-restore.md)). Cada noche, un temporizador de root vuelca la base con `pg_dump -Fc` como el superusuario por el socket local, la cifra al vuelo con age para las claves públicas del propietario y su suplente y la sube a `db/daily/` (y a `weekly/` o `monthly/` según el día) con una credencial que solo escribe; también copia cifrados los objetos nuevos del bucket. La retención 7/4/6 la aplican las reglas de `lifecycle.json` en el destino, con una prueba que simula dos años. `restore.sh` no pisa una base con datos sin `--replace-existing-data`, recrea los roles, restaura en una transacción, compara las filas por tabla y exige `/health/ready`. `check.sh` avisa (`backup.missing`) a las 26 h sin backup, y `backup.failed` va al journal y a Sentry. El simulacro de CI (`drill.sh`, Garage local) restaura una base y archivos idénticos. Pendiente: el simulacro en el servidor real (F1-18) y elegir el destino (propietario).
- **Hecho en F1-16b (#857):** endurecer los backups. El semanal y el mensual van por periodo (una noche fallida se recupera en la siguiente buena). Las filas por tabla se cuentan en la instantánea del volcado y se suben cifradas a su lado. `--replace-existing-data` renombra la base anterior y solo la borra tras `restore.ok`. `restore.sh` crea la base si falta y los roles ya existen, sin contraseñas nuevas. La URL del ping va por stdin y los `.partial` no se copian. El simulacro corre también con las migraciones y fija sus imágenes por digest.
- **Hecho en F1-16c (#1092):** aviso externo del backup nocturno. Con `BACKUP_HEARTBEAT_FAIL_URL` (opcional, en `backup.env`), `backup.sh` envía una señal de fallo cuando falla una noche y `check.sh` cuando falta el backup, también con `config_permissions`; `BACKUP_HEARTBEAT_URL` sigue marcando el éxito. La señal es un `GET` sin datos, la URL va a `curl` por stdin y un fallo del aviso no cambia el backup. El simulacro usa un servicio de latidos simulado y comprueba una sola señal de fallo por etapa y ninguna de éxito. Pendiente: elegir y configurar el servicio real (propietario).
- **Hecho en F7b-TT-D3 ([#1278](https://github.com/PapiCuche/crm-gooddoggy/issues/1278)):** el antivirus en `infra/prod`, en los dos modos de servidor, con la topología del stack local (F7-15, F7-15c): `clamd` solo en `av` (interna, sin DNS de fuera ni puertos), con el volumen de firmas de solo lectura; `clamd-relay` como único puente hacia `backend` y `worker-media` (`av-client`, interna); `freshclam` con su propia salida (`av-egress`). Imágenes por digest, límites de memoria y CPU, healthchecks reales y `CLAMD_ADDRESS` fijada por `compose.yaml` (no va en `/etc/crm`). `deploy.sh` arranca el antivirus aparte y fuera del `--wait` de la puerta: un clamd lento o roto no vuelve atrás el CRM (los medios fallan cerrados) y queda como `AVISO` en `deploy.log`. `validate.sh` (con `av-check.py`) fija el aislamiento en los dos modos. Runbooks: [production-first-boot.md](../runbooks/production-first-boot.md) §8.1 (memoria, EICAR y aislamiento) y [production-shared-host.md](../runbooks/production-shared-host.md). **No desplegado:** clase C (ADR-048), con GO y la comprobación de memoria del propietario.
- **Hecho en F1-TEST-02 (#1150):** solo pruebas. La del texto con las tools reales y `test_every_result_carries_evidence_kept_on_the_server` comparaban la marca `as_of` (reloj de la base) con el de Python: ahora usan el reloj de la base, como el copiloto (`render` recibe `clock_timestamp()`, y `as_of` queda entre dos lecturas de ese reloj). Las dos que cuentan los candados consultivos tras cerrar una conexión (la transacción corta del candado de la llamada que falla y la sesión cerrada durante el apretón TLS) esperan a que salga el proceso de la base de esa conexión, con un plazo, antes de contar: cerrar solo cierra el socket, y la base suelta el candado de sesión cuando el proceso sale, un poco después. Mientras tanto, para la base la llamada sigue en curso: una exclusión espera el candado y, si no llega, responde 409 sin cambiar nada (comprobado con una prueba local que detiene ese proceso, no fijado en la suite; el caso de una llamada en curso lo fija `test_an_exclusion_that_cannot_wait_long_enough_changes_nothing`). Del revisor de #1146: `kill()` mira `pg_stat_activity` en autocommit, y la prueba de la fila de la exclusión comprueba el `lock_timeout` vigente al pedir la fila (leído en esa conexión) en vez de un reloj de pared ajustado; la espera del proceso cerrado compara pid y `backend_start` (un pid se reutiliza). Ni el código de producción ni las reglas cambian.
- **Hecho en F1-TEST-01 (#1141):** pruebas que comparaban el reloj de Python con el de PostgreSQL y fallaban con la máquina cargada o tras suspenderse (el reloj del contenedor de la base puede ir por detrás del de Python). «Justo en el pasado» de los triggers [INM] de precios y costos y de `RetroactivePrice` se mide ahora con `now()` de la base; el reloj de etapa de las oportunidades se siembra con el de Python, el que mide `move`; la lectura final de la auditoría de costos verifica el segundo factor justo antes, y la espera de la exclusión de la IA se mide desde que la petición pide el candado de la llamada hasta que termina la espera de la fila, no en la petición entera. Ni los triggers ni las reglas cambian.
- **Hecho en F1-DB-01 (#1134):** el proceso ASGI (`backend` y `ws`) ya no conserva conexiones con PostgreSQL (`CONN_MAX_AGE` 0 solo en `config/asgi.py`; Celery y los comandos siguen con 60 s). Con conexiones persistentes, cada petición dejaba abierta la de su hilo: en local, 20 clientes en 10 rondas llevaban `crm_app` de 5 a 97 conexiones inactivas y 37 de 400 peticiones respondían 500. Ahora vuelve a 0 al terminar, sin cambio de latencia. Se descartó el pool de psycopg porque reutiliza la conexión entre peticiones y el candado de sesión del copiloto (`attention.ai_call`) cuenta con que cerrarla lo suelte. La comprobación de `pg_stat_activity` con sus umbrales está en [infra/prod/README.md](../../infra/prod/README.md), «Conexiones a PostgreSQL».
- **Hecho en SEC-NEXT-01 (#888):** Next.js 16.4.5 y `eslint-config-next` 16.4.5 por GHSA-mfr8-8qww-v76h y otros 6 avisos moderados. Desde el 2026-11-16, `next build` se detenía con `SecurityFatalError` en 16.4.1 ([ADR-012 §4.4](../adr/ADR-012-engineering-runtime-baseline.md)).
- **Hecho en SEC-DEV-01 (#890):** cerrar los avisos de `pnpm audit` en dependencias de desarrollo del frontend (de 30, 10 altos, a 1 moderado justificado): vite 8.3.3, vitest 4.1.12, eslint 10.15.0 y overrides de undici, zod y fast-uri ([ADR-012 §4.5](../adr/ADR-012-engineering-runtime-baseline.md)).
- **Hecho en SEC-DEV-02 (#894):** typescript-eslint y `@typescript-eslint/*` 8.71.0 → 8.73.0, solo en el lockfile (`eslint-config-next` 16.4.5 pide `^8.56.0`; publicadas el 2026-11-16 entre las 17:06 y las 17:08 UTC, cumplen `minimumReleaseAge` sin excepción). `@typescript-eslint/typescript-estree` 8.73.0 pide `minimatch ^11.0.1`: minimatch 10.2.6 sale del árbol y se cierra GHSA-g3hv-75wg-m249, el aviso que [ADR-012 §4.5](../adr/ADR-012-engineering-runtime-baseline.md) dejaba abierto. Las reglas de ESLint no cambian (`--print-config` igual salvo la versión del parser y del plugin). Los cuatro overrides de §4.5 se mantienen porque ningún padre pide aún la versión corregida (el motivo de cada uno está en `frontend/pnpm-workspace.yaml`); se aplican a todo el árbol, no solo a desarrollo.
- **Hecho en SEC-DEV-06 ([#1342](https://github.com/PapiCuche/crm-gooddoggy/issues/1342)):** filelock 4.2.4 → 4.3.0, solo en `backend/uv.lock` (`uv lock --upgrade-package filelock==4.3.0`). `pip-audit` listaba 30 avisos en 4.2.4, entre ellos CVE-2026-144352 y CVE-2026-144336; 4.3.0 (2026-11-22) es la primera versión que los corrige todos. Se elige el cambio mínimo y no 4.3.3, como en [ADR-012 §4.2](../adr/ADR-012-engineering-runtime-baseline.md). filelock es transitiva y solo de desarrollo (`pip-audit[filecache]` → `cachecontrol[filecache]`): no llega a la imagen de producción (`uv sync --no-dev`) y ningún módulo del backend la importa.
- **Hecho en SEC-DEV-07 ([#1412](https://github.com/PapiCuche/crm-gooddoggy/issues/1412)):** Django 5.2.17 → 5.2.20 en `backend/pyproject.toml` y `backend/uv.lock` (`uv lock --upgrade-package django`; ningún otro paquete cambia). `pip-audit` listaba nueve CVE en 5.2.17; 5.2.20 es la primera versión que los corrige todos. Django es dependencia de producción: el cambio llega a la imagen en el próximo release autorizado. Las notas de 5.2.18, 5.2.19 y 5.2.20 cambian `__range`, `cache_page`, `build_absolute_uri`, GeoDjango, formsets de modelo, el changelist del admin y `MultiPartParser`. El código del backend no usa los cinco primeros (`cache_page` solo aparece en pruebas) y `django.contrib.admin` no está instalado. `apps/conversations/api/media.py` usa `MultiPartParser` directamente: el arreglo de 5.2.19 (CVE-2026-108147, partes en base64 ya no se cargan enteras en memoria) refuerza su tope de subida.
- **Hecho en SEC-DEV-08 ([#1434](https://github.com/PapiCuche/crm-gooddoggy/issues/1434)):** pnpm 12.8.1 → 12.10.0 (`packageManager`, `packageManagerDependencies` del lockfile y `frontend/Dockerfile`) por GHSA-jg5c-8mvg-5wph (crítica, afecta a >=12.0.0 <12.10.0), y sqlparse 0.6.0 → 0.6.1 solo en `backend/uv.lock` por CVE-2026-112307. Las dos son las versiones corregidas más bajas; 12.10.1 no trae arreglos de seguridad ([ADR-012 §4.6](../adr/ADR-012-engineering-runtime-baseline.md)). Vuelven a pasar `pnpm audit --prod --audit-level=high` y `pip-audit`, que fallaban desde el 2026-12-24 en el CI de todos los PR. `auditConfig.ignoreGhsas` sigue teniendo efecto con 12.10.0. Llega a la imagen en el próximo release autorizado.
- **Hecho en SEC-DEV-09 ([#1437](https://github.com/PapiCuche/crm-gooddoggy/issues/1437)):** vuelve a pasar `pnpm audit --audit-level=high` sin `--prod`: vite 8.3.3 → 8.3.7 (GHSA-p4f5-76q4-ffq7, crítico) y overrides de cross-spawn 7.1.1 (GHSA-ghv9-86vm-4v8m, crítico, GHSA-m6qr-m48x-3xhh y GHSA-w3gc-668g-rf8f, altos) y parse5 8.1.1 (GHSA-wp8c-jm64-5g84, alto), las versiones corregidas más bajas sin subir de mayor. Sin excepciones de auditoría nuevas. Quedan un moderado (semver) y un bajo (minimatch) ([ADR-012 §4.7](../adr/ADR-012-engineering-runtime-baseline.md)).

## Entrega continua (ADR-048)

- **Hecho en ADR-ACC ([#1166](https://github.com/PapiCuche/crm-gooddoggy/issues/1166)):** [ADR-048](../adr/ADR-048-continuous-delivery-policy.md) aceptada el 2026-11-26 como entrega continua por fases. El propietario autoriza **solo** implementar y probar la fase 1 en entornos seguros: ningún despliegue automático a producción y sin fase 2. Hasta que la fase 1 esté implementada, verificada y habilitada de forma expresa, **rige el GO exacto por SHA**. Work items de la fase 1 (etiqueta `phase:f1`):

| ID | Issue | Rama | Depende de |
|---|---|---|---|
| F1-20a | [#1167](https://github.com/PapiCuche/crm-gooddoggy/issues/1167) Clasificador de la clase de despliegue (informativo) | `feature/f1-cd-deploy-class-classifier` | #1166 |
| F1-20b | [#1168](https://github.com/PapiCuche/crm-gooddoggy/issues/1168) Atestaciones de las imágenes y su verificación | `feature/f1-cd-image-attestations` | #1166 |
| F1-20d | [#1169](https://github.com/PapiCuche/crm-gooddoggy/issues/1169) `cd-preflight.sh`, condiciones que bloquean | `feature/f1-cd-preflight` | #1166 |
| F1-20f | [#1170](https://github.com/PapiCuche/crm-gooddoggy/issues/1170) Vigilante de la otra aplicación y lock común (lado del CRM) | `feature/f1-cd-neighbor-watch-lock` | #1166 |
| F1-20c | [#1171](https://github.com/PapiCuche/crm-gooddoggy/issues/1171) `release.yml`, inerte hasta habilitarlo | `feature/f1-cd-release-workflow` | #1167, #1168 |
| F1-20e1 | [#1172](https://github.com/PapiCuche/crm-gooddoggy/issues/1172) Agente del servidor: sondeo y verificación | `feature/f1-cd-server-agent` | #1171, #1169 |
| F1-20e2 | [#1173](https://github.com/PapiCuche/crm-gooddoggy/issues/1173) Ejecución, observación, avisos y runbook | `feature/f1-cd-agent-execution` | #1172, #1170 |
| F1-20h | [#1174](https://github.com/PapiCuche/crm-gooddoggy/issues/1174) Fase 1a: runbook del operador | `docs/cd-phase-1a-runbook` | #1171, #1169 |
| F1-20i | [#1175](https://github.com/PapiCuche/crm-gooddoggy/issues/1175) Verificación de punta a punta en entorno seguro | `chore/cd-phase-1-safe-rehearsal` | #1173, #1174 |

- **Hecho en F1-20d ([#1169](https://github.com/PapiCuche/crm-gooddoggy/issues/1169)):** `infra/prod/cd-preflight.sh`, de solo lectura y cerrado ante lo que no puede comprobar: backup, disco, memoria y swap, carga, producción sana, lock, marca de parada, incidente abierto (API pública de GitHub, sin credenciales), ventana de la fase 1 en hora de Lima, feriados del Perú y `/etc/crm/deploy-freeze`. Prueba con un servidor simulado (`test-cd-preflight.sh`, en `infra-prod.yml`). Solo se usará cuando el propietario habilite la fase 1; no se ha ejecutado en producción.
- **Hecho en F1-20d2 ([#1224](https://github.com/PapiCuche/crm-gooddoggy/issues/1224)):** `cd-preflight.sh` bloquea si una de las etiquetas de incidente (`incident`, `stop-the-line`) no existe o se ha renombrado. Antes de consultar issues pide `GET /repos/<repo>/labels/<etiqueta>` sin credenciales y exige 200 con ese nombre exacto; un 404, otro nombre, otro código HTTP, una respuesta inesperada o la red caída bloquean. Antes, una etiqueta que faltaba daba `[]` y la condición pasaba sin comprobar nada. Pruebas con el servidor falso en `test-cd-preflight.sh`.
- **Hecho en F1-20f ([#1170](https://github.com/PapiCuche/crm-gooddoggy/issues/1170)), solo el lado del CRM:**
  - Lock común del servidor: `infra/prod/host-lock.sh`, un `flock` sobre `/var/lib/host-deploy/lock` que nadie borra. Lo toman `deploy.sh` (sin esperar) y el backup nocturno (en la misma espera que el lock del CRM).
  - Vigilante de la otra aplicación: `infra/prod/neighbor-watch.sh`, de solo lectura. Para con 3 fallos seguidos o con menos de 512 MiB en 3 muestras, poniendo la marca `cd-halted`.
  - `cd-preflight.sh` comprueba también el lock común, `flock` y la otra aplicación.
  - El contrato para la otra aplicación queda solo documentado (decisión 9).
  - Nada arranca el vigilante todavía (F1-20e). Se prueba con servidores simulados (`test-neighbor-watch.sh`, `test-deploy.sh`, `test-cd-preflight.sh`).
- **Hecho en F1-20c ([#1171](https://github.com/PapiCuche/crm-gooddoggy/issues/1171)):** `.github/workflows/release.yml`, a mano (`workflow_dispatch` con `sha` y `base`) e **inerte** hasta que el propietario ponga `CD_RELEASE_ENABLED=true`.
  - **prepare** (sin entorno ni secretos) comprueba lo siguiente con el código de `main` (`release_record.py`, el clasificador y el verificador de atestaciones):
    - el rango;
    - el `release.env` del único run de `images.yml` del SHA, bajado por su id (`images.yml` lo sube como artefacto `release-env`, 30 días);
    - la huella, la clase y las atestaciones.
    - Con clase C o `none` no pide aprobación.
  - **approve** (`environment: production`, `deployment: false`) vuelve a calcular la huella y la clase. Solo acepta la aprobación de un login de `CD_APPROVERS` que no lanzó el run, dentro de las 24 h. Entonces deja un registro de despliegue con la tupla de §5, que caduca a las 24 h.
  - **No despliega nada.** Permisos: solo `contents: read`, `actions: read` y `deployments: write`, fijados en `test_workflow_security.py`. `release_record.py` era clase B en la tabla del clasificador; desde F1-20e1 es C, como `deploy_class.py`, porque el agente del servidor verifica con ellos.
  - **Probado sin entorno real:** pruebas y ensayo local contra la historia, las atestaciones y la API reales (sin escribir nada). Las comprobaciones en vivo son pasos del propietario: #1198 y #1175.

- **Hecho en F1-20e1 ([#1172](https://github.com/PapiCuche/crm-gooddoggy/issues/1172)):** `infra/prod/cd_agent.py`, el agente del servidor (Python 3 del sistema, solo biblioteca estándar). Una pasada por ejecución; `--loop` repite cada 2 min. **Nunca despliega:** en modo `approve` solo escribe `/var/lib/crm-cd/deployable.json` y anota `DEPLOYABLE`; `deploy.sh` es F1-20e2 ([#1173](https://github.com/PapiCuche/crm-gooddoggy/issues/1173)).
  - **Modos** en `/etc/crm/cd.conf`: `off` por omisión; cualquier otro valor que no sea `approve`, incluido `auto`, es `off` y no toca la red. `CD_APPROVERS` es la lista propia del servidor.
  - **Token** de lectura en el archivo que indica `TOKEN_FILE` (de root, `0600`, sin enlaces simbólicos). Solo va en una cabecera `Authorization` que no se reenvía en las redirecciones; nunca en argumentos, entorno, archivos ni registros. Sondea los registros `crm-release` con `ETag`; con un 304 vuelve a verificar el cuerpo guardado, porque la ventana de 24 h avanza.
  - **Un registro es dato, no autenticación.** Solo es desplegable si pasa todo:
    - lo creó `github-actions[bot]`;
    - el run es de `release.yml`, `workflow_dispatch`, `head_branch` `main` con `head_sha` antecesor de `main` (bajado por https y sin credenciales), del mismo repositorio, con `display_title` exacto y el mismo `run_attempt`;
    - hay exactamente un job por nombre;
    - la aprobación cuenta desde el `started_at` del job approve, no desde el payload, y vale 24 h;
    - aprobó una cuenta de `CD_APPROVERS` que no lanzó el run, sin rechazos;
    - la tupla de §5 se recalcula: la base es la `REVISION` en marcha, el run de images y su `release.env` (huella), la clase y que el SHA sea antecesor de `main`;
    - el artefacto `release-env` es de ese run y de ese SHA, y es del último intento: se creó después de que empezara ese intento y antes de que empezara el job prepare. El run de images no se relanzó después: si no, los digests no serían los aprobados;
    - `verify_attestations.py` y `cd-preflight.sh` en verde.
  - **Falla cerrado** ante red, 403/429, JSON, campos ausentes o cualquier error. Antes de cada pasada, y antes de leer `cd.conf`, borra `/var/lib/crm-cd/deployable.json`. Esa ruta es fija y no se configura.
  - **Clase C:** `cd_agent.py`, `verify_attestations.py`, `cd-preflight.sh`, `release_record.py`, `deploy_class.py` y su tabla son clase C. Así, un release B no puede cambiar el verificador.
  - **Probado solo con una API de GitHub simulada** (`test_cd_agent.py`, en `infra-prod.yml`). No se instala en producción ni se habilita: es decisión del propietario.
  - **Queda para F1-20e2:** las dos condiciones de §7 que no son locales: el CI en verde de cada workflow del rango y que ningún commit posterior de `main` revierta uno del rango.
- **Hecho en F1-20e2 ([#1173](https://github.com/PapiCuche/crm-gooddoggy/issues/1173)):** el agente ejecuta, una sola vez, el release que declara desplegable. Runbook: [continuous-delivery.md](../runbooks/continuous-delivery.md), §8 a §14.
  - **`deploy.sh` y la marca `cd-halted` (§8 y §9):**
    - con la marca no empieza un despliegue;
    - si aparece a mitad, para antes de `migrate` o antes de recrear el runtime, sin cambiar `release.env`;
    - después de recrear el runtime, vuelve atrás por el camino de la puerta de salud, para cualquier clase, como en la fase 0;
    - desde el `pull`, cada fallo, vuelta atrás o interrupción deja la marca sin sobrescribir la anterior;
    - `--rollback` y `--migrate` no la miran, y solo `--resume <motivo>` la quita, anotado en `deploy.log`.
  - **El agente:**
    - Lanza el vigilante y `deploy.sh` en unidades de systemd propias (`crm-cd-watch`, con tope de 3 h, y `crm-cd-deploy`). El vigilante arranca antes de que `deploy.sh` tome el lock común y no es hijo suyo, así que no puede heredarlo.
    - Antes de ejecutar comprueba la caducidad, la marca, el CI en verde de cada workflow en el rango, los reverts posteriores, el canal de avisos y que el checkout y `/var/lib/crm-cd` sean de `root`. Cada run aprobado se anota en `consumed` antes de lanzar nada, y gana la aprobación más reciente.
    - Observa 30 min con `cd-preflight.sh --observe`: reinicios, salud y la marca.
    - Vuelve atrás una sola vez, y solo con clase A o B, dentro de la ventana y con `release.env.previous` igual a la base. Si no, para la línea y avisa. Nunca restaura un volcado ni usa `--allow-revision-mismatch`.
  - **Protección ante cortes y solapes:** `crm-cd-agent.service` (oneshot) y `.timer` (2 min). Si el servicio se corta a mitad, su `ExecStopPost` deja la marca. Un `flock` impide dos ciclos a la vez.
  - **Avisos por un adaptador genérico:** las URL están en un archivo de `root` `0600` y llegan a `curl` por la entrada estándar. Los avisos llevan solo campos fijos, sin secretos.
  - **Probado solo con servidores y systemd simulados** (`test-deploy.sh`, `test-cd-preflight.sh`, `test_cd_agent.py`). No se instala ni se habilita en producción: es decisión del propietario (enmienda E1).
  - **Pendiente en [#1256](https://github.com/PapiCuche/crm-gooddoggy/issues/1256):** pruebas de ETag, los puntos menores de las revisiones de #1221 y #1227, la tasa de 5xx (necesita un umbral del propietario), el resumen semanal y el estado en GitHub.
  - **Hecho en F1-20e3 (#1241):** los bloqueos de la habilitación del triaje del 2026-12-04 (el resto pasa a F1-20e4, #1256). El tiempo de un ciclo cabe en las 3 h del agente con margen (topes de 45 min, `TimeoutStopSec` explícito, unidades paradas y comprobadas antes de avisar). La carrera de la primera creación del lock común. `docker inspect --type container` en el vigilante. La etiqueta de incidente leída con un parser JSON y sin archivar. Los registros de despliegue, por páginas hasta 24 h y con el payload acotado.
- **Hecho en F1-20h ([#1174](https://github.com/PapiCuche/crm-gooddoggy/issues/1174)):** runbook de la fase 1a, [continuous-delivery.md](../runbooks/continuous-delivery.md). Solo documentación. La aprobación en el entorno `production` sustituiría al mensaje de GO, y el operador seguiría ejecutando `deploy.sh` a mano. El runbook trae los requisitos previos (identidades separadas, el propietario como único revisor, «Prevent self-review», sin bypass de administradores, solo `main` y #1198), cuándo no ejecutar y las comprobaciones de solo lectura V1 a V13 con `gh api` y `git`: el run de `release.yml`, un job por nombre, la hora de aprobación tomada del `started_at` de `release approve`, los aprobadores (en `CD_APPROVERS` y revisores del entorno), la tupla leída del log del job approve y el registro como dato (exactamente uno por run), la base igual a la `REVISION` en marcha (otra vez justo antes de `deploy.sh`), el run de `images.yml` y su artefacto anteriores a la preparación, la huella, la clase, las atestaciones, `cd-preflight.sh`, CI verde en el rango y ningún incidente creado tras la aprobación. Incluye un ejemplo de rechazo por una tupla que no coincide. **No habilita nada:** la fase 1a en producción espera al comentario expreso del propietario en el issue de la decisión, #1166 (ADR-048 §1), que #1198 solo refleja, y hasta entonces rige el GO exacto por SHA.

- **Hecho en F1-20i ([#1175](https://github.com/PapiCuche/crm-gooddoggy/issues/1175)):** verificación de punta a punta de la fase 1 en un entorno seguro, con `infra/rehearsal/cd-phase-1/run.sh`: un contenedor local con systemd real (Ubuntu 24.04, systemd 255), el stack en modo compartido con imágenes reales de GHCR, un borde público y una «otra aplicación» falsos, y un doble local de la API de GitHub. Nada tocó un servidor, producción, GitHub ni la otra aplicación, y nada quedó instalado ni habilitado. Evidencia en el PR. Resultados:
  - **Camino feliz:** release preparado → aprobación → agente → `deploy.sh` en `crm-cd-deploy` → 30 min de observación sin superar el umbral; un run ya ejecutado se rechaza.
  - **Bloquean, cada uno por su propia condición y con su aviso:** aprobador fuera de `CD_APPROVERS`, autoaprobación, huella distinta, fuera de ventana, feriado, congelación, backup de 27 h, otra aplicación caída y marca de parada (también `deploy.sh` a mano).
  - **Vuelta atrás de clase A:** un contenedor que se reinicia durante la observación lleva a `deploy.sh --rollback` real, la marca y el aviso `vuelta-atras`. **Parada a mitad:** con la otra aplicación caída, el vigilante pone la marca y `deploy.sh` para tras `migrate`, sin recrear el runtime.
  - **Arreglos:** `systemd-run --wait` devuelve 0 si la unidad muere por `TERM` o `INT` (tipo `simple`): `crm-cd-deploy` y `crm-cd-rollback` son ahora `oneshot` con tope de 1 h (45 min desde F1-20e3), y una vuelta atrás que sale con 0 sin dejar la base cuenta como fallida. Con Docker 29, `cd-preflight.sh` bloqueaba siempre `produccion` (`{{.Id}}` → `{{.ID}}`). El agente escribe sin búfer (`python3 -u`), para que el journal vea cada línea al momento.
  - **Seguimiento:** con Engine 29 y Compose 2.40, `up --wait` falla en los servicios con `healthcheck: disable: true` ([#1253](https://github.com/PapiCuche/crm-gooddoggy/issues/1253)). Hoy no afecta a producción; antes de cualquier despliegue el operador comprueba `docker version` y `docker compose version`.
  - **Lo que el ensayo no verifica:** la procedencia (los SHA son commits del ensayo; la prueban F1-20b y F1-20c), el entorno `production`, el token y el canal reales de GitHub, el umbral de memoria (`/proc/meminfo` fijo) y la tasa de 5xx (#1256).
  - **Falta para habilitar la fase 1 (o la 1a):** el checklist F1-20g ([#1198](https://github.com/PapiCuche/crm-gooddoggy/issues/1198)): identidades separadas, entorno `production`, token, canal de avisos y calendario de congelación; #1253 o la comprobación de versiones; y la **decisión expresa del propietario** en #1166. Hasta entonces rige el GO exacto por SHA.

La parte del propietario (identidades, entorno `production`, token, avisos y la habilitación expresa) es el checklist F1-20g ([#1198](https://github.com/PapiCuche/crm-gooddoggy/issues/1198)).

- **Hecho en F1-20a ([#1167](https://github.com/PapiCuche/crm-gooddoggy/issues/1167)):** `.github/scripts/deploy_class.py` calcula la clase de despliegue (ADR-048 §2) de un rango `(base, SHA]` leyendo solo el repositorio: sin red, sin token y sin secretos. Clasifica cada commit con la tabla `deploy_class_rules.json` (§2 y §2.1; cambiarla es C; revisión prevista el 2027-02-26) y la clase del release es la mayor. Cada regla que coincide solo puede subir la clase. Las migraciones nuevas se analizan con `ast`, sin ejecutarlas, con las reglas de §2.2.
  - **Falla cerrado (C):** una ruta desconocida, un enlace simbólico, una migración que producción ya tiene y se edita o se borra, una migración no analizable, una operación desconocida o importada con otro nombre, un rango que no desciende de la base y cualquier error.
  - **`RunPython`, `RunSQL` y `SeparateDatabaseAndState` son C:** el clasificador no puede probar que sean compatibles con la imagen anterior. Por eso la mayoría de los releases del backend con migraciones saldrán C (GO exacto por SHA).
  - **Workflows:** los que construyen, publican o despliegan imágenes, o usan secretos o entornos, son B como mínimo.
  - **Clase declarada:** el PR la declara en «Clase de despliegue» de la plantilla; solo sube la clase, nunca la baja.
  - **Solo informativo en la fase 1:** el workflow `deploy-class.yml` (solo `contents: read`, no requerido) escribe la clase y sus motivos en el resumen del run.
- **Hecho en F1-20b ([#1168](https://github.com/PapiCuche/crm-gooddoggy/issues/1168)):** `images.yml` firma, en un job `attest` aparte, una atestación de procedencia (SLSA v1, Sigstore) por imagen propia en cada push a `main`. Ese job tiene solo `id-token: write` y `attestations: write`, sin checkout ni código del repositorio. `images-pr.yml` no atesta nada. `infra/prod/verify_attestations.py` verifica un `release.env` sin credenciales: la API de GitHub sin token, `gh attestation verify --bundle` fijado (2.103.3) y nunca autenticado, y GHCR anónimo.
  - **Falla cerrado:** otro workflow, rama, SHA, repositorio o digest, un runner propio, una atestación ausente, un error de red (también un 403 o 429), otra versión de `gh`, un hash del registro que no cuadra o la etiqueta `org.opencontainers.image.revision` distinta del SHA. Basta una atestación que cumpla todo, en cualquier orden.
  - **No se usa todavía en producción:** lo usará el agente (F1-20e1), una vez por release, cuando el propietario habilite la fase 1.

### Fase 2a (propuesta)

- **Hecho en F1-21 ([#1326](https://github.com/PapiCuche/crm-gooddoggy/issues/1326)):** publicada [ADR-053](../adr/ADR-053-continuous-delivery-phase-2a.md), la enmienda de ADR-048 para la fase 2a, en estado **`Proposed`**. Solo documentación. Parte de la decisión del propietario del 2026-12-05 ([#1166](https://github.com/PapiCuche/crm-gooddoggy/issues/1166)), citada literalmente: preautorización permanente de los releases A1 y A2 cuando la fase 2a esté habilitada; A3 en la fase 2b; B con clic; C en fase 0. Fija la identidad propia del programa (nunca la cuenta ni el token del propietario), la evidencia que el agente recalcula, la ventana y el ritmo, la marca de habilitación del servidor, la suspensión, la revocación y la vuelta a la fase 1 tras una parada, la auditoría y rutas sensibles nuevas. ADR-052 queda reservado para el correo (#1298), así que toma el 053.
  - **No habilita nada.** No relaja ninguna condición de entrada de ADR-048; nada entra en vigor hasta que la habilitación quede registrada por el procedimiento de ADR-048 §1. Un release de código nunca autoriza conectar números, proveedores nuevos, datos a terceros, la IA ni automatizaciones comerciales. Sigue rigiendo el GO exacto por SHA; producción está en `fa9175a7` (2026-12-05), sin F1-20e3.
  - **Decisiones abiertas:** D-2A-01 a D-2A-10, que el propietario responde en F1-21-ACC ([#1327](https://github.com/PapiCuche/crm-gooddoggy/issues/1327)).

| ID | Issue | Depende de |
|---|---|---|
| F1-20k | [#1325](https://github.com/PapiCuche/crm-gooddoggy/issues/1325) Habilitación de la fase 1, `cd_agent.py --self-test` y registro de los dos despliegues acompañados | #1175 |
| F1-21 | [#1326](https://github.com/PapiCuche/crm-gooddoggy/issues/1326) Publicar la enmienda (ADR-053, `Proposed`) | — |
| F1-21-ACC | [#1327](https://github.com/PapiCuche/crm-gooddoggy/issues/1327) Decisión del propietario sobre ADR-053 | #1326 |
| F1-21a | [#1328](https://github.com/PapiCuche/crm-gooddoggy/issues/1328) `deploy class` bloqueante y «Clase de despliegue» obligatoria | #1326 |
| F1-21b | [#1329](https://github.com/PapiCuche/crm-gooddoggy/issues/1329) Rutas sensibles nuevas como clase B | #1327, #1207 |
| F1-21c | [#1330](https://github.com/PapiCuche/crm-gooddoggy/issues/1330) Compatibilidad de la imagen anterior con el esquema nuevo, en CI | #1326 |
| F1-21d | [#1331](https://github.com/PapiCuche/crm-gooddoggy/issues/1331) `cd-preflight.sh --phase 2` | #1326 |
| F1-21e | [#1332](https://github.com/PapiCuche/crm-gooddoggy/issues/1332) Agente en modo `auto`: elegir y verificar la cabeza de `main` | #1327, #1330, #1331 |
| F1-21f | [#1333](https://github.com/PapiCuche/crm-gooddoggy/issues/1333) Agente en modo `auto`: ejecutar, parada, libro, registro, avisos y runbook | #1332, #1256 |
| F1-21g | [#1334](https://github.com/PapiCuche/crm-gooddoggy/issues/1334) Ensayo de la fase 2a en un entorno seguro | #1333, #1253 |
| F1-21h | [#1335](https://github.com/PapiCuche/crm-gooddoggy/issues/1335) Informe de los criterios de entrada (ADR-048 §3.1) | #1325, #1256 |
| F1-21i | [#1336](https://github.com/PapiCuche/crm-gooddoggy/issues/1336) Checklist del propietario para habilitar la fase 2a | #1327, #1334, #1335, #760, #1198 |

## Definition of Done de la fase

- ✅ `docker compose up` levanta todo en limpio siguiendo `docs/runbooks/local-stack.md` (F1-10).
- ✅ CI verde en backend, frontend, security y PR governance; import-linter activo con 5 contratos.
- ✅ Tests de aislamiento ejecutados con el rol `crm_app`; el pipeline falla si el rol de test es superusuario o tiene BYPASSRLS.
- ✅ Ninguna tabla de negocio: solo `organizations` (mínima), `org_sequences`, `outbox_events`, `audit_logs` y `files`.
- **Gate heredado de la Fase 0.5:** PostgreSQL y el script de roles/RLS ejecutados contra una instancia real (CI en F1-03, Docker local en F1-10). *F1-03: el job `backend tests` ejecuta `01-roles.sh` contra `postgres:18.6` y los tests corren como `crm_app`.* ✅ **Cerrado en F1-10:** `make check` ejecuta la suite completa, RLS incluido, contra el PostgreSQL 18.6 del compose local, con los roles de `01-roles.sh`.

## Observaciones vivas (de revisiones)

### OBS-A-01-1 — Trusted governance bootstrap — ✅ RESOLVED (2026-09-28)
**Resuelto:** el workflow trusted está en `main` (PR #16, squash `f33a6d1`) y `main-protection` exige `PR governance (trusted)` desde el 2026-09-28. El legacy `PR governance` es solo informativo (OBS-A-02-1). Registrado en F1-02 (#4).

Con el trigger `pull_request`, aunque el script de governance se tome de `base.sha`, la **definición del workflow** pertenece al ref del evento: un PR puede modificar el propio `pr-governance.yml`.
- No se cambia a `pull_request_target` dentro de A-01 porque el workflow trusted aún no existe en `main` (problema de arranque).
- Se resuelve en **A-02 (#15)**: governance y `work-item-state` con trigger trusted, sin checkout del head, sin ejecutar código del PR, con permisos mínimos y siempre desde código ya presente en `main`. **Estado:** implementado en el PR de A-02; queda efectivo cuando se mergee y el ruleset requiera `PR governance (trusted)`.
- Los workflows que ejecutan código (backend, frontend, tests) siguen con `pull_request`.

*Registrado en el issue #15; bloquea F1-02 (#4).*

### OBS-A-02-1 — Retirar el legacy `PR governance`
Tras A-02, el workflow legacy `pr-governance.yml` (con `pull_request`, modificable por el PR) queda **solo informativo**: el ruleset deja de requerirlo.
- Se recomienda retirarlo en un `chore` pequeño después de que `PR governance (trusted)` haya protegido al menos un ciclo completo (p. ej., el PR de F1-02).
- Su existencia no bloquea F1-02 una vez que el ruleset exija exclusivamente el trusted.

### OBS-A-02-2 — Revisión estática de workflows modificados por un PR
`test_workflow_security.py` verifica los workflows **de `main`** (los que se ejecutan). Un PR que añada un workflow `pull_request_target` inseguro no se ejecuta hasta el merge, pero solo lo detecta la revisión humana o del Reviewer.
- Mejora futura (opcional): que la governance trusted descargue por API, **como dato**, los `.github/workflows/*.yml` modificados por el PR y les aplique las mismas reglas estáticas.

### Resultado F1-02 — compatibilidad django-stubs (ADR-012 §2)
`django-stubs 5.2.9` + `django-stubs-ext 5.2.9` + `mypy 1.19.1` en modo `strict`, con el plugin de Django, funcionan sobre **Python 3.14.7** con Django 5.2.17: el análisis corre y detecta errores reales. **No hace falta el fallback a `django-stubs 6.0.x`.**

### OBS-F1-03-1 — Reversibilidad de `CompositeTenantFK`
`CompositeTenantFK` crea el `UNIQUE (organization_id, id)` de la tabla referenciada si falta, pero su backwards solo elimina la FK.
- Revisar el ownership y la reversión completa de ese constraint **antes del uso amplio** de la operación.
- No bloqueante. Abierta.

### OBS-F1-04-1 — FK de `organization_id` hacia `organizations`
`TenantModel.organization_id` sigue sin FK genérica: `organizations` existe desde F1-04, pero todavía no hay tablas de negocio.
- F1-05: `org_sequences` (kernel) ya tiene su FK `org_sequences_organization_fk`, definida en la migración (ADR-004 §2).
- Pendiente: la FK de las tablas de negocio (y su `CompositeTenantFK` si aplica), con la primera tabla tenant-owned de negocio.

### OBS-F1-05-1 — Prefijo de numeración por organización
ADR-004 §2 prevé un prefijo configurable **por organización**. `allocate(ctx, key, prefix=…)` ya acepta el prefijo, pero todavía no hay dónde guardarlo (ajustes de la organización).
- Se conecta cuando exista la configuración de la organización (Fase 2 o el módulo que numere primero). Cambiar el prefijo solo afecta a los números nuevos.

### OBS-F1-04-2 — Tareas por nombre (`send_task`)
`@tenant_task` valida `organization_id` en `apply_async`/`delay`. Si una tarea se envía por nombre (`send_task`), la validación ocurre en el worker: el cuerpo exige el kwarg y falla sin ejecutarse.
- Aceptado para el MVP; revisar si se introduce `send_task`.

### OBS-F1-05-2 — Alias de conexión en la asignación de secuencias
`allocate(ctx, key, using=...)` comprueba la transacción y el `TenantContext`, pero no que `using` sea el alias propietario del `tenant_scope` activo.
- No afecta al sistema actual: solo se usa `default`.
- Resolver antes de introducir varios aliases de runtime reales, o eliminar el parámetro `using` mientras no sea necesario.
- F1-06 evita el problema en las APIs nuevas: `emit` y `record` no reciben `using`, lo obtienen con `require_scope(ctx)`.
- No bloqueante. Abierta.

### OBS-F1-06-1 — Auditoría de plataforma
`audit_logs.organization_id` es NOT NULL (ADR-001 §2, T4), aunque docs/fase-0/04 §N.1 lo preveía nullable para eventos de plataforma.
- La auditoría de plataforma (impersonación, comandos de plataforma, `TenantCommand`/`PlatformCommand`) necesita su propio diseño: política o rol, y una inversión de dependencia, porque `core` no importa `apps.audit`.
- Los comandos siguen registrando el operador y el motivo en el log.
- Decisión (2026-10-02): [ADR-013](../adr/ADR-013-platform-audit.md) define un sumidero de auditoría de plataforma separado; lo implementa F2-10 (#56). La impersonación y la inversión de dependencia para `core` siguen pendientes.

### OBS-F1-06-2 — Horizonte de particiones de auditoría
Se crean el mes actual + 12, desde la migración y el `post_migrate` (el runtime no tiene DDL; se desvía del beat diario de 04 §O.2).
- No hay partición DEFAULT: fail-closed si nadie ejecuta el job de migraciones en 12 meses.
- Añadir una alerta o un runbook en F1-10 u operación.

### OBS-F1-06-3 — Outbox: reintentos, dead-letter y retención
El publisher guarda `attempts` y la clase del último error, pero no hay backoff, dead-letter ni purga de eventos publicados.
- Con el broker caído, cada tick sigue intentando todos los eventos del lote. Conviene cortar el tick ante `kombu.exceptions.OperationalError`.
- Un publisher sin el suscriptor registrado (despliegue escalonado) marca el evento como publicado.
- Se diseña con el primer consumidor real (automatizaciones o notificaciones).
- La retención y purga de la auditoría también quedan pendientes.

### OBS-F1-06-4 — Enmascarado de documentos de identidad
docs/fase-0/04 §N.1 pide enmascarar documentos de identidad (DNI/RUC/pasaporte) en la auditoría. No está en el "Incluye" de #8 y no se implementa.
- Añadirlo al redactor (`core.redaction`) cuando exista el primer módulo con datos de identidad (contactos, Fase 3).

### OBS-F1-07-1 — `X-Request-ID` de confianza tras el proxy
Fase 1 ignora `X-Request-ID`/`X-Correlation-ID` entrantes: aún no hay un proxy de confianza que distinga valores internos de valores de Internet. Cada petición recibe un UUIDv7 propio.
- Añadir una política de trusted proxy (aceptar el ID solo si lo fija el proxy) cuando exista el reverse proxy real (F1-10 / despliegue).

### OBS-F1-07-2 — Logs de uvicorn y del worker
El log de acceso de uvicorn no pasa por el redactor, porque incluye el query string. La imagen arranca con `--no-access-log`; el log de peticiones es `http.request.completed`.
- ✅ Corregido en F2-14 (#78): `LOGGING` propagaba `uvicorn.access` al handler JSON del logger `uvicorn`, y uvicorn volvía a emitir la línea de acceso pese a la opción. La línea pasaba por el redactor, que tapa los patrones de secreto (`token=…`) pero no la dirección del cliente ni el resto de la query string. Ahora ese logger no tiene handlers ni propaga, y un test lo fija.
- Queda abierto: el handshake de un WebSocket se registra en `uvicorn.error` (INFO) con la dirección del cliente, la ruta y la query string, también tras el redactor. Hoy no hay consumidores reales; el primero que exista debe quitar esa línea o subir el nivel de `uvicorn.error` en el servicio `ws`. Con `--log-level debug`, que la imagen no usa, uvicorn registra además las cabeceras de la petición WebSocket.
- Los demás loggers de uvicorn se reencaminan al handler JSON en LOGGING.
- Los mensajes que uvicorn emite **antes** de cargar Django (arranque) conservan su formato hasta que F1-10 defina el arranque (por ejemplo, `--log-config`).
- Celery no instala su propio logging (receptor de `setup_logging`).
- Pendiente: el patrón de reprs de dicts (`'password': '…'`) en `core.redaction` cubre claves de secretos, pero no el contenido de mensajes dentro de un texto libre.

### OBS-F1-08-2 — Cliente boto3 por llamada
`storage()` crea un cliente boto3 por llamada. Reutilizarlo cuando existan consumidores reales.
- Resuelto en F1-08: production exige `https` y sin credenciales en `STORAGE_ENDPOINT_URL`; el tamaño de las subidas firmadas va en la firma.

### OBS-F1-09-2 — Next.js: 2 fixes de seguridad pendientes upstream (1 Critical, 1 High) — CERRADA (2026-10-22)
Cerrada por F3-16 (#331): Next.js 16.4.1 (2026-10-14) incluye los dos fixes aplazados, según el post oficial «Next.js Security Update for Upstream Vulnerabilities». Llegó en la línea 16.4, no en 16.3.x. El SLA de 72 h contado desde el 2026-10-14 no se cumplió: la auditoría del gate lo detectó el 2026-10-22.

El post oficial de Next.js del 2026-09-30 indica que 2 de las 9 vulnerabilidades anunciadas quedan pendientes de coordinación upstream y llegarán en "una versión posterior", sin fecha. Ninguna versión estable las corrige: 16.3.8 es la más reciente.
- Riesgo residual **aceptado** por el reviewer/PM para el esqueleto de F1-09, que no está desplegado en producción (ADR-012 §4.1).
- No se declaran "no aplicables": sus detalles técnicos aún no son públicos.
- Acción: actualizar a la primera 16.3.x estable que las corrija. **SLA ≤ 72 h** desde su publicación, sujeto a CI y revisión.

### OBS-F1-09-1 — Frontend: CSP, cabeceras y origen del backend
- **CSP:** ✅ resuelta en F2-07 (#44): política estricta con un nonce por petición, emitida por Next (`frontend/src/proxy.ts`); Caddy no añade cabeceras. Detalle en [frontend/README.md](../../frontend/README.md).
- **Dependabot npm:** falta añadir el ecosistema npm sobre `frontend/` (junto con OBS-F1-02-1).
- **CI `frontend checks`:** usa filtro `paths`, así que no puede ser un check requerido sin el mismo gate estable que el backend.
- **`BACKEND_ORIGIN`:** se lee al hacer el `next build` (los rewrites quedan en el manifiesto). En producción el enrutado same-origin lo hace el proxy (Caddy, F1-10), no Next.
- **Salud del backend:** `/health/ready` se consulta desde el servidor de Next (sonda interna, fuera del contrato OpenAPI). Cuando la API exponga un estado público bajo `/api`, se consumirá con el cliente de orval.
- **ESLint 10 + `@eslint/compat`:** revisar cuando eslint-plugin-react soporte ESLint 10 y retirar la capa de compatibilidad.

### OBS-F1-02-1 — Dependabot para Python
`.github/dependabot.yml` todavía solo cubre `github-actions`. Hay que añadir el ecosistema de Python (uv/pip) sobre `backend/`, para recibir alertas y PRs de actualización de las dependencias fijadas en `uv.lock`.
- No bloqueante. Se hará en un `chore` pequeño y separado.

### OBS-F1-02-2 — Opciones de conexión en `DATABASE_URL`
`config.env.database()` ignora hoy los parámetros de query (p. ej., `?sslmode=require`), que se perderían **en silencio**.
- Antes de producción: soportar explícitamente las opciones necesarias (TLS/`sslmode`, `connect_timeout`…) o **rechazar** cualquier parámetro no soportado.
- Nunca ignorar en silencio una opción de seguridad.

### OBS-F1-02-3 — Gate estable para el CI del backend — ✅ RESOLVED (A-03, #18)
**Resuelto:** `backend.yml` corre en todos los PRs. El detector `backend changes` decide si hay cambios de backend, y el check estable **`backend gate`** pasa en no-op o solo si `backend checks`, `backend tests` y `backend docker build` terminan en `success`.
- Validado en el PR de A-03.
- Pendiente tras el merge: añadir `backend gate` al ruleset (ver `docs/architecture/ci-pipeline.md` §6).

Los checks `backend checks`, `backend tests` y `backend docker build` **no** se hacen requeridos todavía: `backend.yml` usa filtros `paths`, y un PR que solo toque documentación o frontend no los ejecutaría y quedaría bloqueado esperando un check que nunca llega.
- Solución futura (antes de hacerlos requeridos): un check con **nombre estable** presente en todos los PRs, que ejecute el CI del backend cuando haya cambios relevantes y haga un no-op exitoso cuando no.

### OBS-F1-01-1 — Revalidación conjunta de dependencias del frontend — revalidada en F1-09 (2026-09-30)
Combinación revalidada y fijada: Next.js 16.3.8, security release del mismo día (ADR-012 §4.1). Sigue **abierta** hasta que exista una versión estable que resuelva el riesgo pendiente (OBS-F1-09-2). No bloquea F1-09.

Antes de crear el frontend en **F1-09** hay que volver a verificar **juntos** Next.js, React, React DOM, @types/react, @types/react-dom y TypeScript. No basta con actualizar Next.js.
- La baseline de ADR-012 está validada para Next.js 16.3.6, y existe una security release 16.3.7 programada para el 30/09/2026.
- F1-09 usará la combinación estable, publicada y soportada en su fecha.
- No se inicia el frontend sobre una versión cuyo security patch ya se haya publicado o sea inminente.

*Registrado en el issue #11.*

### OBS-F1-01-2 — Licencia de Garage
Garage (AGPL-3.0) se usa **solo** como servicio de desarrollo local y CI, y no se incorpora al código propietario.
- Modificarlo, redistribuirlo, exponerlo como servicio a terceros o usarlo en producción requerirá una **revisión específica de licencia y compliance**.
- No cambia D-ENG-2 ni la elección de Garage v2.4.1.

*Registrado en el issue #10.*
