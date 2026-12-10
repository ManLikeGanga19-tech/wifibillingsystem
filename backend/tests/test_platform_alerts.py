"""The platform team hears about every new ISP: once at signup, once at first go-live."""

import pytest
from django.core import mail
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.core.models import Operator
from apps.core.settlement import activate_operator

from .factories import OperatorFactory, UserFactory
from .test_signup import COMPLETE, walk_to_step5

pytestmark = pytest.mark.django_db

TEAM = "ops@danamo.test"


def alerts():
    return [m for m in mail.outbox if TEAM in m.to]


def complete(c):
    return c.post(
        COMPLETE,
        {"password": "sup3rsecret", "confirm_password": "sup3rsecret", "accept_tos": True},
        format="json",
    )


def test_signup_emails_the_platform_team(settings, django_capture_on_commit_callbacks):
    settings.PLATFORM_ALERT_EMAILS = f" {TEAM} , "
    c = APIClient()
    walk_to_step5(c)
    with django_capture_on_commit_callbacks(execute=True):
        assert complete(c).status_code == 201

    [msg] = alerts()
    assert msg.subject == "New ISP signed up: Homelink Networks"
    assert "https://homelink.wifios.co.ke" in msg.body
    assert "jane@homelink.co.ke" in msg.body
    assert "Nairobi" in msg.body
    assert "Google search" in msg.body
    assert "Signed up:" in msg.body and "EAT" in msg.body


def test_no_recipients_means_no_alert(settings, django_capture_on_commit_callbacks):
    settings.PLATFORM_ALERT_EMAILS = ""
    c = APIClient()
    walk_to_step5(c)
    with django_capture_on_commit_callbacks(execute=True):
        assert complete(c).status_code == 201
    assert not any("New ISP" in m.subject for m in mail.outbox)


def test_first_go_live_emails_the_platform_team(settings, django_capture_on_commit_callbacks):
    settings.PLATFORM_ALERT_EMAILS = TEAM
    op = OperatorFactory(status=Operator.Status.PENDING, approved_at=None, name="Surf Co")
    with django_capture_on_commit_callbacks(execute=True):
        activate_operator(op, reason="settlement account added")

    [msg] = alerts()
    assert msg.subject == "ISP is live: Surf Co"
    assert "settlement account added" in msg.body
    assert "Trial ends" in msg.body


def test_reactivation_is_not_announced_again(settings, django_capture_on_commit_callbacks):
    settings.PLATFORM_ALERT_EMAILS = TEAM
    op = OperatorFactory(status=Operator.Status.PENDING, approved_at=None)
    with django_capture_on_commit_callbacks(execute=True):
        activate_operator(op, reason="settlement account added")
    op.status = Operator.Status.SUSPENDED
    op.save(update_fields=["status"])
    with django_capture_on_commit_callbacks(execute=True):
        activate_operator(op, reason="restored by platform")
    assert len(alerts()) == 1


def _broker_down(monkeypatch):
    from apps.notifications import tasks

    def boom(*a, **k):
        raise ConnectionError("broker unreachable")

    monkeypatch.setattr(tasks.send_platform_alert, "delay", boom)


def test_broker_down_never_breaks_signup(settings, django_capture_on_commit_callbacks,
                                         monkeypatch):
    """Queuing runs in on_commit; a dead broker must be logged, not raised to the ISP."""
    settings.PLATFORM_ALERT_EMAILS = TEAM
    _broker_down(monkeypatch)
    c = APIClient()
    walk_to_step5(c)
    with django_capture_on_commit_callbacks(execute=True):
        assert complete(c).status_code == 201
    assert Operator.objects.filter(slug="homelink").exists()


def test_broker_down_never_breaks_going_live(settings, django_capture_on_commit_callbacks,
                                             monkeypatch):
    settings.PLATFORM_ALERT_EMAILS = TEAM
    _broker_down(monkeypatch)
    op = OperatorFactory(status=Operator.Status.PENDING, approved_at=None)
    with django_capture_on_commit_callbacks(execute=True):
        activate_operator(op, reason="settlement account added")
    op.refresh_from_db()
    assert op.status == Operator.Status.ACTIVE


def test_alert_uses_the_owners_login_details(settings, django_capture_on_commit_callbacks):
    """contact_* is editable in Settings; the login phone/email is who actually signed up."""
    settings.PLATFORM_ALERT_EMAILS = TEAM
    op = OperatorFactory(status=Operator.Status.PENDING, approved_at=None,
                         contact_email="old@isp.test", contact_phone="254700000001")
    UserFactory(operator=op, role=Role.TENANT_OWNER, is_staff=True,
                phone="254711222333", email="owner@isp.test", name="Real Owner")
    with django_capture_on_commit_callbacks(execute=True):
        activate_operator(op, reason="settlement account added")
    [msg] = alerts()
    assert "Real Owner" in msg.body
    assert "254711222333" in msg.body
    assert "owner@isp.test" in msg.body
    assert "old@isp.test" in msg.body  # shown too, since it differs
    assert "Signed up:" in msg.body and "EAT" in msg.body
