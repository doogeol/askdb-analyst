"""Fixes from the security review of the external tools: other PCs, what is shown before 허용, 자동 실행,
일반 대화, inherited environment values and the time limit of a call."""
import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from starlette.testclient import TestClient

from askdb import ext_registry as registry
from askdb import ext_runtime, web, web_ext
from askdb.ext_registry import RegistryError
from test_ext_registry import add, fetch, ready, server
from test_ext_runtime import audit_text, clean_state, expose, inner, project, served, text_of, waiting  # noqa: F401
from test_security_085 import LAN, PORT, TOKEN, enter, gate

HERE = f"http://127.0.0.1:{PORT}"
CHANGES = [("POST", "/servers"), ("PUT", "/servers/m1"), ("DELETE", "/servers/m1"), ("POST", "/servers/m1/fetch"),
           ("POST", "/servers/m1/ack"), ("POST", "/servers/m1/revoke"), ("PUT", "/servers/m1/mode"),
           ("PUT", "/servers/m1/secret"), ("POST", "/import/scan"), ("POST", "/import"), ("POST", "/skills/preview"),
           ("POST", "/skills"), ("POST", "/skills/k1/consent"), ("POST", "/skills/k1/refresh"), ("PUT", "/skills/k1"),
           ("DELETE", "/skills/k1"), ("POST", "/backup")]
FILE_READS = ["/import/candidates", "/skills/k1/text", "/export"]


def test_another_pc_changes_nothing_of_the_external_tools(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    with TestClient(app, base_url=LAN) as c:
        enter(c)
        for method, path in [*CHANGES, *[("GET", p) for p in FILE_READS]]:
            reply = c.request(method, "/api/ext" + path, json=None if method == "GET" else {},
                              headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
        assert c.get("/api/ext").status_code == 200
        assert c.get("/api/ext/pending?chat=c1").json() == {"pending": []}
        reply = c.post("/api/ext/pending/x", json={"allow": True, "chat": "c1"}, headers={"Origin": LAN})
        assert reply.status_code == 409  # answering a waiting call stays open
    assert registry.load()["servers"] == []
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate()), base_url=HERE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        for method, path in [*CHANGES, *[("GET", p) for p in FILE_READS]]:
            reply = c.request(method, "/api/ext" + path, json=None if method == "GET" else {},
                              headers={"Origin": HERE})
            assert reply.status_code != 403, (method, path)


def test_what_is_shown_is_what_is_sent_and_all_of_it(project):
    sid = ready(modes={"echo": "ask"})
    hidden = "a\u200bb\u202ec\U000e0041d\x07\r\n\te"
    long = "x" * 5000 + " 끝"

    async def go():
        async with served(project, expose(sid), chat="c9", aid="a9") as (srv, _):
            for given, wanted in ((hidden, "abcd\n\te"), (long, long)):
                task = asyncio.create_task(srv.call_tool(expose(sid), {"text": given}))
                item = (await waiting("c9"))[0]
                assert json.loads(item["args"]) == {"text": wanted}
                assert not ext_runtime.answer(item["id"], True, chat="other")
                assert ext_runtime.answer(item["id"], True, chat="c9")
                assert inner(text_of(await asyncio.wait_for(task, 10))) == wanted
    asyncio.run(go())


@pytest.mark.parametrize("kind", ["open_world", "http"])
def test_no_auto_for_a_tool_that_reaches_outside(kind):
    sid = add()["id"]
    fetch(sid)
    registry.acknowledge(sid)
    registry.set_mode(sid, "echo", "auto", confirm_auto=True)  # allowed before the change below
    with registry.editing() as data:
        entry = registry.server_of(data, sid)
        if kind == "open_world":
            next(t for t in entry["review"]["tools"] if t["name"] == "echo")["flags"].append("open_world")
        else:
            entry.update({"kind": "http", "http": {"url": "https://mcp.example/x", "transport": "auto",
                                                   "headers": [], "allow_http": False}})
            entry["consent"]["fp"] = registry.fingerprint(entry)
    echo = next(t for t in server(sid)["review"]["tools"] if t["name"] == "echo")
    assert registry.tool_mode(server(sid), echo)[0] == "ask"  # a kept 자동 실행 asks now
    with pytest.raises(RegistryError, match="자동 실행할 수 없습니다"):
        registry.set_mode(sid, "echo", "auto", confirm_auto=True)
    view = registry.server_view(server(sid), registry.policy())
    shown = next(t for t in view["review"]["tools"] if t["name"] == "echo")
    assert shown["auto_ok"] is False and "바깥" in shown["auto_why"]


def test_plain_chat_is_offered_no_external_tool(project):
    sid = ready()
    hooks = []

    class Ctx:
        ApiError = ValueError
        extra_hooks, answer_hooks = hooks, []

        def api(self, fn):
            return fn

    web_ext.routes(Ctx())
    data = {"question": "q", "ext_tools": [expose(sid)]}
    assert hooks[0](None, None, {"mode": "plain"}, data)[2] == {}
    assert hooks[0](None, None, {}, data)[2] == {"ext_pick": [expose(sid)]}


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "openai_api_key", "ASKDB_DIRECT_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                                  "CODEX_API_KEY", "AWS_BEARER_TOKEN_BEDROCK"])
def test_credentials_of_the_ai_connections_are_not_inherited(name):
    with pytest.raises(RegistryError, match="넘길 수 없습니다"):
        add(env=[{"name": name, "source": "inherit"}])
    sid = add()["id"]
    kept = server(sid)
    kept["stdio"]["env"] = [{"name": name, "source": "inherit"}]  # an entry from before the rule
    with pytest.raises(RegistryError, match="넘길 수 없습니다"):
        registry.resolve_launch(kept)


def test_inherited_values_are_hidden_in_results(monkeypatch):
    monkeypatch.setenv("WIKI_PASS", "inherited-value-9876")
    sid = add(env=[{"name": "WIKI_PASS", "source": "inherit"}, {"name": "HOME", "source": "inherit"}])["id"]
    assert registry.resolve_launch(server(sid)).secrets == ["inherited-value-9876"]


def test_a_call_that_does_not_answer_is_ended(project, monkeypatch):
    monkeypatch.setattr(ext_runtime, "CALL_TIMEOUT", 1)
    sid = ready("hang")

    async def go():
        async with served(project, expose(sid)) as (srv, _):
            with pytest.raises(ToolError, match="외부 도구\(MCP\) 호출. 시간 제한\(1초\)"):
                await asyncio.wait_for(srv.call_tool(expose(sid), {"text": "x"}), 20)
    asyncio.run(go())
    assert json.loads(audit_text().splitlines()[-1])["outcome"] == "timeout"
