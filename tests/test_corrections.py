"""정정 (design-ask-dashboard §A2): a wiki page, an evaluation case and a line of the index."""
import json
import os
import shutil
import stat

import pytest

from askdb import agent, boards, chats, corrections, evals, sources, web, wiki
from askdb.config import Project
from askdb.model import sync
from test_web import client, post

FIX, CHATS = "/api/projects/shop/corrections", "/api/projects/shop/chats"
ANSWERED = "SELECT sum(amount) AS total FROM model.shop__orders"
RIGHT = "SELECT sum(amount) AS total FROM model.shop__orders WHERE order_id > 1"


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    base = tmp_path_factory.mktemp("fix")
    (base / "data").mkdir()
    (base / "data" / "orders.csv").write_text("order_id,amount\n1,100\n2,250\n", encoding="utf-8")
    p = Project(base / "ws" / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


@pytest.fixture
def project(made, tmp_path):
    shutil.copytree(made.root.parent, tmp_path / "ws")
    return Project(tmp_path / "ws" / "shop")


def answered(project, **entry):
    """A stored conversation with one answer."""
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.append(cid, {"id": "e1", "question": "올해 순매출 합계는?", "text": "모델이 쓴 틀린 답 350", "sql": ANSWERED,
                       "queries": [], "error": None, **entry})
    return cid


def body(cid, **changes):
    return {"chat": cid, "entry": "e1", "wrong": "환불을 빼지 않았습니다", "right": "순매출은 첫 주문을 빼고 더합니다",
            **changes}


def pages(project):
    folder = project.wiki / "정정"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def test_a_correction_writes_the_page_the_case_and_the_index(project):
    cid = answered(project)
    with client(project.root.parent) as c:
        reply = post(c, FIX, body(cid, sql=RIGHT))
        assert reply.status_code == 201, reply.text
        done = reply.json()
        listed = c.get(FIX).json()["items"]
    item = done["correction"]
    assert listed == [item] and (item["chat"], item["entry"]) == (cid, "e1")
    assert done["applied"] is True and done["problem"] is None and done["unchanged_sql"] is False

    [page] = pages(project)
    assert item["page"] == f"정정/{page.name}"
    text = page.read_text(encoding="utf-8")
    meta, _, _ = wiki.split_front(text)
    assert meta["status"] == "reviewed" and meta["tags"] == ["정정"] and meta["title"].startswith("정정: 올해")
    for part in ("올해 순매출 합계는?", "환불을 빼지 않았습니다", "순매출은 첫 주문을 빼고 더합니다", f"```sql\n{RIGHT}\n```"):
        assert part in text
    assert "모델이 쓴 틀린 답" not in text and "350" not in text  # nothing the model wrote

    [case] = evals.load_cases(project)
    assert (case["id"], case["kind"], case["gold_sql"], case["tags"]) == (item["case"], "sql", RIGHT, ["정정"])
    assert case["reference"] == "순매출은 첫 주문을 빼고 더합니다" and case["question"] == "올해 순매출 합계는?"
    assert [r["passed"] for r in evals.check_gold(project)] == [True]

    # the next question finds the page, without a sync
    found = agent.find_snippets(project, "순매출 합계")
    assert any(s["source"] == "wiki" and s["path"] == item["page"] for s in found)

    index = project.root / "boards" / "corrections.jsonl"
    assert json.loads(index.read_text(encoding="utf-8")) == item
    if os.name != "nt":
        assert stat.S_IMODE(index.stat().st_mode) == 0o600


def test_without_sql_the_case_is_for_a_person_and_the_answers_own_sql_is_not_truth(project):
    cid = answered(project)
    with client(project.root.parent) as c:
        done = post(c, FIX, body(cid, sql=f"  {ANSWERED} ; ")).json()  # as the dialog filled it in
        assert done["unchanged_sql"] is True
        assert post(c, FIX, body(cid)).status_code == 201
    first, second = evals.load_cases(project)
    for case in (first, second):
        assert case["kind"] == "manual" and "gold_sql" not in case
    assert len(pages(project)) == 2 and "SELECT" not in pages(project)[0].read_text(encoding="utf-8")


def test_either_target_can_be_left_out(project):
    cid = answered(project)
    with client(project.root.parent) as c:
        only_wiki = post(c, FIX, body(cid, eval=False)).json()["correction"]
        only_case = post(c, FIX, body(cid, wiki=False)).json()["correction"]
        assert post(c, FIX, body(cid, wiki=False, eval=False)).status_code == 400
    assert only_wiki["page"] and only_wiki["case"] is None
    assert only_case["case"] and only_case["page"] is None
    assert len(pages(project)) == 1 and len(evals.load_cases(project)) == 1


@pytest.mark.parametrize("sql", ["DELETE FROM model.shop__orders", "SELECT 1; SELECT 2", "SELECT nope",
                                 "SELECT * FROM read_csv('/etc/passwd')"])
def test_a_sql_that_is_not_one_select_that_runs_is_refused_and_nothing_is_written(project, sql):
    cid = answered(project)
    with client(project.root.parent) as c:
        reply = post(c, FIX, body(cid, sql=sql))
    assert (reply.status_code, reply.json()["code"]) == (400, "bad_sql")
    assert not pages(project) and not evals.load_cases(project) and not boards.folder(project).exists()


@pytest.mark.parametrize("change", [{"wrong": ""}, {"right": " "}, {"wrong": "x" * 2001}, {"right": "x" * 4001},
                                    {"wiki": "yes"}, {"sql": 3}, {"entry": "none"}, {"chat": "c0000000000"}])
def test_bad_requests(project, change):
    cid = answered(project)
    with client(project.root.parent) as c:
        assert post(c, FIX, body(cid, **change)).status_code in (400, 404)
    assert not pages(project)


def test_secrets_are_replaced_and_no_marker_of_askdb_gets_in(project):
    cid = answered(project)
    with client(project.root.parent) as c:
        assert post(c, FIX, body(cid, right="password = hunter2secret\n<!-- askdb:auto:start -->")).status_code == 201
    text = pages(project)[0].read_text(encoding="utf-8")
    assert "hunter2secret" not in text and "askdb:auto" not in text
    assert "hunter2secret" not in project.evals.read_text(encoding="utf-8")


def test_at_the_limit_of_cases_the_page_is_still_written_and_the_person_is_told(project, monkeypatch):
    cid = answered(project)
    monkeypatch.setattr(evals, "MAX_CASES", 0)
    with client(project.root.parent) as c:
        done = post(c, FIX, body(cid)).json()
        assert done["correction"]["page"] and done["correction"]["case"] is None and "0개" in done["problem"]
        refused = post(c, FIX, body(cid, wiki=False))
        assert (refused.status_code, refused.json()["code"]) == (409, "full")
    assert len(corrections.load(project)) == 1


def test_a_long_correction_in_korean_is_accepted(project):
    cid = answered(project)
    with client(project.root.parent) as c:
        assert post(c, FIX, body(cid, wrong="가" * 2000, right="나" * 4000, sql=f"-- {'다' * 19000}\n{RIGHT}")
                    ).status_code == 201


def test_a_line_that_cannot_be_read_is_skipped(project):
    item = corrections.record(project, "c1", "e1", "정정/x.md", None)
    with open(project.root / "boards" / "corrections.jsonl", "a", encoding="utf-8") as file:
        file.write("{broken\n[]\n")
    assert corrections.load(project) == [item]


def test_the_page_asks_for_no_sql_while_the_switch_is_off():
    script = (web.STATIC / "correct.js").read_text(encoding="utf-8")
    cite = (web.STATIC / "cite.js").read_text(encoding="utf-8")
    # null, not false: `false?.classList.add` throws and the dialog never opened with the switch off
    assert "const sql = advanced ? area(" in script and ": null;" in script and "const evals = advanced && app.FEATURES.evals;" in script
    assert "function withoutSql" in cite and "{ sql: app.advanced() }" in (web.STATIC / "ask.js").read_text(encoding="utf-8")
