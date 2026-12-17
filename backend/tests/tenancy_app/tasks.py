from typing import Any
from uuid import uuid4

from django.db import connection

from apps.inventory import stock
from core.observability.logging import get_logger
from core.observability.reporting import safe_ids
from core.outbox import subscribe
from core.outbox.models import OutboxEvent
from core.tenancy.celery import platform_task, tenant_task
from core.tenancy.context import require
from tests.tenancy_app.models import Widget


@tenant_task(name="tenancy_app.visible_widgets")
def visible_widgets() -> list[str]:
    return [str(i) for i in Widget.objects.values_list("id", flat=True)]


@tenant_task(name="tenancy_app.bound_probe", bind=True)
def bound_probe(task: Any, widget_ref: str) -> str:
    """Una tarea de tenant con `bind=True`: recibe la tarea como primer argumento."""
    return f"{task.name}:{widget_ref}"


@tenant_task(name="tenancy_app.stock_actor")
def stock_actor() -> list[str | None]:
    """Quién mueve stock desde una tarea (F3-39b): `stock.actor` con el contexto de la tarea."""
    who, user = stock.actor(require())
    return [who, str(user) if user else None]


PINGS: list[str] = []  # ejecuciones reales del cuerpo de platform_ping


@platform_task(name="tenancy_app.platform_ping")
def platform_ping() -> str:
    PINGS.append("ok")
    return "ok"


@platform_task(name="tenancy_app.count_without_tenant")
def count_without_tenant() -> int:
    return Widget.objects.count()  # sin tenant: TenantContextMissing


PROBES: list[tuple[str, str | None, bool]] = []  # (tenant, correlation_id, ¿ve el evento?)


@subscribe("test.widget.created")
@tenant_task(name="tenancy_app.outbox_probe")
def outbox_probe(event_id: str) -> None:
    ctx = require()
    get_logger("tests.probe").info("probe.ran")
    visible = OutboxEvent.objects.filter(id=event_id).exists()
    PROBES.append((str(ctx.organization_id), ctx.correlation_id, visible))


@platform_task(name="tenancy_app.log_probe")
def log_probe() -> None:
    get_logger("tests.probe").info("probe.ran")


FAILURES: list[dict[str, str]] = []  # safe_ids() vistos durante la tarea que falla


@tenant_task(name="tenancy_app.failing_probe")
def failing_probe() -> None:
    FAILURES.append(safe_ids())
    raise RuntimeError("fallo del handler")


DUPLICATED: list[str] = []  # el `external_message_id` que choca (F7-13d15): nunca un argumento


@tenant_task(name="tenancy_app.duplicate_external_id")
def duplicate_external_id() -> None:
    """Una violación de unicidad con las columnas de `messages_external_uq` sobre una tabla
    temporal sin RLS: su `DETAIL` lleva el valor, como en un contexto sin RLS (superusuario,
    `crm_migrator`, una tabla sin RLS). En `messages`, con `crm_app`, PostgreSQL no lo pone."""
    account = uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE probe_messages (organization_id uuid, channel_account_id uuid,"
            " external_message_id text) ON COMMIT DROP"
        )
        cursor.execute(
            "CREATE UNIQUE INDEX probe_external_uq ON probe_messages"
            " (organization_id, channel_account_id, external_message_id)"
        )
        for _ in range(2):
            cursor.execute(
                "INSERT INTO probe_messages VALUES (%s, %s, %s)",
                [require().organization_id, account, DUPLICATED[0]],
            )
