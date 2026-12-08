from rest_framework import serializers

from .models import Router, Session


class RouterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True)

    def validate_static_subnets(self, value):
        return _validate_static_subnets(value, self.instance)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        enabled = attrs.get(
            "fair_share_enabled", getattr(self.instance, "fair_share_enabled", False)
        )
        uplink = attrs.get("uplink_mbps", getattr(self.instance, "uplink_mbps", None))
        if enabled and not uplink:
            raise serializers.ValidationError({
                "fair_share_enabled": "Set the WAN uplink (Mbps) first — the fair-share cap "
                "is worked out from your line speed."
            })
        return attrs

    def create(self, validated_data):
        router = super().create(validated_data)
        if router.fair_share_active:
            self._push_fair_share(router)
        return router

    @staticmethod
    def _push_fair_share(router):
        """Adapter calls run in Celery, never in the request — queued once the row commits."""
        from django.db import transaction

        from .tasks import apply_fair_share

        transaction.on_commit(lambda: apply_fair_share.delay(router.pk))

    def update(self, instance, validated_data):
        before = instance.static_subnets
        fair_before = (instance.fair_share_active, instance.fair_share_limit_kbps)
        router = super().update(instance, validated_data)
        if (router.fair_share_active, router.fair_share_limit_kbps) != fair_before and (
            router.fair_share_active or fair_before[0]
        ):
            # Switched on/off, or the line speed changed while on (the cap follows it).
            self._push_fair_share(router)
        if router.static_subnets != before:
            # Turn the allow-list on, change it, or switch it OFF right away. Best-effort:
            # the reconciler retries an unreachable router within minutes.
            from .enforcement import ensure_static_allowlist

            try:
                ensure_static_allowlist(router)
            except Exception:
                import logging

                logging.getLogger(__name__).warning(
                    "static allow-list push failed on router %s; will retry", router.pk
                )
        return router

    class Meta:
        model = Router
        fields = [
            "id",
            "name",
            "gps_lat",
            "gps_lng",
            "management_host",
            "api_port",
            "username",
            "password",
            "use_tls",
            "verify_tls",
            "provisioning_backend",
            "uplink_mbps",
            "fair_share_enabled",
            "fair_share_limit_kbps",
            "static_subnets",
            "status",
            "last_seen_at",
            "last_sync_at",
            "enrolled_at",
            "routeros_version",
            "board_name",
            "serial_number",
            "architecture",
            "identity_updated_at",
            "is_enrolled",
            "is_reachable",
            "needs_onboarding",
            "is_active",
        ]
        read_only_fields = [
            "fair_share_limit_kbps",
            "status",
            "last_seen_at",
            "last_sync_at",
            "enrolled_at",
            "routeros_version",
            "board_name",
            "serial_number",
            "architecture",
            "identity_updated_at",
            "is_enrolled",
            "is_reachable",
            "needs_onboarding",
            "management_host",
        ]


def _client_networks():
    """Networks the static allow-list must never cover: the hotspot and PPPoE customer
    planes the onboarding script builds. Declaring one as "static" would drop every hotspot
    or PPPoE customer on it."""
    import ipaddress

    from .onboarding import HOTSPOT_NETWORK, PPPOE_GATEWAY

    return {
        "the hotspot network": ipaddress.ip_network(HOTSPOT_NETWORK),
        "the PPPoE pool": ipaddress.ip_network(f"{PPPOE_GATEWAY}/24", strict=False),
    }


def _validate_static_subnets(value: str, instance) -> str:
    """Normalise to one CIDR per line, and refuse anything that would cut off a real
    customer: a malformed entry, a subnet too wide to be a customer segment, one overlapping
    the hotspot/PPPoE planes, or a list that leaves an existing static client outside."""
    import ipaddress

    nets = []
    for part in (value or "").replace(",", "\n").split():
        try:
            net = ipaddress.ip_network(part.strip(), strict=False)
        except ValueError as exc:
            raise serializers.ValidationError(
                f"'{part}' is not a valid subnet (e.g. 10.7.0.0/24)."
            ) from exc
        if net.version != 4:
            raise serializers.ValidationError(f"{net}: only IPv4 subnets are supported.")
        if net.prefixlen < 16:
            raise serializers.ValidationError(
                f"{net} is wider than a /16. Declare only the segments static clients use."
            )
        for label, plane in _client_networks().items():
            if net.overlaps(plane):
                raise serializers.ValidationError(
                    f"{net} overlaps {label} ({plane}). Its customers would be cut off."
                )
        if net not in nets:
            nets.append(net)

    if nets and instance is not None:
        from apps.pppoe.models import Client

        outside = [
            f"{c.account_number} ({c.static_ip})"
            for c in Client.objects.filter(
                router=instance,
                connection_type=Client.Connection.STATIC,
                status__in=Client.ACTIVE_STATUSES,
            ).exclude(static_ip__isnull=True)
            if not any(ipaddress.ip_address(c.static_ip) in n for n in nets)
        ]
        if outside:
            raise serializers.ValidationError(
                "These static clients would be cut off, because their IP is outside the "
                f"subnets you entered: {', '.join(outside[:10])}"
                + (" and more." if len(outside) > 10 else ".")
            )
    return "\n".join(str(n) for n in nets)


class SessionSerializer(serializers.ModelSerializer):
    plan_name = serializers.CharField(source="plan.name", read_only=True)
    router_name = serializers.CharField(source="router.name", read_only=True)
    phone = serializers.CharField(source="subscriber.phone", read_only=True, default="")
    # The devices sharing this ONE paid session (tap-to-approve): the paying phone plus any
    # laptops/TV the customer added. So the ISP can see who is on a multi-device session.
    devices = serializers.SerializerMethodField()
    device_allowance = serializers.SerializerMethodField()

    class Meta:
        model = Session
        fields = [
            "id",
            "phone",
            "hotspot_username",
            "plan_name",
            "router_name",
            "status",
            "starts_at",
            "expires_at",
            "mac_address",
            "ip_address",
            "data_used_mb",
            "provision_error",
            "devices",
            "device_allowance",
        ]

    def get_devices(self, obj) -> list:
        return [
            {
                "mac_address": d.mac_address,
                "hostname": d.hostname,
                "kind": d.kind,
                "is_paying_device": d.is_paying_device,
            }
            for d in obj.devices.all().order_by("-is_paying_device", "approved_at")
        ]

    def get_device_allowance(self, obj) -> dict:
        return {"general": obj.plan.shared_users, "tv": obj.plan.tv_slots}
