"""F7-13d11 (#1389; ADR-032 §10): la clave de un mensaje, un estado o un eco de WhatsApp lleva un
HMAC con clave del servidor del `wamid`, no el `wamid` en claro (que en la forma de Meta es base64
de un registro con el teléfono del cliente). `webhook_ingress_insert` y `webhook_ingress_refuse`
cambian con `CREATE OR REPLACE` (`RedefineSecurityDefinerFunction`), como en la `0088`.

Un ítem `message`, `status` o `echo` cuyo evento ya se guardó con la clave anterior no se guarda
otra vez con la nueva: devuelven `NULL`, como un duplicado. La clave anterior se rehace aquí, en
memoria, desde el payload: `wa:msg:`, `wa:echo:` o `wa:status:` y el `id` (y, en un estado, `:` y
`status`) codificados como `urllib.parse.quote(valor, safe="")` de la aplicación (cada byte UTF-8
fuera de `A-Za-z0-9_.-~` como `%XX`). Solo con un `id` (y un `status`) de texto y del tamaño que la
aplicación aceptaba (200 y 32 caracteres); si no, no se mira nada y nunca lanza un error nuevo. Si
el payload no coincide con lo que la aplicación codificó (un U+0000 que `ingress.clean` reescribe),
no hay coincidencia y el evento entra otra vez: lo procesa sin efecto (mensaje y eco por
`external_message_id`, estado monotónico).

La base no puede calcular el HMAC (no tiene la clave): la imagen anterior sobre el esquema nuevo
(ADR-033 §7) guarda su clave en claro, y la comprobación solo adelanta el `NULL` que daría
`ON CONFLICT`; un reenvío de un evento que la imagen nueva guardó con el HMAC entra otra vez y se
procesa sin efecto, como tras rotar la clave maestra (ADR-022 §5). Volver atrás deja los cuerpos de
la `0094`. Quitar la comprobación es una migración posterior, cuando no quede ninguna clave en
claro que un reenvío pueda necesitar.
"""

from importlib import import_module

from django.db import migrations

from core.db.operations import RedefineSecurityDefinerFunction

LOCK = "SET LOCAL lock_timeout = '5s'"
_0094 = import_module("apps.conversations.migrations.0094_ingress_hash_from_key_all_kinds")
INSERT, REFUSE = (
    next(op for op in _0094.Migration.operations if getattr(op, "name", None) == name)
    for name in ("webhook_ingress_insert", "webhook_ingress_refuse")
)
SAFE = (
    "b BETWEEN 48 AND 57 OR b BETWEEN 65 AND 90 OR b BETWEEN 97 AND 122 OR b IN (45, 46, 95, 126)"
)


def quoted(value: str) -> str:
    """`quote(value, safe="")` de Python en SQL: cada byte UTF-8, en orden. Vacío da `NULL`."""
    data = f"convert_to({value}, 'UTF8')"
    return (
        f"(SELECT string_agg(CASE WHEN {SAFE} THEN chr(b)"  # noqa: S608 — texto fijo
        " ELSE '%%' || upper(lpad(to_hex(b), 2, '0')) END, '' ORDER BY i)"
        f" FROM (SELECT i, get_byte({data}, i) AS b"
        f" FROM generate_series(0, octet_length({data}) - 1) AS i) AS q)"
    )


LEGACY = (
    "CASE p_kind WHEN 'message' THEN 'wa:msg:' WHEN 'echo' THEN 'wa:echo:' ELSE 'wa:status:' END"
    f" || {quoted("(p_payload->>'id')")} || CASE WHEN p_kind = 'status'"
    f" THEN ':' || {quoted("(p_payload->>'status')")} ELSE '' END"
)
AT = "  INSERT INTO public.webhook_ingress\n"
SEEN = (
    "  IF p_kind IN ('message', 'status', 'echo') AND jsonb_typeof(p_payload->'id') = 'string'\n"
    "     AND (p_kind <> 'status' OR jsonb_typeof(p_payload->'status') = 'string') THEN\n"
    "    IF length(p_payload->>'id') BETWEEN 1 AND 200\n"
    "       AND (p_kind <> 'status' OR length(p_payload->>'status') BETWEEN 1 AND 32) THEN\n"
    "      IF EXISTS (SELECT 1 FROM public.webhook_ingress o\n"
    "         WHERE o.provider = p_provider AND o.event_key = LEGACY)\n"
    "      THEN RETURN NULL; END IF;\n"
    "    END IF;\n"
    "  END IF;\n"
).replace("LEGACY", LEGACY)


def legacy_seen(body: str) -> str:
    return _0094._0092._0088._0073._swap(body, AT, SEEN + AT)  # type: ignore[no-any-return]


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0095_ingress_rehash_all_kinds"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        RedefineSecurityDefinerFunction(INSERT, legacy_seen(INSERT.body)),
        RedefineSecurityDefinerFunction(REFUSE, legacy_seen(REFUSE.body)),
        migrations.RunSQL(migrations.RunSQL.noop, LOCK),  # hacia atrás corre primero
    ]
