"""The Phase 3 routes (docs/agent-contract.md) through the app: the publisher's edit gate with `hub.edit`,
받은 제안, 되돌리기, 확인할 것; the subscriber's proposals, level-4 save and 구독 › section."""
import asyncio
import contextlib
import json
import time

import pytest
from starlette.testclient import TestClient

from askdb import peer, peer_edit, peer_inbox, peer_shares, peer_transport, peer_wire, web, wiki
from peerfix import LocalTransport, Publisher, Two, account_at
from test_web import PORT, TOKEN, post

BASE = "/api/projects/shop/peer"
REL = "제품/모델 A.md"


@contextlib.contextmanager
def app(ws):
    with TestClient(web.create_app(ws, PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


@pytest.fixture
def pub(tmp_path, monkeypatch):
    found = Publisher(tmp_path, monkeypatch)
    peer.save_peer({"id": "a" * 16, "name": "옆자리 PC", "public_key": "x", "state": "active"})
    made = found.make_share()
    peer_shares.set_grant(found.project, "a" * 16, made["id"], 4, None)
    found.made = made
    found.ws = tmp_path / "ws"
    return found


def item(node, pub):
    port = node.port_object()
    listed = port.manifest("a" * 16, pub.made["id"])["items"]
    return next(i for i in listed if i["kind"] == "note")


def body(pub):
    return peer_edit.shared_now(pub.project, pub.made, REL)[1]


def test_the_level_4_write_takes_hub_edit_then_shows_and_undoes(pub):
    with app(pub.ws) as c:
        node = c.app.state.ctx.peer
        found = item(node, pub)
        before = (pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8")
        sent = {"base_sha": found["sha"], "text": body(pub).replace("3000mAh", "7000mAh"), "key": "ab" * 16}
        node.port_object().put_item("a" * 16, pub.made["id"], found["id"], sent)
        assert "7000mAh" in (pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8")
        hub = c.app.state.hubs["shop"]
        assert hub.wiki_index.get("task") is not None and hub.wiki_saved > 0

        hub.sync["running"] = True
        with pytest.raises(peer_wire.Refused) as busy:
            node.port_object().put_item("a" * 16, pub.made["id"], found["id"], {**sent, "key": "cd" * 16})
        assert busy.value.code == "changed"  # a sync is no reason to refuse: the stale page is
        hub.sync["running"] = False

        [edit] = c.get(BASE + "/edits").json()["edits"]
        assert edit["can_undo"] and edit["page"] == REL and edit["name"] == "옆자리 PC"
        assert c.get(BASE + "/edits?peer=other").json() == {"edits": []}
        assert post(c, BASE + "/edits/undo", {"page": REL, "sha": "0" * 64}).json()["code"] == "changed"
        assert post(c, BASE + "/edits/undo", {"page": REL, "sha": edit["sha"]}).json() == {"ok": True}
        assert (pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8") == before


def test_the_inbox_routes_and_the_attention_items(pub):
    with app(pub.ws) as c:
        node = c.app.state.ctx.peer
        found = item(node, pub)
        answer = node.port_object().proposal("a" * 16, pub.made["id"], {
            "item": found["id"], "base_sha": found["sha"], "text": body(pub).replace("3000mAh", "8000mAh"),
            "message": "정정", "key": "ab" * 16})
        pid = answer["id"]
        attention = c.get("/api/projects/shop/agent/attention").json()
        assert [(i["kind"], i["tab"], i["ref"]) for i in attention["items"]] == [("inbox", "share", pid)]
        [listed] = c.get(BASE + "/inbox").json()["proposals"]
        assert listed["id"] == pid and listed["message"] == "정정" and not listed["stale"]
        shown = c.get(f"{BASE}/inbox/{pid}").json()
        assert "8000mAh" in shown["proposed"] and shown["current_sha"] and "hunter2secret" not in json.dumps(shown)
        reply = post(c, f"{BASE}/inbox/{pid}/apply", {"text": shown["proposed"] + "\n내가 더함\n"})
        assert reply.json() == {"ok": True, "page": REL}, reply.text
        text = (pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8")
        assert "8000mAh" in text and "내가 더함" in text and "password=hunter2secret" in text
        assert post(c, f"{BASE}/inbox/{pid}/apply").json()["code"] == "decided"
        assert c.get(f"{BASE}/inbox/nothing").status_code == 404
        assert c.get("/api/projects/shop/agent/attention").json()["items"] == []
        second = node.port_object().proposal("a" * 16, pub.made["id"], {
            "title": "새 노트", "text": "내용", "message": "", "base_sha": "", "key": "cd" * 16})
        assert post(c, f"{BASE}/inbox/{second['id']}/decline", {"reason": "아니요"}).json() == {"ok": True}
        assert c.get(f"{BASE}/inbox/{second['id']}").json()["state"] == "declined"


def test_the_subscribers_routes(tmp_path, monkeypatch):
    two = Two(tmp_path, monkeypatch)
    sid, made = asyncio.run(two.subscribe(4))
    ws = two.project.root.parent
    with app(ws) as c:
        engine = c.app.state.ctx.peer_sync
        engine.client = two.client
        base = "/api/projects/mine/peer"
        [sub] = c.get(base + "/bound").json()["subs"]
        assert sub["id"] == sid and sub["level"] == 4 and sub["items"][0]["kind"] == "note"
        iid = sub["items"][0]["id"]
        found = c.get(f"{base}/subs/{sid}/items/{iid}").json()
        assert found["sha"] and not found["body"].startswith("---") and "pending" not in found

        # the editor may hand back the whole file: its own front matter is taken off
        sent = post(c, f"{base}/subs/{sid}/proposals", {"item": iid, "text": found["text"] + "\n제안\n",
                                                       "message": "m"}).json()
        assert sent["sent"] is True and sent["outbox"]
        [got] = c.get(f"{base}/subs/{sid}/proposals").json()["proposals"]
        assert got["state"] == "waiting" and got["kind"] == "proposal"

        two.line.fault = "refuse"
        saved = post(c, f"{base}/subs/{sid}/items/{iid}",
                     {"text": found["body"].replace("3000mAh", "9000mAh"), "base_sha": found["sha"]}, "PUT").json()
        assert saved["state"] == "queued"
        again = c.get(f"{base}/subs/{sid}/items/{iid}").json()
        assert again["pending"]["state"] == "queued" and "9000mAh" in again["pending"]["text"]
        oid = saved["outbox"]
        assert post(c, f"{base}/subs/{sid}/outbox/{oid}/retry").json() == {"ok": True}
        assert post(c, f"{base}/subs/{sid}/outbox/{oid}", {}, "DELETE").json() == {"ok": True}
        assert post(c, f"{base}/subs/{sid}/outbox/onothing/retry").status_code == 404
        two.line.fault = None
        saved = post(c, f"{base}/subs/{sid}/items/{iid}",
                     {"text": found["body"].replace("3000mAh", "9100mAh"), "base_sha": found["sha"]}, "PUT").json()
        assert saved["state"] == "saved"
        with two.theirs():
            assert "9100mAh" in (two.pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8")
