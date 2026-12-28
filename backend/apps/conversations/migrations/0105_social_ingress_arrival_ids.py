"""F7b-04f (#1426): el id de un ítem de Instagram o Messenger sigue el orden de llegada dentro de su
entrega, como el de WhatsApp desde la `0099` (F7-13d20).

`ingress.store` inserta en orden de clave (el orden de los bloqueos entre entregas solapadas) y el
id que daba `uuidv7()` al insertar seguía al `mid` de la clave (`fb:msg:<cuenta>:<mid>`, `ig:…`),
no a la llegada. Ahora la aplicación da los ids (`ingress.arrival_ids`) y la inserción sigue en
orden de clave. El reclamo (`next_attempt_at, id`) no cambia.

- `webhook_ingress_insert_social_with_id`, nueva: los argumentos de `webhook_ingress_insert_social`
  y el id (`p_id uuid`), con su cuerpo vigente (el de la `0040`) y la misma guarda que la `0099`:
  un id que no sea `uuidv7` (versión y variante) o cuya hora esté a más de 5 minutos de
  `clock_timestamp()` lanza `22000`, que la aplicación no registra como rechazo (`REFUSABLE`): la
  ruta responde 503, avisa `meta.alert.ingress_id_refused` y Meta reintenta (36 h en estos canales).
- `webhook_ingress_insert_social` (la imagen anterior) pasa a llamar a la nueva con `uuidv7()`:
  mismo OID, mismos argumentos y mismo resultado. Hacia atrás vuelve el cuerpo de la `0040` y se
  quita la nueva. F7b-04e (#1384) parte de este cuerpo.

Sin columnas ni restricciones nuevas: expandir (ADR-033 §7). La imagen anterior sigue igual.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction, SecurityDefinerFunction

_0040 = import_module("apps.conversations.migrations.0040_social_channels")
_0099 = import_module("apps.conversations.migrations.0099_ingress_arrival_ids")
INSERT = next(
    op
    for op in _0040.Migration.operations
    if getattr(op, "name", None) == "webhook_ingress_insert_social"
)
ARRIVAL = SecurityDefinerFunction(
    "webhook_ingress_insert_social_with_id",
    INSERT.arguments + ", p_id uuid",
    INSERT.argtypes + ", uuid",
    INSERT.returns,
    _0099.with_id(INSERT.body),
    language=INSERT.language,
    search_path=INSERT.search_path,
)
WRAPPER = (
    "BEGIN\n  RETURN public.webhook_ingress_insert_social_with_id(p_provider, p_event_key, p_kind,"
    " p_platform, p_routing_id, p_payload, uuidv7());\nEND"
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0104_history_resume"),
    ]

    operations = [
        migrations.RunSQL(_0040.LOCK, migrations.RunSQL.noop),
        ARRIVAL,
        RedefineSecurityDefinerFunction(INSERT, WRAPPER),
        migrations.RunSQL(migrations.RunSQL.noop, _0040.LOCK),  # hacia atrás corre primero
    ]
