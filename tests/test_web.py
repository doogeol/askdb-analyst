import asyncio
import contextlib
import difflib
import hashlib
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import pytest
import yaml
from starlette.testclient import TestClient

from askdb import agent, review, sources, web
from askdb.config import OVERRIDES_TEMPLATE, Project
from askdb.db import run_query
from askdb.model import sync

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
    (ws / "link").symlink_to(outside.root)
    with client(ws) as c:
        for name in ("..", "%2e%2e", "a%2Fb", "link", "empty", "missing"):
            assert c.get(f"/api/projects/{name}").status_code == 404, name
        assert c.get("/api/status").json()["projects"] == []
        for name, status in [("..", 400), ("a/b", 400), ("link", 409), ("empty", 409), ("p", 201), ("p", 409)]:
            assert post(c, "/api/projects", {"name": name}).status_code == status, name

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
    many = sql("SELECT * FROM range(600)").json()
    assert len(many["rows"]) == 500 and many["truncated"]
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
        for path in ("sources", "review/joins"):
            data = {"type": "folder", "target": "/tmp", "left": "a.b", "right": "c.d", "status": "reviewed",
                    "sha": "x"}
            assert post(c, f"/api/projects/shop/{path}", data).json()["code"] == "busy"
        assert post(c, "/api/projects/shop/chat", {"question": "?"}).json()["code"] == "busy"
        assert post(c, "/api/projects/shop/sync/cancel").json() == {"cancelled": True}
        found = wait_idle(c)
        assert found["sync"]["cancelled"] and found["sync"]["error"] is None
        assert project.warehouse.read_bytes() == b"old"
        monkeypatch.undo()

        shutil.rmtree(tmp_path / "data")
        assert post(c, "/api/projects/shop/sync").status_code == 202
        assert "모든 소스" in wait_idle(c)["sync"]["error"]
        assert post(c, "/api/projects/shop/sources/shop", method="DELETE").status_code == 200
        assert post(c, "/api/projects/shop/sync").json()["code"] == "no_sources"


def test_sync_waits_for_a_pending_edit(synced):
    hub = synced.app.state.hubs["shop"]
    synced.portal.call(hub.edit.acquire)
    try:
        reply = post(synced, "/api/projects/shop/sync")
        assert (reply.status_code, reply.json()["code"], hub.busy) == (409, "busy", None)
    finally:
        synced.portal.call(hub.edit.release)


def scripted(monkeypatch, *turns):
    """A model that plays `turns`; a turn of None never answers."""
    script = list(turns)

    class Messages:
        async def create(self, **kwargs):
            turn = script.pop(0)
            if turn is None:
                await asyncio.sleep(60)
            blocks = [NS(type="tool_use", id=f"t{i}", name=name, input=args)
                      for i, (name, args) in enumerate(turn)]
            return NS(content=blocks, stop_reason="tool_use", usage=NS(
                input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))

    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)


def test_chat(synced, monkeypatch):
    url, sql = "/api/projects/shop/chat", "SELECT order_id, amount FROM model.shop__orders ORDER BY 1"
    text = "<script>alert(1)</script>"
    scripted(monkeypatch, [("run_sql", {"sql": "SELECT 1"})], [("report", {
        "answer": text, "sql": sql, "chart": {"type": "bar", "title": "t", "x": "order_id", "y": ["amount"]}})])
    assert post(synced, url, {"question": " "}).status_code == 400
    assert post(synced, url, {"question": "매출?"}).status_code == 202
    [entry] = wait_idle(synced, url)["entries"]
    assert entry["error"] is None and entry["text"] == text and entry["sql"] == sql
    assert entry["result"]["rows"] and entry["chart"]["series"] and entry["queries"] == ["SELECT 1"]

    hub = synced.app.state.hubs["shop"]
    assert post(synced, url, method="DELETE").status_code == 200 and hub.history == []
    scripted(monkeypatch, [("run_sql", {"sql": "SELECT 2"})], None, [("report", {"answer": "다음"})])
    assert post(synced, url, {"question": "느린 질문"}).status_code == 202
    for _ in range(600):
        running = synced.get(url).json()["running"]
        if running["queries"]:
            break
        time.sleep(0.1)
    assert post(synced, url, method="DELETE").status_code == 409
    assert post(synced, url + "/cancel").json() == {"cancelled": True}
    [entry] = wait_idle(synced, url)["entries"]
    assert entry["error"] == "중지했습니다." and entry["queries"] == ["SELECT 2"] and hub.history == []
    assert post(synced, url, {"question": "다음 질문"}).status_code == 202
    assert wait_idle(synced, url)["entries"][-1]["text"] == "다음"
    assert len(hub.history) == 2


def test_model_failure_is_described(synced, monkeypatch):
    url = "/api/projects/shop/chat"
    scripted(monkeypatch)  # an empty script: the model call raises IndexError
    assert post(synced, url, {"question": "?"}).status_code == 202
    assert wait_idle(synced, url)["entries"][-1]["error"].startswith("IndexError")


def test_chat_needs_credentials_but_sql_does_not(synced, monkeypatch):
    for key in list(os.environ):
        if key.startswith("ANTHROPIC_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(synced.workspace))  # no stored login either
    reply = post(synced, "/api/projects/shop/chat", {"question": "?"})
    assert (reply.status_code, reply.json()["code"]) == (409, "no_credentials")
    assert post(synced, "/api/projects/shop/sql", {"sql": "SELECT 1"}).status_code == 200


def test_static_files_cannot_inject_markup():
    read = {name: (web.STATIC / name).read_text(encoding="utf-8")
            for name in ("index.html", "app.css", "app.js", "chart.js")}
    for name in ("app.js", "chart.js"):
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                       "new Function", 'setAttribute("style"', ".cssText", "sessionStorage"):
            assert banned not in read[name], (name, banned)
    script = read["app.js"]
    assert set(re.findall(r"localStorage\.\w+\(([^,)]*)", script)) == {"MODE_KEY"}
    assert script.count("localStorage") == len(re.findall(r"localStorage\.\w+\(MODE_KEY", script))
    assert 'const MODE_KEY = "askdb.mode";' in script
    page = read["index.html"]
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", page))
    assert not re.search(r"style=|<style|https?://", page)
    assert "@import" not in read["app.css"] and "url(http" not in read["app.css"]
