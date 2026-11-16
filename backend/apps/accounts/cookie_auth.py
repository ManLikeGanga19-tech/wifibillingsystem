"""Cookie-based JWT auth. NO BROWSER STORAGE ANYWHERE.

Why this exists (a hard rule for this system):

The frontends must never persist auth or app state in localStorage. Anything the
browser holds on to across deploys eventually goes stale, and then a customer has
to "clear their cache" to use the product — which is not an acceptable thing to
ask an ISP, let alone their subscribers. It also bit us directly: a stale
`act_as` slug left in localStorage wedged the whole ISP console with 403s.

So: the server owns the session.
  - Tokens live in **httpOnly** cookies. JavaScript cannot read them (so XSS
    cannot steal them), the browser attaches them automatically, and there is
    nothing for a user to clear.
  - The acting tenant ("view as") is a server-set cookie tied to a live
    ImpersonationGrant — not client state that can drift out of sync.
  - Cookies expire on their own. Stale state cannot survive a deploy.

Bearer tokens still work (`Authorization: Bearer …`) so scripts, tests and the
CLI keep functioning; the cookie is simply checked first for browsers.
"""

from django.conf import settings
from django.middleware.csrf import CsrfViewMiddleware as CSRFCheck
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.tokens import RefreshToken

# TWO session scopes, so one browser can hold a platform login AND an ISP login at once.
#
#   PLATFORM  (wifios_access / wifios_refresh)  — Domain=.wifios.co.ke. Platform staff need
#             one login across admin.* and every ISP subdomain: "Enter console" opens
#             <slug>.wifios.co.ke in a new tab and relies on this cookie (+ act_as) being sent.
#   TENANT    (wifios_t_access / wifios_t_refresh) — HOST-ONLY (no Domain attribute), so an
#             ISP login lives on that ISP's subdomain and nowhere else.
#
# With one shared jar, signing in as an ISP owner on homelink.wifios.co.ke OVERWROTE the
# platform owner's cookie, and admin.wifios.co.ke then sent the ISP's token to platform
# endpoints — "Could not load dashboard data" until you signed out and back in (which just
# broke the other tab). It also meant an ISP's token was sent to every OTHER ISP's host.
ACCESS_COOKIE = "wifios_access"
REFRESH_COOKIE = "wifios_refresh"
TENANT_ACCESS_COOKIE = "wifios_t_access"
TENANT_REFRESH_COOKIE = "wifios_t_refresh"
ACT_AS_COOKIE = "wifios_act_as"

#: The session-epoch claim stamped into every token and re-checked on every request. See
#: User.session_version / User.revoke_sessions — bumping the user's version voids old tokens.
SESSION_CLAIM = "sver"


def make_refresh(user):
    """Mint a refresh token (and thus its access token) carrying the user's current session
    epoch. Use this EVERYWHERE we issue tokens, so every token can be revoked by a version bump."""
    token = RefreshToken.for_user(user)
    token[SESSION_CLAIM] = user.session_version
    return token


def _cookie_kwargs(max_age: int, *, host_only: bool = False) -> dict:
    """Same-site by default: in dev the Vite proxy makes the API same-origin, and
    in production the apps and API share the wifios.co.ke parent domain."""
    kwargs = {
        "max_age": max_age,
        "httponly": True,
        "secure": not settings.DEBUG,  # HTTPS-only off localhost
        "samesite": "Lax",
        "path": "/",
    }
    if settings.SESSION_COOKIE_DOMAIN and not host_only:
        kwargs["domain"] = settings.SESSION_COOKIE_DOMAIN
    return kwargs


def _is_platform(user) -> bool:
    return bool(getattr(user, "is_platform_staff", False))


def has_tenant_session(request) -> bool:
    """Is there an ISP (host-only) session on THIS host? The refresh cookie is the marker:
    it outlives the access cookie, so 'access expired' is not mistaken for 'no ISP session'."""
    return bool(
        request.COOKIES.get(TENANT_REFRESH_COOKIE) or request.COOKIES.get(TENANT_ACCESS_COOKIE)
    )


def set_auth_cookies(response, access: str, refresh: str | None = None, *, user=None):
    """Write the session into the scope that matches WHO it is for — platform staff get the
    parent-domain cookies, everyone else gets host-only ones. Never touches the other scope."""
    platform = user is None or _is_platform(user)
    if platform:
        access_name, refresh_name = ACCESS_COOKIE, REFRESH_COOKIE
    else:
        access_name, refresh_name = TENANT_ACCESS_COOKIE, TENANT_REFRESH_COOKIE
    host_only = not platform
    access_age = int(settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds())
    response.set_cookie(access_name, access, **_cookie_kwargs(access_age, host_only=host_only))
    if refresh:
        refresh_age = int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds())
        response.set_cookie(
            refresh_name, refresh, **_cookie_kwargs(refresh_age, host_only=host_only)
        )
    return response


def clear_tenant_cookies(response):
    for name in (TENANT_ACCESS_COOKIE, TENANT_REFRESH_COOKIE):
        response.delete_cookie(name, path="/")
    return response


def clear_platform_cookies(response):
    for name in (ACCESS_COOKIE, REFRESH_COOKIE, ACT_AS_COOKIE):
        response.delete_cookie(
            name, path="/", domain=settings.SESSION_COOKIE_DOMAIN or None
        )
    return response


def clear_auth_cookies(response):
    """Both scopes. Use clear_session_cookies(request, ...) to sign out of just one."""
    return clear_platform_cookies(clear_tenant_cookies(response))


def clear_session_cookies(request, response):
    """Sign out of the session THIS host is actually using: the ISP session if there is one
    here, otherwise the platform session. Signing out of homelink must not sign the platform
    owner out of admin.wifios.co.ke in the next tab."""
    if has_tenant_session(request):
        return clear_tenant_cookies(response)
    return clear_platform_cookies(response)


def set_act_as_cookie(response, slug: str):
    """Which ISP a platform user is currently acting for. Readable by JS is fine
    (it is not a credential) — but it is SERVER-SET, so it can never disagree
    with the grant that authorises it."""
    kwargs = _cookie_kwargs(int(settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds()))
    kwargs["httponly"] = False  # the UI shows "you are inside X" from this
    response.set_cookie(ACT_AS_COOKIE, slug, **kwargs)
    return response


def clear_act_as_cookie(response):
    response.delete_cookie(
        ACT_AS_COOKIE, path="/", domain=settings.SESSION_COOKIE_DOMAIN or None
    )
    return response


class _CSRFCheckWithReason(CSRFCheck):
    """Return the reason *string* from _reject instead of the HttpResponseForbidden.

    Django's CsrfViewMiddleware.process_view returns a response object on failure.
    Stringifying that gives a useless repr like ``<HttpResponseForbidden …>``.  By
    capturing the raw reason we get the real message — "CSRF cookie not set",
    "Origin checking failed", etc. — which makes the 403 actually debuggable."""

    def _reject(self, request, reason):
        return reason


class CookieJWTAuthentication(JWTAuthentication):
    """Read the JWT from the httpOnly cookie, falling back to the Authorization
    header so non-browser clients (tests, scripts, the CLI) are unaffected.

    CSRF: moving the token from a header into a cookie REINTRODUCES CSRF. A Bearer
    token is immune by construction (an attacker's site cannot set our header), but
    a cookie is attached by the browser automatically — so a malicious page could
    fire a state-changing request as the logged-in user.

    Defence in depth:
      1. `SameSite=Lax` on the cookie (set above) — the browser will not send it on
         a cross-site POST at all. This alone stops classic CSRF.
      2. This double-submit check — an unsafe request authenticated BY COOKIE must
         also echo the CSRF token in `X-CSRFToken`. An attacker cannot read our
         cookie (same-origin policy), so they cannot forge the header.

    Bearer-authenticated requests skip check 2: they were never vulnerable, and
    scripts/tests must keep working.
    """

    def authenticate(self, request):
        header = self.get_header(request)
        if header is not None:
            return super().authenticate(request)  # Bearer: CSRF-immune by design

        # An ISP session on this host WINS, and is never silently swapped for the platform
        # one: if its access cookie has lapsed we return None (401 -> the client refreshes
        # the ISP session) rather than falling through and acting as someone else.
        if has_tenant_session(request):
            raw = request.COOKIES.get(TENANT_ACCESS_COOKIE)
        else:
            raw = request.COOKIES.get(ACCESS_COOKIE)
        if not raw:
            return None
        validated = self.get_validated_token(raw)
        user = self.get_user(validated)
        self.enforce_csrf(request)  # cookie-authenticated => must prove same-origin
        return user, validated

    def get_user(self, validated_token):
        """Reject a token whose session epoch is behind the user's current one — this is what
        makes a role downgrade or an offboarding take effect immediately, on BOTH the cookie and
        Bearer paths (both resolve the user through here). A token minted before session_version
        existed carries no claim → treated as 0 → still valid for an untouched user (default 0)."""
        user = super().get_user(validated_token)
        token_sver = validated_token.get(SESSION_CLAIM, 0) or 0
        if token_sver != user.session_version:
            raise InvalidToken("Your session ended — please sign in again.")
        return user

    def enforce_csrf(self, request):
        """Django's own CSRF machinery, run by hand — DRF views are csrf_exempt at
        the middleware level, so nothing else would check this."""
        if request.method in SAFE_METHODS:
            return

        check = _CSRFCheckWithReason(lambda req: None)
        check.process_request(request)
        reason = check.process_view(request, None, (), {})
        if reason:
            raise PermissionDenied(f"CSRF Failed: {reason}")
