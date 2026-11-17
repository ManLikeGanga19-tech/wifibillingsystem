"""Money in is HELD until the provider confirms it (payments.verification).

No `provider_confirms_instantly` fixture here on purpose: these tests prove that an
unconfirmed "paid" callback can never become money an ISP withdraws.
"""

import json
from decimal import Decimal

import pytest
from django.conf import settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing.models import LedgerEntry, PlatformLedgerEntry
from apps.billing.services import (
    WalletError,
    pending_verification,
    recorded_revenue,
    request_payout,
    withdrawable_balance,
)
from apps.core.models import AuditLog
from apps.payments import verification
from apps.payments.c2b import process_c2b_confirmation
from apps.payments.gateways.base import PaymentEvent
from apps.payments.models import C2BPayment, Transaction
from apps.payments.services import mark_reconciled_success, process_stk_callback
from apps.provisioning.models import Session

from .factories import (
    OperatorFactory,
    PppoeClientFactory,
    RouterFactory,
    TransactionFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _paid_callback(tx, receipt="QWE1234567"):
    return {"Body": {"stkCallback": {
        "CheckoutRequestID": tx.checkout_request_id, "ResultCode": 0, "ResultDesc": "ok",
        "CallbackMetadata": {"Item": [{"Name": "Amount", "Value": float(tx.amount)},
                                      {"Name": "MpesaReceiptNumber", "Value": receipt}]}}}}


class _Gateway:
    def __init__(self, event):
        self.event = event
        self.calls = 0

    def verify(self, tx):
        self.calls += 1
        if isinstance(self.event, Exception):
            raise self.event
        return self.event


@pytest.fixture
def gateway(monkeypatch):
    holder = {}

    def use(event):
        g = _Gateway(event)
        monkeypatch.setattr("apps.payments.gateways.gateway_for_transaction", lambda tx: g)
        holder["g"] = g
        return g
    return use


def _sold(amount="100.00", slug="vf-isp"):
    op = OperatorFactory(slug=slug, name=slug.title())
    RouterFactory(operator=op)
    tx = TransactionFactory(operator=op, amount=Decimal(amount))
    process_stk_callback(_paid_callback(tx))
    tx.refresh_from_db()
    return op, tx


def _paid(ref):
    return PaymentEvent(reference=ref, paid=True)


# ===================================================================================
#  Hotspot (STK)
# ===================================================================================


class TestStkHeldUntilConfirmed:
    def test_a_paid_callback_credits_but_holds_the_money(self):
        op, tx = _sold()
        assert tx.status == Transaction.Status.SUCCESS and tx.verified_at is None
        assert withdrawable_balance(op) == Decimal("0.00")
        assert pending_verification(op) == Decimal("97.00")  # 100 less the 3% held with it
        assert recorded_revenue(op) == Decimal("100.00")  # it IS a sale, just not cash yet

    def test_held_money_cannot_be_withdrawn(self):
        op, _ = _sold(amount="2000.00")
        with pytest.raises(WalletError, match="exceeds your available balance"):
            request_payout(operator=op, amount=Decimal("500.00"),
                           user=UserFactory(operator=op, is_staff=True))

    def test_provider_confirms_and_it_becomes_withdrawable(self, gateway):
        op, tx = _sold()
        gateway(_paid(tx.checkout_request_id))
        assert verification.verify_transaction(tx.pk) == "verified"
        tx.refresh_from_db()
        assert tx.verified_at is not None
        assert withdrawable_balance(op) == Decimal("97.00")
        assert pending_verification(op) == Decimal("0.00")
        # Idempotent: a second pass changes nothing.
        assert verification.verify_transaction(tx.pk) == "skipped"
        assert withdrawable_balance(op) == Decimal("97.00")

    def test_provider_says_not_paid_reverses_everything(
        self, gateway, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            op, tx = _sold()  # the customer is connected (session provisioned)
        gateway(PaymentEvent(reference=tx.checkout_request_id, paid=False,
                             description="Request cancelled by user"))
        assert verification.verify_transaction(tx.pk) == "rejected"
        tx.refresh_from_db()
        assert tx.status == Transaction.Status.FAILED
        assert "Rejected by provider" in tx.verification_note
        assert withdrawable_balance(op) == Decimal("0.00")
        assert pending_verification(op) == Decimal("0.00")
        assert recorded_revenue(op) == Decimal("0.00")  # the fake sale nets out of revenue
        assert AuditLog.objects.filter(action="payment_verification_failed",
                                       target_id=str(tx.pk)).exists()
        session = Session.objects.get(transaction=tx)
        assert session.status != Session.Status.ACTIVE  # the free session is cut
        assert LedgerEntry.objects.filter(operator=op).count() == 4
        # A second verdict changes nothing (no double reversal): 2 originals + 2 reversals.
        assert verification.verify_transaction(tx.pk) == "skipped"

    def test_provider_paying_short_is_a_rejection(self, gateway):
        op, tx = _sold()
        gateway(PaymentEvent(reference=tx.checkout_request_id, paid=True, amount=Decimal("1")))
        assert verification.verify_transaction(tx.pk) == "rejected"
        assert withdrawable_balance(op) == Decimal("0.00")

    def test_provider_down_keeps_it_held_and_flags_after_enough_tries(self, gateway):
        op, tx = _sold()
        gateway(RuntimeError("Daraja timeout"))
        for _ in range(verification.MAX_VERIFY_ATTEMPTS):
            assert verification.verify_transaction(tx.pk) == "pending"
        tx.refresh_from_db()
        assert tx.verified_at is None and tx.status == Transaction.Status.SUCCESS
        assert "check the statement" in tx.verification_note
        assert withdrawable_balance(op) == Decimal("0.00")

    def test_lost_callback_recovered_by_the_provider_is_verified_at_once(self):
        op = OperatorFactory(slug="vf-recover", name="Recover")
        RouterFactory(operator=op)
        tx = TransactionFactory(operator=op, amount=Decimal("100.00"))
        mark_reconciled_success(tx, {"ResultCode": "0"})
        tx.refresh_from_db()
        assert tx.verified_at is not None
        assert withdrawable_balance(op) == Decimal("97.00")

    def test_rejected_direct_sale_gives_back_the_accrued_commission(self, gateway):
        op = OperatorFactory(slug="vf-direct", name="Direct")
        RouterFactory(operator=op)
        tx = TransactionFactory(operator=op, amount=Decimal("1000.00"),
                                gateway="mpesa", settlement="direct")

        def account():
            return sum(e.amount for e in PlatformLedgerEntry.objects.filter(operator=op))

        before = account()
        process_stk_callback(_paid_callback(tx))
        assert account() - before == Decimal("-30.00")  # 3% commission accrued
        gateway(PaymentEvent(reference=tx.checkout_request_id, paid=False))
        verification.verify_transaction(tx.pk)
        verification.verify_transaction(tx.pk)
        assert account() == before  # charged once, credited back once

    def test_the_sweep_verifies_held_payments(self, gateway):
        op, tx = _sold()
        gateway(_paid(tx.checkout_request_id))
        assert verification.sweep_unverified()["stk"] == 1
        assert withdrawable_balance(op) == Decimal("97.00")


# ===================================================================================
#  Paybill (C2B)
# ===================================================================================


def _c2b(client, trans_id="RKT1234567", amount="2000"):
    return process_c2b_confirmation({"TransID": trans_id, "BillRefNumber": client.account_number,
                                     "TransAmount": amount, "MSISDN": "254712345678"})


def _status_result(conversation, receipt, amount, code=0, status="Completed"):
    params = [{"Key": "ReceiptNo", "Value": receipt}, {"Key": "Amount", "Value": amount}]
    if status is not None:
        params.append({"Key": "TransactionStatus", "Value": status})
    return {"Result": {"ResultCode": code, "ResultDesc": "ok", "ConversationID": conversation,
                       "ResultParameters": {"ResultParameter": params}}}


class TestC2BHeldUntilConfirmed:
    def _held(self, conversation="AG_1"):
        c = PppoeClientFactory(balance=Decimal("-2000"))
        p = _c2b(c)
        C2BPayment.objects.filter(pk=p.pk).update(status_conversation_id=conversation)
        return c, p

    def test_the_customer_is_credited_but_the_isp_cannot_withdraw_yet(self):
        c, p = self._held()
        c.refresh_from_db()
        assert c.balance == Decimal("0")  # the customer is paid up and reconnected
        assert withdrawable_balance(c.operator) == Decimal("0.00")
        assert pending_verification(c.operator) == Decimal("2000.00")

    def test_an_exact_provider_match_releases_it(self):
        c, p = self._held()
        assert verification.apply_c2b_status_result(
            _status_result("AG_1", "RKT1234567", 2000)) == "verified"
        assert withdrawable_balance(c.operator) == Decimal("2000.00")

    @pytest.mark.parametrize("receipt, amount, code, status", [
        ("RKT1234567", 1999, 0, "Completed"),   # wrong amount
        ("RKT0000000", 2000, 0, "Completed"),   # wrong receipt
        ("RKT1234567", 2000, 1, "Completed"),   # provider error
        ("RKT1234567", 2000, 0, "Failed"),      # not completed
        ("", 2000, 0, "Completed"),             # incomplete answer
    ])
    def test_anything_less_than_an_exact_match_keeps_it_held(self, receipt, amount, code, status):
        c, p = self._held()
        assert verification.apply_c2b_status_result(
            _status_result("AG_1", receipt, amount, code, status)) == "needs_review"
        p.refresh_from_db()
        assert p.verified_at is None and "verify against the statement" in p.verification_note
        assert withdrawable_balance(c.operator) == Decimal("0.00")

    def test_status_result_endpoint_is_token_protected(self, api_client):
        c, p = self._held()
        body = json.dumps(_status_result("AG_1", "RKT1234567", 2000))
        bad = api_client.post(reverse("c2b-status-result", args=["wrong"]), data=body,
                              content_type="application/json")
        assert bad.status_code == 404
        ok = api_client.post(reverse("c2b-status-result", args=[settings.DARAJA_CALLBACK_TOKEN]),
                             data=body, content_type="application/json")
        assert ok.status_code == 200
        p.refresh_from_db()
        assert p.verified_at is not None

    def test_unconfigured_initiator_falls_back_to_the_owner(self, settings):
        settings.DARAJA_INITIATOR_NAME = ""
        c, p = self._held()
        assert verification.request_c2b_verification(p.pk) == "unconfigured"

    def test_configured_initiator_asks_safaricom(self, settings, monkeypatch):
        settings.DARAJA_INITIATOR_NAME = "apiop"
        settings.DARAJA_SECURITY_CREDENTIAL = "enc"
        sent = {}

        def fake_status(self, transaction_id, *, result_url, timeout_url):
            sent.update(tid=transaction_id, result=result_url)
            return {"ConversationID": "AG_77", "ResponseCode": "0"}

        monkeypatch.setattr("apps.payments.daraja.DarajaClient.transaction_status", fake_status)
        monkeypatch.setattr("apps.payments.daraja.DarajaClient.for_platform",
                            classmethod(lambda cls: cls.__new__(cls)))
        c, p = self._held(conversation="")
        assert verification.request_c2b_verification(p.pk) == "requested"
        p.refresh_from_db()
        assert sent["tid"] == "RKT1234567" and "/c2b/status-result/" in sent["result"]
        assert p.status_conversation_id == "AG_77"


# ===================================================================================
#  The owner, against the statement + isolation
# ===================================================================================


def _api(user):
    a = APIClient()
    a.force_authenticate(user)
    return a


class TestOwnerVerification:
    def test_only_the_platform_owner_can_release_held_money(self):
        op, tx = _sold()
        body = {"kind": "stk", "id": tx.pk, "note": "seen on M-Pesa statement"}
        url = reverse("verify-held-payment")
        isp_owner = UserFactory(operator=op, is_staff=True, role=Role.TENANT_OWNER)
        support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
        owner = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_OWNER)
        assert _api(isp_owner).post(url, body).status_code == 403
        assert _api(support).post(url, body).status_code == 403
        assert withdrawable_balance(op) == Decimal("0.00")
        assert _api(owner).post(url, {**body, "note": ""}).status_code == 400  # a note is required
        assert _api(owner).post(url, body).status_code == 200
        assert withdrawable_balance(op) == Decimal("97.00")
        assert AuditLog.objects.filter(action="payment_manually_verified").exists()

    def test_held_list_is_platform_only_and_complete(self):
        op_a, tx_a = _sold(slug="vf-alpha")
        c = PppoeClientFactory(balance=Decimal("-2000"))
        _c2b(c)
        url = reverse("held-payments")
        isp = UserFactory(operator=op_a, is_staff=True, role=Role.TENANT_OWNER)
        assert _api(isp).get(url).status_code == 403
        support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
        rows = _api(support).get(url).data["results"]
        kinds = {(r["kind"], r["id"]) for r in rows}
        assert ("stk", tx_a.pk) in kinds and any(k == "c2b" for k, _ in kinds)

    def test_verifying_one_isps_payment_never_touches_another(self, gateway):
        op_a, tx_a = _sold(slug="vf-a2")
        op_b, tx_b = _sold(slug="vf-b2")
        gateway(_paid(tx_a.checkout_request_id))
        verification.verify_transaction(tx_a.pk)
        assert withdrawable_balance(op_a) == Decimal("97.00")
        assert withdrawable_balance(op_b) == Decimal("0.00")
        assert pending_verification(op_b) == Decimal("97.00")
