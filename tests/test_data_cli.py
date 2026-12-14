"""`askdb data show|set` and how `askdb web` hands its argument over (design §8)."""
import json
from pathlib import Path

import pytest

from askdb import backends, cli, location, move, osdep, web

pytestmark = pytest.mark.usefixtures("long_temp_paths_are_fine")


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


def run(*argv) -> None:
    cli.main(list(argv))


def test_data_show_prints_origin(capsys, tmp_path, monkeypatch):
    run("data", "show")
    out = capsys.readouterr().out
    assert "지정 방식: 기본 위치" in out and backends.tilde(str(tmp_path / "projects")) in out  # Windows: under home
    run("data", "show", "--json")
    shown = json.loads(capsys.readouterr().out)
    assert shown["origin"] == "default" and shown["workspace"] == str((tmp_path / "projects").resolve())
    assert shown["state"] == "new" and shown["default"] == shown["workspace"]
    (tmp_path / "chosen").mkdir()
    location.update(workspace=str(tmp_path / "chosen"))
    run("data", "show", "--json")
    assert json.loads(capsys.readouterr().out)["origin"] == "saved"
    monkeypatch.setenv("ASKDB_DATA_DIR", str(tmp_path / "pinned"))
    run("data", "show")
    out = capsys.readouterr().out
    assert "환경 변수 ASKDB_DATA_DIR" in out and "상태: 사용할 수 없음 (missing)" in out


def test_data_set_saves_and_refuses_bad(capsys, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        run("data", "set", "docs")  # not empty: refused, with a suggestion
    out = capsys.readouterr().out
    assert caught.value.code == 1 and "비어 있지 않은 폴더입니다." in out and "askdb-data" in out
    with pytest.raises(SystemExit):
        run("data", "set", str(tmp_path / "no" / "parent"))
    assert location.read()[0]["workspace"] is None and not (tmp_path / "no").exists()
    run("data", "set", "업무 자료")  # a relative name is taken from the current folder; a new folder is made
    chosen = (tmp_path / "업무 자료").resolve()
    assert chosen.is_dir() and location.read()[0]["workspace"] == str(chosen)
    assert location.marker(chosen)["id"] == location.read()[0]["workspace_id"]
    assert "저장 위치를 바꿨습니다" in capsys.readouterr().out
    assert location.resolve(None, False).path == chosen
    with pytest.raises(SystemExit):
        run("data", "set")  # neither a folder nor --default
    run("data", "set", "--default")
    data = location.read()[0]
    assert data["workspace"] is None and data["recent"][0] == str(chosen)
    assert location.resolve(None, False).origin == "default"


def test_data_set_refused_while_server_holds_lock(capsys, tmp_path):
    workspace = tmp_path / "running"
    workspace.mkdir()
    location.update(workspace=str(workspace))
    handle = location.hold(workspace, 8765)
    try:
        with pytest.raises(SystemExit) as caught:
            run("data", "set", str(tmp_path / "other"))
        assert caught.value.code == "askdb가 실행 중입니다. 끄고 다시 실행하세요."
        with pytest.raises(SystemExit) as caught:
            run("data", "set", "--default")
        assert caught.value.code == "askdb가 실행 중입니다. 끄고 다시 실행하세요."
    finally:
        location.release(handle)
    assert location.read()[0]["workspace"] == str(workspace) and not (tmp_path / "other").exists()
    run("data", "set", str(tmp_path / "other"), "--yes")  # the lock is free again
    assert (tmp_path / "other").is_dir()


def test_web_without_argument_uses_resolution(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(web, "serve", lambda argument, *rest: seen.append(argument))
    run("web", "--no-open")
    run("web", "projects", "--no-open")
    assert seen == [None, Path("projects")]
    default = location.resolve(None, False)
    assert (default.origin, default.path) == ("default", (tmp_path / "projects").resolve())
    given = location.resolve(Path("projects"), False)
    assert (given.origin, given.path, given.pinned) == ("cli", (tmp_path / "projects").resolve(), True)
    assert osdep.frozen() is False


# --- move, recover, and the refusal of a moved workspace (design §4.8, §8) ----------------------

def old_place(tmp_path: Path, name: str = "old-data") -> Path:
    """A saved workspace with two projects (one Korean) and a few files."""
    place = location.prepare(location.Place(tmp_path / name, "saved", "new"))
    location.remember(place.path, place.id)
    for item in ("alpha", "베타"):
        folder = place.path / item
        (folder / "chats").mkdir(parents=True)
        (folder / "project.yaml").write_text("sources: []\n", encoding="utf-8")
        (folder / "chats" / "c1.json").write_text('{"q": "안녕"}', encoding="utf-8")
        (folder / "notes.txt").write_bytes(b"hello " * 300)
    return place.path


def files_of(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and not p.name.startswith(".askdb") and not p.name.startswith("이 폴더는")
            and not p.name.endswith(".lock")}


def test_data_move_end_to_end(capsys, tmp_path, monkeypatch):
    source = old_place(tmp_path)
    before = files_of(source)
    target = tmp_path / "new-data"
    handle = location.hold(source, 8765)  # an askdb is running there
    try:
        with pytest.raises(SystemExit) as caught:
            run("data", "move", str(target), "--yes")
        assert caught.value.code == "askdb가 실행 중입니다. 끄고 다시 실행하세요."
    finally:
        location.release(handle)
    monkeypatch.setenv("ASKDB_DATA_DIR", str(source))
    with pytest.raises(SystemExit) as caught:
        run("data", "move", str(target), "--yes")
    assert "ASKDB_DATA_DIR" in str(caught.value.code)
    monkeypatch.delenv("ASKDB_DATA_DIR")
    with pytest.raises(SystemExit) as caught:  # a problem: inside the workspace itself
        run("data", "move", str(source / "alpha" / "inside"), "--yes")
    assert caught.value.code == 1 and "안 됩니다" in capsys.readouterr().out
    assert not target.exists() and location.read()[0]["move"] is None and not location.tombstone(source)
    capsys.readouterr()
    run("data", "move", str(target), "--yes")
    out = capsys.readouterr().out
    assert "복사" in out and "대조" in out and "옮겼습니다. 새 위치:" in out and "이전 폴더는 그대로 있습니다" in out
    saved = location.read()[0]
    assert saved["workspace"] == str(target.resolve()) and saved["move"] is None
    assert saved["previous"]["path"] == str(source) and location.tombstone(source)["to"] == str(target.resolve())
    assert files_of(target) == before and files_of(source) == before  # identical; the old folder is kept
    assert location.resolve(None, False).path == target.resolve()
    # the locks were given back: another move (back again) is possible at once
    run("data", "move", str(tmp_path / "third"), "--yes")
    assert location.read()[0]["workspace"] == str((tmp_path / "third").resolve())
    assert files_of(tmp_path / "third") == before


def test_data_recover_rolls_back(capsys, tmp_path, monkeypatch):
    run("data", "recover")
    assert "끝나지 않은 이동이 없습니다." in capsys.readouterr().out
    source = old_place(tmp_path)
    before = files_of(source)
    target = tmp_path / "half"

    def die(name):
        if name == "verifying":
            raise RuntimeError("the disk went away")

    real = move.rollback
    monkeypatch.setattr(move, "_step", die)
    monkeypatch.setattr(move, "rollback", lambda *args: {"ok": False, "left": []})  # nobody cleaned up: it died
    with pytest.raises(SystemExit) as caught:
        run("data", "move", str(target), "--yes")
    assert caught.value.code == 1
    monkeypatch.setattr(move, "_step", lambda name: None)
    monkeypatch.setattr(move, "rollback", real)
    capsys.readouterr()
    assert location.read()[0]["move"] and (target / location.INCOMING).exists()
    with pytest.raises(SystemExit) as caught:  # asks, does nothing by itself
        run("data", "recover")
    assert "--rollback" in str(caught.value.code) and (target / location.INCOMING).exists()
    run("data", "recover", "--rollback")
    assert "원래대로 되돌렸습니다" in capsys.readouterr().out
    assert not target.exists() and location.read()[0]["move"] is None
    assert files_of(source) == before and location.tombstone(source) is None
    assert location.resolve(None, False).path == source
    run("data", "recover")
    assert "끝나지 않은 이동이 없습니다." in capsys.readouterr().out


def test_cli_refuses_project_of_moved_workspace(capsys, tmp_path):
    source = old_place(tmp_path)
    run("data", "move", str(tmp_path / "moved-to"), "--yes")
    capsys.readouterr()
    moved = (tmp_path / "moved-to").resolve()
    for argv in (("sync", str(source / "alpha")), ("sql", str(source / "alpha"), "select 1"),
                 ("init", str(source / "gamma")), ("ask", str(source / "베타"), "질문")):
        with pytest.raises(SystemExit) as caught:
            run(*argv)
        assert caught.value.code == f"이 폴더는 {moved} 로 옮겨졌습니다. 새 위치의 프로젝트를 지정하세요.", argv
    assert not (source / "gamma").exists() and not (source / "alpha" / "warehouse.duckdb").exists()
    run("init", str(moved / "gamma"))  # the new place is fine
    assert (moved / "gamma" / "project.yaml").exists()
