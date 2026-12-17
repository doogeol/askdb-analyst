"""Opening askdb from another PC: `http://<this PC's real address>:<port>/` (설정 › 공유 › 다른 PC에서 열기).

Off unless the person turns it on; askdb then still listens on 127.0.0.1 and, beside it, on one of
this PC's own private or Tailscale addresses (the personal address typed for share links when it is
one of this PC's, else the adapter chosen, else the recommended one), or on every adapter (0.0.0.0)
only when the person picked that, with a warning. Never on a link-local (169.254, cloud metadata) or
public address.

Every request that does not come from this PC itself needs the access key: the address askdb shows
is `http://<ip>:<port>/remote#<key>`; the key stays in the `#` part (never sent in a request line, a
log or a Referer), the page posts it once, and the answer is the same HttpOnly, SameSite=Strict
session cookie the local window has. The key is kept in `lan.json` beside `settings.json` (private),
and a new one can be made at any time, which signs every other PC out at once.

The switch takes effect when askdb starts (or restarts); askdb never changes the Windows firewall.
"""
from __future__ import annotations

import contextlib
import hmac
import ipaddress
import json
import secrets
import time

from . import backends, netaddr

ALL = "all"
FAILS, FAIL_WINDOW = 10, 60.0  # wrong keys one client may send in a minute before it must wait
WARN_ALL = ("모든 어댑터(0.0.0.0)로 열면 가상 어댑터·VPN·공용 Wi-Fi 쪽에서도 접속을 받습니다. "
            "접속 키가 없으면 열리지 않지만, 필요한 주소 하나만 고르는 것이 안전합니다.")
FIREWALL = ("Windows 방화벽이 처음 한 번 'askdb(또는 python)의 네트워크 접근 허용' 창을 띄울 수 있습니다. "
            "업무 PC에서는 관리자 정책으로 막혀 있을 수 있습니다. askdb는 방화벽 설정을 바꾸지 않습니다. "
            "직접 열려면 관리자 PowerShell에서: "
            "New-NetFirewallRule -DisplayName \"askdb {port}\" -Direction Inbound -Protocol TCP "
            "-LocalPort {port} -Profile Domain,Private -Action Allow")
FIREWALL_GUI = "Windows 보안 › 방화벽 및 네트워크 보호 › 방화벽에서 앱 허용 › askdb(또는 python) 개인 네트워크 체크"
PLAIN_HTTP = ("이 주소는 암호화되지 않은 HTTP입니다. 같은 사내망·VPN·Tailscale처럼 믿을 수 있는 네트워크에서만 켜세요.")


def path():
    return backends.settings_path().with_name("lan.json")


def new_key() -> str:
    return secrets.token_urlsafe(24)


def settings() -> dict:
    """A damaged or missing file means off."""
    out = {"enabled": False, "address": None, "key": None}
    try:
        data = json.loads(backends.read_text(path()))
    except (OSError, ValueError, RecursionError):
        return out
    if not isinstance(data, dict):
        return out
    out["enabled"] = data.get("enabled") is True
    address = data.get("address")
    if address == ALL or (isinstance(address, str) and netaddr.kind_of(address) in ("lan", "tailscale")):
        out["address"] = address
    if isinstance(data.get("key"), str) and len(data["key"]) >= 16:
        out["key"] = data["key"]
    return out


def save(data: dict) -> dict:
    from .wiki_fs import write_private

    conf = settings()
    conf.update({k: v for k, v in data.items() if k in ("enabled", "address", "key")})
    if conf["enabled"] and not conf["key"]:
        conf["key"] = new_key()
    target = path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(target, json.dumps(conf, ensure_ascii=False, indent=2))
    return conf


def typed_host() -> str | None:
    """The personal address typed in 설정 › 공유 (share-ip), if any."""
    from . import share

    with contextlib.suppress(Exception):
        return share.settings()["host"]
    return None


def choose(conf: dict, found: list[dict]) -> str | None:
    """The address to listen on: `ALL`, one of this PC's usable addresses, or None (nothing to use).
    Order: the person's choice when it is still this PC's, the typed personal IP when it is this
    PC's, the recommended adapter. Never a virtual adapter unless the person chose it."""
    usable = {item["ip"] for item in found if item.get("usable")}
    if conf.get("address") == ALL:
        return ALL
    if conf.get("address") in usable:
        return conf["address"]
    host = typed_host()
    if host and host in usable:
        return host
    return netaddr.default_address(found)


def shown_addresses(chosen: str | None, found: list[dict]) -> list[str]:
    """The addresses written in `http://<ip>:<port>`: the one bound, or, for `ALL`, every usable
    address of this PC, virtual adapters last."""
    if chosen is None:
        return []
    if chosen != ALL:
        return [chosen]
    return [item["ip"] for item in found if item.get("usable")]


def is_loopback(client: str | None) -> bool:
    if not client:
        return False
    with contextlib.suppress(ValueError):
        found = ipaddress.ip_address(client.split("%")[0])
        mapped = getattr(found, "ipv4_mapped", None)
        return (mapped or found).is_loopback
    return False


def arrived_locally(scope) -> bool:
    """Whether a request came in on askdb's 127.0.0.1 socket (or a Unix socket). The other socket, on
    this PC's real address, is the only way in from another PC; a program on this PC that uses the real
    address is treated as another PC too. Judged by the address the connection was made to, which the
    client cannot choose, and by the client's address as well when it is one."""
    server, client = scope.get("server"), scope.get("client")
    if server is None:
        return True
    if not is_loopback(server[0]):
        return False
    with contextlib.suppress(ValueError, TypeError, IndexError):
        ipaddress.ip_address(str(client[0]).split("%")[0])
        return is_loopback(client[0])
    return True


class Gate:
    """What the web server needs to know about access from other PCs during one run."""

    def __init__(self, key: str | None = None, hosts: set[str] | None = None, urls: list[str] | None = None,
                 bound: str | None = None, port: int | None = None, problem: str | None = None):
        self.key, self.hosts, self.urls = key, hosts or set(), urls or []
        self.bound, self.port, self.problem = bound, port, problem
        self.fails: dict[str, list[float]] = {}
        # The session cookie of other PCs: never the local window's, and made anew with a new key, so a new
        # key signs every other PC out at once (this PC stays signed in).
        self.session = secrets.token_urlsafe(32)
        # The addresses a request from another PC may arrive on (the socket's own address, which the client
        # cannot choose): with every adapter (0.0.0.0) open, only this PC's usable private/Tailscale ones.
        self.addresses = {host.rsplit(":", 1)[0].strip("[]") for host in self.hosts}

    @property
    def on(self) -> bool:
        return bool(self.key and self.hosts)

    def renew(self, key: str) -> None:
        """A new access key: new sign-ins need it, and every PC signed in with the old one is out."""
        self.key, self.session = key, secrets.token_urlsafe(32)

    def signed_in(self, given: str) -> bool:
        return self.on and hmac.compare_digest(given.encode("utf-8", "replace"), self.session.encode())

    def arrived_on_mine(self, scope) -> bool:
        server = scope.get("server")
        return bool(server) and str(server[0]).split("%")[0] in self.addresses

    def throttled(self, client: str) -> bool:
        if client not in self.fails:  # nothing kept for an address that never sent a wrong key
            return False
        now = time.monotonic()
        recent = [t for t in self.fails[client] if now - t < FAIL_WINDOW]
        if recent:
            self.fails[client] = recent
        else:
            del self.fails[client]
        return len(recent) >= FAILS

    def check(self, client: str, given) -> bool:
        if not self.on or not isinstance(given, str):
            ok = False
        else:
            ok = hmac.compare_digest(given.encode("utf-8", "replace"), self.key.encode())
        if not ok:
            self.fails.setdefault(client, []).append(time.monotonic())
            while len(self.fails) > 1000:  # the oldest address goes; the others keep their count
                del self.fails[next(iter(self.fails))]
        return ok


def open_socket(conf: dict, port: int, found: list[dict] | None = None):
    """(socket or None, Gate). Nothing is bound when the switch is off. The same port as the local
    one is tried first, so both addresses read alike."""
    from . import ports

    if not conf.get("enabled"):
        return None, Gate()
    found = netaddr.candidates(fresh=True) if found is None else found
    chosen = choose(conf, found)
    if chosen is None:
        return None, Gate(problem="다른 PC에서 열 주소가 없습니다. 사내 네트워크에 연결한 뒤 askdb를 다시 시작하세요.")
    bind_to = "0.0.0.0" if chosen == ALL else chosen
    try:
        sock = ports.bind(bind_to, port)
    except OSError:
        return None, Gate(problem=f"{chosen} 주소로 열 수 없습니다. 주소가 바뀌었을 수 있습니다. 설정 › 접속 및 공유에서 다시 고르세요.")
    real = sock.getsockname()[1]
    names = shown_addresses(chosen, found)
    host = typed_host()
    hosts = {f"{name}:{real}" for name in names}
    if host and chosen != ALL and host != chosen:  # a PC name the person typed may stand in Host too
        hosts.add(f"{host}:{real}")
    urls = [f"http://{netaddr.url_host(name)}:{real}/" for name in names]
    return sock, Gate(conf.get("key"), hosts, urls, chosen, real)
