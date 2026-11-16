"""Audit 2026-11-16: production carried the dev seed logins (admin12345)."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from .factories import OperatorFactory, UserFactory

pytestmark = pytest.mark.django_db


def test_seed_dev_refuses_to_run_with_debug_off(monkeypatch):
    monkeypatch.delenv("ALLOW_DEV_SEED", raising=False)
    with override_settings(DEBUG=False), pytest.raises(CommandError):
        call_command("seed_dev")


def test_reset_seed_passwords_reports_then_resets():
    weak = UserFactory(is_staff=True)
    weak.set_password("admin12345")
    weak.save()
    strong = UserFactory(is_staff=True)
    strong.set_password("a-real-password-9f3k")
    strong.save()
    demo_user = UserFactory(operator=OperatorFactory(slug="demo", is_demo=True))
    demo_user.set_password("demo1234")
    demo_user.save()
    version = weak.session_version

    out = StringIO()
    call_command("reset_seed_passwords", stdout=out)
    assert weak.phone in out.getvalue()
    assert strong.phone not in out.getvalue()
    assert demo_user.phone not in out.getvalue()
    weak.refresh_from_db()
    assert weak.check_password("admin12345")  # dry run changed nothing

    out = StringIO()
    call_command("reset_seed_passwords", "--apply", stdout=out)
    weak.refresh_from_db()
    assert not weak.check_password("admin12345")
    assert weak.must_change_password
    assert weak.session_version == version + 1
    temp = out.getvalue().split("temporary password: ")[1].split()[0]
    assert weak.check_password(temp)
    demo_user.refresh_from_db()
    assert demo_user.check_password("demo1234")  # the public demo login is left alone


def test_set_login_sets_email_and_prompted_password(monkeypatch):
    from apps.accounts.models import Role

    isp = OperatorFactory(slug="homelink")
    owner = UserFactory(operator=isp, role=Role.TENANT_OWNER, is_staff=True)
    answers = iter(["Homelink@2026", "Homelink@2026"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    call_command("set_login", "--owner-of", "homelink", "--email", "Owner@Example.com",
                 stdout=StringIO())
    owner.refresh_from_db()
    assert owner.email == "owner@example.com"
    assert owner.check_password("Homelink@2026")


def test_set_login_refuses_an_email_another_login_uses(monkeypatch):
    UserFactory(email="taken@example.com")
    other = UserFactory()
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "whatever-123")
    with pytest.raises(CommandError):
        call_command("set_login", "--phone", other.phone, "--email", "taken@example.com")


def test_set_login_can_move_a_login_to_a_new_phone(monkeypatch):
    user = UserFactory(phone="254700000000")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "Daniel.45_")
    call_command("set_login", "--phone", "254700000000", "--new-phone", "0797233957",
                 stdout=StringIO())
    user.refresh_from_db()
    assert user.phone == "254797233957"
    assert user.check_password("Daniel.45_")
