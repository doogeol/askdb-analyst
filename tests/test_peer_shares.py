"""묶음, grants, the item table and the masked bytes that leave."""
import json

import pytest

from askdb import peer_shares, wiki, wiki_fs
from peerfix import add_note, make_workspace

FAR = 4_000_000_000


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    return make_workspace(tmp_path / "ws")


def make(project, items=(("wiki_folder", "제품"),), **more):
    return peer_shares.create(project, {"name": "n", "items": [{"kind": k, "ref": r} for k, r in items], **more})


def items(project, made):
    return peer_shares.build_items(project, made["id"], peer_shares.Cache())


def test_only_known_kinds_and_places_that_exist(project):
    assert make(project)["id"][0] == "h"
    for kind, ref in (("wiki_folder", ""), ("wiki_folder", "없는 폴더"), ("wiki_folder", "../.."),
                      ("wiki_note", "index.md"), ("wiki_note", "제품/없다.md"), ("report", "r0000000000"),
                      ("chat", "x"), ("wiki_folder", "assets")):
        with pytest.raises(peer_shares.SharingError):
            make(project, ((kind, ref),))
    with pytest.raises(peer_shares.SharingError) as refused:
        make(project, (("dashboard", "b123"),))
    assert "대시보드" in str(refused.value)
    with pytest.raises(peer_shares.SharingError):
        peer_shares.create(project, {"name": " ", "items": [{"kind": "wiki_folder", "ref": "제품"}]})
    with pytest.raises(peer_shares.SharingError):
        make(project, ai="maybe")


def test_what_is_never_an_item(project):
    add_note(project, "제품/동료.md", "---\ntitle: 동료\nfrom_peer: [abc]\n---\n남의 글\n")
    add_note(project, "제품/버림.md", "---\ntitle: 버림\nstatus: rejected\n---\n글\n")
    add_note(project, "제품/깨짐.md", "---\ntitle: [\n---\n글\n")
    add_note(project, ".trash/x/제품/지움.md", "지운 글\n")
    (project.local / "wiki-drafts").mkdir(parents=True)
    wiki_fs.draft_put(project, "제품/모델 A.md", "0" * 64, "편집 중인 비밀 초안")
    found = items(project, make(project))
    assert sorted(i.title for i in found if i.kind == "note") == ["모델 A"]
    assert "편집 중인" not in b"".join(peer_shares.item_data(project, make(project)["id"], i, peer_shares.Cache())
                                      for i in found).decode("utf-8", "replace")


def test_the_bytes_of_a_note_are_masked_and_reduced(project):
    made = make(project)
    note = next(i for i in items(project, made) if i.kind == "note")
    picture = next(i for i in items(project, made) if i.kind == "picture")
    text = peer_shares.item_data(project, made["id"], note, peer_shares.Cache()).decode()
    assert "hunter2secret" not in text and "owner" not in text and "sha256" not in text
    assert "title: 모델 A" in text and "status: reviewed" in text and "2026-12-01" in text
    assert f"![그림](assets/{picture.title})" in text and "다른문서.md" not in text and "라벨" in text
    assert "manuals/a.txt" in text  # shown unless the 묶음 hides file names
    assert note.path == "제품/모델 A.md" and picture.path.startswith("assets/")
    hidden = make(project, hide_sources=True)
    again = next(i for i in items(project, hidden) if i.kind == "note")
    text = peer_shares.item_data(project, hidden["id"], again, peer_shares.Cache()).decode()
    assert "manuals" not in text and '1. 자료 1 1~3행: "배터리는 3000mAh"' in text


def test_item_ids_are_stable_per_path_and_a_gone_path_is_a_tombstone(project):
    made = make(project)
    first = {i.path: i.id for i in items(project, made)}
    peer_shares.gone(project, made["id"], list(first.values()))
    assert {i.path: i.id for i in items(project, made)} == first
    (project.wiki / "제품" / "모델 A.md").rename(project.wiki / "제품" / "모델 B.md")
    now = items(project, made)
    old = first["제품/모델 A.md"]
    assert old not in [i.id for i in now]
    assert old in peer_shares.gone(project, made["id"], [i.id for i in now])


def test_grants_expire_end_and_lower_single_items(project):
    made = make(project)
    grant = peer_shares.set_grant(project, "a" * 16, made["id"], 2, 2000.0)
    assert peer_shares.live(grant, 1999) and not peer_shares.live(grant, 2000)
    assert not peer_shares.live(grant, float("inf"))  # a clock that is not believed ends everything
    assert peer_shares.live({**grant, "expires": None}, FAR)
    item = "i" + "0" * 16
    assert peer_shares.effective({**grant, "max_level_items": {item: 1}}, item, 100) == 1
    assert peer_shares.effective({**grant, "max_level_items": {item: 4}}, item, 100) == 2
    assert peer_shares.revoke_peer(project, "a" * 16) == [made["id"]]
    assert peer_shares.load(project)["grants"][0]["level"] == 0
    for bad in (5, -1, "2", True):
        with pytest.raises(peer_shares.SharingError):
            peer_shares.set_grant(project, "a" * 16, made["id"], bad, None)


def test_expiry_choices(project):
    assert peer_shares.expiry_of("7d", 1000) == 1000 + 7 * 86400
    assert peer_shares.expiry_of("90d", 1000) == 1000 + 90 * 86400
    assert peer_shares.expiry_of("none", 1000) is None and peer_shares.expiry_of(None, 1000) is None
    for bad in ("1y", 10, "x"):
        with pytest.raises(peer_shares.SharingError):
            peer_shares.expiry_of(bad, 1000)


def test_delete_drops_the_grants_and_a_damaged_book_is_refused(project):
    made = make(project)
    peer_shares.set_grant(project, "a" * 16, made["id"], 1, None)
    peer_shares.delete(project, made["id"])
    assert peer_shares.load(project)["grants"] == []
    peer_shares.path(project).write_text("{", encoding="utf-8")
    with pytest.raises(peer_shares.SharingError):
        peer_shares.create(project, {"name": "n", "items": [{"kind": "wiki_folder", "ref": "제품"}]})
    assert peer_shares.path(project).read_text() == "{"


def test_preview_is_the_exact_bytes(project):
    made = make(project)
    shown = peer_shares.preview(project, made["id"])
    assert [i["kind"] for i in shown["items"]] == ["note", "picture"]
    assert "hunter2secret" not in shown["sample"]["text"] and shown["sample"]["title"] == "모델 A"
    view = peer_shares.view_share(project, made)
    assert view["items"] == [{"kind": "wiki_folder", "ref": "제품", "title": "제품", "ok": True}] and view["raw"] == []
    assert "제품/모델 A.md" in peer_shares.pick(project)["wiki_notes"]
    assert wiki.sha(b"x")


def test_a_report_leaves_as_masked_data_not_as_a_page(project):
    from openpyxl import Workbook

    from askdb import reports

    rid = "r" + "1" * 10
    project.root.joinpath("boards").mkdir()
    project.root.joinpath("boards", "reports.json").write_text(json.dumps({"version": 1, "items": [
        {"id": rid, "title": "주간 매출", "every": "daily", "at": "07:00", "weekday": None, "cards": "all",
         "formats": ["html", "xlsx"], "paused": False}]}), encoding="utf-8")
    made = make(project, (("report", rid),))
    assert peer_shares.view_share(project, made)["items"][0]["ok"] is False and items(project, made) == []
    folder = reports.folder_of(project, rid) / "20261201-070000"
    folder.mkdir(parents=True)
    book = Workbook()
    book.active.append(["매출", 12, "password=hunter2secret", None])
    book.save(folder / "report.xlsx")
    (folder / "report.html").write_text("<script>x</script>", encoding="utf-8")
    reports.write_state(project, {rid: {"next": "2026-12-02T07:00:00", "unseen": 0, "history": [
        {"stamp": "20261201-070000", "at": "2026-12-01T07:00:00", "files": ["report.html", "report.xlsx"]}]}})
    found = items(project, made)
    assert [i.kind for i in found] == ["report"] and found[0].title == "주간 매출"
    data = peer_shares.item_data(project, made["id"], found[0], peer_shares.Cache())
    parsed = json.loads(data)
    assert parsed["sheets"][0]["rows"][0][:2] == ["매출", 12] and b"hunter2secret" not in data and b"<script" not in data
