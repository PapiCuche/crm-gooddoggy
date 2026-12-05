#!/usr/bin/env bash
# Prueba de deploy.sh sin servidor (F1-15, CI: infra-prod.yml): copia el script a un directorio
# temporal con un smoke.sh y un backup/backup.sh falsos y pone delante en el PATH `docker`, `curl` e `id` falsos
# que anotan cada llamada y fallan a demanda (FAIL_* con las letras de los releases que fallan).
# Comprueba el orden de los pasos, la vuelta atrás automática ante cada fallo de la puerta (ready,
# smoke.sh, la página de entrada), que migrate y el volcado no tocan el runtime al fallar, que una
# señal deja el lock, y las negativas antes de tocar nada. F1-15b: REVISION frente al checkout, el
# volcado previo con postgres parado, un fallo de `up postgres redis`, `--migrate` y el lock que
# comparte con el backup nocturno. F1-20f: el lock común del servidor (host-lock.sh, flock real): se crea
# root 0755/0644, se tiene durante cada llamada a docker, bloquea sin esperar y falla cerrado.
# F1-20e2: la marca de parada cd-halted (HALT_ON: el vigilante la pone durante esa llamada a docker), en
# cada punto de parada; la deja cada fallo desde el pull y solo la quita --resume.
# F7b-TT-D3: el antivirus arranca antes y aparte, fuera del --wait de la puerta; roto (FAIL_AV), el
# despliegue sigue bueno, sin vuelta atrás, con un AVISO.
# Uso: bash infra/prod/test-deploy.sh
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
holder=""
trap '[ -z "$holder" ] || kill "$holder" 2> /dev/null; rm -rf "$work"' EXIT
mkdir -p "$work/infra/prod" "$work/bin" "$work/etc"
cp "$src/deploy.sh" "$src/compose.yaml" "$src/host-mode.sh" "$src/host-lock.sh" "$work/infra/prod/"

# docker falso: anota «<letra del release> <argumentos>» (la letra sale del digest del backend).
cat > "$work/bin/docker" <<'EOF'
#!/usr/bin/env bash
set -eu
release="" args=()
while [ $# -gt 0 ]; do
  case $1 in
    compose) ;;
    -f) shift ;;
    --env-file) release=$(sed -n 's/^BACKEND_IMAGE=.*@sha256:\(.\).*/\1/p' "$2"); shift ;;
    *) args+=("$1") ;;
  esac
  shift
done
echo "$release ${args[*]}" >> "$CALLS"
if [ -n "$HALT_ON" ] && [[ "${args[*]}" == "$HALT_ON"* ]]; then echo "vigilante: prueba" > "$CRM_DEPLOY_DIR/cd-halted"; fi
# Cada llamada a docker, con el lock común tomado por quien la lanza (otro descriptor no lo consigue).
if flock -n "$CRM_HOST_LOCK_DIR/lock" true 2> /dev/null; then echo "UNLOCKED ${args[*]}" >> "$CALLS"; fi
fails() { [ -n "$release" ] && case $1 in *"$release"*) true ;; *) false ;; esac; }
case "${args[*]}" in
  "up -d --no-recreate --wait --wait-timeout 5 postgres redis") if fails "$FAIL_STORES"; then exit 1; fi ;;
  "run --rm --no-deps migrate") if fails "$FAIL_RUN"; then exit 1; fi ;;
  "config --services") printf '%s\n' postgres backend clamd clamd-relay freshclam proxy ;;
  "up -d clamd clamd-relay freshclam" | "up -d --wait --wait-timeout 7 clamd clamd-relay freshclam")
    if fails "$FAIL_AV"; then exit 1; fi ;;
  "exec -T backend python"*) if fails "$FAIL_READY"; then exit 1; fi ;;
  "pull --quiet") if [ -n "$KILL_ON_PULL" ]; then kill -"$KILL_ON_PULL" "$PPID"; fi ;;
  "up -d --wait --wait-timeout"*) if fails "$KILL_ON_UP"; then kill -TERM "$PPID"; fi ;;
esac
EOF
cat > "$work/infra/prod/smoke.sh" <<'EOF'
#!/bin/sh
echo "smoke $CRM_RELEASE_ENV" >> "$CALLS"
l=$(sed -n 's/^BACKEND_IMAGE=.*@sha256:\(.\).*/\1/p' "$CRM_RELEASE_ENV")
case $FAIL_SMOKE in *"$l"*) exit 1 ;; esac
EOF
# curl falso: las FAIL_ENTRY primeras llamadas fallan (la puerta del release nuevo, no la del rollback).
cat > "$work/bin/curl" <<'EOF'
#!/bin/sh
echo "curl $*" >> "$CALLS"
n=$(grep -c '^curl ' "$CALLS")
[ "$n" -gt "$FAIL_ENTRY" ] || exit 22
EOF
# backup.sh falso (F1-16): anota «backup <tipo> <letra del release que vuelca>».
mkdir -p "$work/infra/prod/backup"
cat > "$work/infra/prod/backup/backup.sh" <<'EOF'
#!/bin/sh
l=$(sed -n 's/^BACKEND_IMAGE=.*@sha256:\(.\).*/\1/p' "$CRM_RELEASE_ENV")
echo "backup $1 $l" >> "$CALLS"
case $FAIL_DUMP in *"$l"*) exit 1 ;; esac
EOF
cat > "$work/bin/id" <<'EOF'
#!/bin/sh
echo "${FAKE_UID:-0}"
EOF
chmod +x "$work/bin/"* "$work/infra/prod/"*.sh "$work/infra/prod/backup/backup.sh"
echo "CRM_DOMAIN=example.invalid" > "$work/etc/proxy.env"
# infra/prod es un checkout de git: REVISION de cada release es su HEAD.
git -C "$work" init -q
git -C "$work" add infra/prod
git -C "$work" -c user.name=t -c user.email=t@example.invalid commit -qm t
head=$(git -C "$work" rev-parse HEAD)

release() { # release <letra> [mayor de postgres]: las cinco imágenes con un digest de esa letra
  local hex name
  hex=$(printf "$1%.0s" $(seq 64))
  for name in backend frontend proxy; do
    echo "$(echo "$name" | tr '[:lower:]' '[:upper:]')_IMAGE=ghcr.io/papicuche/crm-gooddoggy/$name@sha256:$hex"
  done
  echo "POSTGRES_IMAGE=docker.io/library/postgres:${2:-18}.6@sha256:$hex"
  echo "REDIS_IMAGE=docker.io/library/redis:8.8.3-alpine@sha256:$hex"
  echo "REVISION=${3:-$head}"
}
release a > "$work/a.env"
release b > "$work/b.env"
release c > "$work/c.env"

export CALLS="$work/calls" CRM_ENV_DIR="$work/etc" CRM_DEPLOY_DIR="$work/state" CRM_HEALTH_TIMEOUT=5 CRM_AV_TIMEOUT=7
export CRM_HOST_LOCK_DIR="$work/host" # no existe: el primer despliegue lo crea
export PATH="$work/bin:$PATH" FAIL_RUN="" FAIL_READY="" FAIL_DUMP="" FAIL_SMOKE="" FAIL_ENTRY=0 KILL_ON_PULL="" KILL_ON_UP=""
export FAIL_STORES="" HALT_ON="" FAIL_AV=""
deploy() {
  : > "$CALLS"
  if "$work/infra/prod/deploy.sh" "$@" > "$work/out" 2>&1; then rc=0; else rc=$?; fi
  if grep -q "^UNLOCKED" "$CALLS"; then fail "docker sin el lock común: $(grep "^UNLOCKED" "$CALLS" | head -1)"; fi
}
fail() { echo "test-deploy FAIL: $*" >&2; cat "$work/out" >&2; exit 1; }
letter() { sed -n 's/^BACKEND_IMAGE=.*@sha256:\(.\).*/\1/p' "$1"; }
expect() { grep -qF -- "$1" "$work/out" || fail "falta en la salida: $1"; }
state() { # state <actual> <anterior> <contexto>: letras de release.env y release.env.previous
  [ "$(letter "$work/etc/release.env")" = "$1" ] || fail "$3: release.env"
  [ "$(letter "$work/etc/release.env.previous" 2> /dev/null)" = "$2" ] || fail "$3: release.env.previous"
}
refused() { # refused <release> <mensaje>: sale con 1 sin llamar a docker
  deploy "$1"
  [ "$rc" = 1 ] || fail "acepta $1 (exit $rc)"
  expect "$2"
  if grep -q '^[a-z]* ' "$CALLS"; then fail "una negativa llamó a docker: $1"; fi
}
refused_args() { # refused_args <mensaje> <argumentos…>: sale con 1 sin llamar a docker
  local want=$1
  shift
  deploy "$@"
  [ "$rc" = 1 ] || fail "acepta $* (exit $rc)"
  expect "$want"
  if grep -q '^[a-z]* ' "$CALLS"; then fail "una negativa llamó a docker: $*"; fi
}
rolled_back() { # rolled_back <contexto>: el release nuevo (c) falló y se volvió a b, con la puerta
  [ "$rc" = 1 ] || fail "$1: exit $rc, se esperaba 1"
  expect "ROLLBACK OK"
  grep -q '^b up -d --wait --wait-timeout 5 --remove-orphans' "$CALLS" || fail "$1: no levantó b"
  grep -q '^b exec -T backend python' "$CALLS" || fail "$1: el rollback no pasó /health/ready"
  grep -q '^smoke .*/release\.env$' "$CALLS" || fail "$1: el rollback no pasó smoke.sh"
  [ "$(grep '^curl ' "$CALLS" | tail -n 1)" = "curl -fsS --connect-timeout 5 --max-time 30 -o /dev/null https://crm.example.invalid/login" ] ||
    fail "$1: el rollback no probó la entrada"
  state b a "$1"
  if [ -e "$work/etc/release.env.next" ] || [ -e "$work/state/lock" ]; then fail "$1: quedan restos"; fi
}
variant() { sed "$1" "$work/a.env" > "$work/v.env"; }
halted_by() { # halted_by <texto>: la marca lo dice; después el propietario la quita con --resume
  grep -q -- "$1" "$work/state/cd-halted" 2> /dev/null || fail "la marca no dice «$1»"
  deploy --resume "revisado: prueba (F1-20e2)"
  [ "$rc" = 0 ] && [ ! -e "$work/state/cd-halted" ] || fail "--resume no quitó la marca (exit $rc)"
}

# Negativas, antes de tocar nada.
FAKE_UID=1000 refused "$work/a.env" "ejecútalo con sudo"
variant 's/@sha256:a*$/:latest/'
refused "$work/v.env" "no es ghcr.io/papicuche/crm-gooddoggy/backend@sha256"
variant '1s/$/0/' # 65 hex
refused "$work/v.env" "BACKEND_IMAGE no es"
variant '1s/a$//' # 63 hex
refused "$work/v.env" "BACKEND_IMAGE no es"
variant '4s/$/0/'
refused "$work/v.env" "POSTGRES_IMAGE no va fijada"
variant '5s/a$//'
refused "$work/v.env" "REDIS_IMAGE no va fijada"
variant '2s|papicuche/crm-gooddoggy|otro/repo|'
refused "$work/v.env" "FRONTEND_IMAGE no es"
variant '4s|postgres:18.6@|postgres@|'
refused "$work/v.env" "POSTGRES_IMAGE sin versión"
{ cat "$work/a.env"; echo "DATABASE_URL=postgres://x"; } > "$work/v.env"
refused "$work/v.env" "variable no permitida: DATABASE_URL"
{ cat "$work/a.env"; echo "CRM_ENV_DIR=/otro"; } > "$work/v.env"
refused "$work/v.env" "CRM_ENV_DIR distinto"
variant '/^REDIS/d'
refused "$work/v.env" "falta REDIS_IMAGE"
variant '/^REVISION/d'
refused "$work/v.env" "falta REVISION"
variant 's/^REVISION=.*/REVISION=main/'
refused "$work/v.env" "REVISION no es el SHA de un commit"
{ cat "$work/a.env"; echo "REVISION=$head"; } > "$work/v.env"
refused "$work/v.env" "REVISION repetida"
other=$(printf 'f%.0s' $(seq 40))
release a 18 "$other" > "$work/v.env"
refused "$work/v.env" "el release es de $other e infra/prod está en $head: git checkout $other"
refused --migrate "no hay $work/etc/release.env"
# --allow-revision-mismatch solo como primer argumento; cualquier otro --allow… se rechaza.
refused_args "opción desconocida o fuera de sitio: --allow-revision-mismatch" "$work/a.env" --allow-revision-mismatch
refused --allow-revison-mismatch "opción desconocida o fuera de sitio: --allow-revison-mismatch"
echo 'CRM_DOMAIN="example.invalid"' > "$work/etc/proxy.env"
refused "$work/a.env" "no es un nombre de dominio"
echo "CRM_DOMAIN=example.invalid" > "$work/etc/proxy.env"

# Primer despliegue con la puerta rota: no hay a qué volver; exit 2, sin release.env y sin lock.
FAIL_READY=a deploy "$work/a.env"
[ "$rc" = 2 ] || fail "primer despliegue roto: exit $rc, se esperaba 2"
expect "ROLLBACK IMPOSIBLE"
halted_by "deploy.sh: ROLLBACK"
if [ -e "$work/etc/release.env" ] || [ -e "$work/etc/release.env.next" ] || [ -e "$work/state/lock" ]; then
  fail "primer despliegue roto: quedan restos"
fi

# Primer despliegue: sin volcado; postgres y redis con el release nuevo; la puerta completa.
deploy "$work/a.env"
[ "$rc" = 0 ] || fail "primer despliegue"
state a "" "tras a"
if grep -q '^backup' "$CALLS"; then fail "volcado sin versión previa"; fi
events=$(grep -oE '^a (pull --quiet|up -d --no-recreate --wait --wait-timeout 5 postgres redis|run --rm --no-deps migrate|up -d --wait --wait-timeout|exec -T backend)|^smoke|^curl .*/login$' "$CALLS" |
  sed 's/^curl .*/curl/' | tr '\n' '|')
[ "$events" = "a pull --quiet|a up -d --no-recreate --wait --wait-timeout 5 postgres redis|a run --rm --no-deps migrate|a up -d --wait --wait-timeout|a exec -T backend|smoke|curl|a up -d --wait --wait-timeout|" ] ||
  fail "orden: $events"
# F7b-TT-D3: el antivirus antes, sin --wait; la puerta espera a todo lo demás y no a él; su veredicto, al final.
ups=$(grep -E '^a (up -d (clamd|--wait)|config --services)' "$CALLS" | tr '\n' '|')
[ "$ups" = "a up -d clamd clamd-relay freshclam|a config --services|a up -d --wait --wait-timeout 5 --remove-orphans postgres backend proxy|a up -d --wait --wait-timeout 7 clamd clamd-relay freshclam|" ] ||
  fail "antivirus fuera de la puerta: $ups"
expect "antivirus sano"

# F1-20f: el primer despliegue creó el lock común: directorio 0755 y archivo 0644 vacío, que se quedan.
mode() { stat -c %a "$1" 2> /dev/null || stat -f %Lp "$1"; }
[ "$(mode "$CRM_HOST_LOCK_DIR")" = 755 ] && [ -f "$CRM_HOST_LOCK_DIR/lock" ] && [ ! -s "$CRM_HOST_LOCK_DIR/lock" ] &&
  [ "$(mode "$CRM_HOST_LOCK_DIR/lock")" = 644 ] || fail "el lock común no es 0755/0644"
hold() { # otro proceso (la otra aplicación) toma el lock común hasta unhold
  rm -f "$work/held"
  bash -c 'exec 8< "$1" && flock 8 && touch "$2" && exec sleep 60' _ "$CRM_HOST_LOCK_DIR/lock" "$work/held" &
  holder=$!
  for _ in $(seq 100); do [ ! -e "$work/held" ] || return 0; sleep 0.1; done
  fail "el proceso de prueba no toma el lock común"
}
unhold() { kill "$holder" && wait "$holder" 2> /dev/null || true; holder=""; }
hold
refused "$work/b.env" "no se toma el lock común del servidor: no se ha tocado nada"
expect "el lock común $CRM_HOST_LOCK_DIR/lock está tomado"
[ ! -e "$work/state/lock" ] || fail "con el lock común tomado dejó el del CRM"
refused --migrate "no se toma el lock común"
refused --rollback "no se toma el lock común"
unhold
[ -f "$CRM_HOST_LOCK_DIR/lock" ] || fail "borró el lock común"
# Falla cerrado: escritura de grupo u otros, un enlace o sin flock en el PATH.
chmod 775 "$CRM_HOST_LOCK_DIR"
refused "$work/b.env" "$CRM_HOST_LOCK_DIR no es de root, tiene escritura de grupo u otros o es un enlace"
chmod 755 "$CRM_HOST_LOCK_DIR" && chmod 666 "$CRM_HOST_LOCK_DIR/lock"
refused "$work/b.env" "$CRM_HOST_LOCK_DIR/lock no es de root, tiene escritura"
chmod 644 "$CRM_HOST_LOCK_DIR/lock" && mv "$CRM_HOST_LOCK_DIR/lock" "$work/lock.real" && ln -s "$work/lock.real" "$CRM_HOST_LOCK_DIR/lock"
refused "$work/b.env" "$CRM_HOST_LOCK_DIR/lock no es de root, tiene escritura de grupo u otros o es un enlace"
rm "$CRM_HOST_LOCK_DIR/lock" && mv "$work/lock.real" "$CRM_HOST_LOCK_DIR/lock"
mkdir "$work/no-flock"
IFS=: read -ra dirs <<< "$PATH"
for d in "${dirs[@]}"; do
  for f in "$d"/*; do
    [ -x "$f" ] && [ "${f##*/}" != flock ] && [ ! -e "$work/no-flock/${f##*/}" ] && ln -s "$f" "$work/no-flock/${f##*/}" || true
  done
done
PATH="$work/no-flock" refused "$work/b.env" "falta flock (util-linux)"
[ ! -e "$work/state/lock" ] || fail "sin flock dejó el lock del CRM"
# F1-20e3: carrera de la primera creación. Otro (el backup, la otra aplicación) crea el directorio entre
# el -e y el mkdir: el mkdir falla y host_lock sigue si ya es un directorio, con los mismos controles.
race() { # race <qué deja el mkdir falso: dir, link o nada>: el código de host_lock 0 y su stderr en $work/race.err
  rm -rf "$work/race" "$work/race-target"
  (
    CRM_HOST_LOCK_DIR="$work/race"
    # shellcheck source=infra/prod/host-lock.sh
    . "$src/host-lock.sh"
    mkdir() {
      case $RACE in
        dir) command mkdir -m 755 "$3" ;;
        link) command mkdir -m 755 "$work/race-target" && ln -s "$work/race-target" "$3" ;;
      esac
      echo "mkdir: $3: File exists" >&2
      return 1
    }
    host_lock 0
  ) 2> "$work/race.err"
}
RACE='dir' race || fail "carrera de la primera creación: no toma el lock común ($(cat "$work/race.err"))"
[ ! -s "$work/race.err" ] && [ -f "$work/race/lock" ] && [ "$(mode "$work/race/lock")" = 644 ] ||
  fail "carrera de la primera creación: $(cat "$work/race.err")"
! RACE='link' race || fail "carrera con un enlace: tomó el lock común"
grep -q "$work/race no es de root, tiene escritura de grupo u otros o es un enlace" "$work/race.err" || fail "carrera con un enlace: $(cat "$work/race.err")"
! RACE="" race || fail "mkdir falla sin directorio: tomó el lock común"
grep -qx "no se puede crear $work/race: no se toma el lock común" "$work/race.err" || fail "mkdir falla: $(cat "$work/race.err")"
echo "ok   lock común: se crea, bloquea sin esperar y falla cerrado"

# Segundo despliegue (postgres parado: el docker falso no lo da por arrancado): postgres y redis de a,
# después backup.sh predeploy de a y después migrate. Siguen en a hasta `up`.
# Con el antivirus roto (no arranca ni está sano): el despliegue es bueno, sin vuelta atrás, con AVISO.
FAIL_AV=b deploy "$work/b.env"
[ "$rc" = 0 ] || fail "despliegue de b con el antivirus roto: exit $rc"
expect "AVISO: el antivirus no arranca"
expect "AVISO: el antivirus no está sano en 7s"
if grep -q ROLLBACK "$work/out" || [ -e "$work/state/cd-halted" ]; then fail "el antivirus roto volvió atrás o paró la línea"; fi
events=$(grep -oE '^a up -d --no-recreate --wait --wait-timeout 5 postgres redis|^backup predeploy a$|^b run --rm --no-deps migrate' "$CALLS" | tr '\n' '|')
[ "$events" = "a up -d --no-recreate --wait --wait-timeout 5 postgres redis|backup predeploy a|b run --rm --no-deps migrate|" ] ||
  fail "postgres y redis de a, volcado y migrate: $events"
if grep -q '^b up -d --no-recreate --wait --wait-timeout 5 postgres redis' "$CALLS"; then fail "postgres y redis cambian antes de migrar"; fi
state b a "rotación"
# CRM_AV_TIMEOUT vacío (como sin definir): el veredicto del antivirus espera 300 s.
CRM_AV_TIMEOUT="" deploy "$work/b.env"
if [ "$rc" != 0 ] || ! grep -q '^b up -d --wait --wait-timeout 300 clamd clamd-relay freshclam$' "$CALLS"; then
  fail "CRM_AV_TIMEOUT por omisión: exit $rc, $(grep 'clamd' "$CALLS" | tail -n 1)"
fi
state b a "mismo release"

# postgres o redis no arrancan: sale sin volcar ni migrar ni tocar el runtime.
FAIL_STORES=b deploy "$work/c.env"
[ "$rc" = 1 ] || fail "postgres o redis rotos: exit $rc"
expect "postgres o redis no arrancan"
if grep -q -e '^backup' -e 'run --rm' -e '^c up' "$CALLS"; then fail "siguió tras fallar postgres o redis"; fi
state b a "postgres o redis rotos"
halted_by "DESPLIEGUE FALLIDO: postgres o redis no arrancan"

# --migrate (crm-migrate.timer): solo migrate de la versión en marcha, con el lock.
deploy --migrate
[ "$rc" = 0 ] || fail "--migrate"
[ "$(grep -v '^ *$' "$CALLS")" = "b run --rm --no-deps migrate" ] || fail "--migrate hizo más: $(cat "$CALLS")"
FAIL_RUN=b deploy --migrate
[ "$rc" = 1 ] || fail "--migrate roto: exit $rc"
expect "falló migrate de la versión en marcha"
[ ! -e "$work/state/lock" ] || fail "--migrate dejó el lock"
grep -qx 'ExecStart=/opt/crm/infra/prod/deploy.sh --migrate' "$src/crm-migrate.service" || fail "crm-migrate.service"
# --migrate toma el lock antes que nada: con un despliegue o el nocturno en curso, se niega y no lo toca.
mkdir "$work/state/lock"
refused --migrate "hay otro despliegue o el backup nocturno en curso"
[ -d "$work/state/lock" ] || fail "--migrate quitó un lock ajeno"
rmdir "$work/state/lock"
# Un fallo del servicio avisa: ExecStopPost llama a backup/alert.sh (journal y Sentry).
grep -qE '^ExecStopPost=/bin/sh -c .* \|\| exec /opt/crm/infra/prod/backup/alert\.sh migrate\.failed ' "$src/crm-migrate.service" ||
  fail "crm-migrate.service no avisa de un fallo"
grep -qx 'OnCalendar=\*-\*-15 12:00:00 UTC' "$src/crm-migrate.timer" || fail "crm-migrate.timer no es mensual"

# Con --allow-revision-mismatch, un release de otro commit se despliega y queda anotado.
release c 18 "$other" > "$work/v.env"
deploy --allow-revision-mismatch "$work/v.env"
[ "$rc" = 0 ] || fail "--allow-revision-mismatch"
grep -q "AVISO: release de $other con infra/prod en $head" "$work/state/deploy.log" || fail "sin aviso de la revisión"
state c b "--allow-revision-mismatch"
deploy "$work/b.env"
[ "$rc" = 0 ] || fail "volver a b"
cp "$work/a.env" "$work/etc/release.env.previous"

# Versión mayor distinta de PostgreSQL, y una versión en marcha manipulada: se niega.
release c 19 > "$work/v.env"
refused "$work/v.env" "cambia de versión mayor (18 → 19)"
cp "$work/etc/release.env" "$work/keep.env"
echo "EXTRA=1" >> "$work/etc/release.env"
refused "$work/c.env" "release.env: variable no permitida: EXTRA"
cp "$work/keep.env" "$work/etc/release.env"

# Falla el volcado: sale sin migrar ni arrancar nada.
FAIL_DUMP=b deploy "$work/c.env"
[ "$rc" = 1 ] || fail "el volcado roto sigue (exit $rc)"
expect "falló el volcado previo"
if grep -q -e 'run --rm' -e '^c up' "$CALLS"; then fail "migró o arrancó tras un volcado roto"; fi
state b a "volcado roto"
halted_by "falló el volcado previo"

# Cada fallo de la puerta con c vuelve solo a b, que vuelve a pasar la puerta entera.
FAIL_READY=c deploy "$work/c.env"
rolled_back "ready"
grep -q "ROLLBACK OK" "$work/state/deploy.log" || fail "el registro no cuenta el rollback"
halted_by ROLLBACK
FAIL_SMOKE=c deploy "$work/c.env"
rolled_back "smoke.sh"
expect "smoke.sh falló"
halted_by ROLLBACK
FAIL_ENTRY=1 deploy "$work/c.env"
rolled_back "entrada"
expect "la entrada https://crm.example.invalid/login no responde 200"
halted_by ROLLBACK

# Si la vuelta atrás tampoco pasa la puerta: exit 2.
FAIL_READY=cb deploy "$work/c.env"
[ "$rc" = 2 ] || fail "rollback fallido: exit $rc, se esperaba 2"
expect "ROLLBACK FALLIDO"
state b a "rollback fallido"
halted_by ROLLBACK

# Una señal mientras la vuelta atrás levanta b: el stack queda a medias, así que el lock se queda.
FAIL_READY=c KILL_ON_UP=b deploy "$work/c.env"
[ "$rc" = 143 ] || fail "TERM en el rollback: exit $rc, se esperaba 143"
expect "INTERRUMPIDO"
[ -d "$work/state/lock" ] || fail "TERM en el rollback quitó el lock"
[ -f "$work/etc/release.env.next" ] || fail "TERM en el rollback quitó release.env.next"
state b a "TERM en el rollback"
rmdir "$work/state/lock"
rm "$work/etc/release.env.next"
halted_by ROLLBACK # la primera razón se queda: INTERRUMPIDO no la sobrescribe

# migrate falla con c: para antes del up; ni rollback ni cambio de release.env.
FAIL_RUN=c deploy "$work/c.env"
[ "$rc" = 1 ] || fail "migrate roto: exit $rc"
expect "fallaron las migraciones"
if grep -q '^c up' "$CALLS"; then fail "migrate roto tocó el runtime"; fi
state b a "tras migrate roto"
halted_by "fallaron las migraciones"

# Idempotente: repetir b no pierde la versión anterior. Vuelta atrás manual: a actual, b anterior.
deploy "$work/b.env"
[ "$rc" = 0 ] || fail "repetir b"
state b a "repetir b"
deploy --rollback
[ "$rc" = 0 ] || fail "--rollback"
state a b "tras --rollback"
halted_by "ROLLBACK manual"

# SIGHUP (sesión SSH perdida) no corta el despliegue.
KILL_ON_PULL=HUP deploy "$work/c.env"
[ "$rc" = 0 ] || fail "SIGHUP cortó el despliegue (exit $rc)"
state c a "tras SIGHUP"

# Otra señal a mitad deja el lock y release.env.next; el siguiente despliegue se niega.
KILL_ON_PULL=TERM deploy "$work/b.env"
[ "$rc" = 143 ] || fail "señal: exit $rc"
[ -d "$work/state/lock" ] || fail "la señal quitó el lock"
[ -f "$work/etc/release.env.next" ] || fail "la señal quitó release.env.next"
grep -q "INTERRUMPIDO" "$work/state/deploy.log" || fail "el registro no cuenta la interrupción"
grep -q "deploy.sh: INTERRUMPIDO" "$work/state/cd-halted" || fail "la interrupción no deja la marca"
refused "$work/b.env" "hay otro despliegue o el backup nocturno en curso"
[ -d "$work/state/lock" ] || fail "borró un lock ajeno"
rmdir "$work/state/lock"
rm "$work/etc/release.env.next"
halted_by INTERRUMPIDO

# F1-20e2: la marca que pone el vigilante a mitad (ADR-048 §8). Antes de migrate y antes de recrear el
# runtime sale sin tocarlo; después, vuelve atrás por el camino de siempre. Nunca sobrescribe la marca.
deploy "$work/b.env"
state b c "b en marcha"
stopped_at() { # stopped_at <llamada a docker en la que aparece la marca> <mensaje>
  HALT_ON=$1 deploy "$work/c.env"
  [ "$rc" = 1 ] || fail "parada en «$1»: exit $rc"
  expect "$2"
  if grep -q '^c up -d --wait' "$CALLS"; then fail "parada en «$1»: recreó el runtime"; fi
  state b c "parada en «$1»"
  if [ -e "$work/etc/release.env.next" ] || [ -e "$work/state/lock" ]; then fail "parada en «$1»: quedan restos"; fi
  cp "$CALLS" "$work/stopped"
  halted_by "vigilante: prueba"
}
stopped_at "pull --quiet" "PARADA por $work/state/cd-halted antes del volcado"
if grep -q -e '^backup' -e 'run --rm' "$work/stopped"; then fail "volcó o migró con la marca"; fi
stopped_at "up -d --no-recreate" "antes de migrate: no se ha migrado"
if ! grep -q '^backup predeploy b' "$work/stopped" || grep -q 'run --rm' "$work/stopped"; then fail "parada antes de migrate"; fi
stopped_at "run --rm --no-deps migrate" "tras migrate y antes de recrear el runtime"
HALT_ON="up -d --wait" deploy "$work/c.env"
if [ "$rc" != 1 ] || ! grep -q '^c up -d --wait' "$CALLS"; then fail "parada en la puerta: exit $rc"; fi
expect "PARADA por $work/state/cd-halted durante la puerta de salud"
expect "ROLLBACK OK"
grep -q '^b exec -T backend python' "$CALLS" || fail "la vuelta atrás no pasó la puerta con la marca puesta"
state b c "parada en la puerta"
halted_by "vigilante: prueba"
# Con la marca no empieza un despliegue; --rollback sí, y no la cambia.
echo "motivo del propietario" > "$work/state/cd-halted"
cp "$work/state/cd-halted" "$work/kept"
refused "$work/c.env" "la línea está parada y no se despliega"
deploy --rollback
if [ "$rc" != 0 ] || ! cmp -s "$work/kept" "$work/state/cd-halted"; then fail "--rollback con la marca: exit $rc o la cambió"; fi
state c b "--rollback con la marca"
# --resume: solo un motivo de una línea con caracteres seguros; sin marca, no hace nada.
for bad in "" "ab" "\$(id)" "a\`b\`c" $'dos\nlíneas' "con tildé" "$(printf 'x%.0s' $(seq 201))"; do
  refused_args "uso: deploy.sh --resume" --resume "$bad"
  cmp -s "$work/kept" "$work/state/cd-halted" || fail "--resume «$bad» tocó la marca"
done
refused_args "uso: deploy.sh --resume" --resume uno dos
deploy --resume "ok del propietario, ticket #12"
[ "$rc" = 0 ] && [ ! -e "$work/state/cd-halted" ] || fail "--resume válido"
grep -q "REANUDA: el propietario quita $work/state/cd-halted (motivo del propietario); motivo: ok del propietario, ticket #12" \
  "$work/state/deploy.log" || fail "--resume no queda en deploy.log"
refused_args "no existe $work/state/cd-halted" --resume "otra vez"
echo "ok   marca de parada: cada punto de parada, sin sobrescribirla, y solo --resume la quita"

# El backup nocturno (backup.sh real, con docker, age y rclone falsos) y deploy.sh comparten el lock.
mkdir -p "$work/backup-bin" "$work/sleep-bin"
# mktemp falso: backup.sh lo llama justo antes de volcar; anota si el lock está puesto.
cat > "$work/backup-bin/mktemp" <<'EOF'
#!/bin/sh
[ ! -d "$CRM_DEPLOY_DIR/lock" ] || echo "lock held" >> "$LOCK_PROBE"
! flock -n "$CRM_HOST_LOCK_DIR/lock" true || echo "host lock free" >> "$LOCK_PROBE"
exec /usr/bin/mktemp "$@"
EOF
cat > "$work/backup-bin/age" <<'EOF'
#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = -o ] && cat > "$2"; shift; done
EOF
printf '#!/bin/sh\nexit 0\n' > "$work/backup-bin/rclone"
# sleep falso: el despliegue en curso termina mientras el nocturno espera.
cat > "$work/sleep-bin/sleep" <<'EOF'
#!/bin/sh
echo "sleep $1" >> "$CALLS"
rmdir "$CRM_DEPLOY_DIR/lock"
EOF
chmod +x "$work/backup-bin/"* "$work/sleep-bin/"*
printf '%s\n' BACKUP_S3_BUCKET=b BACKUP_S3_ACCESS_KEY_ID=k BACKUP_S3_SECRET_ACCESS_KEY=s > "$work/etc/backup.env"
printf '%s\n' STORAGE_BUCKET=m > "$work/etc/runtime.env"
echo "age1example" > "$work/etc/backup-recipients.txt"
chmod 600 "$work/etc/backup.env" "$work/etc/runtime.env"
nightly() { # nightly <tipo> <espera máxima> [PATH extra]: backup.sh real; sale en $rc, la salida en $work/out
  : > "$CALLS"
  : > "$work/probe"
  if PATH="${3:-}$work/backup-bin:$PATH" FAKE_UID="$(command -p id -u)" LOCK_PROBE="$work/probe" \
    BACKUP_STATE_DIR="$work/backup-state" CRM_RELEASE_ENV="$work/etc/release.env" BACKUP_LOCK_WAIT=$2 \
    bash "$src/backup/backup.sh" "$1" > "$work/out" 2>&1; then
    rc=0
  else
    rc=$?
  fi
}
mkdir "$work/state/lock" # un despliegue en curso (o cortado) que no termina en el plazo: falla con aviso
alerted=1 nightly nightly 0 # un `alerted` heredado no silencia el aviso (F1-16b)
[ "$rc" != 0 ] || fail "el nocturno corrió con el lock de un despliegue"
expect '"event":"backup.failed","level":"error","reason":"kind=nightly stage=deploy_lock"'
[ ! -e "$work/backup-state/last-period" ] || fail "un nocturno sin lock marcó su periodo como copiado"
[ ! -s "$work/probe" ] || fail "el nocturno siguió con el lock ajeno"
[ -d "$work/state/lock" ] || fail "el nocturno quitó el lock de un despliegue"
nightly nightly 30 "$work/sleep-bin:" # el despliegue termina: el nocturno espera, lo toma y lo suelta
grep -qx 'sleep 30' "$CALLS" || fail "el nocturno no esperó"
grep -qx 'lock held' "$work/probe" || fail "el nocturno vuelca sin el lock"
[ ! -e "$work/state/lock" ] || fail "el nocturno no soltó el lock (salida $rc)"
mkdir "$work/state/lock" # predeploy lo lanza deploy.sh con su lock: no espera
nightly predeploy 0
if grep -q 'deploy_lock' "$work/out"; then fail "predeploy esperó al lock de deploy.sh"; fi
grep -qx 'lock held' "$work/probe" || fail "predeploy no siguió hasta el volcado"
rmdir "$work/state/lock"

# F1-20f: el nocturno vuelca con el lock común (arriba no hubo «host lock free»). Si lo tiene otro,
# falla (stage=host_lock) y suelta el del CRM; las dos esperas comparten BACKUP_LOCK_WAIT (con 31 s y
# 30 esperando el del CRM, al común le queda 1 s), y con el del CRM cortado nunca toma el común.
mkdir "$work/state/lock"
nightly nightly 30 "$work/sleep-bin:"
if grep -q 'host lock free' "$work/probe"; then fail "el nocturno vuelca sin el lock común"; fi
hold
nightly nightly 0
[ "$rc" != 0 ] || fail "el nocturno corrió con el lock común tomado"
expect '"event":"backup.failed","level":"error","reason":"kind=nightly stage=host_lock"'
[ ! -s "$work/probe" ] && [ ! -e "$work/state/lock" ] || fail "con el lock común tomado volcó o dejó el del CRM"
mkdir "$work/state/lock"
start=$SECONDS
nightly nightly 31 "$work/sleep-bin:"
grep -qx 'sleep 30' "$CALLS" && [ $((SECONDS - start)) -lt 15 ] || fail "las esperas no comparten BACKUP_LOCK_WAIT"
expect 'stage=host_lock'
unhold
mkdir -p "$work/probe-bin" "$work/state/lock"
cat > "$work/probe-bin/sleep" <<'EOF'
#!/bin/sh
flock -n "$CRM_HOST_LOCK_DIR/lock" true || echo "host lock held" >> "$CALLS"
EOF
chmod +x "$work/probe-bin/sleep"
nightly nightly 30 "$work/probe-bin:"
expect 'stage=deploy_lock'
if grep -q 'host lock held' "$CALLS"; then fail "el nocturno tomó el lock común con el del CRM cortado"; fi
rmdir "$work/state/lock"
echo "ok   el nocturno toma el lock común después del del CRM, en la misma espera"

# backup/alert.sh (ExecStopPost de crm-migrate.service): el aviso va al journal y a Sentry.
{ cat "$work/etc/backup.env"; echo "SENTRY_DSN=https://k@sentry.example.invalid/7"; } > "$work/etc/alert.env"
chmod 600 "$work/etc/alert.env"
: > "$CALLS"
FAKE_UID="$(command -p id -u)" BACKUP_ENV="$work/etc/alert.env" \
  bash "$src/backup/alert.sh" migrate.failed "result=exit-code status=1" > "$work/out" 2>&1 || fail "alert.sh"
expect '"event":"migrate.failed","level":"error","reason":"result=exit-code status=1"'
grep -q '^curl .*https://sentry.example.invalid/api/7/envelope/$' "$CALLS" || fail "alert.sh no llamó a Sentry"

# Un checkout con cambios sin commit en infra/prod no despliega; uno que no es de git, tampoco sin
# --allow-revision-mismatch (no se puede comprobar REVISION).
echo "# cambio" >> "$work/infra/prod/compose.yaml"
refused "$work/b.env" "infra/prod tiene cambios sin commit"
rm -rf "$work/.git"
refused "$work/b.env" "infra/prod está en (no es un checkout de git)"

if grep -qiE 'password|secret|postgres://' "$work/state/deploy.log"; then fail "el registro lleva secretos"; fi
echo "test-deploy OK"
