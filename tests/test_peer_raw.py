"""원본 자료 in a 묶음 (design agent §7.5): what is offered, the confirmed list, masking, caps, and what arrives
on the other PC. Publisher and subscriber in one process (peerfix.Two)."""
import asyncio
import json

import pytest

from askdb import model, peer, peer_copy, peer_raw, peer_shares
from askdb.peer_shares import SharingError
from peerfix import Two

SECRET = "password=hunter2secret"


@pytest.fixture
def two(tmp_path, monkeypatch):
    return Two(tmp_path, monkeypatch)


def run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture
def data(two, tmp_path):
    """The publisher's project with a synced warehouse: a plain folder, a git folder, mail and a masked one."""
    root = tmp_path / "files"
    for name in ("docs", "repo", "mail", "hidden"):
        (root / name).mkdir(parents=True)
    (root / "docs" / "guide.txt").write_text(f"사용 안내\n접속 {SECRET}\n둘째 줄\n", encoding="utf-8")
    (root / "docs" / "sales.csv").write_text(
        f"item,qty,password,note,memo\n가,1,pw1,=1+1,{SECRET}\n나,2,pw2,ok,plain\n다,3,pw3,ok,plain\n", encoding="utf-8")
    (root / "repo" / ".git").mkdir()
    (root / "repo" / "a.txt").write_text("code\n", encoding="utf-8")
    (root / "mail" / "m.eml").write_text("Subject: hi\nFrom: a@b.c\nTo: d@e.f\n\nbody\n", encoding="utf-8")
    (root / "hidden" / "h.txt").write_text("hidden\n", encoding="utf-8")
    project = two.pub.project
    config = {"sources": [
        {"name": "docs", "type": "folder", "path": str(root / "docs"), "drop_columns": ["memo_x"]},
        {"name": "repo", "type": "folder", "path": str(root / "repo")},
        {"name": "mail", "type": "folder", "path": str(root / "mail")},
        {"name": "hidden", "type": "folder", "path": str(root / "hidden"), "masked": True}]}
    project.save(config)
    model.sync(project)
    return project


def add(project, sid, kind, ref):
    shown = peer_raw.preview(project, sid, kind, ref)
    return peer_raw.add(project, sid, {"kind": kind, "ref": ref, "confirm": shown["confirm"]})


def share_of(two, **more):
    with two.theirs():
        return two.pub.make_share(**more)


def test_only_plain_sources_and_their_tables_are_offered(two, data):
    found = peer_raw.options(data)
    sources = {s["ref"]: s for s in found["sources"]}
    assert sources["docs"]["ok"] and sources["docs"]["documents"] == 1
    assert sources["repo"]["reason"] == peer_raw.NOT_REPO and sources["mail"]["reason"] == peer_raw.NOT_MAIL
    assert sources["hidden"]["reason"] == peer_raw.NOT_SECRET
    tables = {t["ref"]: t for t in found["tables"]}
    assert tables["docs__sales"]["ok"] and tables["docs__sales"]["rows"] == 3
    assert all(not t["ok"] for t in tables.values() if t["source"] == "mail")
    made = share_of(two)
    assert made["raw"] == []
    for kind, ref in (("source_docs", "repo"), ("source_docs", "mail"), ("source_docs", "hidden"),
                      ("source_docs", "nothing"), ("table_snapshot", "../x"), ("sql", "docs")):
        with pytest.raises(SharingError):
            peer_raw.preview(data, made["id"], kind, ref)


def test_adding_needs_the_hash_of_the_listed_set(two, data, tmp_path):
    made = share_of(two)
    with pytest.raises(SharingError) as missing:
        peer_raw.add(data, made["id"], {"kind": "source_docs", "ref": "docs"})
    assert missing.value.code == "confirm"
    shown = peer_raw.preview(data, made["id"], "source_docs", "docs")
    assert [f["name"] for f in shown["files"]] == ["guide.txt"] and shown["bytes"] > 0
    (tmp_path / "files" / "docs" / "more.txt").write_text("새 문서\n", encoding="utf-8")
    model.sync(data)
    with pytest.raises(SharingError) as stale:
        peer_raw.add(data, made["id"], {"kind": "source_docs", "ref": "docs", "confirm": shown["confirm"]})
    assert stale.value.code == "stale" and peer_shares.load(data)["shares"][0]["raw"] == []
    add(data, made["id"], "source_docs", "docs")
    with pytest.raises(SharingError) as again:
        add(data, made["id"], "source_docs", "docs")
    assert again.value.code == "exists"
    # a file that arrives later was never listed, so it is not sent
    (tmp_path / "files" / "docs" / "late.txt").write_text("나중 문서\n", encoding="utf-8")
    model.sync(data)
    items = peer_shares.build_items(data, made["id"], peer_shares.Cache())
    assert sorted(i.title for i in items if i.kind == "source_doc") == ["guide.txt", "more.txt"]
    # changing the 묶음 keeps it; marking the source secret stops it
    changed = peer_shares.change(data, made["id"], {"name": "새 이름"})
    assert len(changed["raw"]) == 1
    config = data.load()
    config["sources"][0]["secret"] = True
    data.save(config)
    assert not [i for i in peer_shares.build_items(data, made["id"], peer_shares.Cache()) if i.kind == "source_doc"]
    view = peer_shares.view_share(data, changed)["raw"][0]
    assert view["ok"] is False and view["reason"] == peer_raw.NOT_SECRET


def test_a_table_is_frozen_masked_capped_and_split(two, data, monkeypatch):
    made = share_of(two)
    shown = peer_raw.preview(data, made["id"], "table_snapshot", "docs__sales")
    assert "password" not in shown["columns"] and shown["rows"] == 3 and not shown["rows_cut"]
    entry = add(data, made["id"], "table_snapshot", "docs__sales")
    text = (peer_raw.folder(data, made["id"]) / f"{entry['id']}-0.csv").read_text(encoding="utf-8")
    assert "pw1" not in text and "hunter2secret" not in text and "'=1+1" in text
    # a column masked after the freeze stops the snapshot until it is made again
    config = data.load()
    config["sources"][0]["drop_columns"] = ["note"]
    data.save(config)
    assert not [i for i in peer_shares.build_items(data, made["id"], peer_shares.Cache()) if i.kind == "table"]
    monkeypatch.setattr(peer_raw, "ROW_CAP", 2)
    fresh = peer_raw.refresh(data, made["id"], entry["id"])
    assert fresh["rows"] == 2 and fresh["rows_cut"] and "note" not in fresh["columns"]
    monkeypatch.setattr(peer_shares, "MAX_ITEM", 60)
    monkeypatch.setattr(peer_raw, "ROW_CAP", 100)
    fresh = peer_raw.refresh(data, made["id"], entry["id"])
    assert len(fresh["parts"]) > 1 and all(p["size"] <= 60 for p in fresh["parts"])
    for number in range(len(fresh["parts"])):
        part = (peer_raw.folder(data, made["id"]) / f"{entry['id']}-{number}.csv").read_text(encoding="utf-8")
        assert part.startswith("item,qty")
    peer_raw.remove(data, made["id"], entry["id"])
    assert not list(peer_raw.folder(data, made["id"]).glob("*.csv"))


def test_parts_are_cut_at_lines_and_between_characters():
    assert peer_raw.split(b"aa\nbb\ncc\n", 6) == [b"aa\nbb\n", b"cc\n"]
    parts = peer_raw.split(("가" * 10).encode(), 8)
    assert all(len(p) <= 8 for p in parts) and "".join(p.decode() for p in parts) == "가" * 10


def test_the_other_pc_gets_read_only_masked_files_named_by_ids(two, data):
    async def go():
        made = share_of(two)
        with two.theirs():
            add(data, made["id"], "source_docs", "docs")
            add(data, made["id"], "table_snapshot", "docs__sales")
        sid, _ = await two.subscribe(4, share_=made)
        held = peer_copy.manifest(two.project, sid)
        raw = {i: r for i, r in held.items() if r["kind"] in ("source_doc", "table")}
        assert sorted(r["kind"] for r in raw.values()) == ["source_doc", "table"]
        assert sorted(f for f in two.files(sid) if f.startswith("raw/")) == sorted(
            f"raw/{i}.{'txt' if r['kind'] == 'source_doc' else 'csv'}" for i, r in raw.items())
        everything = "".join((two.project.root / "subscribed" / sid / f).read_text(encoding="utf-8")
                             for f in two.files(sid) if f.startswith("raw/"))
        assert "사용 안내" in everything and "hunter2secret" not in everything and "pw1" not in everything
        manifests = [e for e in two.line.log if e.path.endswith("/manifest")]
        assert manifests and str(data.root) not in json.dumps(list(held.values()), ensure_ascii=False)
        assert all(peer_copy.ITEM_ID.fullmatch(e.path.rsplit("/", 1)[-1]) for e in two.line.log if "/items/" in e.path)

        doc = next(i for i, r in raw.items() if r["kind"] == "source_doc")
        table = next(i for i, r in raw.items() if r["kind"] == "table")
        assert "사용 안내" in (await two.engine.read(two.project, sid, doc))["text"]
        assert "| item | qty |" in (await two.engine.read(two.project, sid, table))["text"]
        # no consent: neither search nor a job reads them
        assert peer_copy.search(two.project, "사용 안내 접속") == []
        two.engine.change(two.project, sid, {"in_search": True, "consent": peer.CONSENT_VERSION})
        assert any("사용 안내" in h["text"] for h in peer_copy.search(two.project, "사용 안내 접속"))

        # never above 구독: a grant of 4 gives no proposal and no write on a raw item
        with two.theirs():
            grant = next(g for g in peer_shares.load(data)["grants"] if g["share"] == made["id"])
            items = peer_shares.build_items(data, made["id"], peer_shares.Cache())
            levels = {i.kind: peer_shares.effective_item(grant, i, two.clock) for i in items}
        assert levels["source_doc"] == levels["table"] == 2 and levels["note"] == 4
        from askdb import peer_send
        with pytest.raises(peer_copy.SubError):
            await peer_send.write_item(two.engine, two.project, sid, doc, {"text": "x", "base_sha": "0" * 64})

        with two.theirs():
            for entry in peer_shares.load(data)["shares"][0]["raw"]:
                peer_raw.remove(data, made["id"], entry["id"])
        await two.pull(sid)
        assert not [f for f in two.files(sid) if f.startswith("raw/")]

    run(go())


def test_revoking_a_view_grant_removes_the_cache(two, data):
    async def go():
        made = share_of(two)
        with two.theirs():
            add(data, made["id"], "source_docs", "docs")
        sid, _ = await two.subscribe(1, share_=made)
        iid = next(i for i, r in peer_copy.manifest(two.project, sid).items() if r["kind"] == "source_doc")
        await two.engine.read(two.project, sid, iid)
        assert f"raw/{iid}.txt" in two.files(sid)
        two.grant(made, 0)
        await two.pull(sid)
        assert not (two.project.root / "subscribed" / sid).exists()

    run(go())


def test_long_documents_become_several_items(two, data, monkeypatch):
    made = share_of(two)
    add(data, made["id"], "source_docs", "docs")
    monkeypatch.setattr(peer_shares, "MAX_ITEM", 16)
    cache = peer_shares.Cache()
    items = [i for i in peer_shares.build_items(data, made["id"], cache) if i.kind == "source_doc"]
    assert len(items) > 1 and len({i.id for i in items}) == len(items)
    text = b"".join(peer_shares.item_data(data, made["id"], i, cache) for i in
                    sorted(items, key=lambda i: int(i.ref.rsplit("/", 1)[1]))).decode()
    assert "사용 안내" in text and "hunter2secret" not in text and all(i.size <= 16 for i in items)


def test_hidden_names_leave_as_numbers(two, data):
    made = share_of(two, hide_sources=True)
    add(data, made["id"], "source_docs", "docs")
    add(data, made["id"], "table_snapshot", "docs__sales")
    items = [i for i in peer_shares.build_items(data, made["id"], peer_shares.Cache())
             if i.kind in ("source_doc", "table")]
    assert not any("guide" in i.title + i.path or "sales" in i.title + i.path for i in items)


def test_the_routes_need_the_confirmation_and_leave_audit_lines(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from askdb import web

    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    home = tmp_path / "ws" / "shop"
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.txt").write_text("안내\n", encoding="utf-8")
    (home / "wiki" / "제품").mkdir(parents=True)
    project = web.Project(home)
    project.save({"sources": [{"name": "docs", "type": "folder", "path": str(tmp_path / "docs")}]})
    model.sync(project)
    made = peer_shares.create(project, {"name": "n", "items": [{"kind": "wiki_folder", "ref": "제품"}]})
    client = TestClient(web.create_app(tmp_path / "ws", 8765, "t" * 32), base_url="http://127.0.0.1:8765")
    client.cookies.set("askdb_8765", "t" * 32)
    head = {"Origin": "http://127.0.0.1:8765"}
    base = f"/api/projects/shop/peer/shares/{made['id']}/raw"
    assert client.get(base + "/options", headers=head).json()["sources"][0]["ok"]
    shown = client.get(base + "/preview?kind=source_docs&ref=docs", headers=head).json()
    assert client.post(base, json={"kind": "source_docs", "ref": "docs"}, headers=head).status_code == 400
    added = client.post(base, json={"kind": "source_docs", "ref": "docs", "confirm": shown["confirm"]}, headers=head)
    assert added.status_code == 200, added.text
    assert client.post(f"{base}/{added.json()['id']}/refresh", json={}, headers=head).status_code == 400  # tables only
    assert client.request("DELETE", f"{base}/{added.json()['id']}", json={}, headers=head).status_code == 200
    assert [line["action"] for line in peer.audit_lines("shop") if line["action"].startswith("raw.")] == \
        ["raw.remove", "raw.add"]
