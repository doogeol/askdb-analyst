"""Security review 0.8.10: scheduled jobs, scoped fences, open-share codes, settings and tool flags."""
from starlette.testclient import TestClient

from askdb import web
from test_security_085 import LAN, PORT, TOKEN, enter, gate


def test_another_pc_may_not_write_a_scheduled_job(tmp_path):
    lan = gate()
    base = "/api/projects/shop/sched"
    refused = [("POST", base), ("PATCH", f"{base}/j1"), ("DELETE", f"{base}/j1"), ("POST", f"{base}/j1/run"),
               ("POST", f"{base}/j1/reclaim")]
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=LAN) as other:
        enter(other)
        for method, path in refused:
            reply = other.request(method, path, json={}, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
        for method, path in (("GET", base), ("POST", f"{base}/j1/stop"), ("POST", f"{base}/j1/proposals/p1/apply")):
            reply = other.request(method, path, json={}, headers={"Origin": LAN})  # viewing and proposals stay open
            assert reply.json().get("code") != "from_here_only", (method, path)
    local = f"http://127.0.0.1:{PORT}"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=local) as here:
        here.cookies.set(f"askdb_{PORT}", TOKEN)
        for method, path in refused:
            assert here.request(method, path, json={}, headers={"Origin": local}).json().get("code") != "from_here_only"


# --- a scoped chat's wave fences -------------------------------------------------------------------------------

def test_a_scoped_questions_wave_fence_reads_only_the_narrowed_copy(tmp_path, monkeypatch):
    import duckdb

    from askdb import scoped, visuals
    from askdb.agent import Extra
    from askdb.config import Project

    def make(path, tables):
        con = duckdb.connect(str(path))
        for name in tables:
            con.execute(f"CREATE TABLE {name} AS SELECT i * 1.0 AS ts, i * 2.0 AS a FROM range(50) t(i)")
        con.close()

    project = Project(tmp_path / "ws" / "shop")
    project.init()
    make(project.warehouse, ["secret_t", "open_t"])
    narrow = tmp_path / "narrow.duckdb"
    make(narrow, ["open_t"])
    seen = []

    def fake(proj, only):
        seen.append(list(only))
        return type("P", (), {"warehouse": narrow})()

    monkeypatch.setattr(scoped, "narrowed", fake)
    fence = "```wave\nfrom: table {} t=ts v=a\n```\n"
    ask = type("A", (), {"plain": False, "extra": Extra(only=["open"])})()
    assert visuals.freeze_fences(fence.format("secret_t"), None, ask, project)[1] == 0  # not in the narrowed copy
    assert seen == [["open"]]
    assert visuals.freeze_fences(fence.format("open_t"), None, ask, project)[1] == 1
    free = type("A", (), {"plain": False, "extra": None})()
    assert visuals.freeze_fences(fence.format("secret_t"), None, free, project)[1] == 1  # an unscoped chat reads it all
    monkeypatch.setattr(scoped, "narrowed", lambda p, o: (_ for _ in ()).throw(OSError("no copy")))
    assert visuals.freeze_fences(fence.format("open_t"), None, ask, project)[1] == 0  # no copy, never the whole warehouse


# --- open-share access codes -------------------------------------------------------------------------------------

def test_one_links_form_shuts_after_thirty_wrong_codes_from_any_address(tmp_path):
    from tests.test_share_modes import FORM, drive, serve

    from askdb import share_server

    app, token, _ = serve(tmp_path, "정답 5678")
    right = "code=%EC%A0%95%EB%8B%B5+5678".encode()
    for n in range(share_server.LINK_MISSES):  # a new address each time: the per-address limit never trips
        assert drive(app, "POST", headers=[FORM], body=f"code=guess{n}".encode(), client_ip=f"198.51.{n // 200}.{n % 200 + 1}")[0] == 403
    assert drive(app, "POST", headers=[FORM], body=right, client_ip="192.0.2.77")[0] == 429  # even the right one waits


def test_an_open_share_needs_a_code_of_eight_characters(monkeypatch, tmp_path):
    from askdb import share, share_server

    assert share_server.code_ok("abcd") and not share_server.code_ok("abcdefg", True) and share_server.code_ok("abcdefgh", True)
    monkeypatch.setattr(share, "settings", lambda: {"mode": "open"})
    for call in (lambda: share.set_code(None, "s1", "abcdefg"),
                 lambda: share.create(None, "a.md", b"x", "sha", "1d", code="abcdefg")):
        try:
            call()
        except share.ShareError as exc:
            assert exc.status == 400 and "8" in str(exc)
        else:
            raise AssertionError("a short code was taken in open mode")


def test_on_an_open_share_another_pc_cannot_make_links_or_change_codes(tmp_path, monkeypatch):
    from askdb import share

    from askdb.config import Project

    Project(tmp_path / "ws" / "shop").init()
    lan = gate()
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan)
    books = "/api/projects/shop/wiki/shares"
    calls = [("POST", books), ("PUT", f"{books}/s1/code"), ("POST", f"{books}/s1/resume"), ("PUT", f"{books}/s1/expiry"),
             ("POST", f"{books}/s1/reopen"), ("POST", f"{books}/s1/readdress")]
    with TestClient(app, base_url=LAN, raise_server_exceptions=False) as other:
        enter(other)
        for mode, refused in (("open", True), ("personal", False)):
            monkeypatch.setattr(share, "settings", lambda mode=mode: {"mode": mode, "enabled": False, "allowed": True, "allow_unlimited": False})
            for method, path in calls:
                reply = other.request(method, path, json={}, headers={"Origin": LAN})
                assert (reply.status_code == 403 and reply.json()["code"] == "from_here_only") is refused, (mode, path, reply.text)


def test_the_open_confirmation_is_dropped_when_sharing_stops(tmp_path):
    import asyncio

    from askdb import share

    sharing = share.Sharing.__new__(share.Sharing)
    sharing.open_confirmed = True
    sharing.halt = lambda: None

    async def apply():
        return None

    sharing.apply = apply
    sharing.problem = None
    asyncio.run(sharing.stop_all())
    assert sharing.open_confirmed is False


def test_another_pc_may_not_change_time_limits_keep_session_or_the_live_ceiling(tmp_path):
    lan = gate()
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=lan), base_url=LAN) as other:
        enter(other)
        for change in ({"time_limits": {"answer": 60}}, {"answer_limit": 5}, {"keep_session": {"on": False}},
                       {"live_ceiling": {"pages": 99}}):
            reply = other.put("/api/settings", json=change, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", change
        now = other.get("/api/settings").json()["settings"]
        same = {"answer_mode": "normal", "time_limits": now["time_limits"], "keep_session": now["keep_session"]}
        assert other.put("/api/settings", json=same, headers={"Origin": LAN}).json().get("code") != "from_here_only"  # sent back as is
        assert other.put("/api/settings", json={"answer_mode": "normal"}, headers={"Origin": LAN}).json().get("code") != "from_here_only"


# --- the Claude Code argument set ------------------------------------------------------------------------------

def test_a_refusal_that_names_nothing_never_drops_the_tool_switch_or_the_strict_mcp_flag():
    from askdb import claude_compat as cc

    argv = ["-p", "--output-format", "stream-json", "--mcp-config", "x.json", "--strict-mcp-config", "--tools", "",
            "--disallowedTools", "Bash", "--allowedTools", "mcp__askdb", "--permission-mode", "dontAsk", "--model", "m"]
    state = None
    for _ in range(12):  # refusals that name nothing: every optional flag goes but never the two
        state, why = cc.step(state, argv, "error: something is wrong")
        if state is None:
            break
        assert not {"--tools", "--strict-mcp-config"} & set(state["drop"])
    assert {"--tools", "--strict-mcp-config"} <= {g[0] for g in cc.groups(cc.apply(argv, state or {"drop": [], "alias": [],
                                                  "permission": None, "output": "stream-json", "why": []}))}
    named, _ = cc.step(None, argv, "error: unknown option '--strict-mcp-config'")  # named: it may go
    assert named["drop"] == ["--strict-mcp-config"]


def test_a_weakened_set_is_not_remembered_for_an_unknown_version_or_a_replaced_program(tmp_path, monkeypatch):
    from askdb import account, claude_compat as cc

    monkeypatch.setattr(account, "folder", lambda: tmp_path)
    cc.forget()
    program = tmp_path / "claude"
    program.write_text("one")
    weak = {"drop": ["--effort"], "alias": [], "permission": None, "output": "stream-json", "why": ["--effort"]}
    cc.remember(str(program), None, weak)
    assert cc.remembered(str(program), None) is None
    cc.remember(str(program), "2.1.0", weak)
    assert cc.remembered(str(program), "2.1.0") == weak
    program.write_text("another build")  # same name, same version, another file
    assert cc.remembered(str(program), "2.1.0") is None
    cc.forget()


def test_every_built_in_tool_is_denied():
    from askdb import cli_claude

    for name in ("Glob", "Grep", "LS", "MultiEdit", "Task", "TodoWrite", "BashOutput", "KillShell", "NotebookRead",
                 "Bash", "Edit", "Write", "Read", "WebFetch", "WebSearch", "Agent", "Skill", "NotebookEdit"):
        assert name in cli_claude.BUILT_IN
