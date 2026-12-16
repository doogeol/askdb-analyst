"""P3 server additions: the diagram card and moving a card to another dashboard (both files or neither)."""
import json

import pytest

from askdb import dash_fs, dashboard, wiki
from askdb.config import Project
from test_dash_fs import entry, make, refused

SOURCE = "diagram\ntitle: 흐름\nA -> B"


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def test_a_diagram_card_keeps_its_source_and_is_edited_by_id(project):
    made = make(project)
    done = dash_fs.patch(project, made["id"], made["sha"], [{"op": "diagram", "title": "구조", "source": SOURCE}])
    card = done["_doc"]["cards"][0]
    assert card["type"] == "diagram" and (card["w"], card["h"]) == (12, 4) and card["source"] == SOURCE
    page = dash_fs.page(project, dash_fs.find(project, made["id"]))
    assert page["cards"][0]["source"] == SOURCE
    again = dash_fs.patch(project, made["id"], done["sha"], [{"op": "diagram", "id": card["id"], "title": "구조 2",
                                                              "source": SOURCE + "\nB -> C"},
                                                             {"op": "size", "id": card["id"], "w": 6, "h": 5}])
    changed = again["_doc"]["cards"][0]
    assert changed["title"] == "구조 2" and changed["w"] == 6 and changed["source"].endswith("B -> C")
    renamed = dash_fs.patch(project, made["id"], again["sha"], [{"op": "card", "id": card["id"], "title": "이름"}])
    assert renamed["_doc"]["cards"][0]["title"] == "이름"
    refused(400, "bad_request", dash_fs.patch, project, made["id"], renamed["sha"], [{"op": "diagram", "source": " "}])
    refused(400, "bad_request", dash_fs.patch, project, made["id"], renamed["sha"],
            [{"op": "diagram", "source": "x" * 20_001}])
    assert dash_fs.search(project, "이름")[0]["kind"] == "card"


def test_a_diagram_is_drawn_in_an_export(project):
    made = make(project)
    done = dash_fs.patch(project, made["id"], made["sha"], [{"op": "diagram", "title": "구조", "source": SOURCE}])
    page = dash_fs.page(project, dash_fs.find(project, made["id"]))
    out = dash_fs.export_cards(project, page["cards"])
    assert out[0]["type"] == "diagram" and out[0]["source"] == SOURCE and out[0]["lang"] == "diagram"
    assert done["sha"] != made["sha"]


def pinned(project, made, view="table"):
    card, found = dash_fs.pin(project, made["id"], made["sha"], entry(), "c1", view, None)
    return card, found


def test_a_card_moves_with_its_sql_and_its_cache_and_both_files_change(project):
    one, two = make(project, "하나"), make(project, "둘")
    card, found = pinned(project, one)
    cache = dashboard.cache_path(project, card["id"])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("{}", encoding="utf-8")
    source, target = dash_fs.move_card(project, one["id"], card["id"], two["id"], found["sha"], two["sha"])
    assert source["cards"] == 0 and target["cards"] == 1
    assert dash_fs.cards_of(project, two["id"])[0]["sql"].startswith("SELECT")  # the SQL went along, on the server
    assert dash_fs.cards_of(project, one["id"]) == [] and cache.exists()  # the cache is the card's, not the dashboard's
    assert source["sha"] == dash_fs.find(project, one["id"])["sha"] and target["sha"] == dash_fs.find(project, two["id"])["sha"]


def test_a_stale_sha_moves_nothing_and_names_the_dashboard(project):
    one, two = make(project, "하나"), make(project, "둘")
    card, found = pinned(project, one)
    before = (dash_fs.find(project, one["id"])["sha"], dash_fs.find(project, two["id"])["sha"])
    with pytest.raises(dash_fs.Changed) as caught:
        dash_fs.move_card(project, one["id"], card["id"], two["id"], "0" * 64, two["sha"])
    assert caught.value.ident == one["id"]
    with pytest.raises(dash_fs.Changed) as caught:
        dash_fs.move_card(project, one["id"], card["id"], two["id"], found["sha"], "0" * 64)
    assert caught.value.ident == two["id"]
    refused(400, "bad_request", dash_fs.move_card, project, one["id"], card["id"], two["id"], None)  # the sha is needed
    assert (dash_fs.find(project, one["id"])["sha"], dash_fs.find(project, two["id"])["sha"]) == before


def test_a_full_target_a_draft_and_the_same_dashboard_refuse(project):
    one, two = make(project, "하나"), make(project, "둘")
    card, found = pinned(project, one)
    refused(400, "bad_request", dash_fs.move_card, project, one["id"], card["id"], one["id"], found["sha"])
    refused(404, "not_found", dash_fs.move_card, project, one["id"], "d" + "0" * 10, two["id"], found["sha"])
    dash_fs.draft_put(project, two["id"], two["sha"], [{"op": "note", "note": "x"}])
    refused(409, "draft", dash_fs.move_card, project, one["id"], card["id"], two["id"], found["sha"])
    dash_fs.draft_delete(project, two["id"])
    filled = dash_fs.patch(project, two["id"], two["sha"], [{"op": "text", "text": f"{i}"} for i in range(24)])
    refused(409, "full", dash_fs.move_card, project, one["id"], card["id"], two["id"], found["sha"])
    assert len(dash_fs.find(project, one["id"])["_doc"]["cards"]) == 1 and filled["cards"] == 24


def test_the_move_route_answers_changed_with_the_server_copy(project):
    from test_dash_api import DASH, new, show
    from test_web import client, post
    with client(project.root.parent) as c:
        one, two = new(c, "하나"), new(c, "둘")
        card, found = pinned(project, {"id": one["id"], "sha": one["sha"]})
        url = f"{DASH}/b/{one['id']}/cards/{card['id']}/move"
        stale = post(c, url, {"sha": "0" * 64, "to": two["id"]})
        assert stale.status_code == 409 and stale.json()["code"] == "changed" and stale.json()["server"]["id"] == one["id"]
        done = post(c, url, {"sha": found["sha"], "to": two["id"], "to_sha": two["sha"]})
        assert done.status_code == 200 and done.json()["to"] == two["id"]
        assert [x["id"] for x in show(c, two["id"])["cards"]] == [card["id"]] and show(c, one["id"])["cards"] == []
        assert "sql" not in json.dumps(show(c, two["id"]))
        assert post(c, url, {"sha": done.json()["sha"], "to": "b" + "0" * 10}).status_code == 404
