"""F7-13i (ADR-032 §7, D-COEX-03): el estado de la libreta del teléfono de la coexistencia.

- `channel_accounts.contacts_sync_state` (`NOT_REQUESTED` por omisión, también en la base), como lo
  describe #1322; `channel_accounts_contacts_ck`: los seis estados, y fuera de `COEXISTENCE` solo
  `NOT_REQUESTED`. Nace `NOT VALID` (rige ya para toda fila nueva o modificada) y la `0081` lo
  valida. `crm_app` recibe `UPDATE` solo de esa columna. Ninguna escritura de este cambio pone
  `REQUESTED`: lo hará el alta de #1322 (con su ajuste y un Owner, en la aplicación).
- `channel_accounts_contacts_sync_guard` (INVOKER): las transiciones que la base admite. Una cuenta
  nace `NOT_REQUESTED`; de ahí solo a `REQUESTED`, `DECLINED` o `EXPIRED`; `REQUESTED` solo pasa a
  `IN_PROGRESS` o `COMPLETE`, e `IN_PROGRESS` a `COMPLETE`. `DECLINED`, `EXPIRED` y `COMPLETE` son
  finales: nada vuelve a pedirse ni a `NOT_REQUESTED`. Si no, `23514`. Quién puede pedirla no lo
  decide la base: `crm_app` tiene la columna (la tarea de #1322 la escribe).

Desplegar y volver atrás (ADR-033 §7): la columna tiene un valor por omisión constante (solo
catálogo); la imagen anterior no la nombra y escribe siempre `NOT_REQUESTED`, que cumple el `CHECK`
y no dispara el disparador (solo al insertar otro valor o al cambiarla). `lock_timeout` de 5 s en
los dos sentidos. Hacia atrás se quitan el disparador, el `CHECK` y la columna.
"""

from typing import Any

from django.conf import settings
from django.db import migrations, models

LOCK = "SET LOCAL lock_timeout = '5s'"
STATES = "'NOT_REQUESTED', 'DECLINED', 'EXPIRED', 'REQUESTED', 'IN_PROGRESS', 'COMPLETE'"
CONTACTS_CK = (
    f"contacts_sync_state IN ({STATES})"
    " AND (connection_mode = 'COEXISTENCE' OR contacts_sync_state = 'NOT_REQUESTED')"
)
COLUMN = (
    "ALTER TABLE public.channel_accounts"
    " ADD COLUMN contacts_sync_state varchar(16) NOT NULL DEFAULT 'NOT_REQUESTED',"
    f" ADD CONSTRAINT channel_accounts_contacts_ck CHECK ({CONTACTS_CK}) NOT VALID"
)
UNCOLUMN = (
    "ALTER TABLE public.channel_accounts DROP CONSTRAINT channel_accounts_contacts_ck,"
    " DROP COLUMN contacts_sync_state"
)
GUARD = """
CREATE FUNCTION public.channel_accounts_contacts_sync_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
    IF TG_OP <> 'UPDATE' OR NOT (
        (OLD.contacts_sync_state = 'NOT_REQUESTED'
         AND NEW.contacts_sync_state IN ('REQUESTED', 'DECLINED', 'EXPIRED'))
        OR (OLD.contacts_sync_state = 'REQUESTED'
            AND NEW.contacts_sync_state IN ('IN_PROGRESS', 'COMPLETE'))
        OR (OLD.contacts_sync_state = 'IN_PROGRESS' AND NEW.contacts_sync_state = 'COMPLETE'))
    THEN
        RAISE EXCEPTION 'contacts sync transition refused' USING ERRCODE = '23514',
            CONSTRAINT = 'channel_accounts_contacts_sync_guard';
    END IF;
    RETURN NEW;
END
$fn$;
REVOKE ALL ON FUNCTION public.channel_accounts_contacts_sync_guard() FROM PUBLIC;
CREATE TRIGGER channel_accounts_contacts_sync_born BEFORE INSERT ON public.channel_accounts
    FOR EACH ROW WHEN (NEW.contacts_sync_state <> 'NOT_REQUESTED')
    EXECUTE FUNCTION public.channel_accounts_contacts_sync_guard();
CREATE TRIGGER channel_accounts_contacts_sync_guard
    BEFORE UPDATE OF contacts_sync_state ON public.channel_accounts
    FOR EACH ROW WHEN (OLD.contacts_sync_state IS DISTINCT FROM NEW.contacts_sync_state)
    EXECUTE FUNCTION public.channel_accounts_contacts_sync_guard();
"""
UNGUARD = (
    "DROP TRIGGER channel_accounts_contacts_sync_guard ON public.channel_accounts;"
    " DROP TRIGGER channel_accounts_contacts_sync_born ON public.channel_accounts;"
    " DROP FUNCTION public.channel_accounts_contacts_sync_guard()"
)


def _privileges(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    schema_editor.execute(
        f"GRANT UPDATE (contacts_sync_state) ON public.channel_accounts TO {role}"
    )


def _unprivileges(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    schema_editor.execute(
        f"REVOKE UPDATE (contacts_sync_state) ON public.channel_accounts FROM {role}"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0079_validate_history_import"),
    ]

    operations = [
        migrations.RunSQL(LOCK, LOCK),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="channelaccount",
                    name="contacts_sync_state",
                    field=models.CharField(
                        db_default="NOT_REQUESTED", default="NOT_REQUESTED", max_length=16
                    ),
                ),
                migrations.AddConstraint(
                    model_name="channelaccount",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            (
                                "contacts_sync_state__in",
                                (
                                    "NOT_REQUESTED",
                                    "DECLINED",
                                    "EXPIRED",
                                    "REQUESTED",
                                    "IN_PROGRESS",
                                    "COMPLETE",
                                ),
                            ),
                            models.Q(
                                ("connection_mode", "COEXISTENCE"),
                                ("contacts_sync_state", "NOT_REQUESTED"),
                                _connector="OR",
                            ),
                        ),
                        name="channel_accounts_contacts_ck",
                    ),
                ),
            ],
            database_operations=[migrations.RunSQL([LOCK, COLUMN], [LOCK, UNCOLUMN])],
        ),
        migrations.RunPython(_privileges, _unprivileges),
        migrations.RunSQL([LOCK, GUARD], [LOCK, UNGUARD]),
    ]
