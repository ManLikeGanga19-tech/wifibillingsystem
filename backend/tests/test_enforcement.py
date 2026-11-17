"""No paid-for access without payment, and no payment without access.

These pin the loopholes closed in the enforcement hardening:

* a suspended PPPoE/static line used to keep browsing (no walled garden was ever built);
* a hotspot user outlived its session if the router was unreachable at expiry;
* one unreachable router aborted the whole overdue-suspension sweep;
* a PPPoE payment was rolled back if the router couldn't be reached to restore them;
* callbacks accepted zero/negative/short amounts.
"""

import json
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from apps.payments.models import C2BPayment, Transaction
from apps.pppoe.models import Client, ClientLifecycleEvent, Invoice
from apps.provisioning.adapters.base import HotspotUser, PppoeSecret
from apps.provisioning.adapters.dummy import DummyAdapter
from apps.provisioning.adapters.mikrotik import MikroTikRestAdapter
from apps.provisioning.enforcement import reconcile_router
from apps.provisioning.models import Session
from apps.provisioning.onboarding import generate_setup_script

from .factories import (
    PppoeClientFactory,
    RouterFactory,
    SessionFactory,
    TransactionFactory,
)

pytestmark = pytest.mark.django_db


def _ours(session):
    return HotspotUser(username=session.hotspot_username, comment=f"wifi.os session #{session.pk}")


class TestHotspotReconcile:
    def test_expired_session_left_on_router_is_removed(self, router):
        expired = SessionFactory(
            operator=router.operator, router=router, status=Session.Status.EXPIRED,
            hotspot_username="0700000001",
        )
        DummyAdapter.hotspot_users = [_ours(expired)]

        report = reconcile_router(router)

        assert report["hotspot_removed"] == 1
        assert ("remove_hotspot_user", "0700000001") in DummyAdapter.calls

    def test_active_past_expiry_is_removed(self, router):
        stale = SessionFactory(
            operator=router.operator, router=router, hotspot_username="0700000002",
            clock_started=True, expires_at=timezone.now() - timedelta(minutes=5),
        )
        DummyAdapter.hotspot_users = [_ours(stale)]
        assert reconcile_router(router)["hotspot_removed"] == 1

    def test_paid_pending_and_held_sessions_are_kept(self, router):
        live = SessionFactory(operator=router.operator, router=router, hotspot_username="a1")
        pending = SessionFactory(
            operator=router.operator, router=router, hotspot_username="a2",
            status=Session.Status.PENDING,
        )
        held = SessionFactory(
            operator=router.operator, router=router, hotspot_username="a3",
            clock_started=False, expires_at=timezone.now() - timedelta(hours=2),
        )
        DummyAdapter.hotspot_users = [_ours(live), _ours(pending), _ours(held)]

        assert reconcile_router(router)["hotspot_removed"] == 0

    def test_users_we_did_not_create_are_never_touched(self, router):
        DummyAdapter.hotspot_users = [
            HotspotUser(username="isp-admin", comment="owner laptop"),
            HotspotUser(username="ghost", comment="wifi.os session #999999"),
        ]
        reconcile_router(router)
        removed = [c[1] for c in DummyAdapter.calls if c[0] == "remove_hotspot_user"]
        # The ISP's own user is left alone; a wifi.os user with NO paying session is pulled.
        assert removed == ["ghost"]

    def test_a_session_from_another_router_does_not_whitelist_this_one(self, router):
        other = RouterFactory(operator=router.operator)
        live_elsewhere = SessionFactory(
            operator=router.operator, router=other, hotspot_username="moved"
        )
        DummyAdapter.hotspot_users = [_ours(live_elsewhere)]
        assert reconcile_router(router)["hotspot_removed"] == 1


class TestLineReconcile:
    def test_suspended_line_that_drifted_back_on_is_resuspended(self, router):
        client = PppoeClientFactory(operator=router.operator, router=router, status="suspended",
                                    balance=Decimal("-2000"))
        DummyAdapter.pppoe_secrets = [
            PppoeSecret(username=client.pppoe_username, profile=client.plan.mikrotik_profile)
        ]
        assert reconcile_router(router)["resuspended"] == 1
        assert ("pppoe_suspend", client.pppoe_username) in DummyAdapter.calls

    def test_correctly_suspended_line_is_left_alone(self, router):
        client = PppoeClientFactory(operator=router.operator, router=router, status="suspended",
                                    balance=Decimal("-2000"))
        DummyAdapter.pppoe_secrets = [
            PppoeSecret(username=client.pppoe_username, profile="wifios-suspended")
        ]
        assert reconcile_router(router)["resuspended"] == 0

    def test_cancelled_secret_still_on_router_is_removed(self, router):
        client = PppoeClientFactory(operator=router.operator, router=router, status="cancelled")
        DummyAdapter.pppoe_secrets = [PppoeSecret(username=client.pppoe_username, profile="x")]
        assert reconcile_router(router)["removed"] == 1
        assert ("pppoe_remove", client.pppoe_username) in DummyAdapter.calls

    def test_paid_up_overdue_suspension_is_restored(self, router):
        client = PppoeClientFactory(operator=router.operator, router=router, status="suspended",
                                    balance=Decimal("0"))
        ClientLifecycleEvent.objects.create(
            operator=router.operator, client=client, account_number=client.account_number,
            event=ClientLifecycleEvent.Event.SUSPENDED, reason="overdue",
        )
        assert reconcile_router(router)["restored"] == 1
        client.refresh_from_db()
        assert client.status == Client.Status.ACTIVE

    def test_manual_suspension_is_never_auto_lifted(self, router):
        client = PppoeClientFactory(operator=router.operator, router=router, status="suspended",
                                    balance=Decimal("500"))
        ClientLifecycleEvent.objects.create(
            operator=router.operator, client=client, account_number=client.account_number,
            event=ClientLifecycleEvent.Event.SUSPENDED, reason="manual",
        )
        assert reconcile_router(router)["restored"] == 0
        client.refresh_from_db()
        assert client.status == Client.Status.SUSPENDED

    def test_suspended_and_cancelled_static_lines_stay_walled(self, router):
        s1 = PppoeClientFactory(operator=router.operator, router=router, status="suspended",
                                connection_type="static", pppoe_username=None,
                                static_ip="10.7.0.5", balance=Decimal("-1"))
        s2 = PppoeClientFactory(operator=router.operator, router=router, status="cancelled",
                                connection_type="static", pppoe_username=None,
                                static_ip="10.7.0.6")
        reconcile_router(router)
        assert ("static_suspend", s1.static_ip) in DummyAdapter.calls
        assert ("static_suspend", s2.static_ip) in DummyAdapter.calls


class TestOverdueSweep:
    def test_one_unreachable_router_does_not_stop_the_sweep(self, monkeypatch):
        from apps.pppoe import services
        from apps.pppoe.tasks import suspend_overdue_clients

        bad = PppoeClientFactory(balance=Decimal("-1"))
        good = PppoeClientFactory(balance=Decimal("-1"))
        for c in (bad, good):
            Invoice.objects.create(
                operator=c.operator, client=c, number=f"INV-{c.pk}", amount=Decimal("1"),
                period_start=timezone.localdate() - timedelta(days=40),
                period_end=timezone.localdate() - timedelta(days=10),
                due_date=timezone.localdate() - timedelta(days=5),
            )
        real = services._set_service_enabled

        def flaky(client, enabled):
            if client.pk == bad.pk:
                raise RuntimeError("router offline")
            return real(client, enabled)

        monkeypatch.setattr(services, "_set_service_enabled", flaky)
        assert suspend_overdue_clients() == 1
        bad.refresh_from_db()
        good.refresh_from_db()
        assert good.status == Client.Status.SUSPENDED
        assert bad.status == Client.Status.ACTIVE  # retried by the next hourly pass


class TestPaymentsAreNeverLost:
    def test_payment_is_banked_even_if_the_restore_cannot_reach_the_router(self, monkeypatch):
        from apps.pppoe import services

        client = PppoeClientFactory(status="suspended", balance=Decimal("-2000"))

        def offline(*a, **k):
            raise RuntimeError("router offline")

        monkeypatch.setattr(services, "_set_service_enabled", offline)
        services.record_client_payment(client, Decimal("2000"), source="c2b")

        client.refresh_from_db()
        assert client.balance == Decimal("0")  # the money is on their account
        assert client.status == Client.Status.SUSPENDED  # restore owed; reconciler retries

    def test_non_positive_c2b_never_touches_a_balance(self):
        from apps.payments.c2b import process_c2b_confirmation

        client = PppoeClientFactory(balance=Decimal("-2000"))
        for amount in ("0", "-500", "NaN"):
            assert process_c2b_confirmation(
                {"TransID": f"T{amount}", "BillRefNumber": client.account_number,
                 "TransAmount": amount}
            ) is None
        client.refresh_from_db()
        assert client.balance == Decimal("-2000")
        assert not C2BPayment.objects.exists()


def _stk(checkout_id, amount):
    return {"Body": {"stkCallback": {
        "MerchantRequestID": "m", "CheckoutRequestID": checkout_id, "ResultCode": 0,
        "ResultDesc": "ok",
        "CallbackMetadata": {"Item": [
            {"Name": "Amount", "Value": amount},
            {"Name": "MpesaReceiptNumber", "Value": "QWE123"},
        ]},
    }}}


class TestStkCallbackAmount:
    def test_short_paid_callback_buys_nothing(self, api_client):
        router = RouterFactory()
        tx = TransactionFactory(operator=router.operator)  # plan price 30
        url = reverse("daraja-callback", args=[settings.DARAJA_CALLBACK_TOKEN])
        api_client.post(url, data=json.dumps(_stk(tx.checkout_request_id, 1)),
                        content_type="application/json")
        tx.refresh_from_db()
        assert tx.status == Transaction.Status.FAILED
        assert "mismatch" in tx.result_desc.lower()
        assert not Session.objects.filter(transaction=tx).exists()

    def test_wrong_token_is_404(self, api_client):
        tx = TransactionFactory()
        url = reverse("daraja-callback", args=["not-the-token"])
        resp = api_client.post(url, data=json.dumps(_stk(tx.checkout_request_id, 30)),
                               content_type="application/json")
        assert resp.status_code == 404
        tx.refresh_from_db()
        assert tx.status == Transaction.Status.PENDING


class TestSetupScript:
    def test_script_builds_the_walled_garden(self, router):
        script = generate_setup_script(router)
        assert "address-list=wifios-suspended" in script
        assert 'comment="wifi.os: suspend drop out"' in script
        assert 'comment="wifi.os: suspend proxy guard"' in script
        assert f"/suspended?router={router.id}" in script
        assert "dns-server=10.5.50.1" in script


# ---- the RouterOS side, against a fake REST surface ----------------------------------------


class FakeRouterOS:
    """Just enough RouterOS REST to exercise ensure_suspend_enforcement: tables with ids,
    find-by-param GET, PUT (with place-before), PATCH, DELETE, /move and singleton /set."""

    def __init__(self, *, proxy_enabled=False, proxy_port="8080", dns_remote=True):
        self.n = 100
        self.tables = {
            "/ip/firewall/filter": [
                {".id": "*1", "chain": "forward", "action": "fasttrack-connection",
                 "comment": "defconf: fasttrack"},
                {".id": "*2", "chain": "forward", "action": "accept",
                 "comment": "defconf: accept established"},
            ],
            "/ip/firewall/nat": [{".id": "*3", "chain": "srcnat", "action": "masquerade"}],
            "/ip/firewall/address-list": [],
            "/ip/proxy/access": [],
            "/ppp/profile": [{".id": "*4", "name": "pppoe-default", "local-address": "10.6.0.1",
                              "remote-address": "pppoe-pool"}],
            "/interface/pppoe-server/server": [{".id": "*5", "default-profile": "pppoe-default"}],
        }
        self.proxy = {"enabled": "true" if proxy_enabled else "false", "port": proxy_port}
        self.dns = {"allow-remote-requests": "true" if dns_remote else "false"}
        self.puts = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path == "/ip/proxy":
            return httpx.Response(200, json=self.proxy)
        if path == "/ip/proxy/set":
            self.proxy.update(body)
            return httpx.Response(200, json=[])
        if path == "/ip/dns":
            return httpx.Response(200, json=self.dns)
        if path.endswith("/move"):
            table = self.tables[path[: -len("/move")]]
            row = next(r for r in table if r[".id"] == body["numbers"])
            table.remove(row)
            idx = next(i for i, r in enumerate(table) if r[".id"] == body["destination"])
            table.insert(idx, row)
            return httpx.Response(200, json=[])
        base, _, rid = path.rpartition("/")
        if rid.startswith("*") and base in self.tables:
            table = self.tables[base]
            row = next(r for r in table if r[".id"] == rid)
            if method == "PATCH":
                row.update(body)
            elif method == "DELETE":
                table.remove(row)
            return httpx.Response(200, json=row)
        table = self.tables.setdefault(path, [])
        if method == "GET":
            filt = {k: v for k, v in request.url.params.items() if not k.startswith(".")}
            return httpx.Response(
                200, json=[r for r in table if all(r.get(k) == v for k, v in filt.items())]
            )
        if method == "PUT":
            self.puts += 1
            self.n += 1
            before = body.pop("place-before", None)
            row = {".id": f"*{self.n}", **body}
            if before:
                idx = next(i for i, r in enumerate(table) if r[".id"] == before)
                table.insert(idx, row)
            else:
                table.append(row)
            return httpx.Response(201, json=row)
        return httpx.Response(200, json=[])


def _adapter(monkeypatch, fake):
    adapter = MikroTikRestAdapter(router=object())
    monkeypatch.setattr(
        adapter, "_client",
        lambda: httpx.Client(base_url="http://router", transport=httpx.MockTransport(fake.handler)),
    )
    return adapter


def _comments(fake, path):
    return [r.get("comment") for r in fake.tables[path]]


class TestWalledGardenOnRouterOS:
    def test_builds_the_wall_above_the_isps_rules(self, monkeypatch):
        fake = FakeRouterOS()
        _adapter(monkeypatch, fake).ensure_suspend_enforcement(
            pay_hosts=["acme.wifios.co.ke", "api.wifios.co.ke"],
            redirect_url="https://acme.wifios.co.ke/suspended?router=7",
        )
        filt = _comments(fake, "/ip/firewall/filter")
        # Ours, in order, ABOVE fasttrack/accept-established (else they'd enforce nothing).
        assert filt[:5] == [
            "wifi.os: suspend proxy guard", "wifi.os: suspend allow pay",
            "wifi.os: suspend allow pay return", "wifi.os: suspend drop out",
            "wifi.os: suspend drop in",
        ]
        assert filt[5:] == ["defconf: fasttrack", "defconf: accept established"]
        assert _comments(fake, "/ip/firewall/nat")[:3] == [
            "wifi.os: suspend dns udp", "wifi.os: suspend dns tcp", "wifi.os: suspend http",
        ]
        profile = next(r for r in fake.tables["/ppp/profile"] if r["name"] == "wifios-suspended")
        assert profile["address-list"] == "wifios-suspended"
        assert profile["local-address"] == "10.6.0.1"  # suspended clients still get an IP
        pay = {r["address"] for r in fake.tables["/ip/firewall/address-list"]}
        assert pay == {"acme.wifios.co.ke", "api.wifios.co.ke"}
        assert fake.proxy == {"enabled": "yes", "port": "8099"}

    def test_idempotent_and_self_healing(self, monkeypatch):
        fake = FakeRouterOS()
        adapter = _adapter(monkeypatch, fake)
        kwargs = dict(pay_hosts=["acme.wifios.co.ke"], redirect_url="https://x/suspended")
        adapter.ensure_suspend_enforcement(**kwargs)
        puts = fake.puts

        # An ISP disables our drop rule and drags it below their own rules.
        filt = fake.tables["/ip/firewall/filter"]
        drop = next(r for r in filt if r["comment"] == "wifi.os: suspend drop out")
        drop["disabled"] = "true"
        filt.remove(drop)
        filt.append(drop)

        adapter.ensure_suspend_enforcement(**kwargs)
        assert fake.puts == puts  # nothing duplicated
        assert drop["disabled"] == "false"
        comments = _comments(fake, "/ip/firewall/filter")
        assert comments.index("wifi.os: suspend drop out") < comments.index("defconf: fasttrack")

    def test_isp_proxy_is_left_alone_but_the_wall_still_stands(self, monkeypatch):
        fake = FakeRouterOS(proxy_enabled=True, proxy_port="3128", dns_remote=False)
        result = _adapter(monkeypatch, fake).ensure_suspend_enforcement(
            pay_hosts=["acme.wifios.co.ke"], redirect_url="https://x/suspended"
        )
        assert fake.proxy["port"] == "3128"
        filt = _comments(fake, "/ip/firewall/filter")
        assert "wifi.os: suspend drop out" in filt
        assert "wifi.os: suspend proxy guard" not in filt
        assert "wifi.os: suspend allow dns udp" in filt  # router DNS off -> DNS let out
        assert _comments(fake, "/ip/firewall/nat") == [None]  # no redirects; theirs untouched
        assert result.raw["notes"]


class TestManualSuspensionIsTheIspsDecision:
    """A line the ISP suspended by hand (abuse, a dispute) must not be switched back on by a
    payment. Only a suspension for NOT PAYING is lifted by paying."""

    def _suspended(self, reason):
        from apps.pppoe.services import suspend_client

        c = PppoeClientFactory(balance=Decimal("-1000"))
        suspend_client(c, reason=reason)
        c.refresh_from_db()
        return c

    def test_payment_lifts_an_overdue_suspension(self):
        from apps.pppoe.services import record_client_payment

        c = self._suspended("overdue")
        record_client_payment(c, Decimal("1000"), source="c2b")
        c.refresh_from_db()
        assert c.status == Client.Status.ACTIVE

    def test_payment_never_lifts_a_manual_suspension(self):
        from apps.pppoe.services import record_client_payment

        c = self._suspended("manual")
        record_client_payment(c, Decimal("5000"), source="c2b")
        c.refresh_from_db()
        assert c.balance == Decimal("4000")  # the money is still credited
        assert c.status == Client.Status.SUSPENDED

    def test_cash_payment_never_lifts_a_manual_suspension(self):
        from apps.pppoe.services import record_offsystem_payment

        c = self._suspended("manual")
        record_offsystem_payment(c, Decimal("5000"), method="cash")
        c.refresh_from_db()
        assert c.status == Client.Status.SUSPENDED

    def test_the_isp_can_still_restore_it(self):
        from apps.pppoe.services import restore_client

        c = self._suspended("manual")
        restore_client(c)
        c.refresh_from_db()
        assert c.status == Client.Status.ACTIVE
