"""Login troubleshooting: the attempt log, the platform lookup/feed/actions, the guarded
bearer-token door, and self-service "forgot password".

The person at the login box must learn nothing (same 401, same reset answer). Platform
support must learn everything. And no ISP's attempts may surface under another ISP.
"""

from datetime import timedelta

import pytest
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts import login_audit, password_reset
from apps.accounts.auth_views import LOCKOUT_THRESHOLD, _lock_key
from apps.accounts.models import LoginAttempt, Role, User
from apps.core.models import AuditLog

from .factories import OperatorFactory, UserFactory

pytestmark = pytest.mark.django_db

LOGIN = "/api/v1/auth/login/"
TOKEN = "/api/v1/auth/token/"
RESET = "/api/v1/auth/password-reset/"
CONFIRM = "/api/v1/auth/password-reset/confirm/"
LOOKUP = "/api/v1/platform/logins/lookup/"
FEED = "/api/v1/platform/logins/"
PASSWORD = "sup3rsecret"


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()
    yield
    cache.clear()


def isp_owner(slug, **kw):
    op = OperatorFactory(slug=slug)
    user = UserFactory(operator=op, is_staff=True, role=Role.TENANT_OWNER, **kw)
    user.set_password(PASSWORD)
    user.save()
    return user


def as_user(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def platform_owner():
    return UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_OWNER)


def platform_support():
    return UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)


def login(identifier, password, path=LOGIN):
    return APIClient().post(path, {"phone": identifier, "password": password}, format="json")


def action(user_id, name, actor=None, reason="Caller verified by phone"):
    return as_user(actor or platform_owner()).post(
        f"/api/v1/platform/logins/users/{user_id}/{name}/", {"reason": reason}, format="json")


class TestAttemptLog:
    def test_success_is_recorded_with_the_isp(self):
        u = isp_owner("log-a")
        assert login(u.phone, PASSWORD).status_code == 200
        a = LoginAttempt.objects.get()
        assert (a.outcome, a.user, a.operator, a.channel) == ("success", u, u.operator, "console")

    def test_wrong_password_keeps_the_vague_answer_but_logs_the_reason(self):
        u = isp_owner("log-b")
        r = login(u.phone, "nope-nope")
        assert r.status_code == 401
        assert r.json()["detail"] == "Wrong phone/email or password."
        assert LoginAttempt.objects.get().outcome == "wrong_password"

    def test_unknown_account(self):
        r = login("ghost@nowhere.test", "whatever1")
        assert r.status_code == 401
        a = LoginAttempt.objects.get()
        assert (a.outcome, a.user, a.identifier) == ("unknown_account", None, "ghost@nowhere.test")

    def test_deactivated_account_is_told_apart_from_a_wrong_password(self):
        u = isp_owner("log-c")
        u.is_active = False
        u.save()
        r = login(u.phone, PASSWORD)  # the RIGHT password
        assert r.status_code == 401
        assert LoginAttempt.objects.get().outcome == "inactive_account"

    def test_locked_out_attempts_are_logged(self):
        u = isp_owner("log-d")
        cache.set(_lock_key(u.phone), LOCKOUT_THRESHOLD, 900)
        assert login(u.phone, PASSWORD).status_code == 429
        assert LoginAttempt.objects.get().outcome == "locked_out"

    def test_a_logging_failure_never_blocks_a_login(self, monkeypatch):
        u = isp_owner("log-e")
        monkeypatch.setattr(LoginAttempt.objects, "create",
                            lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")))
        assert login(u.phone, PASSWORD).status_code == 200

    def test_prune_keeps_30_days(self):
        old = LoginAttempt.objects.create(identifier="x", outcome="success")
        LoginAttempt.objects.filter(pk=old.pk).update(at=timezone.now() - timedelta(days=31))
        LoginAttempt.objects.create(identifier="y", outcome="success")
        assert login_audit.prune() == 1
        assert list(LoginAttempt.objects.values_list("identifier", flat=True)) == ["y"]


class TestTokenDoorIsGuarded:
    def test_token_endpoint_trips_the_same_lockout(self):
        u = isp_owner("tok-a")
        cache.set(_lock_key(u.phone), LOCKOUT_THRESHOLD, 900)
        r = login(u.phone, PASSWORD, path=TOKEN)
        assert r.status_code == 429
        a = LoginAttempt.objects.get()
        assert (a.outcome, a.channel) == ("locked_out", "token")

    def test_token_failures_count_toward_the_lockout(self):
        u = isp_owner("tok-b")
        assert login(u.phone, "bad-pass-1", path=TOKEN).status_code == 401
        assert cache.get(_lock_key(u.phone)) == 1

    def test_token_success_still_returns_tokens(self):
        u = isp_owner("tok-c")
        r = login(u.phone, PASSWORD, path=TOKEN)
        assert r.status_code == 200
        assert "access" in r.json() and "refresh" in r.json()


class TestLookup:
    def test_support_can_read_isp_users_cannot(self):
        u = isp_owner("lk-a")
        assert as_user(platform_support()).get(LOOKUP, {"q": u.phone}).status_code == 200
        assert as_user(u).get(LOOKUP, {"q": u.phone}).status_code == 403
        assert APIClient().get(LOOKUP, {"q": u.phone}).status_code in (401, 403)

    def test_findings_explain_inactive_locked_and_suspended(self):
        u = isp_owner("lk-b", email="owner@lkb.test")
        u.is_active = False
        u.save()
        u.operator.status = u.operator.Status.SUSPENDED
        u.operator.save()
        cache.set(_lock_key(u.phone), LOCKOUT_THRESHOLD, 900)
        body = as_user(platform_support()).get(LOOKUP, {"q": "OWNER@lkb.test"}).json()
        codes = {f["code"] for f in body["findings"]}
        assert {"inactive", "locked_out", "tenant_suspended"} <= codes
        assert body["account"]["id"] == u.pk
        assert body["lockout"]["locked"] is True

    def test_unknown_identifier(self):
        body = as_user(platform_support()).get(LOOKUP, {"q": "0700000999"}).json()
        assert body["account"] is None
        assert body["findings"][0]["code"] == "unknown_account"

    def test_healthy_account_says_nothing_blocks(self):
        u = isp_owner("lk-c", email="ok@lkc.test")
        body = as_user(platform_support()).get(LOOKUP, {"q": u.phone}).json()
        assert [f["code"] for f in body["findings"]] == ["nothing_blocking"]

    def test_attempts_never_cross_isps(self):
        """Two ISPs, both with failing logins. Each lookup shows only its own account's."""
        a = isp_owner("iso-a")
        b = isp_owner("iso-b")
        login(a.phone, "wrong-a-1")
        login(b.phone, "wrong-b-1")
        login(b.phone, "wrong-b-2")
        sup = as_user(platform_support())
        rows_a = sup.get(LOOKUP, {"q": a.phone}).json()["attempts"]
        rows_b = sup.get(LOOKUP, {"q": b.phone}).json()["attempts"]
        assert {r["user_id"] for r in rows_a} == {a.pk} and len(rows_a) == 1
        assert {r["user_id"] for r in rows_b} == {b.pk} and len(rows_b) == 2


class TestFeed:
    def test_feed_filters_by_isp_without_leaking_the_other(self):
        a = isp_owner("feed-a")
        b = isp_owner("feed-b")
        login(a.phone, "wrong-a-1")
        login(b.phone, "wrong-b-1")
        sup = as_user(platform_support())
        body = sup.get(FEED, {"operator": "feed-a"}).json()
        assert {r["operator"] for r in body["attempts"]} == {"feed-a"}
        assert body["totals"]["failed"] == 1
        everything = sup.get(FEED).json()
        assert everything["totals"]["failed"] == 2

    def test_feed_is_platform_only(self):
        u = isp_owner("feed-c")
        assert as_user(u).get(FEED).status_code == 403


class TestActions:
    def test_support_cannot_act_and_a_reason_is_required(self):
        u = isp_owner("act-a")
        assert action(u.pk, "clear-lockout", actor=platform_support()).status_code == 403
        assert action(u.pk, "clear-lockout", reason="").status_code == 400

    def test_platform_staff_are_not_managed_here(self):
        target = platform_support()
        assert action(target.pk, "temp-password").status_code == 403

    def test_clear_lockout_lets_them_in_and_is_audited(self):
        u = isp_owner("act-b")
        cache.set(_lock_key(u.phone), LOCKOUT_THRESHOLD, 900)
        assert login(u.phone, PASSWORD).status_code == 429
        assert action(u.pk, "clear-lockout").status_code == 200
        assert login(u.phone, PASSWORD).status_code == 200
        log = AuditLog.objects.get(action="login_support_clear_lockout")
        assert log.operator == u.operator and log.metadata["reason"]

    def test_temp_password_works_once_forces_a_change_and_ends_sessions(self):
        u = isp_owner("act-c", email="c@actc.test")
        before = u.session_version
        r = action(u.pk, "temp-password")
        assert r.status_code == 200
        temp = r.json()["temporary_password"]
        u.refresh_from_db()
        assert u.must_change_password and u.session_version == before + 1
        assert login(u.phone, PASSWORD).status_code == 401
        assert login(u.phone, temp).status_code == 200
        assert temp not in mail.outbox[-1].body  # the email never carries the password

    def test_reactivate(self):
        u = isp_owner("act-d")
        u.is_active = False
        u.save()
        assert action(u.pk, "reactivate").status_code == 200
        assert login(u.phone, PASSWORD).status_code == 200
        assert action(u.pk, "reactivate").status_code == 400  # already active

    def test_revoke_sessions_bumps_the_epoch(self):
        u = isp_owner("act-e")
        before = u.session_version
        assert action(u.pk, "revoke-sessions").status_code == 200
        u.refresh_from_db()
        assert u.session_version == before + 1

    def test_send_reset_link(self, django_capture_on_commit_callbacks):
        u = isp_owner("act-f", email="f@actf.test")
        with django_capture_on_commit_callbacks(execute=True):
            assert action(u.pk, "send-reset-link").status_code == 200
        assert mail.outbox[-1].to == ["f@actf.test"]
        assert "#reset=" in mail.outbox[-1].body

    def test_unknown_action_404(self):
        u = isp_owner("act-g")
        assert action(u.pk, "delete-everything").status_code == 404


class TestForgotPassword:
    def _request(self, identifier, capture):
        with capture(execute=True):
            return APIClient().post(RESET, {"identifier": identifier}, format="json")

    def _token_from_mail(self):
        return mail.outbox[-1].body.split("#reset=")[1].split()[0]

    def test_same_answer_for_real_and_unknown_accounts(self, django_capture_on_commit_callbacks):
        u = isp_owner("fp-a", email="a@fpa.test")
        real = self._request(u.email, django_capture_on_commit_callbacks)
        ghost = self._request("ghost@fpa.test", django_capture_on_commit_callbacks)
        assert real.status_code == ghost.status_code == 200
        assert real.json() == ghost.json()
        assert len(mail.outbox) == 1 and mail.outbox[0].to == ["a@fpa.test"]

    def test_link_points_at_the_configured_console(self, django_capture_on_commit_callbacks,
                                                   settings):
        settings.PASSWORD_RESET_CONSOLE_URL = "http://localhost:4600"
        u = isp_owner("fp-b", email="b@fpb.test")
        self._request(u.phone, django_capture_on_commit_callbacks)
        assert "http://localhost:4600/#reset=" in mail.outbox[-1].body

    def test_production_link_uses_the_isps_own_subdomain_not_the_request_host(
            self, django_capture_on_commit_callbacks, settings):
        settings.PASSWORD_RESET_CONSOLE_URL = ""
        u = isp_owner("fp-host", email="h@fph.test")
        with django_capture_on_commit_callbacks(execute=True):
            APIClient().post(RESET, {"identifier": u.email}, format="json",
                             HTTP_HOST="evil.example")
        assert "https://fp-host.wifios.co.ke/#reset=" in mail.outbox[-1].body
        assert "evil.example" not in mail.outbox[-1].body

    def test_one_mail_per_cooldown(self, django_capture_on_commit_callbacks):
        u = isp_owner("fp-c", email="c@fpc.test")
        self._request(u.email, django_capture_on_commit_callbacks)
        self._request(u.email, django_capture_on_commit_callbacks)
        assert len(mail.outbox) == 1

    def test_platform_staff_never_get_a_link(self, django_capture_on_commit_callbacks):
        staff = platform_owner()
        staff.email = "boss@platform.test"
        staff.save()
        self._request(staff.email, django_capture_on_commit_callbacks)
        assert mail.outbox == []

    def test_confirm_sets_the_password_ends_sessions_and_unlocks(
            self, django_capture_on_commit_callbacks):
        u = isp_owner("fp-d", email="d@fpd.test")
        cache.set(_lock_key(u.phone), LOCKOUT_THRESHOLD, 900)
        before = u.session_version
        self._request(u.email, django_capture_on_commit_callbacks)
        token = self._token_from_mail()
        r = APIClient().post(CONFIRM, {"token": token, "new_password": "brand-new-pass-77"},
                             format="json")
        assert r.status_code == 200, r.content
        u.refresh_from_db()
        assert u.session_version == before + 1
        assert login(u.phone, "brand-new-pass-77").status_code == 200
        assert LoginAttempt.objects.filter(user=u, outcome="reset_completed").exists()
        # Used once: the same link now fails.
        again = APIClient().post(CONFIRM, {"token": token, "new_password": "another-pass-88"},
                                 format="json")
        assert again.status_code == 400

    def test_sign_out_everywhere_voids_outstanding_links(self, django_capture_on_commit_callbacks):
        u = isp_owner("fp-e", email="e@fpe.test")
        self._request(u.email, django_capture_on_commit_callbacks)
        token = self._token_from_mail()
        User.objects.get(pk=u.pk).revoke_sessions()
        r = APIClient().post(CONFIRM, {"token": token, "new_password": "brand-new-pass-77"},
                             format="json")
        assert r.status_code == 400

    def test_weak_password_refused(self, django_capture_on_commit_callbacks):
        u = isp_owner("fp-f", email="f@fpf.test")
        self._request(u.email, django_capture_on_commit_callbacks)
        r = APIClient().post(CONFIRM, {"token": self._token_from_mail(), "new_password": "short"},
                             format="json")
        assert r.status_code == 400

    def test_garbage_token(self):
        r = APIClient().post(CONFIRM, {"token": "abc.def", "new_password": "brand-new-pass-77"},
                             format="json")
        assert r.status_code == 400

    def test_temporary_password_is_phone_friendly(self):
        p = password_reset.temporary_password()
        assert len(p) == 14 and p.count("-") == 2
        assert not set(p) & set("0O1lI")
