"""A conversation as a file and as a link from this PC (the chat side of the note share)."""
from __future__ import annotations

import json
from html.parser import HTMLParser

import pytest

from askdb import chat_share, chats, faithful, share, web, wiki_share
from askdb.chats import ChatStore
from tests.test_share_link import API, client, get, only_here, path_of, switch_on, project  # noqa: F401

CHATS = API.rsplit("/wiki", 1)[0] + "/chats"
SECRET = "password=hunter2abcdef"
KEY = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456"


def entry(**fields):
    return {"id": "e1", "question": f"매출은? {SECRET}", "at": "2026-12-11T10:00:00",
            "text": f"## 결과\n\n- 합계 <b>x</b>\n\n```mermaid\ngraph TD; A-->B\n```\n{KEY}",
            "assumptions": ["가정 <i>1</i>"], "clarification": None, "error": None,
            "sql": "select 1 -- api_key=abcdef1234567890abcdef",
            "result": {"columns": ["월", "금액", "passwd"], "rows": [["1월", 100, "x"], ["<2월>", 2500.5, "y"]] * 40,
                       "truncated": False},
            "chart": {"type": "bar", "title": "월별", "x": ["1월", "2월"],
                      "series": [{"name": "금액", "values": [100, 2500.5]}]},
            "images": ["a.png", "b.png"], "backend": "BACKEND-X", "model": "MODEL-X", "seconds": 3,
            "evidence": [{"n": 1, "kind": "file", "source": "SRC-X", "path": "EVID-PATH-X"}],
            "sources": [{"source": "SRC-Y", "path": "SRC-PATH-Y", "lines": "1-2"}],
            "wiki_notes": [{"path": "NOTE-X.md"}], **fields}


def chat(project, title="분기 <보고>", **fields):
    store = ChatStore(project)
    node = store.create("chat", None, title)
    store.append(node["id"], entry(**fields))
    return node["id"]


class Tags(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.tags, self.attrs = [], []
        self.feed(data.decode())

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, n, v or "") for n, v in attrs]


def test_the_file_masks_escapes_and_leaves_out(project):
    cid = chat(project)
    built = chat_share.build(project, cid, True, 10)
    text = built.data.decode()
    for gone in ("hunter2", KEY, "abcdef1234567890abcdef", "BACKEND-X", "MODEL-X", "EVID-PATH-X", "SRC-PATH-Y",
                 "NOTE-X", "a.png", "<script", "<b>x</b>", "<2월>", "분기 <보고>"):
        assert gone not in text, gone
    assert "&lt;2월&gt;" in text and "분기 &lt;보고&gt;" in text and "graph TD" in text and "<svg" in text
    # no app in it: the one policy of a page without a script (faithful.View), and no script at all
    assert text.count('http-equiv="Content-Security-Policy"') == 1 and faithful.View().metas() in text
    assert built.report["policy"] == faithful.View().header_policy() and "script-src 'none'" in built.report["policy"]
    assert "<script" not in text.lower() and "style=" not in text
    found = Tags(built.data)
    assert set(found.tags) <= chat_share.TAGS | {"html", "head", "meta", "title", "style", "body"}
    assert not [a for a in found.attrs if a[1].startswith("on") or a[1] in ("style", "src")]
    r = built.report
    assert (r["rows"], r["cut"], r["charts"], r["sql"], r["photos"], r["diagrams"], r["secret_columns"]) == (10, 70, 1, 1, 2, 1, 1)
    assert r["masks"] >= 3 and "[REDACTED]" in text
    assert built.source_sha == chat_share.source_sha(ChatStore(project).entries(cid))


def test_options_sql_and_rows(project):
    cid = chat(project)
    plain = chat_share.build(project, cid, False, 0)
    text = plain.data.decode()
    assert "select 1" not in text and "<table" not in text and 'class="chart"' not in text  # the diagram stays
    assert plain.report["tables_off"] == 1 and plain.report["sql"] == 0
    assert "<table" in chat_share.build(project, cid, False, 1000).data.decode()
    for bad in (-1, 1001, True, "5", 1.5):
        with pytest.raises(chat_share.ShareError):
            chat_share.build(project, cid, True, bad)


def test_a_missing_empty_or_foreign_chat_is_refused(project, tmp_path):
    with pytest.raises(chats.ChatError) as caught:
        chat_share.build(project, "c0123456789", True, 5)
    assert caught.value.status == 404
    empty = ChatStore(project).create("chat", None, "빈")["id"]
    with pytest.raises(chat_share.ShareError):
        chat_share.build(project, empty, True, 5)
    from askdb.config import Project
    other = Project(tmp_path / "ws" / "other")
    other.init()
    with pytest.raises(chats.ChatError):
        chat_share.build(other, chat(project), True, 5)


def test_the_size_cap(project, monkeypatch):
    cid = chat(project)
    monkeypatch.setattr(chat_share, "MAX_FILE", 1000)
    with pytest.raises(chat_share.ShareError) as caught:
        chat_share.build(project, cid, True, 50)
    assert caught.value.status == 413


def test_the_checker_fails_closed():
    for bad in ("<script>1</script>", '<p onclick="x">a</p>', '<svg viewBox="0 0 1 1" style="a:b"></svg>',
                '<img src="https://x/y.png">', '<svg><use href="#a"/></svg>', '<p class="evil">a</p>'):
        with pytest.raises(chat_share.ShareError):
            chat_share.check(bad)
    chat_share.check(faithful.chart({"type": "bar", "x": ["a", "b"], "series": [{"name": "n", "values": [1, 2]}]}))


def test_links_to_a_chat(project):
    cid, other = chat(project), chat(project, "다른 대화", text="다른 답")
    with client(project) as c:
        port = switch_on(c)
        built = c.post(f"{CHATS}/{cid}/share/build", json={"sql": False, "rows": 10}).json()
        assert built["report"]["sql_on"] is False and built["name"].endswith(".html")
        previewed = c.get(f"{API}/share/builds/{built['build']}").content
        assert b"select 1" not in previewed and "다른 답".encode() not in previewed
        made = c.post(API + "/shares", json={"build": built["build"], "expires": "1d"})
        assert made.status_code == 201, made.text
        sid = made.json()["id"]
        status, _, body = get(port, path_of(made.json()["url"]))
        assert status == 200 and body == previewed
        # the live list names it and the way to stop it is the common one
        links = c.get("/api/share").json()["links"]
        assert [(l["id"], l["kind"], l["title"]) for l in links] == [(sid, "chat", "분기 <보고>")]
        listed = c.get(f"{API}/shares?path=chat:{cid}").json()["links"]
        assert len(listed) == 1 and listed[0]["stale"] is False
        assert c.get(f"{API}/shares?path=chat:{other}").json()["links"] == []
        # the conversation changed: stale; refreshing takes the new preview
        ChatStore(project).append(cid, entry(id="e2", question="또 하나"))
        assert c.get(f"{API}/shares?path=chat:{cid}").json()["links"][0]["stale"] is True
        again = c.post(f"{CHATS}/{cid}/share/build", json={}).json()["build"]
        assert c.post(f"{API}/shares/{sid}/refresh", json={"build": again}).status_code == 200
        assert c.get(f"{API}/shares?path=chat:{cid}").json()["links"][0]["stale"] is False
        status, _, body = get(port, path_of(made.json()["url"]))
        assert "또 하나".encode() in body
        # another conversation's preview cannot replace it
        third = c.post(f"{CHATS}/{other}/share/build", json={}).json()["build"]
        assert c.post(f"{API}/shares/{sid}/refresh", json={"build": third}).status_code == 409
        # a conversation deleted since the preview cannot get a link; a deleted one loses its link at once
        assert c.request("DELETE", f"{CHATS}/{cid}", json={}).status_code == 200
        assert not share.snapshot_path(project, sid).exists()
        assert not c.app.state.sharing.listener.running  # nothing is served any more
        assert c.get("/api/share").json()["links"] == []
        gone = c.post(f"{CHATS}/{other}/share/build", json={}).json()["build"]
        assert c.request("DELETE", f"{CHATS}/{other}", json={}).status_code == 200
        assert c.post(API + "/shares", json={"build": gone, "expires": "1d"}).status_code == 404
        assert c.post(f"{CHATS}/{cid}/share/build", json={}).status_code == 404
        assert c.post(f"{CHATS}/zzz/share/build", json={}).status_code == 404


def test_a_link_to_a_chat_survives_a_note_move_and_ends_with_the_folder(project):
    cid = chat(project)
    with client(project) as c:
        switch_on(c)
        build = c.post(f"{CHATS}/{cid}/share/build", json={}).json()["build"]
        assert c.post(API + "/shares", json={"build": build, "expires": "7d"}).status_code == 201
        share.follow(project, lambda rel: None)  # every note deleted
        assert [r["path"] for r in share.rows(project)] == [f"chat:{cid}"]
        assert share.drop_chats(project, [cid]) == 1 and share.rows(project) == []


def test_the_screens():
    static = web.STATIC
    dialog = (static / "wikishare.js").read_text(encoding="utf-8")
    assert "export function openChatShare" in dialog and "대화 공유" in dialog and "SQL 넣기" in dialog
    assert "app.exportUrl(cid)" in dialog and "app.excelUrl(cid)" in dialog and "내부 데이터" in dialog
    for name, needle in (("ask.js", "openChatShare(app, cid)"), ("explorer.js", "openChatShare(app, id)")):
        assert needle in (static / name).read_text(encoding="utf-8"), name
    assert 'link.kind === "chat"' in (static / "sharesettings.js").read_text(encoding="utf-8")


def test_a_resident_number_is_hidden_everywhere(project):
    cid = chat(project, question="주민 900101-1234567 의 매출", text="본문 800101 2234567 끝",
               result={"columns": ["메모"], "rows": [["9001011234567"]], "truncated": False})
    text = chat_share.build(project, cid, True, 10).data.decode()
    assert "1234567" not in text and "2234567" not in text and text.count("(가린 값)") >= 3
