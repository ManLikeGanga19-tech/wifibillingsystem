import pytest
from rest_framework.test import APIClient

from apps.notifications.providers.dummy import DummyProvider
from apps.provisioning.adapters.dummy import DummyAdapter

from .factories import OperatorFactory, RouterFactory, UserFactory


@pytest.fixture(autouse=True)
def _reset_dummies():
    DummyAdapter.calls = []
    DummyAdapter.usage = {}
    DummyAdapter.pppoe_active = {}
    DummyAdapter.portal_fails = False
    DummyAdapter.hosts = {}
    DummyAdapter.logged_in = set()
    DummyAdapter.login_fails = False
    DummyAdapter.hotspot_users = []
    DummyAdapter.enforcement_fails = False
    DummyAdapter.arp = {}
    DummyAdapter.pppoe_secrets = []
    DummyProvider.sent = []
    yield


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def admin_client(db):
    user = UserFactory(is_staff=True)
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def operator(db):
    return OperatorFactory()


@pytest.fixture
def router(db, operator):
    return RouterFactory(operator=operator)


@pytest.fixture
def provider_confirms_instantly():
    """For tests about what happens AFTER money is in (payouts, settlement, fees, MFA...):
    the provider confirms every payment the moment it is credited, so verified money is
    withdrawable straight away. The verification rule itself is tested WITHOUT this
    (tests/test_verified_funds.py), which proves unconfirmed money stays held."""
    from django.db.models.signals import post_save
    from django.utils import timezone

    from apps.billing.models import LedgerEntry

    def confirm(sender, instance, created, **kwargs):
        if created and instance.verified_at is None and instance.entry_type in (
            LedgerEntry.Type.SALE, LedgerEntry.Type.COMMISSION
        ):
            LedgerEntry.objects.filter(pk=instance.pk).update(verified_at=timezone.now())

    post_save.connect(confirm, sender=LedgerEntry, dispatch_uid="tests-provider-confirms")
    yield
    post_save.disconnect(sender=LedgerEntry, dispatch_uid="tests-provider-confirms")
