---
title: Billing & payments
description: How money reaches you — M-Pesa STK Push and Paybill, invoices, your wallet, and payouts.
---

WIFI.OS collects money from your customers by **M-Pesa** and settles it to you. This page explains how the money flows.

## Two ways customers pay

- **STK Push** (hotspot) — the customer enters their phone on the portal and approves a prompt. Used for prepaid time bundles.
- **Paybill / C2B** (broadband) — the customer pays the shared paybill using their **account number** as the reference. That account number routes the payment to exactly your ISP and your customer.

Every payment is recorded, matched to the right customer, and reconciled — including payments that arrive late or out of order.

### When a customer types the wrong account number

M-Pesa takes the money even when the account number is mistyped. Those payments aren't lost: they go to a review queue, where WIFI.OS support matches them to the right customer (using the phone number they paid from and the closest account number) and credits them. The customer is reconnected the moment that's done.

### Payments you collect yourself

Cash, M-Pesa to your own number, or a bank transfer can be recorded against a broadband client with **⋯ → Record payment**. It settles their bill and reconnects them like any other payment. See **[PPPoE](/pppoe/#cash-and-other-payments)**.

### Money is confirmed before you can withdraw it

A payment notification is enough to get your customer online straight away, but WIFI.OS also asks the payment provider itself (M-Pesa) to confirm every payment before that money becomes withdrawable. Until then your wallet shows it as **"being confirmed"**, usually for a few minutes. If the provider says a payment never happened, it is reversed and the customer's access is cut. This is what stops a forged notification from ever becoming money anyone can withdraw.

### Built-in safeguards

- A customer is connected only after M-Pesa **confirms** the payment, and only for the amount actually paid.
- A payment that arrives while a router is offline is still credited at once; the line is restored as soon as the router is back.
- The same M-Pesa transaction can never be counted twice.

## Which paybill

By default customers pay the **WIFI.OS Paybill** and you withdraw from your wallet. If you have your own M-Pesa shortcode, you can connect it under **Settings → Payments** and money goes straight to you instead. See **[Settings → Payments](/settings/#payments)**.

## Turning payments on

Before you can collect, you verify **where we pay you** (your settlement destination — an M-Pesa number, paybill, or bank account). Until that's done, the console shows a banner listing exactly what's left. This is a one-time setup.

## Invoices (broadband)

For PPPoE subscribers, WIFI.OS issues a **monthly invoice** on each client's billing day and marks it paid when their payment settles. You can see each client's invoice history, and the dashboard rolls it up into **Outstanding** (owed now) and **Collected this month**.

## Your wallet

Money your customers pay flows into your **wallet**. The wallet page shows your balance and history. Platform fees (a small share of hotspot revenue and a per-line broadband fee) are shown transparently, so you always see gross, fees, and net.

## Payouts

When you want your money, you request a **payout** to your settlement destination. Moving money requires a second factor (an authenticator code), so a payout can never be triggered by a stray click or a stolen session.

## Past-due

If your platform fees fall behind, the console shows a clear banner explaining what's owed and how to clear it — so a restricted action is never a mystery.

## Next

- **[Active users →](/active-users/)**
