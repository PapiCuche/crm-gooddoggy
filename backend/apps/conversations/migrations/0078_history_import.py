"""F7-13j (ADR-032 §8, E2 de D-COEX-02): importar el historial de la coexistencia.

- `channel_accounts.history_sync_state` (`NOT_REQUESTED` por omisión, también en la base) y
  `history_sync_progress` (0 a 100), como los describe #1322; `channel_accounts_history_ck`: los
  seis estados, y fuera de `COEXISTENCE` solo `NOT_REQUESTED` con 0. Nace `NOT VALID` (rige ya
  para toda fila nueva o modificada) y la `0079` lo valida. `crm_app` recibe `UPDATE` solo de
  esas dos columnas. Ninguna escritura de este cambio pone `REQUESTED`: lo hará el alta de #1322.
- `history_chunks`: un trozo importado por cuenta, fase y orden (solo cifras). RLS con FORCE, FK
  compuesta a la cuenta, y `crm_app` solo lee e inserta.
- `messages_history_guard` (INVOKER, `BEFORE INSERT` solo si `origin = 'HISTORY'`): un mensaje del
  historial solo entra en una conversación `CLOSED` de una cuenta viva en coexistencia cuyo
  historial se pidió (`REQUESTED`, `IN_PROGRESS` o `COMPLETE`), solo como entrante del cliente o
  saliente de la app del teléfono y con su id en su propio espacio (`hist:<wamid>`: lo que llega
  en vivo, un estado o un eco con el mismo id nunca lo encuentra). Si no, `23514`.

Desplegar y volver atrás (ADR-033 §7): las columnas tienen un valor por omisión constante (solo
catálogo); la imagen anterior no las nombra y escribe siempre `NOT_REQUESTED` y 0, que cumplen el
`CHECK`; nunca escribe `origin = 'HISTORY'`, así que el disparador no la toca. `lock_timeout` de
5 s en los dos sentidos. Hacia atrás se quitan el disparador, la tabla y las columnas (no hay
historial importado antes de F7-13k; volver atrás lo borraría).
"""

from typing import Any

from django.conf import settings
from django.db import migrations, models

import core.ids
from core.db.operations import CompositeTenantFK, EnableRLS

LOCK = "SET LOCAL lock_timeout = '5s'"
OPEN = "'REQUESTED', 'IN_PROGRESS', 'COMPLETE'"
STATES = f"'NOT_REQUESTED', 'DECLINED', 'EXPIRED', {OPEN}"
HISTORY_CK = (
    f"history_sync_state IN ({STATES}) AND history_sync_progress >= 0"
    " AND history_sync_progress <= 100 AND (connection_mode = 'COEXISTENCE'"
    " OR (history_sync_state = 'NOT_REQUESTED' AND history_sync_progress = 0))"
)
COLUMNS = (
    "ALTER TABLE public.channel_accounts"
    " ADD COLUMN history_sync_state varchar(16) NOT NULL DEFAULT 'NOT_REQUESTED',"
    " ADD COLUMN history_sync_progress smallint NOT NULL DEFAULT 0,"
    f" ADD CONSTRAINT channel_accounts_history_ck CHECK ({HISTORY_CK}) NOT VALID"
)
UNCOLUMNS = (
    "ALTER TABLE public.channel_accounts DROP CONSTRAINT channel_accounts_history_ck,"
    " DROP COLUMN history_sync_state, DROP COLUMN history_sync_progress"
)
GUARD = f"""
CREATE FUNCTION public.messages_history_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $fn$
BEGIN
    IF NOT ((NEW.direction = 'INBOUND' AND NEW.sender_type = 'CONTACT')
            OR (NEW.direction = 'OUTBOUND' AND NEW.sender_type = 'BUSINESS_APP'))
       OR NEW.external_message_id IS NULL OR left(NEW.external_message_id, 5) <> 'hist:'
       OR NOT EXISTS (
        SELECT 1 FROM public.channel_accounts a JOIN public.conversations c
          ON c.organization_id = a.organization_id AND c.channel_account_id = a.id
        WHERE a.organization_id = NEW.organization_id AND a.id = NEW.channel_account_id
          AND c.id = NEW.conversation_id AND c.status = 'CLOSED' AND a.deleted_at IS NULL
          AND a.connection_mode = 'COEXISTENCE' AND a.history_sync_state IN ({OPEN}))
    THEN
        RAISE EXCEPTION 'history message refused' USING ERRCODE = '23514',
            CONSTRAINT = 'messages_history_guard';
    END IF;
    RETURN NEW;
END
$fn$;
REVOKE ALL ON FUNCTION public.messages_history_guard() FROM PUBLIC;
CREATE TRIGGER messages_history_guard BEFORE INSERT ON public.messages
    FOR EACH ROW WHEN (NEW.origin = 'HISTORY') EXECUTE FUNCTION public.messages_history_guard();
"""  # noqa: S608 — solo constantes del módulo
UNGUARD = (
    "DROP TRIGGER messages_history_guard ON public.messages;"
    " DROP FUNCTION public.messages_history_guard()"
)


def _privileges(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    schema_editor.execute(
        f"GRANT UPDATE (history_sync_state, history_sync_progress) ON public.channel_accounts"
        f" TO {role}"
    )
    schema_editor.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON public.history_chunks FROM {role}")


def _unprivileges(apps: Any, schema_editor: Any) -> None:
    role = schema_editor.quote_name(settings.DB_APP_ROLE)
    schema_editor.execute(LOCK)
    schema_editor.execute(
        f"REVOKE UPDATE (history_sync_state, history_sync_progress) ON public.channel_accounts"
        f" FROM {role}"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0077_validate_phone_echo_media_edits"),
    ]

    operations = [
        migrations.RunSQL(LOCK, LOCK),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="channelaccount",
                    name="history_sync_progress",
                    field=models.SmallIntegerField(db_default=0, default=0),
                ),
                migrations.AddField(
                    model_name="channelaccount",
                    name="history_sync_state",
                    field=models.CharField(
                        db_default="NOT_REQUESTED", default="NOT_REQUESTED", max_length=16
                    ),
                ),
                migrations.AddConstraint(
                    model_name="channelaccount",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            ("history_sync_progress__gte", 0),
                            ("history_sync_progress__lte", 100),
                            (
                                "history_sync_state__in",
                                (
                                    "NOT_REQUESTED",
                                    "DECLINED",
                                    "EXPIRED",
                                    "REQUESTED",
                                    "IN_PROGRESS",
                                    "COMPLETE",
                                ),
                            ),
                            models.Q(
                                ("connection_mode", "COEXISTENCE"),
                                models.Q(
                                    ("history_sync_progress", 0),
                                    ("history_sync_state", "NOT_REQUESTED"),
                                ),
                                _connector="OR",
                            ),
                        ),
                        name="channel_accounts_history_ck",
                    ),
                ),
            ],
            database_operations=[migrations.RunSQL([LOCK, COLUMNS], [LOCK, UNCOLUMNS])],
        ),
        migrations.CreateModel(
            name="HistoryChunk",
            fields=[
                ("organization_id", models.UUIDField(db_index=True, editable=False)),
                (
                    "id",
                    models.UUIDField(
                        db_default=models.Func(function="uuidv7", output_field=models.UUIDField()),
                        default=core.ids.new_id,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("phase", models.SmallIntegerField()),
                ("chunk_order", models.IntegerField()),
                ("progress", models.SmallIntegerField()),
                ("threads", models.IntegerField()),
                ("messages", models.IntegerField()),
                ("contacts", models.IntegerField()),
                ("skipped", models.IntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "channel_account",
                    models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=models.deletion.PROTECT,
                        related_name="+",
                        to="conversations.channelaccount",
                    ),
                ),
            ],
            options={
                "db_table": "history_chunks",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization_id", "channel_account", "phase", "chunk_order"),
                        name="history_chunks_uq",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("chunk_order__gte", 0),
                            ("chunk_order__lte", 1000000),
                            ("contacts__gte", 0),
                            ("messages__gte", 0),
                            ("phase__gte", 0),
                            ("phase__lte", 2),
                            ("progress__gte", 0),
                            ("progress__lte", 100),
                            ("skipped__gte", 0),
                            ("threads__gte", 0),
                        ),
                        name="history_chunks_values_ck",
                    ),
                ],
            },
        ),
        EnableRLS("historychunk"),
        CompositeTenantFK(
            "historychunk", "channel_account", "channelaccount", "history_chunks_account_fk"
        ),
        migrations.RunPython(_privileges, _unprivileges),
        migrations.RunSQL([LOCK, GUARD], [LOCK, UNGUARD]),
    ]
