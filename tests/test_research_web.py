"""딥리서치 through the web routes (web_research.py) and the command line (research_cli.py), with fake models."""
from __future__ import annotations

import time

import pytest
from starlette.testclient import TestClient

from askdb import backends, cli, read_snapshot, research, web
from askdb.config import Project
from test_research import Fake

BASE = "http://127.0.0.1:8765"
API = "/api/projects/shop"
POST = {"Origin": BASE}
READY = {"ready": True, "reason": None}


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    project.warehouse.touch()
    return project


@pytest.fixture
def fake(monkeypatch):
    choice = backends.Choice("claude_api", "fake-1", "saved")
    settings = backends.defaults()
    settings["backend"] = choice.backend
    settings["claude_api"]["model"] = choice.model
    monkeypatch.setattr(backends, "load_settings", lambda: (settings, None))
    monkeypatch.setattr(backends, "status_of", lambda *a, **kw: dict(READY))
    found = Fake(delay=0.01)
    monkeypatch.setattr(research, "MODELS", found)
    return found


@pytest.fixture
def c(project, fake):
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=BASE) as client:
        client.cookies.set("askdb_8765", "tok")
        yield client


def send(c, method, path, data=None):
    return c.request(method, path, json=data if data is not None else {}, headers=POST)


def until(c, rid, statuses, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        shown = c.get(f"{API}/research/{rid}").json()["research"]
        if shown["status"] in statuses:
            return shown
        time.sleep(0.05)
    raise AssertionError(shown)


def new_chat(c) -> str:
    # 자료 질문: a project with no source yet would start a 일반 대화, where 딥리서치 is refused
    made = send(c, "POST", f"{API}/chats", {"type": "chat", "parent": None, "mode": "data"})
    assert made.status_code in (200, 201), made.text
    return made.json()["node"]["id"]


def test_a_research_from_the_chat_to_its_report_entry(c, fake, project):
    cid = new_chat(c)
    assert send(c, "PUT", f"{API}/research/mode", {"chat": cid, "on": True}).json() == {"mode": True}
    listed = c.get(f"{API}/research", params={"chat": cid}).json()
    assert listed["mode"] is True and listed["items"] == [] and listed["settings"]["confirm_plan"] is True
    made = send(c, "POST", f"{API}/research", {"chat": cid, "question": "환불 정책과 매출의 관계는?"})
    assert made.status_code == 202, made.text
    rid = made.json()["research"]["id"]
    shown = until(c, rid, {"waiting_plan"})  # the first research waits for its plan to be approved
    assert len(shown["plan"]["questions"]) == 4 and shown["estimate"]["calls"] > 4
    assert send(c, "POST", f"{API}/research/{rid}/approve").status_code == 200
    shown = until(c, rid, {"done", "failed"})
    assert shown["status"] == "done" and shown["entry"], shown
    assert shown["progress"]["research"] == [4, 4] and shown["sources_count"] >= 2
    chat = c.get(f"{API}/chats/{cid}").json()
    entry = chat["entries"][-1]
    assert entry["research"] == rid and entry["id"] == shown["entry"] and "## 출처 목록" in entry["text"]
    assert entry["text"].count("```chart\n") == 8 and entry["chart"] is None
    assert "## 조사 결과 시각화" in entry["text"] and "```kpi" in entry["text"]
    assert entry["digest"].startswith("[딥리서치 보고서]") and entry["sql"] and entry["result"]["rows"] == [[100]]
    ledger = c.get(f"{API}/research/{rid}/ledger").json()["sources"]
    assert ledger[0]["id"] == "S1" and {s["kind"] for s in ledger} >= {"doc", "sql"}
    report = c.get(f"{API}/research/{rid}/report.md")
    assert report.status_code == 200 and report.text.startswith("# ") and "attachment" in report.headers["content-disposition"]
    wiki = send(c, "POST", f"{API}/research/{rid}/wiki")
    assert wiki.status_code == 200 and wiki.json()["folder"] == "노트/딥리서치" and not wiki.json()["already"], wiki.text
    saved = (project.wiki / wiki.json()["path"]).read_text(encoding="utf-8")
    assert saved.count("```chart") == 8 and "```wave" in saved and "```kpi" in saved
    assert "조사 결과 시각화" in report.text and report.text.count("```chart") == 8
    assert (project.wiki / wiki.json()["path"]).is_file()  # made at once: no proposal to confirm
    entry = c.get(f"{API}/chats/{cid}").json()["entries"][-1]
    assert entry["wiki_sent"]["path"] == wiki.json()["path"] and not entry.get("wiki_notes") and entry["research"] == rid
    # one sub-question again: a new report entry
    again = send(c, "POST", f"{API}/research/{rid}/questions/q2/redo")
    assert again.status_code == 200 and again.json()["research"]["status"] == "running"
    shown = until(c, rid, {"done", "failed"})
    assert shown["status"] == "done" and len(c.get(f"{API}/chats/{cid}").json()["entries"]) == 2
    assert send(c, "DELETE", f"{API}/research/{rid}").json() == {}
    assert c.get(f"{API}/research/{rid}").status_code == 404
    assert c.get(f"{API}/research", params={"chat": cid}).json()["items"] == []


def test_a_finished_research_saves_itself_to_the_wiki_when_set(c, fake, project):
    from askdb import wiki, wiki_send
    research.save_settings({"used": True})  # plans start at once
    assert send(c, "PUT", f"{API}/wiki/send-settings", {"auto_research": True}).json()["auto_research"] is True
    cid = new_chat(c)
    rid = send(c, "POST", f"{API}/research", {"chat": cid, "question": "환불 정책과 매출의 관계는?"}).json()["research"]["id"]
    assert until(c, rid, {"done", "failed"})["status"] == "done"
    entry = c.get(f"{API}/chats/{cid}").json()["entries"][-1]
    page = wiki.find(project, entry["wiki_sent"]["path"])
    assert page.status == "reviewed" and page.meta["from_research"] == rid and page.rel.startswith("노트/딥리서치/")
    again = send(c, "POST", f"{API}/research/{rid}/wiki").json()
    assert again["already"] is True and again["path"] == page.rel  # pressing the button now opens it
    assert wiki_send.settings(project)["auto_research"] is True


def test_stop_continue_settings_and_refusals(c, fake, project):
    research.save_settings({"used": True})  # plans start at once
    fake.delay = 0.5
    cid = new_chat(c)
    rid = send(c, "POST", f"{API}/research", {"chat": cid, "question": "느린 조사"}).json()["research"]["id"]
    until(c, rid, {"running"})
    again = send(c, "POST", f"{API}/research", {"chat": cid, "question": "또 하나"})
    assert again.status_code == 409 and again.json()["code"] == "busy"
    assert send(c, "DELETE", f"{API}/research/{rid}").status_code == 409  # stop first
    pinned = c.app.state.hubs["shop"].research["engines"][rid].project
    stopped = send(c, "POST", f"{API}/research/{rid}/stop").json()["research"]
    assert stopped["status"] == "stopped"
    assert pinned.warehouse == project.warehouse or not pinned.warehouse.exists()
    assert not c.app.state.hubs["shop"].readers
    fake.delay = 0.0
    assert send(c, "POST", f"{API}/research/{rid}/continue").status_code == 200
    assert until(c, rid, {"done", "failed"})["status"] == "done"
    assert send(c, "POST", f"{API}/research/{rid}/continue").json()["code"] == "stale"
    settings = c.get("/api/research/settings").json()
    assert settings["max_calls"] is None and settings["web_pages"] is None and settings["max_concurrency"] >= 1
    assert send(c, "PUT", "/api/research/settings", {"max_calls": 5}).status_code == 400
    assert send(c, "PUT", "/api/research/settings", {"max_calls": 60}).json()["max_calls"] == 60
    assert send(c, "POST", f"{API}/research", {"chat": "c0000000000", "question": "x"}).status_code == 404
    assert send(c, "POST", f"{API}/research", {"chat": cid, "question": ""}).status_code == 400
    assert c.get(f"{API}/research/zzz").status_code == 404


@pytest.mark.parametrize("fallback", [False, True], ids=["snapshot", "protected-original"])
def test_one_warehouse_per_research_run_even_during_swap(c, project, fake, monkeypatch, fallback):
    """A later sub-question must never wait for a swap the run itself could be holding up."""
    research.save_settings({"confirm_plan": False, "concurrency": 1})
    project.warehouse.write_bytes(b"first")
    cid = new_chat(c)
    hub = c.app.state.hubs["shop"]
    if fallback:
        def unavailable(project):
            raise OSError("no private copy")
        monkeypatch.setattr(read_snapshot, "_retain", unavailable)

    run = fake.run
    observed = []

    async def trace(purpose, **kwargs):
        pinned = kwargs["project"]
        assert pinned.answer_snapshot and pinned.root == project.root
        if kwargs.get("tools") and not hub.sync.get("swapping"):
            hub.sync.update(running=True, swapping=True)
            if not fallback:
                replacement = project.root / "next.duckdb"
                replacement.write_bytes(b"second")
                replacement.replace(project.warehouse)
        observed.append((pinned.warehouse, pinned.warehouse.read_bytes(), hub.readers))
        return await run(purpose, **kwargs)

    monkeypatch.setattr(fake, "run", trace)
    rid = send(c, "POST", f"{API}/research", {"chat": cid, "question": "자료 변경 중 조사"}).json()["research"]["id"]
    try:
        shown = until(c, rid, {"done", "failed"}, seconds=5)
        assert shown["status"] == "done", shown
        assert fake.subs >= 2
        path = observed[0][0]
        assert set(observed) == {(path, b"first", int(fallback))}
        assert (path == project.warehouse) is fallback
        # The status is published just before the asynchronous unpin finishes.
        end = time.monotonic() + 5
        while rid in hub.research["tasks"] and time.monotonic() < end:
            time.sleep(0.01)
        assert rid not in hub.research["tasks"] and hub.readers == 0
        assert fallback or not path.exists()
    finally:
        hub.sync.update(running=False, swapping=False)


def test_research_cancel_while_waiting_for_initial_snapshot_then_resume(c, project, fake):
    research.save_settings({"confirm_plan": False})
    cid = new_chat(c)
    hub = c.app.state.hubs["shop"]
    hub.sync.update(running=True, swapping=True)
    try:
        rid = send(c, "POST", f"{API}/research", {"chat": cid, "question": "조사 재개"}).json()["research"]["id"]
        stopped = send(c, "POST", f"{API}/research/{rid}/stop").json()["research"]
        assert stopped["status"] == "stopped"
        assert not fake.calls and hub.readers == 0
    finally:
        hub.sync.update(running=False, swapping=False)
    assert send(c, "POST", f"{API}/research/{rid}/continue").status_code == 200
    assert until(c, rid, {"done", "failed"})["status"] == "done"


def test_research_registered_during_first_sync_runs_when_data_arrives(c, project, fake):
    research.save_settings({"confirm_plan": False})
    cid = new_chat(c)
    project.warehouse.unlink()
    hub = c.app.state.hubs["shop"]
    data = {"chat": cid, "question": "첫 자료가 필요한 조사"}
    assert send(c, "POST", f"{API}/research", data).json()["code"] == "no_warehouse"
    hub.sync.update(running=True)
    try:
        made = send(c, "POST", f"{API}/research", data)
        assert made.status_code == 202, made.text
        pending = made.json()["research"]
        rid = pending["id"]
        assert pending["status"] == "planning" and pending["phase_label"] == "첫 동기화 대기 중"
        listed = c.get(f"{API}/research", params={"chat": cid}).json()["items"][0]
        assert listed["waiting_for_sync"] and "자동으로" in listed["last_activity"]
        assert not fake.calls and not hub.readers and not hub.research["engines"]
        assert send(c, "POST", f"{API}/research", data).json()["code"] == "busy"
        project.warehouse.touch()
    finally:
        hub.sync.update(running=False)
    done = until(c, rid, {"done", "failed"})
    assert done["status"] == "done" and not done.get("waiting_for_sync")
    assert len(c.get(f"{API}/chats/{cid}").json()["entries"]) == 1


@pytest.mark.parametrize("stop", [False, True], ids=["sync-failure", "user-stop"])
def test_first_sync_research_wait_can_stop_or_fail_then_resume(c, project, fake, stop):
    research.save_settings({"confirm_plan": False})
    cid = new_chat(c)
    project.warehouse.unlink()
    hub = c.app.state.hubs["shop"]
    hub.sync.update(running=True)
    try:
        made = send(c, "POST", f"{API}/research", {"chat": cid, "question": "자료 준비 후 재개"})
        assert made.status_code == 202, made.text
        rid = made.json()["research"]["id"]
        if stop:
            stopped = send(c, "POST", f"{API}/research/{rid}/stop").json()["research"]
            assert stopped["status"] == "stopped" and hub.sync["running"]
        else:
            hub.sync.update(running=False, error="모의 실패")
            failed = until(c, rid, {"failed"})
            assert "근거" in failed["error"] and "이어서 하기" in failed["error"]
        assert not fake.calls and not hub.readers
        assert not c.get(f"{API}/chats/{cid}").json()["entries"]
        hub.sync.update(running=True, error=None)
        waiting = send(c, "POST", f"{API}/research/{rid}/continue").json()["research"]
        assert waiting["status"] == "planning" and waiting["waiting_for_sync"] and not waiting["error"]
        project.warehouse.touch()
    finally:
        hub.sync.update(running=False)
    assert until(c, rid, {"done", "failed"})["status"] == "done"


def test_live_card_includes_the_last_worker_to_acquire_a_slot(project, fake, monkeypatch):
    import threading
    from askdb import web_connections

    entered = threading.Event()
    enter = research._Counted.__aenter__

    async def observe(holder):
        result = await enter(holder)
        if holder.engine.inflight == 16:
            entered.set()
        return result

    monkeypatch.setattr(research._Counted, "__aenter__", observe)
    monkeypatch.setattr(web_connections, "total", lambda: 20)
    monkeypatch.setattr(web_connections, "limit", lambda name: 16)
    monkeypatch.setattr(research, "global_limit", lambda: 20)
    research.save_settings({"concurrency": 16, "confirm_plan": False})
    fake.plan = [f"조사 항목 {i}" for i in range(16)]
    fake.delay = 10
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=BASE) as client:
        client.cookies.set("askdb_8765", "tok")
        cid = new_chat(client)
        rid = send(client, "POST", f"{API}/research", {"chat": cid, "question": "조사"}).json()["research"]["id"]
        try:
            assert entered.wait(6)
            card = client.get(f"{API}/research/{rid}").json()["research"]
            assert card["parallel"]["inflight"] == 16
            assert card["parallel"] == card["workers"]["parallel"]
            listed = client.get(f"{API}/research", params={"chat": cid}).json()["items"][0]
            assert listed["parallel"]["inflight"] == 16
        finally:
            send(client, "POST", f"{API}/research/{rid}/stop")


def test_selecting_sonnet_never_starts_a_proof_of_the_default_opencode(project, monkeypatch):
    settings = backends.defaults()
    settings.update(backend="opencode", connections={"claude_code": {"enabled": True}})
    monkeypatch.setattr(backends, "load_settings", lambda: (settings, None))
    checked = []

    def check(settings, choice, *args):
        checked.append(choice.backend)
        return dict(READY)

    monkeypatch.setattr(backends, "status_of", check)
    picked = {"connection": "claude_code", "model": "sonnet", "effort": "high"}
    assert research.select_choice(project, node=picked).model == "sonnet"
    assert research.select_choice(project, saved=picked).model == "sonnet"
    assert checked == ["claude_code", "claude_code"]


def test_viewing_the_investigation_chat_keeps_sonnet_without_probing_opencode(c, monkeypatch):
    settings = backends.defaults()
    settings.update(backend="opencode", connections={"claude_code": {"enabled": True}})
    monkeypatch.setattr(backends, "load_settings", lambda: (settings, None))
    checked = []
    monkeypatch.setattr(backends, "status_of", lambda s, choice, *a: checked.append(choice.backend) or dict(READY))
    cid = new_chat(c)
    picked = {"connection": "claude_code", "model": "sonnet", "effort": "high"}
    url = f"{API}/chats/{cid}"
    assert send(c, "PATCH", url, picked).status_code == 200
    node = c.get(url).json()["node"]
    assert c.get(f"{API}/image-support", params={"chat": cid}).status_code == 200
    assert "opencode" not in checked
    assert {k: node.get(k) for k in picked} == picked


def test_settings_show_the_connection_that_will_actually_limit_the_project(c, project, monkeypatch):
    from askdb import web_connections

    settings = backends.defaults()
    settings.update(backend="opencode", legacy_connection="codex")
    monkeypatch.setattr(web_connections, "settings_now", lambda: settings)
    project.save({"ai": {"default": {"connection": "claude_code"}}})
    url = f"{API}/research/settings"
    view = c.get(url).json()
    assert view["default_connection"] == "claude_code"
    assert view["model_connection"] == "codex"
    settings["features"]["chat"] = {"connection": "opencode", "model": None, "effort": None}
    assert c.get(url).json()["default_connection"] == "opencode"


def test_a_research_waits_for_the_ai_connection(c, monkeypatch):
    cid = new_chat(c)
    monkeypatch.setattr(backends, "current", lambda: ({}, backends.Choice(None, None, None), {"ready": False,
                                                                                                "reason": "연결 없음"}))
    refused = send(c, "POST", f"{API}/research", {"chat": cid, "question": "질문"})
    assert refused.status_code == 409 and refused.json()["code"] == "ai_not_ready"


def test_the_command_line_writes_the_report(project, fake, tmp_path, capsys):
    out = tmp_path / "보고서.md"
    with pytest.raises(SystemExit) as done:
        cli.main(["research", str(project.root), "환불 정책은?", "--yes", "--scope", "docs,sql", "--out", str(out)])
    assert done.value.code == 0
    printed = capsys.readouterr()
    assert printed.out.strip() == str(out) and out.read_text(encoding="utf-8").startswith("# ")
    assert "[계획]" in printed.err and "완료:" in printed.err
    plan = next(call["prompt"] for call in fake.calls if call["purpose"] == "research-plan")
    assert "wiki(" not in plan and "docs(내 자료), sql(데이터베이스)" in plan
    with pytest.raises(SystemExit) as wrong:
        cli.main(["research", str(project.root), "질문", "--yes", "--scope", "nope"])
    assert "--scope" in str(wrong.value.code)


def test_the_command_line_stops_at_the_ceiling_and_resumes(project, fake, capsys, monkeypatch):
    research.save_settings({"max_calls": 10})
    fake.plan = [f"하위 질문 {i}" for i in range(1, 11)]  # more calls than the ceiling allows
    with pytest.raises(SystemExit) as stopped:
        cli.main(["research", str(project.root), "환불 정책은?", "--yes"])
    assert stopped.value.code == 1
    err = capsys.readouterr().err
    assert "모델 호출 한도(10회)" in err and "--resume r" in err
    rid = err.split("--resume ")[1].split()[0]
    picked = research.Store(project, rid).state()["picked"]
    assert picked == {"connection": "claude_api", "model": "fake-1", "effort": None}
    settings = backends.load_settings()[0]
    settings["claude_api"]["model"] = "different-model"
    choices = []
    original = fake.run

    async def record(purpose, **kwargs):
        choices.append(research.connection(purpose).model)
        return await original(purpose, **kwargs)

    monkeypatch.setattr(fake, "run", record)
    research.save_settings({"max_calls": 200})
    with pytest.raises(SystemExit) as resumed:
        cli.main(["research", str(project.root), "--resume", rid, "--yes"])
    assert resumed.value.code == 0 and research.Store(project, rid).report()
    assert set(choices) == {"fake-1"}


def test_progress_only_loads_evidence_for_the_selected_chat(c, project, monkeypatch):
    cid = new_chat(c)
    own = research.new_store(project, cid, "현재 대화")
    research.new_store(project, new_chat(c), "다른 대화")
    research.new_store(project, None, "명령줄")
    own.ledger().add({"kind": "doc", "path": "a.md", "snippet": "본문"}, "q1")
    seen = []
    ledger = research.Store.ledger

    def counted(store):
        seen.append(store.id)
        return ledger(store)

    monkeypatch.setattr(research.Store, "ledger", counted)
    response = c.get(f"{API}/research", params={"chat": cid})
    assert response.status_code == 200, response.text
    assert [(item["id"], item["sources_count"]) for item in response.json()["items"]] == [(own.id, 1)]
    assert seen == [own.id]


@pytest.mark.parametrize("source,fields", [
    ("chat", "all"), ("once", "all"), ("purpose", "all"), ("project", "all"),
    ("chat", "model"), ("chat", "effort"), ("chat", "both"),
    ("once", "model"), ("once", "effort"), ("once", "both"), ("once", "effort_for_chat_model"),
])
def test_research_pins_selected_connection_for_all_phases(project, monkeypatch, source, fields):
    """A plan pause or a change of defaults must not send the evidence to a different connection."""
    from askdb import chats, runq

    settings = backends.defaults()
    settings.update(backend="opencode", connections={"claude_code": {"enabled": True, "name": "내 연결"}})
    settings["claude_code"].update(model="sonnet", effort="high")
    selected = {"connection": "claude_code", "model": "haiku", "effort": "low"}
    store = chats.ChatStore(project)
    cid = store.create("chat", None, mode="data")["id"]
    body = {"chat": cid, "question": "조사"}
    if fields != "all":
        settings["backend"] = "claude_code"
        data = {k: selected[k] for k in ("model", "effort") if fields == "both" or fields == k}
        if fields == "effort_for_chat_model":
            store.update(cid, model="haiku", effort="max")
            data = {"effort": "low"}
        elif fields == "model":
            selected["effort"] = "high"
        elif fields == "effort":
            selected["model"] = "sonnet"
    else:
        data = selected
    if source == "chat":
        store.update(cid, **data)
    elif source == "once":
        if fields == "all":
            store.update(cid, connection="opencode")
        body.update(data)
    elif source == "purpose":
        settings["features"]["chat"] = selected
    else:
        project.save({"sources": [], "ai": {"default": selected}})

    monkeypatch.setattr(backends, "current", lambda: (settings, backends.choose(settings), dict(READY)))
    monkeypatch.setattr(backends, "load_settings", lambda: (settings, None))
    monkeypatch.setattr(backends, "status_of", lambda *a, **kw: dict(READY))
    calls, tickets = [], []
    wait = runq.RunQueue.wait

    async def trace(queue, ticket):
        await wait(queue, ticket)
        tickets.append(ticket.connection)

    class Observed(Fake):
        async def run(self, purpose, **kwargs):
            choice = research.connection(purpose)
            calls.append((choice.backend, choice.model, choice.variant))
            reply = await super().run(purpose, **kwargs)
            reply.backend, reply.model = backends.labels(choice)
            return reply

    monkeypatch.setattr(runq.RunQueue, "wait", trace)
    observed = Observed()
    monkeypatch.setattr(research, "MODELS", observed)
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=BASE) as c:
        c.cookies.set("askdb_8765", "tok")
        made = send(c, "POST", f"{API}/research", body)
        assert made.status_code == 202, made.text
        info = made.json()["research"]
        assert info["connection_name"] == "내 연결"
        assert {k: info[k] for k in selected} == selected
        rid = info["id"]
        assert until(c, rid, {"waiting_plan", "failed"})["status"] == "waiting_plan"
        settings["features"]["chat"] = None
        settings["claude_code"].update(model="opus", effort="medium")
        project.save({"sources": [], "ai": {"allowed": ["opencode"]}})
        assert send(c, "POST", f"{API}/research/{rid}/approve").status_code == 409
        assert not research.Store(project, rid).plan()["approved"]
        project.save({"sources": [], "ai": {"allowed": ["claude_code"]}})
        if fields == "both":
            observed.delay = 0.5
        assert send(c, "POST", f"{API}/research/{rid}/approve").status_code == 200
        if fields == "both":
            until(c, rid, {"running"})
            assert send(c, "POST", f"{API}/research/{rid}/stop").json()["research"]["status"] == "stopped"
            observed.delay = 0
            assert send(c, "POST", f"{API}/research/{rid}/continue").status_code == 200
        done = until(c, rid, {"done", "failed"})
        assert done["status"] == "done", done
        assert set(calls) == {("claude_code", selected["model"], selected["effort"])} and len(calls) > 5
        assert set(tickets) == {"claude_code"} and len(tickets) >= 4
        chat = c.get(f"{API}/chats/{cid}").json()
        entry = chat["entries"][-1]
        assert entry["connection"]["id"] == "claude_code"
        assert (entry["model"], entry["effort"]) == (selected["model"], selected["effort"])
        if source == "once":
            assert chat["node"].get("connection") == ("opencode" if fields == "all" else None)
            if fields == "effort_for_chat_model":
                assert chat["node"]["model"] == "haiku" and chat["node"]["effort"] == "max"


def test_research_rejects_invalid_override_and_blocked_default(c, project):
    cid = new_chat(c)
    body = {"chat": cid, "question": "조사"}
    invalid = dict(body, connection="claude_code", effort="unknown")
    assert send(c, "POST", f"{API}/research", invalid).status_code == 400
    project.save({"sources": [], "ai": {"allowed": []}})
    denied = send(c, "POST", f"{API}/research", body)
    assert denied.status_code == 409 and denied.json()["code"] == "connection_unavailable"
    assert not research.list_ids(project)


def test_plan_and_completed_report_become_actionable_only_after_reader_cleanup(c, monkeypatch):
    import asyncio
    import contextlib
    import threading

    original = read_snapshot.use
    cleaning = threading.Event()
    release = threading.Event()

    @contextlib.asynccontextmanager
    async def slow_cleanup(project, hub):
        async with original(project, hub) as reader:
            yield reader
            cleaning.set()
            await asyncio.to_thread(release.wait, 8)

    monkeypatch.setattr(read_snapshot, "use", slow_cleanup)
    cid = new_chat(c)
    made = send(c, "POST", f"{API}/research", {"chat": cid, "question": "환불 규정 비교"})
    rid = made.json()["research"]["id"]
    for pending, ready in [("planning", "waiting_plan"), ("running", "done")]:
        try:
            assert cleaning.wait(5)
            shown = c.get(f"{API}/research/{rid}").json()["research"]
            assert shown["status"] == pending
        finally:
            release.set()
        until(c, rid, {ready})
        if ready == "waiting_plan":
            cleaning.clear()
            release.clear()
            assert send(c, "POST", f"{API}/research/{rid}/approve").status_code == 200
    assert send(c, "DELETE", f"{API}/research/{rid}").status_code == 200
