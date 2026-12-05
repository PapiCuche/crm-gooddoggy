"""F6-PERF-01 (#1157): `conversations.platform`, la red de la cuenta de canal copiada en la
conversación, para que la lista filtrada por red recorra su propio índice (la `0071`) en vez de
todas las conversaciones de la organización. Fase de expansión (ADR-033 §7):

- una columna nula sin valor por omisión (solo catálogo, sin reescribir la tabla);
- el disparador `conversations_platform` (BEFORE, INVOKER, para todo rol) la copia de
  `channel_accounts` (misma organización y cuenta) al insertar y al escribir `channel_account_id`
  o `platform`: lo que mande la aplicación se ignora. Un `UPDATE` que no cambia la cuenta ni la
  red de una fila ya rellenada no consulta nada (el camino de cada mensaje). Si la cuenta no se ve
  (otra organización, o RLS), falla como la FK `conversations_channel_account_fk` que ya lo
  impedía (mismo código y nombre), nunca deja `NULL` en silencio;
- la FK `conversations_platform_fk` `(organization_id, channel_account_id, platform)` hacia
  `channel_accounts_org_platform_uq`, `ON UPDATE CASCADE` (una cuenta `PENDING` aún puede cambiar
  de red: sus conversaciones la siguen), `NOT VALID`: vale para lo que se escriba desde ya y la
  `0070` la valida tras rellenar (con `NULL` no se comprueba: `MATCH SIMPLE`).

La imagen anterior no conoce la columna: lo que inserta queda relleno, y un `UPDATE` suyo de
otras columnas sobre una fila sin rellenar la deja en `NULL` sin fallar; la rellena la `0070`, que
después añade el CHECK `NOT NULL`. `lock_timeout` de 5 s: si no consigue el bloqueo, la migración
falla entera (es atómica) y se puede repetir. Hacia atrás: la FK, el disparador, la función y la
columna."""

from django.db import migrations, models

FUNCTION = """
CREATE FUNCTION public.conversations_platform() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.channel_account_id = OLD.channel_account_id
        AND NEW.platform IS NOT DISTINCT FROM OLD.platform AND OLD.platform IS NOT NULL THEN
        RETURN NEW;  -- la misma cuenta y su red, ya copiada (la FK la ata)
    END IF;
    NEW.platform := (
        SELECT a.platform FROM public.channel_accounts a
        WHERE a.organization_id = NEW.organization_id AND a.id = NEW.channel_account_id
    );
    IF NEW.platform IS NULL THEN
        RAISE EXCEPTION 'conversations_channel_account_fk: cuenta ajena (conversations_platform)'
            USING ERRCODE = 'foreign_key_violation',
                  CONSTRAINT = 'conversations_channel_account_fk';
    END IF;
    RETURN NEW;
END
$fn$;
REVOKE ALL ON FUNCTION public.conversations_platform() FROM PUBLIC;
"""
ADD = (
    "SET LOCAL lock_timeout = '5s'",
    "ALTER TABLE public.conversations ADD COLUMN platform varchar(16) NULL",
    FUNCTION,
    "CREATE TRIGGER conversations_platform BEFORE INSERT OR UPDATE OF channel_account_id, platform"
    " ON public.conversations FOR EACH ROW EXECUTE FUNCTION public.conversations_platform()",
    "ALTER TABLE public.conversations ADD CONSTRAINT conversations_platform_fk"
    " FOREIGN KEY (organization_id, channel_account_id, platform)"
    " REFERENCES public.channel_accounts (organization_id, id, platform)"
    " ON UPDATE CASCADE NOT VALID",
)
DROP = (
    "SET LOCAL lock_timeout = '5s'",
    "ALTER TABLE public.conversations DROP CONSTRAINT conversations_platform_fk",
    "DROP TRIGGER conversations_platform ON public.conversations",
    "DROP FUNCTION public.conversations_platform()",
    "ALTER TABLE public.conversations DROP COLUMN platform",
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0068_backfill_awaiting_reply_since"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="conversation",
                    name="platform",
                    field=models.CharField(
                        blank=True,
                        choices=[
                            ("SANDBOX", "Sandbox"),
                            ("WHATSAPP", "Whatsapp"),
                            ("MESSENGER", "Messenger"),
                            ("INSTAGRAM", "Instagram"),
                        ],
                        editable=False,
                        max_length=16,
                        null=True,
                    ),
                ),
            ],
            database_operations=[migrations.RunSQL(ADD, DROP)],
        ),
    ]
