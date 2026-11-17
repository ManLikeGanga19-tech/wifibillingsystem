"""Statement reconciliation: our books against the money that actually moved."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing.models import Payout
from apps.billing.services import (
    WalletError,
    credit_sale,
    mark_payout_paid,
    request_payout,
    withdrawable_balance,
)
from apps.payments.c2b import process_c2b_confirmation
from apps.payments.models import Transaction
from apps.reconciliation.engine import import_statement, resolve
from apps.reconciliation.models import ReconException, StatementLine
from apps.reconciliation.parsing import StatementError, parse_statement

from .factories import OperatorFactory, PppoeClientFactory, TransactionFactory, UserFactory

pytestmark = pytest.mark.django_db

HEADER = ("Receipt No.,Completion Time,Initiation Time,Details,Transaction Status,Paid In,"
          "Withdrawn,Balance,Balance Confirmed,Reason Type,Other Party Info,"
          "Linked Transaction ID,A/C No.")


def _t(minutes=0):
    return (timezone.localtime() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def mpesa(rows, preamble=True):
    lines = ["Account Name,DANAMO TECH LTD", "Short Code,600000", ""] if preamble else []
    lines.append(HEADER)
    for r in rows:
        ref, mins, details, paid_in, withdrawn, bal = r
        lines.append(f'{ref},{_t(mins)},{_t(mins)},{details},Completed,"{paid_in}","{withdrawn}",'
                     f'"{bal}",true,{details},2547****678 - JANE,,')
    return "\n".join(lines) + "\n"


def owner():
    return UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_OWNER)


def imp(content, source="mpesa"):
    return import_statement(source=source, content=content, filename="s.csv",
                            account_label="Paybill", user=owner())


def _hotspot(op, receipt, amount="100.00"):
    op.hotspot_commission_pct = Decimal("0")
    op.save()
    tx = TransactionFactory(operator=op, amount=Decimal(amount), mpesa_receipt=receipt,
                            status=Transaction.Status.SUCCESS, settlement="platform")
    credit_sale(tx)
    return tx


@pytest.fixture
def two_isps():
    return (OperatorFactory(slug="rec-alpha", name="Alpha"),
            OperatorFactory(slug="rec-bravo", name="Bravo"))


# ===================================================================================
#  Reading files
# ===================================================================================


class TestParsing:
    def test_mpesa_portal_export_with_preamble_commas_and_failed_rows(self):
        content = mpesa([("QAA1111111", -5, "Pay Bill Online", "1,250.00", "", "11,250.00")])
        content += f"QBB2222222,{_t()},{_t()},Pay Bill Online,Failed,\"500.00\",,,,,,,\n"
        lines = parse_statement(content)
        assert len(lines) == 1  # the failed attempt never moved money
        assert lines[0].reference == "QAA1111111" and lines[0].paid_in == Decimal("1250.00")
        assert lines[0].balance == Decimal("11250.00")

    def test_bank_export_with_debit_credit_columns(self):
        content = ("Date,Narration,Reference,Debit,Credit,Balance\n"
                   "17/11/2026 09:00,MPESA SETTLEMENT,FT001,,\"50,000.00\",\"90,000.00\"\n"
                   "17/11/2026 10:00,PESALINK TO ACME,FT002,\"1,000.00\",,\"89,000.00\"\n")
        lines = parse_statement(content)
        assert [(ln.paid_in, ln.withdrawn) for ln in lines] == [
            (Decimal("50000.00"), Decimal("0")), (Decimal("0"), Decimal("1000.00"))]

    def test_single_signed_amount_column(self):
        lines = parse_statement("Reference,Date,Amount\nX1,2026-11-17,-250\nX2,2026-11-17,300\n")
        assert (lines[0].withdrawn, lines[1].paid_in) == (Decimal("250"), Decimal("300"))

    @pytest.mark.parametrize("content, msg", [
        ("", "empty"),
        ("Name,Phone\nJane,0712\n", "Couldn't find the statement table"),
        ("Reference,Date,Paid In,Withdrawn\nX1,not-a-date,10,\n", "Unreadable date"),
        ("Reference,Date,Paid In,Withdrawn\nX1,2026-11-17,10,5\n", "both money in and money out"),
    ])
    def test_refuses_what_it_cannot_read_with_certainty(self, content, msg):
        with pytest.raises(StatementError, match=msg):
            parse_statement(content)


# ===================================================================================
#  Matching
# ===================================================================================


class TestMatching:
    def test_a_matched_hotspot_payment_releases_its_held_money(self, two_isps):
        a, _ = two_isps
        tx = _hotspot(a, "QAA0000001")
        assert withdrawable_balance(a) == Decimal("0.00")  # held (step 3)
        s = imp(mpesa([("QAA0000001", 0, "Pay Bill Online", "100.00", "", "100.00")]))
        assert s.summary["matched"] == 1
        tx.refresh_from_db()
        assert tx.verified_at and "statement" in tx.verification_note
        assert withdrawable_balance(a) == Decimal("100.00")

    def test_a_matched_paybill_payment_releases_its_held_money(self):
        c = PppoeClientFactory(balance=Decimal("-2000"))
        process_c2b_confirmation({"TransID": "RKA0000001", "BillRefNumber": c.account_number,
                                  "TransAmount": "2000"})
        assert withdrawable_balance(c.operator) == Decimal("0.00")
        imp(mpesa([("RKA0000001", 0, "Pay Bill", "2,000.00", "", "2,000.00")]))
        assert withdrawable_balance(c.operator) == Decimal("2000.00")

    def test_a_different_amount_flags_and_pauses_only_that_isps_withdrawals(self, two_isps):
        a, b = two_isps
        _hotspot(a, "QAA0000002")
        _hotspot(b, "QBB0000002")
        s = imp(mpesa([("QAA0000002", 0, "Pay Bill Online", "10.00", "", "10.00"),
                       ("QBB0000002", 1, "Pay Bill Online", "100.00", "", "110.00")]))
        assert s.summary["mismatch"] == 1 and s.summary["matched"] == 1
        flag = ReconException.objects.get(kind="mismatch")
        assert flag.operator == a and "we recorded KSh 100.00" in flag.detail
        with pytest.raises(WalletError, match="paused"):
            request_payout(operator=a, amount=Decimal("100"), user=UserFactory(operator=a))
        # Bravo is untouched: its money matched and it can withdraw.
        assert withdrawable_balance(b) == Decimal("100.00")

    def test_money_in_we_never_recorded_is_flagged(self):
        s = imp(mpesa([("QZZ9999999", 0, "Pay Bill Online", "500.00", "", "500.00")]))
        assert s.summary["unknown"] == 1
        assert ReconException.objects.get(kind="unknown_in").operator is None

    def test_a_payment_missing_from_the_statement_is_flagged_then_cleared_when_it_appears(
        self, two_isps
    ):
        a, _ = two_isps
        tx = _hotspot(a, "QAA0000003")
        Transaction.objects.filter(pk=tx.pk).update(
            created_at=timezone.now() - timedelta(minutes=30)
        )
        # A statement covering that time WITHOUT the payment...
        imp(mpesa([("QXX0000001", -40, "Pay Bill Online", "5.00", "", "5.00"),
                    ("QXX0000002", 0, "Pay Bill Online", "5.00", "", "10.00")]))
        missing = ReconException.objects.get(kind="missing", reference="QAA0000003")
        assert missing.operator == a and missing.resolved_at is None
        # ...then a later statement that has it clears the flag by itself.
        imp(mpesa([("QAA0000003", -30, "Pay Bill Online", "100.00", "", "110.00")]))
        missing.refresh_from_db()
        assert missing.resolved_at is not None and "Found on statement" in missing.resolution_note

    def test_receiptless_recovered_payment_matches_only_when_unambiguous(self, two_isps):
        a, _ = two_isps
        tx = _hotspot(a, "", amount="50.00")
        imp(mpesa([("QRL0000001", 0, "Pay Bill Online", "50.00", "", "50.00")]))
        tx.refresh_from_db()
        assert tx.mpesa_receipt == "QRL0000001" and tx.verified_at
        # Two same-amount receipt-less payments: never guess.
        _hotspot(a, "", amount="70.00")
        _hotspot(a, "", amount="70.00")
        s = imp(mpesa([("QRL0000002", 0, "Pay Bill Online", "70.00", "", "120.00")]))
        assert s.summary["unknown"] == 1

    def test_charges_and_transfers_to_our_bank_are_labelled_not_flagged(self):
        s = imp(mpesa([("QCH0000001", 0, "Business Pay Bill Charge", "", "15.00", "985.00"),
                       ("QSW0000001", 1, "Funds Transfer to Bank I&M", "", "900.00", "85.00")]))
        assert s.summary["ignored"] == 2
        assert not ReconException.objects.exists()

    def test_same_file_twice_is_refused_and_overlaps_are_stored_once(self, two_isps):
        a, _ = two_isps
        _hotspot(a, "QAA0000004")
        content = mpesa([("QAA0000004", 0, "Pay Bill Online", "100.00", "", "100.00")])
        imp(content)
        with pytest.raises(StatementError, match="already imported"):
            imp(content)
        overlap = mpesa([("QAA0000004", 0, "Pay Bill Online", "100.00", "", "100.00"),
                         ("QAA0000005", 1, "Pay Bill Online", "1.00", "", "101.00")],
                        preamble=False)
        s = imp(overlap)
        assert s.summary["duplicates_skipped"] == 1
        assert StatementLine.objects.filter(reference="QAA0000004").count() == 1

    def test_shortfall_when_the_account_cannot_cover_what_we_owe(self, two_isps):
        a, _ = two_isps
        _hotspot(a, "QAA0000006", amount="5000.00")
        imp(mpesa([("QAA0000006", 0, "Pay Bill Online", "5,000.00", "", "1,000.00")]))
        assert ReconException.objects.filter(kind="shortfall").exists()


class TestPayoutsAgainstTheStatement:
    def _paid_payout(self, op, ref):
        op.hotspot_commission_pct = Decimal("0")
        op.save()
        tx = TransactionFactory(operator=op, amount=Decimal("1000.00"), mpesa_receipt=f"IN{ref}")
        credit_sale(tx)
        Transaction.objects.filter(pk=tx.pk).update(verified_at=timezone.now())
        from apps.billing.models import LedgerEntry
        LedgerEntry.objects.filter(transaction=tx).update(verified_at=timezone.now())
        p = request_payout(operator=op, amount=Decimal("500.00"), user=UserFactory(operator=op))
        return mark_payout_paid(p, by=owner(), mpesa_reference=ref)

    def test_a_payout_on_the_statement_matches(self, two_isps):
        a, _ = two_isps
        p = self._paid_payout(a, "SPA0000001")
        s = imp(mpesa(
            [("SPA0000001", 0, "Business Payment to ISP", "", str(p.net_amount), "1.00")]
        ))
        assert s.summary["matched"] == 1

    def test_money_out_that_is_not_a_payout_is_flagged(self):
        s = imp(mpesa([("SXX0000001", 0, "Business Payment to 0712", "", "3,000.00", "0.00")]))
        assert ReconException.objects.get(kind="unknown_out").amount == Decimal("3000.00")
        assert s.summary["unknown"] == 1

    def test_a_payout_marked_paid_but_not_on_the_statement_pauses_that_isp(self, two_isps):
        a, b = two_isps
        p = self._paid_payout(a, "SPA0000002")
        Payout.objects.filter(pk=p.pk).update(processed_at=timezone.now() - timedelta(minutes=20))
        imp(mpesa([("QXX0000003", -30, "Pay Bill Online", "5.00", "", "5.00"),
                    ("QXX0000004", 0, "Pay Bill Online", "5.00", "", "10.00")]))
        flag = ReconException.objects.get(kind="missing", reference="SPA0000002")
        assert flag.operator == a
        from apps.reconciliation.engine import blocking_flags
        assert blocking_flags(a).exists() and not blocking_flags(b).exists()
        # The owner resolves it (with a note) and withdrawals resume.
        with pytest.raises(StatementError):
            resolve(flag, actor=owner(), note="")
        resolve(flag, actor=owner(), note="Sent from the other paybill; seen on its statement")
        assert not blocking_flags(a).exists()


# ===================================================================================
#  API
# ===================================================================================


def _api(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


class TestApi:
    def test_only_the_owner_imports_and_resolves(self, two_isps):
        a, _ = two_isps
        body = {"source": "mpesa", "filename": "s.csv",
                "content": mpesa([("QZZ0000009", 0, "Pay Bill Online", "5.00", "", "5.00")])}
        url = "/api/v1/reconciliation/statements/"
        support = UserFactory(operator=None, is_staff=True, role=Role.PLATFORM_SUPPORT)
        isp = UserFactory(operator=a, is_staff=True, role=Role.TENANT_OWNER)
        assert _api(isp).post(url, body, format="json").status_code == 403
        assert _api(support).post(url, body, format="json").status_code == 403
        assert _api(isp).get(url).status_code == 403
        assert _api(support).get(url).status_code == 200
        boss = owner()
        resp = _api(boss).post(url, body, format="json")
        assert resp.status_code == 201 and resp.data["summary"]["unknown"] == 1
        bad = _api(boss).post(url, {**body, "content": "nonsense"}, format="json")
        assert bad.status_code == 400
        flag = _api(support).get("/api/v1/reconciliation/flags/").data["results"][0]
        rurl = f"/api/v1/reconciliation/flags/{flag['id']}/resolve/"
        assert _api(support).post(rurl, {"note": "checked"}).status_code == 403
        assert _api(boss).post(rurl, {"note": ""}).status_code == 400
        assert _api(boss).post(rurl, {"note": "Customer topped up by mistake"}).status_code == 200
