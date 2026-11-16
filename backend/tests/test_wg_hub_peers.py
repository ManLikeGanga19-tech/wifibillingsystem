"""wg_hub_peers feeds a ROOT script on the hub host (deploy/wg-hub-sync.sh), so it must only
ever print well-formed '<32-byte base64 key> <overlay ip>/32' lines for active routers."""

from io import StringIO

import pytest
from django.core.management import call_command

from apps.provisioning.wireguard import generate_keypair

from .factories import RouterFactory

pytestmark = pytest.mark.django_db


def run():
    out, err = StringIO(), StringIO()
    call_command("wg_hub_peers", stdout=out, stderr=err)
    return out.getvalue().splitlines(), err.getvalue()


def test_prints_enrolled_active_routers():
    _, pub = generate_keypair()
    RouterFactory(wg_public_key=pub, overlay_ip="10.88.0.5")
    lines, _ = run()
    assert lines == [f"{pub} 10.88.0.5/32"]


def test_skips_inactive_and_unenrolled():
    _, pub = generate_keypair()
    RouterFactory(wg_public_key=pub, overlay_ip="10.88.0.6", is_active=False)
    RouterFactory()  # no WireGuard identity
    assert run()[0] == []


@pytest.mark.parametrize(
    "key,ip",
    [
        ("not-a-key; rm -rf /", "10.88.0.7"),           # shell injection attempt
        ("A" * 43 + "=", "8.8.8.8"),                     # outside the overlay subnet
        ("A" * 43 + "=", "10.88.0.1"),                   # the hub's own address
    ],
)
def test_never_prints_an_unsafe_line(key, ip):
    RouterFactory(wg_public_key=key, overlay_ip=ip)
    lines, err = run()
    assert lines == []
    assert "skipping router" in err
