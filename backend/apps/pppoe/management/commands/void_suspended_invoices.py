"""One-off clean-up: cancel invoices issued to lines while they were SUSPENDED.

Until the fix, the daily run kept invoicing suspended clients, so a customer cut off in
January owed three months by March. New cases cannot happen any more (suspended lines are
not billed, and a payment voids any stragglers), but the balances customers SEE today are
still inflated. Run this once after deploying:

    python manage.py void_suspended_invoices --dry-run      # see what would change
    python manage.py void_suspended_invoices                # apply, all ISPs
    python manage.py void_suspended_invoices --operator homelink
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.pppoe.models import Client, Invoice
from apps.pppoe.services import _suspended_since, void_invoices_issued_while_suspended


class Command(BaseCommand):
    help = "Cancel open invoices issued to PPPoE clients after they were suspended."

    def add_arguments(self, parser):
        parser.add_argument("--operator", help="Only this ISP (slug). Default: every ISP.")
        parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")

    def handle(self, *args, operator=None, dry_run=False, **opts):
        clients = Client.objects.filter(status=Client.Status.SUSPENDED).select_related(
            "operator"
        )
        if operator:
            clients = clients.filter(operator__slug=operator)
        touched, total = 0, Decimal("0")
        for client in clients.iterator():
            if dry_run:
                since = _suspended_since(client)
                if since is None:
                    continue
                stale = client.invoices.filter(
                    status__in=Invoice.OPEN_STATUSES, issued_at__gt=since
                )
                amount = sum((i.amount for i in stale), Decimal("0"))
            else:
                with transaction.atomic():
                    locked = Client.objects.select_for_update().get(pk=client.pk)
                    amount = void_invoices_issued_while_suspended(locked)
            if amount:
                touched += 1
                total += amount
                self.stdout.write(
                    f"{client.operator.slug} {client.account_number}: KES {amount} "
                    f"{'would be ' if dry_run else ''}credited back"
                )
        verb = "Would void" if dry_run else "Voided"
        self.stdout.write(self.style.SUCCESS(f"{verb} KES {total} across {touched} client(s)."))
