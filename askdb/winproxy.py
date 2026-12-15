"""Windows only: 자동 구성 스크립트(PAC) and 자동 검색(WPAD), answered by WinHTTP.

A plain fixed proxy is not handled here: `urllib.request` reads that one from the registry. Proxy
variables, when set, come first, so nothing here runs then. The script is given only
scheme://host:port of the address, and Windows credentials are never sent to fetch it.
"""
from __future__ import annotations

import ctypes
import re
import time
import urllib.request
from ctypes import wintypes

from . import osdep

NO_PROXY_TYPE, NAMED_PROXY_TYPE = 1, 3  # WINHTTP_ACCESS_TYPE_*
AUTO_DETECT, CONFIG_URL = 0x1, 0x2  # WINHTTP_AUTOPROXY_*
DETECT_DHCP, DETECT_DNS = 0x1, 0x2  # WINHTTP_AUTO_DETECT_TYPE_*
KEEP_SECONDS = 60  # asking can take seconds, and a crawl asks before every page
FAILED = ("Windows의 자동 구성 스크립트(PAC)로 프록시를 알아내지 못해 직접 접속합니다. "
          "설정 › 네트워크에 프록시를 직접 입력할 수 있습니다")
_kept: dict[tuple, tuple] = {}


class IEConfig(ctypes.Structure):  # WINHTTP_CURRENT_USER_IE_PROXY_CONFIG
    # the strings are c_void_p, not LPWSTR: the pointer itself is needed to free it
    _fields_ = [("fAutoDetect", wintypes.BOOL), ("lpszAutoConfigUrl", ctypes.c_void_p),
                ("lpszProxy", ctypes.c_void_p), ("lpszProxyBypass", ctypes.c_void_p)]


class Options(ctypes.Structure):  # WINHTTP_AUTOPROXY_OPTIONS
    _fields_ = [("dwFlags", wintypes.DWORD), ("dwAutoDetectFlags", wintypes.DWORD),
                ("lpszAutoConfigUrl", ctypes.c_wchar_p), ("lpvReserved", ctypes.c_void_p),
                ("dwReserved", wintypes.DWORD), ("fAutoLogonIfChallenged", wintypes.BOOL)]


class Info(ctypes.Structure):  # WINHTTP_PROXY_INFO
    _fields_ = [("dwAccessType", wintypes.DWORD), ("lpszProxy", ctypes.c_void_p),
                ("lpszProxyBypass", ctypes.c_void_p)]


def _load():
    """(winhttp, kernel32) with every signature declared: a handle is wider than the default int."""
    winhttp, kernel32 = ctypes.WinDLL("winhttp.dll"), ctypes.WinDLL("kernel32.dll")
    handle, text, number = ctypes.c_void_p, ctypes.c_wchar_p, wintypes.DWORD
    for function, result, arguments in (
            (winhttp.WinHttpOpen, handle, [text, number, text, text, number]),
            (winhttp.WinHttpCloseHandle, wintypes.BOOL, [handle]),
            (winhttp.WinHttpSetTimeouts, wintypes.BOOL, [handle, *[ctypes.c_int] * 4]),
            (winhttp.WinHttpGetIEProxyConfigForCurrentUser, wintypes.BOOL, [ctypes.POINTER(IEConfig)]),
            (winhttp.WinHttpGetProxyForUrl, wintypes.BOOL,
             [handle, text, ctypes.POINTER(Options), ctypes.POINTER(Info)]),
            (kernel32.GlobalFree, handle, [handle])):
        function.restype, function.argtypes = result, arguments
    return winhttp, kernel32


def _take(kernel32, pointer) -> str:
    """The text WinHTTP allocated, which is then freed."""
    if not pointer:
        return ""
    try:
        return ctypes.wstring_at(pointer)
    finally:
        kernel32.GlobalFree(pointer)


def _pick(listed: str, scheme: str) -> str:
    """"host:port" for the scheme out of "a:80;b:80" or "http=a:80;https=b:80"."""
    bare = ""
    for item in filter(None, re.split(r"[;\s]+", listed)):
        kind, equals, value = item.partition("=")
        if equals and kind.lower() == scheme:
            return value
        if not equals:
            bare = bare or item
    return bare


def _ask(scheme: str, url: str) -> tuple[str | None, str]:
    winhttp, kernel32 = _load()
    ie = IEConfig()
    if not winhttp.WinHttpGetIEProxyConfigForCurrentUser(ctypes.byref(ie)):
        return None, ""
    script = _take(kernel32, ie.lpszAutoConfigUrl)
    fixed = _take(kernel32, ie.lpszProxy)
    _take(kernel32, ie.lpszProxyBypass)
    if not (ie.fAutoDetect or script):
        return None, ""
    failed = None, FAILED if script and not fixed else ""  # 자동 검색 alone often finds nothing: no news
    session = winhttp.WinHttpOpen("askdb", NO_PROXY_TYPE, None, None, 0)
    if not session:
        return failed
    try:
        winhttp.WinHttpSetTimeouts(session, 5000, 5000, 5000, 5000)
        flags = (AUTO_DETECT if ie.fAutoDetect else 0) | (CONFIG_URL if script else 0)
        options = Options(flags, DETECT_DHCP | DETECT_DNS if ie.fAutoDetect else 0, script or None, None, 0, False)
        info = Info()
        if not winhttp.WinHttpGetProxyForUrl(session, url, ctypes.byref(options), ctypes.byref(info)):
            return failed
        listed = _take(kernel32, info.lpszProxy)
        _take(kernel32, info.lpszProxyBypass)
        if info.dwAccessType == NO_PROXY_TYPE:
            return "", ""
        value = _pick(listed, scheme) if info.dwAccessType == NAMED_PROXY_TYPE else ""
        return value, ""
    finally:
        winhttp.WinHttpCloseHandle(session)


def lookup(scheme: str, host: str, port: int) -> tuple[str | None, str]:
    """(answer, note). answer: "host:port" the script names, "" when it says direct, None when it has
    nothing to say (the ordinary reading of the settings applies). note: why that reading may be direct."""
    if not osdep.WINDOWS or urllib.request.getproxies_environment():
        return None, ""
    key = (scheme, host, port)
    kept = _kept.get(key)
    if kept and time.monotonic() - kept[0] < KEEP_SECONDS:
        return kept[1]
    name = f"[{host}]" if ":" in host else host
    try:
        answer = _ask(scheme, f"{scheme}://{name}:{port}/")
    except (OSError, AttributeError, ctypes.ArgumentError):
        answer = None, ""
    _kept[key] = (time.monotonic(), answer)
    return answer
