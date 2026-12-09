"""An ISP paying WIFI.OS from their business TILL (Daraja B2B Express Checkout).

The same TopUp, the same idempotent credit, a different prompt: a USSD push to the till's
nominated number instead of a PIN prompt on a phone. What is worth breaking a build over:

  * the request goes to OUR paybill, from the ISP's till, for the exact amount;
  * a paid callback credits once, however many times it is replayed;
  * a cancel, a failure or an amount that is not what we asked for credits NOTHING;
  * a late callback still lands after we gave up waiting (TIMEOUT is our guess);
  * the B2B row is never chased by the STK reconciler (it has no CheckoutRequestID);
  * the receipt is confirmed afterwards with Transaction Status, only on an exact match;
  * forged traffic to the callback without the token is a 404.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing import platform_account as pa
from apps.billing import topup as topup_mod
from apps.billing.models import PlatformInvoice, PlatformLedgerEntry, TopUp
from apps.core.models import AuditLog
from apps.payments.daraja import DarajaClient, DarajaError

from .factories import OperatorFactory, UserFactory

pytestmark = pytest.mark.django_db


def drain(operator):
    PlatformLedgerEntry.objects.filter(operator=operator).delete()


def owner_client(operator):
    c = APIClient()
    c.force_authenticate(
        user=UserFactory(operator=operator, is_staff=True, role=Role.TENANT_OWNER)
    )
    return c


class FakeDaraja:
    """Stands in for DarajaClient.for_platform(); records what was asked."""

    def __init__(self):
        self.b2b_calls = []
        self.status_calls = []
        self.fail = None

    def b2b_express_checkout(self, **kwargs):
        if self.fail:
            raise DarajaError(self.fail)
        self.b2b_calls.append(kwargs)
        return {"code": "0", "status": "USSD Initiated Successfully"}

    def transaction_status(self, transaction_id, *, result_url, timeout_url):
        self.status_calls.append((transaction_id, result_url, timeout_url))
        return {"ConversationID": f"AG_{transaction_id}", "ResponseCode": "0"}


@pytest.fixture
def daraja(monkeypatch):
    fake = FakeDaraja()
    monkeypatch.setattr(
        topup_mod.DarajaClient, "for_platform", classmethod(lambda cls: fake)
    )
    return fake


def b2b_row(operator, *, amount="800.00", credit="800.00", ref="ref-1", till="123456"):
    return TopUp.objects.create(
        operator=operator,
        channel=TopUp.Channel.B2B,
        amount=Decimal(amount),
        credit=Decimal(credit),
        till=till,
        request_ref_id=ref,
    )


def paid(ref="ref-1", amount="800", receipt="TX123"):
    return {
        "resultCode": "0",
        "resultDesc": "The service request is processed successfully.",
        "requestId": ref,
        "amount": amount,
        "transactionId": receipt,
        "conversationID": "AG_conv",
        "status": "SUCCESS",
    }


# --- the Daraja request -----------------------------------------------------------------


def test_the_client_sends_till_to_our_paybill_for_the_exact_amount(monkeypatch, settings):
    settings.DARAJA_CALLBACK_BASE_URL = "https://api.example.test"
    settings.DARAJA_B2B_PARTNER_NAME = "WIFI.OS"
    client = DarajaClient(
        consumer_key="k", consumer_secret="s", shortcode="600000", passkey="p"
    )
    sent = {}

    def fake_post(path, payload):
        sent["path"], sent["payload"] = path, payload
        return {"code": "0", "status": "USSD Initiated Successfully"}

    monkeypatch.setattr(client, "_post", fake_post)
    client.b2b_express_checkout(
        debit_till="123456", amount=800, payment_ref="TOPUP7",
        request_ref_id="ref-xyz", callback_path="/cb/",
    )
    p = sent["payload"]
    assert sent["path"] == "/v1/ussdpush/get-msisdn"
    assert p["primaryShortCode"] == "123456"  # the ISP's till pays...
    assert p["receiverShortCode"] == "600000"  # ...our paybill
    assert p["amount"] == "800"
    assert p["RequestRefID"] == "ref-xyz"
    assert p["callbackUrl"] == "https://api.example.test/cb/"
    assert p["partnerName"] == "WIFI.OS"


def test_a_rejected_push_raises(monkeypatch):
    client = DarajaClient(
        consumer_key="k", consumer_secret="s", shortcode="600000", passkey="p"
    )
    monkeypatch.setattr(client, "_post", lambda path, payload: {"code": "1", "status": "no"})
    with pytest.raises(DarajaError):
        client.b2b_express_checkout(
            debit_till="123456", amount=1, payment_ref="x", request_ref_id="r",
            callback_path="/cb/",
        )


# --- starting one -----------------------------------------------------------------------


def test_initiate_creates_a_b2b_topup_and_prompts_the_till(daraja):
    operator = OperatorFactory(slug="b2b-start")
    row = topup_mod.initiate_b2b(operator=operator, till="12 34 56", bundle_id="growth")

    assert row.channel == TopUp.Channel.B2B
    assert row.till == "123456"
    assert row.amount == Decimal("3750.00") and row.credit == Decimal("4000.00")
    assert row.checkout_request_id is None  # never chased by the STK reconciler
    (call,) = daraja.b2b_calls
    assert call["debit_till"] == "123456"
    assert call["amount"] == 3750
    assert call["request_ref_id"] == row.request_ref_id
    assert call["callback_path"] == (
        f"/api/v1/billing/topup/b2b/callback/{settings.DARAJA_CALLBACK_TOKEN}/"
    )


def test_a_refused_push_leaves_no_orphan_row(daraja):
    operator = OperatorFactory(slug="b2b-refused")
    daraja.fail = "Invalid primaryShortCode"
    with pytest.raises(topup_mod.TopUpError):
        topup_mod.initiate_b2b(operator=operator, till="123456", amount=500)
    assert not TopUp.objects.filter(operator=operator).exists()


@pytest.mark.parametrize(
    "error",
    [DarajaError("/v1/ussdpush/get-msisdn failed (504): TARGET_READ_TIMEOUT"),
     "timeout"],
)
def test_no_answer_is_not_a_refusal_so_a_late_callback_still_credits(daraja, error):
    """Seen in the sandbox: Safaricom's gateway took the request and answered 504. The prompt
    may still have gone out, so the row must survive for its callback."""
    import httpx

    operator = OperatorFactory(slug=f"b2b-504-{len(str(error))}")
    drain(operator)
    daraja.fail = None

    def unclear(**kwargs):
        raise httpx.ReadTimeout("read timed out") if error == "timeout" else error

    daraja.b2b_express_checkout = unclear
    row = topup_mod.initiate_b2b(operator=operator, till="123456", amount=800)

    row.refresh_from_db()
    assert row.status == TopUp.Status.PENDING and row.result_desc
    topup_mod.handle_b2b_callback(paid(ref=row.request_ref_id))
    row.refresh_from_db()
    assert row.status == TopUp.Status.SUCCESS
    assert pa.balance(operator) == Decimal("800.00")


def test_a_clear_4xx_refusal_still_leaves_no_row(daraja):
    operator = OperatorFactory(slug="b2b-400")
    daraja.fail = "/v1/ussdpush/get-msisdn failed (400): Invalid primaryShortCode"
    with pytest.raises(topup_mod.TopUpError):
        topup_mod.initiate_b2b(operator=operator, till="123456", amount=500)
    assert not TopUp.objects.filter(operator=operator).exists()


@pytest.mark.parametrize("till", ["", "12", "12345678", "abc"])
def test_a_bad_till_is_refused_before_anything_is_sent(daraja, till):
    operator = OperatorFactory(slug=f"b2b-bad-{len(till)}")
    with pytest.raises(topup_mod.TopUpError):
        topup_mod.initiate_b2b(operator=operator, till=till, amount=500)
    assert daraja.b2b_calls == []


# --- the callback -----------------------------------------------------------------------


def test_a_paid_callback_credits_once_however_often_it_is_replayed():
    operator = OperatorFactory(slug="b2b-paid")
    drain(operator)
    row = b2b_row(operator)

    for _ in range(3):
        topup_mod.handle_b2b_callback(paid())

    row.refresh_from_db()
    assert row.status == TopUp.Status.SUCCESS
    assert row.mpesa_receipt == "TX123"
    assert PlatformLedgerEntry.objects.filter(topup=row).count() == 1
    assert pa.balance(operator) == Decimal("800.00")


def test_paying_what_is_owed_settles_the_outstanding_statement():
    """This is how a monthly statement is paid from a till: a top-up that clears the debt."""
    operator = OperatorFactory(slug="b2b-invoice")
    drain(operator)
    pa.accrue_fee(operator, Decimal("800.00"), reason=PlatformLedgerEntry.Reason.BASE_FEE,
                  period="2026-11")
    inv = PlatformInvoice.objects.create(operator=operator, period="2026-11",
                                         base_fee=Decimal("800"), total=Decimal("800"))
    b2b_row(operator)

    topup_mod.handle_b2b_callback(paid())

    inv.refresh_from_db()
    assert inv.status == PlatformInvoice.Status.PAID


@pytest.mark.parametrize("code", ["4001", "2001", "1"])
def test_a_cancelled_or_failed_callback_credits_nothing(code):
    operator = OperatorFactory(slug=f"b2b-fail-{code}")
    drain(operator)
    row = b2b_row(operator)

    topup_mod.handle_b2b_callback({"resultCode": code, "requestId": "ref-1"})

    row.refresh_from_db()
    assert row.status == TopUp.Status.FAILED
    assert row.result_desc
    assert pa.balance(operator) == Decimal("0.00")


def test_an_amount_we_did_not_ask_for_credits_nothing_and_is_audited():
    operator = OperatorFactory(slug="b2b-short")
    drain(operator)
    row = b2b_row(operator, amount="800.00")

    topup_mod.handle_b2b_callback(paid(amount="1"))

    row.refresh_from_db()
    assert row.status == TopUp.Status.FAILED
    assert "mismatch" in row.result_desc.lower()
    assert pa.balance(operator) == Decimal("0.00")
    assert AuditLog.objects.filter(action="platform_topup_amount_mismatch").exists()


def test_a_callback_for_a_request_we_never_made_is_ignored():
    assert topup_mod.handle_b2b_callback(paid(ref="never-sent")) is None
    assert topup_mod.handle_b2b_callback({"resultCode": "0"}) is None


def test_an_stk_topup_cannot_be_settled_through_the_b2b_callback():
    operator = OperatorFactory(slug="b2b-cross")
    drain(operator)
    stk = TopUp.objects.create(operator=operator, amount=Decimal("800"),
                               credit=Decimal("800"), phone="254700000001",
                               checkout_request_id="ws_CO_x", request_ref_id="ref-stk")
    assert topup_mod.handle_b2b_callback(paid(ref="ref-stk")) is None
    stk.refresh_from_db()
    assert stk.status == TopUp.Status.PENDING


# --- nobody answered ----------------------------------------------------------------------


def test_an_unanswered_prompt_times_out_but_a_late_callback_still_lands():
    operator = OperatorFactory(slug="b2b-late")
    drain(operator)
    row = b2b_row(operator)
    TopUp.objects.filter(pk=row.pk).update(
        created_at=timezone.now() - timedelta(minutes=topup_mod.B2B_TIMEOUT_MINUTES + 1)
    )

    assert topup_mod.time_out_stale_b2b() == 1
    row.refresh_from_db()
    assert row.status == TopUp.Status.TIMEOUT

    topup_mod.handle_b2b_callback(paid())  # Safaricom answers after all

    row.refresh_from_db()
    assert row.status == TopUp.Status.SUCCESS
    assert pa.balance(operator) == Decimal("800.00")


def test_the_stk_reconciler_never_touches_a_b2b_topup(monkeypatch):
    from apps.billing.tasks import reconcile_pending_topups

    operator = OperatorFactory(slug="b2b-noreconcile")
    row = b2b_row(operator)
    TopUp.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(minutes=5))

    class Boom:
        def stk_query(self, *_):
            raise AssertionError("a B2B row must not be STK-queried")

    monkeypatch.setattr(topup_mod.DarajaClient, "for_platform", classmethod(lambda c: Boom()))
    reconcile_pending_topups()
    row.refresh_from_db()
    assert row.status == TopUp.Status.PENDING


# --- verification by Transaction Status ----------------------------------------------------


def status_result(conversation, *, receipt="TX123", amount="800.00", code=0,
                  status="Completed"):
    return {
        "Result": {
            "ResultCode": code,
            "ConversationID": conversation,
            "ResultParameters": {
                "ResultParameter": [
                    {"Key": "ReceiptNo", "Value": receipt},
                    {"Key": "Amount", "Value": amount},
                    {"Key": "TransactionStatus", "Value": status},
                ]
            },
        }
    }


def test_the_sweep_asks_daraja_and_an_exact_answer_verifies(daraja):
    operator = OperatorFactory(slug="b2b-verify")
    row = b2b_row(operator)
    topup_mod.handle_b2b_callback(paid())

    out = topup_mod.sweep_b2b()

    assert out["requested"] == 1
    ((receipt, result_url, _),) = daraja.status_calls
    assert receipt == "TX123"
    assert "/api/v1/billing/topup/b2b/status-result/" in result_url
    assert topup_mod.apply_b2b_status_result(status_result("AG_TX123")) == "verified"
    row.refresh_from_db()
    assert row.verified_at is not None


@pytest.mark.parametrize(
    "kwargs",
    [{"receipt": "OTHER"}, {"amount": "1.00"}, {"code": 1}, {"status": "Reversed"}],
)
def test_anything_less_than_an_exact_answer_is_flagged_not_verified(daraja, kwargs):
    operator = OperatorFactory(slug=f"b2b-flag-{len(str(kwargs))}")
    row = b2b_row(operator)
    topup_mod.handle_b2b_callback(paid())
    topup_mod.sweep_b2b()

    assert topup_mod.apply_b2b_status_result(status_result("AG_TX123", **kwargs)) == (
        "needs_review"
    )
    row.refresh_from_db()
    assert row.verified_at is None
    assert row.verification_note


def test_without_an_initiator_the_sweep_leaves_it_for_the_owner(monkeypatch):
    operator = OperatorFactory(slug="b2b-noinit")
    b2b_row(operator)
    topup_mod.handle_b2b_callback(paid())

    class Unconfigured:
        def transaction_status(self, *a, **k):
            raise DarajaError("Transaction Status is not configured (...)")

    monkeypatch.setattr(
        topup_mod.DarajaClient, "for_platform", classmethod(lambda c: Unconfigured())
    )
    assert topup_mod.sweep_b2b()["requested"] == 0


# --- the HTTP surface -----------------------------------------------------------------------


def test_switched_off_by_default_the_till_option_is_hidden_and_refused(daraja, settings):
    """Until Safaricom enables B2B Express Checkout on the live paybill, no ISP may meet a
    button that cannot work."""
    settings.DARAJA_B2B_ENABLED = False
    operator = OperatorFactory(slug="b2b-off")
    c = owner_client(operator)
    assert c.get(reverse("platform-account")).data["b2b_enabled"] is False
    resp = c.post(reverse("topup-b2b"), {"till": "123456", "amount": "500"}, format="json")
    assert resp.status_code == 400
    assert daraja.b2b_calls == []
    assert not TopUp.objects.filter(operator=operator).exists()


def test_the_console_starts_a_till_topup(daraja, settings):
    settings.DARAJA_B2B_ENABLED = True
    operator = OperatorFactory(slug="b2b-api")
    assert owner_client(operator).get(reverse("platform-account")).data["b2b_enabled"] is True
    resp = owner_client(operator).post(
        reverse("topup-b2b"), {"till": "123456", "amount": "500"}, format="json"
    )
    assert resp.status_code == 200, resp.data
    assert resp.data["channel"] == "b2b"
    status = owner_client(operator).get(reverse("topup-status", args=[resp.data["id"]]))
    assert status.data["channel"] == "b2b" and status.data["status"] == "pending"


def test_the_callback_needs_the_token():
    operator = OperatorFactory(slug="b2b-token")
    drain(operator)
    b2b_row(operator)
    c = APIClient()
    bad = c.post("/api/v1/billing/topup/b2b/callback/guess/", paid(), format="json")
    assert bad.status_code == 404
    assert pa.balance(operator) == Decimal("0.00")

    good = c.post(
        reverse("topup-b2b-callback", args=[settings.DARAJA_CALLBACK_TOKEN]),
        paid(), format="json",
    )
    assert good.status_code == 200
    assert pa.balance(operator) == Decimal("800.00")


def test_unverified_till_topups_are_listed_and_the_owner_can_sign_them_off():
    operator = OperatorFactory(slug="b2b-held")
    row = b2b_row(operator)
    topup_mod.handle_b2b_callback(paid())

    support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
    owner = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_OWNER)
    sc, oc = APIClient(), APIClient()
    sc.force_authenticate(support)
    oc.force_authenticate(owner)

    rows = sc.get(reverse("held-payments")).data["results"]
    assert ("b2b", row.pk) in {(r["kind"], r["id"]) for r in rows}

    body = {"kind": "b2b", "id": row.pk, "note": "seen on M-Pesa statement"}
    assert oc.post(reverse("verify-held-payment"), body).status_code == 200
    row.refresh_from_db()
    assert row.verified_at is not None
