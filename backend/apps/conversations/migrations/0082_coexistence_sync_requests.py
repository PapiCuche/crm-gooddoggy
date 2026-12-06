"""F7-13d2 (#1322; ADR-032 §2, §8, §9, E2 de D-COEX-02, D-COEX-03): quién pidió cada sincronización
de la coexistencia y las transiciones que la base admite en las dos.

- `channel_accounts.{contacts,history}_sync_requested_by` (uuid) y `…_requested_at`
  (timestamptz), sin valor por omisión. `crm_app` recibe `UPDATE` solo de esas cuatro columnas.
- `channel_accounts_history_sync_guard` (nuevo) y `channel_accounts_contacts_sync_guard` (de la
  `0080`, reescrito), INVOKER, `search_path` fijo y sin `EXECUTE` para `PUBLIC`. Una cuenta nace
  `NOT_REQUESTED` y sin quién ni cuándo. Transiciones del historial: `NOT_REQUESTED` → `REQUESTED`
  o `EXPIRED`; `REQUESTED` → `IN_PROGRESS`, `COMPLETE`, `DECLINED` o `EXPIRED`; `IN_PROGRESS` →
  `COMPLETE` o `DECLINED`. De la libreta, las de la `0080` y además `REQUESTED` → `EXPIRED` (el
  plazo que cierra una petición a la que Meta nunca contestó). `DECLINED`, `EXPIRED` y `COMPLETE`
  son finales. Quién y cuándo se escriben **solo** en el paso `NOT_REQUESTED` → `REQUESTED`, los dos
  y no nulos (ese paso los exige), y después no cambian. Si no, `23514`. Los disparadores de
  `UPDATE` son `BEFORE UPDATE` con `WHEN` (no `UPDATE OF`: también los ve una escritura que no
  nombra la columna pero la cambia en otro disparador). Quién puede pedir (un Owner), los ajustes,
  el plazo de 24 h y la llamada única a Meta los decide la aplicación, no la base.

Desplegar y volver atrás (ADR-033 §7): las columnas son nulas y sin valor (solo catálogo). La imagen
anterior no las nombra, nunca pone `REQUESTED` y solo mueve cuentas que la nueva ya pidió
(`REQUESTED` → `IN_PROGRESS` → `COMPLETE`, y `DECLINED` del historial), pasos que siguen valiendo.
`lock_timeout` de 5 s en los dos sentidos; hacia atrás vuelve la guardia de la `0080`.
"""

from typing import Any

from django.conf import settings
from django.db import migrations, models

LOCK = "SET LOCAL lock_timeout = '5s'"
COLUMNS = (
    "contacts_sync_requested_by", "contacts_sync_requested_at",
    "history_sync_requested_by", "history_sync_requested_at",
)  # fmt: skip
STEPS = {
    "contacts": "('NOT_REQUESTED', 'REQUESTED'), ('NOT_REQUESTED', 'DECLINED'),"
    " ('NOT_REQUESTED', 'EXPIRED'), ('REQUESTED', 'IN_PROGRESS'), ('REQUESTED', 'COMPLETE'),"
    " ('REQUESTED', 'EXPIRED'), ('IN_PROGRESS', 'COMPLETE')",
    "history": "('NOT_REQUESTED', 'REQUESTED'), ('NOT_REQUESTED', 'EXPIRED'),"
    " ('REQUESTED', 'IN_PROGRESS'), ('REQUESTED', 'COMPLETE'), ('REQUESTED', 'DECLINED'),"
    " ('REQUESTED', 'EXPIRED'), ('IN_PROGRESS', 'COMPLETE'), ('IN_PROGRESS', 'DECLINED')",
}
GUARD = """
CREATE OR REPLACE FUNCTION public.channel_accounts_{k}_sync_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
    step boolean;
    stamped boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        step := NEW.{k}_sync_state = 'NOT_REQUESTED';
        stamped := NEW.{k}_sync_requested_by IS NULL AND NEW.{k}_sync_requested_at IS NULL;
    ELSE
        step := OLD.{k}_sync_state = NEW.{k}_sync_state
            OR ROW(OLD.{k}_sync_state, NEW.{k}_sync_state) IN ({steps});
        IF OLD.{k}_sync_state = 'NOT_REQUESTED' AND NEW.{k}_sync_state = 'REQUESTED' THEN
            stamped := OLD.{k}_sync_requested_by IS NULL AND OLD.{k}_sync_requested_at IS NULL
                AND NEW.{k}_sync_requested_by IS NOT NULL
                AND NEW.{k}_sync_requested_at IS NOT NULL;
        ELSE
            stamped := OLD.{k}_sync_requested_by IS NOT DISTINCT FROM NEW.{k}_sync_requested_by
                AND OLD.{k}_sync_requested_at IS NOT DISTINCT FROM NEW.{k}_sync_requested_at;
        END IF;
    END IF;
    IF step AND stamped THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION '{k} sync transition refused' USING ERRCODE = '23514',
        CONSTRAINT = 'channel_accounts_{k}_sync_guard';
END
$fn$;
REVOKE ALL ON FUNCTION public.channel_accounts_{k}_sync_guard() FROM PUBLIC;
CREATE TRIGGER channel_accounts_{k}_sync_born BEFORE INSERT ON public.channel_accounts
    FOR EACH ROW WHEN (NEW.{k}_sync_state <> 'NOT_REQUESTED'
        OR NEW.{k}_sync_requested_by IS NOT NULL OR NEW.{k}_sync_requested_at IS NOT NULL)
    EXECUTE FUNCTION public.channel_accounts_{k}_sync_guard();
CREATE TRIGGER channel_accounts_{k}_sync_guard BEFORE UPDATE ON public.channel_accounts
    FOR EACH ROW WHEN (OLD.{k}_sync_state IS DISTINCT FROM NEW.{k}_sync_state
        OR OLD.{k}_sync_requested_by IS DISTINCT FROM NEW.{k}_sync_requested_by
        OR OLD.{k}_sync_requested_at IS DISTINCT FROM NEW.{k}_sync_requested_at)
    EXECUTE FUNCTION public.channel_accounts_{k}_sync_guard();
"""
UNTRIGGER = (
    "DROP TRIGGER channel_accounts_{k}_sync_guard ON public.channel_accounts;"
    " DROP TRIGGER channel_accounts_{k}_sync_born ON public.channel_accounts;"
)
# Hacia atrás: la guardia de la libreta de la `0080`, tal cual.
OLD_CONTACTS = """
CREATE OR REPLACE FUNCTION public.channel_accounts_contacts_sync_guard() RETURNS trigger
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
CREATE TRIGGER channel_accounts_contacts_sync_born BEFORE INSERT ON public.channel_accounts
    FOR EACH ROW WHEN (NEW.contacts_sync_state <> 'NOT_REQUESTED')
    EXECUTE FUNCTION public.channel_accounts_contacts_sync_guard();
CREATE TRIGGER channel_accounts_contacts_sync_guard
    BEFORE UPDATE OF contacts_sync_state ON public.channel_accounts
    FOR EACH ROW WHEN (OLD.contacts_sync_state IS DISTINCT FROM NEW.contacts_sync_state)
    EXECUTE FUNCTION public.channel_accounts_contacts_sync_guard();
"""
FORWARD = (
    LOCK,
    UNTRIGGER.format(k="contacts"),
    GUARD.format(k="contacts", steps=STEPS["contacts"]),
    GUARD.format(k="history", steps=STEPS["history"]),
)
BACKWARD = (
    LOCK,
    UNTRIGGER.format(k="history") + " DROP FUNCTION public.channel_accounts_history_sync_guard()",
    UNTRIGGER.format(k="contacts"),
    OLD_CONTACTS,
)


def _privileges(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    columns = ", ".join(COLUMNS)
    schema_editor.execute(f"GRANT UPDATE ({columns}) ON public.channel_accounts TO {role}")


def _unprivileges(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    columns = ", ".join(COLUMNS)
    schema_editor.execute(f"REVOKE UPDATE ({columns}) ON public.channel_accounts FROM {role}")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0081_validate_contacts_sync_state"),
    ]

    operations = [
        migrations.RunSQL(LOCK, LOCK),
        *(
            migrations.AddField(
                model_name="channelaccount",
                name=name,
                field=(
                    models.UUIDField(blank=True, null=True)
                    if name.endswith("_by")
                    else models.DateTimeField(blank=True, null=True)
                ),
            )
            for name in COLUMNS
        ),
        migrations.RunPython(_privileges, _unprivileges),
        migrations.RunSQL(FORWARD, BACKWARD),
    ]
