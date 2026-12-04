#!/usr/bin/env bash
# Ensayo de punta a punta de la fase 1 de entrega continua (F1-20i, ADR-048) en un contenedor LOCAL con
# systemd real. Nunca toca un servidor, producción, GitHub (lo sustituye github_double.py) ni la otra
# aplicación. Pasos: rehearse.sh. Dura más de 1 h: la observación del camino feliz son 30 min de verdad.
# Uso: bash infra/rehearsal/cd-phase-1/run.sh [paso…]   (por omisión: todos, en orden)
#   REHEARSAL_ID   prefijo de lo que crea (crm-cd-rehearsal): la imagen $id-host, el contenedor $id y los
#                  volúmenes $id-docker y $id-containerd (el Docker de dentro con las imágenes del CRM). Los borra al salir,
#                  salvo REHEARSAL_KEEP=1. Nada más fuera de esos nombres.
#   REHEARSAL_OUT  dónde deja la evidencia (por omisión, un directorio temporal nuevo).
# Necesita Docker con contenedores privilegiados (systemd y Docker dentro) y, en arm64, la emulación amd64
# de Docker Desktop: las imágenes del CRM en GHCR solo son amd64.
set -euo pipefail
# Nunca en un servidor del CRM ni contra un Docker remoto (DOCKER_HOST o un contexto ssh/tcp): el contenedor es
# privilegiado y su núcleo es el del anfitrión.
if [ -e /etc/crm ] || [ -e /var/lib/crm-deploy ] || [ -n "${DOCKER_HOST:-}" ] ||
  [[ $(docker context inspect --format '{{.Endpoints.docker.Host}}' 2> /dev/null) != unix://* ]]; then
  echo "run.sh: este equipo parece un servidor del CRM (/etc/crm o /var/lib/crm-deploy), o el Docker no es local. No hago nada." >&2
  exit 1
fi
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)
id=${REHEARSAL_ID:-crm-cd-rehearsal}
out=${REHEARSAL_OUT:-$(mktemp -d)}
steps=${*:-setup units blocking rollback stop happy evidence}
mkdir -p "$out"

cleanup() {
  docker cp "$id:/var/log/rehearsal/." "$out/" > /dev/null 2>&1 || true
  [ "${REHEARSAL_KEEP:-}" = 1 ] && return
  docker rm -f "$id" > /dev/null 2>&1 || true
  docker volume rm "$id-docker" "$id-containerd" > /dev/null 2>&1 || true
  docker image rm "$id-host" > /dev/null 2>&1 || true
}
trap cleanup EXIT

# Memoria fija para el contenedor (como lxcfs): /proc/meminfo sería la de la VM de Docker del portátil, con
# otras cargas. El umbral de memoria de cd-preflight.sh lo prueba test-cd-preflight.sh, no este ensayo.
printf '%s\n' "MemTotal: 16777216 kB" "MemFree: 8388608 kB" "MemAvailable: 8388608 kB" "Buffers: 0 kB" \
  "Cached: 0 kB" "SwapTotal: 0 kB" "SwapFree: 0 kB" > "$out/meminfo"

docker build -q -t "$id-host" "$here" > /dev/null
if ! docker inspect "$id" > /dev/null 2>&1; then
  hosts=()
  for h in api.github.com git.rehearsal.test blob.rehearsal.test notify.rehearsal.test; do hosts+=(--add-host "$h:127.0.0.2"); done
  for h in crm.rehearsal.test neighbor.rehearsal.test; do hosts+=(--add-host "$h:127.0.0.1"); done
  docker run -d --name "$id" --hostname crm-rehearsal --privileged --cgroupns=private \
    --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:exec -v "$id-docker:/var/lib/docker" -v "$id-containerd:/var/lib/containerd" \
    -v "$out/meminfo:/proc/meminfo:ro" "${hosts[@]}" "$id-host" > /dev/null
  git -C "$repo" ls-files -z --cached --others --exclude-standard |
    (cd "$repo" && COPYFILE_DISABLE=1 tar --no-xattrs --null -T - -cf -) | docker exec -i "$id" tar -C /srv/src -xf -
fi
for _ in $(seq 120); do
  case $(docker exec "$id" systemctl is-system-running 2> /dev/null || true) in running | degraded) break ;; esac
  sleep 1
done
for step in $steps; do
  echo "### $step"
  docker exec "$id" bash /srv/src/infra/rehearsal/cd-phase-1/rehearse.sh "$step"
done
docker exec "$id" cat /var/log/rehearsal/results.md
echo "evidencia: $out"
