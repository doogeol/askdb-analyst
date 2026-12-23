import asyncio
import contextlib
import difflib
import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace as NS
from xml.etree import ElementTree
from urllib.parse import quote as url_quote

import anthropic
import pytest
import yaml
from pptx import Presentation
from starlette.testclient import TestClient

from askdb import agent, backends, chats, cli, keepsession, osdep, retry, review, runq, slides, sources, visual_plan, web, xlsx
from askdb.config import OVERRIDES_TEMPLATE, Project
from askdb.db import run_query
from askdb.model import sync
from conftest import Streams, gone

SHOP = Path(__file__).parent.parent / "examples" / "shop"
SHOP_TEXT = (SHOP / "overrides.yml").read_text(encoding="utf-8")
LEFT, RIGHT = "model.shop__orders.customer_id", "model.shop__customers.customer_id"
JOIN = {"left": LEFT, "right": RIGHT, "relationship": "many_to_one", "status": "rejected"}


# --- overrides.yml edits ----------------------------------------------------------------------

@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    p = Project(tmp_path_factory.mktemp("review") / "shop")
    p.init()
    sources.add(p, str(SHOP / "data"), "shop")
    p.overrides.write_text("metrics:\n  - {name: bad, sql: SELECT nope}\n", encoding="utf-8")
    sync(p)
    return p


def digest(project):
    return hashlib.sha256(project.overrides.read_bytes()).hexdigest()


def edited(project, text, call, *args):
    project.overrides.write_bytes(text.encode())
    returned = call(project, *args, digest(project))
    assert returned == digest(project)
    return project.overrides.read_bytes().decode()


def check(before, after, expected, removed, added):
    assert yaml.safe_load(after) == expected
    delta = list(difflib.ndiff(before.splitlines(), after.splitlines()))
    assert [sum(x.startswith(mark) for x in delta) for mark in ("- ", "+ ")] == [removed, added], delta
    comments = [line.split("#", 1)[1] for line in before.splitlines() if "#" in line]
    assert all(c in after for c in comments)


NO_JOINS = SHOP_TEXT[:SHOP_TEXT.index("joins:")] + SHOP_TEXT[SHOP_TEXT.index("metrics:"):]
ONE = "  - {left: model.a.x, right: model.b.x}"


@pytest.mark.parametrize("text, removed, added", [
    ("rules: []", 0, 2),                                      # no key, no final newline
    (OVERRIDES_TEMPLATE, 1, 2),                               # []
    ("joins:   # keep\nmetrics: []\n", 0, 1),                 # null
    ("joins: ~  # keep\n", 1, 2),
    ("joins: [{left: model.a.x, right: model.b.x}]  # keep\n", 1, 1),
    ("joins:\n" + ONE + "  # keep\n\n# next\nmetrics: []\n", 0, 1),
    ("joins:\n- left: model.a.x\n  right: model.b.x\n# next\nrules: []\n", 0, 1),
    (SHOP_TEXT.replace(LEFT, "model.a.x"), 0, 1),
])
def test_append_join(shop, text, removed, added):
    after = edited(shop, text, review.set_join, RIGHT, LEFT, "rejected")  # reversed on purpose
    expected = yaml.safe_load(text)
    expected["joins"] = [*(expected.get("joins") or []), JOIN]
    check(text, after, expected, removed, added)
    assert "joins: \n" not in after


@pytest.mark.parametrize("item, removed, added", [
    ("  - {left: L, right: R, status: reviewed}  # why", 1, 1),
    ("  - {left: L, right: R}", 1, 1),
    ("  - left: L\n    right: R\n    status: 'reviewed'  # why", 1, 1),
    ("  - left: L\n    right: R  # why\n\n# next", 0, 1),
])
def test_set_join_status(shop, item, removed, added):
    text = "joins:\n" + item.replace("L,", LEFT + ",").replace("left: L", f"left: {LEFT}").replace(
        "right: R", f"right: {RIGHT}") + "\nmetrics: []\n"
    after = edited(shop, text, review.set_join, LEFT, RIGHT, "rejected")
    expected = yaml.safe_load(text)
    expected["joins"][0]["status"] = "rejected"
    check(text, after, expected, removed, added)


@pytest.mark.parametrize("name, index", [("monthly_revenue", 0), ("conversion_rate", 3)])
def test_set_metric_status_on_the_shop_file(shop, name, index):
    after = edited(shop, SHOP_TEXT, review.set_metric, name, "rejected")
    expected = yaml.safe_load(SHOP_TEXT)
    expected["metrics"][index]["status"] = "rejected"
    check(SHOP_TEXT, after, expected, 1, 1)


def test_status_added_after_a_block_scalar_and_crlf(shop):
    text = "metrics:\n  - name: m\n    sql: |\n      SELECT 1\n  - name: n\n    sql: |\n      SELECT 2\n"
    after = edited(shop, text, review.set_metric, "m", "draft")
    expected = yaml.safe_load(text)
    expected["metrics"][0]["status"] = "draft"
    check(text, after, expected, 0, 1)
    assert "      SELECT 1\n    status: draft\n  - name: n" in after

    for source in (SHOP_TEXT, NO_JOINS):
        crlf = source.replace("\n", "\r\n")
        call = (review.set_join, LEFT, RIGHT) if source == NO_JOINS else (review.set_metric, "cac_ads")
        after = edited(shop, crlf, *call, "rejected")
        assert after != crlf and "\n" not in after.replace("\r\n", "")


@pytest.mark.parametrize("text, code", [("joins: [\n", "not_editable"), ("joins: {}\n", "not_editable"),
                                        ("- a\n", "not_editable"), ("joins: []\n", "not_found")])
def test_refused_edits_leave_the_file_alone(shop, text, code):
    shop.overrides.write_text(text, encoding="utf-8")
    with pytest.raises(review.ReviewError) as caught:
        review.set_join(shop, LEFT, "model.shop__traffic.month", "reviewed", digest(shop))
    assert caught.value.code == code and shop.overrides.read_text(encoding="utf-8") == text
    assert review.review_data(shop)["overrides"]["editable"] == (code == "not_found")


def test_stale_duplicate_broken_and_failed_verification(shop, monkeypatch):
    text = "metrics:\n  - {name: bad, sql: SELECT nope}\n  - {name: two}\n  - {name: two}\n"
    shop.overrides.write_text(text, encoding="utf-8")

    def refused(*args):
        with pytest.raises(review.ReviewError) as caught:
            review.set_metric(shop, *args)
        assert shop.overrides.read_text(encoding="utf-8") == text
        return caught.value

    assert refused("bad", "rejected", "0" * 64).code == "stale"
    assert refused("bad", "reviewed", digest(shop)).code == "broken"
    assert refused("two", "draft", digest(shop)).code == "duplicate"
    assert refused("none", "draft", digest(shop)).code == "not_found"
    monkeypatch.setattr(review, "set_status", lambda *a: "garbage: [")
    failed = refused("bad", "rejected", digest(shop))
    assert (failed.code, failed.snippet) == ("verify_failed", "status: rejected")
    assert list(shop.semantic.glob("*.tmp")) == []


def test_review_data_and_rejections_survive_sync(shop):
    shop.overrides.write_text("metrics:\n  - {name: one, sql: SELECT 1}\n", encoding="utf-8")
    sync(shop)
    data = review.review_data(shop)
    [join] = data["joins"]
    assert (join["left"], join["warehouse_status"], join["file_status"]) == (LEFT, "inferred", None)
    assert data["metrics"][0]["warehouse_status"] == "draft" == data["metrics"][0]["file_status"]
    assert data["tables"] and data["warehouse"] and data["overrides"]["editable"]

    review.set_metric(shop, "one", "rejected", data["overrides"]["sha"])
    review.set_join(shop, LEFT, RIGHT, "rejected", digest(shop))
    sync(shop)
    count = "SELECT (SELECT count(*) FROM agents.joins), (SELECT count(*) FROM agents.metrics)"
    assert run_query(shop.warehouse, count)["rows"] == [[0, 0]]
    [join] = review.review_data(shop)["joins"]
    assert (join["file_status"], join["warehouse_status"]) == ("rejected", None)


# --- the web server ---------------------------------------------------------------------------

PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
POST = {"Origin": BASE}


@contextlib.contextmanager
def client(workspace, signed_in=True):
    # The context-manager form keeps one event loop, so background jobs live between requests.
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE, follow_redirects=False) as c:
        if signed_in:
            c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def post(c, path, data=None, method="POST"):
    return c.request(method, path, json=data or {}, headers=POST)


def wait_idle(c, path="/api/projects/shop"):
    for _ in range(600):
        found = c.get(path).json()
        if found["busy"] is None:
            return found
        time.sleep(0.1)
    raise AssertionError("still busy")


def new_project(c, folder):
    assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
    assert post(c, "/api/projects/shop/sources", {"type": "folder", "target": str(folder), "name": "shop"}).status_code == 201


@pytest.fixture(scope="module")
def synced(tmp_path_factory):
    """A client over a workspace whose `shop` project was synced through the API."""
    base = tmp_path_factory.mktemp("web")
    shutil.copytree(SHOP / "data", base / "data")
    with client(base / "ws") as c:
        new_project(c, base / "data")
        assert post(c, "/api/projects/shop/sync").status_code == 202
        assert post(c, "/api/projects/shop/sync").status_code == 409
        found = wait_idle(c)
        assert found["sync"]["error"] is None and found["sync"]["result"]["tables"] > 0, found["sync"]
        assert {"pull", "load", "swap", "done"} <= {e["stage"] for e in found["sync"]["events"]}
        assert found["warehouse"] == {"exists": True, "stale": False,
                                      "synced_at": found["warehouse"]["synced_at"]}
        c.workspace = base / "ws"
        yield c


def test_guard(tmp_path):
    with client(tmp_path, signed_in=False) as c:
        assert c.get("/api/status").status_code == 401
        assert "터미널에 표시된 주소" in c.get("/").text
        assert c.get("/?token=wrong").status_code == 403
        login = c.get(f"/?token={TOKEN}")
        cookie = login.headers["set-cookie"]
        assert login.status_code == 303 and "HttpOnly" in cookie and "Path=/" in cookie
        assert "samesite=strict" in cookie.lower()
        assert c.get("/api/status").status_code == 200
        assert "/static/app.js" in c.get("/").text

        for headers, status in [({"Host": "evil.test"}, 400), ({"Origin": "http://evil.test"}, 403),
                                ({"Origin": "http://127.0.0.1:9999"}, 403),
                                ({"Sec-Fetch-Site": "cross-site"}, 403), ({"Sec-Fetch-Site": "none"}, 403),
                                ({"Origin": f"http://localhost:{PORT}"}, 200)]:
            assert c.get("/api/status", headers=headers).status_code == status, headers
        url, kind = "/api/projects", {"Content-Type": "application/json"}
        assert c.post(url, json={"name": "a"}).status_code == 403
        assert c.post(url, content="{}", headers={**POST, "Content-Type": "text/plain"}).status_code == 415
        assert c.post(url, content="x" * 65537, headers={**POST, **kind}).status_code == 413
        assert c.post(url, content="[1]", headers={**POST, **kind}).status_code == 400
        assert not list(tmp_path.iterdir())

        for path in ("/", "/static/app.js", "/api/status"):
            headers = c.get(path).headers
            assert headers["content-security-policy"].startswith("default-src 'none'; script-src 'self';")
            assert (headers["x-content-type-options"], headers["x-frame-options"]) == ("nosniff", "DENY")
        refused = c.options("/api/status", headers=POST)
        assert refused.status_code == 405
        assert not any(k.startswith("access-control") for k in refused.headers)


def test_project_ids_and_folder_targets(tmp_path, monkeypatch):
    ws, outside = tmp_path / "ws", Project(tmp_path / "outside")
    outside.init()
    (ws / "empty").mkdir(parents=True)
    try:
        (ws / "link").symlink_to(outside.root)
    except OSError:
        pytest.skip("this account may not create symlinks")
    with client(ws) as c:
        for name in ("..", "%2e%2e", "a%2Fb", "link", "empty", "missing"):
            assert c.get(f"/api/projects/{name}").status_code == 404, name
        assert c.get("/api/status").json()["projects"] == []
        for name, status in [("..", 400), ("a/b", 400), ("p", 201), ("p", 409)]:
            assert post(c, "/api/projects", {"name": name}).status_code == status, name
        for name in ("link", "empty"):  # a taken folder name: the new project's folder is another one
            assert post(c, "/api/projects", {"name": name}).json() == {"id": f"{name}-2", "name": name}
        assert (ws / "link").is_symlink() and not any((ws / "empty").iterdir())

        sources_url, before = "/api/projects/p/sources", (ws / "p" / "project.yaml").read_text()
        containing = [p for p in ("/private", "/PRIVATE") if Path(p).is_dir()]  # macOS
        for target in ("data", str(tmp_path / "nope"), "~", "/", "~/.ssh", "/etc", *containing):
            reply = post(c, sources_url, {"type": "folder", "target": target})
            assert reply.status_code == 400, (target, reply.text)
        assert (ws / "p" / "project.yaml").read_text() == before

        (tmp_path / "owner" / "repo").mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        added = post(c, sources_url, {"type": "github", "target": "owner/repo", "verify": False}).json()
        assert added["source"]["url"] == "https://github.com/owner/repo.git"
        assert added["source"]["analytics"] == {}  # every branch follows from the start
        assert post(c, sources_url, {"type": "folder", "target": str(tmp_path / "owner")}).status_code == 201
        for name in ("repo", "owner"):
            assert post(c, f"{sources_url}/{name}", method="DELETE").status_code == 200
        assert (ws / "p" / "project.yaml").read_text() == before


def test_sql(synced):
    def sql(text):
        return post(synced, "/api/projects/shop/sql", {"sql": text})

    assert sql("SELECT 42 AS n").json() == {"columns": ["n"], "rows": [[42]], "truncated": False}
    dropped = sql("DROP TABLE agents.root")
    assert dropped.status_code == 400 and "읽기 전용" in dropped.json()["error"]
    many = sql("SELECT * FROM range(6000)").json()
    assert len(many["rows"]) == 5000 and many["truncated"]  # 0.9 longctx: was 500
    with ThreadPoolExecutor(8) as pool:  # overlapping reads must not trip over each other
        assert {r.status_code for r in pool.map(sql, ["SELECT sum(range) FROM range(3000000)"] * 24)} == {200}


def test_review_through_the_api(synced):
    data = synced.get("/api/projects/shop/review").json()
    assert data["warehouse"] and data["joins"] and data["overrides"]["editable"]
    join = {"left": data["joins"][0]["left"], "right": data["joins"][0]["right"], "status": "reviewed"}
    stale = post(synced, "/api/projects/shop/review/joins", {**join, "sha": "0" * 64})
    assert (stale.status_code, stale.json()["code"]) == (409, "stale")
    done = post(synced, "/api/projects/shop/review/joins", {**join, "sha": data["overrides"]["sha"]})
    assert done.status_code == 200 and done.json()["sha"] != data["overrides"]["sha"]
    assert synced.get("/api/projects/shop").json()["warehouse"]["stale"]


def test_cancelled_and_failed_sync(tmp_path, monkeypatch):
    shutil.copytree(SHOP / "data", tmp_path / "data")
    with client(tmp_path / "ws") as c:
        new_project(c, tmp_path / "data")
        project = Project(tmp_path / "ws" / "shop")
        project.warehouse.write_bytes(b"old")
        sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
        monkeypatch.setattr(web, "sync_command", lambda root, pull: sleeper)
        assert post(c, "/api/projects/shop/sync").status_code == 202
        more = tmp_path / "more"  # a source and a review are not stopped by a sync: the next one reads them
        more.mkdir()
        (more / "a.md").write_text("hi", encoding="utf-8")
        added = post(c, "/api/projects/shop/sources", {"type": "folder", "target": str(more), "name": "more"})
        assert (added.status_code, added.json()["applies"]) == (201, "next_sync")
        review = {"left": "a.b", "right": "c.d", "status": "reviewed", "sha": "x"}
        assert post(c, "/api/projects/shop/review/joins", review).json()["code"] != "busy"
        assert ask(c, new_chat(c)).json()["code"] != "busy"  # questions read the warehouse of before meanwhile
        assert post(c, "/api/projects/shop/sync/cancel").json() == {"cancelled": True}
        found = wait_idle(c)
        assert found["sync"]["cancelled"] and found["sync"]["error"] is None
        assert project.warehouse.read_bytes() == b"old"
        monkeypatch.undo()

        shutil.rmtree(tmp_path / "data")
        shutil.rmtree(more)
        assert post(c, "/api/projects/shop/sync").status_code == 202
        assert "모든 소스" in wait_idle(c)["sync"]["error"]
        assert post(c, "/api/projects/shop/sources/shop", method="DELETE").status_code == 200
        assert post(c, "/api/projects/shop/sources/more", method="DELETE").status_code == 200
        assert post(c, "/api/projects/shop/sync").json()["code"] == "no_sources"


def test_sync_waits_for_a_pending_edit(synced):
    hub = synced.app.state.hubs["shop"]
    synced.portal.call(hub.edit.acquire)
    try:
        reply = post(synced, "/api/projects/shop/sync")
        assert (reply.status_code, reply.json()["code"], hub.busy) == (409, "busy", None)
    finally:
        synced.portal.call(hub.edit.release)


CHATS = "/api/projects/shop/chats"
SOURCES = [{"source": "shop", "path": "README.md", "lines": "1-3"}]
FOLDERLESS = "c0000000000"  # a well-formed id nothing has
DECK = "# 제목\n부제\n\n---\n\n# 둘째 장\n- 하나\n- 둘\n{{chart}}"
PAGE = "<div style='color:red'>안녕</div><script>alert(1)</script>"
ANSWER = f"## 요약\n```html\n{PAGE}\n```\n```slides\n{DECK}\n```\n```html\n<!DOCTYPE html><p>둘째</p>\n```\n"


def new_chat(c, base=CHATS, **data):
    reply = post(c, base, {"type": "chat", "parent": None, **data})
    assert reply.status_code == 201, reply.text
    return reply.json()["node"]["id"]


def ask(c, cid, question="?", base=CHATS):
    return post(c, f"{base}/{cid}/ask", {"question": question})


def show(c, cid, base=CHATS):
    reply = c.get(f"{base}/{cid}")
    assert reply.status_code == 200, reply.text
    return reply.json()


def until(found, what="the expected state"):
    for _ in range(600):
        value = found()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"{what} never came")


def answered(c, cid, base=CHATS):
    return until(lambda: (d := show(c, cid, base))["running"] is None and d, "an answer")


def question(c, text="?", cid=None, base=CHATS):
    """Ask and wait; gives the entry."""
    cid = cid or new_chat(c, base)
    reply = ask(c, cid, text, base)
    assert reply.status_code == 202, reply.text
    entry = answered(c, cid, base)["entries"][-1]
    assert entry["id"] == reply.json()["id"]
    return entry


def scripted(monkeypatch, *turns):
    """A model that plays `turns`; a turn of None never answers, "refuse" declines.
    Returns the unplayed turns."""
    script = list(turns)

    class Messages(Streams):
        async def create(self, **kwargs):
            turn = script.pop(0)
            if turn is None:
                await asyncio.sleep(60)
            usage = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
            if turn == "refuse":
                return NS(content=[], stop_reason="refusal", usage=usage)
            blocks = [NS(type="tool_use", id=f"t{i}", name=name, input=args)
                      for i, (name, args) in enumerate(turn)]
            return NS(content=blocks, stop_reason="tool_use", usage=usage)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    return script


class Gate:
    """Stands in for the OpenCode backend: a question is answered when the test says so."""

    def __init__(self):
        self.released, self.opened, self.histories, self.started = set(), False, {}, []

    async def ask_cli(self, project, question, history, choice, on_query=None, on_phase=None, **more):
        self.started.append(question)
        self.histories[question] = list(history)
        on_phase("starting")
        on_phase("model", 2)
        on_query("SELECT 1")
        on_phase("query")
        while not (self.opened or question in self.released):
            await asyncio.sleep(0.01)
        if question.startswith("실패"):
            raise backends.BackendError("모델이 실패했습니다")
        answer = agent.Answer(text=ANSWER, sql="SELECT 1", queries=["SELECT 1"], backend="OpenCode", model="m",
                              result={"columns": ["지역", "매출"], "rows": [["서울", 3], ["부산", 2]],
                                      "truncated": False},
                              chart={"type": "bar", "title": "매출", "x": "지역", "labels": ["서울", "부산"],
                                     "series": [{"name": "매출", "values": [3, 2]}]})
        answer.sources = SOURCES
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": agent.digest(answer)}]
        return answer


@pytest.fixture
def gate(monkeypatch):
    gate = Gate()
    monkeypatch.setattr(backends, "ask_cli", gate.ask_cli)
    monkeypatch.setattr(runq, "STAGGER", 0)  # starts are spread 0.1 s apart; these tests read phases at once
    monkeypatch.setattr(backends, "current", lambda: (
        {}, backends.Choice("opencode", "corp/llm-a", "settings"), {"ready": True, "reason": None}))
    yield gate
    gate.opened = True


@pytest.fixture
def copied(synced, tmp_path):
    """A copy of the synced workspace, for a test that needs its own server."""
    shutil.copytree(synced.workspace, tmp_path / "ws", ignore=shutil.ignore_patterns("chats"))
    return tmp_path / "ws"


# --- conversations ----------------------------------------------------------------------------

def test_the_tree(synced):
    first = synced.get(CHATS).json()
    assert set(first) == {"rev", "nodes", "running", "busy", "max_asks", "default_mode", "research"}
    assert (first["running"], first["busy"], first["max_asks"]) == ([], None, 20)  # 설정 › 대화 › 동시에 실행할 수
    assert synced.get(f"{CHATS}?rev={first['rev']}").json()["nodes"] is None
    folder = post(synced, CHATS, {"type": "folder", "parent": None, "title": "분기 보고"}).json()["node"]
    assert (folder["type"], folder["title"], folder["parent"]) == ("folder", "분기 보고", None)
    cid = new_chat(synced, parent=folder["id"])
    changed = synced.get(f"{CHATS}?rev={first['rev']}").json()
    assert changed["rev"] > first["rev"] and {folder["id"], cid} <= {n["id"] for n in changed["nodes"]}
    reply = post(synced, f"{CHATS}/{cid}", {"title": "환불", "pinned": True, "parent": None}, method="PATCH")
    node = reply.json()["node"]
    assert (node["title"], node["pinned"], node["parent"], node["titled"]) == ("환불", True, None, True)
    assert reply.json()["rev"] == synced.get(CHATS).json()["rev"]
    shown = show(synced, cid)
    assert shown.pop("context")["chars"] == 0  # the gauge: only the instructions and tools so far
    assert shown == {"node": node, "entries": [], "running": None, "estimate": None, "busy": None}

    inner = post(synced, CHATS, {"type": "folder", "parent": folder["id"]}).json()["node"]["id"]
    cycle = post(synced, f"{CHATS}/{folder['id']}", {"parent": inner}, method="PATCH")
    assert (cycle.status_code, cycle.json()["code"]) == (409, "cycle")
    for _ in range(4):
        inner = post(synced, CHATS, {"type": "folder", "parent": inner}).json()["node"]["id"]
    deep = post(synced, CHATS, {"type": "folder", "parent": inner})
    assert (deep.status_code, deep.json()["code"]) == (409, "too_deep")
    for data in ({"type": "x"}, {"type": ["chat"]}, {"type": "chat", "parent": 3},
                 {"type": "chat", "title": " "}, {"type": "chat", "title": 5}):
        assert post(synced, CHATS, data).status_code in (400, 404), data

    removed = post(synced, f"{CHATS}/{folder['id']}", method="DELETE").json()
    assert folder["id"] in removed["removed"] and inner in removed["removed"]
    assert post(synced, f"{CHATS}/{cid}", method="DELETE").json()["removed"] == [cid]
    assert synced.get(f"{CHATS}/{cid}").status_code == 404


def test_ids_that_are_not_conversations(synced):
    folder = post(synced, CHATS, {"type": "folder", "parent": None}).json()["node"]["id"]
    for cid in (FOLDERLESS, "a%2Fb", "abc", "c000000000G", folder):
        base = f"{CHATS}/{cid}"
        for reply in (synced.get(base), ask(synced, cid), post(synced, base + "/cancel"),
                      synced.get(base + "/export.md"), synced.get(base + "/export.xlsx"),
                      synced.get(base + "/markdown"), synced.get(base + "/entries/x/result.xlsx"),
                      synced.get(base + "/entries/x/deck"),
                      synced.get(base + "/entries/x/deck.pptx"), synced.get(base + "/entries/x/html/0")):
            assert reply.status_code == 404, (cid, reply.url, reply.text)
        if cid != folder:
            for method in ("PATCH", "DELETE"):
                assert post(synced, base, {"title": "a"}, method=method).status_code == 404, cid
    cid = new_chat(synced)
    for tail in ("/entries/none/deck", "/entries/none/deck.pptx", "/entries/none/html/0", "/entries/none/result.xlsx"):
        assert synced.get(f"{CHATS}/{cid}{tail}").json()["code"] == "not_found"
    for gone_route in ("/api/projects/shop/chat",):
        assert synced.get(gone_route).status_code == 404 and post(synced, gone_route).status_code == 404


def test_the_guard_covers_the_conversation_routes(synced):
    cid = new_chat(synced)
    for path in (CHATS, f"{CHATS}/{cid}", f"{CHATS}/{cid}/export.md", f"{CHATS}/{cid}/entries/x/html/0",
                 f"{CHATS}/{cid}/export.xlsx", f"{CHATS}/{cid}/markdown", f"{CHATS}/{cid}/entries/x/result.xlsx"):
        assert synced.get(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403, path
        assert synced.get(path, headers={"Cookie": f"askdb_{PORT}=wrong"}).status_code == 401, path
    assert synced.post(f"{CHATS}/{cid}/ask", json={"question": "?"}).status_code == 403  # no Origin
    assert synced.delete(f"{CHATS}/{cid}").status_code == 403
    assert synced.patch(f"{CHATS}/{cid}", content="{}", headers={**POST, "Content-Type": "text/plain"}
                        ).status_code == 415
    assert ask(synced, cid, " ").status_code == 400 and ask(synced, cid, "x" * (web.MAX_QUESTION + 1)).status_code == 400


def test_ask_cancel_and_history(synced, monkeypatch):
    sql = "SELECT order_id, amount FROM model.shop__orders ORDER BY 1"
    text = "<script>alert(1)</script>"
    scripted(monkeypatch, [("run_sql", {"sql": "SELECT 1"})], [("report", {
        "answer": text, "sql": sql, "chart": {"type": "bar", "title": "t", "x": "order_id", "y": ["amount"]}})])
    cid = new_chat(synced)
    entry = question(synced, "  지난달 매출?\n자세히  ", cid)
    assert entry["error"] is None and entry["text"] == text and entry["sql"] == sql
    assert entry["result"]["rows"] and entry["chart"]["series"] and entry["queries"] == ["SELECT 1"]
    # sync_note: only when the data was not the newest (an earlier test here leaves changes unsynced)
    assert set(entry) - {"sync_note"} == {"id", "question", "at", "text", "assumptions", "clarification", "sql", "result", "chart",
                          "queries", "tokens", "artifact", "error", "backend", "model", "seconds", "digest",
                          "sources", "evidence", "cite", "effort", "basis", "timing", "connection", "retrieval", "context", "visuals",
                          "mode_info", "visual_plan"}  # numbered evidence is on by default (0.7b)
    assert entry["connection"]["id"] == "claude_api" and "host" not in entry["connection"]  # which connection answered
    assert entry["retrieval"]["keyword_runs"] == 1  # how the documents were found (의미 검색 or keywords alone)
    assert entry["cite"] is True and isinstance(entry["evidence"], list)
    assert isinstance(entry["seconds"], float) and sql in entry["digest"]
    assert isinstance(entry["sources"], list)  # filled by the docs search
    node = show(synced, cid)["node"]
    assert (node["title"], node["count"], node["titled"]) == ("지난달 매출?", 1, False)
    store = synced.app.state.hubs["shop"].store
    assert [m["role"] for m in store.history(cid)] == ["user", "assistant"]

    script = scripted(monkeypatch, [("run_sql", {"sql": "SELECT 2"})], None, [("report", {"answer": "다음"})])
    assert ask(synced, cid, "느린 질문").status_code == 202
    running = until(lambda: len(script) == 1 and (r := show(synced, cid)["running"])["queries"] and r)
    assert set(running) == {"chat", "id", "question", "phase", "turn", "phases", "queries", "queued_at",
                            "started_at", "ahead", "limit", "estimate", "web", "last_activity", "answer_mode", "connection", "connection_label", "position",
                            "perf", "time_split"}  # 성능: durations and counts only
    split = running["time_split"]
    assert split["current"] == "model"  # the second model turn has started since the last SQL
    assert round(split["model"] + split["db"] + split["other"], 3) == split["total"]
    assert running["perf"]["now"]["line"].startswith("지금: ") and "SELECT" not in json.dumps(running["perf"])
    assert (running["connection"], running["connection_label"], running["position"]) == ("claude_api", "Claude API", 0)
    assert (running["chat"], running["phase"], running["ahead"], running["limit"], running["turn"]) == (
        cid, "query", 0, None, 0)
    assert [name for name, _ in running["phases"]] == ["starting", "model", "query"] and running["started_at"]
    found = synced.get(CHATS).json()
    assert found["busy"] == "ask" and [r["chat"] for r in found["running"]] == [cid]
    assert synced.get("/api/projects/shop").json()["busy"] == "ask"
    assert post(synced, f"{CHATS}/{cid}/cancel").json() == {"cancelled": True}
    stopped = show(synced, cid)
    assert stopped["running"] is None and stopped["busy"] is None
    entry = stopped["entries"][-1]
    assert (entry["error"], entry["queries"], entry["digest"]) == ("중지했습니다.", ["SELECT 2"], None)
    done = entry["timing"]["time_split"]
    assert done["current"] is None and done["total"] >= split["total"]
    assert post(synced, f"{CHATS}/{cid}/cancel").json() == {"cancelled": False}
    assert question(synced, "다음 질문", cid)["text"] == "다음"
    assert [m["content"] for m in store.history(cid) if m["role"] == "user"] == ["  지난달 매출?\n자세히  ".strip(),
                                                                                 "다음 질문"]


def test_failed_and_refused_answers_are_not_told_again_or_timed(synced, monkeypatch):
    cid = new_chat(synced)
    store = lambda: synced.app.state.hubs["shop"].store
    scripted(monkeypatch)  # an empty script: the model call raises IndexError
    entry = question(synced, "?", cid)
    assert entry["error"].startswith("IndexError") and entry["digest"] is None
    samples = lambda: (store().estimate(f"claude_api|{agent.MODEL}") or {"n": 0})["n"] + (
        store().estimate("claude_api|default") or {"n": 0})["n"]
    before = samples()
    scripted(monkeypatch, "refuse")
    entry = question(synced, "거절", cid)
    assert (entry["error"], entry["digest"]) == (None, None) and "거절" in entry["text"]
    assert store().history(cid) == [] and samples() == before + 1  # no error, so its time counts
    scripted(monkeypatch)
    question(synced, "?", cid)
    assert samples() == before + 1


def test_the_estimate_comes_from_successes_only(copied, gate):
    with client(copied) as c:
        cid = new_chat(c)
        assert show(c, cid)["estimate"] is None
        gate.opened = True
        question(c, "실패", cid)
        assert show(c, cid)["estimate"] is None
        question(c, "성공", cid)
        estimate = show(c, cid)["estimate"]
        assert set(estimate) == {"n", "median", "p80", "last"} and estimate["n"] == 1
        timings = json.loads((copied / "shop" / "chats" / "timings.json").read_text(encoding="utf-8"))
        assert list(timings["samples"]) == ["opencode|corp/llm-a"]
        gate.opened = False
        assert ask(c, cid, "셋째").status_code == 202
        assert show(c, cid)["running"]["estimate"] == estimate


def test_conversations_survive_a_restart(copied, gate):
    gate.opened = True
    with client(copied) as c:
        cid = new_chat(c)
        entry = question(c, "남는 질문", cid)
        before = c.get(CHATS).json()
    with client(copied) as c:
        assert c.get(CHATS).json() == before
        assert show(c, cid)["entries"] == [entry]
        question(c, "이어서", cid)
        assert [m["content"] for m in gate.histories["이어서"]][::2] == ["남는 질문"]


def test_three_answer_at_once_and_the_rest_wait(synced, gate, monkeypatch):
    monkeypatch.setenv("ASKDB_MAX_ASKS", "3")  # the default is 20 (설정 › 대화 › 동시에 실행할 수)
    # Admission is FIFO. After admission worker threads may finish preparing their copies in either order.
    taken = []
    take = web.runq.RunQueue._take

    def track(queue, ticket):
        take(queue, ticket)
        taken.append(ticket.chat)

    monkeypatch.setattr(web.runq.RunQueue, "_take", track)
    cids = [new_chat(synced) for _ in range(5)]
    for number, cid in enumerate(cids):
        assert ask(synced, cid, f"질문 {number}").status_code == 202
    until(lambda: len(gate.started) >= 3, "the first three questions")
    assert taken == cids[:3]
    items = {r["chat"]: r for r in synced.get(CHATS).json()["running"]}
    assert [items[cid]["phase"] for cid in cids] == ["query"] * 3 + ["queued"] * 2
    assert [items[cid]["time_split"]["current"] for cid in cids] == ["db"] * 3 + ["other"] * 2
    assert [items[cid]["ahead"] for cid in cids] == [0, 0, 0, 0, 1]
    assert items[cids[3]]["started_at"] is None and [n for n, _ in items[cids[3]]["phases"]] == ["queued"]
    assert items[cids[0]]["turn"] == 2 and items[cids[0]]["limit"] is None  # "query" keeps the turn; no time limit
    assert sorted(gate.started) == ["질문 0", "질문 1", "질문 2"]

    again = ask(synced, cids[0])
    assert (again.status_code, again.json()["code"]) == (409, "busy")
    # a sync may start meanwhile: the open answers pin the previous warehouse
    assert post(synced, "/api/projects/shop/sync").status_code == 202
    assert post(synced, "/api/projects/shop/sync/cancel").json() == {"cancelled": True}
    until(lambda: not synced.get("/api/projects/shop").json()["sync"]["running"], "the cancelled sync")
    refused = post(synced, f"{CHATS}/{cids[4]}", method="DELETE")
    assert (refused.status_code, refused.json()["code"]) == (409, "busy")
    for reply in (post(synced, "/api/settings", {}, method="PUT"), post(synced, "/api/settings/test")):
        assert (reply.status_code, reply.json()["code"]) == (409, "busy")

    # stopped while still waiting: it never reaches the model
    assert post(synced, f"{CHATS}/{cids[3]}/cancel").json() == {"cancelled": True}
    entry = show(synced, cids[3])["entries"][-1]
    assert (entry["error"], entry["seconds"], entry["digest"]) == ("중지했습니다.", 0.0, None)
    queued = entry["timing"]["time_split"]
    assert queued["other"] == queued["total"] and queued["model"] == queued["db"] == 0
    assert queued["current"] is None
    assert "질문 3" not in gate.started
    assert show(synced, cids[4])["running"]["ahead"] == 0

    gate.released.add("질문 1")
    assert answered(synced, cids[1])["entries"][-1]["error"] is None
    started = until(lambda: (item := show(synced, cids[4])["running"])["phase"] == "query" and item)
    assert taken == cids[:3] + [cids[4]]
    assert [n for n, _ in started["phases"]] == ["queued", "starting", "model", "query"]
    gate.opened = True
    for cid in cids:
        answered(synced, cid)
    assert synced.get(CHATS).json()["busy"] is None


def test_the_queue_has_an_end(copied, gate, monkeypatch):
    shutil.copytree(copied / "shop", copied / "other")
    monkeypatch.setenv("ASKDB_MAX_ASKS", "1")
    other = "/api/projects/other/chats"
    with client(copied) as c:
        assert c.get(CHATS).json()["max_asks"] == 1
        monkeypatch.setattr(web, "QUEUE", 5)  # a bound on memory: questions over it are refused, never dropped
        for number in range(6):  # 1 + 5, over both projects
            base = other if number % 2 else CHATS
            assert ask(c, new_chat(c, base), str(number), base).status_code == 202
        reply = ask(c, new_chat(c), "7")
        assert (reply.status_code, reply.json()["code"]) == (409, "queue_full")
        assert reply.json()["error"] == web.QUEUE_FULL and gate.started == ["0"]


@pytest.mark.parametrize("value, expected", [(None, 20), ("x", 20), ("0", 1), ("-4", 1), ("5", 5), ("99", 20)])
def test_how_many_are_answered_at_once(monkeypatch, value, expected):
    monkeypatch.delenv("ASKDB_MAX_ASKS", raising=False)
    if value is not None:
        monkeypatch.setenv("ASKDB_MAX_ASKS", value)
    assert web.max_asks() == expected


def test_closing_the_server_stops_every_question(copied, gate, monkeypatch):
    monkeypatch.setenv("ASKDB_MAX_ASKS", "2")
    with client(copied) as c:
        cids = [new_chat(c) for _ in range(4)]
        for number, cid in enumerate(cids):
            assert ask(c, cid, str(number)).status_code == 202
        until(lambda: len(gate.started) == 2, "two running questions")
    assert sorted(gate.started) == ["0", "1"]  # a freed slot did not start a waiting one
    with client(copied) as c:
        for cid in cids:
            assert [e["error"] for e in show(c, cid)["entries"]] == ["중지했습니다."]


def test_a_question_stopped_before_it_began_is_still_recorded(synced, gate, monkeypatch):
    real = asyncio.create_task

    def create_task(coroutine, **options):
        task = real(coroutine, **options)
        if coroutine.__name__ == "run_ask":
            task.cancel()
        return task

    monkeypatch.setattr(web.asyncio, "create_task", create_task)
    cid = new_chat(synced)
    assert ask(synced, cid, "?").status_code == 202
    assert answered(synced, cid)["entries"][-1]["error"] == "중지했습니다." and gate.started == []


def test_questions_go_on_during_a_sync_on_the_data_of_before(copied, gate, monkeypatch):
    """A running sync builds a new file: a question reads the last one, and says so."""
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: sleeper)
    gate.opened = True
    with client(copied) as c:
        cid = new_chat(c)
        assert post(c, "/api/projects/shop/sync").status_code == 202
        assert c.get(CHATS).json()["busy"] == "sync"
        entry = question(c, "동기화 중 질문", cid)
        assert entry["error"] is None and entry["sync_note"]["syncing"] and entry["sync_note"]["synced_at"]
        assert post(c, "/api/projects/shop/sync").json()["code"] == "sync"  # one sync at a time
        post(c, "/api/projects/shop/sync/cancel")
        wait_idle(c)


def test_a_sync_starts_while_an_answer_runs(copied, gate, monkeypatch):
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: sleeper)
    with client(copied) as c:
        cid = new_chat(c)
        assert ask(c, cid, "길게").status_code == 202
        until(lambda: gate.started == ["길게"])
        assert post(c, "/api/projects/shop/sync").status_code == 202
        gate.opened = True
        entry = answered(c, cid)["entries"][-1]
        assert entry["error"] is None and not entry.get("sync_note", {}).get("syncing")  # it read data that was current when it began
        post(c, "/api/projects/shop/sync/cancel")
        wait_idle(c)


def test_pending_changes_are_named_on_the_answer(copied, gate):
    gate.opened = True
    project = Project(copied / "shop")
    os.utime(project.overrides)  # newer than the warehouse: 바뀐 내용이 있습니다
    later = project.warehouse.stat().st_mtime + 10
    os.utime(project.overrides, (later, later))
    with client(copied) as c:
        assert c.get("/api/projects/shop").json()["warehouse"]["stale"]
        entry = question(c, "바뀐 뒤 질문")
        assert entry["sync_note"]["stale"] is True and entry["error"] is None


def test_the_first_sync_allows_an_explicitly_labelled_question_without_material(tmp_path, gate, monkeypatch):
    shutil.copytree(SHOP / "data", tmp_path / "data")
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: sleeper)
    with client(tmp_path / "ws") as c:
        new_project(c, tmp_path / "data")
        cid = new_chat(c)
        assert post(c, "/api/projects/shop/sync").status_code == 202
        async def plain(project, question, history, choice, *args, notes=None, **kwargs):
            assert "첫 동기화" in " ".join(notes)
            return agent.Answer(text="동기화 전 답변입니다.", backend=choice.backend, model="m")

        monkeypatch.setattr(backends, "ask_plain", plain)
        assert ask(c, cid).status_code == 202
        entry = answered(c, cid)["entries"][-1]
        assert entry["error"] is None and entry["sync_note"]["first"]
        assert "동기화 전 답변" in entry["text"] and not gate.started
        assert c.get(CHATS).json()["busy"] == "sync"
        post(c, "/api/projects/shop/sync/cancel")
        wait_idle(c)


SWAPPER = """
import json, pathlib, sys
mark = pathlib.Path(sys.argv[1])
print(json.dumps({"stage": "model"}), flush=True)
print(json.dumps({"stage": "swap"}), flush=True)
print(json.dumps({"stage": "swap_wait"}), flush=True)
sys.stdin.readline()
mark.write_text("swapped")
print(json.dumps({"stage": "swapped"}), flush=True)
print(json.dumps({"stage": "done", "stats": {"tables": 1, "docs": 0, "skipped": 0, "problems": []}}), flush=True)
"""


def test_swap_and_answer_finish_independently_using_one_version_each(copied, gate, monkeypatch, tmp_path):
    """An open answer sees one warehouse for its Python and MCP reads, and the sync publishes immediately."""
    from askdb import scoped
    script, mark = tmp_path / "swapper.py", tmp_path / "swapped"
    script.write_text(SWAPPER, encoding="utf-8")
    monkeypatch.setattr(web, "sync_command", lambda root, pull, **kind: [sys.executable, str(script), str(mark)])
    observed = {}

    async def ask_on_snapshot(project, question, *args, **kwargs):
        observed[question] = (project.warehouse, scoped.FILE.get())
        return await gate.ask_cli(project, question, *args, **kwargs)

    monkeypatch.setattr(backends, "ask_cli", ask_on_snapshot)
    with client(copied) as c:
        first, second = new_chat(c), new_chat(c)
        assert ask(c, first, "읽는 중").status_code == 202
        until(lambda: gate.started == ["읽는 중"])
        try:
            path, tool_path = observed["읽는 중"]
            current = Project(copied / "shop").warehouse
            assert path != current and path == tool_path and path.is_file()
            assert post(c, "/api/projects/shop/sync").status_code == 202
            until(lambda: mark.exists(), "the sync swapped without waiting for the answer")
            assert ask(c, second, "교체 뒤 질문").status_code == 202
            until(lambda: "교체 뒤 질문" in gate.started)
            assert path.is_file()
        finally:
            gate.opened = True
        assert answered(c, first)["entries"][-1]["error"] is None
        assert answered(c, second)["entries"][-1]["error"] is None
        assert wait_idle(c)["sync"]["error"] is None


def test_refusals_before_a_question_is_accepted(copied, gate, monkeypatch):
    gate.opened = True
    with client(copied) as c:
        cid = new_chat(c)
        monkeypatch.setattr(chats, "MAX_ENTRIES", 1)
        question(c, "하나", cid)
        full = ask(c, cid)
        assert (full.status_code, full.json()["code"], full.json()["error"]) == (409, "too_long", chats.FULL)
        Project(copied / "shop").warehouse.unlink()
        reply = ask(c, new_chat(c))
        assert (reply.status_code, reply.json()["code"]) == (409, "no_warehouse")
        assert c.get(CHATS).json()["running"] == []


def test_a_long_run_keeps_forty_phases():
    item = web.Ask("e", "c", "q", 1, "k", None, 1800)
    for turn in range(1, 60):
        item.enter("model", turn)
        item.enter("query")
    assert len(item.phases) == 40 and item.turn == 59
    assert [name for name, _ in item.phases[:3]] == ["model", "query", "model"]


# --- search, export, decks, preview -----------------------------------------------------------

def test_search_export_and_decks(synced, gate):
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "지역별 매출 보여줘", cid)
    assert entry["sources"] == SOURCES
    hits = synced.get(f"{CHATS}/search", params={"q": "지역별"}).json()["hits"]
    mine = [h for h in hits if h["chat"] == cid]
    assert [h["entry"] for h in mine] == [None, entry["id"]] and mine[0]["match"] == "지역별"
    assert set(mine[0]) == {"chat", "title", "entry", "at", "before", "match", "after"}
    assert synced.get(f"{CHATS}/search").status_code == 400
    assert synced.get(f"{CHATS}/search", params={"q": "x" * 101}).status_code == 400

    export = synced.get(f"{CHATS}/{cid}/export.md")
    assert export.status_code == 200 and export.headers["content-type"] == "text/markdown; charset=utf-8"
    assert export.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''" + url_quote("지역별 매출 보여줘.md", safe=""))
    assert export.text.startswith("# 지역별 매출 보여줘\n") and "| 서울 | 3 |" in export.text
    assert export.headers["x-frame-options"] == "DENY" and export.headers["cache-control"] == "no-store"

    base = f"{CHATS}/{cid}/entries/{entry['id']}"
    deck = synced.get(f"{base}/deck?block=0").json()
    assert deck["source"] == "block" and [s["title"] for s in deck["slides"]][:2] == ["제목", "둘째 장"]
    auto = synced.get(f"{base}/deck").json()
    assert auto == synced.get(f"{base}/deck?block=auto").json() and auto["source"] == "auto"
    for bad in ("1", "x", "-1"):
        assert synced.get(f"{base}/deck?block={bad}").status_code == 404, bad
        assert synced.get(f"{base}/deck.pptx?block={bad}").status_code == 404, bad
    for block, count in (("0", len(deck["slides"])), ("auto", len(auto["slides"]))):
        file = synced.get(f"{base}/deck.pptx?block={block}")
        assert file.status_code == 200 and file.headers["content-type"] == slides.PPTX_TYPE
        assert file.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")
        assert file.headers["content-disposition"].endswith(".pptx")
        assert len(Presentation(io.BytesIO(file.content)).slides) == count


def sheet_names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ElementTree.fromstring(z.read("xl/workbook.xml"))
    return [e.get("name") for e in root.iter() if e.tag.endswith("}sheet")]


def test_excel_downloads_and_the_copy_route(synced, gate):
    gate.opened = True
    assert synced.get("/api/status").json()["xlsx"] is True
    cid = new_chat(synced)
    first = question(synced, "지역별 매출 보여줘", cid)
    second = question(synced, "=또 물어봄", cid)
    disposition = "attachment; filename*=UTF-8''" + url_quote("지역별 매출 보여줘.xlsx", safe="")

    one = synced.get(f"{CHATS}/{cid}/entries/{first['id']}/result.xlsx")
    assert one.status_code == 200 and one.headers["content-type"] == xlsx.XLSX_TYPE
    assert one.headers["content-disposition"] == disposition and one.headers["cache-control"] == "no-store"
    assert sheet_names(one.content) == ["결과"]
    with zipfile.ZipFile(io.BytesIO(one.content)) as z:
        assert "서울" in z.read("xl/sharedStrings.xml").decode()
    # What the page sends is not read: the table comes from the stored answer.
    assert synced.get(f"{CHATS}/{cid}/entries/{first['id']}/result.xlsx?rows=[[1]]").content == one.content

    whole = synced.get(f"{CHATS}/{cid}/export.xlsx")
    assert whole.status_code == 200 and whole.headers["content-type"] == xlsx.XLSX_TYPE
    assert whole.headers["content-disposition"] == "attachment; filename*=UTF-8''" + url_quote("지역별 매출 보여줘.xlsx", safe="")
    names = sheet_names(whole.content)
    assert names[0] == "요약" and names[-1] == "근거" and len(names) == 4 and names[1].startswith("1. ")

    everything = synced.get(f"{CHATS}/{cid}/markdown").json()
    assert everything == {"text": synced.get(f"{CHATS}/{cid}/export.md").text, "turns": 2}
    turn = synced.get(f"{CHATS}/{cid}/markdown?turn=2").json()
    assert turn["turns"] == 1 and turn["text"].startswith("## 질문\n\n=또 물어봄\n") and "지역별 매출 보여줘" not in turn["text"]  # (a figure's caption may say 지역별)
    upto = synced.get(f"{CHATS}/{cid}/markdown?turn=1&upto=1").json()
    assert upto["turns"] == 1 and upto["text"].startswith("# 지역별 매출 보여줘\n\n## 질문\n\n지역별 매출 보여줘\n")
    assert "=또 물어봄" not in upto["text"]
    assert synced.get(f"{CHATS}/{cid}/markdown?turn=2&upto=1").json()["turns"] == 2
    for bad in ("0", "3", "-1", "x", "1.5", "9" * 7, ""):
        assert synced.get(f"{CHATS}/{cid}/markdown?turn={bad}").status_code == 404, bad


def test_excel_routes_say_so_when_there_is_no_xlsxwriter(synced, gate, monkeypatch):
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "표", cid)
    monkeypatch.setitem(sys.modules, "xlsxwriter", None)
    assert synced.get("/api/status").json()["xlsx"] is False
    for path in (f"{CHATS}/{cid}/export.xlsx", f"{CHATS}/{cid}/entries/{entry['id']}/result.xlsx"):
        reply = synced.get(path)
        assert reply.status_code == 501 and reply.json()["code"] == "unavailable" and "엑셀" in reply.json()["error"]
    assert synced.get(f"{CHATS}/{cid}/export.md").status_code == 200  # the rest goes on


def test_an_answer_without_a_table_has_no_excel_table(synced, gate, monkeypatch):
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "표", cid)
    store = synced.app.state.hubs["shop"].store
    lines = store.entries(cid)
    assert lines[0]["result"]  # the fake model answers with a table; take it away to see the refusal
    path = store._path(cid)
    rewritten = [json.dumps({**line, "result": None}, ensure_ascii=False) for line in lines]
    path.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    reply = synced.get(f"{CHATS}/{cid}/entries/{entry['id']}/result.xlsx")
    assert reply.status_code == 404 and reply.json()["code"] == "not_found"


def test_the_preview_route(synced, gate):
    gate.opened = True
    cid = new_chat(synced)
    base = f"{CHATS}/{cid}/entries/{question(synced, '화면', cid)['id']}/html"
    page = synced.get(f"{base}/0")
    assert page.status_code == 200 and page.headers["content-type"] == "text/html; charset=utf-8"
    assert page.text == ('<!doctype html><meta charset="utf-8"><body>' + PAGE
                         + "<style>a,area{pointer-events:none!important}</style>")
    assert synced.get(f"{base}/1").text == "<!DOCTYPE html><p>둘째</p>" + web.NO_CLICKS  # not wrapped again
    expected = {
        "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
                                   "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox",
        "x-frame-options": "SAMEORIGIN", "cache-control": "no-store", "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer", "cross-origin-resource-policy": "same-origin"}
    assert {name: page.headers[name] for name in expected} == expected
    iframe = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "iframe"}
    assert synced.get(f"{base}/0", headers=iframe).status_code == 200

    for number in ("2", "-1", "x", "00000000"):
        missing = synced.get(f"{base}/{number}")
        assert missing.status_code == 404 and missing.headers["x-frame-options"] == "DENY", number
    for path in ("/", "/static/app.js", "/api/status", f"{CHATS}/{cid}", f"{base}/0/x"):
        headers = synced.get(path).headers
        assert headers["x-frame-options"] == "DENY", path
        assert "frame-ancestors 'none'" in headers["content-security-policy"], path
        assert "frame-src 'self';" in headers["content-security-policy"], path
    refused = synced.get(f"{base}/0", headers={"Sec-Fetch-Site": "cross-site"})
    assert refused.status_code == 403 and refused.headers["x-frame-options"] == "DENY"


def test_a_huge_page_is_not_previewed(synced, gate, monkeypatch):
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "큰 화면", cid)
    monkeypatch.setattr(web, "MAX_HTML", len(PAGE) - 1)
    assert synced.get(f"{CHATS}/{cid}/entries/{entry['id']}/html/0").status_code == 413


def test_chat_needs_credentials_but_sql_does_not(synced, monkeypatch):
    for key in list(os.environ):
        if key.startswith("ANTHROPIC_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(synced.workspace))  # no stored login either
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    reply = ask(synced, new_chat(synced))
    assert (reply.status_code, reply.json()["code"]) == (409, "ai_not_ready")
    assert reply.json()["error"] == backends.NO_CREDENTIALS
    assert post(synced, "/api/projects/shop/sql", {"sql": "SELECT 1"}).status_code == 200


# --- signing in and opening the window --------------------------------------------------------

def test_a_ticket_signs_in_once_and_not_for_long(tmp_path, monkeypatch):
    with client(tmp_path, signed_in=False) as c:
        ticket = c.app.state.new_ticket()
        assert len(ticket) >= 32 and ticket != c.app.state.new_ticket() and TOKEN not in ticket
        assert c.head(f"/?ticket={ticket}").status_code == 200  # a probe does not use it up
        login = c.get(f"/?ticket={ticket}", headers={"Sec-Fetch-Site": "none"})
        assert (login.status_code, login.headers["location"]) == (303, "/")
        assert f"askdb_{PORT}={TOKEN}" in login.headers["set-cookie"] and "HttpOnly" in login.headers["set-cookie"]
        assert c.get("/api/status").status_code == 200
        c.cookies.clear()
        for used in (ticket, "wrong", "", TOKEN):
            page = c.get(f"/?ticket={used}")
            assert page.status_code == 403 and "set-cookie" not in page.headers, used
            assert "askdb 창에 표시된 주소로 다시 여세요." in page.text
        monkeypatch.setattr(web, "TICKET_SECONDS", -1)
        assert c.get(f"/?ticket={c.app.state.new_ticket()}").status_code == 403
        assert c.get(f"/?token={TOKEN}").status_code == 303  # the printed address still works


@pytest.fixture
def opened(monkeypatch):
    """What `open_ui` would have started."""
    seen = NS(popen=[], browser=[])
    monkeypatch.setattr(web.subprocess, "Popen", lambda argv, **options: seen.popen.append((argv, options)))
    monkeypatch.setattr(web.webbrowser, "open", lambda url: seen.browser.append(url))
    monkeypatch.setattr(osdep, "has_desktop", lambda: True)
    monkeypatch.setattr(osdep, "app_browser", lambda: "/opt/edge")
    return seen


def test_open_ui_picks_the_app_window_or_the_browser(opened, monkeypatch, capsys):
    web.open_ui("http://x/?ticket=t", "app")
    [(argv, options)] = opened.popen
    assert argv == ["/opt/edge", "--app=http://x/?ticket=t", "--window-size=1280,860"] and not opened.browser
    assert options["stdin"] == options["stdout"] == options["stderr"] == subprocess.DEVNULL
    assert set(osdep.detached_options()) <= set(options) and "shell" not in options

    web.open_ui("u1", "browser")
    monkeypatch.setattr(osdep, "app_browser", lambda: None)
    web.open_ui("u2", "app")
    monkeypatch.setattr(osdep, "app_browser", lambda: "/opt/edge")

    def refuse(*args, **kwargs):
        raise OSError("blocked by policy")

    monkeypatch.setattr(web.subprocess, "Popen", refuse)
    web.open_ui("u3", "app")
    assert opened.browser == ["u1", "u2", "u3"] and len(opened.popen) == 1

    monkeypatch.setattr(osdep, "has_desktop", lambda: False)
    web.open_ui("u4", "app")
    assert len(opened.browser) == 3 and "위 주소" in capsys.readouterr().out


@pytest.mark.parametrize("given, variable, expected", [
    ("browser", None, "browser"), ("app", None, "app"), ("browser", "app", "app"), ("app", " Browser ", "browser"),
    ("app", "window", "app")])
def test_serve_opens_a_ticket_and_prints_the_token(tmp_path, monkeypatch, capsys, given, variable, expected):
    monkeypatch.delenv("ASKDB_WINDOW", raising=False)
    if variable:
        monkeypatch.setenv("ASKDB_WINDOW", variable)
    shown = []
    monkeypatch.setattr(web, "open_ui", lambda url, window: shown.append((url, window)))
    monkeypatch.setattr(web.uvicorn.Server, "run", lambda self, sockets: sockets[0].close())
    web.serve(tmp_path, 0, window=given)
    [(url, window)] = shown
    printed = capsys.readouterr().out
    token = re.search(r"\?token=([\w-]+)", printed)[1]
    assert window == expected and re.fullmatch(r"http://127\.0\.0\.1:\d+/\?ticket=[\w-]{32,}", url)
    # the ticket itself is never printed (the folders printed at start may hold the test's name)
    assert token not in url and url.split("ticket=")[1] not in printed and "?ticket" not in printed
    web.serve(tmp_path, 0, False)
    assert len(shown) == 1


def test_the_window_option_of_the_command_line(tmp_path, monkeypatch):
    served = []
    monkeypatch.setattr(web, "serve", lambda *args: served.append(args))
    cli.main(["web", str(tmp_path)])
    cli.main(["web", str(tmp_path), "--window", "app", "--no-open"])
    assert [(args[2], args[3]) for args in served] == [(True, "browser"), (False, "app")]


# --- the AI connection ------------------------------------------------------------------------

def wait_test(c):
    for _ in range(600):
        found = c.get("/api/settings/test").json()
        if not found["running"]:
            return found
        time.sleep(0.1)
    raise AssertionError("test still running")


def use_opencode(c, model=None):
    reply = post(c, "/api/settings", {"backend": "opencode", "opencode": {"model": model}}, method="PUT")
    assert reply.status_code == 200, reply.text
    return reply.json()


def pass_test(c):
    use_opencode(c)
    assert post(c, "/api/settings/test").status_code == 202
    found = wait_test(c)
    assert found["result"]["ok"], found
    return found


def test_status_and_refusal_with_nothing_configured(synced, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    ai = synced.get("/api/status").json()["ai"]
    assert ai == {"ready": False, "backend": None, "label": None, "model": None, "model_label": "기본 모델",
                  "reason": ai["reason"], "destination": None, "need": "choose", "proof": "none", "warning": None,
                  "overridden": False, "alternative": None}
    assert ai["reason"].startswith("OpenCode를 찾지 못했습니다.")
    cid = new_chat(synced)
    reply = ask(synced, cid)
    assert (reply.status_code, reply.json()["code"], reply.json()["error"]) == (409, "ai_not_ready", ai["reason"])
    assert show(synced, cid)["estimate"] is None
    assert post(synced, "/api/projects/shop/sql", {"sql": "SELECT 1"}).status_code == 200
    started = post(synced, "/api/settings/test")
    assert (started.status_code, started.json()["error"]) == (400, backends.CLI_ONLY)
    assert synced.get("/api/settings/test").json() == {"running": False, "steps": [], "result": None,
                                                       "report": None, "error": None, "model": None,
                                                       "all": None, "saved": None}
    assert post(synced, "/api/settings/test/cancel").json() == {"cancelled": False}


def test_claude_api_entries_say_what_answered(synced, monkeypatch):
    scripted(monkeypatch, [("report", {"answer": "답"})])
    entry = question(synced)
    assert (entry["backend"], entry["model"], entry["error"]) == ("Claude API", agent.MODEL, None)


def test_mcp_snippets(synced):
    project = synced.get("/api/projects/shop").json()
    assert project["mcp"]["opencode"].startswith("opencode mcp add askdb -- ")
    assert set(project["mcp"]) == {"opencode", "claude"} and "mcp_hint" not in project
    assert project["mcp"]["claude"].endswith(f"-m askdb mcp {osdep.quote(str(synced.workspace.resolve() / 'shop'))}")


def test_settings_api(synced, fake_cli):
    shown = synced.get("/api/settings").json()
    assert shown["settings"] == {"backend": None, "opencode": {"model": None}, "claude_api": {"model": None},
                                 "direct": backends.direct.defaults(), "cite": True,
                                 "followups": True, "visuals": "always", "visual_types": visual_plan.default_types(), "visual_max": 4, "proof_skip": True, "proof_override": {},
                                 "answer_mode": "auto", "answer_cache": False, "answer_retries": retry.DEFAULT, "answer_limit": None,
                                 "time_limits": backends.waits.DEFAULTS,
                                 "length": {"mode": "none", "answer_chars": 0, "history_turns": 0},
                                 "context_windows": {}, "chat_mode": "data",
                                 "keep_session": keepsession.DEFAULTS}
    assert shown["choice"] == {"backend": "opencode", "source": "auto"} and shown["file_error"] is None
    opencode, api, direct, *own_apps = shown["backends"]
    assert [(entry["id"], entry["app"], entry["found"]) for entry in own_apps] == [
        ("claude_code", True, False), ("codex", True, False)]  # offered, none installed
    assert (opencode["id"], opencode["external"], opencode["version"], opencode["source"], opencode["proof"],
            opencode["models"]) == ("opencode", False, "2.3.2", "env", None, ["corp/llm-a", "corp/llm-b"])
    assert api["id"] == "claude_api" and api["external"] and api["models"] == [] and api["proof"] is None
    assert direct["id"] == "direct" and direct["external"] and direct["models"] == [] and direct["proof"] is None

    synced.get("/api/settings")
    models = [c for c in fake_cli.calls() if c["argv"] == ["models", "--standalone"]]
    assert len(models) == 1  # once per server process
    synced.get("/api/settings?refresh=1")
    assert len([c for c in fake_cli.calls() if c["argv"] == ["models", "--standalone"]]) == 2

    for bad in ({"backend": "antigravity"}, {"opencode": {"model": "a b"}}, {"opencode": "x"},
                {"claude_api": {"model": 3}}):
        reply = post(synced, "/api/settings", bad, method="PUT")
        assert reply.status_code == 400 and re.search("[가-힣]", reply.json()["error"]), (bad, reply.text)
    assert not backends.settings_path().exists()
    assert use_opencode(synced, "corp/llm-a")["settings"]["opencode"] == {"model": "corp/llm-a"}
    kept = post(synced, "/api/settings", {"claude_api": {"model": "m"}}, method="PUT").json()["settings"]
    assert kept == {"backend": "opencode", "opencode": {"model": "corp/llm-a"}, "claude_api": {"model": "m"},
                    "direct": backends.direct.defaults(), "cite": True,
                                 "followups": True, "visuals": "always", "visual_types": visual_plan.default_types(), "visual_max": 4, "proof_skip": True, "proof_override": {},
                                 "answer_mode": "auto", "answer_cache": False, "answer_retries": retry.DEFAULT, "answer_limit": None,
                                 "time_limits": backends.waits.DEFAULTS,
                                 "length": {"mode": "none", "answer_chars": 0, "history_turns": 0},
                                 "context_windows": {}, "chat_mode": "data",
                                 "keep_session": keepsession.DEFAULTS}
    assert synced.put("/api/settings", json={}).status_code == 403  # the guard covers PUT too


def test_connect_ask_and_change_the_model(synced, fake_cli, monkeypatch):
    monkeypatch.setattr(agent, "run_loop", None)  # calling the API loop would fail the entry
    use_opencode(synced)
    cid = new_chat(synced)
    assert synced.get("/api/status").json()["ai"]["ready"]  # 0.8.3: usable before any test

    found = pass_test(synced)
    assert [s["state"] for s in found["steps"]] == ["ok"] * 4 and found["error"] is None
    assert found["report"].startswith("askdb doctor\n") and "P4 제한 확인: 통과" in found["report"]
    assert synced.get("/api/settings").json()["backends"][0]["proof"]["ok"]
    ai = synced.get("/api/status").json()["ai"]
    assert ai["ready"] and ai["label"] == "OpenCode" and ai["destination"].startswith("질문, 관련 문서 조각과 조회 결과는 OpenCode")

    entry = question(synced, "금액은?", cid)
    assert entry["error"] is None, entry
    assert (entry["backend"], entry["model"], entry["queries"]) == ("OpenCode", "기본 모델", ["SELECT 1"])
    assert entry["result"]["rows"] and entry["chart"]["series"] and entry["tokens"] == {"in": 0, "out": 0}
    assert len(synced.app.state.hubs["shop"].store.history(cid)) == 2

    use_opencode(synced, "corp/llm-b")
    ai = synced.get("/api/status").json()["ai"]
    assert ai["ready"] and ai["proof"] == "skipped"  # never tested, usable all the same


def test_several_conversations_through_the_cli(synced, fake_cli, monkeypatch):
    pass_test(synced)
    monkeypatch.setenv("FAKE_DELAY", "1")
    cids = [new_chat(synced) for _ in range(3)]
    for number, cid in enumerate(cids):
        assert ask(synced, cid, f"동시 질문 {number}").status_code == 202
    assert len(synced.get(CHATS).json()["running"]) == 3
    for number, cid in enumerate(cids):
        [entry] = answered(synced, cid)["entries"]
        assert (entry["error"], entry["question"]) == (None, f"동시 질문 {number}"), entry
        assert entry["result"]["rows"] and entry["seconds"] >= 1


def test_a_failed_question_names_the_connection(synced, fake_cli):
    pass_test(synced)
    fake_cli.mode("noisy")
    entry = question(synced)
    assert (entry["backend"], entry["model"]) == ("OpenCode", "기본 모델")
    assert entry["error"].startswith("OpenCode가 답을 제출하지 않고")
    for secret in ("://", "10.1.2.3", "sk-abc123"):
        assert secret not in json.dumps(entry)


def test_a_failed_test_over_the_api_is_redacted(synced, fake_cli):
    use_opencode(synced)
    fake_cli.mode("noisy")
    assert post(synced, "/api/settings/test").status_code == 202
    found = wait_test(synced)
    assert not found["result"]["ok"] and "P3" in found["report"]
    shown = synced.get("/api/settings/test").text
    for secret in ("://", "10.1.2.3", "sk-abc123", str(Path.home())):
        assert secret not in shown


def test_cancelling_a_question_kills_the_group(synced, fake_cli):
    pass_test(synced)
    fake_cli.mode("hang")
    cid = new_chat(synced)
    assert ask(synced, cid, "느린 질문").status_code == 202
    until(fake_cli.pids, "the fake CLI")
    assert show(synced, cid)["running"]["started_at"]
    assert post(synced, f"{CHATS}/{cid}/cancel").json() == {"cancelled": True}
    assert answered(synced, cid)["entries"][-1]["error"] == "중지했습니다."
    assert all(gone(pid) for pid in fake_cli.pids())


def test_a_running_test_blocks_and_can_be_cancelled(synced, fake_cli):
    use_opencode(synced)
    fake_cli.mode("hang")
    cid = new_chat(synced)
    assert post(synced, "/api/settings/test").status_code == 202
    try:
        until(fake_cli.pids, "the fake CLI")
        for reply in (post(synced, "/api/settings/test"), post(synced, "/api/settings", {}, method="PUT"),
                      ask(synced, cid)):
            assert (reply.status_code, reply.json()["code"]) == (409, "busy")
        assert [s["state"] for s in synced.get("/api/settings/test").json()["steps"]][:3] == ["ok", "ok", "run"]
    finally:
        assert post(synced, "/api/settings/test/cancel").json() == {"cancelled": True}
    found = synced.get("/api/settings/test").json()
    assert not found["running"] and found["error"] == "중지했습니다." and found["result"] is None
    assert [s["state"] for s in found["steps"]] == ["ok", "ok", "skip", "skip"]
    assert all(gone(pid) for pid in fake_cli.pids())
    assert backends.load_settings()[0]["proofs"] == []


def test_closing_the_server_stops_a_running_test(tmp_path, fake_cli):
    fake_cli.mode("hang")
    with client(tmp_path / "ws") as c:
        use_opencode(c)
        assert post(c, "/api/settings/test").status_code == 202
        for _ in range(200):
            if fake_cli.pids():
                break
            time.sleep(0.1)
    assert all(gone(pid) for pid in fake_cli.pids())


def test_a_project_is_opened_only_by_the_name_the_disk_lists(tmp_path):
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
        assert c.get("/api/projects/shop").status_code == 200
        assert c.get("/api/projects/SHOP").status_code == 404
        for name in ("CON", "nul", "Com1", "LPT9"):  # Windows device names: shown as typed, kept in another folder
            reply = post(c, "/api/projects", {"name": name})
            assert (reply.status_code, reply.json()) == (201, {"id": f"{name}-2", "name": name})
        assert post(c, "/api/projects", {"name": "com10"}).status_code == 201


def test_drive_and_share_tops_are_roots(tmp_path):
    for path in (PureWindowsPath("C:\\"), PureWindowsPath("\\\\srv\\share\\"), PurePosixPath("/")):
        assert web.is_root(path), path
    assert not web.is_root(PureWindowsPath("C:\\data")) and not web.is_root(tmp_path)


@pytest.mark.parametrize("target", ["C:\\nope", "d:/nope", "\\\\server\\share"])
def test_a_mistyped_windows_path_is_not_read_as_a_repository(tmp_path, target):
    project = Project(tmp_path / "p")
    project.init()
    with pytest.raises(SystemExit, match="폴더가 없습니다"):
        sources.add(project, target, verify=False)


def test_scripts_are_served_as_scripts_whatever_the_registry_says(tmp_path):
    mimetypes.add_type("text/plain", ".js")
    mimetypes.add_type("text/plain", ".css")
    with client(tmp_path) as c:
        assert c.get("/static/app.js").headers["content-type"].startswith("text/javascript")
        assert c.get("/static/app.css").headers["content-type"].startswith("text/css")


def test_static_files_are_revalidated(tmp_path):
    with client(tmp_path) as c:
        assert c.get("/static/app.js").headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path", ["/static/app.js", "/static/wiki.js", "/static/wikitree.js"])
def test_script_cache_never_reuses_a_previous_release_by_timestamp(tmp_path, monkeypatch, path):
    with client(tmp_path) as c:
        original = c.get(path)
        modified, tag = original.headers["last-modified"], original.headers["etag"]
        assert c.get(path, headers={"If-None-Match": tag}).status_code == 304
        monkeypatch.setattr(web, "__version__", "new-build")
        # ZIP installation can leave the same mtime on a module from a different bundle.
        for headers in ({"If-Modified-Since": modified}, {"If-Modified-Since": modified, "If-None-Match": tag}):
            fresh = c.get(path, headers=headers)
            assert fresh.status_code == 200 and fresh.content == original.content
            assert fresh.headers["etag"] != tag
            assert c.get(path, headers={"If-None-Match": fresh.headers["etag"]}).status_code == 304


def test_script_cache_uses_the_same_rule_for_application_javascript():
    response = {"content-type": "application/javascript; charset=utf-8", "etag": '"old"',
                "last-modified": "Wed, 21 Oct 2015 07:28:00 GMT"}
    assert not web.AppStatic().is_not_modified(response, {"if-modified-since": response["last-modified"]})
    assert web.__version__ in response["etag"]


def test_diagnosis_without_a_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    with client(tmp_path) as c:
        reply = post(c, "/api/doctor", {})
        assert reply.status_code == 200 and reply.json()["text"].startswith("askdb doctor")


# --- the model picker and stopping (0.7) ---------------------------------------------------------

from conftest import alive, vanished  # noqa: E402

posix_only = pytest.mark.skipif(os.name == "nt", reason="process groups are POSIX")
MODELS = "/api/models"


def patch(c, cid, data):
    return c.patch(f"{CHATS}/{cid}", json=data, headers=POST)


def test_the_model_list(synced, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    found = synced.get(MODELS).json()
    assert (found["supported"], found["backend"], found["variants_known"]) == (True, "opencode", True)
    assert [m["id"] for m in found["models"]] == ["corp/llm-a", "corp/llm-b"]
    assert set(found["models"][0]) == {"id", "name", "tools", "variants", "proven", "text_mode", "failed", "tested_at",
                                       "tested_version", "window"}
    assert found["default"] == {"id": None, "resolved": "corp/llm-a", "proven": False}
    assert "sk-catalog" not in synced.get(MODELS).text and "llm.corp.example" not in synced.get(MODELS).text
    assert len([c for c in fake_cli.calls() if c["argv"][:1] == ["api"]]) == 2
    synced.get(f"{MODELS}?refresh=1")
    assert len([c for c in fake_cli.calls() if c["argv"][:1] == ["api"]]) == 4
    use_opencode(synced, "corp/llm-b")
    api_choice = post(synced, "/api/settings", {"backend": "claude_api"}, method="PUT")
    assert api_choice.status_code == 200
    assert synced.get(MODELS).json()["supported"] is False
    assert synced.get(MODELS, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert synced.get(MODELS, headers={"Cookie": f"askdb_{PORT}=wrong"}).status_code == 401


def test_a_conversation_chooses_its_model_and_level(synced, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    cid = new_chat(synced)
    node = show(synced, cid)["node"]
    assert "model" not in node and "effort" not in node
    reply = patch(synced, cid, {"model": "corp/llm-a", "effort": "high"})
    assert reply.status_code == 200, reply.text
    assert (reply.json()["node"]["model"], reply.json()["node"]["effort"]) == ("corp/llm-a", "high")
    assert show(synced, cid)["node"]["effort"] == "high"
    refusals = [({"effort": "max"}, "'max' 단계는 이 모델에 없습니다."), ({"model": "corp/zzz"}, "이 연결에 없는 모델"),
                ({"model": "corp/llm-b", "effort": "high"}, "'high' 단계는"), ({"model": "a b"}, "모델 ID"),
                ({"effort": "a/b"}, "추론 강도"), ({"model": 5}, "모델 ID")]
    for data, message in refusals:
        reply = patch(synced, cid, data)
        assert (reply.status_code, reply.json()["code"]) == (400, "bad_choice"), (data, reply.text)
        assert message in reply.json()["error"], reply.text
    assert show(synced, cid)["node"]["effort"] == "high"
    # another model drops the level; the default model's level needs a resolved default
    assert "effort" not in patch(synced, cid, {"model": "corp/llm-b"}).json()["node"]
    assert patch(synced, cid, {"model": None, "effort": "medium"}).json()["node"]["effort"] == "medium"
    assert "model" not in show(synced, cid)["node"]
    assert "effort" not in patch(synced, cid, {"effort": None}).json()["node"]
    assert patch(synced, cid, {"title": "이름"}).json()["node"]["title"] == "이름"
    monkeypatch.setenv("FAKE_CATALOG", "404")  # the levels are unknown from now on
    post(synced, "/api/settings", {}, method="PUT")
    synced.get(f"{MODELS}?refresh=1")
    reply = patch(synced, cid, {"model": "corp/llm-a", "effort": "low"})
    assert reply.status_code == 400 and "알려 주지 않습니다" in reply.json()["error"]
    assert patch(synced, cid, {"model": "corp/llm-a"}).status_code == 200
    # without the catalog's default the level of "the default model" cannot be told
    monkeypatch.delenv("FAKE_CATALOG")
    synced.get(f"{MODELS}?refresh=1")
    reply = patch(synced, cid, {"model": None, "effort": "low"})
    assert reply.status_code == 400 and backends.NO_DEFAULT in reply.json()["error"]
    post(synced, "/api/settings", {"backend": "claude_api"}, method="PUT")
    assert patch(synced, cid, {"effort": "low"}).status_code == 400
    assert patch(synced, cid, {"model": None}).status_code == 200  # back to the default is always allowed


def test_a_question_runs_with_the_conversations_model_and_level(synced, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    pass_test(synced)
    cid = new_chat(synced)
    assert patch(synced, cid, {"model": "corp/llm-b", "effort": "low"}).status_code == 200
    assert synced.get(MODELS).json()["models"][1]["proven"] is False  # untested: asked all the same (0.8.3)
    assert post(synced, "/api/settings/test", {"model": "corp/llm-b"}).status_code == 202
    assert wait_test(synced)["result"]["ok"]
    assert synced.get("/api/settings/test").json()["model"] == "corp/llm-b"
    assert [m["proven"] for m in synced.get(MODELS).json()["models"]] == [False, True]
    assert synced.get("/api/settings").json()["settings"]["opencode"] == {"model": None}  # the default stays
    entry = question(synced, "금액은?", cid)
    assert entry["error"] is None, entry
    assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "corp/llm-b#low"]
    assert (entry["model"], entry["effort"]) == ("corp/llm-b", "low")
    store = synced.app.state.hubs["shop"].store
    assert store.estimate("opencode|corp/llm-b#low")["n"] == 1 and store.estimate("opencode|corp/llm-b") is None
    assert show(synced, cid)["estimate"]["n"] == 1
    # only a level, on the default model (its resolved id comes from the catalog read above)
    other = new_chat(synced)
    assert patch(synced, other, {"effort": "high"}).status_code == 200
    entry = question(synced, "다시", other)
    assert fake_cli.runs()[-1]["argv"][-2:] == ["--model", "corp/llm-a#high"] and entry["effort"] == "high"
    assert show(synced, other)["estimate"] is None or show(synced, other)["estimate"]["n"] >= 1
    unset = new_chat(synced)
    assert patch(synced, unset, {"answer_mode": "normal"}).status_code == 200  # 자동 would pick 가벼운 and lower the level
    plain = question(synced, "그냥", unset)
    assert "--model" not in fake_cli.runs()[-1]["argv"] and plain["effort"] is None and plain["model"] == "기본 모델"


def test_an_unknown_level_ends_the_question_with_the_programs_message(synced, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    pass_test(synced)
    cid = new_chat(synced)
    assert patch(synced, cid, {"effort": "high"}).status_code == 200
    monkeypatch.setenv("FAKE_CATALOG", "novariants")  # the program changed its mind; askdb's catalog is the old one
    entry = question(synced, "?", cid)
    assert entry["error"] == "OpenCode가 오류를 알렸습니다: Variant unavailable for corp/llm-a: high"
    assert entry["effort"] == "high" and entry["digest"] is None
    # a stale choice is refused before anything runs once the catalog is read again
    synced.get(f"{MODELS}?refresh=1")
    reply = ask(synced, cid)
    assert (reply.status_code, reply.json()["code"]) == (409, "bad_choice")


def test_the_api_connection_ignores_the_conversations_choice(synced, monkeypatch):
    cid = new_chat(synced)
    store = synced.app.state.hubs["shop"].store
    store.update(cid, model="corp/llm-a", effort="high")  # as if chosen while OpenCode was the connection
    scripted(monkeypatch, [("report", {"answer": "답"})])
    entry = question(synced, "?", cid)
    assert entry["error"] is None and entry["effort"] is None and entry["model"] == agent.MODEL


def test_a_test_for_one_model_is_checked_first(synced, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_CATALOG", "variants")
    use_opencode(synced)
    for bad in ({"model": "corp/nope"}, {"model": "a b"}, {"model": 5}):
        reply = post(synced, "/api/settings/test", bad)
        assert (reply.status_code, reply.json()["code"]) == (400, "bad_choice"), bad
    assert post(synced, "/api/settings/test", [1]).status_code == 400
    assert synced.post("/api/settings/test", content="", headers={**POST, "Content-Type": "application/json"}
                       ).status_code == 202  # no body: the saved default, as before
    found = wait_test(synced)
    assert found["result"]["ok"] and found["model"] is None
    assert backends.load_settings()[0]["opencode"] == {"model": None}


def test_a_stopped_answer_is_not_timed_and_keeps_its_queries(copied, gate):
    with client(copied) as c:
        cid = new_chat(c)
        gate.opened = True
        assert question(c, "성공", cid)["error"] is None
        store = c.app.state.hubs["shop"].store
        timings = store.timings.read_bytes()
        gate.opened = False
        assert ask(c, cid, "멈출 질문").status_code == 202
        until(lambda: (r := show(c, cid)["running"]) and r["queries"] and r)
        assert post(c, f"{CHATS}/{cid}/cancel").json() == {"cancelled": True}
        stopped = show(c, cid)["entries"][-1]
        assert (stopped["error"], stopped["queries"], stopped["digest"]) == ("중지했습니다.", ["SELECT 1"], None)
        assert stopped["effort"] is None
        assert store.timings.read_bytes() == timings


def two_questions(c, fake_cli, monkeypatch):
    """One question running (in a hung stand-in) and one waiting behind it. Gives the chats."""
    first, second = new_chat(c), new_chat(c)
    assert ask(c, first, "먼저").status_code == 202
    until(fake_cli.pids, "the fake CLI")
    until(lambda: any(g for g in fake_cli.calls() if g.get("role") == "run"), "its grandchild")
    assert ask(c, second, "나중").status_code == 202
    assert show(c, second)["running"]["started_at"] is None
    return first, second


def served(fake_cli):
    return [c for c in fake_cli.calls() if c.get("argv", [])[:1] == ["serve"]]


@posix_only
def test_stopping_a_running_question_leaves_no_process(copied, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_GRAND", "1")
    with client(copied) as c:
        pass_test(c)
        fake_cli.mode("hang")
        cid = new_chat(c)
        assert ask(c, cid, "느린 질문").status_code == 202
        until(fake_cli.pids, "the fake CLI")
        until(lambda: any(g.get("role") == "run" for g in fake_cli.calls()), "the grandchild of run")
        grand = fake_cli.grandchildren()
        assert len(grand) >= 4 and all(alive(pid) for pid in grand[-2:])  # serve's and run's are alive
        assert post(c, f"{CHATS}/{cid}/cancel").json() == {"cancelled": True}
        assert answered(c, cid)["entries"][-1]["error"] == "중지했습니다."
        assert all(vanished(pid) for pid in [*grand, *fake_cli.pids()])


@posix_only
def test_stopping_a_queued_question_starts_nothing(copied, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_GRAND", "1")
    monkeypatch.setenv("ASKDB_MAX_ASKS", "1")
    with client(copied) as c:
        pass_test(c)
        fake_cli.mode("hang")
        first, second = two_questions(c, fake_cli, monkeypatch)
        servers = len(served(fake_cli))
        assert post(c, f"{CHATS}/{second}/cancel").json() == {"cancelled": True}
        assert answered(c, second)["entries"][-1]["error"] == "중지했습니다."
        assert show(c, first)["running"] is not None
        assert len(served(fake_cli)) == servers and len(fake_cli.grandchildren()) == len(set(fake_cli.grandchildren()))
        assert post(c, f"{CHATS}/{first}/cancel").json() == {"cancelled": True}
        assert answered(c, first)["entries"][-1]["error"] == "중지했습니다."
        assert len(served(fake_cli)) == servers  # the waiting one never started a server
        assert all(vanished(pid) for pid in [*fake_cli.grandchildren(), *fake_cli.pids()])


@posix_only
def test_stopping_all_questions_at_once(copied, fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_GRAND", "1")
    monkeypatch.setenv("ASKDB_MAX_ASKS", "1")
    with client(copied) as c:
        assert post(c, f"{CHATS}/cancel-all").json() == {"cancelled": 0}
        pass_test(c)
        fake_cli.mode("hang")
        first, second = two_questions(c, fake_cli, monkeypatch)
        servers = len(served(fake_cli))
        assert post(c, f"{CHATS}/cancel-all").json() == {"cancelled": 2}
        for cid in (first, second):
            assert show(c, cid)["running"] is None
            assert show(c, cid)["entries"][-1]["error"] == "중지했습니다."
        assert c.get(CHATS).json()["running"] == [] and len(served(fake_cli)) == servers
        remaining = [pid for pid in [*fake_cli.grandchildren(), *fake_cli.pids()] if not vanished(pid)]
        assert not remaining, f"processes still running after cancel-all: {remaining}"
        assert post(c, f"{CHATS}/cancel-all").json() == {"cancelled": 0}
        assert c.post(f"{CHATS}/cancel-all", json={}).status_code == 403  # no Origin
        assert c.get(f"{CHATS}/cancel-all").status_code == 405 or c.get(f"{CHATS}/cancel-all").status_code == 404


def test_without_advanced_features_the_copies_leave_the_sql_out(synced, gate):
    """`sql=0` (고급 기능 표시 off): no SQL in the Markdown, the workbook or either kind of slide deck."""
    gate.opened = True
    cid = new_chat(synced)
    entry = question(synced, "지역별 매출 보여줘", cid)
    sql = entry["sql"].strip()
    assert sql
    base = f"{CHATS}/{cid}/entries/{entry['id']}"
    for path in (f"{CHATS}/{cid}/export.md", f"{CHATS}/{cid}/markdown?turn=1"):
        full, cut = synced.get(path), synced.get(f"{path}{'&' if '?' in path else '?'}sql=0")
        assert sql in full.text and "```sql" not in cut.text and "지역별 매출 보여줘" in cut.text
    for address, has in ((f"{CHATS}/{cid}/export.xlsx", True), (f"{CHATS}/{cid}/export.xlsx?sql=0", False)):
        with zipfile.ZipFile(io.BytesIO(synced.get(address).content)) as z:
            strings = ElementTree.fromstring(z.read("xl/sharedStrings.xml"))
        assert ("SQL" in [e.text for e in strings.iter() if e.tag.endswith("}t")]) is has, address
    titles = lambda query: [s["title"] for s in synced.get(f"{base}/deck?block=auto{query}").json()["slides"]]
    assert "부록: 근거 SQL" in titles("") and "부록: 근거 SQL" not in titles("&sql=0")
    cut = synced.get(f"{base}/deck.pptx?block=auto&sql=0")
    assert len(Presentation(io.BytesIO(cut.content)).slides) == len(titles("&sql=0"))
    # The answer's own slides block includes the sources in its cover notes.
    for query, visible in (("", True), ("&sql=0", False)):
        preview = synced.get(f"{base}/deck?block=0{query}").json()["slides"][0]
        download = synced.get(f"{base}/deck.pptx?block=0{query}")
        cover = Presentation(io.BytesIO(download.content)).slides[0]
        for notes in (preview["notes"], cover.notes_slide.notes_text_frame.text):
            assert "지역별 매출 보여줘" in notes
            assert (sql in notes) is visible


def test_last_sync_detail_through_signed_in_project(synced):
    path = "/api/projects/shop/sync/details"
    result = synced.get(path).json()
    assert result["available"] and result["matched"] > 0
    assert all(row["source"] == "shop" for row in result["rows"])
    assert synced.get(path + "?offset=-1").status_code == 400
    assert synced.get(path + "?state=unexpected").status_code == 400
    assert synced.get(path + "?q=absentFileNameZZZ").json()["matched"] == 0


def test_sync_exclusion_is_persisted_and_reversible(tmp_path):
    data = tmp_path / "docs"
    data.mkdir()
    (data / "memo.md").write_text("example")
    with client(tmp_path / "ws") as c:
        new_project(c, data)
        url = "/api/projects/shop/sync"
        post(c, url)
        wait_idle(c)
        what = {"source": "shop", "path": "memo.md"}
        assert post(c, url + "/exclusion", what).status_code == 400
        assert post(c, url + "/exclusion", {**what, "excluded": True}).status_code == 200
        assert c.get(url + "/details?state=future").json()["rows"][0]["path"] == "memo.md"
        post(c, url)
        wait_idle(c)
        assert c.get(url + "/details").json()["rows"][0]["state"] == "excluded"
        assert post(c, url + "/exclusion", {**what, "excluded": False}).status_code == 200
        assert not c.get(url + "/details?state=future").json()["rows"]
        assert (data / "memo.md").read_text() == "example"
