"""노트 대화's scope: notes and folders stored by path, what a scope covers, and the passages found in folders
(design-note-chat §13, tests 9a-9e). A synced project with a wiki of folders; the fake embedder where the search
by meaning runs."""
import unicodedata
from pathlib import Path

import pytest

from askdb import note_chat, sources, vectors, wiki
from askdb.config import Project
from askdb.model import build_warehouse

NONCE = "a1b2c3d4"


def put(project, rel, body, title=None, status="draft"):
    """A note at `rel` with exactly this name (its folders are made)."""
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    wiki.write_file(path, f"---\ntitle: {title or Path(rel).stem}\nstatus: {status}\n---\n{body}")
    return rel


def sync(project):
    build_warehouse(project, pull=False, strict=False, progress=lambda *a: None)


def scope(notes=(), folders=(), linked=False, data=False, preset="custom", dropped=()):
    return {"preset": preset, "notes": list(notes), "folders": [{"path": p, "deep": d} for p, d in folders],
            "linked": linked, "data": data, "dropped": list(dropped)}


@pytest.fixture
def project(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.md").write_text("# 자료\n등록한 자료\n", encoding="utf-8")
    project = Project(tmp_path / "ws" / "p")
    project.init()
    sources.add(project, str(tmp_path / "data"), "docs")
    return project


@pytest.fixture
def wikis(project):
    """Notes in `운영/`, `운영/배포/` and `노트/`; synced."""
    put(project, "운영/점검.md", "# 점검 절차\n\n매일 아침 서버를 점검합니다.\n\n## 로그 확인\n\n로그를 확인합니다. 점검 항목은 다섯 가지입니다.\n")
    put(project, "운영/배포/릴리즈.md", "# 릴리즈\n\n금요일에는 배포하지 않습니다. 릴리즈 노트를 쓴 뒤 배포합니다.\n")
    put(project, "운영/배포/롤백.md", "# 롤백\n\n배포가 실패하면 이전 버전으로 되돌립니다.\n")
    put(project, "노트/설치.md", "# 설치 안내\n\n서버 점검과 배포를 위한 설치 절차입니다. 점검 배포 점검 배포.\n")
    put(project, "노트/메모.md", "# 메모\n\n점심 메뉴를 정합니다.\n")
    sync(project)
    return project


# --- 9a. the shape of a scope ------------------------------------------------------------------------------------------

def test_a_scope_is_checked_and_normalised():
    one = note_chat.check_scope({"notes": ["노트/a.md", "노트/a.md"], "folders": [{"path": "운영"}, {"path": "운영", "deep": False}],
                                 "data": [], "linked": True, "extra": 1})
    assert one == {"preset": "custom", "notes": ["노트/a.md"], "folders": [{"path": "운영", "deep": True}],
                   "linked": True, "data": False, "dropped": []}
    assert note_chat.check_scope({"folders": [{"path": "", "deep": False}]})["folders"] == [{"path": "", "deep": False}]
    assert note_chat.check_scope({"notes": [unicodedata.normalize("NFD", "한글/노트.md")]})["notes"] == ["한글/노트.md"]
    assert note_chat.check_scope({"data": ["s:docs", "s:docs"]})["data"] == ["s:docs"] and note_chat.check_scope({"data": True})["data"] is True


@pytest.mark.parametrize("bad", [
    None, [], "x", {"preset": "nope"}, {"notes": "a.md"}, {"notes": [3]}, {"notes": ["../x.md"]}, {"notes": ["a/../x.md"]},
    {"notes": ["/abs.md"]}, {"notes": ["a\\b.md"]}, {"notes": ["a//b.md"]}, {"notes": ["noext"]}, {"notes": [""]},
    {"notes": ["a\x00.md"]}, {"notes": ["가" * 401 + ".md"]}, {"folders": ["운영"]}, {"folders": [{"path": "../x"}]},
    {"folders": [{"path": "운영", "deep": "yes"}]}, {"folders": [{"path": "/운영"}]}, {"folders": [{"path": "운영/"}]},
    {"linked": "yes"}, {"data": "all"}, {"data": ["bad"]}, {"data": [3]}, {"dropped": "x"},
    {"dropped": [{"path": "a.md", "type": "other", "at": "x"}]}])
def test_a_bad_scope_is_refused(bad):
    with pytest.raises(ValueError):
        note_chat.check_scope(bad)


def test_the_limits_of_a_scope():
    full = note_chat.check_scope({"notes": [f"n/{i}.md" for i in range(200)],
                                  "folders": [{"path": f"f{i}", "deep": True} for i in range(50)]})
    assert len(full["notes"]) == 200 and len(full["folders"]) == 50
    with pytest.raises(ValueError, match="200"):
        note_chat.check_scope({"notes": [f"n/{i}.md" for i in range(201)]})
    with pytest.raises(ValueError, match="50"):
        note_chat.check_scope({"folders": [{"path": f"f{i}"} for i in range(51)]})
    one = note_chat.check_scope({"dropped": [{"path": f"d{i}.md", "type": "note", "at": "2026-12-17T10:00:00"} for i in range(30)]})
    assert len(one["dropped"]) == note_chat.MAX_DROPPED


def test_the_presets_and_the_key():
    assert note_chat.preset("note", "노트/설치.md") == scope(["노트/설치.md"], preset="note")
    assert note_chat.preset("folder", "노트/설치.md")["folders"] == [{"path": "노트", "deep": False}]
    assert note_chat.preset("tree", "운영/배포/롤백.md")["folders"] == [{"path": "운영/배포", "deep": True}]
    assert note_chat.preset("wiki", "노트/설치.md") == scope(["노트/설치.md"], [("", True)], preset="wiki")
    assert note_chat.preset("wiki", None) == scope([], [("", True)], preset="wiki")
    for name in ("note", "folder", "tree"):
        with pytest.raises(ValueError):
            note_chat.preset(name, None)
    with pytest.raises(ValueError):
        note_chat.preset("custom", "a.md")
    one = scope(["b.md", "a.md"], [("y", True), ("x", False)], data=["s:b", "s:a"])
    two = scope(["a.md", "b.md"], [("x", False), ("y", True)], data=["s:a", "s:b"])
    assert note_chat.key_of(one) == note_chat.key_of(two) and len(note_chat.key_of(one)) == 8
    assert note_chat.key_of(one) != note_chat.key_of({**one, "linked": True})
    assert note_chat.key_of(scope(["a.md"])) != note_chat.key_of(scope([], [("a.md", True)]))
    assert note_chat.key_of(scope(["a.md"], preset="note")) == note_chat.key_of(scope(["a.md"], preset="custom"))


# --- 9b. what a scope covers ---------------------------------------------------------------------------------------------

def test_members_of_notes_and_folders(wikis):
    p = wikis
    got = note_chat.members(p, scope(["노트/설치.md", "노트/메모.md"]), None)
    assert got == {"whole": ["노트/설치.md", "노트/메모.md"], "search": [], "missing": []}
    shallow = note_chat.members(p, scope(folders=[("운영", False)]), None)
    assert shallow["search"] == ["운영/점검.md"] and shallow["whole"] == []        # a page of 운영/배포/ only when deep
    deep = note_chat.members(p, scope(folders=[("운영", True)]), None)
    assert deep["search"] == ["운영/배포/롤백.md", "운영/배포/릴리즈.md", "운영/점검.md"] or sorted(deep["search"]) == sorted(
        ["운영/배포/롤백.md", "운영/배포/릴리즈.md", "운영/점검.md"])
    # a note inside an unticked folder is whole on its own; a note both ticked and under a ticked folder, once
    both = note_chat.members(p, scope(["운영/점검.md"], [("운영", True)]), None)
    assert both["whole"] == ["운영/점검.md"] and "운영/점검.md" not in both["search"] and len(both["search"]) == 2
    # the root folder is every page; the open note is in neither list
    root = note_chat.members(p, scope(["노트/메모.md"], [("", True)]), "노트/설치.md")
    assert "노트/설치.md" not in root["whole"] + root["search"] and "노트/메모.md" in root["whole"]
    assert len(root["search"]) == 3 and "index.md" not in root["search"]
    # a path that is not there
    gone = note_chat.members(p, scope(["노트/없음.md"], [("없는폴더", True)]), None)
    assert gone["missing"] == [{"path": "노트/없음.md", "type": "note"}, {"path": "없는폴더", "type": "folder"}]


def test_rejected_pages_never_come_in_through_a_scope(wikis):
    put(wikis, "노트/거절.md", "# 거절\n", status="rejected")
    got = note_chat.members(wikis, scope(["노트/거절.md"], [("노트", False)]), None)
    assert "노트/거절.md" not in got["whole"] + got["search"] and got["missing"] == [{"path": "노트/거절.md", "type": "note"}]


# --- 9c. passages of the folders ----------------------------------------------------------------------------------------------

def test_only_pages_of_the_scope_come_back(wikis):
    found, why = note_chat.retrieve(wikis, "서버 점검 배포", ["운영/점검.md", "운영/배포/릴리즈.md", "운영/배포/롤백.md"])
    assert why is None and found and {f["path"] for f in found} <= {"운영/점검.md", "운영/배포/릴리즈.md", "운영/배포/롤백.md"}
    assert "노트/설치.md" not in {f["path"] for f in found}     # a strong hit outside the scope never appears
    first = found[0]
    assert first["first"] >= 1 and first["last"] >= first["first"] and first["found"] in ("words", "meaning", "both")


def test_a_folder_is_searched_never_sent_whole(wikis, monkeypatch):
    for n in range(40):   # a big folder
        put(wikis, f"운영/장애/기록{n}.md", f"# 기록 {n}\n\n" + f"장애 {n}번의 원인은 디스크입니다. 점검 필요.\n" * 30 + "\n## 후속\n\n배포 점검 계획.\n")
    sync(wikis)
    size = sum(len(p.read_text(encoding="utf-8")) for p in (wikis.wiki / "운영").rglob("*.md"))
    note = {"path": "노트/설치.md", "text": None, "selection": None}
    one = note_chat.build(wikis, note, scope(["노트/설치.md"], [("운영", True)]), "배포 점검은 어떻게 하나요?", NONCE)
    assert len(one.block) < size * 0.4 and len(one.block) < 40_000
    searched = [r for r in one.refs if r["role"] == "search"]
    assert 1 <= len(searched) <= note_chat.FOUND and all(r["path"].startswith("운영/") for r in searched)
    assert all(s["role"] in ("note", "search") for s in one.sources) and one.lookup is None
    assert any(n.startswith("폴더의 노트 ") and "맞는 부분" in n for n in one.notices)
    assert note_chat.REF.findall(one.block)


def test_refs_of_found_passages_carry_the_path_body_lines_and_the_nearest_heading(wikis):
    body = "".join(f"## 절 {n}\n\n문장 {n}\n\n" for n in range(1, 6)) + "## 점검 항목\n\n매일 서버를 점검하고 로그를 확인한다.\n"
    put(wikis, "운영/긴글.md", "앞글이다.\n\n" + body, title="긴 글")
    sync(wikis)
    one = note_chat.build(wikis, {"path": None, "text": None, "selection": None}, scope(folders=[("운영", False)]),
                          "서버를 점검하고 로그를 확인", NONCE)
    ref = next(r for r in one.refs if r["path"] == "운영/긴글.md")
    lines = (wikis.wiki / "운영/긴글.md").read_text(encoding="utf-8").split("\n")[4:]   # the body: front matter is not counted
    first, last = map(int, ref["lines"].split("-"))
    assert "점검" in " ".join(lines[first - 1:last]) and ref["level"] in (0, 1, 2)
    section = next(sec for sec in note_chat.sections("\n".join(lines)) if sec["first"] <= first <= sec["last"])
    assert (ref["heading"], ref["level"]) == (section["heading"], section["level"])
    assert ref["quote"] and ref["title"] == "긴 글" and ref["role"] == "search"
    assert f"⟦{NONCE} 폴더에서 찾은 부분 | 경로: 운영/긴글.md | 제목: 긴 글 | {ref['lines']}행" in one.block


def test_lines_of_a_page_with_askdbs_own_block_are_the_bodys_lines(wikis):
    text = (f"---\ntitle: 자동\nstatus: draft\n---\n앞 줄\n\n{wiki.MARK}\n## 자동 절\n\n자동으로 쓴 문장 서버 점검 로그.\n"
            f"{wiki.END}\n\n끝 줄 로그 확인.\n")
    page = wikis.wiki / "운영/자동.md"
    wiki.write_file(page, text)
    sync(wikis)
    found, _ = note_chat.retrieve(wikis, "끝 줄 로그 확인", ["운영/자동.md"])
    body = wiki.held_body(wiki.read_page("운영/자동.md", page)).split("\n")
    hit = found[0]
    assert "끝 줄" in "\n".join(body[hit["first"] - 1:hit["last"]]) or "끝 줄" in hit["content"]
    assert body[hit["last"] - 1] == "끝 줄 로그 확인." or hit["first"] <= body.index("끝 줄 로그 확인.") + 1 <= hit["last"]


@pytest.fixture
def meaning(monkeypatch, wikis):
    np = pytest.importorskip("numpy")  # noqa: F841
    monkeypatch.setenv(vectors.ENV, "fake")
    monkeypatch.setattr(vectors, "AUTO_THREAD", False)
    monkeypatch.setattr(vectors, "on_battery", lambda: False)
    put(wikis, "운영/급여.md", "# 급여 안내\n\n급여는 매월 25일에 들어옵니다.\n")
    put(wikis, "노트/급여2.md", "# 월급\n\n월급 지급일은 25일이고 급여 지급 급여 지급입니다.\n")
    sync(wikis)
    assert vectors.start(wikis, auto=False, make_worker=lambda: vectors.Inline(vectors.FakeEmbedder()))
    vectors.wait_idle(wikis)
    yield wikis
    vectors.stop_all()
    for table in (vectors._jobs, vectors._held, vectors._due, vectors._known, vectors._usage, vectors._warnings,
                  vectors._coverage_cache):
        table.clear()


def test_words_and_meaning_are_fused_inside_the_scope(meaning):
    found, why = note_chat.retrieve(meaning, "월급 지급일은 언제인가요", ["운영/급여.md", "운영/점검.md"])
    assert why is None
    paths = [f["path"] for f in found]
    assert "운영/급여.md" in paths and "노트/급여2.md" not in paths      # found by meaning; the other page is out of scope
    assert next(f for f in found if f["path"] == "운영/급여.md")["found"] in ("meaning", "both")


# --- 9d. no warehouse, no index, no question -------------------------------------------------------------------------------------

def test_without_a_warehouse_the_first_pages_go_whole_with_a_notice(project):
    for n in range(5):
        put(project, f"운영/글{n}.md", f"# 글{n}\n\n글 {n}번 본문\n")
    assert not project.warehouse.is_file()
    assert note_chat.retrieve(project, "본문", ["운영/글0.md"]) == ([], "no_index")
    note = {"path": None, "text": None, "selection": None}
    one = note_chat.build(project, note, scope(folders=[("운영", False)]), "본문이 뭐죠?", NONCE)
    assert [s["role"] for s in one.sources] == ["search"] * 5 and one.summary["indexed"] is False
    assert "글 0번 본문" in one.block and counted(one.block) == 5
    assert one.notices == ["검색 색인이 없어 폴더의 노트 5개를 앞부분부터 보냈습니다. 동기화하면 질문에 맞는 부분을 찾아 보냅니다."]
    assert any("검색 색인" in n for n in one.summary["notices"])


def test_a_warehouse_without_wiki_rows_is_no_index_either(project):
    sync(project)   # the wiki is empty: nothing of `wiki` is in the warehouse
    put(project, "운영/새글.md", "# 새글\n\n새로 쓴 글입니다.\n")
    assert note_chat.retrieve(project, "새로", ["운영/새글.md"]) == ([], "no_index")


def test_the_fallback_has_the_first_pages_by_title_and_says_how_many(project, monkeypatch):
    monkeypatch.setattr(note_chat, "MAX_WHOLE", 3)
    for n in range(6):
        put(project, f"운영/글{n}.md", f"# 글{n}\n본문 {n}\n", title=f"제목{5 - n}")
    one = note_chat.build(project, {"path": None, "text": None, "selection": None}, scope(folders=[("운영", True)]), "무엇?", NONCE)
    assert [s["title"] for s in one.sources] == ["제목0", "제목1", "제목2"]
    assert one.notices == ["검색 색인이 없어 폴더의 노트 6개 중 앞의 3개만 보냈습니다. 동기화하면 질문에 맞는 부분을 찾아 보냅니다."]


def test_an_empty_question_searches_nothing_and_lists_the_pages(wikis):
    one = note_chat.build(wikis, {"path": None, "text": None, "selection": None}, scope(folders=[("운영", True)]), "  ", NONCE)
    assert one.notices == ["질문을 보내면 폴더에서 맞는 부분을 찾아 보냅니다."]
    assert one.block == "" and one.refs == []
    assert sorted(s["path"] for s in one.sources) == ["운영/배포/롤백.md", "운영/배포/릴리즈.md", "운영/점검.md"]
    assert all(s["sent"] == 0 for s in one.sources)
    assert note_chat.retrieve(wikis, "", ["운영/점검.md"]) == ([], "empty_question")


def counted(block):
    return sum(line.startswith(f"⟦{NONCE} ") for line in block.split("\n"))


def test_found_passages_have_a_total_cap_with_a_notice(wikis, monkeypatch):
    monkeypatch.setattr(note_chat, "FOUND_TOTAL", 60)
    one = note_chat.build(wikis, {"path": None, "text": None, "selection": None}, scope(folders=[("운영", True)]),
                          "점검 배포 로그", NONCE)
    assert sum(s["sent"] for s in one.sources) <= 60 and any("합쳐서 60자까지만" in n for n in one.notices)


# --- 9e. the summary --------------------------------------------------------------------------------------------------------------

def test_the_summary_counts_pages_pages_of_text_dropped_and_missing(wikis):
    dropped = [{"path": "운영/옛 절차.md", "type": "note", "at": "2026-12-17T10:02:11"}]
    one = scope(["노트/설치.md", "노트/없음.md"], [("운영", True)], dropped=dropped)
    got = note_chat.summary(wikis, one, "노트/설치.md")
    assert got["notes"] == 2 and got["folders"] == 1 and got["pages"] == 4 and got["linked"] is None and got["data"] is False
    assert got["chars"] > 0 and got["approx_pages"] == -(-got["chars"] // 1800) and got["indexed"] is True
    assert got["dropped"] == dropped and got["missing"] == [{"path": "노트/없음.md", "type": "note"}]
    assert "범위의 항목 1개를 찾을 수 없습니다." in got["notices"] and got["label"] == "노트 2 · 폴더 1"
    assert got["key"] == note_chat.key_of(one)
    big = scope([f"노트/n{i}.md" for i in range(20)])
    for i in range(20):
        put(wikis, f"노트/n{i}.md", f"# n{i}\n" + "가" * 4000 + "\n")
    got = note_chat.summary(wikis, big, None)
    assert got["pages"] == 20 and got["approx_pages"] == -(-got["chars"] // 1800) >= 40 and got["partial"] is True
    assert any("고른 노트 20개 중 12개는 전체를, 8개는 찾은 부분만 보냅니다." == n for n in got["notices"])


def test_the_summary_counts_linked_notes_and_data(wikis):
    put(wikis, "노트/열림.md", "# 열림\n\n[[메모]] 와 [[설치]] 를 봅니다.\n")
    put(wikis, "노트/이웃.md", "# 이웃\n\n[[열림]] 으로 갑니다.\n")
    got = note_chat.summary(wikis, scope(["노트/열림.md"], linked=True, data=True), "노트/열림.md")
    assert got["linked"] == 3 and got["data"] is True and got["label"] == "노트 1 · 연결된 노트 · 데이터"
    assert note_chat.summary(wikis, scope(["노트/열림.md"], linked=True), None)["linked"] is None
    assert note_chat.summary(wikis, scope(["노트/열림.md"]), "노트/열림.md")["linked"] is None
    # the summary stores and changes nothing
    assert not (wikis.chats / "index.json").exists()


def test_data_without_a_warehouse_is_refused(project):
    put(project, "노트/a.md", "# a\n")
    with pytest.raises(note_chat.NoteChatError) as caught:
        note_chat.build(project, {"path": "노트/a.md", "text": None, "selection": None},
                        scope(["노트/a.md"], data=True), "질문", NONCE)
    assert (caught.value.status, caught.value.code) == (409, "no_warehouse")
    sync(project)
    one = note_chat.build(project, {"path": "노트/a.md", "text": None, "selection": None},
                          scope(["노트/a.md"], data=True), "질문", NONCE)
    assert (one.lookup, one.picks) == ("all", [])
    picked = note_chat.build(project, {"path": "노트/a.md", "text": None, "selection": None},
                             scope(["노트/a.md"], data=["s:docs"]), "질문", NONCE)
    assert (picked.lookup, picked.picks) == ("picked", ["s:docs"])


def test_a_passage_deep_in_a_long_page_names_the_heading_above_it(wikis):
    filler = "".join(f"채우는 문장 {n} 입니다.\n" for n in range(40))
    body = f"# 첫째\n\n{filler}\n# 둘째\n\n{filler}\n# 셋째\n\n{filler}\n특이한 용어 가나다라마 의 정의는 여기 있습니다.\n\n{filler}"
    put(wikis, "운영/긴.md", body, title="긴 노트")
    sync(wikis)
    found, why = note_chat.retrieve(wikis, "가나다라마 정의", ["운영/긴.md"])
    assert why is None and found
    hit = found[0]
    lines = body.split("\n")
    assert "가나다라마" in " ".join(lines[hit["first"] - 1:hit["last"]]) or "가나다라마" in hit["content"]
    assert hit["heading"] == "셋째" and hit["level"] == 1 and hit["first"] > 40
