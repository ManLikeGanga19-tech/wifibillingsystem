from decimal import Decimal, InvalidOperation

from django.db.models import Sum
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts import mfa
from apps.accounts.mfa import MfaError, MfaRequired
from apps.accounts.rbac import FINANCE_VIEW
from apps.core.permissions import (
    CanManageMoney,
    IsPlatformOwner,
    IsPlatformStaff,
    RequireCapability,
    RequireTenant,
    TenantCanTransact,
    TenantIsOperational,
)
from apps.core.schema import OBJECT_RESPONSE
from apps.core.tenancy import acting_tenant
from apps.core.viewsets import TenantReadOnlyViewSet

from .models import LedgerEntry, Payout
from .serializers import LedgerEntrySerializer, PayoutSerializer, WithdrawSerializer
from .services import (
    MINIMUM_PAYOUT,
    PayoutReferenceError,
    WalletError,
    mark_payout_paid,
    pending_verification,
    reject_payout,
    request_payout,
    wallet_balance,
)


@extend_schema(responses=OBJECT_RESPONSE, summary="This ISP wallet balance")
class WalletSummaryView(APIView):
    """ISP wallet: balance + this month's earnings picture. Tenant-only."""

    # The wallet balance is financial data — Owner/Admin. Withdrawing from it is a separate,
    # owner-only (CanManageMoney) action elsewhere.
    permission_classes = [IsAdminUser, RequireTenant, TenantIsOperational,
                          RequireCapability(FINANCE_VIEW)]

    def get(self, request):
        operator = acting_tenant(request)
        month_start = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month = LedgerEntry.objects.filter(operator=operator, created_at__gte=month_start)

        def total(entry_type):
            return month.filter(entry_type=entry_type).aggregate(v=Sum("amount"))["v"] or 0

        return Response(
            {
                "balance": wallet_balance(operator),
                # Credited but held until the provider confirms it (payments.verification).
                "pending_verification": pending_verification(operator),
                "minimum_payout": MINIMUM_PAYOUT,
                "month_gross": total(LedgerEntry.Type.SALE),
                "month_commission": total(LedgerEntry.Type.COMMISSION),
                "month_fees": total(LedgerEntry.Type.BASE_FEE) + total(LedgerEntry.Type.PPPOE_FEE),
                "month_withdrawn": total(LedgerEntry.Type.PAYOUT),
                "pending_payouts": Payout.objects.filter(
                    operator=operator, status=Payout.Status.REQUESTED
                ).aggregate(v=Sum("amount"))["v"]
                or 0,
                "commission_rate": operator.hotspot_commission_pct,
            }
        )


class LedgerViewSet(TenantReadOnlyViewSet):
    read_capability = FINANCE_VIEW       # the books — Owner/Admin
    serializer_class = LedgerEntrySerializer
    queryset = LedgerEntry.objects.order_by("-created_at")
    search_fields = ["memo"]
    ordering_fields = ["created_at", "amount"]
    filterset_fields = ["entry_type"]


class MyPayoutsViewSet(TenantReadOnlyViewSet):
    """Withdrawals are money movement: ISP OWNER only (a manager runs ops but
    cannot move cash out; support is read-only). Reading the payout HISTORY is finance.view
    (Owner/Admin); actually withdrawing is CanManageMoney (owner + TOTP) on a separate view."""

    read_capability = FINANCE_VIEW
    serializer_class = PayoutSerializer
    queryset = Payout.objects.order_by("-created_at")
    search_fields = ["mpesa_reference", "phone", "note"]
    ordering_fields = ["created_at", "amount", "status"]
    filterset_fields = ["status", "method"]
    permission_classes = [
        *TenantReadOnlyViewSet.permission_classes,
        CanManageMoney,
    ]

    def get_permissions(self):
        perms = super().get_permissions()
        if self.action == "withdraw":
            # Money leaving our custody. An unverified ISP cannot pull funds out —
            # they may not even be who they say they are.
            perms = [*perms, TenantCanTransact()]
        return perms

    def handle_exception(self, exc):
        if isinstance(exc, MfaRequired):
            # A DEMAND, not a failure. `mfa_required` tells the console to show the
            # code box (or the enrol-your-authenticator screen, if `enrolled` is false)
            # instead of rendering this as a red error and stranding them.
            return Response(
                {
                    "detail": str(exc),
                    "mfa_required": True,
                    "enrolled": mfa.is_enrolled(self.request.user),
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        if isinstance(exc, MfaError):
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return super().handle_exception(exc)

    @action(detail=False, methods=["get"])
    def quote(self, request):
        """Preview a withdrawal's transfer cost before committing — no money moves, no code.
        The destination (and so the rail) is always the verified settlement account."""
        from .services import payout_quote

        try:
            amount = Decimal(request.query_params.get("amount") or "0")
        except (InvalidOperation, TypeError):
            amount = Decimal("0")
        return Response(payout_quote(self.get_operator(), amount))

    @action(detail=False, methods=["post"])
    def withdraw(self, request):
        """Withdraw an AMOUNT to the verified settlement account. The destination is not
        accepted here — it's set once in Settings and changing it needs an emailed code,
        so a withdrawal can never redirect money to an account typed into this box."""
        operator = self.get_operator()
        serializer = WithdrawSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # THE SECOND FACTOR, enforced here rather than inside request_payout: the
        # service is also driven by platform tooling and tests, where a six-digit code
        # from someone's phone has no meaning. This is the only door an ISP can push
        # money through, so this is where the lock belongs.
        mfa.require(request.user, data.get("mfa_code", ""))

        # And the cooling-off after support cleared a lost authenticator. A reset is
        # the one moment the second factor is down — precisely when a fraudulent reset
        # would be cashed in — so the money waits while the real owner reads the email.
        frozen_until = mfa.payout_freeze_until(request.user)
        if frozen_until:
            return Response(
                {
                    "detail": (
                        "Your authenticator was recently reset, so withdrawals are "
                        "paused until "
                        f"{timezone.localtime(frozen_until).strftime('%d %b, %H:%M')}. "
                        "If you did not ask for that reset, contact us now."
                    ),
                    "frozen_until": frozen_until,
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            payout = request_payout(
                operator=operator, amount=data["amount"], user=request.user
            )
        except WalletError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PayoutSerializer(payout).data, status=status.HTTP_201_CREATED)


class PlatformPayoutViewSet(viewsets.ReadOnlyModelViewSet):
    """The platform payout queue: pay via M-Pesa manually, then record it here.
    Platform staff may view; only the platform owner may pay or reject."""

    serializer_class = PayoutSerializer
    search_fields = ["mpesa_reference", "phone", "operator__slug", "operator__name"]
    ordering_fields = ["created_at", "amount", "status"]
    filterset_fields = ["status", "method", "operator"]

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [IsPlatformStaff()]
        return [IsPlatformOwner()]

    def get_queryset(self):
        qs = Payout.objects.select_related("operator").order_by("-created_at")
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        return qs

    @action(detail=True, methods=["post"])
    def mark_paid(self, request, pk=None):
        ref = str(request.data.get("mpesa_reference", "")).strip()
        if not ref:
            return Response(
                {"mpesa_reference": "The M-Pesa transaction code is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            payout = mark_payout_paid(self.get_object(), by=request.user, mpesa_reference=ref)
        except PayoutReferenceError as exc:
            return Response({"mpesa_reference": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except WalletError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(PayoutSerializer(payout).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        note = str(request.data.get("note", "")).strip() or "Rejected by platform"
        try:
            payout = reject_payout(self.get_object(), by=request.user, note=note)
        except WalletError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(PayoutSerializer(payout).data)
