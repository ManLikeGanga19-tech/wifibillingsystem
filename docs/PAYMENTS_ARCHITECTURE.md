# Payments Architecture — Central Custody (Aggregator)

Agreed with Daniel 2026-07-11. All ISP money flows through Danamo Tech first,
is attributed per-ISP in the ledger, then disbursed. Provider-abstracted so rails
swap without touching billing.

## Money map

```
MONEY IN (collection — all to Danamo)
  Hotspot customer → STK Push ─┐
  PPPoE customer   → C2B (paybill + account no.) ─┤→ Danamo M-Pesa (Daraja)
                                                   └→ settles to Danamo I&M bank a/c
CUSTODY + LEDGER (WIFI.OS)
  each payment attributed to its ISP (plan.operator / account_number)
  ISP wallet credited = amount − platform cut
  platform earns: 3% hotspot + per-PPPoE-user fee + base fee
MONEY OUT (disbursement — Danamo → ISP)
  ISP Withdraw → platform payout queue → execute
    v1: MANUAL (mark paid)  [built]
    later: I&M H2H API (banks/Pesalink/RTGS/M-Pesa)  [designed toward]
RECONCILE (platform float view)
  Danamo balance == Σ ISP wallets + platform earnings − disbursed − fees
```

Money never touches an ISP directly. Aggregation touches CBK/PSP rules — I&M
partnership helps formalise; raise with I&M.

## Verified funds (every gateway, 2026-11-17)

A callback ("paid") credits the wallet and connects the customer at once, but the credit is
HELD (LedgerEntry.verified_at is null; withdrawable_balance excludes it) until confirmed:

- by the gateway itself, asked by us with our credentials (`gateway.verify`): Daraja STK
  Push query for hotspot sales; Daraja Transaction Status for paybill (C2B), which needs
  `DARAJA_INITIATOR_NAME` + `DARAJA_SECURITY_CREDENTIAL` and verifies only on an exact
  receipt + amount + Completed match;
- or by the platform owner against the statement (Platform Control > Finance > Held), audited.

A provider "not paid" verdict reverses the credit (negative SALE, revenue nets to zero),
gives back a direct sale's accrued commission, cuts the session, and alerts.
`payments.verification`, beat `verify-unverified-payments` (2 min). Callback IP allowlisting
was NOT adopted: Safaricom publishes no authoritative list; pull-verification is the control.

**The bar for any gateway** (Kopo Kopo, Pesapal, Paystack, DPO, bank...): implement
`charge`, an authenticated `parse_webhook`, and `verify` (server-side query with our own
credentials); settlement must match the catalog; flip `available=True` only then.
Enforced by `tests/test_gateway_conformance.py` and `get_gateway()`.

## Statement reconciliation (2026-11-17)

`apps.reconciliation`, Platform Control > Finance > Reconciliation. The owner imports the
M-Pesa organisation statement and the I&M bank statement as CSV (no provider statement API).
Columns are found by name; unreadable files are refused, never half-imported; a file imports
once (sha256) and overlapping lines are stored once.

Each line is matched by reference AND amount: money in to Transaction (receipt) / C2BPayment
(TransID), and a receipt-less query-recovered payment only when exactly one candidate exists;
money out to Payout (transfer reference, net or gross). Provider charges and own-account
transfers are labelled. A match VERIFIES the payment (releases held money). Flags: MISMATCH,
UNKNOWN_IN, UNKNOWN_OUT, MISSING (our record not on the statement for its period; cleared
automatically when a later statement has it), SHORTFALL (closing balance below what we owe
ISPs). MISSING/MISMATCH against an ISP pause that ISP's withdrawals until the owner resolves
the flag with a note (audited).

## ISP → platform by business till (B2B Express Checkout, 2026-12)

An ISP can pay us (top-up, or what they owe, which settles their statements) from their M-Pesa
**till** instead of a personal phone: `POST /billing/topup/b2b/` sends a USSD prompt to the
till's Nominated Number (Daraja `/v1/ussdpush/get-msisdn`, till → our paybill). It is a
`TopUp` with `channel=b2b`, matched on our `request_ref_id`, credited once on a paid callback
for the exact amount (cancel 4001, failures and amount mismatches credit nothing). There is no
query API for a USSD push: unanswered prompts time out after 10 min (a late callback still
lands), and paid ones are confirmed with Transaction Status on the receipt (beat
`sweep-b2b-topups`); anything unconfirmed shows in Platform Control > Held.

## Kopo Kopo (K2 Connect), 2026-12

Built behind two switches, both off by default:

- `PLATFORM_COLLECTION_PROVIDER=kopokopo`: our managed collection (hotspot STK on the
  `wifios` gateway, and ISP STK top-ups) starts on Danamo's Kopo Kopo till instead of Daraja.
  Each payment is verified on the provider it was STARTED on, told apart by its reference
  (K2 payment request ids are UUIDs, Daraja CheckoutRequestIDs are `ws_CO_...`), so the
  switch can flip either way without stranding in-flight money. B2B till checkout and C2B
  paybill stay on Daraja.
- `KOPOKOPO_GATEWAY_ENABLED=true`: the `kopokopo` catalog entry (an ISP's OWN K2 till,
  settlement `direct`) becomes available in Settings > Payments.

K2 flow: `POST /oauth/token` (client credentials, one live token per app, cached and retried
once on 401) -> `POST /api/v2/incoming_payments` (201 + Location; the UUID is our reference)
-> signed callback (`X-KopoKopo-Signature` = HMAC-SHA256 of the raw body keyed with the API
key; unsigned or wrong = 401, nothing settles) -> `GET /api/v2/incoming_payments/<id>` for
verify/reconcile, at a URL we build, never one taken from a body. Callbacks are normalised
into the existing idempotent `process_stk_callback`; the original K2 body is kept under
`raw_callback["Original"]`. Tests: `tests/test_kopokopo.py`.

## Provider abstraction (mirrors the provisioning adapter pattern)

**CollectionProvider** (money in)
- `DarajaProvider`: STK Push (hotspot) + C2B (PPPoE). BUILT/extending.
- Cost: Daraja till 0.55% capped KES 200, ≤200 free — platform cut must exceed this.

**DisbursementProvider** (money out)
- `ManualProvider`: v1 — platform pays, records M-Pesa/bank ref. BUILT.
- `IMBankProvider`: I&M Host-to-Host API — pay ISPs to bank/Pesalink/RTGS/M-Pesa.
  CHOSEN target for automation; plugs in when I&M credentials + partnership ready.
  H2H = STP over secure VPN/point-to-point; 2FA (token + creds); return file for
  auto-reconciliation.
- `DarajaB2CProvider`: possible later for M-Pesa payouts (has M-Pesa limits).

Decision: keep payouts MANUAL for now; ship PPPoE first; automate disbursement
(I&M) as its own later phase. Design the DisbursementProvider interface now so it
drops in without billing changes.

## Reconciliation / float (basic, build with Phase 3)

Platform-only screen (IsPlatformStaff):
- Total collected (period + all-time)
- Total owed to ISPs = Σ wallet balances
- Platform earnings = Σ commissions + fees
- Total disbursed (paid payouts)
- Current float / expected Danamo balance
- Per-ISP breakdown; flag mismatches
Gives audit/trust while holding everyone's funds.

## Not building now (deferred)

I&M H2H integration (until partnership + credentials), Daraja B2C, card/bank
collection, customer self-service payment portal.
