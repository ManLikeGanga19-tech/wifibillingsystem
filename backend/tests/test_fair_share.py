"""Fair-share uplink: one parent queue just under the WAN line with every customer queue
beneath it, so a full line is shared by the router instead of lagging behind the provider.

Covers the switch (validation, push on change, tenant isolation, RBAC), the RouterOS side
against an in-memory fake router (create/attach/detach, never hijacking an ISP's own queue
tree, parent ensured before any profile names it), the hourly heal, and the burst-aware
oversubscription figures that motivated it (production RB951, 2026-12-08: 24 Mbps sold
looked like 0.8x on a 30 Mbps line, but bursting customers could ask for 35)."""

import ipaddress

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.provisioning.adapters.dummy import DummyAdapter
from apps.provisioning.adapters.mikrotik import MikroTikRestAdapter, _pool_networks
from apps.provisioning.models import Router
from apps.provisioning.tasks import heal_router_enforcement

from .factories import PppoeClientFactory, RouterFactory, ServicePlanFactory, UserFactory

pytestmark = pytest.mark.django_db

PARENT = Router.FAIR_SHARE_QUEUE


def api_as(operator, role=Role.TENANT_OWNER):
    c = APIClient()
    c.force_authenticate(user=UserFactory(operator=operator, is_staff=True, role=role))
    return c


def fair_share_calls():
    return [c for c in DummyAdapter.calls if c[0] == "fair_share"]


@pytest.fixture(autouse=True)
def _reset_dummy():
    DummyAdapter.calls = []
    yield
    DummyAdapter.calls = []


# --- the model ---------------------------------------------------------------------------


def test_cap_is_just_under_the_line():
    r = RouterFactory(uplink_mbps=30, fair_share_enabled=True)
    assert r.fair_share_limit_kbps == 27_900
    assert r.parent_queue == PARENT


@pytest.mark.parametrize("enabled,uplink", [(False, 30), (True, None)])
def test_parent_is_none_unless_on_with_a_line_speed(enabled, uplink):
    r = RouterFactory(uplink_mbps=uplink, fair_share_enabled=enabled)
    assert r.fair_share_active is False
    assert r.parent_queue == "none"


# --- the switch (API) ----------------------------------------------------------------------


def test_cannot_switch_on_without_an_uplink(django_capture_on_commit_callbacks):
    r = RouterFactory(uplink_mbps=None)
    with django_capture_on_commit_callbacks(execute=True):
        resp = api_as(r.operator).patch(
            f"/api/v1/routers/{r.id}/", {"fair_share_enabled": True}, format="json"
        )
    assert resp.status_code == 400
    assert "fair_share_enabled" in resp.json()
    assert fair_share_calls() == []


def test_switching_on_pushes_it_to_the_router(django_capture_on_commit_callbacks):
    r = RouterFactory(uplink_mbps=30)
    with django_capture_on_commit_callbacks(execute=True):
        resp = api_as(r.operator).patch(
            f"/api/v1/routers/{r.id}/", {"fair_share_enabled": True}, format="json"
        )
    assert resp.status_code == 200, resp.content
    assert resp.json()["fair_share_limit_kbps"] == 27_900
    assert fair_share_calls() == [("fair_share", r.pk, True, 27_900)]


def test_switching_off_pushes_the_removal(django_capture_on_commit_callbacks):
    r = RouterFactory(uplink_mbps=30, fair_share_enabled=True)
    with django_capture_on_commit_callbacks(execute=True):
        api_as(r.operator).patch(
            f"/api/v1/routers/{r.id}/", {"fair_share_enabled": False}, format="json"
        )
    assert fair_share_calls() == [("fair_share", r.pk, False, 27_900)]


def test_a_new_line_speed_resizes_the_cap_while_on(django_capture_on_commit_callbacks):
    r = RouterFactory(uplink_mbps=30, fair_share_enabled=True)
    with django_capture_on_commit_callbacks(execute=True):
        api_as(r.operator).patch(f"/api/v1/routers/{r.id}/", {"uplink_mbps": 50}, format="json")
    assert fair_share_calls() == [("fair_share", r.pk, True, 46_500)]


def test_unrelated_edits_do_not_touch_the_queue_tree(django_capture_on_commit_callbacks):
    r = RouterFactory(uplink_mbps=30, fair_share_enabled=True)
    with django_capture_on_commit_callbacks(execute=True):
        api_as(r.operator).patch(f"/api/v1/routers/{r.id}/", {"name": "Renamed"}, format="json")
    # And while OFF, a line-speed edit pushes nothing either.
    off = RouterFactory(uplink_mbps=30, operator=r.operator)
    with django_capture_on_commit_callbacks(execute=True):
        api_as(r.operator).patch(f"/api/v1/routers/{off.id}/", {"uplink_mbps": 40}, format="json")
    assert fair_share_calls() == []


def test_one_isp_cannot_flip_another_isps_router(django_capture_on_commit_callbacks):
    mine = RouterFactory(operator__slug="isp-a", uplink_mbps=30)
    theirs = RouterFactory(operator__slug="isp-b", uplink_mbps=30)
    with django_capture_on_commit_callbacks(execute=True):
        resp = api_as(mine.operator).patch(
            f"/api/v1/routers/{theirs.id}/", {"fair_share_enabled": True}, format="json"
        )
    assert resp.status_code == 404
    theirs.refresh_from_db()
    assert theirs.fair_share_enabled is False
    assert fair_share_calls() == []


def test_a_role_without_router_access_cannot_flip_it():
    r = RouterFactory(uplink_mbps=30)
    resp = api_as(r.operator, Role.TENANT_CARE).patch(
        f"/api/v1/routers/{r.id}/", {"fair_share_enabled": True}, format="json"
    )
    assert resp.status_code == 403
    r.refresh_from_db()
    assert r.fair_share_enabled is False


# --- the hourly heal -----------------------------------------------------------------------


def test_heal_reasserts_only_where_switched_on(mocker):
    mocker.patch.object(Router, "is_reachable", new_callable=mocker.PropertyMock,
                        return_value=True)
    on = RouterFactory(operator__slug="isp-a", uplink_mbps=30, fair_share_enabled=True)
    RouterFactory(operator__slug="isp-b", uplink_mbps=30, fair_share_enabled=False)
    heal_router_enforcement()
    assert [c[1] for c in fair_share_calls()] == [on.pk]


# --- the RouterOS side (in-memory fake router) ---------------------------------------------


class FakeROS:
    """Just enough RouterOS REST for these tests: tables of rows, `?name=` filtering,
    put/patch/delete by .id, and RouterOS's refusal of a parent that does not exist."""

    def __init__(self, tables):
        self.tables = {k: [dict(r) for r in v] for k, v in tables.items()}
        self._n = 1000
        self.writes = []

    class _Resp:
        def __init__(self, data):
            self._data = data
            self.status_code = 200

        def json(self):
            return self._data

        def raise_for_status(self):
            return None

    def _split(self, path):
        base, _, rid = path.rpartition("/")
        return (base, rid) if rid.startswith("*") else (path, None)

    def get(self, path, params=None):
        rows = self.tables.get(path, [])
        filters = {k: v for k, v in (params or {}).items() if not k.startswith(".")}
        return self._Resp([r for r in rows if all(r.get(k) == v for k, v in filters.items())])

    def _check_parent(self, body):
        for key in ("parent-queue", "parent"):
            want = body.get(key)
            if want and want != "none":
                names = {q["name"] for q in self.tables.get("/queue/simple", [])}
                assert want in names, f"RouterOS would reject: no such queue {want!r}"

    def put(self, path, json=None):
        self._check_parent(json)
        self._n += 1
        row = {".id": f"*{self._n}", **json}
        self.tables.setdefault(path, []).append(row)
        self.writes.append(("put", path, json))
        return self._Resp(row)

    def patch(self, path, json=None):
        self._check_parent(json)
        base, rid = self._split(path)
        row = next(r for r in self.tables[base] if r[".id"] == rid)
        row.update(json)
        self.writes.append(("patch", path, json))
        return self._Resp(row)

    def delete(self, path):
        base, rid = self._split(path)
        self.tables[base] = [r for r in self.tables[base] if r[".id"] != rid]
        self.writes.append(("delete", path, None))
        return self._Resp({})

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def row(self, path, name):
        return next((r for r in self.tables.get(path, []) if r.get("name") == name), None)


def homelink_like():
    """Shaped on the production RB951: PPPoE + hotspot pools, plan profiles, a profile with
    no speed (RouterOS's own default), and one profile the ISP parented themselves."""
    return FakeROS({
        "/ip/pool": [
            {".id": "*1", "name": "hs-pool", "ranges": "10.5.50.10-10.5.50.254"},
            {".id": "*2", "name": "pppoe-pool", "ranges": "10.6.0.10-10.6.0.254"},
        ],
        "/ppp/profile": [
            {".id": "*a", "name": "default"},
            {".id": "*b", "name": "home-gold", "rate-limit": "15360k/15360k"},
            {".id": "*c", "name": "home-bronze", "rate-limit": "8192k/8192k"},
            {".id": "*d", "name": "isp-own", "rate-limit": "5M/5M", "parent-queue": "their-tree"},
        ],
        "/ip/hotspot/user/profile": [
            {".id": "*h1", "name": "hs-3m", "rate-limit": "1M/3M"},
        ],
        "/queue/simple": [
            {".id": "*q0", "name": "their-tree", "target": "10.9.0.0/24"},
            {".id": "*q1", "name": "<pppoe-jane>", "dynamic": "true"},
            {".id": "*q2", "name": "wifios-HOME1", "target": "10.7.0.5/32"},
            {".id": "*q3", "name": "office-cam", "target": "10.7.0.99/32"},
        ],
    })


def adapter_for(fake, mocker, **router_kw):
    r = RouterFactory(provisioning_backend=Router.Backend.MIKROTIK_REST,
                      management_host="10.0.0.9", password="x", **router_kw)
    a = MikroTikRestAdapter(r)
    mocker.patch.object(a, "_client", return_value=fake)
    return a


def test_switching_on_builds_the_parent_and_hangs_customers_under_it(mocker):
    fake = homelink_like()
    adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=True).ensure_fair_share()

    parent = fake.row("/queue/simple", PARENT)
    assert parent["max-limit"] == "27900k/27900k"
    # Both customer pools, collapsed to covering networks — nothing outside them.
    targets = {ipaddress.ip_network(t) for t in parent["target"].split(",")}
    for ip in ("10.5.50.10", "10.5.50.254", "10.6.0.10", "10.6.0.254"):
        assert any(ipaddress.ip_address(ip) in n for n in targets), ip
    assert not any(ipaddress.ip_address("10.6.0.1") in n for n in targets)  # the gateway

    assert fake.row("/ppp/profile", "home-gold")["parent-queue"] == PARENT
    assert fake.row("/ppp/profile", "home-bronze")["parent-queue"] == PARENT
    assert fake.row("/ip/hotspot/user/profile", "hs-3m")["parent-queue"] == PARENT
    assert fake.row("/queue/simple", "wifios-HOME1")["parent"] == PARENT


def test_never_hijacks_what_the_isp_built_themselves(mocker):
    fake = homelink_like()
    adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=True).ensure_fair_share()
    assert fake.row("/ppp/profile", "isp-own")["parent-queue"] == "their-tree"
    assert "parent-queue" not in fake.row("/ppp/profile", "default")  # no speed -> no queue
    assert "parent" not in fake.row("/queue/simple", "office-cam")    # not a WIFI.OS queue
    assert "parent" not in fake.row("/queue/simple", "<pppoe-jane>")  # dynamic: RouterOS's


def test_it_is_idempotent(mocker):
    fake = homelink_like()
    a = adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=True)
    a.ensure_fair_share()
    fake.writes.clear()
    a.ensure_fair_share()
    # Second run: the parent's own upsert and nothing else — every child already points at it.
    parent_id = fake.row("/queue/simple", PARENT)[".id"]
    assert [(w[0], w[1]) for w in fake.writes] == [("patch", f"/queue/simple/{parent_id}")]
    assert len([q for q in fake.tables["/queue/simple"] if q["name"] == PARENT]) == 1


def test_switching_off_detaches_ours_then_removes_the_parent(mocker):
    fake = homelink_like()
    on = adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=True)
    on.ensure_fair_share()
    on.router.fair_share_enabled = False
    on.ensure_fair_share()

    assert fake.row("/queue/simple", PARENT) is None
    assert fake.row("/ppp/profile", "home-gold")["parent-queue"] == "none"
    assert fake.row("/ip/hotspot/user/profile", "hs-3m")["parent-queue"] == "none"
    assert fake.row("/queue/simple", "wifios-HOME1")["parent"] == "none"
    assert fake.row("/ppp/profile", "isp-own")["parent-queue"] == "their-tree"  # untouched


def test_a_new_plan_lands_under_the_parent_even_if_it_was_deleted_by_hand(mocker):
    fake = homelink_like()  # no parent queue on the router yet
    a = adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=True)
    plan = ServicePlanFactory(operator=a.router.operator)
    a.ensure_pppoe_profile(plan)  # FakeROS asserts the parent exists before it is named
    assert fake.row("/ppp/profile", plan.mikrotik_profile)["parent-queue"] == PARENT
    assert fake.row("/queue/simple", PARENT) is not None


def test_with_fair_share_off_a_plan_push_leaves_parents_alone(mocker):
    fake = homelink_like()
    a = adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=False)
    plan = ServicePlanFactory(operator=a.router.operator)
    a.ensure_pppoe_profile(plan)
    assert "parent-queue" not in fake.row("/ppp/profile", plan.mikrotik_profile)
    assert fake.row("/queue/simple", PARENT) is None


def test_a_router_with_no_customer_ranges_refuses_rather_than_guessing(mocker):
    from apps.provisioning.adapters.base import ProvisioningError

    fake = FakeROS({"/ip/pool": [], "/queue/simple": []})
    a = adapter_for(fake, mocker, uplink_mbps=30, fair_share_enabled=True)
    with pytest.raises(ProvisioningError):
        a.ensure_fair_share()


def test_pool_ranges_become_covering_networks():
    nets = _pool_networks("10.6.0.10-10.6.0.254, 10.7.0.0/24, junk")
    covered = ipaddress.collapse_addresses(nets)
    assert ipaddress.ip_network("10.7.0.0/24") in list(covered)
    assert any(ipaddress.ip_address("10.6.0.200") in n for n in nets)
    assert not any(ipaddress.ip_address("10.6.0.9") in n for n in nets)


# --- burst-aware oversubscription -----------------------------------------------------------


def test_diagnose_reports_what_the_line_faces_at_burst():
    """The production case: 0.8x at base speed, but more than the line at burst."""
    r = RouterFactory(uplink_mbps=30)
    gold = ServicePlanFactory(operator=r.operator, download_kbps=15_000,
                              burst_download_kbps=20_000, burst_upload_kbps=20_000)
    bronze = ServicePlanFactory(operator=r.operator, download_kbps=8_000,
                                burst_download_kbps=15_000, burst_upload_kbps=15_000)
    flat = ServicePlanFactory(operator=r.operator, download_kbps=1_000)
    for plan in (gold, bronze, flat):
        PppoeClientFactory(operator=r.operator, router=r, plan=plan, status="active")

    body = api_as(r.operator).get(f"/api/v1/routers/{r.id}/diagnose/").json()
    assert body["sold_download_mbps"] == 24.0
    assert body["sold_burst_download_mbps"] == 36.0  # a plan without burst counts its base
    assert body["burst_oversubscription_ratio"] == 1.2
    assert body["fair_share_enabled"] is False


# --- FastTrack (production RB951, 2026-12-23: 88 Mbps to three 8 Mbps clients) -------------


def with_fasttrack(fake, disabled="false"):
    fake.tables["/ip/firewall/filter"] = [
        {".id": "*f1", "chain": "forward", "action": "accept", "disabled": "false"},
        {".id": "*f2", "chain": "forward", "action": "fasttrack-connection",
         "disabled": disabled, "comment": "defconf: fasttrack"},
    ]
    return fake


def test_fasttrack_is_disabled_not_deleted(mocker):
    fake = with_fasttrack(homelink_like())
    adapter_for(fake, mocker).disable_fasttrack()
    rules = {r[".id"]: r for r in fake.tables["/ip/firewall/filter"]}
    assert rules["*f2"]["disabled"] == "true"          # kept, visible, reversible
    assert rules["*f2"]["comment"] == "defconf: fasttrack"
    assert rules["*f1"]["disabled"] == "false"         # other rules untouched


def test_disabling_fasttrack_is_idempotent(mocker):
    fake = with_fasttrack(homelink_like(), disabled="true")
    adapter_for(fake, mocker).disable_fasttrack()
    assert fake.writes == []


def test_diagnose_sees_a_live_fasttrack_rule_until_it_is_disabled(mocker):
    fake = with_fasttrack(homelink_like())
    a = adapter_for(fake, mocker)
    assert a._fasttrack_rule_ids(fake) == ["*f2"]
    a.disable_fasttrack()
    assert a._fasttrack_rule_ids(fake) == []


def test_diagnose_api_reports_fasttrack():
    r = RouterFactory(uplink_mbps=60)
    body = api_as(r.operator).get(f"/api/v1/routers/{r.id}/diagnose/").json()
    assert body["fasttrack_active"] is False  # the dummy router has none


def test_heal_turns_fasttrack_off_on_every_reachable_router(mocker):
    mocker.patch.object(Router, "is_reachable", new_callable=mocker.PropertyMock,
                        return_value=True)
    r = RouterFactory(uplink_mbps=30, fair_share_enabled=False)
    heal_router_enforcement()
    assert ("fasttrack_off", r.pk) in DummyAdapter.calls


def test_saving_the_uplink_turns_fasttrack_off(django_capture_on_commit_callbacks):
    r = RouterFactory(uplink_mbps=30, fair_share_enabled=True)
    with django_capture_on_commit_callbacks(execute=True):
        api_as(r.operator).patch(f"/api/v1/routers/{r.id}/", {"uplink_mbps": 60}, format="json")
    assert ("fasttrack_off", r.pk) in DummyAdapter.calls
