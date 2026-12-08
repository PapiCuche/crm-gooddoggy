"""MEDIA-12 (#1393; C8 de ADR-054, D-MEDIA-07): `media_views`, el contador por organización de las
URLs firmadas de medios emitidas, por día de la organización y clase. Cuenta URLs, no vistas
únicas. Sin ids de mensaje, contacto, persona ni archivo; ninguna fila de auditoría por vista.

- RLS con FORCE y la política única `tenant_isolation`; FK a `organizations` (su único padre).
- `crm_app` lee, inserta solo `organization_id` y `kind` (el `id`, el día y `issued` = 1 los pone
  la base) y cambia solo `issued`; nunca borra ni vacía la tabla.
- `media_views_today()` (INVOKER): el día de hoy en la zona de la organización del contexto, con el
  reloj de la base. Depende del tzdata de la imagen de PostgreSQL: un alias antiguo que la app
  acepta y PostgreSQL no conoce (`US/Eastern`, `Asia/Calcutta`…; Debian 13 los lleva en
  `tzdata-legacy`) da `22023`, y solo ese error cae al día UTC (hasta #1396). Cualquier otro error
  sube, y la ruta falla cerrada.
- `media_views_guard` (INVOKER, `BEFORE INSERT OR UPDATE`): al insertar pone ese día e `issued` =
  1, lo mande quien lo mande (sin organización, `23514`); al cambiar, `issued` sube exactamente uno
  y nada más cambia (`23514`). Que cada fila nueva sea una URL emitida lo garantiza solo la
  aplicación.
- Varias filas por organización, día y clase (sin clave única): `media_views.count` suma en una que
  nadie tenga bloqueada (`SKIP LOCKED`) o inserta otra: una lectura de medios no espera a otra.

Desplegar y volver atrás (ADR-033 §7): solo añade (tabla, funciones, disparador); la imagen
anterior no la nombra. Hacia atrás se quita todo (se pierde el recuento, que no es auditoría).
"""

from typing import Any

from django.conf import settings
from django.db import migrations, models

import core.ids
from core.db.operations import EnableRLS

KINDS = ("IMAGE", "AUDIO", "VIDEO", "STICKER", "DOCUMENT")
FUNCTIONS = """
CREATE FUNCTION public.media_views_today() RETURNS date
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
  zone text;
BEGIN
  SELECT o.timezone INTO zone FROM public.organizations o WHERE o.id = public.app_current_tenant();
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  BEGIN
    RETURN (now() AT TIME ZONE zone)::date;
  EXCEPTION WHEN invalid_parameter_value THEN  -- 22023: un alias antiguo que PostgreSQL no conoce
    RETURN (now() AT TIME ZONE 'UTC')::date;
  END;
END
$fn$;
CREATE FUNCTION public.media_views_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.day := public.media_views_today();
    NEW.issued := 1;
    IF NEW.day IS NULL THEN
      RAISE EXCEPTION 'media_views: sin organización' USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NEW.issued IS DISTINCT FROM OLD.issued + 1
     OR (NEW.id, NEW.organization_id, NEW.day, NEW.kind)
        IS DISTINCT FROM (OLD.id, OLD.organization_id, OLD.day, OLD.kind) THEN
    RAISE EXCEPTION 'media_views: solo se suma uno' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$fn$;
CREATE TRIGGER media_views_guard BEFORE INSERT OR UPDATE ON public.media_views
FOR EACH ROW EXECUTE FUNCTION public.media_views_guard();
ALTER TABLE public.media_views ADD CONSTRAINT media_views_organization_fk
  FOREIGN KEY (organization_id) REFERENCES public.organizations (id);
"""
UNFUNCTIONS = """
DROP TRIGGER IF EXISTS media_views_guard ON public.media_views;
DROP FUNCTION IF EXISTS public.media_views_guard();
DROP FUNCTION IF EXISTS public.media_views_today();
"""


def _grants(apps: Any, schema_editor: Any) -> None:
    q = schema_editor.quote_name
    role, owner = q(settings.DB_APP_ROLE), q(settings.DB_MIGRATOR_ROLE)
    for function in ("media_views_today()", "media_views_guard()"):
        schema_editor.execute(f"ALTER FUNCTION public.{function} OWNER TO {owner}")
        schema_editor.execute(f"REVOKE ALL ON FUNCTION public.{function} FROM PUBLIC")
    schema_editor.execute(f"GRANT EXECUTE ON FUNCTION public.media_views_today() TO {role}")
    schema_editor.execute(
        f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.media_views FROM {role}"
    )
    schema_editor.execute(f"GRANT INSERT (organization_id, kind) ON public.media_views TO {role}")
    schema_editor.execute(f"GRANT UPDATE (issued) ON public.media_views TO {role}")


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0095_ingress_rehash_all_kinds"),
        ("organizations", "0014_organization_timezone"),  # `media_views_today()` la lee
    ]

    operations = [
        migrations.CreateModel(
            name="MediaView",
            fields=[
                ("organization_id", models.UUIDField(db_index=True, editable=False)),
                (
                    "id",
                    models.UUIDField(
                        db_default=models.Func(function="uuidv7", output_field=models.UUIDField()),
                        default=core.ids.new_id,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("day", models.DateField()),
                ("kind", models.CharField(max_length=8)),
                ("issued", models.BigIntegerField(db_default=1, default=1)),
            ],
            options={
                "db_table": "media_views",
                "indexes": [
                    models.Index(fields=["organization_id", "day", "kind"], name="media_views_idx")
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("issued__gte", 1), ("kind__in", KINDS)),
                        name="media_views_values_ck",
                    )
                ],
            },
        ),
        EnableRLS("mediaview"),
        migrations.RunSQL(FUNCTIONS, UNFUNCTIONS),
        migrations.RunPython(_grants, migrations.RunPython.noop),
    ]
