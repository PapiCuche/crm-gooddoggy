"""F7-13d9 (#1376; ADR-032 §10): `webhook_ingress_insert` y `webhook_ingress_refuse` dejan de
guardar un resumen del payload de un `contact_sync` o de un `other`.

`payload_hash` era `sha256(payload::text)`, sin clave, y queda 90 días después de vaciar el payload.
Un `contact_sync` o un `other` es pequeño y predecible: con un BSUID o un número conocidos, quien
lee la tabla (`crm_migrator`, una copia) o el listado (`webhook_ingress_list`, `crm_app`) lo
comprobaba con un solo `sha256`. Nada lo usa para más: la deduplicación es `ON CONFLICT` por
`(provider, event_key)` (y la comprobación de la clave anterior de la `0088`, por `event_key`); la
purga, el reclamo y el cierre no lo leen. Para esas dos clases se guarda ahora
`sha256(provider || ':' || event_key)`: cumple `webhook_ingress_shape_ck` y no dice nada que no
diga ya la clave, que en ellas es el HMAC con clave del servidor de F7-13d4. Las demás clases
siguen con el resumen del payload.

Mismos argumentos y mismo resultado: la imagen anterior sigue igual sobre el esquema nuevo (ADR-033
§7). `CREATE OR REPLACE` en los dos sentidos (`RedefineSecurityDefinerFunction`): volver atrás deja
los cuerpos de la `0088`. La `0093` reescribe las filas que ya estaban.

La clave anterior que la `0088` recalcula desde el payload no coincide con la de la aplicación si el
`user_id` traía U+0000 o un sustituto suelto (`ingress.clean` los reescribe antes de guardar): ese
contacto entra otra vez, como tras rotar la clave maestra, y la libreta no escribe nada del CRM.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction

LOCK = "SET LOCAL lock_timeout = '5s'"
_0088 = import_module("apps.conversations.migrations.0088_coexistence_keyed_digests")
INSERT, REFUSE = (
    next(op for op in _0088.Migration.operations if getattr(op, "name", None) == name)
    for name in ("webhook_ingress_insert", "webhook_ingress_refuse")
)
PAYLOAD = "encode(sha256(convert_to(p_payload::text, 'UTF8')), 'hex')"
KEYED = (
    "CASE WHEN p_kind IN ('contact_sync', 'other')"
    " THEN encode(sha256(convert_to(p_provider || ':' || p_event_key, 'UTF8')), 'hex')"
    f" ELSE {PAYLOAD} END"
)


def from_key(body: str) -> str:
    return _0088._0073._swap(body, PAYLOAD, KEYED)  # type: ignore[no-any-return]


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0091_validate_inbound_documents"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        RedefineSecurityDefinerFunction(INSERT, from_key(INSERT.body)),
        RedefineSecurityDefinerFunction(REFUSE, from_key(REFUSE.body)),
        migrations.RunSQL(migrations.RunSQL.noop, LOCK),  # hacia atrás corre primero
    ]
