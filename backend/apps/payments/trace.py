"""The journey of ONE payment, end to end, read back from the records we already keep.

A customer says "I paid and nothing happened". Answering that used to mean opening the
codebase and a database shell: find the transaction, read the callback, check the ledger,
find the session, check the router, look for the SMS. This module does that walk and says,
in plain words, which step the money stopped at.

Three kinds of payment, each with its own journey:

  hotspot  a Transaction: STK prompt -> M-Pesa's answer -> wallet credit -> verified with
           the provider -> session on the router -> "you're connected" SMS
  c2b      a C2BPayment (broadband paybill, or recorded by hand): received -> matched to an
           account -> credited -> verified -> invoices settled -> line back on
  topup    a TopUp (an ISP paying US): prompt -> answer -> platform-account credit ->
           verified (till payments)

Read-only, and it crosses tenants by design: platform staff only (see the view). Nothing
here changes state; every fact comes from an existing row, so the trace can never be more
optimistic than the data.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

#: One step's state. "fail" = the money stopped here; "warn" = needs a look but is not
#: necessarily broken; "wait" = still in progress; "skip" = this step does not apply.
OK, WARN, FAIL, WAIT, SKIP = "ok", "warn", "fail", "wait", "skip"

KINDS = ("hotspot", "c2b", "topup")

#: How long a step may sit unfinished before "in progress" becomes "look at this". M-Pesa
#: prompts expire after ~1 minute and the reconcilers chase lost callbacks within a few, so
#: anything still open after this is stuck, not slow.
STALE_AFTER = timedelta(minutes=5)

#: The window after a payment in which its receipt SMS / restore / invoice settlement must
#: have happened to count as caused by it.
FOLLOW_UP_WINDOW = timedelta(hours=6)


class TraceNotFound(Exception):
    pass


@dataclass
class Step:
    key: str
    label: str
    state: str
    detail: str
    at: object = None  # datetime | None
    facts: dict = field(default_factory=dict)


def _ksh(value) -> str:
    return f"KES {Decimal(value or 0):,.2f}"


def _age(when, now) -> timedelta:
    return now - when if when else timedelta(0)


def _span(delta: timedelta) -> str:
    """A wait in words a person reads at a glance: '4 min', '3 h', '12 days'."""
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} days"


def _audit_events(pairs, *, since=None, until=None) -> list[dict]:
    """AuditLog rows for (target_type, target_id) pairs, oldest first."""
    from django.db.models import Q

    from apps.core.models import AuditLog

    q = Q()
    for target_type, target_id in pairs:
        if target_id:
            q |= Q(target_type=target_type, target_id=str(target_id))
    if not q:
        return []
    qs = AuditLog.objects.filter(q).select_related("actor")
    if since is not None:
        qs = qs.filter(created_at__gte=since)
    if until is not None:
        qs = qs.filter(created_at__lte=until)
    return [
        {
            "at": a.created_at,
            "source": "audit",
            "action": a.action,
            "actor": (a.actor.get_full_name() or str(a.actor)) if a.actor_id else "system",
            "detail": a.metadata or {},
        }
        for a in qs.order_by("created_at")[:100]
    ]


def _verdict(steps: list[Step]) -> dict:
    """The one-line answer: where did the money stop?"""
    for state, verdict in ((FAIL, "stuck"), (WARN, "attention"), (WAIT, "in_progress")):
        hit = next((s for s in steps if s.state == state), None)
        if hit is not None:
            return {"state": verdict, "step": hit.key, "headline": f"{hit.label}: {hit.detail}"}
    return {"state": "ok", "step": "", "headline": "Every step completed."}


def _payload(kind, obj, *, tenant, summary, steps, events, raw) -> dict:
    return {
        "kind": kind,
        "id": obj.pk,
        "tenant": (
            {"id": tenant.pk, "slug": tenant.slug, "name": tenant.name} if tenant else None
        ),
        "summary": summary,
        "verdict": _verdict(steps),
        "steps": [asdict(s) for s in steps],
        "events": sorted(events, key=lambda e: e["at"]),
        "raw": raw,
    }


# --- hotspot ---------------------------------------------------------------------------


def _hotspot(tx, now) -> dict:
    from apps.billing.models import LedgerEntry, Settlement
    from apps.notifications.models import Message
    from apps.payments.models import Transaction

    S = Transaction.Status
    paid = tx.status in Transaction.SUCCESS_STATUSES
    direct = tx.settlement == Settlement.DIRECT
    steps: list[Step] = []

    steps.append(Step(
        "requested", "Prompt sent", OK,
        f"{_ksh(tx.amount)} for {tx.plan.name} sent to {tx.phone}",
        at=tx.created_at,
        facts={
            "gateway": tx.gateway, "settlement": tx.settlement,
            "checkout_request_id": tx.checkout_request_id or "",
            "router": tx.router.name if tx.router_id else "",
            "mac": tx.mac_address,
        },
    ))

    # M-Pesa's answer
    code = {"result_code": tx.result_code, "result_desc": tx.result_desc,
            "reconcile_attempts": tx.reconcile_attempts}
    if tx.status == S.SUCCESS:
        steps.append(Step("answered", "M-Pesa answered", OK,
                          f"Paid, receipt {tx.mpesa_receipt or '(none given)'}",
                          at=tx.callback_received_at, facts=code))
    elif tx.status == S.RECONCILED:
        steps.append(Step(
            "answered", "M-Pesa answered", OK,
            "The callback never came; the reconciler asked M-Pesa and it confirmed payment "
            f"(after {tx.reconcile_attempts} check{'s' if tx.reconcile_attempts != 1 else ''})",
            at=tx.callback_received_at or tx.updated_at, facts=code,
        ))
    elif tx.status == S.PENDING:
        stale = _age(tx.created_at, now) > STALE_AFTER
        steps.append(Step(
            "answered", "M-Pesa answered", WARN if stale else WAIT,
            (f"No answer after {_span(_age(tx.created_at, now))}; "
             + (f"the reconciler has asked M-Pesa {tx.reconcile_attempts} time(s)"
                if tx.reconcile_attempts else "the reconciler never checked it"))
            if stale else "Waiting for the customer's PIN",
            facts=code,
        ))
    else:
        reason = tx.result_desc or ("No answer from the phone" if tx.status == S.TIMEOUT
                                    else "Failed")
        steps.append(Step("answered", "M-Pesa answered", FAIL,
                          f"{reason} (code {tx.result_code})" if tx.result_code is not None
                          else reason,
                          at=tx.callback_received_at or tx.updated_at, facts=code))

    # The ISP's wallet
    entries = list(LedgerEntry.objects.filter(transaction=tx).order_by("created_at"))
    entry_facts = {"entries": [
        {"type": e.entry_type, "amount": str(e.amount), "settlement": e.settlement,
         "verified": bool(e.verified_at)} for e in entries
    ]}
    if not paid:
        steps.append(Step("credited", "Credited to the ISP", SKIP, "Nothing was paid"))
    elif not entries:
        steps.append(Step("credited", "Credited to the ISP", FAIL,
                          "Paid, but no sale was ever recorded in the ISP's wallet",
                          facts=entry_facts))
    else:
        sale = sum((e.amount for e in entries if e.entry_type == LedgerEntry.Type.SALE),
                   Decimal(0))
        cut = -sum((e.amount for e in entries if e.entry_type == LedgerEntry.Type.COMMISSION),
                   Decimal(0))
        detail = (f"Sale {_ksh(sale)} paid straight to the ISP's own gateway; our commission "
                  "is billed on their account" if direct
                  else f"Sale {_ksh(sale)}, commission {_ksh(cut)}, ISP's share "
                       f"{_ksh(sale - cut)}")
        steps.append(Step("credited", "Credited to the ISP", OK, detail,
                          at=entries[0].created_at, facts=entry_facts))

    # Verified with the provider (money held until then)
    vfacts = {"attempts": tx.verification_attempts, "note": tx.verification_note}
    if not paid:
        steps.append(Step("verified", "Confirmed with the provider", SKIP, "Nothing was paid"))
    elif direct:
        steps.append(Step("verified", "Confirmed with the provider", SKIP,
                          "Paid to the ISP's own gateway: none of it is held by us"))
    elif tx.verified_at:
        steps.append(Step("verified", "Confirmed with the provider", OK,
                          tx.verification_note or "Confirmed; the ISP can withdraw it",
                          at=tx.verified_at, facts=vfacts))
    else:
        steps.append(Step(
            "verified", "Confirmed with the provider", WARN,
            "Not yet confirmed, so the ISP cannot withdraw it "
            f"({tx.verification_attempts} attempt(s)"
            + (f": {tx.verification_note}" if tx.verification_note else "")
            + "). Sign it off in Finance > Held if the statement shows it.",
            facts=vfacts,
        ))

    # Session on the router
    session = getattr(tx, "session", None)
    if not paid:
        steps.append(Step("session", "Connected on the router", SKIP, "Nothing was paid"))
    elif session is None:
        if tx.provision_error:
            steps.append(Step("session", "Connected on the router", FAIL,
                              f"No session could be created: {tx.provision_error}"))
        else:
            stale = _age(tx.callback_received_at or tx.updated_at, now) > STALE_AFTER
            steps.append(Step(
                "session", "Connected on the router", FAIL if stale else WAIT,
                "Paid, but no session was ever created (the provisioning job did not run)"
                if stale else "Creating the session",
            ))
    else:
        sfacts = {
            "router": session.router.name, "router_status": session.router.status,
            "username": session.hotspot_username, "mac": session.mac_address,
            "ip": session.ip_address or "", "starts_at": session.starts_at,
            "expires_at": session.expires_at, "session_status": session.status,
        }
        st = session.status
        if st == session.Status.ACTIVE:
            steps.append(Step("session", "Connected on the router", OK,
                              f"Online on {session.router.name} until "
                              f"{timezone.localtime(session.expires_at):%d %b %H:%M}",
                              at=session.starts_at, facts=sfacts))
        elif st == session.Status.EXPIRED:
            steps.append(Step("session", "Connected on the router", OK,
                              f"Was online on {session.router.name}; the package has since "
                              "expired", at=session.starts_at, facts=sfacts))
        elif st == session.Status.FAILED:
            steps.append(Step("session", "Connected on the router", FAIL,
                              f"{session.router.name} refused it: "
                              f"{session.provision_error or 'no reason recorded'}",
                              at=session.updated_at, facts=sfacts))
        elif st == session.Status.SUSPENDED:
            steps.append(Step("session", "Connected on the router", WARN,
                              "The session was suspended", at=session.updated_at,
                              facts=sfacts))
        else:  # pending
            stale = _age(session.created_at, now) > STALE_AFTER
            steps.append(Step(
                "session", "Connected on the router", FAIL if stale else WAIT,
                f"{session.router.name} has not accepted it yet"
                + (f" (router is {session.router.status})" if stale else ""),
                at=session.created_at, facts=sfacts,
            ))

    # The receipt SMS ("you're connected")
    phones = {tx.phone}
    if session is not None and session.hotspot_username.isdigit():
        phones.add(session.hotspot_username)
    msg = (
        Message.objects.filter(
            operator=tx.operator, to_phone__in=[p for p in phones if p],
            category=Message.Category.PAYMENT,
            created_at__gte=tx.created_at, created_at__lte=tx.created_at + FOLLOW_UP_WINDOW,
        ).order_by("created_at").first()
    )
    steps.append(_sms_step(msg, operator=tx.operator,
                           expected=paid and session is not None
                           and session.status in (session.Status.ACTIVE,
                                                  session.Status.EXPIRED)))

    events = _audit_events(
        [("Transaction", tx.pk), ("Session", session.pk if session else None)]
    )
    summary = {
        "amount": tx.amount, "phone": tx.phone, "status": tx.status,
        "reference": tx.mpesa_receipt or tx.checkout_request_id or "",
        "plan": tx.plan.name, "at": tx.created_at,
    }
    return _payload("hotspot", tx, tenant=tx.operator, summary=summary, steps=steps,
                    events=events, raw=tx.raw_callback)


def _sms_step(msg, *, operator, expected: bool) -> Step:
    label = "Receipt SMS"
    if msg is not None:
        facts = {"to": msg.to_phone, "status": msg.status, "error": msg.error,
                 "provider_ref": msg.provider_ref, "body": msg.body}
        if msg.status == msg.Status.SENT:
            return Step("sms", label, OK, f"Sent to {msg.to_phone}",
                        at=msg.sent_at or msg.created_at, facts=facts)
        if msg.status == msg.Status.FAILED:
            return Step("sms", label, WARN,
                        f"Failed to send to {msg.to_phone}: {msg.error or 'no reason given'}",
                        at=msg.created_at, facts=facts)
        return Step("sms", label, WAIT, f"Queued for {msg.to_phone}", at=msg.created_at,
                    facts=facts)
    if not expected:
        return Step("sms", label, SKIP, "Sent once the customer is connected")
    if not getattr(operator, "notify_customers_sms", True):
        return Step("sms", label, SKIP, "This ISP has customer SMS switched off")
    return Step("sms", label, WARN,
                "No receipt SMS was recorded (check the ISP's SMS gateway and balance)")


# --- c2b (broadband) -------------------------------------------------------------------


def _c2b(p, now) -> dict:
    from apps.billing.models import LedgerEntry
    from apps.payments.models import C2BPayment
    from apps.pppoe.models import ClientLifecycleEvent, Invoice

    S = C2BPayment.Status
    through_us = p.method == C2BPayment.Method.PAYBILL
    client = p.client
    steps: list[Step] = []

    who = f" from {p.msisdn}" if p.msisdn else ""
    steps.append(Step(
        "received", "Payment received", OK,
        f"{_ksh(p.amount)}{who}, account typed: “{p.bill_ref}”"
        if through_us else
        f"{_ksh(p.amount)} recorded by hand ({p.get_method_display()})"
        + (f" by {p.recorded_by.get_full_name() or p.recorded_by}" if p.recorded_by_id else ""),
        at=p.received_at,
        facts={"trans_id": p.trans_id, "method": p.method, "first_name": p.first_name,
               "note": p.note},
    ))

    # Matched to an account
    if p.status == S.UNMATCHED:
        steps.append(Step(
            "matched", "Matched to an account", FAIL,
            f"No account “{p.bill_ref}” on any ISP. It is waiting in Finance > Unmatched "
            "to be applied by hand" + (f" ({p.note})" if p.note else ""),
        ))
    elif p.status == S.HELD:
        steps.append(Step(
            "matched", "Matched to an account", WARN,
            f"Belongs to {client.account_number if client else '?'}, but the ISP is not "
            "cleared to transact yet: held, and released the moment they go live",
        ))
    elif client is None:
        # Marked matched with no account behind it: the status claims what the data does
        # not show. Never read that as fine — the money was applied to nobody.
        steps.append(Step(
            "matched", "Matched to an account", FAIL,
            "Marked matched, but no customer account is linked to it, so the money was "
            "never applied. The payment paths never do this, so the record itself is "
            "damaged; it is not in the Unmatched queue and needs correcting by hand",
        ))
    else:
        steps.append(Step(
            "matched", "Matched to an account", OK,
            f"{client.account_number} · {client.full_name}",
            facts={"client_id": client.pk},
        ))

    # Credited
    entries = list(LedgerEntry.objects.filter(c2b_payment=p).order_by("created_at"))
    applied = p.status == S.MATCHED and client is not None
    if not applied:
        steps.append(Step("credited", "Credited", SKIP, "Not applied to an account yet"))
    elif not through_us:
        steps.append(Step("credited", "Credited", OK,
                          f"Added to the customer's balance (money held by the ISP, not us); "
                          f"balance now {_ksh(client.balance)}"))
    elif not entries:
        steps.append(Step("credited", "Credited", FAIL,
                          "Matched, but never credited to the ISP's wallet"))
    else:
        steps.append(Step(
            "credited", "Credited", OK,
            f"{_ksh(sum((e.amount for e in entries), Decimal(0)))} to the ISP's wallet; "
            f"customer balance now {_ksh(client.balance)}",
            at=entries[0].created_at,
            facts={"entries": [{"type": e.entry_type, "amount": str(e.amount),
                                "verified": bool(e.verified_at)} for e in entries]},
        ))

    # Verified (only money that came through us is held for it)
    vfacts = {"attempts": p.verification_attempts, "note": p.verification_note}
    if not (applied and through_us):
        steps.append(Step("verified", "Confirmed with the provider", SKIP,
                          "Nothing held by us for this payment"))
    elif p.verified_at:
        steps.append(Step("verified", "Confirmed with the provider", OK,
                          p.verification_note or "Confirmed; the ISP can withdraw it",
                          at=p.verified_at, facts=vfacts))
    else:
        steps.append(Step(
            "verified", "Confirmed with the provider", WARN,
            f"Not yet confirmed, so the ISP cannot withdraw it ({p.verification_attempts} "
            "attempt(s)" + (f": {p.verification_note}" if p.verification_note else "")
            + "). Sign it off in Finance > Held if the statement shows it.",
            facts=vfacts,
        ))

    # Invoices settled
    window = (p.received_at - timedelta(minutes=1), p.received_at + FOLLOW_UP_WINDOW)
    if not applied:
        steps.append(Step("invoices", "Invoices settled", SKIP, "Not applied to an account yet"))
    else:
        settled = list(Invoice.objects.filter(client=client, paid_at__range=window)
                       .order_by("period_start"))
        if settled:
            steps.append(Step(
                "invoices", "Invoices settled", OK,
                "Settled " + ", ".join(i.number for i in settled), at=settled[0].paid_at,
                facts={"invoices": [{"number": i.number, "amount": str(i.amount)}
                                    for i in settled]},
            ))
        elif client.balance < 0:
            steps.append(Step("invoices", "Invoices settled", WARN,
                              f"Not enough to clear what they owe: still {_ksh(-client.balance)} "
                              "short"))
        else:
            steps.append(Step("invoices", "Invoices settled", OK,
                              "No open invoice; kept as credit towards the next one"))

    # The line
    if not applied:
        steps.append(Step("line", "Line on", SKIP, "Not applied to an account yet"))
    else:
        restored = (ClientLifecycleEvent.objects
                    .filter(client=client, occurred_at__range=window,
                            event__in=[ClientLifecycleEvent.Event.RESTORED,
                                       ClientLifecycleEvent.Event.REACTIVATED])
                    .order_by("occurred_at").first())
        lfacts = {"client_status": client.status,
                  "router": client.router.name if client.router_id else "",
                  "router_status": client.router.status if client.router_id else "",
                  "online": client.is_online}
        if restored is not None:
            steps.append(Step("line", "Line on", OK,
                              f"Switched back on ({restored.get_event_display()})",
                              at=restored.occurred_at, facts=lfacts))
        elif client.status == client.Status.ACTIVE:
            steps.append(Step("line", "Line on", OK, "The line was already on", facts=lfacts))
        elif client.status == client.Status.SUSPENDED:
            last = (ClientLifecycleEvent.objects
                    .filter(client=client, event=ClientLifecycleEvent.Event.SUSPENDED)
                    .order_by("-occurred_at").first())
            if last is not None and last.reason == "manual":
                steps.append(Step("line", "Line on", WARN,
                                  "Suspended by the ISP by hand; a payment never lifts that",
                                  facts=lfacts))
            elif client.balance < 0:
                steps.append(Step("line", "Line on", WARN,
                                  "Still suspended: the payment did not clear what they owe",
                                  facts=lfacts))
            else:
                steps.append(Step(
                    "line", "Line on", FAIL,
                    "Paid up but still suspended: the router has not accepted the restore "
                    f"({lfacts['router'] or 'no router'} is {lfacts['router_status'] or '?'}). "
                    "The enforcement reconciler retries every few minutes",
                    facts=lfacts,
                ))
        else:
            steps.append(Step("line", "Line on", SKIP,
                              f"The account is {client.get_status_display().lower()}",
                              facts=lfacts))

    steps.append(Step("sms", "Receipt SMS", SKIP, "Broadband payments do not send a receipt SMS"))

    events = _audit_events([("C2BPayment", p.pk)])
    if client is not None:
        events += _audit_events([("Client", client.pk)], since=window[0], until=window[1])
        events += [
            {"at": e.occurred_at, "source": "lifecycle", "action": e.event,
             "actor": (e.actor.get_full_name() or str(e.actor)) if e.actor_id else "system",
             "detail": {"from": e.from_status, "to": e.to_status, "reason": e.reason}}
            for e in ClientLifecycleEvent.objects.filter(
                client=client, occurred_at__range=window
            ).select_related("actor")
        ]
    summary = {
        "amount": p.amount, "phone": p.msisdn, "status": p.status, "reference": p.trans_id,
        "account": p.bill_ref, "at": p.received_at,
    }
    return _payload("c2b", p, tenant=p.operator, summary=summary, steps=steps,
                    events=events, raw=p.raw_payload or None)


# --- top-up (an ISP paying us) ---------------------------------------------------------


def _topup(t, now) -> dict:
    from apps.billing.models import PlatformLedgerEntry, TopUp

    S = TopUp.Status
    b2b = t.channel == TopUp.Channel.B2B
    steps: list[Step] = []

    steps.append(Step(
        "requested", "Prompt sent", OK,
        f"{_ksh(t.amount)} requested from till {t.till}" if b2b
        else f"{_ksh(t.amount)} requested from {t.phone}",
        at=t.created_at,
        facts={"channel": t.channel, "bundle": t.bundle, "credit": str(t.credit),
               "checkout_request_id": t.checkout_request_id or "",
               "request_ref_id": t.request_ref_id or ""},
    ))

    if t.status == S.SUCCESS:
        steps.append(Step("answered", "M-Pesa answered", OK,
                          f"Paid, receipt {t.mpesa_receipt or '(none given)'}",
                          at=t.callback_received_at))
    elif t.status == S.PENDING:
        stale = _age(t.created_at, now) > STALE_AFTER
        steps.append(Step("answered", "M-Pesa answered", WARN if stale else WAIT,
                          f"No answer after {_span(_age(t.created_at, now))}; checked "
                          f"{t.reconcile_attempts} time(s)" if stale
                          else "Waiting for the PIN"))
    else:
        steps.append(Step("answered", "M-Pesa answered", FAIL,
                          t.result_desc or t.get_status_display(),
                          at=t.callback_received_at or t.updated_at))

    entries = list(PlatformLedgerEntry.objects.filter(topup=t))
    if t.status != S.SUCCESS:
        steps.append(Step("credited", "Credited to the ISP's account", SKIP, "Nothing was paid"))
    elif not entries:
        steps.append(Step("credited", "Credited to the ISP's account", FAIL,
                          "Paid, but never credited to the ISP's account with us"))
    else:
        steps.append(Step(
            "credited", "Credited to the ISP's account", OK,
            f"{_ksh(sum((e.amount for e in entries), Decimal(0)))} added",
            at=entries[0].created_at,
        ))

    if t.status != S.SUCCESS:
        steps.append(Step("verified", "Confirmed with the provider", SKIP, "Nothing was paid"))
    elif not b2b:
        steps.append(Step("verified", "Confirmed with the provider", SKIP,
                          "Phone top-ups are confirmed by M-Pesa's own callback"))
    elif t.verified_at:
        steps.append(Step("verified", "Confirmed with the provider", OK,
                          t.verification_note or "Confirmed", at=t.verified_at))
    else:
        steps.append(Step("verified", "Confirmed with the provider", WARN,
                          f"Not yet confirmed ({t.verification_attempts} attempt(s)"
                          + (f": {t.verification_note}" if t.verification_note else "")
                          + "). Sign it off in Finance > Held if the statement shows it."))

    summary = {
        "amount": t.amount, "phone": t.phone or f"till {t.till}", "status": t.status,
        "reference": t.mpesa_receipt or t.checkout_request_id or t.request_ref_id or "",
        "channel": t.channel, "at": t.created_at,
    }
    return _payload("topup", t, tenant=t.operator, summary=summary, steps=steps,
                    events=_audit_events([("TopUp", t.pk)]), raw=t.raw_callback)


def trace(kind: str, pk: int, *, now=None) -> dict:
    """The journey of one payment. Raises TraceNotFound (unknown kind or id)."""
    from apps.billing.models import TopUp
    from apps.payments.models import C2BPayment, Transaction

    now = now or timezone.now()
    if kind == "hotspot":
        obj = (Transaction.objects.select_related("operator", "plan", "router")
               .filter(pk=pk).first())
        builder = _hotspot
    elif kind == "c2b":
        obj = (C2BPayment.objects
               .select_related("operator", "client__router", "recorded_by")
               .filter(pk=pk).first())
        builder = _c2b
    elif kind == "topup":
        obj = TopUp.objects.select_related("operator").filter(pk=pk).first()
        builder = _topup
    else:
        raise TraceNotFound(f"Unknown payment kind {kind!r}")
    if obj is None:
        raise TraceNotFound(f"No {kind} payment #{pk}")
    return builder(obj, now)
