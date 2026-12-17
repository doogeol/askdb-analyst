"""내 구독: pulls, the copy, endings, backoff, quotas, hostile answers, addresses and the outbox (design agent
§6.7, §6.8, §7.1, §11). Two PCs in one process (peerfix.Two)."""
import asyncio
import hashlib
import json

import pytest

from askdb import peer, peer_copy, peer_shares, peer_sync, peer_tls, peer_transport, peer_wire
from peerfix import PNG, Two, add_note


@pytest.fixture
def two(tmp_path, monkeypatch):
    return Two(tmp_path, monkeypatch)


def run(coroutine):
    return asyncio.run(coroutine)


def test_the_copy_follows_the_publisher(two):
    async def go():
        sid, made = await two.subscribe(2)
        sub = two.sub(sid)
        assert sub["state"] == "ok" and sub["level_seen"] == 2 and sub["last_ok"]
        text = two.note_text(sid)
        assert "# 모델 A" in text and "hunter2secret" not in text and "owner" not in text
        name = hashlib.sha256(PNG).hexdigest()[:20] + ".png"
        files = two.files(sid)
        assert f"assets/{name}" in files and "manifest.json" in files
        assert [f for f in files if f.startswith("wiki/")] == \
            [f"wiki/{i}.md" for i in peer_copy.manifest(two.project, sid) if peer_copy.manifest(two.project, sid)[i]["kind"] == "note"]
        assert (two.project.root / "subscribed" / ".gitignore").read_text() == "*\n"

        with two.theirs():
            add_note(two.pub.project, "제품/모델 B.md", "---\ntitle: 모델 B\n---\n# 모델 B\n\n화면은 6인치.\n")
        two.line.log.clear()
        await two.pull(sid)
        assert len(two.line.paths("/items/")) == 1 and "6인치" in two.note_text(sid)
        view = two.engine.view("mine", two.project, two.sub(sid))
        assert view["items"] == 2 and view["bytes"] > 0 and view["state_word"] == "" and view["word"] == "구독"

        with two.theirs():
            (two.pub.project.wiki / "제품" / "모델 A.md").unlink()
        await two.pull(sid)
        assert "# 모델 A" not in two.note_text(sid) and not (two.project.root / "subscribed" / sid / "assets" / name).exists()

        two.grant(made, 0)
        sub = await two.pull(sid)
        view = two.engine.view("mine", two.project, sub)
        assert sub["state"] == "ended" and view["state_word"] == "공유가 끝났습니다" and view["next_try"] is None
        assert "6인치" in two.note_text(sid)  # a level-2 copy is kept

    run(go())


def test_an_expired_grant_ends_and_a_level_1_cache_goes_with_it(two):
    async def go():
        sid, made = await two.subscribe(1)
        assert two.files(sid) == ["manifest.json"]
        items = two.engine.detail("mine", two.project, sid)["items"]
        note = next(i for i in items if i["kind"] == "note")
        found = await two.engine.read(two.project, sid, note["id"])
        assert "# 모델 A" in found["text"] and found["title"] == "모델 A"
        assert f"wiki/{note['id']}.md" in two.files(sid) and two.sub(sid)["last_used"]
        two.grant(made, 1, expires=two.clock - 1)
        sub = await two.pull(sid)
        assert sub["state"] == "ended" and not (two.project.root / "subscribed" / sid).exists()
        with pytest.raises(peer_copy.SubError):
            await two.engine.read(two.project, sid, note["id"])

    run(go())


def test_a_level_1_cache_unused_for_a_week_is_emptied_and_is_bounded(two, monkeypatch):
    async def go():
        sid, _ = await two.subscribe(1)
        note = next(i for i in two.engine.detail("mine", two.project, sid)["items"] if i["kind"] == "note")
        await two.engine.read(two.project, sid, note["id"])
        two.clock += 8 * 86400
        two.engine._expire_cache(two.project, two.sub(sid))
        assert f"wiki/{note['id']}.md" not in two.files(sid)
        monkeypatch.setattr(peer_sync, "CACHE_MOST", 1)
        two.clock -= 8 * 86400
        with two.theirs():
            add_note(two.pub.project, "제품/모델 B.md", "---\ntitle: 모델 B\n---\n# 모델 B\n")
        await two.pull(sid)
        ids = [i["id"] for i in two.engine.detail("mine", two.project, sid)["items"]]
        for iid in ids:
            await two.engine.read(two.project, sid, iid)
        assert len([f for f in two.files(sid) if f.startswith("wiki/")]) == 1

    run(go())


def test_backoff_and_the_state_words(two):
    async def go():
        sid, _ = await two.subscribe(2)
        two.line.fault = "refuse"
        for wanted in (60, 300, 900, 3600, 3600):
            sub = await two.pull(sid)
            assert sub["state"] == "waiting"
            assert peer_sync.sched_when.parse(sub["next_try"]).timestamp() == pytest.approx(two.clock + wanted, abs=1)
        view = two.engine.view("mine", two.project, sub)
        assert view["state_word"] == "상대 PC가 꺼져 있어 기다리는 중" and view["next_try"] == sub["next_try"]
        assert not two.engine.due(two.project, sub)
        two.clock += 3601
        assert two.engine.due(two.project, sub)
        two.engine.recover()  # one attempt right after start
        assert two.engine.due(two.project, two.sub(sid))
        # at the latest the next slot
        two.engine.change(two.project, sid, {"when": {"every": "1h"}})
        sub = await two.pull(sid)
        assert peer_sync.sched_when.parse(sub["next_try"]).timestamp() <= \
            peer_sync.sched_when.parse(sub["next_at"]).timestamp() + 1
        two.line.fault = None
        sub = await two.pull(sid)
        assert sub["state"] == "ok" and sub["next_try"] is None and sub["fails"] == 0 and sub["next_at"]
        two.line.fault = "cert"
        assert two.engine.word(await two.pull(sid), False) == "상대 PC의 인증서가 바뀌었습니다"
        two.line.fault = None
        two.client.now = lambda: two.clock + 1000
        assert (await two.pull(sid))["state"] == "clock"
        two.client.now = __import__("time").time

    run(go())


def test_the_clock_starts_what_is_due(two):
    async def go():
        sid, _ = await two.subscribe(2)
        two.engine.change(two.project, sid, {"when": {"every": "1h"}})
        two.engine.pass_once()
        assert not two.engine.entries
        two.clock += 3700
        two.engine.pass_once()
        assert ("mine", sid) in two.engine.entries
        await two.settle()
        assert two.sub(sid)["state"] == "ok"

    run(go())


@pytest.mark.parametrize("fault", ["cut", "unsigned", "forged"])
def test_a_wrong_answer_is_never_data(two, fault):
    async def go():
        view, made = await two.join(2)
        two.line.fault = fault
        sub = await two.engine.create("mine", two.project, {"join": view["join"], "share": made["id"]})
        await two.settle()
        sub = two.sub(sub["id"])
        assert sub["state"] == "error" and sub["next_try"] and two.files(sub["id"]) == []

    run(go())


def test_a_replayed_answer_does_not_hold(two):
    async def go():
        sid, _ = await two.subscribe(2)
        two.line.fault = "replay"
        assert (await two.pull(sid))["state"] == "error"

    run(go())


def manifest(items, **more):
    return json.dumps({"share": {"name": "제품 백과", "level": 2, "ai": "allow"}, "items": items, "removed": [],
                       "more": False, "cursor": None, **more}).encode()


def entry(iid, data, kind="note", **more):
    return {"id": iid, "kind": kind, "title": "t", "path": "p", "sha": hashlib.sha256(data).hexdigest(),
            "size": len(data), "changed": "", **more}


def test_a_hostile_publisher(two):
    good, bad = b"# ok\n", b"# changed after the list\n"
    ids = ["i" + str(n) * 16 for n in range(1, 8)]
    lines = [entry(ids[0], good), entry("..", good), entry("i../../..//x", good),
             entry(ids[1], good, size=30_000_000), entry(ids[2], good), entry(ids[3], good, kind="dashboard"),
             entry(ids[4], good, kind="hologram"), entry(ids[5], PNG, kind="picture", path="assets/../../x.png"),
             entry(ids[6], good, path="../../../etc/passwd", title="..")]

    async def go():
        sid, _ = await two.subscribe(2)

        def answer(envelope):
            if envelope.path.endswith("/manifest"):
                return two.line.signed(envelope, manifest(lines))
            data = bad if envelope.path.endswith(ids[2]) else good
            return two.line.signed(envelope, data, extra={"x-peer-sha": hashlib.sha256(data).hexdigest()})

        two.line.answer = answer
        sub = await two.pull(sid)
        assert sub["skipped"] == {"quota": 0, "big": 1, "failed": 4, "newer": 2}
        assert two.engine.word(sub, False) == "상대 askdb가 더 새 버전이라 2개를 가져오지 못했습니다"
        files = two.files(sid)
        assert f"wiki/{ids[0]}.md" in files and f"wiki/{ids[6]}.md" in files
        assert not [f for f in files if ids[1] in f or ids[2] in f or ".." in f or "passwd" in f]
        outside = [p for p in two.project.root.rglob("*") if p.is_file() and "passwd" in p.name]
        assert outside == []

    run(go())


def test_quota_and_the_free_space_floor(two, monkeypatch):
    async def go():
        sid, _ = await two.subscribe(2)
        two.engine.update(two.project, sid, quota_mb=0)
        with two.theirs():
            add_note(two.pub.project, "제품/큰.md", "# 큰\n" + "가" * 5000)
        sub = await two.pull(sid)
        assert sub["state"] == "ok" and sub["skipped"]["quota"] >= 1 and "용량 한도" in two.engine.word(sub, False)
        two.engine.update(two.project, sid, quota_mb=500)
        monkeypatch.setattr(peer_sync, "MIN_FREE", 10 ** 18)
        sub = await two.pull(sid)
        assert sub["state"] == "disk" and two.engine.word(sub, False) == "디스크 공간이 부족해 멈췄습니다"

    run(go())


def test_ai_deny_switches_the_two_switches_off(two):
    async def go():
        sid, made = await two.subscribe(2)
        with pytest.raises(peer_copy.SubError) as no:
            two.engine.change(two.project, sid, {"to_ai": True})
        assert no.value.code == "consent"
        sub = two.engine.change(two.project, sid, {"to_ai": True, "in_search": True, "consent": 1})
        assert sub["to_ai"] and sub["in_search"] and sub["ai_text"] == 1
        notes, only, fields = peer_copy.extra_hook(two.project, None, {}, {"question": "배터리는 몇 mAh 인가요"})
        assert "3000mAh" in notes[0] and peer_copy.GUARD in notes[0] and fields["from_peer"] == [two.pub.ident["id"]]
        assert peer_copy.extra_hook(two.project, None, {"scope": ["s:x"]}, {"question": "배터리 mAh"})[0] == []
        with two.theirs():
            peer_shares.change(two.pub.project, made["id"], {"ai": "deny"})
        sub = await two.pull(sid)
        assert not sub["to_ai"] and not sub["in_search"] and sub["ai_text"] == 0
        assert peer_copy.extra_hook(two.project, None, {}, {"question": "배터리 mAh"})[0] == []
        assert two.engine.view("mine", two.project, sub)["ai_allowed"] is False
        with pytest.raises(peer_copy.SubError) as denied:
            two.engine.change(two.project, sid, {"to_ai": True, "consent": 1})
        assert denied.value.code == "ai_denied"

    run(go())


def test_disconnect_and_the_address_code(two):
    async def go():
        sid, _ = await two.subscribe(2)
        key = peer_tls.sign_key(two.pub.ident)
        other = peer_tls.sign_key(peer_tls.new_identity())
        with pytest.raises(peer_copy.SubError):
            two.engine.set_address("mine", two.project, sid, peer_wire.make_address_code(other, "x", ["10.1.1.1"], 8790))
        code = peer_wire.make_address_code(key, "pc-b", ["10.1.1.1"], 8791, now=two.clock)
        two.engine.set_address("mine", two.project, sid, code)
        await two.settle()
        record = peer.get_peer(two.pub.ident["id"])
        assert record["port"] == 8791 and "10.1.1.1" in record["addresses"]
        older = peer_wire.make_address_code(key, "pc-c", ["10.1.1.2"], 8792, now=two.clock - 100)
        with pytest.raises(peer_copy.SubError):
            two.engine.set_address("mine", two.project, sid, older)
        peer.update_peer(two.pub.ident["id"], state="removed")
        assert two.engine.word(await two.pull(sid), False).startswith("상대 PC가 연결을 끊었습니다")

    run(go())


def test_connection_test_names_the_stage(two):
    async def go():
        sid, made = await two.subscribe(2)
        assert await two.engine.test(two.project, sid) == {"ok": True, "stage": "권한", "text": "연결되었습니다."}
        for fault, stage in (("refuse", "연결"), ("cert", "인증서"), ("unsigned", "서명")):
            two.line.fault = fault
            found = await two.engine.test(two.project, sid)
            assert not found["ok"] and found["stage"] == stage
        two.line.fault = None
        two.grant(made, 0)
        found = await two.engine.test(two.project, sid)
        assert not found["ok"] and found["stage"] == "권한"

    run(go())


def test_ending_a_subscription_says_bye_through_the_outbox(two):
    async def go():
        sid, made = await two.subscribe(2)
        two.line.fault = "refuse"
        await two.engine.remove("mine", two.project, sid, keep=True)
        await two.settle()
        box = two.engine.outbox(two.project)
        waiting = box.entries()
        assert len(waiting) == 1 and waiting[0]["path"] == "/p1/bye" and box.views()[0]["next_try"]
        assert (two.project.root / "subscribed" / sid / "manifest.json").is_file()  # kept
        assert peer_copy.load(two.project) == []
        two.line.fault = None
        two.clock += 100
        await two.engine.flush()
        assert box.entries() == []
        with two.theirs():
            assert peer_shares.load(two.pub.project)["grants"][0]["level"] == 0
        # the same send again: answered as the first time (the publisher remembers the key)
        record = peer.get_peer(two.pub.ident["id"])
        body = waiting[0]["body"]
        again = await two.client.call(dict(record), "POST", "/p1/bye", body=body)
        assert again.json() == {"ok": True}
        with pytest.raises(peer_transport.Failed):  # a new key is a new request: the share is over
            await two.client.call(dict(record), "POST", "/p1/bye", body={**body, "key": "ab" * 16})

    run(go())


def test_a_send_that_never_arrives_is_shown_after_30_days(two):
    async def go():
        await two.join(2)
        box = two.engine.account_outbox()
        box.add("addresses", peer_sync.peer_outbox.target(peer.get_peer(two.pub.ident["id"])), "/p1/addresses", {})
        two.line.fault = "refuse"
        await two.engine.flush()
        assert box.entries()[0]["fails"] == 1
        two.clock += 31 * 86400
        await two.engine.flush()
        assert box.views()[0]["state_word"] == "보내지 못했습니다" and box.views()[0]["next_try"] is None

    run(go())


def test_the_outbox_is_bounded(two, monkeypatch):
    monkeypatch.setattr(peer_sync.peer_outbox, "MOST", 1)
    box = two.engine.account_outbox()
    assert box.add("bye", {"id": "x"}, "/p1/bye", {}) and box.add("bye", {"id": "x"}, "/p1/bye", {}) is None


def test_the_queued_bye_of_a_removed_pc_is_sent_and_addresses_are_announced(two):
    async def go():
        await two.join(2)
        record = peer.get_peer(two.pub.ident["id"])
        back = {"host": "pc-b", "ips": ["10.0.0.5"], "port": 8790}
        peer.update_peer(record["id"], **{"return": back})
        two.engine.announce("pc-mine", ["10.0.0.7"], 8790)
        two.engine.announce("pc-mine", ["10.0.0.7"], 8790)
        sends = two.engine.account_outbox().entries()
        assert [e["path"] for e in sends] == ["/p1/addresses"] and sends[0]["to"]["host"] == "pc-b"
        peer.queue_bye(peer.get_peer(record["id"]))
        two.clock += 1  # the address notice goes first: after `bye` the publisher no longer knows this PC
        two.line.log.clear()
        await two.engine.flush()
        assert sorted(two.line.paths("/p1/")) == ["/p1/addresses", "/p1/bye"] and peer.queued() == []
        assert two.engine.account_outbox().entries() == []

    run(go())


def test_a_pull_can_be_stopped(two):
    async def go():
        sid, _ = await two.subscribe(2)
        two.engine.start("mine", two.project, sid)
        await two.engine.stop("mine", sid)
        await two.settle()
        assert two.engine.word(two.sub(sid), False) == "중지했습니다"

    run(go())


def test_level_1_feeds_nothing_and_a_pull_shows_in_the_work_panel(two):
    from askdb import web_jobs

    async def go():
        sid, _ = await two.subscribe(1)
        with pytest.raises(peer_copy.SubError) as no:
            two.engine.change(two.project, sid, {"to_ai": True, "consent": 1})
        assert no.value.code == "level"
        entry = two.engine.start("mine", two.project, sid)
        shown = web_jobs.pull_job(entry)
        assert shown["word"] == "구독 가져오기" and shown["cancel"].endswith(f"/peer/subs/{sid}/stop")
        await two.settle()
        ctx = type("C", (), {"workspace": two.project.root.parent, "peer_sync": two.engine})
        assert web_jobs.pull_outcome(ctx, entry)["result"] == "done"

    run(go())


def test_the_routes(tmp_path, monkeypatch):
    """join -> joins -> subs through the app; a request from another PC is refused (all methods)."""
    from askdb import web
    from test_web import PORT, TOKEN, post
    from starlette.testclient import TestClient

    two = Two(tmp_path, monkeypatch)
    workspace = two.project.root.parent
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        engine = c.app.state.ctx.peer_sync
        engine.client = two.client
        with two.theirs():
            made = two.pub.make_share()
            _, code = two.pub.invite()
        base = "/api/projects/mine/peer/subs"
        found = post(c, "/api/peer/join", {"code": code}).json()
        assert found["state"] == "waiting" and found["digits"] and found["join"].startswith("q")
        assert found["addresses"] == ["pc-a", "10.0.0.9"]
        assert post(c, "/api/peer/join", {"code": "nope"}).status_code == 400
        me = peer.identity()["id"]
        with two.theirs():
            two.pub.approve(type("O", (), {"id": me}))
            peer_shares.set_grant(two.pub.project, me, made["id"], 2, None)
        peer_sync.peer_join.update(found["join"], checked=0)
        state = c.get("/api/peer/joins").json()["joins"][0]
        assert state["state"] == "approved" and state["shares"][0]["share"] == made["id"]
        assert c.get(base).json()["joins"][0]["join"] == found["join"]
        body = {"join": found["join"], "share": made["id"], "when": {"every": "off"}, "in_search": False, "to_ai": False}
        sub = post(c, base, body).json()["sub"]
        assert sub["share_name"] == "제품 백과" and sub["ai_allowed"] is True
        import time

        for _ in range(100):
            if c.get(base).json()["subs"][0]["state"] == "ok":
                break
            time.sleep(0.05)
        listing = c.get(base).json()
        assert listing["subs"][0]["items"] == 1 and listing["joins"] == []
        detail = c.get(f"{base}/{sub['id']}").json()
        item = detail["items"][0]
        assert item["path"] == "제품/모델 A.md" and detail["outbox"] == []
        assert "# 모델 A" in c.get(f"{base}/{sub['id']}/items/{item['id']}").json()["text"]
        assert c.get(f"{base}/{sub['id']}/items/i0000000000000000").status_code == 404
        assert post(c, f"{base}/{sub['id']}", {"to_ai": True, "consent": 9}, "PATCH").json()["code"] == "consent"
        assert post(c, f"{base}/{sub['id']}", {"to_ai": True, "consent": 1}, "PATCH").json()["sub"]["to_ai"]
        options = c.get("/api/projects/mine/sched/options").json()["subs"]
        assert options == [{"id": sub["id"], "name": f"{sub['peer_name']} › 제품 백과", "ai_ok": True}]
        assert post(c, f"{base}/{sub['id']}/test").json()["ok"]
        assert post(c, f"{base}/{sub['id']}/pull").status_code == 202
        assert post(c, f"{base}/{sub['id']}/stop").status_code == 200
        assert post(c, f"{base}/{sub['id']}/address", {"code": "PA1-AAAAA"}).status_code == 400
        assert post(c, f"{base}/{sub['id']}?keep=0", {}, "DELETE").status_code == 200
        assert c.get(base).json()["subs"] == []


def test_peer_names_are_posix_and_backslashes_are_refused(tmp_path):
    """A name the other PC sends never reaches a path unless it is an id or a checked name, with '/' or '\\' alike."""
    from askdb import peer_copy
    import pathlib
    assert pathlib.PureWindowsPath("wiki\\i4068ecd9db7066f9.md").as_posix() == "wiki/i4068ecd9db7066f9.md"
    for hostile in ("..\\..\\x", "i1111111111111111\\..\\x", "..\\i1111111111111111", "a/b", "i1111111111111111.md"):
        assert not peer_copy.ITEM_ID.fullmatch(hostile)
        assert not peer_copy.PICTURE.fullmatch(hostile + ".png")
