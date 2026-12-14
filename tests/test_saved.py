"""저장한 질문 (design-ask-dashboard §A3): `boards/saved.json`, its routes, and the backup."""
import json
import os
import stat
import zipfile

import pytest

from askdb import backup, boards, web
from askdb.config import Project
from test_web import client, post

SAVED = "/api/projects/shop/saved"


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def refused(status, code, call, *args):
    with pytest.raises(boards.BoardError) as found:
        call(*args)
    assert (found.value.status, found.value.code) == (status, code)


def test_save_rename_run_and_delete(project):
    assert boards.load_saved(project) == [] and not (project.root / "boards").exists()  # reading writes nothing
    item, new = boards.add_saved(project, "  월별 매출은?\n지역별로  ")
    assert new and item["question"] == "월별 매출은?\n지역별로" and item["title"] == "월별 매출은? 지역별로"
    assert (item["last_run"], item["runs"]) == (None, 0)
    assert boards.add_saved(project, "월별 매출은?\n지역별로") == (item, False)
    assert boards.rename_saved(project, item["id"], " 월  매출 ")["title"] == "월 매출"
    ran = boards.ran_saved(project, item["id"])
    assert ran["runs"] == 1 and ran["last_run"]
    boards.remove_saved(project, item["id"])
    assert boards.load_saved(project) == []
    path = project.root / "boards"
    assert (path / ".gitignore").read_text() == "*\n"
    if os.name != "nt":
        assert stat.S_IMODE((path / "saved.json").stat().st_mode) == 0o600


def test_limits_and_refusals(project, monkeypatch):
    monkeypatch.setattr(boards, "MAX_SAVED", 2)
    for bad in ("", "  ", None, 3, "x" * 4001):
        refused(400, "bad_request", boards.add_saved, project, bad)
    first = boards.add_saved(project, "a")[0]
    boards.add_saved(project, "b")
    refused(409, "full", boards.add_saved, project, "c")
    assert boards.add_saved(project, "a")[1] is False  # already there: not refused at the limit
    for bad in ("", "x" * 81, None):
        refused(400, "bad_request", boards.rename_saved, project, first["id"], bad)
    refused(404, "not_found", boards.rename_saved, project, "s000", "n")
    refused(404, "not_found", boards.remove_saved, project, "s000")


@pytest.mark.parametrize("damaged", ["{", "[]", '{"version": 2, "items": []}', '{"version": 1, "items": [{}]}'])
def test_a_damaged_file_is_refused_and_left_alone(project, damaged):
    boards.folder(project, make=True)
    path = project.root / "boards" / "saved.json"
    path.write_text(damaged, encoding="utf-8")
    refused(409, "damaged", boards.load_saved, project)
    refused(409, "damaged", boards.add_saved, project, "새 질문")
    assert path.read_text(encoding="utf-8") == damaged


def test_the_routes(project):
    with client(project.root.parent) as c:
        assert c.get(SAVED).json() == {"items": []}
        made = post(c, SAVED, {"question": "매출은?"})
        assert made.status_code == 201
        sid = made.json()["item"]["id"]
        assert post(c, SAVED, {"question": "매출은?"}).status_code == 200
        assert post(c, f"{SAVED}/{sid}", {"title": "매출"}, method="PATCH").json()["item"]["title"] == "매출"
        assert post(c, f"{SAVED}/{sid}/ran").json()["item"]["runs"] == 1
        assert [i["title"] for i in c.get(SAVED).json()["items"]] == ["매출"]
        assert post(c, SAVED, {"question": ""}).status_code == 400
        assert post(c, f"{SAVED}/nope", method="DELETE").status_code == 404
        assert post(c, f"{SAVED}/{sid}", method="DELETE").status_code == 200
        assert c.get(SAVED).json() == {"items": []}
    with client(project.root.parent, signed_in=False) as c:
        assert c.get(SAVED).status_code == 401


def test_a_backup_holds_boards_and_a_restore_brings_them_back(project):
    boards.add_saved(project, "매출은?")
    members = [name for name, _, _ in backup._members(project, False)]
    assert "boards/saved.json" in members
    made = backup.create(project, "manual")
    archives = list(project.root.parent.rglob("*.zip"))
    assert archives, made
    with zipfile.ZipFile(archives[0]) as archive:
        assert "shop/boards/saved.json" in archive.namelist()
    backup.restore(project.root.parent, archives[0].name, "shop2")
    assert boards.load_saved(Project(project.root.parent / "shop2"))[0]["question"] == "매출은?"


def test_the_page_runs_a_saved_question_in_a_new_conversation():
    script = (web.STATIC / "saved.js").read_text(encoding="utf-8")
    ask = (web.STATIC / "ask.js").read_text(encoding="utf-8")
    assert '{ type: "chat", parent: null }' in script and "/ask`" in script and "/ran`" in script
    assert '"질문 저장"' in ask and "저장한 질문" in script
    assert 'return reason === "reading" ? READING : "";' in ask  # nothing is made for a question the server refuses


def test_the_bundle_to_move_to_another_pc_holds_boards(project, tmp_path):
    """Saved questions and the index of 정정 go with the project to another PC, owner-only there too."""
    from askdb import corrections

    boards.add_saved(project, "매출은?")
    corrections.record(project, "c1", "e1", "정정/x.md", None)
    bundle = backup.create(project, "export")
    with zipfile.ZipFile(bundle) as archive:
        held = archive.namelist()
    assert {"shop/boards/saved.json", "shop/boards/corrections.jsonl"} <= set(held)
    assert "boards" not in backup._left_out(set(backup.EXPORT_OPTIONS), False)
    other = tmp_path / "other"
    (other / "_backups").mkdir(parents=True)
    (other / "_backups" / bundle.name).write_bytes(bundle.read_bytes())
    assert backup.restore(other, bundle.name, "moved") == 0
    moved = Project(other / "moved")
    assert boards.load_saved(moved)[0]["question"] == "매출은?"
    assert corrections.load(moved)[0]["entry"] == "e1"
    if os.name == "posix":
        assert stat.S_IMODE((moved.root / "boards" / "saved.json").stat().st_mode) == 0o600


def test_a_hand_edited_count_does_not_stop_a_run_being_counted(project):
    item, _ = boards.add_saved(project, "매출은?")
    path = project.root / "boards" / "saved.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"][0]["runs"] = "많이"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert boards.ran_saved(project, item["id"])["runs"] == 1
