"""F7-13d5 (#1351; ADR-032 §7, §9): los pendientes de la libreta y del historial.

- `webhook_ingress_mark` (de la `0073`): un contacto de la libreta que espera al historial
  (`HISTORY_WAIT`, solo la clase `contact_sync`) ya no deja fila en `webhook_failures`: no es un
  fallo. Sigue gastando su intento y esperando como hasta ahora (30 s, 2, 10 y 60 min, 6 h…), así
  que la espera queda acotada por `contacts_sync.WAIT_ATTEMPTS`; otro ítem con ese motivo es un
  fallo normal.

Solo cambia el cuerpo de una función (un superconjunto de lo que escribe la imagen anterior, que no
usa ese motivo): la imagen anterior sigue igual sobre el esquema nuevo. Volver atrás deja el cuerpo
de la `0073`.
"""

from importlib import import_module

from django.db import migrations

LOCK = "SET LOCAL lock_timeout = '5s'"
_0073 = import_module("apps.conversations.migrations.0073_coexistence_ingress")
DEFERRED = _0073.DEFERRED
WAITING = (
    "coalesce(p_reason = 'HISTORY_WAIT' AND (SELECT k.kind FROM public.webhook_ingress k"
    " WHERE k.id = p_id) = 'contact_sync', false)"
)
ROW = f"    IF v_status IS NOT NULL AND NOT ({DEFERRED}) THEN"


def quiet(body: str) -> str:
    return _0073._swap(  # type: ignore[no-any-return]
        body, ROW, f"    IF v_status IS NOT NULL AND NOT ({DEFERRED} OR {WAITING}) THEN"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0083_channel_accounts_waba_owner"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        _0073.Replace(_0073._op("0073_coexistence_ingress", "webhook_ingress_mark"), quiet),
        migrations.RunSQL(migrations.RunSQL.noop, LOCK),  # hacia atrás corre primero
    ]
