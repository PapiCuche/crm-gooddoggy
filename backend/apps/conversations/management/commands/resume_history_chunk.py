"""`manage.py resume_history_chunk <id> --reason "…"`: retomar un trozo `DEAD` del historial.

F7-13j3 (#1366).

Solo un ítem `history` en `DEAD` y con su payload vuelve a la cola (`FAILED`, 0 intentos, ya): la
siguiente pasada del historial lo importa con las mismas reglas (la puerta de E2 de D-COEX-02, el
consentimiento, sin repetir lo ya escrito). Cualquier otro id se rechaza con el mismo mensaje, sin
cambiar nada. Cada intento deja una fila en la auditoría de plataforma (ADR-013) con el id, los
intentos que tenía, el operador y el motivo, en la misma transacción: sin registro, no se retoma.
Nunca el payload, ni en la salida, ni en el registro, ni en la auditoría.
"""

import getpass
from argparse import ArgumentParser
from typing import Any
from uuid import UUID

from django.core.management.base import CommandError
from django.db import transaction

from apps.audit import platform
from apps.audit.services import Entity, Result
from apps.conversations import ingress
from core.observability.logging import get_logger
from core.redaction import mask_emails
from core.tenancy.commands import PlatformCommand

logger = get_logger(__name__)
ACTION = "conversations.history_chunk.resumed"
REFUSED = "No hay un trozo del historial DEAD con su payload con ese id: nada cambió."
REASON_MAX, OPERATOR_MAX = 200, 64
HELP_REASON = (
    "Motivo (se registra en la auditoría). Sin datos de clientes: ni teléfonos, ni nombres,"
    " ni mensajes"
)


def _id(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


class Command(PlatformCommand):
    help = "Retoma un trozo del historial DEAD (lo devuelve a la cola con 0 intentos)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        # El `--reason` de `PlatformCommand`, con su aviso: queda en la auditoría de plataforma.
        parser.add_argument("--reason", required=True, help=HELP_REASON)
        parser.add_argument("ingress_id", help="Id del ítem de la ingesta (webhook_ingress)")

    def handle_platform(self, **options: Any) -> None:
        reason = str(options["reason"]).strip()
        if not reason or len(reason) > REASON_MAX or not reason.isprintable():
            raise CommandError(
                f"--reason: una línea de 1 a {REASON_MAX} caracteres, sin datos de clientes"
            )
        item_id = _id(str(options["ingress_id"]))
        trail = {"operator": mask_emails(getpass.getuser())[:OPERATOR_MAX], "reason": reason}
        with transaction.atomic():
            previous = None if item_id is None else ingress.resume_history(item_id)
            platform.record(
                ACTION,
                actor_type=platform.Actor.SYSTEM,
                entity=None if item_id is None else Entity("webhook_ingress", item_id),
                metadata=trail | {"previous_attempts": previous},
                result=Result.DENIED if previous is None else Result.SUCCESS,
            )
        if previous is None:
            logger.warning("meta.webhook.history_chunk_resume_refused")
            raise CommandError(REFUSED)
        logger.info("meta.webhook.history_chunk_resumed", ingress_id=str(item_id),
                    previous_attempts=previous)  # fmt: skip
        self.stdout.write(f"Trozo {item_id} retomado: {previous} intentos a 0.")
