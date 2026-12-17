"""Web server: 설정 › 공유 › 접속 주소 (this run's real port, and opening askdb from another PC).

`GET /api/access` says where this askdb answers now: `http://127.0.0.1:<port>/` and, when access from
other PCs is on, `http://<this PC's real address>:<port>/`. Changing the switch or the address takes
effect when askdb restarts (`POST /api/access/restart`, when nothing is running); a new access key works
at once and signs every other PC out. Only a request from this PC itself may see the key or change anything.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from starlette.routing import Route

from . import lanaccess, netaddr, reach
from .control import local_child

NEEDS_CONSENT = "안내를 확인하고 동의해야 켤 수 있습니다."
FROM_HERE_ONLY = "이 설정은 askdb를 켠 PC에서만 바꿀 수 있습니다."
NOT_HERE = "서버(원격) 연결에서는 다른 PC에서 열기를 쓰지 않습니다. 이 PC에서 직접 연 askdb(웹 화면·데스크톱 앱)에서만 됩니다."
WARNINGS = [
    "켜면 같은 네트워크의 다른 PC가 이 PC의 askdb를 열 수 있습니다. 이 PC의 프로젝트·대화·위키를 모두 보고 바꿀 수 있습니다.",
    "주소에는 접속 키가 들어 있습니다. 키를 아는 사람만 열 수 있으니 믿을 수 있는 사람에게만 보내세요.",
    lanaccess.PLAIN_HTTP,
    "askdb를 다시 시작해야 적용됩니다. Windows 방화벽이나 조직 정책이 막으면 다른 PC에서 열리지 않습니다.",
]


def routes(ctx) -> list:
    def why_not() -> str | None:
        return None if local_child(ctx.control) else NOT_HERE

    def local(request) -> bool:
        return lanaccess.arrived_locally(request.scope)

    def view(request) -> dict:
        gate, port = request.app.state.lan, request.app.state.port
        conf, why = lanaccess.settings(), why_not()
        found = [] if why else netaddr.candidates()
        mine = local(request)
        choices = [{key: item.get(key) for key in ("ip", "label", "warning", "usable", "recommended", "group",
                                                  "adapter", "gateway", "up")} for item in found]
        wanted = lanaccess.choose(conf, found) if conf["enabled"] and not why else None
        running = gate.bound if gate.on else None
        return {
            "allowed": why is None, "why": why, "from_here": mine,
            "port": port, "local_url": f"http://127.0.0.1:{port}/" if port else None,
            "enabled": conf["enabled"], "address": conf["address"], "typed_host": lanaccess.typed_host(),
            "choices": choices, "all": lanaccess.ALL,
            "running": gate.on, "bound": running, "urls": list(gate.urls),
            "open_urls": [f"{url}remote#{gate.key}" for url in gate.urls] if mine and gate.on else [],
            "pending": (conf["enabled"] != gate.on) or (gate.on and wanted not in (None, running)),
            "problem": gate.problem, "warnings": WARNINGS, "warn_all": lanaccess.WARN_ALL,
            "firewall": lanaccess.FIREWALL.format(port=gate.port or port),
            "firewall_lines": reach.firewall_lines(gate.port or port), "platform": reach.platform(),
            "loopback_only": reach.LOOPBACK_ONLY, "plain_http": lanaccess.PLAIN_HTTP,
        }

    def must_be_here(request) -> None:
        if why := why_not():
            raise ctx.ApiError(403, why, "forbidden")
        if not local(request):
            raise ctx.ApiError(403, FROM_HERE_ONLY, "forbidden")

    @ctx.api
    async def show(request):
        return await ctx.blocking(view, request)

    @ctx.api
    async def put(request):
        must_be_here(request)
        data = await ctx.body(request)
        conf = lanaccess.settings()
        enabled = ctx.boolean(data, "enabled", conf["enabled"])
        if enabled and not conf["enabled"] and not ctx.boolean(data, "consent", False):
            raise ctx.ApiError(400, NEEDS_CONSENT, "consent")
        address = data.get("address", conf["address"])
        if address is not None and address != lanaccess.ALL:
            found = await ctx.blocking(netaddr.candidates, True)
            if address not in {item["ip"] for item in found if item.get("usable")}:
                raise ctx.ApiError(400, "이 PC의 사내(사설)·Tailscale 주소 중에서 고르세요. 169.254·공인 주소는 쓰지 않습니다.",
                                   "bad_request")
        await ctx.blocking(lanaccess.save, {"enabled": enabled, "address": address})
        return await ctx.blocking(view, request)

    def probe(request) -> dict:
        """Connect from this PC to the address other PCs would use; what it proves and what it cannot."""
        gate, port = request.app.state.lan, request.app.state.port
        conf, found = lanaccess.settings(), netaddr.candidates(True)
        if not gate.on:
            listed = reach.blockers(bound=None, host=None, target=None, port=port, found=found, loopback_only=True)
            if conf["enabled"]:
                listed.insert(1, "켜 두었지만 askdb를 다시 시작해야 적용됩니다.")
            return {"ok": False, "blockers": listed,
                    "message": "지금은 이 PC 안(127.0.0.1)에서만 열려 있어 다른 PC가 접속할 수 없습니다."}
        bound = "0.0.0.0" if gate.bound == lanaccess.ALL else gate.bound
        where = urlsplit(gate.urls[0])
        host, there = where.hostname, where.port or gate.port
        target, why = reach.connect(host, there)
        listed = reach.blockers(bound=bound, host=host, target=target, port=there, found=found)
        if target is None:
            return {"ok": False, "message": why, "blockers": listed}
        if reach.get_root(target, there, host) is None:
            return {"ok": False, "blockers": listed,
                    "message": f"{host}:{there} 에 연결은 되었지만 답이 오지 않습니다. 방화벽이 이 연결을 막고 있을 가능성이 큽니다"
                               " (아래 방화벽 안내를 보세요). 다른 프로그램이 이 포트를 잡고 있을 수도 있습니다."}
        return {"ok": True, "blockers": listed, "message": f"이 PC에서 {host}:{there} 로 연결되어 askdb가 답했습니다. {reach.SAID}"}

    @ctx.api
    async def selftest(request):
        must_be_here(request)
        return await ctx.blocking(probe, request)

    @ctx.api
    async def new_key(request):
        must_be_here(request)
        conf = await ctx.blocking(lanaccess.save, {"key": lanaccess.new_key()})
        gate = request.app.state.lan
        if gate.on:  # new sign-ins need the new key, and every PC signed in with the old one is out at once
            gate.renew(conf["key"])
        return await ctx.blocking(view, request)

    @ctx.api
    async def restart(request):
        must_be_here(request)
        busy = ctx.activity()
        if busy:
            raise ctx.ApiError(409, "작업이 끝난 뒤에 다시 시작하세요.", "busy", activity=busy)
        ctx.maintenance["closing"] = True
        ctx.restart()
        return {"restart": True}

    return [Route("/api/access", show), Route("/api/access", put, methods=["PUT"]),
            Route("/api/access/key", new_key, methods=["POST"]),
            Route("/api/access/selftest", selftest, methods=["POST"]),
            Route("/api/access/restart", restart, methods=["POST"])]
