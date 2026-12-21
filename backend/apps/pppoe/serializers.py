from django.utils import timezone
from rest_framework import serializers

from apps.core.money import whole_shillings
from apps.core.serializer_fields import TenantPrimaryKeyRelatedField
from apps.fibre.models import FibrePoint
from apps.ops.models import Equipment
from apps.provisioning.models import Router

from .models import AccessPoint, Client, Invoice, RadioLink, ServicePlan, Tower


class ServicePlanSerializer(serializers.ModelSerializer):
    price = serializers.DecimalField(
        max_digits=10, decimal_places=2, validators=[whole_shillings]
    )

    class Meta:
        model = ServicePlan
        fields = [
            "id", "name", "price", "download_kbps", "upload_kbps",
            "burst_download_kbps", "burst_upload_kbps", "burst_threshold_download_kbps",
            "burst_threshold_upload_kbps", "burst_time_seconds",
            "data_cap_gb", "mikrotik_profile", "is_active", "sort_order",
        ]


class TowerSerializer(serializers.ModelSerializer):
    access_point_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Tower
        fields = ["id", "name", "gps_lat", "gps_lng", "notes", "is_active", "access_point_count"]


class RadioLinkSerializer(serializers.ModelSerializer):
    """A PtP link plus its computed plan. Both towers (and any equipment) must belong to the
    acting ISP — TenantPrimaryKeyRelatedField refuses another tenant's ids."""

    a_tower = TenantPrimaryKeyRelatedField(queryset=Tower.objects.all())
    b_tower = TenantPrimaryKeyRelatedField(queryset=Tower.objects.all())
    a_tower_name = serializers.CharField(source="a_tower.name", read_only=True)
    b_tower_name = serializers.CharField(source="b_tower.name", read_only=True)
    a_equipment = TenantPrimaryKeyRelatedField(
        queryset=Equipment.objects.all(), required=False, allow_null=True
    )
    b_equipment = TenantPrimaryKeyRelatedField(
        queryset=Equipment.objects.all(), required=False, allow_null=True
    )
    a_gain_dbi = serializers.FloatField(required=False, allow_null=True, min_value=0, max_value=40)
    b_gain_dbi = serializers.FloatField(required=False, allow_null=True, min_value=0, max_value=40)
    a_height_m = serializers.FloatField(required=False, allow_null=True, min_value=0, max_value=500)
    b_height_m = serializers.FloatField(required=False, allow_null=True, min_value=0, max_value=500)
    budget = serializers.SerializerMethodField()
    measured = serializers.SerializerMethodField()

    class Meta:
        model = RadioLink
        fields = [
            "id", "name", "a_tower", "a_tower_name", "b_tower", "b_tower_name",
            "radio_model", "frequency_mhz", "channel_width_mhz", "tx_power_dbm",
            "a_gain_dbi", "b_gain_dbi", "a_height_m", "b_height_m", "a_ip", "b_ip",
            "a_equipment", "b_equipment", "status", "measured_signal_dbm", "measured_at",
            "notes", "is_active", "budget", "measured",
        ]
        read_only_fields = ["measured_at"]

    def validate(self, attrs):
        a = attrs.get("a_tower", getattr(self.instance, "a_tower", None))
        b = attrs.get("b_tower", getattr(self.instance, "b_tower", None))
        if a is not None and a == b:
            raise serializers.ValidationError({"b_tower": "A link joins two different towers."})
        return attrs

    def _stamp_measurement(self, validated, instance=None):
        if "measured_signal_dbm" in validated:
            new = validated["measured_signal_dbm"]
            old = getattr(instance, "measured_signal_dbm", None)
            if new != old:
                validated["measured_at"] = timezone.now() if new is not None else None
        return validated

    def create(self, validated):
        return super().create(self._stamp_measurement(validated))

    def update(self, instance, validated):
        return super().update(instance, self._stamp_measurement(validated, instance))

    def _budget(self, obj):
        cache = getattr(self, "_budget_cache", None)
        if cache is None:
            cache = self._budget_cache = {}
        if obj.pk not in cache:
            cache[obj.pk] = obj.budget()
        return cache[obj.pk]

    def get_budget(self, obj) -> dict | None:
        b = self._budget(obj)
        return b.as_dict() if b else None

    def get_measured(self, obj) -> dict | None:
        from .radiolink import compare_measured

        b = self._budget(obj)
        if b is None:
            return None
        return compare_measured(b.expected_signal_dbm, obj.measured_signal_dbm)


class AccessPointSerializer(serializers.ModelSerializer):
    tower = TenantPrimaryKeyRelatedField(queryset=Tower.objects.all())
    tower_name = serializers.CharField(source="tower.name", read_only=True)
    router = TenantPrimaryKeyRelatedField(
        queryset=Router.objects.all(), required=False, allow_null=True
    )
    equipment = TenantPrimaryKeyRelatedField(
        queryset=Equipment.objects.all(), required=False, allow_null=True
    )
    client_count = serializers.IntegerField(read_only=True)
    utilization = serializers.SerializerMethodField()

    class Meta:
        model = AccessPoint
        fields = [
            "id", "tower", "tower_name", "name", "mode", "band", "frequency",
            "azimuth", "capacity", "router", "equipment", "ssid", "is_active",
            "client_count", "utilization",
        ]

    def get_utilization(self, obj) -> int | None:
        count = getattr(obj, "client_count", None)
        if not obj.capacity or count is None:
            return None
        return round(100 * count / obj.capacity)


class ClientSerializer(serializers.ModelSerializer):
    plan = TenantPrimaryKeyRelatedField(queryset=ServicePlan.objects.all())
    plan_name = serializers.CharField(source="plan.name", read_only=True)
    router = TenantPrimaryKeyRelatedField(queryset=Router.objects.all())
    access_point = TenantPrimaryKeyRelatedField(
        queryset=AccessPoint.objects.all(), required=False, allow_null=True
    )
    cpe_equipment = TenantPrimaryKeyRelatedField(
        queryset=Equipment.objects.all(), required=False, allow_null=True
    )
    # The ODP/splitter feeding a FIBRE customer — powers blast-radius and ODP port usage.
    fibre_point = TenantPrimaryKeyRelatedField(
        queryset=FibrePoint.objects.all(), required=False, allow_null=True
    )
    fibre_point_label = serializers.CharField(
        source="fibre_point.label", read_only=True, default="")
    # Credentials the CPE dials with. Writable ON CREATE (optional — blank auto-generates a
    # strong one); a plain edit can't change them (see ClientViewSet.perform_update), so the
    # DB never silently desyncs from the router — resets go through reset_password, which
    # re-pushes to the MikroTik. Readable so the ISP can show them to an installer.
    pppoe_username = serializers.CharField(
        required=False, allow_blank=True, max_length=60,
        help_text="Leave blank to auto-generate.",
    )
    pppoe_password = serializers.CharField(
        required=False, allow_blank=True, max_length=60,
        help_text="Leave blank to auto-generate a strong one.",
    )
    # Live metering (pppoe.metering), read-only. `usage` is this cycle's consumption.
    data_cap_gb = serializers.IntegerField(source="plan.data_cap_gb", read_only=True)
    usage = serializers.SerializerMethodField()
    # When this client is next billed. next_due_date only exists once an invoice has been
    # issued, so a freshly-onboarded client showed a blank column until the monthly run —
    # which reads as "no billing set up". This projects the date from their billing day so
    # the answer is always visible; `next_due_is_projected` tells the UI which one it is.
    next_billing_date = serializers.SerializerMethodField()
    next_due_is_projected = serializers.SerializerMethodField()

    def _projected_due(self, obj):
        from datetime import date

        today = timezone.localdate()
        day = min(obj.billing_day or 1, 28)
        if today.day < day:
            return date(today.year, today.month, day)
        year, month = (today.year, today.month + 1) if today.month < 12 else (today.year + 1, 1)
        return date(year, month, day)

    def get_next_billing_date(self, obj) -> str:
        return str(obj.next_due_date or self._projected_due(obj))

    def get_next_due_is_projected(self, obj) -> bool:
        return obj.next_due_date is None

    def validate_pppoe_username(self, value):
        if value and (any(c.isspace() for c in value) or len(value) < 3):
            raise serializers.ValidationError("Use 3+ characters and no spaces.")
        return value

    def validate_static_mac(self, value):
        if not value:
            return ""
        from .services import normalize_mac

        try:
            return normalize_mac(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc

    def validate_pppoe_password(self, value):
        if value and (any(c.isspace() for c in value) or len(value) < 6):
            raise serializers.ValidationError("Use 6+ characters and no spaces.")
        return value

    def validate(self, attrs):
        current = self.instance.connection_type if self.instance else Client.Connection.PPPOE
        conn = attrs.get("connection_type", current)
        # A client's connection type is fixed at creation — switching would strand the old
        # service (a secret or a queue) on the router. Delete and recreate to change it.
        if self.instance and conn != current:
            raise serializers.ValidationError(
                {"connection_type": "A client's connection type can't be changed."}
            )
        if conn == Client.Connection.STATIC:
            ip = attrs.get("static_ip", self.instance.static_ip if self.instance else None)
            if not ip:
                raise serializers.ValidationError(
                    {"static_ip": "A static-IP client needs an IP address."}
                )
            # On a router with declared static subnets, anything outside them is dropped by
            # the allow-list, so accepting it would create a client who can never get online.
            import ipaddress

            router = attrs.get("router", self.instance.router if self.instance else None)
            nets = router.static_networks if router is not None else []
            if nets and not any(ipaddress.ip_address(ip) in n for n in nets):
                raise serializers.ValidationError(
                    {
                        "static_ip": f"{ip} is outside this router's static subnets "
                        f"({', '.join(str(n) for n in nets)})."
                    }
                )
        return attrs

    class Meta:
        model = Client
        fields = [
            "id", "account_number", "full_name", "phone", "email", "physical_address",
            "gps_lat", "gps_lng", "plan", "plan_name", "router", "connection_type",
            "pppoe_username", "pppoe_password", "static_ip", "static_mac",
            "delivery_method", "access_point", "cpe_equipment",
            "fibre_point", "fibre_point_label",
            "status", "billing_day", "balance", "next_due_date",
            "next_billing_date", "next_due_is_projected", "installed_at", "notes",
            "created_at",
            # Live status + usage
            "is_online", "last_online_at", "wan_ip", "session_uptime", "usage_synced_at",
            "data_cap_gb", "usage",
        ]
        read_only_fields = [
            "account_number", "status", "balance", "next_due_date", "created_at",
            "is_online", "last_online_at", "wan_ip", "session_uptime", "usage_synced_at",
        ]

    def get_usage(self, obj) -> dict:
        """This billing cycle's data usage. Cheap: one indexed row per client per period."""
        from .metering import current_period_start
        from .models import ClientUsage

        period = current_period_start(obj)
        row = ClientUsage.objects.filter(client=obj, period_start=period).first()
        down = row.bytes_in if row else 0
        up = row.bytes_out if row else 0
        total = down + up
        cap = obj.plan.data_cap_gb
        pct = round(100 * total / (cap * 1024**3), 1) if cap else None
        return {
            "period_start": period,
            "bytes_down": down,
            "bytes_up": up,
            "bytes_total": total,
            "gb_total": round(total / 1024**3, 2),
            "cap_gb": cap,
            "percent_used": pct,
        }


class InvoiceSerializer(serializers.ModelSerializer):
    account_number = serializers.CharField(source="client.account_number", read_only=True)
    client_name = serializers.CharField(source="client.full_name", read_only=True)

    class Meta:
        model = Invoice
        fields = [
            "id", "number", "account_number", "client_name", "period_start", "period_end",
            "amount", "due_date", "status", "issued_at", "paid_at",
        ]
