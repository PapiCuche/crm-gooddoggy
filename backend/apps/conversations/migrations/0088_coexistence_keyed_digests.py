"""F7-13d4 (#1360; ADR-032 §10): el resumen del BSUID en la clave de un contacto pasa a ser un HMAC
con clave del servidor (`core.sealed.digest`), y las funciones que la `0073` y la `0084` cambiaron
borrando y creando se cambian ya con `CREATE OR REPLACE` (`RedefineSecurityDefinerFunction`): nunca
dejan de existir, conservan su OID y se vuelven a fijar el propietario y los permisos.

- `webhook_ingress_insert` y `webhook_ingress_refuse` (cuerpos de la `0073`): un ítem
  `contact_sync` cuyo contacto ya se guardó con la clave anterior (`sha256` sin clave del BSUID)
  no se guarda otra vez con la nueva: devuelven `NULL`, como un duplicado. La clave anterior se
  calcula aquí, en memoria, con lo mismo que la calculaba la aplicación: el número y, del payload,
  `contact.user_id`, `action` y `metadata.timestamp`. Si falta algo, no hay clave anterior y no se
  mira nada; nunca lanza un error nuevo. Sirve mientras pueda quedar una fila con la clave
  anterior: 90 días desde el despliegue (el tope de `webhook_ingress_purge`; Meta reintenta 7).
  Quitarlo es una migración posterior.
- `webhook_ingress_mark`: el mismo cuerpo de la `0084`, ahora definido en su sitio.

La imagen anterior sigue igual sobre el esquema nuevo (ADR-033 §7): su clave es la anterior, así que
la comprobación solo adelanta el `NULL` que daría `ON CONFLICT`. Volver atrás deja los cuerpos de
la `0073` y la `0084`, también con `CREATE OR REPLACE`.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction

LOCK = "SET LOCAL lock_timeout = '5s'"
_0073 = import_module("apps.conversations.migrations.0073_coexistence_ingress")
INSERT = _0073._op("0073_coexistence_ingress", "webhook_ingress_insert")
REFUSE = _0073._op("0073_coexistence_ingress", "webhook_ingress_refuse")
MARK = _0073._op("0084_coexistence_limits", "webhook_ingress_mark")
# La clave de F7-13f a F7-13d5: `wa:contact:<número>:<sha256(user_id)[:32]>:<acción>:<hora>`.
LEGACY = (
    "'wa:contact:' || p_phone_number_id || ':'"
    " || left(encode(sha256(convert_to(p_payload->'contact'->>'user_id', 'UTF8')), 'hex'), 32)"
    " || ':' || (p_payload->>'action') || ':' || (p_payload->'metadata'->>'timestamp')"
)
AT = "  INSERT INTO public.webhook_ingress\n"
SEEN = (
    "  IF p_kind = 'contact_sync' AND EXISTS (SELECT 1 FROM public.webhook_ingress o\n"
    "     WHERE o.provider = p_provider AND o.event_key = LEGACY)\n"
    "  THEN RETURN NULL; END IF;\n"
).replace("LEGACY", LEGACY)


def legacy_seen(body: str) -> str:
    return _0073._swap(body, AT, SEEN + AT)  # type: ignore[no-any-return]


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0087_validate_history_queue_and_guards"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        RedefineSecurityDefinerFunction(INSERT, legacy_seen(INSERT.body)),
        RedefineSecurityDefinerFunction(REFUSE, legacy_seen(REFUSE.body)),
        RedefineSecurityDefinerFunction(MARK, MARK.body),
        migrations.RunSQL(migrations.RunSQL.noop, LOCK),  # hacia atrás corre primero
    ]
