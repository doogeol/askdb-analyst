"""Project names with spaces (docs/project-names.md): a free display name, a folder id made from it."""
from __future__ import annotations

import json
import subprocess
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml

from askdb import backup, cli, location, projname
from askdb.config import Project
from test_web import client, post

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")


# --- the display name ---------------------------------------------------------------------------

@pytest.mark.parametrize("given, kept", [
    ("내 첫 번째 프로젝트", "내 첫 번째 프로젝트"),
    ("  Sales   Data 2026  ", "Sales Data 2026"),
    ("A B　C", "A B C"),  # no-break and ideographic spaces are plain ones
    (unicodedata.normalize("NFD", "한글 이름"), "한글 이름"),  # macOS gives decomposed Hangul
    ("(주) 매출 & 비용 + 1, v1.2 · 정리", "(주) 매출 & 비용 + 1, v1.2 · 정리"),
    ("プロジェクト", "プロジェクト"), ("Ünïcödé", "Ünïcödé"),
    ("x" * 64, "x" * 64), ("가" * 64, "가" * 64),
])
def test_names_are_kept_normalized(given, kept):
    assert projname.normalize(given) == kept


@pytest.mark.parametrize("given", [
    "", "   ", "x" * 65, "가" * 65, None, 3, "a/b", "a\\b", "a:b", "a*b", "a?b", 'a"b', "a<b", "a>b", "a|b",
    "a\tb", "a\nb", "a\x00b", "a\x7fb", "a​b", "a‮b", "a b", "..", "a..b", "",
])
def test_names_that_cannot_be_used(given):
    with pytest.raises(projname.BadName) as caught:
        projname.normalize(given)
    assert str(caught.value) == projname.MESSAGE and caught.value.code == "bad_name"


# --- the folder id ------------------------------------------------------------------------------

@pytest.mark.parametrize("display, folder", [
    ("내 첫 번째 프로젝트", "내_첫_번째_프로젝트"), ("Sales Data 2026", "Sales_Data_2026"),
    ("A & B (2026).v2", "A_B_2026v2"), ("(주) 매출", "주_매출"), ("shop", "shop"), ("_x_", "_x_"),
    ("プロジェクト", "프로젝트"), ("...", "프로젝트"), ("a" * 64, "a" * 64),
])
def test_the_folder_is_made_from_the_name(display, folder):
    assert projname.make_id(display, []) == folder
    assert projname.ID.fullmatch(folder)


def test_collisions_reserved_names_and_length():
    assert projname.make_id("Sales Data 2026", ["sales_data_2026"]) == "Sales_Data_2026-2"  # any case
    assert projname.make_id("Sales Data 2026", ["sales_data_2026", "SALES_DATA_2026-2"]) == "Sales_Data_2026-3"
    assert projname.make_id(unicodedata.normalize("NFD", "내 자료"), [unicodedata.normalize("NFD", "내_자료")]) == "내_자료-2"
    for reserved in ("CON", "nul", "Com1", "lpt9", "_backups", "_Backups"):
        assert projname.make_id(reserved, []) == f"{reserved}-2"
    long = projname.make_id("b" * 70, ["b" * 64])
    assert long == "b" * 62 + "-2" and len(long) == 64


def test_old_projects_show_their_folder_name(tmp_path):
    old = Project(tmp_path / "shop")
    old.init()
    assert projname.title_of(old.root) == "shop" and "title" not in old.load()
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "project.yaml").write_text("{: nope", encoding="utf-8")
    assert projname.title_of(tmp_path / "broken") == "broken"
    old.save({"title": "a/b", "sources": []})  # edited by hand into something not allowed
    assert projname.title_of(old.root) == "shop"
    old.save({"title": "내 가게", "sources": [{"name": "x"}]})
    projname.set_title(old, "shop")  # back to the folder name: no title kept
    assert old.load() == {"sources": [{"name": "x"}]}


# --- the routes ---------------------------------------------------------------------------------

def test_create_rename_and_list_projects_with_spaces(tmp_path):
    with client(tmp_path) as c:
        made = post(c, "/api/projects", {"name": "  내 첫 번째   프로젝트 "})
        assert made.status_code == 201 and made.json() == {"id": "내_첫_번째_프로젝트", "name": "내 첫 번째 프로젝트"}
        assert post(c, "/api/projects", {"name": "Sales Data 2026"}).json() == {"id": "Sales_Data_2026", "name": "Sales Data 2026"}
        assert post(c, "/api/projects", {"name": "shop"}).json() == {"id": "shop", "name": "shop"}  # a name of before
        assert "title" not in Project(tmp_path / "shop").load()
        assert yaml.safe_load((tmp_path / "Sales_Data_2026" / "project.yaml").read_text(encoding="utf-8")) == {
            "title": "Sales Data 2026", "sources": []}

        refused = post(c, "/api/projects", {"name": "sales data 2026"})  # the same name in another case
        assert refused.status_code == 409 and refused.json()["code"] == "exists"
        for bad in ("a/b", "", "x" * 65, "a\tb", None):
            reply = post(c, "/api/projects", {"name": bad})
            assert reply.status_code == 400 and reply.json()["error"] == projname.MESSAGE, bad
        (tmp_path / "Sales_Data_2027").mkdir()  # a folder that is no project still takes its name
        assert post(c, "/api/projects", {"name": "Sales Data 2027"}).json()["id"] == "Sales_Data_2027-2"

        listed = {p["id"]: p["name"] for p in c.get("/api/status").json()["projects"]}
        assert listed == {"내_첫_번째_프로젝트": "내 첫 번째 프로젝트", "Sales_Data_2026": "Sales Data 2026",
                          "Sales_Data_2027-2": "Sales Data 2027", "shop": "shop"}
        url = f"/api/projects/{quote('내_첫_번째_프로젝트')}"
        assert c.get(url).json()["name"] == "내 첫 번째 프로젝트"
        assert c.get(f"/api/projects/{quote('내 첫 번째 프로젝트')}").status_code == 404  # addresses use the folder

        renamed = post(c, f"{url}/name", {"name": "첫 프로젝트 (2026)"}, "PUT")
        assert renamed.json() == {"id": "내_첫_번째_프로젝트", "name": "첫 프로젝트 (2026)"}
        assert c.get(url).json()["name"] == "첫 프로젝트 (2026)"
        assert (tmp_path / "내_첫_번째_프로젝트").is_dir()  # the folder stays
        assert post(c, f"{url}/name", {"name": "SHOP"}, "PUT").status_code == 409  # another project's name
        assert post(c, f"{url}/name", {"name": "a|b"}, "PUT").status_code == 400
        assert post(c, f"{url}/name", {"name": "첫 프로젝트 (2026)"}, "PUT").status_code == 200  # its own name again
        assert post(c, "/api/projects/shop/name", {"name": "내 가게"}, "PUT").json()["name"] == "내 가게"
        assert post(c, "/api/projects/nothing/name", {"name": "x"}, "PUT").status_code == 404
        assert c.put(f"{url}/name", json={"name": "x"}).status_code == 403  # no Origin, as every change


def settle_restore(c):
    import time

    for _ in range(1000):
        found = c.get("/api/backups").json()
        if not found["restore"]["running"]:
            return found
        time.sleep(0.01)
    raise AssertionError("still running")


def test_backup_and_restore_keep_the_display_name(tmp_path):
    with client(tmp_path) as c:
        made = post(c, "/api/projects", {"name": "Sales Data 2026"}).json()
        written = backup.create(Project(tmp_path / made["id"]), "manual")
        with zipfile.ZipFile(written) as archive:
            manifest = json.loads(archive.read(backup.MANIFEST))
        assert manifest["project"] == "Sales_Data_2026" and manifest["title"] == "Sales Data 2026"
        item = next(i for i in c.get("/api/backups").json()["backups"] if i["file"] == written.name)
        assert item["project"] == "Sales_Data_2026" and item["name"] == "Sales Data 2026"

        assert post(c, "/api/backups/restore", {"file": written.name, "name": "sales data 2026"}).status_code == 409
        reply = post(c, "/api/backups/restore", {"file": written.name, "name": "Sales Data 2026 복원"})
        assert reply.status_code == 202 and reply.json() == {"id": "Sales_Data_2026_복원", "name": "Sales Data 2026 복원"}
        state = settle_restore(c)["restore"]
        assert state["error"] is None and state["name"] == "Sales_Data_2026_복원"
        assert c.get(f"/api/projects/{quote('Sales_Data_2026_복원')}").json()["name"] == "Sales Data 2026 복원"

        # restored under a plain folder name: the backup's own title does not follow
        assert post(c, "/api/backups/restore", {"file": written.name, "name": "plain"}).status_code == 202
        settle_restore(c)
        assert "title" not in Project(tmp_path / "plain").load()
        listed = {p["id"]: p["name"] for p in c.get("/api/status").json()["projects"]}
        assert listed["plain"] == "plain" and listed["Sales_Data_2026"] == "Sales Data 2026"


def test_an_old_backup_without_a_title_restores_under_a_spaced_name(tmp_path):
    old = Project(tmp_path / "shop")
    old.init()
    written = backup.create(old, "manual")
    with zipfile.ZipFile(written) as archive:
        assert "title" not in json.loads(archive.read(backup.MANIFEST))
    backup.restore(tmp_path, written.name, "내_가게", None, "내 가게")
    assert projname.title_of(tmp_path / "내_가게") == "내 가게"
    assert backup.list_backups(tmp_path)[0]["name"] == "shop"


def test_cli_import_takes_a_display_name(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    ws = tmp_path / "My Projects" / "내 자료"  # a workspace whose own path has spaces and Korean
    ws.mkdir(parents=True)
    source = Project(ws / "shop")
    source.init()
    written = backup.create(source, "manual")
    cli.main(["import", str(written), "--name", "가져온 자료 2026", str(ws)])
    said = capsys.readouterr().out
    assert "가져왔습니다: 가져온 자료 2026" in said
    assert projname.title_of(ws / "가져온_자료_2026") == "가져온 자료 2026"
    assert "가져온_자료_2026" in location.projects(ws)
    with pytest.raises(SystemExit):  # the same name again
        cli.main(["import", str(written), "--name", "가져온 자료 2026", str(ws)])


# --- the screen's copy of the rule (askdb/static/projname.js) ------------------------------------

def test_the_screen_rule_matches_the_server(tmp_path):
    if not JSC.is_file():
        pytest.skip("no JavaScriptCore here")
    module = Path(projname.__file__).parent / "static" / "projname.js"
    names = ["내 첫 번째 프로젝트", "Sales Data 2026", "A & B (2026).v2", "(주) 매출", "_x_", "プロジェクト", "...",
             "  a   b  ", "a b", "a/b", "a\tb", "a..b", "x" * 65, "가" * 64, "a​b", ""]
    script = tmp_path / "check.mjs"
    script.write_text(f"import {{ folderOf, nameProblem, normalizeName }} from {json.dumps(str(module))};\n"
                      f"const names = {json.dumps(names)};\n"
                      "print(JSON.stringify(names.map((n) => [normalizeName(n), folderOf(n), nameProblem(n) === ''])));\n",
                      encoding="utf-8")
    done = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    for name, (normal, folder, ok) in zip(names, json.loads(done.stdout)):
        try:
            expected_ok, expected = True, projname.normalize(name)
        except projname.BadName:
            expected_ok, expected = False, None
        assert ok == expected_ok, name
        if expected_ok:
            assert normal == expected and folder == projname.id_stem(expected), name
