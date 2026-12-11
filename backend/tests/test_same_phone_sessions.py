"""One phone, two paid hotspot sessions on the same router.

Sessions used to log in to the router AS the phone number. A second purchase rewrote that
same router user, and when the FIRST session expired its removal deleted the user, so the
second, paid session lost its internet. Two fixes:
  * every new session gets its own router username (phone + session id), so purchases
    never share a router user again;
  * a guard for sessions that already share one (created before this change): an expiry
    never removes a router user another live session on that router still relies on.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.notifications.services import _session_phone
from apps.provisioning import services
from apps.provisioning.adapters.dummy import DummyAdapter
from apps.provisioning.models import Session
from apps.provisioning.sync import sync_router_sessions
from apps.provisioning.tasks import expire_sessions

from .factories import RouterFactory, SessionFactory, SubscriberFactory, TransactionFactory

pytestmark = pytest.mark.django_db

PHONE = "254712345678"


def removed():
    return [name for verb, name, *_ in DummyAdapter.calls if verb == "suspend"]


def shared_pair(router):
    """Two ACTIVE sessions sharing one router user: the old phone-as-username shape."""
    sub = SubscriberFactory(operator=router.operator, phone=PHONE)
    first = SessionFactory(
        operator=router.operator, router=router, subscriber=sub, hotspot_username=PHONE,
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    second = SessionFactory(
        operator=router.operator, router=router, subscriber=sub, hotspot_username=PHONE,
        expires_at=timezone.now() + timedelta(hours=1),
    )
    return first, second


# --- the guard (sessions that already share a router user) ----------------------------


def test_expiring_the_first_leaves_the_seconds_router_user_in_place():
    first, second = shared_pair(RouterFactory())
    expire_sessions()
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == Session.Status.EXPIRED
    assert second.status == Session.Status.ACTIVE
    assert removed() == []


def test_router_resync_expiry_also_leaves_it_in_place():
    router = RouterFactory()
    first, second = shared_pair(router)
    sync_router_sessions(router)
    first.refresh_from_db()
    assert first.status == Session.Status.EXPIRED
    assert removed() == []


def test_once_the_second_expires_too_the_router_user_is_removed():
    first, second = shared_pair(RouterFactory())
    expire_sessions()
    Session.objects.filter(pk=second.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    expire_sessions()
    assert removed() == [PHONE]


def test_an_overdue_sibling_does_not_keep_the_user_alive():
    """Both are past their time: the sibling is not 'live', so the user goes."""
    router = RouterFactory()
    first, second = shared_pair(router)
    Session.objects.filter(pk=second.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    services.suspend(Session.objects.get(pk=first.pk), Session.Status.EXPIRED)
    assert removed() == [PHONE]


def test_same_username_on_another_router_does_not_count():
    first, _ = shared_pair(RouterFactory())
    other_router = RouterFactory(operator=first.operator)
    Session.objects.filter(pk=_.pk).update(router=other_router)
    expire_sessions()
    assert removed() == [PHONE]


def test_another_isps_session_with_the_same_username_does_not_count():
    """Tenant isolation: ISP B's live session never keeps ISP A's router user."""
    first, second = shared_pair(RouterFactory())
    Session.objects.filter(pk=second.pk).delete()
    b_router = RouterFactory()  # a different ISP
    SessionFactory(operator=b_router.operator, router=b_router, hotspot_username=PHONE)
    expire_sessions()
    assert removed() == [PHONE]


# --- new sessions get their own router user ------------------------------------------


def paid_session(router, phone=PHONE):
    from apps.accounts.models import Subscriber

    sub = Subscriber.objects.filter(operator=router.operator, phone=phone).first() or (
        SubscriberFactory(operator=router.operator, phone=phone)
    )
    tx = TransactionFactory(operator=router.operator, router=router, subscriber=sub,
                            phone=phone, status="success")
    return services.create_session_for_transaction(tx)


def test_two_purchases_get_two_router_users():
    router = RouterFactory()
    a, b = paid_session(router), paid_session(router)
    assert a.hotspot_username != b.hotspot_username
    assert a.hotspot_username.startswith(PHONE) and b.hotspot_username.startswith(PHONE)


def test_expiring_one_purchase_removes_only_its_own_router_user():
    router = RouterFactory()
    a, b = paid_session(router), paid_session(router)
    Session.objects.filter(pk__in=[a.pk, b.pk]).update(status=Session.Status.ACTIVE)
    Session.objects.filter(pk=a.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    expire_sessions()
    assert removed() == [a.hotspot_username]


def test_session_creation_is_still_one_per_transaction():
    router = RouterFactory()
    sub = SubscriberFactory(operator=router.operator, phone=PHONE)
    tx = TransactionFactory(operator=router.operator, router=router, subscriber=sub,
                            phone=PHONE, status="success")
    first = services.create_session_for_transaction(tx)
    again = services.create_session_for_transaction(tx)
    assert first.pk == again.pk
    assert again.hotspot_username == first.hotspot_username


def test_sms_still_goes_to_the_paying_phone():
    session = paid_session(RouterFactory())
    assert _session_phone(session) == PHONE


def test_recover_devices_link_still_finds_the_session_by_phone(api_client):
    from apps.notifications.models import Message

    session = paid_session(RouterFactory())
    Session.objects.filter(pk=session.pk).update(status=Session.Status.ACTIVE)
    resp = api_client.post(
        "/api/v1/portal/devices/recover/",
        {"phone": PHONE, "router": session.router_id}, format="json",
    )
    assert resp.status_code == 200
    msg = Message.objects.get(to_phone=PHONE)
    session.refresh_from_db()
    assert session.device_token in msg.body
