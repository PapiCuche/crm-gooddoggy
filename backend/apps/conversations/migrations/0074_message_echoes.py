"""F7-13g (ADR-032 §4): los ecos de la app WhatsApp Business del teléfono en `messages`.

- `sender_type` admite `BUSINESS_APP` (alguien del negocio desde el teléfono, sin usuario del CRM):
  la columna pasa de `varchar(8)` a `varchar(16)`.
- `origin` (`CRM` por omisión | `PHONE_APP` | `HISTORY`): de dónde entró el mensaje al CRM.
- `phone_alert` (`CONTACT_BLOCKED` | `CONSENT_REVOKED`, solo con `PHONE_APP`): un eco a un cliente
  bloqueado o dado de baja, que se guarda igual y se marca.
- `messages_unsupported_ck` admite `UNSUPPORTED` saliente solo con `origin` `PHONE_APP` o `HISTORY`;
  `messages_origin_ck`: `BUSINESS_APP` nunca es `CRM` y un eco es siempre `BUSINESS_APP` saliente.

Solo catálogo, sin reescribir ni recorrer la tabla, en una sola sentencia con `lock_timeout` de
5 s: ampliar un `varchar` no reescribe, pero PostgreSQL vuelve a comprobar (recorre la tabla con el
bloqueo exclusivo) cada `CHECK` válido que nombra la columna. Por eso los cuatro que nombran
`sender_type` (`sender`, `contact`, `internal`, `sender_user`) se quitan y vuelven `NOT VALID`
(rigen ya para toda fila nueva o modificada), con los nuevos; la `0075` los valida sin impedir leer
ni escribir. Las columnas nuevas tienen un valor por omisión constante o nulo (solo catálogo) y no
entran en el `UPDATE` por columnas de `crm_app` (`0002`): nadie las reescribe.

Desplegar y volver atrás (ADR-033 §7): la imagen anterior no conoce las columnas nuevas; lo que
escribe (`origin` por omisión `CRM`, `phone_alert` nulo, nunca `BUSINESS_APP`) cumple todos los
`CHECK` nuevos. Hacia atrás: los `CHECK` y la columna como estaban (falla si ya hay un eco: no se
pierde nada en silencio)."""

from django.db import migrations, models

LOCK = "SET LOCAL lock_timeout = '5s'"
T = "public.messages"
SENDER_OLD = "sender_type IN ('CONTACT', 'USER', 'AI_AGENT', 'SYSTEM')"
SENDER_NEW = "sender_type IN ('CONTACT', 'USER', 'AI_AGENT', 'SYSTEM', 'BUSINESS_APP')"
KEPT = {  # los que nombran `sender_type` y no cambian: vuelven iguales, `NOT VALID`
    "messages_contact_ck": "(direction = 'INBOUND' AND sender_type = 'CONTACT')"
    " OR (direction <> 'INBOUND' AND sender_type <> 'CONTACT')",
    "messages_internal_ck": "direction <> 'INTERNAL' OR (external_message_id IS NULL"
    " AND sender_type IN ('USER', 'AI_AGENT', 'SYSTEM'))",
    "messages_sender_user_ck": "(sender_type = 'USER' AND sender_user_id IS NOT NULL)"
    " OR (sender_type <> 'USER' AND sender_user_id IS NULL)",
}
UNSUPPORTED_OLD = "message_type NOT IN ('UNSUPPORTED', 'AUDIO', 'VIDEO') OR direction = 'INBOUND'"
UNSUPPORTED_NEW = (
    f"{UNSUPPORTED_OLD} OR (message_type = 'UNSUPPORTED' AND origin IN ('PHONE_APP', 'HISTORY'))"
)
ORIGIN = (
    "origin IN ('CRM', 'PHONE_APP', 'HISTORY')"
    " AND (sender_type <> 'BUSINESS_APP' OR origin <> 'CRM')"
    " AND (origin <> 'PHONE_APP' OR (sender_type = 'BUSINESS_APP' AND direction = 'OUTBOUND'))"
)
ALERT = (
    "phone_alert IS NULL OR (origin = 'PHONE_APP'"
    " AND phone_alert IN ('CONTACT_BLOCKED', 'CONSENT_REVOKED'))"
)


def _checks(checks: dict[str, str], tail: str) -> str:
    return ", ".join(f"ADD CONSTRAINT {name} CHECK ({sql}){tail}" for name, sql in checks.items())


DROP_ALL = ", ".join(
    f"DROP CONSTRAINT {n}" for n in ("messages_sender_ck", "messages_unsupported_ck", *KEPT)
)
FORWARD = (
    f"ALTER TABLE {T} {DROP_ALL}, ALTER COLUMN sender_type TYPE varchar(16),"
    " ADD COLUMN origin varchar(16) NOT NULL DEFAULT 'CRM',"
    " ADD COLUMN phone_alert varchar(16) NULL, "
    + _checks(
        {
            "messages_sender_ck": SENDER_NEW,
            "messages_unsupported_ck": UNSUPPORTED_NEW,
            **KEPT,
            "messages_origin_ck": ORIGIN,
            "messages_phone_alert_ck": ALERT,
        },
        " NOT VALID",
    )  # fmt: skip
)
BACKWARD = (
    f"ALTER TABLE {T} DROP CONSTRAINT messages_origin_ck, DROP CONSTRAINT messages_phone_alert_ck,"
    f" {DROP_ALL}, DROP COLUMN origin, DROP COLUMN phone_alert,"
    " ALTER COLUMN sender_type TYPE varchar(8), "
    + _checks(
        {"messages_sender_ck": SENDER_OLD, "messages_unsupported_ck": UNSUPPORTED_OLD, **KEPT}, ""
    )
)


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0073_coexistence_ingress"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(model_name="message", name="messages_sender_ck"),
                migrations.RemoveConstraint(model_name="message", name="messages_unsupported_ck"),
                migrations.AddField(
                    model_name="message",
                    name="origin",
                    field=models.CharField(
                        choices=[
                            ("CRM", "Crm"),
                            ("PHONE_APP", "Phone App"),
                            ("HISTORY", "History"),
                        ],
                        db_default="CRM",
                        max_length=16,
                    ),
                ),
                migrations.AddField(
                    model_name="message",
                    name="phone_alert",
                    field=models.CharField(blank=True, max_length=16, null=True),
                ),
                migrations.AlterField(
                    model_name="message",
                    name="sender_type",
                    field=models.CharField(
                        choices=[
                            ("CONTACT", "Contact"),
                            ("USER", "User"),
                            ("AI_AGENT", "Ai Agent"),
                            ("SYSTEM", "System"),
                            ("BUSINESS_APP", "Business App"),
                        ],
                        max_length=16,
                    ),  # fmt: skip
                ),
                migrations.AddConstraint(
                    model_name="message",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            sender_type__in=[
                                "CONTACT",
                                "USER",
                                "AI_AGENT",
                                "SYSTEM",
                                "BUSINESS_APP",
                            ]
                        ),
                        name="messages_sender_ck",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="message",
                    constraint=models.CheckConstraint(
                        condition=~models.Q(message_type__in=("UNSUPPORTED", "AUDIO", "VIDEO"))
                        | models.Q(direction="INBOUND")
                        | models.Q(message_type="UNSUPPORTED", origin__in=("PHONE_APP", "HISTORY")),
                        name="messages_unsupported_ck",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="message",
                    constraint=models.CheckConstraint(
                        condition=models.Q(origin__in=["CRM", "PHONE_APP", "HISTORY"])
                        & (~models.Q(sender_type="BUSINESS_APP") | ~models.Q(origin="CRM"))
                        & (
                            ~models.Q(origin="PHONE_APP")
                            | models.Q(sender_type="BUSINESS_APP", direction="OUTBOUND")
                        ),
                        name="messages_origin_ck",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="message",
                    constraint=models.CheckConstraint(
                        condition=models.Q(phone_alert__isnull=True)
                        | models.Q(
                            origin="PHONE_APP",
                            phone_alert__in=("CONTACT_BLOCKED", "CONSENT_REVOKED"),
                        ),
                        name="messages_phone_alert_ck",
                    ),
                ),
            ],
            database_operations=[migrations.RunSQL([LOCK, FORWARD], [LOCK, BACKWARD])],
        ),
    ]
