from rest_framework import serializers

from apps.core.money import whole_shillings

from .models import Plan


class PlanSerializer(serializers.ModelSerializer):
    duration_seconds = serializers.IntegerField(read_only=True)
    price = serializers.DecimalField(
        max_digits=10, decimal_places=2, validators=[whole_shillings]
    )

    class Meta:
        model = Plan
        fields = [
            "id",
            "name",
            "plan_type",
            "price",
            "duration",
            "duration_seconds",
            "data_cap_mb",
            "download_kbps",
            "upload_kbps",
            "shared_users",
            "mikrotik_profile",
            "description",
            "is_active",
            "sort_order",
        ]
