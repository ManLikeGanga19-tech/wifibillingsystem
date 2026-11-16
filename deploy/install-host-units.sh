#!/usr/bin/env bash
# One-time (idempotent) install of WIFI.OS's host-level services on the VPS. Run as the
# deploy user (uses sudo):   bash ~/wifios/deploy/install-host-units.sh
#
#   wifios-wg-hub-sync.timer  — every 30 s, adds newly enrolled routers to the WireGuard hub
#   wifios-edge-guard.timer   — every 60 s, re-adds WIFI.OS's block to the shared edge Caddy
#   wifios-edge-guard.path    — immediately, whenever a ShuleHQ deploy rewrites that Caddyfile
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
chmod +x "$HERE/wg-hub-sync.sh"
for u in wifios-wg-hub-sync.service wifios-wg-hub-sync.timer \
         wifios-edge-guard.service wifios-edge-guard.timer wifios-edge-guard.path; do
  sudo install -m 0644 "$HERE/systemd/$u" "/etc/systemd/system/$u"
done
sudo systemctl daemon-reload
sudo systemctl enable --now wifios-wg-hub-sync.timer wifios-edge-guard.timer wifios-edge-guard.path
sudo systemctl start wifios-wg-hub-sync.service wifios-edge-guard.service
echo "wg-hub-sync timer: $(systemctl is-active wifios-wg-hub-sync.timer) (last run: $(systemctl show wifios-wg-hub-sync.service -p Result --value))"
echo "edge-guard timer:  $(systemctl is-active wifios-edge-guard.timer)  path: $(systemctl is-active wifios-edge-guard.path) (last run: $(systemctl show wifios-edge-guard.service -p Result --value))"
echo "hub peers: $(sudo wg show wg0 peers | wc -l)"
echo "DONE."
