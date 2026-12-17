"""Ways out of a marked answer that the first mark missed (security review 0.8.10, design agent §8.2): sending the
whole answer to the wiki, a wiki card or a pinned app on a dashboard, an answer that cites a marked note."""
import pytest

from askdb import boardfiles, chat_share, chats, dash_fs, peer_copy, wiki, wiki_ai, wiki_chat, wiki_fs, wiki_share
from askdb.config import Project
from test_board import answer, seed
from test_dash_app import APP, DASH, new, patch
from test_web import CHATS, client, copied, new_chat, post, question, scripted, synced  # noqa: F401

PEER = "f" * 16
HIT = {"sub": "s0", "peer": PEER, "from": "옆자리 PC › 제품", "title": "모델", "text": "비밀 본문 3000mAh"}


def entry_citing(rel, eid="e1"):
    return {"id": eid, "question": "배터리?", "at": "2026-12-17T00:00:00", "text": "PEERSECRET 3000mAh 입니다.",
            "assumptions": [], "clarification": None, "sql": None, "result": None, "chart": None, "queries": [],
            "tokens": {"in": 0, "out": 0}, "artifact": None, "error": None, "backend": "x", "model": "", "effort": None,
            "seconds": 0.0, "digest": None, "sources": [{"source": wiki.SOURCE, "path": rel}]}


def test_sending_the_whole_answer_to_the_wiki_keeps_the_mark(copied, monkeypatch):
    project = Project(copied / "shop")
    monkeypatch.setattr(peer_copy, "search", lambda project, question: [HIT])
    scripted(monkeypatch, [("report", {"answer": "배터리는 3000mAh 비밀 본문 입니다."})])
    with client(copied) as c:
        cid = new_chat(c)
        entry = question(c, "배터리 용량은?", cid)
        assert entry["from_peer"] == [PEER]
        r = post(c, f"{CHATS}/{cid}/entries/{entry['id']}/wiki-note", {})
        assert r.status_code == 200, r.text
        made = r.json()["path"]
    meta = wiki.split_front((project.wiki / made).read_text(encoding="utf-8"))[0]
    assert meta.get("from_peer") == [PEER]
    with pytest.raises(wiki_share.ShareError):  # and so no link
        wiki_share.build(project, made)


def test_a_dashboard_never_exports_or_shares_a_marked_wiki_page(copied):
    project = Project(copied / "shop")
    rel = wiki_fs.new_page(project, "", "구독 메모", "PEERSECRET 본문 3000mAh\n", {"from_peer": [PEER]})
    plain = wiki_fs.new_page(project, "", "내 메모", "내 본문\n")
    card = {"id": "d1", "type": "wiki", "title": "x", "path": rel, "w": 6, "h": 2}
    with pytest.raises(wiki.WikiError) as caught:
        dash_fs.export_cards(project, [card])
    assert caught.value.code == "from_peer" and caught.value.status == 409
    text, _ = boardfiles.page(dash_fs.export_cards(project, [{**card, "path": plain}]), "보드", (), project, True)
    assert "내 본문" in text


def test_the_dashboard_routes_refuse_a_marked_wiki_card(copied):
    project = Project(copied / "shop")
    rel = wiki_fs.new_page(project, "", "구독 메모", "PEERSECRET 본문\n", {"from_peer": [PEER]})
    with client(copied) as c:
        bid = new(c)
        assert patch(c, bid, [{"op": "wiki", "path": rel}]).status_code == 200
        built = post(c, f"{DASH}/b/{bid}/share/build", {})
        assert built.status_code == 409 and built.json()["code"] == "from_peer"
        assert c.get(f"{DASH}/b/{bid}/export.html").status_code == 409


def test_a_marked_answer_is_not_pinned_as_an_app(copied):
    project = Project(copied / "shop")
    text = f"계산기입니다.\n\n```html\n{APP}\n```\n"
    cid, eid = seed(project, answer(text=text, from_peer=[PEER]))
    other, oeid = seed(project, answer(eid="e2", text=text))
    with client(copied) as c:
        bid = new(c)
        refused = post(c, f"{DASH}/b/{bid}/apps", {"chat": cid, "entry": eid, "n": 0})
        assert refused.status_code == 422 and refused.json()["code"] == "from_peer"
        assert post(c, f"{DASH}/b/{bid}/apps", {"chat": other, "entry": oeid, "n": 0}).status_code == 201


def test_an_app_card_pinned_before_the_mark_is_not_exported(copied):
    project = Project(copied / "shop")
    cid, eid = seed(project, answer(text="x", from_peer=[PEER]))
    card = {"id": "d1", "type": "app", "title": "앱", "from": {"chat": cid, "entry": eid, "n": 0}, "current": ""}
    with pytest.raises(wiki.WikiError) as caught:
        dash_fs.peer_check(project, [card])
    assert caught.value.code == "from_peer"


def test_an_answer_citing_a_marked_page_is_tainted_and_not_shared(copied):
    project = Project(copied / "shop")
    rel = wiki_fs.new_page(project, "", "구독 요약", "PEERSECRET 3000mAh\n", {"from_peer": [PEER]})
    own = wiki_fs.new_page(project, "", "내 요약", "내용\n")
    marks = wiki_ai.peer_marks(project)
    assert wiki_ai.tainted(entry_citing(rel), marks) == [PEER]
    assert wiki_ai.tainted(entry_citing(own), marks) is None
    assert wiki_chat.from_peer([entry_citing(rel)], "e1", project) == [PEER]
    assert wiki_chat.from_peer([entry_citing(rel)], "e1") == []  # without the project only the entry's own mark counts
    with client(copied) as c:
        cid = new_chat(c)
    chats.ChatStore(project).append(cid, entry_citing(rel))
    with pytest.raises(wiki_share.ShareError):
        chat_share.build(project, cid)
    with pytest.raises(wiki.WikiError):
        wiki_ai.chat_refs(project, [cid])
