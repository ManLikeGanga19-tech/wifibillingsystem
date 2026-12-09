"""Day-to-day ISP operations: support tickets, sales leads, expenses, equipment — and the
running costs that make up the ISP's own profit & loss (see profit.py)."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models import OperatorOwnedModel
from apps.provisioning.models import Router


class Ticket(OperatorOwnedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    subject = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    # Where the job is — so an assigned technician can navigate straight to it. Auto-filled from
    # the fault when a ticket is raised by dispatch (e.g. the fibre point's coordinate), or pinned
    # by the dispatcher on the ticket form. Nullable: not every ticket is a site visit.
    gps_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    gps_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    subscriber = models.ForeignKey(
        "accounts.Subscriber",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets",
    )
    status = models.CharField(
        max_length=15, choices=Status.choices, default=Status.OPEN, db_index=True
    )
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets_assigned",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tickets_created",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)

    OPEN_STATUSES = (Status.OPEN, Status.IN_PROGRESS)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"#{self.pk} {self.subject} [{self.status}]"


class Lead(OperatorOwnedModel):
    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        CONVERTED = "converted", "Converted"
        LOST = "lost", "Lost"

    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    location = models.CharField(max_length=120, blank=True)
    # Where the prospect is — dropped as a pin on the Map. Nullable: a lead can be logged
    # before anyone places it. Plotting leads reveals demand clusters (where to expand next).
    gps_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    gps_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    source = models.CharField(
        max_length=60, blank=True, help_text="How they found you, e.g. referral, flyer"
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.NEW, db_index=True
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} [{self.status}]"


class Expense(OperatorOwnedModel):
    class Category(models.TextChoices):
        BANDWIDTH = "bandwidth", "Bandwidth / upstream"
        POWER = "power", "Power"
        RENT = "rent", "Site rent"
        SALARIES = "salaries", "Salaries"
        EQUIPMENT = "equipment", "Equipment"
        TRANSPORT = "transport", "Transport"
        OTHER = "other", "Other"

    date = models.DateField(default=timezone.localdate)
    category = models.CharField(max_length=15, choices=Category.choices, default=Category.OTHER)
    description = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    router = models.ForeignKey(
        Router,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        help_text="Site this expense belongs to (optional)",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    # Set when this row was posted automatically by a RecurringCost (one row per month). Kept
    # (SET_NULL) if the recurring cost is later deleted: a bill that was paid stays in the books.
    recurring = models.ForeignKey(
        "ops.RecurringCost",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="postings",
    )

    class Meta:
        ordering = ["-date", "-created_at"]
        constraints = [
            # A recurring cost posts at most once per month, however often the job runs.
            models.UniqueConstraint(
                fields=["recurring", "date"], name="ops_expense_one_posting_per_month"
            ),
        ]

    def __str__(self):
        return f"{self.date} {self.description} KSh {self.amount}"


class Equipment(OperatorOwnedModel):
    class Type(models.TextChoices):
        ROUTER = "router", "Router"
        ANTENNA = "antenna", "Antenna"
        SWITCH = "switch", "Switch"
        CPE = "cpe", "CPE / client radio"
        CABLE = "cable", "Cabling"
        POWER = "power", "Power equipment"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        IN_STORE = "in_store", "In store"
        DEPLOYED = "deployed", "Deployed"
        FAULTY = "faulty", "Faulty"
        RETIRED = "retired", "Retired"

    name = models.CharField(max_length=120)
    equipment_type = models.CharField(max_length=10, choices=Type.choices, default=Type.OTHER)
    serial_number = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.IN_STORE, db_index=True
    )
    router = models.ForeignKey(
        Router,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        help_text="Site where it is deployed (optional)",
    )
    cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # Depreciation: the cost is spread evenly over the working life, starting the month it was
    # bought. Blank purchase date = the day it was added; blank life = the type's default.
    purchase_date = models.DateField(null=True, blank=True)
    useful_life_months = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Working life in months (blank = default for the type)"
    )
    # When it went faulty/retired: whatever value was left is written off that month.
    # Cleared if it goes back into service, and depreciation then carries on as before.
    written_off_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    #: Typical working life of outdoor/indoor WISP gear, in months.
    DEFAULT_LIFE_MONTHS = {
        Type.ROUTER: 36,
        Type.ANTENNA: 48,
        Type.SWITCH: 48,
        Type.CPE: 24,
        Type.CABLE: 60,
        Type.POWER: 36,
        Type.OTHER: 36,
    }
    WRITE_OFF_STATUSES = (Status.FAULTY, Status.RETIRED)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "equipment"

    def __str__(self):
        return f"{self.name} [{self.status}]"

    def save(self, *args, **kwargs):
        if self.status in self.WRITE_OFF_STATUSES:
            if self.written_off_on is None:
                self.written_off_on = timezone.localdate()
        else:
            self.written_off_on = None
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "status" in update_fields:
            kwargs["update_fields"] = {*update_fields, "written_off_on"}
        super().save(*args, **kwargs)

    @property
    def life_months(self) -> int:
        return self.useful_life_months or self.DEFAULT_LIFE_MONTHS.get(self.equipment_type, 36)

    @property
    def in_service_from(self) -> date:
        if self.purchase_date:
            return self.purchase_date
        return timezone.localdate(self.created_at) if self.created_at else timezone.localdate()

    def _charges(self) -> list[Decimal]:
        """The monthly depreciation schedule: cost / life, rounded to the cent, with the last
        month taking the remainder so the schedule always adds up to the exact cost."""
        cost = self.cost or Decimal("0")
        life = self.life_months
        if cost <= 0:
            return []
        monthly = (cost / life).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        charges = [monthly] * (life - 1)
        charges.append(cost - monthly * (life - 1))
        return charges

    def depreciation_for(self, month: date) -> tuple[Decimal, Decimal]:
        """(depreciation, write_off) charged in the calendar month starting `month`."""
        zero = Decimal("0")
        charges = self._charges()
        if not charges:
            return zero, zero
        k = _month_index(self.in_service_from, month)
        if k < 0:
            return zero, zero
        if self.written_off_on is not None:
            w = max(_month_index(self.in_service_from, self.written_off_on), 0)
            if k > w:
                return zero, zero
            if k == w:  # the rest of its value goes in one go
                return zero, (self.cost or zero) - sum(charges[:k], zero)
        if k >= len(charges):
            return zero, zero
        return charges[k], zero

    def book_value(self, on: date | None = None) -> Decimal:
        """What it's still worth on the books at the end of the month containing `on`."""
        zero = Decimal("0")
        if not self.cost:
            return zero
        on = on or timezone.localdate()
        if self.written_off_on is not None and self.written_off_on <= on:
            return zero
        k = _month_index(self.in_service_from, on)
        if k < 0:
            return self.cost
        return max(self.cost - sum(self._charges()[: k + 1], zero), zero)


def _month_index(start: date, d: date) -> int:
    """How many calendar months `d` is after `start` (same month = 0)."""
    return (d.year - start.year) * 12 + (d.month - start.month)


class RecurringCost(OperatorOwnedModel):
    """A running cost entered once that posts itself into Expenses every month: the upstream
    bandwidth contract, site rent, salaries, power. Posting is idempotent (one Expense per cost
    per month) so the daily job can run any number of times.

    A bandwidth contract also carries the capacity bought, so the P&L can show cost per Mbps
    and how much capacity has been sold on top of it."""

    Category = Expense.Category

    category = models.CharField(
        max_length=15, choices=Expense.Category.choices, default=Expense.Category.OTHER
    )
    description = models.CharField(max_length=200, help_text="e.g. Safaricom 30 Mbps fibre")
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="Monthly amount")
    router = models.ForeignKey(
        Router,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        help_text="Site this cost belongs to (blank = whole company)",
    )
    capacity_mbps = models.PositiveIntegerField(
        null=True, blank=True, help_text="Bandwidth contracts only: the Mbps bought"
    )
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True, help_text="Blank = still running")
    # The last month the daily job posted. It only ever posts months AFTER this, so a posting
    # the ISP deleted by hand (a wrong month) stays deleted instead of coming back overnight.
    posted_through = models.DateField(null=True, blank=True, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )

    class Meta:
        ordering = ["category", "description"]

    def __str__(self):
        return f"{self.description} KSh {self.amount}/month"

    def runs_in(self, month: date) -> bool:
        """True if this cost is billed for the calendar month starting `month`."""
        if _month_index(self.start_date, month) < 0:
            return False
        return self.end_date is None or _month_index(month, self.end_date) >= 0
