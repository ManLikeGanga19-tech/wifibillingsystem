"""Next-billing dates after payment, and pay-any-day billing.

Production, 2026-12-23: a client who paid their 16 Dec – 15 Jan bill still showed "next
billing 19 Dec" (the settled bill's due date), and another paid through 18 Jan showed 22 Dec.
A payment must move the next bill to the end of what is paid for; with pay-any-day on, a
bill paid late restarts the month on the day of payment."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.pppoe.models import Client, Invoice, PppoeSettings
from apps.pppoe.services import issue_invoice, next_bill_date, record_offsystem_payment
from apps.pppoe.tasks import issue_due_invoices

from .factories import PppoeClientFactory, UserFactory

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("provider_confirms_instantly")]


def billed(day: date, **kw):
    client = PppoeClientFactory(plan__price=Decimal("1500.00"), billing_day=day.day, **kw)
    issue_invoice(client, day)
    client.refresh_from_db()
    return client


def pay(client, amount="1500.00"):
    record_offsystem_payment(client, Decimal(amount), method="cash", note="test")
    client.refresh_from_db()
    return client


def test_paying_moves_next_billing_to_the_end_of_the_paid_period():
    start = timezone.localdate() - timedelta(days=7)
    client = billed(start)
    assert client.next_due_date == start + timedelta(days=3)  # unpaid: the due date
    pay(client)
    inv = client.invoices.get()
    assert client.next_due_date == inv.period_end + timedelta(days=1)
    assert client.next_due_date > timezone.localdate()
    assert client.billing_day == start.day  # fixed-day billing by default


def test_a_bill_already_covered_by_credit_is_paid_on_issue():
    client = PppoeClientFactory(plan__price=Decimal("1500.00"), balance=Decimal("1500.00"))
    inv = issue_invoice(client, timezone.localdate())
    client.refresh_from_db()
    assert inv.status == Invoice.Status.PAID
    assert client.next_due_date == inv.period_end + timedelta(days=1)


def test_a_free_plan_invoice_is_never_left_unpaid():
    client = PppoeClientFactory(plan__price=Decimal("0.00"))
    assert issue_invoice(client, timezone.localdate()).status == Invoice.Status.PAID


def test_pay_any_day_restarts_the_month_on_a_late_payment():
    today = timezone.localdate()
    start = today - timedelta(days=10)
    client = billed(start)
    PppoeSettings.objects.create(operator=client.operator, cycle_starts_on_payment=True)
    pay(client)

    inv = client.invoices.get()
    assert inv.period_start == today
    assert client.billing_day == min(today.day, 28)
    assert client.next_due_date == inv.period_end + timedelta(days=1)
    assert inv.period_end > today + timedelta(days=26)
    # The invoicing run must not bill this month again on the new billing day.
    assert issue_due_invoices(today=today) == 0
    assert client.invoices.count() == 1


def test_pay_any_day_leaves_an_on_time_payment_alone():
    start = timezone.localdate()
    client = billed(start)
    PppoeSettings.objects.create(operator=client.operator, cycle_starts_on_payment=True)
    pay(client)
    assert client.invoices.get().period_start == start


def test_next_bill_date_prefers_an_open_invoice():
    start = timezone.localdate() - timedelta(days=40)
    client = billed(start)
    issue_invoice(client, start + timedelta(days=31))
    assert next_bill_date(client) == start + timedelta(days=3)


def test_settings_api_exposes_the_switch():
    client = PppoeClientFactory()
    api = APIClient()
    api.force_authenticate(
        user=UserFactory(operator=client.operator, is_staff=True, role=Role.TENANT_OWNER)
    )
    resp = api.patch("/api/v1/pppoe/settings/", {"cycle_starts_on_payment": True}, format="json")
    assert resp.status_code == 200, resp.content
    assert resp.json()["cycle_starts_on_payment"] is True
    assert Client.objects.filter(pk=client.pk).exists()
