"""Kopo Kopo (K2 Connect) API client: STK push, payment status, webhook signatures.

Kopo Kopo is a Safaricom-licensed aggregator: a merchant gets a Kopo Kopo till (or an
online-payments account number, "K123456") and K2 Connect sends the M-Pesa STK prompt on
it. Money settles to the merchant's bank. Unlike Daraja there is no passkey: OAuth client
credentials authorise the API, and a separate API KEY signs every callback.

Three calls matter, and they map one-to-one onto the gateway contract:

  * POST /api/v2/incoming_payments  -> charge(). Answers 201 with a Location header; the
    last path segment is the payment request id, which we store as the checkout reference.
  * GET  /api/v2/incoming_payments/<id> -> verify(). Same body as the callback.
  * the callback itself, signed: X-KopoKopo-Signature = hex HMAC-SHA256 of the raw body,
    keyed with the API key.

Sandbox and production differ only by base URL and credentials (https://sandbox.kopokopo.com
vs https://api.kopokopo.com). Kopo Kopo allows ONE live access token per application, so
the token is cached in the shared cache (every worker uses the same one) and a 401 drops it
and asks once more.
"""

import hashlib
import hmac
import logging
import uuid
from decimal import Decimal, InvalidOperation

import httpx
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

INCOMING_PAYMENTS_PATH = "/api/v2/incoming_payments"

#: attributes.status values. Anything that is not one of the two verdicts is "still
#: waiting" (Kopo Kopo reports Pending while the customer has the PIN prompt open).
SUCCESS = "Success"
FAILED = "Failed"


class KopoKopoError(Exception):
    pass


def sign(body: bytes, api_key: str) -> str:
    return hmac.new(api_key.encode("utf-8"), body, hashlib.sha256).hexdigest()


def signature_is_valid(body: bytes, signature: str, api_key: str) -> bool:
    """Constant-time check of X-KopoKopo-Signature. No key, or no signature, is never
    valid: an unsigned "paid" must not be able to connect anybody."""
    if not (api_key and signature and body is not None):
        return False
    return hmac.compare_digest(sign(body, api_key), signature.strip().lower())


def is_payment_request_id(reference: str) -> bool:
    """Kopo Kopo payment request ids are UUIDs; Daraja CheckoutRequestIDs ("ws_CO_...")
    are not. This is how a transaction taken on our own account is verified against the
    provider it was actually started on, whichever provider is switched on today."""
    try:
        uuid.UUID(str(reference))
    except (TypeError, ValueError):
        return False
    return True


def international(msisdn: str) -> str:
    """K2 wants +2547XXXXXXXX; we store 2547XXXXXXXX."""
    msisdn = str(msisdn or "").strip()
    return msisdn if msisdn.startswith("+") else f"+{msisdn}"


class KopoKopoClient:
    def __init__(
        self,
        *,
        client_id: str = "",
        client_secret: str = "",
        api_key: str = "",
        till_number: str = "",
        base_url: str = "",
    ):
        self.base_url = (base_url or settings.KOPOKOPO_BASE_URL).rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.api_key = api_key
        self.till_number = till_number
        if not (self.client_id and self.client_secret):
            raise KopoKopoError("Kopo Kopo client id/secret are not configured.")
        if not self.till_number:
            raise KopoKopoError("Kopo Kopo till number is not configured.")

    @classmethod
    def for_platform(cls) -> "KopoKopoClient":
        """Danamo's own Kopo Kopo till: the aggregator path, and ISP top-ups."""
        return cls(
            client_id=settings.KOPOKOPO_CLIENT_ID,
            client_secret=settings.KOPOKOPO_CLIENT_SECRET,
            api_key=settings.KOPOKOPO_API_KEY,
            till_number=settings.KOPOKOPO_TILL_NUMBER,
        )

    # -- auth -------------------------------------------------------------
    def _cache_key(self) -> str:
        digest = hashlib.sha256(f"{self.base_url}|{self.client_id}".encode()).hexdigest()
        return f"kopokopo-token:{digest[:16]}"

    def _token(self) -> str:
        token = cache.get(self._cache_key())
        if token:
            return token
        resp = httpx.post(
            f"{self.base_url}/oauth/token",
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
            },
            headers={"Accept": "application/json", "User-Agent": "wifios/1.0"},
            timeout=30,
        )
        if resp.status_code != 200:
            raise KopoKopoError(f"Token request failed: {resp.status_code} {resp.text[:200]}")
        try:
            data = resp.json()
            token = data["access_token"]
        except (ValueError, KeyError) as exc:
            raise KopoKopoError("Token response was not understood.") from exc
        ttl = int(data.get("expires_in", 3600)) - 120
        cache.set(self._cache_key(), token, max(ttl, 60))
        return token

    def _request(self, method: str, path: str, *, json_body: dict | None = None):
        def send():
            return httpx.request(
                method,
                f"{self.base_url}{path}",
                json=json_body,
                headers={
                    "Authorization": f"Bearer {self._token()}",
                    "Accept": "application/json",
                    "User-Agent": "wifios/1.0",
                },
                timeout=30,
            )

        resp = send()
        if resp.status_code == 401:
            # One live token per application: another process (or a manual token
            # generation on the dashboard) may have replaced ours. Ask again, once.
            cache.delete(self._cache_key())
            resp = send()
        return resp

    @staticmethod
    def _error(resp) -> str:
        try:
            data = resp.json()
        except ValueError:
            return resp.text[:200]
        if isinstance(data, dict):
            return str(
                data.get("error_message") or data.get("message") or data.get("error") or data
            )[:200]
        return str(data)[:200]

    # -- API --------------------------------------------------------------
    def stk_push(
        self,
        *,
        phone: str,
        amount,
        callback_url: str,
        first_name: str = "",
        last_name: str = "",
        metadata: dict | None = None,
    ) -> str:
        """Send the M-Pesa PIN prompt. Returns the payment request id (from Location)."""
        body = {
            "payment_channel": "M-PESA STK Push",
            "till_number": self.till_number,
            "subscriber": {
                "first_name": first_name or "WiFi",
                "last_name": last_name or "Customer",
                "phone_number": international(phone),
            },
            "amount": {"currency": "KES", "value": int(amount)},
            # K2 allows at most 5 metadata pairs.
            "metadata": dict(list((metadata or {}).items())[:5]),
            "_links": {"callback_url": callback_url},
        }
        resp = self._request("POST", INCOMING_PAYMENTS_PATH, json_body=body)
        if resp.status_code not in (200, 201):
            raise KopoKopoError(
                f"STK push rejected ({resp.status_code}): {self._error(resp)}"
            )
        location = resp.headers.get("Location") or resp.headers.get("location") or ""
        request_id = location.rstrip("/").rsplit("/", 1)[-1] if location else ""
        if not is_payment_request_id(request_id):
            raise KopoKopoError(f"STK push accepted without a usable Location: {location!r}")
        return request_id

    def payment_request(self, request_id: str) -> dict:
        """The status of one payment request. We build the URL from OUR base URL and the
        id — never follow a URL handed to us in a callback (that would send our bearer
        token wherever the body pointed)."""
        if not is_payment_request_id(request_id):
            raise KopoKopoError(f"Not a Kopo Kopo payment request id: {request_id!r}")
        resp = self._request("GET", f"{INCOMING_PAYMENTS_PATH}/{request_id}")
        if resp.status_code != 200:
            raise KopoKopoError(
                f"Status query failed ({resp.status_code}): {self._error(resp)}"
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise KopoKopoError("Status response was not JSON.") from exc


# ---- reading K2's payment-request body (callback and status query share it) ----------


def parse_payment_request(payload: dict) -> dict | None:
    """Normalise a K2 incoming-payment body to plain facts, or None if it is not one.

    Returns: {id, status, paid, failed, receipt, amount, description}.
    """
    data = (payload or {}).get("data")
    if not isinstance(data, dict):
        return None
    request_id = str(data.get("id") or "")
    attributes = data.get("attributes") or {}
    if not request_id or not isinstance(attributes, dict):
        return None
    status = str(attributes.get("status") or "")
    event = attributes.get("event") or {}
    resource = (event.get("resource") if isinstance(event, dict) else None) or {}
    errors = (event.get("errors") if isinstance(event, dict) else None) or []

    amount = None
    raw_amount = resource.get("amount") if isinstance(resource, dict) else None
    if raw_amount not in (None, ""):
        try:
            amount = Decimal(str(raw_amount))
            if not amount.is_finite():
                amount = Decimal("0")
        except (InvalidOperation, ValueError):
            amount = Decimal("0")

    if isinstance(errors, (list, tuple)):
        description = "; ".join(str(e) for e in errors)
    else:
        description = str(errors)
    resource_status = str(resource.get("status", "")) if isinstance(resource, dict) else ""
    return {
        "id": request_id,
        "status": status,
        # Paid only on a Success verdict WITH a received resource: a "Success" with no
        # money record attached proves nothing.
        "paid": status == SUCCESS and bool(resource) and resource_status in ("", "Received"),
        "failed": status == FAILED,
        "receipt": str(resource.get("reference", ""))[:30] if isinstance(resource, dict) else "",
        "amount": amount,
        "description": (description or status)[:255],
    }
