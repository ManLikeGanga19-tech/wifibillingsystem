"""Auth endpoints that keep the session on the SERVER, not in the browser.

The frontends never see or store a token: they POST credentials, the server sets
httpOnly cookies, and every later request is authenticated by the browser
automatically. Logging out clears the cookies. There is nothing in localStorage
to go stale, and nothing for a user to "clear their cache" to fix.
"""

import logging

from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.middleware.csrf import get_token
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView

from apps.core.phone import InvalidPhoneError, normalize_msisdn
from apps.core.schema import (
    OBJECT_RESPONSE,
    DetailSerializer,
    LoginRequestSerializer,
    LoginResponseSerializer,
)
from apps.core.services import audit

from . import login_audit
from .cookie_auth import (
    REFRESH_COOKIE,
    SESSION_CLAIM,
    TENANT_REFRESH_COOKIE,
    clear_platform_cookies,
    clear_session_cookies,
    clear_tenant_cookies,
    has_tenant_session,
    make_refresh,
    set_auth_cookies,
)

from .models import LoginAttempt

logger = logging.getLogger(__name__)


class SessionTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Login's token pair, carrying the session epoch so it can be revoked (see cookie_auth)."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token[SESSION_CLAIM] = user.session_version
        return token


def resolve_identifier(raw: str) -> str:
    """Phone OR email in, the login username (phone) out.

    Two identifiers, one account. An ISP signs up with an email and never types a
    phone number again, so making them remember which one we wanted at the login box
    is a self-inflicted support ticket.

    It is NOT an enumeration oracle: an unknown email resolves to the raw string,
    which then fails authentication exactly like a wrong password — same response,
    same timing shape. We never say "no such account".
    """
    from .models import User

    ident = (raw or "").strip()
    if "@" in ident:
        match = User.objects.filter(email__iexact=ident).values_list("phone", flat=True).first()
        return match or ident
    try:
        # 0712…, +254712…, 712… — all the same account. A number they cannot dial
        # wrong is a number they cannot fail to log in with.
        return normalize_msisdn(ident)
    except InvalidPhoneError:
        # Garbage is not a 500 — it is a failed login, handled like any other.
        return ident


# ---- brute force ---------------------------------------------------------------
#
# TWO limits, because each one alone is trivially bypassed:
#
#   PER IP (the `login` DRF throttle, 10/min) stops one machine grinding through a
#   dictionary. An attacker with a botnet — or a single ISP behind CGNAT — walks past it.
#
#   PER ACCOUNT (below) stops the botnet. It also means an attacker spraying ONE common
#   password across every account we have gets one attempt per account per window,
#   which is the attack that actually works against real user passwords.
#
# The lockout is on the ACCOUNT IDENTIFIER, not the session, and lives in Redis so it
# survives a deploy and is shared across every worker.
LOCKOUT_THRESHOLD = 10
LOCKOUT_MINUTES = 15


def _lock_key(identifier: str) -> str:
    return f"login-fail:{identifier.lower()}"


def _is_locked(identifier: str) -> bool:
    return cache.get(_lock_key(identifier), 0) >= LOCKOUT_THRESHOLD


def _record_failure(identifier: str) -> None:
    key = _lock_key(identifier)
    try:
        count = cache.incr(key)
    except ValueError:  # first failure — incr on a missing key raises
        cache.set(key, 1, timeout=LOCKOUT_MINUTES * 60)
        count = 1
    if count >= LOCKOUT_THRESHOLD:
        logger.warning("Login locked out for %s after %s failures", identifier, count)


def _clear_failures(identifier: str) -> None:
    cache.delete(_lock_key(identifier))


@extend_schema(
    request=LoginRequestSerializer,
    responses={200: LoginResponseSerializer, 401: DetailSerializer},
    summary="Sign in with phone or email (sets httpOnly cookies; no token in the body)",
)
class CookieLoginView(APIView):
    """POST {phone, password} -> httpOnly cookies. `phone` accepts an email address
    too. Returns no token in the body: if JavaScript can't read it, XSS can't steal
    it."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request):
        identifier = resolve_identifier(
            str(request.data.get("phone") or request.data.get("email") or "")
        )

        if _is_locked(identifier):
            login_audit.record_attempt(
                request, identifier=identifier, outcome=LoginAttempt.Outcome.LOCKED_OUT,
                user=login_audit.account_for(identifier),
            )
            # Deliberately says "too many attempts" rather than "wrong password": at
            # this point we are talking to an attacker, and there is nothing left to
            # protect by pretending otherwise. The real owner is told what to do.
            return Response(
                {
                    "detail": (
                        f"Too many failed attempts. Try again in {LOCKOUT_MINUTES} "
                        "minutes, or reset your password."
                    )
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        credentials = {
            "phone": identifier,
            "password": request.data.get("password") or "",
        }
        serializer = SessionTokenObtainPairSerializer(data=credentials)
        try:
            serializer.is_valid(raise_exception=True)
        except Exception:
            _record_failure(identifier)
            # The person sees one vague message; the log keeps the real reason, for
            # platform support only (Platform Control > System Health > Logins).
            account = login_audit.account_for(identifier)
            login_audit.record_attempt(
                request, identifier=identifier, user=account,
                outcome=login_audit.failure_outcome(account),
            )
            return Response(
                # Deliberately one message for both fields and both identifiers —
                # naming which half was wrong tells an attacker which half was right.
                {"detail": "Wrong phone/email or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        _clear_failures(identifier)
        login_audit.record_attempt(
            request, identifier=identifier, outcome=LoginAttempt.Outcome.SUCCESS,
            user=serializer.user,
        )
        tokens = serializer.validated_data
        # Hand the client a CSRF token to echo back on future writes. It is a
        # readable cookie ON PURPOSE (double-submit): an attacker's site cannot read
        # it cross-origin, so they cannot forge the X-CSRFToken header.
        csrf_token = get_token(request)
        resp = Response({"detail": "Signed in.", "csrf_token": csrf_token})
        return set_auth_cookies(
            resp, access=str(tokens["access"]), refresh=str(tokens["refresh"]),
            user=serializer.user,
        )


@extend_schema(request=None, responses={200: DetailSerializer, 404: DetailSerializer},
               summary="One-click entry to the read-only demo tenant")
class DemoLoginView(APIView):
    """Public front door to the DEMO tenant.

    Only works on a demo host (request.tenant.is_demo) — the console calls it when a visitor
    arrives with no session, so a first-timer lands straight in the demo with nothing to
    type. Everything the session can do is read-only, so it's safe to hand out freely. On
    any non-demo host it 404s, and the normal login screen is shown instead."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        from .models import User

        tenant = getattr(request, "tenant", None)
        if tenant is None or not tenant.is_demo:
            return Response({"detail": "No demo here."}, status=status.HTTP_404_NOT_FOUND)
        user = (
            User.objects.filter(operator=tenant, is_staff=True, is_active=True)
            .order_by("id")
            .first()
        )
        if user is None:
            return Response(
                {"detail": "Demo is not seeded yet."}, status=status.HTTP_404_NOT_FOUND
            )
        refresh = make_refresh(user)
        csrf_token = get_token(request)
        resp = Response({"detail": "Welcome to the demo.", "csrf_token": csrf_token})
        return set_auth_cookies(
            resp, access=str(refresh.access_token), refresh=str(refresh), user=user
        )


@extend_schema(request=None, responses={200: DetailSerializer, 401: DetailSerializer},
               summary="Silently renew the access cookie")
class CookieRefreshView(APIView):
    """Silently renew the access cookie from the refresh cookie."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        # Renew the session THIS host is using: its own ISP session if it has one, else
        # the platform session. Never mint one scope's tokens from the other's cookie.
        tenant = has_tenant_session(request)
        raw = request.COOKIES.get(TENANT_REFRESH_COOKIE if tenant else REFRESH_COOKIE)
        clear = clear_tenant_cookies if tenant else clear_platform_cookies
        if not raw:
            return Response(
                {"detail": "Not signed in."}, status=status.HTTP_401_UNAUTHORIZED
            )
        try:
            refresh = RefreshToken(raw)
        except TokenError:
            # Expired/garbage refresh: clear the cookies so the browser stops
            # replaying a dead session forever.
            resp = Response(
                {"detail": "Session expired."}, status=status.HTTP_401_UNAUTHORIZED
            )
            return clear(resp)

        # SLIDING SESSION: mint a fresh refresh token too, so the 7-day window moves
        # forward from LAST ACTIVITY, not from login. Someone who uses the console at
        # least once a week is never logged out mid-work; someone who walks away for a
        # week still expires. We don't blacklist the old token (stateless, and the
        # client refreshes single-flight), so this is a clean re-issue, not rotation
        # bookkeeping.
        from .models import User

        user = User.objects.filter(pk=refresh.payload.get("user_id")).first()
        if user is None or not user.is_active:
            return clear(
                Response({"detail": "Session expired."}, status=status.HTTP_401_UNAUTHORIZED)
            )
        fresh = make_refresh(user)
        resp = Response({"detail": "Refreshed."})
        if tenant and user.is_platform_staff:
            # A tenant-scope cookie must never be upgraded into a platform one (or written
            # into the platform jar) by a refresh. Platform staff sign in for that.
            return clear(
                Response({"detail": "Session expired."}, status=status.HTTP_401_UNAUTHORIZED)
            )
        return set_auth_cookies(
            resp, access=str(fresh.access_token), refresh=str(fresh), user=user
        )


@extend_schema(request=None, responses={200: DetailSerializer},
               summary="Sign out (clears every cookie we set)")
class LogoutView(APIView):
    """Sign out of the session this host is using — the ISP session if there is one here,
    otherwise the platform session (and its acting-tenant). The other scope is untouched, so
    signing out of an ISP console doesn't sign the platform owner out in the next tab."""

    permission_classes = [AllowAny]

    def post(self, request):
        return clear_session_cookies(request, Response({"detail": "Signed out."}))


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField()
    new_password = serializers.CharField()


@extend_schema(request=ChangePasswordSerializer, responses=OBJECT_RESPONSE,
               summary="Change your password (needs the current one)")
class ChangePasswordView(APIView):
    """Change the signed-in user's password. Requires the current password (so a walk-up on an
    unlocked console can't lock the owner out), and runs Django's password validators plus a hard
    minimum on the new one. Not 2FA-gated — that's for MONEY, not account maintenance.

    On success we re-issue fresh cookies: the old JWTs stay valid until they expire (they're
    stateless), so rotating them is the clean way to make "changed my password" mean something.
    """

    permission_classes = [IsAuthenticated]
    MIN_LENGTH = 8

    def post(self, request):
        s = ChangePasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = request.user

        if not user.check_password(s.validated_data["current_password"]):
            return Response(
                {"detail": "That is not your current password."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        new_password = s.validated_data["new_password"]
        # A floor that holds even if no AUTH_PASSWORD_VALIDATORS are configured.
        if len(new_password) < self.MIN_LENGTH:
            return Response(
                {"detail": f"Use at least {self.MIN_LENGTH} characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            validate_password(new_password, user=user)
        except DjangoValidationError as exc:
            return Response({"detail": " ".join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        # Clear the forced first-login change — the employee has set their own password now.
        user.must_change_password = False
        user.save(update_fields=["password", "must_change_password"])
        # Void every OTHER session this account has (a changed password should log out the phone
        # that was left logged in). THIS session survives — the fresh tokens below carry the new
        # epoch. Bump before minting so make_refresh reads the incremented version.
        user.revoke_sessions()
        audit("password_changed", operator=getattr(user, "operator", None), actor=user, target=user)

        # Keep them signed in on THIS session, on freshly-minted tokens.
        refresh = make_refresh(user)
        resp = Response({"detail": "Your password was changed."})
        return set_auth_cookies(
            resp, access=str(refresh.access_token), refresh=str(refresh), user=user
        )


# ---- the bearer-token door ---------------------------------------------------------------


class GuardedTokenObtainPairView(TokenObtainPairView):
    """`auth/token/` for scripts and the CLI. It is a second password door, so it gets the
    SAME per-IP throttle, per-account lockout and attempt log as the console login.
    Unguarded, it let anyone grind passwords at the 60/min anonymous rate while the
    10-strike lockout on the console never tripped."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        identifier = resolve_identifier(str(request.data.get("phone") or ""))
        if _is_locked(identifier):
            login_audit.record_attempt(
                request, identifier=identifier, outcome=LoginAttempt.Outcome.LOCKED_OUT,
                user=login_audit.account_for(identifier), channel="token",
            )
            return Response(
                {"detail": f"Too many failed attempts. Try again in {LOCKOUT_MINUTES} minutes."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        data["phone"] = identifier
        serializer = self.get_serializer(data=data)
        account = login_audit.account_for(identifier)
        try:
            serializer.is_valid(raise_exception=True)
        except Exception:
            _record_failure(identifier)
            login_audit.record_attempt(
                request, identifier=identifier, user=account, channel="token",
                outcome=login_audit.failure_outcome(account),
            )
            return Response(
                {"detail": "Wrong phone/email or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        _clear_failures(identifier)
        login_audit.record_attempt(
            request, identifier=identifier, outcome=LoginAttempt.Outcome.SUCCESS,
            user=serializer.user, channel="token",
        )
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


# ---- forgot password ---------------------------------------------------------------------

RESET_SENT = (
    "If that phone or email belongs to an account with an email address, we've sent it a "
    "reset link. It works for 30 minutes."
)


class PasswordResetRequestSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254)


class PasswordResetConfirmSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=512)
    new_password = serializers.CharField(max_length=128)


@extend_schema(request=PasswordResetRequestSerializer, responses={200: DetailSerializer},
               summary="Email a password-reset link (same answer whether or not the account exists)")
class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password-reset"

    def post(self, request):
        from . import password_reset

        s = PasswordResetRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        identifier = resolve_identifier(s.validated_data["identifier"])
        user = login_audit.account_for(identifier)
        sent = password_reset.request_reset(user)
        login_audit.record_attempt(
            request, identifier=identifier, user=user,
            outcome=LoginAttempt.Outcome.RESET_REQUESTED,
        )
        if sent:
            audit("password_reset_requested", operator=user.operator, actor=None, target=user,
                  ip=login_audit.client_ip(request))
        return Response({"detail": RESET_SENT})


@extend_schema(request=PasswordResetConfirmSerializer,
               responses={200: DetailSerializer, 400: DetailSerializer},
               summary="Choose a new password with a reset link's token")
class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password-reset"

    def post(self, request):
        from . import password_reset

        s = PasswordResetConfirmSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = password_reset.user_from_token(s.validated_data["token"])
        if user is None:
            return Response(
                {"detail": "This reset link has expired or was already used. Ask for a new one."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        new_password = s.validated_data["new_password"]
        if len(new_password) < ChangePasswordView.MIN_LENGTH:
            return Response(
                {"detail": f"Use at least {ChangePasswordView.MIN_LENGTH} characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            validate_password(new_password, user=user)
        except DjangoValidationError as exc:
            return Response({"detail": " ".join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.must_change_password = False
        user.save(update_fields=["password", "must_change_password"])
        # Every session on the old password ends now, and the lockout they probably hit on
        # the way here is lifted: they have just proved they own the inbox.
        user.revoke_sessions()
        _clear_failures(user.phone)
        login_audit.record_attempt(
            request, identifier=user.phone, user=user,
            outcome=LoginAttempt.Outcome.RESET_COMPLETED,
        )
        audit("password_reset_completed", operator=user.operator, actor=user, target=user,
              ip=login_audit.client_ip(request))
        password_reset.send_mail_safely(
            "Your WIFI.OS password was changed",
            f"Hi {user.name or 'there'},\n\nThe password for your WIFI.OS console was just "
            "changed using a reset link, and every signed-in device was signed out.\n\n"
            "IF THIS WASN'T YOU, contact us immediately.\n\n— WIFI.OS",
            user.email,
        )
        return Response({"detail": "Password changed. Sign in with your new password."})
