"""Internal email to the platform team when an ISP onboards.

Signup and activation are fully self-serve, so this is how a person finds out a new
ISP has arrived and can follow up. It must never get in the way of signup itself.
"""

from unittest import mock

import pytest
from django.core import mail

from apps.core.models import Operator
from apps.signup import alerts

from .test_signup import COMPLETE, walk_to_step5

pytestmark = pytest.mark.django_db

FINISH = {"password": "sup3rsecret", "confirm_password": "sup3rsecret", "accept_tos": True}


def _alerts():
    return [m for m in mail.outbox if m.subject.startswith("[WIFI.OS]")]


def _sign_up(django_capture_on_commit_callbacks):
    from rest_framework.test import APIClient

    c = APIClient()
    walk_to_step5(c)
    with django_capture_on_commit_callbacks(execute=True):
        resp = c.post(COMPLETE, FINISH, format="json")
    assert resp.status_code == 201, resp.content
    return Operator.objects.get(slug="homelink")


def _go_live(operator, django_capture_on_commit_callbacks):
    from apps.core.settlement import set_settlement_account

    with django_capture_on_commit_callbacks(execute=True):
        set_settlement_account(
            operator, method="bank", payout_bank_name="I&M Bank",
            payout_bank_account_number="12345678", payout_bank_account_name="Homelink Ltd",
        )


class TestSignupAlert:
    def test_completed_signup_emails_the_platform_team(
        self, settings, django_capture_on_commit_callbacks
    ):
        settings.PLATFORM_ONBOARDING_ALERT_EMAILS = "ops@danamo.test, owner@danamo.test"
        _sign_up(django_capture_on_commit_callbacks)

        [msg] = _alerts()
        assert msg.subject == "[WIFI.OS] New ISP signed up: Homelink Networks"
        assert msg.to == ["ops@danamo.test", "owner@danamo.test"]
        for expected in (
            "Homelink Networks",
            "https://homelink.wifios.co.ke",
            "Jane Doe",
            "jane@homelink.co.ke",
            "254722111222",
            "Nairobi",
            "Google search",
            "https://admin.wifios.co.ke/#/tenants",
        ):
            assert expected in msg.body, expected

    def test_off_when_no_recipients_configured(
        self, settings, django_capture_on_commit_callbacks
    ):
        settings.PLATFORM_ONBOARDING_ALERT_EMAILS = ""
        _sign_up(django_capture_on_commit_callbacks)
        assert _alerts() == []

    def test_smtp_failure_does_not_break_signup(
        self, settings, django_capture_on_commit_callbacks
    ):
        settings.PLATFORM_ONBOARDING_ALERT_EMAILS = "ops@danamo.test"
        with mock.patch.object(alerts, "send_mail", side_effect=OSError("smtp down")):
            op = _sign_up(django_capture_on_commit_callbacks)
        assert op.status == Operator.Status.PENDING

    def test_broker_failure_does_not_break_signup(
        self, settings, django_capture_on_commit_callbacks
    ):
        settings.PLATFORM_ONBOARDING_ALERT_EMAILS = "ops@danamo.test"
        with mock.patch.object(
            alerts.send_onboarding_alert, "delay", side_effect=ConnectionError("no broker")
        ):
            op = _sign_up(django_capture_on_commit_callbacks)
        assert op.pk


class TestGoLiveAlert:
    def test_first_activation_emails_the_platform_team(
        self, settings, django_capture_on_commit_callbacks
    ):
        settings.PLATFORM_ONBOARDING_ALERT_EMAILS = "ops@danamo.test"
        op = _sign_up(django_capture_on_commit_callbacks)
        mail.outbox.clear()

        _go_live(op, django_capture_on_commit_callbacks)

        [msg] = _alerts()
        assert msg.subject == "[WIFI.OS] ISP went live: Homelink Networks"
        assert "is now live" in msg.body
        assert "Went live:" in msg.body

    def test_reactivation_does_not_re_alert(
        self, settings, django_capture_on_commit_callbacks
    ):
        from apps.core.settlement import activate_operator

        settings.PLATFORM_ONBOARDING_ALERT_EMAILS = "ops@danamo.test"
        op = _sign_up(django_capture_on_commit_callbacks)
        _go_live(op, django_capture_on_commit_callbacks)

        op.refresh_from_db()
        op.status = Operator.Status.SUSPENDED if hasattr(Operator.Status, "SUSPENDED") \
            else Operator.Status.PENDING
        op.save(update_fields=["status"])
        mail.outbox.clear()

        with django_capture_on_commit_callbacks(execute=True):
            activate_operator(op, reason="restored by platform")
        assert _alerts() == []
