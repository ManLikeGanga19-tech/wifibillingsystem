"""Posting recurring costs into Expenses — one row per cost per month.

Entered once on the Expenses page (bandwidth contract, rent, salaries, power), a RecurringCost
becomes an ordinary Expense row on the 1st of each month it runs. Because it lands in Expenses,
everything that already reads Expenses (the month total, the list, the CSV the accountant asks
for, the profit & loss) sees it with no special case.

Idempotent by construction: the (recurring, date) unique constraint means re-running the job,
or two workers racing, can never post a month twice.
"""

from __future__ import annotations

from datetime import date

from django.utils import timezone

from .models import Expense, RecurringCost, _month_index

#: How far back a cost dated in the past is back-filled. A contract started two years ago still
#: shows its real history, without one typo'd year (1925) creating a thousand rows.
MAX_BACKFILL_MONTHS = 24


def add_months(first: date, n: int) -> date:
    y, m = divmod(first.month - 1 + n, 12)
    return date(first.year + y, m + 1, 1)


def _months_due(cost: RecurringCost, today: date) -> list[date]:
    this_month = today.replace(day=1)
    start = max(cost.start_date.replace(day=1), add_months(this_month, -(MAX_BACKFILL_MONTHS - 1)))
    months, m = [], start
    while _month_index(m, this_month) >= 0:
        if cost.runs_in(m):
            months.append(m)
        m = add_months(m, 1)
    return months


def post_cost(cost: RecurringCost, *, today: date | None = None, only_new: bool = False) -> int:
    """Post every month this cost is due up to and including the current one. Returns rows
    created. Months already posted are left exactly as they are (the ISP may have edited them).

    only_new (the daily job): skip months up to `posted_through`, so a posting the ISP deleted
    on purpose is not recreated. Saving the cost (create/edit) posts everything due."""
    today = today or timezone.localdate()
    due = _months_due(cost, today)
    if only_new and cost.posted_through is not None:
        due = [m for m in due if m > cost.posted_through]
    this_month = today.replace(day=1)
    if cost.posted_through != this_month:
        RecurringCost.objects.filter(pk=cost.pk).update(posted_through=this_month)
        cost.posted_through = this_month
    if not due:
        return 0
    posted = set(cost.postings.filter(date__in=due).values_list("date", flat=True))
    rows = [
        Expense(
            operator_id=cost.operator_id,
            recurring=cost,
            date=m,
            category=cost.category,
            description=cost.description,
            amount=cost.amount,
            router_id=cost.router_id,
            created_by_id=cost.created_by_id,
        )
        for m in due
        if m not in posted
    ]
    Expense.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


def sync_after_edit(
    cost: RecurringCost, *, today: date | None = None, backfill: bool = False
) -> None:
    """After the ISP edits a recurring cost: this month's posting takes the new figures (the edit
    is usually 'the bill changed'), months after a new end date are removed, and anything newly
    due is posted. Past months are history and are never rewritten. `backfill` (the start date
    moved earlier) also posts the earlier months now in range."""
    today = today or timezone.localdate()
    this_month = today.replace(day=1)
    postings = cost.postings.all()
    if cost.end_date is not None:
        # Postings are dated the 1st, so a month runs iff its 1st is on/before the end date.
        postings.filter(date__gt=cost.end_date).delete()
    # A start date moved later removes postings from before it.
    postings.filter(date__lt=cost.start_date.replace(day=1)).delete()
    postings.filter(date=this_month).update(
        category=cost.category,
        description=cost.description,
        amount=cost.amount,
        router_id=cost.router_id,
    )
    if backfill:
        post_cost(cost, today=today)
    else:
        post_cost(cost, today=today, only_new=True)


def post_all(*, today: date | None = None) -> int:
    """The daily job: post what's due for every ISP's running costs."""
    today = today or timezone.localdate()
    created = 0
    qs = RecurringCost.objects.filter(start_date__lte=today).exclude(
        end_date__lt=today.replace(day=1)
    )
    for cost in qs.iterator():
        created += post_cost(cost, today=today, only_new=True)
    return created
