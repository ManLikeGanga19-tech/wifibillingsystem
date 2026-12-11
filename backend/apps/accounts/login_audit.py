"""Login troubleshooting: record every sign-in attempt, and explain an account's sign-in
state to platform support.

The login box is deliberately vague ("Wrong phone/email or password.") so an attacker
learns nothing. That same vagueness meant that when an ISP phoned in with "I can't log in",
nobody could say why: wrong password? deactivated? locked out? typing an email that isn't on
the account? This module keeps the real answer, platform-side only:

  record_attempt()  one LoginAttempt row per attempt, with the true outcome
  diagnose()        everything that decides whether an account can sign in, as findings
  prune()           the 30-day retention sweep

Recording must never break a login, so every write here swallows and logs its own errors.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from .models import LoginAttempt, User

logger = logging.getLogger(__name__)

#: How long attempts are kept. Long enough to investigate any "I can't log in" call; short
#: enough that we are not sitting on months of IP addresses.
RETENTION_DAYS = 30


def client_ip(request) -> str | None:
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (fwd.split(",")[0].strip() or request.META.get("REMOTE_ADDR")) or None


def account_for(identifier: str) -> User | None:
    """The account a resolved login identifier points at (resolve_identifier has already
    turned a known email into that account's phone), or None."""
    return User.objects.select_related("operator").filter(phone=identifier).first()


def failure_outcome(user: User | None) -> str:
    """Why a credential check failed. Inactive is checked before the password: Django refuses
    a deactivated account even with the right password, which is exactly the case that sends
    an ISP owner round in circles resetting a password that was never the problem."""
    if user is None:
        return LoginAttempt.Outcome.UNKNOWN_ACCOUNT
    if not user.is_active:
        return LoginAttempt.Outcome.INACTIVE_ACCOUNT
    return LoginAttempt.Outcome.WRONG_PASSWORD


def record_attempt(request, *, identifier: str, outcome: str, user: User | None = None,
                   channel: str = "console") -> None:
    try:
        LoginAttempt.objects.create(
            identifier=(identifier or "")[:254].lower(),
            user=user,
            operator=getattr(user, "operator", None),
            outcome=outcome,
            channel=channel,
            ip=client_ip(request),
            user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:255],
            host=(request.get_host() if request is not None else "")[:255],
        )
    except Exception:  # never let bookkeeping cost someone their login
        logger.exception("Could not record a login attempt for %s", identifier)


# ---- lockout state (the counter lives in auth_views; this only reads/clears it) ----------


def lockout_state(identifier: str) -> dict:
    from .auth_views import LOCKOUT_THRESHOLD, _lock_key

    key = _lock_key(identifier)
    failures = cache.get(key, 0) or 0
    seconds_left = None
    ttl = getattr(cache, "ttl", None)
    if failures and callable(ttl):
        try:
            seconds_left = ttl(key)
        except Exception:
            seconds_left = None
    return {
        "failures": int(failures),
        "threshold": LOCKOUT_THRESHOLD,
        "locked": failures >= LOCKOUT_THRESHOLD,
        "seconds_left": seconds_left,
    }


def clear_lockout(identifier: str) -> None:
    from .auth_views import _clear_failures

    _clear_failures(identifier)


# ---- diagnosis ---------------------------------------------------------------------------


def _finding(level: str, code: str, text: str) -> dict:
    return {"level": level, "code": code, "text": text}


def find_account(q: str) -> tuple[str, User | None]:
    """Phone (any format) or email in -> (resolved identifier, account). Same resolution as
    the login box, so support sees exactly what the person typing would hit."""
    from .auth_views import resolve_identifier

    identifier = resolve_identifier(q)
    return identifier, account_for(identifier)


def diagnose(q: str) -> dict:
    """Everything that decides whether this person can sign in, most serious first."""
    from .mfa import payout_freeze_until
    from .password_reset import console_url

    identifier, user = find_account(q)
    since = timezone.now() - timedelta(days=RETENTION_DAYS)

    if user is None:
        attempts = LoginAttempt.objects.filter(identifier=identifier.lower(), at__gte=since)
        return {
            "query": q,
            "identifier": identifier,
            "account": None,
            "lockout": lockout_state(identifier),
            "findings": [
                _finding(
                    "error", "unknown_account",
                    "No account uses this phone or email. They may have signed up with a "
                    "different number or address, or the signup was never completed.",
                )
            ],
            "attempts": [_attempt_row(a) for a in attempts.select_related("operator")[:50]],
        }

    lock = lockout_state(user.phone)
    op = user.operator
    findings: list[dict] = []

    if not user.is_active:
        findings.append(_finding(
            "error", "inactive",
            "The account is DEACTIVATED. Login fails even with the right password, and "
            "the person only ever sees \"wrong phone/email or password\".",
        ))
    if lock["locked"]:
        mins = f" (about {round(lock['seconds_left'] / 60)} min left)" if lock["seconds_left"] else ""
        findings.append(_finding(
            "error", "locked_out",
            f"Locked out after {lock['failures']} failed attempts{mins}. Every login is "
            "refused until it expires or is cleared, even with the right password.",
        ))
    elif lock["failures"]:
        findings.append(_finding(
            "warn", "recent_failures",
            f"{lock['failures']} failed attempt(s) in the current window; the lock trips "
            f"at {lock['threshold']}.",
        ))
    if op is not None:
        if not op.is_active:
            findings.append(_finding(
                "error", "tenant_closed",
                f"Their ISP ({op.name}) is closed. Sign-in may succeed but the console "
                "refuses everything.",
            ))
        elif op.status == op.Status.SUSPENDED:
            findings.append(_finding(
                "error", "tenant_suspended",
                f"Their ISP ({op.name}) is SUSPENDED. Sign-in succeeds, then the console "
                "shows \"This ISP account has been suspended\".",
            ))
        elif op.status == op.Status.PENDING:
            findings.append(_finding(
                "info", "tenant_pending",
                f"Their ISP ({op.name}) is pending approval. They can sign in and set up, "
                "but money does not move yet.",
            ))
    if not user.has_usable_password():
        findings.append(_finding(
            "error", "no_password",
            "The account has no usable password set. Send a reset link or set a "
            "temporary password.",
        ))
    if user.must_change_password:
        findings.append(_finding(
            "info", "must_change_password",
            "They are on a temporary password and will be asked to choose a new one "
            "after signing in.",
        ))
    if not user.email:
        findings.append(_finding(
            "warn", "no_email",
            "No email on the account: they can only sign in by phone, and cannot use "
            "\"Forgot password\".",
        ))
    frozen = payout_freeze_until(user)
    if frozen:
        findings.append(_finding(
            "info", "payout_freeze",
            "Authenticator was reset recently; withdrawals are paused until "
            f"{timezone.localtime(frozen):%d %b %H:%M}. Sign-in is not affected.",
        ))
    if not findings:
        findings.append(_finding(
            "ok", "nothing_blocking",
            "Nothing on our side blocks this account. If they still can't sign in, it is "
            "the password: send a reset link.",
        ))

    attempts = LoginAttempt.objects.filter(user=user, at__gte=since).select_related("operator")
    return {
        "query": q,
        "identifier": identifier,
        "account": {
            "id": user.pk,
            "name": user.name,
            "phone": user.phone,
            "email": user.email,
            "role": user.role,
            "role_label": user.get_role_display(),
            "is_active": user.is_active,
            "is_platform_staff": user.is_platform_staff,
            "must_change_password": user.must_change_password,
            "mfa_enrolled": _mfa_enrolled(user),
            "last_login": user.last_login,
            "date_joined": user.date_joined,
            "operator": (
                {"id": op.pk, "name": op.name, "slug": op.slug, "status": op.status,
                 "is_active": op.is_active}
                if op else None
            ),
            "console_url": console_url(user),
            # Platform staff accounts are not managed from this panel: the actions
            # below refuse them, and the UI hides the buttons.
            "manageable": manageable(user),
        },
        "lockout": lock,
        "findings": findings,
        "attempts": [_attempt_row(a) for a in attempts[:50]],
    }


def _mfa_enrolled(user) -> bool:
    try:
        from . import mfa

        return bool(mfa.is_enrolled(user))
    except Exception:
        return False


def manageable(user) -> bool:
    """Support actions (unlock, temp password...) are for ISP accounts only. Platform staff
    and superusers are not reset from a web panel."""
    return not (user.is_superuser or user.is_platform_staff)


def _attempt_row(a: LoginAttempt) -> dict:
    return {
        "id": a.pk,
        "at": a.at,
        "identifier": a.identifier,
        "outcome": a.outcome,
        "outcome_label": a.get_outcome_display(),
        "failed": a.outcome in LoginAttempt.FAILURES,
        "channel": a.channel,
        "ip": a.ip,
        "user_agent": a.user_agent,
        "host": a.host,
        "user_id": a.user_id,
        "operator": a.operator.slug if a.operator_id and a.operator else None,
    }


def feed(*, hours: int = 24, outcome: str = "failed", operator: str = "") -> dict:
    """Recent attempts across every ISP, newest first, plus the identifiers and IPs failing
    most: the "is somebody spraying passwords at us" view."""
    from django.db.models import Count

    hours = max(1, min(hours, RETENTION_DAYS * 24))
    qs = LoginAttempt.objects.filter(at__gte=timezone.now() - timedelta(hours=hours))
    if operator:
        qs = qs.filter(operator__slug=operator) if not operator.isdigit() else qs.filter(
            operator_id=int(operator))
    failed = qs.filter(outcome__in=LoginAttempt.FAILURES)
    rows = failed if outcome == "failed" else (qs if outcome in ("", "all") else qs.filter(
        outcome=outcome))
    top_ids = (
        failed.values("identifier").annotate(n=Count("id")).order_by("-n")[:8]
    )
    top_ips = failed.exclude(ip=None).values("ip").annotate(
        n=Count("id"), accounts=Count("identifier", distinct=True)).order_by("-n")[:8]
    return {
        "hours": hours,
        "totals": {
            "attempts": qs.count(),
            "failed": failed.count(),
            "succeeded": qs.filter(outcome=LoginAttempt.Outcome.SUCCESS).count(),
        },
        "top_identifiers": list(top_ids),
        "top_ips": list(top_ips),
        "attempts": [_attempt_row(a) for a in rows.select_related("operator")[:100]],
    }


def prune(*, days: int = RETENTION_DAYS) -> int:
    deleted, _ = LoginAttempt.objects.filter(
        at__lt=timezone.now() - timedelta(days=days)
    ).delete()
    return deleted
