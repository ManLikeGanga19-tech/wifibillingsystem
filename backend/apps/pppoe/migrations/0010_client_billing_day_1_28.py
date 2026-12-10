# Billing day is 1-28 so it exists in every month. Production had no rows outside that
# range when this was written (checked 2026-12-10), but clamp any that exist anyway:
# below 1 -> 1, above 28 -> 28.

import django.core.validators
from django.db import migrations, models


def clamp_billing_day(apps, schema_editor):
    Client = apps.get_model("pppoe", "Client")
    Client.objects.filter(billing_day__lt=1).update(billing_day=1)
    Client.objects.filter(billing_day__gt=28).update(billing_day=28)


class Migration(migrations.Migration):

    dependencies = [
        ("pppoe", "0009_client_static_mac"),
    ]

    operations = [
        migrations.RunPython(clamp_billing_day, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="client",
            name="billing_day",
            field=models.PositiveSmallIntegerField(
                default=1,
                help_text="Day of month, 1-28",
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(28),
                ],
            ),
        ),
    ]
