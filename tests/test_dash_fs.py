"""Dashboards as files (design-dashboard-tree §1): ids, sha, the tree, the trash, names, limits."""
import json

import pytest

from askdb import boards, dash_fs, dash_layout, dash_templates, dashboard, wiki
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


# --- the grid layout (design-dash-grid §3, §4) ----------------------------------------------------------------------

def previous_check_doc(doc):
    """The previous release's `check_doc`, frozen (a card's `w` in 3,4,6,8,12 and `h` 1..6; a version other than 2
    is damaged). Its helpers are the unchanged ones of `dash_fs`."""
    need, text = dash_fs._need, dash_fs._text
    need(isinstance(doc, dict) and doc.get("version") == 2 and isinstance(doc.get("id"), str)
         and dash_fs.DASH_ID.fullmatch(doc["id"]) and text(doc.get("title"), 120) and doc["title"].strip()
         and isinstance(doc.get("created"), str) and text(doc.get("note", ""), 2000)
         and isinstance(doc.get("cards"), list) and len(doc["cards"]) <= 24)
    seen, apps = set(), 0
    for card in doc["cards"]:
        need(isinstance(card, dict) and isinstance(card.get("id"), str) and dash_fs.CARD_ID.fullmatch(card["id"])
             and card["id"] not in seen and isinstance(card.get("type"), str))
        seen.add(card["id"])
        if card["type"] not in dash_fs.TYPES:
            continue
        need(card.get("w") in (3, 4, 6, 8, 12) and type(card.get("h")) is int and 1 <= card["h"] <= 6)
        apps += card["type"] == "app"
    need(apps <= 6)


def read_doc(project, ident):
    return json.loads(dash_fs.find(project, ident)["_file"].read_text(encoding="utf-8"))


def legacy_file(project, sizes, ident="b1111111111", name="옛"):
    """A dashboard file as the previous release wrote it: no `layout`, every card with its `w` and `h`."""
    cards = [{"id": f"d{k:010x}", "type": "text", "text": f"글 {k}", "w": w, "h": h} for k, (w, h) in enumerate(sizes)]
    doc = {"version": 2, "id": ident, "title": name, "created": "2025-01-01T00:00:00", "note": "", "cards": cards}
    top = project.root / "dashboards"
    top.mkdir(exist_ok=True)
    (top / f"{name}.dash.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return doc


def old_app_edit(project, ident, change):
    """What the previous release does to a file: it reads, changes the dict and writes it whole (unknown keys stay)."""
    entry = dash_fs.find(project, ident)
    doc = json.loads(entry["_file"].read_text(encoding="utf-8"))
    change(doc)
    previous_check_doc(doc)
    entry["_file"].write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def grid_of(project, ident):
    return dash_fs.page(project, dash_fs.find(project, ident))["layout"]


def texts(project, count=4, w=6, h=2):
    """A new-format dashboard of `count` text cards (w x h legacy), made through PATCH; returns (id, card ids)."""
    made = make(project)
    done = dash_fs.patch(project, made["id"], made["sha"],
                         [{"op": "text", "text": f"글 {k}", "w": w, "h": h} for k in range(count)])
    return made["id"], [c["id"] for c in done["_doc"]["cards"]]


def test_an_old_file_reads_as_the_css_grid_flow_and_a_read_does_not_rewrite_it(project):
    for part, widths in enumerate(((3, 4, 6, 8, 12) * 3, (12, 8, 6, 4, 3) * 3)):
        sizes = [(w, 1 + (k + part) % 6) for k, w in enumerate(widths)]  # every w with every h across the two files
        ident = f"b{part}{part}111111111"[:11]
        doc = legacy_file(project, sizes, ident, f"옛 {part}")
        path = project.root / "dashboards" / f"옛 {part}.dash.json"
        raw = path.read_bytes()
        entry = dash_fs.find(project, ident)
        page = dash_fs.page(project, entry)
        packed = dash_layout.flow_pack([c["id"] for c in doc["cards"]], {c["id"]: [c["w"], c["h"]] for c in doc["cards"]})
        want = {i: [r[0], 2 * r[1], r[2], 2 * r[3]] for i, r in packed.items()}
        assert page["layout"]["items"] == {i: want[i] for i in dash_layout.reading_order(want)}
        assert page["layout"]["compact"] is False
        assert [page["layout"][k] for k in ("cols", "row", "gap")] == [12, 40, 16]
        assert [c["id"] for c in page["cards"]] == dash_layout.reading_order(want)
        assert all((c["w"], c["h"]) == (d["w"], d["h"]) for c, d in
                   zip(sorted(page["cards"], key=lambda c: c["id"]), sorted(doc["cards"], key=lambda c: c["id"])))
        assert path.read_bytes() == raw and page["sha"] == dash_fs.sha_of(raw)  # a read writes nothing
    # the pixel heights are equal: n legacy rows (96 px, 16 px gaps) are 2n rows (40 px, 16 px gaps)
    assert all(2 * h * 40 + (2 * h - 1) * 16 == h * 96 + (h - 1) * 16 for h in range(1, 7))


def test_any_write_gives_an_old_file_its_block_and_keeps_it_readable_by_the_previous_release(project):
    legacy_file(project, [(6, 2), (6, 2), (12, 1), (3, 1)])
    entry = dash_fs.find(project, "b1111111111")
    done = dash_fs.patch(project, "b1111111111", entry["sha"], [{"op": "note", "note": "n"}])
    doc = read_doc(project, "b1111111111")
    assert doc["layout"]["version"] == 1 and doc["layout"]["compact"] is False and doc["layout"]["cols"] == 12
    assert list(doc["layout"]["items"]) == doc["layout"]["order"] == [c["id"] for c in doc["cards"]]
    assert doc["layout"]["items"] == {"d0000000000": [0, 0, 6, 4], "d0000000001": [6, 0, 6, 4],
                                      "d0000000002": [0, 4, 12, 2], "d0000000003": [0, 6, 3, 2]}
    assert done["sha"] == dash_fs.sha_of(dash_fs.find(project, "b1111111111")["_file"].read_bytes())


def test_every_write_leaves_a_file_the_previous_release_accepts(project):
    ident, ids = texts(project, 5)
    sizes = [[2, 2], [5, 3], [7, 5], [9, 24], [11, 7]]  # widths the previous release does not have
    items, y = {}, 0
    for i, (w, h) in zip(ids, sizes):
        items[i], y = [0, y, w, h], y + h
    dash_fs.patch(project, ident, dash_fs.find(project, ident)["sha"], [{"op": "layout", "items": items, "compact": False}])
    for step in (lambda sha: dash_fs.rename(project, "dashboard", ident, None, "새 이름", sha, strict=True),
                 lambda sha: dash_fs.patch(project, ident, sha, [{"op": "text", "text": "더"}]),
                 lambda sha: dash_fs.patch(project, ident, sha, [{"op": "order", "order": list(reversed(
                     [c["id"] for c in read_doc(project, ident)["cards"]]))}]),
                 lambda sha: dash_fs.pin(project, ident, sha, entry(), "c1", "table", None),
                 lambda sha: dash_fs.duplicate(project, ident)):
        step(dash_fs.find(project, ident)["sha"])
        for found in dash_fs.listing(project)["dashboards"]:
            assert not found["damaged"]
            doc = read_doc(project, found["id"])
            previous_check_doc(doc)
            assert doc["version"] == 2 and all(c["w"] in dash_layout.WIDTHS and 1 <= c["h"] <= 6 for c in doc["cards"])
            order = doc["layout"]["order"]
            assert [c["id"] for c in doc["cards"]] == order == dash_layout.reading_order(doc["layout"]["items"])
            assert dash_layout.valid(doc["layout"]["items"])
    doc = read_doc(project, ident)
    assert {c["w"] for c in doc["cards"]} <= {3, 4, 6, 8, 12}


def test_edits_by_the_previous_release_are_reconciled(project):
    ident, ids = texts(project, 4)
    a, b, c, d = ids
    assert grid_of(project, ident)["items"] == {a: [0, 0, 6, 4], b: [6, 0, 6, 4], c: [0, 4, 6, 4], d: [6, 4, 6, 4]}
    assert grid_of(project, ident)["compact"] is True

    def card(doc, cid):
        return next(x for x in doc["cards"] if x["id"] == cid)

    def widen(doc):
        card(doc, c).update(w=12, h=3)
    old_app_edit(project, ident, widen)  # resized: per dimension, then collisions go down and compaction closes holes
    assert grid_of(project, ident)["items"][c] == [0, 4, 12, 6]
    items = grid_of(project, ident)["items"]
    assert items[a] == [0, 0, 6, 4] and items[d] == [6, 10, 6, 4] and dash_layout.valid(items)
    dash_fs.patch(project, ident, dash_fs.find(project, ident)["sha"], [{"op": "note", "note": "x"}])  # write it down

    def reverse(doc):
        doc["cards"].reverse()
    old_app_edit(project, ident, reverse)  # reordered: everything flows again in the file's order
    after = grid_of(project, ident)["items"]
    assert dash_layout.reading_order(after) == [d, c, b, a] and after[d] == [0, 0, 6, 4] and after[c] == [0, 4, 12, 6]
    dash_fs.patch(project, ident, dash_fs.find(project, ident)["sha"], [{"op": "note", "note": "y"}])

    def add(doc):
        doc["cards"].append({"id": "d" + "9" * 10, "type": "text", "text": "새", "w": 3, "h": 1})
    old_app_edit(project, ident, add)  # added: first free cell at its legacy size
    grown = grid_of(project, ident)["items"]
    assert grown["d" + "9" * 10][2:] == [3, 2] and dash_layout.valid(grown) and len(grown) == 5
    dash_fs.patch(project, ident, dash_fs.find(project, ident)["sha"], [{"op": "note", "note": "z"}])

    def remove(doc):
        doc["cards"] = [x for x in doc["cards"] if x["id"] != c]
    old_app_edit(project, ident, remove)  # removed: the item goes, the holes close (compact is on)
    smaller = grid_of(project, ident)["items"]
    assert c not in smaller and len(smaller) == 4 and dash_layout.valid(smaller)
    assert smaller == dash_layout.compact(smaller)


def test_a_copy_by_the_previous_release_with_old_item_ids_and_a_garbage_block_flow_again(project):
    ident, ids = texts(project, 4)

    def renumber(doc):
        for k, x in enumerate(doc["cards"]):
            x["id"] = f"d{k + 1:010x}"
    old_app_edit(project, ident, renumber)  # a duplicate: new card ids, the block still names the old ones
    page = grid_of(project, ident)
    assert sorted(page["items"]) == [f"d{k + 1:010x}" for k in range(4)]
    assert list(page["items"].values()) == [[0, 0, 6, 4], [6, 0, 6, 4], [0, 4, 6, 4], [6, 4, 6, 4]]
    for junk in ("junk", 5, {"version": 2, "cols": 12, "items": {}}, {"version": 1, "cols": 6, "items": {}}):
        old_app_edit(project, ident, lambda doc: doc.update(layout=junk))
        assert not dash_fs.find(project, ident)["damaged"]
        shown = grid_of(project, ident)
        assert shown["compact"] is False and len(shown["items"]) == 4 and dash_layout.valid(shown["items"])


def test_the_layout_op_stores_what_it_is_given_and_refuses_what_it_cannot_keep(project):
    ident, ids = texts(project, 3)
    sha = dash_fs.find(project, ident)["sha"]
    good = {ids[0]: [3, 10, 4, 4], ids[1]: [0, 0, 3, 2], ids[2]: [7, 20, 5, 6]}
    done = dash_fs.patch(project, ident, sha, [{"op": "layout", "items": good, "compact": False}])
    doc = read_doc(project, ident)
    assert doc["layout"]["items"] == {ids[1]: [0, 0, 3, 2], ids[0]: [3, 10, 4, 4], ids[2]: [7, 20, 5, 6]}  # verbatim
    assert doc["layout"]["compact"] is False and doc["layout"]["order"] == [ids[1], ids[0], ids[2]]
    assert [c["id"] for c in doc["cards"]] == [ids[1], ids[0], ids[2]]
    assert [(c["w"], c["h"]) for c in doc["cards"]] == [(3, 1), (4, 2), (6, 3)]  # derived for the previous release
    again = dash_fs.patch(project, ident, done["sha"], [{"op": "layout", "items": good}])  # no flag: keeps what it was
    assert read_doc(project, ident)["layout"]["compact"] is False and again["sha"] == done["sha"]
    before = files(project)
    sha = again["sha"]

    def run(items, **extra):
        return dash_fs.patch(project, ident, sha, [{"op": "layout", "items": items, **extra}])
    missing, extra_id = {k: v for k, v in good.items() if k != ids[2]}, {**good, "d" + "8" * 10: [0, 40, 2, 2]}
    for items in (missing, extra_id, {}, None, [], "x"):
        refused(409, "changed", run, items)
    for bad in ([0, 0, 1, 2], [0, 0, 2, 1], [0, 0, 13, 2], [11, 0, 2, 2], [-1, 0, 2, 2], [0, -1, 2, 2], [0, 0, 2, 25],
                [0, 999, 2, 2], [0, 0, 2.0, 2], [True, 0, 2, 2], [0, 0, 2], [0, 0, 2, 2, 2], "abcd", None, {"x": 1}, [0, 0, "2", 2]):
        refused(400, "bad_request", run, {**good, ids[0]: bad})
    refused(400, "bad_request", run, {**good, ids[0]: [0, 0, 4, 4], ids[1]: [2, 2, 4, 4]})  # overlap
    refused(400, "bad_request", run, good, compact=1)
    refused(400, "bad_request", run, good, compact="yes")
    assert files(project) == before


def test_made_names_the_ids_of_the_cards_each_op_makes(project):
    made = make(project)
    ops = [{"op": "note", "note": "n"}, {"op": "text", "text": "하나"}, {"op": "title", "title": "새 제목"},
           {"op": "slot", "want": "chart"}, {"op": "text", "text": "셋"}]
    done = dash_fs.patch(project, made["id"], made["sha"], ops)
    ids = [c["id"] for c in done["_doc"]["cards"]]
    assert [m["op"] for m in done["_made"]] == [1, 3, 4] and sorted(m["id"] for m in done["_made"]) == sorted(ids)
    by_op = {m["op"]: m["id"] for m in done["_made"]}
    cards = {c["id"]: c for c in done["_doc"]["cards"]}
    assert cards[by_op[1]]["text"] == "하나" and cards[by_op[3]]["type"] == "slot" and cards[by_op[4]]["text"] == "셋"
    assert "_made" not in read_doc(project, made["id"]) and "_made" not in done["_doc"]
    quiet = dash_fs.patch(project, made["id"], done["sha"], [{"op": "note", "note": "m"}])
    assert quiet["_made"] == []


def test_a_new_card_is_not_the_last_in_the_file_but_where_the_grid_puts_it(project):
    ident, ids = texts(project, 2, w=6, h=2)
    sha = dash_fs.find(project, ident)["sha"]
    items = {ids[0]: [6, 0, 6, 4], ids[1]: [0, 8, 6, 4]}
    sha = dash_fs.patch(project, ident, sha, [{"op": "layout", "items": items, "compact": False}])["sha"]
    done = dash_fs.patch(project, ident, sha, [{"op": "text", "text": "새", "w": 12, "h": 1}])
    new = done["_made"][0]["id"]
    assert done["_doc"]["layout"]["items"][new] == [0, 4, 12, 2]  # the first free cell at (12, 2 x 1)
    assert [c["id"] for c in done["_doc"]["cards"]] == [ids[0], new, ids[1]]  # reading order, not the end


def test_the_old_order_and_size_ops_still_work_and_become_a_layout(project):
    ident, ids = texts(project, 3)
    sha = dash_fs.find(project, ident)["sha"]
    done = dash_fs.patch(project, ident, sha, [{"op": "order", "order": [ids[2], ids[0], ids[1]]}])
    assert [c["id"] for c in done["_doc"]["cards"]] == [ids[2], ids[0], ids[1]]
    assert dash_layout.reading_order(done["_doc"]["layout"]["items"]) == [ids[2], ids[0], ids[1]]
    done = dash_fs.patch(project, ident, done["sha"], [{"op": "size", "id": ids[0], "w": 12, "h": 3}])
    items = done["_doc"]["layout"]["items"]
    assert items[ids[0]][2:] == [12, 6] and dash_layout.valid(items)
    card = next(c for c in done["_doc"]["cards"] if c["id"] == ids[0])
    assert (card["w"], card["h"]) == (12, 3)
    refused(400, "bad_request", dash_fs.patch, project, ident, done["sha"], [{"op": "size", "id": ids[0], "w": 5}])


def test_duplicate_remaps_the_layout_to_the_new_ids(project):
    ident, ids = texts(project, 3)
    items = {ids[0]: [0, 5, 4, 3], ids[1]: [4, 0, 8, 6], ids[2]: [0, 12, 12, 2]}
    sha = dash_fs.find(project, ident)["sha"]
    dash_fs.patch(project, ident, sha, [{"op": "layout", "items": items, "compact": False}])
    twin = dash_fs.duplicate(project, ident)
    doc = read_doc(project, twin["id"])
    new = {c["id"] for c in doc["cards"]}
    assert not new & set(ids) and set(doc["layout"]["items"]) == new == set(doc["layout"]["order"])
    old = read_doc(project, ident)
    mapped = [old_c["id"] for old_c in old["cards"]], [c["id"] for c in doc["cards"]]
    assert [doc["layout"]["items"][n] for n in mapped[1]] == [old["layout"]["items"][o] for o in mapped[0]]
    assert doc["layout"]["compact"] is False


def test_a_moved_card_and_a_pinned_card_land_at_the_first_free_cell_with_their_legacy_size(project):
    a_id, a_cards = texts(project, 2, w=6, h=2)
    b_id, b_cards = texts(project, 2, w=6, h=2)
    dash_fs.patch(project, b_id, dash_fs.find(project, b_id)["sha"],
                  [{"op": "layout", "items": {b_cards[0]: [0, 0, 6, 4], b_cards[1]: [0, 20, 6, 4]}, "compact": False}])
    source, target = dash_fs.move_card(project, a_id, a_cards[0], b_id, dash_fs.find(project, a_id)["sha"])
    items = read_doc(project, b_id)["layout"]["items"]
    assert items[a_cards[0]] == [6, 0, 6, 4] and dash_layout.valid(items)  # beside the first card, at 6 x (2 x 2)
    assert a_cards[0] not in read_doc(project, a_id)["layout"]["items"]
    pinned, found = dash_fs.pin(project, b_id, dash_fs.find(project, b_id)["sha"], entry(), "c1", "table", None)
    items = read_doc(project, b_id)["layout"]["items"]
    assert items[pinned["id"]] == [0, 4, 12, 8] and dash_layout.valid(items)  # a table is 12 x 4 legacy: 12 x 8 rows
    assert [c["id"] for c in read_doc(project, b_id)["cards"]] == dash_layout.reading_order(items)


def test_a_new_dashboard_starts_with_a_flowing_compact_layout(project):
    blank = read_doc(project, make(project, "빈")["id"])
    assert blank["layout"] == {"version": 1, "cols": 12, "compact": True, "order": [], "items": {}}
    weekly = read_doc(project, make(project, "주간", template="weekly")["id"])
    assert weekly["layout"]["compact"] is True and len(weekly["layout"]["items"]) == 7
    assert weekly["layout"]["order"] == [c["id"] for c in weekly["cards"]] and dash_layout.valid(weekly["layout"]["items"])
    for c in weekly["cards"]:
        assert weekly["layout"]["items"][c["id"]][2:] == [c["w"], 2 * c["h"]]  # the template's own sizes, doubled in h


def test_writing_a_settled_file_again_changes_no_byte(project):
    ident, ids = texts(project, 4)
    entry_ = dash_fs.find(project, ident)
    raw = entry_["_file"].read_bytes()
    dash_fs.write_entry(entry_["_file"], json.loads(raw))
    assert entry_["_file"].read_bytes() == raw
    doc = dash_fs.find(project, ident)["_doc"]
    dash_fs.settle_doc(doc)
    assert dash_fs.dump(doc) == raw
