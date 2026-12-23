"""Pay-any-day billing option, and repair next_due_date on existing clients.

Until now a payment settled the invoice but left next_due_date on that invoice's DUE date,
so a paid-up client kept showing (and being reminded about) a date in the past — e.g. a
client paid through 15 Jan still showed "next billing 19 Dec". Recompute it from the
invoices: the oldest open invoice's due date, or the day after the last invoiced period.
Zero-amount invoices (free plans) can never be paid, so they are settled here too.
"""

from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone

OPEN = ("unpaid", "overdue")


def repair(apps, schema_editor):
    Client = apps.get_model("pppoe", "Client")
    Invoice = apps.get_model("pppoe", "Invoice")
    Invoice.objects.filter(status__in=OPEN, amount=0).update(
        status="paid", paid_at=timezone.now()
    )
    for client in Client.objects.filter(invoices__isnull=False).distinct().iterator():
        inv = Invoice.objects.filter(client=client)
        open_inv = inv.filter(status__in=OPEN).order_by("period_start").first()
        if open_inv is not None:
            due = open_inv.due_date
        else:
            last = inv.order_by("-period_end").first()
            due = last.period_end + timedelta(days=1)
        if client.next_due_date != due:
            Client.objects.filter(pk=client.pk).update(next_due_date=due)


class Migration(migrations.Migration):
    dependencies = [("pppoe", "0010_client_billing_day_1_28")]

    operations = [
        migrations.AddField(
            model_name="pppoesettings",
            name="cycle_starts_on_payment",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(repair, migrations.RunPython.noop),
    ]
