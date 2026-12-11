"""Prices and custom top-ups are whole shillings, at least KSh 1.

M-Pesa only moves whole shillings. A KSh 49.50 plan cannot be paid exactly: the STK
amount is rounded or refused, and the customer either pays less than the plan or can't
pay at all. So a fractional price is refused at the door, for hotspot plans, broadband
plans and custom top-up amounts alike.
"""

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.billing import topup as topup_mod
from apps.plans.models import Plan
from apps.pppoe.models import ServicePlan

from .factories import OperatorFactory, PlanFactory, ServicePlanFactory, UserFactory

pytestmark = pytest.mark.django_db


def owner(operator):
    c = APIClient()
    c.force_authenticate(
        user=UserFactory(operator=operator, is_staff=True, role=Role.TENANT_OWNER)
    )
    return c


def hotspot_plan(price):
    return {
        "name": "Daily", "plan_type": "hotspot", "price": price, "duration": "1 00:00:00",
        "download_kbps": 2048, "upload_kbps": 1024,
    }


def broadband_plan(price):
    return {
        "name": "Home 8M", "price": price, "download_kbps": 8192, "upload_kbps": 4096,
        "mikrotik_profile": "home-8m",
    }


# --- hotspot plans --------------------------------------------------------------------


def test_hotspot_plan_at_49_50_is_refused():
    op = OperatorFactory()
    resp = owner(op).post("/api/v1/plans/", hotspot_plan("49.50"), format="json")
    assert resp.status_code == 400
    assert "price" in resp.json()
    assert not Plan.objects.filter(operator=op).exists()


@pytest.mark.parametrize("price", ["0", "0.00", "-5"])
def test_hotspot_plan_below_one_shilling_is_refused(price):
    op = OperatorFactory()
    resp = owner(op).post("/api/v1/plans/", hotspot_plan(price), format="json")
    assert resp.status_code == 400
    assert "price" in resp.json()


@pytest.mark.parametrize("price", ["50", "50.00", 50])
def test_hotspot_plan_whole_shillings_accepted(price):
    op = OperatorFactory()
    resp = owner(op).post("/api/v1/plans/", hotspot_plan(price), format="json")
    assert resp.status_code == 201, resp.content
    assert Plan.objects.get(operator=op).price == 50


def test_hotspot_plan_edit_to_fraction_is_refused():
    op = OperatorFactory()
    plan = PlanFactory(operator=op, price=100)
    resp = owner(op).patch(f"/api/v1/plans/{plan.pk}/", {"price": "99.99"}, format="json")
    assert resp.status_code == 400
    plan.refresh_from_db()
    assert plan.price == 100


# --- broadband (PPPoE) plans ----------------------------------------------------------


def test_broadband_plan_at_49_50_is_refused():
    op = OperatorFactory()
    resp = owner(op).post("/api/v1/pppoe/plans/", broadband_plan("49.50"), format="json")
    assert resp.status_code == 400
    assert "price" in resp.json()
    assert not ServicePlan.objects.filter(operator=op).exists()


def test_broadband_plan_zero_is_refused():
    op = OperatorFactory()
    resp = owner(op).post("/api/v1/pppoe/plans/", broadband_plan("0"), format="json")
    assert resp.status_code == 400


def test_broadband_plan_edit_to_fraction_is_refused():
    op = OperatorFactory()
    plan = ServicePlanFactory(operator=op, price=1500)
    resp = owner(op).patch(
        f"/api/v1/pppoe/plans/{plan.pk}/", {"price": "1500.50"}, format="json"
    )
    assert resp.status_code == 400
    plan.refresh_from_db()
    assert plan.price == 1500


def test_broadband_plan_whole_shillings_accepted():
    op = OperatorFactory()
    resp = owner(op).post("/api/v1/pppoe/plans/", broadband_plan("1500.00"), format="json")
    assert resp.status_code == 201, resp.content


# --- custom top-up amounts (phone and business till) ---------------------------------


@pytest.fixture
def no_prompt(monkeypatch):
    """Fail loudly if a refused amount ever reaches the M-Pesa prompt."""
    calls = []

    def record(**kwargs):
        calls.append(kwargs)
        raise AssertionError("a refused amount must never start a prompt")

    monkeypatch.setattr(topup_mod, "initiate", record)
    monkeypatch.setattr(topup_mod, "initiate_b2b", record, raising=False)
    return calls


@pytest.mark.parametrize(
    "url,who",
    [("/api/v1/billing/topup/", "phone"), ("/api/v1/billing/topup/b2b/", "till")],
)
@pytest.mark.parametrize("amount", ["100.50", "0", "0.40"])
def test_custom_topup_must_be_whole_shillings(url, who, amount, no_prompt, settings):
    # Paying from a till is behind DARAJA_B2B_ENABLED (off by default); switch it on so the
    # till endpoint reaches the amount check instead of refusing at the flag.
    settings.DARAJA_B2B_ENABLED = True
    op = OperatorFactory()
    body = {"amount": amount, who: "254700000001" if who == "phone" else "123456"}
    resp = owner(op).post(url, body, format="json")
    assert resp.status_code == 400, resp.content
    assert "amount" in resp.json()
    assert no_prompt == []
