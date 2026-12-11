---
title: Settings
description: Configure your ISP — branding, domain, payments, messaging, portal, billing lifecycle, loyalty, security and developer tools.
---

Settings is where you configure how your ISP runs. Each panel is safe to leave on its defaults — you only change what you need. Here's every panel and what it's for.

## Profile

Your own name, contact details and preferences for your account.

## Branding

Your **name, logo, colours, tagline and support contact** on the captive portal and everywhere your customers see you. The panel shows a **live preview of your real payment page on a phone**, the same phone used on the WIFI.OS website, updating as you type, with the three steps your customer goes through: join your WiFi, pay with M-Pesa, get online.

## Domain

Your **subdomain** (`your-name.wifios.co.ke`) — the address your console and portal live at. Point your own domain here when you're ready.

## Payments

Choose **how your customers' money reaches you**:

- **WIFI.OS Paybill** (default, works on day one): customers pay the WIFI.OS paybill, the money is attributed to you instantly, and you withdraw it from your **[wallet](/wallet/)**. No Safaricom paperwork needed.
- **Your own M-Pesa (Daraja)**: connect your own shortcode's API keys and the money lands in **your** account directly. Use **Test** to check the keys before switching over.

Other gateways (Kopo Kopo, Pesapal, Paystack, DPO, bank) are listed as *coming soon*. This is also where your **settlement** details live.

## Communications (SMS)

Choose and connect your **SMS provider** so messages and automatic notices actually send. See **[Communication](/communication/)** for what gets sent.

### SMS balance and top-ups

If WIFI.OS sends your SMS for you, each message is paid from your **SMS balance** with WIFI.OS, shown on this page with roughly how many messages it covers. It's separate from your **[wallet](/wallet/)**.

- Click **Top up**, pick a bundle (or enter your own amount), and approve the M-Pesa prompt on your phone. The balance updates when the payment lands. If you cancel the prompt, the top-up shows as cancelled straight away and nothing is charged.
- The balance can go **below zero**: messages keep sending and you owe the difference. When it does, the top-up offers **Pay what you owe** to clear it in one go.
- Set **Low-balance alerts** so you hear about it before it runs out.
- **Paying from your business till:** where this is switched on for your account, the top-up offers **Business till** next to *M-Pesa phone*. The prompt goes to the till's nominated phone, where the operator approves it. If you don't see the option, pay from a phone for now.

## Email

Connect email for statements, notices and welcome messages. Email proves and reaches the address; SMS is the quick, certain nudge.

## Hotspot & portal

Design the **captive portal** your customers buy on — pick from portal templates, set the look, and control the tap-to-approve device sharing, TV slots and shared-user budgets. See **[Hotspot billing](/hotspot/)**.

## PPPoE lifecycle

How your broadband book behaves:

- **Churn** — cancel accounts suspended beyond a threshold (see **[Churn & retention](/churn/)**).
- **Inactive prune** — tidy away long-disabled accounts (off by default).
- **Reminders** — SMS subscribers before their renewal falls due.
- **Invoicing** — auto-issue monthly invoices and set your invoice number prefix.

## Loyalty

Reward regular customers — customers **earn** as they pay, building repeat business. Turn it on and set how earning works.

## Message templates

Edit the wording of every **automatic notice** — welcome, renewal reminder, payment received, suspension — once, using placeholders like the customer's name and plan, so every future message sounds like you.

## Alerts

Choose which events you want to be told about, so the things that matter reach you without you watching the screen. All are off until you switch them on:

- **Router status alerts**: an SMS (or WhatsApp) when a router goes offline or comes back, to the numbers you list (or all your admins).
- **Outage compensation**: after an outage of 10 minutes or more, active broadband customers on that router get the downtime added back to their next due date.
- **Daily sales digest**: an email each morning with yesterday's takings.

## Security

- **Change your password.**
- **Two-factor authentication** — an authenticator app, required to move money. See **[Security & sign-in](/security/)**.

## Developer

**API tokens** and integration tools for building on top of WIFI.OS — see **[Developer & API](/developer-api/)**.

## AI Assistant

The built-in assistant that helps you find things and answer questions about your console.

## Next

- **[Roles & access →](/roles/)**
- **[Security & sign-in →](/security/)**
