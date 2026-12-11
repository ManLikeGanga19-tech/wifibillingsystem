"""Safaricom Daraja API client (STK Push + STK Query).

Credentials resolve per-operator (SaaS-ready) and fall back to env settings (phase 1).
Sandbox and production differ only by DARAJA_BASE_URL and credentials.
"""

import base64
import logging
from datetime import datetime

import httpx
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)


class DarajaError(Exception):
    pass


class DarajaRejected(DarajaError):
    """Safaricom ANSWERED and refused the request (a 4xx, or a non-zero ResponseCode). The
    request was not accepted, so nothing was sent. Contrast a timeout or a 5xx, where we
    cannot know: for a payout that difference is the difference between "safe to retry"
    and "might pay twice"."""


#: Paybill and Till are DIFFERENT Daraja transaction types. Sending a till payment as
#: CustomerPayBillOnline does not fail loudly — Safaricom rejects it in a way that looks
#: like a customer cancellation, so the ISP would blame their subscribers.
PAYBILL = "paybill"
TILL = "till"
TRANSACTION_TYPES = {
    PAYBILL: "CustomerPayBillOnline",
    TILL: "CustomerBuyGoodsOnline",
}


class DarajaClient:
    """Safaricom Daraja, on WHOEVER's shortcode.

    Credentials are passed IN. The platform's own paybill (the aggregator path) and an
    ISP's own shortcode (instant settlement to them) are the same API with different keys,
    so they are the same class — a client that reached for `settings` could only ever
    collect money into one account, which is the very thing this refactor exists to end.
    """

    def __init__(
        self,
        *,
        consumer_key: str = "",
        consumer_secret: str = "",
        shortcode: str = "",
        passkey: str = "",
        collection_method: str = PAYBILL,
        base_url: str = "",
    ):
        self.base_url = (base_url or settings.DARAJA_BASE_URL).rstrip("/")
        self.consumer_key = consumer_key
        self.consumer_secret = consumer_secret
        self.shortcode = shortcode
        self.passkey = passkey
        self.collection_method = collection_method
        if not (self.consumer_key and self.consumer_secret):
            raise DarajaError("Daraja consumer key/secret are not configured.")
        if not (self.shortcode and self.passkey):
            raise DarajaError("Daraja shortcode/passkey are not configured.")

    @classmethod
    def for_platform(cls) -> "DarajaClient":
        """Danamo's own paybill — the aggregator path, and how ISPs top us up."""
        return cls(
            consumer_key=settings.DARAJA_CONSUMER_KEY,
            consumer_secret=settings.DARAJA_CONSUMER_SECRET,
            shortcode=settings.DARAJA_SHORTCODE,
            passkey=settings.DARAJA_PASSKEY,
            collection_method=PAYBILL,
        )

    # -- auth -------------------------------------------------------------
    def _token(self) -> str:
        cache_key = f"daraja-token:{self.consumer_key[:8]}"
        token = cache.get(cache_key)
        if token:
            return token
        resp = httpx.get(
            f"{self.base_url}/oauth/v1/generate",
            params={"grant_type": "client_credentials"},
            auth=(self.consumer_key, self.consumer_secret),
            timeout=30,
        )
        if resp.status_code != 200:
            # No token, no request: whatever we were about to send was NOT sent.
            raise DarajaRejected(f"Token request failed: {resp.status_code} {resp.text[:200]}")
        data = resp.json()
        token = data["access_token"]
        # Daraja tokens last 3600s; cache slightly shorter
        cache.set(cache_key, token, int(data.get("expires_in", 3600)) - 120)
        return token

    def _password(self, timestamp: str) -> str:
        return base64.b64encode(f"{self.shortcode}{self.passkey}{timestamp}".encode()).decode()

    def _post(self, path: str, payload: dict) -> dict:
        resp = httpx.post(
            f"{self.base_url}{path}",
            json=payload,
            headers={"Authorization": f"Bearer {self._token()}"},
            timeout=30,
        )
        try:
            data = resp.json()
        except ValueError as exc:
            raise DarajaError(f"Non-JSON response ({resp.status_code}): {resp.text[:200]}") from exc
        if resp.status_code != 200:
            exc_cls = DarajaRejected if 400 <= resp.status_code < 500 else DarajaError
            raise exc_cls(
                f"{path} failed ({resp.status_code}): "
                f"{data.get('errorMessage') or data.get('ResponseDescription') or resp.text[:200]}"
            )
        return data

    # -- API --------------------------------------------------------------
    def stk_push(
        self,
        phone: str,
        amount: int,
        account_reference: str,
        description: str,
        callback_path: str = "",
    ) -> dict:
        """`callback_path` lets a caller route the result somewhere other than the
        subscriber-payment callback. An ISP topping up their own platform account is money
        flowing the OPPOSITE way (they pay us), and landing it in the subscriber handler
        would credit an ISP for a payment no customer made."""
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        path = callback_path or (
            f"/api/v1/payments/callback/{settings.DARAJA_CALLBACK_TOKEN}/"
        )
        payload = {
            "BusinessShortCode": self.shortcode,
            "Password": self._password(timestamp),
            "Timestamp": timestamp,
            # Paybill vs Till is not cosmetic — see TRANSACTION_TYPES.
            "TransactionType": TRANSACTION_TYPES.get(
                self.collection_method, TRANSACTION_TYPES[PAYBILL]
            ),
            "Amount": int(amount),
            "PartyA": phone,
            "PartyB": self.shortcode,
            "PhoneNumber": phone,
            "CallBackURL": f"{settings.DARAJA_CALLBACK_BASE_URL.rstrip('/')}{path}",
            "AccountReference": account_reference[:12] or "WIFI",
            "TransactionDesc": description[:13] or "Wifi access",
        }
        data = self._post("/mpesa/stkpush/v1/processrequest", payload)
        if str(data.get("ResponseCode", "")) != "0":
            raise DarajaError(f"STK push rejected: {data}")
        return data

    def transaction_status(
        self, transaction_id: str, *, result_url: str, timeout_url: str
    ) -> dict:
        """Ask Safaricom for the status of a completed M-Pesa transaction (e.g. a C2B paybill
        payment) by its receipt. Asynchronous: Daraja answers on `result_url`.

        Needs an API initiator: DARAJA_INITIATOR_NAME and DARAJA_SECURITY_CREDENTIAL (the
        initiator password encrypted with Safaricom's public certificate, as issued on the
        Daraja portal). Without them this raises, and C2B money stays held for the platform
        owner to verify against the statement."""
        initiator = getattr(settings, "DARAJA_INITIATOR_NAME", "")
        credential = getattr(settings, "DARAJA_SECURITY_CREDENTIAL", "")
        if not (initiator and credential):
            raise DarajaError(
                "Transaction Status is not configured (DARAJA_INITIATOR_NAME / "
                "DARAJA_SECURITY_CREDENTIAL)."
            )
        return self._post(
            "/mpesa/transactionstatus/v1/query",
            {
                "Initiator": initiator,
                "SecurityCredential": credential,
                "CommandID": "TransactionStatusQuery",
                "TransactionID": transaction_id,
                "PartyA": self.shortcode,
                "IdentifierType": "4",
                "ResultURL": result_url,
                "QueueTimeOutURL": timeout_url,
                "Remarks": "Verify payment",
                "Occasion": "verify",
            },
        )

    # -- money OUT ---------------------------------------------------------------
    @staticmethod
    def _initiator() -> tuple[str, str]:
        initiator = getattr(settings, "DARAJA_INITIATOR_NAME", "")
        credential = getattr(settings, "DARAJA_SECURITY_CREDENTIAL", "")
        if not (initiator and credential):
            raise DarajaError(
                "Payouts are not configured (DARAJA_INITIATOR_NAME / "
                "DARAJA_SECURITY_CREDENTIAL)."
            )
        return initiator, credential

    @staticmethod
    def payout_shortcode() -> str:
        """The shortcode money is SENT from. Safaricom issues B2C on its own (bulk
        disbursement) shortcode, usually not the collection paybill."""
        return getattr(settings, "DARAJA_B2C_SHORTCODE", "") or settings.DARAJA_SHORTCODE

    def _accepted(self, data: dict) -> dict:
        if str(data.get("ResponseCode", "")) != "0":
            raise DarajaRejected(
                f"Payout refused: {data.get('ResponseDescription') or data}"[:250]
            )
        return data

    def b2c_payment(self, *, originator_id: str, phone: str, amount: int,
                    result_url: str, timeout_url: str, remarks: str) -> dict:
        """Send money to a phone (B2C BusinessPayment). Asynchronous: the outcome arrives
        on `result_url`, matched on `originator_id`."""
        initiator, credential = self._initiator()
        return self._accepted(self._post(
            "/mpesa/b2c/v3/paymentrequest",
            {
                "OriginatorConversationID": originator_id,
                "InitiatorName": initiator,
                "SecurityCredential": credential,
                "CommandID": "BusinessPayment",
                "Amount": int(amount),
                "PartyA": self.payout_shortcode(),
                "PartyB": phone,
                "Remarks": remarks[:100],
                "QueueTimeOutURL": timeout_url,
                "ResultURL": result_url,
                "Occassion": "payout",  # sic: Daraja's spelling
            },
        ))

    def b2b_paybill(self, *, originator_id: str, paybill: str, account: str, amount: int,
                    result_url: str, timeout_url: str, remarks: str) -> dict:
        """Send money to a paybill (B2B BusinessPayBill), crediting `account` there."""
        initiator, credential = self._initiator()
        return self._accepted(self._post(
            "/mpesa/b2b/v1/paymentrequest",
            {
                "OriginatorConversationID": originator_id,
                "Initiator": initiator,
                "SecurityCredential": credential,
                "CommandID": "BusinessPayBill",
                "SenderIdentifierType": "4",
                "RecieverIdentifierType": "4",  # sic
                "Amount": int(amount),
                "PartyA": self.payout_shortcode(),
                "PartyB": paybill,
                "AccountReference": (account or paybill)[:13],
                "Remarks": remarks[:100],
                "QueueTimeOutURL": timeout_url,
                "ResultURL": result_url,
            },
        ))

    def b2b_express_checkout(
        self,
        *,
        debit_till: str,
        amount: int,
        payment_ref: str,
        request_ref_id: str,
        callback_path: str,
    ) -> dict:
        """B2B Express Checkout: a USSD prompt to a BUSINESS till asking it to pay our
        paybill. "STK push", but business to business.

        The prompt goes to the till's Nominated Number (set on the M-Pesa Web Portal), who
        approves with their operator ID and PIN; the money leaves the till's float. The
        acknowledgement ({"code": "0"}) only means the prompt went out — the result arrives
        on `callback_path`, matched on `request_ref_id`.

        There is no query endpoint for a USSD push, so a lost callback can only be found
        later with a Transaction Status query on the receipt (see billing.topup).
        """
        path = getattr(settings, "DARAJA_B2B_CHECKOUT_PATH", "") or "/v1/ussdpush/get-msisdn"
        data = self._post(
            path,
            {
                "primaryShortCode": str(debit_till),
                "receiverShortCode": self.shortcode,
                "amount": str(int(amount)),
                "paymentRef": payment_ref[:12] or "WIFIOS",
                "callbackUrl": f"{settings.DARAJA_CALLBACK_BASE_URL.rstrip('/')}{callback_path}",
                "partnerName": getattr(settings, "DARAJA_B2B_PARTNER_NAME", "") or "WIFI.OS",
                "RequestRefID": request_ref_id,
            },
        )
        if str(data.get("code", data.get("ResponseCode", ""))) != "0":
            raise DarajaError(f"B2B checkout rejected: {data}")
        return data

    def stk_query(self, checkout_request_id: str) -> dict:
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        return self._post(
            "/mpesa/stkpushquery/v1/query",
            {
                "BusinessShortCode": self.shortcode,
                "Password": self._password(timestamp),
                "Timestamp": timestamp,
                "CheckoutRequestID": checkout_request_id,
            },
        )
