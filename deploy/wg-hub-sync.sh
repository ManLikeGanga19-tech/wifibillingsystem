#!/usr/bin/env bash
# WIFI.OS WireGuard hub sync — runs on the hub host as root, every 30 s (systemd timer,
# see deploy/systemd/). Adds every enrolled router to wg0 so a new ISP's router tunnel comes
# up on its own.
#
# Before this, peers were added to the hub BY HAND: the second ISP to onboard would paste
# the setup script, see enrolment "succeed", and the tunnel would never come up (prod hub on
# 2026-11-17 had exactly one peer — the pilot router).
#
# SAFETY:
#   * ADD/UPDATE ONLY. It never removes a peer, so a bug or an empty answer from the API can
#     never disconnect a working ISP. Removing a decommissioned router stays a manual step.
#   * Every line is validated twice (by the management command, and again here) before a root
#     `wg set` acts on it.
#   * If the API is unreachable (deploy in progress) it exits quietly; the next tick retries.
#   * New peers are appended to wg0.conf so they survive a reboot.
set -euo pipefail

IFACE="${IFACE:-wg0}"
CONF="${CONF:-/etc/wireguard/$IFACE.conf}"
COMPOSE_DIR="${COMPOSE_DIR:-/home/deploy/wifios/deploy}"
# Overridable for tests; in production it asks the running API container.
PEERS_CMD="${PEERS_CMD:-cd $COMPOSE_DIR && docker compose -f docker-compose.prod.yml --env-file .env --profile staging exec -T api python manage.py wg_hub_peers}"

peers=$(bash -c "$PEERS_CMD" 2>/dev/null) || exit 0
[ -n "$peers" ] || exit 0

key_re='^[A-Za-z0-9+/]{43}=$'
ip_re='^10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}/32$'

while read -r key ip; do
  [[ "$key" =~ $key_re ]] || continue
  [[ "$ip" =~ $ip_re ]] || continue
  current=$(wg show "$IFACE" allowed-ips | awk -v k="$key" '$1==k {print $2}')
  [ "$current" = "$ip" ] && continue

  wg set "$IFACE" peer "$key" allowed-ips "$ip"
  logger -t wg-hub-sync "peer ${key:0:8}… -> $ip (was: ${current:-new})" 2>/dev/null || true
  echo "peer ${key:0:8}… -> $ip (was: ${current:-new})"

  if ! grep -qF "PublicKey = $key" "$CONF"; then
    printf '\n[Peer]\n# added by wg-hub-sync %s\nPublicKey = %s\nAllowedIPs = %s\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$key" "$ip" >> "$CONF"
  fi
done <<< "$peers"
