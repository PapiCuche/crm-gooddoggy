"""F7-13d26 (#1447; ADR-002 §3.3, ADR-029 §3, ADR-033 §7): las dos funciones `SECURITY DEFINER`
que `crm_app` puede llamar y que aún recibían una hora o un plazo dejan de cruzar organizaciones
por un instante que elige quien llama.

Funciones nuevas (dueño `crm_migrator`, `search_path` con `pg_temp` al final, sin `EXECUTE` para
`PUBLIC`):

- `meta_ingest_window_counts(p_window)`: los mismos conteos de toda la plataforma que
  `meta_ingest_counts`, pero de la ventana `p_window` de `WINDOW` segundos alineada con el reloj de
  la base (`[n·300, (n+1)·300)`), y solo si ya se cerró. Una ventana abierta, negativa o `NULL` es
  `22023`, el mismo error de siempre.
- `webhook_ingress_purge_expired(p_limit)`: la purga con el plazo fijado en la base, 90 días para
  todo estado (D-F7-06 de ADR-029: la ingesta se retiene 90 días). Es lo que ya hacía la purga
  programada (beat la llama con 90).

Las anteriores (las que llama la imagen anterior) conservan OID, firma, dueño, `search_path` y
permisos:

- `meta_ingest_counts(p_from, p_to)` solo responde a una ventana alineada de 300 s exactos (lo único
  que pide la imagen anterior, siempre cerrada por la gracia de 60 s) y la pasa a la nueva, que
  mira que esté cerrada. Cualquier otra ventana es `22023`.
- `webhook_ingress_purge(p_days, p_limit)` ignora `p_days` y llama a la nueva: nunca borra antes de
  los 90 días, pida lo que pida.

Las firmas anteriores se quitan en un work item de contracción. Desplegar y volver atrás (ADR-033
§7): sin tablas, columnas ni restricciones nuevas. Hacia atrás vuelven los cuerpos exactos de la
`0031` y la `0009` (mismo OID) y se quitan las funciones nuevas.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction, SecurityDefinerFunction

PG = "pg_catalog, public, pg_temp"
BAD = "RAISE EXCEPTION 'argumentos no válidos' USING ERRCODE = 'invalid_parameter_value'"
WINDOW = 300  # segundos: `ingest_alerts.WINDOW` (prueba)
RETENTION = "90 days"  # D-F7-06
_0009 = import_module("apps.conversations.migrations.0009_webhook_processing")
_0031 = import_module("apps.conversations.migrations.0031_meta_ingest_counts")
COUNTS = _0031.Migration.operations[0]
PURGE = next(op for op in _0009.Migration.operations if op.name == "webhook_ingress_purge")
# Las mismas consultas de la `0031`, sobre la ventana que fija la base.
_QUERY = COUNTS.body.split("RETURN QUERY", 1)[1].replace("p_from", "v_from").replace("p_to", "v_to")

WINDOW_COUNTS = f"""DECLARE v_from timestamptz; v_to timestamptz;
BEGIN
  IF p_window IS NULL OR p_window < 0
     OR p_window >= floor(extract(epoch FROM now()) / {WINDOW}) THEN {BAD}; END IF;
  v_from := to_timestamp(p_window * {WINDOW});
  v_to := v_from + make_interval(secs => {WINDOW});
  RETURN QUERY{_QUERY}"""

COUNTS_OLD = f"""DECLARE v_n bigint;
BEGIN
  IF p_from IS NULL OR p_to IS NULL OR p_from < to_timestamp(0) OR p_from > now()
  THEN {BAD}; END IF;
  v_n := floor(extract(epoch FROM p_from) / {WINDOW})::bigint;
  IF p_from <> to_timestamp(v_n * {WINDOW}) OR p_to <> to_timestamp((v_n + 1) * {WINDOW})
  THEN {BAD}; END IF;
  RETURN QUERY SELECT * FROM public.meta_ingest_window_counts(v_n);
END"""  # noqa: S608 — texto fijo, sin datos

PURGE_EXPIRED = f"""DECLARE v_count integer;
BEGIN
  WITH old AS (
    SELECT w.id AS old_id FROM public.webhook_ingress w
    WHERE w.received_at < now() - interval '{RETENTION}'
    ORDER BY w.received_at LIMIT greatest(1, least(coalesce(p_limit, 1000), 10000))
    FOR UPDATE SKIP LOCKED),
  failures AS (
    DELETE FROM public.webhook_failures f WHERE f.ingress_id IN (SELECT old_id FROM old)),
  gone AS (
    DELETE FROM public.webhook_ingress w WHERE w.id IN (SELECT old_id FROM old) RETURNING 1)
  SELECT count(*)::integer INTO v_count FROM gone;
  RETURN v_count;
END"""  # noqa: S608 — texto fijo, sin datos

PURGE_OLD = "BEGIN RETURN public.webhook_ingress_purge_expired(p_limit); END"


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0109_validate_message_held_caption"),
    ]

    operations = [
        migrations.RunSQL("SET LOCAL lock_timeout = '5s'", migrations.RunSQL.noop),
        SecurityDefinerFunction(
            "meta_ingest_window_counts",
            "p_window bigint",
            "bigint",
            COUNTS.returns,
            WINDOW_COUNTS,
            language=COUNTS.language,
            search_path=PG,
        ),
        SecurityDefinerFunction(
            "webhook_ingress_purge_expired",
            "p_limit integer",
            "integer",
            "integer",
            PURGE_EXPIRED,
            language=PURGE.language,
            search_path=PG,
        ),
        RedefineSecurityDefinerFunction(COUNTS, COUNTS_OLD),
        RedefineSecurityDefinerFunction(PURGE, PURGE_OLD),
        migrations.RunSQL(migrations.RunSQL.noop, "SET LOCAL lock_timeout = '5s'"),
    ]
