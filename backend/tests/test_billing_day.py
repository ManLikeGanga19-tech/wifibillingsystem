"""PPPoE billing day: always 1-28, and a missed billing day is caught up.

Two ways a client used to go unbilled for a whole month:
  * a billing day of 29-31 never matched in February (and 31 never in 30-day months);
  * the daily run only issues invoices for clients whose billing day is TODAY, so a day
    the scheduler missed (deploy, outage) skipped those clients until next month.
"""

from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.pppoe.models import Client, Invoice, PppoeSettings
from apps.pppoe.tasks import issue_due_invoices

from .factories import OperatorFactory, PppoeClientFactory, UserFactory

pytestmark = pytest.mark.django_db


def created_on(client, day: date):
    aware = timezone.make_aware(datetime(day.year, day.month, day.day, 9, 0))
    Client.objects.filter(pk=client.pk).update(created_at=aware)


def owner(operator):
    c = APIClient()
    c.force_authenticate(
        user=UserFactory(operator=operator, is_staff=True, role=Role.TENANT_OWNER)
    )
    return c


# --- validation -----------------------------------------------------------------------


@pytest.mark.parametrize("day", [0, 29, 31])
def test_billing_day_outside_1_to_28_is_refused(day):
    client = PppoeClientFactory()
    resp = owner(client.operator).patch(
        f"/api/v1/pppoe/clients/{client.pk}/", {"billing_day": day}, format="json"
    )
    assert resp.status_code == 400, resp.content
    assert "billing_day" in resp.json()
    client.refresh_from_db()
    assert client.billing_day == 1


@pytest.mark.parametrize("day", [1, 28])
def test_billing_day_1_and_28_are_fine(day):
    client = PppoeClientFactory()
    resp = owner(client.operator).patch(
        f"/api/v1/pppoe/clients/{client.pk}/", {"billing_day": day}, format="json"
    )
    assert resp.status_code == 200, resp.content


def test_migration_clamps_existing_rows():
    import importlib

    from django.apps import apps

    migration = importlib.import_module("apps.pppoe.migrations.0010_client_billing_day_1_28")
    low = PppoeClientFactory(billing_day=1)
    high = PppoeClientFactory(billing_day=1)
    Client.objects.filter(pk=low.pk).update(billing_day=0)
    Client.objects.filter(pk=high.pk).update(billing_day=31)
    migration.clamp_billing_day(apps, None)
    low.refresh_from_db()
    high.refresh_from_db()
    assert (low.billing_day, high.billing_day) == (1, 28)


# --- catch-up -------------------------------------------------------------------------


def test_missed_billing_day_is_caught_up():
    """Billing day 5, the run on the 5th never happened; the run on the 7th bills them for
    the period that started on the 5th."""
    client = PppoeClientFactory(billing_day=5)
    created_on(client, date(2026, 11, 20))

    assert issue_due_invoices(today=date(2026, 12, 7)) == 1

    inv = Invoice.objects.get(client=client)
    assert inv.period_start == date(2026, 12, 5)
    # A fresh grace period from the day it was actually issued, not from the 5th: nobody
    # is suspended for an invoice they have only just received.
    assert inv.due_date == date(2026, 12, 7) + timedelta(days=3)


def test_catch_up_is_idempotent():
    client = PppoeClientFactory(billing_day=5)
    created_on(client, date(2026, 11, 20))
    issue_due_invoices(today=date(2026, 12, 7))
    issue_due_invoices(today=date(2026, 12, 8))
    assert Invoice.objects.filter(client=client).count() == 1


def test_client_added_after_this_months_billing_day_is_not_billed_until_next_month():
    """Added on the 15th with billing day 1: the run that DID happen on the 1st would not
    have billed them either. Their first invoice is on the 1st of next month."""
    client = PppoeClientFactory(billing_day=1)
    created_on(client, date(2026, 12, 15))
    assert issue_due_invoices(today=date(2026, 12, 16)) == 0
    assert not Invoice.objects.filter(client=client).exists()


def test_client_added_on_the_billing_day_itself_is_billed():
    client = PppoeClientFactory(billing_day=10)
    created_on(client, date(2026, 12, 10))
    assert issue_due_invoices(today=date(2026, 12, 11)) == 1


def test_billing_day_not_reached_yet_is_not_billed():
    client = PppoeClientFactory(billing_day=20)
    created_on(client, date(2026, 11, 1))
    assert issue_due_invoices(today=date(2026, 12, 7)) == 0


def test_on_the_day_itself_due_date_is_unchanged():
    client = PppoeClientFactory(billing_day=7)
    created_on(client, date(2026, 11, 1))
    issue_due_invoices(today=date(2026, 12, 7))
    assert Invoice.objects.get(client=client).due_date == date(2026, 12, 10)


def test_catch_up_respects_manual_invoicing():
    client = PppoeClientFactory(billing_day=5)
    created_on(client, date(2026, 11, 1))
    PppoeSettings.objects.create(operator=client.operator, auto_generate_invoices=False)
    assert issue_due_invoices(today=date(2026, 12, 7)) == 0


def test_catch_up_skips_inactive_clients():
    client = PppoeClientFactory(billing_day=5, status=Client.Status.CANCELLED)
    created_on(client, date(2026, 11, 1))
    assert issue_due_invoices(today=date(2026, 12, 7)) == 0


def test_catch_up_bills_each_isp_only_its_own_clients():
    a = PppoeClientFactory(operator=OperatorFactory(slug="isp-a"), billing_day=5)
    b = PppoeClientFactory(operator=OperatorFactory(slug="isp-b"), billing_day=5)
    for c in (a, b):
        created_on(c, date(2026, 11, 1))
    issue_due_invoices(today=date(2026, 12, 7))
    assert Invoice.objects.get(client=a).operator_id == a.operator_id
    assert Invoice.objects.get(client=b).operator_id == b.operator_id


def test_moving_the_billing_day_earlier_never_bills_the_month_twice():
    """Billed on the 5th, then the ISP moves the billing day to the 3rd: the period
    starting on the 3rd overlaps the one already invoiced, so no second December bill."""
    client = PppoeClientFactory(billing_day=5)
    created_on(client, date(2026, 11, 1))
    issue_due_invoices(today=date(2026, 12, 5))
    Client.objects.filter(pk=client.pk).update(billing_day=3)
    assert issue_due_invoices(today=date(2026, 12, 7)) == 0
    assert Invoice.objects.filter(client=client).count() == 1


def test_moving_the_billing_day_later_never_bills_the_month_twice():
    client = PppoeClientFactory(billing_day=5)
    created_on(client, date(2026, 11, 1))
    issue_due_invoices(today=date(2026, 12, 5))
    Client.objects.filter(pk=client.pk).update(billing_day=10)
    assert issue_due_invoices(today=date(2026, 12, 10)) == 0
    assert Invoice.objects.filter(client=client).count() == 1


def test_last_months_invoice_does_not_block_this_months():
    client = PppoeClientFactory(billing_day=5)
    created_on(client, date(2026, 10, 1))
    issue_due_invoices(today=date(2026, 11, 5))
    assert issue_due_invoices(today=date(2026, 12, 6)) == 1
    assert Invoice.objects.filter(client=client).count() == 2
