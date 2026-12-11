# Changelog

All notable changes to WIFI.OS are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The version lives in [`VERSION`](VERSION) and is mirrored in each app's `package.json` and in
the OpenAPI schema (`SPECTACULAR_SETTINGS["VERSION"]`). Bump all of them together.

## [Unreleased]

### Changed
- "Pay from business till" is behind `DARAJA_B2B_ENABLED` (off by default) until Safaricom
  enables B2B Express Checkout on the live paybill.

### Added
- ISPs can pay WIFI.OS from their M-Pesa business till (Daraja B2B Express Checkout): a USSD
  prompt to the till's nominated number, for SMS top-ups and for clearing what they owe (which
  settles outstanding monthly statements). Credited on the callback, then confirmed with Daraja
  Transaction Status by receipt and amount; unconfirmed ones appear in Platform Control > Held.

## [1.0.0] - 2026-10-04

First versioned release: the platform as it runs in production at
[wifios.co.ke](https://wifios.co.ke) since July 2026.

### Platform and tenancy
- Multi-tenant SaaS: each ISP is a tenant on its own subdomain (`<slug>.wifios.co.ke`), with
  every query tenant-scoped and an approval-gated self-serve signup.
- Platform Control (`admin.wifios.co.ke`): tenant provisioning, onboarding funnel, cohort
  retention, status-based tenant churn, Growth & Control (MRR movement, audited wallet
  adjustments), fraud and risk signals, broadcast to all ISPs, offboarding with final
  settlement.
- Read-only demo tenant (`demo.wifios.co.ke`), excluded from all platform numbers.
- Pro AI subscription with postpaid fee and true-margin tracking.

### Billing and payments
- M-Pesa STK Push and C2B with global account numbers, callback idempotency.
- Hotspot plans, vouchers, captive portal with 19 templates and multi-device sharing.
- PPPoE subscribers: anniversary billing, redirect-suspend, CSV import/export, router user
  import, credential management, client editing pushed to the router, off-system payments
  (cash, direct M-Pesa, bank), data caps.
- Static-IP subscribers on the same billing engine.
- Loyalty points: earn and redeem for reward vouchers.
- PPPoE churn and retention analytics; fixed-line KPI row (MRR, collections, renewals).

### Network and provisioning
- MikroTik RouterOS v7 provisioning; WireGuard hub reconciler and tunnel health.
- Near-real-time PPPoE online/offline presence; live connections across all service types.
- Slow-speed diagnostics, TCP-MSS clamp on every router with self-heal and one-click
  restore, load trending and uplink oversubscription checks.

### Field operations
- Live tenant map (towers, clients, routers, leads), pin-drop, demand heatmap, geolocation.
- Fibre outside plant: models, capacity and blast-radius API, map layer, console page.
- Technician fleet: location sharing, nearest-tech dispatch, assignment from Tickets,
  phone hand-off navigation.

### Access control and security
- Capability-based RBAC with owner-editable roles, staff management, forced first-login,
  organisation-wide 2FA, session revocation.
- httpOnly cookie sessions with no browser storage; TOTP for money actions.
- Pre-pentest audit findings F1-F5 and F7 closed; strict CSP, HSTS, read-only containers.

### Operations
- CI on every push: lint, tests, migration and OpenAPI checks, `check --deploy`, typecheck
  and build of all frontends, dependency audit, secret scan, image build and CVE scan.
- Gated staging deploys with zero-downtime rollouts and API health checks.
- Installable PWAs per surface; RAG-backed in-app assistant; usage docs at
  [docs.wifios.co.ke](https://docs.wifios.co.ke).

### Removed
- The original UI prototype archive (`wifi-billing-system (1).zip`).

[Unreleased]: https://github.com/ManLikeGanga19-tech/wifibillingsystem/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/ManLikeGanga19-tech/wifibillingsystem/releases/tag/v1.0.0
