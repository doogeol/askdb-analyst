"""A diagram card (P2 addition to the dashboard contract): {source, lang, title}; text only, capped, escaped in exports."""
import io
import zipfile

import pytest

from askdb import dash_fs
from test_dash_api import DASH, new, post, project, show  # noqa: F401
from test_web import client

BOX = "┌──┐\n│ A│\n└──┘"
FLOW = "graph TD\n  A-->B"


def patch(c, bid, ops):
    return post(c, f"{DASH}/b/{bid}", {"sha": show(c, bid)["sha"], "ops": ops}, method="PATCH")


def test_a_diagram_card_keeps_its_source_and_nothing_else(project):
    with client(project.root.parent) as c:
        a = new(c)
        got = patch(c, a["id"], [{"op": "diagram", "title": "흐름", "source": FLOW, "lang": "mermaid"},
                                 {"op": "diagram", "source": BOX}])
        assert got.status_code == 200, got.text
        cards = got.json()["dashboard"]["cards"]
        assert [(x["type"], x["title"], x["lang"]) for x in cards] == [("diagram", "흐름", "mermaid"), ("diagram", "다이어그램", "diagram")]
        assert cards[0]["source"] == FLOW and (cards[0]["w"], cards[0]["h"]) == (12, 4)  # the P3 default (dash_fs.SIZES)
        # it can be renamed and edited
        done = patch(c, a["id"], [{"op": "card", "id": cards[0]["id"], "title": "새 이름"},
                                  {"op": "diagram", "id": cards[1]["id"], "source": "x", "title": "y"}])
        assert [x["title"] for x in done.json()["dashboard"]["cards"]] == ["새 이름", "y"]
        assert "sql" not in str(done.json()).lower()


@pytest.mark.parametrize("op", [
    {"op": "diagram", "source": ""}, {"op": "diagram", "source": "   "}, {"op": "diagram", "source": 5},
    {"op": "diagram", "source": "x" * (dash_fs.MAX_DIAGRAM + 1)}, {"op": "diagram", "source": "a", "lang": "html"},
    {"op": "diagram", "id": "d0123456789", "source": "a"}])
def test_a_bad_diagram_is_refused_and_nothing_changes(project, op):
    with client(project.root.parent) as c:
        a = new(c)
        before = show(c, a["id"])
        got = patch(c, a["id"], [op])
        assert got.status_code in (400, 404), got.text
        assert show(c, a["id"])["sha"] == before["sha"]


def test_a_stored_diagram_with_sql_is_not_a_dashboard_file():
    doc = {"version": 2, "id": "b0123456789", "title": "t", "created": "2026-01-01", "note": "",
           "cards": [{"id": "d0123456789", "type": "diagram", "w": 6, "h": 4, "title": "x", "source": "a", "sql": "SELECT 1"}]}
    with pytest.raises(ValueError):
        dash_fs.check_doc(doc)
    del doc["cards"][0]["sql"]
    dash_fs.check_doc(doc)


def test_exports_show_the_source_as_text_only(project):
    with client(project.root.parent) as c:
        a = new(c)
        patch(c, a["id"], [{"op": "diagram", "title": "그림", "source": "<script>alert(1)</script>\n" + FLOW}])
        html = c.get(f"{DASH}/b/{a['id']}/export.html").text
        assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
        for kind in ("xlsx", "pptx"):
            assert c.get(f"{DASH}/b/{a['id']}/export.{kind}").status_code == 200
