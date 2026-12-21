"""Answer quality evaluation (design v07 §9): cases, grading, runs, routes and `askdb eval`."""
import asyncio
import datetime as dt
import json
import shutil

import pytest
import yaml

from askdb import agent, backends, cli, evals, sources
from askdb.config import Project
from askdb.model import sync
from test_web import (CHATS, SHOP, Gate, answered, ask, client, gate, new_chat, pass_test, post, show, until,
                      use_opencode)

API = "/api/projects/shop"
EVALS = f"{API}/evals"
GOLD = "SELECT sum(amount) FROM model.shop__orders WHERE status = 'paid'"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A synced `shop` project with the sample cases, to be copied."""
    base = tmp_path_factory.mktemp("evals")
    shutil.copytree(SHOP / "data", base / "data")
    project = Project(base / "ws" / "shop")
    project.init()
    sources.add(project, str(base / "data"), "shop")
    shutil.copy(SHOP / "overrides.yml", project.overrides)
    shutil.copy(SHOP / "evals.yml", project.evals)
    sync(project)
    return base / "ws"


@pytest.fixture
def workspace(built, tmp_path):
    shutil.copytree(built, tmp_path / "ws")
    return tmp_path / "ws"


@pytest.fixture
def project(workspace):
    return Project(workspace / "shop")


def put(c, cases, sha=None):
    sha = c.get(EVALS).json()["sha"] if sha is None else sha
    return post(c, EVALS, {"cases": cases, "sha": sha}, "PUT")


def finished(c):
    return until(lambda: (found := c.get(EVALS).json())["running"] is None and found, "the end of the run")


def run_file(c, rid):
    reply = c.get(f"{EVALS}/runs/{rid}")
    assert reply.status_code == 200, reply.text
    return reply.json()


def case(number, kind="manual", **more):
    return {"id": f"c{number}", "question": f"평가 {number}", "kind": kind, **more}


# --- cases --------------------------------------------------------------------------------------

def answer(text="", **more):
    return agent.Answer(text=text, **more)


@pytest.mark.parametrize("phrases, said, passed", [
    (["순 매출"], "11월 순매출은 5원입니다.", True),
    (["Net Sales"], "**NET\n  SALES**", True),
    (["순매출"], "순매출", True),  # a decomposed phrase
    (["STRASSE"], "Straße", True),
    (["매출", "환불"], "매출만", False),
])
def test_text_grading(project, phrases, said, passed):
    import unicodedata

    if phrases == ["순매출"]:
        phrases = [unicodedata.normalize("NFD", phrases[0])]
    graded, note = evals.grade(project, {"id": "a", "kind": "text", "must_include": phrases}, answer(said))
    assert graded is passed and (note == "") is passed


def test_grading_per_kind(project):
    assert evals.grade(project, {"id": "a", "kind": "manual"}, answer("x"))[0] is None
    assert evals.grade(project, {"id": "a", "kind": "clarify"}, answer(clarification="기간은?")) == (True, "")
    assert evals.grade(project, {"id": "a", "expect": "clarify"}, answer("x"))[0] is False
    sql = {"id": "a", "gold_sql": GOLD}
    result = {"columns": ["x"], "rows": [[235000]], "truncated": False}
    assert evals.grade(project, sql, answer()) == (False, "SQL 근거 없이 답함")
    assert evals.grade(project, sql, answer(result=result, queries=["SELECT * FROM agents.root"])) == (True, "")
    assert evals.grade(project, sql, answer(result=result)) == (False, "agents 스키마를 조회하지 않음")
    given = answer(result=result)
    given.catalog_given = True  # text mode: askdb read `agents` for the model
    assert evals.grade(project, sql, given) == (True, "")


def test_old_files_and_missing_files(project):
    cases = evals.public_cases(evals.load_cases(project))
    assert [c["kind"] for c in cases] == ["sql"] * 5 + ["clarify"]
    project.evals.write_text("cases:\n  - {question: 언제, expect: clarify, from: 2026-10-01}\n", encoding="utf-8")
    [shown] = evals.public_cases(evals.load_cases(project))
    assert (shown["id"], shown["kind"], shown["from"]) == ("case1", "clarify", "2026-10-01")
    project.evals.unlink()
    assert evals.load_cases(project) == [] and evals.check_gold(project) == []
    with pytest.raises(SystemExit, match="평가 셋이 없습니다"):
        evals.print_gold(project)


def test_check_gold_gives_records(project):
    records = evals.check_gold(project)
    assert [(r["passed"], r["note"]) for r in records] == [(True, "")] * 5
    assert records[0]["id"] == "monthly_revenue"


def test_save_cases_guard_and_limits(project):
    header = project.evals.read_text(encoding="utf-8").splitlines()[0]
    sha = evals.sha_of(project)
    cases = evals.public_cases(evals.load_cases(project))
    cases[-1]["expect"] = "clarify"  # as an old case might arrive
    cases.append({"question": " 새 질문 ", "kind": "text", "must_include": ["매출", ""], "gold_sql": ""})
    new = evals.save_cases(project, cases, sha)
    assert new == evals.sha_of(project) != sha
    text = project.evals.read_text(encoding="utf-8")
    assert text.startswith(header + "\n") and "gold_sql: |" in text and "expect: " not in text
    saved = evals.load_cases(project)
    assert len(saved) == 7 and saved[-1]["question"] == "새 질문" and saved[-1]["must_include"] == ["매출"]
    assert saved[-1]["id"] and "gold_sql" not in saved[-1]
    assert saved[0]["expected_rows"] == [["2026-10", 80000], ["2026-11", 155000]] and saved[0]["ordered"] is True
    assert [r["passed"] for r in evals.check_gold(project)] == [True] * 5

    with pytest.raises(evals.CaseError) as stale:
        evals.save_cases(project, cases, sha)
    assert (stale.value.code, stale.value.status) == ("stale", 409)
    refusals = [[case(1), case(1)], [case(n) for n in range(201)], [{"question": "?", "kind": "sql"}],
                [case(1, "text")], [case(1, "nope")], [case(1, question="가" * 4001)], [case(1, id="a/b")],
                [case(1, "sql", gold_sql="x" * 20001)], [case(1, "text", must_include=["a"] * 11)],
                [case(1, expected_rows=[1])], [case(1, ordered="yes")], [case(1, tolerance=-1)], "cases"]
    before = project.evals.read_bytes()
    for bad in refusals:
        with pytest.raises(evals.CaseError):
            evals.save_cases(project, bad, new)
    assert project.evals.read_bytes() == before and not list(project.root.glob(".evals*"))


def test_save_makes_a_file(project):
    project.evals.unlink()
    evals.save_cases(project, [case(1, expected_rows=[[dt.date(2026, 10, 1), None]])], evals.sha_of(project))
    assert yaml.safe_load(project.evals.read_text(encoding="utf-8"))["cases"][0]["expected_rows"] == [
        [dt.date(2026, 10, 1), None]]


# --- routes -------------------------------------------------------------------------------------

def test_case_routes(workspace):
    with client(workspace) as c:
        found = c.get(EVALS).json()
        assert set(found) == {"sha", "cases", "runs", "median", "running"}
        assert len(found["cases"]) == 6 and (found["runs"], found["running"], found["median"]) == ([], None, None)
        reply = put(c, [case(1)])
        assert reply.status_code == 200 and reply.json()["cases"] == [case(1)]
        stale = put(c, [case(2)], found["sha"])
        assert (stale.status_code, stale.json()["code"]) == (409, "stale")
        assert put(c, [case(1, "sql")]).status_code == 400
        big = put(c, [case(1, reference="a" * 20000)] * 60)
        assert big.status_code == 413
        assert put(c, [case(n, reference="a" * 20000) for n in range(5)]).status_code == 200  # over 64 KB
        gold = put(c, [case(1, "sql", gold_sql=GOLD), case(2, "sql", gold_sql="SELECT nope")])
        assert gold.status_code == 200
        records = post(c, f"{EVALS}/gold").json()["records"]
        assert [(r["id"], r["passed"]) for r in records] == [("c1", True), ("c2", False)]


def test_a_run_through_the_cli_records_every_field(workspace, project, fake_cli):
    with client(workspace) as c:
        pass_test(c)
        assert put(c, [case(1, "text", must_include=["확인 했"]), case(2, "manual", reference="기준"),
                       case(3, "sql", gold_sql=GOLD), case(4, "clarify")]).status_code == 200
        reply = post(c, f"{EVALS}/runs")
        assert reply.status_code == 202, reply.text
        rid = reply.json()["id"]
        assert evals.RUN_ID.fullmatch(rid)
        found = finished(c)
        run = run_file(c, rid)
        assert set(run) == {"id", "started_at", "ended_at", "askdb", "backend", "model", "mode", "synced_at",
                            "cancelled", "cases", "score"}
        assert (run["backend"], run["model"], run["mode"], run["cancelled"]) == ("OpenCode", "기본 모델", "tool", False)
        assert run["ended_at"] and run["synced_at"] and run["askdb"]
        assert run["score"] == {"passed": 1, "failed": 2, "waiting": 1, "total": 4}
        for record in run["cases"]:
            assert {"id", "question", "kind", "passed", "note", "seconds", "queries", "sql", "answer", "error",
                    "judged"} <= set(record)
            assert record["error"] is None and record["queries"] == 1 and record["judged"] is False
            assert record["answer"] == "확인했습니다." and record["sql"].startswith("SELECT order_id")
        sql = run["cases"][2]
        assert sql["note"] == "결과 불일치" and sql["expected"]["rows"] == [[235000]]
        assert sql["got"]["columns"] == ["order_id", "amount"] and len(sql["got"]["rows"]) <= 20
        [shown] = found["runs"]
        assert shown["results"] == {"c1": True, "c2": None, "c3": False, "c4": False}
        assert shown["score"] == run["score"] and found["median"] is not None

        # each question went out alone, as a chat question would, and nothing joined a conversation
        prompts = [call["prompt"] for call in fake_cli.runs()[-4:]]
        assert [p.rsplit("질문: ", 1)[1] for p in prompts] == [f"평가 {n}" for n in range(1, 5)]
        assert not any("이전 질문" in p for p in prompts)
        assert c.get(CHATS).json()["nodes"] == []
        assert not list(project.chats.glob("c*.json*"))

        # judging
        judge = f"{EVALS}/runs/{rid}/cases/c2"
        done = post(c, judge, {"passed": True}, "PATCH").json()
        assert done == {"passed": True, "score": {"passed": 2, "failed": 2, "waiting": 0, "total": 4}}
        assert run_file(c, rid)["cases"][1]["judged"] is True
        assert c.get(EVALS).json()["runs"][0]["judged"] == ["c2"]
        post(c, f"{EVALS}/runs/{rid}/cases/c1", {"passed": False}, "PATCH")  # a graded one may be overruled
        assert run_file(c, rid)["score"] == {"passed": 1, "failed": 3, "waiting": 0, "total": 4}
        assert post(c, judge, {"passed": "yes"}, "PATCH").status_code == 400
        assert post(c, f"{EVALS}/runs/{rid}/cases/nope", {"passed": True}, "PATCH").status_code == 404
        for bad in ("r20000101-000000", "..%2F..%2Fproject", "r1", "%2e%2e"):
            assert c.get(f"{EVALS}/runs/{bad}").status_code == 404, bad
            assert post(c, f"{EVALS}/runs/{bad}/cases/c1", {"passed": True}, "PATCH").status_code == 404

        # chosen cases only
        assert post(c, f"{EVALS}/runs", {"cases": ["zz"]}).status_code == 404
        assert post(c, f"{EVALS}/runs", {"cases": []}).status_code == 400
        second = post(c, f"{EVALS}/runs", {"cases": ["c1"]}).json()["id"]
        assert second > rid and [r["id"] for r in finished(c)["runs"]] == [second, rid]


def test_a_failed_question_is_a_failed_case(workspace, fake_cli):
    with client(workspace) as c:
        pass_test(c)
        put(c, [case(1)])
        fake_cli.mode("noisy")
        rid = post(c, f"{EVALS}/runs").json()["id"]
        finished(c)
        [record] = run_file(c, rid)["cases"]
        assert record["passed"] is False and record["error"].startswith("OpenCode가 답을 제출하지 않고")
        assert "10.1.2.3" not in json.dumps(record)


def test_old_runs_are_dropped(project):
    run = {"askdb": "x", "cases": []}
    for number in range(103):
        evals.write_run(project, {**run, "id": f"r20260101-{number:06d}"})
    ids = evals.run_ids(project)
    assert len(ids) == 100 and ids[0] == "r20260101-000102" and ids[-1] == "r20260101-000003"


def test_a_run_takes_one_slot_like_a_question(workspace, gate, monkeypatch):
    monkeypatch.setenv("ASKDB_MAX_ASKS", "3")  # the default is 20
    with client(workspace) as c:
        put(c, [case(1), case(2)])
        chats = [new_chat(c) for _ in range(3)]
        for number, cid in enumerate(chats):
            assert ask(c, cid, f"질문 {number}").status_code == 202
        until(lambda: len(gate.started) == 3)
        assert post(c, f"{EVALS}/runs").status_code == 202
        running = c.get(EVALS).json()["running"]
        assert (running["done"], running["total"], running["case"], running["phase"]) == (0, 2, "c1", "queued")
        assert "평가 1" not in gate.started  # all three slots are taken
        gate.released.add("질문 0")
        until(lambda: "평가 1" in gate.started)
        fourth = new_chat(c)
        assert ask(c, fourth, "질문 3").status_code == 202
        answered(c, chats[0])
        assert "질문 3" not in gate.started  # two questions and the run hold the three slots
        assert show(c, fourth)["running"]["started_at"] is None
        assert "평가 2" not in gate.started  # one case at a time
        assert gate.histories["평가 1"] == []
        gate.opened = True
        assert finished(c)["runs"][0]["score"]["total"] == 2


def test_cancel_keeps_finished_cases(workspace, gate):
    with client(workspace) as c:
        put(c, [case(1), case(2), case(3)])
        assert post(c, f"{EVALS}/runs/cancel").json() == {"cancelled": False}
        rid = post(c, f"{EVALS}/runs").json()["id"]
        gate.released.add("평가 1")
        until(lambda: "평가 2" in gate.started)
        running = c.get(EVALS).json()
        assert running["running"]["done"] == 1 and running["runs"] == []  # the running one is not listed
        assert run_file(c, rid)["cases"][0]["id"] == "c1"
        busy = post(c, f"{EVALS}/runs/{rid}/cases/c1", {"passed": True}, "PATCH")
        assert (busy.status_code, busy.json()["code"]) == (409, "busy")
        assert post(c, f"{EVALS}/runs/cancel").json() == {"cancelled": True}
        found = c.get(EVALS).json()
        assert found["running"] is None and found["runs"][0]["cancelled"] is True
        run = run_file(c, rid)
        assert run["cancelled"] is True and run["ended_at"] and [r["id"] for r in run["cases"]] == ["c1"]
        assert "평가 3" not in gate.started
        assert not c.app.state.hubs["shop"].eval["running"]


def test_closing_the_server_ends_the_run(workspace, project, gate):
    with client(workspace) as c:
        put(c, [case(1)])
        rid = post(c, f"{EVALS}/runs").json()["id"]
        until(lambda: gate.started)
    run = evals.read_run(project, rid)
    assert run["cancelled"] is True and run["cases"] == []


def test_a_run_cancelled_before_it_began(workspace, project, gate, monkeypatch):
    real = asyncio.create_task

    def create_task(coroutine, **options):
        task = real(coroutine, **options)
        if coroutine.__name__ == "execute":
            task.cancel()
        return task

    with client(workspace) as c:
        put(c, [case(1)])
        monkeypatch.setattr(asyncio, "create_task", create_task)
        rid = post(c, f"{EVALS}/runs").json()["id"]
        monkeypatch.undo()
        until(lambda: not c.app.state.hubs["shop"].eval["running"])
    assert evals.read_run(project, rid)["cancelled"] is True


def test_a_run_is_refused(workspace, project, gate, monkeypatch):
    with client(workspace) as c:
        def refused(code):
            reply = post(c, f"{EVALS}/runs")
            assert (reply.status_code, reply.json()["code"]) == (409 if code != "no_cases" else 400, code), reply.text
            return reply.json()["error"]

        put(c, [])
        refused("no_cases")
        put(c, [case(1)])
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        assert refused("sync") == "동기화가 끝나면 시작할 수 있습니다."
        hub.sync["running"] = False
        hub.wiki["running"] = True
        assert "위키" in refused("busy")
        hub.wiki["running"] = False
        c.portal.call(hub.edit.acquire)
        refused("busy")
        c.portal.call(hub.edit.release)
        assert evals.run_ids(project) == []
        assert post(c, f"{EVALS}/runs").status_code == 202
        assert refused("busy") == "이미 평가 중입니다."
        assert post(c, f"{API}/sync").json()["error"].startswith("평가가 끝나면 동기화할 수 있습니다.")
        gate.opened = True
        finished(c)
        monkeypatch.setattr(backends, "current", lambda: (
            {}, backends.Choice("opencode", None, "auto"), {"ready": False, "reason": "연결 필요"}))
        refused("ai_not_ready")
        project.warehouse.unlink()
        refused("no_warehouse")


def test_a_run_is_refused_during_the_connection_test(workspace, fake_cli):
    with client(workspace) as c:
        pass_test(c)
        put(c, [case(1)])
        fake_cli.mode("hang")
        assert post(c, "/api/settings/test").status_code == 202
        reply = post(c, f"{EVALS}/runs")
        assert (reply.status_code, reply.json()["error"]) == (409, "연결 테스트 중에는 평가할 수 없습니다.")
        assert post(c, "/api/settings/test/cancel").json() == {"cancelled": True}


# --- askdb eval ---------------------------------------------------------------------------------
# The expected text was captured from askdb before `evals.py` was changed.

NAMES = ["monthly_revenue", "daily_revenue_filter", "repurchase_rate", "revenue_by_channel_join", "cac_november"]


def command(capsys, *args):
    with pytest.raises(SystemExit) as end:
        cli.main(["eval", *args])
    return end.value.code, capsys.readouterr().out


def test_the_gold_check_prints_as_before(project, tmp_path, capsys):
    assert command(capsys, str(project.root), "--gold-only") == (0, "".join(f"PASS  {n}  \n" for n in NAMES))
    shutil.copytree(SHOP, tmp_path / "example")
    assert command(capsys, str(tmp_path / "example"), "--gold-only") == (1, "".join(
        f"FAIL  {n}  웨어하우스가 없습니다. 먼저 `askdb sync` 를 실행하세요.\n" for n in NAMES))


def test_the_model_run_prints_as_before(project, fake_cli, capsys):
    assert asyncio.run(backends.prove(backends.Choice("opencode", None, "auto")))["ok"]
    code, out = command(capsys, str(project.root))
    [written] = project.artifacts.glob("eval-*.json")
    assert (code, out) == (1, "연결: OpenCode · 기본 모델\n"
                           + "".join(f"FAIL  {n}  결과 불일치\n" for n in NAMES)
                           + "FAIL  ambiguous_performance  되묻거나 가정을 밝히지 않음\n"
                           + f"\n정확도 0/6\n상세: {written}\n")
    records = json.loads(written.read_text(encoding="utf-8"))
    assert set(records[0]) == {"id", "backend", "model", "passed", "note", "queries", "input_tokens",
                               "output_tokens", "sql", "answer"}


def test_a_manual_case_in_the_command_waits(project, fake_cli, capsys):
    project.evals.write_text("cases:\n  - {id: m, question: 무엇, kind: manual}\n", encoding="utf-8")
    assert asyncio.run(backends.prove(backends.Choice("opencode", None, "auto")))["ok"]
    code, out = command(capsys, str(project.root))
    assert code == 0 and "WAIT  m  사람이 확인해야 합니다\n\n정확도 0/0\n확인 대기 1\n" in out


def test_a_conversations_model_does_not_reach_an_evaluation(workspace, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    with client(workspace) as c:
        pass_test(c)
        cid = new_chat(c)
        reply = c.patch(f"{CHATS}/{cid}", json={"model": "corp/llm-b", "effort": "low"},
                        headers={"Origin": "http://127.0.0.1:8765"})
        assert reply.status_code == 200, reply.text
        assert put(c, [case(1, "text", must_include=["확인 했"])]).status_code == 200
        before = len(fake_cli.runs())
        rid = post(c, f"{EVALS}/runs").json()["id"]
        finished(c)
        run = run_file(c, rid)
        assert (run["backend"], run["model"], run["cancelled"]) == ("OpenCode", "기본 모델", False)
        assert [r["error"] for r in run["cases"]] == [None]
        assert len(fake_cli.runs()) == before + 1 and "--model" not in fake_cli.runs()[-1]["argv"]
        assert c.get(f"{CHATS}/{cid}").json()["node"]["model"] == "corp/llm-b"  # the conversation keeps its own
