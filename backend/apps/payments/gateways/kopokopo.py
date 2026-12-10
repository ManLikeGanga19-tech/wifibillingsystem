"""M-Pesa via Kopo Kopo (K2 Connect): on our till (aggregator) or on the ISP's own.

Same shape as the Daraja adapters, and held to the same bar:

  * charge()        sends the STK prompt; the payment request id is the reference;
  * parse_webhook() reads K2's callback, but only after authenticate_webhook() has checked
                    X-KopoKopo-Signature (HMAC-SHA256 of the raw body, keyed with the API
                    key) - on top of the per-tenant secret URL that routed it here;
  * verify()        asks Kopo Kopo itself (GET the payment request) with our credentials.
"""

import logging

from django.conf import settings

from ..kopokopo import (
    KopoKopoClient,
    KopoKopoError,
    is_payment_request_id,
    parse_payment_request,
    signature_is_valid,
)
from .base import ChargeResult, GatewayError, PaymentEvent, PaymentGateway
from .catalog import DIRECT

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-KopoKopo-Signature"


def public_url(path: str) -> str:
    return f"{settings.DARAJA_CALLBACK_BASE_URL.rstrip('/')}{path}"


def hook_path(gateway_id: str, operator) -> str:
    return f"/api/v1/payments/hooks/{gateway_id}/{operator.webhook_token}/"


def k2_charge(client: KopoKopoClient, tx, callback_url: str) -> ChargeResult:
    try:
        request_id = client.stk_push(
            phone=tx.phone,
            amount=tx.amount,
            callback_url=callback_url,
            metadata={
                "account": tx.account_reference or "",
                "plan": (tx.plan.name if tx.plan_id else "WiFi")[:40],
            },
        )
    except KopoKopoError as exc:
        raise GatewayError(str(exc)) from exc
    return ChargeResult(
        reference=request_id,
        instructions="Enter your M-Pesa PIN on your phone to pay.",
        raw={"payment_request_id": request_id},
    )


def k2_event(payload: dict) -> PaymentEvent | None:
    facts = parse_payment_request(payload)
    if facts is None:
        return None
    return PaymentEvent(
        reference=facts["id"],
        paid=facts["paid"],
        receipt=facts["receipt"],
        amount=facts["amount"],
        description=facts["description"],
        # Neither verdict yet (Pending, or a "Success" with no money record): say nothing.
        pending=not (facts["paid"] or facts["failed"]),
        raw=payload,
    )


def k2_verify(client_factory, tx) -> PaymentEvent | None:
    reference = tx.checkout_request_id
    if not reference or not is_payment_request_id(reference):
        return None
    client = client_factory()  # GatewayError if unconfigured: that is not a verdict
    try:
        data = client.payment_request(reference)
    except KopoKopoError as exc:
        logger.info("verify(%s) on Kopo Kopo not resolvable yet: %s", tx.pk, exc)
        return None
    event = k2_event(data)
    if event is None or event.reference != reference:
        # An answer about some other payment is no answer about this one.
        return None
    return event


def k2_signed(body: bytes, headers, api_key: str) -> bool:
    signature = headers.get(SIGNATURE_HEADER, "") if headers is not None else ""
    return signature_is_valid(body, signature, api_key)


class KopoKopo(PaymentGateway):
    """The ISP's OWN Kopo Kopo till. Money settles to THEM (their bank), never to us."""

    id = "kopokopo"
    settlement = DIRECT

    def _client(self) -> KopoKopoClient:
        c = self.credentials
        missing = [
            k for k in ("till_number", "client_id", "client_secret", "api_key")
            if not c.get(k)
        ]
        if missing:
            raise GatewayError(f"Kopo Kopo is not fully configured: {', '.join(missing)}.")
        try:
            return KopoKopoClient(
                client_id=c["client_id"],
                client_secret=c["client_secret"],
                api_key=c["api_key"],
                till_number=c["till_number"],
            )
        except KopoKopoError as exc:
            raise GatewayError(str(exc)) from exc

    def charge(self, tx) -> ChargeResult:
        return k2_charge(self._client(), tx, public_url(hook_path(self.id, self.operator)))

    def authenticate_webhook(self, body: bytes, headers) -> bool:
        return k2_signed(body, headers, self.credentials.get("api_key", ""))

    def parse_webhook(self, payload: dict) -> PaymentEvent | None:
        try:
            return k2_event(payload)
        except Exception:  # never raise out of a webhook
            logger.exception("Unreadable Kopo Kopo webhook")
            return None

    def verify(self, tx) -> PaymentEvent | None:
        return k2_verify(self._client, tx)
