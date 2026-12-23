"""Provisioning abstraction. MikroTik REST today; a RADIUS adapter can replace it
later without touching any caller — everything goes through this interface."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ProvisioningError(Exception):
    pass


class ProvisioningAuthError(ProvisioningError):
    """The router answered but rejected our credentials — its API user is gone
    (typically a factory reset). Distinct from being merely unreachable/offline:
    this one means the ISP must re-run the setup script."""


@dataclass
class ProvisionResult:
    ok: bool
    message: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class ActiveSession:
    username: str
    mac_address: str = ""
    ip_address: str = ""
    uptime: str = ""
    # Bytes the router has counted for this live session, so we can sync usage back
    # for data-cap warnings and reporting. 0 when the router doesn't report them.
    bytes_in: int = 0
    bytes_out: int = 0


@dataclass
class HostEntry:
    """A device the router currently sees on the hotspot LAN — from /ip/hotspot/host,
    named from the DHCP lease where possible. `authorized` is True once it has logged in
    (so it belongs to someone's paid session already); the tap-to-approve discovery only
    offers the ones that aren't."""

    mac_address: str
    ip_address: str = ""
    hostname: str = ""
    authorized: bool = False


@dataclass
class HotspotUser:
    """A /ip/hotspot/user on the router. Ours carry the comment "wifi.os session #<id>", which
    is how the enforcement reconciler ties a router user back to the session that paid for it."""

    username: str
    comment: str = ""


@dataclass
class PppoeSecret:
    """An existing /ppp/secret on the router — used to ADOPT an ISP's pre-existing PPPoE
    users into WIFI.OS (import), without disturbing their live sessions."""

    username: str
    password: str = ""
    profile: str = ""
    comment: str = ""


@dataclass
class DeviceInfo:
    """A router's hardware identity (stable) + live health (transient)."""

    # Stable identity — persisted on the Router row
    routeros_version: str = ""
    board_name: str = ""
    serial_number: str = ""
    architecture: str = ""
    identity_name: str = ""
    # Live metrics — returned to the caller, never stored
    uptime: str = ""
    cpu_load: int | None = None
    free_memory: int | None = None
    total_memory: int | None = None
    active_users: int | None = None


@dataclass
class InterfaceRate:
    """A live throughput snapshot for one interface (Mbps in each direction), used to
    see whether the WAN uplink is pinned at its ceiling."""

    name: str
    rx_mbps: float = 0.0
    tx_mbps: float = 0.0


@dataclass
class SpeedDiagnostics:
    """Read-only signals for the 'my clients are slow' investigation. Everything here is
    observed, never changed, so it is safe to run against production hardware."""

    reachable: bool = False
    board_name: str = ""
    uptime: str = ""
    cpu_load: int | None = None
    mem_used_pct: int | None = None
    # Is the router-wide TCP-MSS clamp present? A missing clamp is the classic PPPoE
    # 'pages half-load / HTTPS crawls' fault. None = could not read it.
    mss_clamp_present: bool | None = None
    # How many STATIC /queue/simple exist (dynamic per-PPPoE-session queues excluded) — a
    # sanity check for double-limiting (a client capped by BOTH a PPPoE profile and a
    # leftover simple queue). None = could not read it.
    simple_queue_count: int | None = None
    # DYNAMIC queues — the ones RouterOS creates per dialled-in PPPoE/hotspot user from the
    # plan profile's rate-limit. One per connected customer is the plan WORKING; they vanish
    # when the customer disconnects, which is why Winbox can show none while nobody is on.
    dynamic_queue_count: int | None = None
    # Is the fair-share parent queue present on the router? None = could not read it.
    fair_share_queue_present: bool | None = None
    # Is an ENABLED FastTrack rule on the router? FastTracked traffic skips simple queues
    # entirely, so plans, bursts and the fair-share cap stop limiting anything (production
    # RB951, 2026-12-23: 88 Mbps to three 8 Mbps clients). None = could not read it.
    fasttrack_active: bool | None = None
    pppoe_active_count: int | None = None
    # Busiest interfaces right now — the WAN uplink shows here when it is saturated.
    top_interfaces: list["InterfaceRate"] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class ProvisioningAdapter(ABC):
    def __init__(self, router):
        self.router = router

    @abstractmethod
    def activate_user(self, session) -> ProvisionResult: ...

    @abstractmethod
    def suspend_user(self, session) -> ProvisionResult: ...

    @abstractmethod
    def get_active_sessions(self) -> list[ActiveSession]: ...

    @abstractmethod
    def test_connection(self) -> bool: ...

    @abstractmethod
    def get_device_info(self) -> DeviceInfo: ...

    # -- Enforcement (the reconciler) -------------------------------------
    def list_hotspot_users(self) -> list["HotspotUser"]:
        """Every hotspot user on the router, so the reconciler can find ones whose session is
        no longer paid for. Default empty: an adapter that can't list has nothing to reconcile."""
        return []

    def remove_hotspot_user(self, username: str) -> ProvisionResult:
        """Kick a hotspot user's live sessions and delete the user."""
        return ProvisionResult(ok=True, message="noop")

    def ensure_suspend_enforcement(
        self, *, pay_hosts: list[str], redirect_url: str
    ) -> ProvisionResult:
        """Build or repair the walled garden that makes a suspension mean "no internet": a
        suspended address (PPPoE or static) reaches only `pay_hosts`, and its plain-HTTP
        browsing is sent to `redirect_url`. Router-wide and idempotent; default no-op."""
        return ProvisionResult(ok=True, message="noop")

    def ensure_static_allowlist(
        self, *, subnets: list[str], allowed_ips: list[str], bindings=()
    ) -> ProvisionResult:
        """Drop everything forwarded from the router's declared static `subnets` unless it
        comes from a bound client's (ip, mac) in `bindings`, or from an unbound client's IP in
        `allowed_ips`. Empty `subnets` switches it all off. Idempotent; default no-op."""
        return ProvisionResult(ok=True, message="noop")

    def learn_mac(self, ip: str) -> str:
        """The MAC the router currently sees for `ip`, or "" — to bind a static client's
        device. Default: nothing known."""
        return ""

    def ensure_portal_reachable(self, hosts: list[str]) -> ProvisionResult:
        """Let an unpaid hotspot device reach the portal + API hosts over HTTP AND HTTPS."""
        return ProvisionResult(ok=True, message="noop")

    # -- Hotspot profile ---------------------------------------------------
    def ensure_hotspot_profile(self, plan) -> ProvisionResult:
        """Create/update the /ip/hotspot/user/profile for a plan.

        In RouterOS, rate-limit and shared-users are properties of the user PROFILE, not
        the user — so the plan's speed and its device allowance live here, and the hotspot
        user just references this profile by name."""
        return ProvisionResult(ok=True, message="noop")

    # -- Multi-device sharing (tap-to-approve) -----------------------------
    # One paid session, several of a customer's devices. Default no-ops so an adapter that
    # can't do it (or a future RADIUS one) degrades gracefully rather than breaking callers.
    def list_hosts(self) -> list["HostEntry"]:
        """Devices currently on the hotspot LAN — for the "add your devices" picker."""
        return []

    def login_device(
        self, *, username: str, password: str, mac: str, ip: str = ""
    ) -> ProvisionResult:
        """Log a MAC into the hotspot AS the given account, so it shares that account's
        one time+data budget (the account carries shared-users=N). This is what puts a
        customer's laptop or TV online without a second payment or a portal login on it."""
        return ProvisionResult(ok=True, message="noop")

    def logout_device(self, mac: str) -> ProvisionResult:
        """Drop a single device's live session, without touching the others sharing the
        account — the customer removed it from their plan."""
        return ProvisionResult(ok=True, message="noop")

    # -- PPPoE (broadband) -------------------------------------------------
    # Default no-op implementations so non-PPPoE adapters need not implement them.
    def ensure_pppoe_profile(self, plan) -> ProvisionResult:
        """Create/update the /ppp/profile for a ServicePlan (rate limits)."""
        return ProvisionResult(ok=True, message="noop")

    def create_pppoe_user(self, client) -> ProvisionResult:
        """Create/update the /ppp/secret for a broadband client."""
        return ProvisionResult(ok=True, message="noop")

    def set_pppoe_enabled(self, client, enabled: bool) -> ProvisionResult:
        """Enable (restore) or disable (suspend) a client's PPPoE access, kicking
        the live session on disable."""
        return ProvisionResult(ok=True, message="noop")

    def remove_pppoe_user(self, client) -> ProvisionResult:
        return ProvisionResult(ok=True, message="noop")

    def get_active_pppoe(self) -> list[ActiveSession]:
        return []

    def list_pppoe_secrets(self) -> list["PppoeSecret"]:
        """Every PPPoE /ppp/secret currently on the router — for importing an ISP's
        pre-existing users into WIFI.OS. Default empty for adapters that can't read them."""
        return []

    def kick_pppoe_session(self, client) -> ProvisionResult:
        """Drop a client's LIVE PPPoE session without touching their credentials, so the CPE
        redials at once and picks up a changed profile (e.g. a new plan's speed). A running
        session keeps its old queue until it reconnects, so this is what makes a plan change
        take effect now rather than whenever the customer next reboots."""
        return ProvisionResult(ok=True, message="noop")

    def ensure_pppoe_mss_clamp(self) -> ProvisionResult:
        """Clamp TCP MSS to the path MTU on the router so PPPoE customers (whose link MTU is
        ~1480, below Ethernet's 1500) don't get slow or hung connections to the many sites
        that break Path-MTU Discovery. Router-wide and idempotent; default no-op."""
        return ProvisionResult(ok=True, message="noop")

    def disable_fasttrack(self) -> ProvisionResult:
        """Disable every enabled FastTrack rule: FastTracked connections bypass simple queues,
        so with one on, plan speeds and the fair-share cap silently stop being enforced.
        Disabled rather than deleted, so an ISP can see what changed. Idempotent; default
        no-op."""
        return ProvisionResult(ok=True, message="noop")

    def ensure_fair_share(self) -> ProvisionResult:
        """Make the router's fair-share parent queue match router.fair_share_active: create or
        resize the parent and attach every customer profile/static queue to it, or (switched
        off) detach them and remove it. Idempotent; default no-op."""
        return ProvisionResult(ok=True, message="noop")

    # -- Diagnostics (read-only) -------------------------------------------
    def get_speed_diagnostics(self) -> "SpeedDiagnostics":
        """Observe the signals behind a 'clients are slow' report — CPU, memory, the MSS
        clamp, queue count, live throughput. Read-only; default reports nothing."""
        return SpeedDiagnostics(reachable=True, notes=["adapter has no diagnostics"])

    # -- Static IP (broadband, no login) -----------------------------------
    # A static client's CPE is configured with a fixed IP; WIFI.OS only enforces the plan.
    # These mirror the PPPoE verbs: ensure_static_queue == the profile, set_static_enabled ==
    # suspend/restore, remove_static_queue == removing the secret. Default no-ops.
    def ensure_static_queue(self, client) -> ProvisionResult:
        """Create/update the /queue/simple that enforces this static client's plan rate on
        their fixed IP — the static equivalent of a PPPoE profile."""
        return ProvisionResult(ok=True, message="noop")

    def set_static_enabled(self, client, enabled: bool) -> ProvisionResult:
        """Restore (enabled) or suspend (disabled) a static client by moving their IP in or
        out of the allowed firewall address-list — a suspended IP lands on the walled-garden
        pay page, exactly like a suspended PPPoE line."""
        return ProvisionResult(ok=True, message="noop")

    def remove_static_queue(self, client) -> ProvisionResult:
        """Remove the queue + address-list entry for a cancelled static client."""
        return ProvisionResult(ok=True, message="noop")

    # -- Captive portal ----------------------------------------------------
    def push_portal(self, portal_url: str) -> ProvisionResult:
        """Point this router's captive portal at `portal_url`.

        Called when an ISP changes their subdomain: the redirect baked into the router's
        hotspot login page still names the OLD address, so until this lands their
        customers are being sent somewhere the ISP no longer answers.
        """
        return ProvisionResult(ok=True, message="noop")
