from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0015_verified_funds"),
    ]

    operations = [
        migrations.AddField(
            model_name="topup",
            name="channel",
            field=models.CharField(
                choices=[("stk", "M-Pesa (phone)"), ("b2b", "M-Pesa business till")],
                db_index=True,
                default="stk",
                max_length=3,
            ),
        ),
        migrations.AlterField(
            model_name="topup",
            name="phone",
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.AddField(
            model_name="topup",
            name="till",
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.AddField(
            model_name="topup",
            name="request_ref_id",
            field=models.CharField(
                blank=True, default=None, max_length=64, null=True, unique=True
            ),
        ),
        migrations.AddField(
            model_name="topup",
            name="verified_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="topup",
            name="verification_attempts",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="topup",
            name="verification_note",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="topup",
            name="status_conversation_id",
            field=models.CharField(blank=True, db_index=True, max_length=100),
        ),
        migrations.AddField(
            model_name="topup",
            name="status_requested_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
