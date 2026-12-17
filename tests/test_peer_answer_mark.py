"""An answer that used the excerpts of a subscribed copy (내 검색에 포함) is another PC's content: the chat entry is
marked `from_peer` (design agent §8.2, §8.3), and every refusal that follows from the mark applies."""
import pytest

from askdb import chat_share, chats, peer_copy, peer_shares, wiki, wiki_ai, wiki_chat
from askdb.config import Project
from test_web import CHATS, client, copied, new_chat, post, question, scripted, synced  # noqa: F401

PEER = "f" * 16
HIT = {"sub": "s0", "peer": PEER, "from": "옆자리 PC › 제품", "title": "모델", "text": "비밀 본문 3000mAh"}
NOTE = {"folder": "업무 규칙", "title": "배터리", "body": "배터리는 3000mAh 이다."}


def use_peer(monkeypatch, hits):
    monkeypatch.setattr(peer_copy, "search", lambda project, question: list(hits))


def test_an_answer_with_subscribed_excerpts_is_marked_and_names_the_pages(copied, monkeypatch):
    use_peer(monkeypatch, [HIT, {**HIT, "text": "다른 줄"}])
    scripted(monkeypatch, [("report", {"answer": "배터리는 3000mAh 입니다."})])
    with client(copied) as c:
        cid = new_chat(c)
        entry = question(c, "배터리 용량은?", cid)
    assert entry["from_peer"] == [PEER]
    assert entry["peer_used"] == [{"from": "옆자리 PC › 제품", "title": "모델"}]  # names only, once each
    assert "비밀 본문" not in str(entry["peer_used"])


def test_an_answer_without_excerpts_is_not_marked(copied, monkeypatch):
    use_peer(monkeypatch, [])
    scripted(monkeypatch, [("report", {"answer": "모릅니다."})])
    with client(copied) as c:
        entry = question(c, "배터리 용량은?", new_chat(c))
    assert "from_peer" not in entry and "peer_used" not in entry


def test_a_marked_answer_is_refused_by_every_way_out(copied, monkeypatch):
    project = Project(copied / "shop")
    use_peer(monkeypatch, [HIT])
    scripted(monkeypatch, [("report", {"answer": "3000mAh", "wiki_notes": [NOTE]})],
             [("report", {"answer": "그 뒤 질문입니다."})])
    with client(copied) as c:
        cid = new_chat(c)
        first = question(c, "배터리 문서 작성해줘", cid)
        use_peer(monkeypatch, [])  # the next answer has no excerpt of its own, but rests on the earlier one
        second = question(c, "더 알려줘", cid)
        assert "from_peer" not in second
        # a share link of the conversation
        with pytest.raises(chat_share.ShareError) as share:
            chat_share.build(project, cid)
        assert "구독한" in str(share.value)
        assert post(c, f"{CHATS}/{cid}/share/build", {}).status_code >= 400
        # the wiki AI never takes it as a reference
        with pytest.raises(wiki.WikiError) as ref:
            wiki_ai.chat_refs(project, [cid])
        assert ref.value.code == "from_peer"
        # a note made from it keeps the mark, also from the later answer, and is never offered to another PC
        entries = chats.ChatStore(project).entries(cid)
        assert wiki_chat.from_peer(entries, first["id"]) == [PEER]
        assert wiki_chat.from_peer(entries, second["id"]) == [PEER]
        url = f"{CHATS}/{cid}/entries/{first['id']}/wiki-notes"
        made = post(c, url, {"items": [{"n": 1}]}).json()["made"][0]["path"]
    text = (project.wiki / made).read_text(encoding="utf-8")
    assert wiki.split_front(text)[0]["from_peer"] == [PEER]
    assert peer_shares.note_bytes(project, made, False) is None
