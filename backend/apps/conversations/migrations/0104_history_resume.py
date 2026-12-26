"""F7-13j3 (#1366; ADR-029 §3, ADR-032 §8): retomar un trozo del historial que terminó `DEAD`.

`webhook_ingress_resume_history(p_id)` (nueva, `SECURITY DEFINER`, dueño `crm_migrator`,
`search_path` con `pg_temp` al final, sin `EXECUTE` para `PUBLIC`, solo `crm_app`): devuelve a
`FAILED`, con `attempts = 0`, `next_attempt_at = now()` y sin reclamo, **solo** un ítem `history`
de WhatsApp de Meta en `DEAD` y con su payload (uno rechazado al guardar, `REFUSED_*`, no lo tiene).
Devuelve los intentos que tenía, o `NULL` sin cambiar nada para cualquier otro ítem (otra clase,
otro estado, sin payload o inexistente). No toca `received_at`: la purga de 90 días sigue contando
desde la llegada. Lo llama `manage.py resume_history_chunk`, con su auditoría de plataforma.

Desplegar y volver atrás (ADR-033 §7): solo una función nueva, sin tablas, columnas ni
restricciones; la imagen anterior no la llama. Volver atrás la quita.
"""

from django.db import migrations

from core.db.operations import SecurityDefinerFunction

PG = "pg_catalog, public, pg_temp"
RESUMABLE = (
    "w.id = p_id AND w.provider = 'meta' AND w.platform = 'WHATSAPP' AND w.kind = 'history'\n"
    "    AND w.status = 'DEAD' AND w.payload IS NOT NULL"
)
# El `UPDATE` repite el filtro (defensa en profundidad): aunque faltara el bloqueo, una segunda
# llamada a la vez esperaría a la primera y, al releer la fila ya `FAILED`, no cambiaría nada.
BODY = f"""DECLARE v_attempts integer;
BEGIN
  SELECT w.attempts INTO v_attempts FROM public.webhook_ingress w
  WHERE {RESUMABLE}
  FOR UPDATE;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  UPDATE public.webhook_ingress w
  SET status = 'FAILED', attempts = 0, next_attempt_at = now(), claimed_until = NULL
  WHERE {RESUMABLE};
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  RETURN v_attempts;
END"""  # noqa: S608 — texto fijo, sin datos

RESUME = SecurityDefinerFunction(
    "webhook_ingress_resume_history",
    "p_id uuid",
    "uuid",
    "integer",
    BODY,
    language="plpgsql VOLATILE",
    search_path=PG,
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0103_discovery_without_caller_time"),
    ]

    operations = [RESUME]
