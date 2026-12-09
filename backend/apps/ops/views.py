from datetime import datetime

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.rbac import (
    FINANCE_VIEW,
    LEADS_VIEW,
    LEADS_WRITE,
    NETWORK_WRITE,
    PROFIT_VIEW,
    TICKETS_ASSIGN,
    TICKETS_VIEW,
    TICKETS_WORK,
)
from apps.core.permissions import RequireCapability, RequireTenant, TenantIsOperational
from apps.core.schema import OBJECT_REQUEST, OBJECT_RESPONSE
from apps.core.services import audit
from apps.core.tenancy import acting_tenant
from apps.core.viewsets import TenantModelViewSet

from .models import Equipment, Expense, Lead, RecurringCost, Ticket
from .serializers import (
    EquipmentSerializer,
    ExpenseSerializer,
    LeadSerializer,
    RecurringCostSerializer,
    TicketSerializer,
)


class StatusFilterMixin:
    def get_queryset(self):
        qs = super().get_queryset()
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        return qs


class TicketViewSet(StatusFilterMixin, TenantModelViewSet):
    serializer_class = TicketSerializer
    queryset = Ticket.objects.select_related("subscriber").order_by("-created_at")
    read_capability = TICKETS_VIEW
    write_capability = TICKETS_WORK          # Owner/Admin/Care/Technician may all work a ticket
    search_fields = ["subject", "description", "subscriber__phone"]
    ordering_fields = ["created_at", "priority", "status"]
    filterset_fields = ["priority", "assigned_to", "subscriber"]  # status via StatusFilterMixin

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        # LAYER B row-scoping: a technician sees ONLY the tickets assigned to them. The proxy for
        # "technician" is "can view but cannot assign" — the only tenant role in that shape.
        # Platform staff bypass capabilities and keep the full support view.
        if (not user.is_platform_staff
                and user.has_capability(TICKETS_VIEW)
                and not user.has_capability(TICKETS_ASSIGN)):
            qs = qs.filter(assigned_to=user)
        return qs

    def _strip_assignment(self, serializer):
        # Handing a ticket to a technician is tickets.assign (Care/Admin/Owner). A technician
        # working their own ticket may change its status but never re-route it — drop assigned_to.
        user = self.request.user
        if "assigned_to" in serializer.validated_data and not user.has_capability(TICKETS_ASSIGN):
            serializer.validated_data.pop("assigned_to")

    def perform_create(self, serializer):
        self._strip_assignment(serializer)
        super().perform_create(serializer)

    def perform_update(self, serializer):
        self._strip_assignment(serializer)
        before = self.get_object().assigned_to_id
        super().perform_update(serializer)
        ticket = serializer.instance
        # Newly (re)assigned to someone → tell that technician they've got a job.
        if ticket.assigned_to_id and ticket.assigned_to_id != before:
            from apps.notifications.services import notify_ticket_assigned
            notify_ticket_assigned(ticket)

    @extend_schema(responses=OBJECT_RESPONSE, summary="Technicians a ticket can be assigned to")
    @action(detail=False, methods=["get"])
    def assignees(self, request):
        """The tenant's technicians, for the 'assign to' picker. Dispatchers only (tickets.assign) —
        the plain ticket list is open to technicians, but who to route work to is not their call."""
        if not request.user.has_capability(TICKETS_ASSIGN):
            raise PermissionDenied("You don't have permission to assign tickets.")
        from apps.accounts.models import Role, User

        techs = (
            User.objects.filter(
                operator=self.get_operator(), is_active=True, role=Role.TENANT_TECHNICIAN
            )
            .order_by("name", "phone")
            .values("id", "name", "phone")
        )
        return Response(list(techs))

    @extend_schema(request=OBJECT_REQUEST, responses=OBJECT_RESPONSE,
                   summary="Assign this ticket to the nearest live technician")
    # url_path/url_name "dispatch" for a clean /tickets/<id>/dispatch/ — but the METHOD can't be
    # named dispatch (that's the view's own request-routing method), so it's dispatch_nearest.
    @action(detail=True, methods=["post"], url_path="dispatch", url_name="dispatch")
    def dispatch_nearest(self, request, pk=None):
        """Send the CLOSEST sharing technician to this fault: given the fault's coordinate, pick
        the nearest live tech and assign them the ticket. Assigning is tickets.assign (a technician
        can work their own ticket but can't route work), so the dispatch action requires it even
        though the viewset's general write is tickets.work."""
        if not request.user.has_capability(TICKETS_ASSIGN):
            raise PermissionDenied("You don't have permission to assign tickets.")
        from apps.fleet.services import nearest_technicians

        ticket = self.get_object()
        try:
            lat, lng = float(request.data.get("lat")), float(request.data.get("lng"))
        except (TypeError, ValueError):
            return Response({"detail": "Provide the fault location (lat, lng)."},
                            status=status.HTTP_400_BAD_REQUEST)
        ranked = nearest_technicians(self.get_operator(), lat, lng, live_only=True)
        if not ranked:
            return Response(
                {"detail": "No technician is sharing their location right now."},
                status=status.HTTP_409_CONFLICT,
            )
        ping, dist = ranked[0]
        ticket.assigned_to = ping.technician
        # Stamp the fault location onto the ticket so the tech can navigate straight to it.
        ticket.gps_lat, ticket.gps_lng = lat, lng
        ticket.save(update_fields=["assigned_to", "gps_lat", "gps_lng"])
        audit("ticket_dispatched", operator=self.get_operator(), actor=request.user, target=ticket,
              technician=ping.technician_id, distance_km=round(dist, 2))
        from apps.notifications.services import notify_ticket_assigned
        notify_ticket_assigned(ticket)
        return Response({
            "detail": f"Dispatched to {ping.technician.name or ping.technician.phone}.",
            "technician_id": ping.technician_id,
            "technician_name": ping.technician.name,
            "distance_km": round(dist, 2),
        })


class LeadViewSet(StatusFilterMixin, TenantModelViewSet):
    serializer_class = LeadSerializer
    queryset = Lead.objects.order_by("-created_at")
    read_capability = LEADS_VIEW             # technician: read-only (map layer)
    write_capability = LEADS_WRITE           # the CRM — Care/Admin/Owner
    search_fields = ["name", "phone", "location"]
    ordering_fields = ["created_at", "status"]
    filterset_fields = ["source"]            # status via StatusFilterMixin


class ExpenseViewSet(TenantModelViewSet):
    serializer_class = ExpenseSerializer
    queryset = Expense.objects.select_related("router").order_by("-date", "-created_at")
    read_capability = FINANCE_VIEW           # the books — Owner/Admin
    write_capability = FINANCE_VIEW
    search_fields = ["category", "description"]
    ordering_fields = ["date", "amount", "created_at"]
    filterset_fields = ["category", "router"]

    @extend_schema(responses=OBJECT_RESPONSE, summary="Expense totals for the current month")
    @action(detail=False, methods=["get"])
    def summary(self, request):
        """Server-side month total so the summary card is correct no matter how the
        list is paginated — the client must never sum a single page and call it a month."""
        from django.db.models import Sum
        from django.utils import timezone

        month_start = timezone.localdate().replace(day=1)
        agg = self.get_queryset().filter(date__gte=month_start).aggregate(total=Sum("amount"))
        return Response({"month_total": str(agg["total"] or 0)})


class RecurringCostViewSet(TenantModelViewSet):
    """Running costs entered once — bandwidth contract, rent, salaries, power — that post
    themselves into Expenses every month (see recurring.py). Same books, same gate as Expenses."""

    serializer_class = RecurringCostSerializer
    queryset = RecurringCost.objects.select_related("router").order_by("category", "description")
    read_capability = FINANCE_VIEW
    write_capability = FINANCE_VIEW
    search_fields = ["description"]
    filterset_fields = ["category", "router"]

    def perform_create(self, serializer):
        from .recurring import post_cost

        super().perform_create(serializer)
        cost = serializer.instance
        post_cost(cost)
        audit("recurring_cost_created", operator=self.get_operator(), actor=self.request.user,
              target=cost, amount=str(cost.amount), category=cost.category)

    def perform_update(self, serializer):
        from .recurring import sync_after_edit

        old_start = serializer.instance.start_date
        super().perform_update(serializer)
        sync_after_edit(serializer.instance, backfill=serializer.instance.start_date < old_start)
        audit("recurring_cost_updated", operator=self.get_operator(), actor=self.request.user,
              target=serializer.instance, amount=str(serializer.instance.amount))

    def perform_destroy(self, instance):
        # Posted months stay in Expenses (they were real bills); only future posting stops.
        audit("recurring_cost_deleted", operator=self.get_operator(), actor=self.request.user,
              target=instance, amount=str(instance.amount))
        super().perform_destroy(instance)


class ProfitView(APIView):
    """The ISP's own profit & loss — company-wide, or one site with ?router=<id>.
    ?from=YYYY-MM&to=YYYY-MM (default: this month). Gated on profit.view, which an Owner can hand
    to (or take from) any role on the Access Control page."""

    permission_classes = [
        IsAdminUser, RequireTenant, TenantIsOperational, RequireCapability(PROFIT_VIEW),
    ]

    @extend_schema(responses=OBJECT_RESPONSE, summary="Profit & loss for a range of months")
    def get(self, request):
        from apps.provisioning.models import Router

        from .profit import parse_months, profit_and_loss

        operator = acting_tenant(request)
        site = None
        raw = request.query_params.get("router")
        if raw not in (None, "", "all"):
            # Only this ISP's own routers: another ISP's id is simply "not found".
            router = Router.objects.filter(operator=operator, pk=raw if str(raw).isdigit() else 0)
            router = router.only("id", "name").first()
            if router is None:
                return Response({"detail": "No such site."}, status=status.HTTP_404_NOT_FOUND)
            site = router.pk
        first, last = parse_months(request.query_params)
        data = profit_and_loss(operator, first, last, site=site)
        if site is not None:
            data["site_name"] = router.name
        return Response(data)


class EquipmentViewSet(StatusFilterMixin, TenantModelViewSet):
    serializer_class = EquipmentSerializer
    queryset = Equipment.objects.select_related("router").order_by("-created_at")
    read_capability = NETWORK_WRITE          # CPE / plant inventory — Owner/Admin/Technician
    write_capability = NETWORK_WRITE
    search_fields = ["name", "serial_number"]
    ordering_fields = ["name", "created_at"]
    filterset_fields = ["equipment_type", "router"]  # status via StatusFilterMixin


class PlatformFeesView(APIView):
    """The auto side of Expenses: what this ISP paid WIFI.OS (Danamo) in a given month — platform
    fee, commission, PPPoE per-user fee, setup, and SMS. Pulled live from billing so the ISP's
    profit picture includes their platform cost without them keying it in."""

    permission_classes = [IsAdminUser, RequireTenant, TenantIsOperational]

    LABELS = {
        "base_fee": "Monthly platform fee",
        "commission": "Commission (direct sales)",
        "pppoe_fee": "PPPoE per-user fee",
        "setup_fee": "Setup fee",
        "sms": "SMS sent",
    }

    @extend_schema(responses=OBJECT_RESPONSE, summary="This ISP's WIFI.OS fees for a month")
    def get(self, request):
        from django.utils import timezone

        from apps.billing.platform_account import platform_charges

        raw = request.query_params.get("month") or timezone.localdate().strftime("%Y-%m")
        try:
            first = datetime.strptime(raw, "%Y-%m").date().replace(day=1)
        except ValueError:
            first = timezone.localdate().replace(day=1)
        # First day of the next month, without dateutil.
        nxt = first.replace(year=first.year + 1, month=1) if first.month == 12 else \
            first.replace(month=first.month + 1)
        start = timezone.make_aware(datetime.combine(first, datetime.min.time()))
        end = timezone.make_aware(datetime.combine(nxt, datetime.min.time()))

        data = platform_charges(acting_tenant(request), start=start, end=end)
        lines = [
            {"key": key, "label": self.LABELS.get(key, key), "amount": str(amount)}
            for key, amount in data["by_reason"].items()
        ]
        return Response(
            {"month": first.strftime("%Y-%m"), "total": str(data["total"]), "lines": lines}
        )
