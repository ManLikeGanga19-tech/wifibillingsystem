"""Platform Control > Messages: SMS/email delivery failures, without a shell.

Holds: failures are counted per channel and per ISP, classified by cause, and blamed on the
right party (us / the ISP / the data); stuck queues are found however old; recipient search
finds a customer's messages; two ISPs with colliding data stay apart; the System Health
board only goes red for OUR gateways; and resend is owner-only, audited, single-shot, and
refuses campaign / stale / non-failed messages.
"""

import itertools
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing import platform_account
from apps.billing.models import PlatformLedgerEntry
from apps.core.models import AuditLog
from apps.notifications import delivery
from apps.notifications.models import Campaign, Message, MessagingSettings

from .factories import OperatorFactory, UserFactory

pytestmark = pytest.mark.django_db

URL = "/api/v1/platform/messages/"
_n = itertools.count(1)


def isp():
    # The factory's default slug is fixed (get_or_create) -> two calls would be ONE ISP.
    return OperatorFactory(slug=f"isp-{next(_n)}")


def api(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


def staff(role=Role.PLATFORM_SUPPORT):
    return UserFactory(operator=None, is_staff=True, role=role)


def owner():
    return UserFactory(operator=None, is_staff=True, is_superuser=True, role=Role.PLATFORM_OWNER)


def msg(operator, *, status=Message.Status.FAILED, error="", channel="sms",
        phone="254711000001", age=None, **kw):
    m = Message.objects.create(
        operator=operator, channel=channel, status=status, error=error,
        to_phone=phone if channel != "email" else "",
        to_email="a@b.co" if channel == "email" else "",
        body="You are connected", category=kw.pop("category", Message.Category.PAYMENT), **kw,
    )
    if age is not None:
        Message.objects.filter(pk=m.pk).update(created_at=timezone.now() - age)
        m.refresh_from_db()
    return m


def report(**params):
    return api(staff()).get(URL, params).json()


class TestClassify:
    @pytest.mark.parametrize("error,cause", [
        ("Out of SMS balance. Top up in Settings > Communications.", "no_balance"),
        ("InsufficientBalance", "gateway_credit"),
        ("Recipient has no email address", "recipient"),
        ("InvalidPhoneNumber", "recipient"),
        ("HTTP 401: invalid api key", "auth"),
        ("InvalidSenderId", "auth"),
        ("HTTP 503: upstream down", "gateway"),
        ("Read timed out", "gateway"),
        ("something odd", "other"),
    ])
    def test_cause(self, error, cause):
        assert delivery.classify(error) == cause

    def test_fault_owner(self):
        assert delivery.fault_owner("no_balance", own_gateway=False) == "isp"
        assert delivery.fault_owner("recipient", own_gateway=False) == "data"
        assert delivery.fault_owner("gateway_credit", own_gateway=False) == "platform"
        assert delivery.fault_owner("gateway_credit", own_gateway=True) == "isp"
        assert delivery.fault_owner("auth", own_gateway=True) == "isp"


class TestReport:
    def test_platform_staff_only(self):
        isp_admin = UserFactory(operator=isp(), is_staff=True, role=Role.TENANT_OWNER)
        assert api(isp_admin).get(URL).status_code == 403
        assert APIClient().get(URL).status_code in (401, 403)
        assert api(staff()).get(URL).status_code == 200

    def test_counts_per_channel_and_window(self):
        op = isp()
        msg(op, status="sent")
        msg(op, error="HTTP 500")
        msg(op, channel="email", error="Recipient has no email address")
        msg(op, error="HTTP 500", age=timedelta(days=3))  # outside 24h
        data = report()
        sms = next(c for c in data["channels"] if c["channel"] == "sms")
        assert (sms["sent"], sms["failed"], sms["failure_rate"]) == (1, 1, 50.0)
        assert len(data["messages"]) == 2
        week = report(hours=168)
        assert next(c for c in week["channels"] if c["channel"] == "sms")["failed"] == 2

    def test_stuck_is_found_however_old(self):
        op = isp()
        msg(op, status="queued", age=timedelta(days=5))
        msg(op, status="queued")  # fresh: not stuck
        data = report(status="stuck")
        assert data["stuck"] == 1
        assert len(data["messages"]) == 1 and data["messages"][0]["stuck"] is True

    def test_retrying_is_queued_with_an_error(self):
        msg(isp(), status="queued", error="HTTP 502")
        data = report(status="retrying")
        assert data["retrying"] == 1 and data["messages"][0]["retrying"] is True

    def test_causes_errors_and_fault(self):
        managed = isp()
        own = isp()
        MessagingSettings.objects.create(operator=own, sms_provider="africastalking")
        msg(managed, error="InsufficientBalance")
        msg(own, error="InsufficientBalance")
        msg(managed, error="Out of SMS balance. Top up in Settings > Communications.")
        data = report()
        causes = {c["cause"]: c["count"] for c in data["causes"]}
        assert causes == {"gateway_credit": 2, "no_balance": 1}
        faults = {(m["operator"]["id"], m["cause"]): m["fault"] for m in data["messages"]}
        assert faults[(managed.id, "gateway_credit")] == "platform"
        assert faults[(own.id, "gateway_credit")] == "isp"
        assert faults[(managed.id, "no_balance")] == "isp"
        top = data["errors"][0]
        assert top["error"] == "InsufficientBalance" and top["count"] == 2 and top["operators"] == 2

    def test_cause_filter(self):
        op = isp()
        msg(op, error="HTTP 503")
        msg(op, error="InvalidPhoneNumber")
        rows = report(cause="recipient")["messages"]
        assert [r["error"] for r in rows] == ["InvalidPhoneNumber"]

    def test_recipient_search_normalises_the_number(self):
        op = isp()
        msg(op, phone="254711222333", error="HTTP 500")
        msg(op, phone="254799999999", error="HTTP 500")
        rows = report(q="0711 222 333")["messages"]
        assert [r["recipient"] for r in rows] == ["254711222333"]
        assert report(q="nonsense")["messages"] == []

    def test_two_isps_with_colliding_data_stay_apart(self):
        a = isp()
        b = isp()
        MessagingSettings.objects.create(operator=b, sms_provider="africastalking")
        # Same customer number, same error, at both ISPs.
        for op in (a, b):
            msg(op, phone="254711000001", error="HTTP 401: bad key")
        msg(a, phone="254711000001", error="HTTP 401: bad key")
        start = platform_account.balance(a)  # new ISPs may get starting credit
        PlatformLedgerEntry.objects.create(operator=a, amount=Decimal("50"),
                                           reason=PlatformLedgerEntry.Reason.TOPUP)
        data = report()
        ops = {o["id"]: o for o in data["operators"]}
        assert ops[a.id]["failed"] == 2 and ops[b.id]["failed"] == 1
        assert ops[a.id]["gateways"]["sms"]["own"] is False
        assert ops[b.id]["gateways"]["sms"]["own"] is True
        assert Decimal(ops[a.id]["sms_balance"]) == start + 50
        assert ops[b.id]["sms_balance"] is None  # their balance lives with their provider
        only_b = report(operator=b.slug)["messages"]
        assert {r["operator"]["id"] for r in only_b} == {b.id} and len(only_b) == 1
        assert {r["fault"] for r in only_b} == {"isp"}
        assert {r["fault"] for r in report(operator=str(a.id))["messages"]} == {"platform"}

    def test_healthy_isps_are_not_listed(self):
        msg(isp(), status="sent")
        assert report()["operators"] == []


class TestHealthCheck:
    def check(self):
        data = api(owner()).get("/api/v1/platform/health/").json()
        return next(c for c in data["checks"] if c["key"] == "messages")

    def test_ok_when_quiet(self):
        assert self.check()["state"] == "ok"

    def test_isp_side_failures_do_not_turn_the_board_red(self):
        op = isp()
        for _ in range(6):
            msg(op, error="Out of SMS balance. Top up in Settings > Communications.")
            msg(op, error="InvalidPhoneNumber")
        assert self.check()["state"] == "ok"

    def test_our_gateway_failing_is_critical(self):
        op = isp()
        for _ in range(5):
            msg(op, error="HTTP 503")
        assert self.check()["state"] == "crit"

    def test_a_stuck_queue_warns(self):
        msg(isp(), status="queued", age=timedelta(hours=1))
        assert self.check()["state"] == "warn"


class TestResend:
    def url(self, m):
        return f"{URL}{m.pk}/resend/"

    def test_owner_only_and_audited(self, django_capture_on_commit_callbacks):
        m = msg(isp(), error="HTTP 503")
        assert api(staff()).post(self.url(m)).status_code == 403
        with mock.patch("apps.notifications.tasks.send_message.delay") as send:
            with django_capture_on_commit_callbacks(execute=True):
                resp = api(owner()).post(self.url(m))
        assert resp.status_code == 200, resp.content
        m.refresh_from_db()
        assert m.status == "queued" and m.error == ""
        send.assert_called_once_with(m.pk)
        log = AuditLog.objects.get(action="platform_message_resend")
        assert log.operator_id == m.operator_id and log.target_id == str(m.pk)

    def test_a_second_click_cannot_send_it_twice(self, django_capture_on_commit_callbacks):
        m = msg(isp(), error="HTTP 503")
        with mock.patch("apps.notifications.tasks.send_message.delay") as send:
            with django_capture_on_commit_callbacks(execute=True):
                api(owner()).post(self.url(m))
                second = api(owner()).post(self.url(m))
        assert second.status_code == 400
        assert send.call_count == 1

    @pytest.mark.parametrize("kind", ["sent", "campaign", "stale", "bad_number"])
    def test_refuses(self, kind):
        op = isp()
        if kind == "sent":
            m = msg(op, status="sent")
        elif kind == "bad_number":
            # Fails identically on resend: the row keeps the bad number.
            m = msg(op, error="InvalidPhoneNumber")
        elif kind == "campaign":
            c = Campaign.objects.create(operator=op, name="Promo", body="hi", total_recipients=1)
            m = msg(op, error="HTTP 503", campaign=c, category=Message.Category.CAMPAIGN)
        else:
            m = msg(op, error="HTTP 503", age=timedelta(days=4))
        with mock.patch("apps.notifications.tasks.send_message.delay") as send:
            resp = api(owner()).post(self.url(m))
        assert resp.status_code == 400 and resp.json()["detail"]
        send.assert_not_called()
        m.refresh_from_db()
        assert m.status == ("sent" if kind == "sent" else "failed")

    def test_unknown_message_is_404(self):
        assert api(owner()).post(f"{URL}999999/resend/").status_code == 404
