---
title: PPPoE & static lines
description: "Bill monthly fixed-line subscribers on PPPoE or a static IP: provisioning, anniversary billing, automatic suspension and device binding."
---

PPPoE is for **monthly broadband subscribers** — the home or business you run a cable or wireless link to and bill every month. WIFI.OS manages the whole life of the line: the login on the router, the monthly invoice, and cutting them off if they don't pay.

## Adding a client

Go to **PPPoE → Clients → New client** and fill in:

- **Name, phone** and where they are.
- The **plan** (their monthly package and speed).
- The **router** the line terminates on, and optionally the **tower / access point** for capacity tracking.
- Their **billing day** (1–28) — the day each month their invoice falls due.

WIFI.OS generates a globally-unique **account number** (their permanent M-Pesa reference) and PPPoE **username/password**. Click **Provision** and the login is pushed to the router — the customer can connect.

:::note[The account number is permanent]
It's the reference a customer types into M-Pesa, so it never changes — even if you move them to another router or plan. Everything else is editable.
:::

## Billing and suspension

- On each client's **billing day**, WIFI.OS issues their monthly invoice automatically (anniversary billing).
- When they pay (M-Pesa Paybill using their account number), the invoice is settled and the line stays up.
- If an invoice goes unpaid past its due date, the line is **suspended**. The customer can then reach **only the pay page**, which shows what they owe and how to pay; every other site and app is blocked. The moment they pay, service is **restored** automatically, even if they pay while their router happens to be offline (it is restored as soon as the router is back).
- You can also **Suspend** or **Restore** a line yourself from its row. A line you suspend by hand stays off until you restore it.
- A suspended customer's router can still connect, at a very low speed and only to the pay page, so they can pay. While it's connected the console shows them **online**. That's expected: they can't use the internet until they pay.

How the cut-off is enforced on the router: **[No internet without payment](/payment-enforcement/)**.

## Cash and other payments

Customer paid you in cash, to your own M-Pesa number, or by bank? Use **⋯ → Record payment** on their row. It settles their invoice and reconnects them exactly like a paybill payment, and it counts in your revenue. It isn't added to your withdrawable wallet, because that money is already in your hands.

## Changing a line

Editing a client keeps the console **and the router** in agreement:

- Change the **plan** → the new speed is pushed and the session bounced so it takes effect at once.
- Move to another **router** → the login is migrated (created on the new one before it's removed from the old), so the customer is never left with no line.

## Static-IP clients

Some customers (businesses, CCTV, servers) get a **fixed IP address** instead of a PPPoE login. They are billed, suspended and restored exactly like PPPoE clients.

1. **New client → Connection type: Static IP**, and enter their IP address.
2. Click **Provision**. WIFI.OS puts a speed limit for their plan on that IP.

### Protect the static range (recommended)

A static line has no password, so without protection anyone could set a spare IP on their own device and browse free. Close that gap once per router:

- Go to **MikroTik → Edit router** and enter **Static-IP subnets**: the address range(s) your static customers use, one per line, for example `10.7.0.0/24`.
- From then on, the router **blocks every address in those ranges that isn't one of your static customers**.

WIFI.OS refuses a range that would cut off a real customer: one that overlaps your hotspot or PPPoE network, one wider than a `/16`, or one that leaves an existing static client outside it. A new static client's IP must sit inside the router's ranges.

### Bind each line to its device

Binding ties a static customer's IP to **their own equipment** (its MAC address), so the IP works only from that device. Someone copying the customer's IP gets nothing, and can't disturb the customer's connection.

- When you **Provision** a static client, WIFI.OS binds it to the device the router sees on that IP at the time.
- To bind or re-bind later, use **⋯ → Bind device**: either **Use the device the router sees now** (the customer's equipment must be switched on), or type the MAC address.
- The clients list shows each static line as **bound** or **unbound**.

:::caution[Re-bind when equipment changes]
If a customer's router or CPE is replaced, their old binding no longer matches and they lose service. Click **Bind device → Use the device the router sees now** after the swap.
:::

## Credentials

You can view, set, or reset a client's PPPoE password from their row — useful when an installer needs it on site.

## Bringing existing customers in

Already running PPPoE on your router, or migrating from another billing system? See **[Clients → Importing](/clients/)** — you can adopt the logins already on your router, or import a spreadsheet of customers.

## Next

- **[Plans →](/plans/)**
