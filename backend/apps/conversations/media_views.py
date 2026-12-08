"""MEDIA-12 (C8 de ADR-054, D-MEDIA-07): el contador por organización de URLs firmadas de medios.

Cuenta URLs emitidas, no vistas únicas: el reproductor pide otra al caducar (60 s) y recargar
cuenta otra vez. `count` lo sube una vez por URL, ya pasados el permiso, el alcance y el estado (la
vista lo llama justo antes de responder), en la transacción de la petición: si la petición se
deshace, no cuenta. Falla cerrado: si no se pudo contar, no se sirve la URL (500).

Una lectura de medios no espera a otra: suma en una fila del día y la clase que nadie tenga
bloqueada (`SKIP LOCKED`) y, si no hay ninguna libre, abre otra (sin clave única: dos `INSERT` no
se esperan; la FK sí puede esperar a quien bloquee la fila de la organización). El total es la
suma. El día lo pone la base (zona de la organización y su reloj), no quien inserta: si la
organización mueve su zona hacia el oeste, las filas más nuevas pueden llevar un día posterior al
«hoy» nuevo y la lectura no las muestra hasta que la fecha las alcanza. Que cada fila nueva sea una
URL emitida solo lo garantiza esta aplicación: `crm_app` puede insertar filas. Sin ids de
mensaje, contacto ni persona, ninguna fila de auditoría ni línea de log.
"""

import datetime as dt
from typing import Any

from django.db import connections
from django.db.models import Sum

from apps.conversations.models import MediaView
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope

WINDOW = 30  # días que se leen, hoy incluido
TODAY = "SELECT public.media_views_today()"
COUNT = """
WITH today AS MATERIALIZED (SELECT public.media_views_today() AS day),
slot AS (
  SELECT v.id FROM media_views v JOIN today t ON v.day = t.day
  WHERE v.organization_id = app_current_tenant() AND v.kind = %(kind)s
  LIMIT 1 FOR UPDATE OF v SKIP LOCKED
),
bumped AS (
  UPDATE media_views v SET issued = v.issued + 1 FROM slot WHERE v.id = slot.id RETURNING v.id
),
added AS (
  INSERT INTO media_views (organization_id, kind)
  SELECT app_current_tenant(), %(kind)s WHERE NOT EXISTS (SELECT 1 FROM bumped) RETURNING id
)
SELECT (SELECT count(*) FROM bumped) + (SELECT count(*) FROM added)
"""


class NotCounted(RuntimeError):
    """La URL no se contó: la vista no la sirve (C8 es condición para servirla)."""


def count(tenant: TenantContext, kind: str) -> None:
    """Una URL firmada más de la clase `kind` hoy, en la organización del contexto."""
    with connections[require_scope(tenant)].cursor() as cursor:
        cursor.execute(COUNT, {"kind": kind})
        row = cursor.fetchone()
    if row is None or row[0] != 1:
        raise NotCounted("media_views: no se contó")


def daily(tenant: TenantContext) -> list[dict[str, Any]]:
    """Las URLs de los últimos `WINDOW` días por día y clase, de la más reciente a la antigua."""
    alias = require_scope(tenant)
    with connections[alias].cursor() as cursor:
        cursor.execute(TODAY)
        (today,) = cursor.fetchone()
    since = today - dt.timedelta(days=WINDOW - 1)
    rows = MediaView.objects.using(alias).filter(day__gte=since, day__lte=today)
    rows = rows.values("day", "kind")
    return list(rows.annotate(urls_issued=Sum("issued")).order_by("-day", "kind"))
