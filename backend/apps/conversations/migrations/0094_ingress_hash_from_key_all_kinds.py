"""F7-13d10 (#1388; ADR-032 §10): `webhook_ingress_insert` y `webhook_ingress_refuse` guardan
`sha256(provider || ':' || event_key)` en `payload_hash` para **todas** las clases de WhatsApp, no
solo para `contact_sync` y `other` (`0092`).

Un `status` es pequeño y predecible: su clave (`wa:status:<wamid>:<estado>`) y `received_at` dan
casi todo el payload, así que el teléfono de `recipient_id` se comprobaba con un `sha256`, o se
buscaba por fuerza bruta, durante los 90 días de la purga. Lo mismo, con más trabajo, un mensaje, un
eco, un trozo de historial o un `account_update`. Nada lee ese hash: la deduplicación es
`ON CONFLICT` por `(provider, event_key)` (y la comprobación de la clave anterior de la `0088`,
por `event_key`); la purga, el reclamo y el cierre no lo leen; solo `webhook_ingress_list` lo
devuelve. El hash de la clave cumple `webhook_ingress_shape_ck` y no dice nada que no diga ya la
clave, que el listado muestra en claro.

Mismos argumentos y mismo resultado: la imagen anterior sigue igual sobre el esquema nuevo (ADR-033
§7) y guarda también el hash nuevo. `CREATE OR REPLACE` en los dos sentidos: volver atrás deja los
cuerpos de la `0092`. La `0095` reescribe las filas que ya estaban. Instagram y Messenger usan las
funciones `_social` y van aparte (#1384).
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction

_0092 = import_module("apps.conversations.migrations.0092_ingress_hash_from_key")
INSERT, REFUSE = _0092.Migration.operations[1:3]
KEY = "encode(sha256(convert_to(p_provider || ':' || p_event_key, 'UTF8')), 'hex')"


def all_kinds(body: str) -> str:
    return _0092._0088._0073._swap(body, _0092.KEYED, KEY)  # type: ignore[no-any-return]


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0093_ingress_rehash_from_key"),
    ]

    operations = [
        migrations.RunSQL(_0092.LOCK, migrations.RunSQL.noop),
        RedefineSecurityDefinerFunction(INSERT, all_kinds(INSERT.body)),
        RedefineSecurityDefinerFunction(REFUSE, all_kinds(REFUSE.body)),
        migrations.RunSQL(migrations.RunSQL.noop, _0092.LOCK),  # hacia atrás corre primero
    ]
