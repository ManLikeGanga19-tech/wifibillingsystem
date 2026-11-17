"""Static-IP allow-list and portal reachability.

* An unused address on a static segment must not be free internet: once an ISP declares a
  router's static subnets, only provisioned static clients may use them.
* An unpaid hotspot phone must be able to load the HTTPS payment portal, which needs the
  IP-level walled garden, not just the HTTP one.
"""

import pytest
from rest_framework.exceptions import ValidationError

from apps.pppoe.models import Client
from apps.pppoe.serializers import ClientSerializer
from apps.pppoe.services import delete_client, provision_client
from apps.provisioning.adapters.dummy import DummyAdapter
from apps.provisioning.enforcement import reconcile_router, static_allowlist_targets
from apps.provisioning.onboarding import generate_setup_script
from apps.provisioning.serializers import RouterSerializer
from apps.provisioning.tasks import heal_router_enforcement

from .factories import PppoeClientFactory, RouterFactory
from .test_enforcement import FakeRouterOS, _adapter, _comments

pytestmark = pytest.mark.django_db


def _static(router, ip, status="active", **kw):
    return PppoeClientFactory(
        operator=router.operator, router=router, status=status, connection_type="static",
        pppoe_username=None, static_ip=ip, **kw,
    )


def _calls(name):
    return [c for c in DummyAdapter.calls if c[0] == name]


class TestRouterSubnetValidation:
    def _save(self, router, value):
        s = RouterSerializer(router, data={"static_subnets": value}, partial=True)
        s.is_valid(raise_exception=True)
        return s.save()

    def test_normalises_and_pushes(self, router):
        _static(router, "10.7.0.5")
        saved = self._save(router, "10.7.0.9/24, 10.8.0.0/24")
        assert saved.static_subnets == "10.7.0.0/24\n10.8.0.0/24"
        pushed = ("static_allowlist", ("10.7.0.0/24", "10.8.0.0/24"), ("10.7.0.5",))
        assert pushed in DummyAdapter.calls

    @pytest.mark.parametrize(
        "value, needle",
        [
            ("not-a-subnet", "not a valid subnet"),
            ("10.0.0.0/8", "wider than a /16"),
            ("10.5.50.0/25", "hotspot network"),
            ("10.6.0.0/24", "PPPoE pool"),
            ("fd00::/64", "IPv4"),
        ],
    )
    def test_refuses_what_would_cut_off_customers(self, router, value, needle):
        with pytest.raises(ValidationError) as exc:
            self._save(router, value)
        assert needle in str(exc.value)

    def test_refuses_a_list_that_strands_an_existing_client(self, router):
        c = _static(router, "10.9.0.5")
        with pytest.raises(ValidationError) as exc:
            self._save(router, "10.7.0.0/24")
        assert c.account_number in str(exc.value)

    def test_clearing_switches_it_off_on_the_router(self, router):
        router.static_subnets = "10.7.0.0/24"
        router.save()
        self._save(router, "")
        assert ("static_allowlist", (), ()) in DummyAdapter.calls


class TestClientIpValidation:
    def test_ip_outside_the_routers_subnets_is_refused(self, router):
        router.static_subnets = "10.7.0.0/24"
        router.save()
        c = _static(router, "10.7.0.5")
        s = ClientSerializer(c, data={"static_ip": "10.9.9.9"}, partial=True)
        assert not s.is_valid()
        assert "outside this router" in str(s.errors["static_ip"])

    def test_no_declared_subnets_means_no_restriction(self, router):
        c = _static(router, "10.7.0.5")
        s = ClientSerializer(c, data={"static_ip": "172.16.0.9"}, partial=True)
        assert s.is_valid(), s.errors


class TestAllowListFollowsTheClients:
    def test_only_provisioned_lines_are_allowed(self, router):
        router.static_subnets = "10.7.0.0/24"
        router.save()
        _static(router, "10.7.0.5")
        _static(router, "10.7.0.6", status="suspended")  # the suspend wall governs it
        _static(router, "10.7.0.7", status="cancelled")  # must be dropped again
        _static(router, "10.7.0.8", status="pending_install")  # not on the router yet
        PppoeClientFactory(operator=router.operator, router=router)  # PPPoE: irrelevant
        assert static_allowlist_targets(router) == (
            ["10.7.0.0/24"], ["10.7.0.5", "10.7.0.6"], []
        )

    def test_provisioning_a_static_client_lets_it_through(self, router):
        router.static_subnets = "10.7.0.0/24"
        router.save()
        c = _static(router, "10.7.0.5", status="pending_install")
        provision_client(c)
        last = _calls("static_allowlist")[-1]
        assert last == ("static_allowlist", ("10.7.0.0/24",), ("10.7.0.5",))

    def test_deleting_a_static_client_walls_its_ip(self, router):
        router.static_subnets = "10.7.0.0/24"
        router.save()
        c = _static(router, "10.7.0.5")
        delete_client(c)
        assert ("static_remove", "10.7.0.5") in DummyAdapter.calls  # was remove_pppoe_user
        assert not Client.objects.filter(pk=c.pk).exists()
        assert _calls("static_allowlist")[-1] == ("static_allowlist", ("10.7.0.0/24",), ())

    def test_reconciler_reasserts_it(self, router):
        router.static_subnets = "10.7.0.0/24"
        router.save()
        _static(router, "10.7.0.5")
        reconcile_router(router)
        assert _calls("static_allowlist")

    def test_routers_without_subnets_are_left_alone(self, router):
        _static(router, "10.7.0.5")
        reconcile_router(router)
        assert not _calls("static_allowlist")


class TestPortalReachable:
    def test_hourly_heal_opens_the_portal_on_every_router(self):
        router = RouterFactory()  # no clients at all: a hotspot-only router
        heal_router_enforcement()
        assert any(
            c[0] == "portal_reachable" and c[1] == router.pk and c[2] for c in DummyAdapter.calls
        )

    def test_setup_script_opens_https_walled_garden(self, router):
        script = generate_setup_script(router)
        assert "/ip hotspot walled-garden ip add dst-host=" in script
        assert "/ip hotspot walled-garden add dst-host=" in script


# ---- RouterOS side -----------------------------------------------------------------------


class TestOnRouterOS:
    def test_allowlist_sits_above_isp_rules_and_lists_are_exact(self, monkeypatch):
        fake = FakeRouterOS()
        fake.tables["/ip/firewall/address-list"] = [
            {".id": "*90", "list": "wifios-static-ok", "address": "10.7.0.99"},  # stale
        ]
        adapter = _adapter(monkeypatch, fake)
        adapter.ensure_suspend_enforcement(pay_hosts=["a.wifios.co.ke"], redirect_url="https://x")
        adapter.ensure_static_allowlist(subnets=["10.7.0.0/24"], allowed_ips=["10.7.0.5"])

        filt = _comments(fake, "/ip/firewall/filter")
        defconf = filt.index("defconf: fasttrack")
        for c in ("wifi.os: static check", "wifi.os: static known client",
                  "wifi.os: static drop unknown", "wifi.os: suspend drop out"):
            assert filt.index(c) < defconf, c
        lists = {(r["list"], r["address"]) for r in fake.tables["/ip/firewall/address-list"]}
        assert ("wifios-static-nets", "10.7.0.0/24") in lists
        assert ("wifios-static-ok", "10.7.0.5") in lists
        assert ("wifios-static-ok", "10.7.0.99") not in lists

        # Re-run: nothing duplicated, and the suspend rules weren't disturbed.
        puts = fake.puts
        adapter.ensure_static_allowlist(subnets=["10.7.0.0/24"], allowed_ips=["10.7.0.5"])
        assert fake.puts == puts
        assert "wifi.os: suspend drop out" in _comments(fake, "/ip/firewall/filter")

    def test_switching_off_removes_only_the_static_rules(self, monkeypatch):
        fake = FakeRouterOS()
        adapter = _adapter(monkeypatch, fake)
        adapter.ensure_suspend_enforcement(pay_hosts=["a.wifios.co.ke"], redirect_url="https://x")
        adapter.ensure_static_allowlist(subnets=["10.7.0.0/24"], allowed_ips=["10.7.0.5"])
        adapter.ensure_static_allowlist(subnets=[], allowed_ips=[])
        filt = _comments(fake, "/ip/firewall/filter")
        assert not any((c or "").startswith("wifi.os: static") for c in filt)
        assert "wifi.os: suspend drop out" in filt
        assert not any(
            r["list"].startswith("wifios-static") for r in fake.tables["/ip/firewall/address-list"]
        )

    def test_portal_reachable_over_http_and_https(self, monkeypatch):
        fake = FakeRouterOS()
        adapter = _adapter(monkeypatch, fake)
        adapter.ensure_portal_reachable(["acme.wifios.co.ke", "api.wifios.co.ke"])
        adapter.ensure_portal_reachable(["acme.wifios.co.ke", "api.wifios.co.ke"])  # idempotent
        http = fake.tables["/ip/hotspot/walled-garden"]
        https = fake.tables["/ip/hotspot/walled-garden/ip"]
        assert sorted(r["dst-host"] for r in http) == ["acme.wifios.co.ke", "api.wifios.co.ke"]
        assert sorted(r["dst-host"] for r in https) == ["acme.wifios.co.ke", "api.wifios.co.ke"]
        assert all(r["action"] == "accept" for r in https)
