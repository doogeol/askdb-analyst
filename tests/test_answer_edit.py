"""Edits affect future questions, without changing the original, query results or other turns."""
from askdb import chats
from askdb.config import Project
from test_web import client, new_chat, post, show
from test_web_visualplan import add


def test_answer_edit_and_revert(tmp_path):
    root = tmp_path / "work"
    project = Project(root / "shop")
    project.init()
    with client(root) as c:
        cid = new_chat(c)
        first = add(root, cid)
        add(root, cid, eid="e2", text="다른 답", digest="다른 답")
        url = f"/api/projects/shop/chats/{cid}/entries/e1/edit"
        store = chats.ChatStore(project)
        original = store.history(cid)
        for bad in ({"text": " "}, {"text": "위조", "sql": "SELECT 2"}, {"text": "널\\0".replace("\\0", "\0")}):
            assert post(c, url, {**bad, "revision": ""}).status_code == 400
        assert post(c, url, {"text": "덮어쓰기"}).status_code == 409
        changed = "분기별 매출을 재확인했습니다."
        got = post(c, url, {"revision": "", "text": changed})
        assert got.status_code == 200, got.text
        assert store.history(cid)[1]["content"] == changed
        entries = show(c, cid)["entries"]
        assert entries[0]["original_text"] == first["text"] and entries[0]["text"] == changed
        assert entries[0]["result"] == first["result"] and entries[0]["sql"] == first["sql"]
        assert entries[1]["text"] == "다른 답"
        assert post(c, url, {"revision": "", "text": "오래된 창"}).status_code == 409
        large = "긴 답변" * 250000
        latest = post(c, url, {"revision": got.json()["revision"], "text": large, "use_for_history": False})
        assert latest.status_code == 200 and store.history(cid) == original
        entry = store.entries(cid)[0]
        assert entry["text"] == large and entry["edit_history"][-1]["text"] == changed
        restored = post(c, url, {"revision": latest.json()["revision"], "restore": True})
        assert restored.status_code == 200 and not restored.json()["edited"]
        assert store.entries(cid)[0]["text"] == first["text"] and store.history(cid) == original
