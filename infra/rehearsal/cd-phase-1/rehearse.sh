#!/usr/bin/env bash
# Ensayo de punta a punta de la fase 1 de entrega continua (F1-20i, ADR-048), DENTRO del contenedor con
# systemd real que arranca run.sh. Nunca en un servidor: no hay producción, ni GitHub, ni la otra aplicación.
#   - Stack del CRM en modo compartido (ADR-046) con imágenes reales de GHCR (amd64, emuladas), su Docker
#     propio, un borde público falso (Caddy con CA interna) y una «otra aplicación» falsa que vigilar.
#   - GitHub es github_double.py en 127.0.0.2 (/etc/hosts): ningún token, repositorio ni objeto real.
#   - El agente es el de la rama, instalado con crm-cd-agent.service tal cual. El temporizador NO se
#     habilita: cada ciclo se lanza a mano con `systemctl start crm-cd-agent.service`.
# Lo que el ensayo cambia respecto de un servidor (README del PR y docs/phases/phase-1.md):
#   - el reloj de `date` va desplazado (faketime) a una hora de Lima elegida: ventana, feriado y congelación;
#   - CRM_COMPOSE_OVERRIDE (systemctl set-environment) = compose.shared.yaml + la CA del S3 local, que el
#     backend necesita para /health/ready, y la plataforma amd64 de las imágenes propias (setup comprueba que
#     el resto es idéntico a compose.shared.yaml);
#   - la procedencia (verify_attestations.py) no se ejecuta: los SHA son commits del ensayo y las imágenes,
#     de otros commits; se siembra su caché /var/lib/crm-cd/attested. La prueban F1-20b y F1-20c;
#   - entre casos se borra /var/lib/crm-cd/preflight-red (si no, el agente espera 10 min).
# Uso (run.sh lo hace): rehearse.sh setup | units | blocking | rollback | stop | happy | evidence
set -euo pipefail
# Antes de nada: solo dentro del contenedor de run.sh. En un servidor, `setup` borraría /opt/crm, reescribiría
# /etc/crm y pondría MODE=approve: el contenedor lo marca su imagen, su nombre de equipo y /.dockerenv.
if [ ! -f /etc/crm-rehearsal-host ] || [ ! -f /.dockerenv ] || [ "$(cat /proc/sys/kernel/hostname 2> /dev/null)" != crm-rehearsal ]; then
  echo "rehearse.sh: esto no es el contenedor del ensayo (falta /etc/crm-rehearsal-host, /.dockerenv o el nombre crm-rehearsal). No hago nada: se lanza con run.sh." >&2
  exit 1
fi
here=$(cd "$(dirname "$0")" && pwd)
D=/var/lib/rehearsal    # el doble de GitHub: rutas, certificados, peticiones y avisos
OUT=/var/log/rehearsal  # la evidencia
C=/etc/rehearsal        # CA del S3, override, reloj
E=/etc/crm
S=/var/lib/crm-cd
H=/var/lib/crm-deploy/cd-halted
P=/opt/crm/infra/prod
export CRM_COMPOSE_OVERRIDE=$C/compose.rehearsal.yaml
caddy=caddy:2.11.7-alpine@sha256:e70b164da81ef698b3ad19af799ea6086ce6d9e48ed4079eb9fe26f6fbf14ee5
garage=dxflrs/garage:v2.4.1@sha256:9c96caa2612d3411acc5b0e6701fb238dbfba33e533a6d7d3d811a4b12d0d020
mkdir -p "$D" "$OUT" "$C"
real() { /usr/bin/date "$@"; } # /usr/local/bin/date es el reloj desplazado
hex() { od -An -N"$1" -tx1 /dev/urandom | tr -d ' \n'; }
say() { echo "== $*" >&2; }
row() { printf '| %s | %s | %s | %s |\n' "$@" | tee -a "$OUT/results.md"; }
rev() { sed -n 's/^REVISION=//p' "$E/$1" 2> /dev/null; }
X() { cat "$D/X"; }
Y() { cat "$D/Y"; }
clock() { # <AAAA-MM-DD HH:MM> en Lima: `date` dice esa hora (y sigue andando)
  local off=$(($(real -u -d "$1 -0500" +%s) - $(real -u +%s)))
  [ "$off" -lt 0 ] || off="+$off"
  echo "$off" > "$C/clock"
}
until_ok() { # <segundos> <orden…>
  local n=$1
  shift
  until "$@" > /dev/null 2>&1; do
    n=$((n - 1))
    [ "$n" -gt 0 ] || return 1
    sleep 1
  done
}

setup() {
  say "reloj, CA y certificados del doble de GitHub"
  # shellcheck disable=SC2016 # el $(cat …) se evalúa en cada llamada a date
  printf '#!/bin/sh\nexec faketime -f "$(cat %s/clock 2>/dev/null || echo +0)" /usr/bin/date "$@"\n' "$C" > /usr/local/bin/date
  chmod 755 /usr/local/bin/date
  clock "2026-12-10 10:00" # jueves: ventana abierta, ni feriado ni congelado
  umask 077
  openssl req -x509 -newkey rsa:2048 -nodes -days 3 -subj /CN=rehearsal-github-ca -keyout "$D/ca.key" -out "$D/ca.crt" 2> /dev/null
  openssl req -newkey rsa:2048 -nodes -subj /CN=api.github.com -keyout "$D/server.key" -out "$D/server.csr" 2> /dev/null
  printf 'subjectAltName=DNS:api.github.com,DNS:git.rehearsal.test,DNS:blob.rehearsal.test,DNS:notify.rehearsal.test\n' > "$D/san"
  openssl x509 -req -in "$D/server.csr" -CA "$D/ca.crt" -CAkey "$D/ca.key" -CAcreateserial -days 3 -extfile "$D/san" -out "$D/server.crt" 2> /dev/null
  install -m 0644 "$D/ca.crt" /usr/local/share/ca-certificates/rehearsal-github.crt

  say "repositorio del ensayo: X (base) y Y = X + un cambio solo de frontend/src (clase A1)"
  umask 022
  rm -rf /srv/build /srv/git /opt/crm
  cp -a /srv/src /srv/build
  g() { git -C /srv/build -c user.name=rehearsal -c user.email=rehearsal@example.invalid "$@"; }
  g init -q -b main && g add -A && g commit -qm "rehearsal base X"
  git clone -q --bare /srv/build /srv/git/PapiCuche/crm-gooddoggy.git
  git clone -q /srv/git/PapiCuche/crm-gooddoggy.git /opt/crm
  echo "export const REHEARSAL_A1 = true;" > /srv/build/frontend/src/app/rehearsal-a1.ts
  g add -A && g commit -qm "rehearsal candidate Y (A1)" && g push -q /srv/git/PapiCuche/crm-gooddoggy.git main
  git -C /srv/git/PapiCuche/crm-gooddoggy.git update-server-info
  g rev-parse HEAD~1 > "$D/X" && g rev-parse HEAD > "$D/Y"
  for r in X Y; do grep -v '^#' "$here/release-$r.env" | sed "s/^REVISION=.*/REVISION=$($r)/" > "/root/release-$r.env"; done

  say "archivos de /etc/crm (como production-first-boot.md, con valores desechables)"
  umask 077
  mkdir -p "$E"
  local mig app redis kek app_key app_secret writer writer_secret
  mig=$(hex 24) app=$(hex 24) redis=$(hex 16) app_key="GK$(hex 12)" app_secret=$(hex 32) writer="GK$(hex 12)" writer_secret=$(hex 32)
  kek="1:$(head -c 32 /dev/urandom | base64 | tr '+/' '-_')"
  printf '%s\n' "POSTGRES_PASSWORD=$(hex 24)" "CRM_MIGRATOR_PASSWORD=$mig" "CRM_APP_PASSWORD=$app" > "$E/postgres.env"
  printf '%s\n' "DATABASE_MIGRATOR_URL=postgres://crm_migrator:$mig@postgres:5432/crm" > "$E/migrate.env"
  printf '%s\n' "REDIS_PASSWORD=$redis" > "$E/redis.env"
  printf '%s\n' CRM_DOMAIN=rehearsal.test > "$E/proxy.env"
  printf '%s\n' "DJANGO_SECRET_KEY=$(hex 32)" DJANGO_ALLOWED_HOSTS=crm.rehearsal.test,backend \
    DJANGO_CSRF_TRUSTED_ORIGINS=https://crm.rehearsal.test APP_ORIGIN=https://crm.rehearsal.test \
    "DATABASE_URL=postgres://crm_app:$app@postgres:5432/crm" "SECRETS_KEKS=$kek" \
    "CELERY_BROKER_URL=redis://:$redis@redis:6379/0" "CHANNEL_LAYER_REDIS_URL=redis://:$redis@redis:6379/1" \
    STORAGE_ENDPOINT_URL=https://s3.rehearsal.internal STORAGE_REGION=garage STORAGE_BUCKET=prod-media \
    "STORAGE_ACCESS_KEY_ID=$app_key" "STORAGE_SECRET_ACCESS_KEY=$app_secret" AWS_CA_BUNDLE=$C/s3-ca.crt \
    META_ENABLED=false AI_ENABLED=false AUTOMATIONS_ENABLED=false > "$E/runtime.env"
  age-keygen -o "$D/identity.txt" 2> /dev/null
  age-keygen -y "$D/identity.txt" > "$E/backup-recipients.txt"
  printf '%s\n' BACKUP_S3_ENDPOINT=http://127.0.0.1:3900 BACKUP_S3_REGION=garage BACKUP_S3_BUCKET=backups \
    BACKUP_STORAGE_ENDPOINT=http://127.0.0.1:3900 "BACKUP_S3_ACCESS_KEY_ID=$writer" \
    "BACKUP_S3_SECRET_ACCESS_KEY=$writer_secret" > "$E/backup.env"
  echo shared > "$E/host-mode"
  printf 'CD_GITHUB_TOKEN=rehearsalTOKEN_%s\n' "$(hex 20)" > "$E/cd.env"
  printf '%s\n' https://notify.rehearsal.test/hook/owner https://notify.rehearsal.test/hook/deputy > "$E/cd-notify"
  : > "$E/deploy-freeze"
  printf '%s\n' "url https://neighbor.rehearsal.test/" "healthy rehearsal-neighbor" "running rehearsal-edge" > "$E/neighbor-watch"
  printf '%s\n' MODE=approve CD_APPROVERS=owner,deputy TOKEN_FILE=$E/cd.env ENV_DIR=$E GIT_DIR=/opt/crm \
    GIT_REMOTE=https://git.rehearsal.test/PapiCuche/crm-gooddoggy.git NOTIFY_FILE=$E/cd-notify > "$E/cd.conf"
  chmod 644 "$E/deploy-freeze" "$E/neighbor-watch" "$E/cd.conf"

  say "doble de GitHub (unidad transitoria rehearsal-github)"
  systemd-run --quiet --unit=rehearsal-github -p Restart=always python3 -I "$here/github_double.py" serve "$D"

  say "Docker del ensayo: S3 local (Garage + TLS), borde público, otra aplicación, red ingress"
  until_ok 120 docker info
  docker network create rehearsal-s3 > /dev/null
  docker network create rehearsal-public > /dev/null
  docker network create --internal --subnet 172.31.250.0/24 shared-ingress > /dev/null # production-shared-host.md
  docker run -d --name rehearsal-garage --network rehearsal-s3 -p 127.0.0.1:3900:3900 \
    -e GARAGE_RPC_SECRET="$(hex 32)" -e GARAGE_DEFAULT_ACCESS_KEY="$app_key" -e GARAGE_DEFAULT_SECRET_KEY="$app_secret" \
    -e GARAGE_DEFAULT_BUCKET=prod-media -v /opt/crm/infra/docker/garage/garage.toml:/etc/garage.toml:ro \
    "$garage" /garage server --single-node --default-bucket > /dev/null
  ga() { docker exec -e RUST_LOG=warn rehearsal-garage /garage "$@" > /dev/null; }
  until_ok 120 ga bucket info prod-media
  ga bucket create backups
  ga key import --yes -n writer "$writer" "$writer_secret"
  ga bucket allow --write backups --key writer
  docker run -d --name rehearsal-s3tls --network rehearsal-s3 --network-alias s3.rehearsal.internal "$caddy" \
    caddy reverse-proxy --from s3.rehearsal.internal --to rehearsal-garage:3900 --internal-certs > /dev/null
  until_ok 120 docker cp rehearsal-s3tls:/data/caddy/pki/authorities/local/root.crt "$C/s3-ca.crt"
  chmod 644 "$C/s3-ca.crt"
  docker run -d --name rehearsal-neighbor --network rehearsal-public --health-cmd 'wget -qO /dev/null http://127.0.0.1/' \
    --health-interval 2s "$caddy" caddy respond --listen :80 "otra aplicación" > /dev/null
  printf '{\n\tlocal_certs\n\tskip_install_trust\n}\n%s\n%s\n' \
    'crm.rehearsal.test {
	reverse_proxy 172.31.250.3:80 {
		header_up X-Forwarded-For 203.0.113.10
	}
}' 'neighbor.rehearsal.test {
	reverse_proxy rehearsal-neighbor:80
}' > "$C/edge.Caddyfile"
  chmod 644 "$C/edge.Caddyfile"
  docker create --name rehearsal-edge --network rehearsal-public -p 127.0.0.1:80:80 -p 127.0.0.1:443:443 \
    -v "$C/edge.Caddyfile:/etc/caddy/Caddyfile:ro" "$caddy" > /dev/null
  docker network connect --ip 172.31.250.2 shared-ingress rehearsal-edge
  docker start rehearsal-edge > /dev/null
  until_ok 120 docker cp rehearsal-edge:/data/caddy/pki/authorities/local/root.crt /usr/local/share/ca-certificates/rehearsal-edge.crt
  update-ca-certificates > /dev/null 2>&1
  until_ok 120 curl -fsS https://neighbor.rehearsal.test/
  cat > "$C/compose.rehearsal.yaml" << 'EOF'
# compose.shared.yaml tal cual (setup lo compara) + la CA del S3 local y su red, para el backend, y
# `platform: linux/amd64` en las imágenes propias (solo amd64; en un equipo arm64, emuladas). PostgreSQL y
# Redis van nativas: emulados, redis-cli fallaba (qemu: segmentation fault). Y un healthcheck que siempre pasa
# en worker, worker-media y beat: con Docker 29.1.3 y Compose 2.40.3 (Ubuntu 24.04), `up --wait` falla con
# «has no healthcheck configured» en los servicios con `healthcheck: disable: true` (seguimiento en el PR).
x-noop: &noop { disable: false, test: ["CMD-SHELL", "exit 0"], interval: 5s, timeout: 3s, retries: 3 }
services:
  proxy:
    platform: linux/amd64
    ports: !reset []
    volumes:
      - ./Caddyfile.shared:/etc/caddy/Caddyfile:ro
    environment:
      CRM_EDGE_PROXY_IP: ${CRM_EDGE_PROXY_IP:-172.31.250.2}
    networks:
      ingress:
        ipv4_address: ${CRM_INGRESS_PROXY_IP:-172.31.250.3}
  frontend: { platform: linux/amd64 }
  migrate: { platform: linux/amd64 }
  beat: { platform: linux/amd64, healthcheck: *noop }
  backend: &s3
    platform: linux/amd64
    networks: { s3: {} }
    volumes: ["/etc/rehearsal/s3-ca.crt:/etc/rehearsal/s3-ca.crt:ro"]
  ws: *s3
  worker: { <<: *s3, healthcheck: *noop }
  worker-media: { <<: *s3, healthcheck: *noop }
networks:
  ingress:
    name: ${CRM_INGRESS_NETWORK:-shared-ingress}
    external: true
  data:
    ipam:
      config:
        - subnet: ${CRM_DATA_SUBNET:-172.31.252.0/24}
  egress:
    ipam:
      config:
        - subnet: ${CRM_EGRESS_SUBNET:-172.31.253.0/24}
  s3: { name: rehearsal-s3, external: true }
EOF
  chmod 644 "$C/compose.rehearsal.yaml"
  same_as_shared
  systemctl set-environment CRM_COMPOSE_OVERRIDE="$CRM_COMPOSE_OVERRIDE" # para crm-cd-*

  say "fase 0: el operador despliega X a mano (primer despliegue) y corre el backup nocturno"
  git -C /opt/crm checkout -q --detach "$(X)"
  "$P/deploy.sh" /root/release-X.env 2>&1 | tee "$OUT/first-deploy.log"
  "$P/backup/backup.sh" nightly > "$OUT/first-backup.log" 2>&1

  say "agente instalado como en continuous-delivery.md §9, temporizador SIN habilitar"
  install -d -m 0700 "$S"
  install -m 0644 "$P/crm-cd-agent.service" "$P/crm-cd-agent.timer" /etc/systemd/system/
  systemctl daemon-reload
  [ "$(systemctl is-enabled crm-cd-agent.timer 2> /dev/null || true)" = disabled ]
}

same_as_shared() { # el override del ensayo = compose.shared.yaml salvo la red s3 y la CA, servicio por servicio
  docker compose -f "$P/compose.yaml" -f "$P/compose.shared.yaml" --env-file /root/release-X.env config --format json > "$D/shared.json"
  docker compose -f "$P/compose.yaml" -f "$CRM_COMPOSE_OVERRIDE" --env-file /root/release-X.env config --format json > "$D/override.json"
  python3 -I -c 'import json, sys
a, b = (json.load(open(f)) for f in sys.argv[1:])
for name in ("worker", "worker-media", "beat"):
    b["services"][name]["healthcheck"] = a["services"][name]["healthcheck"]
for s in b["services"].values():
    s.pop("platform", None)
    s.get("networks", {}).pop("s3", None)
    vols = [v for v in s.pop("volumes", []) if v.get("target") != "/etc/rehearsal/s3-ca.crt"]
    if vols:
        s["volumes"] = vols
b["networks"].pop("s3")
b.pop("x-noop")
sys.exit(0 if a == b else "el override del ensayo no es compose.shared.yaml")' "$D/shared.json" "$D/override.json"
  rm -f "$D/shared.json" "$D/override.json"
}

# Un ciclo del agente, como lo lanza crm-cd-agent.timer. Su registro, en $OUT/<etiqueta>.log.
cycle() {
  local t
  sleep 1 # el registro del ciclo anterior acaba en un segundo anterior a t
  t=$(real +%s)
  rm -f "$S/preflight-red"
  systemctl start crm-cd-agent.service || true
  journalctl -q -u crm-cd-agent --since "@$t" -o cat > "$OUT/$1.log"
}
scenario() { # <caso> [runs anteriores…]: el registro de un release nuevo en el doble de GitHub
  run=$(($(cat "$D/run" 2> /dev/null || echo 100) + 1))
  echo "$run" > "$D/run"
  python3 -I "$here/github_double.py" scenario "$D" "$1" "$run" "$(X)" "$(Y)" /root/release-Y.env "${@:2}"
}
blocked() { # <caso> <escenario> <motivo esperado en el registro>: no se despliega nada
  scenario "$2"
  cycle "$1"
  local line
  line=$(grep -F -m 1 -- "$3" "$OUT/$1.log" || true)
  if [ -n "$line" ] && [ "$(rev release.env)" = "$(X)" ] && ! grep -q DEPLOYABLE "$OUT/$1.log"; then
    row "$1" "no despliega: $3" "${line//|/\\|}" OK
  else
    row "$1" "no despliega: $3" "$(tail -n 1 "$OUT/$1.log")" FAIL
  fi
}
notice() { # <evento> [paso]: el último aviso recibido por el canal falso
  python3 -I -c 'import json, sys
rows = [json.loads(l)["notice"] for l in open(sys.argv[1])]
hit = [r for r in rows if r["event"] == sys.argv[2] and (len(sys.argv) < 4 or r["step"] == sys.argv[3])]
sys.exit(0 if hit else 1)' "$D/notices.jsonl" "$@"
}

running() { [ "$(systemctl show -p MainPID --value "$1.service")" -gt 0 ]; }
units() {
  say "systemd-run --wait con systemd real: códigos de salida y muerte por señal (#1175)"
  local n rc
  for n in 0 1 2; do
    rc=0
    systemd-run --quiet --collect --unit=rehearsal-exit --wait /bin/sh -c "exit $n" || rc=$?
    row "systemd-run --wait, la unidad sale con $n" "$n" "$rc" "$([ "$rc" = "$n" ] && echo OK || echo FAIL)"
  done
  # Muerte por señal: como lo lanza el agente (Type=simple por omisión) y con Type=oneshot.
  for type in "" oneshot; do
    for how in "main TERM" "main KILL" "stop TERM" "main INT"; do
      rm -f "$D/rc"
      (rc=0; systemd-run --quiet --collect --unit=rehearsal-signal ${type:+-p Type=$type} --wait sleep 300 || rc=$?; echo "$rc" > "$D/rc") &
      until_ok 30 running rehearsal-signal
      if [ "${how% *}" = stop ]; then systemctl stop rehearsal-signal.service; else systemctl kill --kill-whom=main -s "${how#* }" rehearsal-signal.service; fi
      wait
      rc=$(cat "$D/rc")
      row "systemd-run --wait${type:+ -p Type=$type}, $how de una orden sin trap" "distinto de 0" "$rc" \
        "$([ "$rc" != 0 ] && echo OK || echo "HALLAZGO: salida limpia (por eso el agente usa Type=oneshot)")"
    done
  done
  # deploy.sh tiene trap TERM → exit 143: con `systemctl stop` (TERM a todo el grupo) sale con 143.
  rm -f "$D/rc"
  (rc=0; systemd-run --quiet --collect --unit=rehearsal-trap --wait bash -c "trap 'exit 143' TERM; sleep 300 & wait" || rc=$?; echo "$rc" > "$D/rc") &
  until_ok 30 running rehearsal-trap
  systemctl stop rehearsal-trap.service
  wait
  rc=$(cat "$D/rc")
  row "systemd-run --wait, systemctl stop de una orden con el trap TERM de deploy.sh" 143 "$rc" "$([ "$rc" = 143 ] && echo OK || echo FAIL)"
  # Como lo lanza el agente desde F1-20i (waited() de cd_agent.py): un tope de arranque que vence es un fallo.
  rc=0
  systemd-run --quiet --collect --unit=rehearsal-timeout -p Type=oneshot -p TimeoutStartSec=3 --wait sleep 300 || rc=$?
  row "systemd-run --wait -p Type=oneshot -p TimeoutStartSec=3, vence el tope" "distinto de 0" "$rc" "$([ "$rc" != 0 ] && echo OK || echo FAIL)"
  systemd-run --quiet --collect --unit=rehearsal-timeout -p Type=oneshot sleep 1 &
  sleep 0.3
  { systemctl --version | head -n 1; grep PRETTY_NAME /etc/os-release
    echo "Type=oneshot sin tope: $(systemctl show -p TimeoutStartUSec rehearsal-timeout.service)"; } > "$OUT/units.txt"
  wait
}

blocking() {
  say "casos que bloquean: GitHub (verify) y el servidor (cd-preflight.sh)"
  echo "$(Y) $(python3 -I -c 'import sys; sys.path.insert(0, "/opt/crm/.github/scripts"); import release_record as rr
print(rr.fingerprint(rr.release_env(open("/root/release-Y.env").read(), sys.argv[1])))' "$(Y)")" | tr -d '\n' > "$S/attested"
  clock "2026-12-10 11:00" # después del backup nocturno de setup
  blocked "aprobador no autorizado" intruder "'intruder' is not in CD_APPROVERS"
  blocked "autoaprobación" self "triggered this run: self-approval is not valid"
  blocked "huella distinta" fingerprint "fingerprint differs from the recomputed release.env"
  clock "2026-12-10 19:00"
  blocked "fuera de ventana (jueves 19:00 Lima)" ok "preflight: BLOQUEA ventana"
  clock "2026-12-08 10:00"
  blocked "feriado (2026-12-08, martes 10:00 Lima)" ok "preflight: BLOQUEA feriado"
  clock "2026-12-10 11:00"
  echo "2026-12-10 # campaña de la otra aplicación (ensayo)" > "$E/deploy-freeze"
  blocked "congelación (deploy-freeze)" ok "preflight: BLOQUEA congelacion"
  : > "$E/deploy-freeze"
  cp /var/lib/crm-backup/last-success "$D/last-success"
  echo $(($(date -u +%s) - 27 * 3600)) > /var/lib/crm-backup/last-success
  blocked "backup viejo (27 h)" ok "preflight: BLOQUEA backup: el último backup correcto es de hace 27 h"
  cp "$D/last-success" /var/lib/crm-backup/last-success
  docker stop -t 1 rehearsal-neighbor > /dev/null
  blocked "otra aplicación caída" ok "preflight: BLOQUEA vecina"
  docker start rehearsal-neighbor > /dev/null && until_ok 60 curl -fsS https://neighbor.rehearsal.test/
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ensayo: marca puesta como la pondría el vigilante" > "$H"
  blocked "marca de parada (cd-halted)" ok "preflight: BLOQUEA parada"
  local out rc=0
  out=$("$P/deploy.sh" /root/release-Y.env 2>&1) || rc=$?
  row "deploy.sh a mano con la marca" "sale con 1 sin tocar nada" "exit $rc: $(echo "$out" | tail -n 1 | cut -c1-140)" "$([ "$rc" = 1 ] && [ "$(rev release.env)" = "$(X)" ] && echo OK || echo FAIL)"
  "$P/deploy.sh" --resume "ensayo F1-20i: el propietario simulado quita la marca" 2>> "$OUT/resume.log"
  for c in ventana feriado congelacion backup vecina parada; do
    if notice bloqueado "$c"; then row "aviso bloqueado ($c)" "un aviso" recibido OK; else row "aviso bloqueado ($c)" "un aviso" ninguno FAIL; fi
  done
}

agent_bg() { # un ciclo en segundo plano: despliega y observa 30 min
  rm -f "$S/preflight-red"
  sleep 1
  date +%s > "$D/since"
  real +%s > "$D/since.real"
  (systemctl start crm-cd-agent.service || true) &
}
journal() { journalctl -q -u crm-cd-agent --since "@$(cat "$D/since.real")" -o cat; }
rollback() {
  say "vuelta atrás de clase A: release Y aprobado, desplegado, y un contenedor se reinicia durante la observación"
  local before n=1800
  before=$(grep -c "DESPLIEGUE OK" /var/lib/crm-deploy/deploy.log || true)
  scenario ok
  agent_bg
  until [ "$(grep -c "DESPLIEGUE OK" /var/lib/crm-deploy/deploy.log || true)" -gt "$before" ]; do
    n=$((n - 1)) && [ "$n" -gt 0 ] || break
    sleep 1
  done
  sleep 45 # la primera sonda fija los reinicios de partida
  kill -KILL "$(docker inspect -f '{{.State.Pid}}' crm-backend-1)" # sale sin `docker stop`: la política lo reinicia
  wait
  journal > "$OUT/rollback.log"
  journalctl -q -u crm-cd-deploy -u crm-cd-rollback -u crm-cd-watch --since "@$(cat "$D/since.real")" -o cat > "$OUT/rollback-units.log"
  local ok=FAIL
  if grep -q "rollback OK" "$OUT/rollback.log" && [ "$(rev release.env)" = "$(X)" ] && [ "$(rev release.env.previous)" = "$(Y)" ] &&
    [ -e "$H" ] && notice inicio && notice despliegue-ok && notice vuelta-atras; then ok=OK; fi
  row "vuelta atrás de clase A (reinicio en la observación)" "rollback a X, marca y aviso vuelta-atras" \
    "$(grep -E 'LINE STOPPED|observation:' "$OUT/rollback.log" | tail -n 1 | cut -c1-160); release.env=$(rev release.env | cut -c1-8)" "$ok"
  "$P/deploy.sh" --resume "ensayo F1-20i: propietario simulado, tras la vuelta atras" 2>> "$OUT/resume.log"
}

stop() {
  say "marca de parada a mitad: la otra aplicación cae durante deploy.sh (vigilante → cd-halted → deploy.sh para)"
  local before n=900
  before=$(grep -c "pull OK" /var/lib/crm-deploy/deploy.log || true)
  scenario ok
  agent_bg
  until [ "$(grep -c "pull OK" /var/lib/crm-deploy/deploy.log || true)" -gt "$before" ]; do
    n=$((n - 1)) && [ "$n" -gt 0 ] || break
    sleep 1
  done
  docker stop -t 1 rehearsal-neighbor > /dev/null
  wait
  journal > "$OUT/stop.log"
  journalctl -q -u crm-cd-deploy -u crm-cd-watch --since "@$(cat "$D/since.real")" -o cat > "$OUT/stop-units.log"
  docker start rehearsal-neighbor > /dev/null && until_ok 60 curl -fsS https://neighbor.rehearsal.test/
  local ok=FAIL
  if grep -q "LINE STOPPED (deploy.sh): deploy.sh exit [12]" "$OUT/stop.log" && [ "$(rev release.env)" = "$(X)" ] && [ -e "$H" ] && notice fallo; then ok=OK; fi
  row "otra aplicación cae durante deploy.sh" "vigilante pone la marca, deploy.sh para, sigue X" \
    "$(grep -m 1 PARADA "$OUT/stop-units.log" | cut -c1-120); $(head -n 1 "$H" | cut -c1-80)" "$ok"
  "$P/deploy.sh" --resume "ensayo F1-20i: propietario simulado, tras la caida de la otra aplicacion" 2>> "$OUT/resume.log"
}

happy() {
  say "camino feliz: release Y aprobado → agente → deploy.sh → 30 min de observación (con el registro ya ejecutado del caso anterior)"
  scenario ok "$(cat "$D/run")"
  agent_bg
  wait
  journal > "$OUT/happy.log"
  journalctl -q -u crm-cd-deploy -u crm-cd-watch --since "@$(cat "$D/since.real")" -o cat > "$OUT/happy-units.log"
  local ok=FAIL
  if grep -q "observation OK" "$OUT/happy.log" && grep -q "already executed" "$OUT/happy.log" && [ "$(rev release.env)" = "$(Y)" ] &&
    [ "$(rev release.env.previous)" = "$(X)" ] && [ ! -e "$H" ]; then ok=OK; fi
  row "camino feliz" "DEPLOY OK, 30 min sin superar el umbral, release.env=Y" \
    "$(grep -E 'DEPLOYABLE|observation OK' "$OUT/happy.log" | tr '\n' ' ' | cut -c1-170)" "$ok"
}

evidence() {
  say "evidencia: el token solo fue a api.github.com y nada salió hacia GitHub real"
  local got
  if got=$(python3 -I -c 'import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
leak = [r for r in rows if r["host"] != "api.github.com" and r["token"] != "absent"]
bad = [r for r in rows if r["token"] == "other"]
print(f"{len(rows)} peticiones; con token fuera de api.github.com: {len(leak)}; con otro token: {len(bad)}")
sys.exit(1 if leak or bad else 0)' "$D/requests.jsonl"); then row token "solo en api.github.com" "$got" OK; else row token "solo en api.github.com" "$got" FAIL; fi
  getent hosts api.github.com git.rehearsal.test >> "$OUT/evidence.txt"
  cp "$D/notices.jsonl" "$D/requests.jsonl" /var/lib/crm-deploy/deploy.log "$OUT/"
  cp "$S/consumed" "$OUT/consumed.txt"
  docker ps -a --format '{{.Names}} {{.Status}}' | sort > "$OUT/containers.txt"
}

"$@"
