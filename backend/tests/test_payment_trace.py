"""The payment journey trace: "I paid and nothing happened" — where did the money stop?

What is worth breaking a build over:
  * every journey names the FIRST step that did not complete, in words;
  * it is built from the records the real payment paths write (the C2B confirmation, the
    wallet credit, the suspension), so it cannot drift from how money actually moves;
  * a payment that went fine reads as fine — no false alarms on a healthy payment;
  * it crosses tenants, so only platform staff may open it.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing.models import TopUp
from apps.billing.services import credit_sale
from apps.notifications.models import Message
from apps.payments.models import C2BPayment, Transaction
from apps.payments.trace import trace

from .factories import (
    OperatorFactory,
    PppoeClientFactory,
    SessionFactory,
    TransactionFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

URL = "/api/v1/platform/payments/trace/"


def platform():
    c = APIClient()
    c.force_authenticate(
        user=UserFactory(operator=None, is_staff=True, is_superuser=True,
                         role=Role.PLATFORM_OWNER)
    )
    return c


def steps(result) -> dict:
    return {s["key"]: s for s in result["steps"]}


def paid(tx, *, receipt="QWE123XYZ", verified=True):
    """What the STK callback does on success: mark paid, credit the wallet."""
    tx.status = Transaction.Status.SUCCESS
    tx.mpesa_receipt = receipt
    tx.result_code = 0
    tx.callback_received_at = timezone.now()
    tx.save()
    credit_sale(tx, settlement=tx.settlement)
    if verified:
        from apps.payments.verification import mark_reconciled_verified

        mark_reconciled_verified(tx)
    return tx


# --- hotspot ---------------------------------------------------------------------------


def test_a_hotspot_payment_that_went_fine_reads_as_fine():
    session = SessionFactory()
    tx = paid(session.transaction)
    Message.objects.create(
        operator=tx.operator, to_phone=tx.phone, body="You're connected",
        category=Message.Category.PAYMENT, status=Message.Status.SENT,
        sent_at=timezone.now(),
    )

    result = trace("hotspot", tx.pk)

    assert result["verdict"]["state"] == "ok", result["verdict"]
    s = steps(result)
    assert [k for k in s] == ["requested", "answered", "credited", "verified", "session", "sms"]
    assert all(step["state"] == "ok" for step in s.values())
    assert "QWE123XYZ" in s["answered"]["detail"]
    assert result["tenant"]["slug"] == tx.operator.slug


def test_paid_but_the_router_refused_the_session_is_where_it_stopped():
    session = SessionFactory(status="failed", provision_error="router unreachable")
    tx = paid(session.transaction)

    result = trace("hotspot", tx.pk)

    assert result["verdict"]["state"] == "stuck"
    assert result["verdict"]["step"] == "session"
    assert "router unreachable" in steps(result)["session"]["detail"]
    # Money steps before it were fine: the trace points at the router, not the payment.
    assert steps(result)["credited"]["state"] == "ok"


def test_paid_but_no_session_ever_created_is_stuck_once_it_is_not_just_slow():
    tx = paid(TransactionFactory())
    Transaction.objects.filter(pk=tx.pk).update(
        callback_received_at=timezone.now() - timedelta(minutes=30)
    )

    result = trace("hotspot", tx.pk)

    assert result["verdict"]["step"] == "session"
    assert steps(result)["session"]["state"] == "fail"


def test_paid_but_never_credited_to_the_wallet_is_caught():
    tx = TransactionFactory(status=Transaction.Status.SUCCESS, mpesa_receipt="QQQ1")

    result = trace("hotspot", tx.pk)

    assert steps(result)["credited"]["state"] == "fail"
    assert result["verdict"]["step"] == "credited"


def test_money_not_yet_confirmed_with_the_provider_needs_attention_not_alarm():
    session = SessionFactory()
    tx = paid(session.transaction, verified=False)
    tx.operator.notify_customers_sms = False
    tx.operator.save(update_fields=["notify_customers_sms"])

    result = trace("hotspot", tx.pk)

    assert steps(result)["verified"]["state"] == "warn"
    assert result["verdict"] == {
        "state": "attention", "step": "verified",
        "headline": result["verdict"]["headline"],
    }
    assert steps(result)["sms"]["state"] == "skip"  # SMS off for this ISP: not a fault


def test_a_cancelled_prompt_says_so_and_nothing_after_it_applies():
    tx = TransactionFactory(status=Transaction.Status.FAILED, result_code=1032,
                            result_desc="Request cancelled by user")

    result = trace("hotspot", tx.pk)

    s = steps(result)
    assert s["answered"]["state"] == "fail"
    assert "cancelled by user" in s["answered"]["detail"]
    assert {s[k]["state"] for k in ("credited", "verified", "session", "sms")} == {"skip"}


def test_a_prompt_nobody_answered_for_long_is_flagged_not_left_waiting():
    tx = TransactionFactory()
    Transaction.objects.filter(pk=tx.pk).update(
        created_at=timezone.now() - timedelta(minutes=20), reconcile_attempts=4
    )

    result = trace("hotspot", tx.pk)

    assert steps(result)["answered"]["state"] == "warn"
    assert "4 time" in steps(result)["answered"]["detail"]


def test_a_failed_receipt_sms_shows_the_gateway_error():
    session = SessionFactory()
    tx = paid(session.transaction)
    Message.objects.create(
        operator=tx.operator, to_phone=tx.phone, body="You're connected",
        category=Message.Category.PAYMENT, status=Message.Status.FAILED,
        error="Insufficient balance",
    )

    s = steps(trace("hotspot", tx.pk))["sms"]

    assert s["state"] == "warn"
    assert "Insufficient balance" in s["detail"]


def test_another_isps_sms_to_the_same_phone_is_not_mistaken_for_the_receipt():
    """Tenant isolation inside the trace: the receipt must be THIS ISP's message."""
    session = SessionFactory()
    tx = paid(session.transaction)
    Message.objects.create(
        operator=OperatorFactory(slug="another-isp"), to_phone=tx.phone, body="other ISP",
        category=Message.Category.PAYMENT, status=Message.Status.SENT,
    )

    assert steps(trace("hotspot", tx.pk))["sms"]["state"] == "warn"


# --- broadband (C2B) -------------------------------------------------------------------


def c2b(client, amount, trans_id="RKT1234567"):
    from apps.payments.c2b import process_c2b_confirmation

    return process_c2b_confirmation({
        "TransID": trans_id, "TransAmount": str(amount), "BillRefNumber": client.account_number,
        "MSISDN": "254711000111", "FirstName": "Jane",
    })


def suspended_owing(amount=Decimal("1500")):
    from apps.pppoe.services import suspend_client

    client = PppoeClientFactory(balance=-amount)
    suspend_client(client)  # overdue: a payment that clears it should restore the line
    client.refresh_from_db()
    return client


def test_a_broadband_payment_that_clears_the_debt_restores_the_line():
    client = suspended_owing()

    payment = c2b(client, 1500)
    result = trace("c2b", payment.pk)

    s = steps(result)
    assert s["matched"]["state"] == "ok"
    assert s["credited"]["state"] == "ok"
    assert s["line"]["state"] == "ok"
    assert "back on" in s["line"]["detail"]
    assert s["sms"]["state"] == "skip"
    # Only the provider confirmation is outstanding (held until verified).
    assert result["verdict"]["step"] == "verified"


def test_paid_up_but_the_router_would_not_switch_the_line_back_on(monkeypatch):
    client = suspended_owing()

    def router_down(c):
        raise RuntimeError("router unreachable")

    monkeypatch.setattr("apps.pppoe.services.restore_client", router_down)
    payment = c2b(client, 1500)

    result = trace("c2b", payment.pk)

    assert steps(result)["line"]["state"] == "fail"
    assert result["verdict"]["step"] == "line"
    assert "router" in steps(result)["line"]["detail"]


def test_a_part_payment_leaves_the_line_off_and_says_how_much_is_still_owed():
    client = suspended_owing(Decimal("1500"))

    payment = c2b(client, 500)
    s = steps(trace("c2b", payment.pk))

    assert s["invoices"]["state"] == "warn"
    assert "1,000.00" in s["invoices"]["detail"]
    assert s["line"]["state"] == "warn"


def test_a_line_the_isp_suspended_by_hand_is_not_blamed_on_the_payment():
    from apps.pppoe.services import suspend_client

    client = PppoeClientFactory(balance=Decimal("0"))
    suspend_client(client, reason="manual")

    payment = c2b(client, 1000)
    s = steps(trace("c2b", payment.pk))

    assert s["line"]["state"] == "warn"
    assert "by hand" in s["line"]["detail"]


def test_a_payment_to_an_unknown_account_points_at_the_unmatched_queue():
    from apps.payments.c2b import process_c2b_confirmation

    payment = process_c2b_confirmation({
        "TransID": "RKT9999999", "TransAmount": "1000", "BillRefNumber": "NOSUCH1",
        "MSISDN": "254711000111",
    })

    result = trace("c2b", payment.pk)

    assert payment.status == C2BPayment.Status.UNMATCHED
    assert result["verdict"]["step"] == "matched"
    assert "Unmatched" in steps(result)["matched"]["detail"]
    assert result["tenant"] is None


def test_a_matched_payment_with_no_account_behind_it_is_never_called_fine():
    """The status says matched, the data says nobody: the trace believes the data. Seen in
    dev data; a trace that reads 'every step completed' here would hide lost money."""
    payment = C2BPayment.objects.create(
        trans_id="RKTGHOST01", bill_ref="GHOST", amount=Decimal("2000"),
        status=C2BPayment.Status.MATCHED, operator=OperatorFactory(),
    )

    result = trace("c2b", payment.pk)

    assert result["verdict"]["state"] == "stuck"
    assert result["verdict"]["step"] == "matched"


# --- top-ups ---------------------------------------------------------------------------


def test_a_paid_topup_shows_the_credit_on_the_isps_account():
    from apps.billing import platform_account as pa
    from apps.billing.topup import _finish

    operator = OperatorFactory()
    b = pa.bundle("starter")
    row = TopUp.objects.create(operator=operator, amount=b.price, credit=b.credit,
                               bundle="starter", phone="254700000001",
                               checkout_request_id="ws_CO_trace")
    _finish(row, ok=True, receipt="TOP123")

    result = trace("topup", row.pk)

    assert result["verdict"]["state"] == "ok", result["verdict"]
    assert steps(result)["credited"]["state"] == "ok"
    assert steps(result)["verified"]["state"] == "skip"  # phone top-up: callback is proof


# --- the endpoint ----------------------------------------------------------------------


def test_platform_staff_can_trace_any_isps_payment():
    tx = paid(SessionFactory().transaction)

    r = platform().get(f"{URL}?kind=hotspot&id={tx.pk}")

    assert r.status_code == 200
    assert r.json()["tenant"]["slug"] == tx.operator.slug


def test_an_isp_cannot_trace_payments_even_its_own():
    """It crosses tenants by design, so it is platform-only. ISPs have their own search."""
    tx = TransactionFactory()
    c = APIClient()
    c.force_authenticate(user=UserFactory(operator=tx.operator, is_staff=True,
                                          role=Role.TENANT_OWNER))

    assert c.get(f"{URL}?kind=hotspot&id={tx.pk}").status_code == 403


def test_bad_requests_are_refused_plainly():
    c = platform()
    assert c.get(f"{URL}?kind=nonsense&id=1").status_code == 400
    assert c.get(f"{URL}?kind=hotspot&id=abc").status_code == 400
    assert c.get(f"{URL}?kind=hotspot&id=999999").status_code == 404


def test_search_finds_isp_topups_so_they_can_be_traced():
    operator = OperatorFactory(slug="topper-isp")
    TopUp.objects.create(operator=operator, amount=500, credit=500, bundle="starter",
                         phone="254700000077", mpesa_receipt="TOPRCPT99",
                         status=TopUp.Status.SUCCESS)

    data = platform().get("/api/v1/platform/search/?q=TOPRCPT99").json()

    assert [t["tenant"] for t in data["results"]["topups"]] == ["topper-isp"]
