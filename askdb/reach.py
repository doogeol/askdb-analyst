"""'다른 PC에서 열리는지 확인' (설정 › 접속 및 공유): what this PC can find out about an address it shows,
and what it cannot.

The test connects from this PC to the `host:port` the screen shows (TCP, then one HTTP GET of `/`). That proves
the listener answers on that address from here; it cannot prove another PC gets through, so every answer says
so and lists what may still stand in the way (`blockers`), each worded as the person can act on it. Nothing
here changes a firewall or any other setting.
"""
from __future__ import annotations

import contextlib
import http.client
import ipaddress
import socket

from . import lanaccess, netaddr, osdep

SAID = "이 PC에서 연결된 것만 확인했습니다. 다른 PC에서 열리는지는 그 PC에서 직접 열어 봐야 압니다."
LOOPBACK_ONLY = "이 PC 안(127.0.0.1)에서만 열려 있습니다. '다른 PC에서 접속 허용'을 켜야 합니다"
NOT_RUNNING = "지금 열려 있는 공유가 없습니다. 링크를 만들거나 '모두 다시 켜기'로 켠 뒤 다시 하세요."
VPN_ROUTE = "VPN이 켜져 있으면 같은 사무실 네트워크에서도 막힐 수 있습니다"
MAC_FIREWALL = "방화벽(확인 필요): 시스템 설정 › 네트워크 › 방화벽에서 askdb(또는 python)의 들어오는 연결이 허용되어 있는지 보세요."
OTHER_FIREWALL = "방화벽(확인 필요): 이 PC의 방화벽(ufw·firewalld 등)이 이 포트의 들어오는 연결을 막고 있지 않은지 보세요."
SECONDS = 3


def platform() -> str:
    return "windows" if osdep.WINDOWS else "macos" if osdep.macos() else "other"


def firewall_lines(port: int, system: str | None = None) -> list[str]:
    """The firewall reminder for this system: always 'to be checked' (askdb cannot see it, and never changes it)."""
    system = system or platform()
    if system == "windows":
        return [f"Windows 방화벽(확인 필요): {lanaccess.FIREWALL.format(port=port)}", lanaccess.FIREWALL_GUI]
    return [MAC_FIREWALL if system == "macos" else OTHER_FIREWALL]


def connect(host: str, port: int) -> tuple[str | None, str | None]:
    """(address connected to, None) or (None, why not). The name is resolved here (3 s), then TCP."""
    try:
        found = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None, f"이 PC가 '{host}' 이름을 찾지 못했습니다. 이름이나 주소를 확인하세요."
    target = found[0][4][0]
    try:
        with socket.create_connection((target, port), timeout=SECONDS):
            pass
    except OSError:
        return None, (f"{host}:{port} 에 이 PC에서도 연결되지 않습니다. 입력한 주소가 이 PC로 오는 주소가 아니거나, "
                      "열린 주소와 다르거나, 이 PC의 방화벽이 막고 있습니다.")
    return target, None


def get_root(target: str, port: int, host: str) -> tuple[int, bytes] | None:
    """(status, the first bytes) of `GET /` on `target:port` with `Host: host:port`, or None when nothing answers as HTTP."""
    conn = http.client.HTTPConnection(target, port, timeout=SECONDS)
    try:
        conn.request("GET", "/", headers={"Host": f"{netaddr.url_host(host)}:{port}", "Connection": "close"})
        answer = conn.getresponse()
        return answer.status, answer.read(400)
    except (OSError, http.client.HTTPException):
        return None
    finally:
        with contextlib.suppress(Exception):
            conn.close()


def blockers(*, bound: str | None, host: str | None, target: str | None, port: int, found: list[dict],
             tailscale: dict | None = None, system: str | None = None, loopback_only: bool = False) -> list[str]:
    """What may keep another PC out, from what this PC knows. `bound`: the address the listener holds
    (None: none, `0.0.0.0`: every adapter); `target`: what the shown host resolved to; `found`: the classified
    adapters (`netaddr.classify`). Never says a thing is fine when it cannot know (the firewall is always listed)."""
    out: list[str] = []
    if loopback_only or (bound and netaddr.kind_of(bound) == "loopback" and bound != "0.0.0.0"):
        out.append(LOOPBACK_ONLY)
    elif bound is None:
        out.append(NOT_RUNNING)
    mine = {item["ip"]: item for item in found}
    shown = target or host
    ip = shown if shown and _is_ipv4(shown) else None
    if ip and ip not in mine and ip != "127.0.0.1" and not loopback_only:
        out.append(f"'{host or ip}'는 이 PC의 어댑터 주소가 아닙니다. 네트워크가 이 주소를 이 PC로 연결해 줄 때만 열립니다.")
    held = mine.get(bound or "") or mine.get(ip or "")
    if held and held.get("group") == "virtual":
        out.append(f"{held['ip']}는 가상 어댑터({held.get('adapter') or '이름 없음'})의 주소라 다른 PC가 열 수 없을 수 있습니다.")
    elif held and held.get("group") == "vpn":
        out.append(f"{held['ip']}는 VPN 어댑터({held.get('adapter') or '이름 없음'})의 주소입니다. 같은 VPN에 연결한 PC만 열 수 있습니다.")
    if any(item.get("group") == "vpn" and item.get("gateway") and item.get("up") for item in found):
        out.append(VPN_ROUTE)
    if tailscale is not None and tailscale.get("state") not in ("running", "unknown_cli"):
        out.append(tailscale.get("message") or "Tailscale을 확인하세요.")
    out += firewall_lines(port, system)
    return out


def _is_ipv4(text: str) -> bool:
    try:
        return ipaddress.ip_address(text).version == 4
    except ValueError:
        return False
