"""Platform Control > System Health > Messages. Cross-tenant by design: platform staff only."""

from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsPlatformOwner, IsPlatformStaff
from apps.core.schema import OBJECT_REQUEST, OBJECT_RESPONSE

from . import delivery
from .models import Message


@extend_schema(responses=OBJECT_RESPONSE, summary="SMS / email delivery failures across all ISPs")
class PlatformMessagesView(APIView):
    """Failed and stuck messages, why they failed, and whose fault it is."""

    permission_classes = [IsPlatformStaff]

    def get(self, request):
        p = request.query_params
        try:
            hours = int(p.get("hours", 24))
        except ValueError:
            hours = 24
        return Response(
            delivery.report(
                hours=hours,
                status=p.get("status", "failed"),
                channel=p.get("channel", ""),
                operator=p.get("operator", ""),
                category=p.get("category", ""),
                cause=p.get("cause", ""),
                q=p.get("q", ""),
            )
        )


class PlatformResendMessageView(APIView):
    """Re-queue ONE failed message. Owner only, audited: it texts a real customer."""

    permission_classes = [IsPlatformOwner]

    @extend_schema(request=OBJECT_REQUEST, responses=OBJECT_RESPONSE,
                   summary="Resend one failed message")
    def post(self, request, pk: int):
        from apps.core.services import audit

        if not Message.objects.filter(pk=pk).exists():
            return Response({"detail": "No such message."}, status=404)
        try:
            m = delivery.resend(pk)
        except delivery.ResendError as exc:
            return Response({"detail": str(exc)}, status=400)
        audit("platform_message_resend", operator=m.operator, actor=request.user, target=m,
              channel=m.channel, category=m.category)
        return Response({"id": m.id, "status": m.status})
