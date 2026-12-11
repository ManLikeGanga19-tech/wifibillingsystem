"""A success callback that lands AFTER we gave up on the payment.

The customer approved the prompt, M-Pesa took the money, but the callback was slow: our
reconciler had already marked the transaction TIMEOUT (or FAILED). Ignoring the late
callback means the customer paid and got nothing. A genuine late success upgrades the
transaction, credits the sale once, awards loyalty once and provisions one session, and
is audited. Anything that doesn't look like a genuine full payment is still ignored.
"""

from decimal import Decimal

import pytest

from apps.billing.models import LedgerEntry
from apps.core.models import AuditLog
from apps.payments.models import Transaction
from apps.payments.services import process_stk_callback
from apps.provisioning.models import Session

from .factories import RouterFactory, TransactionFactory

pytestmark = pytest.mark.django_db


def paid(tx, *, receipt="LATE000001", amount=None, code=0):
    items = [{"Name": "MpesaReceiptNumber", "Value": receipt}]
    if amount is not False:
        value = amount if amount is not None else tx.amount
        items.append({"Name": "Amount", "Value": float(value)})
    body = {"CheckoutRequestID": tx.checkout_request_id, "ResultCode": code, "ResultDesc": "ok"}
    if code == 0:
        body["CallbackMetadata"] = {"Item": items}
    return {"Body": {"stkCallback": body}}


def given_up(status, **kw):
    router = RouterFactory()
    tx = TransactionFactory(operator=router.operator, router=router, **kw)
    Transaction.objects.filter(pk=tx.pk).update(status=status, result_desc="gave up")
    tx.refresh_from_db()
    return tx


def sales(tx):
    return LedgerEntry.objects.filter(transaction=tx, entry_type=LedgerEntry.Type.SALE)


@pytest.mark.parametrize("status", [Transaction.Status.TIMEOUT, Transaction.Status.FAILED])
def test_late_success_upgrades_and_provisions_once(status, django_capture_on_commit_callbacks):
    tx = given_up(status)
    with django_capture_on_commit_callbacks(execute=True):
        process_stk_callback(paid(tx))
    # Safaricom retries callbacks; a replay must change nothing.
    with django_capture_on_commit_callbacks(execute=True):
        process_stk_callback(paid(tx))

    tx.refresh_from_db()
    assert tx.status == Transaction.Status.SUCCESS
    assert tx.mpesa_receipt == "LATE000001"
    assert sales(tx).count() == 1
    assert Session.objects.filter(transaction=tx).count() == 1
    assert Session.objects.get(transaction=tx).status == Session.Status.ACTIVE
    log = AuditLog.objects.filter(action="mpesa_late_success").get()
    assert log.metadata["previous_status"] == status


def test_late_overpayment_still_counts():
    tx = given_up(Transaction.Status.TIMEOUT)
    process_stk_callback(paid(tx, amount=tx.amount + 10))
    tx.refresh_from_db()
    assert tx.status == Transaction.Status.SUCCESS


def test_late_success_is_held_until_the_provider_confirms_it():
    """A late callback is exactly what a forger would send, so it buys connection but not
    withdrawable money: the sale stays unverified until the provider confirms it."""
    tx = given_up(Transaction.Status.TIMEOUT)
    process_stk_callback(paid(tx))
    assert sales(tx).get().verified_at is None


@pytest.mark.parametrize(
    "why,callback",
    [
        ("short payment", lambda tx: paid(tx, amount=tx.amount - Decimal("1"))),
        ("no amount", lambda tx: paid(tx, amount=False)),
        ("no receipt", lambda tx: paid(tx, receipt="")),
        ("not a success", lambda tx: paid(tx, code=1032)),
    ],
)
def test_late_callback_that_is_not_a_full_payment_changes_nothing(why, callback):
    tx = given_up(Transaction.Status.TIMEOUT)
    process_stk_callback(callback(tx))
    tx.refresh_from_db()
    assert tx.status == Transaction.Status.TIMEOUT, why
    assert not sales(tx).exists()
    assert not Session.objects.filter(transaction=tx).exists()


def test_amount_mismatch_failure_is_never_upgraded():
    """FAILED because the success callback was SHORT (tampering). A second, full-looking
    callback for the same prompt can't be genuine: an STK push fixes the amount."""
    tx = given_up(Transaction.Status.FAILED)
    Transaction.objects.filter(pk=tx.pk).update(mpesa_receipt="SHORT00001")
    process_stk_callback(paid(tx, receipt="FULL000001"))
    tx.refresh_from_db()
    assert tx.status == Transaction.Status.FAILED
    assert not sales(tx).exists()


def test_rejected_by_provider_is_never_upgraded():
    """The provider itself said this was not paid. A callback can't overrule that."""
    tx = given_up(Transaction.Status.FAILED)
    Transaction.objects.filter(pk=tx.pk).update(
        verification_note="Rejected by provider verification: not paid"
    )
    process_stk_callback(paid(tx))
    tx.refresh_from_db()
    assert tx.status == Transaction.Status.FAILED


def test_receipt_already_used_by_another_payment_is_refused():
    """Replaying someone else's receipt onto a timed-out prompt must not buy anything."""
    other = TransactionFactory(mpesa_receipt="USED000001", status=Transaction.Status.SUCCESS)
    tx = given_up(Transaction.Status.TIMEOUT)
    process_stk_callback(paid(tx, receipt=other.mpesa_receipt))
    tx.refresh_from_db()
    assert tx.status == Transaction.Status.TIMEOUT
    assert not sales(tx).exists()


def test_success_is_still_terminal():
    """Only FAILED/TIMEOUT can be upgraded; a second success callback is a replay."""
    tx = given_up(Transaction.Status.SUCCESS)
    process_stk_callback(paid(tx, receipt="OTHER00001"))
    tx.refresh_from_db()
    assert tx.mpesa_receipt != "OTHER00001"
