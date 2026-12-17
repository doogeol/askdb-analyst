"""Tailscale on this PC, only looked at (설정 › 접속 및 공유 › 테일스케일 모드).

askdb never installs, downloads, signs in, starts, stops or configures Tailscale (no `up`, `set`,
`serve`, `funnel`, `login`). It runs one read-only command, `tailscale status --json`, and reads the
answer; without the program it falls back to an address of the Tailscale range (100.64.0.0/10) that one
of this PC's adapters holds. `parse_status` is a pure function of the command's text, so it is tested
with made-up answers.

Result keys: state (running | stopped | needs_login | missing | no_address | unknown_cli), ip, name
(the MagicDNS name, without the final dot), tailnet, message (what the screen says), next_step (what the
person does, one sentence).
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import shutil
import subprocess
import time

from . import netaddr, osdep

MISSING = "이 PC에 Tailscale이 없습니다. Tailscale을 직접 설치하고 로그인한 뒤 다시 보세요."
STOPPED = "Tailscale이 꺼져 있습니다. 작업 표시줄(메뉴 막대)의 Tailscale에서 Connect를 누르세요."
NEEDS_LOGIN = "Tailscale에 로그인되어 있지 않습니다. Tailscale 앱에서 직접 로그인하세요."
NO_ADDRESS = "Tailscale은 켜져 있지만 이 PC에 Tailscale 주소(100.x)가 아직 없습니다. 잠시 뒤 다시 보세요."
UNREADABLE = "Tailscale의 상태를 읽지 못했습니다. Tailscale 앱이 켜져 있고 로그인되어 있는지 확인한 뒤 다시 보세요."
NO_CLI = ("Tailscale 주소는 찾았지만 Tailscale 프로그램(tailscale)을 찾지 못해 이름은 모릅니다. "
          "링크에는 Tailscale 주소(IP)를 씁니다.")
NOTE = ("Tailscale이 기기 사이 경로를 암호화합니다. 페이지 자체는 HTTP라서 tailnet 안의 기기는 링크만 있으면 볼 수 있습니다. "
        "Funnel·ACL은 askdb가 건드리지 않습니다.")
WHO = "열 수 있는 사람: 내 tailnet(같은 Tailscale 네트워크)에 로그인된 기기"
SECONDS = 5

STATES = {  # BackendState -> (state, text)
    "Stopped": ("stopped", STOPPED),
    "NeedsLogin": ("needs_login", NEEDS_LOGIN),
    "NeedsMachineAuth": ("needs_login", "이 PC가 tailnet 관리자의 승인을 기다리고 있습니다. tailnet 관리자에게 이 PC의 승인을 요청하세요."),
    "Starting": ("no_address", "Tailscale이 연결하는 중입니다. 잠시 뒤 다시 보세요."),
    "NoState": ("no_address", "Tailscale이 아직 준비되지 않았습니다. 잠시 뒤 다시 보세요."),
}
FIRST = {"stopped": "작업 표시줄(메뉴 막대)의 Tailscale에서 Connect를 누르세요.",
         "needs_login": "Tailscale 앱에서 직접 로그인하세요.",
         "missing": "Tailscale을 직접 설치하고 로그인한 뒤 다시 보세요.",
         "no_address": "잠시 뒤 다시 보세요.", "unknown_cli": "", "running": ""}


def result(state: str, message: str, ip=None, name=None, tailnet=None) -> dict:
    return {"state": state, "ip": ip, "name": name, "tailnet": tailnet, "message": message, "next_step": FIRST.get(state, ""),
            "note": NOTE, "who": WHO}


def pick_ip(addresses) -> str | None:
    """The IPv4 of the Tailscale range among `TailscaleIPs` (the list also holds an IPv6 one)."""
    for item in addresses if isinstance(addresses, list) else []:
        with contextlib.suppress(ValueError):
            found = ipaddress.ip_address(str(item))
            if found.version == 4 and found in netaddr.TAILSCALE:
                return str(found)
    return None


def pick_name(dns) -> str | None:
    """The MagicDNS name without its final dot, when it is a host name."""
    if not isinstance(dns, str) or not dns.strip():
        return None
    try:
        name = netaddr.clean_host(dns.strip().rstrip("."))
    except netaddr.BadHost:
        return None
    return None if name.replace(".", "").isdigit() or ":" in name else name


def parse_status(text) -> dict:
    """`tailscale status --json` -> the result. Never raises; nothing readable is state no_address."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return result("no_address", UNREADABLE)
    if not isinstance(data, dict):
        return result("no_address", UNREADABLE)
    backend = data.get("BackendState")
    me = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    net = data.get("CurrentTailnet") if isinstance(data.get("CurrentTailnet"), dict) else {}
    tailnet = net.get("Name") or net.get("MagicDNSSuffix") or data.get("MagicDNSSuffix")
    tailnet = tailnet if isinstance(tailnet, str) and tailnet.strip() else None
    if backend in STATES:
        state, words = STATES[backend]
        return result(state, words, tailnet=tailnet)
    if backend != "Running":
        return result("no_address", UNREADABLE)
    ip = pick_ip(me.get("TailscaleIPs") or data.get("TailscaleIPs"))
    if ip is None:
        return result("no_address", NO_ADDRESS, tailnet=tailnet)
    return result("running", "Tailscale이 연결되어 있습니다.", ip, pick_name(me.get("DNSName")), tailnet)


# --- reading the real one ---------------------------------------------------------------------------

def program() -> str | None:
    """The `tailscale` command: on PATH, else where the installers put it."""
    found = shutil.which("tailscale")
    if found:
        return found
    places = []
    if osdep.WINDOWS:
        for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            if os.environ.get(key):
                places.append(os.path.join(os.environ[key], "Tailscale", "tailscale.exe"))
        places.append(r"C:\Program Files\Tailscale\tailscale.exe")
    elif osdep.macos():
        places.append("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    return next((place for place in dict.fromkeys(places) if os.path.isfile(place)), None)


def _status_text(command: str) -> str | None:
    """The command's output (it answers with JSON even when Tailscale is stopped), or None."""
    options = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if osdep.WINDOWS else {}
    try:
        done = subprocess.run([command, "status", "--json"], capture_output=True, timeout=SECONDS,
                              stdin=subprocess.DEVNULL, **options)
    except (OSError, subprocess.SubprocessError):
        return None
    text = done.stdout.decode("utf-8", errors="replace").lstrip("\ufeff").strip()
    return text or None


def from_interface() -> dict | None:
    """A Tailscale-range address of one of this PC's adapters, when the program cannot be asked."""
    for item in netaddr.candidates():
        if item["group"] == "tailscale" and item["usable"] and item["up"]:
            return result("unknown_cli", NO_CLI, item["ip"])
    return None


_cache: tuple[float, dict] | None = None


def status(fresh: bool = False) -> dict:
    """The state of Tailscale on this PC, kept for a few seconds (reading it starts a program)."""
    global _cache
    if not fresh and _cache and time.monotonic() - _cache[0] < SECONDS:
        return _cache[1]
    command = program()
    if command is None:
        found = from_interface() or result("missing", MISSING)
    else:
        text = _status_text(command)
        found = parse_status(text) if text else (from_interface() or result("stopped", STOPPED))
        if found["state"] == "no_address" and found["message"] == UNREADABLE and (alt := from_interface()):
            found = alt
    _cache = (time.monotonic(), found)
    return found


def usable(found: dict) -> bool:
    """Whether links can be served on this answer: an address is known (the name is a bonus)."""
    return found["state"] in ("running", "unknown_cli") and bool(found["ip"])


def host_of(found: dict, choice: str = "name") -> str | None:
    """What links say: the MagicDNS name when known and asked for, else the Tailscale address."""
    if not usable(found):
        return None
    return found["name"] if choice != "ip" and found.get("name") else found["ip"]
