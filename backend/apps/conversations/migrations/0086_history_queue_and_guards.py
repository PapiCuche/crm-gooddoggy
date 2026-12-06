"""F7-13j2 (ADR-032 §8): la cola propia del historial y dos reglas más de la base para lo importado.

- `webhook_ingress_claim_kinds(limit, lease, history)` (nueva, `SECURITY DEFINER`, mismos
  propietario, `search_path` y permisos que la de `0042`): la misma reclamación, solo de los trozos
  del historial (`history`, `history_declined`) con `true` o solo de lo demás con `false`. La
  función de `0042` no cambia: la imagen anterior la sigue usando para todo, y un ítem reclamado
  por una ya no lo ve la otra hasta que caduque su reclamo.
- `messages_hist_prefix_ck`: el prefijo `hist:` solo en un mensaje `HISTORY`. Nace `NOT VALID`
  (rige ya para toda fila nueva) y la `0087` lo valida. Nada de lo que escribe la imagen anterior
  lo incumple (un id en vivo con ese prefijo necesita un webhook firmado por Meta).
- `messages_history_guard`: además, la conversación no tiene ningún mensaje que no sea `HISTORY`
  (ni nota interna): lo importado entra solo en la conversación del historial, nunca en una viva
  ya cerrada. La imagen anterior solo escribe ahí.

Solo catálogo con `lock_timeout` de 5 s. Volver atrás quita la función y el `CHECK` y deja el
disparador como en la `0078`.
"""

from importlib import import_module

from django.db import migrations, models

from core.db.operations import SecurityDefinerFunction

LOCK = "SET LOCAL lock_timeout = '5s'"
_0042 = import_module("apps.conversations.migrations.0042_social_ingress")
_0078 = import_module("apps.conversations.migrations.0078_history_import")
DUE = "    WHERE (w.status IN ('RECEIVED', 'FAILED') AND w.next_attempt_at <= now())\n"
KINDS = (  # la clase, y entre paréntesis las dos condiciones de antes (un `OR`)
    "    WHERE (w.kind IN ('history', 'history_declined')) = coalesce(p_history, false)\n"
    "      AND ((w.status IN ('RECEIVED', 'FAILED') AND w.next_attempt_at <= now())\n"
)
EXPIRED = "AND w.claimed_until < now())\n    ORDER BY"
CHECK = (
    "ALTER TABLE public.messages ADD CONSTRAINT messages_hist_prefix_ck CHECK (origin = 'HISTORY'"
    " OR external_message_id IS NULL OR left(external_message_id, 5) <> 'hist:') NOT VALID"
)
UNCHECK = "ALTER TABLE public.messages DROP CONSTRAINT messages_hist_prefix_ck"
OLD_GUARD = _0078.GUARD.split("REVOKE ALL")[0].replace(
    "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"
)
ONLY_HISTORY = (
    "a.history_sync_state IN ({OPEN}))\n"
    "       OR EXISTS (SELECT 1 FROM public.messages m WHERE m.conversation_id"
    " = NEW.conversation_id\n          AND m.organization_id = NEW.organization_id"
    " AND m.origin <> 'HISTORY' AND m.direction <> 'INTERNAL')"
)


def _swap(body: str, old: str, new: str) -> str:
    if body.count(old) != 1:
        raise ValueError(old)
    return body.replace(old, new)


GUARD = _swap(
    OLD_GUARD, f"a.history_sync_state IN ({_0078.OPEN}))", ONLY_HISTORY.format(OPEN=_0078.OPEN)
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0085_messages_live_conversation_idx"),
    ]

    operations = [
        migrations.RunSQL(LOCK, LOCK),
        SecurityDefinerFunction(
            "webhook_ingress_claim_kinds",
            "p_limit integer, p_lease_seconds integer, p_history boolean",
            "integer, integer, boolean",
            _0042.OLD.returns.removesuffix(")") + ", platform text, routing_id text)",
            _swap(
                _swap(_0042.platform(_0042.OLD.body), DUE, KINDS),
                EXPIRED,
                EXPIRED.replace(")", "))", 1),
            ),
            language=_0042.OLD.language,
            search_path=_0042.OLD.search_path,
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddConstraint(
                    model_name="message",
                    constraint=models.CheckConstraint(
                        condition=models.Q(origin="HISTORY")
                        | ~models.Q(external_message_id__startswith="hist:"),
                        name="messages_hist_prefix_ck",
                    ),
                ),
            ],
            database_operations=[migrations.RunSQL([LOCK, CHECK], [LOCK, UNCHECK])],
        ),
        migrations.RunSQL([LOCK, GUARD], [LOCK, OLD_GUARD]),
    ]
