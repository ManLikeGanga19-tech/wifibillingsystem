"""Payment business logic. The callback handler is the money-critical code path:
it must be idempotent on CheckoutRequestID and must never lose a paid transaction."""

import logging

from django.db import transaction as db_transaction
from django.utils import timezone

from apps.accounts.models import Subscriber
from apps.core.phone import normalize_msisdn
from apps.core.services import audit

from .models import Transaction

logger = logging.getLogger(__name__)


class ProvisioningUnavailable(Exception):
    """We cannot connect this customer, so we must not take their money.

    Raised BEFORE the STK push. The single worst thing this system can do is charge a
    customer and then fail to connect them — so if we already know we cannot deliver
    (the ISP has no working router), we refuse at the door instead of taking money we
    cannot honour and leaving them staring at a spinner.
    """


def initiate_stk_push(*, phone: str, plan, mac: str = "", router=None) -> Transaction:
    """Tenant context comes from the plan: money always flows to the paybill of
    the operator who owns the plan being bought."""
    phone = normalize_msisdn(phone)
    operator = plan.operator

    # PRE-FLIGHT. Do not charge for what we cannot deliver. A customer's payment is a
    # promise to connect them; if the ISP has no active router, that promise is
    # already broken and the honest answer is "not now", not a debit followed by a
    # forever-spinner. A specific router was validated by the serializer to belong to
    # this operator, so its presence is enough; otherwise the operator needs at least
    # one active router.
    from apps.provisioning.models import Router

    has_router = router is not None or Router.objects.filter(
        operator=operator, is_active=True
    ).exists()
    if not has_router:
        logger.error(
            "STK push refused for %s: operator %s has no active router",
            phone,
            operator.slug,
        )
        raise ProvisioningUnavailable(
            "This hotspot is not ready to accept payments yet. Please tell the "
            "operator, or try again shortly."
        )

    # BILLING GATE. An ISP who owes us past their limit cannot take NEW money — this is
    # what stops their debt to us growing while they ignore the invoice. It never touches
    # a customer who ALREADY paid: their session runs to expiry regardless. The customer
    # sees a neutral "settling up" message, not the ISP's billing troubles.
    from apps.billing.enforcement import can_sell

    if not can_sell(operator):
        logger.warning("STK push refused for %s: operator %s is restricted", phone, operator.slug)
        raise ProvisioningUnavailable(
            "This hotspot is briefly unavailable while the operator settles their account. "
            "Please try again shortly."
        )

    # WHOSE gateway takes this money. Stamped on the transaction at birth, not looked up
    # later: an ISP who switches gateway tomorrow must not have today's in-flight payments
    # verified against the wrong account, and a sale must stay settled the way it was
    # actually taken.
    from .gateways import get_gateway

    gateway = get_gateway(operator)

    subscriber, _ = Subscriber.get_or_create_for(operator, phone)
    tx = Transaction.objects.create(
        operator=operator,
        subscriber=subscriber,
        plan=plan,
        router=router,
        phone=phone,
        amount=plan.price,
        mac_address=mac or "",
        gateway=gateway.id,
        # THE flag that keeps the wallet honest: a `direct` sale is money we never held,
        # so it can never become withdrawable from us (billing.services).
        settlement=gateway.settlement,
        # Tenant tag on Danamo's paybill statement (AccountReference max 12 chars)
        account_reference=operator.slug[:12].upper(),
    )
    try:
        result = gateway.charge(tx)
    except Exception:
        tx.status = Transaction.Status.FAILED
        tx.result_desc = "STK push initiation failed"
        tx.save(update_fields=["status", "result_desc", "updated_at"])
        raise
    tx.checkout_request_id = result.reference
    tx.merchant_request_id = result.raw.get("MerchantRequestID", "")
    tx.save(update_fields=["checkout_request_id", "merchant_request_id", "updated_at"])
    audit(
        "stk_push_initiated",
        operator=operator,
        target=tx,
        phone=phone,
        plan=plan.name,
        gateway=gateway.id,
    )
    return tx


def _parse_callback_metadata(stk_callback: dict) -> dict:
    items = (stk_callback.get("CallbackMetadata") or {}).get("Item") or []
    return {item.get("Name"): item.get("Value") for item in items}


def _paid_amount(meta: dict):
    """The Amount the callback says was paid, or None if it doesn't say (older gateway
    shapes). Unparseable counts as zero, i.e. "not paid"."""
    from decimal import Decimal, InvalidOperation

    if "Amount" not in meta:
        return None
    try:
        value = Decimal(str(meta["Amount"]))
    except (InvalidOperation, ValueError):
        return Decimal("0")
    return value if value.is_finite() else Decimal("0")


def process_stk_callback(payload: dict) -> Transaction | None:
    """Idempotent on CheckoutRequestID. Safe to call any number of times with the
    same payload — only the first call on a pending transaction has effects."""
    stk = (payload.get("Body") or {}).get("stkCallback") or {}
    checkout_id = stk.get("CheckoutRequestID")
    if not checkout_id:
        logger.warning("Callback without CheckoutRequestID: %s", payload)
        return None

    with db_transaction.atomic():
        tx = (
            Transaction.objects.select_for_update()
            .filter(checkout_request_id=checkout_id)
            .first()
        )
        if tx is None:
            logger.warning("Callback for unknown CheckoutRequestID %s", checkout_id)
            return None
        if tx.is_terminal:
            if _is_late_success(tx, stk):
                return _upgrade_late_success(tx, stk, payload)
            logger.info("Duplicate callback for %s ignored (status=%s)", checkout_id, tx.status)
            return tx

        # Store the raw payload verbatim BEFORE interpreting anything
        tx.raw_callback = payload
        tx.callback_received_at = timezone.now()
        tx.result_code = int(stk.get("ResultCode", -1))
        tx.result_desc = str(stk.get("ResultDesc", ""))[:255]

        meta = _parse_callback_metadata(stk) if tx.result_code == 0 else {}
        paid = _paid_amount(meta)
        if tx.result_code == 0 and paid is not None and paid < tx.amount:
            # A "success" for LESS than we asked. An STK push fixes the amount, so a genuine
            # Safaricom callback can't do this. It's tampering or a gateway bug, and either way
            # it buys nothing. Recorded, flagged, never provisioned.
            tx.mpesa_receipt = str(meta.get("MpesaReceiptNumber", ""))[:30]
            tx.status = Transaction.Status.FAILED
            tx.result_desc = f"Amount mismatch: paid {paid}, expected {tx.amount}"[:255]
            logger.error("Tx %s: callback amount %s < expected %s", tx.pk, paid, tx.amount)
        elif tx.result_code == 0:
            from apps.billing.tariffs import collection_cost

            tx.mpesa_receipt = str(meta.get("MpesaReceiptNumber", ""))[:30]
            tx.status = Transaction.Status.SUCCESS
            tx.platform_cost = collection_cost(tx.amount)
        else:
            # 1032 = cancelled by user, 1037 = timeout, etc.
            tx.status = (
                Transaction.Status.TIMEOUT
                if tx.result_code == 1037
                else Transaction.Status.FAILED
            )
        tx.save()
        audit(
            "mpesa_callback",
            operator=tx.operator,
            target=tx,
            result_code=tx.result_code,
            status=tx.status,
        )

        if tx.status == Transaction.Status.SUCCESS:
            from apps.billing.services import credit_sale
            from apps.loyalty.services import award_for_transaction
            from apps.provisioning.tasks import provision_transaction

            # Settled the way it was TAKEN. A sale on the ISP's own gateway is money we
            # never received; crediting it as platform-held would let them withdraw it
            # from us.
            credit_sale(tx, settlement=tx.settlement)
            award_for_transaction(tx)  # loyalty points; idempotent, no-op if programme off
            db_transaction.on_commit(lambda: provision_transaction.delay(tx.id))
    return tx


def _is_late_success(tx: Transaction, stk: dict) -> bool:
    """A genuine full payment arriving after we gave up on the prompt (TIMEOUT, or FAILED
    from a stale query). The customer's money is gone either way, so it must still buy
    what they paid for. Refused when:
      * the callback is not a success with a receipt and an amount covering the price;
      * the failure came from a SHORT success callback (it already carries a receipt):
        an STK push fixes the amount, so a second "full" success can't be genuine;
      * the provider itself rejected the payment on verification;
      * the receipt already belongs to another payment (a replayed receipt)."""
    if tx.status not in (Transaction.Status.FAILED, Transaction.Status.TIMEOUT):
        return False
    try:
        if int(stk.get("ResultCode", -1)) != 0:
            return False
    except (TypeError, ValueError):
        return False
    meta = _parse_callback_metadata(stk)
    receipt = str(meta.get("MpesaReceiptNumber", "") or "").strip()[:30]
    paid = _paid_amount(meta)
    if not receipt or paid is None or paid < tx.amount:
        return False
    if tx.mpesa_receipt or tx.verification_note.startswith("Rejected by provider"):
        return False
    if Transaction.objects.filter(mpesa_receipt=receipt).exclude(pk=tx.pk).exists():
        logger.error("Late callback for tx %s reuses receipt %s; ignored", tx.pk, receipt)
        return False
    return True


def _upgrade_late_success(tx: Transaction, stk: dict, payload: dict) -> Transaction:
    """Called inside process_stk_callback's atomic block, with tx row-locked. Same effects
    as an on-time success: every one of them is idempotent per transaction (one SALE, one
    loyalty award, one session), so a replayed late callback is harmless. The sale is held
    until the provider confirms it, exactly like any other callback-credited payment."""
    from apps.billing.services import credit_sale
    from apps.billing.tariffs import collection_cost
    from apps.loyalty.services import award_for_transaction
    from apps.provisioning.tasks import provision_transaction

    previous = tx.status
    meta = _parse_callback_metadata(stk)
    tx.raw_callback = payload
    tx.callback_received_at = timezone.now()
    tx.result_code = 0
    tx.result_desc = f"Paid (callback arrived after {previous})"[:255]
    tx.mpesa_receipt = str(meta.get("MpesaReceiptNumber", "")).strip()[:30]
    tx.status = Transaction.Status.SUCCESS
    tx.platform_cost = collection_cost(tx.amount)
    tx.save()
    audit(
        "mpesa_late_success",
        operator=tx.operator,
        target=tx,
        previous_status=previous,
        receipt=tx.mpesa_receipt,
        amount=str(_paid_amount(meta)),
    )
    logger.warning("Tx %s upgraded %s -> success by a late callback", tx.pk, previous)

    credit_sale(tx, settlement=tx.settlement)
    award_for_transaction(tx)
    db_transaction.on_commit(lambda: provision_transaction.delay(tx.id))
    return tx


def mark_reconciled_success(tx: Transaction, query_response: dict, receipt: str = "") -> None:
    """A pending transaction confirmed paid via the provider's status query (callback was
    lost). Daraja's query carries no receipt; Kopo Kopo's does, and it is kept."""
    with db_transaction.atomic():
        tx = Transaction.objects.select_for_update().get(pk=tx.pk)
        if tx.is_terminal:
            return
        tx.status = Transaction.Status.RECONCILED
        tx.result_code = 0
        tx.result_desc = "Confirmed via provider status query (callback lost)"
        if receipt:
            tx.mpesa_receipt = str(receipt)[:30]
        tx.raw_callback = query_response
        tx.callback_received_at = timezone.now()
        tx.save()
        audit("mpesa_reconciled", operator=tx.operator, target=tx)

        from apps.billing.services import credit_sale
        from apps.loyalty.services import award_for_transaction
        from apps.provisioning.tasks import provision_transaction

        credit_sale(tx, settlement=tx.settlement)
        # This success came FROM the provider's own query, so it is already verified.
        from .verification import mark_reconciled_verified

        mark_reconciled_verified(tx)
        award_for_transaction(tx)  # loyalty points; idempotent, no-op if programme off
        db_transaction.on_commit(lambda: provision_transaction.delay(tx.id))
