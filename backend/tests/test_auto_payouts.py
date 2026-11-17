"""Automatic payouts (Daraja B2C to a phone, B2B to a paybill).

The rules these tests hold the line on:
  * nothing is ever sent twice by a machine (row lock, SENDING before the network call,
    no automatic retry after ANY failure, a forged "failed" cannot trigger a resend);
  * an unclear answer (timeout, 5xx) leaves the payout SENDING, never "free to resend";
  * only a CONFIRMED destination is automatic; the first payout (with its code) is manual;
  * every guard is re-checked at send time (statement mismatch, account changed);
  * a result callback settles only the exact send it names, once;
  * two ISPs never touch each other's payouts.
"""

from decimal import Decimal

import httpx
import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing.models import LedgerEntry, Payout, PayoutAutomation
from apps.billing.payout_dispatch import (
    DispatchError,
    apply_payout_result,
    dispatch_eligible,
    send_payout,
)
from apps.billing.services import request_payout
from apps.core.models import Operator
from apps.payments.daraja import DarajaClient
from apps.reconciliation.models import ReconException

from .factories import OperatorFactory, UserFactory, enrol_mfa, mfa_code

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("provider_confirms_instantly")]

TOKEN = "cb-token-xyz"
RESULT = f"/api/v1/billing/payouts/result/{TOKEN}/"
AUTOMATION = "/api/v1/billing/platform/payout-automation/"


@pytest.fixture(autouse=True)
def daraja(settings, monkeypatch):
    """A fake Safaricom. `calls` records every payout request; `mode` decides the answer."""
    settings.DARAJA_CONSUMER_KEY = "key"
    settings.DARAJA_CONSUMER_SECRET = "secret"
    settings.DARAJA_SHORTCODE = "600999"
    settings.DARAJA_PASSKEY = "pass"
    settings.DARAJA_INITIATOR_NAME = "apiop"
    settings.DARAJA_SECURITY_CREDENTIAL = "cred"
    settings.DARAJA_B2C_SHORTCODE = "3000111"
    settings.DARAJA_CALLBACK_TOKEN = TOKEN
    settings.DARAJA_CALLBACK_BASE_URL = "https://api.example.test"

    class Fake:
        calls: list = []
        mode = "accept"

    def fake_post(self, path, payload):
        Fake.calls.append((path, payload))
        if Fake.mode == "timeout":
            raise httpx.ReadTimeout("no answer")
        if Fake.mode == "refuse":
            return {"ResponseCode": "1", "ResponseDescription": "Insufficient funds"}
        return {"ResponseCode": "0", "ConversationID": f"AG_{len(Fake.calls)}",
                "OriginatorConversationID": payload["OriginatorConversationID"]}

    monkeypatch.setattr(DarajaClient, "_post", fake_post)
    Fake.calls = []
    return Fake


def auto(on=True, **kw):
    a = PayoutAutomation.current()
    a.auto_send = on
    for k, v in kw.items():
        setattr(a, k, Decimal(v))
    a.save()


def isp(slug, method="mpesa", confirmed=True):
    fields = dict(slug=slug, name=slug.title(), settlement_method=method,
                  settlement_verified_at=timezone.now() if confirmed else None)
    if method == "mpesa":
        fields["payout_phone"] = "254712345678"
    if method == "bank":
        fields.update(payout_bank_name="I&M", payout_bank_account_number="00112233",
                      payout_bank_account_name=slug)
    op = OperatorFactory(**fields)
    LedgerEntry.objects.create(operator=op, entry_type=LedgerEntry.Type.SALE,
                               amount=Decimal("100000"))
    return op


def ask(op, amount="1000"):
    user = UserFactory(operator=op, is_staff=True, role=Role.TENANT_OWNER)
    return request_payout(operator=op, amount=Decimal(amount), user=user)


def ok_result(p, receipt="SKB1234567", amount=None):
    return {"Result": {
        "ResultType": 0, "ResultCode": 0, "ResultDesc": "Processed",
        "OriginatorConversationID": p.dispatch_id, "ConversationID": "AG_1",
        "TransactionID": receipt,
        "ResultParameters": {"ResultParameter": [
            {"Key": "TransactionAmount", "Value": int(amount or p.net_amount)},
            {"Key": "TransactionReceipt", "Value": receipt},
        ]},
    }}


def fail_result(p, desc="The initiator is not allowed"):
    return {"Result": {"ResultType": 0, "ResultCode": 2001, "ResultDesc": desc,
                       "OriginatorConversationID": p.dispatch_id}}


def platform_owner():
    u = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_OWNER)
    return u, enrol_mfa(u)


def api(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


# ===================================================================================


class TestAutomaticSend:
    def test_a_confirmed_mpesa_payout_goes_out_on_request_and_settles_on_the_result(
        self, daraja, django_capture_on_commit_callbacks
    ):
        auto()
        op = isp("auto-one")
        with django_capture_on_commit_callbacks(execute=True):
            p = ask(op, "1000")
        p.refresh_from_db()
        assert p.status == Payout.Status.SENDING
        [(path, body)] = daraja.calls
        assert path == "/mpesa/b2c/v3/paymentrequest"
        # The ISP gets amount MINUS the transfer cost, as a whole-shilling M-Pesa amount,
        # from the payout shortcode, to the CONFIRMED phone, under our own id.
        assert body["Amount"] == int(p.net_amount) == 980
        assert body["PartyA"] == "3000111" and body["PartyB"] == "254712345678"
        assert body["OriginatorConversationID"] == p.dispatch_id
        assert body["ResultURL"].endswith(f"/api/v1/billing/payouts/result/{TOKEN}/")

        resp = APIClient().post(RESULT, ok_result(p), format="json")
        assert resp.status_code == 200
        p.refresh_from_db()
        assert p.status == Payout.Status.PAID and p.mpesa_reference == "SKB1234567"
        assert p.processed_at and p.processed_by is None

    def test_a_paybill_payout_uses_b2b_and_credits_the_account(self, daraja):
        auto()
        op = isp("auto-pb", method="paybill")
        p = ask(op)
        send_payout(p.pk)
        [(path, body)] = daraja.calls
        assert path == "/mpesa/b2b/v1/paymentrequest"
        assert body["CommandID"] == "BusinessPayBill"
        assert body["PartyB"] == op.settlement_paybill
        assert body["AccountReference"] == op.settlement_paybill_account

    def test_switched_off_by_default_nothing_moves_without_a_click(
        self, daraja, django_capture_on_commit_callbacks
    ):
        op = isp("auto-off")
        with django_capture_on_commit_callbacks(execute=True):
            p = ask(op)
        assert dispatch_eligible() == 0
        p.refresh_from_db()
        assert p.status == Payout.Status.REQUESTED and daraja.calls == []

    def test_the_FIRST_payout_to_a_new_destination_is_never_automatic(self, daraja):
        """It carries the confirmation code, which an M-Pesa transfer can't. It is also the
        exact payout an account takeover produces."""
        auto()
        op = isp("auto-new", confirmed=False)
        p = ask(op)
        assert p.confirmation_code
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError, match="First payout"):
            send_payout(p.pk, by=platform_owner()[0])  # not even the owner's button
        assert daraja.calls == []

    def test_bank_payouts_stay_manual(self, daraja):
        auto()
        p = ask(isp("auto-bank", method="bank"))
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError, match="Bank"):
            send_payout(p.pk, by=platform_owner()[0])

    def test_limits_per_payout_and_per_day(self, daraja):
        auto(max_auto_amount="5000", daily_auto_limit="3000")
        op = isp("auto-lim")
        big = ask(op, "6000")
        assert dispatch_eligible() == 0  # above the per-payout limit
        # The owner's explicit Send is how a big payout still goes.
        assert send_payout(big.pk, by=platform_owner()[0]).status == Payout.Status.SENDING
        apply_payout_result(ok_result(Payout.objects.get(pk=big.pk), "SKB0000001"))

        op2 = isp("auto-lim2")
        first = ask(op2, "2000")
        assert dispatch_eligible() == 1
        apply_payout_result(ok_result(Payout.objects.get(pk=first.pk), "SKB0000002"))
        second = ask(op2, "1500")  # 2000 + 1500 > 3000 automatic today
        assert dispatch_eligible() == 0
        second.refresh_from_db()
        assert second.status == Payout.Status.REQUESTED


class TestNeverTwice:
    def test_two_senders_at_once_send_once(self, daraja):
        auto()
        p = ask(isp("race"))
        send_payout(p.pk)
        with pytest.raises(DispatchError):
            send_payout(p.pk)
        with pytest.raises(DispatchError):
            send_payout(p.pk, by=platform_owner()[0])
        assert len(daraja.calls) == 1

    def test_a_refusal_goes_back_to_the_queue_and_is_NOT_retried_automatically(self, daraja):
        auto()
        daraja.mode = "refuse"
        p = ask(isp("refused"))
        p = send_payout(p.pk)
        assert p.status == Payout.Status.REQUESTED
        assert "Insufficient funds" in p.dispatch_error and p.dispatch_attempts == 1
        daraja.mode = "accept"
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError, match="previous send failed"):
            send_payout(p.pk)  # the on-request trigger, fired again
        assert len(daraja.calls) == 1
        # The owner, having checked, may send it again.
        assert send_payout(p.pk, by=platform_owner()[0]).status == Payout.Status.SENDING
        assert len(daraja.calls) == 2

    def test_no_clear_answer_stays_SENDING_and_is_never_resent(self, daraja):
        auto()
        daraja.mode = "timeout"
        p = send_payout(ask(isp("unclear")).pk)
        assert p.status == Payout.Status.SENDING
        assert "may have been sent" in p.dispatch_error
        daraja.mode = "accept"
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError):
            send_payout(p.pk, by=platform_owner()[0])
        assert len(daraja.calls) == 1
        # The result can still arrive late and settle it.
        assert apply_payout_result(ok_result(p)) == "paid"

    def test_a_forged_or_late_failure_cannot_cause_a_second_payment(self, daraja):
        auto()
        p = send_payout(ask(isp("forged-fail")).pk)
        assert apply_payout_result(fail_result(p)) == "failed"
        p.refresh_from_db()
        assert p.status == Payout.Status.REQUESTED
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError):
            send_payout(p.pk)
        assert len(daraja.calls) == 1

    def test_the_result_settles_once_and_only_its_own_send(self, daraja):
        auto()
        p = send_payout(ask(isp("once")).pk)
        assert apply_payout_result(ok_result(p)) == "paid"
        assert apply_payout_result(ok_result(p)) == "ignored"  # replay
        assert apply_payout_result(fail_result(p)) == "ignored"  # failure after paid
        p.refresh_from_db()
        assert p.status == Payout.Status.PAID
        assert apply_payout_result({"Result": {"ResultCode": 0,
                                               "OriginatorConversationID": "nope"}}) == "ignored"

    def test_a_different_amount_is_never_papered_over(self, daraja):
        auto()
        p = send_payout(ask(isp("short")).pk)
        assert apply_payout_result(ok_result(p, amount=500)) == "mismatch"
        p.refresh_from_db()
        assert p.status == Payout.Status.SENDING
        assert "expected KSh 980" in p.dispatch_error

    def test_the_callback_needs_the_token(self, daraja):
        auto()
        p = send_payout(ask(isp("tok")).pk)
        bad = APIClient().post("/api/v1/billing/payouts/result/wrong/", ok_result(p),
                               format="json")
        assert bad.status_code == 404
        p.refresh_from_db()
        assert p.status == Payout.Status.SENDING


class TestGuardsAtSendTime:
    def test_a_statement_mismatch_stops_the_send(self, daraja):
        auto()
        op = isp("flagged")
        p = ask(op)
        ReconException.objects.create(kind=ReconException.Kind.MISSING, operator=op,
                                      reference="X", detail="missing")
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError, match="mismatch"):
            send_payout(p.pk, by=platform_owner()[0])

    def test_an_account_changed_after_the_request_is_paid_by_hand(self, daraja):
        auto()
        op = isp("moved")
        p = ask(op)
        Operator.objects.filter(pk=op.pk).update(payout_phone="254700000001")
        with pytest.raises(DispatchError, match="changed"):
            send_payout(p.pk, by=platform_owner()[0])
        assert daraja.calls == []

    def test_the_demo_tenant_never_sends(self, daraja):
        auto()
        op = isp("demo-like")
        p = ask(op)
        Operator.objects.filter(pk=op.pk).update(is_demo=True)
        assert dispatch_eligible() == 0
        with pytest.raises(DispatchError, match="Demo"):
            send_payout(p.pk, by=platform_owner()[0])

    def test_two_isps_results_never_cross(self, daraja):
        auto()
        a = send_payout(ask(isp("iso-a")).pk)
        b = send_payout(ask(isp("iso-b")).pk)
        apply_payout_result(ok_result(a, "SKA0000001"))
        b.refresh_from_db()
        assert b.status == Payout.Status.SENDING
        assert Payout.objects.get(pk=a.pk).operator.slug == "iso-a"
        # One transfer code can never settle two payouts.
        assert apply_payout_result(ok_result(b, "SKA0000001")) == "mismatch"
        b.refresh_from_db()
        assert b.status == Payout.Status.SENDING


class TestOwnerApi:
    def test_send_needs_the_owners_second_factor(self, daraja):
        p = ask(isp("api-send"))
        boss, secret = platform_owner()
        url = f"/api/v1/billing/platform/payouts/{p.pk}/send/"
        support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
        assert api(support).post(url, {}, format="json").status_code == 403
        assert api(boss).post(url, {"mfa_code": "000000"}, format="json").status_code == 400
        resp = api(boss).post(url, {"mfa_code": mfa_code(secret)}, format="json")
        assert resp.status_code == 200 and resp.data["status"] == "sending"
        assert resp.data["automatic"] is False

    def test_the_queue_says_why_a_payout_cannot_be_sent(self, daraja):
        ask(isp("api-why", method="bank"))
        support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
        row = api(support).get("/api/v1/billing/platform/payouts/").data["results"][0]
        assert "Bank" in row["send_blocked"]

    def test_returning_a_send_to_the_queue_needs_a_note(self, daraja):
        daraja.mode = "timeout"
        p = send_payout(ask(isp("api-ret")).pk, by=platform_owner()[0])
        boss, _ = platform_owner()
        url = f"/api/v1/billing/platform/payouts/{p.pk}/return_to_queue/"
        assert api(boss).post(url, {"note": ""}, format="json").status_code == 409
        resp = api(boss).post(url, {"note": "Not on the M-Pesa statement"}, format="json")
        assert resp.status_code == 200 and resp.data["status"] == "requested"

    def test_a_stuck_send_can_be_marked_paid_from_the_statement(self, daraja):
        daraja.mode = "timeout"
        p = send_payout(ask(isp("api-paid")).pk, by=platform_owner()[0])
        boss, _ = platform_owner()
        resp = api(boss).post(f"/api/v1/billing/platform/payouts/{p.pk}/mark_paid/",
                              {"mpesa_reference": "SKC7654321"}, format="json")
        assert resp.status_code == 200 and resp.data["status"] == "paid"

    def test_the_switch_is_owner_only_with_a_second_factor(self, daraja):
        boss, secret = platform_owner()
        support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
        assert api(support).get(AUTOMATION).data["auto_send"] is False
        assert api(support).patch(AUTOMATION, {"auto_send": True}, format="json").status_code == 403
        no_code = api(boss).patch(AUTOMATION, {"auto_send": True}, format="json")
        assert no_code.status_code == 403 and no_code.data["mfa_required"] is True
        assert PayoutAutomation.current().auto_send is False
        resp = api(boss).patch(AUTOMATION, {"auto_send": True, "max_auto_amount": "15000",
                                            "mfa_code": mfa_code(secret)}, format="json")
        assert resp.status_code == 200
        assert resp.data["auto_send"] is True and resp.data["max_auto_amount"] == "15000.00"
        assert resp.data["configured"] is True
