"""Automatic organising (자동 정리), the web layer: settings, runs, proposals, the log and undo, the marks, the
triggers of the background worker, what may leave to the model, the person's own changes and crash recovery.
The worker is stopped (`app`) and looked at by hand (`tick`) so that nothing happens behind a test's back; a
scripted model stands for the connection."""
import asyncio
import contextlib
import json
import re
import time
from pathlib import Path

import pytest

from askdb import agent, apps, autoorg, backends, categories, chats, sources, web, web_autoorg, wiki, wiki_fs
from askdb.autoorg_adapters import ChatsAdapter

from test_wiki import CHOICE, HEADERS, READY, client, project as wiki_project  # noqa: F401
from test_wiki_ai import Model

B = "/api/projects/shop"
AO = B + "/autoorg"
DISCLOSURE = "정리를 위해 제목과 짧은 발췌(최대 200자)가 AI 연결로 전송됩니다."
NOT_READY = {"ready": False, "reason": "AI 연결이 없습니다."}


# --- helpers --------------------------------------------------------------------------------------------

def send(c, method, path, data=None):
    return c.request(method, path, json={} if data is None else data, headers=HEADERS)


def until(found, what="the expected state", seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = found()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"{what} never came")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(autoorg, "QUIET", 0)
    monkeypatch.setattr(web_autoorg, "QUIET_ASK", 0)


@pytest.fixture
def model(monkeypatch):
    fake = Model(json.dumps({"items": []}))
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *a: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    yield fake
    fake.hold = False


def connection(monkeypatch, choice=CHOICE, ai=READY):
    monkeypatch.setattr(backends, "status_of", lambda *a: ai)
    monkeypatch.setattr(backends, "current", lambda: ({}, choice, ai))


@pytest.fixture
def answers(monkeypatch):
    """What a chat question is answered with: the text, not a model."""
    given = {"text": "ANSWERTEXT-SECRET-0001"}

    async def fake(project, question, history, choice, on_query, enter, **more):
        return agent.Answer(text=given["text"], backend="opencode", model="x"), None

    monkeypatch.setattr(web, "answer", fake)
    return given


async def _stop_worker(runtime):
    runtime.task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await runtime.task


@contextlib.contextmanager
def app(project, worker=False):
    with client(project.root.parent) as c:
        c.project = project
        assert c.get(B).status_code == 200  # the project is open: the worker looks at open ones
        c.runtime = c.app.state.autoorg
        if not worker:
            c.portal.call(_stop_worker, c.runtime)
        yield c


def tick(c):
    c.portal.call(c.runtime.tick)


def settings(c, **trees):
    reply = send(c, "PATCH", AO + "/settings", {"trees": {t: v for t, v in trees.items()}})
    assert reply.status_code == 200, reply.text
    return reply.json()


def overview(c):
    return c.get(AO).json()


def chat(c, title=None, parent=None):
    body = {"type": "chat", "parent": parent, **({"title": title} if title else {})}
    reply = send(c, "POST", B + "/chats", body)
    assert reply.status_code == 201, reply.text
    return reply.json()["node"]["id"]


def folder(c, title, parent=None):
    reply = send(c, "POST", B + "/chats", {"type": "folder", "parent": parent, "title": title})
    assert reply.status_code == 201, reply.text
    return reply.json()["node"]["id"]


def tree(c):
    """{id: (type, title, parent)}: the chat tree as the person sees it."""
    return {n["id"]: (n["type"], n["title"], n["parent"]) for n in c.get(B + "/chats").json()["nodes"]}


def parent_of(c, cid):
    return tree(c)[cid][2]


def idle(c, name="chats"):
    until(lambda: not overview(c)["status"][name]["running"], f"the {name} run to end")


def run(c, name="chats", **body):
    reply = send(c, "POST", f"{AO}/{name}/run", {"scope": "unfiled", **body})
    assert reply.status_code == 202, reply.text
    idle(c, name)


def proposal(c, name="chats"):
    reply = c.get(f"{AO}/{name}/proposal")
    assert reply.status_code == 200, reply.text
    return reply.json()


def ops_of(shown):
    return [i["op"] for g in shown["groups"] for i in g["items"]]


def log(c, name="chats"):
    return c.get(f"{AO}/{name}/log").json()["batches"]


def sent(model):
    return [call.prompt for call in model.calls]


def ask(c, cid, question):
    reply = send(c, "POST", f"{B}/chats/{cid}/ask", {"question": question})
    assert reply.status_code == 202, reply.text
    until(lambda: c.get(f"{B}/chats/{cid}").json()["running"] is None, "an answer")


def note(project, title, body="", folder_=""):
    rel = wiki_fs.new_note(project, folder_, title)
    if body:
        wiki.save_page(project, rel, wiki.sha((project.wiki / rel).read_bytes()), body)
    return rel


def wiki_places(project):
    return {p.title: p.rel for p in wiki.pages(project) if p.kind == "note" and p.rel != "index.md"}


def queued(c, name="chats"):
    return dict(c.runtime.queue.get((str(c.project.root), name)) or {})


# --- the settings and the overview ----------------------------------------------------------------------

def test_overview_defaults_and_shape(wiki_project, model):
    with app(wiki_project) as c:
        shown = overview(c)
        assert set(shown["trees"]) == {"chats", "wiki", "sources", "dashboards"}
        assert {t: v["mode"] for t, v in shown["trees"].items()} == dict.fromkeys(shown["trees"], "suggest")
        assert shown["trees"]["chats"]["label"] == "대화" and shown["trees"]["chats"]["structure"] is True
        assert [t for t, v in shown["trees"].items() if not v["available"]] == ["dashboards"]
        assert shown["disclosure"] == DISCLOSURE
        assert shown["rules_only"] is None and shown["min_unfiled"] == 10
        assert shown["ai"] == {"ready": True, "reason": None}
        for key in ("status", "pending", "inbox", "last"):
            assert set(shown[key]) == set(shown["trees"])
        assert shown["pending"] == dict.fromkeys(shown["trees"]) and shown["last"] == dict.fromkeys(shown["trees"])
        assert shown["status"]["chats"] == {"running": False, "done": 0, "total": 0, "phase": None,
                                            "trigger": None, "waiting": None}
        assert shown["inbox"]["chats"] == 0 and shown["inbox"]["dashboards"] == 0


def test_rules_only_effective_follows_the_connection_and_the_switch(wiki_project, monkeypatch):
    with app(wiki_project) as c:
        connection(monkeypatch, None, NOT_READY)
        shown = overview(c)
        assert shown["rules_only"] is None and shown["rules_only_effective"] is True
        assert shown["ai"] == {"ready": False, "reason": NOT_READY["reason"]}
        connection(monkeypatch)
        assert overview(c)["rules_only_effective"] is False
        assert send(c, "PATCH", AO + "/settings", {"rules_only": True}).json()["rules_only_effective"] is True
        assert send(c, "PATCH", AO + "/settings", {"rules_only": False}).json()["rules_only_effective"] is False
        connection(monkeypatch, None, NOT_READY)  # the person said 'use the AI' but there is none: asked anyway,
        assert overview(c)["rules_only"] is False  # the stored choice is kept as it was said
        assert send(c, "PATCH", AO + "/settings", {"rules_only": None}).json()["rules_only"] is None


def test_settings_are_checked_and_kept(wiki_project, model):
    with app(wiki_project) as c:
        for bad in ({"trees": {"chats": {"mode": "always"}}}, {"trees": {"nope": {"mode": "auto"}}},
                    {"trees": {"chats": {"structure": "yes"}}}, {"trees": {"chats": {"color": 1}}},
                    {"trees": []}, {"min_unfiled": 0}, {"min_unfiled": 501}, {"min_unfiled": True},
                    {"min_unfiled": "10"}, {"rules_only": "maybe"}):
            reply = send(c, "PATCH", AO + "/settings", bad)
            assert reply.status_code == 400, (bad, reply.text)
        assert overview(c)["trees"]["chats"]["mode"] == "suggest" and overview(c)["min_unfiled"] == 10
        assert not (wiki_project.local / "autoorg" / "settings.json").exists() or \
            json.loads((wiki_project.local / "autoorg" / "settings.json").read_text())["min_unfiled"] == 10
        shown = send(c, "PATCH", AO + "/settings", {"trees": {"chats": {"mode": "auto", "structure": False,
                                                                        "titles": False},
                                                              "wiki": {"mode": "off"}},
                                                    "min_unfiled": 5, "rules_only": True}).json()
        assert shown["trees"]["chats"] | {} == {"mode": "auto", "structure": False, "titles": False,
                                               "available": True, "label": "대화"}
        assert shown["trees"]["wiki"]["mode"] == "off" and shown["trees"]["sources"]["mode"] == "suggest"
        kept = json.loads((wiki_project.local / "autoorg" / "settings.json").read_text(encoding="utf-8"))
        assert kept["min_unfiled"] == 5 and kept["rules_only"] is True
        assert kept["trees"]["chats"]["mode"] == "auto" and kept["trees"]["wiki"]["mode"] == "off"
    with app(wiki_project) as c:  # a new server run reads them back
        again = overview(c)
        assert again["trees"]["chats"]["mode"] == "auto" and again["min_unfiled"] == 5 and again["rules_only"] is True


def test_unknown_tree_is_404_and_dashboards_cannot_run(wiki_project, model):
    with app(wiki_project) as c:
        for method, tail in (("GET", "marks"), ("GET", "log"), ("GET", "proposal"), ("POST", "run"),
                             ("POST", "cancel"), ("POST", "undo"), ("POST", "proposal/apply")):
            reply = send(c, method, f"{AO}/nope/{tail}", {"id": "x", "batch": "x"})
            assert (reply.status_code, reply.json()["code"]) == (404, "not_found"), (tail, reply.text)
        reply = send(c, "POST", AO + "/dashboards/run", {})
        assert (reply.status_code, reply.json()["code"]) == (409, "unavailable")
        assert c.get(AO + "/dashboards/marks").json() == {"folders": {}, "items": {}, "inbox": 0}
        assert overview(c)["status"]["dashboards"]["running"] is False
        for body in ({"scope": "everything"}, {"ids": "a"}, {"ids": [1]}, {"folder": 3}, {"structure": "x"}):
            assert send(c, "POST", AO + "/chats/run", body).status_code == 400, body


# --- runs, proposals, the log, undo ---------------------------------------------------------------------

def sorted_tree(c):
    sales, clients = folder(c, "매출"), folder(c, "고객")
    ids = [chat(c, t) for t in ("매출 추이", "고객 목록", "매출 비교", "점심 메뉴")]
    return sales, clients, ids


def test_a_run_in_suggest_mode_proposes_and_changes_nothing(wiki_project, model):
    with app(wiki_project) as c:
        sales, clients, (a, b, d, lunch) = sorted_tree(c)
        before = tree(c)
        run(c)
        assert tree(c) == before and log(c) == []
        shown = overview(c)
        assert shown["pending"]["chats"]["count"] == 3 and shown["last"]["chats"] is None
        found = proposal(c)
        assert found["id"] == shown["pending"]["chats"]["id"] and found["tree"] == "chats"
        assert found["model"] is None or isinstance(found["model"], str)
        assert "ops" not in found and found["count"] == 3
        targets = {g["target"]["id"]: [i["id"] for i in g["items"]] for g in found["groups"]}
        assert sorted(targets[sales]) == sorted([a, d]) and targets[clients] == [b]
        first = found["groups"][0]["items"][0]
        assert {"op", "id", "title", "from", "reason", "by"} <= set(first) and first["from"] == "미분류"
        assert lunch not in [i for ids in targets.values() for i in ids]
        assert set(found["preview"]) == {"before", "after"}


def test_apply_a_subset_then_the_rest_with_null(wiki_project, model):
    with app(wiki_project) as c:
        sales, clients, (a, b, d, lunch) = sorted_tree(c)
        run(c)
        found = proposal(c)
        pick = next(i["op"] for g in found["groups"] for i in g["items"] if i["id"] == b)
        done = send(c, "POST", AO + "/chats/proposal/apply", {"id": found["id"], "ops": [pick]})
        assert done.status_code == 200, done.text
        assert (done.json()["moved"], done.json()["failed"], done.json()["skipped"]) == (1, [], [])
        assert parent_of(c, b) == clients and parent_of(c, a) is None and parent_of(c, d) is None
        assert overview(c)["pending"]["chats"] is None  # a proposal is used up by its apply
        assert c.get(AO + "/chats/proposal").status_code == 404
        gone = send(c, "POST", AO + "/chats/proposal/apply", {"id": found["id"], "ops": None})
        assert (gone.status_code, gone.json()["code"]) == (404, "none")
        run(c)
        found = proposal(c)
        assert sorted(ops_of(found)) == sorted(["o1", "o2"]) and found["count"] == 2
        done = send(c, "POST", AO + "/chats/proposal/apply", {"id": found["id"], "ops": None}).json()
        assert done["moved"] == 2 and parent_of(c, a) == parent_of(c, d) == sales and parent_of(c, lunch) is None
        assert overview(c)["last"]["chats"]["batch"] == done["batch"] and overview(c)["last"]["chats"]["moved"] == 2
        for bad in ({"id": "p0", "ops": "all"}, {"id": "p0", "ops": [1]}, {"ops": None}):
            assert send(c, "POST", AO + "/chats/proposal/apply", bad).status_code == 400


def test_dismiss_forgets_a_proposal(wiki_project, model):
    with app(wiki_project) as c:
        sorted_tree(c)
        run(c)
        found = proposal(c)
        assert send(c, "POST", AO + "/chats/proposal/dismiss", {"id": "pwrong"}).json() == {"dismissed": False}
        assert overview(c)["pending"]["chats"] is not None
        assert send(c, "POST", AO + "/chats/proposal/dismiss", {"id": found["id"]}).json() == {"dismissed": True}
        assert overview(c)["pending"]["chats"] is None
        reply = c.get(AO + "/chats/proposal")
        assert (reply.status_code, reply.json()["code"]) == (404, "none")
        assert send(c, "POST", AO + "/chats/proposal/dismiss", {"id": found["id"]}).json() == {"dismissed": False}


def test_a_run_in_auto_mode_files_at_once_and_is_logged(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        sales, clients, (a, b, d, lunch) = sorted_tree(c)
        run(c)
        assert (parent_of(c, a), parent_of(c, b), parent_of(c, d), parent_of(c, lunch)) == (sales, clients, sales, None)
        shown = overview(c)
        assert shown["pending"]["chats"] is None and shown["inbox"]["chats"] == 1
        last = shown["last"]["chats"]
        assert (last["moved"], last["created"], last["undone"], last["trigger"], last["mode"]) == \
            (3, 0, False, "manual", "auto")
        [batch] = log(c)
        assert batch["id"] == last["batch"] and batch["moved"] == 3 and batch["failed"] == 0 and batch["skipped"] == 0
        one = c.get(f"{AO}/chats/log/{batch['id']}").json()
        assert one["id"] == batch["id"] and len(one["ops"]) == 3
        assert {o["state"] for o in one["ops"]} == {"done"} and all(o["kind"] == "move" for o in one["ops"])
        assert all(o["reason"] and "→" in o["text"] for o in one["ops"])
        assert c.get(f"{AO}/chats/log/bnone").status_code == 404
        assert shown["status"]["chats"]["running"] is False and shown["status"]["chats"]["phase"] is None


def test_undo_puts_the_tree_back_and_a_second_undo_is_refused(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        sorted_tree(c)
        before = tree(c)
        run(c)
        assert tree(c) != before
        batch = log(c)[0]["id"]
        done = send(c, "POST", AO + "/chats/undo", {"batch": batch})
        assert done.status_code == 200, done.text
        assert done.json() == {"restored": 3, "removed_folders": 0, "skipped": []}
        assert tree(c) == before
        assert log(c)[0]["undone"] is True and overview(c)["last"]["chats"]["undone"] is True
        assert {o["state"] for o in c.get(f"{AO}/chats/log/{batch}").json()["ops"]} == {"undone"}
        again = send(c, "POST", AO + "/chats/undo", {"batch": batch})
        assert (again.status_code, again.json()["code"]) == (409, "undone")
        assert send(c, "POST", AO + "/chats/undo", {"batch": "bnone"}).status_code == 404


def test_undo_removes_the_folders_the_ai_made_and_leaves_what_the_person_changed(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        mine = folder(c, "내 폴더")
        x, y, z = (chat(c, t) for t in ("점심 하나", "점심 둘", "저녁 하나"))
        before = tree(c)
        model.reply = json.dumps({"items": [{"id": i, "folder": "NEW:식사", "reason": "음식"} for i in (x, y, z)]})
        run(c)
        made = parent_of(c, x)
        assert made and parent_of(c, y) == parent_of(c, z) == made and tree(c)[made][:2] == ("folder", "식사")
        assert overview(c)["last"]["chats"]["created"] == 1
        send(c, "PATCH", f"{B}/chats/{z}", {"parent": mine})  # the person moves one on
        done = send(c, "POST", AO + "/chats/undo", {"batch": log(c)[0]["id"]}).json()
        assert (done["restored"], done["removed_folders"]) == (2, 1) and [s["id"] for s in done["skipped"]] == [z]
        assert parent_of(c, x) is None and parent_of(c, y) is None and parent_of(c, z) == mine and made not in tree(c)
        assert set(before) == set(tree(c))


def test_undo_keeps_a_folder_that_holds_something_of_the_persons(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        x, y, w = (chat(c, t) for t in ("점심 하나", "점심 둘", "다른 대화"))
        model.reply = json.dumps({"items": [{"id": i, "folder": "NEW:식사", "reason": "음식"} for i in (x, y)]})
        run(c)
        made = parent_of(c, x)
        send(c, "PATCH", f"{B}/chats/{w}", {"parent": made})
        done = send(c, "POST", AO + "/chats/undo", {"batch": log(c)[0]["id"]}).json()
        assert (done["restored"], done["removed_folders"]) == (2, 0) and len(done["skipped"]) == 1
        assert parent_of(c, w) == made and parent_of(c, x) is None


def test_marks_show_why_and_who_made_a_folder(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        mine = folder(c, "매출")
        x, y, sales = chat(c, "점심 하나"), chat(c, "점심 둘"), chat(c, "매출 추이")
        model.reply = json.dumps({"items": [{"id": i, "folder": "NEW:식사", "reason": "음식 이야기"} for i in (x, y)]})
        run(c)
        made = parent_of(c, x)
        marks = c.get(AO + "/chats/marks").json()
        assert marks["folders"][made] == {"owner": "ai", "excluded": False}
        assert marks["folders"][mine] == {"owner": "user", "excluded": False}
        assert marks["items"][x]["ai"]["reason"] == "음식 이야기" and marks["items"][x]["locked"] is False
        assert marks["items"][sales]["ai"]["reason"].startswith("제목에")
        assert marks["items"][x]["ai"]["batch"] == log(c)[0]["id"] and marks["inbox"] == 0
        assert c.get(f"{AO}/chats/why?item={x}").json()["why"]["reason"] == "음식 이야기"
        assert c.get(f"{AO}/chats/why?item=cnone").json() == {"why": None}
        # renaming the folder makes it theirs
        send(c, "PATCH", f"{B}/chats/{made}", {"title": "식사 모음"})
        tick(c)
        assert c.get(AO + "/chats/marks").json()["folders"][made]["owner"] == "user"


def test_a_locked_item_is_not_moved_by_a_later_run(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        sales = folder(c, "매출")
        keep, free = chat(c, "매출 고정"), chat(c, "매출 자유")
        assert send(c, "POST", AO + "/chats/lock", {"ids": [keep], "locked": True}).json() == {"locked": [keep]}
        assert c.get(AO + "/chats/marks").json()["items"][keep]["locked"] is True
        run(c)
        assert parent_of(c, keep) is None and parent_of(c, free) == sales
        assert send(c, "POST", AO + "/chats/lock", {"ids": [keep], "locked": False}).json() == {"locked": []}
        run(c)
        assert parent_of(c, keep) == sales
        for bad in ({"ids": [], "locked": True}, {"ids": "a"}, {"ids": [1]}, {"locked": True}):
            assert send(c, "POST", AO + "/chats/lock", bad).status_code == 400


def test_folder_marks_exclude_and_hand_over(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        sales = folder(c, "매출")
        first = chat(c, "매출 하나")
        assert send(c, "POST", AO + "/chats/folder", {"id": sales, "excluded": True}).json() == \
            {"owner": "user", "excluded": True}
        run(c)
        assert parent_of(c, first) is None  # an excluded folder gets nothing
        assert c.get(AO + "/chats/marks").json()["folders"][sales]["excluded"] is True
        assert send(c, "POST", AO + "/chats/folder", {"id": sales, "excluded": False}).json()["excluded"] is False
        run(c)
        assert parent_of(c, first) == sales
        assert send(c, "POST", AO + "/chats/folder", {"id": sales, "managed": True}).json() == \
            {"owner": "ai", "excluded": False}
        assert c.get(AO + "/chats/marks").json()["folders"][sales]["owner"] == "ai"
        assert send(c, "POST", AO + "/chats/folder", {"id": sales, "managed": False}).json()["owner"] == "user"
        gone = send(c, "POST", AO + "/chats/folder", {"id": "fnone", "excluded": True})
        assert (gone.status_code, gone.json()["code"]) == (404, "not_found")
        assert send(c, "POST", AO + "/chats/folder", {"id": sales, "excluded": "yes"}).status_code == 400


def test_a_second_run_is_refused_while_one_runs_and_stop_ends_it_without_a_batch(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        folder(c, "매출")
        chat(c, "점심 메뉴")  # the rules cannot place it: the model is asked
        model.hold = True
        assert send(c, "POST", AO + "/chats/run", {"scope": "unfiled"}).status_code == 202
        until(lambda: model.calls, "the model to be asked")
        shown = overview(c)["status"]["chats"]
        assert shown["running"] is True and shown["phase"] and shown["trigger"] == "manual"
        busy = send(c, "POST", AO + "/chats/run", {"scope": "unfiled"})
        assert (busy.status_code, busy.json()["code"]) == (409, "busy")
        assert send(c, "POST", AO + "/chats/cancel", {}).json() == {"cancelled": True}
        model.hold = False
        idle(c)
        shown = overview(c)
        assert shown["status"]["chats"]["running"] is False and log(c) == [] and shown["pending"]["chats"] is None
        assert send(c, "POST", AO + "/chats/cancel", {}).json() == {"cancelled": False}
        run(c)  # and it can be run again
        assert len(model.calls) == 2


def test_a_run_uses_the_model_for_what_the_rules_cannot_place(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        dinner = folder(c, "식사")
        lunch = chat(c, "점심 메뉴 고민")
        model.reply = json.dumps({"items": [{"id": lunch, "folder": "식사", "reason": "밥 이야기"}]})
        run(c)
        assert parent_of(c, lunch) == dinner and len(model.calls) == 1
        assert log(c)[0]["model"]  # the connection is named: not 규칙만


# --- the triggers ---------------------------------------------------------------------------------------

def test_a_first_answer_files_the_chat_in_auto_mode(wiki_project, model, answers):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        sales = folder(c, "매출")
        tick(c)  # the first look only learns
        cid = chat(c)
        ask(c, cid, "매출 추이를 알려줘")
        assert list(queued(c)) == [cid] and queued(c)[cid][0] == "first_answer"
        assert parent_of(c, cid) is None
        tick(c)
        until(lambda: parent_of(c, cid) == sales, "the chat to be filed")
        idle(c)
        assert queued(c) == {} and log(c)[0]["trigger"] == "first_answer" and log(c)[0]["moved"] == 1
        assert c.get(AO + "/chats/marks").json()["items"][cid]["ai"]["reason"]
        # a second question in the same chat does not queue it again
        send(c, "PATCH", f"{B}/chats/{cid}", {"parent": None})
        ask(c, cid, "매출 추이를 한 번 더")
        assert queued(c) == {}


def test_a_first_answer_in_suggest_mode_only_proposes(wiki_project, model, answers):
    with app(wiki_project) as c:
        sales = folder(c, "매출")
        tick(c)
        cid = chat(c)
        ask(c, cid, "매출 추이를 알려줘")
        tick(c)
        until(lambda: overview(c)["pending"]["chats"], "a proposal")
        assert parent_of(c, cid) is None
        found = proposal(c)
        assert found["trigger"] == "first_answer"
        assert [(g["target"]["id"], [i["id"] for i in g["items"]]) for g in found["groups"]] == [(sales, [cid])]


def test_the_worker_wakes_itself_for_a_first_answer(wiki_project, model, answers):
    with app(wiki_project, worker=True) as c:
        settings(c, chats={"mode": "auto"})
        sales = folder(c, "매출")
        cid = chat(c)
        ask(c, cid, "매출 추이를 알려줘")
        until(lambda: parent_of(c, cid) == sales, "the worker to file the chat")


def test_a_chat_is_left_alone_while_the_person_is_still_asking(wiki_project, model, answers, monkeypatch):
    monkeypatch.setattr(web_autoorg, "QUIET_ASK", 3600)
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        folder(c, "매출")
        cid = chat(c)
        ask(c, cid, "매출 추이를 알려줘")
        tick(c)
        assert parent_of(c, cid) is None and "대화 중" in overview(c)["status"]["chats"]["waiting"]
        assert log(c) == [] and list(queued(c)) == [cid]


def test_a_new_wiki_note_is_filed_once_it_has_a_title_and_not_while_a_draft_is_open(wiki_project, model):
    project = wiki_project
    with app(project) as c:
        settings(c, wiki={"mode": "auto"})
        wiki_fs.new_folder(project, None, "매출")
        old = note(project, "예전 메모", "본문")
        tick(c)  # learns what is there
        assert wiki_places(project)["예전 메모"] == old
        free = note(project, "매출 월간 보고", "본문")
        busy = note(project, "매출 주간 보고", "본문")
        wiki_fs.draft_put(project, busy, wiki.sha((project.wiki / busy).read_bytes()), "쓰는 중인 글")
        tick(c)
        until(lambda: wiki_places(project)["매출 월간 보고"].startswith("매출/"), "the note to be filed")
        idle(c, "wiki")
        assert wiki_places(project)["매출 주간 보고"] == busy  # an open draft: never moved
        assert wiki_places(project)["예전 메모"] == old  # not new: left to the person
        assert log(c, "wiki")[0]["trigger"] == "note_saved" and log(c, "wiki")[0]["moved"] == 1
        assert free not in wiki_places(project).values()
        wiki_fs.draft_delete(project, busy)
        tick(c)
        until(lambda: wiki_places(project)["매출 주간 보고"].startswith("매출/"), "the other note to follow")
        assert (project.wiki / wiki_places(project)["매출 월간 보고"]).is_file()


def test_the_wiki_waits_while_a_page_was_saved_just_now(wiki_project, model, monkeypatch):
    project = wiki_project
    monkeypatch.setattr(autoorg, "QUIET", 3600)
    with app(project) as c:
        settings(c, wiki={"mode": "auto"})
        wiki_fs.new_folder(project, None, "매출")
        tick(c)
        made = note(project, "매출 월간 보고", "본문")
        hub = c.app.state.hubs["shop"]
        hub.wiki_saved = time.monotonic()
        tick(c)
        assert wiki_places(project)["매출 월간 보고"] == made and overview(c)["status"]["wiki"]["waiting"]
        hub.wiki_saved = time.monotonic() - 7200
        tick(c)
        until(lambda: wiki_places(project)["매출 월간 보고"].startswith("매출/"), "the note to be filed")


def test_new_sources_get_a_category(wiki_project, model, tmp_path):
    project = wiki_project
    with app(project) as c:
        settings(c, sources={"mode": "auto"})
        kinds = {s["name"]: s["type"] for s in project.load()["sources"]}
        extra = tmp_path / "extra"
        extra.mkdir()
        (extra / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        kind = sources.add(project, str(extra), "invoices")["type"]
        categories.create(project, "invoices")
        categories.create(project, "다른 것")
        tick(c)  # the first look learns: nothing is filed
        assert categories.load(project).sources == {}
        again = tmp_path / "again"
        again.mkdir()
        (again / "b.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        sources.add(project, str(again), "invoices_2026")
        sources.add(project, str(tmp_path / "extra"), "plain")
        tick(c)
        until(lambda: categories.load(project).sources.get("invoices_2026"), "the new source to get a category")
        idle(c, "sources")
        cats = categories.load(project)
        named = next(k["id"] for k in cats.categories if k["name"] == "invoices")
        assert cats.sources["invoices_2026"] == named and "invoices" not in cats.sources
        assert set(cats.sources) <= {"invoices_2026", "plain"} and set(kinds) & set(cats.sources) == set()
        assert log(c, "sources")[0]["trigger"] == "after_sync" and kind


def test_the_periodic_tidy_runs_once_a_day_with_enough_unfiled_items(wiki_project, model, monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(autoorg, "_now", lambda: clock[0])
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto", "structure": False})
        assert send(c, "PATCH", AO + "/settings", {"min_unfiled": 3}).status_code == 200
        sales = folder(c, "매출")
        other = folder(c, "기타")
        for n in range(12):  # enough items for a periodic run to move a quarter of them
            chat(c, f"잡담 {n}", other)
        first = [chat(c, f"매출 {n}") for n in range(2)]
        tick(c)  # two unfiled: fewer than the three it takes
        assert log(c) == [] and all(parent_of(c, i) is None for i in first)
        clock[0] += 3 * 86_400
        tick(c)
        assert log(c) == [], "still two unfiled"
        third = chat(c, "매출 셋")
        tick(c)
        until(lambda: log(c), "the periodic run")
        idle(c)
        assert [b["trigger"] for b in log(c)] == ["periodic"]
        assert all(parent_of(c, i) == sales for i in (*first, third))
        later = [chat(c, f"매출 늦게 {n}") for n in range(3)]
        clock[0] += 3600
        tick(c)
        assert len(log(c)) == 1 and all(parent_of(c, i) is None for i in later)  # not twice in a day
        clock[0] += 86_400
        tick(c)
        until(lambda: len(log(c)) == 2, "the next day's run")
        assert all(parent_of(c, i) == sales for i in later)


def test_the_periodic_tidy_does_not_run_when_the_tree_is_off(wiki_project, model, monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(autoorg, "_now", lambda: clock[0])
    with app(wiki_project) as c:
        settings(c, chats={"mode": "off"})
        send(c, "PATCH", AO + "/settings", {"min_unfiled": 2})
        folder(c, "매출")
        ids = [chat(c, f"매출 {n}") for n in range(3)]
        for n in range(8):
            chat(c, f"잡담 {n}", folder(c, f"기타{n}") if n == 0 else None)
        for _ in range(2):
            clock[0] += 86_400 * 3
            tick(c)
        assert log(c) == [] and overview(c)["pending"]["chats"] is None
        assert all(parent_of(c, i) is None for i in ids) and model.calls == []
        # off still lets the person press 지금 정리: it proposes
        run(c)
        assert overview(c)["pending"]["chats"] is not None


# --- what may leave --------------------------------------------------------------------------------------

def test_rules_only_never_asks_the_model(wiki_project, model):
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        send(c, "PATCH", AO + "/settings", {"rules_only": True})
        sales = folder(c, "매출")
        a, lunch = chat(c, "매출 추이"), chat(c, "점심 메뉴 고민")
        run(c)
        assert parent_of(c, a) == sales and parent_of(c, lunch) is None
        assert model.calls == [] and log(c)[0]["model"] is None
        send(c, "PATCH", AO + "/settings", {"rules_only": None})  # decided automatically: asked now
        run(c)
        assert len(model.calls) == 1


def test_a_connection_that_is_not_ready_is_never_asked(wiki_project, model, monkeypatch):
    with app(wiki_project) as c:
        folder(c, "매출")
        chat(c, "점심 메뉴 고민")
        placed = chat(c, "매출 추이")  # something the rules place: there is a proposal to look at
        connection(monkeypatch, CHOICE, NOT_READY)
        run(c)
        assert model.calls == [] and proposal(c)["model"] is None and ops_of(proposal(c)) == ["o1"] and placed
        send(c, "PATCH", AO + "/settings", {"rules_only": False})  # even when the person did not say 규칙만
        run(c)
        assert model.calls == []
        connection(monkeypatch, None, READY)  # no choice at all
        run(c)
        assert model.calls == []
        connection(monkeypatch)
        run(c)
        assert len(model.calls) == 1


def app_choice(monkeypatch):
    name = sorted(apps.ADAPTERS)[0]
    choice = backends.Choice(name, None, "saved")
    connection(monkeypatch, choice)
    return choice


def test_an_app_connection_is_used_for_a_pressed_run_but_not_for_an_automatic_one(wiki_project, model, answers,
                                                                              monkeypatch):
    with app(wiki_project) as c:
        app_choice(monkeypatch)
        folder(c, "매출")
        meals = folder(c, "식사")
        lunch = chat(c, "점심 메뉴 고민")
        model.reply = json.dumps({"items": [{"id": lunch, "folder": "식사", "reason": "밥 이야기"}]})
        run(c)  # pressed
        assert [g["target"]["id"] for g in proposal(c)["groups"]] == [meals]
        assert len(model.calls) == 1 and proposal(c)["model"]
        send(c, "POST", AO + "/chats/proposal/dismiss", {"id": proposal(c)["id"]})
        # automatic: a first answer
        tick(c)
        cid = chat(c)
        ask(c, cid, "매출 추이를 알려줘")
        other = chat(c)
        ask(c, other, "점심 메뉴 고민 중이야")
        tick(c)
        until(lambda: overview(c)["pending"]["chats"], "a proposal")
        idle(c)
        assert len(model.calls) == 1  # no new call
        found = proposal(c)
        assert found["model"] is None and found["trigger"] == "first_answer"
        assert any("앱 연결" in n and "규칙만" in n for n in found["notes"]), found["notes"]


def test_an_automatic_batch_says_it_used_the_rules_only_for_an_app_connection(wiki_project, model, answers,
                                                                          monkeypatch):
    with app(wiki_project) as c:
        app_choice(monkeypatch)
        settings(c, chats={"mode": "auto"})
        folder(c, "매출")
        tick(c)
        cid = chat(c)
        ask(c, cid, "매출 추이를 알려줘")
        tick(c)
        until(lambda: log(c), "the batch")
        assert model.calls == [] and "규칙만" in " ".join(log(c)[0].get("notes") or [])


def test_what_is_sent_is_titles_and_short_excerpts_without_the_answer(wiki_project, model, answers):
    question = "".join(chr(0xAC00 + n % 2000) for n in range(3000))  # no repeated window of 201 characters
    with app(wiki_project) as c:
        folder(c, "매출")
        cid = chat(c)
        ask(c, cid, question)
        assert answers["text"] in json.dumps(c.get(f"{B}/chats/{cid}").json(), ensure_ascii=False)
        run(c)
        [prompt] = sent(model)
        assert answers["text"] not in prompt
        assert question[:120] in prompt  # the title and the excerpt are there
        for start in range(0, len(question) - 201, 50):
            assert question[start:start + 201] not in prompt, start
        assert question[:201] not in prompt


def test_a_sensitive_note_sends_its_title_and_no_excerpt(wiki_project, model):
    project = wiki_project
    with app(project) as c:
        wiki_fs.new_folder(project, None, "매출")
        secret = note(project, "분기 인사 메모", "SENSITIVEBODY 비공개 내용")
        front = wiki.dump_front({"title": "분기 인사 메모", "status": "draft", "sensitive": True})
        (project.wiki / secret).write_text(f"{front}# 분기 인사 메모\nSENSITIVEBODY 비공개 내용\n", encoding="utf-8")
        note(project, "분기 점심 메모", "VISIBLEBODY 공개 내용")
        run(c, "wiki")
        [prompt] = sent(model)
        assert "분기 인사 메모" in prompt and "SENSITIVEBODY" not in prompt
        assert "분기 점심 메모" in prompt and "VISIBLEBODY" in prompt


def test_secret_looking_text_is_redacted_before_it_leaves(wiki_project, model):
    project = wiki_project
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    with app(project) as c:
        wiki_fs.new_folder(project, None, "매출")
        note(project, "분기 점검 메모", "password=hunter2-secret-value 와 AKIAQRSTUVWXYZABCDEF 를 적어 둠")
        chat(c, f"분기 {key} 메모")
        send(c, "POST", B + "/chats", {"type": "chat", "parent": None, "title": "분기 점검 대화"})
        run(c, "wiki")
        run(c, "chats")
        assert len(model.calls) == 2
        prompts = "\n".join(sent(model))
        for leaked in (key, "hunter2-secret-value", "AKIAQRSTUVWXYZABCDEF"):
            assert leaked not in prompts, leaked
        assert "제목: 분기 [REDACTED] 메모" in prompts and "발췌: password=[REDACTED] 와 [REDACTED]" in prompts


def test_a_secret_in_a_note_file_name_is_not_sent_in_its_id(wiki_project, model):
    project = wiki_project
    with app(project) as c:
        wiki_fs.new_folder(project, None, "매출")
        note(project, "분기 AKIAABCDEFGHIJKLMNOP 점검", "본문")
        run(c, "wiki")
        assert "AKIAABCDEFGHIJKLMNOP" not in "\n".join(sent(model))


# --- the person is working ------------------------------------------------------------------------------

def test_a_run_waits_for_the_person_to_stop_changing_the_tree(wiki_project, model, monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(autoorg, "_now", lambda: clock[0])
    monkeypatch.setattr(autoorg, "QUIET", 30)
    with app(wiki_project) as c:
        settings(c, chats={"mode": "auto"})
        sales = folder(c, "매출")
        other = folder(c, "기타")
        moved = chat(c, "아무거나")
        queue = chat(c, "매출 추이")
        tick(c)  # learns
        clock[0] += 60
        c.runtime.enqueue(c.project.root, "chats", [queue], "first_answer")
        send(c, "PATCH", f"{B}/chats/{moved}", {"parent": other})  # the person files one by hand
        clock[0] += 5
        tick(c)
        shown = overview(c)["status"]["chats"]
        assert shown["waiting"] and parent_of(c, queue) is None and log(c) == [], shown
        clock[0] += 20
        tick(c)
        assert parent_of(c, queue) is None and overview(c)["status"]["chats"]["waiting"]
        clock[0] += 30
        tick(c)
        until(lambda: parent_of(c, queue) == sales, "the run after the quiet time")
        idle(c)
        assert overview(c)["status"]["chats"]["waiting"] is None and parent_of(c, moved) == other


# --- a crash ----------------------------------------------------------------------------------------------

def test_a_half_done_batch_is_put_back_and_logged_as_recovered(wiki_project, model):
    project = wiki_project
    store = chats.ChatStore(project)
    sales = store.create("folder", None, "매출")["id"]
    a, b = (store.create("chat", None, t)["id"] for t in ("매출 하나", "매출 둘"))
    adapter, ao = ChatsAdapter(store), autoorg.Store.of(project)
    before = {n["id"]: n["parent"] for n in store.tree()[1]}
    state = ao.state("chats")
    batch = autoorg.Batch(adapter, ao, state, {"trigger": "manual", "mode": "auto"}, 1_800_000_000.0)
    batch.step({"a": "move", "item": a, "key": a, "from": None, "to": sales}, lambda: adapter.move(a, sales))
    # the second step began and happened, and the app ended before it wrote 'done'
    ao.journal_append(batch.id, {"n": 1, "intent": {"a": "move", "item": b, "key": b, "from": None, "to": sales}})
    adapter.move(b, sales)
    assert ao.open_journals() == [batch.id]
    assert {n["id"]: n["parent"] for n in store.tree()[1]}[a] == sales
    with app(project) as c:
        tick(c)
        until(lambda: log(c), "the recovery to be logged")
        assert {k: v[2] for k, v in tree(c).items()} == before
        [one] = log(c)
        assert one["trigger"] == "recovered" and one["undone"] is True and one["id"] == batch.id
        assert c.get(f"{AO}/chats/log/{batch.id}").json()["note"]
        assert autoorg.Store.of(project).open_journals() == []
        tick(c)
        assert len(log(c)) == 1  # once


def test_a_run_pressed_after_a_crash_recovers_first(wiki_project, model):
    project = wiki_project
    store = chats.ChatStore(project)
    sales = store.create("folder", None, "매출")["id"]
    a = store.create("chat", None, "점심 하나")["id"]
    adapter, ao = ChatsAdapter(store), autoorg.Store.of(project)
    batch = autoorg.Batch(adapter, ao, ao.state("chats"), {"trigger": "manual", "mode": "auto"}, 1_800_000_000.0)
    batch.step({"a": "move", "item": a, "key": a, "from": None, "to": sales}, lambda: adapter.move(a, sales))
    with app(project) as c:
        run(c)
        assert parent_of(c, a) is None
        assert "recovered" in [b["trigger"] for b in log(c)]
