"""Hotspot customers must land on THEIR ISP's payment wall, never a login page or another ISP.

The production bug this pins: routers sent customers to https://<isp>.wifios.co.ke/ (the
root), which is the ISP's STAFF CONSOLE, a login page, while the payment wall lives at
/portal/. A router first set up under another operator also kept that operator's address
(default.wifios.co.ke) forever, because nothing ever corrected a router's login page.
"""

import json

import httpx
import pytest

from apps.core import domains
from apps.provisioning.adapters.dummy import DummyAdapter
from apps.provisioning.adapters.mikrotik import MikroTikRestAdapter
from apps.provisioning.models import Router
from apps.provisioning.onboarding import generate_setup_script
from apps.provisioning.tasks import heal_router_enforcement

from .factories import OperatorFactory, RouterFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def prod_shape(settings):
    settings.PORTAL_BASE_URL = ""
    settings.DEBUG = False


class TestPortalAddress:
    def test_is_the_isps_own_payment_wall_not_the_console_root(self, prod_shape):
        op = OperatorFactory(slug="homelink", name="Homelink")
        assert domains.portal_url_for(op) == "https://homelink.wifios.co.ke/portal"

    def test_each_isp_gets_its_own(self, prod_shape):
        a = OperatorFactory(slug="isp-alpha", name="Alpha")
        b = OperatorFactory(slug="isp-bravo", name="Bravo")
        assert domains.portal_url_for(a) == "https://isp-alpha.wifios.co.ke/portal"
        assert domains.portal_url_for(b) == "https://isp-bravo.wifios.co.ke/portal"

    def test_a_global_override_can_never_reroute_production(self, settings):
        # One address for every ISP would send all their customers to one place.
        settings.DEBUG = False
        settings.PORTAL_BASE_URL = "https://default.wifios.co.ke"
        op = OperatorFactory(slug="homelink", name="Homelink")
        assert domains.portal_url_for(op) == "https://homelink.wifios.co.ke/portal"

    def test_override_still_works_for_local_development(self, settings):
        settings.DEBUG = True
        settings.PORTAL_BASE_URL = "https://abc.ngrok.app/"
        assert domains.portal_url_for(OperatorFactory()) == "https://abc.ngrok.app"

    def test_setup_script_sends_customers_to_the_portal_with_device_context(self, prod_shape):
        r = RouterFactory(operator=OperatorFactory(slug="homelink", name="Homelink"))
        script = generate_setup_script(r)
        assert "url=https://homelink.wifios.co.ke/portal/?mac=$(mac-esc)" in script
        assert f"router={r.id}" in script
        assert "url=https://homelink.wifios.co.ke/?mac" not in script  # the console root

    def test_suspended_pay_page_is_under_the_portal_too(self, prod_shape):
        from apps.provisioning.enforcement import suspend_targets

        r = RouterFactory(operator=OperatorFactory(slug="homelink", name="Homelink"))
        hosts, redirect = suspend_targets(r)
        assert redirect == f"https://homelink.wifios.co.ke/portal/suspended?router={r.id}"
        assert "homelink.wifios.co.ke" in hosts


class TestRoutersAreRepaired:
    def test_hourly_heal_repoints_every_router_to_its_own_isp(self, prod_shape):
        a = OperatorFactory(slug="homelink", name="Homelink")
        b = OperatorFactory(slug="isp-bravo", name="Bravo")
        # A router set up under another operator still holds the wrong address.
        ra = RouterFactory(operator=a, portal_url="https://default.wifios.co.ke")
        rb = RouterFactory(operator=b)
        heal_router_enforcement()
        pushed = [c[1] for c in DummyAdapter.calls if c[0] == "push_portal"]
        assert "https://homelink.wifios.co.ke/portal" in pushed
        assert "https://isp-bravo.wifios.co.ke/portal" in pushed
        assert not any("default." in u for u in pushed)
        ra.refresh_from_db()
        rb.refresh_from_db()
        assert ra.portal_url == "https://homelink.wifios.co.ke/portal"
        assert rb.portal_url == "https://isp-bravo.wifios.co.ke/portal"

    def test_one_unreachable_router_does_not_stop_the_others(self, prod_shape, monkeypatch):
        a = OperatorFactory(slug="isp-alpha", name="Alpha")
        b = OperatorFactory(slug="isp-bravo", name="Bravo")
        ra, rb = RouterFactory(operator=a), RouterFactory(operator=b)
        real = DummyAdapter.push_portal

        def flaky(self, url):
            if self.router.pk == ra.pk:
                raise RuntimeError("offline")
            return real(self, url)

        monkeypatch.setattr(DummyAdapter, "push_portal", flaky)
        heal_router_enforcement()
        rb.refresh_from_db()
        assert rb.portal_url == "https://isp-bravo.wifios.co.ke/portal"
        assert Router.objects.get(pk=ra.pk).portal_url == ""


class TestPushPortalOnRouterOS:
    def _adapter(self, monkeypatch, files):
        log = []

        def handler(req: httpx.Request) -> httpx.Response:
            log.append((req.method, req.url.path))
            if req.url.path.startswith("/ip/hotspot/walled-garden"):
                return httpx.Response(200, json=[{".id": "*w"}] if req.method == "GET" else {})
            if req.url.path == "/file" and req.method == "GET":
                return httpx.Response(200, json=files)
            if req.url.path == "/file" and req.method == "PUT":
                files[:] = [{".id": "*f2", **json.loads(req.content)}]
                return httpx.Response(201, json=files[0])
            return httpx.Response(200, json={})

        router = RouterFactory()
        adapter = MikroTikRestAdapter(router)
        monkeypatch.setattr(
            adapter, "_client",
            lambda: httpx.Client(base_url="http://r", transport=httpx.MockTransport(handler)),
        )
        return adapter, log, router

    def test_rewrites_a_wrong_login_page(self, monkeypatch):
        files = [{".id": "*f1", "name": "hotspot/login.html",
                  "contents": "<meta url=https://default.wifios.co.ke/?mac=>"}]
        adapter, log, router = self._adapter(monkeypatch, files)
        adapter.push_portal("https://homelink.wifios.co.ke/portal")
        assert ("DELETE", "/file/*f1") in log
        assert "https://homelink.wifios.co.ke/portal/?mac=$(mac-esc)" in files[0]["contents"]
        assert f"router={router.id}" in files[0]["contents"]

    def test_leaves_a_correct_login_page_untouched(self, monkeypatch):
        files = []
        adapter, log, _ = self._adapter(monkeypatch, files)
        adapter.push_portal("https://homelink.wifios.co.ke/portal")
        log.clear()
        adapter.push_portal("https://homelink.wifios.co.ke/portal")
        assert not any(m in ("DELETE", "PUT") and p.startswith("/file") for m, p in log)


def test_repoint_portals_command(prod_shape):
    from io import StringIO

    from django.core.management import call_command

    r = RouterFactory(operator=OperatorFactory(slug="homelink", name="Homelink"))
    out = StringIO()
    call_command("repoint_portals", stdout=out)
    r.refresh_from_db()
    assert r.portal_url == "https://homelink.wifios.co.ke/portal"
    assert "repointed 1" in out.getvalue()
