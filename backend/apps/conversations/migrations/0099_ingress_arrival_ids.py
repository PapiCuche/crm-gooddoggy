"""F7-13d20 (#1422): el id de un ítem de WhatsApp sigue el orden de llegada dentro de su entrega.

`ingress.store` inserta en orden de clave (el orden de los bloqueos entre entregas solapadas), y
desde F7-13d11 la clave lleva un HMAC: el id que daba `uuidv7()` al insertar seguía al HMAC, no a
la llegada. Ahora la aplicación da los ids, crecientes en el orden del payload, y la inserción
sigue en orden de clave. El reclamo (`next_attempt_at, id`) no cambia.

- `webhook_ingress_insert_with_id`, nueva: los argumentos de `webhook_ingress_insert` y el id
  (`p_id uuid`), con el cuerpo vigente de la `0097`. Un id que no sea `uuidv7` (versión 7 de la
  variante de RFC 9562: `uuid_extract_version` da `NULL` con otra variante) o cuya hora esté a más
  de 5 minutos de `clock_timestamp()` lanza `22000`, que la aplicación no registra como rechazo
  (`REFUSABLE`): es un fallo de la aplicación, la ruta responde 503 y Meta reintenta. Un reloj
  de la aplicación desviado mueve sus ids frente a los que da la base como mucho 5 minutos; más
  allá, la entrega se rechaza y se reintenta.
- `webhook_ingress_insert` (la imagen anterior y `ingress.insert`) pasa a llamar a la nueva con
  `uuidv7()`: mismo OID, mismos argumentos y mismo resultado. Queda un solo cuerpo que cambiar
  (#1370 y #1394 parten de este). Hacia atrás vuelve el cuerpo de la `0097` y se quita la nueva.

Sin columnas ni restricciones nuevas: expandir (ADR-033 §7). La imagen anterior sigue igual.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction, SecurityDefinerFunction

_0097 = import_module("apps.conversations.migrations.0097_ingress_keyed_wamid")
_swap = _0097._0094._0092._0088._0073._swap
INSERT = _0097.Migration.operations[1]
GUARD = (
    "BEGIN\n"
    "  IF p_id IS NULL OR uuid_extract_version(p_id) IS DISTINCT FROM 7\n"
    "     OR uuid_extract_timestamp(p_id) NOT BETWEEN clock_timestamp() - interval '5 minutes'\n"
    "                                         AND clock_timestamp() + interval '5 minutes'\n"
    "  THEN RAISE EXCEPTION 'id no válido' USING ERRCODE = 'data_exception'; END IF;\n"
)
COLUMNS = "    (provider, event_key,"
VALUES = "  VALUES (p_provider, p_event_key,"


def with_id(body: str) -> str:
    body = _swap(body, "BEGIN\n", GUARD)
    body = _swap(body, COLUMNS, COLUMNS.replace("(", "(id, "))
    return _swap(body, VALUES, VALUES.replace("(", "(p_id, "))  # type: ignore[no-any-return]


ARRIVAL = SecurityDefinerFunction(
    "webhook_ingress_insert_with_id",
    INSERT.arguments + ", p_id uuid",
    INSERT.argtypes + ", uuid",
    INSERT.returns,
    with_id(INSERT.body),
    language=INSERT.language,
    search_path=INSERT.search_path,
)
WRAPPER = (
    "BEGIN\n  RETURN public.webhook_ingress_insert_with_id(p_provider, p_event_key, p_kind,"
    " p_waba_id, p_phone_number_id, p_payload, uuidv7());\nEND"
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0098_ingress_unkey_old_wamids"),
    ]

    operations = [
        migrations.RunSQL(_0097.LOCK, migrations.RunSQL.noop),
        ARRIVAL,
        RedefineSecurityDefinerFunction(INSERT, WRAPPER),
        migrations.RunSQL(migrations.RunSQL.noop, _0097.LOCK),  # hacia atrás corre primero
    ]
