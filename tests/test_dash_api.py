"""The dashboard routes (design-dashboard-tree §2): tree, sha, refresh, exports, AI proposal, backup."""
import asyncio
import io
import json
import re
import zipfile

import duckdb
import pytest

from askdb import backends, backup, basis, dash_fs, dashboard
from askdb.config import Project
from test_board import SQL, answer, seed
from test_web import POST, client, post
from test_wiki import CHOICE, READY

BASE = "/api/projects/shop"
DASH = BASE + "/dash"


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    con = duckdb.connect(str(p.warehouse))
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('n', 2), ('s', 4)) t(region, amount)")
    con.close()
    basis.mark_data_time(p)
    return p


def new(c, title="주간 매출", folder="", template="blank"):
    made = post(c, DASH + "/new", {"title": title, "folder": folder, "template": template})
    assert made.status_code == 201, made.text
    return made.json()


def show(c, bid):
    return c.get(f"{DASH}/b/{bid}").json()


def test_the_tree_over_http(project):
    with client(project.root.parent) as c:
        assert c.get(DASH).json()["dashboards"] == [] and c.get(DASH).json()["max"] == 200
        a = new(c, "하나", "영업/북부")
        assert post(c, DASH + "/folders", {"parent": "영업", "name": "남부"}).json() == {"path": "영업/남부"}
        listed = c.get(DASH).json()
        assert [f["path"] for f in listed["folders"]] == ["영업", "영업/남부", "영업/북부"]
        assert listed["dashboards"][0]["path"] == "영업/북부/하나.dash.json"
        done = post(c, DASH + "/rename", {"type": "dashboard", "id": a["id"], "title": "둘", "sha": a["sha"]})
        assert done.status_code == 200 and done.json()["path"] == "영업/북부/둘.dash.json"
        stale = post(c, DASH + "/rename", {"type": "dashboard", "id": a["id"], "title": "셋", "sha": a["sha"]})
        assert stale.status_code == 409 and stale.json()["code"] == "changed" and stale.json()["server"]["title"] == "둘"
        assert post(c, DASH + "/rename", {"type": "dashboard", "id": a["id"], "title": "셋"}).status_code == 400  # sha needed
        moved = post(c, DASH + "/move", {"type": "dashboard", "id": a["id"], "to": "영업/남부", "sha": done.json()["sha"]})
        assert moved.json()["path"] == "영업/남부/둘.dash.json"
        assert post(c, DASH + "/move", {"type": "folder", "path": "영업", "to": "영업/남부"}).status_code == 409
        twin = post(c, DASH + "/duplicate", {"id": a["id"]})
        assert twin.status_code == 201 and twin.json()["id"] != a["id"]
        dry = post(c, DASH + "/delete", {"type": "folder", "path": "영업", "dry": True}).json()
        assert dry == {"dashboards": 2, "cards": 0}
        gone = post(c, DASH + "/delete", {"type": "dashboard", "id": a["id"], "sha": moved.json()["sha"]}).json()["trash"]
        assert c.get(DASH + "/trash").json()["items"][0]["id"] == gone and c.get(DASH).json()["trash"] == 1
        back = post(c, f"{DASH}/trash/{gone}/restore").json()
        assert back["id"] == a["id"] and back["path"] == "영업/남부/둘.dash.json"
        assert post(c, DASH + "/delete", {"type": "folder", "path": "영업"}).status_code == 200
        assert post(c, DASH + "/trash", method="DELETE").status_code == 200 and c.get(DASH).json()["trash"] == 0
        assert c.get(DASH + "/b/b0000000000").status_code == 404 and c.get(DASH + "/b/..%2Fx").status_code == 404
        for name in ("../x", "CON", ".a"):
            assert post(c, DASH + "/folders", {"parent": "", "name": name}).status_code == 400
        assert post(c, DASH + "/new", {"title": "x", "folder": "../..", "template": "blank"}).status_code in (400, 404)
        assert post(c, DASH + "/new", {"title": "x", "template": "nope"}).status_code == 400


def test_the_page_has_no_sql_and_no_route_takes_it(project):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        a = new(c)
        made = post(c, f"{DASH}/b/{a['id']}/cards", {"chat": cid, "entry": eid, "view": "chart", "sql": "SELECT 1"})
        assert made.status_code == 201
        card = made.json()["id"]
        assert dash_fs.cards_of(project, a["id"])[0]["sql"] == SQL  # from the stored answer, not from the request
        assert post(c, f"{DASH}/b/{a['id']}/cards", {"chat": cid, "entry": "nope", "view": "table"}).status_code == 404
        page = show(c, a["id"])
        assert "sql" not in json.dumps(page) and "SELECT" not in json.dumps(page) and page["cards"][0]["id"] == card
        # a private key in an op is dropped, and an op that names SQL does not exist
        bad = post(c, f"{DASH}/b/{a['id']}", {"sha": page["sha"], "ops": [{"op": "sql", "sql": "SELECT 1"}]}, method="PATCH")
        assert bad.status_code == 400
        slot = post(c, f"{DASH}/b/{a['id']}", {"sha": page["sha"], "ops": [{"op": "slot", "want": "table"}]}, method="PATCH").json()
        sid = slot["dashboard"]["cards"][-1]["id"]
        forged = post(c, f"{DASH}/b/{a['id']}", {"sha": slot["sha"], "ops": [
            {"op": "fill", "id": sid, "chat": cid, "entry": "nope", "view": "table", "_entry": answer(sql="SELECT 2")}]},
            method="PATCH")
        assert forged.status_code == 404
        filled = post(c, f"{DASH}/b/{a['id']}", {"sha": slot["sha"], "ops": [
            {"op": "fill", "id": sid, "chat": cid, "entry": eid, "view": "table", "sql": "SELECT 3"}]}, method="PATCH")
        assert filled.status_code == 200 and "SELECT" not in filled.text
        assert [x["sql"] for x in dash_fs.cards_of(project, a["id"])] == [SQL, SQL]
        stale = post(c, f"{DASH}/b/{a['id']}", {"sha": page["sha"], "ops": [{"op": "note", "note": "x"}]}, method="PATCH")
        assert stale.status_code == 409 and stale.json()["server"]["sha"] == filled.json()["sha"]


def test_refresh_computes_only_stale_cards_and_one_failure_spares_the_rest(project, monkeypatch):
    cid, eid = seed(project, answer())
    ran = []
    real = dashboard.compute
    monkeypatch.setattr(dashboard, "compute", lambda p, card: (ran.append(card["id"]), real(p, card))[1])
    with client(project.root.parent) as c:
        a = new(c)
        ids = [post(c, f"{DASH}/b/{a['id']}/cards", {"chat": cid, "entry": eid, "view": v}).json()["id"]
               for v in ("table", "chart")]
        found = post(c, f"{DASH}/b/{a['id']}/refresh").json()
        assert found["busy"] is False and [x["state"] for x in found["cards"]] == ["ok", "ok"] and ran == ids
        post(c, f"{DASH}/b/{a['id']}/refresh")
        assert ran == ids  # nothing was stale
        post(c, f"{DASH}/b/{a['id']}/refresh", {"force": True, "card": ids[0]})
        assert ran == [*ids, ids[0]]
        con = duckdb.connect(str(project.warehouse))  # the warehouse changes: every cached card is stale
        con.execute("INSERT INTO sales VALUES ('e', 9)")
        con.close()
        card = dash_fs.find(project, a["id"])["_doc"]["cards"][0]
        doc = dash_fs.find(project, a["id"])["_doc"]
        assert show(c, a["id"])["cards"][0]["state"] == "pending"
        # a card whose SQL no longer fits the data fails alone
        file = dash_fs.find(project, a["id"])["_file"]
        doc["cards"][0]["sql"] = "SELECT nothing FROM nowhere"
        dash_fs.write_entry(file, doc)
        ran.clear()
        found = post(c, f"{DASH}/b/{a['id']}/refresh").json()
        assert [x["state"] for x in found["cards"]] == ["error", "ok"] and found["cards"][0]["message"] == dashboard.FAILED
        assert "nowhere" not in json.dumps(found) and ran == ids
        c.get(BASE)
        c.app.state.hubs["shop"].sync["running"] = True  # a sync builds beside it: the cards read the warehouse of before
        again = post(c, f"{DASH}/b/{a['id']}/refresh", {"force": True}).json()
        assert again["busy"] is False and [x["state"] for x in again["cards"]] == ["error", "ok"] and ran == [*ids, *ids]
        hub = c.app.state.hubs["shop"]
        ran.clear()
        monkeypatch.setattr(dashboard, "compute", lambda p, card: (ran.append(card["id"]), hub.sync.update(swapping=True))[0])
        # the new warehouse is being swapped in after the first card: the rest waits for the next call
        assert post(c, f"{DASH}/b/{a['id']}/refresh", {"force": True}).json()["busy"] is True and ran == ids[:1]
        hub.sync.pop("swapping")
        c.app.state.hubs["shop"].sync["running"] = False


def test_the_old_board_routes_close_after_the_move(project):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        assert post(c, BASE + "/board/cards", {"chat": cid, "entry": eid, "view": "table"}).status_code == 201
        found = c.get(DASH).json()  # the first request moves it
        assert [d["title"] for d in found["dashboards"]] == ["대시보드"] and found["dashboards"][0]["cards"] == 1
        for call in (c.get(BASE + "/board"), post(c, BASE + "/board/refresh"), c.get(BASE + "/board/export.xlsx")):
            assert call.status_code == 410 and call.json()["code"] == "moved"
        assert c.get(DASH).json()["notice"] is None


def test_a_damaged_old_board_is_shown_as_a_notice(project):
    (project.root / "boards").mkdir()
    (project.root / "boards" / "dashboard.json").write_text("{", encoding="utf-8")
    with client(project.root.parent) as c:
        found = c.get(DASH).json()
        assert found["dashboards"] == [] and "dashboard.json" in found["notice"]
        assert c.get(BASE + "/board").status_code == 409
    assert (project.root / "boards" / "dashboard.json").read_text(encoding="utf-8") == "{"


def test_exports_hold_no_sql_and_no_app_script(project):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        a = new(c, template="weekly")
        post(c, f"{DASH}/b/{a['id']}/cards", {"chat": cid, "entry": eid, "view": "chart"})
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 10
        up = c.post(DASH + "/assets", content=png, headers={**POST, "Content-Type": "application/octet-stream"})
        assert up.status_code == 201
        name = up.json()["asset"]
        got = c.get(f"{DASH}/assets/{name}")
        assert got.content == png and got.headers["content-type"] == "image/png" and got.headers["x-content-type-options"] == "nosniff"
        page = show(c, a["id"])
        post(c, f"{DASH}/b/{a['id']}", {"sha": page["sha"], "ops": [{"op": "image", "asset": name, "alt": "로고"},
                                                                     {"op": "link", "title": "회사", "url": "https://example.com/x"}]}, method="PATCH")
        html = c.get(f"{DASH}/b/{a['id']}/export.html")
        assert html.status_code == 200 and "attachment" in html.headers["content-disposition"]
        text = html.text
        assert "SELECT" not in text and "example.com" not in text and "data:image/png;base64," in text
        assert "빈 칸" not in text and "주간 매출 · " in text  # text cards are in, slots are not
        for kind in ("xlsx", "pptx"):
            got = c.get(f"{DASH}/b/{a['id']}/export.{kind}")
            assert got.status_code == 200
            assert b"SELECT" not in zipfile.ZipFile(io.BytesIO(got.content)).read("xl/sharedStrings.xml" if kind == "xlsx" else "ppt/slides/slide1.xml")
        assert c.get(f"{DASH}/b/{a['id']}/export.csv").status_code == 404
        assert c.get(f"{DASH}/assets/..%2Fx.png").status_code == 404
        assert c.get(f"{DASH}/assets/{'0' * 20}.html").status_code == 404


def test_drafts_over_http(project):
    with client(project.root.parent) as c:
        a = new(c)
        assert c.get(f"{DASH}/b/{a['id']}/draft").status_code == 404
        saved = post(c, f"{DASH}/b/{a['id']}/draft", {"sha": a["sha"], "ops": [{"op": "note", "note": "n"}]}, method="PUT")
        assert saved.status_code == 200 and show(c, a["id"])["draft"] is True
        found = c.get(f"{DASH}/b/{a['id']}/draft").json()
        assert found["ops"] == [{"op": "note", "note": "n"}] and found["stale"] is False
        refused = post(c, DASH + "/rename", {"type": "dashboard", "id": a["id"], "title": "x", "sha": a["sha"]})
        assert refused.status_code == 409 and refused.json()["code"] == "draft"
        assert post(c, f"{DASH}/b/{a['id']}/draft", method="DELETE").status_code == 200
        assert show(c, a["id"])["draft"] is False


def test_backup_and_export_hold_the_dashboards_and_scoped_copies_do_not_touch_them(project):
    with client(project.root.parent) as c:
        a = new(c, "백업", "폴더")
    kept = [m[0] for m in backup._members(project, False)]
    assert "dashboards/폴더/백업.dash.json" in kept
    assert "dashboards/폴더/백업.dash.json" in [m[0] for m in backup._members(project, False, {"dashboards"})]
    assert "dashboards/폴더/백업.dash.json" not in [m[0] for m in backup._members(project, False, {"wiki"})]
    assert "dashboards" in backup.EXPORT_OPTIONS
    (project.root / "scoped").mkdir()
    (project.root / "scoped" / "x.duckdb").write_bytes(b"copy")  # a narrowed copy of the warehouse stays outside
    before = (project.root / "dashboards" / "폴더" / "백업.dash.json").read_bytes()
    assert (project.root / "dashboards" / "폴더" / "백업.dash.json").read_bytes() == before
    assert not any(m[0].startswith("scoped/") for m in backup._members(project, False))


# --- AI ---------------------------------------------------------------------------------------------

REPLY = json.dumps({"title": "매출 현황", "cards": [
    {"kind": "query", "title": "지역별", "view": "table", "sql": SQL, "why": "지역별 합계"},
    {"kind": "query", "title": "삭제", "view": "table", "sql": "DELETE FROM sales", "why": "x"},
    {"kind": "query", "title": "둘", "view": "table", "sql": "SELECT 1; SELECT 2", "why": "x"},
    {"kind": "query", "title": "차트", "view": "chart", "sql": SQL, "chart": {"type": "bar", "x": "region", "y": ["total"]}},
    {"kind": "query", "title": "총", "view": "number", "sql": "SELECT sum(amount) AS total FROM sales", "column": "total"},
    {"kind": "text", "text": "메모입니다"}, {"kind": "slot", "want": "table", "hint": "표"},
    {"kind": "query", "title": "차트 없음", "view": "chart", "sql": SQL}], "extra": "ignored"}, ensure_ascii=False)


@pytest.fixture
def model(monkeypatch):
    calls = []

    async def complete(choice, prompt, root, max_tokens=4000, loose=False):
        calls.append(prompt)
        return REPLY

    monkeypatch.setattr(backends, "complete", complete)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    return calls


def test_a_proposal_writes_nothing_until_it_is_created(project, model):
    with client(project.root.parent) as c:
        found = post(c, DASH + "/ai/propose", {"ask": "매출을 보는 대시보드", "folder": "영업"})
        assert found.status_code == 200, found.text
        proposal = found.json()
        assert len(model) == 1 and "매출을 보는 대시보드" in model[0] and "sales" in model[0]  # table names are given
        assert [x["title"] for x in proposal["cards"]] == ["지역별", "차트", "총", "카드 6", "카드 7"]
        assert len(proposal["dropped"]) == 3 and any("읽기 전용" in line for line in proposal["dropped"])
        assert proposal["cards"][0]["sql"] == SQL  # for reading in the review
        assert not (project.root / "dashboards").exists()  # nothing was made
        assert c.get(DASH).json()["dashboards"] == []
        bad = post(c, DASH + "/ai/create", {"proposal": proposal["proposal"], "keep": [99]})
        assert bad.status_code == 400 and not (project.root / "dashboards").exists()
        assert post(c, DASH + "/ai/create", {"proposal": "0" * 16, "keep": [0]}).status_code == 404
        made = post(c, DASH + "/ai/create", {"proposal": proposal["proposal"], "keep": [0, 2, 3],
                                             "titles": {"0": "내 이름"}, "title": "만든 것"})
        assert made.status_code == 201, made.text
        doc = dash_fs.find(project, made.json()["id"])["_doc"]
        assert doc["title"] == "만든 것" and [c["type"] for c in doc["cards"]] == ["query", "query", "text"]
        assert doc["cards"][0]["title"] == "내 이름" and doc["cards"][0]["sql"] == SQL
        assert made.json()["path"] == "영업/만든 것.dash.json"
        page = show(c, made.json()["id"])
        assert "SELECT" not in json.dumps(page)


def test_the_proposal_needs_a_model_and_a_readable_reply(project, monkeypatch, model):
    with client(project.root.parent) as c:
        for reply in ("그냥 글", "{}", json.dumps({"cards": [{"kind": "query", "view": "table", "sql": "DROP TABLE sales"}]})):
            async def complete(choice, prompt, root, max_tokens=4000, loose=False, reply=reply):
                return reply
            monkeypatch.setattr(backends, "complete", complete)
            assert post(c, DASH + "/ai/propose", {"ask": "x"}).status_code == 422
        monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, {**READY, "ready": False, "reason": "연결 안 됨"}))
        assert post(c, DASH + "/ai/propose", {"ask": "x"}).json()["code"] == "ai_not_ready"
        assert not (project.root / "dashboards").exists()


def patch(c, bid, sha, ops):
    return post(c, f"{DASH}/b/{bid}", {"sha": sha, "ops": ops}, method="PATCH")


def test_patch_answers_made_and_a_new_card_is_placed_in_two_steps(project):
    with client(project.root.parent) as c:
        a = new(c)
        first = patch(c, a["id"], a["sha"], [{"op": "note", "note": "n"}, {"op": "text", "text": "하나", "w": 6, "h": 2},
                                              {"op": "text", "text": "둘", "w": 6, "h": 2}])
        assert first.status_code == 200
        got = first.json()
        assert [m["op"] for m in got["made"]] == [1, 2] and {m["id"] for m in got["made"]} == {x["id"] for x in got["dashboard"]["cards"]}
        grid = got["dashboard"]["layout"]
        assert grid["cols"] == 12 and grid["row"] == 40 and grid["gap"] == 16 and grid["compact"] is True
        assert [grid["items"][x["id"]] for x in got["dashboard"]["cards"]] == [[0, 0, 6, 4], [6, 0, 6, 4]]
        # one request cannot place a card it makes: the ids are not known before
        one, two = [m["id"] for m in got["made"]]
        refused = patch(c, a["id"], got["sha"], [{"op": "text", "text": "셋"}, {"op": "layout", "items": grid["items"]}])
        assert refused.status_code == 409 and refused.json()["code"] == "changed"
        # step one makes the card, step two places it with the id the first answered
        made = patch(c, a["id"], got["sha"], [{"op": "text", "text": "셋", "w": 12, "h": 1}]).json()
        new_id = made["made"][0]["id"]
        items = {**made["dashboard"]["layout"]["items"], new_id: [0, 8, 6, 2], one: [0, 0, 6, 4], two: [6, 0, 6, 4]}
        placed = patch(c, a["id"], made["sha"], [{"op": "layout", "items": items, "compact": False}])
        assert placed.status_code == 200 and placed.json()["made"] == []
        shown = show(c, a["id"])
        assert shown["layout"]["items"] == {one: [0, 0, 6, 4], two: [6, 0, 6, 4], new_id: [0, 8, 6, 2]}
        assert shown["layout"]["compact"] is False and [x["id"] for x in shown["cards"]] == [one, two, new_id]
        bad = patch(c, a["id"], shown["sha"], [{"op": "layout", "items": {**items, one: [0, 0, 6, 1]}}])
        assert bad.status_code == 400 and bad.json()["code"] == "bad_request"
        assert show(c, a["id"])["sha"] == shown["sha"]


def test_a_draft_may_hold_a_layout_op_with_temporary_ids(project):
    with client(project.root.parent) as c:
        a = new(c)
        ops = [{"op": "text", "text": "새", "tmp": "t1"}, {"op": "layout", "items": {"t1": [0, 0, 6, 2]}, "compact": True}]
        assert post(c, f"{DASH}/b/{a['id']}/draft", {"sha": a["sha"], "ops": ops}, method="PUT").status_code == 200
        assert c.get(f"{DASH}/b/{a['id']}/draft").json()["ops"] == ops


def test_the_exported_page_places_each_section_and_leaves_a_slot_empty(project):
    with client(project.root.parent) as c:
        a = new(c, template="weekly")
        page = show(c, a["id"])
        html = c.get(f"{DASH}/b/{a['id']}/export.html")
        assert html.status_code == 200
        text = html.text
        shown = [x for x in page["cards"] if x["type"] != "slot"]
        sections = re.findall(r'<section class="(dg-\d+)">', text)
        assert sections == [f"dg-{n}" for n in range(len(shown))] and len(shown) < len(page["cards"])
        for number, card in enumerate(shown):
            x, y, w, h = page["layout"]["items"][card["id"]]
            assert f".dg-{number}{{grid-column:{x + 1}/span {w};grid-row:{y + 1}/span {h}}}" in text
        assert text.count('<div class="dg">') == 1 and " style=" not in text.split("<body>")[1]
        assert "@media (max-width:699px)" in text and "@media print" in text


def test_delete_many_runs_every_delete_once_and_reports_each(project):
    with client(project.root.parent) as c:
        a, b = new(c, "하나", "영업"), new(c, "둘", "영업/북부")
        d, e = new(c, "셋"), new(c, "넷")
        items = [{"type": "folder", "path": "영업"}, {"type": "dashboard", "id": b["id"]},  # inside the folder
                 {"type": "dashboard", "id": d["id"]},  # no sha: nothing compared
                 {"type": "dashboard", "id": "b0000000000"}, {"type": "folder", "path": "없는"},
                 {"type": "dashboard", "id": e["id"], "sha": "0" * 64}]
        done = post(c, DASH + "/delete-many", {"items": items})
        assert done.status_code == 200, done.text
        got = done.json()
        assert [(r["type"], r["path"]) for r in got["removed"]] == [("folder", "영업"), ("dashboard", d["path"])]
        assert all(r["trash"] for r in got["removed"]) and got["removed"][1]["id"] == d["id"]
        failed = {(f["type"], f.get("id") or f.get("path")): f["code"] for f in got["failed"]}
        assert failed == {("dashboard", "b0000000000"): "not_found", ("folder", "없는"): "not_found",
                          ("dashboard", e["id"]): "changed"}
        assert [x["id"] for x in c.get(DASH).json()["dashboards"]] == [e["id"]]
        back = post(c, f"{DASH}/trash/{got['removed'][0]['trash']}/restore")
        assert back.status_code == 200
        assert {x["id"] for x in c.get(DASH).json()["dashboards"]} == {a["id"], b["id"], e["id"]}
        assert post(c, DASH + "/delete-many", {"items": []}).status_code == 400
        assert post(c, DASH + "/delete-many", {"items": [{"type": "dashboard", "id": "x"}] * 501}).status_code == 400


def test_selected_numeric_column_survives_all_three_pin_routes(project):
    entry = answer(sql="SELECT 1 AS 건수,508 AS 매출", chart=False,
                   result={"columns": ["건수", "매출"], "rows": [[1, 508]], "truncated": False})
    cid, eid = seed(project, entry)
    with client(project.root.parent) as c:
        made = new(c, template="metrics")
        url = f"{DASH}/b/{made['id']}"
        slot = next(card for card in show(c, made["id"])["cards"] if card.get("want") == "number")
        obj = {"chat": cid, "entry": eid, "view": "number", "column_index": 1}
        assert post(c, url, {"sha": made["sha"], "ops": [{"op": "fill", "id": slot["id"], **obj}]},
                    method="PATCH").status_code == 200
        assert post(c, url + "/cards", obj).status_code == 201
        assert post(c, url + "/objects", {"chat": cid, "entry": eid, "keep": True,
                    "objects": [{"kind": "answer", "view": "number", "column_index": 1}]}).status_code == 201
        page = post(c, url + "/refresh").json()
        values = [card["number"]["value"] for card in page["cards"] if card.get("view") == "number"]
        assert values == [508, 508, 508]
        assert page["cards"][-1]["snapshot"]["column_index"] == 1
