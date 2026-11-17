"""Static-IP device binding (ARP binding) + strict tenant isolation of all enforcement.

Binding: a static line with a bound device works only FROM that device (source IP AND source
MAC), and the IP is pinned to that MAC in the router's ARP table. Copying a live customer's
IP from another device gets an impostor nothing, and can't steal the customer's downloads.

Isolation: every enforcement feature is per-ISP. One ISP's settings, clients, bindings,
portal host or sessions must never reach another ISP's router, and no ISP can read or change
another's through the API. Each isolation test sets up TWO ISPs with deliberately colliding
data (same subnets, same IPs, same MACs) so a leak would actually show.
"""

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.pppoe.models import Client
from apps.pppoe.services import bind_static_device, normalize_mac, provision_client
from apps.provisioning.adapters.base import HotspotUser, PppoeSecret
from apps.provisioning.adapters.dummy import DummyAdapter
from apps.provisioning.enforcement import (
    reconcile_router,
    static_allowlist_targets,
    suspend_targets,
)
from apps.provisioning.onboarding import generate_setup_script
from apps.provisioning.tasks import heal_router_enforcement, reconcile_router_enforcement

from .factories import (
    OperatorFactory,
    PppoeClientFactory,
    RouterFactory,
    SessionFactory,
    UserFactory,
)
from .test_enforcement import FakeRouterOS, _adapter, _comments

pytestmark = pytest.mark.django_db

MAC_A = "AA:BB:CC:00:00:01"
MAC_B = "AA:BB:CC:00:00:02"


def _static(router, ip, status="active", mac="", **kw):
    return PppoeClientFactory(
        operator=router.operator, router=router, status=status, connection_type="static",
        pppoe_username=None, static_ip=ip, static_mac=mac, **kw,
    )


def _api(operator, role=Role.TENANT_OWNER):
    api = APIClient()
    api.force_authenticate(user=UserFactory(operator=operator, is_staff=True, role=role))
    return api


def _bindings_for(router):
    pushed = [c for c in DummyAdapter.calls if c[0] == "static_bindings" and c[1] == router.pk]
    return pushed[-1][2] if pushed else None


@pytest.fixture
def subnet_router(router):
    router.static_subnets = "10.7.0.0/24"
    router.save()
    return router


# ===================================================================================
#  MAC handling
# ===================================================================================


class TestNormalizeMac:
    @pytest.mark.parametrize(
        "raw", ["aa:bb:cc:00:00:01", "AA-BB-CC-00-00-01", "aabb.cc00.0001", "AABBCC000001",
                " aa:bb:cc:00:00:01 "],
    )
    def test_accepts_every_common_format(self, raw):
        assert normalize_mac(raw) == MAC_A

    @pytest.mark.parametrize(
        "raw",
        ["", "AA:BB:CC", "AA:BB:CC:00:00:01:02", "GG:BB:CC:00:00:01", "00:00:00:00:00:00",
         "FF:FF:FF:FF:FF:FF", "01:00:5E:00:00:01",  # multicast
         "AA:BB:CC:00:00:01; drop", "AA:BB:CC:00:00:01\"]"],  # injection attempts
    )
    def test_rejects_garbage_broadcast_multicast_and_injection(self, raw):
        with pytest.raises(ValueError):
            normalize_mac(raw)


# ===================================================================================
#  Binding lifecycle
# ===================================================================================


class TestBindingLifecycle:
    def test_install_learns_the_device_from_the_router(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5", status="pending_install")
        DummyAdapter.arp = {"10.7.0.5": "aa:bb:cc:00:00:01"}
        provision_client(c)
        c.refresh_from_db()
        assert c.static_mac == MAC_A
        assert _bindings_for(subnet_router) == (("10.7.0.5", MAC_A),)

    def test_install_with_device_offline_still_succeeds_ip_only(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5", status="pending_install")
        provision_client(c)  # nothing in ARP
        c.refresh_from_db()
        assert c.status == Client.Status.ACTIVE
        assert c.static_mac == ""
        assert static_allowlist_targets(subnet_router) == (["10.7.0.0/24"], ["10.7.0.5"], [])

    def test_bound_ip_is_not_in_the_ip_only_list(self, subnet_router):
        _static(subnet_router, "10.7.0.5", mac=MAC_A)
        _static(subnet_router, "10.7.0.6")
        assert static_allowlist_targets(subnet_router) == (
            ["10.7.0.0/24"], ["10.7.0.6"], [("10.7.0.5", MAC_A)]
        )

    def test_rebinding_after_equipment_swap(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5", mac=MAC_A)
        DummyAdapter.arp = {"10.7.0.5": MAC_B}
        assert bind_static_device(c) == MAC_B
        assert _bindings_for(subnet_router) == (("10.7.0.5", MAC_B),)

    def test_cancelled_client_loses_its_binding(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5", mac=MAC_A, status="cancelled")
        assert static_allowlist_targets(subnet_router)[2] == []
        assert c.static_mac == MAC_A  # history kept; just not allowed


class TestBindDeviceApi:
    def _url(self, c):
        return f"/api/v1/pppoe/clients/{c.pk}/bind-device/"

    def test_learns_from_router(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5")
        DummyAdapter.arp = {"10.7.0.5": MAC_A}
        resp = _api(subnet_router.operator).post(self._url(c), {}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["static_mac"] == MAC_A

    def test_explicit_mac_is_normalised(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5")
        resp = _api(subnet_router.operator).post(
            self._url(c), {"mac": "aa-bb-cc-00-00-02"}, format="json"
        )
        assert resp.status_code == 200
        c.refresh_from_db()
        assert c.static_mac == MAC_B

    @pytest.mark.parametrize("mac", ["not-a-mac", "FF:FF:FF:FF:FF:FF", "x\";/system reset"])
    def test_bad_mac_is_400_and_nothing_changes(self, subnet_router, mac):
        c = _static(subnet_router, "10.7.0.5", mac=MAC_A)
        resp = _api(subnet_router.operator).post(self._url(c), {"mac": mac}, format="json")
        assert resp.status_code == 400
        c.refresh_from_db()
        assert c.static_mac == MAC_A

    def test_no_device_seen_is_400(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5")
        resp = _api(subnet_router.operator).post(self._url(c), {}, format="json")
        assert resp.status_code == 400
        assert "doesn't see any device" in resp.data["detail"]

    def test_pppoe_client_cannot_be_bound(self, router):
        c = PppoeClientFactory(operator=router.operator, router=router)
        resp = _api(router.operator).post(self._url(c), {"mac": MAC_A}, format="json")
        assert resp.status_code == 400

    def test_unreachable_router_is_502(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5")
        DummyAdapter.enforcement_fails = True
        resp = _api(subnet_router.operator).post(self._url(c), {}, format="json")
        assert resp.status_code == 502

    @pytest.mark.parametrize(
        "role, allowed",
        [(Role.TENANT_OWNER, True), (Role.TENANT_ADMIN, True), (Role.TENANT_CARE, True),
         (Role.TENANT_TECHNICIAN, True)],
    )
    def test_roles(self, subnet_router, role, allowed):
        c = _static(subnet_router, "10.7.0.5")
        resp = _api(subnet_router.operator, role).post(self._url(c), {"mac": MAC_A}, format="json")
        assert (resp.status_code == 200) is allowed, resp.data

    def test_anonymous_is_refused(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5")
        resp = APIClient().post(self._url(c), {"mac": MAC_A}, format="json")
        assert resp.status_code in (401, 403)

    def test_patching_static_mac_resyncs_the_router(self, subnet_router):
        c = _static(subnet_router, "10.7.0.5")
        resp = _api(subnet_router.operator).patch(
            f"/api/v1/pppoe/clients/{c.pk}/", {"static_mac": "aabbcc000001"}, format="json"
        )
        assert resp.status_code == 200, resp.data
        assert _bindings_for(subnet_router) == (("10.7.0.5", MAC_A),)


# ===================================================================================
#  RouterOS behaviour (fake REST surface)
# ===================================================================================


class TestBindingOnRouterOS:
    def _setup(self, monkeypatch):
        fake = FakeRouterOS()
        fake.tables["/ip/arp"] = [
            # The bound customer, currently online.
            {".id": "*a1", "address": "10.7.0.5", "mac-address": MAC_A,
             "interface": "ether5", "dynamic": "true"},
            # An impostor answering for the second bound IP right now.
            {".id": "*a2", "address": "10.7.0.6", "mac-address": "DE:AD:BE:EF:00:01",
             "interface": "ether5", "dynamic": "true"},
        ]
        return fake, _adapter(monkeypatch, fake)

    def test_bind_rules_sit_between_check_and_drop(self, monkeypatch):
        fake, adapter = self._setup(monkeypatch)
        adapter.ensure_static_allowlist(
            subnets=["10.7.0.0/24"], allowed_ips=["10.7.0.9"],
            bindings=[("10.7.0.5", MAC_A)],
        )
        filt = _comments(fake, "/ip/firewall/filter")
        assert filt[:4] == [
            "wifi.os: static check", "wifi.os: static bind 10.7.0.5",
            "wifi.os: static known client", "wifi.os: static drop unknown",
        ]
        rule = next(r for r in fake.tables["/ip/firewall/filter"]
                    if r.get("comment") == "wifi.os: static bind 10.7.0.5")
        assert rule["src-address"] == "10.7.0.5" and rule["src-mac-address"] == MAC_A
        ok = {r["address"] for r in fake.tables["/ip/firewall/address-list"]
              if r["list"] == "wifios-static-ok"}
        assert ok == {"10.7.0.9"}  # the BOUND ip must not be allowed by IP alone

    def test_a_binding_added_later_lands_above_the_drop(self, monkeypatch):
        # The ordering bug this guards: inserting "above the ISP's rules" put a new per-client
        # return AFTER our own drop, where it would never be reached.
        fake, adapter = self._setup(monkeypatch)
        adapter.ensure_static_allowlist(
            subnets=["10.7.0.0/24"], allowed_ips=[], bindings=[("10.7.0.5", MAC_A)]
        )
        adapter.ensure_static_allowlist(
            subnets=["10.7.0.0/24"], allowed_ips=[],
            bindings=[("10.7.0.5", MAC_A), ("10.7.0.6", MAC_B)],
        )
        filt = _comments(fake, "/ip/firewall/filter")
        drop = filt.index("wifi.os: static drop unknown")
        assert filt.index("wifi.os: static bind 10.7.0.6") < drop
        assert filt.index("wifi.os: static bind 10.7.0.5") < drop
        assert filt.index("wifi.os: static check") < filt.index("wifi.os: static bind 10.7.0.5")
        assert drop < filt.index("defconf: fasttrack")

    def test_order_self_heals_after_an_isp_reorders_rules(self, monkeypatch):
        fake, adapter = self._setup(monkeypatch)
        kw = dict(subnets=["10.7.0.0/24"], allowed_ips=[], bindings=[("10.7.0.5", MAC_A)])
        adapter.ensure_static_allowlist(**kw)
        table = fake.tables["/ip/firewall/filter"]
        drop = next(r for r in table if r.get("comment") == "wifi.os: static drop unknown")
        table.remove(drop)
        table.insert(1, drop)  # dragged above the bind rule
        adapter.ensure_static_allowlist(**kw)
        filt = _comments(fake, "/ip/firewall/filter")
        bind = filt.index("wifi.os: static bind 10.7.0.5")
        assert bind < filt.index("wifi.os: static drop unknown")

    def test_arp_pins_the_real_device_even_over_an_impostor(self, monkeypatch):
        fake, adapter = self._setup(monkeypatch)
        adapter.ensure_static_allowlist(
            subnets=["10.7.0.0/24"], allowed_ips=[],
            bindings=[("10.7.0.5", MAC_A), ("10.7.0.6", MAC_B)],
        )
        pins = {r["address"]: r for r in fake.tables["/ip/arp"]
                if (r.get("comment") or "").startswith("wifi.os: static")}
        assert pins["10.7.0.5"]["mac-address"] == MAC_A
        assert pins["10.7.0.6"]["mac-address"] == MAC_B  # not the impostor's DE:AD:BE:EF
        assert pins["10.7.0.6"]["interface"] == "ether5"
        assert not any(r.get("mac-address") == "DE:AD:BE:EF:00:01" for r in fake.tables["/ip/arp"])

    def test_offline_device_is_deferred_not_guessed(self, monkeypatch):
        fake, adapter = self._setup(monkeypatch)
        result = adapter.ensure_static_allowlist(
            subnets=["10.7.0.0/24"], allowed_ips=[], bindings=[("10.7.0.77", MAC_A)]
        )
        assert not any(r.get("address") == "10.7.0.77" for r in fake.tables["/ip/arp"])
        assert "10.7.0.77 offline" in result.message

    def test_rebind_patches_the_pin_and_unbind_removes_it(self, monkeypatch):
        fake, adapter = self._setup(monkeypatch)
        base = dict(subnets=["10.7.0.0/24"], allowed_ips=[])
        adapter.ensure_static_allowlist(**base, bindings=[("10.7.0.5", MAC_A)])
        adapter.ensure_static_allowlist(**base, bindings=[("10.7.0.5", MAC_B)])
        pin = next(r for r in fake.tables["/ip/arp"] if r.get("address") == "10.7.0.5"
                   and (r.get("comment") or "").startswith("wifi.os"))
        assert pin["mac-address"] == MAC_B
        adapter.ensure_static_allowlist(**base, bindings=[])
        arp = fake.tables["/ip/arp"]
        assert not any((r.get("comment") or "").startswith("wifi.os") for r in arp)
        assert "wifi.os: static bind 10.7.0.5" not in _comments(fake, "/ip/firewall/filter")

    def test_switching_off_clears_bind_rules_and_pins(self, monkeypatch):
        fake, adapter = self._setup(monkeypatch)
        adapter.ensure_static_allowlist(
            subnets=["10.7.0.0/24"], allowed_ips=[], bindings=[("10.7.0.5", MAC_A)]
        )
        adapter.ensure_static_allowlist(subnets=[], allowed_ips=[], bindings=[("10.7.0.5", MAC_A)])
        assert not any((c or "").startswith("wifi.os: static")
                       for c in _comments(fake, "/ip/firewall/filter"))
        arp = fake.tables["/ip/arp"]
        assert not any((r.get("comment") or "").startswith("wifi.os") for r in arp)

    def test_learn_mac(self, monkeypatch):
        _, adapter = self._setup(monkeypatch)
        assert adapter.learn_mac("10.7.0.5") == MAC_A
        assert adapter.learn_mac("10.7.0.99") == ""


# ===================================================================================
#  STRICT TENANT ISOLATION
#  Two ISPs with colliding data. Nothing of one may reach, be visible to, or be changed by
#  the other.
# ===================================================================================


@pytest.fixture
def two_isps(db):
    op_a = OperatorFactory(slug="isp-alpha", name="Alpha Net")
    op_b = OperatorFactory(slug="isp-bravo", name="Bravo Net")
    ra = RouterFactory(operator=op_a, static_subnets="10.7.0.0/24")
    rb = RouterFactory(operator=op_b, static_subnets="10.7.0.0/24")  # SAME subnet on purpose
    # SAME IP on both ISPs, different devices.
    ca = _static(ra, "10.7.0.5", mac=MAC_A)
    cb = _static(rb, "10.7.0.5", mac=MAC_B)
    return op_a, op_b, ra, rb, ca, cb


class TestTenantIsolationApi:
    def test_cannot_see_or_edit_another_isps_router(self, two_isps):
        op_a, _, _, rb, _, _ = two_isps
        api = _api(op_a)
        assert api.get(f"/api/v1/routers/{rb.pk}/").status_code == 404
        resp = api.patch(f"/api/v1/routers/{rb.pk}/", {"static_subnets": ""}, format="json")
        assert resp.status_code == 404
        rb.refresh_from_db()
        assert rb.static_subnets == "10.7.0.0/24"
        assert _bindings_for(rb) is None  # nothing was pushed to B's router

    def test_cannot_bind_another_isps_client(self, two_isps):
        op_a, _, _, _, _, cb = two_isps
        resp = _api(op_a).post(
            f"/api/v1/pppoe/clients/{cb.pk}/bind-device/", {"mac": MAC_A}, format="json"
        )
        assert resp.status_code == 404
        cb.refresh_from_db()
        assert cb.static_mac == MAC_B

    @pytest.mark.parametrize("role", [Role.TENANT_OWNER, Role.TENANT_ADMIN,
                                      Role.TENANT_CARE, Role.TENANT_TECHNICIAN])
    def test_no_role_crosses_tenants(self, two_isps, role):
        op_a, _, _, rb, _, cb = two_isps
        api = _api(op_a, role)
        assert api.get(f"/api/v1/pppoe/clients/{cb.pk}/").status_code in (403, 404)
        assert api.patch(f"/api/v1/pppoe/clients/{cb.pk}/", {"static_mac": MAC_A},
                         format="json").status_code in (403, 404)
        assert api.post(f"/api/v1/pppoe/clients/{cb.pk}/bind-device/", {"mac": MAC_A},
                        format="json").status_code in (403, 404)
        assert api.patch(f"/api/v1/routers/{rb.pk}/", {"static_subnets": ""},
                         format="json").status_code in (403, 404)
        cb.refresh_from_db()
        rb.refresh_from_db()
        assert cb.static_mac == MAC_B and rb.static_subnets == "10.7.0.0/24"

    def test_clients_list_never_shows_the_other_isps_static_lines(self, two_isps):
        op_a, _, _, _, ca, cb = two_isps
        data = _api(op_a).get("/api/v1/pppoe/clients/").data
        ids = {r["id"] for r in (data["results"] if isinstance(data, dict) else data)}
        assert ca.pk in ids and cb.pk not in ids

    def test_cannot_move_own_client_onto_another_isps_router(self, two_isps):
        op_a, _, _, rb, ca, _ = two_isps
        resp = _api(op_a).patch(
            f"/api/v1/pppoe/clients/{ca.pk}/", {"router": rb.pk}, format="json"
        )
        assert resp.status_code == 400
        ca.refresh_from_db()
        assert ca.router.operator_id == op_a.pk
        assert _bindings_for(rb) is None

    def test_cannot_create_a_static_client_on_another_isps_router(self, two_isps):
        op_a, _, ra, rb, ca, _ = two_isps
        resp = _api(op_a).post(
            "/api/v1/pppoe/clients/",
            {"full_name": "X", "plan": ca.plan_id, "router": rb.pk, "connection_type": "static",
             "static_ip": "10.7.0.9", "billing_day": 1},
            format="json",
        )
        assert resp.status_code == 400
        assert not Client.objects.filter(router=rb, static_ip="10.7.0.9").exists()

    def test_subnet_validation_never_names_the_other_isps_clients(self, two_isps):
        op_a, _, ra, _, _, cb = two_isps
        # A narrows its subnet: only A's clients may be checked or named in the error.
        resp = _api(op_a).patch(
            f"/api/v1/routers/{ra.pk}/", {"static_subnets": "10.99.0.0/24"}, format="json"
        )
        assert resp.status_code == 400
        assert cb.account_number not in str(resp.data)


class TestTenantIsolationRouter:
    def test_each_router_gets_only_its_own_isps_bindings(self, two_isps):
        _, _, ra, rb, ca, cb = two_isps
        reconcile_router(ra)
        reconcile_router(rb)
        assert _bindings_for(ra) == (("10.7.0.5", MAC_A),)
        assert _bindings_for(rb) == (("10.7.0.5", MAC_B),)

    def test_a_foreign_client_row_on_the_router_is_ignored(self, two_isps):
        # Defence in depth: even a corrupt row pointing B's client at A's router (which the
        # API forbids) must never be honoured on A's router.
        _, op_b, ra, _, _, _ = two_isps
        PppoeClientFactory(operator=op_b, router=ra, status="active", connection_type="static",
                           pppoe_username=None, static_ip="10.7.0.50", static_mac=MAC_B)
        subnets, unbound, bindings = static_allowlist_targets(ra)
        assert ("10.7.0.50", MAC_B) not in bindings and "10.7.0.50" not in unbound

    def test_reconcile_never_touches_the_other_isps_lines(self, two_isps):
        _, op_b, ra, rb, _, _ = two_isps
        b_line = PppoeClientFactory(operator=op_b, router=rb, status="suspended")
        DummyAdapter.pppoe_secrets = [PppoeSecret(username=b_line.pppoe_username, profile="x")]
        reconcile_router(ra)
        assert not any(c[0] in ("pppoe_suspend", "pppoe_remove", "pppoe_enable")
                       and c[1] == b_line.pppoe_username for c in DummyAdapter.calls)

    def test_another_isps_session_is_never_entitled_on_this_router(self, two_isps):
        op_a, op_b, ra, rb, _, _ = two_isps
        b_session = SessionFactory(operator=op_b, router=rb, hotspot_username="b-user")
        DummyAdapter.hotspot_users = [
            HotspotUser(username="b-user", comment=f"wifi.os session #{b_session.pk}")
        ]
        assert reconcile_router(ra)["hotspot_removed"] == 1

    def test_portal_and_pay_hosts_are_each_isps_own(self, two_isps, settings):
        settings.PORTAL_BASE_URL = ""  # real per-ISP subdomains
        _, _, ra, rb, _, _ = two_isps
        hosts_a, redirect_a = suspend_targets(ra)
        hosts_b, redirect_b = suspend_targets(rb)
        assert any("isp-alpha" in h for h in hosts_a) and not any("isp-bravo" in h for h in hosts_a)
        assert any("isp-bravo" in h for h in hosts_b) and not any("isp-alpha" in h for h in hosts_b)
        assert "isp-alpha" in redirect_a and f"router={ra.pk}" in redirect_a
        script_a = generate_setup_script(ra)
        assert "isp-bravo" not in script_a
        assert ra.enrollment_token in script_a and rb.enrollment_token not in script_a

    def test_scheduled_tasks_push_each_router_its_own_hosts(self, two_isps, settings):
        settings.PORTAL_BASE_URL = ""
        _, _, ra, rb, _, _ = two_isps
        heal_router_enforcement()
        reconcile_router_enforcement()
        pushed = {c[1]: c[2] for c in DummyAdapter.calls if c[0] == "portal_reachable"}
        assert any("isp-alpha" in h for h in pushed[ra.pk])
        assert not any("isp-bravo" in h for h in pushed[ra.pk])
        assert any("isp-bravo" in h for h in pushed[rb.pk])
        assert _bindings_for(ra) == (("10.7.0.5", MAC_A),)
        assert _bindings_for(rb) == (("10.7.0.5", MAC_B),)

    def test_one_isps_unreachable_router_does_not_stop_the_other(self, two_isps, monkeypatch):
        from apps.provisioning import enforcement

        _, _, ra, rb, _, _ = two_isps
        real = enforcement.reconcile_router

        def flaky(router):
            if router.pk == ra.pk:
                raise RuntimeError("alpha router offline")
            return real(router)

        monkeypatch.setattr(enforcement, "reconcile_router", flaky)
        reconcile_router_enforcement()
        assert _bindings_for(rb) == (("10.7.0.5", MAC_B),)
