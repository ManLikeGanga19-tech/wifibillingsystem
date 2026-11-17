"""Make every router enforce exactly what has been paid for.

The database is the record of who has paid; the ROUTER is what actually lets traffic through.
When they disagree, a customer either browses for free or stays cut off after paying, and both
happen the same way: a router call that failed at the wrong moment and was never retried. An
expiry that hit an offline router, a suspension that ran during an outage, a restore that
couldn't reach the box.

This module closes that gap from two directions:

* ``ensure_suspend_enforcement`` builds (and repairs) the walled garden on the router. Without
  it, a suspension only moves a PPPoE line onto a slower profile, or puts a static IP in an
  address-list nothing reads, and the customer keeps browsing.
* ``reconcile_router`` compares the router with the database and fixes any drift, in BOTH
  directions: it pulls access nobody has paid for, and it retries restoring access somebody has.

Everything here is idempotent and per-router best-effort: one unreachable router never stops the
others, and running it twice changes nothing the second time.
"""

import logging
import re

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.core.services import audit

from .adapters import get_adapter
from .adapters.mikrotik import SUSPENDED_PROFILE

logger = logging.getLogger(__name__)

#: Our hotspot users carry this comment (see MikroTikRestAdapter.activate_user).
SESSION_COMMENT = re.compile(r"^wifi\.os session #(\d+)$")


def _host_only(url: str) -> str:
    return url.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0]


def suspend_targets(router) -> tuple[list[str], str]:
    """The hosts a suspended customer of this router may still reach, and where their plain
    HTTP browsing is sent: their ISP's portal (which serves the pay page and its API, same
    origin) and the platform API."""
    from apps.core.domains import portal_url_for

    portal = portal_url_for(router.operator)
    hosts = []
    for url in (portal, settings.DARAJA_CALLBACK_BASE_URL):
        host = _host_only(url or "")
        if host and host not in hosts and "." in host:
            hosts.append(host)
    return hosts, f"{portal.rstrip('/')}/suspended?router={router.id}"


def ensure_portal_reachable(router):
    """Open the hotspot walled garden (HTTP and HTTPS) for this router's portal + API hosts,
    so a phone that hasn't paid can load the payment page. Raises if unreachable."""
    hosts, _ = suspend_targets(router)
    return get_adapter(router).ensure_portal_reachable(hosts)


def static_allowlist_targets(router) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """(declared static subnets, unbound IPs allowed, (ip, mac) bindings) for this router.

    Only provisioned static clients of THIS router count (active or suspended; pending
    installs aren't on the router yet, cancelled ones must not be let back through). The
    query is keyed on the router itself, which belongs to exactly one ISP, so one ISP's
    clients can never open another ISP's router.
    """
    from apps.pppoe.models import Client

    subnets = [str(n) for n in router.static_networks]
    if not subnets:
        return [], [], []
    rows = (
        Client.objects.filter(
            router=router,
            operator_id=router.operator_id,  # belt and braces: never another ISP's client
            connection_type=Client.Connection.STATIC,
            status__in=Client.ACTIVE_STATUSES,
        )
        .exclude(static_ip__isnull=True)
        .values_list("static_ip", "static_mac")
    )
    bindings = sorted({(ip, mac.upper()) for ip, mac in rows if mac})
    bound = {ip for ip, _ in bindings}
    unbound = sorted({ip for ip, mac in rows if not mac and ip not in bound})
    return subnets, unbound, bindings


def ensure_static_allowlist(router):
    """Push this router's static allow-list (or switch it off if no subnets are declared)."""
    subnets, ips, bindings = static_allowlist_targets(router)
    return get_adapter(router).ensure_static_allowlist(
        subnets=subnets, allowed_ips=ips, bindings=bindings
    )


def sync_static_allowlist(router) -> None:
    """Best-effort push after a static client changes. The 10-minute reconciler retries if
    the router can't be reached now, so a client edit never fails over it."""
    if router is None or not router.static_networks:
        return
    try:
        ensure_static_allowlist(router)
    except Exception:
        logger.warning("static allow-list sync failed on router %s; will retry", router.pk)


def ensure_suspend_enforcement(router):
    """Build/repair this router's walled garden. Raises ProvisioningError if unreachable."""
    hosts, redirect = suspend_targets(router)
    return get_adapter(router).ensure_suspend_enforcement(pay_hosts=hosts, redirect_url=redirect)


# ---- the reconciler ------------------------------------------------------------------------


def _paid_sessions(router, session_ids):
    """(id, username) of the sessions that are still entitled to be on the router.

    PENDING is kept: it is mid-provisioning (or a retry), and pulling it would race the
    activation. A held clock (ACTIVE, not started) is kept: the customer bought it and hasn't
    logged in yet. Everything else (EXPIRED, SUSPENDED, FAILED, or ACTIVE past its expiry)
    has no business on the router.
    """
    from .models import Session

    now = timezone.now()
    return set(
        Session.objects.filter(
            pk__in=session_ids, router=router, operator_id=router.operator_id
        )
        .filter(
            Q(status=Session.Status.PENDING)
            | Q(status=Session.Status.ACTIVE, clock_started=False)
            | Q(status=Session.Status.ACTIVE, expires_at__gt=now)
        )
        .values_list("pk", "hotspot_username")
    )


def _reconcile_hotspot(router, adapter) -> int:
    ours = {}
    for user in adapter.list_hotspot_users():
        m = SESSION_COMMENT.match(user.comment or "")
        if m:
            ours[int(m.group(1))] = user.username
    if not ours:
        return 0
    entitled = _paid_sessions(router, list(ours))
    removed = 0
    for session_id, username in ours.items():
        if (session_id, username) in entitled:
            continue
        adapter.remove_hotspot_user(username)
        removed += 1
        audit(
            "hotspot_access_revoked",
            operator=router.operator,
            target=router,
            session_id=session_id,
            username=username,
            reason="router had access the database says is not paid for",
        )
    return removed


def _reconcile_lines(router, adapter) -> dict:
    """PPPoE/static lines: re-suspend drift, pull cancelled secrets, retry owed restores."""
    from apps.pppoe.models import Client
    from apps.pppoe.services import restore_client

    out = {"resuspended": 0, "removed": 0, "restored": 0}
    clients = list(
        Client.objects.filter(
            router=router,
            operator_id=router.operator_id,  # never act on another ISP's client
            status__in=(Client.Status.SUSPENDED, Client.Status.CANCELLED),
        ).select_related("plan", "operator", "router")
    )
    if not clients:
        return out

    # Owed a restore: suspended for being overdue, but paid up since. The payment path tries to
    # restore at once; this is the retry for when the router was unreachable at that moment.
    # Only OVERDUE suspensions: a line the ISP suspended by hand stays suspended until they
    # lift it, whatever its balance.
    owed = [
        c for c in clients
        if c.status == Client.Status.SUSPENDED and c.balance >= 0 and _suspended_for_overdue(c)
    ]
    for client in owed:
        try:
            restore_client(client)
            out["restored"] += 1
        except Exception:
            logger.warning("restore retry failed for client %s; will try again", client.pk)
    owed_ids = {c.pk for c in owed}

    pppoe = [c for c in clients if not c.is_static and c.pppoe_username]
    secrets = {s.username: s for s in adapter.list_pppoe_secrets()} if pppoe else {}
    for client in pppoe:
        secret = secrets.get(client.pppoe_username)
        if secret is None:
            continue
        if client.status == Client.Status.CANCELLED:
            adapter.remove_pppoe_user(client)
            out["removed"] += 1
        elif client.pk not in owed_ids and secret.profile != SUSPENDED_PROFILE:
            adapter.set_pppoe_enabled(client, False)
            out["resuspended"] += 1

    for client in clients:
        if client.is_static and client.static_ip and client.pk not in owed_ids:
            # Idempotent and cheap when already enforced (one read). Cancelled static lines
            # stay blocked too: their CPE still holds the IP.
            adapter.set_static_enabled(client, False)

    if out["resuspended"] or out["removed"]:
        audit("pppoe_router_drift_fixed", operator=router.operator, target=router, **out)
    return out


def _suspended_for_overdue(client) -> bool:
    from apps.pppoe.models import ClientLifecycleEvent

    last = (
        ClientLifecycleEvent.objects.filter(
            client=client, event=ClientLifecycleEvent.Event.SUSPENDED
        )
        .order_by("-occurred_at")
        .values_list("reason", flat=True)
        .first()
    )
    return last == "overdue"


def reconcile_router(router) -> dict:
    """Bring one router in line with the database. Raises ProvisioningError if unreachable."""
    adapter = get_adapter(router)
    report = {"hotspot_removed": _reconcile_hotspot(router, adapter)}
    report.update(_reconcile_lines(router, adapter))
    if router.static_networks:
        # Idempotent: on a healthy router this only reads the two lists and the rules.
        ensure_static_allowlist(router)
    return report
