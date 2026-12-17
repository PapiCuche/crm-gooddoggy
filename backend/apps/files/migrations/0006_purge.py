"""MEDIA-10 (#1272; ADR-054 §8, D-MEDIA-06): la purga de los medios por antigüedad.

Dos columnas nulas en `files` (solo catálogo, `lock_timeout` de 5 s): `purge_started_at`, el
reclamo de la purga (desde ahí el archivo ya no se sirve), y `purged_at`, el blob ya borrado. La
purga nunca borra la fila. El disparador `files_purge_guard` (`INSERT` y `UPDATE`, no `DELETE`: un
`DELETE` de `crm_app` sigue siendo posible, como antes) lo hace cumplir para **todos** los roles:
- Un archivo nace sin reclamo ni purga; el de `crm_app` nace con `created_at = now()`, aunque
  diga otra cosa (la aplicación y la imagen anterior insertan con `DEFAULT`).
- Solo se reclama un `message-media` o `message-media-out` creado hace más de 365 días (el plazo de
  D-MEDIA-06), con la hora de la transacción; un reclamo nunca se quita ni va hacia atrás, y con
  él no cambian la organización, el id, la clave ni el propósito.
- `purged_at` solo llega con la hora de la transacción y sobre un reclamo anterior; después ni
  él ni el reclamo cambian.
- `crm_app` (el rol de la aplicación) nunca cambia `created_at`: ni al insertar ni después puede
  envejecer un archivo para purgarlo antes. El migrador sí (pruebas y correcciones a la vista).

Ventana del despliegue (ADR-033 §7): la imagen anterior nunca nombra las columnas nuevas ni
cambia `created_at`; sus altas y cambios (antivirus) pasan igual. Hacia atrás, se borran el
disparador y las columnas (con ellas, las marcas: deshacer con archivos purgados volvería a
ofrecerlos, sin blob)."""

from typing import Any

from django.conf import settings
from django.db import migrations, models

LOCK = "SET LOCAL lock_timeout = '5s'"
GUARD = """
CREATE FUNCTION public.files_purge_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.purge_started_at IS NOT NULL OR NEW.purged_at IS NOT NULL THEN
            RAISE EXCEPTION 'files_purge_guard: un archivo nace sin purgar'
                USING ERRCODE = 'check_violation';
        END IF;
        IF current_user = {app} THEN
            NEW.created_at := now();
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.created_at IS DISTINCT FROM OLD.created_at AND current_user = {app} THEN
        RAISE EXCEPTION 'files_purge_guard: el alta no cambia' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.purge_started_at IS DISTINCT FROM OLD.purge_started_at AND (
           NEW.purge_started_at IS NULL OR NEW.purge_started_at <> now()
           OR OLD.purged_at IS NOT NULL
           OR NEW.purpose NOT IN ('message-media', 'message-media-out')
           OR NEW.created_at >= now() - interval '365 days')
       OR NEW.purged_at IS DISTINCT FROM OLD.purged_at AND (
           OLD.purged_at IS NOT NULL OR NEW.purged_at <> now()
           OR OLD.purge_started_at IS NULL)
       OR OLD.purge_started_at IS NOT NULL AND (NEW.organization_id, NEW.id, NEW.storage_key,
           NEW.purpose) IS DISTINCT FROM (OLD.organization_id, OLD.id, OLD.storage_key,
           OLD.purpose) THEN
        RAISE EXCEPTION 'files_purge_guard: purga no permitida' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$fn$;
CREATE TRIGGER files_purge_guard BEFORE INSERT OR UPDATE ON public.files
    FOR EACH ROW EXECUTE FUNCTION public.files_purge_guard();
"""
DROP = (
    "DROP TRIGGER IF EXISTS files_purge_guard ON public.files; "
    "DROP FUNCTION IF EXISTS public.files_purge_guard()"
)


def forward(apps: Any, schema_editor: Any) -> None:
    app = "'" + settings.DB_APP_ROLE.replace("'", "''") + "'"
    schema_editor.execute(LOCK)
    schema_editor.execute(
        "ALTER TABLE public.files ADD COLUMN purge_started_at timestamptz NULL, "
        "ADD COLUMN purged_at timestamptz NULL"
    )
    schema_editor.execute(GUARD.replace("{app}", app))


def backward(apps: Any, schema_editor: Any) -> None:
    schema_editor.execute(LOCK)
    schema_editor.execute(DROP)
    schema_editor.execute(
        "ALTER TABLE public.files DROP COLUMN purge_started_at, DROP COLUMN purged_at"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0005_scan_error"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField("file", "purge_started_at", models.DateTimeField(null=True)),
                migrations.AddField("file", "purged_at", models.DateTimeField(null=True)),
            ],
            database_operations=[migrations.RunPython(forward, backward)],
        ),
    ]
