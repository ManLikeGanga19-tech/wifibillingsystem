"""PtP radio links: the link budget math, the API, tenant isolation, and the map lines."""

from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.pppoe.models import RadioLink, Tower
from apps.pppoe.radiolink import bearing_deg, budget, compare_measured, fspl_db, haversine_km

from .factories import OperatorFactory, UserFactory

pytestmark = pytest.mark.django_db

# Two points ~5 km apart, due east of each other near Nairobi (1 deg lng ~ 111.2 km at -1.29).
A = (Decimal("-1.290000"), Decimal("36.800000"))
B = (Decimal("-1.290000"), Decimal("36.845000"))


# --- pure math -------------------------------------------------------------------------


def test_distance_and_bearing():
    d = haversine_km(0, 0, 0, 1)
    assert 111.1 < d < 111.3
    assert round(bearing_deg(0, 0, 0, 1)) == 90
    assert round(bearing_deg(0, 1, 0, 0)) == 270
    assert round(bearing_deg(0, 0, 1, 0)) == 0


def test_fspl_matches_the_textbook_figure():
    # 5 km at 5800 MHz: 20log(5) + 20log(5800) + 32.44 = 121.7 dB
    assert abs(fspl_db(5, 5800) - 121.69) < 0.05


def test_a_5km_litebeam_link_is_excellent():
    b = budget(a_lat=float(A[0]), a_lng=float(A[1]), b_lat=float(B[0]), b_lng=float(B[1]),
               freq_mhz=5800, width_mhz=40, tx_power_dbm=20, a_gain_dbi=23, b_gain_dbi=23)
    assert 4.9 < b.distance_km < 5.1
    assert -60 < b.expected_signal_dbm < -50
    assert b.verdict == "excellent"
    assert b.design_mcs is not None and b.design_mcs >= 7
    assert b.est_throughput_mbps > 100
    assert round(b.azimuth_a_to_b) == 90 and round(b.azimuth_b_to_a) == 270
    assert b.clearance_needed_m > b.fresnel_radius_m * 0.6


def test_too_close_at_full_power_warns_to_turn_it_down():
    b = budget(a_lat=0, a_lng=0, b_lat=0, b_lng=0.001, freq_mhz=5800, width_mhz=40,
               tx_power_dbm=25, a_gain_dbi=23, b_gain_dbi=23)
    assert b.verdict == "too_strong"


def test_measured_far_below_plan_is_flagged():
    assert compare_measured(-55, None) is None
    ok = compare_measured(-55, -58)
    assert ok["verdict"] == "excellent"
    bad = compare_measured(-55, -70)
    assert bad["verdict"] == "below_plan"
    assert "alignment" in bad["advice"]


# --- API ---------------------------------------------------------------------------------


def _owner(operator):
    c = APIClient()
    c.force_authenticate(user=UserFactory(operator=operator, is_staff=True, role=Role.TENANT_OWNER))
    return c


def _towers(op):
    main = Tower.objects.create(operator=op, name="Main", gps_lat=A[0], gps_lng=A[1])
    second = Tower.objects.create(operator=op, name="Second", gps_lat=B[0], gps_lng=B[1])
    return main, second


def test_create_a_link_and_read_its_plan():
    op = OperatorFactory()
    main, second = _towers(op)
    resp = _owner(op).post("/api/v1/pppoe/radio-links/", {
        "name": "Main → Second", "a_tower": main.id, "b_tower": second.id,
        "radio_model": "litebeam_5ac_gen2", "frequency_mhz": 5800,
        "channel_width_mhz": 40, "tx_power_dbm": 20,
    }, format="json")
    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["budget"]["verdict"] == "excellent"
    assert 4.9 < body["budget"]["distance_km"] < 5.1
    assert body["measured"] is None

    # The tech enters what airOS shows; it is timestamped and compared with plan.
    resp = _owner(op).patch(f"/api/v1/pppoe/radio-links/{body['id']}/",
                            {"measured_signal_dbm": -72, "status": "active"}, format="json")
    assert resp.status_code == 200, resp.content
    assert resp.json()["measured"]["verdict"] == "below_plan"
    assert resp.json()["measured_at"]


def test_a_link_needs_two_different_towers():
    op = OperatorFactory()
    main, _ = _towers(op)
    resp = _owner(op).post("/api/v1/pppoe/radio-links/", {
        "name": "loop", "a_tower": main.id, "b_tower": main.id,
    }, format="json")
    assert resp.status_code == 400
    assert "b_tower" in resp.json()


def test_unplaced_tower_gives_no_budget():
    op = OperatorFactory()
    main, _ = _towers(op)
    bare = Tower.objects.create(operator=op, name="No pin")
    link = RadioLink.objects.create(operator=op, name="x", a_tower=main, b_tower=bare)
    resp = _owner(op).get(f"/api/v1/pppoe/radio-links/{link.id}/")
    assert resp.json()["budget"] is None


def test_two_isps_never_see_or_use_each_others_links_or_towers():
    """Colliding data: both ISPs have identically named towers and links."""
    isp_a, isp_b = OperatorFactory(slug="isp-a"), OperatorFactory(slug="isp-b")
    a_main, a_second = _towers(isp_a)
    b_main, b_second = _towers(isp_b)
    link_a = RadioLink.objects.create(operator=isp_a, name="Main → Second",
                                      a_tower=a_main, b_tower=a_second)
    RadioLink.objects.create(operator=isp_b, name="Main → Second",
                             a_tower=b_main, b_tower=b_second)

    client_b = _owner(isp_b)
    listed = client_b.get("/api/v1/pppoe/radio-links/").json()["results"]
    assert [row["a_tower"] for row in listed] == [b_main.id]
    assert client_b.get(f"/api/v1/pppoe/radio-links/{link_a.id}/").status_code == 404
    assert client_b.patch(f"/api/v1/pppoe/radio-links/{link_a.id}/", {"name": "x"},
                          format="json").status_code == 404

    # ISP B cannot hang a link off ISP A's towers.
    resp = client_b.post("/api/v1/pppoe/radio-links/", {
        "name": "steal", "a_tower": a_main.id, "b_tower": b_second.id,
    }, format="json")
    assert resp.status_code == 400
    assert RadioLink.objects.filter(operator=isp_b).count() == 1

    # The map shows each ISP only its own lines.
    lines = client_b.get("/api/v1/map/points/").json()["radio_links"]
    assert len(lines) == 1 and lines[0]["id"] != link_a.id
