"""Getting back into an account: the self-service "forgot password" link, and the
platform-owner temporary password.

Before this, an ISP OWNER who forgot their password had no way back in at all: staff
resets are done by the owner, and nobody resets the owner. Email is the right factor
here: it is what we already use to prove an address (see mfa-and-email model), and a
password only opens the console. MONEY stays behind the authenticator (TOTP), so a
compromised inbox can sign in but cannot withdraw.

The link:
  - 30 minutes (PASSWORD_RESET_TIMEOUT), single use: the token hashes the password, the
    last login AND the session epoch, so using it, signing in, or "sign out everywhere"
    each kill every outstanding link.
  - goes to the account's OWN console address, never the host the request came from
    (a forged Host header can't point the link at an attacker's domain).
  - carries the token in the URL #fragment, which browsers never send to a server or
    leak in a Referer header.
  - is never sent to platform staff or superusers: their recovery is off-system.
"""

from __future__ import annotations

import logging
import secrets
import string

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.cache import cache
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .models import User

logger = logging.getLogger(__name__)

#: One email per account per window, whatever the request rate: an attacker who knows
#: someone's phone number must not be able to bury their inbox in reset mails.
REQUEST_COOLDOWN_SECONDS = 120


class ResetTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "wifios.accounts.password_reset"

    def _make_hash_value(self, user, timestamp):
        # Django's default already covers the password hash and last_login; adding the
        # session epoch makes "sign out everywhere" void outstanding links too.
        return f"{super()._make_hash_value(user, timestamp)}{user.session_version}"


tokens = ResetTokenGenerator()


def console_url(user) -> str:
    """Where this account signs in. PASSWORD_RESET_CONSOLE_URL overrides it for dev and
    staging, where <slug>.wifios.co.ke is not the console in front of you."""
    override = getattr(settings, "PASSWORD_RESET_CONSOLE_URL", "")
    if override:
        return override.rstrip("/")
    from apps.signup.services import console_url_for

    return console_url_for(user).rstrip("/")


def eligible(user: User | None) -> bool:
    from .login_audit import manageable

    return bool(
        user is not None
        and user.is_active
        and user.email
        and manageable(user)
        and not getattr(user.operator, "is_demo", False)
    )


def make_link(user: User) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    return f"{console_url(user)}/#reset={uid}.{tokens.make_token(user)}"


def request_reset(user: User | None) -> bool:
    """Queue a reset email if this account may have one. Returns whether one was queued.
    The caller answers the same way either way: no account enumeration."""
    if not eligible(user):
        return False
    key = f"pwreset-cooldown:{user.pk}"
    if not cache.add(key, 1, timeout=REQUEST_COOLDOWN_SECONDS):
        return False
    from django.db import transaction

    from .tasks import send_password_reset_email

    link = make_link(user)
    transaction.on_commit(lambda: send_password_reset_email.delay(user.pk, link))
    return True


def user_from_token(raw: str) -> User | None:
    """`<uidb64>.<token>` -> the account, if the token is still good. None otherwise."""
    uid_part, _, token = (raw or "").partition(".")
    if not uid_part or not token:
        return None
    try:
        pk = int(force_str(urlsafe_base64_decode(uid_part)))
    except (TypeError, ValueError, OverflowError):
        return None
    user = User.objects.select_related("operator").filter(pk=pk).first()
    if user is None or not eligible(user) or not tokens.check_token(user, token):
        return None
    return user


def temporary_password() -> str:
    """Readable over the phone: no 0/O or 1/l/I, grouped in fours."""
    alphabet = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    raw = "".join(secrets.choice(alphabet) for _ in range(12))
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


def send_mail_safely(subject: str, body: str, to: str) -> None:
    from django.core.mail import send_mail

    try:
        send_mail(subject, body, getattr(settings, "DEFAULT_FROM_EMAIL", None), [to],
                  fail_silently=False)
    except Exception:
        logger.exception("Account email failed (%s)", subject)
