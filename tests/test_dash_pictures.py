"""Related-picture gallery cards in the dashboard tree: migration, checking, pinning and export."""
import os
import time
import base64
import copy
import json

import pytest

from askdb import boardfiles, chats, dash_fs, dashboard, relpics
from askdb.config import Project
from test_web import client, new_chat, post

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
SHA = "a" * 64
ITEM = {"id": "0a1b2c3d4e", "kind": "image", "sha": SHA, "thumb": f"{SHA}.png", "caption": "매출 구조도", "why": "evidence",
        "doc": {"source": "docs", "path": "보고/분기.pptx", "name": "분기"}, "locator": {"page": 3, "unit": "슬라이드"}}


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def answered(project, **item):
    """A stored answer with one related picture and its kept thumbnail: (cid, entry)."""
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    entry = {"id": "e1", "question": "구조는?", "text": "답", "related": [{**ITEM, **item}]}
    store.append(cid, entry)
    (relpics.related_folder(store, cid, make=True) / ITEM["thumb"]).write_bytes(PNG)
    return cid, entry


def old_board(project, cid, entry):
    items = relpics.card_items(entry, None)
    card = {"id": "d0123456789", "title": "관련 그림", "view": relpics.CARD_VIEW, "w": 1,
            "from": {"chat": cid, "entry": "e1"}, "items": items, "question": "구조는?", "created": chats._now()}
    dashboard._store(project, [card])
    return card


def only(project):
    listed = dash_fs.listing(project)["dashboards"]
    assert len(listed) == 1
    return dash_fs.find(project, listed[0]["id"])


def test_an_old_gallery_card_migrates_to_a_pictures_card(project):
    old = old_board(project, *answered(project))
    assert dash_fs.migrate(project) is None
    (card,) = only(project)["_doc"]["cards"]
    assert card["type"] == "pictures" and (card["w"], card["h"]) == (12, 3) and "sql" not in card
    assert (card["id"], card["items"], card["from"]) == (old["id"], old["items"], old["from"])
    assert dash_fs.query_cards(only(project)) == []


def test_check_doc_takes_a_pictures_card_and_refuses_sql_or_bad_items(project):
    good = dash_fs._legacy_card(old_board(project, *answered(project)))
    dash_fs.check_doc(dash_fs.new_doc("t", [good]))
    for change in ({"sql": "SELECT 1"}, {"items": [{"kind": "image"}]}, {"from": None},
                   {"items": [{**good["items"][0], "sql": "SELECT 1"}]}):
        with pytest.raises(ValueError):
            dash_fs.check_doc(dash_fs.new_doc("t", [{**copy.deepcopy(good), **change}]))


def test_export_draws_the_thumbnail_and_words_never_a_path(project):
    old_board(project, *answered(project))
    dash_fs.migrate(project)
    cards = dash_fs.export_cards(project, dash_fs.page(project, only(project))["cards"])
    page = boardfiles.to_html(cards, "대시보드", project=project)
    assert "data:image/png;base64," in page and "매출 구조도" in page and "슬라이드 3" in page
    assert "분기.pptx" not in page and SHA not in page
    words = boardfiles._other(cards[0])
    assert "매출 구조도" in words and "분기.pptx" not in words
    assert boardfiles.to_pptx(cards, "대시보드", "shop")


def test_export_keeps_only_words_for_a_sensitive_or_lost_picture(project):
    cid, entry = answered(project, sensitive=True)
    old_board(project, cid, entry)
    dash_fs.migrate(project)
    shown = dash_fs.page(project, only(project))["cards"]
    page = boardfiles.to_html(dash_fs.export_cards(project, shown), "t", project=project)
    assert "data:image/png" not in page and "민감 자료" in page
    lost = [{**shown[0], "from": {"chat": "../../x", "entry": "e1"}}]
    assert "src" not in dash_fs.export_cards(project, lost)[0]["items"][0]


def test_pin_after_the_tree_exists_lands_in_a_dashboard_file(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    with client(tmp_path / "ws") as api:
        cid = new_chat(api)
        chats.ChatStore(project).append(cid, {"id": "e1", "question": "구조는?", "text": "답", "related": [ITEM]})
        url = f"/api/projects/shop/chats/{cid}/entries/e1/related/pin"
        dash_fs.root(project, make=True)
        first = post(api, url, {})
        assert first.status_code == 201, first.text
        assert first.json()["dashboard_title"] == "대시보드"
        assert not (project.root / "boards" / "dashboard.json").exists()
        other = dash_fs.create(project, "", "둘째")
        later = time.time() + 5  # a Windows file clock may give both files the same tick: 'changed last' is made plain
        os.utime(dash_fs.root(project) / other["path"], (later, later))
        assert post(api, url, {}).json()["dashboard"] == other["id"]  # the one changed last
        named = post(api, url, {"dashboard": first.json()["dashboard"]}).json()
        assert named["dashboard"] == first.json()["dashboard"]
        assert len(dash_fs.find(project, named["dashboard"])["_doc"]["cards"]) == 2
        assert post(api, url, {"dashboard": "../x"}).status_code == 404
        assert post(api, url, {"dashboard": "b0000000000"}).status_code == 404
        for _ in range(dash_fs.MAX_CARDS - 2):
            post(api, url, {"dashboard": named["dashboard"]})
        full = post(api, url, {"dashboard": named["dashboard"]})
        assert full.status_code == 409 and json.loads(full.text)
