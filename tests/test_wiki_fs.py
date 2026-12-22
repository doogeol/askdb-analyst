"""The wiki's folders, notes and trash (design wiki editor §2, §6.5, §10). Real temporary folders;
no model, no network. Drafts (`test_drafts_are_kept_swept_and_private`) come with the editor."""
import json
import os
import re
import unicodedata
from pathlib import Path

import pytest

from askdb import osdep, wiki, wiki_fs
from askdb.config import Project

LINKS = pytest.mark.skipif(osdep.WINDOWS, reason="symlinks need a privilege")


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "p")
    project.init()
    return project


@pytest.fixture
def outside(tmp_path):
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "victim.md").write_text("그대로", encoding="utf-8")
    return folder


def rels(project):
    return [p.rel for p in wiki.pages(project)]


def sha_of(project, rel):
    return wiki.sha((project.wiki / rel).read_bytes())


def meta_of(project, rel):
    return wiki.split_front((project.wiki / rel).read_text(encoding="utf-8"))[0]


def built(project, *titles, kind="term"):
    """Pages as a build writes them (`built_from`, `auto_sha`, `sources`), in the kind's folder."""
    spec = {"kind": kind, "key": "k", "body": "composed", "tentative": False,
            "sources": [{"source": "s", "path": "p.md", "lines": "1-2", "sha256": "x"}],
            "block": lambda link: "AI가 쓴 내용이다.\n"}
    wiki.write_pages(project, [{**spec, "title": t, "key": f"k-{t}"} for t in titles], True, set())
    return [f"{wiki.FOLDERS[kind]}/{wiki.file_name(t)}.md" for t in titles]


def error(function, *args, **given):
    with pytest.raises(wiki.WikiError) as caught:
        function(*args, **given)
    return caught.value


def refused(code, function, *args, **given):
    exc = error(function, *args, **given)
    assert exc.code == code, (exc.code, str(exc))
    return exc


def snapshot(root):
    return sorted((p.relative_to(root).as_posix(), p.read_bytes() if p.is_file() else None)
                  for p in root.rglob("*"))


# --- names ------------------------------------------------------------------------------------

@pytest.mark.parametrize("segment, code", [
    ("영업_자료", None), (unicodedata.normalize("NFD", "한글"), None), ("a b", "bad_name"), ("", "bad_name"),
    ("a" * 61, "bad_name"), ("CON", "reserved")])
def test_names_follow_file_name(segment, code):
    if code is None:
        assert wiki_fs.check_name(segment, top=True) == wiki.nfc(segment) == wiki.file_name(segment)
    else:
        refused(code, wiki_fs.check_name, segment, True)


def test_reserved_names_are_refused(project):
    for name in ("terms", "Rules", "ASSETS", "index", ".trash", "nul", ".hidden"):
        refused("reserved", wiki_fs.check_name, name, True)
    assert wiki_fs.check_name("terms", top=False) == "terms"  # only at the top of `wiki/`
    for name in ("assets", "Terms", "INDEX"):
        refused("reserved", wiki_fs.new_folder, project, "", name)
    assert wiki_fs.new_folder(project, "", ".trash") == "trash"  # askdb builds the name itself
    assert wiki_fs.tree(project)[-1] == {"path": "trash", "system": False}


def test_depth_and_length_limits(project):
    one = wiki_fs.new_folder(project, "", "a")
    two = wiki_fs.new_folder(project, one, "b")
    three = wiki_fs.new_folder(project, two, "c")
    assert three == "a/b/c"
    refused("too_deep", wiki_fs.new_folder, project, three, "d")
    assert wiki_fs.new_note(project, three, "깊은 노트") == "a/b/c/깊은_노트.md"  # pages may sit at level 3
    long = wiki_fs.new_folder(project, "", "x" * 50)
    deeper = wiki_fs.new_folder(project, long, "y" * 50)
    refused("too_long", wiki_fs.new_folder, project, deeper, "z" * 40)
    refused("too_long", wiki_fs.new_note, project, deeper, "n" * 40)
    refused("bad_name", wiki_fs.new_note, project, "", "   ")
    refused("bad_name", wiki_fs.new_note, project, "", "가" * 121)


def test_collisions_fold_case_and_nfc(project):
    assert wiki_fs.new_folder(project, "", "Abc") == "Abc"
    assert wiki_fs.new_folder(project, "", "abc") == "abc-2"
    (project.wiki / unicodedata.normalize("NFD", "한글")).mkdir()
    assert wiki_fs.new_folder(project, "", "한글") == "한글-2"
    assert wiki_fs.new_note(project, "Abc", "Memo") == "Abc/Memo.md"
    assert wiki_fs.new_note(project, "Abc", "memo") == "Abc/memo-2.md"
    assert wiki_fs.new_note(project, "Abc", "MEMO") == "Abc/MEMO-3.md"
    refused("exists", wiki_fs.rename, project, "Abc/memo-2.md", "page", "MEMO", sha_of(project, "Abc/memo-2.md"))
    refused("exists", wiki_fs.rename, project, "Abc", "folder", "ABC-2")
    (project.wiki / "Abc" / "x").mkdir()  # a folder and a page may share a name
    assert wiki_fs.new_note(project, "Abc", "x") == "Abc/x.md"


def test_a_case_only_rename_is_allowed(project):
    wiki_fs.new_folder(project, "", "abc")
    note = wiki_fs.new_note(project, "abc", "memo")
    done = wiki_fs.rename(project, "abc", "folder", "ABC")
    assert done["path"] == "ABC" and [p.name for p in project.wiki.iterdir() if p.name != ".gitignore"] == ["ABC"]
    done = wiki_fs.rename(project, "ABC/memo.md", "page", "MEMO", sha_of(project, "ABC/memo.md"))
    assert done["path"] == "ABC/MEMO.md" and [p.name for p in (project.wiki / "ABC").iterdir()] == ["MEMO.md"]
    assert wiki_fs.tree(project)[-1]["path"] == "ABC" and note == "abc/memo.md"


# --- locating ---------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["..", "%2e%2e", "/outside/victim.md", "C:/outside/victim.md",
                                  "노트\\..\\victim.md", "노트/\x00.md", "assets/x.md", ".trash/x.md"])
def test_a_request_cannot_leave_the_wiki(project, outside, path):
    wiki_fs.new_note(project, "", "하나")
    (project.wiki / "assets").mkdir()
    (project.wiki / "assets" / "x.md").write_text("x", encoding="utf-8")
    (project.wiki / ".trash").mkdir()
    (project.wiki / ".trash" / "x.md").write_text("x", encoding="utf-8")
    before = snapshot(project.wiki.parent.parent)
    for want in ("page", "folder"):
        exc = refused("not_found", wiki_fs.locate, project, path, want)
        assert "assets" not in str(exc) and "휴지통" not in str(exc)  # it does not say why
    for call in (lambda: wiki_fs.delete(project, path, "page"), lambda: wiki_fs.delete(project, path, "folder"),
                 lambda: wiki_fs.rename(project, path, "page", "새"), lambda: wiki_fs.move(project, path, "folder", ""),
                 lambda: wiki_fs.new_note(project, path, "t"), lambda: wiki_fs.pin(project, path, True)):
        assert error(call).status in (400, 404)
    assert snapshot(project.wiki.parent.parent) == before and (outside / "victim.md").read_text("utf-8") == "그대로"


@LINKS
def test_links_and_junctions_are_not_followed(project, outside):
    wiki_fs.new_folder(project, "", "노트")
    (outside / "x.md").write_text("바깥", encoding="utf-8")
    (project.wiki / "노트" / "link").symlink_to(outside, target_is_directory=True)
    (project.wiki / "노트" / "s.md").symlink_to(outside / "victim.md")
    for path, want in (("노트/link", "folder"), ("노트/link/x.md", "page"), ("노트/s.md", "page")):
        refused("not_found", wiki_fs.locate, project, path, want)
    for call in (lambda: wiki_fs.delete(project, "노트/s.md", "page"), lambda: wiki_fs.duplicate(project, "노트/s.md"),
                 lambda: wiki_fs.move(project, "노트/link", "folder", ""),
                 lambda: wiki_fs.new_note(project, "노트/link", "침입")):
        assert error(call).code == "not_found"
    assert rels(project) == [] and [f["path"] for f in wiki_fs.tree(project)][-1] == "노트"
    assert sorted(p.name for p in outside.iterdir()) == ["victim.md", "x.md"]


@LINKS
def test_a_linked_folder_on_the_way_is_refused(project, outside):
    (outside / "노트.md").write_text("바깥", encoding="utf-8")
    (project.wiki).mkdir()
    (project.wiki / "외부").symlink_to(outside, target_is_directory=True)
    (project.wiki / "terms").symlink_to(outside, target_is_directory=True)
    wiki_fs.new_folder(project, "", "안")
    for call in (lambda: wiki_fs.new_note(project, "외부", "t"), lambda: wiki_fs.new_folder(project, "외부", "f"),
                 lambda: wiki_fs.move(project, "안", "folder", "외부"), lambda: wiki_fs.locate(project, "외부/노트.md", "page")):
        refused("not_found", call)
    assert error(wiki_fs.new_note, project, "terms", "t").status == 400  # a linked kind folder: folder_for refuses
    assert sorted(p.name for p in outside.iterdir()) == ["victim.md", "노트.md"]
    assert [f["path"] for f in wiki_fs.tree(project)][4:] == ["안"]


def test_only_listed_entries_are_reached(project):
    wiki_fs.new_note(project, "", "하나")
    (project.wiki / "stray.md").write_text("x", encoding="utf-8")
    (project.wiki / ".git").mkdir()
    (project.wiki / ".git" / "a.md").write_text("x", encoding="utf-8")
    (project.wiki / "노트" / ".hidden.md").write_text("x", encoding="utf-8")
    (project.wiki / "노트" / "dir.md").mkdir()
    for path, want in (("stray.md", "page"), (".git", "folder"), (".git/a.md", "page"), ("노트/.hidden.md", "page"),
                       ("노트/dir.md", "page"), ("노트/하나.md", "folder"), ("노트", "page"), ("노트/없음.md", "page"),
                       ("index.md", "page"), ("terms", "folder"), ("노트/하나.txt", "page")):
        refused("not_found", wiki_fs.locate, project, path, want)
    found = wiki_fs.locate(project, unicodedata.normalize("NFD", "노트/하나.md"), "page")  # compared as NFC
    assert found == project.wiki / "노트" / "하나.md"
    assert wiki_fs.locate(project, "", "folder") == project.wiki


# --- listing ----------------------------------------------------------------------------------

def put(project, rel, text="# 제목\n"):
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_people_folders_are_listed_after_the_four(project):
    for rel in ("sources/s.md", "terms/b.md", "terms/a.md", "노트/z.md", "노트/영업/b.md", "노트/영업/a.md",
                "노트/가/나/다/too_deep.md", "노트/가/나/ok.md", "가나/c.md", "index.md", ".trash/x/y.md",
                "assets/z.md", "topics/t.md", "rules/r.md"):
        put(project, rel)
    assert rels(project) == ["index.md", "terms/a.md", "terms/b.md", "rules/r.md", "topics/t.md", "sources/s.md",
                             "가나/c.md", "노트/z.md", "노트/가/나/ok.md", "노트/영업/a.md", "노트/영업/b.md"]
    assert [p.folder for p in wiki.pages(project)] == ["index", "terms", "terms", "rules", "topics", "sources",
                                                       "가나", "노트", "노트/가/나", "노트/영업", "노트/영업"]


def test_an_old_wiki_lists_as_before(project):
    for rel in ("terms/b.md", "terms/a.md", "rules/r.md", "sources/s.md", "topics/t.md", "terms/.h.md", "terms/n.txt",
                "terms/sub/y.md", "stray.md"):
        put(project, rel, "# " + rel + "\n")
    put(project, "index.md", "# 목차\n")
    expected = ["index.md", "terms/a.md", "terms/b.md", "rules/r.md", "topics/t.md", "sources/s.md"]
    assert rels(project) == expected
    assert [p.kind for p in wiki.pages(project)] == ["index", "term", "term", "rule", "topic", "source"]
    assert [p.folder for p in wiki.pages(project)] == ["index", "terms", "terms", "rules", "topics", "sources"]
    assert not wiki.newer(project.wiki, 4_000_000_000) and wiki.newer(project.wiki, 0)
    # index.md of such a wiki: the same lines as before notes existed, and no section for notes
    (project.wiki / "index.md").unlink()
    assert wiki.write_index(project) is True
    block = wiki.split_block(wiki.split_front((project.wiki / "index.md").read_text(encoding="utf-8"))[2])[2]
    word = "직접 쓴 문서"
    assert block == "\n".join([
        "# 목차", "", "## 용어", f"- [terms/a.md](terms/a.md) · {word}", f"- [terms/b.md](terms/b.md) · {word}", "",
        "## 규칙", f"- [rules/r.md](rules/r.md) · {word}", "", "## 주제", f"- [topics/t.md](topics/t.md) · {word}", "",
        "## 자료 개요", f"- [sources/s.md](sources/s.md) · {word}", ""])


def test_notes_have_kind_note(project):
    put(project, "노트/a.md", "# 노트\n")
    put(project, "노트/b.md", "---\ntitle: 규칙인 노트\nkind: rule\n---\n본문\n")
    put(project, "terms/c.md", "# 용어\n")
    kinds = {p.rel: p.kind for p in wiki.pages(project)}
    assert kinds == {"노트/a.md": "note", "노트/b.md": "rule", "terms/c.md": "term"}
    page = wiki.find(project, "노트/a")
    assert (page.kind, page.folder, page.origin, page.status, page.tags) == ("note", "노트", "human", "draft", [])


def test_empty_folders_are_in_the_tree(project):
    assert [f["path"] for f in wiki_fs.tree(project)] == ["terms", "rules", "topics", "sources"]
    assert all(f["system"] for f in wiki_fs.tree(project))
    wiki_fs.new_folder(project, "", "빈 폴더")
    wiki_fs.new_folder(project, "빈_폴더", "안쪽")
    assert wiki_fs.tree(project)[4:] == [{"path": "빈_폴더", "system": False}, {"path": "빈_폴더/안쪽", "system": False}]
    assert wiki.pages(project) == []


def test_newer_sees_a_deep_page(project):
    deep = wiki_fs.new_note(project, wiki_fs.new_folder(project, wiki_fs.new_folder(project, "", "a"), "b"), "깊이")
    path = project.wiki / deep
    os.utime(path, (1000, 1000))
    assert not wiki.newer(project.wiki, 1000) and wiki.newer(project.wiki, 999)
    assert wiki.read_page(deep, path).mtime == 1000


# --- operations -------------------------------------------------------------------------------

def test_new_note_and_folder(project):
    first = wiki_fs.new_note(project, "", "첫  노트")
    assert first == "노트/첫_노트.md"
    text = (project.wiki / first).read_text(encoding="utf-8")
    assert re.fullmatch(r"---\n\{title: 첫 노트, status: draft, updated: '\d{4}-\d\d-\d\d'\}\n---\n# 첫 노트\n", text), text
    assert meta_of(project, first) == {"title": "첫 노트", "status": "draft", "updated": wiki.dt.date.today().isoformat()}
    assert wiki.find(project, first).title == "첫 노트"
    folder = wiki_fs.new_folder(project, "", "영업 자료")
    assert folder == "영업_자료" and (project.wiki / folder).is_dir()
    note = wiki_fs.new_note(project, folder, "3분기 회의")
    assert note == "영업_자료/3분기_회의.md" and wiki.find(project, note).title == "3분기 회의"
    assert wiki_fs.new_note(project, folder, "3분기 회의") == "영업_자료/3분기_회의-2.md"
    refused("not_found", wiki_fs.new_note, project, "없는_폴더", "x")
    assert (project.wiki / ".gitignore").read_text() == "*\n"


def test_new_note_in_a_system_folder_takes_its_kind(project):
    rel = wiki_fs.new_note(project, "terms", "새 용어")
    assert rel == "terms/새_용어.md" and meta_of(project, rel)["kind"] == "term"
    page = wiki.find(project, rel)
    assert (page.kind, page.origin, page.status) == ("term", "human", "draft")
    assert wiki_fs.new_note(project, "sources", "x") == "sources/x.md"


def test_no_folder_inside_a_system_folder(project):
    for parent in ("terms", "rules", "topics", "sources"):
        refused("system", wiki_fs.new_folder, project, parent, "x")
    assert not (project.wiki / "terms" / "x").exists()


def test_rename_page_keeps_content_and_sets_title(project):
    rel = wiki_fs.new_note(project, "", "옛 제목")
    path = project.wiki / rel
    path.write_text(path.read_text(encoding="utf-8") + "본문 [[링크]]\n\n- [ ] 할 일\n", encoding="utf-8")
    before = wiki.read_page(rel, path)
    done = wiki_fs.rename(project, rel, "page", "새  제목", sha_of(project, rel))
    assert done == {"path": "노트/새_제목.md", "changed": [], "failed": []}
    assert not path.exists()
    after = wiki.read_page(done["path"], project.wiki / done["path"])
    assert after.title == "새 제목" and after.before == before.before.replace("# 옛 제목", "# 새 제목") and after.meta["status"] == "draft"
    assert wiki_fs.rename(project, done["path"], "page", "새 제목", None, dry=True)["path"] == done["path"]
    assert wiki_fs.rename(project, done["path"], "page", "또 다른", sha_of(project, done["path"]), dry=True)["path"] \
        == "노트/또_다른.md" and (project.wiki / done["path"]).exists()  # a dry run writes nothing
    refused("bad_name", wiki_fs.rename, project, done["path"], "page", " ")
    refused("bad_request", wiki_fs.rename, project, done["path"], "thing", "x")


def test_rename_of_a_built_page_keeps_the_file_and_adds_an_alias(project):
    (rel,) = built(project, "순매출")
    page = wiki.read_page(rel, project.wiki / rel)
    done = wiki_fs.rename(project, rel, "page", "순수 매출", wiki.sha(page.raw))
    assert done["path"] == rel and (project.wiki / rel).exists()
    after = wiki.read_page(rel, project.wiki / rel)
    assert after.title == "순수 매출" and after.aliases == ["순매출"]
    assert after.owned and after.meta["built_from"] == page.meta["built_from"] and after.block == page.block
    # the build still finds its page by the old title
    spec = {"kind": "term", "title": "순매출", "key": "k-순매출", "body": "composed", "tentative": False,
            "sources": [], "block": lambda link: "AI가 쓴 내용이다.\n"}
    counts = wiki.write_pages(project, [spec], True, set())
    assert counts["new"] == 0 and rels(project) == [rel]


def test_rename_refuses_a_taken_name(project):
    a, b = wiki_fs.new_note(project, "", "가"), wiki_fs.new_note(project, "", "나")
    before = snapshot(project.wiki)
    refused("exists", wiki_fs.rename, project, a, "page", "나", sha_of(project, a))
    assert snapshot(project.wiki) == before
    wiki_fs.new_folder(project, "", "x")
    wiki_fs.new_folder(project, "", "y")
    refused("exists", wiki_fs.rename, project, "x", "folder", "y")
    wiki_fs.new_note(project, "y", "가")
    refused("exists", wiki_fs.move, project, a, "page", "y", sha_of(project, a))
    assert b == "노트/나.md" and (project.wiki / a).exists()


def test_move_page_and_folder(project):
    wiki_fs.new_folder(project, "", "보관")
    note = wiki_fs.new_note(project, "", "메모")
    sub = wiki_fs.new_folder(project, "노트", "하위")
    inner = wiki_fs.new_note(project, sub, "안쪽")
    done = wiki_fs.move(project, note, "page", "보관", sha_of(project, note))
    assert done == {"path": "보관/메모.md", "changed": [], "failed": []}
    assert wiki_fs.move(project, "노트/하위", "folder", "보관", dry=True)["path"] == "보관/하위"
    assert (project.wiki / "노트" / "하위").is_dir()
    assert wiki_fs.move(project, "노트/하위", "folder", "보관")["path"] == "보관/하위"
    assert rels(project) == ["보관/메모.md", "보관/하위/안쪽.md"] and inner == "노트/하위/안쪽.md"
    assert wiki_fs.move(project, "보관/하위", "folder", "")["path"] == "하위"  # to the top
    assert wiki_fs.move(project, "하위", "folder", "")["path"] == "하위"  # where it is
    refused("bad_target", wiki_fs.move, project, "보관/메모.md", "page", "", sha_of(project, "보관/메모.md"))
    # depth: a folder with two levels below cannot go to level 2
    deep = wiki_fs.new_folder(project, wiki_fs.new_folder(project, "", "p"), "q")
    wiki_fs.new_folder(project, deep, "r")
    refused("too_deep", wiki_fs.move, project, "p", "folder", "보관")
    assert wiki_fs.move(project, "p/q", "folder", "보관")["path"] == "보관/q"


def test_a_folder_cannot_move_into_itself(project):
    top = wiki_fs.new_folder(project, "", "위")
    below = wiki_fs.new_folder(project, top, "아래")
    for target in (top, below):
        refused("bad_target", wiki_fs.move, project, top, "folder", target)
    assert wiki_fs.move(project, below, "folder", "")["path"] == "아래"
    assert sorted(p.name for p in project.wiki.iterdir() if not p.name.startswith(".")) == ["아래", "위"]


def test_a_built_page_cannot_leave_its_folder(project):
    (rel,) = built(project, "순매출")
    wiki_fs.new_folder(project, "", "밖")
    before = snapshot(project.wiki)
    sha = sha_of(project, rel)
    exc = refused("system", wiki_fs.move, project, rel, "page", "밖", sha)
    assert str(exc) == "AI가 만든 문서는 제자리에 둡니다. 복사본을 만들어 옮기세요."
    refused("system", wiki_fs.move, project, rel, "page", "rules", sha)
    assert snapshot(project.wiki) == before
    assert wiki_fs.move(project, rel, "page", "terms", sha)["path"] == rel  # staying is no move


def test_moving_into_a_system_folder_sets_kind(project):
    note = wiki_fs.new_note(project, "", "메모")
    done = wiki_fs.move(project, note, "page", "rules", sha_of(project, note))
    assert done["path"] == "rules/메모.md" and meta_of(project, done["path"])["kind"] == "rule"
    assert wiki.find(project, done["path"]).kind == "rule" and not (project.wiki / note).exists()
    again = wiki_fs.move(project, done["path"], "page", "terms", sha_of(project, done["path"]))
    assert meta_of(project, again["path"])["kind"] == "term"
    wiki_fs.new_folder(project, "", "집")
    back = wiki_fs.move(project, again["path"], "page", "집", sha_of(project, again["path"]))
    assert "kind" not in meta_of(project, back["path"]) and wiki.find(project, back["path"]).kind == "note"
    refused("system", wiki_fs.move, project, "집", "folder", "terms")


def test_duplicate_drops_ownership(project):
    (rel,) = built(project, "순매출")
    path = project.wiki / rel
    path.write_text(path.read_text(encoding="utf-8").replace("status: draft", "status: reviewed"), encoding="utf-8")
    wiki.write_index(project)
    copy = wiki_fs.duplicate(project, rel)
    assert copy == "terms/순매출_(사본).md"
    original, again = wiki.read_page(rel, path), wiki.read_page(copy, project.wiki / copy)
    assert again.title == "순매출 (사본)" and again.status == "draft" and original.status == "reviewed"
    for key in ("built_from", "auto_sha", "sources", "aliases"):
        assert key not in again.meta
    assert wiki.MARK in again.raw.decode() and again.block == original.block and not again.owned
    assert again.origin == "human" and again.meta["kind"] == "term"
    assert wiki_fs.duplicate(project, rel) == "terms/순매출_(사본)-2.md"
    refused("system", wiki_fs.duplicate, project, "index.md")


def test_system_folders_and_index_cannot_be_changed(project):
    built(project, "순매출")
    wiki.write_index(project)
    assert (project.wiki / "index.md").exists()
    before = snapshot(project.wiki)
    for kind in ("terms", "rules", "topics", "sources"):
        refused("not_found" if not (project.wiki / kind).is_dir() else "system", wiki_fs.rename, project, kind,
                "folder", "x")
        refused("not_found" if not (project.wiki / kind).is_dir() else "system", wiki_fs.delete, project, kind, "folder")
    refused("system", wiki_fs.move, project, "terms", "folder", "")
    sha = sha_of(project, "index.md")
    for call in (lambda: wiki_fs.rename(project, "index.md", "page", "x", sha), lambda: wiki_fs.delete(project, "index.md", "page", sha),
                 lambda: wiki_fs.move(project, "index.md", "page", "terms", sha)):
        refused("system", call)
    assert snapshot(project.wiki) == before
    refused("not_found", wiki_fs.delete, project, "assets", "folder")
    assert error(wiki_fs.delete, project, "", "folder").code == "system"


# --- trash ------------------------------------------------------------------------------------

def test_delete_moves_to_trash_and_restore_brings_back(project):
    folder = wiki_fs.new_folder(project, "", "영업")
    notes = [wiki_fs.new_note(project, folder, t) for t in ("가", "나", "다")]
    single = wiki_fs.new_note(project, "", "혼자")
    before = {rel: (project.wiki / rel).read_bytes() for rel in (*notes, single)}
    one = wiki_fs.delete(project, single, "page", sha_of(project, single))
    all_three = wiki_fs.delete(project, folder, "folder")
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", one) and rels(project) == []
    assert not (project.wiki / folder).exists() and wiki_fs.tree(project)[4:] == [{"path": "노트", "system": False}]
    held = wiki_fs.trash(project)
    assert held["unused"] == {"count": 0, "bytes": 0} and {i["id"] for i in held["items"]} == {one, all_three}
    assert [i["id"] for i in held["items"]] == sorted([one, all_three], reverse=True)
    by_id = {i["id"]: i for i in held["items"]}
    assert by_id[all_three] | {"deleted_at": ""} == {"id": all_three, "path": "영업", "type": "folder", "title": "영업",
                                                    "deleted_at": "", "pages": 3,
                                                    "bytes": sum(len(before[n]) for n in notes)}
    assert by_id[one]["path"] == single and by_id[one]["type"] == "page" and by_id[one]["pages"] == 1
    info = json.loads((project.wiki / ".trash" / one / "item.json").read_text(encoding="utf-8"))
    assert set(info) == {"version", "rel", "type", "title", "deleted_at", "pages", "bytes"} and info["version"] == 1
    assert (project.wiki / ".trash" / one / "payload" / "혼자.md").read_bytes() == before[single]
    assert wiki_fs.restore(project, all_three) == "영업" and wiki_fs.restore(project, one) == single
    assert {rel: (project.wiki / rel).read_bytes() for rel in (*notes, single)} == before
    assert wiki_fs.trash(project)["items"] == [] and list((project.wiki / ".trash").iterdir()) == []
    refused("not_found", wiki_fs.restore, project, one)


def test_restore_to_a_taken_name_adds_a_suffix(project):
    folder = wiki_fs.new_folder(project, "", "영업")
    note = wiki_fs.new_note(project, folder, "메모")
    first = wiki_fs.delete(project, note, "page", sha_of(project, note))
    again = wiki_fs.new_note(project, folder, "메모")
    assert again == note and wiki_fs.restore(project, first) == "영업/메모-2.md"
    gone = wiki_fs.delete(project, folder, "folder")
    wiki_fs.new_folder(project, "", "영업")
    assert wiki_fs.restore(project, gone) == "영업-2"
    # the parents that are missing are made again
    deep = wiki_fs.new_folder(project, wiki_fs.new_folder(project, "", "a"), "b")
    inner = wiki_fs.new_note(project, deep, "x")
    token = wiki_fs.delete(project, inner, "page", sha_of(project, inner))
    wiki_fs.delete(project, "a", "folder")
    assert wiki_fs.restore(project, token) == "a/b/x.md" and (project.wiki / "a" / "b" / "x.md").is_file()


@pytest.mark.parametrize("kind, status", [("term", "draft"), ("topic", "reviewed"), ("rule", "rejected"),
                                          ("source", "draft")])
def test_built_page_goes_to_trash_with_history_and_can_be_restored_or_purged(project, kind, status):
    from askdb import share, wiki_history

    (rel,) = built(project, "순매출", kind=kind)
    file = project.wiki / rel
    page = wiki.read_page(rel, file)
    file.write_text(wiki.rewrite(page, {**page.meta, "status": status}), encoding="utf-8")
    before = file.read_bytes()
    sha = sha_of(project, rel)
    assert meta_of(project, rel)["built_from"] and wiki.find(project, rel).status == status
    assert wiki_history.keep_text(project, rel, "이전 글")
    history = wiki_history.listing(project, rel)
    sid, _ = share.create(project, rel, b"<p>page</p>", sha, "1d")
    wiki_fs.pin(project, rel, True)
    wiki_fs.draft_put(project, rel, sha, "저장하지 않은 글")

    refused("stale", wiki_fs.delete, project, rel, "page", "0" * 64)
    assert file.read_bytes() == before and wiki_fs.trash(project)["items"] == []
    token = wiki_fs.delete(project, rel, "page", sha)
    assert not file.exists() and wiki_fs.trash(project)["items"][0]["id"] == token
    assert wiki_fs.pins(project) == [] and wiki_fs.draft_info(project, rel) is None
    assert wiki_history.listing(project, rel) == []
    assert not share.snapshot_path(project, sid).exists() and share.rows(project) == []
    file.parent.rmdir()  # restore can re-create a missing system directory, too
    assert wiki_fs.restore(project, token) == rel
    assert file.read_bytes() == before and wiki_history.listing(project, rel) == history

    token = wiki_fs.delete(project, rel, "page", sha)
    wiki_fs.purge(project, token)
    assert not file.exists() and wiki_fs.trash(project)["items"] == []
    assert not (project.wiki / "index.md").exists()


def test_delete_and_restore_do_not_overwrite_an_edited_index(project):
    (rel,) = built(project, "순매출")
    assert wiki.write_index(project)
    index = project.wiki / "index.md"
    original = index.read_bytes().replace(b"# ", b"# Custom ", 1)
    index.write_bytes(original)
    assert not wiki.find(project, "index.md").owned
    token = wiki_fs.delete(project, rel, "page", sha_of(project, rel))
    assert index.read_bytes() == original
    assert wiki_fs.restore(project, token) == rel and index.read_bytes() == original


def test_locked_index_does_not_hide_a_completed_delete_or_restore(project, monkeypatch):
    (rel,) = built(project, "새 노트")
    assert wiki.write_index(project)
    write = wiki.write_file

    def locked(file, data):
        if file == project.wiki / "index.md":
            raise PermissionError("locked")
        write(file, data)

    monkeypatch.setattr(wiki, "write_file", locked)
    token = wiki_fs.delete(project, rel, "page", sha_of(project, rel))
    assert not (project.wiki / rel).exists()
    assert wiki_fs.restore(project, token) == rel and (project.wiki / rel).is_file()


def test_a_tampered_trash_item_cannot_write_outside(project, tmp_path, outside):
    note = wiki_fs.new_note(project, "", "메모")
    token = wiki_fs.delete(project, note, "page", sha_of(project, note))
    item = project.wiki / ".trash" / token / "item.json"
    original = item.read_text(encoding="utf-8")
    good = json.loads(original)
    before = snapshot(tmp_path)
    for rel in ("../../outside/메모.md", "/outside/x.md", "..\\x.md", "노트/../../x.md", "assets/x.md", "terms/a/b.md",
                "노트/.hidden/x.md", "a/b/c/d/e.md", "x.md", "", ".trash/x.md", "index/x.md", "노트/메모.txt\x00.md"):
        item.write_text(json.dumps({**good, "rel": rel}), encoding="utf-8")
        assert error(wiki_fs.restore, project, token).status in (400, 404), rel
    for broken in ("not json", json.dumps({**good, "type": "weird"}), json.dumps([1]), json.dumps({**good, "rel": 5})):
        item.write_text(broken, encoding="utf-8")
        assert error(wiki_fs.restore, project, token).status in (400, 404)
    item.write_text(original, encoding="utf-8")
    assert snapshot(tmp_path) == before and (outside / "victim.md").read_text("utf-8") == "그대로"
    for identifier in ("../x", token + "/..", "20260101-000000-abcdef", token[:16] + "ABCDEF", "", None, 5, "*"):
        refused("not_found", wiki_fs.restore, project, identifier)
        if identifier is not None:  # None means "all"
            assert error(wiki_fs.purge, project, identifier).code == "not_found"
    assert wiki_fs.restore(project, token) == note


@LINKS
def test_a_trash_payload_that_is_a_link_is_not_restored(project, outside):
    note = wiki_fs.new_note(project, "", "메모")
    token = wiki_fs.delete(project, note, "page", sha_of(project, note))
    payload = project.wiki / ".trash" / token / "payload" / "메모.md"
    payload.unlink()
    payload.symlink_to(outside / "victim.md")
    refused("not_found", wiki_fs.restore, project, token)
    assert not (project.wiki / note).exists() and (outside / "victim.md").read_text("utf-8") == "그대로"


def test_purge_removes_only_the_item(project, outside):
    made = []
    for title in ("가", "나", "다"):
        rel = wiki_fs.new_note(project, "", title)
        made.append(wiki_fs.delete(project, rel, "page", sha_of(project, rel)))
    keep = wiki_fs.new_note(project, "", "남김")
    wiki_fs.purge(project, made[0])
    assert {i["id"] for i in wiki_fs.trash(project)["items"]} == set(made[1:]) and (project.wiki / keep).is_file()
    if not osdep.WINDOWS:  # an item that is a link to somewhere else is neither listed nor followed
        stray = "20260101-000000-abcdef"
        (project.wiki / ".trash" / stray).symlink_to(outside, target_is_directory=True)
        refused("not_found", wiki_fs.purge, project, stray)
        wiki_fs.purge(project)
        assert (project.wiki / ".trash" / stray).is_symlink()
        (project.wiki / ".trash" / stray).unlink()
    else:
        wiki_fs.purge(project)
    assert wiki_fs.trash(project)["items"] == [] and (project.wiki / keep).is_file()
    assert (outside / "victim.md").read_text("utf-8") == "그대로"
    wiki_fs.purge(project)  # nothing to do is fine


def test_trash_and_assets_are_never_pages(project):
    note = wiki_fs.new_note(project, "", "메모")
    wiki_fs.delete(project, note, "page", sha_of(project, note))
    (project.wiki / "assets").mkdir()
    (project.wiki / "assets" / "x.md").write_text("# x\n", encoding="utf-8")
    assert wiki.pages(project) == [] and [f["path"] for f in wiki_fs.tree(project)][4:] == ["노트"]
    assert not wiki.newer(project.wiki, 0)
    refused("not_found", wiki_fs.locate, project, ".trash", "folder")
    assert list(wiki.listed(project)) == []


# --- pins and stale writes --------------------------------------------------------------------

def test_pins_follow_rename_and_delete(project):
    a, b = wiki_fs.new_note(project, "", "가"), wiki_fs.new_note(project, "", "나")
    assert wiki_fs.pins(project) == [] and wiki_fs.pin(project, a, True) == [a]
    assert wiki_fs.pin(project, a, True) == [a] and wiki_fs.pin(project, b, True) == [a, b]
    if not osdep.WINDOWS:
        assert (project.local / "wiki-pins.json").stat().st_mode & 0o777 == 0o600
    refused("not_found", wiki_fs.pin, project, "노트/없음.md", True)
    done = wiki_fs.rename(project, a, "page", "다", sha_of(project, a))
    assert wiki_fs.pins(project) == [done["path"], b]
    moved = wiki_fs.move(project, "노트", "folder", wiki_fs.new_folder(project, "", "상위"))
    assert moved["path"] == "상위/노트" and wiki_fs.pins(project) == ["상위/노트/다.md", "상위/노트/나.md"]
    wiki_fs.delete(project, "상위/노트/나.md", "page", sha_of(project, "상위/노트/나.md"))
    assert wiki_fs.pins(project) == ["상위/노트/다.md"]
    wiki_fs.delete(project, "상위", "folder")
    assert wiki_fs.pins(project) == [] and wiki_fs.pin(project, "x", False) == []
    many = [wiki_fs.new_note(project, "", f"메모{n}") for n in range(21)]
    for rel in many[:20]:
        wiki_fs.pin(project, rel, True)
    refused("full", wiki_fs.pin, project, many[20], True)
    assert len(wiki_fs.pins(project)) == 20


def test_pending_drafts_follow_a_move(project):
    (rel,) = built(project, "순매출")
    note = wiki_fs.new_note(project, "terms", "손글")
    wiki.write_json(wiki.pending_path(project), {note: {"key": "k", "block": "b\n"}, rel: {"orphan": True}})
    done = wiki_fs.rename(project, note, "page", "새 글", sha_of(project, note))
    assert sorted(wiki.load_pending(project)) == sorted([done["path"], rel])
    wiki_fs.delete(project, done["path"], "page", sha_of(project, done["path"]))
    assert list(wiki.load_pending(project)) == [rel]


@pytest.mark.parametrize("operation", ["rename", "move", "delete"])
def test_stale_sha_changes_nothing(project, operation):
    wiki_fs.new_folder(project, "", "보관")
    rel = wiki_fs.new_note(project, "", "메모")
    seen = sha_of(project, rel)
    path = project.wiki / rel
    path.write_text(path.read_text(encoding="utf-8") + "다른 탭에서 고침\n", encoding="utf-8")
    before = snapshot(project.wiki)
    call = {"rename": lambda: wiki_fs.rename(project, rel, "page", "새 이름", seen),
            "move": lambda: wiki_fs.move(project, rel, "page", "보관", seen),
            "delete": lambda: wiki_fs.delete(project, rel, "page", seen)}[operation]
    exc = refused("stale", call)
    assert exc.status == 409 and snapshot(project.wiki) == before
    assert not (project.wiki / ".trash").exists() or not any((project.wiki / ".trash").iterdir())


# --- unsaved text (design §6.4) ---------------------------------------------------------------

def test_drafts_are_kept_swept_and_private(project, monkeypatch):
    note = wiki_fs.new_note(project, "", "메모")
    other = wiki_fs.new_note(project, "", "다른 메모")
    sha = sha_of(project, note)
    before = snapshot(project.wiki)
    assert wiki_fs.draft_info(project, note) is None
    refused("not_found", wiki_fs.draft_get, project, note)
    kept = wiki_fs.draft_put(project, note, sha, "저장 안 한 글\n")
    assert kept["base"] == sha and wiki_fs.draft_get(project, note[:-3]) == {"text": "저장 안 한 글\n", "base": sha, "at": kept["at"]}
    assert wiki_fs.draft_info(project, note) == {"at": kept["at"], "base": sha}
    files = list((project.local / "wiki-drafts").iterdir())
    assert len(files) == 1 and re.fullmatch(r"[0-9a-f]{32}\.json", files[0].name)  # named by a hash of the path
    if not osdep.WINDOWS:
        assert files[0].stat().st_mode & 0o777 == 0o600
    assert json.loads(files[0].read_text(encoding="utf-8")) == {"version": 1, "rel": note, "base": sha,
                                                                 "text": "저장 안 한 글\n", "at": kept["at"]}
    assert snapshot(project.wiki) == before and sorted(rels(project)) == sorted([note, other])
    assert list(wiki.listed(project)) and (project.local / "wiki-drafts") not in project.wiki.parents
    # only an existing page, only text
    refused("not_found", wiki_fs.draft_put, project, "노트/없음.md", sha, "x")
    refused("not_found", wiki_fs.draft_put, project, "../x.md", sha, "x")
    for bad in (None, 5):
        assert error(wiki_fs.draft_put, project, note, sha, bad).status == 400
    # at most MAX_DRAFTS; the one that is there may be kept up to date
    monkeypatch.setattr(wiki_fs, "MAX_DRAFTS", 2)
    wiki_fs.draft_put(project, other, sha, "둘")
    refused("full", wiki_fs.draft_put, project, wiki_fs.new_note(project, "", "셋"), sha, "셋")
    assert wiki_fs.draft_put(project, other, sha, "둘 고침")["base"] == sha
    # a rename, a move and a delete take the draft away; so does a folder's
    wiki_fs.rename(project, note, "page", "새 이름", sha)
    refused("not_found", wiki_fs.draft_get, project, note)
    folder = wiki_fs.new_folder(project, "", "묶음")
    inner = wiki_fs.new_note(project, folder, "안")
    wiki_fs.draft_put(project, inner, sha, "안쪽")
    wiki_fs.draft_delete(project, other)
    assert len(list((project.local / "wiki-drafts").iterdir())) == 1
    wiki_fs.rename(project, folder, "folder", "묶음2")
    assert list((project.local / "wiki-drafts").iterdir()) == []
    moved = wiki_fs.new_note(project, "", "옮길 글")
    wiki_fs.draft_put(project, moved, sha, "x")
    wiki_fs.move(project, moved, "page", "묶음2", sha_of(project, moved))
    assert list((project.local / "wiki-drafts").iterdir()) == []
    wiki_fs.draft_put(project, "묶음2/안.md", sha, "x")
    wiki_fs.draft_put(project, "묶음2/옮길_글.md", sha, "y")
    wiki_fs.delete(project, "묶음2", "folder")
    assert list((project.local / "wiki-drafts").iterdir()) == []
    wiki_fs.draft_delete(project, "없는/것.md")  # nothing to remove is fine
    # swept: a page that is gone, a draft older than 30 days, and what is not a draft
    monkeypatch.setattr(wiki_fs, "MAX_DRAFTS", 200)
    keep, old, gone = (wiki_fs.new_note(project, "", t) for t in ("유지", "오래됨", "사라짐"))
    for rel in (keep, old, gone):
        wiki_fs.draft_put(project, rel, sha, "글")
    file = wiki_fs.draft_file(project, old)
    data = json.loads(file.read_text(encoding="utf-8"))
    file.write_text(json.dumps({**data, "at": "2020-01-01T00:00:00"}), encoding="utf-8")
    (project.local / "wiki-drafts" / "junk.json").write_text("not json", encoding="utf-8")
    (project.wiki / gone).unlink()
    wiki_fs.sweep_drafts(project, {p.rel for p in wiki.pages(project)})
    assert [json.loads(f.read_text(encoding="utf-8"))["rel"] for f in (project.local / "wiki-drafts").iterdir()] == [keep]


def test_rename_also_renames_the_leading_heading(project):
    rel = wiki_fs.new_note(project, "", "옛 제목")
    path = project.wiki / rel
    raw = path.read_bytes().decode("utf-8")
    path.write_bytes((raw.replace("\n", "\r\n") + "# 옛 제목\r\n").encode("utf-8"))
    done = wiki_fs.rename(project, rel, "page", "새 제목", sha_of(project, rel))
    data = (project.wiki / done["path"]).read_bytes().decode("utf-8")
    assert data.count("# 새 제목\r\n") == 1 and "# 옛 제목\r\n" in data  # only the leading one, endings kept
    assert data.count("\r\n") == data.count("\n")
    assert wiki.split_front(data)[0]["title"] == "새 제목"
    # a heading that is not the old title stays; so does a built page's body
    other = wiki_fs.new_note(project, "", "다른")
    (project.wiki / other).write_text(text_of(project, other).replace("# 다른", "# 딴 제목"), encoding="utf-8")
    again = wiki_fs.rename(project, other, "page", "바뀜", sha_of(project, other))
    assert "# 딴 제목" in text_of(project, again["path"])
    (made,) = built(project, "용어하나")
    body = wiki.split_front(text_of(project, made))[2]
    wiki_fs.rename(project, made, "page", "용어둘", sha_of(project, made))
    assert wiki.split_front(text_of(project, made))[2] == body


# --- links (design §5.3) ----------------------------------------------------------------------

def text_of(project, rel):
    return (project.wiki / rel).read_text(encoding="utf-8")


def test_rename_rewrites_links_and_dry_writes_nothing(project):
    target = wiki_fs.new_note(project, "", "옛 제목")
    linking = wiki_fs.new_note(project, "", "링크 문서")
    (project.wiki / linking).write_text(text_of(project, linking) + "보기 [[옛 제목]] 와 [[옛 제목|라벨]].\n", encoding="utf-8")
    sha = sha_of(project, target)
    before = snapshot(project.wiki)
    dry = wiki_fs.rename(project, target, "page", "새 제목", sha, dry=True)
    assert dry["path"] == "노트/새_제목.md" and dry["failed"] == []
    assert dry["changed"] == [{"path": linking, "title": "링크 문서", "count": 2}]
    assert snapshot(project.wiki) == before
    done = wiki_fs.rename(project, target, "page", "새 제목", sha)
    assert done["changed"] == dry["changed"] and done["failed"] == []
    assert "[[새 제목]]" in text_of(project, linking) and "[[새 제목|라벨]]" in text_of(project, linking)
    # links=false: nothing else is written
    other = wiki_fs.new_note(project, "", "또")
    (project.wiki / linking).write_text(text_of(project, linking) + "[[또]]\n", encoding="utf-8")
    kept = (project.wiki / linking).read_bytes()
    plain = wiki_fs.rename(project, other, "page", "또 다른", sha_of(project, other), links=False)
    assert plain["changed"] == [] and (project.wiki / linking).read_bytes() == kept
    # a built page keeps its file: only the title changes, and links to the old title still get rewritten
    (rel,) = built(project, "순매출")
    (project.wiki / linking).write_text(text_of(project, linking) + "[[순매출]]\n", encoding="utf-8")
    moved = wiki_fs.rename(project, rel, "page", "순수 매출", sha_of(project, rel))
    assert moved["path"] == rel and [c["path"] for c in moved["changed"]] == [linking] and "[[순수 매출]]" in text_of(project, linking)
    assert page_owned(project, rel)


def page_owned(project, rel):
    return wiki.read_page(rel, project.wiki / rel).owned


def test_a_folder_move_rewrites_a_relative_image_link_of_a_moved_page(project):
    deep = wiki_fs.new_folder(project, wiki_fs.new_folder(project, "", "일"), "이")
    note = wiki_fs.new_note(project, deep, "그림 글")
    (project.wiki / "assets").mkdir()
    name = "a" * 20 + ".png"
    (project.wiki / "assets" / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    (project.wiki / note).write_text(text_of(project, note) + f"![그림](../../assets/{name})\n[옆](../../terms/x.md)\n", encoding="utf-8")
    pointing = wiki_fs.new_note(project, "", "가리킴")
    (project.wiki / pointing).write_text(text_of(project, pointing) + "[그림 글](../일/이/그림_글.md)\n", encoding="utf-8")
    dry = wiki_fs.move(project, "일/이", "folder", "", dry=True)
    assert sorted(c["path"] for c in dry["changed"]) == sorted(["이/그림_글.md", pointing]) and dry["path"] == "이"
    assert (project.wiki / note).exists()
    done = wiki_fs.move(project, "일/이", "folder", "")
    assert done["path"] == "이" and done["failed"] == []
    moved = text_of(project, "이/그림_글.md")
    assert f"![그림](../assets/{name})" in moved and "[옆](../terms/x.md)" in moved
    assert "[그림 글](../이/그림_글.md)" in text_of(project, pointing)
    assert wiki_fs.rename(project, "이", "folder", "셋", links=False)["changed"] == []
