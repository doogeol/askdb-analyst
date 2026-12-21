"""Web server: 설정 › 네트워크 (proxy). `ctx` is built by `web.create_app`.

No answer carries the proxy user or password; only whether they are kept.
"""
from __future__ import annotations

import socket
import ssl
import time
import urllib.request
from urllib.parse import urljoin, urlsplit

from starlette.routing import Route

from . import backends, netconf, osdep, vault, website, winproxy

DEFAULT_URL = "https://docs.zephyrproject.org/latest/"
CHECK_SECONDS = 20


def detected() -> dict:
    """What 자동 finds now: host:port only, never the credentials a variable may carry."""
    found = urllib.request.getproxies()
    out = {}
    for scheme in ("http", "https"):
        value = (found.get(scheme) or "").strip()
        try:
            parts = urlsplit(value if "://" in value else "http://" + value)
            name, port = parts.hostname, parts.port or 80
            if "@" in parts.path + parts.query + parts.fragment:  # the "host" is a piece of a password
                raise ValueError
            out[scheme] = (f"[{name}]:{port}" if ":" in name else f"{name}:{port}") if value else None
        except (ValueError, TypeError):
            out[scheme] = "읽을 수 없는 값"
    return out


def found() -> dict:
    """What 자동 would use for a public https site now; "script": a PAC script or 자동 검색 decided it."""
    answer, note = winproxy.lookup("https", urlsplit(DEFAULT_URL).hostname, 443)
    if answer is None:
        now = detected()
        return {"proxy": now["https"] or now["http"], "script": False, "note": note}
    return {"proxy": answer or None, "script": True, "note": note}


def view() -> dict:
    settings, error = backends.load_settings()
    section = settings["proxy"]
    kept = vault.describe(netconf.REF)
    return {**section, "detected": detected(), "found": found(), "windows": osdep.WINDOWS,
            "default_url": DEFAULT_URL, "error": error,
            "secret": {"present": kept["present"] and kept["origin"] == section["address"]}}


def _form(data: dict, saved: dict) -> tuple[dict, str | None]:
    """(section, newly typed "user:password")."""
    mode = data.get("mode")
    if mode not in netconf.MODES:
        raise ValueError("프록시 방식은 auto, manual, off 중 하나입니다.")
    section = {"mode": mode, "address": netconf.check_address(data.get("address", saved["address"])),
               "no_proxy": netconf.check_no_proxy(data.get("no_proxy", saved["no_proxy"]))}
    if mode == "manual" and not section["address"]:
        raise ValueError("프록시 주소를 적으세요.")
    user, password = data.get("user", ""), data.get("password", "")
    typed = netconf.check_credentials(user, password) if user or password else None
    if typed and not section["address"]:
        raise ValueError("프록시 주소를 적으세요.")
    return section, typed


def save(data: dict) -> None:
    settings, error = backends.load_settings()
    if error:
        raise ValueError(error)
    saved = settings["proxy"]
    section, typed = _form(data, saved)
    try:
        if typed:
            vault.put(netconf.REF, "basic", section["address"], typed, use="proxy", label="프록시")
            vault.remember(data.get("password"))
        elif data.get("clear") is True or section["address"] != saved["address"]:
            vault.drop(netconf.REF)
    except vault.VaultError:
        raise ValueError("프록시 비밀번호를 저장하지 못했습니다.") from None
    with backends.settings_lock:  # read again: a proof written meanwhile stays
        fresh, error = backends.load_settings()
        if error:
            raise ValueError(error)
        backends.save_settings({**fresh, "proxy": section})


def _get(url: str) -> str:
    """The safety checks of collecting a website; says which way it went and what came back."""
    seen = set()
    while True:
        url = website.normalize(url)
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
        network = website.probe(host, port, parts.scheme)
        proxy = website.proxy_for(parts.scheme, host, port) if network == "public" else None
        way = f"프록시 {proxy.shown} 를 거쳐" if proxy else "프록시 없이 직접"
        response = website.fetch(url, network, time.monotonic() + CHECK_SECONDS)
        location = response.headers.get("Location")
        if response.status in (301, 302, 303, 307, 308) and location and len(seen) < website.MAX_HOPS:
            seen.add(url)
            url = urljoin(url, location)
            continue
        if response.status != 200:
            raise RuntimeError(f"{way} 서버까지 갔지만 HTTP {response.status} 로 답했습니다.")
        return f"{way} 접속했습니다 (HTTP 200)."


def check(data: dict) -> dict:
    """Tries the values on the screen, saved or not."""
    saved = backends.load_settings()[0]["proxy"]
    section, typed = _form(data, saved)
    url = data.get("url") or DEFAULT_URL
    if not isinstance(url, str) or len(url) > website.MAX_URL:
        raise ValueError("확인할 주소가 올바르지 않습니다.")
    if typed:
        vault.remember(typed)
        vault.remember(data.get("password"))
    userpass = typed or (None if data.get("clear") is True else netconf.stored(section["address"]))
    token = website._PROXY.set({**section, "userpass": userpass})
    ok, message = False, ""
    try:
        ok, message = True, _get(url.strip())
    except website.ProxyError as exc:
        message = f"{exc}"
    except website.Unresolvable as exc:
        message = f"DNS에서 이름을 찾지 못했습니다. {exc}"
    except ssl.SSLCertVerificationError as exc:
        message = f"인증서를 확인하지 못했습니다 ({exc.verify_message}). 네트워크가 HTTPS를 검사한다면 조직 인증서가 이 PC에 설치돼 있어야 합니다."
    except (TimeoutError, socket.timeout):
        message = "시간 안에 응답이 없습니다."
    except (OSError, website.http.client.HTTPException) as exc:
        message = f"접속하지 못했습니다 ({type(exc).__name__})."
        if section["mode"] == "auto":
            parts = urlsplit(url.strip())
            note = winproxy.lookup(parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))[1]
            message += f" {note}" if note else ""
    except (ValueError, RuntimeError) as exc:
        message = str(exc)
    finally:
        website._PROXY.reset(token)
    return {"ok": ok, "message": vault.scrub(message)}


def routes(ctx) -> list:
    @ctx.api
    async def show_proxy(request):
        return await ctx.blocking(view)

    @ctx.api
    async def put_proxy(request):
        data = await ctx.body(request)
        try:
            save(data)  # no await: another change of the settings file cannot come between
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return await ctx.blocking(view)

    @ctx.api
    async def check_proxy(request):
        data = await ctx.body(request)
        try:
            return await ctx.blocking(check, data)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None

    @ctx.api
    async def show_live(request):
        from . import webrender

        settings = (await ctx.blocking(backends.load_settings))[0]
        found = await ctx.blocking(webrender.find, True)
        installed = await ctx.blocking(webrender.installed)
        render = {"available": found is not None, "browser": found.label if found else None,
                  "message": None if found else webrender.NO_BROWSER, "page_seconds": int(webrender.page_time()),
                  "start_seconds": webrender.start_seconds(), "start_default": webrender.START_DEFAULT,
                  "start_min": webrender.START_MIN, "start_max": webrender.START_MAX,
                  "start_set": settings.get("browser_start_seconds"), "choice": settings.get("render_browser"),
                  "installed": [{"choice": one.choice, "label": one.label} for one in installed if one.choice],
                  "last_check": await ctx.blocking(webrender.last_check)}
        return {"ceiling": settings["live_ceiling"], "highest": backends.LIVE_CEILING, "lowest": backends.LIVE_FLOOR,
                "defaults": {"pages": None, "requests": None, "seconds": None, "mb": 20}, "web_chars": 120_000,
                "render": render}

    @ctx.api
    async def put_live(request):
        data = await ctx.body(request)
        names = {"ceiling": "live_ceiling", "start_seconds": "browser_start_seconds", "browser": "render_browser"}
        changes = {name: data[key] for key, name in names.items() if key in data}  # only what was given changes
        if not changes:
            raise ctx.ApiError(400, "바꿀 항목(ceiling, start_seconds, browser)이 없습니다.")
        try:
            backends.update_settings(changes)  # no await before it is written
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return await show_live(request)

    @ctx.api
    async def run_browser_check(request):
        """The self-test starts the browser of this PC (web.FROM_HERE_ONLY); a run already going answers 409."""
        from . import webrender

        try:
            return await ctx.blocking(webrender.diagnose)
        except webrender.Busy as exc:
            raise ctx.ApiError(409, str(exc)) from None

    @ctx.api
    async def show_browser_check(request):
        from . import webrender

        return await ctx.blocking(webrender.last_check) or {"none": True}

    return [Route("/api/settings/proxy", show_proxy, methods=["GET"]),
            Route("/api/settings/live", show_live, methods=["GET"]),
            Route("/api/settings/live", put_live, methods=["PUT"]),
            Route("/api/settings/live/browser-check", run_browser_check, methods=["POST"]),
            Route("/api/settings/live/browser-check", show_browser_check, methods=["GET"]),
            Route("/api/settings/proxy", put_proxy, methods=["PUT"]),
            Route("/api/settings/proxy/check", check_proxy, methods=["POST"])]
