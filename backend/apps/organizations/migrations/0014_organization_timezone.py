"""F11-11 (#1217): la zona horaria de la organización (ADR-049 §5). Expandir sin contraer (ADR-033
§7): la columna nace NOT NULL con un default constante (`db_default`, sin reescribir la tabla), así
que la imagen anterior, que no la nombra al insertar ni al actualizar, sigue escribiendo; y el CHECK
solo pide la forma de un nombre IANA, que el default cumple. Que la zona exista lo valida la app."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0013_invitation_sends_guard"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="timezone",
            field=models.CharField(db_default="America/Lima", max_length=64),
        ),
        migrations.AddConstraint(
            model_name="organization",
            constraint=models.CheckConstraint(
                condition=models.Q(("timezone__regex", "^[A-Za-z][A-Za-z0-9_+/-]*$")),
                name="organizations_timezone_ck",
            ),
        ),
    ]
