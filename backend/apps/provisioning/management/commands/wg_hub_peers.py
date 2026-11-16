"""Print the WireGuard peers the hub must trust, one per line: `<public-key> <overlay-ip>/32`.

Consumed by deploy/wg-hub-sync.sh on the hub host (root, via systemd timer) to add new
routers to wg0 automatically. Before this, every enrolled router had to be added to the hub
by hand — so a second ISP's router would finish onboarding and then never connect.

Because a root script acts on this output, every line is strictly validated here: a key that
is not a 32-byte base64 WireGuard key, or an IP outside the overlay subnet, is skipped (and
reported on stderr) rather than printed. Read-only: touches nothing.
"""

import base64
import binascii
import ipaddress
import re

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.provisioning.wireguard import enrolled_peers

KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")


def valid_key(key: str) -> bool:
    if not KEY_RE.match(key or ""):
        return False
    try:
        return len(base64.b64decode(key, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


class Command(BaseCommand):
    help = "Print '<pubkey> <overlay-ip>/32' for every router the WireGuard hub must trust."

    def handle(self, *args, **options):
        subnet = ipaddress.ip_network(settings.WG_OVERLAY_CIDR, strict=False)
        hub_ip = ipaddress.ip_address(settings.WG_HUB_IP)
        for r in enrolled_peers():
            key = (r.wg_public_key or "").strip()
            try:
                ip = ipaddress.ip_address(str(r.overlay_ip))
            except ValueError:
                ip = None
            if not valid_key(key) or ip is None or ip not in subnet or ip == hub_ip:
                self.stderr.write(f"skipping router #{r.id}: invalid key or overlay IP")
                continue
            self.stdout.write(f"{key} {ip}/32")
