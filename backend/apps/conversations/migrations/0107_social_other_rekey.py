"""F7b-04e (#1384): las filas de Instagram y Messenger de clase `other` que ya estaban dejan de
llevar el `sha256` sin clave del evento: la clave con la forma que daba la aplicación
(`fb:other:<cuenta>:<32 hex>`, `ig:…`) pasa a `<prefijo>:other:<cuenta>:legacy:<id de la fila>`, y
el `payload_hash` de todas ellas al de su clave (`sha256(provider || ':' || event_key)`, `0106`).

No se pasan al HMAC: el job de migraciones no tiene las claves maestras (ADR-022 §6). Al migrar,
la imagen nueva aún no sirve: todas esas claves son de la anterior. Perder la clave anterior solo
quita la deduplicación de la imagen anterior (en la ventana del despliegue o en una vuelta atrás):
un reenvío de Meta entra una vez más y se cierra `IGNORED` con su motivo, sin escribir nada del CRM;
la imagen nueva lo guardaría otra vez de todos modos, con su clave nueva. Solo queda fuera lo que la
imagen anterior guarde después de este bloqueo: conserva su resumen sin clave hasta la purga.

En su propia transacción, después de la `0106`, como la `0095` y la `0098`: `SHARE` espera a quien
tiene filas sin confirmar y frena a quien escribe mientras dura; como mucho 5 s esperando el bloqueo
(`lock_timeout`) y 15 s por sentencia (`statement_timeout`), o la migración falla sin cambiar nada y
se repite. Filas esperadas, antes de desplegar: `SELECT count(*) FROM webhook_ingress WHERE
platform IN ('MESSENGER', 'INSTAGRAM') AND kind = 'other'`. Idempotente: una clave ya reescrita no
tiene la forma anterior y su hash ya es el de la clave. Repetirla en cualquier orden (`migrate
conversations 0106` y luego `migrate`, o con la imagen nueva sirviendo) no toca una clave nueva: la
imagen nueva pone `k1:` delante del HMAC, y la forma anterior son 32 hexadecimales justo detrás de
la cuenta. Repetirla después de la ventana del despliegue quita también el resumen sin clave de lo
que la imagen anterior guardó tras el bloqueo. Hacia atrás no hace nada: el resumen anterior no se
puede rehacer, y la imagen anterior no lo necesita para funcionar.
"""

from django.db import migrations

OLD_SHAPE = "^(fb|ig):other:[^:]+:[0-9a-f]{32}$"
SOCIAL_OTHER = "platform IN ('MESSENGER', 'INSTAGRAM') AND kind = 'other'"
NEW_KEY = "left(event_key, 9) || split_part(event_key, ':', 3) || ':legacy:' || id::text"
KEY_HASH = "encode(sha256(convert_to(provider || ':' || event_key, 'UTF8')), 'hex')"
REKEY = (
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '15s'",
    "LOCK TABLE public.webhook_ingress IN SHARE MODE",
    f"UPDATE public.webhook_ingress SET event_key = {NEW_KEY}, payload_hash ="  # noqa: S608
    f" encode(sha256(convert_to(provider || ':' || {NEW_KEY}, 'UTF8')), 'hex')"
    f" WHERE {SOCIAL_OTHER} AND event_key ~ '{OLD_SHAPE}'",
    f"UPDATE public.webhook_ingress SET payload_hash = {KEY_HASH}"  # noqa: S608 — texto fijo
    f" WHERE {SOCIAL_OTHER} AND payload_hash <> {KEY_HASH}",
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0106_social_other_hash_from_key"),
    ]

    operations = [migrations.RunSQL(REKEY, migrations.RunSQL.noop)]
