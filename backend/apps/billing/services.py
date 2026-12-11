"""Wallet operations. Every function here is money-critical: atomic, idempotent,
and audited."""

import re
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError
from django.db import transaction as db_transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.services import audit

from .models import LedgerEntry, Payout, Settlement

MINIMUM_PAYOUT = Decimal("100.00")


class WalletError(Exception):
    pass


class PayoutReferenceError(WalletError):
    """The transfer reference typed when recording a payout is malformed or already used."""


#: An M-Pesa transaction code: 10 characters, letters and digits, starting with a letter
#: (e.g. SLK4H7XQ2B). Covers B2C (to a phone) and B2B (to a paybill).
_MPESA_CODE = re.compile(r"^[A-Z][A-Z0-9]{9}$")
#: A bank / Pesalink / RTGS reference: free-form across banks, so only sanity-checked.
_BANK_REF = re.compile(r"^[A-Z0-9][A-Z0-9/\-]{3,39}$")


def normalize_payout_reference(reference: str, method: str) -> str:
    """Canonical form of the reference proving a payout was actually sent.

    It is the only evidence that money left our account for this payout, so it must look
    like a real transfer code and can never be shared by two payouts (see mark_payout_paid
    and the DB constraint): one M-Pesa transfer cannot settle two withdrawals."""
    ref = (reference or "").strip().upper().replace(" ", "")
    if method in (Payout.Method.MPESA, Payout.Method.PAYBILL):
        if not _MPESA_CODE.match(ref):
            raise PayoutReferenceError(
                "Enter the 10-character M-Pesa transaction code from the transfer, "
                "e.g. SLK4H7XQ2B."
            )
    elif not _BANK_REF.match(ref):
        raise PayoutReferenceError(
            "Enter the bank / Pesalink reference for the transfer (4-40 letters or digits)."
        )
    return ref


def withdrawable_balance(operator) -> Decimal:
    """What this ISP may actually take out — money WIFI.OS is holding for them.

    THE INVARIANT of the finance module. A sale settled straight into the ISP's own
    gateway is real revenue and appears in their reports, but we never received that cash:
    counting it here would let them withdraw money we do not have, on every direct sale,
    silently. So custody is filtered, not assumed.
    """
    return LedgerEntry.objects.filter(
        operator=operator, settlement=Settlement.PLATFORM
    ).exclude(
        # Money in that the provider hasn't confirmed yet is HELD, not withdrawable: a
        # forged "paid" callback must never become cash an ISP can take out. Its commission
        # is held with it, so the pair nets out until verified.
        entry_type__in=UNVERIFIED_HOLD_TYPES, verified_at__isnull=True
    ).aggregate(v=Sum("amount"))["v"] or Decimal("0.00")


#: Ledger entries that record money COMING IN from a provider, and so wait for that provider
#: to confirm it before they count toward what can be withdrawn.
UNVERIFIED_HOLD_TYPES = (LedgerEntry.Type.SALE, LedgerEntry.Type.COMMISSION)


def pending_verification(operator) -> Decimal:
    """Money in that is credited but still being confirmed with the provider (net of the
    commission held with it). Shown to the ISP so a held balance is never a mystery."""
    return LedgerEntry.objects.filter(
        operator=operator,
        settlement=Settlement.PLATFORM,
        entry_type__in=UNVERIFIED_HOLD_TYPES,
        verified_at__isnull=True,
    ).aggregate(v=Sum("amount"))["v"] or Decimal("0.00")


#: The old name, kept because a dozen call sites say "wallet balance" and mean exactly
#: this: the money we hold. Anything that means REVENUE must not use it — see
#: reports.revenue_summary.
wallet_balance = withdrawable_balance


def recorded_revenue(operator) -> Decimal:
    """Everything they sold, whoever held the cash. The basis for reports and for the fee
    we invoice — NOT for payouts."""
    return LedgerEntry.objects.filter(
        operator=operator, entry_type=LedgerEntry.Type.SALE
    ).aggregate(v=Sum("amount"))["v"] or Decimal("0.00")


def amount_owed(operator) -> Decimal:
    """What the ISP owes us that we CANNOT cover from money we already hold — the number
    the enforcement ladder runs on.

    Fees live on the platform account; custody lives in the wallet. An aggregator ISP with
    a healthy wallet owes us nothing in practice — we simply take our fee from what we
    hold. A direct ISP has no wallet, so their whole platform debt stands. Netting here (a
    pure read) does what a nightly wallet->platform sweep would, with nothing to drift.
    """
    from apps.billing.platform_account import debt

    return max(Decimal("0.00"), debt(operator) - withdrawable_balance(operator))


def available_to_withdraw(operator) -> Decimal:
    """What they may actually take out: money we hold, minus what they owe us. We do not
    hand back cash while a fee sits unpaid — that would be paying an ISP their sales and
    then chasing them for our cut."""
    from apps.billing.platform_account import debt

    return max(Decimal("0.00"), withdrawable_balance(operator) - debt(operator))


def credit_pppoe_payment(
    operator, amount: Decimal, *, memo: str = "", c2b_payment=None
) -> None:
    """Credit the ISP wallet for a broadband (C2B) payment. No commission is
    withheld here — the platform charges a flat per-active-user fee monthly
    instead (charge_pppoe_user_fees).

    Held until the payment is verified with the provider (verified_at copied from the
    C2B payment if it already is)."""
    LedgerEntry.objects.create(
        operator=operator,
        entry_type=LedgerEntry.Type.SALE,
        amount=Decimal(amount),
        memo=memo or "PPPoE payment",
        c2b_payment=c2b_payment,
        verified_at=getattr(c2b_payment, "verified_at", None),
    )
    audit("wallet_pppoe_credited", operator=operator, amount=str(amount))


def charge_pppoe_user_fees() -> int:
    """Beat (monthly): deduct the platform's per-user fee from each tenant's
    wallet, counting ONLY clients actually being served (Client.BILLABLE_STATUSES
    = active). Suspended clients have not paid their ISP and have no internet —
    the ISP is not charged for them. The fee is graduated by user count
    (apps.billing.pricing) unless the tenant has a custom flat rate. Idempotent
    per (operator, month) via the ledger constraint."""
    from apps.core.models import Operator
    from apps.pppoe.models import Client

    from .models import PlatformLedgerEntry
    from .platform_account import accrue_fee
    from .pricing import pppoe_user_fee_total

    period = timezone.localdate().strftime("%Y-%m")
    charged = 0
    operators = Operator.objects.filter(
        status=Operator.Status.ACTIVE, is_platform_owned=False, is_demo=False
    )
    for operator in operators:
        active = Client.objects.filter(
            operator=operator, status__in=Client.BILLABLE_STATUSES
        ).count()
        if active == 0:
            continue
        fee = pppoe_user_fee_total(active, operator)
        if fee <= 0:
            continue
        # Onto the platform account (what they owe us), not the wallet. The wallet is now
        # purely custody; every fee lives in one place so the exposure check and the invoice
        # see the same number. accrue_fee is idempotent per (operator, month).
        if accrue_fee(
            operator, fee, reason=PlatformLedgerEntry.Reason.PPPOE_FEE, period=period,
            memo=f"PPPoE platform fee {period} ({active} users)",
        ):
            charged += 1
    return charged


def charge_ai_pro_fees() -> int:
    """Beat (monthly): accrue the flat Pro AI subscription fee to every tenant that has Pro on.

    Postpaid, exactly like the PPPoE fee: it lands on the platform ledger (what they owe us),
    shows on the monthly statement, and the exposure check enforces it. Idempotent per
    (operator, month) via the ledger constraint. Settings-configurable price; 0 disables it."""
    from decimal import Decimal

    from django.conf import settings

    from apps.assistant.models import AISettings
    from apps.core.models import Operator

    from .models import PlatformLedgerEntry
    from .platform_account import accrue_fee

    fee = Decimal(str(settings.AI_PRO_MONTHLY_FEE))
    if fee <= 0:
        return 0
    period = timezone.localdate().strftime("%Y-%m")
    pro_operator_ids = AISettings.objects.filter(pro_ai=True).values_list("operator_id", flat=True)
    operators = Operator.objects.filter(
        id__in=list(pro_operator_ids), status=Operator.Status.ACTIVE,
        is_platform_owned=False, is_demo=False,
    )
    charged = 0
    for operator in operators:
        if accrue_fee(
            operator, fee, reason=PlatformLedgerEntry.Reason.AI_PRO, period=period,
            memo=f"Pro AI subscription {period}",
        ):
            charged += 1
    return charged


def charge_setup_fee(operator) -> bool:
    """One-time onboarding fee, billed to the ISP wallet when it is approved.
    Idempotent: at most one SETUP_FEE entry per operator, ever. Returns True if
    a charge was made. Recouped from the tenant's first sales like every other
    platform fee."""
    from .models import PlatformLedgerEntry
    from .platform_account import accrue_fee

    fee = operator.effective_setup_fee
    if fee <= 0:
        return False
    # Onto the platform account. period="once" reuses the (operator, reason, period) unique
    # constraint as a charge-exactly-once guard — the wallet stays purely custody.
    entry = accrue_fee(
        operator, fee, reason=PlatformLedgerEntry.Reason.SETUP_FEE, period="once",
        memo="One-time onboarding / setup fee",
    )
    if entry is None:
        return False
    audit("wallet_setup_fee_charged", operator=operator, amount=str(fee))
    return True


def credit_sale(tx, *, settlement: str = Settlement.PLATFORM) -> None:
    """Record a successful sale. Idempotent per transaction (DB constraint).

    Where the cash landed decides how we are paid, and the two cases are genuinely
    different:

    * `platform` — the money is in OUR account, so we withhold commission at source and
      the remainder is theirs to withdraw. This is the aggregator path.
    * `direct` — the money went straight to the ISP's own gateway. We cannot withhold from
      money we never held, so instead the commission is ACCRUED to the platform account as
      a debt (accrue_fee below): tracked live, on the monthly invoice, collected by STK.
      Nothing goes unnoticed.

    Both write the SALE, because both are revenue.
    """
    operator = tx.operator
    gross = Decimal(tx.amount)
    direct = settlement == Settlement.DIRECT

    # effective_* is 0 for the platform's own ISP — Danamo never bills itself
    rate = operator.effective_commission_pct
    commission = (gross * rate / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    try:
        with db_transaction.atomic():
            LedgerEntry.objects.create(
                operator=operator,
                entry_type=LedgerEntry.Type.SALE,
                amount=gross,
                transaction=tx,
                settlement=settlement,
                memo=f"Sale {tx.mpesa_receipt or tx.checkout_request_id}",
            )
            if commission > 0 and not direct:
                # AGGREGATOR: we hold the cash, so we withhold our cut at source. It never
                # becomes a debt because it was never theirs to withdraw.
                LedgerEntry.objects.create(
                    operator=operator,
                    entry_type=LedgerEntry.Type.COMMISSION,
                    amount=-commission,
                    transaction=tx,
                    settlement=Settlement.PLATFORM,
                    memo=f"{rate}% platform commission",
                )
    except IntegrityError:
        return  # replayed callback — already credited

    if commission > 0 and direct:
        # DIRECT: the money went to the ISP, so there is nothing to withhold from. The
        # commission becomes a debt on the platform account — tracked live, on the invoice,
        # collected by STK. Nothing goes unnoticed. Idempotent per sale (unique on tx), so
        # this sits safely OUTSIDE the sale transaction above and a replay is a no-op.
        from apps.billing.models import PlatformLedgerEntry
        from apps.billing.platform_account import accrue_fee

        accrue_fee(
            operator,
            commission,
            reason=PlatformLedgerEntry.Reason.COMMISSION,
            transaction=tx,
            memo=f"{rate}% commission on direct sale {tx.mpesa_receipt or tx.pk}",
        )
    audit(
        "wallet_sale_credited",
        operator=operator,
        target=tx,
        gross=str(gross),
        commission=str(commission) if not direct else "0.00",
        settlement=settlement,
    )


def request_payout(*, operator, amount: Decimal, user) -> Payout:
    """Withdraw to the operator's VERIFIED settlement account — the ONLY place a payout
    destination is ever set. Changing that account needs a code emailed to the owner, so
    the withdraw call itself carries nothing but an amount: it can never redirect money
    to an account someone typed into the withdraw box. That closes the hole where anyone
    in the console could drain the wallet to their own number, bypassing the change-code.

    Funds are debited (held) immediately so concurrent requests can't double-spend.

    THE ONE-PAYOUT CAP: if a previous payout is still awaiting confirmation, no further
    payout may leave. The ISP gets their first withdrawal in full and at once — but that
    payout carries a code, and until they read it back we don't know the money landed
    where they said. Blocking here caps a wrong (or hijacked) destination at a single
    payout instead of an open drain.
    """
    from apps.core.settlement import (
        new_confirmation_code,
        payout_awaiting_confirmation,
    )

    amount = Decimal(amount).quantize(Decimal("0.01"))
    # M-Pesa B2C moves whole shillings and the dispatcher sends int(net_amount): a KSh
    # 1,000.75 payout would debit 1,000.75 and deliver 1,000. Refuse cents here, the only
    # place a payout is created, so no caller can strand them.
    if amount != amount.to_integral_value():
        raise WalletError("Withdraw in whole shillings (e.g. 1000, not 1000.75).")
    if amount < MINIMUM_PAYOUT:
        raise WalletError(f"Minimum withdrawal is KSh {MINIMUM_PAYOUT}.")

    # No ad-hoc withdrawals while a tenant is being offboarded: the balance is settled as ONE
    # netted payout at completion, so an early drain can't jump the fee-recovery queue.
    from apps.core.offboarding import current_offboarding

    if current_offboarding(operator) is not None:
        raise WalletError(
            "This account is being offboarded. Its balance is settled in full at closure, "
            "so individual withdrawals are paused."
        )

    if not operator.has_settlement_account:
        raise WalletError("Add your payout account in Settings before withdrawing.")

    # A payment on this ISP's account disagrees with the M-Pesa/bank statement (missing from
    # it, or a different amount). Until the platform owner resolves it, no money leaves:
    # we cannot be sure what they are owed.
    from apps.reconciliation.engine import blocking_flags

    if blocking_flags(operator).exists():
        raise WalletError(
            "Withdrawals are paused while we check a payment on your account against the "
            "M-Pesa statement. Nothing is lost; we'll resolve it shortly."
        )

    unconfirmed = payout_awaiting_confirmation(operator)
    if unconfirmed is not None:
        raise WalletError(
            "Confirm your last payout first. We sent a code with it — read it back "
            "from your statement and your payouts unlock permanently."
        )

    # Destination comes ONLY from the settlement account — never from the request.
    Settlement = operator.Settlement
    method = operator.settlement_method
    fields = {"method": method}
    if method == Settlement.MPESA:
        fields["phone"] = operator.payout_phone
        dest_label = f"M-Pesa {operator.payout_phone}"
    elif method == Settlement.PAYBILL:
        fields.update(
            paybill=operator.settlement_paybill,
            paybill_account=operator.settlement_paybill_account,
        )
        dest_label = (
            f"Paybill {operator.settlement_paybill} "
            f"acct {operator.settlement_paybill_account}"
        )
    elif method == Settlement.BANK:
        fields.update(
            bank_name=operator.payout_bank_name,
            bank_account_number=operator.payout_bank_account_number,
            bank_account_name=operator.payout_bank_account_name,
        )
        dest_label = f"{operator.payout_bank_name} {operator.payout_bank_account_number}"
    else:
        raise WalletError("Add your payout account in Settings before withdrawing.")

    from .tariffs import payout_cost

    # The transfer cost the ISP bears. They receive amount MINUS this; the wallet is still
    # debited the full amount, and we remit the cost to the rail (Safaricom / the bank).
    cost = payout_cost(amount, method)
    if cost >= amount:
        raise WalletError("That amount is too small to cover the transfer cost. Withdraw more.")

    with db_transaction.atomic():
        op_locked = type(operator).objects.select_for_update().get(pk=operator.pk)
        # AVAILABLE, not just withdrawable: money we hold MINUS what they owe us. A sale
        # that settled to the ISP's own gateway is money we never received (so it is not
        # withdrawable), and any unpaid platform fee is held back here rather than chased
        # later.
        if amount > available_to_withdraw(op_locked):
            raise WalletError("Withdrawal exceeds your available balance.")
        payout = Payout.objects.create(
            operator=op_locked,
            amount=amount,
            requested_by=user,
            platform_cost=cost,
            # An unconfirmed destination gets a code riding along with the money.
            # Free to send, and it proves the payout actually landed.
            confirmation_code=(
                "" if op_locked.settlement_verified_at else new_confirmation_code()
            ),
            **fields,
        )
        LedgerEntry.objects.create(
            operator=op_locked,
            entry_type=LedgerEntry.Type.PAYOUT,
            amount=-amount,
            payout=payout,
            memo=(
                f"Withdrawal ({method}) to {dest_label} — KSh {amount} "
                f"(KSh {cost} transfer cost, KSh {payout.net_amount} received)"
            ),
        )
    audit("payout_requested", operator=operator, actor=user, target=payout,
          amount=str(amount), cost=str(cost), net=str(payout.net_amount), method=method)
    if method in (Payout.Method.MPESA, Payout.Method.PAYBILL):
        # Sent at once if automatic payouts allow it; the task re-checks every rule.
        from .tasks import send_payout_task

        db_transaction.on_commit(lambda: send_payout_task.delay(payout.pk))
    return payout


def payout_quote(operator, amount: Decimal) -> dict:
    """What a withdrawal WOULD cost, for the console to show before the ISP commits: the amount,
    the transfer cost they'll bear, what actually reaches them, and WHERE it's going. No money
    moves. The rail (and so the cost) follows the verified settlement account — the ISP never
    picks a method at withdrawal time."""
    from .tariffs import payout_cost

    # The rail is whatever their settlement account is; default to M-Pesa's schedule
    # until they've set one up (the withdraw call will refuse anyway).
    method = operator.settlement_method or "mpesa"
    amount = Decimal(amount or 0).quantize(Decimal("0.01"))
    cost = payout_cost(amount, method) if amount > 0 else Decimal("0.00")
    where = "your bank" if method == "bank" else "Safaricom"
    return {
        "amount": str(amount),
        "cost": str(cost),
        "net": str(max(Decimal("0.00"), amount - cost)),
        "cost_destination": where,
        "destination": operator.settlement_destination,
        "has_account": operator.has_settlement_account,
        "note": (
            f"The KSh {cost} transfer cost is charged by {where} to move the money — it is not a "
            "WIFI.OS charge. You receive the amount minus this cost."
        ),
    }


def mark_payout_paid(payout: Payout, *, by, mpesa_reference: str) -> Payout:
    """Record that a requested payout was actually sent, with the transfer's reference.

    The status check happens UNDER A ROW LOCK. Without it, "paid" racing "reject" (two
    tabs, a double click) could both pass the check: the payout ends up paid AND its funds
    credited back to the wallet, money the ISP could then withdraw a second time."""
    with db_transaction.atomic():
        locked = Payout.objects.select_for_update().get(pk=payout.pk)
        # SENDING too: the owner settles a send Safaricom never answered, from the statement.
        if not locked.is_open:
            raise WalletError(f"Payout is already {locked.status}.")
        ref = normalize_payout_reference(mpesa_reference, locked.method)
        if Payout.objects.filter(mpesa_reference=ref).exclude(pk=locked.pk).exists():
            raise PayoutReferenceError(
                f"{ref} is already recorded on another payout. One transfer can only settle "
                "one withdrawal: check the code against your statement."
            )
        locked.status = Payout.Status.PAID
        locked.processed_by = by
        locked.processed_at = timezone.now()
        locked.mpesa_reference = ref
        locked.save(
            update_fields=[
                "status", "processed_by", "processed_at", "mpesa_reference", "updated_at"
            ]
        )
    audit("payout_paid", operator=locked.operator, actor=by, target=locked, ref=ref,
          amount=str(locked.amount), net=str(locked.net_amount))
    return locked


def reject_payout(payout: Payout, *, by, note: str) -> Payout:
    """Rejecting returns the held funds to the wallet: EXACTLY ONCE.

    The status check and the refund happen under one row lock. Without it two rejects at
    the same instant each saw "requested" and each credited the full amount back, money
    created from nothing that the ISP could withdraw."""
    with db_transaction.atomic():
        locked = Payout.objects.select_for_update().get(pk=payout.pk)
        # SENDING too: the owner settles a send Safaricom never answered, from the statement.
        if not locked.is_open:
            raise WalletError(f"Payout is already {locked.status}.")
        locked.status = Payout.Status.REJECTED
        locked.processed_by = by
        locked.processed_at = timezone.now()
        locked.note = note
        locked.save(update_fields=["status", "processed_by", "processed_at", "note", "updated_at"])
        LedgerEntry.objects.create(
            operator=locked.operator,
            entry_type=LedgerEntry.Type.ADJUSTMENT,
            amount=locked.amount,
            payout=locked,
            memo=f"Payout rejected: {note}"[:200],
        )
    audit("payout_rejected", operator=locked.operator, actor=by, target=locked, note=note,
          amount=str(locked.amount))
    return locked


def adjust_wallet(operator, *, amount: Decimal, reason: str, actor) -> LedgerEntry:
    """Platform-owner manual wallet correction: credit (+) or debit (-) an ISP's wallet with
    an audited reason. NOT a cash movement — it moves the ledger balance (hence what we owe
    the ISP and what they can withdraw), so it's owner-gated and always recorded. A positive
    amount gives them money (goodwill, a fee waiver); a negative one takes it (an error fix)."""
    amount = Decimal(amount)
    if amount == 0:
        raise WalletError("An adjustment must be a non-zero amount.")
    if not (reason or "").strip():
        raise WalletError("An adjustment needs a reason — it is recorded against your name.")
    entry = LedgerEntry.objects.create(
        operator=operator,
        entry_type=LedgerEntry.Type.ADJUSTMENT,
        amount=amount,
        memo=f"Manual adjustment: {reason.strip()}"[:200],
    )
    audit("wallet_adjusted", operator=operator, actor=actor, target=operator,
          amount=str(amount), reason=reason.strip())
    return entry


@db_transaction.atomic
def settle_from_wallet(operator, *, actor=None) -> dict:
    """Apply an ISP's HELD (custody) balance against what they owe us — the netting done when
    a tenant is offboarded, so the fee is collected from money we already hold instead of
    chased after they've gone.

    Moves the recoverable amount OUT of the wallet (we stop owing it) and credits the platform
    account (clearing that much debt). What's left splits cleanly: `net_settlement` is what we
    still owe THEM to pay out; `residual_owed` is the bad debt we could NOT cover — the only
    figure a human ever has to follow up on. Idempotent-safe to call once at completion."""
    from apps.billing import platform_account

    debt = platform_account.debt(operator)
    held = withdrawable_balance(operator)
    recoverable = min(held, debt)
    if recoverable > 0:
        LedgerEntry.objects.create(
            operator=operator,
            entry_type=LedgerEntry.Type.ADJUSTMENT,
            amount=-recoverable,
            memo="Offboarding: held balance applied to outstanding platform fees",
        )
        platform_account.grant(
            operator, recoverable, memo="Offboarding: held balance applied to fees"
        )
        audit("offboarding_fees_settled", operator=operator, actor=actor, target=operator,
              recovered=str(recoverable), debt_before=str(debt), held_before=str(held))
    return {
        "debt_before": debt,
        "held_before": held,
        "fees_recovered": recoverable,
        "residual_owed": max(Decimal("0.00"), debt - held),
        "net_settlement": held - recoverable,  # still owed to the ISP → pay out
    }


def charge_monthly_base_fees() -> int:
    """Beat task body (1st of month): deduct each active tenant's base fee.
    Idempotent per (operator, month) via DB constraint."""
    from apps.core.models import Operator

    from .models import PlatformLedgerEntry
    from .platform_account import accrue_fee

    period = timezone.localdate().strftime("%Y-%m")
    charged = 0
    operators = list(
        Operator.objects.filter(
            status=Operator.Status.ACTIVE, base_fee__gt=0,
            is_platform_owned=False, is_demo=False,
        )
    )
    for operator in operators:
        fee = operator.effective_base_fee
        if fee <= 0:
            continue
        if operator.in_base_fee_trial():
            continue  # first month free — base fee not yet started
        # Onto the platform account (what they owe us). accrue_fee is idempotent per
        # (operator, month), so a re-run of the beat task cannot double-charge.
        if accrue_fee(
            operator, fee, reason=PlatformLedgerEntry.Reason.BASE_FEE, period=period,
            memo=f"Platform subscription {period}",
        ):
            charged += 1
    return charged
