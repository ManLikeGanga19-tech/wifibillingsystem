"""Match a statement against our books, flag every disagreement, never guess.

Matching rules (exact reference AND exact amount; anything less is a flag, not a match):

  M-Pesa statement
    money in   -> hotspot Transaction (by M-Pesa receipt) or paybill C2BPayment (by TransID).
                  A hotspot payment recovered by query has no receipt; it matches only when
                  exactly ONE same-amount, receipt-less payment sits within 15 minutes.
                  A match VERIFIES the payment (its held money becomes withdrawable).
    money out  -> Payout (by the transfer reference recorded when it was marked paid), for the
                  amount sent (net of the transfer cost) or the gross amount.
    charges / transfers to our bank -> labelled, not flagged.
  Bank statement
    money out  -> bank Payout (by reference). Money in -> labelled (customer money arrives via
                  M-Pesa; bank credits are our own transfers).

  Then, for the statement's period: every one of OUR platform payments and payouts with no
  statement line is flagged MISSING (the clearest sign of a fake or mis-recorded payment).
  And the closing balance must cover what we owe ISPs, or it is flagged SHORTFALL.
"""

import hashlib
import logging
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError
from django.db import transaction as db_transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.services import audit

from .models import ReconException, StatementImport, StatementLine
from .parsing import StatementError, parse_statement

logger = logging.getLogger(__name__)

CHARGE_WORDS = ("charge", " fee", "fees", "commission", "excise", "tariff")
SWEEP_OUT_WORDS = ("to bank", "transfer to", "funds transfer", "settlement", "sweep",
                   "withdraw to", "b2b transfer to")
SWEEP_IN_WORDS = ("mpesa", "m-pesa", "safaricom")
#: Records younger than this at the statement's end may not have reached it yet.
SETTLE_GRACE = timedelta(minutes=5)
#: Window for matching a receipt-less (query-recovered) hotspot payment by amount.
RECEIPTLESS_WINDOW = timedelta(minutes=15)


# ---- import ------------------------------------------------------------------------


def import_statement(*, source: str, content: str, filename: str, account_label: str,
                     user) -> StatementImport:
    if source not in StatementImport.Source.values:
        raise StatementError("Choose the statement type: M-Pesa or bank.")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    earlier = StatementImport.objects.filter(sha256=digest).first()
    if earlier:
        raise StatementError(f"This exact file was already imported (statement #{earlier.pk}).")
    parsed = parse_statement(content)

    with db_transaction.atomic():
        ordered = sorted(parsed, key=lambda p: p.occurred_at)
        closing = next((p.balance for p in reversed(ordered) if p.balance is not None), None)
        imp = StatementImport.objects.create(
            source=source, filename=filename[:200], account_label=account_label[:80],
            sha256=digest, period_start=ordered[0].occurred_at, period_end=ordered[-1].occurred_at,
            closing_balance=closing, row_count=len(parsed), uploaded_by=user,
        )
        new = 0
        for p in parsed:
            kind = _classify(source, p)
            try:
                with db_transaction.atomic():
                    line = StatementLine.objects.create(
                        statement=imp, source=source, line_no=p.line_no, reference=p.reference,
                        occurred_at=p.occurred_at, description=p.description,
                        other_party=p.other_party, account_ref=p.account_ref,
                        paid_in=p.paid_in, withdrawn=p.withdrawn, balance=p.balance,
                        kind=kind, match=StatementLine.Match.UNKNOWN,
                    )
            except IntegrityError:
                continue  # the same movement, already in an earlier (overlapping) statement
            new += 1
            _match(imp, line)
        imp.new_rows = new
        _flag_missing(imp)
        _check_balance(imp)
        imp.summary = summarize(imp)
        imp.save(update_fields=["new_rows", "summary"])
    audit("statement_imported", actor=user, target=imp, source=source, rows=len(parsed),
          new=new, **{k: v for k, v in imp.summary.items() if isinstance(v, int)})
    return imp


def _classify(source: str, p) -> str:
    text = f" {p.description} {p.other_party} ".lower()
    K = StatementLine.Kind
    if p.withdrawn:
        if any(w in text for w in CHARGE_WORDS):
            return K.CHARGE
        if source == StatementImport.Source.MPESA and any(w in text for w in SWEEP_OUT_WORDS):
            return K.SWEEP
        return K.OUTFLOW
    if source == StatementImport.Source.BANK and any(w in text for w in SWEEP_IN_WORDS):
        return K.SWEEP
    return K.INFLOW


# ---- per-line matching -------------------------------------------------------------


def _flag(kind, reference, *, amount, detail, operator=None, imp=None, line=None):
    exc, _ = ReconException.objects.get_or_create(
        kind=kind, reference=reference[:80], resolved_at__isnull=True,
        defaults={"amount": amount, "detail": detail[:255], "operator": operator,
                  "statement": imp, "line": line},
    )
    return exc


def _resolve_missing(keys, imp):
    ReconException.objects.filter(
        kind=ReconException.Kind.MISSING, reference__in=[k for k in keys if k],
        resolved_at__isnull=True,
    ).update(resolved_at=timezone.now(), resolution_note=f"Found on statement #{imp.pk}")


def _match(imp, line):
    from apps.billing.models import Payout
    from apps.payments.models import C2BPayment, Transaction
    from apps.payments.verification import verify_from_statement

    K, M = StatementLine.Kind, StatementLine.Match

    if line.kind in (K.CHARGE, K.SWEEP, K.OTHER):
        line.match = M.IGNORED
        line.note = "Provider charge" if line.kind == K.CHARGE else "Own-account transfer"
        line.save(update_fields=["match", "note"])
        return

    if line.kind == K.INFLOW:
        if imp.source == StatementImport.Source.BANK:
            line.match, line.note = M.IGNORED, "Bank credit (customer money arrives via M-Pesa)"
            line.save(update_fields=["match", "note"])
            return
        tx = Transaction.objects.filter(mpesa_receipt=line.reference).first()
        c2b = None if tx else C2BPayment.objects.filter(trans_id=line.reference).first()
        if tx is None and c2b is None:
            tx = _receiptless_candidate(line)
            if tx is not None:
                Transaction.objects.filter(pk=tx.pk).update(mpesa_receipt=line.reference)
        record = tx or c2b
        if record is None:
            line.match = M.UNKNOWN
            line.save(update_fields=["match"])
            _flag(ReconException.Kind.UNKNOWN_IN, line.reference, amount=line.paid_in, imp=imp,
                  line=line, detail=f"KSh {line.paid_in} received with no matching payment")
            return
        line.transaction, line.c2b_payment = tx, c2b
        if record.amount != line.paid_in:
            line.match = M.MISMATCH
            line.save(update_fields=["match", "transaction", "c2b_payment"])
            _flag(ReconException.Kind.MISMATCH, line.reference, amount=line.paid_in, imp=imp,
                  line=line, operator=record.operator,
                  detail=f"Statement shows KSh {line.paid_in}; we recorded KSh {record.amount}")
            return
        line.match = M.MATCHED
        line.save(update_fields=["match", "transaction", "c2b_payment"])
        verify_from_statement(transaction=tx, c2b_payment=c2b, statement_id=imp.pk)
        _resolve_missing([line.reference, f"stk:{tx.pk}" if tx else ""], imp)
        return

    # money out
    payout = Payout.objects.filter(mpesa_reference=line.reference).first()
    if payout is None:
        line.match = M.UNKNOWN
        line.save(update_fields=["match"])
        _flag(ReconException.Kind.UNKNOWN_OUT, line.reference, amount=line.withdrawn, imp=imp,
              line=line,
              detail=f"KSh {line.withdrawn} left the account and isn't a recorded payout")
        return
    line.payout = payout
    ok_amount = line.withdrawn in (payout.net_amount, payout.amount)
    if not ok_amount or payout.status != Payout.Status.PAID:
        line.match = M.MISMATCH
        line.save(update_fields=["match", "payout"])
        why = (f"Statement shows KSh {line.withdrawn}; payout was KSh {payout.amount} "
               f"(KSh {payout.net_amount} after transfer cost)") if not ok_amount else (
            f"Money was sent but the payout is {payout.status}")
        _flag(ReconException.Kind.MISMATCH, line.reference, amount=line.withdrawn, imp=imp,
              line=line, operator=payout.operator, detail=why)
        return
    line.match = M.MATCHED
    line.save(update_fields=["match", "payout"])
    _resolve_missing([line.reference], imp)


def _receiptless_candidate(line):
    from apps.payments.models import Transaction

    if not line.occurred_at:
        return None
    cands = list(Transaction.objects.filter(
        mpesa_receipt="", status__in=Transaction.SUCCESS_STATUSES, settlement="platform",
        amount=line.paid_in,
        created_at__gte=line.occurred_at - RECEIPTLESS_WINDOW,
        created_at__lte=line.occurred_at + RECEIPTLESS_WINDOW,
    )[:2])
    return cands[0] if len(cands) == 1 else None  # ambiguous = no match, never a guess


# ---- what the statement SHOULD have contained ----------------------------------------


def _flag_missing(imp):
    from apps.billing.models import Payout
    from apps.payments.models import C2BPayment, Transaction

    start, end = imp.period_start, imp.period_end - SETTLE_GRACE
    if not start or end <= start:
        return
    linked_tx = StatementLine.objects.filter(transaction__isnull=False).values("transaction")
    linked_c2b = StatementLine.objects.filter(c2b_payment__isnull=False).values("c2b_payment")
    linked_payout = StatementLine.objects.filter(payout__isnull=False).values("payout")

    if imp.source == StatementImport.Source.MPESA:
        for tx in Transaction.objects.filter(
            status__in=Transaction.SUCCESS_STATUSES, settlement="platform",
            created_at__gte=start, created_at__lte=end,
        ).exclude(pk__in=linked_tx).select_related("operator"):
            _flag(ReconException.Kind.MISSING, tx.mpesa_receipt or f"stk:{tx.pk}",
                  amount=tx.amount, operator=tx.operator, imp=imp,
                  detail=f"Hotspot payment KSh {tx.amount} ({tx.phone}) is not on the statement")
        for p in C2BPayment.objects.filter(
            method=C2BPayment.Method.PAYBILL, received_at__gte=start, received_at__lte=end,
        ).exclude(pk__in=linked_c2b).select_related("operator"):
            _flag(ReconException.Kind.MISSING, p.trans_id, amount=p.amount, operator=p.operator,
                  imp=imp, detail=f"Paybill payment KSh {p.amount} is not on the statement")
        methods = (Payout.Method.MPESA, Payout.Method.PAYBILL)
    else:
        methods = (Payout.Method.BANK,)
    for payout in Payout.objects.filter(
        status=Payout.Status.PAID, method__in=methods,
        processed_at__gte=start, processed_at__lte=end,
    ).exclude(pk__in=linked_payout).select_related("operator"):
        _flag(ReconException.Kind.MISSING, payout.mpesa_reference or f"payout:{payout.pk}",
              amount=payout.amount, operator=payout.operator, imp=imp,
              detail=f"Payout KSh {payout.amount} marked paid ({payout.mpesa_reference}) "
                     "is not on the statement")


def owed_to_isps() -> Decimal:
    """Everything we hold for ISPs, verified or not: the floor the account must cover."""
    from apps.billing.models import LedgerEntry, Settlement

    return LedgerEntry.objects.filter(settlement=Settlement.PLATFORM).aggregate(
        v=Sum("amount"))["v"] or Decimal("0.00")


def _check_balance(imp):
    if imp.source != StatementImport.Source.MPESA or imp.closing_balance is None:
        return
    owed = owed_to_isps()
    if imp.closing_balance < owed:
        _flag(ReconException.Kind.SHORTFALL, f"shortfall:{imp.pk}",
              amount=owed - imp.closing_balance,
              imp=imp, detail=f"Statement closes at KSh {imp.closing_balance} but we owe ISPs "
                              f"KSh {owed}")


def summarize(imp) -> dict:
    lines = StatementLine.objects.filter(statement=imp)
    counts = {m: lines.filter(match=m).count() for m in StatementLine.Match.values}
    return {
        **counts,
        "new_rows": imp.new_rows,
        "duplicates_skipped": imp.row_count - imp.new_rows,
        "money_in": str(lines.aggregate(v=Sum("paid_in"))["v"] or 0),
        "money_out": str(lines.aggregate(v=Sum("withdrawn"))["v"] or 0),
        "open_flags": ReconException.objects.filter(
            statement=imp, resolved_at__isnull=True
        ).count(),
        "closing_balance": str(imp.closing_balance) if imp.closing_balance is not None else None,
        "owed_to_isps": str(owed_to_isps()),
    }


# ---- people ------------------------------------------------------------------------


def blocking_flags(operator):
    return ReconException.objects.filter(
        operator=operator, kind__in=ReconException.BLOCKING, resolved_at__isnull=True
    )


def resolve(exc: ReconException, *, actor, note: str) -> ReconException:
    note = (note or "").strip()
    if len(note) < 4:
        raise StatementError("Explain how it was resolved (it is recorded with your name).")
    with db_transaction.atomic():
        exc = ReconException.objects.select_for_update().get(pk=exc.pk)
        if exc.resolved_at:
            raise StatementError("Already resolved.")
        exc.resolved_at = timezone.now()
        exc.resolved_by = actor
        exc.resolution_note = note[:255]
        exc.save(update_fields=["resolved_at", "resolved_by", "resolution_note"])
    audit("recon_exception_resolved", operator=exc.operator, actor=actor, target=exc,
          kind=exc.kind, reference=exc.reference, note=note)
    return exc
