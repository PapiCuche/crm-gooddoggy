"""F7b-04e (#1384; ADR-032 §10 aplicado a las redes): `webhook_ingress_insert_social_with_id` y
`webhook_ingress_refuse_social` guardan en `payload_hash` de un `other` de Instagram o Messenger
`sha256(provider || ':' || event_key)`, no el `sha256` sin clave de su payload, como la `0092` en
WhatsApp.

Un `other` (reacción, edición, postback…) es pequeño y predecible: con un PSID o un IGSID conocidos,
quien lee la tabla (`crm_migrator`, una copia) o el listado (`webhook_ingress_list`, `crm_app`) lo
comprobaba con un solo `sha256` durante los 90 días de la purga. Nada más lee ese hash: la
deduplicación es `ON CONFLICT` por `(provider, event_key)`; la purga, el reclamo y el cierre no lo
leen. Desde F7b-04e la clave lleva un HMAC con clave del servidor (`core.sealed.digest`), así que el
hash de la clave no dice nada que no diga ya la clave. Las demás clases de las redes siguen con el
resumen del payload (su `mid` no es predecible; `fb:read:` y `fb:delivery:` llevan el PSID en la
clave por diseño, ADR-040).

Mismos argumentos y mismo resultado (ADR-033 §7): `webhook_ingress_insert_social`, la de la imagen
anterior, llama a la de la `0105`, así que también guarda el hash nuevo. `CREATE OR REPLACE` en los
dos sentidos: volver atrás deja los cuerpos de la `0105` y de la `0040`. La `0107` reescribe las
filas que ya estaban.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction

_0105 = import_module("apps.conversations.migrations.0105_social_ingress_arrival_ids")
LOCK = _0105._0040.LOCK
INSERT = _0105.ARRIVAL
REFUSE = next(
    op
    for op in _0105._0040.Migration.operations
    if getattr(op, "name", None) == "webhook_ingress_refuse_social"
)
PAYLOAD = "encode(sha256(convert_to(p_payload::text, 'UTF8')), 'hex')"
KEYED = (
    "CASE WHEN p_kind = 'other'"
    " THEN encode(sha256(convert_to(p_provider || ':' || p_event_key, 'UTF8')), 'hex')"
    f" ELSE {PAYLOAD} END"
)


def from_key(body: str) -> str:
    return _0105._0099._swap(body, PAYLOAD, KEYED)  # type: ignore[no-any-return]


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0105_social_ingress_arrival_ids"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        RedefineSecurityDefinerFunction(INSERT, from_key(INSERT.body)),
        RedefineSecurityDefinerFunction(REFUSE, from_key(REFUSE.body)),
        migrations.RunSQL(migrations.RunSQL.noop, LOCK),  # hacia atrás corre primero
    ]
