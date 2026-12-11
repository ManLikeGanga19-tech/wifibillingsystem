"""Reading statement CSVs (M-Pesa organisation portal, I&M / other bank exports).

Exports differ by provider and by version, so columns are found by NAME (a list of known
headings per field), the header row is found wherever it is (portal exports put account
details above the table), and anything we can't read with certainty is REFUSED with a clear
message rather than half-imported. A reconciliation built on a misread file is worse than
none.
"""

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone

FIELD_ALIASES = {
    "reference": ["receipt no.", "receipt no", "receipt number", "receipt", "transaction id",
                  "trans id", "reference", "reference no", "reference number", "ref",
                  "transaction reference", "bank reference", "cheque/ref no", "ref no"],
    "time": ["completion time", "transaction time", "transaction date", "trans date",
             "date", "value date", "posting date", "booking date"],
    "details": ["details", "description", "narration", "narrative", "particulars",
                "transaction details", "remarks"],
    "paid_in": ["paid in", "money in", "credit", "credits", "credit amount", "deposit",
                "deposits", "cr"],
    "withdrawn": ["withdrawn", "withdrawal", "withdrawals", "money out", "debit", "debits",
                  "debit amount", "dr"],
    "amount": ["amount", "transaction amount"],
    "balance": ["balance", "running balance", "book balance", "ledger balance"],
    "status": ["transaction status", "status"],
    "other_party": ["other party info", "other party", "beneficiary", "counterparty"],
    "account_ref": ["a/c no.", "a/c no", "account no", "account number", "bill ref",
                    "bill reference", "account"],
}
REQUIRED = ("reference", "time")

DATE_FORMATS = [
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d.%m.%Y %H:%M:%S",
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y", "%d-%b-%y",
    "%d %B %Y",
]


class StatementError(Exception):
    """The file can't be read with certainty. Nothing was imported."""


@dataclass
class ParsedLine:
    line_no: int
    reference: str
    occurred_at: datetime
    description: str
    other_party: str
    account_ref: str
    paid_in: Decimal
    withdrawn: Decimal
    balance: Decimal | None


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").strip().lower().lstrip("﻿"))


def money(raw) -> Decimal | None:
    """'1,234.50' / 'KES 1,234.50' / '(500.00)' / '-500' -> Decimal; blank -> None."""
    s = str(raw or "").strip()
    if not s or s in ("-", "--"):
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^\d.\-]", "", s)
    if s in ("", "-", ".", "-."):
        return None
    try:
        value = Decimal(s)
    except InvalidOperation as exc:
        raise StatementError(f"Unreadable amount '{raw}'.") from exc
    return -abs(value) if negative else value


def when(raw) -> datetime:
    s = str(raw or "").strip()
    for fmt in DATE_FORMATS:
        try:
            naive = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return timezone.make_aware(naive, timezone.get_current_timezone())
    raise StatementError(f"Unreadable date '{raw}'.")


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]]:
    for i, row in enumerate(rows[:40]):
        names = [_norm(c) for c in row]
        cols = {}
        for field, aliases in FIELD_ALIASES.items():
            for alias in aliases:
                if alias in names:
                    cols[field] = names.index(alias)
                    break
        has_money = "amount" in cols or "paid_in" in cols or "withdrawn" in cols
        if all(f in cols for f in REQUIRED) and has_money:
            return i, cols
    raise StatementError(
        "Couldn't find the statement table. It needs a receipt/reference column, a date "
        "column, and paid-in/withdrawn (or credit/debit, or amount) columns. Export the "
        "statement as CSV from the M-Pesa portal or your online banking."
    )


def parse_statement(content: str) -> list[ParsedLine]:
    if not content or not content.strip():
        raise StatementError("The file is empty.")
    try:
        dialect = csv.Sniffer().sniff(content[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(content), dialect))
    header_at, cols = _find_header(rows)

    def cell(row, field):
        i = cols.get(field)
        return row[i] if i is not None and i < len(row) else ""

    out = []
    for n, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        if not any((c or "").strip() for c in row):
            continue
        reference = cell(row, "reference").strip().upper()
        if not reference:
            continue  # sub-total / footer rows
        status = cell(row, "status").strip().lower()
        if status and status not in ("completed", "complete", "success", "successful"):
            continue  # failed / reversed attempts never moved money
        paid_in = money(cell(row, "paid_in")) or Decimal("0")
        withdrawn = money(cell(row, "withdrawn")) or Decimal("0")
        if "amount" in cols and not paid_in and not withdrawn:
            amount = money(cell(row, "amount")) or Decimal("0")
            paid_in, withdrawn = (amount, Decimal("0")) if amount > 0 else (Decimal("0"), -amount)
        paid_in, withdrawn = abs(paid_in), abs(withdrawn)
        if paid_in and withdrawn:
            raise StatementError(f"Row {n} has both money in and money out; can't read it.")
        if not paid_in and not withdrawn:
            continue
        out.append(ParsedLine(
            line_no=n,
            reference=reference[:60],
            occurred_at=when(cell(row, "time")),
            description=cell(row, "details").strip()[:255],
            other_party=cell(row, "other_party").strip()[:160],
            account_ref=cell(row, "account_ref").strip().upper()[:60],
            paid_in=paid_in,
            withdrawn=withdrawn,
            balance=money(cell(row, "balance")),
        ))
    if not out:
        raise StatementError("No money movements found in the file.")
    return out
