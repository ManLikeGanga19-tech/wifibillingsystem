"""Payouts that send themselves: Daraja B2C (to a phone) and B2B (to a paybill).

Money already LEFT the ISP's wallet when they asked for it (request_payout debits it).
This module only decides when the matching transfer goes out, and records what Safaricom
says happened. The rules, in the order they bite:

**Nothing is ever sent twice by a machine.** A payout moves REQUESTED -> SENDING under a
row lock BEFORE we call Safaricom, so two workers (or a worker and the owner's button)
cannot both send it. Once SENDING, only three things move it on:
  * Safaricom's result callback, matched on OUR id for that send;
  * Safaricom refusing the request outright (it answered "no": nothing left);
  * the platform owner, with the statement in front of them.
A timeout or a 5xx is NOT a refusal. We cannot know whether money left, so the payout
stays SENDING and waits for the result, the statement, or a human. Guessing "it failed"
and re-sending is how a platform pays twice.

**A failed send is never retried automatically.** After any failure the payout goes back
to the queue with the reason, and only the owner's explicit Send moves it again. A forged
"failed" callback therefore cannot trigger a second payment.

**Only CONFIRMED destinations are automatic.** The first payout to a new (or changed)
destination carries a code the ISP reads back off their statement; an M-Pesa B2C transfer
cannot carry that code, and that payout is exactly the one an account takeover would
produce. It is paid by hand, as before. Everything after it can be automatic.

**Every guard is re-checked at the moment of sending**, not only when the ISP asked:
a statement mismatch (reconciliation), an offboarding, or the destination changing in
between all stop the send.

**A forged "paid" cannot create money.** It would mark a payout paid that never left, the
ISP would complain, and statement reconciliation flags a paid payout that is missing from
the M-Pesa statement. The money stays in our account.

Bank payouts stay manual until the I&M Host-to-Host integration lands.
"""

import logging
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import transaction as db_transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.services import audit

from .models import Payout, PayoutAutomation
from .services import (
    PayoutReferenceError,
    WalletError,
    normalize_payout_reference,
)

logger = logging.getLogger(__name__)

AUTOMATIC_METHODS = (Payout.Method.MPESA, Payout.Method.PAYBILL)


class DispatchError(WalletError):
    """Why this payout cannot be sent right now. Safe to show the platform owner."""


def b2c_configured() -> bool:
    return bool(
        getattr(settings, "DARAJA_INITIATOR_NAME", "")
        and getattr(settings, "DARAJA_SECURITY_CREDENTIAL", "")
        and settings.DARAJA_CONSUMER_KEY
        and settings.DARAJA_CONSUMER_SECRET
    )


def _callback(path: str) -> str:
    return f"{settings.DARAJA_CALLBACK_BASE_URL.rstrip('/')}{path}"


def auto_sent_today() -> Decimal:
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    total = Payout.objects.filter(
        dispatched_at__gte=start,
        dispatched_by__isnull=True,
        status__in=(Payout.Status.SENDING, Payout.Status.PAID),
    ).aggregate(t=Sum("amount"))["t"]
    return total or Decimal("0")


def send_blockers(payout: Payout) -> list[str]:
    """Reasons NO ONE may send this payout through M-Pesa right now, the owner included."""
    from apps.core.offboarding import current_offboarding
    from apps.reconciliation.engine import blocking_flags

    op = payout.operator
    reasons = []
    if payout.status != Payout.Status.REQUESTED:
        reasons.append(f"Payout is {payout.get_status_display().lower()}, not waiting to be sent.")
        return reasons
    if getattr(op, "is_demo", False):
        reasons.append("Demo tenant: its money is not real.")
    if payout.method not in AUTOMATIC_METHODS:
        reasons.append("Bank payouts are paid by hand until the I&M bank link is live.")
    if payout.confirmation_code and not payout.confirmed_at:
        reasons.append(
            "First payout to this destination: pay it by hand so the confirmation code "
            "travels with it."
        )
    if payout.net_amount != payout.net_amount.to_integral_value():
        reasons.append("M-Pesa only moves whole shillings; pay this one by hand.")
    if payout.net_amount <= 0:
        reasons.append("Nothing left to send after the transfer cost.")
    if not b2c_configured():
        reasons.append("M-Pesa payouts are not configured on the server yet.")
    if blocking_flags(op).exists():
        reasons.append("A statement mismatch on this ISP is unresolved.")
    if current_offboarding(op) is not None:
        reasons.append("This ISP is being offboarded; its balance is settled at closure.")
    # The destination must still be the one they CONFIRMED. If the account changed after
    # the request, the new one is unproven; the old one may no longer be theirs.
    if not op.settlement_verified_at:
        reasons.append("The ISP's payout destination is not confirmed.")
    elif payout.method != op.settlement_method or payout.destination != _current_destination(op):
        reasons.append("The ISP changed their payout account after asking; pay by hand.")
    return reasons


def _current_destination(op) -> str:
    probe = Payout(
        method=op.settlement_method,
        phone=op.payout_phone,
        paybill=op.settlement_paybill,
        paybill_account=op.settlement_paybill_account,
        bank_name=op.payout_bank_name,
        bank_account_number=op.payout_bank_account_number,
        bank_account_name=op.payout_bank_account_name,
    )
    return probe.destination


def auto_blockers(payout: Payout, automation: PayoutAutomation | None = None) -> list[str]:
    """Everything stopping this payout from going out WITHOUT a click."""
    automation = automation or PayoutAutomation.current()
    reasons = send_blockers(payout)
    if not automation.auto_send:
        reasons.append("Automatic payouts are switched off.")
    if payout.dispatch_attempts:
        reasons.append("A previous send failed; the owner must check it and press Send.")
    if payout.amount > automation.max_auto_amount:
        reasons.append(f"Above the KSh {automation.max_auto_amount} automatic limit.")
    elif auto_sent_today() + payout.amount > automation.daily_auto_limit:
        reasons.append("Today's automatic payout limit is reached.")
    return reasons


def send_payout(payout_id: int, *, by=None) -> Payout:
    """Hand a payout to Safaricom. `by=None` is the automatic path (all auto rules apply);
    `by=<owner>` is the owner pressing Send (the auto switch and limits don't apply, every
    safety rule still does)."""
    from apps.payments.daraja import DarajaClient, DarajaRejected

    automation = PayoutAutomation.current()
    with db_transaction.atomic():
        payout = Payout.objects.select_for_update().select_related("operator").get(pk=payout_id)
        reasons = auto_blockers(payout, automation) if by is None else send_blockers(payout)
        if reasons:
            raise DispatchError(reasons[0])
        payout.status = Payout.Status.SENDING
        payout.dispatch_id = uuid.uuid4().hex
        payout.dispatched_at = timezone.now()
        payout.dispatched_by = by
        payout.dispatch_attempts += 1
        payout.dispatch_error = ""
        payout.conversation_id = ""
        payout.save(update_fields=[
            "status", "dispatch_id", "dispatched_at", "dispatched_by", "dispatch_attempts",
            "dispatch_error", "conversation_id", "updated_at",
        ])
    # Committed as SENDING before any network call: from here a crash leaves the payout
    # marked "may have gone", never "free to send again".
    dispatch_id = payout.dispatch_id
    token = settings.DARAJA_CALLBACK_TOKEN
    kwargs = dict(
        originator_id=dispatch_id,
        amount=int(payout.net_amount),
        result_url=_callback(f"/api/v1/billing/payouts/result/{token}/"),
        timeout_url=_callback(f"/api/v1/billing/payouts/timeout/{token}/"),
        remarks=f"WIFI.OS payout {payout.pk}",
    )
    try:
        client = DarajaClient.for_platform()
        if payout.method == Payout.Method.PAYBILL:
            resp = client.b2b_paybill(
                paybill=payout.paybill, account=payout.paybill_account, **kwargs
            )
        else:
            resp = client.b2c_payment(phone=payout.phone, **kwargs)
    except DarajaRejected as exc:
        return _back_to_queue(payout.pk, dispatch_id, f"Safaricom refused: {exc}", by=by)
    except Exception as exc:  # timeout, 5xx, network: we do NOT know whether it left
        logger.error("payout %s: no clear answer from Safaricom: %s", payout.pk, exc)
        Payout.objects.filter(pk=payout.pk, dispatch_id=dispatch_id).update(
            dispatch_error=(
                "No clear answer from Safaricom. It may have been sent: wait for the result "
                "or check the M-Pesa statement before doing anything."
            ),
            updated_at=timezone.now(),
        )
        audit("payout_send_uncertain", operator=payout.operator, actor=by, target=payout,
              error=str(exc)[:200])
        payout.refresh_from_db()
        return payout

    Payout.objects.filter(pk=payout.pk, dispatch_id=dispatch_id).update(
        conversation_id=str(resp.get("ConversationID", ""))[:100], updated_at=timezone.now()
    )
    audit("payout_sent", operator=payout.operator, actor=by, target=payout,
          automatic=by is None, amount=str(payout.amount), net=str(payout.net_amount),
          method=payout.method, dispatch_id=dispatch_id)
    payout.refresh_from_db()
    return payout


def _back_to_queue(payout_id: int, dispatch_id: str, reason: str, *, by=None) -> Payout:
    """Safaricom definitely did not send it. Back to the queue, never retried by itself."""
    with db_transaction.atomic():
        payout = Payout.objects.select_for_update().get(pk=payout_id)
        if payout.status != Payout.Status.SENDING or payout.dispatch_id != dispatch_id:
            return payout
        payout.status = Payout.Status.REQUESTED
        payout.dispatch_error = reason[:255]
        payout.save(update_fields=["status", "dispatch_error", "updated_at"])
    logger.warning("payout %s not sent: %s", payout_id, reason)
    audit("payout_send_failed", operator=payout.operator, actor=by, target=payout,
          reason=reason[:200])
    return payout


def _result_params(result: dict) -> dict:
    items = ((result.get("ResultParameters") or {}).get("ResultParameter")) or []
    if isinstance(items, dict):
        items = [items]
    return {str(i.get("Key", "")): i.get("Value") for i in items if isinstance(i, dict)}


def apply_payout_result(payload: dict) -> str:
    """Safaricom's answer to a B2C/B2B send. Returns paid / failed / mismatch / ignored.

    Idempotent: the answer only applies to a payout still SENDING under that exact id, so a
    replayed or late callback changes nothing."""
    result = (payload or {}).get("Result") or {}
    dispatch_id = str(result.get("OriginatorConversationID") or "")
    if not dispatch_id:
        return "ignored"
    code = str(result.get("ResultCode", ""))
    desc = str(result.get("ResultDesc") or "")[:200]

    if code != "0":
        payout = Payout.objects.filter(dispatch_id=dispatch_id).first()
        if payout is None:
            return "ignored"
        before = payout.status
        payout = _back_to_queue(payout.pk, dispatch_id, f"Safaricom: {desc or code}")
        return "failed" if before == Payout.Status.SENDING else "ignored"

    params = _result_params(result)
    receipt = str(result.get("TransactionID") or params.get("TransactionReceipt") or "")
    raw_amount = params.get("TransactionAmount", params.get("Amount"))
    with db_transaction.atomic():
        payout = (
            Payout.objects.select_for_update().select_related("operator")
            .filter(dispatch_id=dispatch_id).first()
        )
        if payout is None or payout.status != Payout.Status.SENDING:
            return "ignored"
        try:
            sent = Decimal(str(raw_amount)) if raw_amount is not None else None
            ref = normalize_payout_reference(receipt, payout.method)
            if Payout.objects.filter(mpesa_reference=ref).exclude(pk=payout.pk).exists():
                raise PayoutReferenceError(f"{ref} is already recorded on another payout.")
        except Exception as exc:
            payout.dispatch_error = (
                f"Result could not be applied ({exc}); check the statement."
            )[:255]
            payout.save(update_fields=["dispatch_error", "updated_at"])
            logger.error("payout %s: bad result %s", payout.pk, exc)
            return "mismatch"
        if sent is not None and sent != payout.net_amount:
            # Money left, but not the amount we meant. Never paper over that: keep it open
            # with the receipt noted, for the owner to settle against the statement.
            payout.dispatch_error = (
                f"Safaricom reports KSh {sent} sent ({ref}); expected KSh {payout.net_amount}."
            )[:255]
            payout.save(update_fields=["dispatch_error", "updated_at"])
            logger.error("PAYOUT AMOUNT MISMATCH: payout %s %s", payout.pk, payout.dispatch_error)
            audit("payout_result_mismatch", operator=payout.operator, target=payout,
                  sent=str(sent), expected=str(payout.net_amount), ref=ref)
            return "mismatch"
        payout.status = Payout.Status.PAID
        payout.processed_at = timezone.now()
        payout.processed_by = payout.dispatched_by
        payout.mpesa_reference = ref
        payout.dispatch_error = ""
        payout.save(update_fields=[
            "status", "processed_at", "processed_by", "mpesa_reference", "dispatch_error",
            "updated_at",
        ])
    audit("payout_paid", operator=payout.operator, target=payout, ref=ref,
          amount=str(payout.amount), net=str(payout.net_amount), via="daraja")
    return "paid"


def return_to_queue(payout: Payout, *, by, note: str) -> Payout:
    """The owner checked the statement: a SENDING payout did NOT leave. Back to the queue."""
    if not (note or "").strip():
        raise WalletError("Say what you checked: a note is required.")
    with db_transaction.atomic():
        locked = Payout.objects.select_for_update().get(pk=payout.pk)
        if locked.status != Payout.Status.SENDING:
            raise WalletError(f"Payout is {locked.status}, not sending.")
        locked.status = Payout.Status.REQUESTED
        locked.dispatch_error = f"Returned by owner: {note}"[:255]
        locked.save(update_fields=["status", "dispatch_error", "updated_at"])
    audit("payout_returned_to_queue", operator=locked.operator, actor=by, target=locked,
          note=note[:200], dispatch_id=locked.dispatch_id)
    return locked


def dispatch_eligible() -> int:
    """The sweep: send every payout that may go out automatically. Returns how many went."""
    automation = PayoutAutomation.current()
    if not automation.auto_send or not b2c_configured():
        return 0
    sent = 0
    for pk in Payout.objects.filter(
        status=Payout.Status.REQUESTED, method__in=AUTOMATIC_METHODS, dispatch_attempts=0,
    ).order_by("created_at").values_list("pk", flat=True)[:50]:
        try:
            p = send_payout(pk)
        except DispatchError:
            continue
        if p.status == Payout.Status.SENDING:
            sent += 1
    return sent
