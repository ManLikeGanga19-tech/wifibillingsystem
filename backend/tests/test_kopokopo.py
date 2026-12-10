"""Kopo Kopo (K2 Connect): held to the same bar as Daraja, plus a signed callback.

What is worth breaking a build over:

  * a callback is accepted only with a valid X-KopoKopo-Signature (HMAC-SHA256 of the RAW
    body, keyed with the API key); unsigned or wrongly signed "paid" is a 401 and settles
    nothing;
  * a genuine signed callback settles the payment once, through the same idempotent handler
    as Daraja, with the M-Pesa receipt;
  * a "Pending" answer is no verdict: it never fails a payment that is still in progress;
  * verify() asks Kopo Kopo with OUR credentials, at a URL WE build (never one from a body);
  * on our own account, each payment is verified on the provider it was STARTED on, so
    switching PLATFORM_COLLECTION_PROVIDER mid-flight strands nothing;
  * top-ups via Kopo Kopo credit once, only for the full amount, only when signed;
  * with the flags off (the default), nothing changes: Daraja as before, and an ISP still
    sees Kopo Kopo as "coming soon".
"""

import dataclasses
import json
import uuid
from decimal import Decimal

import pytest
from django.core.cache import cache

from apps.billing.models import Settlement, TopUp
from apps.payments import kopokopo as k2
from apps.payments.gateways import ADAPTERS, catalog, get_gateway
from apps.payments.gateways.base import GatewayError, PaymentGateway
from apps.payments.gateways.kopokopo import KopoKopo
from apps.payments.gateways.mpesa import WifiosPaybill
from apps.payments.models import GatewayCredential, Transaction

from .factories import OperatorFactory, PlanFactory, RouterFactory

API_KEY = "k2-test-api-key"


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def k2_body(request_id, *, status="Success", amount="100.0", reference="QKL123ABC"):
    resource = None
    errors = None
    if status == "Success":
        resource = {
            "id": "res-1",
            "reference": reference,
            "origination_time": "2026-12-10T12:00:00+03:00",
            "sender_phone_number": "+254700000001",
            "amount": amount,
            "currency": "KES",
            "till_number": "K000000",
            "system": "Lipa Na M-PESA",
            "status": "Received",
            "sender_first_name": "Joe",
            "sender_middle_name": None,
            "sender_last_name": "Buyer",
        }
    elif status == "Failed":
        errors = ["Request cancelled by user"]
    return {
        "data": {
            "id": request_id,
            "type": "incoming_payment",
            "attributes": {
                "initiation_time": "2026-12-10T12:00:00+03:00",
                "status": status,
                "event": {"type": "Incoming Payment Request", "resource": resource,
                          "errors": errors},
                "metadata": {},
                "_links": {
                    "callback_url": "https://example.com/cb",
                    "self": f"https://sandbox.kopokopo.com/api/v2/incoming_payments/{request_id}",
                },
            },
        }
    }


def signed_post(client, url, payload, *, key=API_KEY, signature=None):
    body = json.dumps(payload).encode()
    headers = {}
    sig = signature if signature is not None else k2.sign(body, key)
    if sig:
        headers["HTTP_X_KOPOKOPO_SIGNATURE"] = sig
    return client.post(url, data=body, content_type="application/json", **headers)


# ---- the pure parts ---------------------------------------------------------------------


def test_signature_is_hmac_sha256_of_the_raw_body_keyed_with_the_api_key():
    body = b'{"data": {"id": "x"}}'
    good = k2.sign(body, API_KEY)
    assert k2.signature_is_valid(body, good, API_KEY)
    assert k2.signature_is_valid(body, good.upper(), API_KEY)  # hex case is not a secret
    assert not k2.signature_is_valid(body + b" ", good, API_KEY)  # body changed
    assert not k2.signature_is_valid(body, good, "another-key")
    assert not k2.signature_is_valid(body, "", API_KEY)  # unsigned
    assert not k2.signature_is_valid(body, good, "")  # no key configured = never valid


def test_parse_reads_success_failure_and_pending():
    rid = str(uuid.uuid4())
    ok = k2.parse_payment_request(k2_body(rid))
    assert ok["paid"] and not ok["failed"]
    assert ok["receipt"] == "QKL123ABC" and ok["amount"] == Decimal("100.0")

    failed = k2.parse_payment_request(k2_body(rid, status="Failed"))
    assert failed["failed"] and not failed["paid"]
    assert "cancelled" in failed["description"]

    pending = k2.parse_payment_request(k2_body(rid, status="Pending"))
    assert not pending["paid"] and not pending["failed"]

    # A "Success" with no money record attached proves nothing.
    hollow = k2_body(rid)
    hollow["data"]["attributes"]["event"]["resource"] = None
    assert not k2.parse_payment_request(hollow)["paid"]

    assert k2.parse_payment_request({"Body": {}}) is None


def test_reference_shape_tells_the_providers_apart():
    assert k2.is_payment_request_id(str(uuid.uuid4()))
    assert not k2.is_payment_request_id("ws_CO_191220191020363925")
    assert not k2.is_payment_request_id("")


class FakeResp:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def k2_client():
    return k2.KopoKopoClient(client_id="cid", client_secret="cs", api_key=API_KEY,
                             till_number="K000000", base_url="https://sandbox.kopokopo.com")


def test_stk_push_sends_k2_shape_and_returns_the_location_id(monkeypatch):
    rid = str(uuid.uuid4())
    tokens, calls = [], []
    monkeypatch.setattr(k2.httpx, "post", lambda url, **kw: tokens.append((url, kw)) or
                        FakeResp(200, {"access_token": "tok", "expires_in": 3600}))

    def fake_request(method, url, **kw):
        calls.append((method, url, kw))
        return FakeResp(201, None, {
            "Location": f"https://sandbox.kopokopo.com/api/v2/incoming_payments/{rid}"})

    monkeypatch.setattr(k2.httpx, "request", fake_request)

    got = k2_client().stk_push(phone="254700000001", amount=Decimal("50.00"),
                            callback_url="https://x.test/cb", metadata={"a": "1"})

    assert got == rid
    assert tokens[0][0] == "https://sandbox.kopokopo.com/oauth/token"
    assert tokens[0][1]["data"]["grant_type"] == "client_credentials"
    method, url, kw = calls[0]
    assert (method, url) == ("POST", "https://sandbox.kopokopo.com/api/v2/incoming_payments")
    body = kw["json"]
    assert body["payment_channel"] == "M-PESA STK Push"
    assert body["till_number"] == "K000000"
    assert body["subscriber"]["phone_number"] == "+254700000001"
    assert body["amount"] == {"currency": "KES", "value": 50}
    assert body["_links"]["callback_url"] == "https://x.test/cb"
    assert kw["headers"]["Authorization"] == "Bearer tok"


def test_a_rejected_token_is_dropped_and_asked_for_once_more(monkeypatch):
    issued = iter(["old", "new"])
    monkeypatch.setattr(k2.httpx, "post", lambda url, **kw: FakeResp(
        200, {"access_token": next(issued), "expires_in": 3600}))
    seen = []

    def fake_request(method, url, **kw):
        seen.append(kw["headers"]["Authorization"])
        if len(seen) == 1:
            return FakeResp(401, {"error": "invalid_token"})
        return FakeResp(200, k2_body(rid))

    rid = str(uuid.uuid4())
    monkeypatch.setattr(k2.httpx, "request", fake_request)

    assert k2_client().payment_request(rid)["data"]["id"] == rid
    assert seen == ["Bearer old", "Bearer new"]


def test_status_is_queried_at_a_url_we_build_never_one_from_a_body(monkeypatch):
    monkeypatch.setattr(k2.httpx, "post", lambda url, **kw: FakeResp(
        200, {"access_token": "tok", "expires_in": 3600}))
    urls = []
    monkeypatch.setattr(k2.httpx, "request",
                        lambda m, url, **kw: urls.append(url) or FakeResp(200, {}))
    rid = str(uuid.uuid4())
    k2_client().payment_request(rid)
    assert urls == [f"https://sandbox.kopokopo.com/api/v2/incoming_payments/{rid}"]
    with pytest.raises(k2.KopoKopoError):
        k2_client().payment_request("https://evil.example/steal")


# ---- the ISP's own Kopo Kopo account --------------------------------------------------------


def test_the_isp_adapter_implements_the_full_contract_and_settles_direct():
    for method in ("charge", "parse_webhook", "verify"):
        assert getattr(KopoKopo, method) is not getattr(PaymentGateway, method)
    assert KopoKopo.authenticate_webhook is not PaymentGateway.authenticate_webhook
    assert KopoKopo.settlement == catalog.lookup("kopokopo").settlement == Settlement.DIRECT


@pytest.mark.django_db
def test_with_the_flag_off_an_isp_still_cannot_pick_kopokopo(settings):
    assert settings.KOPOKOPO_GATEWAY_ENABLED is False
    assert "kopokopo" not in ADAPTERS
    with pytest.raises(GatewayError):
        get_gateway(OperatorFactory(), "kopokopo")


@pytest.fixture
def kopokopo_on(monkeypatch):
    """KOPOKOPO_GATEWAY_ENABLED=true, as a deployment would have it at import time."""
    monkeypatch.setitem(ADAPTERS, "kopokopo", KopoKopo)
    monkeypatch.setattr(catalog, "GATEWAYS", [
        dataclasses.replace(g, available=True) if g.id == "kopokopo" else g
        for g in catalog.GATEWAYS
    ])


def give_k2_keys(operator):
    row = GatewayCredential(operator=operator, gateway="kopokopo")
    row.values = {"till_number": "K555555", "client_id": "cid", "client_secret": "cs",
                  "api_key": API_KEY}
    row.save()


@pytest.mark.django_db
class TestIspWebhook:
    def _tx(self, operator, rid):
        plan = PlanFactory(operator=operator, price=Decimal("100.00"))
        RouterFactory(operator=operator)
        return Transaction.objects.create(
            operator=operator, plan=plan, phone="254700000001", amount=Decimal("100.00"),
            checkout_request_id=rid, gateway="kopokopo", settlement=Settlement.DIRECT,
        )

    def test_a_signed_callback_settles_the_payment_with_its_receipt(self, client,
                                                                     kopokopo_on):
        operator = OperatorFactory(slug="k2isp", payment_gateway="kopokopo")
        give_k2_keys(operator)
        rid = str(uuid.uuid4())
        self._tx(operator, rid)

        resp = signed_post(client, f"/api/v1/payments/hooks/kopokopo/{operator.webhook_token}/",
                           k2_body(rid))

        assert resp.status_code == 200
        tx = Transaction.objects.get(checkout_request_id=rid)
        assert tx.status == Transaction.Status.SUCCESS
        assert tx.mpesa_receipt == "QKL123ABC"
        assert tx.raw_callback["Original"]["data"]["id"] == rid  # what K2 sent, kept

    @pytest.mark.parametrize("signature", ["", "deadbeef"])
    def test_an_unsigned_or_forged_paid_is_refused(self, client, kopokopo_on, signature):
        operator = OperatorFactory(slug=f"k2forge{len(signature)}", payment_gateway="kopokopo")
        give_k2_keys(operator)
        rid = str(uuid.uuid4())
        self._tx(operator, rid)

        resp = signed_post(client, f"/api/v1/payments/hooks/kopokopo/{operator.webhook_token}/",
                           k2_body(rid), signature=signature)

        assert resp.status_code == 401
        assert Transaction.objects.get(checkout_request_id=rid).status == \
            Transaction.Status.PENDING

    def test_pending_is_not_a_verdict(self, client, kopokopo_on):
        operator = OperatorFactory(slug="k2pend", payment_gateway="kopokopo")
        give_k2_keys(operator)
        rid = str(uuid.uuid4())
        self._tx(operator, rid)

        signed_post(client, f"/api/v1/payments/hooks/kopokopo/{operator.webhook_token}/",
                    k2_body(rid, status="Pending"))

        assert Transaction.objects.get(checkout_request_id=rid).status == \
            Transaction.Status.PENDING

    def test_a_failed_callback_fails_it(self, client, kopokopo_on):
        operator = OperatorFactory(slug="k2fail", payment_gateway="kopokopo")
        give_k2_keys(operator)
        rid = str(uuid.uuid4())
        self._tx(operator, rid)

        signed_post(client, f"/api/v1/payments/hooks/kopokopo/{operator.webhook_token}/",
                    k2_body(rid, status="Failed"))

        tx = Transaction.objects.get(checkout_request_id=rid)
        assert tx.status == Transaction.Status.FAILED
        assert "cancelled" in tx.result_desc


@pytest.mark.django_db
def test_a_half_configured_kopokopo_refuses_to_charge(kopokopo_on):
    operator = OperatorFactory(slug="k2half")
    row = GatewayCredential(operator=operator, gateway="kopokopo")
    row.values = {"till_number": "K555555", "client_id": "cid"}
    row.save()
    gw = get_gateway(operator, "kopokopo")
    tx = Transaction(operator=operator, phone="254700000001", amount=Decimal("10"))
    with pytest.raises(GatewayError, match="not fully configured"):
        gw.charge(tx)


# ---- our own account on Kopo Kopo (PLATFORM_COLLECTION_PROVIDER=kopokopo) -------------------


class FakeK2:
    def __init__(self):
        self.pushes = []
        self.answers = {}

    def stk_push(self, **kwargs):
        rid = str(uuid.uuid4())
        self.pushes.append((rid, kwargs))
        return rid

    def payment_request(self, rid):
        return self.answers[rid]


@pytest.fixture
def platform_k2(settings, monkeypatch):
    settings.PLATFORM_COLLECTION_PROVIDER = "kopokopo"
    settings.KOPOKOPO_API_KEY = API_KEY
    settings.DARAJA_CALLBACK_BASE_URL = "https://tunnel.example.com"
    fake = FakeK2()
    monkeypatch.setattr(k2.KopoKopoClient, "for_platform", classmethod(lambda cls: fake))
    return fake


@pytest.mark.django_db
def test_our_own_hotspot_sales_go_through_kopokopo_when_switched(platform_k2):
    from apps.payments.services import initiate_stk_push

    operator = OperatorFactory(slug="onk2")
    RouterFactory(operator=operator)
    plan = PlanFactory(operator=operator, price=Decimal("30.00"))

    tx = initiate_stk_push(phone="0700000001", plan=plan)

    rid, kwargs = platform_k2.pushes[0]
    assert tx.gateway == "wifios" and tx.settlement == Settlement.PLATFORM
    assert tx.checkout_request_id == rid
    assert kwargs["callback_url"] == (
        f"https://tunnel.example.com/api/v1/payments/hooks/wifios/{operator.webhook_token}/"
    )


@pytest.mark.django_db
def test_our_own_k2_callback_must_be_signed_with_our_api_key(client, platform_k2):
    operator = OperatorFactory(slug="onk2cb")
    RouterFactory(operator=operator)
    plan = PlanFactory(operator=operator, price=Decimal("100.00"))
    rid = str(uuid.uuid4())
    Transaction.objects.create(
        operator=operator, plan=plan, phone="254700000001", amount=Decimal("100.00"),
        checkout_request_id=rid, gateway="wifios", settlement=Settlement.PLATFORM,
    )
    url = f"/api/v1/payments/hooks/wifios/{operator.webhook_token}/"

    assert signed_post(client, url, k2_body(rid), signature="").status_code == 401
    assert signed_post(client, url, k2_body(rid), key="wrong").status_code == 401
    assert Transaction.objects.get(checkout_request_id=rid).status == \
        Transaction.Status.PENDING

    assert signed_post(client, url, k2_body(rid)).status_code == 200
    tx = Transaction.objects.get(checkout_request_id=rid)
    assert tx.status == Transaction.Status.SUCCESS
    assert tx.mpesa_receipt == "QKL123ABC"


@pytest.mark.django_db
def test_each_payment_is_verified_on_the_provider_it_was_started_on(platform_k2, monkeypatch):
    operator = OperatorFactory(slug="mixed")
    gw = WifiosPaybill(operator)
    rid = str(uuid.uuid4())
    platform_k2.answers[rid] = k2_body(rid)
    k2_tx = Transaction(operator=operator, checkout_request_id=rid, amount=Decimal("100"))
    event = gw.verify(k2_tx)
    assert event.paid and event.amount == Decimal("100.0") and event.receipt == "QKL123ABC"

    asked = []
    monkeypatch.setattr(
        "apps.payments.gateways.mpesa._DarajaGateway.verify",
        lambda self, tx: asked.append(tx.checkout_request_id),
    )
    gw.verify(Transaction(operator=operator, checkout_request_id="ws_CO_old",
                          amount=Decimal("100")))
    assert asked == ["ws_CO_old"]  # a Daraja payment is still asked of Daraja


@pytest.mark.django_db
def test_a_lost_k2_callback_is_recovered_by_the_reconciler(platform_k2):
    from datetime import timedelta

    from django.utils import timezone

    from apps.payments.tasks import reconcile_pending_transactions

    operator = OperatorFactory(slug="lostk2")
    RouterFactory(operator=operator)
    plan = PlanFactory(operator=operator, price=Decimal("100.00"))
    paid, short = str(uuid.uuid4()), str(uuid.uuid4())
    for rid in (paid, short):
        Transaction.objects.create(
            operator=operator, plan=plan, phone="254700000001", amount=Decimal("100.00"),
            checkout_request_id=rid, gateway="wifios", settlement=Settlement.PLATFORM,
        )
    Transaction.objects.update(created_at=timezone.now() - timedelta(minutes=2))
    platform_k2.answers[paid] = k2_body(paid)
    platform_k2.answers[short] = k2_body(short, amount="10.0", reference="SHORT1")

    reconcile_pending_transactions()

    got = Transaction.objects.get(checkout_request_id=paid)
    assert got.status == Transaction.Status.RECONCILED
    assert got.mpesa_receipt == "QKL123ABC"
    assert Transaction.objects.get(checkout_request_id=short).status == \
        Transaction.Status.FAILED


# ---- ISP top-ups on our Kopo Kopo till ------------------------------------------------------


@pytest.mark.django_db
class TestTopUpsOnKopoKopo:
    def _start(self, platform_k2, operator, amount="500"):
        from apps.billing import topup

        t = topup.initiate(operator=operator, phone="0700000001", amount=amount)
        rid, kwargs = platform_k2.pushes[-1]
        assert t.checkout_request_id == rid
        assert "/api/v1/billing/topup/k2-callback/" in kwargs["callback_url"]
        return t

    def _url(self, settings):
        return f"/api/v1/billing/topup/k2-callback/{settings.DARAJA_CALLBACK_TOKEN}/"

    def test_a_signed_paid_callback_credits_once(self, client, settings, platform_k2):
        from apps.billing import platform_account as pa

        operator = OperatorFactory(slug="tk2")
        before = pa.balance(operator)
        t = self._start(platform_k2, operator)
        body = k2_body(t.checkout_request_id, amount="500.0")

        for _ in range(2):  # replayed
            assert signed_post(client, self._url(settings), body).status_code == 200

        t.refresh_from_db()
        assert t.status == TopUp.Status.SUCCESS and t.mpesa_receipt == "QKL123ABC"
        assert pa.balance(operator) - before == Decimal("500.00")

    def test_unsigned_is_refused_and_short_pays_credit_nothing(self, client, settings,
                                                               platform_k2):
        from apps.billing import platform_account as pa

        operator = OperatorFactory(slug="tk2bad")
        before = pa.balance(operator)
        t = self._start(platform_k2, operator)

        resp = signed_post(client, self._url(settings),
                           k2_body(t.checkout_request_id, amount="500.0"), signature="x")
        assert resp.status_code == 401
        t.refresh_from_db()
        assert t.status == TopUp.Status.PENDING

        signed_post(client, self._url(settings), k2_body(t.checkout_request_id, amount="5.0"))
        t.refresh_from_db()
        assert t.status == TopUp.Status.FAILED
        assert pa.balance(operator) == before

    def test_a_lost_callback_is_recovered_from_kopokopo(self, settings, platform_k2):
        from apps.billing import topup

        operator = OperatorFactory(slug="tk2lost")
        t = self._start(platform_k2, operator)
        platform_k2.answers[t.checkout_request_id] = k2_body(t.checkout_request_id,
                                                              amount="500.0")
        topup.reconcile(t)
        t.refresh_from_db()
        assert t.status == TopUp.Status.SUCCESS
