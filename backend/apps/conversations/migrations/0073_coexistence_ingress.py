"""F7-13f (ADR-032 §3): la ingesta guarda y enruta los campos de la coexistencia.

- `webhook_ingress_insert` (de `0033`) y `webhook_ingress_refuse` (de `0033`) admiten las clases
  nuevas, de una lista cerrada: `echo`, `history`, `history_declined`, `contact_sync` y `account`.
- `webhook_ingress_mark` (de `0011`): un ítem cerrado `FAILED` con el motivo `NO_PROCESSOR` (un
  eco, un trozo de historial o un contacto cuyo procesador aún no existe, F7-13g…j) espera 6 h sin
  gastar un intento y sin fila en `webhook_failures`, como `RATE_LIMITED`: no se vacía, no muere
  ni alerta como un fallo. Solo para las clases de la coexistencia.
- `resolve_channel_accounts_by_parent` (nueva, ADR-002 §3.3): las cuentas vivas de WhatsApp de un
  WABA, solo `(organization_id, channel_account_id)`, para `account_update`, que no trae número.

Solo cambian cuerpos de funciones (un superconjunto de lo que escribe la imagen anterior) y se
añade una: la imagen anterior sigue igual sobre el esquema nuevo. Volver atrás deja las tres
funciones como estaban y quita la nueva.
"""

from importlib import import_module
from typing import Any

from django.db import migrations

from core.db.operations import SecurityDefinerFunction

LOCK = "SET LOCAL lock_timeout = '5s'"
PG = "pg_catalog, public, pg_temp"  # pg_temp al final (F3-52)
KINDS = "p_kind NOT IN ('message', 'status', 'other')"
NEW_KINDS = (
    "p_kind NOT IN ('message', 'status', 'other', 'echo', 'history', 'history_declined',"
    " 'contact_sync', 'account')"
)
LIMITED = "p_reason IS NOT DISTINCT FROM 'RATE_LIMITED'"
# Solo un ítem de la coexistencia (de su propia fila) espera su procesador; otro con ese motivo
# es un fallo normal: gasta intentos y deja su fila.
NO_PROCESSOR = (
    "coalesce(p_reason = 'NO_PROCESSOR' AND (SELECT k.kind FROM public.webhook_ingress k"
    " WHERE k.id = p_id) IN ('echo', 'history', 'history_declined', 'contact_sync'), false)"
)
DEFERRED = f"(coalesce(p_reason, '') = 'RATE_LIMITED' OR {NO_PROCESSOR})"
WAIT = f"next_attempt_at = CASE WHEN {DEFERRED}\n"
LONG_WAIT = (
    f"next_attempt_at = CASE WHEN {NO_PROCESSOR} THEN now() + interval '6 hours'\n"
    f"          WHEN {LIMITED}\n"
)


def _op(migration: str, name: str) -> SecurityDefinerFunction:
    module = import_module(f"apps.conversations.migrations.{migration}")
    found: SecurityDefinerFunction = next(
        op for op in module.Migration.operations if getattr(op, "name", None) == name
    )
    return found


def _swap(body: str, old: str, new: str, times: int = 1) -> str:
    if body.count(old) != times:
        raise ValueError(old)
    return body.replace(old, new)


def kinds(body: str) -> str:
    return _swap(body, KINDS, NEW_KINDS)


def deferral(body: str) -> str:
    return _swap(_swap(body, LIMITED, DEFERRED, 4), WAIT, LONG_WAIT)


class Replace(SecurityDefinerFunction):
    """Cambia el cuerpo de una función anterior, con el mismo propietario y los mismos permisos."""

    def __init__(self, old: SecurityDefinerFunction, change: Any) -> None:
        self.old = old
        super().__init__(old.name, old.arguments, old.argtypes, old.returns, change(old.body),
                         language=old.language, search_path=old.search_path)  # fmt: skip

    def deconstruct(self) -> tuple[str, list[Any], dict[str, Any]]:
        return (self.__class__.__name__, [self.old, None], {})

    # La versión anterior es a su vez un `Replace`: solo se borra y se crea esta firma, con la
    # operación base (la suya volvería a crear su propia versión anterior).
    def database_forwards(self, app_label: str, schema_editor: Any, *a: Any) -> None:
        SecurityDefinerFunction.database_backwards(self, app_label, schema_editor, *a)
        super().database_forwards(app_label, schema_editor, *a)

    def database_backwards(self, app_label: str, schema_editor: Any, *a: Any) -> None:
        super().database_backwards(app_label, schema_editor, *a)
        SecurityDefinerFunction.database_forwards(self.old, app_label, schema_editor, *a)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0072_coexistence_signup"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        Replace(_op("0033_webhook_ingress_refuse", "webhook_ingress_insert"), kinds),
        Replace(_op("0033_webhook_ingress_refuse", "webhook_ingress_refuse"), kinds),
        Replace(_op("0011_webhook_rate_limited_deferral", "webhook_ingress_mark"), deferral),
        # A lo sumo 101 filas (más de 100 es ambiguo para quien llama), solo los dos ids, solo
        # cuentas vivas de WhatsApp; quien llama decide si el WABA es de una sola organización y
        # filtra dentro de su tenant.
        SecurityDefinerFunction(
            "resolve_channel_accounts_by_parent",
            "p_platform text, p_waba_id text",
            "text, text",
            "TABLE (organization_id uuid, channel_account_id uuid)",
            "SELECT a.organization_id, a.id FROM public.channel_accounts a "
            "WHERE p_platform = 'WHATSAPP' AND a.platform = 'WHATSAPP' "
            "AND a.external_parent_id = p_waba_id AND a.deleted_at IS NULL "
            "ORDER BY a.organization_id, a.id LIMIT 101",
            search_path=PG,
        ),
        migrations.RunSQL(migrations.RunSQL.noop, LOCK),  # hacia atrás corre primero
    ]
