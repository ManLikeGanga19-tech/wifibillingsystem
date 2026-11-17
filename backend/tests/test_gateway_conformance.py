"""Every payment gateway is held to the same bar, Daraja or not.

A gateway may take money only if it can start a payment, read the provider's notification,
and VERIFY a payment with the provider itself (which is what releases held money). Anything
listed as "coming soon" must not be usable, even by accident.
"""

import pytest

from apps.payments.gateways import ADAPTERS, GatewayError, catalog, get_gateway
from apps.payments.gateways.base import PaymentGateway

from .factories import OperatorFactory

AVAILABLE = [g for g in catalog.GATEWAYS if g.available]
COMING = [g for g in catalog.GATEWAYS if not g.available]


def test_available_gateways_are_exactly_the_implemented_ones():
    assert {g.id for g in AVAILABLE} == set(ADAPTERS)


@pytest.mark.parametrize("entry", AVAILABLE, ids=lambda g: g.id)
def test_each_available_gateway_implements_the_full_contract(entry):
    adapter = ADAPTERS[entry.id]
    for method in ("charge", "parse_webhook", "verify"):
        assert getattr(adapter, method) is not getattr(PaymentGateway, method), (
            f"{entry.id} must implement {method}()"
        )
    assert adapter.id == entry.id
    # Where the cash lands decides whether it is withdrawable from us: never guess it.
    assert adapter.settlement == entry.settlement


@pytest.mark.parametrize("entry", COMING, ids=lambda g: g.id)
@pytest.mark.django_db
def test_coming_soon_gateways_cannot_take_money(entry):
    assert entry.id not in ADAPTERS
    with pytest.raises(GatewayError):
        get_gateway(OperatorFactory(), entry.id)


@pytest.mark.django_db
def test_an_adapter_alone_does_not_switch_a_gateway_on(monkeypatch):
    # Registering code is not the sign-off; the catalog's `available` flag is.
    entry = COMING[0]
    monkeypatch.setitem(ADAPTERS, entry.id, ADAPTERS["mpesa"])
    with pytest.raises(GatewayError):
        get_gateway(OperatorFactory(), entry.id)


@pytest.mark.parametrize("entry", AVAILABLE, ids=lambda g: g.id)
@pytest.mark.django_db
def test_verify_never_guesses_without_a_reference(entry):
    from .factories import TransactionFactory

    op = OperatorFactory()
    tx = TransactionFactory(operator=op, checkout_request_id=None, gateway=entry.id)
    gw = ADAPTERS[entry.id](op, {})
    assert gw.verify(tx) is None  # no reference = no verdict, never "paid"
