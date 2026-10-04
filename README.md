# WIFI.OS — ISP Billing & Network Management Platform

[![CI](https://github.com/ManLikeGanga19-tech/wifibillingsystem/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ManLikeGanga19-tech/wifibillingsystem/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-1.0.0-blue)](CHANGELOG.md)
[![License](https://img.shields.io/badge/license-proprietary-lightgrey)](LICENSE)
[![Live](https://img.shields.io/badge/live-wifios.co.ke-0a7)](https://wifios.co.ke)

Multi-tenant SaaS for Kenyan ISPs and WISPs: hotspot, PPPoE and static-IP billing on
M-Pesa, MikroTik provisioning, field operations, and a platform console to run it all.

**Website:** [wifios.co.ke](https://wifios.co.ke) ·
**Docs:** [docs.wifios.co.ke](https://docs.wifios.co.ke) ·
**Live demo:** [demo.wifios.co.ke](https://demo.wifios.co.ke) ·
**Changelog:** [CHANGELOG.md](CHANGELOG.md) ·
**Public overview & releases:** [ManLikeGanga19-tech/wifios](https://github.com/ManLikeGanga19-tech/wifios)

## What it does

- **Billing:** hotspot plans and vouchers, PPPoE and static-IP subscribers with anniversary
  billing, M-Pesa STK Push and C2B, off-system payments, loyalty rewards.
- **Network:** MikroTik RouterOS v7 provisioning over WireGuard, live session presence,
  slow-speed diagnostics, MSS-clamp self-heal, load trending.
- **Field operations:** live map, fibre outside plant, technician fleet and nearest-tech
  dispatch, tickets.
- **Platform:** each ISP is a tenant on `<slug>.wifios.co.ke`, with capability-based RBAC,
  2FA, a captive portal per ISP, and Platform Control for onboarding, growth and churn.

## Architecture

| Surface | Path | Served at |
|---|---|---|
| API (Django 5 + DRF, PostgreSQL 16, Celery + Redis) | `backend/` | `api.wifios.co.ke`, `<slug>.wifios.co.ke/api` |
| ISP console (React 19 + Vite + Tailwind v4) | `admin-ui/` | `<slug>.wifios.co.ke` |
| Platform Control | `super-admin/` | `admin.wifios.co.ke` |
| Captive portal | `portal/` | `<slug>.wifios.co.ke/portal` |
| Marketing site (Astro) | `marketing/` | `wifios.co.ke` |
| Usage docs (Astro Starlight) | `docs-site/` | `docs.wifios.co.ke` |

Deployment is Docker Compose behind Caddy (automatic TLS) on a single VPS. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Quick start (local dev)

```bash
# Backend — full stack: Django API :8000, Postgres, Redis, Celery worker + beat
docker compose up
# API docs:    http://localhost:8000/api/v1/schema/swagger-ui/
# Django admin: http://localhost:8000/admin/  (dev login: 254700000000 / admin12345)

# ISP console
cd admin-ui && npm install && npm run dev   # http://localhost:4600
```

`docker compose up` runs migrations and seeds dev data (operator, 5 plans, a dummy
router, superuser) automatically via `manage.py seed_dev`. More in
[docs/DEV_QUICKSTART.md](docs/DEV_QUICKSTART.md).

## Tests & lint

```bash
docker compose run --rm -e DJANGO_SETTINGS_MODULE=config.settings.test api sh -c "ruff check . && pytest"
```

The suite prioritizes the money paths: M-Pesa callback idempotency, payment →
provisioning flow, session expiry, voucher single-use, tenant isolation. CI runs the same
on every push, plus typecheck and build of every frontend, migration and OpenAPI checks,
dependency audit, secret scanning and image CVE scanning.

## Configuration

Copy `backend/.env.example` and fill in Daraja sandbox credentials from
https://developer.safaricom.co.ke. Everything runs against the sandbox until you
set production values. No secret is ever committed; CI enforces it with gitleaks.

## Branches and releases

- `staging` deploys automatically to the staging environment once CI is green.
- `main` holds released code. Each release is tagged `vX.Y.Z` and recorded in
  [CHANGELOG.md](CHANGELOG.md); the version lives in [`VERSION`](VERSION).

## License

Proprietary. Copyright © 2026 Danamo Tech Ltd. All rights reserved. See [LICENSE](LICENSE).
