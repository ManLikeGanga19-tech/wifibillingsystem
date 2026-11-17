"""The hotspot paywall shows the ISP's support number, so a customer who can't connect can
call. Always THAT hotspot's ISP: never another ISP's number, never a platform default."""

import pytest
from django.urls import reverse
from rest_framework.test import APIClient

from apps.core.models import Branding

from .factories import OperatorFactory, RouterFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def two_isps(db):
    a = OperatorFactory(slug="isp-alpha", name="Alpha", contact_phone="0711000001",
                        contact_email="ops@alpha.example")
    b = OperatorFactory(slug="isp-bravo", name="Bravo", contact_phone="0722000002",
                        contact_email="ops@bravo.example")
    return a, b, RouterFactory(operator=a), RouterFactory(operator=b)


def _branding(router):
    return APIClient().get(reverse("public-branding"), {"router": router.pk}).json()


def _notice(router):
    return APIClient().get(reverse("pppoe-suspended-notice"), {"router": router.pk}).json()


def test_paywall_shows_the_isps_support_line(two_isps):
    a, _, ra, _ = two_isps
    Branding.objects.update_or_create(
        operator=a, defaults={"support_phone": "0799123456", "support_email": "help@alpha.example"}
    )
    data = _branding(ra)
    assert data["support_phone"] == "0799123456"
    assert data["support_email"] == "help@alpha.example"


def test_falls_back_to_the_isps_own_contact_when_unset(two_isps):
    _, _, ra, _ = two_isps
    data = _branding(ra)
    assert data["support_phone"] == "0711000001"
    assert data["support_email"] == "ops@alpha.example"


def test_each_hotspot_shows_only_its_own_isps_number(two_isps):
    a, b, ra, rb = two_isps
    Branding.objects.update_or_create(operator=b, defaults={"support_phone": "0788999000"})
    assert _branding(ra)["support_phone"] == "0711000001"
    assert _branding(rb)["support_phone"] == "0788999000"
    assert "0788999000" not in str(_branding(ra))
    assert "0711000001" not in str(_branding(rb))


def test_suspended_page_carries_the_support_line_too(two_isps):
    _, b, ra, rb = two_isps
    Branding.objects.update_or_create(operator=b, defaults={"support_phone": "0788999000"})
    assert _notice(ra)["support_phone"] == "0711000001"
    assert _notice(rb)["support_phone"] == "0788999000"


def test_no_tenant_means_no_number(db):
    # A request that resolves to no ISP must not show anyone's number.
    data = APIClient().get(reverse("public-branding")).json()
    assert data["support_phone"] == "" and data["support_email"] == ""
