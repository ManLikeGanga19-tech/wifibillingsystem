"""PPPoE / broadband: account numbers, provisioning, invoicing (anniversary),
C2B payment matching + idempotency, suspend/restore, AP capacity, isolation."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing.services import charge_pppoe_user_fees, wallet_balance
from apps.payments.c2b import process_c2b_confirmation
from apps.payments.models import C2BPayment
from apps.pppoe.models import Client, Invoice, generate_account_number
from apps.pppoe.services import (
    create_client,
    issue_invoice,
    provision_client,
    record_client_payment,
    restore_client,
    suspend_client,
)
from apps.provisioning.adapters.dummy import DummyAdapter

from .factories import (
    OperatorFactory,
    PppoeClientFactory,
    RouterFactory,
    ServicePlanFactory,
    UserFactory,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("provider_confirms_instantly")]


def staff(operator):
    c = APIClient()
    c.force_authenticate(user=UserFactory(operator=operator, is_staff=True, role=Role.TENANT_OWNER))
    return c


class TestAccountNumber:
    def test_globally_unique_across_operators(self):
        """Account numbers must not collide across ISPs — they all share Danamo's paybill,
        so a duplicate would credit the wrong ISP's customer.

        The numbers are SAVED as we go, which is what production does and what makes the
        guarantee real: generate_account_number dedupes against the database, so a number
        only counts as taken once a Client holds it. (Generating 40 numbers without saving
        any and demanding they differ was testing luck, not the code — a 5-digit tail
        collides about 0.4% of the time, which is a red build every ~250 runs.)
        """
        op_a = OperatorFactory(slug="isp-a")
        op_b = OperatorFactory(slug="isp-b")
        nums = set()
        for operator in (op_a, op_b):
            plan = ServicePlanFactory(operator=operator)
            router = RouterFactory(operator=operator)
            for _ in range(20):
                client = create_client(
                    operator=operator, plan=plan, router=router, full_name="X"
                )
                nums.add(client.account_number)

        assert len(nums) == 40  # no collisions, and the DB agrees
        assert Client.objects.count() == 40

    def test_prefix_from_slug(self):
        op = OperatorFactory(slug="homelink")
        assert generate_account_number(op).startswith("HOME")


class TestProvisioning:
    def test_create_and_provision_pushes_to_router(self):
        router = RouterFactory()
        plan = ServicePlanFactory(operator=router.operator)
        DummyAdapter.calls = []
        client = create_client(
            operator=router.operator, plan=plan, router=router, full_name="Jane Doe"
        )
        assert client.account_number
        assert client.pppoe_username and client.pppoe_password
        provision_client(client)
        client.refresh_from_db()
        assert client.status == Client.Status.ACTIVE
        assert ("ensure_profile", plan.mikrotik_profile) in DummyAdapter.calls
        assert ("pppoe_create", client.pppoe_username) in DummyAdapter.calls

    def test_suspend_and_restore(self):
        client = PppoeClientFactory()
        DummyAdapter.calls = []
        suspend_client(client)
        assert client.status == Client.Status.SUSPENDED
        assert ("pppoe_suspend", client.pppoe_username) in DummyAdapter.calls
        restore_client(client)
        assert client.status == Client.Status.ACTIVE
        assert ("pppoe_enable", client.pppoe_username) in DummyAdapter.calls


class TestInvoicing:
    def test_issue_invoice_is_idempotent_per_period(self):
        client = PppoeClientFactory(plan__price=Decimal("2000.00"))
        today = timezone.localdate()
        inv1 = issue_invoice(client, today)
        inv2 = issue_invoice(client, today)
        assert inv1.pk == inv2.pk
        assert Invoice.objects.filter(client=client).count() == 1
        client.refresh_from_db()
        assert client.balance == Decimal("-2000.00")  # owes one month

    def test_overdue_suspend_flow(self):
        from apps.pppoe.tasks import suspend_overdue_clients

        client = PppoeClientFactory(plan__price=Decimal("2000.00"))
        # an overdue, unpaid invoice
        inv = issue_invoice(client, timezone.localdate() - timedelta(days=40))
        Invoice.objects.filter(pk=inv.pk).update(due_date=timezone.localdate() - timedelta(days=10))
        DummyAdapter.calls = []
        assert suspend_overdue_clients() == 1
        client.refresh_from_db()
        assert client.status == Client.Status.SUSPENDED


class TestC2BPayment:
    def _payload(self, account, amount="2000", trans="ABC123"):
        return {
            "TransID": trans,
            "TransAmount": amount,
            "BillRefNumber": account,
            "MSISDN": "254712345678",
            "FirstName": "JANE",
        }

    def test_payment_credits_wallet_and_settles_invoice(self):
        client = PppoeClientFactory(plan__price=Decimal("2000.00"))
        issue_invoice(client, timezone.localdate())  # balance -2000
        process_c2b_confirmation(self._payload(client.account_number))
        client.refresh_from_db()
        assert client.balance == Decimal("0.00")
        assert client.invoices.first().status == Invoice.Status.PAID
        assert wallet_balance(client.operator) == Decimal("2000.00")  # full, no commission

    def test_c2b_is_idempotent_on_transid(self):
        client = PppoeClientFactory(plan__price=Decimal("2000.00"))
        p = self._payload(client.account_number)
        process_c2b_confirmation(p)
        process_c2b_confirmation(p)
        process_c2b_confirmation(p)
        assert C2BPayment.objects.filter(trans_id="ABC123").count() == 1
        assert wallet_balance(client.operator) == Decimal("2000.00")  # credited once

    def test_payment_restores_suspended_client(self):
        client = PppoeClientFactory(plan__price=Decimal("2000.00"), status=Client.Status.SUSPENDED)
        issue_invoice(client, timezone.localdate())
        DummyAdapter.calls = []
        process_c2b_confirmation(self._payload(client.account_number))
        client.refresh_from_db()
        assert client.status == Client.Status.ACTIVE
        assert ("pppoe_enable", client.pppoe_username) in DummyAdapter.calls

    def test_unmatched_account_recorded_not_lost(self):
        payment = process_c2b_confirmation(self._payload("NOSUCHACC"))
        assert payment.status == C2BPayment.Status.UNMATCHED
        assert payment.client is None

    def test_confirmation_endpoint_always_200(self):
        from django.conf import settings

        client = PppoeClientFactory(plan__price=Decimal("2000.00"))
        url = f"/api/v1/payments/c2b/confirmation/{settings.DARAJA_CALLBACK_TOKEN}/"
        resp = APIClient().post(
            url, data=json.dumps(self._payload(client.account_number)),
            content_type="application/json",
        )
        assert resp.status_code == 200


class TestPlatformFee:
    def test_per_user_fee_charged_monthly(self):
        from apps.billing.models import PlatformLedgerEntry

        op = OperatorFactory(pppoe_user_fee=Decimal("50.00"))
        PppoeClientFactory.create_batch(3, operator=op, status=Client.Status.ACTIVE)
        PppoeClientFactory(operator=op, status=Client.Status.DISABLED)  # not billable
        assert charge_pppoe_user_fees() == 1
        # 3 active users x 50 = 150 debit — on the PLATFORM ACCOUNT (what they owe us),
        # not the wallet. The wallet is now purely custody; all fees live in one place.
        fee = PlatformLedgerEntry.objects.get(operator=op, reason="pppoe_fee")
        assert fee.amount == Decimal("-150.00")

    def test_platform_owned_isp_exempt(self):
        op = OperatorFactory(pppoe_user_fee=Decimal("50.00"), is_platform_owned=True)
        PppoeClientFactory.create_batch(3, operator=op)
        assert charge_pppoe_user_fees() == 0


class TestOffSystemPayment:
    """Payments the ISP collected OUTSIDE the paybill (cash, M-Pesa to their own number, bank).
    They settle the client exactly like a paybill payment — but the platform never held the
    money, so the withdrawable wallet must NOT move."""

    def test_settles_and_restores_without_crediting_wallet(self):
        from apps.pppoe.services import record_offsystem_payment

        client = PppoeClientFactory(
            plan__price=Decimal("2000.00"), status=Client.Status.SUSPENDED
        )
        issue_invoice(client, timezone.localdate())  # balance -2000
        DummyAdapter.calls = []
        payment = record_offsystem_payment(
            client, Decimal("2000.00"), method="cash", note="receipt 12"
        )
        client.refresh_from_db()
        # Client side — identical to a paybill payment.
        assert client.balance == Decimal("0.00")
        assert client.status == Client.Status.ACTIVE
        assert client.invoices.first().status == Invoice.Status.PAID
        assert ("pppoe_enable", client.pppoe_username) in DummyAdapter.calls
        # Platform side — the ISP already holds this cash, so the wallet does NOT move.
        assert wallet_balance(client.operator) == Decimal("0.00")
        # Recorded as a matched, off-system payment with no platform collection cost, so it
        # still shows in the ISP's revenue report.
        assert payment.status == C2BPayment.Status.MATCHED
        assert payment.method == "cash"
        assert payment.platform_cost == Decimal("0.00")

    def test_works_even_when_operator_cannot_transact(self):
        """The whole point: an ISP not yet cleared to collect through us can still reconcile a
        customer who paid THEM directly. This is the money the paybill gate would otherwise HOLD."""
        from apps.core.models import Operator
        from apps.pppoe.services import record_offsystem_payment

        # PENDING (exploring, money later) — allowed in the console, but no money moves for them.
        op = OperatorFactory(slug="unverified-isp", status=Operator.Status.PENDING)
        assert not op.can_transact
        client = PppoeClientFactory(
            operator=op, plan__price=Decimal("1500.00"), status=Client.Status.SUSPENDED
        )
        issue_invoice(client, timezone.localdate())
        record_offsystem_payment(client, Decimal("1500.00"), method="mpesa_direct")
        client.refresh_from_db()
        assert client.status == Client.Status.ACTIVE
        assert client.balance == Decimal("0.00")
        assert wallet_balance(op) == Decimal("0.00")  # never credited — we never held it

    def test_api_records_payment(self):
        op = OperatorFactory()
        client = PppoeClientFactory(operator=op, plan__price=Decimal("2000.00"))
        issue_invoice(client, timezone.localdate())
        resp = staff(op).post(
            f"/api/v1/pppoe/clients/{client.id}/record-payment/",
            {"amount": "2000", "method": "cash", "note": "cash at the shop"},
            format="json",
        )
        assert resp.status_code == 200
        client.refresh_from_db()
        assert client.balance == Decimal("0.00")
        assert wallet_balance(op) == Decimal("0.00")

    def test_api_rejects_the_paybill_method(self):
        """This endpoint is for OFF-system money only — a real paybill payment must arrive
        through Safaricom's C2B callback, never be keyed by hand."""
        op = OperatorFactory()
        client = PppoeClientFactory(operator=op, plan__price=Decimal("2000.00"))
        resp = staff(op).post(
            f"/api/v1/pppoe/clients/{client.id}/record-payment/",
            {"amount": "500", "method": "paybill"},
            format="json",
        )
        assert resp.status_code == 400


class TestApiAndIsolation:
    def test_client_create_via_api_generates_account(self):
        op = OperatorFactory()
        plan = ServicePlanFactory(operator=op)
        router = RouterFactory(operator=op)
        resp = staff(op).post(
            "/api/v1/pppoe/clients/",
            {"full_name": "New Client", "plan": plan.id, "router": router.id,
             "delivery_method": "fibre", "billing_day": 5},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        assert resp.json()["account_number"]

    def test_clients_are_tenant_isolated(self):
        op_a, op_b = OperatorFactory(slug="a"), OperatorFactory(slug="b")
        PppoeClientFactory(operator=op_a)
        PppoeClientFactory(operator=op_b)
        assert staff(op_a).get("/api/v1/pppoe/clients/").json()["count"] == 1

    def test_cannot_assign_another_tenants_plan(self):
        op_a, op_b = OperatorFactory(slug="a"), OperatorFactory(slug="b")
        plan_b = ServicePlanFactory(operator=op_b)
        router_a = RouterFactory(operator=op_a)
        resp = staff(op_a).post(
            "/api/v1/pppoe/clients/",
            {"full_name": "X", "plan": plan_b.id, "router": router_a.id},
            format="json",
        )
        assert resp.status_code == 400  # foreign plan rejected

    def test_access_point_utilization(self):
        op = OperatorFactory()
        from apps.pppoe.models import AccessPoint, Tower

        tower = Tower.objects.create(operator=op, name="Tower 1")
        ap = AccessPoint.objects.create(operator=op, tower=tower, name="Sector A", capacity=10)
        PppoeClientFactory.create_batch(
            4, operator=op, access_point=ap, status=Client.Status.ACTIVE
        )
        data = staff(op).get("/api/v1/pppoe/access-points/").json()["results"][0]
        assert data["client_count"] == 4
        assert data["utilization"] == 40


class TestSuspendedNotice:
    def test_notice_returns_pay_info_and_client(self, settings):
        """This test used to ASSERT THE BUG: that a cut-off subscriber is told to pay
        the ISP's own shortcode. C2B confirmations only ever arrive at DANAMO's
        paybill, so anyone who followed that would have paid the ISP directly — we'd
        never have seen it, and they'd have stayed cut off despite having paid.

        The paybill is ALWAYS ours. The client's globally-unique account number is
        the only thing that routes the money to the right ISP and subscriber."""
        from apps.core.models import Operator

        settings.DARAJA_SHORTCODE = "4123456"  # Danamo's paybill
        op = OperatorFactory(slug="paynet", name="PayNet ISP")
        Operator.objects.filter(pk=op.pk).update(status="active")
        router = RouterFactory(operator=op)
        client = PppoeClientFactory(
            operator=op, router=router, status=Client.Status.SUSPENDED,
            plan__price=Decimal("2000"), phone="0722998877",
        )
        # An account number typed into the URL now needs the customer's phone digits too —
        # otherwise anyone could enumerate the ISP's base (pen-test F7).
        resp = APIClient().get(
            f"/api/v1/pppoe/suspended-notice/?router={router.id}"
            f"&account={client.account_number}&phone=8877"
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["provider"] == "PayNet ISP"
        assert body["paybill"] == "4123456"  # OURS — never the ISP's
        assert body["client"]["account_number"] == client.account_number
        assert body["client"]["suspended"] is True

    def test_account_lookup(self):
        op = OperatorFactory(slug="paynet2")
        router = RouterFactory(operator=op)
        client = PppoeClientFactory(
            operator=op, router=router, plan__price=Decimal("1500"), phone="0722123456"
        )
        # The last 4 digits of their phone are required — the account number alone is
        # guessable, so on its own it must not unlock a customer's name and balance.
        resp = APIClient().get(
            f"/api/v1/pppoe/account-lookup/?router={router.id}"
            f"&account={client.account_number}&phone=3456"
        )
        assert resp.status_code == 200
        assert resp.json()["monthly"] == "1500.00"

    def test_lookup_unknown_account_404(self):
        op = OperatorFactory(slug="paynet3")
        router = RouterFactory(operator=op)
        resp = APIClient().get(
            f"/api/v1/pppoe/account-lookup/?router={router.id}&account=NOPE99"
        )
        assert resp.status_code == 404


class TestReconciliation:
    def test_platform_reconciliation(self):
        op = OperatorFactory()
        client = PppoeClientFactory(operator=op, plan__price=Decimal("2000.00"))
        record_client_payment(client, Decimal("2000.00"), source="test")
        admin = UserFactory(
            operator=None, is_staff=True, is_superuser=True, role=Role.PLATFORM_OWNER
        )
        c = APIClient()
        c.force_authenticate(user=admin)
        data = c.get("/api/v1/platform/reconciliation/").json()
        assert data["scope"] == "all_isps"
        assert Decimal(str(data["owed_to_isps"])) == Decimal("2000.00")


def test_provisioning_ensures_the_mss_clamp_on_the_router():
    """A PPPoE link's MTU is below Ethernet's, so without an MSS clamp some sites hang for
    the customer. Provisioning ensures the router-wide rule — for every tenant's routers."""
    DummyAdapter.calls = []
    client = PppoeClientFactory(status="pending_install")
    provision_client(client)
    assert any(c[0] == "mss_clamp" for c in DummyAdapter.calls)


def test_a_failing_mss_clamp_never_blocks_provisioning():
    """Best-effort: the customer still gets connected even if the clamp call fails."""
    client = PppoeClientFactory(status="pending_install")
    original = DummyAdapter.ensure_pppoe_mss_clamp

    def boom(self):
        raise RuntimeError("router refused")

    DummyAdapter.ensure_pppoe_mss_clamp = boom
    try:
        provision_client(client)
    finally:
        DummyAdapter.ensure_pppoe_mss_clamp = original
    client.refresh_from_db()
    assert client.status == Client.Status.ACTIVE
