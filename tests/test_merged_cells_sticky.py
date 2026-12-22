"""Merged ranges are coordinates over existing table cells, never rich content."""
import pytest

from test_calendar import API, NOTE, SPAN
from test_wiki import client, post, project  # noqa: F401


def span(row=0, col=0, rowspan=2, colspan=2):
    return {"row": row, "col": col, "rowspan": rowspan, "colspan": colspan}


def table(merges):
    return {"type": "table", "rows": [["분기", "", "수량"], ["", "", "001"]], "merges": merges}


def test_sticky_merged_cells_round_trip_across_calendar_and_legacy_edit(project):
    attachment = table([span()])
    with client(project.root.parent) as c:
        saved = post(c, API, {**NOTE, "attachments": [attachment]})
        assert saved.status_code == 200, saved.text
        value = saved.json()
        assert value["attachments"] == [attachment]
        del value["attachments"]
        assert post(c, API, {**value, "pinned": True}).status_code == 200
    with client(project.root.parent) as c:
        for suffix in ("?view=stickies", SPAN):
            assert c.get(API + suffix).json()["entries"][0]["attachments"] == [attachment]


def test_sticky_rejects_bad_merge_geometry_hidden_content_and_unknown_fields(project):
    hidden = table([span()])
    hidden["rows"][1][1] = "보존할 값"
    ragged = table([span()])
    ragged["rows"][1] = [""]
    invalid = [hidden, ragged, table(None), table({}), table([1]), table([{}]),
               table([span(row=True)]), table([span(col=0.0)]), table([span(row=-1)]),
               table([span(colspan=0)]), table([span(1)]), table([span(col=2)]),
               table([span(rowspan=1, colspan=1)]), table([span(), span(colspan=1)]),
               table([{**span(), "style": "color:red"}]), table([span(rowspan=10**15)])]
    with client(project.root.parent) as c:
        for item in invalid:
            assert post(c, API, {**NOTE, "attachments": [item]}).status_code == 400, item
        assert not c.get(API + "?view=stickies").json()["entries"]
