"""F11-10 (#1185; ADR-049 §4, D-F11-07): la purga de 180 días de `automation_runs` por el camino
que eligió F11-02 (docs/phases/phase-11.md), sin `SECURITY DEFINER` (ADR-044: otra función que
escriba filas de un tenant necesitaría su propio ADR).

- `GRANT DELETE` sobre `automation_runs` (solo esta tabla) a `crm_app`, que borra bajo RLS dentro
  del `tenant_scope` de cada organización. `TRUNCATE` sigue revocado.
- `automation_runs_retention` (BEFORE DELETE, por fila, INVOKER): rechaza el borrado de una fila
  que, tal como está al borrarla, no esté en `CLOSED` o `DEAD` o tenga alguna de sus tres fechas
  (`created_at`, `updated_at`, `closed_at`) a menos de 180 días (4320 horas, sin depender de la
  zona de la sesión; justo 180 días aún no se borra). `crm_app` puede reescribir `status`,
  `updated_at` y `closed_at`: una ejecución abierta creada hace más de 180 días la puede borrar en
  dos sentencias (un `UPDATE` a `CLOSED` con fechas viejas y el `DELETE`, que queda auditado). No
  puede cambiar `created_at`: ninguna fila creada en los últimos 180 días se puede borrar.
- `automation_runs_purged` (AFTER DELETE, por sentencia, INVOKER): una fila de `audit_logs` por
  organización y sentencia con los conteos, como quien borra (RLS: la de su tenant). Sin ids de
  sujeto ni de ejecución. Sin filas borradas, no audita.

Los dos disparadores no se aplican a un rol con BYPASSRLS (el dueño: migraciones y la limpieza de
las pruebas), que podría quitarlos igual. Solo expansión: la imagen anterior nunca borra
ejecuciones. Hacia atrás se quitan los disparadores, las funciones y el `DELETE`."""

from typing import Any

from django.conf import settings
from django.db import migrations

OWNER = (  # el dueño de la tabla no pasa por la guarda ni deja auditoría
    "(SELECT r.rolbypassrls FROM pg_catalog.pg_roles r WHERE r.rolname = current_user)"
)
GUARD = f"""
CREATE FUNCTION public.automation_runs_retention() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
  IF {OWNER} THEN
    RETURN OLD;
  END IF;
  IF OLD.status NOT IN ('CLOSED', 'DEAD')
     OR greatest(OLD.created_at, OLD.updated_at, OLD.closed_at) >= now() - interval '4320 hours'
  THEN
    RAISE EXCEPTION 'automation_runs: solo se borran las cerradas o muertas de más de 180 días'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'automation_runs_retention';
  END IF;
  RETURN OLD;
END
$fn$;
REVOKE ALL ON FUNCTION public.automation_runs_retention() FROM PUBLIC;
CREATE TRIGGER automation_runs_retention BEFORE DELETE ON public.automation_runs
FOR EACH ROW EXECUTE FUNCTION public.automation_runs_retention();
"""
AUDIT = f"""
CREATE FUNCTION public.automation_runs_purged() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
  IF {OWNER} THEN
    RETURN NULL;
  END IF;
  INSERT INTO public.audit_logs (organization_id, actor_type, actor_id, action, entity_type,
                                 entity_id, metadata)
  SELECT g.organization_id, coalesce(nullif(current_setting('app.actor_type', true), ''),
                                     'SYSTEM'),
         public.app_current_user(), 'automation.runs_purged', 'organization', g.organization_id,
         jsonb_build_object('deleted', count(*),
                            'closed', count(*) FILTER (WHERE g.status = 'CLOSED'),
                            'dead', count(*) FILTER (WHERE g.status = 'DEAD'),
                            'retention_days', 180)
    FROM gone g GROUP BY g.organization_id;
  RETURN NULL;
END
$fn$;
REVOKE ALL ON FUNCTION public.automation_runs_purged() FROM PUBLIC;
CREATE TRIGGER automation_runs_purged AFTER DELETE ON public.automation_runs
REFERENCING OLD TABLE AS gone FOR EACH STATEMENT EXECUTE FUNCTION public.automation_runs_purged();
"""  # noqa: S608 — solo constantes del módulo
DROP = """
DROP TRIGGER IF EXISTS automation_runs_purged ON public.automation_runs;
DROP TRIGGER IF EXISTS automation_runs_retention ON public.automation_runs;
DROP FUNCTION IF EXISTS public.automation_runs_purged();
DROP FUNCTION IF EXISTS public.automation_runs_retention();
"""


def _forwards(apps: Any, schema_editor: Any) -> None:
    schema_editor.execute("SET LOCAL lock_timeout = '5s'")
    schema_editor.execute(GUARD, None)  # params=None: el cuerpo no se formatea
    schema_editor.execute(AUDIT, None)
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(f"GRANT DELETE ON public.automation_runs TO {role}")


def _backwards(apps: Any, schema_editor: Any) -> None:
    schema_editor.execute("SET LOCAL lock_timeout = '5s'")
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(f"REVOKE DELETE ON public.automation_runs FROM {role}")
    schema_editor.execute(DROP, None)


class Migration(migrations.Migration):
    dependencies = [
        ("automations", "0003_automation_runs_retry_idx"),
        ("audit", "0001_audit_logs"),
    ]

    operations = [migrations.RunPython(_forwards, _backwards)]
