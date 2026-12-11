"""The ISP's own profit & loss: equipment depreciation, recurring costs posted monthly, the
/ops/profit/ statement (accrual + cash, company-wide + per site), unit economics, and the rules
around it — tenant isolation with colliding data, and the profit.view capability."""

import importlib
from datetime import date, datetime, time
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import OperatorRoleConfig, Role
from apps.accounts.rbac import ASSIGNABLE_CAPS, FINANCE_VIEW, PROFIT_VIEW
from apps.billing.models import PlatformLedgerEntry
from apps.ops.models import Equipment, Expense, RecurringCost
from apps.ops.recurring import add_months, post_all, post_cost
from apps.payments.models import C2BPayment, Transaction

from .factories import (
    OperatorFactory,
    PppoeClientFactory,
    RouterFactory,
    ServicePlanFactory,
    TransactionFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

PROFIT = "/api/v1/ops/profit/"
RECURRING = "/api/v1/ops/recurring-costs/"
THIS = timezone.localdate().replace(day=1)
PREV = add_months(THIS, -1)


def client_for(operator, role=Role.TENANT_OWNER):
    c = APIClient()
    c.force_authenticate(user=UserFactory(operator=operator, is_staff=True, role=role))
    return c


def at(month: date, day: int = 10):
    return timezone.make_aware(datetime.combine(month.replace(day=day), time(12)))


def hotspot_sale(op, amount, month, router=None):
    t = TransactionFactory(operator=op, amount=Decimal(amount), router=router,
                           status=Transaction.Status.SUCCESS)
    Transaction.objects.filter(pk=t.pk).update(callback_received_at=at(month))
    return t


_ref = iter(range(10**6))


def pppoe_payment(op, amount, month, client):
    p = C2BPayment.objects.create(
        operator=op, client=client, trans_id=f"TX{next(_ref):08d}", bill_ref="ACC",
        amount=Decimal(amount), status=C2BPayment.Status.MATCHED,
    )
    C2BPayment.objects.filter(pk=p.pk).update(received_at=at(month))
    return p


def months_q(first, last=None):
    last = last or first
    return f"?from={first:%Y-%m}&to={last:%Y-%m}"


# --- depreciation ---------------------------------------------------------------------------

class TestDepreciation:
    def test_straight_line_over_the_working_life(self):
        op = OperatorFactory()
        radio = Equipment.objects.create(
            operator=op, name="Radio", equipment_type="antenna", cost=Decimal("36000"),
            useful_life_months=36, purchase_date=date(2026, 1, 15),
        )
        assert radio.depreciation_for(date(2026, 1, 1)) == (Decimal("1000.00"), 0)
        assert radio.depreciation_for(date(2028, 12, 1)) == (Decimal("1000.00"), 0)  # month 36
        assert radio.depreciation_for(date(2029, 1, 1)) == (0, 0)                    # fully spent
        assert radio.depreciation_for(date(2025, 12, 1)) == (0, 0)  # not bought yet
        assert radio.book_value(date(2026, 3, 5)) == Decimal("33000.00")

    def test_schedule_always_adds_up_to_the_exact_cost(self):
        op = OperatorFactory()
        item = Equipment.objects.create(
            operator=op, name="Odd", cost=Decimal("1000"), useful_life_months=3,
            purchase_date=date(2026, 1, 1),
        )
        months = [date(2026, m, 1) for m in (1, 2, 3)]
        charges = [item.depreciation_for(m)[0] for m in months]
        assert charges == [Decimal("333.33"), Decimal("333.33"), Decimal("333.34")]
        assert sum(charges) == Decimal("1000")

    def test_default_life_comes_from_the_type(self):
        op = OperatorFactory()
        cpe = Equipment.objects.create(operator=op, name="CPE", equipment_type="cpe", cost=1)
        assert cpe.life_months == 24

    def test_faulty_gear_is_written_off_once_and_back_in_service_resumes(self):
        op = OperatorFactory()
        item = Equipment.objects.create(
            operator=op, name="Sector", cost=Decimal("12000"), useful_life_months=12,
            purchase_date=date(2026, 1, 1),
        )
        item.status = Equipment.Status.FAULTY
        item.written_off_on = date(2026, 4, 20)  # as if it failed in April
        item.save()
        assert item.depreciation_for(date(2026, 3, 1)) == (Decimal("1000.00"), 0)
        # April: no depreciation, the remaining 9,000 goes in one go; nothing after.
        assert item.depreciation_for(date(2026, 4, 1)) == (0, Decimal("9000.00"))
        assert item.depreciation_for(date(2026, 5, 1)) == (0, 0)
        assert item.book_value(date(2026, 5, 1)) == 0

        item.status = Equipment.Status.DEPLOYED  # repaired
        item.save()
        assert item.written_off_on is None
        assert item.depreciation_for(date(2026, 4, 1)) == (Decimal("1000.00"), 0)

    def test_status_change_stamps_the_write_off_date(self):
        op = OperatorFactory()
        item = Equipment.objects.create(operator=op, name="x", cost=100)
        item.status = Equipment.Status.RETIRED
        item.save(update_fields=["status"])
        item.refresh_from_db()
        assert item.written_off_on == timezone.localdate()

    def test_api_exposes_book_value_and_monthly_charge(self):
        op = OperatorFactory()
        c = client_for(op, Role.TENANT_TECHNICIAN)  # equipment is network.write
        r = c.post("/api/v1/ops/equipment/", {
            "name": "LiteBeam", "equipment_type": "cpe", "cost": "4800",
            "purchase_date": THIS.isoformat(), "useful_life_months": 24,
        }, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["monthly_depreciation"] == "200.00"
        assert r.json()["book_value"] == "4600.00"
        assert r.json()["life_months"] == 24
        bad = c.post("/api/v1/ops/equipment/", {"name": "x", "useful_life_months": 0},
                     format="json")
        assert bad.status_code == 400


# --- recurring costs --------------------------------------------------------------------------

class TestRecurringCosts:
    def test_create_posts_this_month_and_backfills_from_the_start(self):
        op = OperatorFactory()
        r = client_for(op).post(RECURRING, {
            "category": "bandwidth", "description": "Fibre 30 Mbps", "amount": "8000",
            "capacity_mbps": 30, "start_date": add_months(THIS, -2).isoformat(),
        }, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["is_running"] is True
        posted = Expense.objects.filter(operator=op, recurring_id=r.json()["id"])
        assert sorted(posted.values_list("date", flat=True)) == [
            add_months(THIS, -2), PREV, THIS,
        ]
        assert {e.amount for e in posted} == {Decimal("8000")}
        assert {e.category for e in posted} == {"bandwidth"}

    def test_the_daily_job_is_idempotent(self):
        op = OperatorFactory()
        cost = RecurringCost.objects.create(
            operator=op, category="rent", description="Mast rent", amount=2500, start_date=THIS
        )
        assert post_all() == 1
        assert post_all() == 0
        assert post_cost(cost) == 0
        assert Expense.objects.filter(recurring=cost).count() == 1

    def test_daily_job_posts_the_new_month(self):
        op = OperatorFactory()
        cost = RecurringCost.objects.create(
            operator=op, category="power", description="KPLC", amount=900, start_date=THIS
        )
        post_all()
        next_month = add_months(THIS, 1)
        assert post_all(today=next_month.replace(day=2)) == 1
        assert Expense.objects.filter(recurring=cost, date=next_month).exists()

    def test_a_posting_deleted_by_hand_stays_deleted(self):
        op = OperatorFactory()
        cost = RecurringCost.objects.create(
            operator=op, category="rent", description="Rent", amount=2500, start_date=THIS
        )
        post_all()
        Expense.objects.filter(recurring=cost).delete()  # "we didn't pay rent this month"
        assert post_all() == 0
        assert not Expense.objects.filter(recurring=cost).exists()

    def test_edit_changes_this_month_not_history(self):
        op = OperatorFactory()
        c = client_for(op)
        cid = c.post(RECURRING, {
            "category": "salaries", "description": "Technician", "amount": "15000",
            "start_date": PREV.isoformat(),
        }, format="json").json()["id"]
        r = c.patch(f"{RECURRING}{cid}/", {"amount": "18000"}, format="json")
        assert r.status_code == 200
        amounts = dict(Expense.objects.filter(recurring_id=cid).values_list("date", "amount"))
        assert amounts == {PREV: Decimal("15000"), THIS: Decimal("18000")}

    def test_ending_a_cost_removes_postings_after_the_end(self):
        op = OperatorFactory()
        c = client_for(op)
        cid = c.post(RECURRING, {
            "category": "rent", "description": "Old site", "amount": "3000",
            "start_date": PREV.isoformat(),
        }, format="json").json()["id"]
        end = PREV.replace(day=28)
        r = c.patch(f"{RECURRING}{cid}/", {"end_date": end.isoformat()}, format="json")
        assert r.status_code == 200
        assert r.json()["is_running"] is False
        assert list(Expense.objects.filter(recurring_id=cid).values_list("date", flat=True)) == [
            PREV,
        ]

    def test_deleting_the_cost_keeps_the_bills_already_posted(self):
        op = OperatorFactory()
        c = client_for(op)
        cid = c.post(RECURRING, {"category": "rent", "description": "x", "amount": "100",
                                 "start_date": THIS.isoformat()}, format="json").json()["id"]
        assert c.delete(f"{RECURRING}{cid}/").status_code == 204
        assert Expense.objects.filter(operator=op, description="x", recurring=None).count() == 1

    def test_validation(self):
        c = client_for(OperatorFactory())
        r = c.post(RECURRING, {"category": "rent", "description": "x", "amount": "100",
                               "start_date": THIS.isoformat(),
                               "end_date": PREV.isoformat()}, format="json")
        assert r.status_code == 400 and "end_date" in r.json()
        r = c.post(RECURRING, {"category": "rent", "description": "x", "amount": "0"},
                   format="json")
        assert r.status_code == 400 and "amount" in r.json()
        # capacity only means something for bandwidth
        r = c.post(RECURRING, {"category": "rent", "description": "x", "amount": "5",
                               "capacity_mbps": 50}, format="json")
        assert r.status_code == 201 and r.json()["capacity_mbps"] is None

    def test_care_cannot_manage_costs(self):
        c = client_for(OperatorFactory(), Role.TENANT_CARE)
        assert c.get(RECURRING).status_code == 403
        assert c.post(RECURRING, {"category": "rent", "description": "x", "amount": "5"},
                      format="json").status_code == 403


# --- the statement --------------------------------------------------------------------------

@pytest.fixture
def books():
    """One ISP, two sites, one month of trading in the previous month."""
    op = OperatorFactory(slug="isp-books")
    a = RouterFactory(operator=op, name="Site A")
    b = RouterFactory(operator=op, name="Site B")
    plan = ServicePlanFactory(operator=op, download_kbps=10_000)
    ca = PppoeClientFactory(operator=op, router=a, plan=plan)
    PppoeClientFactory(operator=op, router=b, plan=plan)

    hotspot_sale(op, "3000", PREV, router=a)
    hotspot_sale(op, "1000", PREV, router=b)
    hotspot_sale(op, "999", THIS, router=a)            # outside the month in view
    pppoe_payment(op, "2000", PREV, ca)
    Expense.objects.create(operator=op, date=PREV.replace(day=5), category="power",
                           description="KPLC A", amount=500, router=a)
    Expense.objects.create(operator=op, date=PREV.replace(day=9), category="salaries",
                           description="Office", amount=1500)               # no site
    RecurringCost.objects.create(
        operator=op, category="bandwidth", description="Fibre", amount=Decimal("6000"),
        capacity_mbps=30, router=a, start_date=PREV,
    )
    post_all()  # posts PREV + THIS
    e = PlatformLedgerEntry.objects.create(
        operator=op, amount=Decimal("-500"), reason=PlatformLedgerEntry.Reason.BASE_FEE,
        period="p",
    )
    PlatformLedgerEntry.objects.filter(pk=e.pk).update(created_at=at(PREV))
    Equipment.objects.create(operator=op, name="Sector A", router=a, cost=Decimal("12000"),
                             useful_life_months=12, purchase_date=PREV)
    return {"op": op, "a": a, "b": b}


class TestStatement:
    def test_company_wide_profit(self, books):
        body = client_for(books["op"]).get(PROFIT + months_q(PREV)).json()
        st = body["statement"]
        assert st["revenue"] == {"hotspot": 4000.0, "pppoe": 2000.0, "total": 6000.0}
        assert st["costs"]["bandwidth"] == 6000.0
        assert st["costs"]["power"] == 500.0
        assert st["costs"]["salaries"] == 1500.0
        assert st["platform_fees"] == 500.0
        assert st["depreciation"] == 1000.0              # 12,000 over 12 months
        assert st["total_costs"] == 9500.0
        assert st["profit"] == -3500.0                   # a loss, and it says so
        assert st["margin_pct"] == -58.3

    def test_cash_view_counts_equipment_in_full_the_month_it_was_bought(self, books):
        cash = client_for(books["op"]).get(PROFIT + months_q(PREV)).json()["cash"]
        assert cash["equipment_bought"] == 12000.0
        assert cash["money_out"] == 6000 + 500 + 1500 + 500 + 12000
        assert cash["net"] == 6000 - 20500

    def test_one_site_excludes_shared_costs_but_reports_them(self, books):
        body = client_for(books["op"]).get(
            PROFIT + months_q(PREV) + f"&router={books['a'].pk}"
        ).json()
        st = body["statement"]
        assert body["site_name"] == "Site A"
        assert st["revenue"]["total"] == 5000.0          # 3000 hotspot + 2000 PPPoE
        assert st["total_costs"] == 6000 + 500 + 1000    # bandwidth + power + depreciation
        assert st["profit"] == -2500.0
        assert body["shared_costs"] == 2000.0            # office salaries + WIFI.OS fee
        assert "sites" not in body

    def test_company_view_breaks_down_by_site(self, books):
        rows = client_for(books["op"]).get(PROFIT + months_q(PREV)).json()["sites"]
        by_name = {r["name"]: r for r in rows}
        assert by_name["Site A"]["profit"] == -2500.0
        assert by_name["Site B"]["revenue"] == 1000.0
        assert by_name["Company-wide (no site)"]["costs"] == 2000.0
        assert sum(r["profit"] for r in rows) == -3500.0  # the parts add up to the whole

    def test_monthly_series_and_range(self, books):
        body = client_for(books["op"]).get(PROFIT + months_q(PREV, THIS)).json()
        assert body["months"] == 2
        assert [m["month"] for m in body["monthly"]] == [f"{PREV:%Y-%m}", f"{THIS:%Y-%m}"]
        assert body["monthly"][1]["revenue"] == 999.0

    def test_unit_economics(self, books):
        k = client_for(books["op"]).get(
            PROFIT + months_q(PREV) + f"&router={books['a'].pk}"
        ).json()["kpis"]
        assert k["pppoe_active"] == 1
        assert k["hotspot_buyers"] == 1
        assert k["subscribers"] == 2
        assert k["arpu"] == 2500.0
        assert k["bandwidth_mbps"] == 30
        assert k["cost_per_mbps"] == 200.0
        assert k["sold_mbps"] == 10.0
        assert k["oversubscription"] == 0.33

    def test_range_parsing_never_500s(self, books):
        c = client_for(books["op"])
        assert c.get(PROFIT + "?from=garbage&to=nope").status_code == 200
        swapped = c.get(PROFIT + months_q(THIS, PREV).replace("from", "x").replace(
            "to", "from").replace("x", "to")).json()
        assert swapped["months"] == 2
        long = c.get(PROFIT + "?from=2000-01&to=2026-12").json()
        assert long["months"] == 24


# --- tenancy -------------------------------------------------------------------------------

class TestTwoIsps:
    def _isp(self, slug, amount):
        """Each ISP gets identically-named data so a leak would be visible in the totals."""
        op = OperatorFactory(slug=slug)
        site = RouterFactory(operator=op, name="Main")
        hotspot_sale(op, amount, PREV, router=site)
        Expense.objects.create(operator=op, date=PREV, category="rent", description="Rent",
                               amount=amount, router=site)
        cost = RecurringCost.objects.create(operator=op, category="bandwidth",
                                            description="Fibre", amount=amount,
                                            capacity_mbps=10, start_date=PREV)
        return op, site, cost

    def test_each_isp_sees_only_its_own_books(self):
        op_a, site_a, cost_a = self._isp("isp-a", "1000")
        op_b, site_b, cost_b = self._isp("isp-b", "7777")
        post_all()
        a = client_for(op_a).get(PROFIT + months_q(PREV)).json()
        assert a["statement"]["revenue"]["total"] == 1000.0
        assert a["statement"]["costs"]["rent"] == 1000.0
        assert a["statement"]["costs"]["bandwidth"] == 1000.0
        assert [s["name"] for s in a["sites"]] == ["Main", "Company-wide (no site)"]
        assert a["kpis"]["bandwidth_mbps"] == 10
        b = client_for(op_b).get(PROFIT + months_q(PREV)).json()
        assert b["statement"]["revenue"]["total"] == 7777.0
        # the job posted each ISP's cost into that ISP's books only
        assert set(Expense.objects.filter(recurring=cost_b).values_list(
            "operator_id", flat=True)) == {op_b.pk}

    def test_another_isps_site_is_not_found(self):
        op_a, _, _ = self._isp("isp-a", "1")
        _, site_b, _ = self._isp("isp-b", "2")
        r = client_for(op_a).get(PROFIT + f"?router={site_b.pk}")
        assert r.status_code == 404

    def test_another_isps_recurring_cost_is_invisible_and_untouchable(self):
        op_a, _, _ = self._isp("isp-a", "1")
        _, site_b, cost_b = self._isp("isp-b", "2")
        c = client_for(op_a)
        assert [r["description"] for r in c.get(RECURRING).json()["results"]] == ["Fibre"]
        assert c.get(f"{RECURRING}{cost_b.pk}/").status_code == 404
        assert c.patch(f"{RECURRING}{cost_b.pk}/", {"amount": "1"},
                       format="json").status_code == 404
        assert c.delete(f"{RECURRING}{cost_b.pk}/").status_code == 404
        # nor can ISP A hang a cost on ISP B's router
        r = c.post(RECURRING, {"category": "rent", "description": "x", "amount": "5",
                               "router": site_b.pk}, format="json")
        assert r.status_code == 400 and "router" in r.json()


# --- RBAC -------------------------------------------------------------------------------------

class TestAccess:
    def test_profit_view_is_assignable_and_admin_has_it_by_default(self):
        assert PROFIT_VIEW in ASSIGNABLE_CAPS
        op = OperatorFactory()
        assert client_for(op, Role.TENANT_ADMIN).get(PROFIT).status_code == 200
        assert client_for(op, Role.TENANT_OWNER).get(PROFIT).status_code == 200

    @pytest.mark.parametrize("role", [Role.TENANT_CARE, Role.TENANT_TECHNICIAN])
    def test_care_and_technicians_are_refused_by_default(self, role):
        assert client_for(OperatorFactory(), role).get(PROFIT).status_code == 403

    def test_owner_can_take_it_away_from_admin_and_give_it_to_care(self):
        op = OperatorFactory()
        OperatorRoleConfig.objects.create(operator=op, role=Role.TENANT_ADMIN,
                                          capabilities=[FINANCE_VIEW])
        OperatorRoleConfig.objects.create(operator=op, role=Role.TENANT_CARE,
                                          capabilities=[PROFIT_VIEW])
        assert client_for(op, Role.TENANT_ADMIN).get(PROFIT).status_code == 403
        assert client_for(op, Role.TENANT_CARE).get(PROFIT).status_code == 200

    def test_access_control_page_lists_it(self):
        op = OperatorFactory()
        body = client_for(op).get("/api/v1/rbac/").json()
        assert PROFIT_VIEW in str(body)

    def test_migration_keeps_customised_admins_seeing_profit(self):
        op = OperatorFactory()
        admin = OperatorRoleConfig.objects.create(operator=op, role=Role.TENANT_ADMIN,
                                                  capabilities=[FINANCE_VIEW])
        care = OperatorRoleConfig.objects.create(operator=op, role=Role.TENANT_CARE,
                                                 capabilities=["tickets.view"])
        mig = importlib.import_module("apps.ops.migrations.0006_profit_and_loss")
        from django.apps import apps as django_apps
        mig.keep_admins_seeing_profit(django_apps, None)
        admin.refresh_from_db()
        care.refresh_from_db()
        assert PROFIT_VIEW in admin.capabilities
        assert PROFIT_VIEW not in care.capabilities
