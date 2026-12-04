# Anfitrión del ensayo de F1-20i: Ubuntu 24.04 (como el servidor) con systemd de verdad como PID 1 y su
# propio Docker dentro. Solo para run.sh; no es una imagen del producto y nada la publica.
# binfmt_misc y parte de /proc/sys son del núcleo, compartidos con todo el anfitrión: systemd-binfmt vacía binfmt_misc
# al arrancar y al parar (la emulación de otras arquitecturas de TODOS los contenedores del anfitrión) y
# systemd-sysctl escribiría /proc/sys. Por eso van enmascarados.
FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
RUN apt-get update -q \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
      systemd systemd-sysv dbus docker.io docker-compose-v2 git python3 curl ca-certificates age rclone \
      faketime openssl util-linux procps iproute2 \
 && rm -rf /var/lib/apt/lists/* \
 && systemctl mask systemd-logind.service getty.target console-getty.service systemd-resolved.service \
      systemd-binfmt.service proc-sys-fs-binfmt_misc.automount proc-sys-fs-binfmt_misc.mount systemd-sysctl.service \
 && systemctl enable docker.service \
 && mkdir -p /etc/docker /srv/src \
 && echo "anfitrión del ensayo de F1-20i: rehearse.sh solo corre si existe este archivo" > /etc/crm-rehearsal-host \
 && printf '{"bip": "10.213.0.1/24", "default-address-pools": [{"base": "10.214.0.0/16", "size": 24}]}\n' > /etc/docker/daemon.json
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
