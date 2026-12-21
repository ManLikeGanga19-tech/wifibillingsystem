"""A suspended line is not billed for the months it sat without internet.

The bug: the daily invoice run billed ACTIVE *and* SUSPENDED clients, so a customer cut off
in month 1 who came back in month 3 was asked to pay all three months. Now:

* suspended lines are never invoiced;
* invoices already raised during a suspension are voided when the customer pays;
* the payment that brings them back buys a full month FROM RECONNECTION, so they are not
  billed again the next morning.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.pppoe.models import Client, Invoice
from apps.pppoe.services import record_client_payment, restore_client
from apps.pppoe.tasks import issue_due_invoices

from .factories import OperatorFactory, PppoeClientFactory

pytestmark = pytest.mark.django_db

PRICE = Decimal("1000")


def _invoice(client, *, days_ago: int, status=Invoice.Status.UNPAID, paid_days_ago=None):
    """An invoice issued `days_ago`, covering the 30 days from then."""
    now = timezone.now()
    today = timezone.localdate()
    start = today - timedelta(days=days_ago)
    inv = Invoice.objects.create(
        operator=client.operator,
        client=client,
        number=f"T-{client.pk}-{days_ago}",
        period_start=start,
        period_end=start + timedelta(days=29),
        amount=PRICE,
        due_date=start + timedelta(days=3),
        status=status,
        paid_at=now - timedelta(days=paid_days_ago) if paid_days_ago is not None else None,
    )
    Invoice.objects.filter(pk=inv.pk).update(issued_at=now - timedelta(days=days_ago))
    return inv


def _suspended_client(
    *, operator=None, suspended_days_ago: int, balance: Decimal, reason="overdue"
):
    client = PppoeClientFactory(
        operator=operator or OperatorFactory(),
        status=Client.Status.SUSPENDED,
        balance=balance,
        billing_day=1,
    )
    client.plan.price = PRICE
    client.plan.save(update_fields=["price"])
    from apps.pppoe.models import ClientLifecycleEvent

    when = timezone.now() - timedelta(days=suspended_days_ago)
    # A long-standing customer, so the daily run's "existed on the billing day" rule
    # never hides a wrong invoice from these tests.
    Client.objects.filter(pk=client.pk).update(
        status_changed_at=when, created_at=timezone.now() - timedelta(days=400)
    )
    ClientLifecycleEvent.objects.create(
        operator=client.operator, client=client, account_number=client.account_number,
        event=ClientLifecycleEvent.Event.SUSPENDED, from_status=Client.Status.ACTIVE,
        to_status=Client.Status.SUSPENDED, reason=reason,
    )
    client.refresh_from_db()
    return client


def test_the_daily_run_does_not_invoice_a_suspended_line():
    client = _suspended_client(suspended_days_ago=40, balance=-PRICE)
    today = timezone.localdate()
    assert issue_due_invoices(today=today) == 0
    assert not Invoice.objects.filter(client=client).exists()


def test_back_in_month_three_pays_one_month_not_three():
    """Suspended ~70 days ago for invoice A; invoices B and C were raised while they were
    offline (the old behaviour). They pay ONE month and are back on, with nothing owing."""
    client = _suspended_client(suspended_days_ago=70, balance=-3 * PRICE)
    a = _invoice(client, days_ago=75)
    b = _invoice(client, days_ago=45)
    c = _invoice(client, days_ago=15)

    record_client_payment(client, PRICE, source="c2b")

    client.refresh_from_db()
    a.refresh_from_db(), b.refresh_from_db(), c.refresh_from_db()
    assert client.status == Client.Status.ACTIVE
    assert client.balance == Decimal("0")
    assert a.status == Invoice.Status.PAID
    assert (b.status, c.status) == (Invoice.Status.CANCELLED, Invoice.Status.CANCELLED)

    # The payment buys a month from today, and billing follows the reconnection date.
    today = timezone.localdate()
    assert a.period_start == today
    assert a.period_end >= today + timedelta(days=27)
    assert client.billing_day == min(today.day, 28)

    # ...so the next mornings' runs do not bill them again.
    for offset in range(0, 26):
        assert issue_due_invoices(today=today + timedelta(days=offset)) == 0
    assert Invoice.objects.filter(client=client).exclude(
        status=Invoice.Status.CANCELLED
    ).count() == 1


def test_paying_within_the_same_period_keeps_the_anniversary():
    """Suspended 2 days into the period and paid 5 days later: the month they paid for is
    still running, so nothing moves."""
    client = _suspended_client(suspended_days_ago=5, balance=-PRICE)
    a = _invoice(client, days_ago=8)
    original = (a.period_start, a.period_end)

    record_client_payment(client, PRICE, source="c2b")

    a.refresh_from_db()
    client.refresh_from_db()
    assert client.status == Client.Status.ACTIVE
    assert (a.period_start, a.period_end) == original
    assert client.billing_day == 1


def test_a_paid_up_manual_suspension_resumes_on_its_old_anniversary():
    """Fully paid, cut off by hand, restored by the ISP: no payment brought them back, so
    the billing cycle is not rewritten."""
    client = _suspended_client(suspended_days_ago=50, balance=Decimal("0"), reason="manual")
    a = _invoice(client, days_ago=60, status=Invoice.Status.PAID, paid_days_ago=59)
    original = (a.period_start, a.period_end)

    restore_client(client)

    a.refresh_from_db()
    client.refresh_from_db()
    assert client.status == Client.Status.ACTIVE
    assert (a.period_start, a.period_end) == original
    assert client.billing_day == 1


def test_cleanup_command_only_touches_the_named_isp():
    """Two ISPs with identical suspended customers and colliding invoices: --operator only
    credits back the one it names; the dry run changes nothing anywhere."""
    isp_a, isp_b = OperatorFactory(slug="isp-a"), OperatorFactory(slug="isp-b")
    ca = _suspended_client(operator=isp_a, suspended_days_ago=70, balance=-3 * PRICE)
    cb = _suspended_client(operator=isp_b, suspended_days_ago=70, balance=-3 * PRICE)
    for c in (ca, cb):
        _invoice(c, days_ago=75)
        _invoice(c, days_ago=45)
        _invoice(c, days_ago=15)

    call_command("void_suspended_invoices", "--dry-run")
    ca.refresh_from_db(), cb.refresh_from_db()
    assert ca.balance == cb.balance == -3 * PRICE

    call_command("void_suspended_invoices", "--operator", isp_a.slug)
    ca.refresh_from_db(), cb.refresh_from_db()
    assert ca.balance == -PRICE  # only the invoice that got them suspended is still owed
    assert cb.balance == -3 * PRICE
    assert ca.status == Client.Status.SUSPENDED  # clean-up never switches anyone back on
    assert Invoice.objects.filter(client=cb, status=Invoice.Status.CANCELLED).count() == 0
