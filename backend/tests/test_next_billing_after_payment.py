"""After a client pays, "next billing" shows when they next owe, not the bill they paid.

Issuing an invoice set next_due_date to that invoice's due date, and paying never moved it.
A paid-up customer kept seeing (and being SMS-reminded about) the deadline of the bill they
had just cleared. Also, paying one month of two owed left BOTH invoices open, because a
payment only counted once it cleared the whole debt.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.pppoe.models import Client, Invoice
from apps.pppoe.services import issue_invoice, record_client_payment

from .factories import OperatorFactory, PppoeClientFactory

pytestmark = pytest.mark.django_db


def _active_client(operator=None):
    client = PppoeClientFactory(
        operator=operator or OperatorFactory(), status=Client.Status.ACTIVE, balance=0
    )
    client.plan.price = Decimal("1000")
    client.plan.save(update_fields=["price"])
    return client


def test_paying_moves_next_billing_to_the_start_of_the_next_period():
    client = _active_client()
    start = timezone.localdate() - timedelta(days=2)
    inv = issue_invoice(client, start)
    client.refresh_from_db()
    assert client.next_due_date == inv.due_date  # unpaid: the deadline of this bill

    record_client_payment(client, Decimal("1000"), source="c2b")
    client.refresh_from_db()
    inv.refresh_from_db()
    assert inv.status == Invoice.Status.PAID
    assert client.next_due_date == inv.period_end + timedelta(days=1)
    assert client.next_due_date > timezone.localdate()


def test_part_payment_keeps_pointing_at_the_unpaid_bill():
    client = _active_client()
    inv = issue_invoice(client, timezone.localdate() - timedelta(days=2))
    record_client_payment(client, Decimal("400"), source="c2b")
    client.refresh_from_db()
    inv.refresh_from_db()
    assert inv.status != Invoice.Status.PAID
    assert client.next_due_date == inv.due_date


def test_paying_one_of_two_months_owed_clears_the_older_one():
    client = _active_client()
    today = timezone.localdate()
    older = issue_invoice(client, today - timedelta(days=40))
    newer = issue_invoice(client, today - timedelta(days=5))
    client.refresh_from_db()
    assert client.balance == Decimal("-2000")

    record_client_payment(client, Decimal("1000"), source="c2b")
    older.refresh_from_db()
    newer.refresh_from_db()
    client.refresh_from_db()
    assert older.status == Invoice.Status.PAID
    assert newer.status != Invoice.Status.PAID
    assert client.next_due_date == newer.due_date

    record_client_payment(client, Decimal("1000"), source="c2b")
    newer.refresh_from_db()
    client.refresh_from_db()
    assert newer.status == Invoice.Status.PAID
    assert client.next_due_date == newer.period_end + timedelta(days=1)


def test_one_isps_payment_never_moves_another_isps_client():
    a = _active_client(OperatorFactory(slug="isp-a"))
    b = _active_client(OperatorFactory(slug="isp-b"))
    start = timezone.localdate() - timedelta(days=2)
    issue_invoice(a, start)
    inv_b = issue_invoice(b, start)
    record_client_payment(a, Decimal("1000"), source="c2b")
    b.refresh_from_db()
    inv_b.refresh_from_db()
    assert inv_b.status != Invoice.Status.PAID
    assert b.next_due_date == inv_b.due_date


def test_repair_command_fixes_stale_dates_for_the_named_isp_only():
    from django.core.management import call_command

    a = _active_client(OperatorFactory(slug="isp-a"))
    b = _active_client(OperatorFactory(slug="isp-b"))
    start = timezone.localdate() - timedelta(days=2)
    stale = {}
    for c in (a, b):
        inv = issue_invoice(c, start)
        # The old bug: the money came in and the invoice was marked paid, but the date
        # was left on the paid bill's deadline.
        Client.objects.filter(pk=c.pk).update(balance=0)
        Invoice.objects.filter(pk=inv.pk).update(
            status=Invoice.Status.PAID, paid_at=timezone.now()
        )
        stale[c.pk] = inv

    call_command("sync_next_billing", "--operator", "isp-a", "--dry-run")
    a.refresh_from_db()
    assert a.next_due_date == stale[a.pk].due_date  # dry run changed nothing

    call_command("sync_next_billing", "--operator", "isp-a")
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.next_due_date == stale[a.pk].period_end + timedelta(days=1)
    assert b.next_due_date == stale[b.pk].due_date  # the other ISP is untouched
