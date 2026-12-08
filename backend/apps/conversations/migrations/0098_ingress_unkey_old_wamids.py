"""F7-13d11 (#1389): las filas de WhatsApp de clase `message`, `status` o `echo` recibidas hace más
de 8 días dejan de llevar el `wamid` en claro en la clave: pasan a `wa:<msg|status|echo>:legacy:<id
de la fila>`, y su `payload_hash` al de la clave nueva (`sha256(provider || ':' || event_key)`,
F7-13d10).

No se pasan al HMAC de la `0097`: el job de migraciones no tiene las claves maestras (ADR-022 §6,
ADR-002 §1.1). Una fila de más de 8 días ya no deduplica nada: Meta reintenta un evento como mucho
7 días. Las más recientes **siguen con el `wamid` en claro** en la clave (la imagen anterior, en
una vuelta atrás, y la comprobación de la `0097` las necesitan para reconocer un reenvío) hasta
que una migración posterior las reescriba igual, o la purga de 90 días las quite.

En su propia transacción, después de la `0097`, como la `0095`: `SHARE` espera a quien tiene filas
sin confirmar y frena a quien escribe mientras dura; como mucho 5 s esperando el bloqueo
(`lock_timeout`) y 15 s por sentencia (`statement_timeout`), o la migración falla sin cambiar nada
y se repite. Filas esperadas, antes de desplegar: `SELECT count(*) FROM webhook_ingress WHERE`
con la condición de `UNKEY`. Idempotente: una clave reescrita, o ya con el HMAC, no se toca
otra vez.
Hacia atrás no hace nada: el `wamid` no se puede rehacer, y una fila tan vieja no lo necesita.
"""

from django.db import migrations

NEW_KEY = "'wa:' || split_part(event_key, ':', 2) || ':legacy:' || id::text"
UNKEY = (
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '15s'",
    "LOCK TABLE public.webhook_ingress IN SHARE MODE",
    f"UPDATE public.webhook_ingress SET event_key = {NEW_KEY}, payload_hash ="  # noqa: S608
    f" encode(sha256(convert_to(provider || ':' || {NEW_KEY}, 'UTF8')), 'hex')"
    " WHERE platform = 'WHATSAPP' AND kind IN ('message', 'status', 'echo')"
    " AND received_at < now() - interval '8 days' AND event_key ~ '^wa:(msg|status|echo):'"
    " AND event_key !~ '^wa:(msg|status|echo):([0-9a-f]{32}(:|$)|legacy:)'",
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0097_ingress_keyed_wamid"),
    ]

    operations = [migrations.RunSQL(UNKEY, migrations.RunSQL.noop)]
