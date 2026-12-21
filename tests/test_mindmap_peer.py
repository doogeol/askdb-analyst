"""A map never carries another PC's shared text into an ordinary note: the rules of the wiki AI (`from_peer`) hold
for every way a map is built, widened, rebuilt or written out as a note."""
import asyncio

import pytest

from askdb import chats, mindmap as m, mindmap_ai as ai, wiki, wiki_ai
from test_mindmap_ai import NOTE, add, fake, build  # noqa: F401
from test_mindmap_web import B, client, post, project  # noqa: F401

PEER = "f" * 16


def mark(project, rel, peers=(PEER,)):
    path = project.wiki / rel
    path.write_text(f"---\nfrom_peer: [{', '.join(peers)}]\n---\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert rel in wiki_ai.peer_pages(project)


def talk(project, entries):
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    for entry in entries:
        store.append(cid, entry)
    return store, cid


def test_a_marked_note_is_refused_by_name_and_left_out_of_a_folder_and_the_wiki(project):
    plain = add(project, "평범", "# 평범\n\n## 하나\n본문\n")
    theirs = add(project, "남의 것", "# 남의 것\n\n## 둘\n다른 PC 의 본문\n")
    mark(project, theirs)
    with pytest.raises(wiki.WikiError) as refused:
        ai.units_of(project, {"type": "notes", "paths": [plain, theirs]})
    assert refused.value.code == "from_peer" and refused.value.status == 422
    assert str(refused.value) == wiki_ai.FROM_PEER_NOTE.format(title="남의 것")
    units, _ = ai.units_of(project, {"type": "wiki"})
    paths = {u["page"]["path"] for u in units if u.get("page")}
    assert plain in paths and theirs not in paths
    assert "다른 PC" not in str([u["text"] for u in units])
    with pytest.raises(wiki.WikiError):
        ai.build_outline(project, {"type": "notes", "paths": [theirs]}, None)


def test_a_chat_or_an_answer_resting_on_another_pc_is_refused(project):
    theirs = add(project, "남의 것", "# 남의 것\n\n## 둘\n다른 PC 의 본문\n")
    mark(project, theirs)
    good = {"id": "e" + "1" * 15, "question": "하나?", "text": "하나입니다."}
    own = {"id": "e" + "2" * 15, "question": "둘?", "text": "둘입니다.", "from_peer": [PEER]}
    cites = {"id": "e" + "3" * 15, "question": "셋?", "text": "셋입니다.", "sources": [{"source": wiki.SOURCE, "path": theirs}]}
    store, cid = talk(project, [good, own, cites])
    for entry in (own, cites):
        with pytest.raises(wiki.WikiError) as refused:
            ai.units_of(project, {"type": "answer", "cid": cid, "eid": entry["id"]}, store)
        assert refused.value.code == "from_peer"
    with pytest.raises(wiki.WikiError) as refused:
        ai.units_of(project, {"type": "chat", "cid": cid}, store)
    assert refused.value.code == "from_peer"
    assert ai.units_of(project, {"type": "answer", "cid": cid, "eid": good["id"]}, store)[0]
    assert ai.chat_units(project, cid, store, good["id"])[0]


def test_a_rebuild_and_an_expand_go_through_the_same_check(project, fake):
    page = add(project, "영업 계획", NOTE)
    tree = m.clean({"title": "계획", "from": {"type": "notes", "paths": [page]}, "root": {"label": "계획", "children": [
        {"label": "목표", "sources": [{"kind": "page", "path": page, "heading": "목표"}]}]}})[0]
    assert ai.unit_pool(project, tree, tree["root"]["children"][0]["id"])   # fine while the note is ordinary
    mark(project, page)
    with pytest.raises(wiki.WikiError) as refused:
        ai.unit_pool(project, tree, tree["root"]["children"][0]["id"])
    assert refused.value.code == "from_peer"
    with pytest.raises(wiki.WikiError) as refused:
        build(project, tree["from"])
    assert refused.value.code == "from_peer"
    assert not fake.prompts   # nothing of it reached the model


def test_a_marked_note_makes_no_new_note(project, fake):
    plain = add(project, "평범", NOTE)
    theirs = add(project, "남의 것", NOTE)
    saved_plain = ai.save_new(project, "평범 지도", "", m.clean({"title": "t", "from": {"type": "notes", "paths": [plain]}, "root": {
        "label": "t", "children": [{"label": "가지"}]}})[0])
    saved_theirs = ai.save_new(project, "남의 지도", "", m.clean({"title": "t", "from": {"type": "notes", "paths": [theirs]}, "root": {
        "label": "t", "children": [{"label": "가지"}]}})[0])
    mark(project, saved_theirs["path"])
    mark(project, theirs)
    tree = {"title": "t", "from": {"type": "notes", "paths": [theirs]}, "root": {"label": "t", "children": [{"label": "가지"}]}}
    with client(project.root.parent) as c:
        node = m.clean(tree)[0]["root"]["children"][0]["id"]
        for body in ({"title": "x", "path": saved_theirs["path"], "n": 0}, {"title": "x", "tree": tree}):
            got = post(c, B + "/note", body)
            assert got.status_code == 422 and got.json()["code"] == "from_peer", got.text
        for body in ({"path": saved_theirs["path"], "n": 0, "node": node}, {"tree": tree, "node": node}):
            got = post(c, B + "/outline", body)
            assert got.status_code == 422 and got.json()["code"] == "from_peer", got.text
        ok = post(c, B + "/note", {"title": "정상", "path": saved_plain["path"], "n": 0})
        assert ok.status_code == 201, ok.text
