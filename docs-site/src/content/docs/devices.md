---
title: Routers & equipment
description: Connect your MikroTik routers so the console controls the network, and track your hardware.
---

Your **routers** are where billing meets the network. When you suspend a customer in WIFI.OS, it happens **on the router** — not just in a database — because the console is actually connected to your MikroTik. The **Equipment** screen keeps track of the rest of your hardware.

## Connecting a router

Each site needs a **MikroTik running RouterOS v7**.

1. Go to **MikroTik → add a site** and give it a name.
2. WIFI.OS shows that router's **setup script**. Open the router in Winbox → **New Terminal**, paste the whole script, and press Enter.
3. The router configures itself and appears as **Online** within a minute.

The script sets up everything WIFI.OS needs, and is safe to run again:

- A **hotspot** network and a **PPPoE** network on separate VLANs, isolated from each other and from your management network.
- The **pay-page wall** that suspended customers are held behind, and access to **your payment page** for customers who haven't paid yet.
- A least-privilege login for WIFI.OS (never your admin password).
- A secure **WireGuard tunnel** back to WIFI.OS. The router dials out, so it works **behind CGNAT or without a public IP**, and router management is locked to that tunnel.

Lost the script? Use the script button on the router's row to show it again.

## MikroTik routers

Once connected, the console provisions and controls each router directly:

- **Provision a customer** — create their hotspot or PPPoE access on the router in one click.
- **Suspend and restore** — cut off a non-paying customer for real, and bring them straight back when they pay.
- **Stay in sync** — what the console shows and what the router is doing are kept aligned, so there's no drift between your billing and your network.

Give a router a location and it appears on the **[map](/map/)**, coloured by status, so you can see your devices in the field.

### Router settings

**Edit router** lets you set:

- **WAN uplink (Mbps)**: the site's internet capacity. WIFI.OS compares it with the speed you've sold on that router and warns you when the site is oversold.
- **Fair-share uplink**: shares the line fairly when it's full. See below.
- **Static-IP subnets**: the ranges your static-IP customers use, so nobody can take a spare address for free. See **[Static-IP clients](/pppoe/#static-ip-clients)**.
- The site's **location** on the map.

### Fair-share uplink

When everyone on a site is online at once, they can ask for more speed than the line has. Without fair-share, your internet provider's equipment decides who loses out, and every customer lags.

With **Fair-share uplink** on, the router caps all your customers together just below your line speed (93% of it, so 27.9 Mbps on a 30 Mbps line) and shares that fairly between them. When the line is full, customers slow down a little instead of losing packets, and pages keep loading.

To turn it on:

1. Go to **Devices → MikroTik**.
2. Click the pencil (**Edit router**) on the router's row.
3. Fill in **WAN uplink (Mbps)**. The switch stays greyed out until you do, because the cap is worked out from it.
4. Tick **Fair-share uplink** and save.

Good to know:

- It's off for every router until you turn it on.
- Each customer's plan speed still applies. Fair-share only decides who gets what when the line is full.
- Customers already online join the shared cap the next time they reconnect.
- If you change the uplink speed, the cap follows it.
- WIFI.OS checks the router every hour and puts the setting back if someone changes it on the router.
- **Diagnose** shows whether fair-share is on and in place, and suggests turning it on when a site is oversold.

Fair-share can't create speed you don't have. If a site is busy most of the day, it needs a faster line.

### Customers say it's slow?

Click **Diagnose** on the router's row. It checks the router's CPU and memory, live throughput on each port, how much speed is sold against the uplink, and the PPPoE **MSS clamp** (the usual cause of "some sites half-load"), then names the likely cause. A missing clamp can be put back with **Restore now**, and WIFI.OS also re-checks it automatically.

### When a router goes down

WIFI.OS watches every router. Turn on **Settings → Alerts** to get an SMS or WhatsApp when one goes offline or comes back, and, if you want, automatic **outage compensation**: active broadband customers on that router get the downtime added back to their next due date.

### Keeping credentials safe

Router credentials are stored encrypted and never shown back in plain text. The connection to your router is a management concern, handled carefully — see the security model in **[Security & sign-in](/security/)**.

## Equipment

The **Equipment** screen is your hardware inventory — radios, ONTs, antennas, cabling — so you know what you own, what's deployed, and what's in stock. Track equipment against sites and customers so a fault or an upgrade starts from an accurate picture of what's actually installed.

### What your equipment is worth

Give an item its **Cost (KSh)**, **Bought on** date and **Working life (months)**. Leave the working life blank to use a sensible default for the type (for example 36 months for a router, 48 for an antenna). The list then shows **Worth now**: what the item is still worth after spreading its cost evenly over its working life.

Mark an item faulty or retired and whatever value it had left is written off that month. Put it back into service and it carries on as before. These figures feed **[Profit & Loss](/profit-loss/)**, so a new tower's radios show up as a monthly cost rather than one huge loss in the month you bought them.

## Next

- The wireless network these serve — **[Network (towers & sectors)](/network/)**
- The fibre network — **[Fibre plant & routing](/fibre-plant/)**
