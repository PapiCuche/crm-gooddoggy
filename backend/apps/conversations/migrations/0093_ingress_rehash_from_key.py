"""F7-13d9 (#1376): las filas de WhatsApp de clase `contact_sync` u `other` que ya estaban pasan
al `payload_hash` de la `0092`, `sha256(provider || ':' || event_key)`: no queda ningún resumen sin
clave de su payload.

En su propia transacción, después de la `0092`: una llamada que empezó con el cuerpo de la `0088`
puede no haber confirmado aún su fila. `SHARE` espera a quien tiene filas sin confirmar (y frena a
quien escribe mientras dura; como mucho 5 s de espera por `lock_timeout`, o la migración falla y
se repite). Solo queda fuera una llamada que empezó con el cuerpo anterior y llega a su `INSERT`
después de este bloqueo; esa fila se purga a los 90 días como todas.

Coste: una pasada por la tabla, acotada por la purga de 90 días. Idempotente: repetirla no cambia
ninguna fila. Hacia atrás no hace nada (el resumen anterior no se puede rehacer ni hace falta).
"""

from django.db import migrations

KEY_HASH = "encode(sha256(convert_to(provider || ':' || event_key, 'UTF8')), 'hex')"
REHASH = (
    "SET LOCAL lock_timeout = '5s'",
    "LOCK TABLE public.webhook_ingress IN SHARE MODE",
    f"UPDATE public.webhook_ingress SET payload_hash = {KEY_HASH}"  # noqa: S608 — texto fijo
    " WHERE platform = 'WHATSAPP' AND kind IN ('contact_sync', 'other')"
    f" AND payload_hash <> {KEY_HASH}",
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0092_ingress_hash_from_key"),
    ]

    operations = [migrations.RunSQL(REHASH, migrations.RunSQL.noop)]
