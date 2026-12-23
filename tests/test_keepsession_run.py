"""The running part of 대화 세션 유지 (docs/design-keep-session.md §10 tests 2, 4, 5, 8) with the stand-in CLIs.
No real CLI is run and no model is asked."""
import asyncio
import os
import time

import pytest

from askdb import agent, apps, backends, keepsession, keepsession_run, longctx, timing
from conftest import gone
from test_apps import claude, codex, shop  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-ins are POSIX scripts")

PROMPT = ("askdb 위키 작업(쓰기)\n아래 자료로 '매출' 문서를 쓰세요. SELECT '0a1b2c' AS nonce\n\n"
          "[자료]\n" + "매출은 결제 완료 주문 금액의 합이다. " * 200 + "\n\nreport 도구의 answer 에 문서 글만 넣으세요.")


@pytest.fixture(autouse=True)
def homes(tmp_path, monkeypatch):
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "FAKE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setattr(keepsession_run, "low_memory", lambda: False)
    keepsession_run._disabled.clear()
    keepsession_run._proofs.clear()
    yield
    keepsession_run.shutdown()


class Chat:
    """One chat, turn by turn: its history and what each turn said about the session."""

    def __init__(self, project, choice, unit="c1", log=None, **kwargs):
        self.project, self.choice, self.unit, self.history, self.kwargs = project, choice, unit, [], kwargs
        self.line, self.session, self.phases = None, None, []

    async def turn(self, question="금액은?", **kwargs):
        timeline = timing.Timeline()
        token = timing.CURRENT.set(timeline)
        try:
            with apps.clicked(), keepsession.unit(self.project.root, "chat", self.unit):
                answer = await backends.ask_cli(self.project, question, self.history, self.choice,
                                                on_phase=lambda name, *_: self.phases.append(name),
                                                **{**self.kwargs, **kwargs})
        finally:
            timing.CURRENT.reset(token)
            summary = timeline.summary()
            self.line, self.session = summary["line"], summary.get("session")
        return answer

    def ask(self, question="금액은?", **kwargs):
        return asyncio.run(self.turn(question, **kwargs))

    def entry(self):
        return keepsession.get(self.project.root, keepsession.unit_key("chat", self.unit))


def ready(app):
    app.ready()
    return app


def runs(app):
    """The real runs (not the resume proof's stand-in runs)."""
    return [c for c in app.runs() if not c.get("checking")]


def flags(argv):
    return [f for f in ("--session-id", "--resume") if f in argv] + (["resume"] if argv[:2] == ["exec", "resume"] else [])


@pytest.mark.parametrize("which", ["claude", "codex"])
def test_three_turns_one_session(which, request, shop):
    app = ready(request.getfixturevalue(which))
    before = len(runs(app))
    chat = Chat(shop, app.choice())
    for index, question in enumerate(("금액은?", "그중 가장 큰 것은?", "합계는?")):
        chat.ask(question)
        assert chat.session["state"] == ("start" if not index else "resume"), chat.session
        if index:
            assert f"세션 이어서 ({index + 1}번째, 보낸 글 −" in chat.line, chat.line
        else:
            assert "새 세션 (첫 질문)" in chat.line
    first, second, third = runs(app)[before:]
    session = chat.entry()["session"]
    for call in (second, third):
        assert agent.SYSTEM_CLI not in call["prompt"] and "이전 질문" not in call["prompt"]
        assert call["prompt"].startswith(keepsession.RESUME_HEAD)
        assert len(call["prompt"]) < len(first["prompt"]) / 2
        assert session in call["argv"]
    if which == "claude":
        assert flags(first["argv"]) == ["--session-id"] and flags(second["argv"]) == ["--resume"]
    else:
        assert "--ephemeral" not in first["argv"] and second["argv"][:2] == ["exec", "resume"]
        assert 'sandbox_mode="read-only"' in second["argv"] and "--sandbox" not in second["argv"]
        disabled = [second["argv"][i + 1] for i, a in enumerate(second["argv"]) if a == "--disable"]
        assert disabled == [first["argv"][i + 1] for i, a in enumerate(first["argv"]) if a == "--disable"]
        assert second["cwd"].endswith("/run/work") and second["cwd"] == first["cwd"]
    assert chat.entry()["turns"] == 3 and chat.entry()["files"]


def test_off_has_no_session_flags(claude, shop):
    ready(claude)
    backends.update_settings({"keep_session": {"on": False}})
    chat = Chat(shop, claude.choice())
    chat.ask()
    chat.ask()
    assert all(not flags(c["argv"]) and "--no-session-persistence" in c["argv"] for c in runs(claude)[-2:])
    assert chat.session is None and "세션" not in chat.line
    assert not list(keepsession.base().rglob("registry.json"))


def reason_of(chat):
    chat.ask("다시?")
    assert chat.session["state"] == "start", chat.session
    assert f"새 세션 ({chat.session['reason']})" in chat.line
    return chat.session["reason"]


def test_each_change_starts_fresh(claude, shop, monkeypatch):
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    chat.ask()
    assert chat.session["state"] == "resume"
    chat.choice = claude.choice(model="opus")
    assert reason_of(chat) == "연결·모델이 바뀜"
    stamp = shop.warehouse.stat()
    os.utime(shop.warehouse, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    assert reason_of(chat) == "자료가 바뀜"
    chat.kwargs = {"extra": agent.Extra(only=["shop"])}
    assert reason_of(chat) == "범위가 바뀜"
    chat.kwargs = {"extra": agent.Extra(only=["shop"])}
    monkeypatch.setattr(backends, "budget_of", lambda mode: (5, 10))  # 설정 › 답변 › 시간 제한과 한도: a new count limit
    assert reason_of(chat) == "답 방식이 바뀜"
    chat.history[0] = {"role": "user", "content": "고친 질문"}
    assert reason_of(chat) == "앞 대화가 바뀜"
    chat.history[:] = [*longctx.summary_pair(3, "요약"), *chat.history[-2:]]
    assert reason_of(chat) == "앞부분을 요약함"
    assert "--session-id" in runs(claude)[-1]["argv"]


@pytest.mark.parametrize("mode", ["resume-fails", "resume-no-init", "unknown-id"])
def test_a_rejected_resume_is_answered_one_shot(claude, shop, mode):
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    if mode == "unknown-id":
        entry = chat.entry()
        entry.update(session="11111111-2222-3333-4444-555555555555", files=[])
        keepsession.put(shop.root, keepsession.unit_key("chat", "c1"), entry)
    else:
        claude.mode(mode)
    before = len(runs(claude))
    answer = chat.ask()
    assert answer.text
    resumed, again = runs(claude)[before:]
    assert flags(resumed["argv"]) == ["--resume"] and not flags(again["argv"])
    assert "--no-session-persistence" in again["argv"] and agent.SYSTEM_CLI in again["prompt"]
    assert chat.session["reason"].startswith("이어가기 실패") and "새 세션 (이어가기 실패" in chat.line
    assert chat.entry() is None
    assert not keepsession_run._disabled


def test_extra_tool_on_resume_switches_it_off(claude, shop):
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    claude.mode("resume-extra-tool")
    before = len(runs(claude))
    assert chat.ask().text
    assert len(runs(claude)) == before + 2 and chat.entry() is None
    assert keepsession_run._disabled
    claude.mode("ok")
    chat.ask()
    assert chat.session == {"state": "start", "reason": keepsession.NOT_CAPABLE, "turn": None, "saved": None}
    assert not flags(runs(claude)[-1]["argv"])
    assert backends.status(backends.load_settings()[0])["ready"]  # the proof was not withdrawn


def test_a_forbidden_call_on_resume_is_a_violation(claude, shop):
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    claude.mode("uses-bash")
    before = len(runs(claude))
    with pytest.raises(backends.Violation):
        chat.ask()
    assert len(runs(claude)) == before + 1 and chat.entry() is None


def test_a_refused_plugin_call_on_resume_goes_on_and_one_that_ran_stops(claude, shop):  # 0.8.10.3
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    before = backends.load_settings()[0]["proofs"]
    claude.mode("plugin-call-refused")
    assert chat.ask().text
    claude.mode("plugin-call-ran")
    with pytest.raises(backends.Violation, match="mcp__plugin_edm_x__run_sql"):
        chat.ask()
    assert backends.load_settings()[0]["proofs"] == before and backends.current()[2]["ready"]


def test_consent_withdrawn_stops_the_next_turn(claude, shop):
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    backends.revoke_app_consent("claude_code")
    before = len(runs(claude))
    with pytest.raises(backends.BackendError):
        chat.ask()
    assert len(runs(claude)) == before


@pytest.mark.parametrize("mode, resumes", [("resume-fails", False), ("resume-no-init", True), ("resume-extra-tool", False),
                                           ("no-resume-help", False)])
def test_codex_fallbacks(codex, shop, mode, resumes):
    ready(codex)
    chat = Chat(shop, codex.choice())
    codex.mode(mode)
    chat.ask()
    before = len(runs(codex))
    assert chat.ask().text
    calls = runs(codex)[before:]
    if resumes:  # the proof passed, the real resume did not say which session it was
        assert [c["argv"][:2] == ["exec", "resume"] for c in calls] == [True, False]
        assert chat.session["reason"].startswith("이어가기 실패")
    else:
        assert len(calls) == 1 and calls[0]["argv"][:2] != ["exec", "resume"]
        assert chat.session["reason"] == keepsession.NOT_CAPABLE


def test_second_question_waits(claude, shop, monkeypatch):
    ready(claude)
    chat = Chat(shop, claude.choice())
    other = Chat(shop, claude.choice())
    monkeypatch.setenv("FAKE_DELAY", "0.5")

    async def both():
        first = asyncio.create_task(chat.turn())
        await asyncio.sleep(0.2)
        await asyncio.gather(first, other.turn())

    before = len(runs(claude))
    asyncio.run(both())
    assert "queued" in other.phases
    assert [flags(c["argv"]) for c in runs(claude)[before:]] == [["--session-id"], ["--resume"]] or \
        other.session["state"] == "start"  # the other chat object has no history: a new session, after the first
    assert other.session["reason"] == keepsession.EARLIER_CHANGED


def wiki_call(project, choice, prompt=PROMPT, unit="page-1"):
    async def call():
        with apps.clicked(), keepsession.unit(project.root, "wiki", unit):
            return await backends.complete(choice, prompt, project.root)
    return call


def test_wiki_sends_less_the_second_time_and_parallel_goes_one_shot(claude, shop, monkeypatch):
    ready(claude)
    asyncio.run(wiki_call(shop, claude.choice())())
    before = len(runs(claude))
    asyncio.run(wiki_call(shop, claude.choice())())
    second = runs(claude)[-1]
    assert flags(second["argv"]) == ["--resume"] and "이미 보낸 것과 같습니다" in second["prompt"]
    assert len(second["prompt"]) < len(PROMPT)
    assert second["prompt"].rstrip().endswith("answer 에 문서 글만 넣으세요.")
    monkeypatch.setenv("FAKE_DELAY", "0.5")

    async def both():
        await asyncio.gather(wiki_call(shop, claude.choice())(), wiki_call(shop, claude.choice())())

    before = len(runs(claude))
    asyncio.run(both())
    assert sorted(len(flags(c["argv"])) for c in runs(claude)[before:]) == [0, 1]


def test_sub_session_is_dropped_and_bad_role_refused(claude, shop):
    ready(claude)
    unit = keepsession.Unit(str(shop.root.resolve()), "wiki", "page-1")
    with pytest.raises(ValueError):
        keepsession_run.session_for(unit, "sub-4")
    with apps.clicked(), keepsession_run.session_for(unit, "sub-1") as handle:
        asyncio.run(backends.complete(claude.choice(), PROMPT, shop.root))
        entry = keepsession.get(shop.root, handle.unit.key)
        assert entry and entry["files"] and handle.unit.key.endswith("#sub-1")
    assert keepsession.get(shop.root, handle.unit.key) is None and not os.path.exists(entry["files"][0])
    assert keepsession.current() is None


# --- OpenCode: the pool -------------------------------------------------------------------------------------

@pytest.fixture
def opencode(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SESSIONS", "1")
    monkeypatch.setenv("FAKE_PIDS", str(tmp_path / "pids"))
    backends.update_settings({"backend": "opencode"})
    choice = backends.Choice("opencode", None, "saved")
    assert asyncio.run(backends.prove(choice))["ok"]
    return choice


def pids(tmp_path, role="serve"):
    text = (tmp_path / "pids").read_text() if (tmp_path / "pids").exists() else ""
    return [int(line.split()[1]) for line in text.splitlines() if line.startswith(role + " ")]


def test_opencode_reuses_server_and_session(opencode, shop, fake_cli, tmp_path):
    chat = Chat(shop, opencode)
    start = len(pids(tmp_path))

    async def three():
        for question in ("금액은?", "합계는?", "평균은?"):
            await chat.turn(question)
        return keepsession_run.view()

    seen = asyncio.run(three())
    assert seen["count"] == 1 and len(pids(tmp_path)) == start + 1
    assert chat.session["state"] == "resume" and chat.session["turn"] == 3
    session = chat.entry()["session"]
    calls = [c for c in fake_cli.calls() if c["argv"][0] == "run" and c.get("prompt")][-3:]
    assert "--session" not in calls[0]["argv"]
    assert all(c["argv"][c["argv"].index("--session") + 1] == session for c in calls[1:])
    assert all("이전 질문" not in c["prompt"] and len(c["prompt"]) < len(calls[0]["prompt"]) / 2 for c in calls[1:])


def test_pool_limits_memory_idle_and_shutdown(opencode, shop, tmp_path, monkeypatch):
    backends.update_settings({"keep_session": {"servers": 3}})
    now = [1000.0]
    monkeypatch.setattr(keepsession_run, "_clock", lambda: now[0])

    async def work():
        pool = keepsession_run.pool()
        chats = [Chat(shop, opencode, unit=f"c{n}") for n in range(4)]
        for chat in chats:
            await chat.turn()
            now[0] += 1
        keys = [keepsession.unit_key("chat", f"c{n}") for n in range(4)]
        assert [k for _, k in pool.entries] == keys[1:]  # the least recently used went
        limits = keepsession_run._limits()
        sizes = {mark: 2000 << 20 for mark in pool.entries}
        monkeypatch.setattr(pool, "rss", lambda: {m: s for m, s in sizes.items() if m in pool.entries})
        busy = next(iter(pool.entries))
        pool.entries[busy].busy = True
        await pool.guard({**limits, "memory_mb": 1000})
        assert list(pool.entries) == [busy]  # a running turn's server is never closed
        pool.entries[busy].busy = False
        unit = keepsession.Unit(str(shop.root.resolve()), "wiki", "p")
        monkeypatch.setattr(pool, "rss", lambda: {})
        with keepsession_run.session_for(unit, "sub-1") as handle:
            with apps.clicked():
                await backends.complete(opencode, PROMPT, shop.root)
            assert len(pool.entries) == 2
        assert [k for _, k in pool.entries] == [busy[1]]  # closing the handle closed its server
        assert keepsession.get(shop.root, handle.unit.key) is None
        now[0] += 31 * 60
        await pool.tick()
        assert not pool.entries
        await Chat(shop, opencode, unit="last").turn()
        assert len(pool.entries) == 1
        keepsession_run.shutdown()
        assert not pool.entries
        await asyncio.sleep(0.3)

    asyncio.run(work())
    for pid in pids(tmp_path):
        assert gone(pid)


def test_opencode_session_not_found_falls_back(opencode, shop, tmp_path):
    chat = Chat(shop, opencode)

    async def two():
        await chat.turn()
        for known in (tmp_path / "home" / "opencode").iterdir():  # the program forgot it
            known.unlink()
        await chat.turn()

    asyncio.run(two())
    assert chat.session["reason"].startswith("이어가기 실패") and chat.entry() is None


def test_a_work_pcs_plugins_do_not_stop_a_session_from_going_on(claude, shop):
    """0.8.10.2: the plugins of a work PC and the tool server they bring are in every new run too: the resumed run
    is taken (only built-in tools, which a new run never has, or a mode that runs tools unasked are refused)."""
    claude.mode("corp-plugins")
    ready(claude)
    chat = Chat(shop, claude.choice())
    chat.ask()
    before = len(runs(claude))
    assert chat.ask().text
    assert [flags(c["argv"]) for c in runs(claude)[before:]] == [["--resume"]]


def test_closing_and_reopening_an_answer_copy_resumes_until_even_a_same_stamp_swap(claude, shop):
    """A held tool server must refer to the warehouse that was checked for this question."""
    import shutil
    from askdb import read_snapshot, scoped, web

    ready(claude)
    chat = Chat(shop, claude.choice())
    hub = web.Hub()

    async def ask():
        async with read_snapshot.use(shop, hub) as current:
            token = scoped.FILE.set(current.warehouse)
            try:
                await chat.turn("금액은?")
            finally:
                scoped.FILE.reset(token)

    asyncio.run(ask())
    assert chat.session["state"] == "start"
    asyncio.run(ask())
    assert chat.session["state"] == "resume"
    new = shop.warehouse.with_suffix(".building")
    shutil.copy2(shop.warehouse, new)
    new.replace(shop.warehouse)
    asyncio.run(ask())
    assert chat.session["state"] == "start" and chat.session["reason"] == "자료가 바뀜"
