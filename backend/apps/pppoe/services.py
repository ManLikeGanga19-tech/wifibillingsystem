"""PPPoE business logic: provisioning, invoicing (anniversary), suspend/restore,
and C2B payment matching. Money always flows via the wallet ledger."""

import logging
import secrets
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError
from django.db import transaction as db_transaction
from django.utils import timezone

from apps.core.services import audit
from apps.provisioning.adapters import get_adapter

from .models import (
    Client,
    ClientLifecycleEvent,
    Invoice,
    ServicePlan,
    generate_account_number,
    month_period,
)

logger = logging.getLogger(__name__)


def _pppoe_password() -> str:
    return secrets.token_urlsafe(9)


def _record_transition(
    client: Client,
    *,
    event: str,
    to_status: str,
    reason: str = "",
    actor=None,
    extra_fields: tuple[str, ...] = (),
) -> None:
    """The single chokepoint for a status change: move the client, stamp when it happened,
    and write an immutable ClientLifecycleEvent so churn analytics has a dated trail.

    Every real transition (activate / suspend / restore / cancel) goes through here, so the
    log can never silently miss one. Callers set any side fields (e.g. installed_at) on the
    instance first and name them in extra_fields; they are persisted in the same save."""
    from_status = client.status
    client.status = to_status
    client.status_changed_at = timezone.now()
    client.save(update_fields=["status", "status_changed_at", "updated_at", *extra_fields])
    ClientLifecycleEvent.objects.create(
        operator=client.operator,
        client=client,
        account_number=client.account_number,
        full_name=client.full_name,
        event=event,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        actor=actor,
    )


def _emit(operator, event: str, data: dict) -> None:
    """Fan a subscriber/payment event out to the ISP's webhooks (Settings > Developer). Isolated
    from the caller — a webhook must never break a suspension or a recorded payment."""
    try:
        from apps.developer.dispatch import emit_event

        emit_event(operator, event, data)
    except Exception:
        logger.exception("emit_event failed for %s", event)


def _client_payload(client) -> dict:
    return {
        "id": client.pk,
        "account_number": client.account_number,
        "full_name": client.full_name,
        "phone": client.phone,
        "plan": client.plan.name if client.plan_id else None,
        "status": client.status,
    }


#: Account numbers are a random tail checked against the database. That check and the
#: INSERT are not atomic, so two clients signing up at the same instant can both pass it
#: and then collide on the unique column. Rare — but "rare" here means a real customer
#: getting a 500 in front of an installer, so we simply try again with a fresh number.
ACCOUNT_NUMBER_ATTEMPTS = 5


def create_client(*, operator, plan: ServicePlan, router, created_by=None, **fields) -> Client:
    """Create a broadband client with a globally-unique account number. PPPoE clients get a
    login; static clients get none (their CPE holds the IP). Provisioning to the router
    happens separately (provision_client)."""
    supplied_user = fields.pop("pppoe_username", "")
    supplied_pass = fields.pop("pppoe_password", "")
    if fields.get("connection_type") == Client.Connection.STATIC:
        # No login for a static line — NULL username so it never collides on the unique index.
        username, password = None, ""
    else:
        username = supplied_user or f"{operator.slug}-{secrets.token_hex(3)}"
        password = supplied_pass or _pppoe_password()

    for attempt in range(ACCOUNT_NUMBER_ATTEMPTS):
        try:
            with db_transaction.atomic():
                client = Client.objects.create(
                    operator=operator,
                    plan=plan,
                    router=router,
                    account_number=generate_account_number(operator),
                    pppoe_username=username,
                    pppoe_password=password,
                    created_by=created_by,
                    **fields,
                )
            break
        except IntegrityError:
            # Lost the race for the account number. Any OTHER integrity error (a duplicate
            # PPPoE username, say) is a real fault and must not be retried into oblivion. A
            # static client has no username, so only the account number can collide.
            if username is None or not Client.objects.filter(pppoe_username=username).exists():
                if attempt == ACCOUNT_NUMBER_ATTEMPTS - 1:
                    raise
                continue
            raise
    audit("pppoe_client_created", operator=operator, actor=created_by, target=client)
    _emit(operator, "subscriber.created", _client_payload(client))
    return client


# The service layer is connection-agnostic: PPPoE and static-IP clients share ALL the billing
# (invoices, suspend sweep, churn) and differ ONLY in the router verbs. These three helpers
# are the single place that dispatch — everything else in this module is identical for both.
def _push_service(adapter, client: Client) -> None:
    """Put the client's SERVICE on the router: a queue for static, a profile+secret for PPPoE."""
    if client.is_static:
        adapter.ensure_static_queue(client)
        adapter.set_static_enabled(client, True)
    else:
        adapter.ensure_pppoe_profile(client.plan)
        adapter.create_pppoe_user(client)


def _set_service_enabled(client: Client, enabled: bool) -> None:
    adapter = get_adapter(client.router)
    if client.is_static:
        adapter.set_static_enabled(client, enabled)
    else:
        adapter.set_pppoe_enabled(client, enabled)


def _remove_service(client: Client) -> None:
    adapter = get_adapter(client.router)
    if client.is_static:
        adapter.remove_static_queue(client)
    else:
        adapter.remove_pppoe_user(client)


def _sync_static(client: Client, *routers) -> None:
    """A static client changed: refresh the static allow-list on its router(s)."""
    if not client.is_static:
        return
    from apps.provisioning.enforcement import sync_static_allowlist

    for router in routers or (client.router,):
        sync_static_allowlist(router)


class BindError(Exception):
    """The device couldn't be bound (no MAC seen for the IP, or a bad MAC supplied)."""


def normalize_mac(value: str) -> str:
    """'aa-bb-cc-dd-ee-ff' / 'aabb.ccdd.eeff' / 'AABBCCDDEEFF' -> 'AA:BB:CC:DD:EE:FF'.
    Raises ValueError for anything that isn't a unicast 48-bit MAC."""
    import re

    hexes = re.sub(r"[^0-9A-Fa-f]", "", value or "")
    if len(hexes) != 12 or re.search(r"[^0-9A-Fa-f:.\-\s]", value or ""):
        raise ValueError("Enter a MAC address like AA:BB:CC:DD:EE:FF.")
    mac = ":".join(hexes[i:i + 2] for i in range(0, 12, 2)).upper()
    if int(hexes[1], 16) & 1:
        raise ValueError("That is a multicast address, not a device's MAC.")
    if mac in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
        raise ValueError("That isn't a real device MAC.")
    return mac


def bind_static_device(client: Client, *, mac: str = "", actor=None) -> str:
    """Bind a static line to a device: the MAC supplied, or (blank) the MAC the client's
    router currently sees on the client's IP. Saves it, audits it, and pushes the binding to
    the router. Returns the bound MAC."""
    if not client.is_static or not client.static_ip:
        raise BindError("Only a static-IP client can be bound to a device.")
    if mac:
        try:
            mac = normalize_mac(mac)
        except ValueError as exc:
            raise BindError(str(exc)) from exc
    else:
        mac = get_adapter(client.router).learn_mac(client.static_ip)
        if not mac:
            raise BindError(
                f"The router doesn't see any device on {client.static_ip} right now. Make sure "
                "the customer's equipment is on, then try again, or enter its MAC by hand."
            )
        mac = normalize_mac(mac)
    previous = client.static_mac
    client.static_mac = mac
    client.save(update_fields=["static_mac", "updated_at"])
    audit("static_device_bound", operator=client.operator, actor=actor, target=client,
          ip=client.static_ip, mac=mac, previous=previous)
    _sync_static(client)
    return mac


def provision_client(client: Client) -> None:
    """Push the service to the router (queue for static, profile+secret for PPPoE). Called
    after install."""
    adapter = get_adapter(client.router)
    if not client.is_static:
        # Router-wide TCP-MSS clamp: a PPPoE link's MTU (~1480) is below Ethernet's 1500, and
        # the many sites that break Path-MTU Discovery then hang or half-load. One idempotent
        # rule per router fixes it for every PPPoE client on it. Static lines run at full MTU,
        # so they don't need it. Best-effort: never fail a provisioning the ISP just asked for.
        try:
            adapter.ensure_pppoe_mss_clamp()
        except Exception:
            logger.exception("Could not ensure the MSS clamp on router %s", client.router_id)
    # The walled garden is what makes a later suspension mean "no internet" on this router.
    # Best-effort here (the hourly heal re-asserts it); never fail an install over it.
    try:
        from apps.provisioning.enforcement import ensure_suspend_enforcement

        ensure_suspend_enforcement(client.router)
    except Exception:
        logger.exception("Could not ensure the walled garden on router %s", client.router_id)
    _push_service(adapter, client)
    # PENDING_INSTALL -> ACTIVE is a first activation; CANCELLED -> ACTIVE is a win-back of a
    # churned customer (re-provisioning revives them). Both are counted, with distinct events.
    first_activation = client.status == Client.Status.PENDING_INSTALL
    reviving = client.status in (Client.Status.PENDING_INSTALL, Client.Status.CANCELLED)
    if reviving:
        if not client.installed_at:
            client.installed_at = timezone.localdate()
        _record_transition(
            client,
            event=(
                ClientLifecycleEvent.Event.ACTIVATED
                if first_activation
                else ClientLifecycleEvent.Event.REACTIVATED
            ),
            to_status=Client.Status.ACTIVE,
            extra_fields=("installed_at",),
        )
    audit("pppoe_client_provisioned", operator=client.operator, target=client)
    if client.is_static and not client.static_mac:
        # At install the technician's equipment is the device on that IP: bind to it now.
        # Best-effort: an offline CPE is bound later with "Bind device".
        try:
            bind_static_device(client)
        except Exception:
            logger.warning("Could not learn the device MAC for static client %s", client.pk)
    _sync_static(client)
    # Welcome + login details on FIRST activation only. Best-effort — a failed SMS must
    # never fail a provisioning the ISP just did.
    if first_activation:
        try:
            from apps.notifications.services import notify_pppoe_welcome

            notify_pppoe_welcome(client)
        except Exception:
            logger.exception("Could not queue the PPPoE welcome SMS for client %s", client.pk)


def suspend_client(client: Client, *, reason: str = "overdue") -> None:
    if client.status not in Client.ACTIVE_STATUSES:
        return
    _set_service_enabled(client, False)
    # Suspending kicks the live session, so they are offline NOW. If they redial into the
    # walled garden the presence sweep shows them online again within a minute.
    from .metering import mark_offline

    mark_offline(client)
    _record_transition(
        client,
        event=ClientLifecycleEvent.Event.SUSPENDED,
        to_status=Client.Status.SUSPENDED,
        reason=reason,
    )
    audit("pppoe_client_suspended", operator=client.operator, target=client, reason=reason)
    _emit(client.operator, "subscriber.paused", {**_client_payload(client), "reason": reason})
    # "Your package has expired — pay to reconnect." Best-effort.
    try:
        from apps.notifications.services import notify_pppoe_expired

        notify_pppoe_expired(client)
    except Exception:
        logger.exception("Could not queue the PPPoE expired SMS for client %s", client.pk)


def _suspended_since(client: Client):
    """When the current suspension began. status_changed_at is stamped by every transition;
    the lifecycle log is the fallback for rows that predate that column."""
    if client.status_changed_at:
        return client.status_changed_at
    return (
        ClientLifecycleEvent.objects.filter(
            client=client, event=ClientLifecycleEvent.Event.SUSPENDED
        )
        .order_by("-occurred_at")
        .values_list("occurred_at", flat=True)
        .first()
    )


def void_invoices_issued_while_suspended(client: Client, *, actor=None) -> Decimal:
    """Cancel open invoices issued AFTER the client was cut off, and give the money back to
    their balance. A suspended line has no internet, so the months it sat suspended are not
    billable: a customer who comes back in month 3 owes the invoice that got them suspended,
    not three of them. Returns the amount credited back.

    issue_due_invoices no longer bills suspended lines at all; this clears invoices raised
    before that fix (and any an ISP raised by hand during a suspension). Caller holds the
    client row (select_for_update) when a payment is in flight."""
    if client.status != Client.Status.SUSPENDED:
        return Decimal("0")
    since = _suspended_since(client)
    if since is None:
        return Decimal("0")
    stale = list(
        client.invoices.filter(status__in=Invoice.OPEN_STATUSES, issued_at__gt=since)
    )
    if not stale:
        return Decimal("0")
    refund = sum((inv.amount for inv in stale), Decimal("0"))
    with db_transaction.atomic():
        Invoice.objects.filter(pk__in=[inv.pk for inv in stale]).update(
            status=Invoice.Status.CANCELLED
        )
        client.balance = client.balance + refund
        client.save(update_fields=["balance", "updated_at"])
    audit(
        "pppoe_invoices_voided_while_suspended",
        operator=client.operator,
        actor=actor,
        target=client,
        amount=str(refund),
        invoices=[inv.number for inv in stale],
    )
    return refund


def _restart_cycle_after_suspension(client: Client) -> None:
    """A client restored after their paid period already ran out starts a fresh month TODAY.

    They paid the invoice that got them suspended, but the period on it went by while they
    were offline. Left alone, the daily invoice run would see no invoice covering this month
    and bill them again the next morning, so the payment would buy a few days at most.
    Instead the payment buys a full month from reconnection: the settled invoice is moved
    to [today, next anniversary) and the billing day follows it.

    Only applies when that invoice was settled DURING this suspension (i.e. it is the
    payment that brought them back). A line suspended by hand while fully paid up resumes
    on its existing anniversary."""
    from datetime import timedelta

    from .models import default_next_due

    today = timezone.localdate()
    since = _suspended_since(client)
    latest = (
        client.invoices.exclude(status=Invoice.Status.CANCELLED)
        .order_by("-period_start")
        .first()
    )
    if (
        since is None
        or latest is None
        or latest.status != Invoice.Status.PAID
        or latest.paid_at is None
        or latest.paid_at < since
        or latest.period_end >= today
    ):
        return
    day = min(today.day, 28)
    next_start = default_next_due(day, today)
    with db_transaction.atomic():
        # One invoice per (client, period_start), voided ones included: a void invoice that
        # happens to start today has no money on it, so it gives way.
        client.invoices.filter(
            period_start=today, status=Invoice.Status.CANCELLED
        ).exclude(pk=latest.pk).delete()
        old = (latest.period_start, latest.period_end)
        latest.period_start = today
        latest.period_end = next_start - timedelta(days=1)
        latest.save(update_fields=["period_start", "period_end"])
        client.billing_day = day
        client.next_due_date = next_start
        client.save(update_fields=["billing_day", "next_due_date", "updated_at"])
    audit(
        "pppoe_billing_cycle_restarted",
        operator=client.operator,
        target=client,
        invoice=latest.number,
        old_period=f"{old[0]}..{old[1]}",
        new_period=f"{latest.period_start}..{latest.period_end}",
    )


def restore_client(client: Client) -> None:
    if client.status != Client.Status.SUSPENDED:
        return
    _set_service_enabled(client, True)
    # Before the transition: it needs the suspension's start, which the transition overwrites.
    _restart_cycle_after_suspension(client)
    _record_transition(
        client,
        event=ClientLifecycleEvent.Event.RESTORED,
        to_status=Client.Status.ACTIVE,
    )
    audit("pppoe_client_restored", operator=client.operator, target=client)
    _emit(client.operator, "subscriber.resumed", _client_payload(client))


def cancel_client(client: Client, *, reason: str = "churned", actor=None) -> None:
    """Mark an overdue account as churned: pull its secret off the router and stop billing
    it. Only a SUSPENDED account can be cancelled — a live customer is never churned, and a
    cancel is the terminal admission that a suspended one is not coming back. Removing the
    secret is best-effort: a cancelled client must leave the books even if their router is
    unreachable at that moment."""
    if client.status != Client.Status.SUSPENDED:
        return
    try:
        _remove_service(client)
    except Exception:
        logger.exception("Could not remove the service for churned client %s", client.pk)
    _record_transition(
        client,
        event=ClientLifecycleEvent.Event.CANCELLED,
        to_status=Client.Status.CANCELLED,
        reason=reason,
        actor=actor,
    )
    audit("pppoe_client_cancelled", operator=client.operator, actor=actor,
          target=client, reason=reason)
    _emit(client.operator, "subscriber.cancelled", _client_payload(client))
    _sync_static(client)


def force_cancel_client(client: Client, *, reason: str = "operator offboarded", actor=None) -> None:
    """Terminally cancel a client REGARDLESS of its current status — the teardown used when
    the whole ISP is being offboarded.

    Unlike cancel_client (which only churns an already-SUSPENDED overdue account), this pulls
    the service off the router for ANY live or suspended client and marks it CANCELLED. An
    already-cancelled client is left alone. Router removal is best-effort: an ISP must still
    leave the books even if a router is unreachable at the moment of offboarding."""
    if client.status == Client.Status.CANCELLED:
        return
    try:
        _remove_service(client)
    except Exception:
        logger.exception("Could not remove the service for offboarded client %s", client.pk)
    _record_transition(
        client,
        event=ClientLifecycleEvent.Event.CANCELLED,
        to_status=Client.Status.CANCELLED,
        reason=reason,
        actor=actor,
    )
    audit("pppoe_client_cancelled", operator=client.operator, actor=actor,
          target=client, reason=reason)
    _sync_static(client)


#: Fields an edit may change that the ROUTER also needs to know about. Everything else
#: (name, phone, email, address, billing day, notes…) is bookkeeping the router never sees.
ROUTER_VISIBLE_FIELDS = ("plan_id", "router_id", "static_ip", "static_mac")


def update_client(client: Client, *, changes: dict, actor=None) -> Client:
    """Apply an edit AND make the router agree with it.

    The trap this closes: saving only the database leaves the MikroTik still enforcing the
    OLD plan (or still holding the secret on the OLD router), so the console and the network
    disagree and nobody can tell which is true. So:

      * plan changed      -> ensure the new profile exists, re-push the secret onto it, and
                             kick the live session so the new SPEED takes effect now (a
                             PPPoE session keeps its old queue until it redials).
      * router changed    -> MIGRATE: create the secret on the new router first, and only
                             then remove it from the old one, so a failure can never leave
                             the customer with no secret anywhere.
      * suspended client  -> stays on the suspended profile; an edit must never silently
                             reconnect someone who has not paid.

    Router work happens only when a router-visible field actually changed, and it happens
    AFTER the DB commit, so a provisioning error can't leave the record half-written. On
    such an error the DB change stands and the caller is told, rather than pretending.
    """
    old_plan_id, old_router = client.plan_id, client.router
    for field, value in changes.items():
        setattr(client, field, value)

    with db_transaction.atomic():
        client.save()

    plan_changed = "plan_id" in changes and changes["plan_id"] != old_plan_id
    router_changed = "router_id" in changes and changes["router_id"] != old_router.pk
    if not (plan_changed or router_changed or "static_ip" in changes or "static_mac" in changes):
        audit("pppoe_client_updated", operator=client.operator, actor=actor, target=client,
              fields=sorted(changes))
        return client

    client.refresh_from_db()
    if client.status not in Client.ACTIVE_STATUSES:
        # Not on any router yet (pending install) — the secret gets written at provision
        # time with whatever the record says by then. Nothing to reconcile.
        audit("pppoe_client_updated", operator=client.operator, actor=actor, target=client,
              fields=sorted(changes))
        return client

    new_adapter = get_adapter(client.router)
    # Re-push the service onto the (possibly new) router. _push_service upserts idempotently
    # — a queue for static, a profile+secret for PPPoE.
    _push_service(new_adapter, client)
    if client.status == Client.Status.SUSPENDED:
        # _push_service enables the ACTIVE service; a suspended client must stay walled off.
        _set_service_enabled(client, False)

    if router_changed:
        # Only now that the NEW router holds the service is it safe to drop the old one —
        # and a failure there must not fail the edit: the client is already served.
        try:
            if client.is_static:
                get_adapter(old_router).remove_static_queue(client)
            else:
                get_adapter(old_router).remove_pppoe_user(client)
        except Exception:
            logger.exception(
                "Client %s moved to router %s but the old service could not be removed from %s",
                client.pk, client.router_id, old_router.pk,
            )
    elif plan_changed and client.status == Client.Status.ACTIVE and not client.is_static:
        # A live PPPoE session keeps its old queue until it redials, so the customer would
        # not see their new speed. Bounce it: they reconnect within seconds, at the new rate.
        # (A static /queue/simple applies the new limit immediately — nothing to bounce.)
        try:
            new_adapter.kick_pppoe_session(client)
        except Exception:
            logger.exception("Could not bounce %s onto its new plan", client.pppoe_username)

    audit("pppoe_client_updated", operator=client.operator, actor=actor, target=client,
          fields=sorted(changes), plan_changed=plan_changed, router_changed=router_changed)
    _emit(client.operator, "subscriber.updated", _client_payload(client))
    # A new IP, or a move between routers, changes who may use which static subnet.
    _sync_static(client, *({client.router, old_router} if router_changed else {client.router}))
    return client


def reset_pppoe_password(client: Client, *, password: str = "", actor=None) -> str:
    """Set a new PPPoE password — the one supplied, or a freshly generated strong one — and
    push it to the router live. Returns the new password so the ISP can hand it to the
    installer. Only touches the router if the secret should already exist there; a client
    that isn't installed yet just gets the new password stored, to be written at provision.
    """
    new_password = password or _pppoe_password()
    client.pppoe_password = new_password
    client.save(update_fields=["pppoe_password", "updated_at"])
    if client.status in Client.ACTIVE_STATUSES:  # ACTIVE or SUSPENDED — secret is on the box
        adapter = get_adapter(client.router)
        adapter.create_pppoe_user(client)  # idempotent: patches the secret's password
        # create_pppoe_user rewrites the ACTIVE plan profile; a suspended client must stay
        # on the suspended profile, so re-apply it.
        if client.status == Client.Status.SUSPENDED:
            adapter.set_pppoe_enabled(client, False)
    audit("pppoe_password_reset", operator=client.operator, actor=actor, target=client)
    return new_password


def delete_client(client: Client, *, actor=None) -> None:
    """Remove the client's secret (and kick any live session) from the router, THEN delete
    the record — so no orphaned /ppp/secret is left behind. If the router can't be reached
    the removal raises and the record is kept, so a secret is never orphaned silently."""
    # A static client has no secret: its service is a queue, and its IP must stay walled
    # (the CPE still holds it). remove_pppoe_user would have left both behind.
    _remove_service(client)
    router = client.router
    audit(
        "pppoe_client_deleted", operator=client.operator, actor=actor, target=client,
        account_number=client.account_number, pppoe_username=client.pppoe_username,
    )
    _emit(client.operator, "subscriber.deleted", _client_payload(client))
    is_static = client.is_static
    client.delete()
    if is_static:
        from apps.provisioning.enforcement import sync_static_allowlist

        sync_static_allowlist(router)


# ---- invoicing (anniversary) ----------------------------------------------


def _invoice_number(operator, period_start) -> str:
    from .models import PppoeSettings

    row = PppoeSettings.objects.filter(operator=operator).first()
    prefix = (row.invoice_prefix if row and row.invoice_prefix else "INV").strip() or "INV"
    return f"{prefix}-{operator.id}-{period_start:%Y%m}-{secrets.randbelow(10000):04d}"


def issue_invoice(client: Client, period_start, *, grace_days: int = 3) -> Invoice | None:
    """Create this month's invoice for a client (idempotent per period). Reduces
    the client's running balance; due date = period start + grace."""
    start, end = month_period(period_start)
    existing = Invoice.objects.filter(client=client, period_start=start).first()
    if existing:
        return existing
    from datetime import timedelta

    with db_transaction.atomic():
        invoice = Invoice.objects.create(
            operator=client.operator,
            client=client,
            number=_invoice_number(client.operator, start),
            period_start=start,
            period_end=end,
            amount=client.plan.price,
            due_date=start + timedelta(days=grace_days),
        )
        client.balance = client.balance - client.plan.price
        client.next_due_date = invoice.due_date
        client.save(update_fields=["balance", "next_due_date", "updated_at"])
    audit(
        "pppoe_invoice_issued",
        operator=client.operator,
        target=invoice,
        amount=str(invoice.amount),
    )
    return invoice


def sync_next_due_date(client: Client) -> None:
    """Point next_due_date at what the client actually owes next.

    Issuing an invoice sets it to that invoice's due date, but paying used to leave it
    there: a paid-up client kept showing (and being SMS-reminded about) the deadline of the
    bill they had just paid. Now: an open invoice -> the oldest one's due date; all paid ->
    the day the next period starts (the day after the last paid period ends)."""
    oldest_open = (
        client.invoices.filter(status__in=Invoice.OPEN_STATUSES).order_by("period_start").first()
    )
    if oldest_open is not None:
        due = oldest_open.due_date
    else:
        last = (
            client.invoices.exclude(status=Invoice.Status.CANCELLED)
            .order_by("-period_end")
            .first()
        )
        if last is None:
            return
        due = last.period_end + timedelta(days=1)
    if client.next_due_date != due:
        client.next_due_date = due
        client.save(update_fields=["next_due_date", "updated_at"])


def settle_open_invoices(client: Client) -> list[Invoice]:
    """Mark open invoices PAID, oldest first, as far as the money on account covers them,
    then point next_due_date at what is owed next. Returns the invoices it settled."""
    open_invoices = list(
        client.invoices.filter(status__in=Invoice.OPEN_STATUSES).order_by("period_start")
    )
    # Every open invoice already came off the balance when it was issued, so the money
    # available to settle them is the balance plus what they add up to. Paying one month of
    # two owed clears the OLDER one, instead of leaving both open until the whole debt goes.
    available = client.balance + sum((i.amount for i in open_invoices), Decimal("0"))
    settled = []
    for invoice in open_invoices:
        if available < invoice.amount:
            break
        available -= invoice.amount
        invoice.status = Invoice.Status.PAID
        invoice.paid_at = timezone.now()
        invoice.save(update_fields=["status", "paid_at"])
        settled.append(invoice)
    sync_next_due_date(client)
    return settled


def apply_payment_to_invoices(client: Client, *, restore: bool = True) -> None:
    """After a payment credits the client's balance, settle open invoices oldest
    first while the balance covers them, and (unless restore=False) restore service if it
    was suspended."""
    # Months spent suspended are not billable: drop those invoices before settling, so the
    # payment clears the bill that got them cut off instead of paying for dead months.
    void_invoices_issued_while_suspended(client)
    settle_open_invoices(client)
    # Fully settled (no debt) -> restore, but only a line that was suspended FOR NOT
    # PAYING. A line the ISP suspended by hand (abuse, a dispute) stays off until they lift
    # it: a payment must never silently overrule that decision.
    if restore and _owed_restore(client):
        restore_client(client)


def _owed_restore(client: Client) -> bool:
    """Suspended, paid up, and suspended for being overdue (not by hand)."""
    if client.status != Client.Status.SUSPENDED or client.balance < 0:
        return False
    last = (
        ClientLifecycleEvent.objects.filter(
            client=client, event=ClientLifecycleEvent.Event.SUSPENDED
        )
        .order_by("-occurred_at")
        .values_list("reason", flat=True)
        .first()
    )
    return last != "manual"


def restore_if_owed(client: Client) -> None:
    """After a payment has COMMITTED: put the line back on if it was suspended for not
    paying and is now paid up. Best-effort; the enforcement reconciler retries a router that
    can't be reached. Never call this inside the transaction that banks the money: a router
    switched on for a payment that then rolls back is free internet."""
    client = Client.objects.select_related("router", "plan", "operator").get(pk=client.pk)
    if not _owed_restore(client):
        return
    try:
        restore_client(client)
    except Exception:
        logger.warning(
            "Client %s paid but the router could not be reached to restore them; "
            "the enforcement reconciler will retry", client.pk,
        )


def record_client_payment(
    client: Client, amount: Decimal, *, source: str, memo: str = "", restore: bool = True,
    c2b_payment=None,
) -> None:
    """Credit a client's account balance and settle invoices. Also credits the
    ISP's wallet (money is held centrally by the platform).

    restore=False is for callers that bank the payment inside a LARGER transaction (the
    C2B record + this credit must commit together): they call restore_if_owed() themselves
    once that transaction has committed."""
    from apps.billing.services import credit_pppoe_payment

    if amount <= 0:
        # Money only ever flows IN through here. A zero/negative "payment" (a malformed or
        # forged confirmation) would otherwise quietly rewrite a customer's balance.
        raise ValueError(f"Refusing a non-positive payment of {amount} for {client.pk}")
    with db_transaction.atomic():
        client = Client.objects.select_for_update().get(pk=client.pk)
        client.balance = client.balance + amount
        client.save(update_fields=["balance", "updated_at"])
        credit_pppoe_payment(
            client.operator, amount, memo=memo or f"PPPoE {client.account_number}",
            c2b_payment=c2b_payment,
        )
        # The money is banked FIRST and on its own. Restoring needs the router, and if the
        # router is unreachable that must not roll the payment back: the C2B confirmation is
        # already recorded (and replays are ignored), so a rolled-back credit was a customer
        # who paid, stayed cut off, and had no record of it. The restore is attempted right
        # after; if it fails, the enforcement reconciler retries it every few minutes.
        apply_payment_to_invoices(client, restore=False)
    if restore:
        restore_if_owed(client)
    audit("pppoe_payment_recorded", operator=client.operator, target=client,
          amount=str(amount), source=source)
    _emit(client.operator, "payment.received",
          {**_client_payload(client), "amount": str(amount), "source": source})


def record_offsystem_payment(
    client: Client, amount: Decimal, *, method: str, note: str = "", actor=None
):
    """Record a payment the ISP collected OUTSIDE the platform — cash, M-Pesa to their own
    number, a bank transfer.

    It settles the client's bill and restores their service exactly like a paybill payment,
    and it counts as the ISP's revenue (a MATCHED C2BPayment, which the revenue report reads).
    But the platform never held this money, so — unlike a paybill payment — it is NOT credited
    to the ISP's withdrawable wallet and bears NO platform collection cost. The ISP already has
    the cash in hand; crediting the wallet would make the platform owe money it never received.

    Deliberately exempt from the can-transact gate: this is the ISP's own money, not ours, so a
    not-yet-cleared operator can still reconcile a customer who paid them directly. Everything —
    the payment record, the balance, the invoice settlement, the restore — commits atomically,
    so a router that can't be reached rolls the whole thing back rather than banking a half-
    applied payment."""
    import uuid

    from apps.payments.models import C2BPayment

    with db_transaction.atomic():
        client = Client.objects.select_for_update().get(pk=client.pk)
        payment = C2BPayment.objects.create(
            trans_id=f"OFF-{uuid.uuid4().hex[:20]}",
            bill_ref=client.account_number,
            amount=amount,
            first_name=(client.full_name or "")[:60],
            operator=client.operator,
            client=client,
            status=C2BPayment.Status.MATCHED,
            method=method,
            note=note[:200],
            recorded_by=actor,
            platform_cost=Decimal("0"),
        )
        client.balance = client.balance + amount
        client.save(update_fields=["balance", "updated_at"])
        # Settles open invoices oldest-first and restores service if the debt is cleared.
        # NOTE: no credit_pppoe_payment — the wallet must not move for money we never held.
        apply_payment_to_invoices(client)
    audit("pppoe_offsystem_payment", operator=client.operator, actor=actor, target=client,
          amount=str(amount), method=method)
    _emit(client.operator, "payment.received",
          {**_client_payload(client), "amount": str(amount), "source": f"offsystem:{method}"})
    return payment
