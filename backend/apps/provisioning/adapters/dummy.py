"""No-op adapter for development and tests. Records calls so tests can assert on them."""

from .base import (
    ActiveSession,
    DeviceInfo,
    HostEntry,
    HotspotUser,
    InterfaceRate,
    PppoeSecret,
    ProvisioningAdapter,
    ProvisionResult,
    SpeedDiagnostics,
)


class DummyAdapter(ProvisioningAdapter):
    calls: list[tuple] = []  # class-level, shared across instances (reset in tests)
    #: Tests set this to drive usage sync: {username: (bytes_in, bytes_out)}.
    usage: dict[str, tuple[int, int]] = {}
    #: Tests set this to drive device discovery: {mac: (ip, hostname, authorized)}.
    hosts: dict[str, tuple[str, str, bool]] = {}
    #: MACs logged in via login_device — so tests (and discovery) know they're now on.
    logged_in: set[str] = set()

    def ensure_hotspot_profile(self, plan) -> ProvisionResult:
        DummyAdapter.calls.append(
            ("ensure_hotspot_profile", plan.mikrotik_profile, plan.device_allowance)
        )
        return ProvisionResult(ok=True, message="dummy profile ensured")

    def activate_user(self, session) -> ProvisionResult:
        # Mirror the real adapter: speed + shared-users live on the profile, ensured first.
        self.ensure_hotspot_profile(session.plan)
        DummyAdapter.calls.append(("activate", session.hotspot_username))
        return ProvisionResult(ok=True, message="dummy activated")

    def suspend_user(self, session) -> ProvisionResult:
        DummyAdapter.calls.append(("suspend", session.hotspot_username))
        return ProvisionResult(ok=True, message="dummy suspended")

    def get_active_sessions(self) -> list[ActiveSession]:
        return [
            ActiveSession(username=user, bytes_in=bi, bytes_out=bo)
            for user, (bi, bo) in DummyAdapter.usage.items()
        ]

    def test_connection(self) -> bool:
        return True

    def get_device_info(self) -> DeviceInfo:
        return DeviceInfo(
            routeros_version="7.x (dummy)",
            board_name="DummyBoard",
            serial_number="DUMMY-0000",
            architecture="test",
            uptime="0s",
            cpu_load=0,
            active_users=0,
        )

    # -- PPPoE (records calls for test assertions) ------------------------
    def ensure_pppoe_profile(self, plan) -> ProvisionResult:
        DummyAdapter.calls.append(("ensure_profile", plan.mikrotik_profile))
        return ProvisionResult(ok=True)

    def create_pppoe_user(self, client) -> ProvisionResult:
        DummyAdapter.calls.append(("pppoe_create", client.pppoe_username))
        return ProvisionResult(ok=True)

    def set_pppoe_enabled(self, client, enabled: bool) -> ProvisionResult:
        action = "pppoe_enable" if enabled else "pppoe_suspend"
        DummyAdapter.calls.append((action, client.pppoe_username))
        return ProvisionResult(ok=True)

    def remove_pppoe_user(self, client) -> ProvisionResult:
        DummyAdapter.calls.append(("pppoe_remove", client.pppoe_username))
        return ProvisionResult(ok=True)

    def kick_pppoe_session(self, client) -> ProvisionResult:
        DummyAdapter.calls.append(("pppoe_kick", client.pppoe_username))
        return ProvisionResult(ok=True)

    #: Tests set this to drive PPPoE metering:
    #: {pppoe_username: (download_bytes, upload_bytes, ip, uptime, mac)}.
    pppoe_active: dict = {}

    def get_active_pppoe(self) -> list[ActiveSession]:
        out = []
        for user, v in DummyAdapter.pppoe_active.items():
            down, up = v[0], v[1]
            out.append(
                ActiveSession(
                    username=user,
                    bytes_in=down,
                    bytes_out=up,
                    ip_address=v[2] if len(v) > 2 else "10.10.0.2",
                    uptime=v[3] if len(v) > 3 else "1h",
                    mac_address=v[4] if len(v) > 4 else "",
                )
            )
        return out

    def ensure_pppoe_mss_clamp(self) -> ProvisionResult:
        DummyAdapter.calls.append(("mss_clamp", self.router.pk))
        return ProvisionResult(ok=True, message="mss clamp ensured")

    def disable_fasttrack(self) -> ProvisionResult:
        DummyAdapter.calls.append(("fasttrack_off", self.router.pk))
        return ProvisionResult(ok=True, message="fasttrack off")

    def ensure_fair_share(self) -> ProvisionResult:
        DummyAdapter.calls.append(
            ("fair_share", self.router.pk, self.router.fair_share_active,
             self.router.fair_share_limit_kbps)
        )
        return ProvisionResult(ok=True, message="fair share ensured")

    def get_speed_diagnostics(self) -> SpeedDiagnostics:
        return SpeedDiagnostics(
            reachable=True,
            board_name="DummyBoard",
            uptime="0s",
            cpu_load=0,
            mem_used_pct=0,
            mss_clamp_present=True,
            fasttrack_active=False,
            simple_queue_count=0,
            dynamic_queue_count=len(DummyAdapter.pppoe_active),
            pppoe_active_count=len(DummyAdapter.pppoe_active),
            top_interfaces=[InterfaceRate(name="ether1", rx_mbps=0.0, tx_mbps=0.0)],
        )

    # -- Static IP (records calls for test assertions) --------------------
    def ensure_static_queue(self, client) -> ProvisionResult:
        DummyAdapter.calls.append(("static_queue", client.static_ip))
        return ProvisionResult(ok=True)

    def set_static_enabled(self, client, enabled: bool) -> ProvisionResult:
        action = "static_enable" if enabled else "static_suspend"
        DummyAdapter.calls.append((action, client.static_ip))
        return ProvisionResult(ok=True)

    def remove_static_queue(self, client) -> ProvisionResult:
        DummyAdapter.calls.append(("static_remove", client.static_ip))
        return ProvisionResult(ok=True)

    #: Tests set this to drive PPPoE import: a list of PppoeSecret (or dicts).
    pppoe_secrets: list = []

    def list_pppoe_secrets(self) -> list[PppoeSecret]:
        out = []
        for s in DummyAdapter.pppoe_secrets:
            if isinstance(s, PppoeSecret):
                out.append(s)
            else:
                out.append(PppoeSecret(**s))
        return out

    # -- Multi-device sharing ---------------------------------------------
    #: Tests set this to make the router refuse a device login, exercising the rollback.
    login_fails: bool = False

    def list_hosts(self) -> list[HostEntry]:
        out = []
        for mac, v in DummyAdapter.hosts.items():
            ip, hostname = (v[0], v[1]) if len(v) > 1 else ("", "")
            seeded_auth = v[2] if len(v) > 2 else False
            out.append(
                HostEntry(
                    mac_address=mac,
                    ip_address=ip,
                    hostname=hostname,
                    authorized=seeded_auth or mac in DummyAdapter.logged_in,
                )
            )
        return out

    def login_device(self, *, username, password, mac, ip="") -> ProvisionResult:
        DummyAdapter.calls.append(("login_device", mac, username))
        if DummyAdapter.login_fails:
            from .base import ProvisioningError

            raise ProvisioningError("dummy router refused the device login")
        DummyAdapter.logged_in.add(mac)
        return ProvisionResult(ok=True, message=f"dummy login {mac} as {username}")

    def logout_device(self, mac) -> ProvisionResult:
        DummyAdapter.calls.append(("logout_device", mac))
        DummyAdapter.logged_in.discard(mac)
        return ProvisionResult(ok=True, message=f"dummy logout {mac}")

    # -- Enforcement --------------------------------------------------------
    #: Tests set this to drive the reconciler: the hotspot users "on the router".
    hotspot_users: list = []
    #: Tests set this to make the router unreachable for enforcement calls.
    enforcement_fails: bool = False

    def list_hotspot_users(self) -> list[HotspotUser]:
        if DummyAdapter.enforcement_fails:
            from .base import ProvisioningError

            raise ProvisioningError("dummy router unreachable")
        return [
            u if isinstance(u, HotspotUser) else HotspotUser(**u)
            for u in DummyAdapter.hotspot_users
        ]

    def remove_hotspot_user(self, username: str) -> ProvisionResult:
        DummyAdapter.calls.append(("remove_hotspot_user", username))
        DummyAdapter.hotspot_users = [
            u for u in DummyAdapter.hotspot_users
            if (u.username if isinstance(u, HotspotUser) else u["username"]) != username
        ]
        return ProvisionResult(ok=True)

    def ensure_suspend_enforcement(self, *, pay_hosts, redirect_url) -> ProvisionResult:
        if DummyAdapter.enforcement_fails:
            from .base import ProvisioningError

            raise ProvisioningError("dummy router unreachable")
        DummyAdapter.calls.append(("suspend_enforcement", tuple(pay_hosts), redirect_url))
        return ProvisionResult(ok=True, message="walled garden enforced")

    #: Tests set this to drive MAC learning: {ip: mac} "seen in the router's ARP table".
    arp: dict = {}

    def ensure_static_allowlist(self, *, subnets, allowed_ips, bindings=()) -> ProvisionResult:
        if DummyAdapter.enforcement_fails:
            from .base import ProvisioningError

            raise ProvisioningError("dummy router unreachable")
        DummyAdapter.calls.append(("static_allowlist", tuple(subnets), tuple(sorted(allowed_ips))))
        DummyAdapter.calls.append(
            ("static_bindings", self.router.pk, tuple(sorted(tuple(b) for b in bindings)))
        )
        return ProvisionResult(ok=True)

    def learn_mac(self, ip: str) -> str:
        if DummyAdapter.enforcement_fails:
            from .base import ProvisioningError

            raise ProvisioningError("dummy router unreachable")
        return DummyAdapter.arp.get(ip, "")

    def ensure_portal_reachable(self, hosts) -> ProvisionResult:
        DummyAdapter.calls.append(("portal_reachable", self.router.pk, tuple(hosts)))
        return ProvisionResult(ok=True)

    # -- Captive portal ---------------------------------------------------
    #: Tests set this to make a router refuse the new address, so the "one router did not
    #: get the memo" path is exercised rather than assumed.
    portal_fails: bool = False

    def push_portal(self, portal_url: str) -> ProvisionResult:
        DummyAdapter.calls.append(("push_portal", portal_url))
        if DummyAdapter.portal_fails:
            from .base import ProvisioningError

            raise ProvisioningError("dummy router refused the portal push")
        return ProvisionResult(ok=True, message=f"dummy portal -> {portal_url}")
