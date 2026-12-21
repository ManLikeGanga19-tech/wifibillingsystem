import logging

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, max_retries=5)
def provision_client_task(self, client_id: int):
    from .models import Client
    from .services import provision_client

    provision_client(Client.objects.select_related("plan", "router", "operator").get(pk=client_id))


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, max_retries=5)
def suspend_client_task(self, client_id: int):
    from .models import Client
    from .services import suspend_client

    suspend_client(Client.objects.select_related("router", "operator").get(pk=client_id))


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, max_retries=5)
def restore_client_task(self, client_id: int):
    from .models import Client
    from .services import restore_client

    restore_client(Client.objects.select_related("router", "operator", "plan").get(pk=client_id))


#: Days between an invoice being issued and it falling due (issue_invoice's default).
INVOICE_GRACE_DAYS = 3


@shared_task
def issue_due_invoices(today=None):
    """Daily: issue this month's invoice for every active client whose billing day has
    come. Anniversary billing.

    Catches up: a client whose billing day already passed this month and who has no
    invoice for that period gets one now. A day the scheduler missed (deploy, outage)
    would otherwise skip those clients for a whole month. Only clients who already
    existed on that billing day are caught up: one added on the 15th with billing day 1
    would not have been billed on the 1st either, and their first invoice is next month.
    A caught-up invoice gets a full grace period from the day it is actually issued, so
    nobody is suspended for an invoice they have only just received.

    Skips operators who have turned auto-generation OFF — they issue invoices by hand.
    The set of such operators is tiny (it is off by exception), so we resolve it once and
    filter, rather than checking per client."""
    from datetime import datetime, time

    from .models import Client, Invoice, PppoeSettings
    from .services import issue_invoice

    today = today or timezone.localdate()
    manual = set(
        PppoeSettings.objects.filter(auto_generate_invoices=False).values_list(
            "operator_id", flat=True
        )
    )
    issued = 0
    # ACTIVE only: a SUSPENDED line has no internet, so it is not billed for the months it
    # sits cut off. When it pays and comes back, restore_client starts a fresh cycle.
    clients = (
        Client.objects.filter(
            status=Client.Status.ACTIVE,
            billing_day__gte=1,
            billing_day__lte=min(today.day, 28),
        )
        .exclude(operator_id__in=manual)
        .select_related("plan", "operator")
    )
    for client in clients.iterator():
        period_start = today.replace(day=client.billing_day)
        # Existed by the end of their billing day (in local time)?
        day_end = timezone.make_aware(datetime.combine(period_start, time.max))
        if client.created_at > day_end:
            continue
        # Already billed for (part of) this period, including when the ISP moved the
        # billing day after this month's invoice went out: never bill a month twice.
        if Invoice.objects.filter(client=client, period_end__gte=period_start).exists():
            continue
        late_by = (today - period_start).days
        if issue_invoice(client, period_start, grace_days=INVOICE_GRACE_DAYS + late_by):
            issued += 1
            if late_by:
                logger.warning(
                    "Caught up PPPoE invoice for client %s (billing day %s, %d day(s) late)",
                    client.pk, client.billing_day, late_by,
                )
    if issued:
        logger.info("Issued %d PPPoE invoices", issued)
    return issued


@shared_task
def prune_dormant_pppoe_clients():
    """Daily: delete dormant DISABLED accounts for ISPs who opted in (see lifecycle)."""
    from .lifecycle import prune_dormant_clients

    return prune_dormant_clients()


@shared_task
def cancel_stale_suspended_pppoe_clients():
    """Daily: churn (CANCELLED) accounts suspended past each ISP's threshold (see lifecycle)."""
    from .lifecycle import cancel_stale_suspended_clients

    return cancel_stale_suspended_clients()


@shared_task
def remind_pppoe_expiry():
    """Hourly: SMS subscribers ahead of renewal, per each ISP's chosen lead times."""
    from .lifecycle import remind_expiring_clients

    return remind_expiring_clients()


@shared_task
def poll_pppoe_usage():
    """Every 5 min: meter live PPPoE usage off every router and fire FUP alerts."""
    from .metering import poll_all

    return poll_all()


@shared_task
def poll_pppoe_presence():
    """Every minute: cheap online/offline sweep so a customer who just connected shows live
    almost at once, without waiting for the heavier 5-minute usage poll."""
    from .metering import poll_presence_all

    return poll_presence_all()


@shared_task
def suspend_overdue_clients():
    """Hourly from 06:30: suspend active clients with an overdue balance past due date."""
    from .models import Client, Invoice
    from .services import suspend_client

    today = timezone.localdate()
    suspended = 0
    overdue_client_ids = (
        Invoice.objects.filter(status__in=Invoice.OPEN_STATUSES, due_date__lt=today)
        .values_list("client_id", flat=True)
        .distinct()
    )
    clients = Client.objects.filter(
        id__in=list(overdue_client_ids), status=Client.Status.ACTIVE, balance__lt=0
    ).select_related("router", "operator")
    for client in clients.iterator():
        # mark those invoices overdue for reporting
        Invoice.objects.filter(
            client=client, status=Invoice.Status.UNPAID, due_date__lt=today
        ).update(status=Invoice.Status.OVERDUE)
        # One unreachable router must not abort the sweep: before this, the first failure
        # raised out of the loop and every overdue client after it (any ISP) kept browsing
        # until the next day. The client stays ACTIVE and the next hourly pass retries it.
        try:
            suspend_client(client, reason="overdue")
        except Exception:
            logger.warning("Could not suspend overdue client %s; will retry", client.pk)
            continue
        suspended += 1
    if suspended:
        logger.info("Suspended %d overdue PPPoE clients", suspended)
    return suspended
