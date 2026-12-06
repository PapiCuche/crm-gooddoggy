"""F7-13d3 (ADR-032, revisión de #1323): el WABA de una cuenta viva de WhatsApp es de **una**
organización, sea cual sea su modo. `channel_accounts_coex_waba_owner_ex` (`0072`) solo comparaba
cuentas `COEXISTENCE`: una `CLOUD_API` en la organización B y una `COEXISTENCE` en la A (o dos
`CLOUD_API`) podían compartir WABA. `channel_accounts_waba_owner_ex` compara toda cuenta viva de
WhatsApp y la sustituye, en la misma transacción. Una restricción no pasa por la RLS: protege
aunque quien escribe no vea la fila de la otra organización. En la misma organización, `CLOUD_API`
y `COEXISTENCE` de un WABA conviven; una cuenta borrada no cuenta.

Una `EXCLUDE` no admite `NOT VALID`: si ya hubiera un WABA vivo en dos organizaciones, la migración
se niega antes de crearla y dice **cuántos**, sin ids; se desconecta una cuenta de cada par y se
repite. Nunca borra nada. Necesita BYPASSRLS (crm_migrator), como la `0049`. Antes de contar toma
de una vez el bloqueo que pide la `EXCLUDE` (`ACCESS EXCLUSIVE`), también hacia atrás: subirlo
después desde uno menor podía chocar en un deadlock con una transacción de la imagen anterior que ya
leyó la tabla. `lock_timeout` de 5 s en los dos sentidos.
`btree_gist` ya está (`0049`).

Imagen anterior sobre el esquema nuevo (ADR-033 §7): toda escritura suya sigue valiendo salvo la
del hueco (un WABA en dos organizaciones), que falla con `IntegrityError`. Hacia atrás vuelve la
restricción de la `0072`, más débil: siempre se puede crear.
"""

from typing import Any

import django.contrib.postgres.constraints
from django.db import migrations, models

LOCK = "SET LOCAL lock_timeout = '5s'"
TAKE = "LOCK TABLE public.channel_accounts IN ACCESS EXCLUSIVE MODE"  # el que pide la `EXCLUDE`
SHARED = """
SELECT count(DISTINCT a.external_parent_id) FROM public.channel_accounts a
WHERE a.deleted_at IS NULL AND a.platform = 'WHATSAPP' AND EXISTS (
    SELECT 1 FROM public.channel_accounts b
    WHERE b.deleted_at IS NULL AND b.platform = 'WHATSAPP'
      AND b.external_parent_id = a.external_parent_id AND b.organization_id <> a.organization_id
)"""


def refuse_shared_wabas(cursor: Any) -> None:
    """Se niega si un WABA vivo ya es de dos organizaciones; solo dice cuántos."""
    cursor.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
    if not cursor.fetchone()[0]:
        raise RuntimeError(
            "conversations 0083: run as crm_migrator with BYPASSRLS (RLS hides rows)"
        )
    # nadie conecta otro número hasta que exista la `EXCLUDE`: lo contado no cambia por detrás
    cursor.execute(TAKE)
    cursor.execute(SHARED)
    count = cursor.fetchone()[0]
    if count:
        raise RuntimeError(
            f"conversations 0083: {count} WABA(s) connected in more than one organization;"
            " list them with the read-only query SHARED of this migration (as crm_migrator),"
            " disconnect the accounts of all but one organization and migrate again"
        )


def _check(apps: Any, schema_editor: Any) -> None:
    with schema_editor.connection.cursor() as cursor:
        refuse_shared_wabas(cursor)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0082_coexistence_sync_requests"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        migrations.RunPython(_check, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="channelaccount",
            name="channel_accounts_coex_waba_owner_ex",
        ),
        migrations.AddConstraint(
            model_name="channelaccount",
            constraint=django.contrib.postgres.constraints.ExclusionConstraint(
                condition=models.Q(("deleted_at__isnull", True), ("platform", "WHATSAPP")),
                expressions=[("external_parent_id", "="), ("organization_id", "<>")],
                name="channel_accounts_waba_owner_ex",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, [LOCK, TAKE]),  # hacia atrás corre primero
    ]
