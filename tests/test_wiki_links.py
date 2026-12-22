"""Links of the wiki (design wiki editor §5, §6.7, §10): scan, names, resolve, rewrite on rename and
move, backlinks, search, cache. The rewrite table comes first: it is what the reviewer reads."""
import time
import unicodedata
from pathlib import Path

import pytest

from askdb import wiki, wiki_links as links
from askdb.config import Project
from test_wiki import build, files, page, project, quick, scripted, text as read  # noqa: F401 (fixtures)


def pg(rel, title, aliases=(), status="draft", body=""):
    meta = f"title: {title}\nstatus: {status}\n" + (f"aliases: {list(aliases)}\n".replace("'", '"') if aliases else "")
    return wiki.parse_page(rel, Path(rel), f"---\n{meta}---\n{body}".encode())


@pytest.fixture
def blank(tmp_path):
    made = Project(tmp_path / "ws" / "p")
    made.init()
    made.wiki.mkdir()
    return made


def put(project, rel, content):
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="")
    return path


def note(title, body="", extra=""):
    return f"---\ntitle: {title}\nstatus: draft\n{extra}---\n{body}"


# --- the rewrite table ------------------------------------------------------------------------
# Pages as they were: 노트/옛.md is called "옛 제목" and is renamed "새 제목" (its file becomes
# 노트/새_제목.md); 노트/글.md holds the links; terms/순매출.md has the alias "net".

WORLD = [pg("노트/옛.md", "옛 제목"), pg("노트/글.md", "글"), pg("노트/다른.md", "다른 문서"),
         pg("terms/순매출.md", "순매출", ["net"])]
RENAME = ({"노트/옛.md": "노트/새_제목.md"}, {"노트/옛.md": ("옛 제목", "새 제목")})

REWRITES = [
    # bare: by title (white space and case do not matter), by the file name, spaces kept
    pytest.param("앞 [[옛 제목]] 뒤 [[ 옛제목 ]] [[옛]] [[다른 문서]] [[net]]\n",
                 "앞 [[새 제목]] 뒤 [[ 새 제목 ]] [[새 제목]] [[다른 문서]] [[net]]\n", id="bare"),
    # label: in a table row the bar is written \| and stays so
    pytest.param("| [[옛 제목\\|표시]] | [[옛 제목|표시]] |\n",
                 "| [[새 제목\\|표시]] | [[새 제목|표시]] |\n", id="label"),
    # heading: kept; a link to a heading of the page itself has no target
    pytest.param("[[옛 제목#결정|라벨]] [[옛 제목#결정]] [[#결정]]\n",
                 "[[새 제목#결정|라벨]] [[새 제목#결정]] [[#결정]]\n", id="heading"),
    # path form stays a path form (and follows the new file name); other pages are not touched
    pytest.param("[[노트/옛]] [[노트/옛#h|x]] [[terms/순매출]]\n",
                 "[[노트/새_제목]] [[노트/새_제목#h|x]] [[terms/순매출]]\n", id="path form"),
]


@pytest.mark.parametrize("before, after", REWRITES)
def test_retarget_wikilinks_on_rename(before, after):
    moved, renamed = RENAME
    head = "---\ntitle: 글\naliases: ['[[옛 제목]]']\n---\n"  # front matter is never rewritten
    texts = {"노트/글.md": head + before, "노트/다른.md": "아무 링크 없음\n"}
    got = links.retarget(texts, moved, renamed, links.names(WORLD))
    assert got == {"노트/글.md": head + after}
    crlf = {"노트/글.md": (head + before).replace("\n", "\r\n")}  # line ends are kept
    assert links.retarget(crlf, moved, renamed, links.names(WORLD)) == {
        "노트/글.md": (head + after).replace("\n", "\r\n")}
    nothing = {"노트/글.md": head + after}  # applying it twice changes nothing
    assert links.retarget(nothing, moved, renamed, links.names(WORLD)) == {}


def test_retarget_relative_links_on_move():
    pages = [pg("노트/a.md", "A"), pg("노트/b.md", "B"), pg("terms/t.md", "T")]
    before = ("[b](b.md) [b2](./b.md#절) [t](../terms/t.md) ![p](../assets/p.png) [x](https://e.com/b.md)\n"
              "[b3](../노트/b.md) [anchor](#top) [none](없는.md) [out](../../x.md)\n")
    after = ("[b](../영업/b.md) [b2](../영업/b.md#절) [t](../terms/t.md) ![p](../assets/p.png) "
             "[x](https://e.com/b.md)\n[b3](../영업/b.md) [anchor](#top) [none](없는.md) [out](../../x.md)\n")
    texts = {"노트/a.md": before, "노트/b.md": "나\n", "terms/t.md": "[b](../노트/b.md) [self](t.md)\n"}
    got = links.retarget(texts, {"노트/b.md": "영업/b.md"}, None, links.names(pages))
    assert got == {"노트/a.md": after, "terms/t.md": "[b](../영업/b.md) [self](t.md)\n"}


def test_retarget_recomputes_a_moved_pages_own_links():
    pages = [pg("노트/a.md", "A"), pg("노트/b.md", "B"), pg("terms/t.md", "T")]
    own = ("[t](../terms/t.md) [b](b.md#절) [nb](./b.md) ![i](../assets/x.png) [w](https://e.com) "
           "[a](#안) [wiki](노트/b) [[B]]\n")
    want = ("[t](../../terms/t.md) [b](../b.md#절) [nb](../b.md) ![i](../../assets/x.png) [w](https://e.com) "
            "[a](#안) [wiki](노트/b) [[B]]\n")
    got = links.retarget({"노트/a.md": own}, {"노트/a.md": "노트/하위/a.md"}, None, links.names(pages))
    assert got == {"노트/a.md": want}
    # a link to a page that moves along with it stays inside the folder
    both = links.retarget({"노트/a.md": "[b](b.md)\n", "노트/b.md": "x\n"},
                          {"노트/a.md": "새/a.md", "노트/b.md": "새/b.md"}, None, links.names(pages))
    assert both == {}
    # the way a build writes links (up to the root and down) stays that way
    built = links.retarget({"terms/t.md": "[a](../노트/a.md)\n"}, {"노트/a.md": "노트/b2.md"}, None,
                           links.names(pages))
    assert built == {"terms/t.md": "[a](../노트/b2.md)\n"}


def test_retarget_keeps_images_pointing_at_assets():
    sized = "![매출|300](../assets/ab12.png)\n![](../assets/cd.webp \"제목\")\n"
    got = links.retarget({"노트/a.md": sized}, {"노트/a.md": "노트/x/y/a.md"}, None, links.names([]))
    assert got == {"노트/a.md": "![매출|300](../../../assets/ab12.png)\n![](../../../assets/cd.webp \"제목\")\n"}
    # out of a folder to the top level of `wiki/`
    flat = links.retarget({"노트/a.md": "![](../assets/ab12.png)\n"}, {"노트/a.md": "a.md"}, None, links.names([]))
    assert flat == {"노트/a.md": "![](assets/ab12.png)\n"}


def test_retarget_leaves_code_alone():
    pages = [pg("노트/옛.md", "옛 제목"), pg("노트/글.md", "글")]
    body = ("[[옛 제목]] 진짜\n`[[옛 제목]]` 코드\n```\n[[옛 제목]]\n[b](옛.md)\n```\n~~~md\n[[옛 제목]]\n~~~\n"
            "````\n```\n[[옛 제목]]\n````\n``둘 `[[옛 제목]]` 둘``\n[[옛 제목]] 끝\n")
    head = "---\ntitle: 글\nnote: '[[옛 제목]] [x](옛.md)'\n---\n"
    got = links.retarget({"노트/글.md": head + body}, *RENAME, links.names(pages))
    expected = (head + body).replace("[[옛 제목]] 진짜", "[[새 제목]] 진짜").replace("[[옛 제목]] 끝", "[[새 제목]] 끝")
    assert got == {"노트/글.md": expected}
    assert got["노트/글.md"].count("[[옛 제목]]") == 6
    # a fence that never closes runs to the end
    open_fence = links.retarget({"노트/글.md": "```\n[[옛 제목]]\n"}, *RENAME, links.names(pages))
    assert open_fence == {}


# --- scan -------------------------------------------------------------------------------------

def test_scan_finds_links_tags_headings():
    body = ("# 제목 하나\n본문 [[순매출]] [[순매출|라벨]] [[순매출#정의]] [[#개요]] #태그 #a/b-c 와 # 아님\n"
            "| [[x\\|y]] |\n## 둘 ##\n[r](../a/b.md#h) ![사진|300](../assets/p.png) ![](p.png) "
            "[abs](http://e.com/a.md) [img](//e.com/a.png) ![d](data:image/png;base64,AA) [m](mailto:a@b.c)\n"
            "###### 여섯\n####### 일곱\n#붙음 #1 #" + "가" * 51 + "\n")
    found = links.scan(body)
    wiki_links = [l for l in found["links"] if l["kind"] == "wiki"]
    assert [(l["target"], l["heading"], l["label"], l["line"]) for l in wiki_links] == [
        ("순매출", "", None, 2), ("순매출", "", "라벨", 2), ("순매출", "정의", None, 2), ("", "개요", None, 2),
        ("x", "", "y", 3)]
    first = wiki_links[0]
    assert body[first["start"]:first["end"]] == "[[순매출]]" and body[first["tstart"]:first["tend"]] == "순매출"
    assert [(l["src"], l["line"]) for l in found["links"] if l["kind"] == "md"] == [("../a/b.md#h", 5)]
    assert [(i["src"], i["alt"], i["width"]) for i in found["images"]] == [
        ("../assets/p.png", "사진", 300), ("p.png", "", None)]
    assert [t["name"] for t in found["tags"]] == ["태그", "a/b-c", "붙음"]
    assert [(h["level"], h["text"], h["line"]) for h in found["headings"]] == [
        (1, "제목 하나", 1), (2, "둘", 4), (6, "여섯", 6)]


def test_scan_skips_code_and_front_matter():
    text = ("---\ntitle: x\ntags: ['#머리']\nnote: '[[머리]] #머리 [a](a.md)'\n---\n"
            "# 진짜 제목\n[[본문]] #본문태그\n`[[코드]] #코드태그`\n```\n[[펜스]] #펜스태그\n# 펜스 제목\n```\n"
            "~~~\n[[물결]]\n~~~\n``a ` [[이중]] ``\n[[끝]]\n")
    found = links.scan(text)
    assert [l["target"] for l in found["links"]] == ["본문", "끝"]
    assert [t["name"] for t in found["tags"]] == ["본문태그"]
    assert [h["text"] for h in found["headings"]] == ["진짜 제목"]
    assert found["links"][0]["line"] == 2  # lines count from the body
    assert text[found["links"][0]["start"]:found["links"][0]["end"]] == "[[본문]]"
    crlf = links.scan(text.replace("\n", "\r\n"))
    assert [l["target"] for l in crlf["links"]] == ["본문", "끝"]
    assert links.scan("") == {"links": [], "images": [], "tags": [], "headings": []}


def test_scan_is_linear_on_hostile_text():
    hostile = ["[[" * 50_000, "[[a" * 33_000, "[a" * 50_000, "![" * 50_000, "`" * 100_000, "`a" * 50_000,
               "#a " * 33_000, "#" * 100_000, "[x](" * 25_000, "[[" + "a" * 100_000, "\n".join(["[["] * 50_000),
               "```\n" * 25_000, "[[a|" * 25_000 + "]]", "[x](" + "(" * 100_000, "[" + "a" * 100_000 + "]("]
    began = time.monotonic()
    for text in hostile:
        links.scan(text)
        links.retarget({"a.md": text[:200_000]}, {"a.md": "b/a.md"}, {"a.md": ("a", "b")}, links.names([]))
    assert time.monotonic() - began < 5
    one = time.monotonic()
    links.scan("[[" * 50_000)
    assert time.monotonic() - one < 1


# --- names ------------------------------------------------------------------------------------

def test_names_precedence_path_title_alias_stem():
    pages = [pg("노트/가.md", "나", ["다"]), pg("노트/나.md", "라", ["마"]), pg("노트/다.md", "바"),
             pg("마/바.md", "노트/가")]
    found, ambiguous = links.names(pages)
    assert found[links.link_key("노트/가")] == "노트/가.md"  # a path form beats the title "노트/가" of 마/바.md
    assert found["나"] == "노트/가.md"        # a title beats the stem of 노트/나.md
    assert found["다"] == "노트/가.md"        # an alias beats the stem of 노트/다.md
    assert found["라"] == "노트/나.md" and found["마"] == "노트/나.md" and found["바"] == "노트/다.md"
    assert found["가"] == "노트/가.md"        # the stem, when nothing else has it
    assert links.names([]) == ({}, [])
    index = links.names([pg("index.md", "목차"), pg("terms/순매출.md", "순매출")])[0]
    assert index == {"index": "index.md", "terms/순매출": "terms/순매출.md", "목차": "index.md", "순매출": "terms/순매출.md"}
    assert links.resolve("노트/나", "terms/x.md", found) == "노트/나.md"
    assert links.resolve("나", "terms/x.md", found) == "노트/가.md"
    assert links.resolve("없음", "terms/x.md", found) is None
    assert links.resolve("노트", "terms/x.md", found) is None
    assert links.resolve("나/가", "terms/x.md", found) is None  # a target with a slash is a path form only
    # relative links read from the folder of the page that holds them
    assert links.resolve("../노트/가.md", "terms/x.md", found) == "노트/가.md"
    assert links.resolve("가.md#절", "노트/z.md", found) == "노트/가.md"
    assert links.resolve("../../x.md", "노트/z.md", found) is None  # leaves wiki/
    assert links.resolve("없는.md", "노트/z.md", found) is None
    assert links.resolve("../가.md", "노트/z.md", found) is None  # no such page from there
    assert links.resolve("../노트/가.md", "노트/z.md", found) == "노트/가.md"


def test_ambiguous_titles_are_reported():
    pages = [pg("a/x.md", "같은"), pg("b/y.md", "같은"), pg("c/z.md", "다름", ["같은"]), pg("d/w.md", "고유"),
             pg("e/고유.md", "다른 고유"), pg("f/same.md", "same", ["same"])]
    found, ambiguous = links.names(pages)
    assert found["같은"] == "a/x.md"  # first in rel order
    assert ambiguous == ["같은", "고유"]  # two titles; a title and another page's file name
    assert found["고유"] == "d/w.md"
    assert "same" not in ambiguous      # a page that names itself twice is not ambiguous
    assert links.names([pg("a/x.md", "A"), pg("b/x.md", "B")])[1] == ["x"]  # two files of one stem
    # a rename to a title that is not unique is written as a path form, so that it reaches its page
    pages = [pg("노트/옛.md", "옛 제목"), pg("노트/글.md", "글"), pg("영업/새.md", "새 제목")]
    got = links.retarget({"노트/글.md": "[[옛 제목]] [[옛 제목#h|x]]\n"}, *RENAME, links.names(pages))
    assert got == {"노트/글.md": "[[노트/새_제목]] [[노트/새_제목#h|x]]\n"}
    odd = links.retarget({"노트/글.md": "[[옛 제목]]\n"}, {"노트/옛.md": "노트/새_제목.md"},
                         {"노트/옛.md": ("옛 제목", "a|b [c]")}, links.names(pages))
    assert odd == {"노트/글.md": "[[노트/새_제목]]\n"}  # a title that cannot be written in a link
    # rejected pages are not part of it
    assert links.names([pg("a/x.md", "같은"), pg("b/y.md", "같은", status="rejected")])[1] == []


def test_rejected_pages_do_not_resolve():
    pages = [pg("a/x.md", "열림"), pg("a/y.md", "닫힘", ["별명"], status="rejected")]
    found = links.names(pages)[0]
    assert links.resolve("열림", "a/z.md", found) == "a/x.md"
    for target in ("닫힘", "별명", "y", "a/y", "../a/y.md"):
        assert links.resolve(target, "a/z.md", found) is None
    assert set(found.values()) == {"a/x.md"}


def test_link_key_folds_space_case_nfc():
    assert links.link_key("  Net  Sales\t") == "netsales"
    assert links.link_key("순 매 출") == "순매출"
    assert links.link_key(unicodedata.normalize("NFD", "한글 제목")) == links.link_key("한글제목")
    assert links.link_key(unicodedata.normalize("NFD", "한글")) == unicodedata.normalize("NFC", "한글")
    assert links.link_key("ÀB") == "àb" and links.link_key("Straße") == "straße"  # what `toLowerCase` makes
    assert links.link_key("") == "" and links.link_key(" \n ") == ""


# --- ownership and apply ----------------------------------------------------------------------

def test_retarget_keeps_ownership_of_an_owned_block(project, scripted):
    build(project)
    target, moved_to = "terms/순매출.md", "terms/순매출_2.md"
    holders = {p.rel for p in wiki.pages(project) if p.block and "terms/순매출.md" in p.block}
    assert {"rules/환불_제외.md", "sources/shop.md", "index.md"} <= holders
    for rel in holders:
        assert page(project, rel).owned and "순매출" in page(project, rel).block
    (project.wiki / target).rename(project.wiki / moved_to)  # the caller moves the file first
    out = links.apply_retarget(project, {target: moved_to})
    assert out["failed"] == []
    assert {item["path"] for item in out["changed"]} == holders
    for rel in holders:
        after = page(project, rel)
        assert after.owned and after.origin == "ai" and after.status == "draft"
        assert moved_to in after.block and target not in after.block
    # the front matter of a page is the same but for its `auto_sha`
    rule = page(project, "rules/환불_제외.md")
    assert rule.meta["built_from"] and rule.meta["sources"] and rule.meta["title"] == "환불 제외"
    before_build = files(project)
    scripted.prompts.clear()
    result = build(project)
    assert result["pages"]["new"] == result["pages"]["updated"] == result["pages"]["waiting"] == 0
    assert result["pages"]["removed"] == 0 and files(project) == before_build  # askdb sees nothing to change
    for rel in holders:
        assert page(project, rel).owned


def test_retarget_keeps_reviewed(project, scripted):
    build(project)
    rule = page(project, "rules/환불_제외.md")
    wiki.act(project, "rules", "환불_제외", "review", wiki.sha(rule.raw))
    assert page(project, "rules/환불_제외.md").status == "reviewed"
    (project.wiki / "terms/순매출.md").rename(project.wiki / "terms/순매출_2.md")
    links.apply_retarget(project, {"terms/순매출.md": "terms/순매출_2.md"})
    after = page(project, "rules/환불_제외.md")
    assert after.status == "reviewed" and after.owned and "순매출_2.md" in after.block
    # a person's page (no markers, no auto_sha) does not get one
    path = project.wiki / "topics/내글.md"
    path.write_text(note("내글", "[순매출](../terms/순매출_2.md) [[순매출]]\n"), encoding="utf-8")
    (project.wiki / "terms/순매출_2.md").rename(project.wiki / "terms/순매출_3.md")
    links.apply_retarget(project, {"terms/순매출_2.md": "terms/순매출_3.md"})
    mine = page(project, "topics/내글.md")
    assert "auto_sha" not in mine.meta and not mine.owned and "순매출_3.md" in mine.before


def test_a_failed_rewrite_is_reported_not_hidden(blank, monkeypatch):
    for rel in ("노트/a.md", "노트/b.md", "노트/c.md"):
        put(blank, rel, note(rel[3], "[[옛 제목]]\n"))
    put(blank, "노트/새_제목.md", note("새 제목"))
    real = wiki.write_file

    def failing(path, data):
        if path.name == "b.md":
            raise PermissionError("locked")
        real(path, data)

    monkeypatch.setattr(wiki, "write_file", failing)
    out = links.apply_retarget(blank, {"노트/옛.md": "노트/새_제목.md"}, {"노트/옛.md": ("옛 제목", "새 제목")})
    assert out["failed"] == ["노트/b.md"]
    assert [item["path"] for item in out["changed"]] == ["노트/a.md", "노트/c.md"]
    assert "[[새 제목]]" in (blank.wiki / "노트/a.md").read_text(encoding="utf-8")
    assert "[[옛 제목]]" in (blank.wiki / "노트/b.md").read_text(encoding="utf-8")  # not rolled back, not hidden
    assert "[[새 제목]]" in (blank.wiki / "노트/c.md").read_text(encoding="utf-8")


def test_dry_run_writes_nothing(blank):
    put(blank, "노트/옛.md", note("옛 제목", "[a](a.md)\n"))
    put(blank, "노트/a.md", note("A", "[[옛 제목]] [[옛 제목]] [옛](옛.md)\n"))
    put(blank, "노트/b.md", note("B", "없음\n"))
    before = files(blank)
    moved, renamed = {"노트/옛.md": "영업/새.md"}, {"노트/옛.md": ("옛 제목", "새 제목")}
    out = links.apply_retarget(blank, moved, renamed, dry=True)
    assert out == {"changed": [{"path": "노트/a.md", "title": "A", "count": 3},
                               {"path": "영업/새.md", "title": "새 제목", "count": 1}], "failed": []}
    assert files(blank) == before  # bytes and modification times
    real = links.apply_retarget(blank, moved, renamed)  # before the move: the page is found at its old rel
    assert real == out and files(blank) != before
    assert "[[새 제목]] [[새 제목]] [옛](../영업/새.md)" in read(blank, "노트/a.md")
    assert "[a](../노트/a.md)" in read(blank, "노트/옛.md")  # (the file itself moves in the caller)


# --- backlinks and search ---------------------------------------------------------------------

def test_backlinks(blank):
    put(blank, "terms/순매출.md", note("순매출", "정의\n"))
    put(blank, "노트/영업/목표.md", note("목표", "머리\n[[순매출]] 기준 [[순매출#정의|정의]] 와 `[[순매출]]`\n\n"
                                         "다음 [상대](../../terms/순매출.md)\n```\n[[순매출]]\n```\n"))
    put(blank, "노트/가.md", note("가", "x\n" * 5 + "".join(f"줄 {i} [[term/순매출]] [[순매출]]\n" for i in range(5))))
    put(blank, "노트/나.md", note("나", "[[다른]] [[노트/영업/목표]]\n", extra="aliases: [순매출]\n"))
    put(blank, "노트/닫힘.md", note("닫힘", "[[순매출]]\n").replace("draft", "rejected"))
    put(blank, "terms/순매출.md", note("순매출", "스스로 [[순매출]]\n"))
    found = links.backlinks(blank, "terms/순매출.md")
    assert [(b["path"], b["title"]) for b in found] == [("노트/가.md", "가"), ("노트/영업/목표.md", "목표")]
    goal = found[1]["excerpts"]
    assert [(e["line"]) for e in goal] == [2, 4]  # one per line: the code span and the fence are no links
    first = goal[0]
    assert first["text"] == "[[순매출]] 기준 [[순매출#정의|정의]] 와 `[[순매출]]`"
    assert first["text"][first["start"]:first["end"]] == "[[순매출]]"
    assert goal[1]["text"][goal[1]["start"]:goal[1]["end"]] == "[상대](../../terms/순매출.md)"
    assert len(found[0]["excerpts"]) == 3  # at most three per page
    assert links.backlinks(blank, "노트/영업/목표.md")[0]["path"] == "노트/나.md"
    assert links.backlinks(blank, "노트/없음.md") == []
    for number in range(55):  # at most 50 pages
        put(blank, f"많음/{number:02}.md", note(f"많음 {number:02}", "[[순매출]]\n"))
    assert len(links.backlinks(blank, "terms/순매출.md")) == 50


def test_backlink_excerpts_are_redacted(blank):
    put(blank, "terms/목표.md", note("목표", ""))
    secret = "password: hunter22xyz"
    put(blank, "노트/a.md", note("a", f"{secret} 그리고 [[목표]] 다음\n"))
    put(blank, "노트/b.md", note("b", "긴 줄 " + "가" * 400 + " [[목표]] " + "나" * 400 + f" {secret}\n"))
    put(blank, "노트/c.md", note("c", f"[[목표]] {secret}\n"))
    found = {b["path"]: b["excerpts"][0] for b in links.backlinks(blank, "terms/목표.md")}
    for excerpt in found.values():
        assert "hunter22xyz" not in excerpt["text"] and len(excerpt["text"]) <= 160
        assert excerpt["text"][excerpt["start"]:excerpt["end"]] == "[[목표]]"
    assert "[REDACTED]" in found["노트/a.md"]["text"] and "[REDACTED]" in found["노트/c.md"]["text"]
    secret_title = put(blank, "노트/d.md", note("api_key: sk-abcdefghij1234567890", "[[목표]]\n"))
    assert "sk-abcdefghij1234567890" not in str(links.backlinks(blank, "terms/목표.md"))
    assert secret_title.exists()


def test_search_title_tag_body_order(blank):
    put(blank, "노트/a.md", note("본문 순매출 정리", "아무것도\n"))                      # title
    put(blank, "노트/b.md", note("태그만", "내용 없음\n", extra="tags: [순매출관리]\n"))   # tag (front matter)
    put(blank, "노트/c.md", note("본문만", "첫 줄\n여기에 순매출 이 있다\n"))                  # body
    put(blank, "노트/d.md", note("태그 본문", "아무 말 #순매출 끝\n"))                      # tag in the text
    put(blank, "노트/g.md", note("하나", "x\n", extra="tags: ['#순매출']\n"))            # tag, written with its #
    put(blank, "노트/e.md", note("관계없음", "다른 이야기\n"))
    put(blank, "노트/f.md", note("닫힘 순매출", "순매출\n").replace("draft", "rejected"))
    put(blank, "terms/순매출.md", note("순매출", "password: hunter22xyz 와 순매출 설명\n"))
    found = links.search(blank, "순매출")
    assert [(r["path"], r["where"]) for r in found["results"]] == [
        ("노트/a.md", "title"), ("terms/순매출.md", "title"), ("노트/d.md", "tag"), ("노트/b.md", "tag"),
        ("노트/g.md", "tag"), ("노트/c.md", "body")]
    assert found["more"] is False and "노트/f.md" not in str(found)
    body = [r for r in found["results"] if r["where"] == "body"][0]
    assert body["line"] == 2 and "순매출 이 있다" in body["excerpt"]
    assert all("hunter22xyz" not in r["excerpt"] for r in found["results"])
    tag = links.search(blank, "#순매출")  # equality, not substring
    assert [(r["path"], r["where"]) for r in tag["results"]] == [("노트/d.md", "tag"), ("노트/g.md", "tag")]
    assert links.search(blank, "#순매출관리")["results"][0]["path"] == "노트/b.md"
    for q in ("", " ", "순", "x" * 101, "#"):
        assert links.search(blank, q) == {"results": [], "more": False}
    for number in range(60):
        put(blank, f"많음/{number:02}.md", note(f"많음 {number:02}", "내용\n"))
    many = links.search(blank, "많음")
    assert len(many["results"]) == 50 and many["more"] is True
    assert len(links.search(blank, "많음", limit=5)["results"]) == 5


def test_search_korean_substring_and_nfd_input(blank):
    nfc = lambda s: unicodedata.normalize("NFC", s)
    nfd = lambda s: unicodedata.normalize("NFD", s)
    put(blank, "노트/a.md", note("한글 노트", f"{nfd('환불 처리는 7일 안에')}\n둘째 줄 Case INSENSITIVE 입니다\n"))
    put(blank, "노트/b.md", note(nfd("분기 보고"), "본문\n"))
    found = links.search(blank, nfd("불 처리"))
    assert [(r["path"], r["where"], r["line"]) for r in found["results"]] == [("노트/a.md", "body", 1)]
    assert "환불 처리는" in found["results"][0]["excerpt"]
    assert links.search(blank, nfc("불 처리"))["results"] == found["results"]
    assert [r["path"] for r in links.search(blank, nfd("분기"))["results"]] == ["노트/b.md"]
    assert links.search(blank, "case insens")["results"][0]["line"] == 2
    assert links.search(blank, "없는 말")["results"] == []


def test_cache_follows_file_changes(blank, monkeypatch):
    links.clear_cache(blank)
    put(blank, "노트/a.md", note("a", "[[b]] 첫째\n"))
    put(blank, "노트/b.md", note("b", "나\n"))
    calls = []
    real = links.scan
    monkeypatch.setattr(links, "scan", lambda text: calls.append(text) or real(text))
    assert [r["path"] for r in links.backlinks(blank, "노트/b.md")] == ["노트/a.md"]
    assert len(calls) == 2
    links.search(blank, "첫째")
    links.backlinks(blank, "노트/b.md")
    assert len(calls) == 2  # nothing changed: nothing was scanned again
    put(blank, "노트/a.md", note("a", "다른 말만 있다\n"))  # a different size
    assert links.backlinks(blank, "노트/b.md") == [] and len(calls) == 3
    assert links.search(blank, "첫째")["results"] == [] and links.search(blank, "다른 말")["results"]
    put(blank, "노트/c.md", note("c", "[[b]] 새 글\n"))
    assert [r["path"] for r in links.backlinks(blank, "노트/b.md")] == ["노트/c.md"]
    (blank.wiki / "노트/c.md").unlink()
    assert links.backlinks(blank, "노트/b.md") == []
    path = put(blank, "노트/a.md", note("a", "다른 말만 있다\n"))  # same size, later time
    stat = path.stat()
    path.write_text(note("a", "다른 말이 있다\n"), encoding="utf-8")
    import os
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert links.search(blank, "말이 있다")["results"][0]["path"] == "노트/a.md"
    # over the size of the cache the text is not kept, and search still finds it
    monkeypatch.setattr(links, "MAX_CACHE_TEXT", 1)
    assert links.search(blank, "말이 있다")["results"][0]["path"] == "노트/a.md"
    assert all(entry.folded is None for entry in links._cache[str(blank.root)].values())


# --- the link graph (design wiki more §3) ----------------------------------------------------

def _linked(tmp_path):
    project = Project(tmp_path / "ws" / "g")
    project.init()
    folder = project.wiki / "노트"
    folder.mkdir(parents=True)
    pages = {"a": "[[b]] [[b]] [c](c.md) ![x](../assets/x.png) [[a]] [[없는 것]]", "b": "[[A별칭]]", "c": "끝",
             "d": "홀로 [[버림]]", "e": "[[a]]"}
    for name, body in pages.items():
        front = "---\ntitle: " + name + ("\naliases: [A별칭]" if name == "a" else "") + "\n---\n"
        (folder / f"{name}.md").write_text(front + body + "\n", encoding="utf-8")
    (folder / "버림.md").write_text("---\ntitle: 버림\nstatus: rejected\n---\n[[c]]\n", encoding="utf-8")
    return project


def test_graph_edges_are_the_backlinks(tmp_path):
    project = _linked(tmp_path)
    found = links.graph(project)
    edges = {(e["from"], e["to"]) for e in found["edges"]}
    assert edges == {(b["path"], node["id"]) for node in found["nodes"]
                     for b in links.backlinks(project, node["id"])}
    assert {e["count"] for e in found["edges"] if e["from"] == "노트/a.md" and e["to"] == "노트/b.md"} == {2}
    assert "노트/버림.md" not in {n["id"] for n in found["nodes"]}
    assert [o["title"] for o in found["orphans"]] == ["d"] and found["cut"] is False


def test_graph_neighbourhood_ghosts_and_caps(tmp_path, monkeypatch):
    project = _linked(tmp_path)
    ids = lambda found: sorted(n["id"].removeprefix("노트/").removesuffix(".md") for n in found["nodes"])
    assert ids(links.graph(project, "노트/c.md")) == ["a", "c"]
    assert ids(links.graph(project, "노트/c.md", depth=2)) == ["a", "b", "c", "e"]
    assert "?없는것" not in ids(links.graph(project))
    ghosted = links.graph(project, missing=True)
    assert [n["title"] for n in ghosted["nodes"] if n.get("missing")] == ["없는 것"]
    monkeypatch.setattr(links, "MAX_NODES", 2)
    cut = links.graph(project, "노트/e.md", depth=2)
    assert cut["cut"] and ids(cut) == ["a", "e"]
    with pytest.raises(wiki.NotFound):
        links.graph(project, "../x.md")


def test_graph_analysis_extends_beyond_drawing(tmp_path, monkeypatch):
    project = _linked(tmp_path)
    monkeypatch.setattr(links, "MAX_NODES", 2)
    data = links.graph(project, missing=True, detail=True)
    assert data["cut"] and len(data["nodes"]) == 2
    assert len(data["network"]["nodes"]) == 6 and not data["network"]["cut"]
    assert data["missing_count"] == 1
    assert ("노트/a.md", "노트/b.md", 2) in data["network"]["edges"]


def test_warm_search_rereads_changed_pages_and_checks_only_semantic_candidates(blank, monkeypatch):
    import os
    from askdb import vectors

    first = put(blank, "노트/가.md", note("결제", "매출 합계"))
    put(blank, "노트/나.md", note("납입", "예정일"))
    put(blank, "노트/다.md", note("제외", "없음").replace("draft", "rejected"))
    assert links.search(blank, "결제")["results"][0]["title"] == "결제"
    reads = []
    read = wiki.read_page

    def counted(rel, *args, **kwargs):
        reads.append(rel)
        return read(rel, *args, **kwargs)

    monkeypatch.setattr(wiki, "read_page", counted)
    assert links.search(blank, "납입")["results"][0]["title"] == "납입"
    assert not reads
    stamp = first.stat()
    replacement = first.with_suffix(".tmp")
    replacement.write_text(note("완료", "분기 합계"), encoding="utf-8", newline="")
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(first)
    assert links.search(blank, "결제")["results"] == []
    assert reads == ["노트/가.md"]
    assert links.search(blank, "분기")["results"][0]["title"] == "완료"
    found = links.search(blank, "완료")
    reads.clear()
    paths = ["노트/가.md", "노트/나.md", "노트/나.md", "노트/다.md", "노트/없음.md", "../탈출.md"]
    monkeypatch.setattr(vectors, "similar", lambda *a, **kw:
                        [{"path": p, "content": "내용", "start_line": 1} for p in paths])
    result = links.by_meaning(blank, "완료", found)
    assert [(r["path"], r["where"]) for r in result["results"]] == [
        ("노트/가.md", "title"), ("노트/나.md", "meaning")]
    assert "노트/가.md" not in reads and len(reads) <= 2
    (blank.wiki / "노트/나.md").unlink()
    assert links.by_meaning(blank, "완료", found) == found


def test_warm_search_only_opens_body_excerpts_that_fit(blank, monkeypatch):
    for i in range(20):
        put(blank, f"노트/{i:02d}.md", note(f"문서 {19 - i:02d}", f"머리\n모두 찾을 문장 {i}"))
    links.search(blank, "없는 단어")
    reads = []
    real = wiki.read_page

    def counted(rel, *args, **kwargs):
        reads.append(rel)
        return real(rel, *args, **kwargs)

    monkeypatch.setattr(wiki, "read_page", counted)
    result = links.search(blank, "찾을 문장", limit=2)
    assert result["more"] and [row["title"] for row in result["results"]] == ["문서 00", "문서 01"]
    assert [row["excerpt"] for row in result["results"]] == ["모두 찾을 문장 19", "모두 찾을 문장 18"]
    assert len(reads) == 2
