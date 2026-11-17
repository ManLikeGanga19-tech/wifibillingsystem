# PPPoE suspend → redirect-to-pay

When a broadband client is overdue, the system moves them to the `wifios-suspended`
PPP profile and kicks their session. On reconnect they get limited access and any
web request is redirected to the pay page. Payment (C2B) auto-restores them.

## The walled garden (automatic)

Suspension is enforced by **membership of the `wifios-suspended` address-list**: the
`wifios-suspended` PPP profile drops every session it serves into it, and a suspended static IP
is added to it directly. The walled garden is what turns that membership into "no internet".

It is built and re-asserted by the platform (`MikroTikRestAdapter.ensure_suspend_enforcement`,
called on every PPPoE/static provision, hourly by `heal_router_enforcement`, and baked into the
onboarding script). Everything is tagged `wifi.os: suspend …` and kept at the TOP of each table:

| Where | Rule |
|---|---|
| PPP profile | `wifios-suspended`: `address-list=wifios-suspended rate-limit=128k/128k` |
| address-list `wifios-pay` | FQDN entries for the ISP portal host and the platform API host |
| `/ip proxy` (port 8099) | one access rule: `action=redirect` to `<portal>/suspended?router=<id>` |
| NAT dstnat | suspended DNS (udp+tcp 53) -> the router; suspended HTTP not to `wifios-pay` -> proxy |
| filter input | drop proxy port 8099 from anyone NOT suspended (never an open relay) |
| filter forward | accept suspended <-> `wifios-pay`; drop everything else from/to `wifios-suspended` |

Safeguards: an ISP-owned web proxy is left untouched (no redirect, wall still enforced); router
DNS off means DNS is let out rather than enabling a resolver; a disabled or demoted rule is
re-enabled and moved back up on the next heal. Static suspension also flushes the IP's tracked
connections, since fast-tracked flows skip the firewall.

The **enforcement reconciler** (`reconcile_router_enforcement`, every 10 min) compares router to
database: removes hotspot users whose session is no longer paid for, re-suspends drifted lines,
pulls cancelled secrets, and retries restores a payment could not push (overdue suspensions only).

- HTTPS cannot be transparently redirected; OS captive-portal detection (which uses
  an HTTP probe) pops the page, and the client can also open any http:// site.
- Residual: DNS tunnelling through the router's resolver is possible in principle at 128k.

## Static-IP allow-list (opt-in per router)

A static line has no login, so blocking known suspended IPs cannot stop someone setting an
UNUSED address on the static segment. Set **Static-IP subnets** on the router (Edit router) and
the router drops everything forwarded from those subnets unless the source is a provisioned
static client:

| Where | Rule |
|---|---|
| address-list `wifios-static-nets` | the declared subnets |
| address-list `wifios-static-ok` | every ACTIVE/SUSPENDED static client's IP (pending/cancelled excluded) |
| filter forward | `src-address-list=wifios-static-nets` -> jump `wifios-static` |
| chain `wifios-static` | `src-address-list=wifios-static-ok` -> return; everything else -> drop |

Validation refuses subnets wider than /16, overlapping the hotspot/PPPoE planes, or leaving an
existing static client outside; a client IP outside the router's subnets is refused. The lists
are re-synced on every static client change and by the 10-min reconciler. Blank = off (rules
removed).

### Device binding (ARP binding)

A static client can be **bound** to its device (`Client.static_mac`): learned from the router's
ARP table at install, or set with **Bind device** in the console (re-bind when the customer's
equipment is replaced). For a bound client:

| Where | Rule |
|---|---|
| chain `wifios-static` | `src-address=<ip> src-mac-address=<mac>` -> return (one rule per bound client, above the drop) |
| address-list `wifios-static-ok` | the bound IP is NOT listed, so the IP alone lets nothing through |
| `/ip arp` | static pin `<ip> -> <mac>` on the interface the router learned it on (comment `wifi.os: static pin`) |

So someone copying a live customer's IP from another device is dropped, and can't pull the
customer's downloads to themselves by answering ARP for it. A client that is offline when we sync
has no learned interface yet; its pin is added by the reconciler once it is seen. Unbound clients
keep the IP-only fallback (shown as "unbound" in the clients list).

Every query behind this is keyed on the router AND its operator: one ISP's clients, bindings,
subnets or portal host can never be pushed to another ISP's router (tests/test_static_binding.py,
"STRICT TENANT ISOLATION").

## Portal reachability (hotspot)

An unpaid hotspot phone must load the HTTPS portal. RouterOS has two walled gardens:
`/ip hotspot walled-garden` (plain HTTP, by host) and `/ip hotspot walled-garden ip` (everything
else, incl. HTTPS). The portal + API hosts are put in BOTH, by the onboarding script, by
`push_portal`, and hourly on every active router (`heal_router_enforcement`).

## The pay page

Portal route **`/suspended?router=<id>`** (also accepts `&account=<no>`). It calls:
- `GET /api/v1/pppoe/suspended-notice/?router=<id>[&account=<no>]` — provider +
  paybill + how-to-pay; includes the client's balance/status if the account is known
  (from the query or resolved via the router's live PPPoE session by source IP).
- `GET /api/v1/pppoe/account-lookup/?router=<id>&account=<no>` — the client types
  their account number to see their balance.

## Flow

overdue invoice → `suspend_overdue_clients` beat → `set_pppoe_enabled(False)`
(profile → wifios-suspended, session kicked) → client browses → redirected to
`/suspended` → pays paybill with account number → C2B confirmation →
`record_client_payment` settles invoice → `restore_client` (profile back to plan).
