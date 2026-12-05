"""F7-13d (ADR-032 §1.2 y §2): el alta en coexistencia con la app WhatsApp Business.

- `connection_mode` (`CLOUD_API` por omisión, también en la base: el `INSERT` de la imagen
  anterior, que no la nombra, sigue valiendo) y `coexistence_onboarded_at`, la hora del alta.
  `crm_app` tiene `UPDATE` solo por columna (`0006`) y no recibe ninguna de las dos: se fijan al
  conectar.
- `channel_accounts_mode_ck`: la coexistencia, solo en WhatsApp y con su hora de alta. Toda fila
  existente (y toda escritura de la imagen anterior) es `CLOUD_API` sin hora: cumple.
- `channel_accounts_detail_ck` admite `APP_DISCONNECTED` (lo escribe F7-13f).
- `channel_accounts_coex_waba_owner_ex`: el WABA de una cuenta viva en coexistencia es de una sola
  organización. Solo compara cuentas `COEXISTENCE`, que la imagen anterior nunca escribe y de las
  que hoy no hay ninguna: se crea sin rechazar filas existentes.

`channel_accounts` tiene pocas filas: los `CHECK` se validan aquí con `lock_timeout` de 5 s. Hacia
atrás se borran las restricciones y las columnas (no hay cuentas en coexistencia antes de F7-13k);
el `CHECK` del detalle anterior falla si ya hay un `APP_DISCONNECTED` (no se pierde nada).
"""

import django.contrib.postgres.constraints
from django.db import migrations, models

LOCK = "SET LOCAL lock_timeout = '5s'"


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0071_conversations_platform_index"),
    ]

    operations = [
        migrations.RunSQL(LOCK, migrations.RunSQL.noop),
        migrations.RemoveConstraint(
            model_name="channelaccount",
            name="channel_accounts_detail_ck",
        ),
        migrations.AddField(
            model_name="channelaccount",
            name="coexistence_onboarded_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="channelaccount",
            name="connection_mode",
            field=models.CharField(db_default="CLOUD_API", default="CLOUD_API", max_length=16),
        ),
        migrations.AddConstraint(
            model_name="channelaccount",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("status_detail__isnull", True),
                    (
                        "status_detail__in",
                        (
                            "TOKEN_INVALID",
                            "WEBHOOK_NOT_SEEN",
                            "QUALITY_LOW",
                            "LIMIT_REACHED",
                            "DISCONNECTED_BY_ADMIN",
                            "PROVIDER_ERROR",
                            "MESSAGES_ACCESS_OFF",
                            "PAGE_NOT_SUBSCRIBED",
                            "APP_DISCONNECTED",
                        ),
                    ),
                    _connector="OR",
                ),
                name="channel_accounts_detail_ck",
            ),
        ),
        migrations.AddConstraint(
            model_name="channelaccount",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("coexistence_onboarded_at", None), ("connection_mode", "CLOUD_API")),
                    models.Q(
                        ("coexistence_onboarded_at__isnull", False),
                        ("connection_mode", "COEXISTENCE"),
                        ("platform", "WHATSAPP"),
                    ),
                    _connector="OR",
                ),
                name="channel_accounts_mode_ck",
            ),
        ),
        migrations.AddConstraint(
            model_name="channelaccount",
            constraint=django.contrib.postgres.constraints.ExclusionConstraint(
                condition=models.Q(
                    ("connection_mode", "COEXISTENCE"),
                    ("deleted_at__isnull", True),
                    ("platform", "WHATSAPP"),
                ),
                expressions=[("external_parent_id", "="), ("organization_id", "<>")],
                name="channel_accounts_coex_waba_owner_ex",
            ),
        ),
    ]
