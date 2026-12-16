"""This PC's network addresses, told apart (link sharing).

A link is only as good as the address in it. A company PC has several: the one on the office or Wi-Fi
network that other people can reach, and many that only this PC can use (WSL and Hyper-V `vEthernet`,
Docker, VMware, VirtualBox, VPN tunnels). Python's own view (`gethostname`) cannot tell them apart, so
each address is read together with its adapter: name, description, whether it is up, whether the adapter
holds the default gateway, and its DNS suffix. `classify` is a pure function of that table, so it can be
tested with made-up tables; `collect` reads the real one with what each system ships (PowerShell on
Windows, `ifconfig` on macOS, `ip` on Linux), installing nothing.
"""
from __future__ import annotations

import ipaddress
import json
import re
import shutil
import socket
import subprocess
import time

from . import osdep

TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
LOOPBACK = ipaddress.ip_network("127.0.0.0/8")
LINK_LOCAL = ipaddress.ip_network("169.254.0.0/16")
DOCKER_RANGE = ipaddress.ip_network("172.16.0.0/12")

# Adapters that exist only inside this PC (or hand out addresses only to its guests).
VIRTUAL = re.compile(r"vethernet|hyper-?v|\bwsl\b|docker|vmware|vmnet|virtualbox|vboxnet|host-only|"
                     r"virtual ?(ethernet|adapter|switch)|loopback|npcap|\bveth|virbr|^br-|^lxc|^lxd|^podman|"
                     r"^cni|^flannel|^vnic|^bridge\d|^anpi|^awdl|^llw|^gif|^stf|default switch|"
                     r"microsoft kernel debug|bluetooth|teredo|isatap|6to4", re.I)
VPN = re.compile(r"\bvpn\b|\btap\b|tap-windows|wintun|wireguard|openvpn|anyconnect|cisco|globalprotect|pangp|"
                 r"fortinet|forticlient|juniper|pulse|zscaler|nordlynx|sonicwall|checkpoint|"
                 r"^utun|^tun\d|^ppp|^ipsec|^wg\d", re.I)
TAILNET = re.compile(r"tailscale", re.I)

WARN_VIRTUAL = "가상 어댑터: 다른 사람이 열 수 없을 수 있습니다"

POWERSHELL = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ErrorActionPreference='SilentlyContinue';"
    "$o=@(Get-NetIPConfiguration | ForEach-Object {"
    "$d=(Get-DnsClient -InterfaceIndex $_.InterfaceIndex).ConnectionSpecificSuffix;"
    "[pscustomobject]@{name=[string]$_.InterfaceAlias;desc=[string]$_.InterfaceDescription;"
    "up=([string]$_.NetAdapter.Status -eq 'Up');"
    "ips=@($_.IPv4Address | ForEach-Object {[string]$_.IPAddress});"
    "gw=@($_.IPv4DefaultGateway | ForEach-Object {[string]$_.NextHop});dns=[string]$d}});"
    "ConvertTo-Json -InputObject $o -Compress -Depth 4")


# --- reading the real table -----------------------------------------------------------------------

def _run(args: list[str], seconds: float = 8) -> str | None:
    if shutil.which(args[0]) is None:
        return None
    options = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if osdep.WINDOWS else {}
    try:
        done = subprocess.run(args, capture_output=True, timeout=seconds, stdin=subprocess.DEVNULL, **options)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", errors="replace").lstrip("﻿") if done.returncode == 0 else None


def _many(value) -> list[str]:
    if value is None:
        return []
    return [str(item) for item in value] if isinstance(value, list) else [str(value)]


def parse_powershell(text: str) -> list[dict]:
    """`Get-NetIPConfiguration` as JSON -> one entry per IPv4 address."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for adapter in data if isinstance(data, list) else []:
        if not isinstance(adapter, dict):
            continue
        gateways = [g for g in _many(adapter.get("gw")) if g and g != "0.0.0.0"]
        for ip in _many(adapter.get("ips")):
            out.append({"ip": ip, "name": str(adapter.get("name") or ""), "description": str(adapter.get("desc") or ""),
                        "up": adapter.get("up") is True, "gateway": bool(gateways),
                        "dns_suffix": str(adapter.get("dns") or "")})
    return out


def parse_ifconfig(text: str, default_interface: str | None = None) -> list[dict]:
    """macOS / BSD `ifconfig` (and Linux net-tools)."""
    out, name, flags_up, status = [], "", False, None
    for line in text.splitlines():
        head = re.match(r"^([A-Za-z0-9_.:-]+?):?\s+(?:flags=\d+<([^>]*)>|Link encap)", line)
        if head and not line[:1].isspace():
            name, status = head.group(1), None
            flags_up = "UP" in (head.group(2) or "UP").split(",")
            continue
        found = re.match(r"^\s+status:\s*(\S+)", line)
        if found:
            status = found.group(1)
            for item in out:
                if item["name"] == name:
                    item["up"] = flags_up and status == "active"
            continue
        found = re.match(r"^\s+inet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", line)
        if found:
            out.append({"ip": found.group(1), "name": name, "description": "", "up": flags_up and status in (None, "active"),
                        "gateway": name == default_interface, "dns_suffix": ""})
    return out


def parse_ip_addr(text: str, default_interface: str | None = None) -> list[dict]:
    """Linux `ip -o -4 addr show`; the state comes from `link` lines of `ip -o link` when given."""
    out = []
    for line in text.splitlines():
        found = re.match(r"^\d+:\s+(\S+?)(?:@\S+)?\s+inet (\d+\.\d+\.\d+\.\d+)", line)
        if found:
            out.append({"ip": found.group(2), "name": found.group(1), "description": "", "up": True,
                        "gateway": found.group(1) == default_interface, "dns_suffix": ""})
    return out


def _linux_down(text: str) -> set[str]:
    """Names of interfaces `ip -o link` reports as not up."""
    down = set()
    for line in text.splitlines():
        found = re.match(r"^\d+:\s+(\S+?)(?:@\S+)?:\s+<([^>]*)>.*\bstate (\S+)", line)
        if found and "UP" not in found.group(2).split(",") and found.group(3) == "DOWN":
            down.add(found.group(1))
    return down


def _source_toward(target: str) -> str | None:
    """The address this PC would send from. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((target, 9))
            return probe.getsockname()[0]
        except OSError:
            return None


def collect() -> list[dict]:
    """This PC's IPv4 addresses with their adapters. Never raises; may be short when a tool is missing."""
    found: list[dict] = []
    if osdep.WINDOWS:
        text = _run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-Command", POWERSHELL], 20)
        found = parse_powershell(text) if text else []
    elif osdep.macos():
        route = _run(["route", "-n", "get", "default"]) or ""
        interface = re.search(r"interface:\s*(\S+)", route)
        text = _run(["ifconfig"])
        found = parse_ifconfig(text, interface.group(1) if interface else None) if text else []
    else:
        route = _run(["ip", "-4", "route", "show", "default"]) or ""
        interface = re.search(r"default .*?dev (\S+)", route)
        text = _run(["ip", "-o", "-4", "addr", "show"])
        if text:
            found = parse_ip_addr(text, interface.group(1) if interface else None)
            down = _linux_down(_run(["ip", "-o", "link"]) or "")
            for item in found:
                item["up"] = item["name"] not in down
        else:
            text = _run(["ifconfig"])
            found = parse_ifconfig(text, interface.group(1) if interface else None) if text else []
    towards = _source_toward("192.0.2.1")
    if not found:  # no tool answered: what the sockets know
        import contextlib
        guesses = [towards]
        with contextlib.suppress(OSError, UnicodeError):
            guesses += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
        found = [{"ip": ip, "name": "", "description": "", "up": True, "gateway": ip == towards, "dns_suffix": ""}
                 for ip in dict.fromkeys(g for g in guesses if g)]
    for item in found:
        item["route_default"] = item["ip"] == towards
    return found


# --- telling them apart ---------------------------------------------------------------------------

def kind_of(address: str) -> str | None:
    """"tailscale" | "lan" | "loopback", or None for one that is never listened on."""
    try:
        found = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    if found in TAILSCALE:
        return "tailscale"
    if any(found in network for network in PRIVATE):
        return "lan"
    return "loopback" if found in LOOPBACK else None


def _is_virtual(item: dict) -> bool:
    return bool(VIRTUAL.search(f"{item.get('name', '')} {item.get('description', '')}"))


def _is_vpn(item: dict) -> bool:
    return bool(VPN.search(f"{item.get('name', '')} {item.get('description', '')}"))


def classify(table: list[dict]) -> list[dict]:
    """Every address of the table, judged. Keys: ip, kind (tailscale | lan | public), group
    (personal | vpn | tailscale | virtual | linklocal | public), label, warning, usable, recommended,
    adapter, description, up, gateway, dns_suffix. Sorted best first; at most one is `recommended`."""
    out = []
    for item in table:
        try:
            ip = ipaddress.IPv4Address(item["ip"])
        except (KeyError, ValueError):
            continue
        if ip.is_loopback or ip.is_unspecified:
            continue
        up, gateway = item.get("up", True) is True, bool(item.get("gateway") or item.get("route_default"))
        kind = kind_of(str(ip))
        name = item.get("name") or item.get("description") or ""
        note = None
        if ip in LINK_LOCAL:
            group, label = "linklocal", "자동 주소(169.254): 네트워크에 연결되지 않았습니다"
        elif kind is None:
            group, label = "public", "공인 주소로는 공유하지 않습니다"
        elif kind == "tailscale" or TAILNET.search(f"{item.get('name', '')} {item.get('description', '')}"):
            group, label = "tailscale", "Tailscale: 같은 Tailscale 네트워크의 사람만 열 수 있습니다(암호화됨)"
        elif _is_vpn(item):  # before "virtual": a VPN client's adapter calls itself a virtual adapter too
            group = "vpn"
            label = f"VPN{f' ({name})' if name else ''}: 같은 VPN에 연결한 사람만 열 수 있습니다"
        elif _is_virtual(item):
            group, label, note = "virtual", f"가상 어댑터{f' ({name})' if name else ''}", WARN_VIRTUAL
        else:
            group = "personal" if gateway else "lan"
            label = f"개인 PC 주소{f' ({name})' if name else ''}" if gateway else \
                f"같은 네트워크 주소{f' ({name})' if name else ''}: 기본 게이트웨이가 없는 어댑터입니다"
        if not up and group not in ("linklocal", "public"):
            note = (note + " · " if note else "") + "연결이 끊긴 어댑터입니다"
        out.append({"ip": str(ip), "kind": kind or "public", "group": group, "label": label, "warning": note,
                    "usable": kind is not None and group != "linklocal", "recommended": False,
                    "adapter": item.get("name", ""), "description": item.get("description", ""),
                    "up": up, "gateway": gateway, "dns_suffix": item.get("dns_suffix", "")})
    rank = {"personal": 0, "lan": 1, "vpn": 2, "tailscale": 3, "virtual": 4, "linklocal": 5, "public": 6}
    out = list({item["ip"]: item for item in out}.values())
    out.sort(key=lambda item: (not item["up"], rank[item["group"]], not item["gateway"], item["ip"]))
    best = next((item for item in out if item["usable"] and item["up"] and item["group"] in ("personal", "lan")), None)
    if best is None:  # no ordinary adapter: a VPN that holds the default route, then Tailscale
        best = next((item for item in out if item["usable"] and item["up"]
                     and (item["group"] == "tailscale" or (item["group"] == "vpn" and item["gateway"]))), None)
    if best is not None:
        best["recommended"] = True
        best["label"] += " · 권장"
    return out


_cache: tuple[float, list[dict]] | None = None


def candidates(fresh: bool = False) -> list[dict]:
    """The classified table, kept for a few seconds (reading it starts a program)."""
    global _cache
    if not fresh and _cache and time.monotonic() - _cache[0] < 5:
        return _cache[1]
    result = classify(collect())
    _cache = (time.monotonic(), result)
    return result


def default_address(items: list[dict]) -> str | None:
    """The address to use when the person chose none: the recommended one, never a virtual adapter."""
    return next((item["ip"] for item in items if item.get("recommended")), None)


# --- an address or name typed by the person ----------------------------------------------------------

HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
BAD_HOST = ("주소는 IP(예: 10.12.34.56) 또는 PC 이름(예: pc-name.company.local)만 적습니다. "
            "http://, 경로, 포트, 공백은 넣지 마세요.")


class BadHost(ValueError):
    pass


def clean_host(text) -> str:
    """The host to show in links: an IPv4 or IPv6 literal, or a host name. Format only; where it
    leads is not judged here. Raises BadHost with words for the screen."""
    if not isinstance(text, str):
        raise BadHost(BAD_HOST)
    host = text.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host or len(host) > 253 or not host.isascii() or not host.isprintable() \
            or any(c in host for c in " \t/\\?#@&=+,;\"'<>`|*^~{}()!$") or "%" in host:
        raise BadHost(BAD_HOST)
    if ":" in host:  # an IPv6 literal, or a port: only a whole literal passes
        try:
            found = ipaddress.IPv6Address(host)
        except ValueError:
            raise BadHost("주소에 포트(:번호)는 넣지 않습니다. 포트는 아래 '포트' 칸에 적습니다.") from None
        if found.ipv4_mapped or found.is_unspecified:
            raise BadHost(BAD_HOST)
        return found.compressed
    if re.fullmatch(r"[0-9.]+", host):  # digits and dots mean an IPv4 literal, written in full
        try:
            found = ipaddress.IPv4Address(host)
        except ValueError:
            raise BadHost(BAD_HOST) from None
        if found.is_unspecified or found.is_multicast or found.is_reserved or str(found) != host.lstrip():
            raise BadHost("사용할 수 없는 주소입니다.")
        return str(found)
    name = host[:-1] if host.endswith(".") else host
    labels = name.split(".")
    if not all(HOST_LABEL.fullmatch(label) for label in labels) or re.fullmatch(r"0[xX][0-9a-fA-F]+|[0-9]+", labels[-1]):
        raise BadHost(BAD_HOST)
    return name.lower()


def host_warnings(host: str, local: list[dict]) -> list[str]:
    """What to tell the person about a host they typed (never a reason to refuse it)."""
    notes = []
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return notes
    if ip.version == 4:
        if ip.is_loopback:
            notes.append("이 PC 안에서만 열리는 주소입니다. 다른 사람은 열 수 없습니다.")
        elif ip in LINK_LOCAL:
            notes.append("자동 주소(169.254)입니다. 가상 어댑터 주소일 수 있습니다. 다른 사람은 열 수 없습니다.")
        elif ip in DOCKER_RANGE:
            notes.append("가상 어댑터 주소일 수 있습니다. 172.16~172.31 대역은 Docker·WSL·Hyper-V가 자주 씁니다.")
        elif not any(item["ip"] == str(ip) for item in local):
            notes.append("이 PC의 어댑터에는 없는 주소입니다. 네트워크가 이 주소를 이 PC로 연결해 주는지 확인하세요.")
    elif ip.is_loopback or ip.is_link_local:
        notes.append("이 PC 안에서만 열리는 주소입니다. 다른 사람은 열 수 없습니다.")
    else:
        notes.append("IPv6 주소입니다. 이 PC의 공유는 IPv4로만 열리므로, 네트워크가 이 주소를 이 PC의 IPv4로 연결해 줄 때만 열립니다.")
    return notes


def url_host(host: str) -> str:
    """The host as it stands in a URL (an IPv6 literal gets brackets)."""
    return f"[{host}]" if ":" in host else host
