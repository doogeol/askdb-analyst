"""대시보드 (design-ask-dashboard §B6): cards pinned from stored answers, computed by run_query only."""
import json
import os
import stat

import duckdb
import pytest

from askdb import basis, boards, chats, dashboard
from askdb.config import Project
from test_web import client, post

BASE = "/api/projects/shop"
BOARD = BASE + "/board"
SQL = "SELECT region, sum(amount) AS total FROM sales GROUP BY region ORDER BY region"


def load(project, sql):
    con = duckdb.connect(str(project.warehouse))
    con.execute(sql)
    con.close()


def answer(eid="e1", sql=SQL, result=None, chart=True, **more):
    result = result or {"columns": ["region", "total"], "rows": [["n", 3], ["s", 4]], "truncated": False}
    entry = {"id": eid, "question": "지역별 매출은?", "sql": sql, "result": result, "error": None, **more}
    if chart:
        entry["chart"] = {"type": "bar", "title": "지역별 매출", "x": [str(r[0]) for r in result["rows"]],
                          "series": [{"name": "total", "values": [r[1] for r in result["rows"]]}]}
    return entry


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    load(p, "CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('n', 2), ('s', 4)) t(region, amount)")
    basis.mark_data_time(p)
    return p


def refused(status, code, call, *args):
    with pytest.raises(boards.BoardError) as found:
        call(*args)
    assert (found.value.status, found.value.code) == (status, code)


def test_pin_compute_and_show(project):
    card = dashboard.add_card(project, answer(), "c0123456789", "chart")
    assert card["title"] == "지역별 매출" and card["chart"] == {"type": "bar", "x": "region", "y": ["total"],
                                                             "title": "지역별 매출"}
    assert dashboard.show(project)["cards"][0]["state"] == "pending"
    dashboard.refresh(project)
    shown = dashboard.show(project)["cards"][0]
    assert shown["state"] == "ok" and shown["chart"]["series"][0]["values"] == [3, 4]
    assert shown["synced_at"] == basis.data_time(project) and shown["ran_at"]
    assert "sql" not in shown and SQL not in json.dumps(shown)  # 고급 기능 표시 off: no SQL reaches the page
    if os.name != "nt":
        assert stat.S_IMODE(dashboard.cache_path(project, card["id"]).stat().st_mode) == 0o600


def test_new_data_computes_again_and_old_numbers_are_never_shown(project):
    card = dashboard.add_card(project, answer(), "c1", "table")
    dashboard.refresh(project)
    ran = dashboard.cache_path(project, card["id"]).read_text()
    dashboard.refresh(project)
    assert dashboard.cache_path(project, card["id"]).read_text() == ran  # nothing changed: not run again
    load(project, "INSERT INTO sales VALUES ('s', 10)")
    assert dashboard.show(project)["cards"][0] == {**dashboard.view(project, card), "state": "pending"}
    assert "result" not in dashboard.show(project)["cards"][0]
    dashboard.refresh(project)
    assert dashboard.show(project)["cards"][0]["result"]["rows"] == [["n", 3], ["s", 14]]


def test_a_card_that_fails_shows_its_failure_only(project):
    dashboard.add_card(project, answer(), "c1", "chart")
    dashboard.refresh(project)
    load(project, "ALTER TABLE sales RENAME COLUMN amount TO won")
    dashboard.refresh(project)
    shown = dashboard.show(project)["cards"][0]
    assert shown["state"] == "error" and shown["message"] == dashboard.FAILED
    assert not {"result", "chart", "number"} & set(shown) and "amount" not in json.dumps(shown)


def test_only_one_select_is_ever_run(project):
    dashboard.add_card(project, answer(sql="DROP TABLE sales", chart=False), "c1", "table")
    dashboard.refresh(project)
    assert dashboard.show(project)["cards"][0]["state"] == "error"
    con = duckdb.connect(str(project.warehouse), read_only=True)
    assert con.execute("SELECT count(*) FROM sales").fetchone() == (3,)
    con.close()


def test_a_number_card(project):
    one = answer(sql="SELECT sum(amount) AS total FROM sales", chart=False,
                 result={"columns": ["total"], "rows": [[7]], "truncated": False})
    dashboard.add_card(project, one, "c1", "number", "  총\n매출 ")
    dashboard.refresh(project)
    shown = dashboard.show(project)["cards"][0]
    assert shown["title"] == "총 매출" and shown["number"] == {"label": "total", "value": 7}


def test_what_cannot_be_pinned(project, monkeypatch):
    for entry, view in ((answer(sql=None), "table"), (answer(error="x"), "table"), (answer(chart=False), "chart"),
                        (answer(), "number"), (answer(), "pie"), ({**answer(), "result": None}, "table")):
        refused(400, "bad_request", dashboard.add_card, project, entry, "c1", view)
    monkeypatch.setattr(dashboard, "MAX_CARDS", 1)
    dashboard.add_card(project, answer(), "c1", "table")
    refused(409, "full", dashboard.add_card, project, answer(), "c1", "table")


def test_rename_width_order_and_remove(project):
    a = dashboard.add_card(project, answer(), "c1", "table", "a")
    b = dashboard.add_card(project, answer(), "c1", "chart", "b")
    assert dashboard.change_card(project, a["id"], {"title": "매출", "w": 2})["w"] == 2
    refused(400, "bad_request", dashboard.change_card, project, a["id"], {"w": 3})
    refused(400, "bad_request", dashboard.change_card, project, a["id"], {"title": "x" * 81})
    refused(409, "changed", dashboard.reorder, project, [a["id"]])
    assert [c["id"] for c in dashboard.reorder(project, [b["id"], a["id"]])] == [b["id"], a["id"]]
    dashboard.refresh(project)
    dashboard.remove_card(project, b["id"])
    assert not dashboard.cache_path(project, b["id"]).exists()
    refused(404, "not_found", dashboard.remove_card, project, b["id"])


@pytest.mark.parametrize("damaged", ["{", '{"version": 1, "cards": [{"id": "../../x"}]}'])
def test_a_damaged_file_is_refused_and_left_alone(project, damaged):
    boards.folder(project, make=True)
    path = project.root / "boards" / "dashboard.json"
    path.write_text(damaged, encoding="utf-8")
    refused(409, "damaged", dashboard.load_cards, project)
    refused(409, "damaged", dashboard.add_card, project, answer(), "c1", "table")
    assert path.read_text(encoding="utf-8") == damaged


def seed(project, entry):
    """A stored conversation of one answer; (chat id, entry id)."""
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.append(cid, entry)
    return cid, entry["id"]


def test_the_routes_take_the_sql_from_the_stored_answer(project):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        assert c.get(BOARD).json() == {"cards": [], "warehouse": True, "max": 24}
        made = post(c, BOARD + "/cards", {"chat": cid, "entry": eid, "view": "chart", "sql": "SELECT 1"})
        assert made.status_code == 201
        card = made.json()["id"]
        assert dashboard.load_cards(project)[0]["sql"] == SQL
        assert post(c, BOARD + "/cards", {"chat": cid, "entry": "nope", "view": "table"}).status_code == 404
        found = post(c, BOARD + "/refresh").json()
        assert found["busy"] is False and found["cards"][0]["state"] == "ok" and SQL not in json.dumps(found)
        assert post(c, f"{BOARD}/cards/{card}", {"w": 2}, method="PATCH").json()["w"] == 2
        assert post(c, BOARD + "/order", {"order": [card]}, method="PUT").status_code == 200
        assert post(c, f"{BOARD}/cards/{card}", method="DELETE").status_code == 200
        assert c.get(BOARD).json()["cards"] == []


def test_a_sync_does_not_put_the_refresh_off_only_the_swap_does(project, monkeypatch):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        post(c, BOARD + "/cards", {"chat": cid, "entry": eid, "view": "table"})
        post(c, BOARD + "/cards", {"chat": cid, "entry": eid, "view": "chart"})
        c.get(BASE)
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        found = post(c, BOARD + "/refresh").json()  # the previous warehouse is whole: computed from it
        assert found["busy"] is False and [x["state"] for x in found["cards"]] == ["ok", "ok"]
        ran = []
        monkeypatch.setattr(dashboard, "compute", lambda p, card: (ran.append(card["id"]), hub.sync.update(swapping=True))[0])
        found = post(c, BOARD + "/refresh", {"force": True}).json()  # the swap begins meanwhile: the rest waits
        assert found["busy"] is True and len(ran) == 1
        hub.sync.pop("swapping")
        hub.sync["running"] = False


def test_the_page_offers_the_pin_and_the_menu_entry():
    from test_static import static_files

    read = static_files()
    assert 'data-view="dash"' in read["index.html"] and 'id="v-dash"' in read["index.html"]
    assert "board.pin(cid, entry)" in read["ask.js"]  # the whole answer; each object has its own pin (dashobj.js)
    assert ".sql" not in read["board.js"].replace("entry.sql", "")


def test_number_cards_use_selected_position_and_reject_column_drift(project):
    from askdb import db
    sql = "SELECT '서울' AS 지점, 508 AS 지점"
    entry = answer(sql=sql, result=db.run_query(project.warehouse, sql), chart=False)
    card = dashboard.add_card(project, entry, "c1", "number")
    assert dashboard.compute(project, card)["number"] == {"label": "지점", "value": 508}
    assert dashboard.compute(project, dict(card, sql="SELECT '서울' AS 지점, '다른 값' AS 지점"))["ok"] is False
    assert dashboard.compute(project, dict(card, sql="SELECT '서울' AS 지점, 508 AS 지역"))["ok"] is False
    assert "다시 고정" in dashboard.view(project, card)["message"]
    # An old file has only the name, so a duplicate must never be guessed.
    legacy = {k: card[k] for k in ("id", "sql", "view", "column")}
    assert dashboard.compute(project, legacy)["ok"] is False
    assert dashboard.compute(project, dict(legacy, sql="SELECT 1 AS 지점"))["number"]["value"] == 1


def test_number_card_precision_and_validation(project):
    from askdb import db
    sql = "SELECT 1 AS 건수, 1234567890123456.78 AS 매출"
    entry = answer(sql=sql, result=db.run_query(project.warehouse, sql), chart=False)
    for index in (None, True, -1, 2, "1"):
        refused(400, "bad_request", dashboard.add_card, project, entry, "c1", "number", "금액", index)
    card = dashboard.add_card(project, entry, "c1", "number", "금액", 1)
    assert dashboard.compute(project, card)["number"] == {"label": "매출", "value": "1234567890123456.78"}
