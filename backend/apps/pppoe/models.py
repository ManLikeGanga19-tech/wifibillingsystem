"""Broadband (PPPoE) domain — isolated from hotspot.

A ServicePlan is the monthly package; a Client is a contracted account an ISP
sets up; Invoice is the monthly bill. Tower/AccessPoint model the wireless
topology (PTP/PTMP) for capacity tracking. Provisioning uses /ppp/secret +
/ppp/profile, never the hotspot objects.
"""

import secrets
from datetime import timedelta

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from apps.core.models import OperatorOwnedModel


class ServicePlan(OperatorOwnedModel):
    """A monthly broadband package. Separate from hotspot plans by design."""

    name = models.CharField(max_length=80)
    price = models.DecimalField(max_digits=10, decimal_places=2, help_text="Monthly, KES")
    download_kbps = models.PositiveIntegerField()
    upload_kbps = models.PositiveIntegerField()
    # Optional MikroTik burst (all-or-nothing: set the trio to enable)
    burst_download_kbps = models.PositiveIntegerField(null=True, blank=True)
    burst_upload_kbps = models.PositiveIntegerField(null=True, blank=True)
    burst_threshold_download_kbps = models.PositiveIntegerField(null=True, blank=True)
    burst_threshold_upload_kbps = models.PositiveIntegerField(null=True, blank=True)
    burst_time_seconds = models.PositiveIntegerField(null=True, blank=True)
    data_cap_gb = models.PositiveIntegerField(
        null=True, blank=True, help_text="Fair-use cap in GB; blank = unlimited"
    )
    mikrotik_profile = models.CharField(
        max_length=60, help_text="The /ppp/profile name pushed to the router"
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "price"]

    def __str__(self):
        return f"{self.name} (KSh {self.price}/mo)"

    @property
    def rate_limit(self) -> str:
        """MikroTik rate-limit string: rx/tx (upload/download from the client's
        perspective is tx/rx on the server; RouterOS rate-limit is tx/rx = up/down
        for the queue toward the client). We store up/down and format down/up as
        RouterOS expects rx-rate/tx-rate = client-download/client-upload... kept
        simple: 'UPk/DOWNk' with optional burst appended."""
        base = f"{self.upload_kbps}k/{self.download_kbps}k"
        if self.burst_download_kbps and self.burst_upload_kbps:
            base += (
                f" {self.burst_upload_kbps}k/{self.burst_download_kbps}k"
                f" {self.burst_threshold_upload_kbps or self.upload_kbps}k/"
                f"{self.burst_threshold_download_kbps or self.download_kbps}k"
                f" {self.burst_time_seconds or 8}/{self.burst_time_seconds or 8}"
            )
        return base


class Tower(OperatorOwnedModel):
    """A physical site/mast. Wireless clients connect to an AccessPoint on a tower."""

    name = models.CharField(max_length=80)
    gps_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    gps_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class AccessPoint(OperatorOwnedModel):
    """A radio/sector on a tower. PTMP sectors serve many clients; PTP links one."""

    class Mode(models.TextChoices):
        AP = "ap", "AP (PTMP sector)"
        PTP = "ptp", "Point-to-point"
        PTMP = "ptmp", "Point-to-multipoint"

    tower = models.ForeignKey(Tower, on_delete=models.CASCADE, related_name="access_points")
    name = models.CharField(max_length=80)
    mode = models.CharField(max_length=6, choices=Mode.choices, default=Mode.AP)
    band = models.CharField(max_length=30, blank=True, help_text="e.g. 5GHz, 2.4GHz")
    frequency = models.CharField(max_length=30, blank=True)
    azimuth = models.PositiveSmallIntegerField(null=True, blank=True, help_text="degrees")
    capacity = models.PositiveSmallIntegerField(
        default=0, help_text="Max clients this AP should carry (0 = unset)"
    )
    router = models.ForeignKey(
        "provisioning.Router", null=True, blank=True, on_delete=models.SET_NULL
    )
    equipment = models.ForeignKey(
        "ops.Equipment", null=True, blank=True, on_delete=models.SET_NULL
    )
    ssid = models.CharField(max_length=60, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["tower__name", "name"]

    def __str__(self):
        return f"{self.tower.name} / {self.name}"


class RadioLink(OperatorOwnedModel):
    """A point-to-point radio backhaul between two towers (e.g. a LiteBeam pair from the main
    station to a second site). A is the AP/master end, B the station end. The link budget —
    distance, aim, expected signal, Fresnel clearance — is computed on read (pppoe.radiolink),
    never stored, so moving a tower pin re-plans every link on it."""

    class RadioModel(models.TextChoices):
        LITEBEAM_5AC_GEN2 = "litebeam_5ac_gen2", "Ubiquiti LiteBeam 5AC Gen2"
        LITEBEAM_5AC_LR = "litebeam_5ac_lr", "Ubiquiti LiteBeam 5AC LR"
        POWERBEAM_5AC_GEN2 = "powerbeam_5ac_gen2", "Ubiquiti PowerBeam 5AC Gen2"
        NANOBEAM_5AC_GEN2 = "nanobeam_5ac_gen2", "Ubiquiti NanoBeam 5AC Gen2"
        OTHER = "other", "Other radio"

    class LinkStatus(models.TextChoices):
        PLANNED = "planned", "Planned"
        ACTIVE = "active", "Active"
        DOWN = "down", "Down"

    name = models.CharField(max_length=80)
    a_tower = models.ForeignKey(Tower, on_delete=models.CASCADE, related_name="links_out")
    b_tower = models.ForeignKey(Tower, on_delete=models.CASCADE, related_name="links_in")
    radio_model = models.CharField(
        max_length=24, choices=RadioModel.choices, default=RadioModel.LITEBEAM_5AC_GEN2
    )
    frequency_mhz = models.PositiveIntegerField(
        default=5800, validators=[MinValueValidator(2400), MaxValueValidator(6100)]
    )
    channel_width_mhz = models.PositiveSmallIntegerField(
        default=40, choices=[(20, "20 MHz"), (40, "40 MHz"), (80, "80 MHz")]
    )
    tx_power_dbm = models.SmallIntegerField(
        default=20, validators=[MinValueValidator(0), MaxValueValidator(30)]
    )
    # Blank = the radio preset's dish gain.
    a_gain_dbi = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    b_gain_dbi = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    a_height_m = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    b_height_m = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    a_ip = models.GenericIPAddressField(null=True, blank=True, help_text="Management IP, A end")
    b_ip = models.GenericIPAddressField(null=True, blank=True, help_text="Management IP, B end")
    a_equipment = models.ForeignKey(
        "ops.Equipment", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    b_equipment = models.ForeignKey(
        "ops.Equipment", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    status = models.CharField(
        max_length=8, choices=LinkStatus.choices, default=LinkStatus.PLANNED, db_index=True
    )
    # What airOS showed after alignment — the ground truth the plan is checked against.
    measured_signal_dbm = models.SmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(-100), MaxValueValidator(0)]
    )
    measured_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def budget(self):
        """The link budget, or None until both towers are on the map."""
        from .radiolink import RADIO_PRESETS, budget

        a, b = self.a_tower, self.b_tower
        if None in (a.gps_lat, a.gps_lng, b.gps_lat, b.gps_lng):
            return None
        preset = RADIO_PRESETS.get(self.radio_model, RADIO_PRESETS["other"])
        default_gain = preset["gain_dbi"] if preset["gain_dbi"] is not None else 20
        return budget(
            a_lat=float(a.gps_lat), a_lng=float(a.gps_lng),
            b_lat=float(b.gps_lat), b_lng=float(b.gps_lng),
            freq_mhz=self.frequency_mhz, width_mhz=self.channel_width_mhz,
            tx_power_dbm=self.tx_power_dbm,
            a_gain_dbi=float(self.a_gain_dbi) if self.a_gain_dbi is not None else default_gain,
            b_gain_dbi=float(self.b_gain_dbi) if self.b_gain_dbi is not None else default_gain,
            streams=preset["streams"],
        )


class Client(OperatorOwnedModel):
    """A contracted broadband account set up by the ISP."""

    class Status(models.TextChoices):
        PENDING_INSTALL = "pending_install", "Pending installation"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended (overdue)"
        # Churned: an overdue account the ISP (or the auto-ageing rule) has given up on.
        # Terminal for billing/capacity — the secret is pulled and it is no longer invoiced.
        # Distinct from DISABLED, which is a manual, reversible off-switch (reserved).
        CANCELLED = "cancelled", "Cancelled (churned)"
        DISABLED = "disabled", "Disabled"

    class Delivery(models.TextChoices):
        FIBRE = "fibre", "Fibre"
        ETHERNET = "ethernet", "Ethernet"
        WIRELESS_PTP = "wireless_ptp", "Wireless PTP"
        WIRELESS_PTMP = "wireless_ptmp", "Wireless PTMP"

    class Connection(models.TextChoices):
        # How the line authenticates + is enforced on the router. PPPoE = a /ppp/secret;
        # STATIC = a fixed IP the CPE is configured with, enforced by a /queue/simple + a
        # firewall address-list (no login). Billing/invoicing/churn are identical for both.
        PPPOE = "pppoe", "PPPoE"
        STATIC = "static", "Static IP"

    # account_number is GLOBALLY unique: it is the C2B BillRefNumber on Danamo's
    # shared paybill, the only key that routes a payment to the right ISP+client.
    account_number = models.CharField(max_length=20, unique=True, db_index=True)
    full_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    physical_address = models.CharField(max_length=200, blank=True)
    gps_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    gps_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    plan = models.ForeignKey(ServicePlan, on_delete=models.PROTECT, related_name="clients")
    router = models.ForeignKey(
        "provisioning.Router", on_delete=models.PROTECT, related_name="pppoe_clients"
    )

    # How the line connects. PPPoE clients have a username/password secret; static clients
    # have a fixed IP and no login. Billing is identical either way.
    connection_type = models.CharField(
        max_length=10, choices=Connection.choices, default=Connection.PPPOE, db_index=True
    )
    # Nullable so static clients (no login) don't collide on the unique index — Postgres
    # treats NULLs as distinct, so any number of static clients can have no username.
    pppoe_username = models.CharField(max_length=60, unique=True, null=True, blank=True)
    pppoe_password = models.CharField(max_length=60, blank=True)
    static_ip = models.GenericIPAddressField(null=True, blank=True)
    # The device a static line is BOUND to (its MAC as the router sees it: the CPE's, or the
    # customer's router's WAN port). Once set, and the router has declared static subnets,
    # the IP only works from this device and is pinned to it in the router's ARP table, so
    # copying a live customer's IP gets an impostor nothing. Learned automatically at
    # install; re-bound from the console when the customer's equipment is replaced.
    static_mac = models.CharField(max_length=17, blank=True, default="")

    delivery_method = models.CharField(
        max_length=15, choices=Delivery.choices, default=Delivery.FIBRE
    )
    access_point = models.ForeignKey(
        AccessPoint, null=True, blank=True, on_delete=models.SET_NULL, related_name="clients"
    )
    # FIBRE customers hang off the ODP/splitter that feeds them — the parallel to access_point on
    # the wireless side. Drives blast-radius ("who's offline if this point fails") and ODP port
    # usage. Nullable + SET_NULL: only fibre clients set it, and losing the point never deletes
    # the customer. A hybrid ISP uses access_point for radio clients and fibre_point for fibre.
    fibre_point = models.ForeignKey(
        "fibre.FibrePoint", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="fibre_clients",
    )
    cpe_equipment = models.ForeignKey(
        "ops.Equipment",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cpe_clients",
    )

    status = models.CharField(
        max_length=15, choices=Status.choices, default=Status.PENDING_INSTALL, db_index=True
    )
    # When status last changed. Powers "suspended 14 days ago" in the console and the
    # churn-ageing rule (suspend → cancel after the ISP's threshold). Denormalised from the
    # ClientLifecycleEvent log so the common "how long in this state" question is one column,
    # not a subquery.
    status_changed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # 1-28 so it exists in every month (a 29-31 day never comes round in February).
    billing_day = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(28)],
        help_text="Day of month, 1-28",
    )
    balance = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Running credit; unpaid invoices reduce it",
    )
    next_due_date = models.DateField(null=True, blank=True)
    # Outage compensation (Settings > Operator alerts) accrues downtime here in SECONDS,
    # because next_due_date is day-granular: a 4-hour outage is real credit but not a whole
    # day, so we bank the seconds and roll a day onto next_due_date each time the balance
    # crosses 24h. Precise both ways — the subscriber loses nothing, the ISP over-credits no one.
    outage_credit_seconds = models.PositiveIntegerField(default=0)
    installed_at = models.DateField(null=True, blank=True)
    # The next_due_date we last sent a pre-expiry reminder for. Stored (not a bool) so a
    # RENEWAL — which moves next_due_date forward — automatically re-arms the reminder,
    # while a second run in the same cycle stays silent.
    expiry_reminded_on = models.DateField(null=True, blank=True)

    # --- Live status, refreshed by the metering poll (pppoe.metering) ----------------
    # A cheap cache so the dashboard/list can show who is up without touching a router.
    is_online = models.BooleanField(default=False, db_index=True)
    last_online_at = models.DateTimeField(null=True, blank=True)
    wan_ip = models.GenericIPAddressField(null=True, blank=True)
    session_uptime = models.CharField(max_length=32, blank=True, default="")
    usage_synced_at = models.DateTimeField(null=True, blank=True)

    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )

    # A live service line: occupies a slot on the router/sector and is still
    # invoiced. Used for CAPACITY and INVOICING — a suspended client still holds
    # their AP slot and still owes their bill.
    ACTIVE_STATUSES = (Status.ACTIVE, Status.SUSPENDED)

    # What the ISP is charged a platform fee for: ONLY users actually being
    # served. A suspended client has not paid their ISP and has no internet, so
    # billing the ISP for them would charge them for customers earning them
    # nothing. No gaming risk: suspension cuts the customer off, so an ISP cannot
    # dodge fees without dropping real subscribers.
    BILLABLE_STATUSES = (Status.ACTIVE,)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["operator", "status"]),
            # The default tenant-scoped, newest-first list — an index-covered pagination scan.
            models.Index(fields=["operator", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.account_number} — {self.full_name}"

    @property
    def is_billable(self) -> bool:
        """Counts toward the platform per-user fee: only a live, served client."""
        return self.status in self.BILLABLE_STATUSES

    @property
    def is_static(self) -> bool:
        return self.connection_type == self.Connection.STATIC


class ClientLifecycleEvent(OperatorOwnedModel):
    """Append-only record of every status change a client goes through.

    This is the source of truth for churn analytics — point-in-time status can't answer
    "how many left in July" or "what's my churn rate", because a status field only knows
    NOW. Each row snapshots account_number/full_name so the history SURVIVES the client
    being deleted (on_delete=SET_NULL): a churned customer the ISP later hard-deletes still
    counts in the month they left, instead of silently vanishing from the numbers.
    """

    class Event(models.TextChoices):
        ACTIVATED = "activated", "Activated"  # first time it went live
        SUSPENDED = "suspended", "Suspended (overdue)"
        RESTORED = "restored", "Restored (paid up)"
        CANCELLED = "cancelled", "Cancelled (churned)"
        REACTIVATED = "reactivated", "Reactivated (won back)"

    # Kept even if the client row is deleted, so churn history is never destroyed.
    client = models.ForeignKey(
        Client, null=True, blank=True, on_delete=models.SET_NULL, related_name="lifecycle_events"
    )
    account_number = models.CharField(max_length=20, db_index=True)
    full_name = models.CharField(max_length=120, blank=True)

    event = models.CharField(max_length=15, choices=Event.choices, db_index=True)
    from_status = models.CharField(max_length=15, blank=True)
    to_status = models.CharField(max_length=15, blank=True)
    reason = models.CharField(max_length=120, blank=True)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )

    class Meta:
        ordering = ["-occurred_at"]
        indexes = [
            # the churn queries: this operator's events of a kind within a date window
            models.Index(fields=["operator", "event", "occurred_at"]),
        ]

    def __str__(self):
        return f"{self.account_number} {self.event} @ {self.occurred_at:%Y-%m-%d}"


class Invoice(OperatorOwnedModel):
    class Status(models.TextChoices):
        UNPAID = "unpaid", "Unpaid"
        PAID = "paid", "Paid"
        OVERDUE = "overdue", "Overdue"
        CANCELLED = "cancelled", "Cancelled"

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="invoices")
    number = models.CharField(max_length=24, unique=True, db_index=True)
    period_start = models.DateField()
    period_end = models.DateField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    due_date = models.DateField()
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.UNPAID, db_index=True
    )
    issued_at = models.DateTimeField(default=timezone.now)
    paid_at = models.DateTimeField(null=True, blank=True)

    OPEN_STATUSES = (Status.UNPAID, Status.OVERDUE)

    class Meta:
        ordering = ["-issued_at"]
        constraints = [
            # one invoice per client per billing period
            models.UniqueConstraint(
                fields=["client", "period_start"], name="pppoe_invoice_unique_client_period"
            )
        ]

    def __str__(self):
        return f"{self.number} — {self.client.account_number} [{self.status}]"


# ---- helpers ---------------------------------------------------------------

_ACCOUNT_ALPHABET_DIGITS = "0123456789"


def generate_account_number(operator) -> str:
    """Globally-unique client account number. Prefix from the tenant slug so an
    ISP's numbers are recognisable, plus a random tail for global uniqueness on
    Danamo's shared paybill."""
    prefix = "".join(c for c in operator.slug.upper() if c.isalnum())[:4] or "WIF"
    for _ in range(10):
        tail = "".join(secrets.choice(_ACCOUNT_ALPHABET_DIGITS) for _ in range(5))
        candidate = f"{prefix}{tail}"
        if not Client.objects.filter(account_number=candidate).exists():
            return candidate
    raise RuntimeError("Could not allocate a unique account number")  # pragma: no cover


def default_next_due(billing_day: int, from_date=None):
    from_date = from_date or timezone.localdate()
    year, month = from_date.year, from_date.month
    # first upcoming occurrence of billing_day
    day = min(billing_day, 28)
    candidate = from_date.replace(day=day)
    if candidate <= from_date:
        month += 1
        if month > 12:
            month, year = 1, year + 1
        candidate = candidate.replace(year=year, month=month, day=day)
    return candidate


def month_period(anchor):
    """The billing period starting at `anchor` (a client's billing day), one month."""
    year, month = anchor.year, anchor.month
    nm, ny = (month + 1, year) if month < 12 else (1, year + 1)
    day = min(anchor.day, 28)
    end = anchor.replace(year=ny, month=nm, day=day) - timedelta(days=1)
    return anchor, end


class PppoeSettings(models.Model):
    """How an ISP runs their fixed-line business: when dormant accounts are pruned, when
    subscribers are reminded, and how invoices are numbered.

    One row per operator, created on demand with sensible defaults, so an ISP who never
    opens this page still gets the safe behaviour (invoices auto-issued, no pruning).
    """

    # Allowed values, enforced by the serializer AND surfaced to the UI as the chip choices.
    PRUNE_CHOICES = (7, 14, 30, 60, 90, 180, 365)
    REMINDER_HOUR_CHOICES = (2, 4, 12, 24, 48, 72)
    FUP_PERCENT_CHOICES = (50, 80, 95, 100)
    CHURN_CHOICES = (30, 45, 60, 90, 120, 180)

    operator = models.OneToOneField(
        "core.Operator", on_delete=models.CASCADE, related_name="pppoe_settings"
    )

    # --- Lifecycle -------------------------------------------------------------------
    #: Delete DISABLED accounts dormant this many days. NULL = never prune (the default —
    #: deletion is destructive, so an ISP opts in).
    inactive_prune_days = models.PositiveSmallIntegerField(null=True, blank=True)
    #: Auto-mark a SUSPENDED (overdue) account as CANCELLED/churned once it has been
    #: suspended this many days without paying. NULL = never auto-cancel (the default — the
    #: ISP decides who has truly left). The count is what powers the churn numbers.
    churn_after_suspended_days = models.PositiveSmallIntegerField(null=True, blank=True)

    # --- Reminders & alerts ----------------------------------------------------------
    #: SMS a subscriber this many hours before their renewal falls due. A list, because an
    #: ISP may want both a 72h heads-up and a 24h nudge.
    pre_expiry_reminder_hours = models.JSONField(default=list, blank=True)
    #: FUP usage thresholds (percent of the plan's data cap). STORED now; the alerts go live
    #: once per-client PPPoE usage metering is built — until then these are inert, and the
    #: console says so rather than pretending.
    fup_alert_percents = models.JSONField(default=list, blank=True)

    # --- Invoicing -------------------------------------------------------------------
    #: Auto-mint the monthly invoice on each client's billing anniversary. On by default —
    #: an ISP who turns it off issues invoices by hand.
    auto_generate_invoices = models.BooleanField(default=True)
    #: Prefix for invoice numbers: "INV" -> INV-000123.
    invoice_prefix = models.CharField(max_length=8, default="INV")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"PPPoE settings for {self.operator.slug}"


class ClientUsage(OperatorOwnedModel):
    """One broadband client's data usage for one BILLING CYCLE.

    The accounting row behind FUP and the usage displays. Cumulative bytes for the cycle,
    plus the last raw interface counter so the poller can compute a delta and survive the
    reconnect resets that zero the router-side counter (see pppoe.metering).

    Source-agnostic: today the poller feeds it from interface counters; a future RADIUS
    Acct-Stop feed would write the same fields, so nothing downstream changes.
    """

    client = models.ForeignKey(
        "pppoe.Client", on_delete=models.CASCADE, related_name="usage_periods"
    )
    #: First day of the billing cycle this usage belongs to (client's anniversary).
    period_start = models.DateField(db_index=True)

    #: Cumulative for the cycle. bytes_in = download to the client, bytes_out = upload.
    bytes_in = models.BigIntegerField(default=0)
    bytes_out = models.BigIntegerField(default=0)

    #: The last raw counter we saw, to compute the next delta. A drop below the snapshot
    #: means the session reconnected and the router's counter reset to zero.
    snapshot_rx = models.BigIntegerField(default=0)  # client upload counter
    snapshot_tx = models.BigIntegerField(default=0)  # client download counter
    snapshot_at = models.DateTimeField(null=True, blank=True)

    #: Which FUP % thresholds have already been alerted this cycle — so each fires once.
    fup_alerted = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-period_start"]
        constraints = [
            models.UniqueConstraint(
                fields=["client", "period_start"], name="pppoe_usage_unique_client_period"
            )
        ]
        indexes = [models.Index(fields=["operator", "period_start"])]

    def __str__(self):
        return f"{self.client.account_number} {self.period_start} {self.total_bytes}B"

    @property
    def total_bytes(self) -> int:
        return self.bytes_in + self.bytes_out

    @property
    def total_gb(self):
        from decimal import Decimal

        return (Decimal(self.total_bytes) / Decimal(1024**3)).quantize(Decimal("0.01"))
