"""Platform Control > Messages: did the SMS / email actually go out, and if not, whose fault?

A customer says "I paid and never got the text". An ISP says "my expiry warnings stopped".
Both used to mean opening a shell. This module answers it from the rows we already keep
(notifications.Message): what failed, what is stuck in the queue, why, and — the question
that decides who acts — whether the fault is OURS (the managed gateway / platform mailer),
the ISP's (their own gateway credentials, their prepaid balance), or the data (no number).

Read-only except `resend`, which re-queues ONE failed message (owner only, audited).
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction as db_transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from .catalog import MANAGED_SMS, lookup
from .models import Channel, Message, MessagingSettings

#: A message normally leaves within seconds. Still queued after this = the worker is down,
#: or the gateway keeps failing and the task is backing off between retries.
STUCK_MINUTES = 15
#: How far back a resend makes sense. A "you're connected" text three days late confuses a
#: customer more than it helps; past this, the ISP should contact the customer instead.
RESEND_MAX_AGE = timedelta(days=3)
WINDOWS = (1, 24, 168)

# --- why did it fail? --------------------------------------------------------------------

NO_BALANCE, GATEWAY_CREDIT, RECIPIENT, AUTH, NOT_CONNECTED, GATEWAY, OTHER = (
    "no_balance", "gateway_credit", "recipient", "auth", "not_connected", "gateway", "other",
)

CAUSES = {
    NO_BALANCE: ("Out of SMS balance",
                 "The ISP's prepaid SMS balance is empty. They must top up in Settings > "
                 "Communications; nothing is wrong with the gateway."),
    GATEWAY_CREDIT: ("Gateway account out of credit",
                     "The SMS provider's own account is empty. On the WIFI.OS managed gateway "
                     "that is OUR account: top it up now, every ISP on it is affected. On the "
                     "ISP's own provider, they top up with that provider."),
    RECIPIENT: ("Bad or missing recipient",
                "The customer record has no usable phone number or email. Fix the record; "
                "resending will fail the same way."),
    AUTH: ("Gateway rejected the login or sender ID",
           "The gateway refused the API key / password / sender ID. If the ISP uses their own "
           "gateway, their credentials are wrong or expired; on ours, check the platform keys."),
    NOT_CONNECTED: ("Channel not set up",
                    "No gateway is connected for this channel (e.g. WhatsApp off, or own SMTP "
                    "chosen with no server)."),
    GATEWAY: ("Gateway error or outage",
              "The provider answered with a server error or did not answer. Usually "
              "temporary; resend once it recovers."),
    OTHER: ("Other", "Read the error text."),
}

_RULES = [
    # Our own refusal, before any gateway is called: the ISP's prepaid balance WITH US.
    (NO_BALANCE, ("out of sms balance",)),
    # The provider's refusal: the gateway ACCOUNT is empty (ours, or the ISP's own).
    (GATEWAY_CREDIT, ("insufficientbalance", "insufficient balance", "insufficient credit",
                      "insufficient funds", "low balance", "out of credit")),
    (RECIPIENT, ("no email address", "no recipients", "invalidphonenumber",
                 "invalid phone", "invalid number", "invalid recipient", "invalid mobile",
                 "invalid email", "blacklist", "recipient")),
    (AUTH, ("http 401", "http 403", "unauthori", "authentication", "invalid api key",
            "invalid credentials", "api key", "username", "password", "senderid",
            "sender id", "auth")),
    (NOT_CONNECTED, ("not connected", "not configured", "no provider", "disabled")),
    (GATEWAY, ("http 5", "timeout", "timed out", "connection", "unreachable",
               "temporarily", "service unavailable", "smtp", "network")),
]


def classify(error: str) -> str:
    text = (error or "").lower()
    if not text:
        return OTHER
    for cause, needles in _RULES:
        if any(n in text for n in needles):
            return cause
    return OTHER


# --- whose gateway? ----------------------------------------------------------------------


def _gateways(operator_ids) -> dict[int, dict]:
    """Per operator, the gateway each channel uses NOW (not at send time — we don't record
    that), as {"sms": {"own": bool, "label": str}, "email": {...}, "whatsapp": {...}}."""
    rows = {s.operator_id: s
            for s in MessagingSettings.objects.filter(operator_id__in=operator_ids)}
    out = {}
    for oid in operator_ids:
        s = rows.get(oid)
        sms = (s.sms_provider if s else "") or MANAGED_SMS
        sms_p = lookup(Channel.SMS, sms)
        wa = s.whatsapp_provider if s else ""
        wa_p = lookup(Channel.WHATSAPP, wa) if wa else None
        own_email = bool(s and s.uses_own(Channel.EMAIL))
        out[oid] = {
            "sms": {"own": sms != MANAGED_SMS,
                    "label": "WIFI.OS managed" if sms == MANAGED_SMS
                    else (sms_p.name if sms_p else sms)},
            "email": {"own": own_email,
                      "label": f"Own SMTP ({s.smtp_host})" if own_email else "WIFI.OS mailer"},
            "whatsapp": {"own": bool(wa),
                         "label": (wa_p.name if wa_p else wa) if wa else "Not connected"},
        }
    return out


def fault_owner(cause: str, own_gateway: bool) -> str:
    """Who has to act: "platform" (us), "isp", or "data" (the customer record)."""
    if cause == NO_BALANCE:
        return "isp"
    if cause == RECIPIENT:
        return "data"
    return "isp" if own_gateway else "platform"


# --- the report --------------------------------------------------------------------------


def _rate(failed: int, sent: int) -> float | None:
    done = failed + sent
    return round(failed * 100 / done, 1) if done else None


def _stuck_q(now):
    return Q(status=Message.Status.QUEUED, created_at__lte=now - timedelta(minutes=STUCK_MINUTES))


def _row(m: Message, gw: dict, now) -> dict:
    cause = classify(m.error) if m.error else ""
    own = gw.get(m.operator_id, {}).get(m.channel, {}).get("own", False)
    blocker = resend_blocker(m, now)
    stuck = (m.status == Message.Status.QUEUED
             and m.created_at <= now - timedelta(minutes=STUCK_MINUTES))
    return {
        "id": m.id,
        "operator": {"id": m.operator_id, "slug": m.operator.slug, "name": m.operator.name},
        "channel": m.channel,
        "category": m.category,
        "campaign_id": m.campaign_id,
        "recipient": m.recipient,
        "subject": m.subject,
        "body": m.body,
        "status": m.status,
        "stuck": stuck,
        "retrying": m.status == Message.Status.QUEUED and bool(m.error),
        "error": m.error,
        "cause": cause,
        "fault": fault_owner(cause, own) if cause else "",
        "provider_ref": m.provider_ref,
        "created_at": m.created_at,
        "sent_at": m.sent_at,
        "can_resend": blocker is None,
        "resend_blocker": blocker or "",
    }


def report(*, hours: int = 24, status: str = "failed", channel: str = "", operator: str = "",
           category: str = "", cause: str = "", q: str = "", now=None) -> dict:
    now = now or timezone.now()
    hours = hours if hours in WINDOWS else 24
    since = now - timedelta(hours=hours)
    window = Message.objects.filter(created_at__gte=since)

    # Per channel.
    channels = []
    for ch in Channel.values:
        agg = window.filter(channel=ch).aggregate(
            sent=Count("id", filter=Q(status=Message.Status.SENT)),
            failed=Count("id", filter=Q(status=Message.Status.FAILED)),
            queued=Count("id", filter=Q(status=Message.Status.QUEUED)),
        )
        agg["channel"] = ch
        agg["failure_rate"] = _rate(agg["failed"], agg["sent"])
        channels.append(agg)

    # Stuck is NOT bounded by the window: a message queued two days ago and never sent is
    # exactly what we're looking for.
    stuck_qs = Message.objects.filter(_stuck_q(now))
    stuck = stuck_qs.count()
    retrying = Message.objects.filter(status=Message.Status.QUEUED).exclude(error="").count()

    failed = window.filter(status=Message.Status.FAILED)

    # Top error texts, classified.
    errors = []
    for e in (failed.values("error").annotate(count=Count("id"),
                                               operators=Count("operator", distinct=True),
                                               last_at=Max("created_at"))
              .order_by("-count")[:12]):
        errors.append({**e, "cause": classify(e["error"])})

    # Per cause (classified in Python: the rules are substring matches, not SQL).
    by_cause: dict[str, int] = {}
    for e in failed.values("error").annotate(count=Count("id")):
        c = classify(e["error"])
        by_cause[c] = by_cause.get(c, 0) + e["count"]
    causes = [{"cause": c, "label": CAUSES[c][0], "hint": CAUSES[c][1], "count": n}
              for c, n in sorted(by_cause.items(), key=lambda kv: -kv[1])]

    # Per ISP: only the ones with something wrong, worst first.
    per_op = {
        r["operator"]: r
        for r in window.values("operator").annotate(
            sent=Count("id", filter=Q(status=Message.Status.SENT)),
            failed=Count("id", filter=Q(status=Message.Status.FAILED)),
        )
    }
    for r in stuck_qs.values("operator").annotate(n=Count("id")):
        per_op.setdefault(r["operator"], {"operator": r["operator"], "sent": 0, "failed": 0})
        per_op[r["operator"]]["stuck"] = r["n"]
    bad_ids = [oid for oid, r in per_op.items() if r["failed"] or r.get("stuck")]
    gw = _gateways(bad_ids)

    from apps.billing import platform_account
    from apps.core.models import Operator

    ops = {o.id: o for o in Operator.objects.filter(id__in=bad_ids)}
    operators = []
    for oid in bad_ids:
        r = per_op[oid]
        top = (failed.filter(operator_id=oid).values("error").annotate(n=Count("id"))
               .order_by("-n").first())
        o = ops[oid]
        row = {
            "id": oid, "slug": o.slug, "name": o.name,
            "sent": r["sent"], "failed": r["failed"], "stuck": r.get("stuck", 0),
            "failure_rate": _rate(r["failed"], r["sent"]),
            "gateways": gw[oid],
            "top_error": top["error"] if top else "",
            "top_cause": classify(top["error"]) if top else "",
            # Only meaningful on our managed gateway (prepaid). On their own provider the
            # balance lives with that provider, not us.
            "sms_balance": None if gw[oid]["sms"]["own"] else str(platform_account.balance(o)),
        }
        operators.append(row)
    operators.sort(key=lambda r: (-(r["failed"] + r["stuck"]), r["slug"]))

    # The message list, filtered.
    if status == "stuck":
        msgs = Message.objects.filter(_stuck_q(now))
    elif status == "retrying":
        msgs = Message.objects.filter(status=Message.Status.QUEUED).exclude(error="")
    elif status in Message.Status.values:
        msgs = window.filter(status=status)
    else:  # "all"
        msgs = window
    if channel:
        msgs = msgs.filter(channel=channel)
    if operator:
        msgs = (msgs.filter(operator_id=int(operator)) if operator.isdigit()
                else msgs.filter(operator__slug=operator))
    if category:
        msgs = msgs.filter(category=category)
    if q:
        msgs = msgs.filter(_recipient_q(q))
    page = list(msgs.select_related("operator").order_by("-created_at")[:500])
    rows_gw = _gateways(list({m.operator_id for m in page}))
    rows = []
    for m in page:
        r = _row(m, rows_gw, now)
        if cause and r["cause"] != cause:
            continue
        rows.append(r)
        if len(rows) >= 100:
            break

    return {
        "window_hours": hours,
        "since": since,
        "stuck_minutes": STUCK_MINUTES,
        "channels": channels,
        "stuck": stuck,
        "retrying": retrying,
        "causes": causes,
        "errors": errors,
        "operators": operators,
        "messages": rows,
    }


def _recipient_q(q: str) -> Q:
    q = q.strip()
    if "@" in q:
        return Q(to_email__iexact=q)
    from apps.core.phone import InvalidPhoneError, normalize_msisdn

    try:
        return Q(to_phone=normalize_msisdn(q))
    except InvalidPhoneError:
        digits = "".join(ch for ch in q if ch.isdigit())
        return Q(to_phone__endswith=digits[-9:]) if len(digits) >= 6 else Q(pk__in=[])


# --- health ------------------------------------------------------------------------------


def health(now=None) -> dict:
    """For the System Health board: stuck queue, and OUR gateways failing in the last hour.

    ISP-side failures (their own gateway, their empty balance, their bad numbers) are not
    platform health — they show on the Messages panel, not as a red board."""
    now = now or timezone.now()
    stuck = Message.objects.filter(_stuck_q(now)).count()
    hour = Message.objects.filter(created_at__gte=now - timedelta(hours=1))
    failed = list(hour.filter(status=Message.Status.FAILED)
                  .values("operator_id", "channel", "error"))
    gw = _gateways(list({f["operator_id"] for f in failed}))
    ours = sum(
        1 for f in failed
        if fault_owner(classify(f["error"]),
                       gw[f["operator_id"]][f["channel"]]["own"]) == "platform"
    )
    sent = hour.filter(status=Message.Status.SENT).count()
    return {"stuck": stuck, "platform_failures_1h": ours, "sent_1h": sent}


# --- resend ------------------------------------------------------------------------------


def resend_blocker(m: Message, now=None) -> str | None:
    """Why this message may NOT be resent, or None if it may."""
    now = now or timezone.now()
    if m.status != Message.Status.FAILED:
        return "Only failed messages can be resent."
    if m.campaign_id:
        return "Campaign messages are not resent one by one (it would skew the campaign's counts)."
    if m.created_at < now - RESEND_MAX_AGE:
        return "Older than 3 days; a late text confuses more than it helps. Contact the customer."
    if not m.recipient:
        return "No recipient on the message."
    if classify(m.error) == RECIPIENT:
        # The message keeps its own copy of the number, so a resend fails the same way even
        # after the customer record is fixed. New messages pick up the corrected record.
        return ("The gateway rejected this number/address; a resend fails the same way. "
                "Fix the customer record — new messages will use it.")
    return None


class ResendError(ValueError):
    pass


def resend(message_id: int) -> Message:
    """Re-queue one failed message. Row-locked so two clicks cannot send it twice."""
    from .tasks import send_message

    with db_transaction.atomic():
        m = Message.objects.select_for_update().select_related("operator").get(pk=message_id)
        why = resend_blocker(m)
        if why:
            raise ResendError(why)
        m.status = Message.Status.QUEUED
        m.error = ""
        m.save(update_fields=["status", "error", "updated_at"])
        db_transaction.on_commit(lambda pk=m.pk: send_message.delay(pk))
    return m
