"""Reconciliation: our books against the money that actually moved.

Every other part of the money system trusts messages (callbacks, a reference typed when a
payout is marked paid). This app checks them against the provider's own STATEMENT (the
M-Pesa organisation statement, the I&M bank statement), line by line:

  * each statement line is matched to the record it should belong to, or flagged;
  * each of OUR records in the statement's period that has no line is flagged;
  * a flag against an ISP pauses that ISP's withdrawals until the platform owner resolves it.

Imports are immutable evidence: a file can be imported once (sha256), and a line that
appears in two overlapping statements is stored once.
"""

from django.conf import settings
from django.db import models


class StatementImport(models.Model):
    class Source(models.TextChoices):
        MPESA = "mpesa", "M-Pesa organisation statement"
        BANK = "bank", "Bank statement (I&M)"

    source = models.CharField(max_length=8, choices=Source.choices, db_index=True)
    account_label = models.CharField(max_length=80, blank=True)
    filename = models.CharField(max_length=200, blank=True)
    sha256 = models.CharField(max_length=64, unique=True)
    period_start = models.DateTimeField(null=True)
    period_end = models.DateTimeField(null=True)
    closing_balance = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    row_count = models.PositiveIntegerField(default=0)
    new_rows = models.PositiveIntegerField(default=0)
    summary = models.JSONField(default=dict)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.source} statement #{self.pk} ({self.row_count} rows)"


class StatementLine(models.Model):
    class Kind(models.TextChoices):
        INFLOW = "inflow", "Money in"
        OUTFLOW = "outflow", "Money out"
        CHARGE = "charge", "Provider charge"
        SWEEP = "sweep", "Transfer between our own accounts"
        OTHER = "other", "Other"

    class Match(models.TextChoices):
        MATCHED = "matched", "Matched"
        MISMATCH = "mismatch", "Amount differs"
        UNKNOWN = "unknown", "No record of it"
        IGNORED = "ignored", "Not a customer/payout movement"

    statement = models.ForeignKey(StatementImport, on_delete=models.CASCADE, related_name="lines")
    source = models.CharField(max_length=8, db_index=True)
    line_no = models.PositiveIntegerField()
    reference = models.CharField(max_length=60, db_index=True)
    occurred_at = models.DateTimeField(null=True, db_index=True)
    description = models.CharField(max_length=255, blank=True)
    other_party = models.CharField(max_length=160, blank=True)
    account_ref = models.CharField(max_length=60, blank=True)
    paid_in = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    withdrawn = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    balance = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    match = models.CharField(max_length=8, choices=Match.choices, db_index=True)
    transaction = models.ForeignKey(
        "payments.Transaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    c2b_payment = models.ForeignKey(
        "payments.C2BPayment", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    payout = models.ForeignKey(
        "billing.Payout", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["statement", "line_no"]
        constraints = [
            # The same movement in two overlapping statements is stored ONCE.
            models.UniqueConstraint(
                fields=["source", "reference", "kind"],
                condition=~models.Q(reference=""),
                name="statement_line_unique_movement",
            ),
        ]

    def __str__(self):
        return f"{self.source} {self.reference} {self.paid_in or -self.withdrawn} [{self.match}]"


class ReconException(models.Model):
    """Something the statement and our books disagree about. Open ones against an ISP pause
    that ISP's withdrawals (billing.services.request_payout)."""

    class Kind(models.TextChoices):
        MISSING = "missing", "In our books, not on the statement"
        MISMATCH = "mismatch", "Amount differs from the statement"
        UNKNOWN_IN = "unknown_in", "Money in we have no record of"
        UNKNOWN_OUT = "unknown_out", "Money out that wasn't a recorded payout"
        SHORTFALL = "shortfall", "Statement balance below what we owe ISPs"

    #: Kinds that put an ISP's own money in doubt, and so pause their withdrawals.
    BLOCKING = (Kind.MISSING, Kind.MISMATCH)

    kind = models.CharField(max_length=12, choices=Kind.choices, db_index=True)
    operator = models.ForeignKey(
        "core.Operator", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reference = models.CharField(max_length=80, db_index=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    detail = models.CharField(max_length=255)
    statement = models.ForeignKey(
        StatementImport, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    line = models.ForeignKey(
        StatementLine, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    detected_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+",
    )
    resolution_note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-detected_at"]
        constraints = [
            # One OPEN flag per problem; re-running a reconciliation doesn't pile them up.
            models.UniqueConstraint(
                fields=["kind", "reference"],
                condition=models.Q(resolved_at__isnull=True),
                name="recon_one_open_exception_per_problem",
            ),
        ]

    def __str__(self):
        return f"{self.kind} {self.reference} KSh {self.amount}"
