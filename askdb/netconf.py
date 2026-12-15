"""설정 › 네트워크: the proxy used for collecting websites.

`settings.json` holds the mode, the address and the direct list; "user:password" is in the vault only,
bound to the address. git, OpenCode and the model connection do not read any of this.
"""
from __future__ import annotations

import re

from . import vault

REF = "proxy"
MODES = ("auto", "manual", "off")


def defaults() -> dict:
    return {"mode": "auto", "address": "", "no_proxy": ""}


def check_address(value) -> str:
    """"host:port" ("http://" in front is dropped). The input is never quoted: it may hold a password."""
    text = value.strip() if isinstance(value, str) else None
    if text == "":
        return ""
    found = text and re.fullmatch(r"(?:https?://)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+):(\d{1,5})/?", text)
    if not found or len(text) > 260 or not 0 < int(found[2]) < 65536:
        raise ValueError("프록시 주소는 호스트:포트 형식입니다(예: proxy.example.com:8080). "
                         "아이디·비밀번호는 아래 칸에 따로 적습니다.")
    return f"{found[1].lower()}:{int(found[2])}"


def check_no_proxy(value) -> str:
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError("직접 접속할 주소는 2000자까지입니다.")
    items = [item for item in re.split(r"[,;\s]+", value) if item]
    if not all(re.fullmatch(r"[\w.*:\[\]-]+", item) for item in items):
        raise ValueError("직접 접속할 주소는 호스트 이름이나 .도메인을 쉼표로 나눠 적습니다.")
    return ", ".join(items)


def bypassed(host: str, port: int, listed: str) -> bool:
    """Whether the direct list names the host: the name itself or a parent domain, with or without :port."""
    host = host.rstrip(".").lower()
    for item in filter(None, listed.lower().split(", ")):
        name, colon, number = item.rpartition(":")
        if not (colon and number.isdigit() and (name.endswith("]") or ":" not in name)):
            name, number = item, ""
        name = name.strip("[]")
        if name == "*":
            return True
        name = name.removeprefix("*").lstrip(".")
        if (not number or int(number) == port) and name and (host == name or host.endswith("." + name)):
            return True
    return False


def check_credentials(user, password) -> str:
    """The vault value."""
    if not isinstance(user, str) or not isinstance(password, str) or not user or ":" in user \
            or len(user) + len(password) > 1000 or any(ord(c) < 32 or ord(c) == 127 for c in user + password):
        raise ValueError("프록시 아이디는 콜론(:) 없이 적고, 아이디와 비밀번호는 줄바꿈 없이 1000자까지입니다.")
    return f"{user}:{password}"


def load_section(data) -> dict:
    out = defaults()
    if not isinstance(data, dict):
        return out
    if data.get("mode") in MODES:
        out["mode"] = data["mode"]
    for key, check in (("address", check_address), ("no_proxy", check_no_proxy)):
        try:
            out[key] = check(data.get(key, ""))
        except ValueError:
            pass
    return out


def stored(address: str) -> str | None:
    """"user:password" kept for this address, else None."""
    try:
        value = vault.get(REF, address)
    except vault.VaultError:
        return None  # it was given for another address: never sent to this one
    if value:
        vault.remember(value.partition(":")[2])
    return value


def current() -> dict:
    from .backends import load_settings

    section = load_settings()[0]["proxy"]
    return {**section, "userpass": stored(section["address"]) if section["mode"] == "manual" else None}
