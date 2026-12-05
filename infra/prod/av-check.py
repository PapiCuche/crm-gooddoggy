"""F7b-TT-D3 (ADR-008, F7-15c): el aislamiento del antivirus en un `docker compose config --format json`.

Un clamd comprometido por un archivo no alcanza nada: solo está en `av` (interna), donde solo está
además el relay; backend y worker-media llegan a él solo por el relay, en `av-client` (interna);
freshclam tiene su propia salida y nada más. Sin puertos, sin secretos, con límites y healthchecks
reales, y nadie depende de ellos. Lo llama validate.sh con el compose de cada modo del servidor.
Uso: python3 infra/prod/av-check.py <config.json>
"""

import ipaddress
import json
import sys

AV = ("clamd", "clamd-relay", "freshclam")
# `config` incluye en `environment` lo de cada env_file: así un env_file con secretos también se ve.
ENV_ALLOWED = {"clamd": set(), "clamd-relay": set(), "freshclam": {"CLAMAV_NO_CLAMD"}}
FORBIDDEN = ("privileged", "cap_add", "pid", "ipc", "devices", "network_mode", "userns_mode", "volumes_from")
config = json.load(open(sys.argv[1]))
services, networks = config["services"], config["networks"]
members: dict[str, set[str]] = {}
for name, svc in services.items():
    for net in svc.get("networks") or {}:
        members.setdefault(net, set()).add(name)
assert members.get("av") == {"clamd", "clamd-relay"}, f"av: {members.get('av')}"
assert members.get("av-client") == {"clamd-relay", "backend", "worker-media"}, f"av-client: {members.get('av-client')}"
assert members.get("av-egress") == {"freshclam"}, f"av-egress: {members.get('av-egress')}"
assert set(services["clamd"]["networks"]) == {"av"}, "clamd: en otra red además de av"
assert set(services["freshclam"]["networks"]) == {"av-egress"}, "freshclam: en otra red además de av-egress"
for net in ("av", "av-client"):
    assert networks[net].get("internal") is True, f"{net}: no es interna"
    assert not networks[net].get("external"), f"{net}: externa"
assert not networks["av-egress"].get("internal"), "av-egress: freshclam necesita salida"
# Cada red del proyecto es suya (`crm_<clave>`): ninguna apunta a una red ajena ni dos a la misma.
names = [net["name"] for key, net in networks.items() if not net.get("external")]
for key, net in networks.items():
    if not net.get("external"):
        assert net["name"] == f"crm_{key}", f"{key}: se llama {net['name']}"
assert len(names) == len(set(names)), f"redes con el mismo nombre: {names}"
subnets = [(key, ipaddress.ip_network(c["subnet"])) for key, net in networks.items()
           for c in (net.get("ipam") or {}).get("config") or [] if c.get("subnet")]
for i, (a, x) in enumerate(subnets):  # las subredes fijas no se solapan entre sí
    for b, y in subnets[i + 1 :]:
        assert not x.overlaps(y), f"{a} y {b} se solapan ({x}, {y})"

for name in AV:
    svc = services[name]
    assert not svc.get("ports") and not svc.get("expose"), f"{name}: publica puertos"
    assert not svc.get("env_file") and not svc.get("depends_on"), f"{name}: recibe un env_file o depende de algo"
    extra = set(svc.get("environment") or {}) - ENV_ALLOWED[name]
    assert not extra, f"{name}: recibe {sorted(extra)}"
    assert "no-new-privileges:true" in svc.get("security_opt", []), f"{name}: sin no-new-privileges"
    assert not [k for k in FORBIDDEN if svc.get(k)], f"{name}: {[k for k in FORBIDDEN if svc.get(k)]}"
    assert float(svc.get("cpus") or 0) > 0, f"{name}: sin límite de CPU"
    check = svc.get("healthcheck") or {}
    assert not check.get("disable") and (check.get("test") or ["NONE"])[0] in ("CMD", "CMD-SHELL"), f"{name}: sin healthcheck"
    assert svc.get("restart") == "unless-stopped", f"{name}: no se reinicia"
for name, svc in services.items():  # sin antivirus los medios fallan cerrados; el resto del CRM no espera
    assert not set(svc.get("depends_on") or {}) & set(AV), f"{name}: depende del antivirus"

relay = services["clamd-relay"]
assert relay["command"][-1] == "TCP:clamd:3310", "clamd-relay: reenvía a otro sitio"
assert relay.get("read_only") and relay.get("cap_drop") == ["ALL"] and relay.get("user") == "65534:65534", "clamd-relay: privilegios"
assert "TCP:127.0.0.1:3310" in " ".join(relay["healthcheck"]["test"]), "clamd-relay: la sonda no pasa por el relay"
volumes = {v["target"]: v for v in services["clamd"].get("volumes", [])}
assert set(volumes) == {"/var/lib/clamav", "/etc/clamav/clamd.conf"}, f"clamd: monta {sorted(volumes)}"
assert not services["clamd-relay"].get("volumes"), "clamd-relay: monta algo"
assert (services["freshclam"].get("entrypoint") or [""])[0] == "freshclam", "freshclam: sin reinicio si el proceso sale"
assert (services["clamd"].get("entrypoint") or [""])[0] == "clamd", "clamd: el /init de la imagen (chown del volumen)"
assert volumes["/var/lib/clamav"].get("read_only") is True, "clamd: escribe en el volumen de firmas"
assert volumes["/etc/clamav/clamd.conf"]["source"].endswith("/infra/prod/clamav/clamd.conf"), "clamd: otro clamd.conf"
assert volumes["/etc/clamav/clamd.conf"].get("read_only") is True, "clamd: clamd.conf escribible"
assert not [v for v in services["freshclam"].get("volumes", []) if v["target"] != "/var/lib/clamav"], "freshclam: otro montaje"
for name, svc in services.items():
    address = (svc.get("environment") or {}).get("CLAMD_ADDRESS")
    want = "clamd-relay:3310" if name in ("backend", "worker-media") else None
    assert address == want, f"{name}: CLAMD_ADDRESS={address!r}"
print(f"infra/prod: antivirus aislado ({sys.argv[1].rsplit('/', 1)[-1]})")
