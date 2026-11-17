"""Money integrity: steps 1 and 2 of the money review.

Every test here guards a way money could be CREATED FROM NOTHING or LOST:

* two rejects racing each other refunded a payout twice (the ISP could withdraw it again);
* "paid" racing "reject" left a payout paid AND refunded;
* one M-Pesa transfer could be recorded as settling several payouts;
* a paybill payment could be recorded but never credited, and Safaricom's retry ignored;
* the lost-callback sweep could overwrite a payment the callback had just settled.

Races use REAL threads against Postgres (transaction=True), like test_concurrency.
"""

import threading
from decimal import Decimal

import pytest
from django.db import connections
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing.models import LedgerEntry, Payout
from apps.billing.services import (
    PayoutReferenceError,
    WalletError,
    credit_sale,
    mark_payout_paid,
    reject_payout,
    request_payout,
    wallet_balance,
)
from apps.payments.c2b import process_c2b_confirmation, release_held_payments
from apps.payments.gateways.base import PaymentEvent
from apps.payments.models import C2BPayment, Transaction
from apps.pppoe.models import Client

from .factories import (
    OperatorFactory,
    PppoeClientFactory,
    RouterFactory,
    TransactionFactory,
    UserFactory,
    mpesa_code,
)

pytestmark = pytest.mark.usefixtures("provider_confirms_instantly")


def _parallel(fns):
    barrier = threading.Barrier(len(fns))
    errors, results = [], []

    def wrap(fn):
        try:
            barrier.wait()
            results.append(fn())
        except Exception as exc:
            errors.append(exc)
        finally:
            for conn in connections.all():
                conn.close()

    threads = [threading.Thread(target=wrap, args=(fn,)) for fn in fns]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results, errors


def _funded_payout(amount="1000.00", withdraw="500.00"):
    op = OperatorFactory(slug=f"money-{mpesa_code().lower()}", name=f"Money {mpesa_code()}")
    op.hotspot_commission_pct = Decimal("0.00")
    op.save()
    credit_sale(TransactionFactory(operator=op, amount=Decimal(amount)))
    user = UserFactory(operator=op, is_staff=True)
    payout = request_payout(operator=op, amount=Decimal(withdraw), user=user)
    owner = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_OWNER)
    return op, payout, owner


# =====================================================================================
#  Payouts
# =====================================================================================


@pytest.mark.django_db(transaction=True)
class TestPayoutRaces:
    def test_ten_parallel_rejects_refund_exactly_once(self):
        op, payout, owner = _funded_payout()
        assert wallet_balance(op) == Decimal("500.00")  # held on request

        _, errors = _parallel([lambda: reject_payout(payout, by=owner, note="x")] * 10)

        assert len(errors) == 9 and all(isinstance(e, WalletError) for e in errors)
        refunds = LedgerEntry.objects.filter(payout=payout, entry_type=LedgerEntry.Type.ADJUSTMENT)
        assert refunds.count() == 1
        assert wallet_balance(op) == Decimal("1000.00")  # back once, never 1500

    def test_paid_racing_reject_has_exactly_one_outcome(self):
        op, payout, owner = _funded_payout()
        code = mpesa_code()
        fns = [lambda: mark_payout_paid(payout, by=owner, mpesa_reference=code)] * 5 + [
            lambda: reject_payout(payout, by=owner, note="x")
        ] * 5
        _parallel(fns)

        payout.refresh_from_db()
        refunds = LedgerEntry.objects.filter(payout=payout, entry_type=LedgerEntry.Type.ADJUSTMENT)
        if payout.status == Payout.Status.PAID:
            assert refunds.count() == 0 and wallet_balance(op) == Decimal("500.00")
        else:
            assert payout.status == Payout.Status.REJECTED
            assert refunds.count() == 1 and wallet_balance(op) == Decimal("1000.00")


@pytest.mark.django_db
class TestPayoutReferences:
    @pytest.mark.parametrize(
        "ref",
        ["", "X", "REF123", "QGH12345", "12345678901", "QGH-12345!", "QGH123456789"],
    )
    def test_rejects_anything_that_is_not_an_mpesa_code(self, ref):
        _, payout, owner = _funded_payout()
        with pytest.raises(PayoutReferenceError):
            mark_payout_paid(payout, by=owner, mpesa_reference=ref)
        payout.refresh_from_db()
        assert payout.status == Payout.Status.REQUESTED

    def test_normalises_case_and_spaces(self):
        _, payout, owner = _funded_payout()
        mark_payout_paid(payout, by=owner, mpesa_reference=" slk4h 7xq2b ")
        payout.refresh_from_db()
        assert payout.mpesa_reference == "SLK4H7XQ2B"

    def test_one_transfer_can_never_settle_two_payouts(self):
        _, first, owner = _funded_payout()
        _, second, _ = _funded_payout()
        mark_payout_paid(first, by=owner, mpesa_reference="SLK4H7XQ2B")
        with pytest.raises(PayoutReferenceError, match="already recorded"):
            mark_payout_paid(second, by=owner, mpesa_reference="slk4h7xq2b")
        second.refresh_from_db()
        assert second.status == Payout.Status.REQUESTED

    def test_bank_payouts_take_a_bank_reference(self):
        _, payout, owner = _funded_payout()
        Payout.objects.filter(pk=payout.pk).update(method=Payout.Method.BANK)
        payout.refresh_from_db()
        mark_payout_paid(payout, by=owner, mpesa_reference="FT2611170042/IM")
        payout.refresh_from_db()
        assert payout.status == Payout.Status.PAID

    def test_api_returns_400_for_a_bad_reference_and_owner_only(self):
        _, payout, owner = _funded_payout()
        url = f"/api/v1/billing/platform/payouts/{payout.pk}/mark_paid/"
        support = APIClient()
        support.force_authenticate(UserFactory(operator=None, is_staff=True,
                                               role=Role.PLATFORM_SUPPORT))
        assert support.post(url, {"mpesa_reference": mpesa_code()}).status_code == 403
        api = APIClient()
        api.force_authenticate(owner)
        resp = api.post(url, {"mpesa_reference": "nope"})
        assert resp.status_code == 400 and "mpesa_reference" in resp.data
        assert api.post(url, {"mpesa_reference": mpesa_code()}).status_code == 200


# =====================================================================================
#  Paybill (C2B) payments
# =====================================================================================


def _c2b(client, trans_id, amount="2000"):
    return {"TransID": trans_id, "BillRefNumber": client.account_number,
            "TransAmount": amount, "MSISDN": "254712345678", "FirstName": "Jane"}


@pytest.mark.django_db
class TestC2BAllOrNothing:
    def test_payment_and_credit_commit_together(self):
        c = PppoeClientFactory(balance=Decimal("-2000"))
        p = process_c2b_confirmation(_c2b(c, "TXOK000001"))
        c.refresh_from_db()
        assert p.status == C2BPayment.Status.MATCHED
        assert c.balance == Decimal("0")
        assert LedgerEntry.objects.filter(operator=c.operator, entry_type="sale").count() == 1

    def test_a_failed_credit_is_parked_never_lost_never_half_done(self, monkeypatch):
        from apps.billing import services as billing

        c = PppoeClientFactory(balance=Decimal("-2000"))

        def boom(*a, **k):
            raise RuntimeError("database hiccup")

        monkeypatch.setattr(billing, "credit_pppoe_payment", boom)
        p = process_c2b_confirmation(_c2b(c, "TXFAIL0001"))

        c.refresh_from_db()
        assert c.balance == Decimal("-2000")  # no half-applied credit
        assert not LedgerEntry.objects.filter(operator=c.operator).exists()
        # ...but the money is on record, in the review queue, with the reason.
        assert p.status == C2BPayment.Status.UNMATCHED
        assert "Auto-credit failed" in p.note
        assert C2BPayment.objects.filter(trans_id="TXFAIL0001").count() == 1

        # Safaricom retrying the same confirmation changes nothing (no double credit).
        monkeypatch.undo()
        again = process_c2b_confirmation(_c2b(c, "TXFAIL0001"))
        assert again.pk == p.pk
        c.refresh_from_db()
        assert c.balance == Decimal("-2000")

    def test_router_down_never_undoes_the_payment(self, monkeypatch):
        from apps.pppoe import services

        c = PppoeClientFactory(balance=Decimal("-2000"))
        services.suspend_client(c, reason="overdue")

        def offline(*a, **k):
            raise RuntimeError("router offline")

        monkeypatch.setattr(services, "_set_service_enabled", offline)
        process_c2b_confirmation(_c2b(c, "TXROUTER01"))
        c.refresh_from_db()
        assert c.balance == Decimal("0")  # banked
        assert c.status == Client.Status.SUSPENDED  # restore retried by the reconciler

    def test_released_held_payment_survives_a_router_failure(self, monkeypatch):
        from apps.pppoe import services

        c = PppoeClientFactory(balance=Decimal("-2000"))
        C2BPayment.objects.create(
            trans_id="TXHELD0001", bill_ref=c.account_number, amount=Decimal("2000"),
            operator=c.operator, client=c, status=C2BPayment.Status.HELD,
        )
        monkeypatch.setattr(services, "restore_client",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
        assert release_held_payments(c.operator) == 1
        c.refresh_from_db()
        assert c.balance == Decimal("0")


@pytest.mark.django_db(transaction=True)
class TestC2BStorm:
    def test_20_parallel_identical_confirmations_credit_once(self):
        c = PppoeClientFactory(balance=Decimal("-2000"))
        payload = _c2b(c, "TXSTORM001")
        _, errors = _parallel([lambda: process_c2b_confirmation(payload)] * 20)
        assert not errors, errors
        c.refresh_from_db()
        assert C2BPayment.objects.filter(trans_id="TXSTORM001").count() == 1
        assert c.balance == Decimal("0")
        assert LedgerEntry.objects.filter(operator=c.operator, entry_type="sale").count() == 1


# =====================================================================================
#  Lost-callback sweep (STK)
# =====================================================================================


@pytest.mark.django_db
def test_sweep_never_overwrites_a_payment_the_callback_just_settled(monkeypatch, settings):
    from datetime import timedelta

    from django.utils import timezone

    from apps.payments import tasks
    from apps.payments.services import process_stk_callback

    settings.RECONCILE_AFTER_SECONDS = 0
    router = RouterFactory()
    tx = TransactionFactory(operator=router.operator)
    Transaction.objects.filter(pk=tx.pk).update(created_at=timezone.now() - timedelta(minutes=1))

    class RacingGateway:
        def verify(self, t):
            # The real callback lands WHILE we are asking Daraja...
            process_stk_callback({"Body": {"stkCallback": {
                "CheckoutRequestID": t.checkout_request_id, "ResultCode": 0, "ResultDesc": "ok",
                "CallbackMetadata": {"Item": [{"Name": "Amount", "Value": float(t.amount)},
                                              {"Name": "MpesaReceiptNumber",
                                               "Value": "RACE000001"}]}}}})
            # ...and the query (stale by now) says the prompt failed.
            return PaymentEvent(reference=t.checkout_request_id, paid=False,
                                raw={"ResultCode": "1032", "ResultDesc": "Cancelled"})

    monkeypatch.setattr("apps.payments.gateways.gateway_for_transaction",
                        lambda t: RacingGateway())
    tasks.reconcile_pending_transactions()
    tx.refresh_from_db()
    assert tx.status == Transaction.Status.SUCCESS
    assert tx.mpesa_receipt == "RACE000001"

