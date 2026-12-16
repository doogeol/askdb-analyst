"""Dashboards as files (design-dashboard-tree §1): ids, sha, the tree, the trash, names, limits."""
import json

import pytest

from askdb import boards, dash_fs, dash_templates, dashboard, wiki
from askdb.config import Project

SQL = "SELECT region, sum(amount) AS total FROM sales GROUP BY region ORDER BY region"


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def entry(eid="e1", sql=SQL):
    result = {"columns": ["region", "total"], "rows": [["n", 3], ["s", 4]], "truncated": False}
    return {"id": eid, "question": "지역별 매출은?", "sql": sql, "result": result, "error": None}


def refused(status, code, call, *args, **kw):
    with pytest.raises(wiki.WikiError) as found:
        call(*args, **kw)
    assert (found.value.status, found.value.code) == (status, code)


def make(project, title="주간 매출", folder="", template="blank"):
    return dash_fs.create(project, folder, title, template)


def files(project):
    top = project.root / "dashboards"
    return {p.relative_to(top).as_posix(): p.read_bytes() for p in sorted(top.rglob("*")) if p.is_file()}


def test_a_dashboard_is_one_file_with_a_stable_id_and_a_sha(project):
    made = make(project, folder="영업/북부", template="weekly")
    assert made["path"] == "영업/북부/주간 매출.dash.json" and dash_fs.DASH_ID.fullmatch(made["id"])
    raw = (project.root / "dashboards" / made["path"]).read_bytes()
    assert raw.endswith(b"}\n") and b"\n \"id\"" in raw and "주간 보고" not in raw.decode()  # indent 1, no escapes
    assert made["sha"] == dash_fs.sha_of(raw)
    doc = json.loads(raw)
    assert list(doc)[:5] == ["version", "id", "title", "created", "note"] and len(doc["cards"]) == 7
    assert doc["cards"][0]["text"].startswith("주간 매출 · 20")  # holes are filled
    assert all(dash_fs.CARD_ID.fullmatch(c["id"]) for c in doc["cards"])
    listed = dash_fs.listing(project)
    assert [f["path"] for f in listed["folders"]] == ["영업", "영업/북부"] and listed["folders"][0]["count"] == 1
    assert listed["dashboards"][0]["id"] == made["id"] and listed["dashboards"][0]["cards"] == 7
    assert {t["id"] for t in listed["templates"]} == set(dash_templates.BUILTINS)
    refused(400, "bad_request", make, project, template="nope")


def test_a_stale_sha_is_refused_and_nothing_is_written(project):
    made = make(project)
    ok = dash_fs.patch(project, made["id"], made["sha"], [{"op": "note", "note": "a"}])
    before = files(project)
    for call in (lambda: dash_fs.patch(project, made["id"], made["sha"], [{"op": "note", "note": "b"}]),
                 lambda: dash_fs.rename(project, "dashboard", made["id"], None, "새 이름", made["sha"], strict=True),
                 lambda: dash_fs.move(project, "dashboard", made["id"], None, "", made["sha"]),
                 lambda: dash_fs.delete(project, "dashboard", made["id"], None, made["sha"])):
        with pytest.raises(dash_fs.Changed) as found:
            call()
        assert found.value.status == 409 and found.value.code == "changed"
    assert files(project) == before
    refused(400, "bad_request", dash_fs.patch, project, made["id"], None, [{"op": "note", "note": "b"}])
    assert dash_fs.find(project, made["id"])["sha"] == ok["sha"]


def test_rename_and_move_keep_the_id_and_the_cards(project):
    made = make(project, folder="a")
    doc = dash_fs.find(project, made["id"])["_doc"]
    done = dash_fs.rename(project, "dashboard", made["id"], None, "새 이름", made["sha"], strict=True)
    assert done["path"] == "a/새 이름.dash.json" and done["id"] == made["id"]
    dash_fs.reach(project, "b/c")
    moved = dash_fs.move(project, "dashboard", made["id"], None, "b/c", done["sha"], strict=True)
    assert moved["path"] == "b/c/새 이름.dash.json"
    now = dash_fs.find(project, made["id"])
    assert now["_doc"]["title"] == "새 이름" and now["_doc"]["cards"] == doc["cards"] and now["folder"] == "b/c"
    # a folder: rename and move keep every id inside
    assert dash_fs.rename(project, "folder", None, "b", "z", None)["path"] == "z"
    assert dash_fs.move(project, "folder", None, "z/c", "a", None)["path"] == "a/c"
    assert dash_fs.find(project, made["id"])["path"] == "a/c/새 이름.dash.json"


def test_names_that_collide_are_refused(project):
    a, b = make(project, "하나"), make(project, "둘")
    refused(409, "exists", dash_fs.rename, project, "dashboard", b["id"], None, "하나", None)
    dash_fs.new_folder(project, "", "폴더")
    make(project, "하나", folder="폴더")
    refused(409, "exists", dash_fs.move, project, "dashboard", a["id"], None, "폴더", None)
    refused(409, "exists", dash_fs.new_folder, project, "", "폴더")
    assert make(project, "하나")["path"] == "하나 (2).dash.json"  # a new one never overwrites


def test_depth_limit_and_moving_a_folder_into_itself(project):
    path = dash_fs.new_folder(project, dash_fs.new_folder(project, dash_fs.new_folder(project, "", "a"), "b"), "c")
    assert path == "a/b/c"
    refused(400, "too_deep", dash_fs.new_folder, project, "a/b/c", "d")
    refused(400, "too_deep", make, project, "x", "a/b/c/d")
    dash_fs.new_folder(project, "", "k")
    dash_fs.new_folder(project, "k", "m")
    refused(400, "too_deep", dash_fs.move, project, "folder", None, "k", "a/b", None)  # k (2 levels) under a/b: 4
    refused(409, "target", dash_fs.move, project, "folder", None, "a", "a/b", None)


@pytest.mark.parametrize("name", ["../x", "a/b", "a\\b", "..", ".", ".hidden", "CON", "com1.txt", "nul", "a\x00b", "",
                                  " ", "a:b", "x" * 61, "name.", "assets"])
def test_hostile_folder_names_are_refused(project, name):
    with pytest.raises(wiki.WikiError) as found:
        dash_fs.new_folder(project, "", name)
    assert found.value.status == 400 and found.value.code in ("bad_name", "reserved")
    assert not (project.root / "dashboards").exists() or files(project) == {}


def test_hostile_paths_never_reach_the_disk(project):
    made = make(project)
    outside = project.root / "secret.dash.json"
    outside.write_text("{}", encoding="utf-8")
    for bad in ("../secret.dash.json", "../../x.dash.json", "/etc/passwd.dash.json", "a/../../secret.dash.json",
                "C:/x.dash.json", "..\\secret.dash.json"):
        refused(404, "not_found", dash_fs.find, project, None, bad)
    for to in ("..", "../..", "assets", ".trash", "a//b", "nowhere"):
        with pytest.raises(wiki.WikiError):
            dash_fs.move(project, "dashboard", made["id"], None, to, None)
    for path in ("..", "../shop", ".trash", "assets"):
        with pytest.raises(wiki.WikiError):
            dash_fs.delete(project, "folder", None, path, None)
    assert outside.read_text(encoding="utf-8") == "{}" and dash_fs.find(project, made["id"])["path"] == made["path"]


def test_a_device_name_is_a_file_name_that_is_safe(project):
    assert make(project, "CON")["path"] == "_CON.dash.json"
    assert make(project, 'a/b:c*"?')["path"] == "a b c.dash.json"
    assert make(project, "..")["path"].endswith(".dash.json") and not make(project, "..")["path"].startswith(".")


def test_delete_restore_and_purge(project):
    made = make(project, folder="a")
    dry = dash_fs.delete(project, "folder", None, "a", None, dry=True)
    assert dry == {"dashboards": 1, "cards": 0}
    gone = dash_fs.delete(project, "dashboard", made["id"], None, made["sha"], strict=True)["trash"]
    assert not dash_fs.listing(project)["dashboards"]
    assert dash_fs.listing(project)["trash"] == 1 and dash_fs.trash(project)["items"][0]["title"] == "주간 매출"
    again = make(project, folder="a")  # the name is taken when it comes back
    restored = dash_fs.restore(project, gone)
    assert restored["path"] == "a/주간 매출 (복원).dash.json" and restored["id"] == made["id"]
    assert dash_fs.find(project, made["id"])["title"] == "주간 매출"
    assert {d["id"] for d in dash_fs.listing(project)["dashboards"]} == {made["id"], again["id"]}
    folder = dash_fs.delete(project, "folder", None, "a", None)["trash"]
    refused(404, "not_found", dash_fs.restore, project, "20200101-000000-abcdef")
    assert dash_fs.restore(project, folder)["path"] == "a"
    dash_fs.purge(project, dash_fs.delete(project, "dashboard", again["id"], None, None)["trash"])
    assert dash_fs.listing(project)["trash"] == 0
    refused(404, "not_found", dash_fs.purge, project, "x")


def test_restore_into_a_folder_that_is_gone(project):
    made = make(project, folder="a/b")
    gone = dash_fs.delete(project, "folder", None, "a", None)["trash"]
    dash_fs.new_folder(project, "", "a")
    assert dash_fs.restore(project, gone)["path"] == "a (복원)"
    assert dash_fs.find(project, made["id"])["folder"] == "a (복원)/b"


def test_ops_are_all_or_nothing_and_keep_the_order(project):
    made = make(project, template="weekly")
    doc = dash_fs.find(project, made["id"])["_doc"]
    ids = [c["id"] for c in doc["cards"]]
    before = files(project)
    refused(400, "bad_request", dash_fs.patch, project, made["id"], made["sha"],
            [{"op": "title", "title": "바뀜"}, {"op": "size", "id": ids[0], "w": 5, "h": 1}])
    refused(404, "not_found", dash_fs.patch, project, made["id"], made["sha"],
            [{"op": "title", "title": "바뀜"}, {"op": "remove", "id": "d0000000000"}])
    refused(400, "bad_request", dash_fs.patch, project, made["id"], made["sha"], [{"op": "sql", "sql": "SELECT 1"}])
    refused(400, "bad_request", dash_fs.patch, project, made["id"], made["sha"], [])
    assert files(project) == before
    done = dash_fs.patch(project, made["id"], made["sha"], [
        {"op": "order", "order": list(reversed(ids))}, {"op": "size", "id": ids[0], "w": 8, "h": 2},
        {"op": "title", "title": "새 제목"}, {"op": "text", "text": "안녕", "w": 6},
        {"op": "link", "title": "위키", "url": "#/wiki/a"}, {"op": "wiki", "path": "노트/회의.md"},
        {"op": "remove", "id": ids[1]}])
    cards = done["_doc"]["cards"]
    assert [c["id"] for c in cards[:6]] == [i for i in reversed(ids) if i != ids[1]][:6] and len(cards) == 8 + 1
    assert done["_doc"]["title"] == "새 제목" and next(c for c in cards if c["id"] == ids[0])["w"] == 8
    assert dash_fs.find(project, made["id"])["sha"] == done["sha"]
    refused(409, "changed", dash_fs.patch, project, made["id"], done["sha"],
            [{"op": "order", "order": ids[:2]}])


@pytest.mark.parametrize("bad", [{"op": "link", "title": "x", "url": "javascript:alert(1)"},
                                 {"op": "link", "title": "x", "url": "file:///etc/passwd"},
                                 {"op": "image", "asset": "../../x.png"}, {"op": "image", "asset": "0" * 20 + ".png"},
                                 {"op": "wiki", "path": "../x.md"}, {"op": "text", "text": "x" * 20_001},
                                 {"op": "slot", "want": "pie"}, {"op": "size", "id": "d0", "w": 3, "h": 1}])
def test_bad_ops_are_refused(project, bad):
    made = make(project)
    with pytest.raises(wiki.WikiError):
        dash_fs.patch(project, made["id"], made["sha"], [bad])


def test_card_limit_and_file_limit(project):
    made = make(project)
    ops = [{"op": "text", "text": "a"} for _ in range(25)]
    refused(409, "full", dash_fs.patch, project, made["id"], made["sha"], ops)
    done = dash_fs.patch(project, made["id"], made["sha"], ops[:24])
    assert len(done["_doc"]["cards"]) == 24
    refused(409, "full", dash_fs.patch, project, made["id"], done["sha"], [{"op": "text", "text": "b"}])
    big = make(project, "큰")
    refused(400, "too_long", dash_fs.patch, project, big["id"], big["sha"],
            [{"op": "text", "text": "가" * 20_000} for _ in range(10)])


def test_a_slot_is_filled_from_a_stored_answer_only(project):
    made = make(project, template="metrics")
    doc = dash_fs.find(project, made["id"])["_doc"]
    slot = next(c for c in doc["cards"] if c["want"] == "chart")
    refused(404, "not_found", dash_fs.patch, project, made["id"], made["sha"],
            [{"op": "fill", "id": slot["id"], "chat": "c1", "entry": "e1", "view": "chart", "sql": "SELECT 1"}])
    refused(400, "bad_request", dash_fs.patch, project, made["id"], made["sha"],
            [{"op": "fill", "id": slot["id"], "view": "table", "_entry": entry()}])  # a chart slot takes a chart
    answer = {**entry(), "chart": {"type": "bar", "title": "t", "x": ["n", "s"],
                                   "series": [{"name": "total", "values": [3, 4]}]}}
    done = dash_fs.patch(project, made["id"], made["sha"], [{"op": "fill", "id": slot["id"], "chat": "c1",
                                                              "view": "chart", "_entry": answer}])
    card = next(c for c in done["_doc"]["cards"] if c["id"] == slot["id"])
    assert card["type"] == "query" and card["sql"] == SQL and card["w"] == 12 and card["from"] == {"chat": "c1", "entry": "e1"}
    assert [c["id"] for c in done["_doc"]["cards"]] == [c["id"] for c in doc["cards"]]  # same place, same id


def test_the_page_never_holds_sql(project):
    made = make(project, template="blank")
    pinned, found = dash_fs.pin(project, made["id"], made["sha"], entry(), "c1", "table", None)
    page = dash_fs.page(project, dash_fs.find(project, made["id"]))
    assert page["cards"][0]["id"] == pinned["id"] and "sql" not in json.dumps(page) and "SELECT" not in json.dumps(page)
    assert page["cards"][0]["state"] == "pending" and page["cards"][0]["type"] == "query"
    assert dash_fs.cards_of(project, made["id"])[0]["sql"] == SQL  # the server keeps it, for refresh and reports
    assert dash_fs.search(project, "SELECT") == [] and dash_fs.search(project, "지역별")[0]["kind"] == "card"
    refused(400, "bad_request", dash_fs.pin, project, made["id"], None, entry(sql=None), "c1", "table", None)


def test_a_damaged_file_is_listed_and_never_written_over(project):
    made = make(project)
    path = project.root / "dashboards" / "깨짐.dash.json"
    for text in ("{", '{"version": 2, "id": "../x", "title": "t", "created": "", "cards": []}', "x" * 300_000):
        path.write_text(text, encoding="utf-8")
        found = [d for d in dash_fs.listing(project)["dashboards"] if d["damaged"]]
        assert found[0]["path"] == "깨짐.dash.json" and found[0]["id"] is None and found[0]["sha"] is None
        refused(409, "damaged", dash_fs.page, project, dash_fs.find(project, None, "깨짐.dash.json"))
    dash_fs.rename(project, "dashboard", None, "깨짐.dash.json", "고침", None)  # the file itself may be moved or renamed
    assert (project.root / "dashboards" / "고침.dash.json").read_text(encoding="utf-8") == "x" * 300_000
    assert dash_fs.find(project, made["id"])["title"] == "주간 매출"


def test_duplicate_has_new_ids_and_a_draft_holds_back_a_rename(project):
    made = make(project, template="weekly")
    twin = dash_fs.duplicate(project, made["id"])
    a, b = dash_fs.find(project, made["id"])["_doc"], dash_fs.find(project, twin["id"])["_doc"]
    assert twin["id"] != made["id"] and b["title"] == "주간 매출 (복사)" and len(b["cards"]) == len(a["cards"])
    assert not {c["id"] for c in a["cards"]} & {c["id"] for c in b["cards"]}
    dash_fs.draft_put(project, made["id"], made["sha"], [{"op": "note", "note": "x"}])
    assert dash_fs.draft_get(project, made["id"])["stale"] is False
    refused(409, "draft", dash_fs.rename, project, "dashboard", made["id"], None, "다른", None)
    refused(409, "draft", dash_fs.move, project, "dashboard", made["id"], None, "", None)
    refused(409, "draft", dash_fs.delete, project, "dashboard", made["id"], None, None)
    dash_fs.move(project, "dashboard", twin["id"], None, "", None)
    dash_fs.new_folder(project, "", "f")
    dash_fs.move(project, "dashboard", twin["id"], None, "f", None)
    dash_fs.draft_put(project, twin["id"], twin["sha"], [])
    refused(409, "draft", dash_fs.delete, project, "folder", None, "f", None)  # a folder holding unsaved text stays
    refused(409, "draft", dash_fs.rename, project, "folder", None, "f", "g", None)
    dash_fs.draft_delete(project, twin["id"])
    done = dash_fs.patch(project, made["id"], made["sha"], [{"op": "note", "note": "y"}])  # saving drops the draft
    refused(404, "not_found", dash_fs.draft_get, project, made["id"])
    dash_fs.draft_put(project, made["id"], done["sha"], [])
    refused(404, "not_found", dash_fs.draft_put, project, "b0000000000", "x", [])
    dash_fs.draft_delete(project, made["id"])
    assert dash_fs.rename(project, "dashboard", made["id"], None, "다른", done["sha"], strict=True)["path"] == "다른.dash.json"


def test_assets_are_named_by_content_and_unused_ones_are_listed(project):
    png = b"\x89PNG\r\n\x1a\n" + b"x" * 20
    name = dash_fs.put_asset(project, png)
    assert name == dash_fs.put_asset(project, png) and dash_fs.ASSET.fullmatch(name) and name.endswith(".png")
    page = dash_fs.put_asset(project, "<h1>앱</h1>".encode("cp949"), html=True)
    assert page.endswith(".html") and (project.root / "dashboards" / "assets" / page).read_text(encoding="utf-8") == "<h1>앱</h1>"
    for data in (b"not a picture", b"RIFFxxxxWAVE", b"GIF8x", b""):
        refused(400, "bad_request", dash_fs.put_asset, project, data)
    assert {n for n, _ in dash_fs.unused_assets(project)} == {name, page}
    made = make(project)
    dash_fs.patch(project, made["id"], made["sha"], [{"op": "image", "asset": name, "alt": "그림"}])
    assert {n for n, _ in dash_fs.unused_assets(project)} == {page}
    refused(409, "used", dash_fs.purge, project, name)
    dash_fs.purge(project, page)
    assert dash_fs.asset_file(project, page) is None and dash_fs.asset_file(project, "../x.png") is None
    export = dash_fs.export_cards(project, dash_fs.page(project, dash_fs.find(project, made["id"]))["cards"])
    assert export[0]["src"].startswith("data:image/png;base64,") and "asset" not in export[0]
