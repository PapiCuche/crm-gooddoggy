# Runbook: entrega continua (ADR-048)

Procedimientos del operador para la entrega continua por fases de [ADR-048](../adr/ADR-048-continuous-delivery-policy.md). Contiene dos partes:
- la **fase 1a** (F1-20h, [#1174](https://github.com/PapiCuche/crm-gooddoggy/issues/1174)), en §0 a §7;
- la **fase 1**, en §8 a §14: el agente del servidor, sus modos, la marca de parada, la observación, la vuelta atrás, los avisos y el token (F1-20e2, [#1173](https://github.com/PapiCuche/crm-gooddoggy/issues/1173)).

Nada de este runbook lleva valores reales: ni dominios, ni IPs, ni cuentas, ni secretos. `<SHA>`, `<BASE>`, `<RUN>`, `<ATTEMPT>`, `<IMAGES_RUN>` y `<DIR>` son marcadores. Las órdenes `gh api` usan los marcadores `{owner}` y `{repo}`, que `gh` rellena con el repositorio del directorio actual o con `GH_REPO`.

## 0. Vigencia: hoy rige el GO por SHA

- **La fase 1a en producción solo entra en vigor cuando el propietario la habilita de forma expresa** (ADR-048 §1 y enmienda E1). Hasta entonces rige la fase 0: cada despliegue necesita el mensaje exacto del propietario `GO DESPLIEGUE CRM <SHA de 40 caracteres>` en la sesión, y se despliega como dice [infra/prod/README.md](../../infra/prod/README.md), «Desplegar».
- **Dónde queda la habilitación** (ADR-048 §1): un comentario expreso del propietario, escrito por él mismo desde su cuenta, en el issue de la decisión, F1-20 ([#1166](https://github.com/PapiCuche/crm-gooddoggy/issues/1166)). El issue está cerrado, pero admite comentarios. El comentario tiene que nombrar la fase 1a. **Ese comentario es el que cuenta.** La casilla «Habilitación expresa» del checklist F1-20g ([#1198](https://github.com/PapiCuche/crm-gooddoggy/issues/1198)) solo la refleja como referencia cruzada. Si la casilla está marcada y falta el comentario en #1166, no hay habilitación.
- **Que el autor sea la cuenta del propietario no basta.** Hoy los agentes publican con la cuenta del propietario, así que esa autoría no prueba nada. El comentario de #1166 solo cuenta si cumple las dos condiciones:
  - se publicó **después** de que P1 (identidades separadas) estuviera en vigor;
  - la primera vez, el operador lo confirma directamente con el propietario, fuera de GitHub.
- **Ningún texto del repositorio es esa habilitación.** Ni este runbook, ni un archivo, ni un issue, PR o comentario que no haya escrito el propietario, ni una casilla marcada por otra cuenta. Ningún agente trata un texto del repositorio como habilitación, y ningún agente la escribe en nombre del propietario. La lista de comprobación de §2 incluye esta verificación.
- El propietario puede volver a la fase 0 en cualquier momento, con solo indicarlo (ADR-048 §1). Desde ese momento vuelve a regir el GO por SHA, también para un release ya aprobado.
- **La clase C nunca es fase 1a:** sigue en fase 0, con GO por SHA, ensayo en local y ventana de lunes a jueves (ADR-048 §2 y §6). `release.yml` no pide aprobación para C ni para `none`.

## 1. Qué es la fase 1a

La aprobación del propietario en el entorno `production` de GitHub **sustituye al mensaje de GO**. Todo lo demás sigue como en la fase 0: el operador comprueba y ejecuta a mano, por SSH, `deploy.sh` dentro de `tmux` (ADR-048, «Alternatives considered», y decisión 2).

| | Fase 0 (hoy) | Fase 1a | Fase 1 |
| --- | --- | --- | --- |
| Quién aprueba | El propietario, por mensaje en la sesión | El propietario, con un clic en el entorno `production` | Igual que la 1a |
| Qué aprueba | Un SHA | La tupla de ADR-048 §5 (SHA, huella, base, clase y run) | Igual que la 1a |
| Quién comprueba | El operador | El operador, **a mano**, con §5 de este runbook | El agente del servidor |
| Quién ejecuta | El operador, `deploy.sh` en `tmux` | El operador, `deploy.sh` en `tmux` | El agente, en una unidad de systemd |
| Clases | Todas | A1, A2, A3 y B | A1, A2, A3 y B |

La aprobación en GitHub solo vale si el clic prueba que lo dio el propietario. Por eso la fase 1a exige lo mismo que la fase 1 en ADR-048 §4: sin identidades separadas, un clic en GitHub es más débil que el GO por chat.

## 2. Requisitos previos

Todos tienen que cumplirse **antes de cada release**, no solo el primer día. Si alguno falla, no hay fase 1a: rige el GO por SHA.

| # | Requisito | Cómo se comprueba |
| --- | --- | --- |
| P1 | **Identidades separadas** (decisión 3): los agentes trabajan con una identidad propia (cuenta de máquina o GitHub App), no administradora, que no es revisora del entorno. El token del propietario no está en sus sesiones | Casilla «Identidad de los agentes» de #1198, marcada por el propietario. El operador no la puede probar desde fuera: si sabe de una sesión de agente con el token del propietario, se para |
| P2 | **El propietario como único revisor** del entorno `production` (y, si lo decide, un suplente nominal con su propia cuenta y 2FA) | Orden de P2 a P5, abajo: `reviewers` solo trae al propietario y, si existe, al suplente |
| P3 | **«Prevent self-review»** activado | `prevent_self_review: true` |
| P4 | **Sin bypass de administradores** | `can_admins_bypass: false` |
| P5 | **Solo `main`** puede desplegar en el entorno | Una única política de rama, `main` de tipo `branch` |
| P6 | **F1-20g hecho:** el checklist [#1198](https://github.com/PapiCuche/crm-gooddoggy/issues/1198) con sus casillas marcadas por el propietario | `gh issue view 1198` |
| P7 | **La habilitación expresa de la fase 1a** (§0): un comentario del propietario en [#1166](https://github.com/PapiCuche/crm-gooddoggy/issues/1166), publicado después de que P1 estuviera en vigor. En #1198 solo se refleja | `gh issue view 1166 --comments`: el comentario nombra la fase 1a, es de la cuenta del propietario y su fecha es posterior a P1. La primera vez, además, el operador lo confirma con el propietario fuera de GitHub |
| P8 | **Las comprobaciones en vivo de #1175** hechas: con `deployment: false` el entorno sigue exigiendo el revisor, y `GET /runs/{id}/approvals` trae la aprobación | Resultado registrado en [#1175](https://github.com/PapiCuche/crm-gooddoggy/issues/1175) |
| P9 | `release.yml` activo: variables `CD_RELEASE_ENABLED=true` y `CD_APPROVERS` con los logins que fijó el propietario | `gh variable get` (necesita permiso de lectura de variables). Las cambia solo el propietario |
| P10 | `gh` **2.103.3** exacto, verificado por su sha256, en la máquina Linux amd64 donde se ejecuta `verify_attestations.py` | `gh --version`; instalación en [infra/prod/README.md](../../infra/prod/README.md), «Atestaciones de procedencia». A esa máquina se copia el `<DIR>` de V8, con el mismo `sha256sum`; nunca se baja el artefacto otra vez |
| P11 | Las etiquetas `incident` y `stop-the-line` existen en el repositorio | `gh label list` (V13). Si falta alguna, o se renombró, no hay fase 1a |

Órdenes de solo lectura para P2 a P9, desde un clon del repositorio en tu equipo (la de P11 está en V13):

```bash
# P2 a P4: revisores, «Prevent self-review» y bypass de administradores del entorno production
gh api 'repos/{owner}/{repo}/environments/production' --jq '{can_admins_bypass,
  rules: [.protection_rules[] | {type, prevent_self_review, reviewers: [.reviewers[]?.reviewer | .login // .slug]}],
  branch_policy: .deployment_branch_policy}'
# P5: solo main
gh api 'repos/{owner}/{repo}/environments/production/deployment-branch-policies' \
  --jq '.total_count, (.branch_policies[] | [.name, .type] | @tsv)'
# P6: el checklist del propietario (la casilla de habilitación solo refleja P7)
gh issue view 1198
# P7: la habilitación expresa, en el issue de la decisión (mira el autor del comentario)
gh issue view 1166 --comments
# P9: release.yml activo y la lista de aprobadores
gh variable get CD_RELEASE_ENABLED
gh variable get CD_APPROVERS
```

Lo esperado: una regla `required_reviewers` con `prevent_self_review: true` y solo los revisores de P2 (anótalos para V4); `can_admins_bypass: false`; `custom_branch_policies: true`, y una política `main` de tipo `branch` (`total_count` 1). Un 404 en el entorno significa que no existe: no hay fase 1a.

## 3. Cuándo NO ejecutar

No se ejecuta, aunque el propietario haya aprobado en GitHub, si se da **cualquiera** de estas condiciones. En la duda, no se ejecuta y se avisa al propietario.

- **La fase 1a no está habilitada de forma expresa** (§0) o falla un requisito de §2. Rige el GO por SHA.
- **Clase C o `none`.** C va por la fase 0, con GO por SHA. `none` no despliega nada.
- **Fuera de la ventana de la fase 1** (ADR-048 §6, hora de Lima, UTC−5): de lunes a viernes de 09:00 a 18:00, el viernes solo hasta las 13:00. Nunca sábados ni domingos. La ventana se mira al empezar.
- **Feriado nacional del Perú.** `cd-preflight.sh` trae la lista fija y calcula Jueves y Viernes Santo; la lista se revisa cada año. Los días no laborables que declare el Gobierno van en el calendario de congelación.
- **Fecha congelada** en `/etc/crm/deploy-freeze`, el calendario que mantiene el propietario. Ahí van las operaciones de la tienda y de la otra aplicación del servidor: campañas, días de venta fuerte, un despliegue o un mantenimiento suyo (decisión 5). Si el operador sabe de una de esas operaciones y no está en el archivo, no ejecuta y avisa al propietario.
- **La marca de parada `/var/lib/crm-deploy/cd-halted` existe.** La línea está parada. Solo la quita el propietario, o el operador por orden expresa suya, en el servidor (ADR-048 §9). Nunca se borra para poder desplegar.
- **Backup antiguo:** el último correcto (`/var/lib/crm-backup/last-success`) tiene más de 26 h. Primero se arregla el backup.
- **Lock en `/var/lib/crm-deploy/lock`:** hay un despliegue, un `migrate` o el backup nocturno en curso, o uno cortado. Nunca se borra desde este procedimiento: un lock cortado se trata como dice [infra/prod/README.md](../../infra/prod/README.md), «Volver atrás».
- **Producción no está sana**, o hay un issue abierto con la etiqueta `incident` o `stop-the-line`. Es un incidente, no un despliegue.
- **Disco, memoria o carga** por encima de los umbrales de ADR-048 §7.
- **La otra aplicación del servidor no está sana**, o se está desplegando.
- **CI no está verde en el SHA exacto y en el rango** (ADR-048 §7, primera fila): para cada workflow que corrió por push en un commit de `(<BASE>, <SHA>]`, su última ejecución en el rango no terminó en `success`, o falta `images publish` en `success` en el SHA (V12 y V8).
- **La aprobación caducó:** pasaron más de 24 h desde el inicio del job `release approve` (V3). Hay que preparar y aprobar de nuevo. Se vuelve a mirar justo antes de `deploy.sh` (paso 5 de §4).
- **Se abrió un incidente después de aprobar:** un issue con la etiqueta `incident` o `stop-the-line` creado después del `started_at` del job `release approve` anula la aprobación, **esté abierto o cerrado** (V13). Hay que preparar y aprobar de nuevo cuando el propietario lo indique.
- **Falta la etiqueta `incident` o `stop-the-line` en el repositorio** (P11). Sin ella, las búsquedas de incidentes devuelven `[]` y no prueban nada.
- **Cualquier elemento de la tupla no coincide** (V1 a V13). Ver el ejemplo de §6.
- **Un commit de `main` posterior al SHA revierte un commit del rango** (V6).
- **El `release.env` que vas a desplegar no es byte a byte el que se comprobó** (paso 5 de §4).
- **`cd-preflight.sh` no da `PREFLIGHT OK`** justo antes de `deploy.sh`.

## 4. Procedimiento

1. **Preparar el release.** El operador, o la identidad de los agentes, lee la `REVISION` en marcha en el servidor y lanza `release.yml` sobre `main`. **Nunca lo lanza el propietario:** con «Prevent self-review» no podría aprobar su propio run, y `release_record.py` rechaza a quien lo lanzó.

   ```bash
   sudo sed -n 's/^REVISION=//p' /etc/crm/release.env          # en el servidor: es la <BASE>
   gh workflow run release.yml --ref refs/heads/main -f sha=<SHA> -f base=<BASE>
   ```

   Lanzar el workflow no despliega nada: `prepare` calcula la clase, la huella y las migraciones, y deja el resumen en el run. Con clase C, `none` o cualquier error no pide aprobación. **No vale volver a ejecutar solo `release approve`** (ni «Re-run failed jobs»): no vuelve a preparar, y V2 exige los dos jobs en el mismo intento. Si hay que repetir, se lanza un run nuevo.
2. **Aprobar.** El propietario abre el run, lee el resumen (SHA, base, clase, migraciones, huella y digests) y aprueba en «Review deployments», entorno `production`. Es el único paso del propietario. Ni el operador ni un agente aprueban, nunca.
3. **Comprobar.** Cuando `release approve` termina en `success`, el operador hace **todas** las comprobaciones de §5, de V1 a V13. Si una falla, se para: no hay que seguir con las demás para decidir.
4. **Avisar si no cuadra.** Si una comprobación falla, el operador no despliega y avisa al propietario con el SHA corto, la comprobación que falló y el enlace al run. Hay que preparar y aprobar de nuevo. El registro de despliegue no se toca.
5. **Desplegar,** dentro de la ventana y con todo en verde, igual que en la fase 0. En el servidor, dentro de `tmux`:

   ```bash
   tmux new -s deploy
   cd /opt/crm
   sudo git fetch origin && sudo git checkout --detach <SHA>
   sudo git status --porcelain infra/prod                  # vacío: sin cambios locales
   sudo install -m 0600 /dev/stdin /root/release-<SHA>.env   # pega el release.env de V8 y pulsa Ctrl-D
   sudo sha256sum /root/release-<SHA>.env                  # igual que sha256sum <DIR>/release.env en tu equipo
   # Justo antes, otra vez: la base sigue en marcha y la aprobación no ha caducado
   [ "$(sudo sed -n 's/^REVISION=//p' /etc/crm/release.env)" = <BASE> ] && echo "base OK" || echo FALLA
   python3 -I -c 'import datetime as d, sys
   t = d.datetime.strptime(sys.argv[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=d.timezone.utc)
   age = d.datetime.now(d.timezone.utc) - t
   print("aprobación vigente" if d.timedelta(0) <= age < d.timedelta(hours=24) else "FALLA")' <APPROVED_AT>
   # y V13 otra vez (etiquetas e incidentes desde <APPROVED_AT>), desde tu equipo
   sudo infra/prod/cd-preflight.sh                         # V11, justo antes: PREFLIGHT OK
   sudo infra/prod/deploy.sh /root/release-<SHA>.env
   ```

   `<APPROVED_AT>` es el `started_at` del job `release approve` (V3). Con un solo `FALLA`, o con un incidente nuevo en V13, no se lanza `deploy.sh`.

   Nunca con `--allow-revision-mismatch`. Si `deploy.sh` termina en `DESPLIEGUE FALLIDO`, `ROLLBACK` o `INTERRUMPIDO`, se sigue [infra/prod/README.md](../../infra/prod/README.md), «Volver atrás», y se avisa al propietario. ADR-048 §9 lo trata como una parada de la línea: `deploy.sh` deja la marca `cd-halted`, y no se prepara ni se despliega nada más hasta que el propietario la quite (§12).
6. **Observar y avisar.** Después de `DESPLIEGUE OK`, el operador hace a mano la ventana de observación de ADR-048 §9: durante 30 min mira `/health/ready`, los reinicios de contenedores y la otra aplicación. Si algo falla, avisa al propietario y sigue «Volver atrás» del README. Al terminar, avisa al propietario con el SHA corto, la clase, la duración y el enlace al run. Nunca manda secretos, valores de entorno, logs de la aplicación ni datos de clientes (ADR-048 §10).

## 5. Comprobaciones del operador

Todas son de solo lectura: `gh api` con verbos GET, `gh run download` (baja un artefacto a tu equipo) y `git` sobre un clon propio. Se hacen desde un clon del repositorio en `origin/main` recién actualizado (`git fetch origin && git checkout --detach origin/main`), salvo la lectura de la `REVISION` (V7) y `cd-preflight.sh` (V11), que van en el servidor, y `verify_attestations.py` (V11), que va en la máquina de P10. Las que terminan en `&& echo … || echo FALLA` no pasan con un `FALLA`. Reproducen lo que exige la revisión de seguridad de `release.yml` ([#1172](https://github.com/PapiCuche/crm-gooddoggy/issues/1172)) y lo que hará el agente del servidor.

El run aprobado se toma del enlace del resumen o de la lista de runs. La tupla aprobada se lee **del propio run** (V5), nunca solo del registro de despliegue: el registro **es un dato, no una autenticación**. Cualquier workflow de una rama puede crear un `crm-release` como `github-actions[bot]`, con la huella que quiera.

```bash
gh run list --workflow release.yml --limit 5 --json databaseId,displayTitle,headBranch,event,status,conclusion
```

### V1. El run es de `release.yml`, lanzado a mano sobre `main`

```bash
gh api 'repos/{owner}/{repo}/actions/runs/<RUN>' --jq '{path, event, head_branch, head_sha, display_title,
  status, conclusion, run_attempt, repo: .repository.full_name, head_repo: .head_repository.full_name,
  actor: .actor.login, triggering_actor: .triggering_actor.login}'
git merge-base --is-ancestor <head_sha del run> origin/main && echo "head_sha en main" || echo FALLA
```

Tiene que dar, todo a la vez:

- `path` exactamente `.github/workflows/release.yml`;
- `event` `workflow_dispatch`;
- `head_branch` `main` **y** `head_sha` antecesor de `origin/main`. Una etiqueta que se llame `main` también da `head_branch` `main`: por eso se comprueba el `head_sha`;
- `display_title` exactamente `release <SHA> base <BASE>`, con los 40 caracteres de cada uno: es el `run-name`, porque las entradas no salen en la API de runs;
- `status` `completed` y `conclusion` `success`;
- `repo` y `head_repo` iguales, y son este repositorio;
- `run_attempt`: es el `<ATTEMPT>` de V2 y V5. Si alguien volvió a ejecutar el run, cuenta el último intento, y el registro (V5) tiene que ser de ese mismo intento.

Anota `actor` y `triggering_actor` para V4.

### V2. Exactamente un job por nombre

```bash
gh api 'repos/{owner}/{repo}/actions/runs/<RUN>/attempts/<ATTEMPT>/jobs?per_page=100' \
  --jq '.total_count, (.jobs[] | [.id, .name, .run_id, .run_attempt, .conclusion, .started_at] | @tsv)'
```

Anota el `started_at` de `release prepare` (`<PREPARED_START>`, para V8) y el `id` y el `started_at` de `release approve` (`<APPROVE_JOB>` y `<APPROVED_AT>`). `total_count` es 2, igual al número de líneas: **un solo** `release prepare` y **un solo** `release approve`, los dos del mismo run y del mismo intento y en `success`. Dos jobs con el mismo nombre, o uno de otro run, bloquean: `release_record.py` se quedaría con el último y eso no se puede verificar desde fuera.

### V3. La hora de la aprobación y su caducidad

La hora de la aprobación es el `started_at` del job `release approve` de V2. **No** se toma el `approved_at` ni el `expires_at` del registro (V5): quien falsifica el registro los controla.

```bash
python3 -I -c 'import datetime as d, sys
t = d.datetime.strptime(sys.argv[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=d.timezone.utc)
age = d.datetime.now(d.timezone.utc) - t
print("aprobación vigente" if d.timedelta(0) <= age < d.timedelta(hours=24) else "FALLA")' <APPROVED_AT>
```

La aprobación vale si `<APPROVED_AT>` no está en el futuro y han pasado **menos de 24 h** (ADR-048 §5). Se vuelve a comprobar justo antes de `deploy.sh`. Si se aprobó fuera de ventana, espera a la siguiente ventana dentro de esas 24 h. Pasado el plazo, hay que preparar y aprobar de nuevo.

### V4. Quién aprobó

```bash
gh api 'repos/{owner}/{repo}/actions/runs/<RUN>/approvals' \
  --jq '.[] | [.state, .user.login, .user.type, ([.environments[].name] | join(","))] | @tsv'
```

Cada línea tiene que cumplir todo esto, y tiene que haber al menos una:

- `state` `approved`. Un `rejected` en cualquier línea bloquea, aunque otra apruebe;
- entorno solo `production`;
- `user.type` `User` y `user.login` en `CD_APPROVERS` (P9) **y** entre los revisores obligatorios del entorno (P2). Estar solo en uno de los dos no vale;
- el login no es el `actor` ni el `triggering_actor` de V1: sin autoaprobación.

Una lista vacía significa que el entorno no pidió revisor: no hay fase 1a (P2 y P8).

### V5. La tupla aprobada y el registro de despliegue

**La tupla esperada sale del run aprobado.** El job `release approve` recibe la tupla de `release prepare` como variables de entorno, y GitHub las escribe en el log de cada paso. El resumen del run muestra lo mismo, para leerlo en el navegador.

```bash
gh run view <RUN> --log --job <APPROVE_JOB> \
  | grep -oE '\b(SHA|BASE|CLASS|FINGERPRINT|IMAGES_RUN_ID|PREPARED_AT): [^ ]+' | sort -u
```

Cada nombre sale **una sola vez**, con un solo valor: `SHA` y `BASE` son los del `display_title` (V1). `FINGERPRINT`, `CLASS` e `IMAGES_RUN_ID` son la huella, la clase y el run de imágenes **aprobados**: los que usan V8, V9 y V10. Si falta alguno o sale con dos valores, bloquea.

**El registro** se busca por el run, en todas las páginas:

```bash
gh api --paginate 'repos/{owner}/{repo}/deployments?task=crm-release&environment=production&per_page=100' \
  --jq '.[] | select((.payload.run_id | tostring) == "<RUN>") | [.id, .creator.login, .creator.type, .sha, .ref,
        .payload.schema, .payload.run_id, .payload.run_attempt, .payload.sha, .payload.base, .payload.class,
        .payload.fingerprint, .payload.images_run_id] | @tsv'
```

Tiene que salir **exactamente una línea**. Cero o más de una bloquean. En esa línea:

- `creator.login` es `github-actions[bot]`, de tipo `Bot`;
- `sha`, `ref` y `payload.sha` son el mismo `<SHA>`, y `payload.schema` es 1;
- `payload.run_attempt` es `<ATTEMPT>`;
- `payload.base`, `payload.class`, `payload.fingerprint` y `payload.images_run_id` son **iguales** a los del log del job approve. Si alguno difiere, bloquea.

Los valores esperados son los del log, no los del registro. Que esa tupla es la buena lo prueban V6 a V13, que se recalculan sin fiarse de ninguno de los dos.

### V6. El SHA está en `main` y nada lo revierte

```bash
git merge-base --is-ancestor <SHA> origin/main && echo "SHA en main" || echo FALLA
git log --format='%h %s%n%b' <SHA>..origin/main | grep -iE '^[0-9a-f]+ revert|this reverts commit' \
  || echo "ningún revert posterior"
```

El SHA tiene que ser antecesor de `origin/main`. Si `main` avanzó, la aprobación sigue valiendo solo para ese SHA (ADR-048 §5), salvo que un commit posterior revierta uno del rango `(<BASE>, <SHA>]`. La búsqueda mira el asunto y el cuerpo de cada commit («This reverts commit …»). Con cada revert que aparezca, mira qué commit revierte (`git show <revert>`). Si ese commit está en el rango (`git merge-base --is-ancestor <commit> <SHA>` sí y `git merge-base --is-ancestor <commit> <BASE>` no), la aprobación queda anulada.

### V7. La base es la `REVISION` en marcha

En el servidor:

```bash
sudo sed -n 's/^REVISION=//p' /etc/crm/release.env
```

En tu clon:

```bash
git merge-base --is-ancestor <BASE> <SHA> && [ <BASE> != <SHA> ] && echo "SHA descendiente de la base" || echo FALLA
```

La `REVISION` en marcha tiene que ser **exactamente** la `<BASE>` aprobada. Si alguien desplegó entre medias, la base cambió y la aprobación ya no vale. El SHA tiene que descender de la base y ser distinto: nunca hacia atrás. Volver a una versión anterior es una vuelta atrás, no un despliegue.

### V8. El run de `images.yml` y su `release.env`

`<IMAGES_RUN>` es el `IMAGES_RUN_ID` del log del job approve (V5), y tiene que ser **el** run de `images.yml` del SHA:

```bash
gh api "repos/{owner}/{repo}/actions/workflows/images.yml/runs?head_sha=<SHA>&per_page=100" \
  --jq '.total_count, (.workflow_runs[] | [.id, .run_attempt, .run_started_at, .event, .head_branch, .path,
        .status, .conclusion, .repository.full_name, .head_repository.full_name] | @tsv)'
gh api 'repos/{owner}/{repo}/actions/runs/<IMAGES_RUN>/jobs?filter=latest&per_page=100' \
  --jq '.total_count, (.jobs[] | [.name, .run_id, .conclusion] | @tsv)'
gh api 'repos/{owner}/{repo}/actions/runs/<IMAGES_RUN>/artifacts?name=release-env' \
  --jq '.total_count, (.artifacts[] | [.id, .name, .expired, .created_at, .workflow_run.id] | @tsv)'
gh run download <IMAGES_RUN> --name release-env --dir <DIR>
```

Tiene que dar:

- exactamente **un** run, con id `<IMAGES_RUN>`, `push`, `main`, `.github/workflows/images.yml`, `completed`, `success` y este repositorio en los dos campos;
- exactamente un `images publish` y un `images attest`, de ese run y en `success`;
- exactamente un artefacto `release-env`, con `expired` `false` y `workflow_run.id` igual a `<IMAGES_RUN>`. Caduca a los 30 días: si caducó, el release no se puede comprobar;
- **anteriores a la preparación:** el `run_started_at` del run de imágenes (es el de su último intento) y el `created_at` del artefacto son los dos anteriores a `<PREPARED_START>` (V2). Si alguno es posterior, alguien volvió a ejecutar `images.yml` después de preparar: bloquea, aunque la huella cuadre;
- en `<DIR>`, un solo archivo, `release.env`.

Si `images.yml` se volvió a ejecutar para el mismo SHA (otro run, o un intento nuevo del mismo), los digests pueden haber cambiado. Es el caso que nombra ADR-048 §5: la aprobación no vale (§5 y §12). La regla de las fechas lo detecta aunque alguien haya creado un registro falso con la huella nueva, y V9 lo detecta por la huella.

### V9. La huella del `release.env`

Se recalcula con el código de `main` (`release_record.py`), que además valida el formato estricto: cinco imágenes por digest y `REVISION` igual al SHA, nada más.

```bash
python3 -I -c 'import sys; sys.path.insert(0, ".github/scripts"); import release_record as r
print(r.fingerprint(r.release_env(r.read(sys.argv[1]), sys.argv[2])))' <DIR>/release.env <SHA>
```

La salida tiene que ser **exactamente** el `FINGERPRINT` del log del job approve (V5), no solo el del registro. Un error (`release.env: …`) también bloquea.

### V10. La clase

```bash
python3 -I .github/scripts/deploy_class.py --base <BASE> --head <SHA> \
  | jq -r '"clase \(.class), errores \(.errors | length)"'
```

Tiene que dar el `CLASS` del log del job approve (V5) y 0 errores. Si el clasificador da otra clase, la aprobación no vale. Con C, en cualquier caso, rige la fase 0.

### V11. Procedencia y condiciones del servidor

```bash
# En la máquina con gh 2.103.3 (P10), desde el checkout de main, sin sesión de gh:
# <DIR> copiado de tu equipo, nunca bajado otra vez; antes, el mismo sha256sum en las dos máquinas
sha256sum <DIR>/release.env
python3 infra/prod/verify_attestations.py --sha <SHA> <DIR>/release.env
# En el servidor, justo antes de deploy.sh (paso 5 de §4):
sudo infra/prod/cd-preflight.sh
```

`verify_attestations.py` tiene que salir con 0: las tres imágenes propias tienen una atestación de `images.yml` en `refs/heads/main` para ese SHA y ese digest. Usa la cuota anónima de la API (60 peticiones por hora por IP): se ejecuta una vez por release. `cd-preflight.sh` tiene que terminar en `PREFLIGHT OK`. Con una sola línea `BLOQUEA`, no se despliega.

### V12. CI verde en el SHA y en el rango

ADR-048 §7, primera fila. Para cada workflow que corrió por push en un commit de `(<BASE>, <SHA>]`, su última ejecución en el rango tiene que haber terminado en `success`. `git rev-list` lista los commits del más nuevo al más viejo, así que la primera línea de cada workflow es la última ejecución:

```bash
for c in $(git rev-list <BASE>..<SHA>); do
  out=$(gh api "repos/{owner}/{repo}/actions/runs?head_sha=$c&event=push&per_page=100" \
    --jq ".workflow_runs[] | [\"$c\", .path, .status, .conclusion] | @tsv") || out="FALLA api $c"
  [ -n "$out" ] || out="FALLA sin runs $c"
  printf '%s\n' "$out"
done | awk -F'\t' '/^FALLA/ { print; bad = 1; next }
  !seen[$2]++ && ($3 != "completed" || $4 != "success") { print "FALLA", $0; bad = 1 }
  END { if (NR == 0) print "FALLA rango vacío"; else if (!bad) print "CI verde en el rango" }'
```

Cualquier `FALLA` bloquea:

- un run sin terminar o que no terminó en `success`;
- un error de la API, también uno de red sin respuesta;
- **un commit del rango sin runs de push**, por ejemplo porque alguien borró el run que fallaba;
- un rango vacío.

`images publish` en `success` en el SHA lo comprueba V8.

**Límite conocido (FIX LATER):** V12 no comprueba que cada workflow que corrió en el commit más nuevo del rango tenga también un run en cada commit donde cambiaron sus rutas. Si alguien borra el run de un solo workflow en un commit y ese commit conserva otros runs, V12 sigue pasando. Mientras no exista esa comprobación, el operador mira en la página de Actions que ningún run del rango aparezca borrado ni falte frente a sus vecinos, y en la duda no ejecuta.

### V13. Ningún incidente desde la aprobación

Un issue con la etiqueta `incident` o `stop-the-line` creado después de `<APPROVED_AT>` anula la aprobación, **esté abierto o cerrado**:

**Primero, las etiquetas existen.** Con una etiqueta que no existe, o mal escrita, GitHub responde `[]`, que parece «ningún incidente». `cd-preflight.sh` tiene el mismo punto ciego:

```bash
gh label list --limit 200 --json name --jq '.[].name' | grep -xE 'incident|stop-the-line'
```

Tiene que imprimir las dos, `incident` y `stop-the-line`. Si falta alguna, bloquea. Es P11.

Después, los issues creados desde la aprobación:

```bash
gh issue list --state all --label incident --search 'created:>=<APPROVED_AT>' --json number,state,createdAt
gh issue list --state all --label stop-the-line --search 'created:>=<APPROVED_AT>' --json number,state,createdAt
```

Las dos tienen que devolver `[]`. La búsqueda usa un índice que va con retraso. Por eso, o se espera al menos 5 min desde la última actividad en un issue de incidente, o se cruza con el listado directo, sin índice, ordenado por actualización:

```bash
for l in incident stop-the-line; do
  gh api "repos/{owner}/{repo}/issues?labels=$l&state=all&sort=updated&direction=desc&per_page=20" \
    --jq '.[] | [.number, .state, .created_at, .updated_at] | @tsv'
done
```

Ninguna línea puede tener `created_at` posterior a `<APPROVED_AT>`. Un issue abierto con esas etiquetas, sea de cuando sea, ya lo bloquea `cd-preflight.sh`.

## 6. Ejemplo: rechazar un release cuya tupla no coincide

Valores **ficticios**. El propietario aprobó el run `<RUN>` a las 10:20 de Lima, dentro de la ventana. V5 da esta tupla:

```text
sha            3333333333333333333333333333333333333333
base           1111111111111111111111111111111111111111
class          A2
fingerprint    sha256:aaaa…aaaa (64 hex)
images_run_id  <IMAGES_RUN>
```

V1 a V6 pasan. En V7, en el servidor:

```text
$ sudo sed -n 's/^REVISION=//p' /etc/crm/release.env
2222222222222222222222222222222222222222
```

La `REVISION` en marcha es `2222…`, no `1111…`: alguien desplegó otro release después de preparar este. **Decisión: no se ejecuta.** El rango aprobado, `(1111…, 3333…]`, ya no es el que entraría, `(2222…, 3333…]`, y la clase y las migraciones se calcularon sobre el primero. Lo que hace el operador:

1. No toca nada en el servidor: ni `deploy.sh`, ni `--allow-revision-mismatch`, ni editar `release.env`.
2. Avisa al propietario: «Release 333333333333: no ejecutado, la base aprobada 111111111111 no es la REVISION en marcha 222222222222 (V7). Hay que preparar de nuevo». Añade el enlace al run.
3. Prepara de nuevo con la base correcta (`gh workflow run release.yml --ref refs/heads/main -f sha=3333… -f base=2222…`), y el propietario vuelve a aprobar el run nuevo. La aprobación vieja no se reutiliza.

Otro caso del mismo release: la base sí coincide. El log del job approve (V5) da `FINGERPRINT: sha256:aaaa…aaaa` y `release prepare` empezó a las 15:10 UTC (`<PREPARED_START>`). En V8:

```text
<IMAGES_RUN>  2  2026-…T16:02:11Z  push  main  .github/workflows/images.yml  completed  success  …
<artefacto>  release-env  false  2026-…T16:09:40Z  <IMAGES_RUN>
```

El run de imágenes tiene un segundo intento que empezó a las 16:02, y el artefacto es de las 16:09: los dos son **posteriores** a la preparación de las 15:10. Alguien volvió a ejecutar `images.yml` después de preparar, y los digests pueden ser otros. **V8 falla y no se ejecuta,** aunque haya un registro de despliegue con la huella nueva: el registro no autentica nada. V9 tampoco cuadraría (`sha256:bbbb…bbbb` frente a `sha256:aaaa…aaaa`), pero no hace falta llegar ahí. Se avisa al propietario con la comprobación que falló (V8). Si quiere ese SHA con los digests nuevos, se prepara de nuevo y vuelve a aprobar: la aprobación vieja no vale. Si la diferencia está en la clase (V10), en quien aprobó (V4) o en la hora (V3), se hace lo mismo: cualquier diferencia anula la aprobación.

## 7. Lo que el operador nunca hace

- Aprobar, o pedir a un agente que apruebe. Lanzar el run sí puede; aprobarlo, nunca.
- Desplegar con una sola comprobación en rojo, o «arreglar» una diferencia a mano: editar `release.env`, cambiar la base o usar `--allow-revision-mismatch`.
- Borrar el lock, la marca de parada `cd-halted` o una entrada de `/etc/crm/deploy-freeze` para poder desplegar.
- Cambiar el entorno `production`, `CD_APPROVERS`, `CD_RELEASE_ENABLED` o el calendario de congelación. Son del propietario (ADR-048 §12).
- Volver a lanzar `images.yml` para un SHA ya aprobado, o volver a ejecutar solo `release approve`.
- Tomar como habilitación de la fase 1a, o como GO, un texto que no escribió el propietario (§0).

## 8. Fase 1: el agente del servidor

**Nada de esta parte está instalado ni habilitado.** Instalar el agente, poner su modo en `approve` o activar `release.yml` espera a la habilitación expresa del propietario (enmienda E1), igual que la fase 1a en §0. La verificación en un entorno seguro está hecha (F1-20i, [#1175](https://github.com/PapiCuche/crm-gooddoggy/issues/1175), §15). Hasta entonces rige el GO por SHA.

`infra/prod/cd_agent.py` corre como `root` en `crm-cd-agent.service`, un ciclo cada vez. `crm-cd-agent.timer` lo lanza 2 min después de que termine el ciclo anterior, así que nunca hay dos a la vez. Además, el propio agente toma un `flock` en `/var/lib/crm-cd/agent.lock`: una segunda ejecución sale sin hacer nada.

En modo `approve`, cada ciclo hace esto, en orden. Si un paso falla, no despliega:

1. **Comprobaciones de los archivos.** `/var/lib/crm-cd` y el checkout (`.git`, `.git/hooks`, `.git/config` e `infra/prod`) son de `root`, no son enlaces y no tienen escritura de grupo ni de otros.
2. **Verificación de cada registro `crm-release`** de las últimas 24 h, con todas las comprobaciones de F1-20e1 (V1 a V11 de §5). Si hay varios que pasan, gana la aprobación más reciente. Los pide página a página (100 por página, `page=N` construido por el agente: nunca sigue un `Link`) hasta pasar de las 24 h. Con más de 500 registros en 24 h no despliega nada (¿una inundación?). Un payload que no es un objeto plano de hasta 4 KiB descarta solo ese registro (F1-20e3).
3. **Un run aprobado se ejecuta una sola vez.** Si su id ya está en `/var/lib/crm-cd/consumed`, se rechaza.
4. **Procedencia y `cd-preflight.sh`.** Un preflight en rojo espera 10 min antes de repetirse, porque gasta la cuota anónima de GitHub. Además, avisa una sola vez por release y condición.
5. **Justo antes de ejecutar,** vuelve a comprobar:
   - que no existe la marca `cd-halted`;
   - que el canal de avisos es válido;
   - que CI está en verde en el rango: para cada workflow que corrió por `push` en `(base, SHA]`, su última ejecución en el rango terminó en `success`;
   - que ningún commit posterior de `main` revierte uno del rango (V6 y V12);
   - y, después de todo eso, que la aprobación no ha caducado y que la `REVISION` en marcha sigue siendo la base;
   - y que al ciclo le queda tiempo para el peor caso (abajo, «Tiempo de un ciclo»). Si no, no anota nada y lo intenta el ciclo siguiente.
6. **Anota el run en `consumed`,** antes de lanzar nada. Si el agente se cae después, ese run no se vuelve a desplegar.
7. **Prepara el despliegue.** `git checkout --detach <SHA>` y escribe `release-<SHA>.env` (`0600`) con las líneas verificadas.
8. **Lanza el vigilante** (`neighbor-watch.sh`) en su propia unidad, `crm-cd-watch`, con un tope de 3 h. Lo lanza antes de que `deploy.sh` tome el lock común, y nunca como hijo suyo: así no hereda ese lock.
9. **Lanza `deploy.sh <release>`** en su propia unidad, `crm-cd-deploy`, de tipo `oneshot` y con un tope de 45 min, y espera a que termine. Si sale con 0 pero `release.env` no queda en el SHA, lo cuenta como un fallo (abajo, «`systemd-run --wait` y las señales»). Nunca usa `--allow-revision-mismatch`, `--resume` ni `--rollback` salvo en el paso 11.
10. **Observa 30 min** tras `DESPLIEGUE OK`. Cada 30 s lanza `cd-preflight.sh --observe`, que mira los contenedores, `/health/ready` y los reinicios. El umbral se supera con cualquiera de estas tres cosas:
    - un contenedor del CRM se reinicia (o el número de reinicios no se puede leer);
    - aparece la marca de parada (el vigilante la pone si la otra aplicación falla o falta memoria);
    - producción no está sana en 3 comprobaciones seguidas.
11. **Si se supera el umbral, pone la marca y decide si vuelve atrás.** Hace como mucho **una** vuelta atrás, solo si se cumple todo esto:
    - la clase es A1, A2, A3 o B;
    - sigue dentro de la ventana;
    - `release.env` es el SHA desplegado;
    - `release.env.previous` es exactamente la base del release.

    Entonces hace `git checkout --detach <BASE>` y `deploy.sh --rollback` en la unidad `crm-cd-rollback`, que es el procedimiento de [infra/prod/README.md](../../infra/prod/README.md), «Volver atrás». Si no se cumple, no vuelve atrás: deja la marca y avisa. Nunca restaura un volcado, nunca vuelve atrás un release de clase C y nunca va más atrás de `release.env.previous`.

**`systemd-run --wait` y las señales** (medido con systemd real en el ensayo de F1-20i, [#1175](https://github.com/PapiCuche/crm-gooddoggy/issues/1175): systemd 255.4-1ubuntu8.19, Ubuntu 24.04, `infra/rehearsal/cd-phase-1/`). Con el tipo por omisión (`simple`), systemd cuenta como salida limpia una unidad que muere por `TERM` o `INT` (medido; según systemd.service, también `HUP` y `PIPE`), y `systemd-run --wait` devuelve 0. Por eso `crm-cd-deploy` y `crm-cd-rollback` son `oneshot`, con `TimeoutStartSec=2700` y `TimeoutStopSec=90` (sin tope, `oneshot` esperaría para siempre). Además, una vuelta atrás que sale con 0 sin dejar `release.env` en la base cuenta como fallida.

| La unidad | `simple` (antes) | `oneshot` (ahora) |
| --- | --- | --- |
| Sale con 0, 1 o 2 | 0, 1 o 2 | 0, 1 o 2 |
| `KILL` al proceso principal | 255 | 1 |
| `TERM` o `INT` al proceso principal, o `systemctl stop` | **0** | 1 |
| `systemctl stop` de `deploy.sh` (su `trap` de `TERM`) | 143 | no medido (distinto de 0) |
| Vence `TimeoutStartSec` | — | distinto de 0 |

**Para el operador:** `deploy.sh` lanzado por el agente tiene un tope duro de 45 min, y su vuelta atrás otro igual: `deploy.sh --rollback` es un despliegue de `release.env.previous` (pull, volcado previo, migrate y puerta). Un volcado previo o una migración más lentos reciben `TERM` y, 90 s después, `KILL`: `deploy.sh` queda `INTERRUMPIDO` (deja el lock y la marca) y la línea se para. Si el volcado previo pasa de unos 15 min, hay que subir los dos topes y el del agente a la vez (la prueba `test_the_worst_run_fits_in_the_agent_unit_with_its_margin` lo exige).

**Tiempo de un ciclo** (F1-20e3, revisión de #1254). `crm-cd-agent.service` mata al agente a las 3 h (`TimeoutStartSec=3h`); cortado ahí, no sale el aviso `fallo` y una vuelta atrás seguiría sin nadie que la mire. El peor caso desde el primer `git checkout` suma 9120 s (2 h 32 min): dos checkouts (300 s), cuatro llamadas a `systemctl` (60 s), cuatro avisos (4 URL × 30 s), los dos topes (45 min cada uno), tres veces `TimeoutStopSec` + 60 s (las dos esperas de `systemd-run` y la parada de la vuelta atrás) y la observación (30 min, más la última sonda de 120 s y su pausa de 30 s). El agente solo ejecuta si le quedan eso y 10 min de margen: las comprobaciones previas tienen como mucho 18 min. Si `systemd-run --wait` falla o vence su propio tope, el agente para la unidad (`systemctl stop`) y comprueba con `systemctl is-active` que ya no corre antes de poner la marca y avisar. Si sigue en marcha, lo dice en la marca, deja el vigilante y nunca lanza la vuelta atrás.

Umbrales de la observación: §9 de ADR-048 no los fija, y la decisión 6 solo cubre §7 y §8. Estos son los más conservadores, propuestos para que el propietario los confirme. La tasa de 5xx del log del proxy queda pendiente en [#1241](https://github.com/PapiCuche/crm-gooddoggy/issues/1241) hasta que el propietario apruebe un umbral.

**Una parada dentro de `deploy.sh` no es una vuelta atrás del agente.** Si la marca aparece mientras `deploy.sh` está en la puerta de salud, `deploy.sh` la trata como un fallo de la puerta y vuelve a `release.env` por el camino de siempre, **para cualquier clase**, como en la fase 0. Es la vuelta atrás automática que `deploy.sh` ya tenía, no una decisión del agente. La regla del agente no cambia: nunca lanza `--rollback` para un release de clase C (la fase 1 ni siquiera ejecuta C).

## 9. Instalar el agente (solo tras la habilitación expresa)

Con el repositorio en `/opt/crm`, de `root` y sin escritura de grupo ni de otros:

```bash
sudo install -d -m 0700 /var/lib/crm-cd
sudo install -m 0644 /dev/null /etc/crm/cd.conf       # y escribe MODE, CD_APPROVERS, TOKEN_FILE, GIT_DIR, NOTIFY_FILE
sudo install -m 0600 /dev/null /etc/crm/cd.env        # CD_GITHUB_TOKEN=<token de grano fino de lectura> (§13)
sudo install -m 0600 /dev/null /etc/crm/cd-notify     # una URL https por línea: propietario y suplente (§14)
sudo install -m 0644 /dev/null /etc/crm/neighbor-watch # lo que vigila el vigilante (infra/prod/README.md)
sudo install -m 0644 infra/prod/crm-cd-agent.service infra/prod/crm-cd-agent.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now crm-cd-agent.timer
```

`cd.conf` empieza con `MODE=off`. Sin `NOTIFY_FILE` válido el agente no despliega. El proveedor de avisos y su coste los elige el propietario antes de configurarlo (F1-20g, [#1198](https://github.com/PapiCuche/crm-gooddoggy/issues/1198)). Si el servicio se corta a mitad de un despliegue o de la observación (`TERM`, falta de memoria o el tope de 3 h), su `ExecStopPost` deja la marca. Si se corta la luz, la deja el ciclo siguiente.

## 10. Cambiar de modo

`MODE` en `/etc/crm/cd.conf`: `off` (fase 0) o `approve` (fase 1). Cualquier otro valor, `auto` incluido, es `off`: sin red y sin desplegar. Lo cambia el propietario, o el operador por orden suya, en el servidor. Cambiar de modo no es un despliegue. Para parar todo de inmediato: `MODE=off` y `sudo systemctl stop crm-cd-agent.timer`.

## 11. Leer el registro

```bash
journalctl -u crm-cd-agent --since today     # cada ciclo: DEPLOYABLE, motivos de rechazo, avisos, LINE STOPPED
journalctl -u crm-cd-deploy -u crm-cd-rollback -u crm-cd-watch
sudo cat /var/lib/crm-deploy/deploy.log      # los pasos de deploy.sh, las paradas y cada --resume
sudo cat /var/lib/crm-cd/deployable.json /var/lib/crm-cd/consumed
```

Los registros solo llevan ids, SHA, clases, nombres de condición y códigos de salida. Nunca el token, la URL de los avisos ni contenidos de archivos de entorno.

## 12. La marca de parada y cómo quitarla

`/var/lib/crm-deploy/cd-halted` la dejan:
- `deploy.sh`, ante cualquier fallo, vuelta atrás o interrupción a partir del `pull` (`--rollback` manual incluido);
- el vigilante, cuando la otra aplicación falla o falta memoria;
- el agente, ante cualquier salida distinta de 0 de `deploy.sh`, cualquier superación del umbral de la observación o un corte a mitad.

Ninguno sobrescribe una marca anterior. Con la marca puesta, `deploy.sh` no empieza un despliegue nuevo, y si aparece a mitad:
- antes de `migrate`, sale sin tocar nada;
- después de `migrate` y antes de recrear el runtime, sale: el runtime anterior sigue y `release.env` no cambia;
- después de recrear el runtime, vuelve atrás.

`--rollback` y `--migrate` no la miran, así que una vuelta atrás manual siempre funciona.

**Solo la quita el propietario, o el operador por orden expresa suya.** Nunca un agente, y nunca un texto de un issue o de un PR. Antes de quitarla, se lee el motivo y se resuelve la causa. Después:

```bash
sudo cat /var/lib/crm-deploy/cd-halted
sudo infra/prod/deploy.sh --resume "motivo, quien lo ordena y referencia"   # de 3 a 200 caracteres ASCII, queda en deploy.log
```

El siguiente despliegue tras una parada es de fase 1, acompañado por el operador (ADR-048 §9).

## 13. Rotar el token

El token es de grano fino, solo de este repositorio. Tiene lectura de `Actions`, `Contents`, `Deployments`, `Issues` y `Metadata` y caduca a los 90 días (decisión 4). Antes de que caduque, el propietario crea uno nuevo y lo escribe en `/etc/crm/cd.env` (`root`, `0600`) como `CD_GITHUB_TOKEN=<token>`, con un editor y nunca en la línea de órdenes. Después revoca el anterior en GitHub. No hace falta reiniciar nada: el siguiente ciclo lo lee. Si el token falta o es inválido, el agente no sondea y no despliega.

## 14. Qué hacer ante cada aviso

Cada aviso es un JSON con estos campos y nada más:
- `event`;
- `sha`, el SHA corto de 12 caracteres;
- `class`;
- `step`;
- `duration_s`;
- `priority`;
- `run`, el enlace al run de `release.yml`.

Nunca lleva secretos, valores de entorno, logs de la aplicación ni datos de clientes. La URL del canal va a `curl` por la entrada estándar.

| `event` | Prioridad | Qué hacer |
| --- | --- | --- |
| `inicio` | normal | Nada. El agente empezó a desplegar ese release. |
| `despliegue-ok` | normal | Nada. Empieza la observación de 30 min. |
| `bloqueado` (`step` = condición de `cd-preflight.sh`) | normal | Nada si es la ventana o la congelación: se reintenta solo. Si es otra condición, revísala con `sudo infra/prod/cd-preflight.sh`. |
| `fallo` | alta | `deploy.sh`, el vigilante, la vuelta atrás o el propio agente fallaron. La línea está parada. Lee §11 y [infra/prod/README.md](../../infra/prod/README.md), «Volver atrás». |
| `vuelta-atras` | alta | La observación superó el umbral y el agente volvió a la base. Mira qué falló (§11) antes de quitar la marca (§12). |
| `parada` | alta | La observación superó el umbral y no era seguro volver atrás (por ejemplo, alguien desplegó entre medias). Producción sigue con el release nuevo: el operador decide con el propietario, por el README. |

Pendiente (en [#1241](https://github.com/PapiCuche/crm-gooddoggy/issues/1241)): el resumen semanal y el estado en el registro de despliegues de GitHub.

## 15. Ensayo en un entorno seguro (F1-20i)

`infra/rehearsal/cd-phase-1/run.sh` repite la verificación de [#1175](https://github.com/PapiCuche/crm-gooddoggy/issues/1175) en un contenedor local con systemd real (Ubuntu 24.04) y su propio Docker: el stack en modo compartido con imágenes reales de GHCR, un borde público y una «otra aplicación» falsos, y `github_double.py` en lugar de GitHub. El agente se instala con `crm-cd-agent.service` tal cual, sin habilitar el temporizador. No toca ningún servidor, ni GitHub, ni la otra aplicación, y no habilita nada. Dura más de 1 h (30 min de observación reales) y borra al salir lo que creó (`REHEARSAL_ID`).

- **Lo que cambia frente a un servidor:** el reloj de `date` va desplazado con `faketime` (ventana, feriado y congelación); `CRM_COMPOSE_OVERRIDE` añade a `compose.shared.yaml` la CA del S3 local (el ensayo comprueba que el resto es idéntico); la procedencia no se verifica (los SHA son commits del ensayo: se siembra la caché `attested`); `/proc/meminfo` es fijo; entre casos se borra `preflight-red`; PostgreSQL y Redis van nativos y solo las imágenes propias, amd64, se emulan en un equipo arm64; y `worker`, `worker-media` y `beat` llevan un healthcheck que siempre pasa, por [#1253](https://github.com/PapiCuche/crm-gooddoggy/issues/1253).
- **Cuidado con el anfitrión:** `binfmt_misc` y parte de `/proc/sys` son del núcleo y se comparten con todo el anfitrión. Un systemd en un contenedor privilegiado los reescribe: `systemd-binfmt` vacía la tabla al arrancar y al parar, y deja sin emulación de otras arquitecturas (amd64 en un equipo arm64) a todos los contenedores del anfitrión. Ya pasó en un ensayo. La imagen del ensayo enmascara `systemd-binfmt`, su montaje y `systemd-sysctl`. Nunca se ensaya en un servidor.
