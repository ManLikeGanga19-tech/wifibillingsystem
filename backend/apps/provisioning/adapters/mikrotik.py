"""RouterOS v7 REST API adapter.

Uses /ip/hotspot/user for credentials and /ip/hotspot/active for live sessions.
limit-uptime is set on the hotspot user so the router enforces cutoff even if
this server is unreachable at expiry time (belt and braces with expire_sessions). NOTE that
limit-uptime counts ONLINE time only, not wall-clock time — the wall-clock expiry is enforced
by expire_sessions plus the enforcement reconciler (provisioning.enforcement), which removes
any of our hotspot users whose session is no longer paid for.
"""

import ipaddress
import logging

import httpx

from .base import (
    ActiveSession,
    DeviceInfo,
    HostEntry,
    HotspotUser,
    InterfaceRate,
    PppoeSecret,
    ProvisioningAdapter,
    ProvisioningAuthError,
    ProvisioningError,
    ProvisionResult,
    SpeedDiagnostics,
)


def _safe_json(resp) -> dict:
    """RouterOS command endpoints sometimes answer 200 with an empty body."""
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {"result": body}

# PPPoE profile a suspended (overdue) client is moved onto. The router should have
# this profile firewalled to a walled garden that redirects http to a pay page.
SUSPENDED_PROFILE = "wifios-suspended"

# Static clients have no login, so suspension works by IP: their address goes into this
# firewall address-list, which the ISP firewalls to the same walled-garden pay page (a
# one-time setup, exactly like the suspended PPPoE profile). Membership is all WIFI.OS touches.
SUSPENDED_ADDRESS_LIST = "wifios-suspended"

#: Marks our MSS-clamp rule so ensure_pppoe_mss_clamp is idempotent (never double-adds it).
MSS_CLAMP_COMMENT = "wifi.os: pppoe mss clamp"

# --- The suspended walled garden -------------------------------------------------------
# Membership of SUSPENDED_ADDRESS_LIST is what a suspension IS on the router: the suspended
# PPP profile drops every session it serves into it, and a suspended static IP is put in it
# directly. These rules are what make that membership mean "no internet": a suspended address
# reaches ONLY the pay hosts, its DNS is answered by the router, and plain-HTTP browsing lands
# on the pay page. Without them the list is a label and the customer keeps browsing.
#: Every rule/entry we own for the walled garden starts with this comment.
SUSPEND_TAG = "wifi.os: suspend"
#: The hosts a suspended customer may still reach — the ISP's portal and the platform API.
#: FQDN entries; RouterOS resolves them and keeps the resolved IPs fresh itself.
PAY_ADDRESS_LIST = "wifios-pay"
#: The router's web-proxy port that turns any HTTP request into a redirect to the pay page.
#: Only used when the ISP isn't already running the proxy for something of their own.
SUSPEND_PROXY_PORT = "8099"
#: The bandwidth a suspended PPPoE line keeps — enough to load the pay page, not to live on.
SUSPENDED_RATE = "128k/128k"

# --- The static-IP allow-list -----------------------------------------------------------
# A static line has no login: the router serves any packet from its subnet. Blocking known
# suspended IPs (the deny-list above) cannot stop someone configuring an UNUSED address on
# the segment and browsing free and unshaped. So when an ISP declares a router's static
# subnets, everything from those subnets is dropped unless the source is a provisioned
# client's IP.
STATIC_TAG = "wifi.os: static"
STATIC_NETS_LIST = "wifios-static-nets"
STATIC_OK_LIST = "wifios-static-ok"
STATIC_CHAIN = "wifios-static"
#: Every enforcement rule we own, whatever its group. Our rules sit above all of these.
ENFORCE_TAGS = (SUSPEND_TAG, STATIC_TAG)

#: Comment on the walled-garden entries that let an unpaid phone reach the portal.
PORTAL_WG_COMMENT = "wifi.os portal"


FAIR_SHARE_COMMENT = "wifi.os: fair-share uplink"


def _pool_networks(ranges: str) -> list:
    """A RouterOS pool's ranges ('10.6.0.10-10.6.0.254,10.7.0.0/24') as covering networks."""
    nets = []
    for part in (ranges or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                lo, hi = (ipaddress.ip_address(x.strip()) for x in part.split("-", 1))
                nets.extend(ipaddress.summarize_address_range(lo, hi))
            else:
                nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            continue
    return nets


def _parent_unset_or_ours(value) -> bool:
    """May WIFI.OS (re)point this profile/queue's parent? Only if the ISP has not chosen
    their own parent — we never take over a queue tree someone built by hand."""
    return (value or "none") in ("none", "", "wifios-uplink")


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

logger = logging.getLogger(__name__)


def _ros_duration(seconds: int) -> str:
    """3900 -> '1h5m0s' (RouterOS time format)."""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m}m{s}s"


class MikroTikRestAdapter(ProvisioningAdapter):
    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.router.rest_base_url,
            auth=(self.router.username, self.router.password or ""),
            verify=self.router.verify_tls,
            timeout=15,
        )

    def _find_user_id(self, client: httpx.Client, username: str) -> str | None:
        resp = client.get("/ip/hotspot/user", params={"name": username})
        resp.raise_for_status()
        users = resp.json()
        return users[0][".id"] if users else None

    def ensure_hotspot_profile(self, plan) -> ProvisionResult:
        """Upsert the /ip/hotspot/user/profile carrying the plan's speed + device allowance.

        rate-limit and shared-users are PROFILE properties in RouterOS, not user ones — so
        this is where they belong. PATCH an existing profile (preserving whatever else the
        ISP set on it) or create it; the hotspot user then just names this profile.
        """
        payload = {
            "name": plan.mikrotik_profile,
            "rate-limit": plan.rate_limit,
            # Devices that may share ONE account at once: the paying phone plus the
            # laptops/TV added via tap-to-approve.
            "shared-users": str(plan.device_allowance),
        }
        try:
            with self._client() as client:
                self._attach_parent(client, payload, "parent-queue")
                existing = self._find_id(
                    client, "/ip/hotspot/user/profile", name=plan.mikrotik_profile
                )
                if existing:
                    resp = client.patch(f"/ip/hotspot/user/profile/{existing}", json=payload)
                else:
                    resp = client.put("/ip/hotspot/user/profile", json=payload)
                resp.raise_for_status()
                return ProvisionResult(ok=True, message="profile ensured", raw=_safe_json(resp))
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"ensure_hotspot_profile failed on {self.router}: {exc}"
            ) from exc

    def activate_user(self, session) -> ProvisionResult:
        plan = session.plan
        # Speed + device allowance live on the profile (RouterOS rejects them on the user),
        # so make sure the plan's profile carries them before we point the user at it.
        self.ensure_hotspot_profile(plan)
        payload = {
            "name": session.hotspot_username,
            "password": session.hotspot_password,
            "profile": plan.mikrotik_profile,
            "limit-uptime": _ros_duration(plan.duration_seconds),
            "comment": f"wifi.os session #{session.pk}",
        }
        if plan.data_cap_mb:
            payload["limit-bytes-total"] = str(plan.data_cap_mb * 1024 * 1024)
        try:
            with self._client() as client:
                existing = self._find_user_id(client, session.hotspot_username)
                if existing:
                    resp = client.patch(f"/ip/hotspot/user/{existing}", json=payload)
                else:
                    resp = client.put("/ip/hotspot/user", json=payload)
                resp.raise_for_status()
                return ProvisionResult(ok=True, message="activated", raw=_safe_json(resp))
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"activate_user failed on {self.router}: {exc}") from exc

    def suspend_user(self, session) -> ProvisionResult:
        return self.remove_hotspot_user(session.hotspot_username)

    def remove_hotspot_user(self, username: str) -> ProvisionResult:
        try:
            with self._client() as client:
                # Kick the live session(s) first, then remove the credentials
                resp = client.get("/ip/hotspot/active", params={"user": username})
                resp.raise_for_status()
                for active in resp.json():
                    client.delete(f"/ip/hotspot/active/{active['.id']}").raise_for_status()
                user_id = self._find_user_id(client, username)
                if user_id:
                    client.delete(f"/ip/hotspot/user/{user_id}").raise_for_status()
                return ProvisionResult(ok=True, message="suspended")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"suspend_user failed on {self.router}: {exc}") from exc

    def list_hotspot_users(self) -> list[HotspotUser]:
        try:
            with self._client() as client:
                resp = client.get("/ip/hotspot/user", params={".proplist": "name,comment"})
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"list_hotspot_users failed on {self.router}: {exc}") from exc
        return [
            HotspotUser(username=row.get("name", ""), comment=row.get("comment", ""))
            for row in resp.json()
            if row.get("name")
        ]

    def get_active_sessions(self) -> list[ActiveSession]:
        try:
            with self._client() as client:
                resp = client.get("/ip/hotspot/active")
                resp.raise_for_status()
                return [
                    ActiveSession(
                        username=a.get("user", ""),
                        mac_address=a.get("mac-address", ""),
                        ip_address=a.get("address", ""),
                        uptime=a.get("uptime", ""),
                        bytes_in=_to_int(a.get("bytes-in")),
                        bytes_out=_to_int(a.get("bytes-out")),
                    )
                    for a in resp.json()
                ]
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"get_active_sessions failed on {self.router}: {exc}") from exc

    def test_connection(self) -> bool:
        """True if reachable and authenticated. Raises ProvisioningAuthError when
        the router answers but rejects our credentials (wiped API user), so callers
        can distinguish 'offline' from 'needs re-onboarding'."""
        try:
            with self._client() as client:
                resp = client.get("/system/resource")
        except httpx.HTTPError:
            return False  # unreachable / offline — config is presumably intact
        if resp.status_code in (401, 403):
            raise ProvisioningAuthError(
                f"{self.router} rejected our API credentials (status {resp.status_code})"
            )
        return resp.status_code == 200

    # -- Multi-device sharing (tap-to-approve) ----------------------------
    def list_hosts(self) -> list[HostEntry]:
        """Devices the router currently sees on the hotspot LAN, named from DHCP leases.

        /ip/hotspot/host is the live table; a host is `authorized` once it has an
        associated hotspot user (it belongs to a paid session already). We join DHCP
        leases by MAC purely for a friendly name to show the customer.
        """
        try:
            with self._client() as client:
                resp = client.get("/ip/hotspot/host")
                resp.raise_for_status()
                hosts = resp.json()
                leases = client.get("/ip/dhcp-server/lease").json()
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"list_hosts failed on {self.router}: {exc}") from exc

        names = {
            (lease.get("mac-address") or "").upper(): lease.get("host-name", "")
            for lease in leases
        }
        out = []
        for h in hosts:
            mac = (h.get("mac-address") or "").upper()
            if not mac:
                continue
            out.append(
                HostEntry(
                    mac_address=mac,
                    ip_address=h.get("address", ""),
                    hostname=h.get("host-name") or names.get(mac, ""),
                    # A host tied to a user, or explicitly bypassed, is already "on".
                    authorized=bool(h.get("authorized") == "true" or h.get("bypassed") == "true"),
                )
            )
        return out

    def login_device(self, *, username, password, mac, ip="") -> ProvisionResult:
        """Log a MAC into the hotspot as `username`, so it joins that account's shared
        session. Uses the RouterOS hotspot login command.

        NOTE: the exact REST shape of the login command is validated against real hardware
        in the pilot (see docs); the call is isolated here so only this method changes if
        RouterOS wants a different field set.
        """
        payload = {"user": username, "password": password, "mac-address": mac.upper()}
        if ip:
            payload["ip"] = ip
        try:
            with self._client() as client:
                resp = client.post("/ip/hotspot/active/login", json=payload)
                # Idempotent: if the device is already authenticated, that IS the goal — the
                # router answers 400 "... is already logged in", which is a success for us, not
                # a failure to surface.
                if resp.status_code == 400 and "already logged in" in resp.text.lower():
                    return ProvisionResult(ok=True, message="already online")
                resp.raise_for_status()
                return ProvisionResult(ok=True, message="device logged in", raw=_safe_json(resp))
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"login_device failed on {self.router}: {exc}") from exc

    def logout_device(self, mac) -> ProvisionResult:
        """Drop just this MAC's live session, leaving the account's other devices online."""
        mac = mac.upper()
        try:
            with self._client() as client:
                resp = client.get("/ip/hotspot/active", params={"mac-address": mac})
                resp.raise_for_status()
                for active in resp.json():
                    client.delete(f"/ip/hotspot/active/{active['.id']}").raise_for_status()
                return ProvisionResult(ok=True, message="device logged out")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"logout_device failed on {self.router}: {exc}") from exc

    # -- PPPoE ------------------------------------------------------------
    def _find_id(self, client_http, path: str, **params) -> str | None:
        resp = client_http.get(path, params=params)
        resp.raise_for_status()
        rows = resp.json()
        return rows[0][".id"] if rows else None

    def _pppoe_addressing(self, client_http) -> dict:
        """The local-address (gateway) + remote-address (pool) a plan profile must carry.

        A PPP secret is authenticated against its OWN profile, and if that profile has no
        addressing the client comes up with no IP — authenticated but dead. Plan profiles
        the platform creates therefore have to carry addressing too. We READ it from the
        PPPoE server's default profile rather than hard-coding a pool, so this honours
        whatever the ISP set up and works unchanged on any router. Empty if the ISP uses a
        bridged/other scheme with no pool — we never invent one.
        """
        servers = client_http.get("/ppp/profile", params={"name": "pppoe-default"}).json()
        # Prefer the pppoe-server's declared default profile; fall back to `pppoe-default`.
        try:
            srv = client_http.get("/interface/pppoe-server/server").json()
            dp = srv[0].get("default-profile") if srv else None
            if dp:
                servers = client_http.get("/ppp/profile", params={"name": dp}).json()
        except (httpx.HTTPError, IndexError, KeyError):
            pass
        if not servers:
            return {}
        p = servers[0]
        return {
            k: p[k]
            for k in ("local-address", "remote-address")
            if p.get(k)
        }

    def ensure_pppoe_profile(self, plan) -> ProvisionResult:
        payload = {
            "name": plan.mikrotik_profile,
            "rate-limit": plan.rate_limit,
            "only-one": "yes",
        }
        try:
            with self._client() as c:
                # Carry the same pool + gateway the ISP's PPPoE server hands out, or an
                # authenticated client on this plan would get no IP.
                payload.update(self._pppoe_addressing(c))
                self._attach_parent(c, payload, "parent-queue")
                existing = self._find_id(c, "/ppp/profile", name=plan.mikrotik_profile)
                if existing:
                    c.patch(f"/ppp/profile/{existing}", json=payload).raise_for_status()
                else:
                    c.put("/ppp/profile", json=payload).raise_for_status()
            return ProvisionResult(ok=True, message="profile ensured")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"ensure_pppoe_profile failed on {self.router}: {exc}") from exc

    def create_pppoe_user(self, client) -> ProvisionResult:
        payload = {
            "name": client.pppoe_username,
            "password": client.pppoe_password,
            "service": "pppoe",
            "profile": client.plan.mikrotik_profile,
            "comment": f"wifi.os {client.account_number}",
        }
        if client.static_ip:
            payload["remote-address"] = client.static_ip
        try:
            with self._client() as c:
                existing = self._find_id(c, "/ppp/secret", name=client.pppoe_username)
                if existing:
                    c.patch(f"/ppp/secret/{existing}", json=payload).raise_for_status()
                else:
                    c.put("/ppp/secret", json=payload).raise_for_status()
            return ProvisionResult(ok=True, message="secret created")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"create_pppoe_user failed on {self.router}: {exc}") from exc

    def set_pppoe_enabled(self, client, enabled: bool) -> ProvisionResult:
        """Suspend = move to the suspended profile + kick the live session.
        Restore = move back to the plan profile."""
        profile = client.plan.mikrotik_profile if enabled else SUSPENDED_PROFILE
        try:
            with self._client() as c:
                sid = self._find_id(c, "/ppp/secret", name=client.pppoe_username)
                if sid:
                    c.patch(f"/ppp/secret/{sid}", json={"profile": profile}).raise_for_status()
                if not enabled:
                    aid = self._find_id(c, "/ppp/active", name=client.pppoe_username)
                    if aid:
                        c.delete(f"/ppp/active/{aid}").raise_for_status()
            return ProvisionResult(ok=True, message="enabled" if enabled else "suspended")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"set_pppoe_enabled failed on {self.router}: {exc}") from exc

    def remove_pppoe_user(self, client) -> ProvisionResult:
        try:
            with self._client() as c:
                aid = self._find_id(c, "/ppp/active", name=client.pppoe_username)
                if aid:
                    c.delete(f"/ppp/active/{aid}").raise_for_status()
                sid = self._find_id(c, "/ppp/secret", name=client.pppoe_username)
                if sid:
                    c.delete(f"/ppp/secret/{sid}").raise_for_status()
            return ProvisionResult(ok=True, message="removed")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"remove_pppoe_user failed on {self.router}: {exc}") from exc

    # -- Fair-share uplink ---------------------------------------------------
    def _attach_parent(self, c: httpx.Client, payload: dict, key: str) -> None:
        """Point a profile/queue being written at the fair-share parent when it is on. The
        parent is ensured FIRST: RouterOS rejects a parent that does not exist, and a missing
        parent must never block provisioning a customer. Off: leave the key out entirely, so
        an ISP's own parent setting is never cleared by an ordinary plan push."""
        if not self.router.fair_share_active:
            return
        self._ensure_parent_queue(c)
        payload[key] = self.router.FAIR_SHARE_QUEUE

    def _customer_targets(self, c: httpx.Client) -> str:
        """Every customer address range behind this router: its IP pools (PPPoE + hotspot)
        plus the declared static subnets — all of them share the one WAN line."""
        nets = []
        for pool in c.get("/ip/pool").json():
            nets.extend(_pool_networks(pool.get("ranges", "")))
        nets.extend(self.router.static_networks)
        v4 = [n for n in nets if n.version == 4]
        return ",".join(str(n) for n in ipaddress.collapse_addresses(v4))

    def _ensure_parent_queue(self, c: httpx.Client) -> None:
        name = self.router.FAIR_SHARE_QUEUE
        kbps = self.router.fair_share_limit_kbps
        targets = self._customer_targets(c)
        if not targets:
            raise ProvisioningError(
                f"fair share on {self.router}: no IP pools or static subnets to queue"
            )
        payload = {
            "name": name,
            "target": targets,
            "max-limit": f"{kbps}k/{kbps}k",
            "comment": f"{FAIR_SHARE_COMMENT} ({self.router.uplink_mbps} Mbps line)",
        }
        existing = self._find_id(c, "/queue/simple", name=name)
        if existing:
            c.patch(f"/queue/simple/{existing}", json=payload).raise_for_status()
        else:
            c.put("/queue/simple", json=payload).raise_for_status()

    def ensure_fair_share(self) -> ProvisionResult:
        """Reconcile the router with router.fair_share_active (idempotent; hourly heal re-runs
        it). ON: ensure the parent, then hang every rate-limited PPPoE/hotspot profile and every
        WIFI.OS static queue under it. OFF: detach our children, then remove the parent.
        Customers already online keep their old queue until they reconnect."""
        name = self.router.FAIR_SHARE_QUEUE
        on = self.router.fair_share_active
        attached = 0
        try:
            with self._client() as c:
                if on:
                    self._ensure_parent_queue(c)
                want = name if on else "none"
                for path in ("/ppp/profile", "/ip/hotspot/user/profile"):
                    for p in c.get(path).json():
                        current = p.get("parent-queue") or "none"
                        if not p.get("rate-limit") or not _parent_unset_or_ours(current):
                            continue
                        if current != want:
                            c.patch(f"{path}/{p['.id']}", json={"parent-queue": want}
                                    ).raise_for_status()
                        attached += 1
                for q in c.get("/queue/simple").json():
                    qname = q.get("name", "")
                    if (str(q.get("dynamic", "false")) == "true" or qname == name
                            or not qname.startswith("wifios-")):
                        continue
                    current = q.get("parent") or "none"
                    if _parent_unset_or_ours(current) and current != want:
                        c.patch(f"/queue/simple/{q['.id']}", json={"parent": want}
                                ).raise_for_status()
                if not on:
                    existing = self._find_id(c, "/queue/simple", name=name)
                    if existing:
                        c.delete(f"/queue/simple/{existing}").raise_for_status()
            state = "on" if on else "off"
            return ProvisionResult(ok=True, message=f"fair share {state} ({attached} profiles)")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"ensure_fair_share failed on {self.router}: {exc}") from exc

    # -- Static IP -----------------------------------------------------------
    def _static_queue_name(self, client) -> str:
        return f"wifios-{client.account_number}"

    def ensure_static_queue(self, client) -> ProvisionResult:
        """The /queue/simple that enforces this static client's plan speed on their fixed IP.
        Idempotent: patched if it exists, created if not."""
        name = self._static_queue_name(client)
        payload = {
            "name": name,
            "target": f"{client.static_ip}/32",
            "max-limit": f"{client.plan.upload_kbps}k/{client.plan.download_kbps}k",
            "comment": f"wifi.os {client.account_number}",
        }
        try:
            with self._client() as c:
                self._attach_parent(c, payload, "parent")
                existing = self._find_id(c, "/queue/simple", name=name)
                if existing:
                    c.patch(f"/queue/simple/{existing}", json=payload).raise_for_status()
                else:
                    c.put("/queue/simple", json=payload).raise_for_status()
            return ProvisionResult(ok=True, message="static queue ensured")
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"ensure_static_queue failed on {self.router}: {exc}"
            ) from exc

    def set_static_enabled(self, client, enabled: bool) -> ProvisionResult:
        """Suspend = put the IP in the suspended address-list (walled garden). Restore =
        take it out. The queue is left in place either way."""
        try:
            with self._client() as c:
                existing = self._find_id(
                    c, "/ip/firewall/address-list",
                    list=SUSPENDED_ADDRESS_LIST, address=client.static_ip,
                )
                if enabled and existing:
                    c.delete(f"/ip/firewall/address-list/{existing}").raise_for_status()
                elif not enabled and not existing:
                    c.put(
                        "/ip/firewall/address-list",
                        json={
                            "list": SUSPENDED_ADDRESS_LIST,
                            "address": client.static_ip,
                            "comment": f"wifi.os {client.account_number}",
                        },
                    ).raise_for_status()
                    # A static line has no session to kick. Its OPEN connections were accepted
                    # (and usually fast-tracked) before it was suspended, and fast-tracked
                    # packets skip the firewall — so a download started a minute ago would run
                    # on. Cutting its tracked connections forces every flow back through the
                    # walled garden. Only on the transition, so a reconciler re-asserting an
                    # existing suspension stays a single cheap read.
                    self._flush_connections(c, client.static_ip)
            return ProvisionResult(ok=True, message="enabled" if enabled else "suspended")
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"set_static_enabled failed on {self.router}: {exc}"
            ) from exc

    def _flush_connections(self, c, ip: str) -> None:
        """Remove every tracked connection to/from `ip`. Best-effort: the address-list entry
        is the suspension; this only stops flows that were already open from outliving it."""
        if not ip:
            return
        try:
            resp = c.get(
                "/ip/firewall/connection",
                params={".proplist": ".id,src-address,dst-address"},
                timeout=30,
            )
            resp.raise_for_status()
            for row in resp.json():
                ends = (row.get("src-address", ""), row.get("dst-address", ""))
                if any(e == ip or e.startswith(f"{ip}:") for e in ends):
                    # 404 = it closed on its own between the read and the delete; fine.
                    r = c.delete(f"/ip/firewall/connection/{row['.id']}")
                    if r.status_code not in (200, 204, 404):
                        r.raise_for_status()
        except httpx.HTTPError:
            logger.warning("Could not flush open connections for %s on %s", ip, self.router)

    # -- The suspended walled garden ----------------------------------------------------
    def _ensure_tagged_rules(
        self, c, path: str, rules: list[dict], tag: str = SUSPEND_TAG
    ) -> int:
        """Make `rules` (each keyed by a unique comment starting with `tag`) exist, IN THIS
        ORDER, at the TOP of `path`, above every rule we don't own.

        Idempotent: an existing rule is re-asserted in place (an ISP hand-edit is undone, and a
        disabled rule re-enabled), a missing one is inserted exactly where it belongs, and one
        that is out of place is moved back. Order matters twice over: a drop rule sitting
        under the ISP's "accept established" enforces nothing, and inside our own chain a
        per-client "return" placed AFTER the "drop unknown" would never be reached. Rules of
        ours that are no longer wanted are removed. Returns how many rules were added."""
        resp = c.get(path, params={".proplist": ".id,comment,dynamic"})
        resp.raise_for_status()
        rows = resp.json()
        order = [r[".id"] for r in rows]  # local mirror of the table's order
        ours = {
            r.get("comment"): r[".id"]
            for r in rows
            if (r.get("comment") or "").startswith(tag)
        }
        # The first rule that is not ANY of our enforcement groups and not dynamic (the
        # hotspot's dynamic rules can't be a placement anchor). Everything of ours sits above.
        anchor = next(
            (
                r[".id"]
                for r in rows
                if r.get("dynamic") != "true"
                and not (r.get("comment") or "").startswith(ENFORCE_TAGS)
            ),
            None,
        )

        def place(rid, before):
            order.remove(rid) if rid in order else None
            order.insert(order.index(before) if before in order else len(order), rid)

        # Walk the wanted rules BACKWARDS: each one must sit directly above its successor
        # (the last one above the anchor), which fixes both "above the ISP" and our own order.
        added = 0
        successor = anchor
        for rule in reversed(rules):
            rid = ours.get(rule["comment"])
            if rid:
                # Re-assert, including re-enabling it: a disabled drop rule enforces nothing.
                c.patch(f"{path}/{rid}", json={**rule, "disabled": "false"}).raise_for_status()
                misplaced = successor is not None and (
                    order.index(rid) > order.index(successor)
                    or (order.index(successor) - order.index(rid) != 1
                        and successor in ours.values())
                )
                if misplaced:
                    c.post(
                        f"{path}/move", json={"numbers": rid, "destination": successor}
                    ).raise_for_status()
                    place(rid, successor)
            else:
                body = dict(rule)
                if successor is not None:
                    body["place-before"] = successor
                created = c.put(path, json=body)
                created.raise_for_status()
                rid = _safe_json(created).get(".id")
                added += 1
                if rid:
                    place(rid, successor)
            if rid:
                successor = rid
        wanted = {r["comment"] for r in rules}
        for comment, rid in ours.items():
            if comment not in wanted:
                c.delete(f"{path}/{rid}").raise_for_status()
        return added

    def ensure_suspend_enforcement(self, *, pay_hosts, redirect_url) -> ProvisionResult:
        """Build (or repair) the walled garden that makes a suspension real on this router.

        Router-wide and idempotent, keyed on SUSPEND_TAG comments, so it is safe to run on
        every provision and on a schedule. It never touches hotspot or active customers: every
        rule matches only addresses in the suspended list."""
        susp, pay = SUSPENDED_ADDRESS_LIST, PAY_ADDRESS_LIST
        notes: list[str] = []
        try:
            with self._client() as c:
                # 1. The suspended PPP profile drops each session it serves into the list.
                fields = {"address-list": susp, "rate-limit": SUSPENDED_RATE}
                pid = self._find_id(c, "/ppp/profile", name=SUSPENDED_PROFILE)
                if pid:
                    c.patch(f"/ppp/profile/{pid}", json=fields).raise_for_status()
                else:
                    c.put(
                        "/ppp/profile",
                        json={"name": SUSPENDED_PROFILE, **self._pppoe_addressing(c), **fields},
                    ).raise_for_status()

                # 2. The pay hosts, as FQDN address-list entries (the router resolves them).
                resp = c.get("/ip/firewall/address-list", params={"list": pay})
                resp.raise_for_status()
                have = {
                    r.get("address")
                    for r in resp.json()
                    if r.get("list") == pay and r.get("dynamic") != "true"
                }
                for host in pay_hosts:
                    if host and host not in have:
                        c.put(
                            "/ip/firewall/address-list",
                            json={"list": pay, "address": host, "comment": f"{SUSPEND_TAG} pay"},
                        ).raise_for_status()

                # 3. DNS. If the router answers DNS, a suspended client's lookups are pinned to
                #    it — no forwarding to outside resolvers. If the ISP has the router's
                #    resolver off we must not switch it on (that can open a public resolver),
                #    so DNS is let out instead and the gap is reported.
                dns = _safe_json(c.get("/ip/dns"))
                router_dns = str(dns.get("allow-remote-requests", "")).lower() == "true"
                if not router_dns:
                    notes.append(
                        "router DNS is off: suspended clients use outside DNS (enable "
                        "/ip dns allow-remote-requests behind an input firewall to pin it)"
                    )

                # 4. The HTTP redirect, via the router's web proxy — only if the proxy is free
                #    or already ours. An ISP running their own proxy keeps it untouched; their
                #    suspended customers are still cut off, just without the redirect.
                proxy = _safe_json(c.get("/ip/proxy"))
                proxy_ours = (
                    str(proxy.get("enabled", "")).lower() != "true"
                    or str(proxy.get("port", "")) == SUSPEND_PROXY_PORT
                )
                if proxy_ours:
                    c.post(
                        "/ip/proxy/set", json={"enabled": "yes", "port": SUSPEND_PROXY_PORT}
                    ).raise_for_status()
                    self._ensure_tagged_rules(
                        c,
                        "/ip/proxy/access",
                        [
                            {
                                "action": "redirect",
                                "action-data": redirect_url,
                                "comment": f"{SUSPEND_TAG} redirect",
                            }
                        ],
                    )
                else:
                    notes.append("web proxy is in use by the ISP: no pay-page redirect")

                nat = []
                if router_dns:
                    nat += [
                        {
                            "chain": "dstnat", "src-address-list": susp, "protocol": proto,
                            "dst-port": "53", "action": "redirect", "to-ports": "53",
                            "comment": f"{SUSPEND_TAG} dns {proto}",
                        }
                        for proto in ("udp", "tcp")
                    ]
                if proxy_ours:
                    nat.append(
                        {
                            "chain": "dstnat", "src-address-list": susp,
                            "dst-address-list": f"!{pay}", "protocol": "tcp", "dst-port": "80",
                            "action": "redirect", "to-ports": SUSPEND_PROXY_PORT,
                            "comment": f"{SUSPEND_TAG} http",
                        }
                    )
                self._ensure_tagged_rules(c, "/ip/firewall/nat", nat)

                # 5. The wall itself. Pay hosts in, everything else out — in BOTH directions,
                #    so a flow opened before the suspension cannot keep receiving either.
                filt = []
                if proxy_ours:
                    # The proxy must never be an open relay: only suspended clients may use it.
                    filt.append(
                        {
                            "chain": "input", "protocol": "tcp", "dst-port": SUSPEND_PROXY_PORT,
                            "src-address-list": f"!{susp}", "action": "drop",
                            "comment": f"{SUSPEND_TAG} proxy guard",
                        }
                    )
                filt += [
                    {
                        "chain": "forward", "src-address-list": susp, "dst-address-list": pay,
                        "action": "accept", "comment": f"{SUSPEND_TAG} allow pay",
                    },
                    {
                        "chain": "forward", "src-address-list": pay, "dst-address-list": susp,
                        "action": "accept", "comment": f"{SUSPEND_TAG} allow pay return",
                    },
                ]
                if not router_dns:
                    filt += [
                        {
                            "chain": "forward", "src-address-list": susp, "protocol": proto,
                            "dst-port": "53", "action": "accept",
                            "comment": f"{SUSPEND_TAG} allow dns {proto}",
                        }
                        for proto in ("udp", "tcp")
                    ]
                filt += [
                    {
                        "chain": "forward", "src-address-list": susp, "action": "drop",
                        "comment": f"{SUSPEND_TAG} drop out",
                    },
                    {
                        "chain": "forward", "dst-address-list": susp, "action": "drop",
                        "comment": f"{SUSPEND_TAG} drop in",
                    },
                ]
                self._ensure_tagged_rules(c, "/ip/firewall/filter", filt)
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"ensure_suspend_enforcement failed on {self.router}: {exc}"
            ) from exc
        return ProvisionResult(
            ok=True, message="; ".join(notes) or "walled garden enforced", raw={"notes": notes}
        )

    def _sync_address_list(self, c, name: str, wanted: list[str], comment: str) -> None:
        """Make the static (non-dynamic) entries of address-list `name` exactly `wanted`."""
        resp = c.get("/ip/firewall/address-list", params={"list": name})
        resp.raise_for_status()
        have = {
            r.get("address"): r[".id"]
            for r in resp.json()
            if r.get("list") == name and r.get("dynamic") != "true"
        }
        for addr in wanted:
            if addr not in have:
                c.put(
                    "/ip/firewall/address-list",
                    json={"list": name, "address": addr, "comment": comment},
                ).raise_for_status()
        for addr, rid in have.items():
            if addr not in wanted:
                c.delete(f"/ip/firewall/address-list/{rid}").raise_for_status()

    def ensure_static_allowlist(
        self, *, subnets, allowed_ips, bindings=()
    ) -> ProvisionResult:
        """Only provisioned static clients may use the router's static subnets, and a client
        with a bound device only FROM that device.

        `subnets` empty = the ISP hasn't declared them: the allow-list is switched OFF (our
        rules, lists and ARP pins removed), never guessed. Otherwise anything forwarded FROM
        those subnets is dropped unless:
          * it matches a binding: source IP AND source MAC of a bound client (`bindings`,
            (ip, mac) pairs) — copying a bound client's IP from another device gets nothing;
          * or its source is an UNBOUND client's IP (`allowed_ips`), the IP-only fallback for
            clients whose device hasn't been bound yet.
        Bound IPs are also pinned in the ARP table to their MAC, so an impostor answering ARP
        for that IP can't pull the real customer's downloads to itself.
        Suspended clients stay allowed: the suspend wall, not this one, governs them."""
        bindings = [(ip, mac.upper()) for ip, mac in bindings] if subnets else []
        bound_ips = {ip for ip, _ in bindings}
        unbound = [ip for ip in allowed_ips if ip not in bound_ips] if subnets else []
        notes: list[str] = []
        try:
            with self._client() as c:
                self._sync_address_list(
                    c, STATIC_NETS_LIST, list(subnets), f"{STATIC_TAG} subnet"
                )
                self._sync_address_list(c, STATIC_OK_LIST, unbound, f"{STATIC_TAG} client")
                rules = []
                if subnets:
                    rules = [
                        {
                            "chain": "forward", "src-address-list": STATIC_NETS_LIST,
                            "action": "jump", "jump-target": STATIC_CHAIN,
                            "comment": f"{STATIC_TAG} check",
                        },
                        *[
                            {
                                "chain": STATIC_CHAIN, "src-address": ip,
                                "src-mac-address": mac, "action": "return",
                                "comment": f"{STATIC_TAG} bind {ip}",
                            }
                            for ip, mac in sorted(bindings)
                        ],
                        {
                            "chain": STATIC_CHAIN, "src-address-list": STATIC_OK_LIST,
                            "action": "return", "comment": f"{STATIC_TAG} known client",
                        },
                        {
                            "chain": STATIC_CHAIN, "action": "drop",
                            "comment": f"{STATIC_TAG} drop unknown",
                        },
                    ]
                self._ensure_tagged_rules(c, "/ip/firewall/filter", rules, tag=STATIC_TAG)
                notes += self._pin_arp(c, bindings)
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"ensure_static_allowlist failed on {self.router}: {exc}"
            ) from exc
        message = (
            f"static allow-list: {len(bindings)} bound, {len(unbound)} IP-only"
            if subnets else "off"
        )
        return ProvisionResult(
            ok=True, message="; ".join([message, *notes]), raw={"notes": notes}
        )

    def _pin_arp(self, c, bindings) -> list[str]:
        """Pin each bound IP to its MAC with a static ARP entry; remove pins no longer wanted.

        The interface is taken from the router's own (dynamic) ARP entry for that IP, so we
        never guess which port a customer is on. A client that is offline right now has no
        entry yet; it is pinned on a later pass (the reconciler runs every 10 minutes)."""
        notes = []
        resp = c.get(
            "/ip/arp",
            params={".proplist": ".id,address,mac-address,interface,dynamic,comment"},
        )
        resp.raise_for_status()
        rows = resp.json()
        ours = {
            r.get("address"): r
            for r in rows
            if (r.get("comment") or "").startswith(STATIC_TAG)
        }
        dynamic = {r.get("address"): r for r in rows if r.get("dynamic") == "true"}
        wanted = dict(bindings)
        for ip, mac in wanted.items():
            pin = ours.get(ip)
            if pin:
                if (pin.get("mac-address") or "").upper() != mac:
                    c.patch(
                        f"/ip/arp/{pin['.id']}", json={"mac-address": mac, "disabled": "false"}
                    ).raise_for_status()
                continue
            seen = dynamic.get(ip)
            if seen is None:
                notes.append(f"{ip} offline: ARP pin deferred")
                continue
            # Replace the learned entry with a pinned one on the same interface. The learned
            # one may be the impostor's MAC; the pin is always the bound device's.
            gone = c.delete(f"/ip/arp/{seen['.id']}")
            if gone.status_code not in (200, 204, 404):
                gone.raise_for_status()
            added = c.put(
                "/ip/arp",
                json={
                    "address": ip, "mac-address": mac, "interface": seen.get("interface"),
                    "comment": f"{STATIC_TAG} pin",
                },
            )
            if added.status_code >= 400:
                notes.append(f"{ip}: ARP pin refused ({added.status_code})")
        for ip, pin in ours.items():
            if ip not in wanted:
                c.delete(f"/ip/arp/{pin['.id']}").raise_for_status()
        return notes

    def learn_mac(self, ip: str) -> str:
        """The MAC the router currently sees for `ip` (from its ARP table), or "" if none."""
        try:
            with self._client() as c:
                resp = c.get("/ip/arp", params={"address": ip})
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"learn_mac failed on {self.router}: {exc}") from exc
        for row in resp.json():
            mac = (row.get("mac-address") or "").upper()
            if mac and row.get("address") == ip:
                return mac
        return ""

    def ensure_portal_reachable(self, hosts) -> ProvisionResult:
        """Let a phone that hasn't paid yet reach the portal and its API.

        Two walled-garden tables, because RouterOS has two: /ip/hotspot/walled-garden matches
        plain-HTTP requests by host, while /ip/hotspot/walled-garden/ip is what lets the
        HTTPS portal through. With only the first, every unpaid customer on a production
        (HTTPS) portal gets a page that never loads."""
        try:
            with self._client() as c:
                for host in hosts:
                    for path in ("/ip/hotspot/walled-garden", "/ip/hotspot/walled-garden/ip"):
                        resp = c.get(path, params={"dst-host": host})
                        resp.raise_for_status()
                        if not resp.json():
                            action = "allow" if path.endswith("garden") else "accept"
                            c.put(
                                path,
                                json={
                                    "dst-host": host,
                                    "action": action,
                                    "comment": PORTAL_WG_COMMENT,
                                },
                            ).raise_for_status()
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"ensure_portal_reachable failed on {self.router}: {exc}"
            ) from exc
        return ProvisionResult(ok=True, message=f"portal reachable: {', '.join(hosts)}")

    def remove_static_queue(self, client) -> ProvisionResult:
        try:
            with self._client() as c:
                qid = self._find_id(c, "/queue/simple", name=self._static_queue_name(client))
                if qid:
                    c.delete(f"/queue/simple/{qid}").raise_for_status()
            # The IP STAYS in the suspended list. Removing the line doesn't unplug the CPE,
            # which still holds the address: lifting the block here would hand a cancelled
            # customer free, unshaped internet. A new client given this IP lifts it on
            # provision (set_static_enabled(True)).
            self.set_static_enabled(client, False)
            return ProvisionResult(ok=True, message="removed")
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"remove_static_queue failed on {self.router}: {exc}"
            ) from exc

    def get_active_pppoe(self) -> list[ActiveSession]:
        """Who is online, and how much they have moved THIS SESSION.

        Two bulk reads, joined by username — never one call per client:
          * /ppp/active  → presence, WAN IP, uptime, caller-id (the remote MAC)
          * /interface   → the dynamic `<pppoe-{username}>` interface's byte counters

        RouterOS counts from the ROUTER's side, so rx-byte is what the client UPLOADED and
        tx-byte is what it DOWNLOADED. We report bytes_in = download, bytes_out = upload.
        Both are session-relative and reset on reconnect; the metering service turns them
        into a cumulative monthly figure (see pppoe.metering).
        """
        try:
            with self._client() as c:
                active = c.get("/ppp/active")
                active.raise_for_status()
                # Interface counters. `.proplist` keeps the payload small on big routers.
                ifaces = c.get(
                    "/interface", params={".proplist": "name,rx-byte,tx-byte,running"}
                )
                ifaces.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"get_active_pppoe failed on {self.router}: {exc}") from exc

        # username -> (download_bytes, upload_bytes). The dynamic interface is named
        # "<pppoe-USERNAME>".
        counters: dict[str, tuple[int, int]] = {}
        for row in ifaces.json():
            name = row.get("name", "")
            if not name.startswith("<pppoe-") or not name.endswith(">"):
                continue
            username = name[len("<pppoe-"):-1]
            counters[username] = (_to_int(row.get("tx-byte")), _to_int(row.get("rx-byte")))

        sessions = []
        for a in active.json():
            username = a.get("name", "")
            down, up = counters.get(username, (0, 0))
            sessions.append(
                ActiveSession(
                    username=username,
                    mac_address=a.get("caller-id", ""),
                    ip_address=a.get("address", ""),
                    uptime=a.get("uptime", ""),
                    bytes_in=down,
                    bytes_out=up,
                )
            )
        return sessions

    def list_pppoe_secrets(self) -> list[PppoeSecret]:
        """Read every PPPoE /ppp/secret off the router so an ISP can adopt pre-existing
        users into WIFI.OS. Password is stored plaintext on RouterOS, so an adopted client
        keeps its exact credentials and its live session is never disturbed."""
        try:
            with self._client() as c:
                resp = c.get(
                    "/ppp/secret",
                    params={".proplist": "name,password,profile,comment,service"},
                )
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"list_pppoe_secrets failed on {self.router}: {exc}"
            ) from exc
        secrets = []
        for row in resp.json():
            # service "any" also serves PPPoE; skip pure pptp/l2tp/etc. secrets.
            if row.get("service", "any") not in ("pppoe", "any", ""):
                continue
            username = row.get("name", "")
            if username:
                secrets.append(
                    PppoeSecret(
                        username=username,
                        password=row.get("password", ""),
                        profile=row.get("profile", ""),
                        comment=row.get("comment", ""),
                    )
                )
        return secrets

    def kick_pppoe_session(self, client) -> ProvisionResult:
        """Drop the live session so the CPE redials onto the (changed) profile immediately.
        Credentials are untouched, so the customer reconnects on their own within seconds."""
        try:
            with self._client() as c:
                aid = self._find_id(c, "/ppp/active", name=client.pppoe_username)
                if aid:
                    c.delete(f"/ppp/active/{aid}").raise_for_status()
            return ProvisionResult(ok=True, message="session kicked")
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"kick_pppoe_session failed on {self.router}: {exc}"
            ) from exc

    def _clamp_rule_ids(self, c) -> list[str]:
        """IDs of our MSS-clamp mangle rules, matched CLIENT-SIDE.

        RouterOS REST query-param filtering (`?comment=...`) does NOT match a comment that
        contains spaces and a colon — it silently returns nothing. Relying on it made the
        adapter both fail to SEE the clamp and, thinking it absent, ADD a fresh duplicate on
        every heal. So we read the rules and compare the comment here instead."""
        resp = c.get("/ip/firewall/mangle", params={".proplist": ".id,comment"})
        resp.raise_for_status()
        return [row[".id"] for row in resp.json() if row.get("comment") == MSS_CLAMP_COMMENT]

    def ensure_pppoe_mss_clamp(self) -> ProvisionResult:
        """Add the forward-chain TCP-MSS clamp (clamp-to-pmtu) if it isn't already there.
        Idempotent via a WIFI.OS comment, so it's safe to call on every provision. One rule
        fixes the whole router — the classic PPPoE 'some sites are slow/half-load' problem."""
        rule = {
            "chain": "forward",
            "protocol": "tcp",
            "tcp-flags": "syn",
            "action": "change-mss",
            "new-mss": "clamp-to-pmtu",
            "passthrough": "yes",
            "comment": MSS_CLAMP_COMMENT,
        }
        try:
            with self._client() as c:
                ids = self._clamp_rule_ids(c)
                if not ids:
                    c.put("/ip/firewall/mangle", json=rule).raise_for_status()
                elif len(ids) > 1:
                    # Clean up duplicates the old query-filter bug may have piled up: one
                    # clamp is enough, keep the first and drop the rest.
                    for extra in ids[1:]:
                        c.delete(f"/ip/firewall/mangle/{extra}").raise_for_status()
            return ProvisionResult(ok=True, message="mss clamp ensured")
        except httpx.HTTPError as exc:
            raise ProvisioningError(
                f"ensure_pppoe_mss_clamp failed on {self.router}: {exc}"
            ) from exc

    def _fasttrack_rule_ids(self, c) -> list[str]:
        """IDs of ENABLED FastTrack filter rules, matched client-side (see _clamp_rule_ids:
        REST query filtering is unreliable, so read the rows and compare here)."""
        resp = c.get("/ip/firewall/filter", params={".proplist": ".id,action,disabled"})
        resp.raise_for_status()
        return [
            row[".id"]
            for row in resp.json()
            if row.get("action") == "fasttrack-connection"
            and str(row.get("disabled", "false")).lower() not in ("true", "yes")
        ]

    def disable_fasttrack(self) -> ProvisionResult:
        """Disable every enabled FastTrack rule. RouterOS's default firewall ships one, and
        FastTracked traffic skips simple queues — the PPPoE/hotspot plan queues and the
        fair-share parent alike — so customers run unlimited and one heavy user can flood the
        line (production RB951, 2026-12-23: 88 Mbps to three 8 Mbps clients, far clients'
        PPPoE dropping). Disabled, not deleted, so the change is visible and reversible.
        Idempotent: on a router without one this is a single read."""
        try:
            with self._client() as c:
                ids = self._fasttrack_rule_ids(c)
                for rid in ids:
                    c.patch(
                        f"/ip/firewall/filter/{rid}", json={"disabled": "true"}
                    ).raise_for_status()
            return ProvisionResult(
                ok=True,
                message=f"fasttrack disabled ({len(ids)} rule(s))" if ids else "no fasttrack",
                raw={"disabled": len(ids)},
            )
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"disable_fasttrack failed on {self.router}: {exc}") from exc

    def get_speed_diagnostics(self) -> SpeedDiagnostics:
        """Read-only snapshot for the 'clients are slow' investigation. Each sub-read is
        isolated so a router that answers most calls but not one still returns what it can.
        Interface throughput is two counter reads ~1s apart — plain GETs, no streaming."""
        import time

        diag = SpeedDiagnostics()
        iface_props = {".proplist": "name,rx-byte,tx-byte,running"}
        try:
            with self._client() as c:
                res = c.get("/system/resource")
                if res.status_code in (401, 403):
                    raise ProvisioningAuthError(
                        f"{self.router} rejected our API credentials (status {res.status_code})"
                    )
                res.raise_for_status()
                r = res.json()
                diag.reachable = True
                diag.board_name = r.get("board-name", "")
                diag.uptime = r.get("uptime", "")
                diag.cpu_load = _to_int(r.get("cpu-load"))
                fm, tm = _to_int(r.get("free-memory")), _to_int(r.get("total-memory"))
                if fm is not None and tm:
                    diag.mem_used_pct = 100 - round(100 * fm / tm)

                # The MSS clamp — a missing one is the classic PPPoE slowness. Matched
                # client-side: the `?comment=` filter does not match a spaced comment.
                try:
                    diag.mss_clamp_present = bool(self._clamp_rule_ids(c))
                except httpx.HTTPError:
                    diag.notes.append("could not read the firewall mangle rules")

                # FastTrack bypasses every simple queue, so a live rule means no plan limit
                # or fair-share cap is actually being enforced.
                try:
                    diag.fasttrack_active = bool(self._fasttrack_rule_ids(c))
                except httpx.HTTPError:
                    diag.notes.append("could not read the firewall filter rules")

                # Simple-queue count — a double-limit (profile + leftover queue) shows here.
                # STATIC queues only: RouterOS creates a DYNAMIC queue per dialled-in PPPoE
                # client from its profile's rate-limit — that is the plan working, not a
                # leftover. Counting those flagged every healthy PPPoE router as
                # "double-limited" (seen on the production RB951, 2026-11-17).
                try:
                    q = c.get("/queue/simple", params={".proplist": ".id,name,dynamic"})
                    q.raise_for_status()
                    rows = q.json()
                    diag.fair_share_queue_present = any(
                        r.get("name") == self.router.FAIR_SHARE_QUEUE for r in rows
                    )
                    rows = [r for r in rows if r.get("name") != self.router.FAIR_SHARE_QUEUE]
                    dynamic = sum(1 for row in rows if str(row.get("dynamic", "false")) == "true")
                    diag.dynamic_queue_count = dynamic
                    diag.simple_queue_count = len(rows) - dynamic
                except httpx.HTTPError:
                    diag.notes.append("could not read simple queues")

                try:
                    a = c.get("/ppp/active", params={".proplist": ".id"})
                    a.raise_for_status()
                    diag.pppoe_active_count = len(a.json())
                except httpx.HTTPError:
                    diag.notes.append("could not read PPPoE active sessions")

                # Live throughput: delta of the byte counters over ~1s → Mbps per interface.
                try:
                    r1 = c.get("/interface", params=iface_props).json()
                    time.sleep(1)
                    r2 = c.get("/interface", params=iface_props).json()
                    first = {r.get("name"): r for r in r1}
                    second = {r.get("name"): r for r in r2}
                    rates: list[InterfaceRate] = []
                    for name, s in second.items():
                        f = first.get(name)
                        # A dynamic per-client PPPoE interface is not the uplink; skip them.
                        if not f or name.startswith("<pppoe-") or s.get("running") != "true":
                            continue
                        rx0, rx1 = _to_int(f.get("rx-byte")), _to_int(s.get("rx-byte"))
                        tx0, tx1 = _to_int(f.get("tx-byte")), _to_int(s.get("tx-byte"))
                        if None in (rx0, rx1, tx0, tx1):
                            continue
                        rates.append(InterfaceRate(
                            name=name,
                            rx_mbps=round(max(0, rx1 - rx0) * 8 / 1_000_000, 2),
                            tx_mbps=round(max(0, tx1 - tx0) * 8 / 1_000_000, 2),
                        ))
                    rates.sort(key=lambda x: x.rx_mbps + x.tx_mbps, reverse=True)
                    diag.top_interfaces = rates[:5]
                except httpx.HTTPError:
                    diag.notes.append("could not read interface throughput")
        except ProvisioningAuthError:
            raise
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"speed diagnostics failed on {self.router}: {exc}") from exc
        return diag

    def get_device_info(self) -> DeviceInfo:
        """Query the router's identity + live health. Stable fields are persisted
        by the caller; live metrics are shown but not stored."""
        try:
            with self._client() as client:
                res = client.get("/system/resource")
                if res.status_code in (401, 403):
                    raise ProvisioningAuthError(f"{self.router} rejected our API credentials")
                res.raise_for_status()
                res = res.json()
                try:
                    rb = client.get("/system/routerboard").json()
                except httpx.HTTPError:
                    rb = {}
                try:
                    ident = client.get("/system/identity").json()
                except httpx.HTTPError:
                    ident = {}
                try:
                    active = len(client.get("/ip/hotspot/active").json())
                except httpx.HTTPError:
                    active = None
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"device_info failed on {self.router}: {exc}") from exc

        # "7.16.2 (stable)" -> "7.16.2"
        version = str(res.get("version", "")).split(" ")[0]
        return DeviceInfo(
            routeros_version=version,
            board_name=rb.get("model") or res.get("board-name", ""),
            serial_number=rb.get("serial-number", ""),
            architecture=res.get("architecture-name", ""),
            identity_name=ident.get("name", ""),
            uptime=res.get("uptime", ""),
            cpu_load=_to_int(res.get("cpu-load")),
            free_memory=_to_int(res.get("free-memory")),
            total_memory=_to_int(res.get("total-memory")),
            active_users=active,
        )

    # -- Captive portal ----------------------------------------------------
    def push_portal(self, portal_url: str) -> ProvisionResult:
        """Repoint this router's captive portal at `portal_url`.

        Two things have to move together, and the ORDER matters:

          1. The walled garden must allow the new host FIRST. It is what lets an unpaid
             customer's phone reach the portal at all — flip the redirect before opening
             the gate and every customer hits a blocked page.
          2. Then the login page, whose redirect is what actually sends them there.

        The old walled-garden entry is left in place: it costs nothing, and removing it
        while other routers or in-flight phones still point at the old address would break
        exactly the people this grace period exists to protect. The next full re-onboard
        cleans it up.
        """
        host = (
            portal_url.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0]
        )
        redirect = (
            f"{portal_url.rstrip('/')}/?mac=$(mac-esc)&ip=$(ip)"
            f"&login=$(link-login-only-esc)&orig=$(link-orig-esc)&router={self.router.id}"
        )
        login_html = (
            '<html><head><meta http-equiv="refresh" content="0; url='
            f'{redirect}"></head><body>Loading payment page...</body></html>'
        )
        # 1. Gate open for the new host, over HTTP AND HTTPS (idempotent).
        self.ensure_portal_reachable([host])
        try:
            with self._client() as client:
                # 2. Rewrite the login page, unless it already says exactly this. The hourly
                # heal calls this on every router; a no-op must not touch the file, or a
                # customer arriving mid-rewrite would find no login page at all.
                files = client.get("/file", params={"name": "hotspot/login.html"})
                files.raise_for_status()
                current = files.json()
                if len(current) == 1 and current[0].get("contents") == login_html:
                    return ProvisionResult(ok=True, message=f"portal already -> {host}")
                for existing_file in current:
                    client.delete(f"/file/{existing_file['.id']}").raise_for_status()
                client.put(
                    "/file",
                    json={"name": "hotspot/login.html", "contents": login_html},
                ).raise_for_status()

                return ProvisionResult(ok=True, message=f"portal -> {host}")
        except httpx.HTTPError as exc:
            raise ProvisioningError(f"push_portal failed on {self.router}: {exc}") from exc
