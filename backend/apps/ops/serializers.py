from django.utils import timezone
from rest_framework import serializers

from apps.accounts.models import Subscriber, User
from apps.core.serializer_fields import TenantPrimaryKeyRelatedField
from apps.provisioning.models import Router

from .models import Equipment, Expense, Lead, RecurringCost, Ticket


def _emit_ticket(ticket, event: str) -> None:
    """Fan a ticket event out to the ISP's webhooks (Settings > Developer). Best-effort."""
    try:
        from apps.developer.dispatch import emit_event

        emit_event(ticket.operator, event, {
            "id": ticket.pk,
            "subject": ticket.subject,
            "status": ticket.status,
            "priority": ticket.priority,
            "subscriber_phone": ticket.subscriber.phone if ticket.subscriber_id else "",
        })
    except Exception:  # pragma: no cover - defensive
        pass


class TicketSerializer(serializers.ModelSerializer):
    subscriber_phone = serializers.CharField(source="subscriber.phone", read_only=True, default="")
    # Tenant-scoped: cannot attach another ISP's customer or assign to their staff
    subscriber = TenantPrimaryKeyRelatedField(
        queryset=Subscriber.objects.all(), required=False, allow_null=True
    )
    assigned_to = TenantPrimaryKeyRelatedField(
        queryset=User.objects.filter(is_staff=True), required=False, allow_null=True
    )
    assigned_to_name = serializers.CharField(source="assigned_to.name", read_only=True, default="")

    class Meta:
        model = Ticket
        fields = [
            "id",
            "subject",
            "description",
            "gps_lat",
            "gps_lng",
            "subscriber",
            "subscriber_phone",
            "status",
            "priority",
            "assigned_to",
            "assigned_to_name",
            "created_at",
            "resolved_at",
        ]
        read_only_fields = ["resolved_at"]

    def create(self, validated_data):
        ticket = super().create(validated_data)
        _emit_ticket(ticket, "ticket.opened")
        return ticket

    def update(self, instance, validated_data):
        new_status = validated_data.get("status", instance.status)
        is_closing = new_status in (Ticket.Status.RESOLVED, Ticket.Status.CLOSED)
        was_resolved = instance.resolved_at is not None
        if is_closing and not instance.resolved_at:
            instance.resolved_at = timezone.now()
        elif new_status in Ticket.OPEN_STATUSES:
            instance.resolved_at = None
        ticket = super().update(instance, validated_data)
        # Fire only on the OPEN -> resolved edge, so re-saving a resolved ticket stays quiet.
        if is_closing and not was_resolved:
            _emit_ticket(ticket, "ticket.resolved")
        return ticket


class LeadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Lead
        fields = ["id", "name", "phone", "location", "gps_lat", "gps_lng", "source", "status",
                  "notes", "created_at"]


class ExpenseSerializer(serializers.ModelSerializer):
    router_name = serializers.CharField(source="router.name", read_only=True, default="")
    router = TenantPrimaryKeyRelatedField(
        queryset=Router.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = Expense
        fields = [
            "id",
            "date",
            "category",
            "description",
            "amount",
            "router",
            "router_name",
            "recurring",
            "created_at",
        ]
        # Posted rows are linked by the job, never by hand.
        read_only_fields = ["recurring"]


class RecurringCostSerializer(serializers.ModelSerializer):
    router_name = serializers.CharField(source="router.name", read_only=True, default="")
    router = TenantPrimaryKeyRelatedField(
        queryset=Router.objects.all(), required=False, allow_null=True
    )
    is_running = serializers.SerializerMethodField()

    class Meta:
        model = RecurringCost
        fields = [
            "id",
            "category",
            "description",
            "amount",
            "router",
            "router_name",
            "capacity_mbps",
            "start_date",
            "end_date",
            "is_running",
            "created_at",
        ]

    def get_is_running(self, obj) -> bool:
        return obj.runs_in(timezone.localdate().replace(day=1))

    def validate(self, attrs):
        start = attrs.get("start_date", getattr(self.instance, "start_date", None))
        end = attrs.get("end_date", getattr(self.instance, "end_date", None))
        if start and end and end < start:
            raise serializers.ValidationError({"end_date": "The end date is before the start."})
        amount = attrs.get("amount")
        if amount is not None and amount <= 0:
            raise serializers.ValidationError({"amount": "Enter the monthly amount."})
        category = attrs.get("category", getattr(self.instance, "category", None))
        if category != Expense.Category.BANDWIDTH:
            attrs["capacity_mbps"] = None  # capacity only means something for bandwidth
        return attrs


class EquipmentSerializer(serializers.ModelSerializer):
    router_name = serializers.CharField(source="router.name", read_only=True, default="")
    router = TenantPrimaryKeyRelatedField(
        queryset=Router.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = Equipment
        fields = [
            "id",
            "name",
            "equipment_type",
            "serial_number",
            "status",
            "router",
            "router_name",
            "cost",
            "purchase_date",
            "useful_life_months",
            "life_months",
            "monthly_depreciation",
            "book_value",
            "written_off_on",
            "notes",
            "created_at",
        ]
        read_only_fields = ["written_off_on"]

    life_months = serializers.IntegerField(read_only=True)
    monthly_depreciation = serializers.SerializerMethodField()
    book_value = serializers.SerializerMethodField()

    def get_monthly_depreciation(self, obj) -> str | None:
        if not obj.cost:
            return None
        return str((obj.cost / obj.life_months).quantize(obj.cost.__class__("0.01")))

    def get_book_value(self, obj) -> str | None:
        return str(obj.book_value()) if obj.cost else None

    def validate_useful_life_months(self, value):
        if value is not None and not 1 <= value <= 240:
            raise serializers.ValidationError("Between 1 and 240 months.")
        return value
