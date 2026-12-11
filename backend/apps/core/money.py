"""Money rules shared by every serializer that takes a price or an amount."""

from decimal import Decimal, InvalidOperation

from rest_framework import serializers


def whole_shillings(value) -> Decimal:
    """M-Pesa moves whole shillings only, so a price or custom amount must be an integer
    of at least KSh 1. A KSh 49.50 plan could never be paid exactly: the prompt would be
    rounded or refused. Used as a DRF field validator; raises on anything else."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise serializers.ValidationError("Enter an amount in whole shillings.") from exc
    if amount != amount.to_integral_value():
        raise serializers.ValidationError(
            "Use whole shillings: M-Pesa can't charge cents (e.g. 50, not 49.50)."
        )
    if amount < 1:
        raise serializers.ValidationError("The amount must be at least KSh 1.")
    return amount
