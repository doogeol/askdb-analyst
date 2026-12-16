"""Each object of an answer on a dashboard (docs/dash-contract.md "Objects of an answer"): what a card keeps is read
from the stored entry, masked and capped; SQL objects stay query cards; a snapshot goes in only with consent."""
import json

import duckdb
import pytest

from askdb import basis, dash_fs, dash_objects, dashboard
from askdb.config import Project
from test_board import SQL, answer, seed
from test_web import client, post

BASE = "/api/projects/shop"
DASH = BASE + "/dash"
KEY = "sk-" + "a" * 30
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
TEXT = ("앞말\n\n| 이름 | password | 값 |\n|---|---|---:|\n| 가 | p1 | 1 |\n| 나 | p2 | 2 |\n\n"
        "> | 인용 | 표 |\n> |---|---|\n> | x | y |\n\n"
        f"```sql\nSELECT 1 -- {KEY}\n```\n\n```diagram\n[A] -> [B]\n```\n\n```svg\n{SVG}\n```\n\n"
        "```html\n<!doctype html><html><body><p>앱</p></body></html>\n```\n")


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    con = duckdb.connect(str(p.warehouse))
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('n', 2), ('s', 4)) t(region, amount)")
    con.close()
    basis.mark_data_time(p)
    return p


def full_entry(**more):
    shows = [{"guessed": False, "items": [{"kind": "link", "url": "https://x"}, {"kind": "image", "source": "docs", "path": "a.png"}]}]
    return answer(text=TEXT, svgs=[0], shows=shows, at="2026-12-01T10:00:00", **more)


def new(c, title="객체"):
    made = post(c, DASH + "/new", {"title": title, "folder": "", "template": "blank"})
    assert made.status_code == 201, made.text
    return made.json()


def pin(c, bid, cid, eid, objects, **more):
    return post(c, f"{DASH}/b/{bid}/objects", {"chat": cid, "entry": eid, "objects": objects, **more})


def stored(project, bid):
    return dash_fs.find(project, bid)["_doc"]


def test_fnv_is_the_pages_function():
    assert dash_objects.fnv("") == "811c9dc5" and dash_objects.fnv("a") == "e40c292c"
    assert dash_objects.fnv("한글") == dash_objects.fnv("한글") and len(dash_objects.fnv("😀")) == 8


def test_sql_objects_are_query_cards_with_the_stored_sql(project):
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        made = pin(c, a["id"], cid, eid, [{"kind": "table", "sql": "DROP TABLE x"}, {"kind": "chart"}], sql="SELECT 2")
        assert made.status_code == 201, made.text
        assert [x["object"] for x in made.json()["cards"]] == ["table", "chart"]
        cards = stored(project, a["id"])["cards"]
        assert [c_["sql"] for c_ in cards] == [SQL, SQL] and [c_["view"] for c_ in cards] == ["table", "chart"]
        assert cards[0]["from"] == {"chat": cid, "entry": eid, "object": "table"}
        assert cards[0]["as_of"] == "2026-12-01T10:00:00" and "snapshot" not in cards[0]  # no data without consent
        page = c.get(f"{DASH}/b/{a['id']}").text
        assert "sql" not in json.loads(page)["cards"][0] and SQL not in page
        assert pin(c, a["id"], cid, eid, [{"kind": "number"}]).status_code == 400  # two rows: not one number
        assert pin(c, a["id"], cid, "nope", [{"kind": "table"}]).status_code == 404


def test_a_kept_snapshot_is_masked_and_capped(project):
    rows = [[f"r{i}", "x" * 1000, i] for i in range(500)]
    entry = answer(result={"columns": ["name", "password", "n"], "rows": rows, "truncated": False}, chart=False)
    cid, eid = seed(project, entry)
    with client(project.root.parent) as c:
        a = new(c)
        assert pin(c, a["id"], cid, eid, [{"kind": "table"}], keep=True).status_code == 201
        kept = stored(project, a["id"])["cards"][0]["snapshot"]
        assert kept["columns"] == ["name", "password", "n"] and kept["truncated"] is True
        assert 0 < len(kept["rows"]) <= dash_objects.MAX_ROWS
        assert all(row[1] == dash_objects.HIDDEN for row in kept["rows"])  # a sensitive column stays hidden
        assert len(json.dumps(kept["rows"], ensure_ascii=False).encode()) <= dash_objects.MAX_BYTES + 2000
        shown = c.get(f"{DASH}/b/{a['id']}").json()["cards"][0]
        assert shown["snapshot"]["rows"][0][0] == "r0" and shown["state"] == "pending"
        cell = dash_objects.snapshot(["memo"], [["y" * 5000]])["rows"][0][0]
        assert len(cell) == dash_objects.MAX_CELL


def test_text_objects_are_static_cards_from_the_entry(project):
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        objects = [{"kind": "mdtable", "n": 0}, {"kind": "mdtable", "n": 1},
                   {"kind": "code", "text": f"SELECT 1 -- {KEY}"}, {"kind": "diagram", "text": "[A] -> [B]"},
                   {"kind": "svg", "n": 0}, {"kind": "html", "n": 0}]
        made = pin(c, a["id"], cid, eid, objects)
        assert made.status_code == 201, made.text
        keys = [x["object"] for x in made.json()["cards"]]
        assert keys[:2] == ["mdtable:0", "mdtable:1"] and keys[2] == "code:" + dash_objects.fnv(f"SELECT 1 -- {KEY}")
        table, quoted, code, diagram, picture, app = stored(project, a["id"])["cards"]
        assert table["type"] == "snap" and table["columns"] == ["이름", "password", "값"]
        assert table["rows"] == [["가", dash_objects.HIDDEN, "1"], ["나", dash_objects.HIDDEN, "2"]]
        assert quoted["rows"] == [["x", "y"]]
        assert code["type"] == "text" and code["text"].startswith("```sql\n") and KEY not in code["text"]
        assert diagram["type"] == "diagram" and diagram["source"] == "[A] -> [B]" and diagram["lang"] == "diagram"
        assert diagram["title"] == "다이어그램 · 지역별 매출은?" and table["title"] == "표 · 지역별 매출은?"
        assert picture["type"] == "svg" and picture["source"] == SVG
        assert app["type"] == "app" and dash_fs.asset_file(project, app["current"])
        assert [v["asset"] for v in app["versions"]] == [app["current"]] and app["versions"][0]["by"] == "chat"
        raw = dash_fs.find(project, a["id"])["_raw"].decode()
        assert KEY not in raw and "sql" not in json.dumps(table)


def test_objects_that_are_not_in_the_answer_are_refused(project):
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        for obj in ({"kind": "mdtable", "n": 7}, {"kind": "code", "text": "SELECT 99"}, {"kind": "diagram", "text": "SELECT 1"},
                    {"kind": "svg", "n": 3}, {"kind": "html", "n": 4}, {"kind": "image", "n": 2, "asset": "0" * 20 + ".png"}):
            assert pin(c, a["id"], cid, eid, [obj]).status_code == 404, obj
        assert pin(c, a["id"], cid, eid, [{"kind": "nope"}]).status_code == 400
        assert pin(c, a["id"], cid, eid, []).status_code == 400
        # one bad object: nothing is written
        assert pin(c, a["id"], cid, eid, [{"kind": "table"}, {"kind": "mdtable", "n": 9}]).status_code == 404
        assert stored(project, a["id"])["cards"] == []


def test_an_unsafe_svg_is_never_kept(project):
    bad = '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    cid, eid = seed(project, answer(text=f"```svg\n{bad}\n```", svgs=[0]))
    with client(project.root.parent) as c:
        a = new(c)
        assert pin(c, a["id"], cid, eid, [{"kind": "svg", "n": 0}]).status_code == 404


def test_the_svg_card_is_drawn_in_the_strict_preview(project):
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        card = pin(c, a["id"], cid, eid, [{"kind": "svg", "n": 0}]).json()["cards"][0]["id"]
        got = c.get(f"{DASH}/b/{a['id']}/cards/{card}/svg")
        assert got.status_code == 200 and "<rect" in got.text
        assert "sandbox" in got.headers["content-security-policy"] and "script-src" not in got.headers["content-security-policy"]
        assert c.get(f"{DASH}/b/{a['id']}/cards/d0000000000/svg").status_code == 404


def test_a_picture_needs_the_uploaded_asset(project):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        asset = dash_fs.put_asset(project, png)
        assert pin(c, a["id"], cid, eid, [{"kind": "image", "n": 0, "asset": "f" * 20 + ".png"}]).status_code == 404
        made = pin(c, a["id"], cid, eid, [{"kind": "image", "n": 0, "asset": asset}])
        assert made.status_code == 201 and made.json()["cards"][0]["object"] == "image:0"
        card = stored(project, a["id"])["cards"][0]
        assert card["type"] == "image" and card["asset"] == asset and card["alt"] == "docs/a.png"


def test_a_chart_that_cannot_be_remade_needs_consent(project):
    entry = answer()
    entry["chart"]["x"] = ["다른", "값"]  # no column holds these x values: no live chart
    cid, eid = seed(project, entry)
    with client(project.root.parent) as c:
        a = new(c)
        refused = pin(c, a["id"], cid, eid, [{"kind": "chart"}])
        assert refused.status_code == 409 and refused.json()["code"] == "needs_keep"
        assert pin(c, a["id"], cid, eid, [{"kind": "chart"}], keep=True).status_code == 201
        card = stored(project, a["id"])["cards"][0]
        assert card["type"] == "snap" and card["view"] == "chart" and "sql" not in card and card["chart"]["x"] == ["다른", "값"]
        out = c.get(f"{DASH}/b/{a['id']}/export.html")
        assert out.status_code == 200 and 'class="fx-chart-svg"' in out.text and "다른" in out.text


def test_a_text_answer_is_a_text_card_and_a_sql_answer_a_query(project):
    cid, eid = seed(project, {"id": "t1", "question": "설명", "text": f"설명입니다 {KEY}", "error": None})
    cid2, eid2 = seed(project, answer())
    with client(project.root.parent) as c:
        a = new(c)
        assert pin(c, a["id"], cid, eid, [{"kind": "answer"}]).status_code == 201
        assert pin(c, a["id"], cid2, eid2, [{"kind": "answer", "view": "table"}]).status_code == 201
        text, query = stored(project, a["id"])["cards"]
        assert text["type"] == "text" and KEY not in text["text"] and text["from"]["object"] == "answer"
        assert query["type"] == "query" and query["view"] == "table" and query["sql"] == SQL


def test_repin_replaces_the_card_in_place(project):
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        first = pin(c, a["id"], cid, eid, [{"kind": "table"}, {"kind": "mdtable", "n": 0}]).json()
        old = first["cards"][1]["id"]
        sha = first["sha"]
        bad = pin(c, a["id"], cid, eid, [{"kind": "mdtable", "n": 1}, {"kind": "table"}], replace=old)
        assert bad.status_code == 400
        done = pin(c, a["id"], cid, eid, [{"kind": "mdtable", "n": 1}], replace=old, sha=sha)
        assert done.status_code == 201 and done.json()["cards"][0]["id"] == old
        cards = stored(project, a["id"])["cards"]
        assert len(cards) == 2 and cards[1]["id"] == old and cards[1]["rows"] == [["x", "y"]]
        stale = pin(c, a["id"], cid, eid, [{"kind": "table"}], sha=sha)
        assert stale.status_code == 409 and stale.json()["code"] == "changed"
        pins = c.get(f"{DASH}/pinned", params={"chat": cid}).json()["pins"]
        assert {(p["object"], p["card"]) for p in pins} == {("table", first["cards"][0]["id"]), ("mdtable:1", old)}
        assert all(p["dashboard"] == a["id"] and p["dashboard_title"] == "객체" for p in pins)
        assert c.get(f"{DASH}/pinned", params={"chat": "c0000000000"}).json() == {"pins": []}


def test_an_old_pin_counts_as_its_view(project):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        a = new(c)
        post(c, f"{DASH}/b/{a['id']}/cards", {"chat": cid, "entry": eid, "view": "chart"})
        assert [p["object"] for p in c.get(f"{DASH}/pinned", params={"chat": cid}).json()["pins"]] == ["chart"]


def test_keeping_a_result_needs_consent_and_a_fresh_result(project):
    entry = answer(result={"columns": ["region", "total"], "rows": [["n", 3], ["s", 4]], "truncated": False})
    cid, eid = seed(project, entry)
    with client(project.root.parent) as c:
        a = new(c)
        made = pin(c, a["id"], cid, eid, [{"kind": "table"}]).json()
        card, sha = made["cards"][0]["id"], made["sha"]
        route = f"{DASH}/b/{a['id']}/cards/{card}/snapshot"
        assert post(c, route, {"sha": sha}).status_code == 400
        assert post(c, route, {"sha": sha, "keep": True}).json()["code"] == "pending"
        post(c, f"{DASH}/b/{a['id']}/refresh", {"card": card, "force": True})
        done = post(c, route, {"sha": sha, "keep": True})
        assert done.status_code == 200, done.text
        kept = stored(project, a["id"])["cards"][0]["snapshot"]
        assert kept["rows"] == [["n", 3], ["s", 4]] and kept["at"]
        assert "sql" not in json.dumps(done.json()["dashboard"])
        assert post(c, route, {"sha": sha, "keep": True}).status_code == 409  # stale sha


def test_a_kept_snapshot_is_exported_when_the_card_cannot_run(project):
    cid, eid = seed(project, answer(chart=False))
    with client(project.root.parent) as c:
        a = new(c)
        pin(c, a["id"], cid, eid, [{"kind": "table"}], keep=True)
        shown = c.get(f"{DASH}/b/{a['id']}").json()["cards"]
        cards = dash_fs.export_cards(project, [{**shown[0], "state": "error"}])
        assert cards[0]["state"] == "ok" and cards[0]["result"]["rows"] == [["n", 3], ["s", 4]]


def test_caps_on_text_and_apps(project):
    long_code = "x" * (dash_fs.MAX_TEXT + 10)
    pages = "\n\n".join(f"```html\n<!doctype html><html><body>{i}</body></html>\n```" for i in range(8))
    cid, eid = seed(project, answer(text=f"```python\n{long_code}\n```\n\n{pages}"))
    with client(project.root.parent) as c:
        a = new(c)
        assert pin(c, a["id"], cid, eid, [{"kind": "code", "text": long_code}]).json()["code"] == "too_long"
        assert pin(c, a["id"], cid, eid, [{"kind": "html", "n": i} for i in range(6)]).status_code == 201
        full = pin(c, a["id"], cid, eid, [{"kind": "html", "n": 6}])
        assert full.status_code == 409 and full.json()["code"] == "full"


def test_check_doc_keeps_snapshots_in_bounds():
    doc = dash_fs.new_doc("x", [{"id": "d0000000001", "type": "snap", "w": 12, "h": 4, "title": "t", "view": "table",
                                 "columns": ["a"], "rows": [[1]] * 201}])
    with pytest.raises(ValueError):
        dash_fs.check_doc(doc)
    doc["cards"][0]["rows"] = [[1]]
    dash_fs.check_doc(doc)
    doc["cards"].append({"id": "d0000000002", "type": "svg", "w": 6, "h": 3, "title": "s", "source": "x" * 60_001})
    with pytest.raises(ValueError):
        dash_fs.check_doc(doc)


def test_the_svg_drawing_goes_into_the_html_export(project):
    cid, eid = seed(project, full_entry())
    with client(project.root.parent) as c:
        a = new(c)
        pin(c, a["id"], cid, eid, [{"kind": "svg", "n": 0}, {"kind": "mdtable", "n": 0}])
        out = c.get(f"{DASH}/b/{a['id']}/export.html").text
        assert "<rect" in out and "가" in out and dashboard.FAILED not in out
