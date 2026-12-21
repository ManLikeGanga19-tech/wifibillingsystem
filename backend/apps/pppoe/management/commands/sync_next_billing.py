"""One-off repair: settle invoices already paid for, and correct each client's next billing.

Before the fix, paying never moved next_due_date (a paid-up client kept showing the deadline
of the bill they had just paid, and could be SMS-reminded about it), and paying one month of
two owed left both invoices open. New payments are handled correctly now; this repairs the
records that already exist. Run once after deploying:

    python manage.py sync_next_billing --dry-run      # see what would change
    python manage.py sync_next_billing                # apply, all ISPs
    python manage.py sync_next_billing --operator homelink
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.pppoe.models import Client
from apps.pppoe.services import settle_open_invoices


class Command(BaseCommand):
    help = "Settle covered PPPoE invoices and correct each client's next billing date."

    def add_arguments(self, parser):
        parser.add_argument("--operator", help="Only this ISP (slug). Default: every ISP.")
        parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")

    def handle(self, *args, operator=None, dry_run=False, **opts):
        clients = Client.objects.select_related("operator").order_by("operator__slug", "pk")
        if operator:
            clients = clients.filter(operator__slug=operator)
        changed = 0
        for client in clients.iterator():
            # Dry run does the real work inside a transaction and rolls it back, so the
            # report is exactly what the live run would do.
            with transaction.atomic():
                locked = Client.objects.select_for_update().get(pk=client.pk)
                before = locked.next_due_date
                settled = settle_open_invoices(locked)
                after = locked.next_due_date
                if dry_run:
                    transaction.set_rollback(True)
            if settled or before != after:
                changed += 1
                paid = ", ".join(i.number for i in settled)
                self.stdout.write(
                    f"{client.operator.slug} {client.account_number} {client.full_name}: "
                    f"next billing {before} -> {after}"
                    + (f"; settled {paid}" if paid else "")
                )
        verb = "Would change" if dry_run else "Changed"
        self.stdout.write(self.style.SUCCESS(f"{verb} {changed} client(s)."))
