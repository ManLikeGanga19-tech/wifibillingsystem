from rest_framework import viewsets
from rest_framework.permissions import SAFE_METHODS, AllowAny, IsAdminUser

from apps.core.permissions import (
    NotBillingLocked,
    ReadOnlyForSupport,
    RequireTenant,
    TenantIsOperational,
)
from apps.core.tenancy import acting_tenant

from .models import Plan
from .serializers import PlanSerializer


class PlanViewSet(viewsets.ModelViewSet):
    """Public list/retrieve for the captive portal (tenant from the subdomain or
    ?router=); staff manage their own tenant's plans."""

    serializer_class = PlanSerializer
    search_fields = ["name", "mikrotik_profile"]
    ordering_fields = ["name", "price", "sort_order"]
    filterset_fields = ["is_active", "plan_type"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [AllowAny()]
        # NotBillingLocked: a past-due ISP cannot add new plans (that is "load"), but can
        # still read them. This viewset is a plain ModelViewSet (dual public/staff), so it
        # does not inherit the mixin's lock — it is added here explicitly.
        return [
            IsAdminUser(), RequireTenant(), TenantIsOperational(),
            ReadOnlyForSupport(), NotBillingLocked(),
        ]

    def _portal_operator(self):
        """Unauthenticated portal traffic: tenant from subdomain, else ?router=.

        Returns None for an ISP that cannot transact — a hotspot whose owner is not
        verified is NOT LIVE, so it must not offer anything for sale. Showing plans
        we would then refuse to charge for is worse than showing none.
        """
        from apps.core.public import resolve_portal_operator

        # allow_default: on a bare portal host (staging/single-tenant) fall back to the
        # configured ISP, so the portal shows real plans instead of none. Unset in production.
        tenant = resolve_portal_operator(self.request, allow_default=True)
        if tenant is None or not tenant.can_transact:
            return None
        return tenant

    def get_queryset(self):
        # PORTAL TRAFFIC WINS. `?router=` means a WiFi customer is standing in front
        # of that router — the plans they may buy are that ROUTER'S owner's plans,
        # full stop. Never acting_tenant().
        #
        # This ordering is load-bearing. Cookies ignore the port, so a staff member
        # logged into the console had their cookie sent to the portal too; the old
        # `if is_staff:` branch then resolved the tenant from THEIR acting tenant and
        # the portal would show — and sell — the wrong ISP's plans to that customer.
        #
        # READS ONLY. The router branch resolves a FOREIGN tenant by design, so it must
        # never back a write: staff of ISP A sending PATCH /plans/<B's id>/?router=<B's
        # router> used to get B's plans as their queryset and could reprice them (audit
        # 2026-11-16). Writes always fall through to acting_tenant() below.
        if (
            self.request.method in SAFE_METHODS
            and self.request.query_params.get("router", "").isdigit()
        ):
            operator = self._portal_operator()
            return (
                Plan.objects.filter(
                    operator=operator, is_active=True, plan_type=Plan.PlanType.HOTSPOT
                )
                if operator
                else Plan.objects.none()  # fail closed
            )

        user = self.request.user
        if user.is_authenticated and user.is_staff:
            operator = acting_tenant(self.request)
            if operator is None:
                return Plan.objects.none()  # fail closed
            return Plan.objects.filter(operator=operator)

        # Anonymous, no router: the subdomain is the only tenant signal.
        operator = self._portal_operator()
        if operator is None:
            return Plan.objects.none()  # fail closed: never expose every ISP's plans
        return Plan.objects.filter(
            operator=operator, is_active=True, plan_type=Plan.PlanType.HOTSPOT
        )

    def perform_create(self, serializer):
        serializer.save(operator=acting_tenant(self.request))
