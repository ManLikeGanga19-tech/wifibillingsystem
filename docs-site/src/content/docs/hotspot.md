---
title: Hotspot billing
description: Sell prepaid Wi-Fi — the captive portal, M-Pesa time bundles, and vouchers.
---

Hotspot is **prepaid Wi-Fi**: a customer connects, pays for a time or data bundle, and is online until it runs out. WIFI.OS handles the payment, provisions them on the router, and cuts them off automatically when the plan expires.

## How a customer buys

1. They connect to your Wi-Fi and are redirected to your **captive portal** (branded with your name and logo).
2. They pick a **[plan](/plans/)** — say *Daily Unlimited*.
3. They enter their phone number and get an **M-Pesa STK Push**. They enter their PIN.
4. On payment, WIFI.OS provisions them on the router and starts their clock. They're online.

If a payment callback is ever lost on the mobile network, a reconciliation check catches it within a couple of minutes and still connects the customer — so a paid customer is never left offline.

## Your payment page

Your hotspot sends customers to **your own payment page** at `your-name.wifios.co.ke/portal/`, wearing your name, logo and portal template. Before paying, a phone can open this page (and nothing else), over normal HTTPS. WIFI.OS sets this up on every router and re-checks it every hour, so a router that was reset or set up earlier still sends customers to the right place.

### Support number on the payment page

Your payment page shows a tap-to-call **"Trouble connecting? Call …"** line at the bottom, and a **Call support** button whenever a payment or connection has gone wrong. A phone call works even for a customer stuck behind the paywall with no internet. The number comes from **Settings → Branding → Support phone**; if you leave it blank, your account contact number is shown instead.

:::note[Customers see a login page instead of plans?]
That means a router is pointing at your console address (`your-name.wifios.co.ke/`) rather than the payment page (`…/portal/`). WIFI.OS corrects this automatically within the hour, and after every update. If it persists, check the router is **Online** under **MikroTik**.
:::

## When the bundle ends

The customer is logged off when their time or data runs out. The router enforces it, and WIFI.OS double-checks every router every 10 minutes, so a bundle can never outlive what was paid for, even across a router outage. A returning customer is greeted with *"your bundle ended — renew"* and their last plan pre-selected. See **[No internet without payment](/payment-enforcement/)**.

## Multi-device plans

A plan can allow more than one device (and dedicated **TV slots**). The paying phone can approve extra devices onto the same session with a tap, so a household on one bundle works the way people expect.

## Vouchers

Not everyone wants to pay online. **[Vouchers](/vouchers/)** are prepaid codes you generate in batches and sell in cash — the customer redeems the code on the portal instead of paying M-Pesa. Same result, no transaction fee.

## Watching sessions

The **[Active Users](/active-users/)** page lists everyone online right now. You can see their plan, device count, when their session expires, and disconnect anyone immediately if needed.

## What you need

- A **router** added under Settings → Routers, pointing customers at your portal.
- At least one **hotspot plan**.
- **Payments turned on** (verified M-Pesa settlement) so STK Push works.

## Next

- **[PPPoE broadband lines →](/pppoe/)**
