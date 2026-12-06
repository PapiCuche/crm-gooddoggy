"""F7-13d6 (#1364; ADR-032 §2, §7, §8, decisiones del propietario del 2026-12-06): los plazos que
cierran las dos sincronizaciones de una sola vez fuera de la comprobación de salud.

- `channel_accounts_{contacts,history}_sync_guard` (de la `0082`): el cuerpo de las dos funciones
  **solo añade** el paso `IN_PROGRESS` → `EXPIRED` (una importación que Meta dejó a medias se
  cierra). Los disparadores, quién y cuándo, y el resto de pasos no cambian.
- `channel_accounts_sync_due(p_wait, p_run, p_limit)` (nueva, `SECURITY DEFINER`, ADR-002 §3.3):
  solo ids (organización y cuenta) de las cuentas vivas de WhatsApp en coexistencia con una
  sincronización vencida: `REQUESTED` desde hace más de `p_wait` o `IN_PROGRESS` desde hace más de
  `p_run`, contados desde la petición (o el alta, si no consta), hasta 500 filas, las más antiguas
  primero. Los plazos los da la tarea desde los ajustes, que el arranque ya valida; el mínimo de un
  día dentro de la función es solo una defensa (un plazo nulo o de cero no lista todas las cuentas
  con una sincronización abierta), no el comportamiento.

Desplegar y volver atrás (ADR-033 §7): solo se ensancha la guardia (todo lo que escribe la imagen
anterior sigue valiendo) y se añade una función que la imagen anterior no llama. Hacia atrás vuelven
los cuerpos exactos de la `0082` (una cuenta ya cerrada desde `IN_PROGRESS` sigue `EXPIRED`, que es
final en las dos versiones) y se quita la función. `lock_timeout` de 5 s.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import SecurityDefinerFunction

LOCK = "SET LOCAL lock_timeout = '5s'"
_0082 = import_module("apps.conversations.migrations.0082_coexistence_sync_requests")
STEP = ", ('IN_PROGRESS', 'EXPIRED')"


def body(kind: str, steps: str) -> str:
    """Solo el `CREATE OR REPLACE FUNCTION` de la guardia de la `0082` (sin sus disparadores)."""
    return _0082.GUARD.format(k=kind, steps=steps).split("REVOKE ALL")[0]


FORWARD = [LOCK, *(body(k, _0082.STEPS[k] + STEP) for k in ("contacts", "history"))]
BACKWARD = [LOCK, *(body(k, _0082.STEPS[k]) for k in ("contacts", "history"))]
DISCOVER = (
    "SELECT a.organization_id, a.id FROM public.channel_accounts a, (SELECT"
    " statement_timestamp() - greatest(p_wait, interval '1 day') AS waited,"
    " statement_timestamp() - greatest(p_run, interval '1 day') AS stalled) d "
    "WHERE a.platform = 'WHATSAPP' AND a.connection_mode = 'COEXISTENCE' "
    "AND a.deleted_at IS NULL AND ("
    "(a.contacts_sync_state = 'REQUESTED' AND coalesce(a.contacts_sync_requested_at,"
    " a.coexistence_onboarded_at) < d.waited) "
    "OR (a.contacts_sync_state = 'IN_PROGRESS' AND coalesce(a.contacts_sync_requested_at,"
    " a.coexistence_onboarded_at) < d.stalled) "
    "OR (a.history_sync_state = 'REQUESTED' AND coalesce(a.history_sync_requested_at,"
    " a.coexistence_onboarded_at) < d.waited) "
    "OR (a.history_sync_state = 'IN_PROGRESS' AND coalesce(a.history_sync_requested_at,"
    " a.coexistence_onboarded_at) < d.stalled)) "
    "ORDER BY a.coexistence_onboarded_at, a.id "
    "LIMIT greatest(0, least(coalesce(p_limit, 0), 500))"
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0087_validate_history_queue_and_guards"),
    ]

    operations = [
        migrations.RunSQL(FORWARD, BACKWARD),
        SecurityDefinerFunction(
            "channel_accounts_sync_due",
            arguments="p_wait interval, p_run interval, p_limit integer",
            argtypes="interval, interval, integer",
            returns="TABLE (org uuid, account uuid)",
            body=DISCOVER,
            search_path="pg_catalog, public, pg_temp",
        ),
    ]
