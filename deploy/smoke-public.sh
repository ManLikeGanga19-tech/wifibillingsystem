#!/usr/bin/env bash
# Public smoke test — what a real visitor (or a brand-new ISP) gets from the internet.
#
# Runs after every deploy (ci.yml) and every 30 minutes on a schedule (uptime.yml).
# Full certificate verification on every request: a TLS failure IS a failure.
#
# Why a RANDOM tenant subdomain: on 2026-11-17 every ISP onboarded after October got
# ERR_SSL_PROTOCOL_ERROR, because the shared edge in front of us only had certificates for
# the handful of hostnames someone had listed by hand. Existing tenants kept working, so
# nothing noticed. Probing a name that has never existed is the only way to prove the
# *.wifios.co.ke wildcard path works for the NEXT ISP, not just the last one.
set -uo pipefail

DOMAIN="${DOMAIN:-wifios.co.ke}"
MIN_CERT_DAYS="${MIN_CERT_DAYS:-14}"
probe="smoke-$(date +%s)-$RANDOM"
fail=0

# check NAME URL EXPECTED_CODE — retries for ~60s (Caddy may have just restarted).
check() {
  local name="$1" url="$2" want="$3" code=""
  for _ in $(seq 1 12); do
    code=$(curl -sS -o /dev/null -m 15 -w '%{http_code}' "$url" 2>/dev/null) || code="000"
    [ "$code" = "$want" ] && { printf 'ok    %-34s %s\n' "$name" "$code"; return 0; }
    sleep 5
  done
  printf 'FAIL  %-34s got %s, want %s  (%s)\n' "$name" "$code" "$want" "$url"
  fail=1
}

check "marketing"                 "https://$DOMAIN/"                         200
check "www -> apex"               "https://www.$DOMAIN/"                     301
check "docs"                      "https://docs.$DOMAIN/"                    200
check "platform control"          "https://admin.$DOMAIN/"                   200
check "api health"                "https://api.$DOMAIN/api/v1/health/"       200
check "NEW tenant console (TLS)"  "https://$probe.$DOMAIN/"                  200
check "NEW tenant api (TLS)"      "https://$probe.$DOMAIN/api/v1/health/"    200

# Wildcard certificate must not be close to expiry — a broken DNS-01 renewal would
# otherwise surface as every ISP going dark on the same day.
end=$(echo | openssl s_client -connect "$probe.$DOMAIN:443" -servername "$probe.$DOMAIN" 2>/dev/null \
      | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
if [ -n "$end" ]; then
  days=$(( ( $(date -d "$end" +%s) - $(date +%s) ) / 86400 ))
  if [ "$days" -lt "$MIN_CERT_DAYS" ]; then
    printf 'FAIL  %-34s expires in %s days (%s)\n' "wildcard certificate" "$days" "$end"; fail=1
  else
    printf 'ok    %-34s %s days left\n' "wildcard certificate" "$days"
  fi
else
  printf 'FAIL  %-34s could not read certificate\n' "wildcard certificate"; fail=1
fi

[ "$fail" = 0 ] && echo "All public checks passed." || echo "PUBLIC SMOKE TEST FAILED."
exit "$fail"
