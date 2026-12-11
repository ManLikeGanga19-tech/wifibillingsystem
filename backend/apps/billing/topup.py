"""An ISP topping up their platform account, by STK push to Danamo's paybill.

This is money flowing the OPPOSITE way to everything else in payments/: the ISP pays US.
It gets its own model, its own callback URL and its own reconciliation for exactly that
reason — landing an ISP's top-up in the subscriber-payment handler would credit them for a
sale no customer ever made.

The hard-won lesson from the hotspot bug is baked in: **a callback that never arrives must
not strand the money.** Safaricom drops them. So every pending top-up is queried back
against Daraja on a timer, and the ledger credit is idempotent, so the callback and the
reconciler racing each other is a no-op rather than a double credit.
"""

import logging
import re
from decimal import Decimal

import httpx
from django.db import transaction as db_transaction
from django.utils import timezone

from apps.core.phone import InvalidPhoneError, normalize_msisdn
from apps.core.services import audit
from apps.payments.daraja import DarajaClient, DarajaError

from . import platform_account
from .models import TopUp

logger = logging.getLogger(__name__)

CALLBACK_PATH_NAME = "topup-callback"

#: Callbacks get lost in the wild. Query anything still pending after this.
RECONCILE_AFTER_SECONDS = 30
MAX_RECONCILE_ATTEMPTS = 8


class TopUpError(Exception):
    pass


def _callback_path() -> str:
    from django.conf import settings

    return f"/api/v1/billing/topup/callback/{settings.DARAJA_CALLBACK_TOKEN}/"


def _on_kopokopo() -> bool:
    """Top-ups follow the platform's collection provider (PLATFORM_COLLECTION_PROVIDER)."""
    from django.conf import settings

    return getattr(settings, "PLATFORM_COLLECTION_PROVIDER", "daraja") == "kopokopo"


def _k2_callback_path() -> str:
    from django.conf import settings

    return f"/api/v1/billing/topup/k2-callback/{settings.DARAJA_CALLBACK_TOKEN}/"


def _public(path: str) -> str:
    from django.conf import settings

    return f"{settings.DARAJA_CALLBACK_BASE_URL.rstrip('/')}{path}"


def initiate(*, operator, phone: str, bundle_id: str = "", amount=None, user=None) -> TopUp:
    """Send the ISP an STK prompt for a bundle (or a custom amount)."""
    try:
        msisdn = normalize_msisdn(phone)
    except InvalidPhoneError as exc:
        raise TopUpError(str(exc)) from exc

    pay, credit = _price(bundle_id, amount)

    topup = TopUp.objects.create(
        operator=operator,
        amount=pay,
        credit=credit,
        bundle=bundle_id,
        phone=msisdn,
        checkout_request_id=None,  # filled below; a failed push leaves no orphan row
    )
    if _on_kopokopo():
        from apps.payments.kopokopo import KopoKopoClient, KopoKopoError

        try:
            request_id = KopoKopoClient.for_platform().stk_push(
                phone=msisdn,
                amount=int(pay),
                callback_url=_public(_k2_callback_path()),
                metadata={"account": f"TOPUP{operator.id}", "purpose": "platform top-up"},
            )
        except KopoKopoError as exc:
            topup.delete()
            raise TopUpError(f"M-Pesa did not accept the request: {exc}") from exc
        resp = {"CheckoutRequestID": request_id}
    else:
        try:
            resp = DarajaClient.for_platform().stk_push(
                phone=msisdn,
                amount=int(pay),  # Daraja takes whole shillings
                account_reference=f"TOPUP{operator.id}",
                description="SMS top-up",
                callback_path=_callback_path(),
            )
        except DarajaError as exc:
            topup.delete()
            raise TopUpError(f"M-Pesa did not accept the request: {exc}") from exc

    topup.checkout_request_id = resp.get("CheckoutRequestID", "")
    topup.merchant_request_id = resp.get("MerchantRequestID", "")
    topup.save(update_fields=["checkout_request_id", "merchant_request_id", "updated_at"])

    audit(
        "platform_topup_started",
        operator=operator,
        actor=user,
        target=topup,
        amount=str(pay),
        credit=str(credit),
    )
    return topup


def _price(bundle_id: str, amount) -> tuple[Decimal, Decimal]:
    """(what they pay, what we credit) for a bundle or a custom amount."""
    if bundle_id:
        chosen = platform_account.bundle(bundle_id)
        if chosen is None:
            raise TopUpError("That bundle does not exist.")
        pay, credit = chosen.price, chosen.credit
    else:
        try:
            pay = Decimal(str(amount)).quantize(Decimal("0.01"))
        except (TypeError, ArithmeticError) as exc:
            raise TopUpError("Enter an amount.") from exc
        if pay < platform_account.MIN_TOPUP:
            raise TopUpError(f"The smallest top-up is KSh {platform_account.MIN_TOPUP:,.0f}.")
        if pay > platform_account.MAX_TOPUP:
            raise TopUpError(f"The largest top-up is KSh {platform_account.MAX_TOPUP:,.0f}.")
        credit = pay  # no bonus on a custom amount — bonuses belong to the bundles
    return pay, credit


def _finish(topup: TopUp, *, ok: bool, receipt: str = "", desc: str = "", raw=None) -> None:
    """Land a terminal result. Idempotent: a replayed callback (or the reconciler racing
    the callback) must not credit twice."""
    with db_transaction.atomic():
        locked = TopUp.objects.select_for_update().get(pk=topup.pk)
        # TIMEOUT is OUR guess ("we heard nothing"), not Safaricom's verdict, so a late
        # answer still lands. SUCCESS / FAILED are final.
        if locked.status not in (TopUp.Status.PENDING, TopUp.Status.TIMEOUT):
            return  # already terminal — nothing to do
        locked.raw_callback = raw
        locked.callback_received_at = timezone.now()
        locked.result_desc = (desc or "")[:200]
        if ok:
            locked.status = TopUp.Status.SUCCESS
            locked.mpesa_receipt = receipt
        else:
            locked.status = TopUp.Status.FAILED
        locked.save()

    if ok:
        # Outside the status transaction, but itself idempotent (unique on topup).
        platform_account.credit_topup(locked)


def handle_callback(payload: dict) -> TopUp | None:
    """Daraja STK callback for a top-up. Returns the TopUp, or None if we do not know it."""
    body = (payload or {}).get("Body", {}).get("stkCallback", {})
    checkout_id = body.get("CheckoutRequestID", "")
    if not checkout_id:
        return None

    topup = TopUp.objects.filter(checkout_request_id=checkout_id).first()
    if topup is None:
        logger.warning("top-up callback for unknown CheckoutRequestID %s", checkout_id)
        return None

    result_code = str(body.get("ResultCode", ""))
    desc = body.get("ResultDesc", "")
    receipt = ""
    for item in body.get("CallbackMetadata", {}).get("Item", []):
        if item.get("Name") == "MpesaReceiptNumber":
            receipt = str(item.get("Value", ""))

    _finish(topup, ok=result_code == "0", receipt=receipt, desc=desc, raw=payload)
    return topup


def _k2_verdict(topup: TopUp, payload: dict) -> None:
    """Land a Kopo Kopo answer (callback or status query) on a top-up. Paid only on a
    Success that covers the amount asked; Pending (no verdict) changes nothing."""
    from apps.payments.kopokopo import parse_payment_request

    facts = parse_payment_request(payload)
    if facts is None or facts["id"] != topup.checkout_request_id:
        return
    if facts["paid"]:
        if facts["amount"] is not None and facts["amount"] < topup.amount:
            _finish(topup, ok=False, raw=payload,
                    desc=f"Amount mismatch: paid {facts['amount']}, expected {topup.amount}")
            logger.error("K2 top-up %s amount %s < %s", topup.pk, facts["amount"],
                         topup.amount)
            return
        _finish(topup, ok=True, receipt=facts["receipt"], desc=facts["description"],
                raw=payload)
    elif facts["failed"]:
        _finish(topup, ok=False, desc=facts["description"], raw=payload)


def handle_k2_callback(payload: dict) -> TopUp | None:
    """Kopo Kopo's (signature-checked) STK result for a top-up."""
    from apps.payments.kopokopo import parse_payment_request

    facts = parse_payment_request(payload)
    if facts is None:
        return None
    topup = TopUp.objects.filter(checkout_request_id=facts["id"]).first()
    if topup is None:
        logger.warning("K2 top-up callback for unknown payment request %s", facts["id"])
        return None
    _k2_verdict(topup, payload)
    return topup


def reconcile(topup: TopUp) -> None:
    """Ask the provider what actually happened. The safety net for a callback that never
    came — without this, an ISP who paid would sit on a spinner and their SMS would stay off.
    Asked on the provider the top-up was STARTED on (read off its reference)."""
    from apps.payments.kopokopo import KopoKopoClient, KopoKopoError, is_payment_request_id

    topup.reconcile_attempts += 1
    topup.save(update_fields=["reconcile_attempts", "updated_at"])
    if is_payment_request_id(topup.checkout_request_id or ""):
        try:
            data = KopoKopoClient.for_platform().payment_request(topup.checkout_request_id)
        except KopoKopoError as exc:
            logger.info("K2 top-up %s not resolvable yet: %s", topup.pk, exc)
            return
        _k2_verdict(topup, data)
        return
    try:
        data = DarajaClient.for_platform().stk_query(topup.checkout_request_id)
    except DarajaError as exc:
        logger.info("top-up %s not resolvable yet: %s", topup.pk, exc)
        return

    code = str(data.get("ResultCode", ""))
    if code == "0":
        # Daraja's query does not return the receipt; the money is in, the reference is not.
        _finish(topup, ok=True, desc=data.get("ResultDesc", "Reconciled"), raw=data)
    elif code:
        # Any other result code is final: 1032 = cancelled by the user, 1037 = no response
        # from the phone, 2001 = wrong PIN, 1 = insufficient balance. A request still waiting
        # for the PIN does not come back with a code at all: Daraja answers HTTP 500
        # ("The transaction is being processed"), which raises DarajaError above and stays
        # pending. Treating 1032 as pending left a cancelled top-up spinning until it gave
        # up as a "timeout", when the ISP had in fact pressed Cancel.
        _finish(topup, ok=False, desc=data.get("ResultDesc", "Failed"), raw=data)


# --- B2B Express Checkout: the ISP pays from their business TILL -----------------------
#
# Same TopUp row, same idempotent credit, same "a cleared debt settles the statements" —
# only the prompt differs. Instead of a PIN prompt on a person's phone, Safaricom sends a
# USSD prompt to the till's Nominated Number, and the money leaves the business float.
#
# Two things are different and matter:
#   * there is NO query API for a USSD push. A lost callback cannot be chased the way an
#     STK one can; after B2B_TIMEOUT_MINUTES the row is marked TIMEOUT (our guess, which a
#     late callback still overrides — see _finish) and shows up for the platform owner;
#   * the success callback carries the M-Pesa receipt, so the credit is confirmed AFTER the
#     fact with Daraja Transaction Status on our own paybill (receipt + amount + Completed),
#     exactly like a C2B payment. A mismatch is flagged for the owner and alerted; it is not
#     silently reversed, because the credit may already have paid for SMS.

#: How long a till operator has to answer before we stop showing a spinner.
B2B_TIMEOUT_MINUTES = 10
#: Daraja's "cancelled by the till operator".
B2B_CANCELLED = "4001"
MAX_B2B_VERIFY_ATTEMPTS = 10


def _b2b_path(kind: str) -> str:
    from django.conf import settings

    return f"/api/v1/billing/topup/b2b/{kind}/{settings.DARAJA_CALLBACK_TOKEN}/"


def normalize_till(till) -> str:
    value = "".join(ch for ch in str(till or "") if ch.isdigit())
    if not 5 <= len(value) <= 7:
        raise TopUpError("Enter your M-Pesa till number (5 to 7 digits).")
    return value


def initiate_b2b(*, operator, till: str, bundle_id: str = "", amount=None, user=None) -> TopUp:
    """Send a USSD prompt to the ISP's business till asking it to pay our paybill."""
    import uuid

    till = normalize_till(till)
    pay, credit = _price(bundle_id, amount)

    topup = TopUp.objects.create(
        operator=operator,
        channel=TopUp.Channel.B2B,
        amount=pay,
        credit=credit,
        bundle=bundle_id,
        till=till,
        request_ref_id=str(uuid.uuid4()),
    )
    try:
        DarajaClient.for_platform().b2b_express_checkout(
            debit_till=till,
            amount=int(pay),
            payment_ref=f"TOPUP{operator.id}",
            request_ref_id=topup.request_ref_id,
            callback_path=_b2b_path("callback"),
        )
    except (DarajaError, httpx.HTTPError) as exc:
        if _outcome_unknown(exc):
            # A timeout or a 5xx is "no answer", not "refused": the prompt may still have
            # gone out. Keep the row PENDING with its RequestRefID so a late callback still
            # credits; the B2B timeout sweep closes it if nothing ever comes.
            logger.warning("B2B top-up %s: no clear answer from Daraja: %s", topup.pk, exc)
            topup.result_desc = "M-Pesa did not confirm the prompt was sent; waiting."[:200]
            topup.save(update_fields=["result_desc", "updated_at"])
        else:
            topup.delete()
            raise TopUpError(f"M-Pesa did not accept the request: {exc}") from exc

    audit(
        "platform_topup_started",
        operator=operator,
        actor=user,
        target=topup,
        amount=str(pay),
        credit=str(credit),
        channel="b2b",
        till=till,
    )
    return topup


_SERVER_ERROR = re.compile(r"failed \(5\d\d\)")


def _outcome_unknown(exc: Exception) -> bool:
    """True when Daraja may have acted without telling us: a network error/timeout, or a 5xx
    from its gateway (e.g. 504 TARGET_READ_TIMEOUT). A 4xx, a refused token or a non-zero
    response code is a clear refusal: nothing was sent."""
    if isinstance(exc, httpx.HTTPError):
        return True
    return bool(_SERVER_ERROR.search(str(exc)))


def _field(payload: dict, *names):
    """Daraja's B2B docs disagree with themselves on key casing; accept any."""
    lowered = {str(k).lower(): v for k, v in (payload or {}).items()}
    for name in names:
        if name.lower() in lowered and lowered[name.lower()] not in (None, ""):
            return lowered[name.lower()]
    return None


def handle_b2b_callback(payload: dict) -> TopUp | None:
    """The B2B Express Checkout result. Returns the TopUp, or None if we do not know it.

    Credits ONLY when Safaricom says paid AND the amount is exactly what we asked for. The
    raw payload is kept either way."""
    body = payload or {}
    if isinstance(body.get("Result"), dict):  # tolerate the generic M-Pesa envelope
        body = body["Result"]
    request_id = _field(body, "requestId", "RequestRefID", "originatorConversationID")
    if not request_id:
        logger.warning("B2B callback without a request id: %r", str(payload)[:300])
        return None
    topup = TopUp.objects.filter(
        channel=TopUp.Channel.B2B, request_ref_id=str(request_id)
    ).first()
    if topup is None:
        logger.warning("B2B callback for unknown request %s", request_id)
        return None

    code = str(_field(body, "resultCode", "ResultCode") or "")
    desc = str(_field(body, "resultDesc", "ResultDesc") or "")
    receipt = str(_field(body, "transactionId", "TransactionID") or "")
    conversation = str(_field(body, "conversationID", "ConversationID") or "")

    if code != "0":
        if code == B2B_CANCELLED and not desc:
            desc = "Cancelled on the till."
        _finish(topup, ok=False, desc=desc or f"Failed ({code or 'no code'})", raw=payload)
        return topup

    raw_amount = _field(body, "amount", "Amount")
    try:
        paid = Decimal(str(raw_amount)) if raw_amount is not None else None
    except ArithmeticError:
        paid = None
    if paid is not None and paid != topup.amount:
        # Never credit a different amount than we asked for. Money may have moved, so the
        # owner must look — loudly.
        logger.error(
            "B2B top-up %s amount mismatch: asked %s, callback says %s", topup.pk,
            topup.amount, raw_amount,
        )
        audit("platform_topup_amount_mismatch", operator=topup.operator, target=topup,
              asked=str(topup.amount), reported=str(raw_amount), receipt=receipt)
        _finish(topup, ok=False, receipt=receipt,
                desc=f"Amount mismatch: asked {topup.amount}, M-Pesa reported {raw_amount}. "
                     "Check the statement.", raw=payload)
        return topup

    if conversation:
        TopUp.objects.filter(pk=topup.pk).update(merchant_request_id=conversation[:64])
    _finish(topup, ok=True, receipt=receipt, desc=desc or "Paid from till", raw=payload)
    return topup


def time_out_stale_b2b() -> int:
    """A prompt nobody answered. TIMEOUT is a guess, not a verdict — a late callback still
    lands — but the ISP's console should stop spinning."""
    from datetime import timedelta

    cutoff = timezone.now() - timedelta(minutes=B2B_TIMEOUT_MINUTES)
    return TopUp.objects.filter(
        channel=TopUp.Channel.B2B, status=TopUp.Status.PENDING, created_at__lt=cutoff
    ).update(status=TopUp.Status.TIMEOUT,
             result_desc="No answer from the till. If it was paid, it will still land.")


def request_b2b_verification(topup_id: int) -> str:
    """Ask Daraja Transaction Status about a paid B2B top-up's receipt. The answer arrives
    on TopUpB2BStatusResultView. Returns requested / unconfigured / skipped / error."""
    topup = TopUp.objects.get(pk=topup_id)
    if (topup.channel != TopUp.Channel.B2B or topup.verified_at
            or topup.status != TopUp.Status.SUCCESS or not topup.mpesa_receipt):
        return "skipped"
    from django.conf import settings

    base = settings.DARAJA_CALLBACK_BASE_URL.rstrip("/")
    try:
        resp = DarajaClient.for_platform().transaction_status(
            topup.mpesa_receipt,
            result_url=f"{base}{_b2b_path('status-result')}",
            timeout_url=f"{base}{_b2b_path('status-timeout')}",
        )
    except DarajaError as exc:
        if "not configured" in str(exc):
            return "unconfigured"
        TopUp.objects.filter(pk=topup.pk).update(
            verification_attempts=topup.verification_attempts + 1,
            verification_note=f"Status query failed: {exc}"[:255],
        )
        return "error"
    TopUp.objects.filter(pk=topup.pk).update(
        status_conversation_id=str(resp.get("ConversationID", ""))[:100],
        status_requested_at=timezone.now(),
        verification_attempts=topup.verification_attempts + 1,
    )
    return "requested"


def apply_b2b_status_result(payload: dict) -> str:
    """Daraja's Transaction Status answer for a B2B top-up. Verifies only on an exact match:
    code 0, same receipt, same amount, status Completed. Anything else is flagged for the
    platform owner (and alerted), never guessed."""
    from apps.payments.verification import _result_params

    result = (payload or {}).get("Result") or {}
    conversation = str(result.get("ConversationID", ""))
    params = _result_params(result)
    receipt = str(params.get("receiptno") or params.get("transactionid") or "")
    topup = None
    if conversation:
        topup = TopUp.objects.filter(
            channel=TopUp.Channel.B2B, status_conversation_id=conversation
        ).first()
    if topup is None and receipt:
        topup = TopUp.objects.filter(channel=TopUp.Channel.B2B, mpesa_receipt=receipt).first()
    if topup is None:
        logger.warning("B2B status result for unknown top-up: %s", conversation)
        return "unknown"

    with db_transaction.atomic():
        topup = TopUp.objects.select_for_update().get(pk=topup.pk)
        if topup.verified_at:
            return "skipped"
        code = str(result.get("ResultCode", ""))
        try:
            amount = Decimal(str(params.get("amount")))
        except ArithmeticError:
            amount = None
        status_word = str(params.get("transactionstatus") or "Completed")
        if (code == "0" and receipt == topup.mpesa_receipt and amount == topup.amount
                and status_word.lower() == "completed"):
            topup.verified_at = timezone.now()
            topup.verification_note = ""
            outcome = "verified"
        else:
            topup.verification_note = (
                f"Provider answer did not confirm it (code {code or '?'}, receipt "
                f"{receipt or '?'}, amount {amount if amount is not None else '?'}, "
                f"status {status_word}); verify against the statement."
            )[:255]
            outcome = "needs_review"
        topup.save(update_fields=["verified_at", "verification_note", "updated_at"])
    audit("platform_topup_verification_result", operator=topup.operator, target=topup,
          outcome=outcome, conversation=conversation)
    if outcome == "needs_review":
        logger.error("B2B top-up %s NOT confirmed by provider: %s", topup.pk,
                     topup.verification_note)
    return outcome


def sweep_b2b() -> dict:
    """Beat task body: time out unanswered prompts, then ask Daraja to confirm paid ones
    (re-asked at most every 10 minutes)."""
    from datetime import timedelta

    from django.db.models import Q

    out = {"timed_out": time_out_stale_b2b(), "requested": 0}
    now = timezone.now()
    ids = TopUp.objects.filter(
        channel=TopUp.Channel.B2B,
        status=TopUp.Status.SUCCESS,
        verified_at__isnull=True,
        verification_attempts__lt=MAX_B2B_VERIFY_ATTEMPTS,
    ).exclude(mpesa_receipt="").filter(
        Q(status_requested_at__isnull=True)
        | Q(status_requested_at__lte=now - timedelta(minutes=10))
    ).values_list("pk", flat=True)[:100]
    for pk in ids:
        result = request_b2b_verification(pk)
        if result == "unconfigured":
            break  # no initiator yet; the owner verifies these in Platform Control
        if result == "requested":
            out["requested"] += 1
    return out
