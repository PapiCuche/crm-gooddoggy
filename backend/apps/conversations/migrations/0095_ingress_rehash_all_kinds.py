"""F7-13d10 (#1388): las filas de WhatsApp que ya estaban, de cualquier clase, pasan al
`payload_hash` de la `0094`, `sha256(provider || ':' || event_key)`: no queda ningún resumen sin
clave de su payload. Las de Instagram y Messenger no se tocan (#1384).

En su propia transacción, después de la `0094`, como la `0093`: `SHARE` espera a quien tiene filas
sin confirmar y frena a quien escribe mientras dura. Acotada en tiempo: como mucho 5 s esperando el
bloqueo (`lock_timeout`) y 15 s por sentencia (`statement_timeout`), así que la ingesta nunca queda
parada más de unos 20 s; si se pasa, la migración falla sin cambiar nada (la `0094` ya quedó
aplicada y la imagen anterior sigue sirviendo) y se repite. Solo queda fuera una llamada que
empezó con el cuerpo anterior y llega a su `INSERT` después de este bloqueo; se purga a los 90 días.

Filas esperadas: las de WhatsApp de la tabla, acotadas por la purga de 90 días, menos los
`contact_sync` y `other` que ya reescribió la `0093` (`SELECT count(*) FROM webhook_ingress WHERE
platform = 'WHATSAPP' AND payload_hash <> <hash de la clave>`, antes de desplegar). Idempotente:
repetirla no cambia ninguna fila. Hacia atrás no hace nada (el resumen anterior no se puede rehacer
ni hace falta).
"""

from django.db import migrations

KEY_HASH = "encode(sha256(convert_to(provider || ':' || event_key, 'UTF8')), 'hex')"
REHASH = (
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '15s'",
    "LOCK TABLE public.webhook_ingress IN SHARE MODE",
    f"UPDATE public.webhook_ingress SET payload_hash = {KEY_HASH}"  # noqa: S608 — texto fijo
    f" WHERE platform = 'WHATSAPP' AND payload_hash <> {KEY_HASH}",
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0094_ingress_hash_from_key_all_kinds"),
    ]

    operations = [migrations.RunSQL(REHASH, migrations.RunSQL.noop)]
