"""Money in is verified WITH THE PROVIDER before it becomes withdrawable.

A callback ("this payment succeeded") is a message someone sent us. It is good enough to
get a customer online at once, but not good enough to let an ISP take cash out: if the
callback URL's secret ever leaked, a forged "paid" would otherwise become real money. So
every credit waits, held, until one of these confirms it:

  * the GATEWAY ITSELF, asked by us with our own credentials (gateway.verify): Daraja's
    STK Push query for hotspot payments, Daraja's Transaction Status query for paybill
    (C2B) payments. Every gateway adapter must implement verify(); a gateway that can't
    verify can't be switched on (see gateways.base and the conformance tests);
  * or the PLATFORM OWNER, matching it to the M-Pesa/bank statement in Platform Control
    (audited, with their name and a note). This is also the fallback while the Daraja
    Transaction Status initiator isn't configured.

If the provider says a "paid" payment was NOT paid, the credit is reversed (a matching
negative SALE, so every revenue report nets to zero without special cases), the customer's
session is cut, and the platform is alerted: that is a forged callback or a reversal.

Everything here is idempotent and row-locked: verifying twice, or a verify racing a reject,
changes the books exactly once.
"""

import logging
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction as db_transaction
from django.utils import timezone

from apps.core.services import audit

from .models import C2BPayment, Transaction

logger = logging.getLogger(__name__)

#: After this many unanswered attempts a payment is flagged for a human (still held).
MAX_VERIFY_ATTEMPTS = 10


class VerificationError(Exception):
    pass


# ---- shared ledger moves -------------------------------------------------------------


def _mark_verified(entries_qs, when) -> int:
    return entries_qs.filter(verified_at__isnull=True).update(verified_at=when)


def _reverse_entries(operator, entries, *, memo: str, when):
    """Write the exact negation of each held entry (SALE stays SALE, so revenue nets to zero
    everywhere), and mark originals + reversals verified so the pair is settled."""
    from apps.billing.models import LedgerEntry

    for e in entries:
        if e.verified_at is not None:
            continue
        LedgerEntry.objects.create(
            operator=operator,
            entry_type=e.entry_type,
            amount=-e.amount,
            settlement=e.settlement,
            memo=f"Reversed: {memo}"[:200],
            verified_at=when,
        )
        e.verified_at = when
        e.save(update_fields=["verified_at", "updated_at"])


# ---- STK (hotspot) -------------------------------------------------------------------


def verify_transaction(tx_id: int) -> str:
    """Confirm one hotspot payment with its gateway. Returns verified / rejected / pending /
    skipped. Safe to call any number of times."""
    from apps.billing.models import LedgerEntry

    from .gateways import GatewayError, gateway_for_transaction

    tx = Transaction.objects.select_related("operator").get(pk=tx_id)
    if tx.verified_at or tx.status not in Transaction.SUCCESS_STATUSES:
        return "skipped"
    try:
        event = gateway_for_transaction(tx).verify(tx)
    except (GatewayError, Exception) as exc:  # the provider being down is not a verdict
        logger.info("verify %s: provider unavailable: %s", tx.pk, exc)
        event = None

    with db_transaction.atomic():
        tx = Transaction.objects.select_for_update().get(pk=tx_id)
        if tx.verified_at or tx.status not in Transaction.SUCCESS_STATUSES:
            return "skipped"
        tx.verification_attempts += 1
        now = timezone.now()

        if event is None or event.pending:
            if tx.verification_attempts >= MAX_VERIFY_ATTEMPTS:
                tx.verification_note = (
                    "Provider could not confirm this payment; check the statement."
                )
            tx.save(update_fields=["verification_attempts", "verification_note", "updated_at"])
            return "pending"

        if event.paid and (event.amount is None or Decimal(event.amount) >= tx.amount):
            # An STK push fixes the amount, so a confirmed CheckoutRequestID is a payment of
            # tx.amount. Where the gateway also reports an amount, it must cover it.
            tx.verified_at = now
            tx.verification_note = ""
            tx.save(update_fields=["verified_at", "verification_attempts",
                                   "verification_note", "updated_at"])
            _mark_verified(LedgerEntry.objects.filter(transaction=tx), now)
            audit("payment_verified", operator=tx.operator, target=tx, via=tx.gateway)
            return "verified"

        # The provider says it was NOT paid (or paid short). Undo it.
        reason = (event.description or "provider reports not paid")[:150]
        tx.status = Transaction.Status.FAILED
        tx.verification_note = f"Rejected by provider verification: {reason}"[:255]
        tx.save(update_fields=["status", "verification_attempts", "verification_note",
                               "updated_at"])
        held = list(LedgerEntry.objects.filter(transaction=tx))
        _reverse_entries(tx.operator, held, memo=f"payment {tx.pk} not confirmed by provider",
                         when=now)
        # A DIRECT sale's commission was accrued as a debt on the ISP's platform account.
        # No sale, no commission: credit it back (once; the accrual is unique per sale).
        from apps.billing.models import PlatformLedgerEntry
        from apps.billing.platform_account import grant

        accrued = PlatformLedgerEntry.objects.filter(
            transaction=tx, reason=PlatformLedgerEntry.Reason.COMMISSION
        ).first()
        if accrued is not None and not PlatformLedgerEntry.objects.filter(
            operator=tx.operator, memo__startswith=f"Reversed commission: payment {tx.pk} "
        ).exists():
            grant(tx.operator, abs(accrued.amount),
                  memo=f"Reversed commission: payment {tx.pk} not confirmed by provider")
        session = getattr(tx, "session", None)

    logger.error("PAYMENT REJECTED BY PROVIDER: tx %s (%s) %s", tx.pk, tx.operator.slug, reason)
    audit("payment_verification_failed", operator=tx.operator, target=tx,
          reason=reason, amount=str(tx.amount), gateway=tx.gateway)
    if session is not None and session.status == session.Status.ACTIVE:
        from apps.provisioning.tasks import suspend_session

        suspend_session.delay(session.pk, session.Status.SUSPENDED)
    return "rejected"


def mark_reconciled_verified(tx) -> None:
    """A payment settled BY the provider query itself (lost-callback recovery) is verified by
    construction: the provider just told us."""
    from apps.billing.models import LedgerEntry

    now = timezone.now()
    Transaction.objects.filter(pk=tx.pk, verified_at__isnull=True).update(verified_at=now)
    _mark_verified(LedgerEntry.objects.filter(transaction=tx), now)


# ---- C2B (paybill) -------------------------------------------------------------------


def _callback(path: str) -> str:
    return f"{settings.DARAJA_CALLBACK_BASE_URL.rstrip('/')}{path}"


def request_c2b_verification(payment_id: int) -> str:
    """Ask Daraja (Transaction Status) to confirm a paybill payment. The answer arrives on
    C2BStatusResultView. Returns requested / unconfigured / skipped / error."""
    from .daraja import DarajaClient, DarajaError

    payment = C2BPayment.objects.get(pk=payment_id)
    if payment.verified_at or payment.method != C2BPayment.Method.PAYBILL:
        return "skipped"
    token = settings.DARAJA_CALLBACK_TOKEN
    try:
        resp = DarajaClient.for_platform().transaction_status(
            payment.trans_id,
            result_url=_callback(f"/api/v1/payments/c2b/status-result/{token}/"),
            timeout_url=_callback(f"/api/v1/payments/c2b/status-timeout/{token}/"),
        )
    except DarajaError as exc:
        if "not configured" in str(exc):
            return "unconfigured"
        C2BPayment.objects.filter(pk=payment.pk).update(
            verification_attempts=payment.verification_attempts + 1,
            verification_note=f"Status query failed: {exc}"[:255],
        )
        return "error"
    C2BPayment.objects.filter(pk=payment.pk).update(
        status_conversation_id=str(resp.get("ConversationID", ""))[:100],
        status_requested_at=timezone.now(),
        verification_attempts=payment.verification_attempts + 1,
    )
    return "requested"


def _result_params(result: dict) -> dict:
    items = ((result.get("ResultParameters") or {}).get("ResultParameter")) or []
    if isinstance(items, dict):
        items = [items]
    return {str(i.get("Key", "")).lower(): i.get("Value") for i in items if isinstance(i, dict)}


def apply_c2b_status_result(payload: dict) -> str:
    """Daraja's answer to a Transaction Status query. Verifies ONLY on an unambiguous match:
    success code, the same receipt, the same amount, and (if stated) status Completed.
    Anything incomplete is left HELD for the platform owner, never guessed. A definite
    "no such completed transaction" flags the payment for review (it stays held)."""
    from apps.billing.models import LedgerEntry

    result = (payload or {}).get("Result") or {}
    conversation = str(result.get("ConversationID", ""))
    params = _result_params(result)
    receipt = str(params.get("receiptno") or params.get("transactionid") or "")
    payment = None
    if conversation:
        payment = C2BPayment.objects.filter(status_conversation_id=conversation).first()
    if payment is None and receipt:
        payment = C2BPayment.objects.filter(trans_id=receipt).first()
    if payment is None:
        logger.warning("C2B status result for unknown payment: %s", conversation)
        return "unknown"

    with db_transaction.atomic():
        payment = C2BPayment.objects.select_for_update().get(pk=payment.pk)
        if payment.verified_at:
            return "skipped"
        code = str(result.get("ResultCode", ""))
        try:
            amount = Decimal(str(params.get("amount")))
        except (InvalidOperation, TypeError, ValueError):
            amount = None
        status_word = str(params.get("transactionstatus") or "Completed")

        if (code == "0" and receipt == payment.trans_id and amount == payment.amount
                and status_word.lower() == "completed"):
            now = timezone.now()
            payment.verified_at = now
            payment.verification_note = ""
            payment.save(update_fields=["verified_at", "verification_note"])
            _mark_verified(LedgerEntry.objects.filter(c2b_payment=payment), now)
            outcome = "verified"
        else:
            payment.verification_note = (
                f"Provider answer did not confirm it (code {code or '?'}, receipt "
                f"{receipt or '?'}, amount {amount if amount is not None else '?'}, "
                f"status {status_word}); verify against the statement."
            )[:255]
            payment.save(update_fields=["verification_note"])
            outcome = "needs_review"
    audit("c2b_verification_result", operator=payment.operator, target=payment,
          outcome=outcome, conversation=conversation)
    if outcome == "needs_review":
        logger.error("C2B %s NOT confirmed by provider: %s", payment.trans_id,
                     payment.verification_note)
    return outcome


# ---- the platform owner, against the statement ---------------------------------------


def manually_verify(*, kind: str, pk: int, actor, note: str) -> str:
    """The platform owner confirms a held payment against the M-Pesa / bank statement.
    Audited with their name and the note; the only human path to releasing held money."""
    from apps.billing.models import LedgerEntry

    note = (note or "").strip()
    if len(note) < 4:
        raise VerificationError("Say how you verified it (e.g. 'seen on M-Pesa statement').")
    now = timezone.now()
    with db_transaction.atomic():
        if kind == "stk":
            obj = Transaction.objects.select_for_update().get(pk=pk)
            if obj.status not in Transaction.SUCCESS_STATUSES:
                raise VerificationError("Only a successful payment can be verified.")
            entries = LedgerEntry.objects.filter(transaction=obj)
        elif kind == "c2b":
            obj = C2BPayment.objects.select_for_update().get(pk=pk)
            entries = LedgerEntry.objects.filter(c2b_payment=obj)
        elif kind == "b2b":
            # An ISP's till top-up: credited to their platform account, nothing held in the
            # wallet, so there are no wallet entries to release — only the record to sign.
            from apps.billing.models import TopUp

            obj = TopUp.objects.select_for_update().get(pk=pk, channel=TopUp.Channel.B2B)
            if obj.status != TopUp.Status.SUCCESS:
                raise VerificationError("Only a paid top-up can be verified.")
            entries = LedgerEntry.objects.none()
        else:
            raise VerificationError("Unknown payment kind.")
        if obj.verified_at:
            return "already"
        obj.verified_at = now
        obj.verification_note = f"Verified by {actor}: {note}"[:255]
        fields = ["verified_at", "verification_note"]
        if kind == "b2b":
            fields.append("updated_at")
        obj.save(update_fields=fields)
        _mark_verified(entries, now)
    audit("payment_manually_verified", operator=obj.operator, actor=actor, target=obj,
          kind=kind, note=note)
    return "verified"


# ---- the statement --------------------------------------------------------------------


def verify_from_statement(*, transaction=None, c2b_payment=None, statement_id: int) -> bool:
    """A statement line matched this payment exactly (reference AND amount): the money is
    demonstrably in our account, so its held credit is released. Idempotent."""
    from apps.billing.models import LedgerEntry

    now = timezone.now()
    with db_transaction.atomic():
        if transaction is not None:
            obj = Transaction.objects.select_for_update().get(pk=transaction.pk)
            entries = LedgerEntry.objects.filter(transaction=obj)
        else:
            obj = C2BPayment.objects.select_for_update().get(pk=c2b_payment.pk)
            entries = LedgerEntry.objects.filter(c2b_payment=obj)
        if obj.verified_at:
            return False
        obj.verified_at = now
        obj.verification_note = f"Matched to statement #{statement_id}"
        obj.save(update_fields=["verified_at", "verification_note"])
        _mark_verified(entries, now)
    audit("payment_verified", operator=obj.operator, target=obj, via=f"statement:{statement_id}")
    return True


# ---- the sweep -----------------------------------------------------------------------


def sweep_unverified() -> dict:
    """Beat task body: verify everything still held. STK via the gateway's query; C2B via
    Daraja Transaction Status (re-asked at most every 10 minutes)."""
    from datetime import timedelta

    now = timezone.now()
    out = {"stk": 0, "c2b": 0}
    stk = Transaction.objects.filter(
        status__in=Transaction.SUCCESS_STATUSES,
        verified_at__isnull=True,
        verification_attempts__lt=MAX_VERIFY_ATTEMPTS,
        created_at__gte=now - timedelta(days=3),
    ).values_list("pk", flat=True)[:200]
    for pk in stk:
        if verify_transaction(pk) == "verified":
            out["stk"] += 1
    c2b = C2BPayment.objects.filter(
        verified_at__isnull=True,
        method=C2BPayment.Method.PAYBILL,
        status=C2BPayment.Status.MATCHED,
        verification_attempts__lt=MAX_VERIFY_ATTEMPTS,
    ).exclude(
        status_requested_at__gt=now - timedelta(minutes=10)
    ).values_list("pk", flat=True)[:100]
    for pk in c2b:
        result = request_c2b_verification(pk)
        if result == "unconfigured":
            break  # nothing to ask with; the owner verifies these in Platform Control
        if result == "requested":
            out["c2b"] += 1
    return out
