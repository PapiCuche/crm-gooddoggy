"""F7-13h (ADR-032 §4): medios, ediciones y eliminaciones hechas desde la app del teléfono.

- `messages_file_ck` admite una `IMAGE` saliente sin `file_id` y `messages_unsupported_ck` un
  `VIDEO` saliente, los dos **solo** con `origin = PHONE_APP` (el medio va en su adjunto, con
  `external_media_id`, y baja por el flujo de F7-09a con antivirus). Lo del CRM sigue igual.
- `edited_at`, `revoked_at` y `edits` (el historial del propio mensaje: un arreglo con, por cambio,
  el id del eco, la acción, la hora y el cuerpo que sustituyó), nulas; solo con `PHONE_APP`
  (`messages_phone_change_ck`, como mucho `EDITS_MAX` entradas).
- `crm_app` recibe `UPDATE` de esas tres columnas y de `body`, y el disparador
  `messages_phone_change` (sin `SECURITY DEFINER`, `search_path` fijo) rechaza todo cambio de las
  cuatro salvo en un mensaje `PHONE_APP` no eliminado y añadiendo **exactamente una** entrada al
  final del historial, cuyo `body` es el cuerpo anterior: nada se reescribe sin dejar rastro, una
  eliminación es definitiva y el texto del CRM nunca cambia.

Solo catálogo con `lock_timeout` de 5 s: columnas nulas, `CHECK` nuevos `NOT VALID` (los valida la
`0077` sin impedir leer ni escribir). Desplegar y volver atrás (ADR-033 §7): la imagen anterior no
escribe las columnas nuevas ni puede actualizar `body` (no tenía el permiso), y todo lo que escribe
cumple los `CHECK` ampliados. Hacia atrás: se niega si ya hay un medio, un cambio o una eliminación
del teléfono (no se pierde nada en silencio). Volver a los `CHECK` anteriores los valida con
`ACCESS EXCLUSIVE` y recorre `messages` (como el paso atrás de la `0074`, que además reescribe la
tabla al estrechar `sender_type` a `varchar(8)`): es una operación de mantenimiento, no de un
despliegue con tráfico."""

from typing import Any

from django.conf import settings
from django.db import migrations, models
from django.db.models.lookups import Exact, LessThanOrEqual

LOCK = "SET LOCAL lock_timeout = '5s'"
T = "public.messages"
EDITS_MAX = 21  # 20 ediciones y la eliminación (`commands.EDITS_MAX`)
COLUMNS = "body, edited_at, revoked_at, edits"
FILE_OLD = (
    "(file_id IS NOT NULL AND direction = 'OUTBOUND' AND message_type IN ('IMAGE', 'DOCUMENT'))"
    " OR (file_id IS NULL AND message_type <> 'DOCUMENT'"
    " AND NOT (direction = 'OUTBOUND' AND message_type = 'IMAGE'))"
)
FILE_NEW = f"{FILE_OLD} OR (file_id IS NULL AND origin = 'PHONE_APP' AND message_type = 'IMAGE')"
UNSUPPORTED_OLD = (
    "message_type NOT IN ('UNSUPPORTED', 'AUDIO', 'VIDEO') OR direction = 'INBOUND'"
    " OR (message_type = 'UNSUPPORTED' AND origin IN ('PHONE_APP', 'HISTORY'))"
)
UNSUPPORTED_NEW = f"{UNSUPPORTED_OLD} OR (message_type = 'VIDEO' AND origin = 'PHONE_APP')"
CHANGE = (
    "(edited_at IS NULL AND revoked_at IS NULL AND edits IS NULL) OR (origin = 'PHONE_APP'"
    f" AND jsonb_typeof(edits) = 'array' AND jsonb_array_length(edits) <= {EDITS_MAX})"
)
GUARD = f"""
CREATE FUNCTION public.messages_phone_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
    IF OLD.origin <> 'PHONE_APP' OR OLD.revoked_at IS NOT NULL OR NEW.edits IS NULL
        OR jsonb_typeof(NEW.edits) <> 'array'
        OR (NEW.edits - -1) <> coalesce(OLD.edits, '[]'::jsonb)
        OR (NEW.edits -> -1 ->> 'body') IS DISTINCT FROM OLD.body THEN
        RAISE EXCEPTION 'messages_phone_change: solo un mensaje del teléfono, con su historial'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$fn$;
REVOKE ALL ON FUNCTION public.messages_phone_change() FROM PUBLIC;
CREATE TRIGGER messages_phone_change BEFORE UPDATE OF {COLUMNS} ON {T}
    FOR EACH ROW WHEN ((OLD.body, OLD.edited_at, OLD.revoked_at, OLD.edits)
        IS DISTINCT FROM (NEW.body, NEW.edited_at, NEW.revoked_at, NEW.edits))
    EXECUTE FUNCTION public.messages_phone_change();
"""
FORWARD = (
    f"ALTER TABLE {T} DROP CONSTRAINT messages_file_ck, DROP CONSTRAINT messages_unsupported_ck,"
    " ADD COLUMN edited_at timestamptz NULL, ADD COLUMN revoked_at timestamptz NULL,"
    " ADD COLUMN edits jsonb NULL,"
    f" ADD CONSTRAINT messages_file_ck CHECK ({FILE_NEW}) NOT VALID,"
    f" ADD CONSTRAINT messages_unsupported_ck CHECK ({UNSUPPORTED_NEW}) NOT VALID,"
    f" ADD CONSTRAINT messages_phone_change_ck CHECK ({CHANGE}) NOT VALID"
)
BACKWARD = (
    f"ALTER TABLE {T} DROP CONSTRAINT messages_phone_change_ck, DROP CONSTRAINT messages_file_ck,"
    " DROP CONSTRAINT messages_unsupported_ck, DROP COLUMN edited_at, DROP COLUMN revoked_at,"
    f" DROP COLUMN edits, ADD CONSTRAINT messages_file_ck CHECK ({FILE_OLD}),"
    f" ADD CONSTRAINT messages_unsupported_ck CHECK ({UNSUPPORTED_OLD})"
)
DROP = f"DROP TRIGGER messages_phone_change ON {T}; DROP FUNCTION public.messages_phone_change();"


def _grant(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    schema_editor.execute(f"GRANT UPDATE ({COLUMNS}) ON {T} TO {role}")


def _revoke(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    schema_editor.execute(f"REVOKE UPDATE ({COLUMNS}) ON {T} FROM {role}")


def refuse_phone_changes(apps: Any, schema_editor: Any) -> None:
    """Hacia atrás: un medio, una edición o una eliminación del teléfono se perderían; se niega."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
        if not cursor.fetchone()[0]:
            raise RuntimeError(
                "conversations 0076: run as crm_migrator with BYPASSRLS (RLS hides rows)"
            )
        cursor.execute(
            f"SELECT count(*) FROM {T} WHERE edits IS NOT NULL"  # noqa: S608
            " OR (origin = 'PHONE_APP' AND message_type IN ('IMAGE', 'VIDEO'))"
        )
        count = cursor.fetchone()[0]
    if count:
        raise RuntimeError(f"conversations 0076: {count} phone media or changed messages")


def _edits(function: str, output: Any) -> models.Func:
    return models.Func("edits", function=function, output_field=output)


def check(name: str, condition: models.Q) -> migrations.AddConstraint:
    constraint = models.CheckConstraint(condition=condition, name=name)
    return migrations.AddConstraint(model_name="message", constraint=constraint)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0075_validate_message_echoes"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(model_name="message", name="messages_file_ck"),
                migrations.RemoveConstraint(model_name="message", name="messages_unsupported_ck"),
                migrations.AddField(
                    model_name="message",
                    name="edited_at",
                    field=models.DateTimeField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name="message",
                    name="revoked_at",
                    field=models.DateTimeField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name="message",
                    name="edits",
                    field=models.JSONField(blank=True, null=True),
                ),
                check(
                    "messages_unsupported_ck",
                    ~models.Q(message_type__in=("UNSUPPORTED", "AUDIO", "VIDEO"))
                    | models.Q(direction="INBOUND")
                    | models.Q(message_type="UNSUPPORTED", origin__in=("PHONE_APP", "HISTORY"))
                    | models.Q(message_type="VIDEO", origin="PHONE_APP"),
                ),
                check(
                    "messages_phone_change_ck",
                    models.Q(edited_at__isnull=True, revoked_at__isnull=True, edits__isnull=True)
                    | (
                        models.Q(origin="PHONE_APP")
                        & models.Q(Exact(_edits("jsonb_typeof", models.TextField()), "array"))
                        & models.Q(
                            LessThanOrEqual(
                                _edits("jsonb_array_length", models.IntegerField()), EDITS_MAX
                            )
                        )
                    ),
                ),
                check(
                    "messages_file_ck",
                    models.Q(
                        file_id__isnull=False,
                        direction="OUTBOUND",
                        message_type__in=("IMAGE", "DOCUMENT"),
                    )
                    | (
                        models.Q(file_id__isnull=True)
                        & ~models.Q(message_type="DOCUMENT")
                        & ~models.Q(direction="OUTBOUND", message_type="IMAGE")
                    )
                    | models.Q(file_id__isnull=True, origin="PHONE_APP", message_type="IMAGE"),
                ),
            ],
            database_operations=[migrations.RunSQL([LOCK, FORWARD], [LOCK, BACKWARD])],
        ),
        migrations.RunSQL([LOCK, GUARD], [LOCK, DROP]),
        migrations.RunPython(_grant, _revoke),
        migrations.RunPython(migrations.RunPython.noop, refuse_phone_changes),  # atrás, lo primero
    ]
