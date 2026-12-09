"""The ISP's own profit & loss: is the business — or one site of it — making money?

Two views of the same months, because they answer different questions:

  * PROFIT (accrual) — "am I actually making money?" Equipment is spread over its working life
    (depreciation), so buying ten radios in March doesn't make March look like a disaster and
    April look like a goldmine. Gear that goes faulty/retired is written off the month it does.
  * CASH — "where did the money go this month?" Equipment counts in full the month it was bought.

Revenue is the same money the Reports page counts (hotspot sales + matched PPPoE payments).
Costs are the Expenses (which include recurring costs posted monthly), the WIFI.OS platform fees,
and equipment.

Per-site vs company-wide: hotspot sales carry their router, PPPoE payments their client's router,
expenses/equipment an optional site. In a single-site view, costs that belong to no site
(head-office salaries, WIFI.OS fees) are NOT charged to that site — they're reported alongside as
"shared costs", so the figure is the site's contribution, honestly labelled.

Everything is scoped to the one operator passed in. Nothing here reads across tenants.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal

from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from .models import Equipment, Expense, RecurringCost
from .recurring import add_months

#: Longest range one request may ask for — keeps the per-month loops bounded.
MAX_MONTHS = 24

ZERO = Decimal("0")
COST_CATEGORIES = [c for c, _ in Expense.Category.choices]

#: A key for "belongs to no site" in the per-site buckets.
NO_SITE = None


def _aware(d: date) -> datetime:
    return timezone.make_aware(datetime.combine(d, time.min))


def _month(value) -> date:
    """TruncMonth gives a date or an aware datetime depending on the field; normalise."""
    if isinstance(value, datetime):
        value = timezone.localtime(value).date()
    return value.replace(day=1)


def parse_months(params) -> tuple[date, date]:
    """?from=YYYY-MM&to=YYYY-MM -> (first month, last month), month-firsts. Defaults to the
    current month; garbage falls back rather than 500s; capped at MAX_MONTHS; swapped if
    reversed."""
    this_month = timezone.localdate().replace(day=1)

    def _parse(raw, fallback):
        try:
            return datetime.strptime(raw, "%Y-%m").date()
        except (TypeError, ValueError):
            return fallback

    last = _parse(params.get("to"), this_month)
    first = _parse(params.get("from"), last)
    if first > last:
        first, last = last, first
    if (last.year - first.year) * 12 + last.month - first.month >= MAX_MONTHS:
        first = add_months(last, -(MAX_MONTHS - 1))
    return first, last


def _months(first: date, last: date) -> list[date]:
    out, m = [], first
    while m <= last:
        out.append(m)
        m = add_months(m, 1)
    return out


class _Bucket:
    """One (month, site) cell of the books."""

    __slots__ = (
        "hotspot", "pppoe", "costs", "platform_fees", "depreciation", "write_offs",
        "equipment_bought",
    )

    def __init__(self):
        self.hotspot = ZERO
        self.pppoe = ZERO
        self.costs = defaultdict(lambda: ZERO)  # category -> amount (from Expenses)
        self.platform_fees = ZERO
        self.depreciation = ZERO
        self.write_offs = ZERO
        self.equipment_bought = ZERO

    def add(self, other: _Bucket) -> None:
        self.hotspot += other.hotspot
        self.pppoe += other.pppoe
        for k, v in other.costs.items():
            self.costs[k] += v
        self.platform_fees += other.platform_fees
        self.depreciation += other.depreciation
        self.write_offs += other.write_offs
        self.equipment_bought += other.equipment_bought

    @property
    def revenue(self) -> Decimal:
        return self.hotspot + self.pppoe

    @property
    def expenses(self) -> Decimal:
        return sum(self.costs.values(), ZERO)

    @property
    def total_costs(self) -> Decimal:
        """Accrual: expenses + fees + depreciation + write-offs."""
        return self.expenses + self.platform_fees + self.depreciation + self.write_offs

    @property
    def profit(self) -> Decimal:
        return self.revenue - self.total_costs

    @property
    def cash_out(self) -> Decimal:
        return self.expenses + self.platform_fees + self.equipment_bought

    @property
    def cash_net(self) -> Decimal:
        return self.revenue - self.cash_out


def _collect(operator, first: date, last: date) -> dict[tuple[date, int | None], _Bucket]:
    """Every money figure for the operator over [first, last], bucketed by (month, site)."""
    from apps.billing.models import PlatformLedgerEntry
    from apps.billing.platform_account import FEE_REASONS
    from apps.payments.models import C2BPayment, Transaction

    start, end = _aware(first), _aware(add_months(last, 1))  # [start, end)
    books: dict[tuple[date, int | None], _Bucket] = defaultdict(_Bucket)

    hotspot = (
        Transaction.objects.filter(
            operator=operator,
            status__in=Transaction.SUCCESS_STATUSES,
            callback_received_at__gte=start,
            callback_received_at__lt=end,
        )
        .annotate(m=TruncMonth("callback_received_at"))
        .values("m", "router_id")
        .annotate(v=Sum("amount"))
    )
    for row in hotspot:
        books[(_month(row["m"]), row["router_id"])].hotspot += row["v"] or ZERO

    pppoe = (
        C2BPayment.objects.filter(
            operator=operator,
            status=C2BPayment.Status.MATCHED,
            received_at__gte=start,
            received_at__lt=end,
        )
        .annotate(m=TruncMonth("received_at"))
        .values("m", "client__router_id")
        .annotate(v=Sum("amount"))
    )
    for row in pppoe:
        books[(_month(row["m"]), row["client__router_id"])].pppoe += row["v"] or ZERO

    expenses = (
        Expense.objects.filter(
            operator=operator, date__gte=first, date__lt=add_months(last, 1)
        )
        .annotate(m=TruncMonth("date"))
        .values("m", "router_id", "category")
        .annotate(v=Sum("amount"))
    )
    for row in expenses:
        books[(_month(row["m"]), row["router_id"])].costs[row["category"]] += row["v"] or ZERO

    # What the ISP paid WIFI.OS — company-level, never attributed to a site.
    fees = (
        PlatformLedgerEntry.objects.filter(
            operator=operator, reason__in=FEE_REASONS, created_at__gte=start, created_at__lt=end
        )
        .annotate(m=TruncMonth("created_at"))
        .values("m")
        .annotate(v=Sum("amount"))
    )
    for row in fees:
        books[(_month(row["m"]), NO_SITE)].platform_fees += -(row["v"] or ZERO)  # stored negative

    months = _months(first, last)
    for item in Equipment.objects.filter(operator=operator, cost__gt=0):
        bought = item.in_service_from.replace(day=1)
        for m in months:
            depreciation, write_off = item.depreciation_for(m)
            if depreciation or write_off:
                b = books[(m, item.router_id)]
                b.depreciation += depreciation
                b.write_offs += write_off
            if m == bought:
                books[(m, item.router_id)].equipment_bought += item.cost
    return books


def _money(v: Decimal) -> float:
    return float(v.quantize(Decimal("0.01")))


def _statement(b: _Bucket) -> dict:
    revenue = b.revenue
    margin = (b.profit / revenue * 100) if revenue else None
    return {
        "revenue": {
            "hotspot": _money(b.hotspot),
            "pppoe": _money(b.pppoe),
            "total": _money(revenue),
        },
        "costs": {c: _money(b.costs.get(c, ZERO)) for c in COST_CATEGORIES},
        "expenses_total": _money(b.expenses),
        "platform_fees": _money(b.platform_fees),
        "depreciation": _money(b.depreciation),
        "write_offs": _money(b.write_offs),
        "total_costs": _money(b.total_costs),
        "profit": _money(b.profit),
        "margin_pct": round(float(margin), 1) if margin is not None else None,
    }


def _cash(b: _Bucket) -> dict:
    return {
        "money_in": _money(b.revenue),
        "expenses": _money(b.expenses),
        "platform_fees": _money(b.platform_fees),
        "equipment_bought": _money(b.equipment_bought),
        "money_out": _money(b.cash_out),
        "net": _money(b.cash_net),
    }


def _kpis(operator, first: date, last: date, site, total: _Bucket, n_months: int) -> dict:
    """Unit economics: who pays, what each costs to serve, and the bandwidth behind it."""
    from apps.payments.models import Transaction
    from apps.pppoe.models import Client

    clients = Client.objects.filter(operator=operator, status=Client.Status.ACTIVE)
    buyers = Transaction.objects.filter(
        operator=operator,
        status__in=Transaction.SUCCESS_STATUSES,
        callback_received_at__gte=_aware(first),
        callback_received_at__lt=_aware(add_months(last, 1)),
    )
    contracts = RecurringCost.objects.filter(
        operator=operator, category=Expense.Category.BANDWIDTH
    )
    if site is not None:
        clients = clients.filter(router_id=site)
        buyers = buyers.filter(router_id=site)
        contracts = contracts.filter(router_id=site)

    pppoe_active = clients.count()
    hotspot_buyers = buyers.aggregate(n=Count("phone", distinct=True))["n"] or 0
    subscribers = pppoe_active + hotspot_buyers
    sold_kbps = clients.aggregate(v=Sum("plan__download_kbps"))["v"] or 0

    # Bandwidth bought, as of the last month in view.
    live = [c for c in contracts if c.runs_in(last)]
    capacity = sum((c.capacity_mbps or 0) for c in live)
    bandwidth_cost = sum((c.amount for c in live), ZERO)

    per_month = Decimal(max(n_months, 1))
    arpu = total.revenue / per_month / subscribers if subscribers else None
    cost_per_sub = total.total_costs / per_month / subscribers if subscribers else None
    sold_mbps = sold_kbps / 1000
    return {
        "pppoe_active": pppoe_active,
        "hotspot_buyers": hotspot_buyers,
        "subscribers": subscribers,
        "arpu": _money(arpu) if arpu is not None else None,
        "cost_per_subscriber": _money(cost_per_sub) if cost_per_sub is not None else None,
        "bandwidth_mbps": capacity,
        "bandwidth_monthly_cost": _money(bandwidth_cost),
        "cost_per_mbps": _money(bandwidth_cost / capacity) if capacity else None,
        "sold_mbps": round(sold_mbps, 1),
        "oversubscription": round(sold_mbps / capacity, 2) if capacity else None,
    }


def profit_and_loss(operator, first: date, last: date, *, site: int | None = None) -> dict:
    """The P&L for [first, last] (month-firsts). `site` = a router id for one site's view, or
    None for the whole company. The caller has already checked the site is this operator's."""
    from apps.provisioning.models import Router

    books = _collect(operator, first, last)
    months = _months(first, last)

    def in_view(key_site) -> bool:
        return site is None or key_site == site

    total = _Bucket()
    shared = _Bucket()  # site view only: costs that belong to no site
    by_month: dict[date, _Bucket] = defaultdict(_Bucket)
    by_site: dict[int | None, _Bucket] = defaultdict(_Bucket)
    for (m, key_site), bucket in books.items():
        by_site[key_site].add(bucket)
        if in_view(key_site):
            total.add(bucket)
            by_month[m].add(bucket)
        elif site is not None and key_site is NO_SITE:
            shared.add(bucket)

    result = {
        "from": first.strftime("%Y-%m"),
        "to": last.strftime("%Y-%m"),
        "months": len(months),
        "site": site,
        "statement": _statement(total),
        "cash": _cash(total),
        "monthly": [
            {
                "month": m.strftime("%Y-%m"),
                "revenue": _money(by_month[m].revenue),
                "costs": _money(by_month[m].total_costs),
                "profit": _money(by_month[m].profit),
                "cash_net": _money(by_month[m].cash_net),
            }
            for m in months
        ],
        "kpis": _kpis(operator, first, last, site, total, len(months)),
    }

    if site is None:
        names = dict(Router.objects.filter(operator=operator).values_list("id", "name"))
        rows = []
        for key_site in sorted(set(names) | {k for k in by_site if k is not None}):
            b = by_site.get(key_site, _Bucket())
            rows.append({
                "router": key_site,
                "name": names.get(key_site, "Removed site"),
                "revenue": _money(b.revenue),
                "costs": _money(b.total_costs),
                "profit": _money(b.profit),
            })
        nb = by_site.get(NO_SITE)
        if nb is not None:
            rows.append({
                "router": None,
                "name": "Company-wide (no site)",
                "revenue": _money(nb.revenue),
                "costs": _money(nb.total_costs),
                "profit": _money(nb.profit),
            })
        result["sites"] = rows
    else:
        result["shared_costs"] = _money(shared.total_costs)
    return result
