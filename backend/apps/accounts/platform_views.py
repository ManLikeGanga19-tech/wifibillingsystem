"""Platform Control > System Health > Logins. "I can't log in", answered without the codebase.

Cross-tenant by design and platform-only. Reading (lookup, feed) is for platform staff;
every action changes someone's account, so it is OWNER-only, needs a reason, and is audited.
Actions never touch platform staff or superusers (login_audit.manageable).
"""

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsPlatformOwner, IsPlatformStaff
from apps.core.schema import OBJECT_RESPONSE
from apps.core.services import audit

from . import login_audit, password_reset
from .models import User


@extend_schema(responses=OBJECT_RESPONSE, summary="Why can't this person sign in?")
class PlatformLoginLookupView(APIView):
    permission_classes = [IsPlatformStaff]

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return Response({"detail": "Enter a phone number or email."}, status=400)
        return Response(login_audit.diagnose(q))


@extend_schema(responses=OBJECT_RESPONSE, summary="Recent sign-in attempts across every ISP")
class PlatformLoginFeedView(APIView):
    permission_classes = [IsPlatformStaff]

    def get(self, request):
        p = request.query_params
        try:
            hours = int(p.get("hours", 24))
        except ValueError:
            hours = 24
        return Response(login_audit.feed(
            hours=hours, outcome=p.get("outcome", "failed"), operator=p.get("operator", ""),
        ))


class LoginActionSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=5, max_length=500)


ACTIONS = ("clear-lockout", "revoke-sessions", "reactivate", "temp-password", "send-reset-link")


class PlatformLoginActionView(APIView):
    """POST /platform/logins/users/<id>/<action>/ {reason}."""

    permission_classes = [IsPlatformOwner]

    @extend_schema(request=LoginActionSerializer, responses=OBJECT_RESPONSE,
                   summary="Unlock, sign out, reactivate, reset or send a reset link")
    def post(self, request, pk: int, action: str):
        if action not in ACTIONS:
            return Response({"detail": "Unknown action."}, status=status.HTTP_404_NOT_FOUND)
        s = LoginActionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        reason = s.validated_data["reason"]

        with transaction.atomic():
            user = User.objects.select_for_update(of=("self",)).select_related("operator").filter(
                pk=pk).first()
            if user is None:
                return Response({"detail": "No such user."}, status=status.HTTP_404_NOT_FOUND)
            if not login_audit.manageable(user):
                return Response(
                    {"detail": "Platform staff accounts are not managed from this panel."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            result = getattr(self, "_" + action.replace("-", "_"))(user)
            if isinstance(result, Response):
                return result
            audit(f"login_support_{action.replace('-', '_')}", operator=user.operator,
                  actor=request.user, target=user, reason=reason,
                  ip=login_audit.client_ip(request))
        return Response(result)

    # Each returns the response body, or a Response to refuse.

    def _clear_lockout(self, user):
        login_audit.clear_lockout(user.phone)
        return {"detail": "Lockout cleared. They can try again now."}

    def _revoke_sessions(self, user):
        user.revoke_sessions()
        return {"detail": "Signed out on every device. Outstanding reset links are void too."}

    def _reactivate(self, user):
        if user.is_active:
            return Response({"detail": "The account is already active."}, status=400)
        user.is_active = True
        user.save(update_fields=["is_active"])
        return {"detail": "Account reactivated."}

    def _temp_password(self, user):
        temp = password_reset.temporary_password()
        user.set_password(temp)
        user.must_change_password = True
        user.save(update_fields=["password", "must_change_password"])
        user.revoke_sessions()
        login_audit.clear_lockout(user.phone)
        if user.email:
            password_reset.send_mail_safely(
                "Your WIFI.OS password was reset by support",
                f"Hi {user.name or 'there'},\n\nWIFI.OS support set a temporary password on "
                "your console account, at your request. We'll give it to you directly; it is "
                "not in this email. You'll choose your own as soon as you sign in.\n\n"
                "IF YOU DID NOT ASK FOR THIS, contact us immediately.\n\n— WIFI.OS",
                user.email,
            )
        return {
            "detail": "Temporary password set. Read it to them after checking who they are; "
                      "they must change it when they sign in. It is shown only once.",
            "temporary_password": temp,
        }

    def _send_reset_link(self, user):
        if not password_reset.eligible(user):
            return Response(
                {"detail": "Can't email a link: the account has no email or is deactivated."},
                status=400,
            )
        # Support-initiated, so skip the per-account cooldown that guards the public form.
        from django.core.cache import cache

        cache.delete(f"pwreset-cooldown:{user.pk}")
        password_reset.request_reset(user)
        return {"detail": f"Reset link emailed to {user.email}."}
