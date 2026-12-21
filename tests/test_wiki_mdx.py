"""MDX notes of the wiki, the server's side (docs/design-mdx.md §1, §2, §5, §8): every place that took ".md" for "a
page" has a case here with an `.mdx` page. The parser has its own tests (test_mdx.py); these use it as the server does.
Real temporary folders; no model, no network."""
from __future__ import annotations

import datetime as dt
import os
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from askdb import md, wiki, wiki_ai, wiki_assets as assets, wiki_fs, wiki_history, wiki_links as links, wiki_share
from askdb.config import Project
from test_wiki import build, project as shop, quick, rows, scripted  # noqa: F401 (fixtures)
from test_wiki_assets import age, png

DAY = dt.date(2026, 12, 17)
SHELL = '<Callout type="tip" title="참고 [[대상]]">\n본문 [상대](대상.md) 끝\n</Callout>\n'


@pytest.fixture
def project(tmp_path):
    made = Project(tmp_path / "ws" / "p")
    made.init()
    return made


def sha_of(project, rel):
    return wiki.sha((project.wiki / rel).read_bytes())


def put(project, rel, body, title=None, status="draft"):
    """A page written the way `git pull` would leave it: front matter and body, any extension."""
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    title = title or wiki.stem(rel)
    path.write_text(f"---\ntitle: {title}\nstatus: {status}\n---\n{body}", encoding="utf-8", newline="")
    return rel


def mdx_note(project, folder, title, body=None):
    rel = wiki_fs.new_note(project, folder, title, type="mdx")
    if body is not None:
        wiki.save_page(project, rel, sha_of(project, rel), body)
    return rel


def rels(project):
    return [p.rel for p in wiki.pages(project)]


def refused(code, function, *args, **given):
    with pytest.raises(wiki.WikiError) as caught:
        function(*args, **given)
    assert caught.value.code == code, (caught.value.code, str(caught.value))
    return caught.value


def body_of(project, rel):
    return wiki.held_body(wiki.find(project, rel))


# --- D1: what a page is ------------------------------------------------------------------------

def test_page_names():
    assert wiki.page_ext("a.md") == ".md" and wiki.page_ext("a.mdx") == ".mdx" and wiki.page_ext("노트.mdx") == ".mdx"
    assert wiki.page_ext(".hidden.mdx") is None and wiki.page_ext(".md") is None and wiki.page_ext(".mdx") is None
    assert wiki.page_ext("a.MDX") is None and wiki.page_ext("a.mdx.bak") is None and wiki.page_ext("a.txt") is None
    assert wiki.stem("노트/영업/a.mdx") == "a" and wiki.stem("노트/영업/a.md") == "a" and wiki.stem("x.txt") == "x.txt"
    assert wiki.page_type("a/b.mdx") == "mdx" and wiki.page_type("a/b.md") == "md" and wiki.page_type("index.md") == "md"


def test_a_new_mdx_note_is_listed_with_its_type(project):
    plain = wiki_fs.new_note(project, "", "마크다운 노트")
    made = wiki_fs.new_note(project, "", "엠디엑스 노트", type="mdx")
    assert (plain, made) == ("노트/마크다운_노트.md", "노트/엠디엑스_노트.mdx")
    assert sorted(rels(project)) == sorted([plain, made])
    found = {p.rel: wiki.summary(p, {}) for p in wiki.pages(project)}
    assert (found[plain]["type"], found[made]["type"]) == ("md", "mdx")
    assert wiki.find(project, made).title == "엠디엑스 노트" and body_of(project, made).startswith("# 엠디엑스 노트")
    assert wiki.detail(project, made)["type"] == "mdx" and wiki.detail(project, plain)["type"] == "md"
    with pytest.raises(wiki.WikiError):
        wiki_fs.new_note(project, "", "x", type="jsx")


def test_find_with_and_without_the_extension(project):
    only = mdx_note(project, "", "하나")
    assert wiki.find(project, only).rel == only                       # exact
    assert wiki.find(project, only.removesuffix(".mdx")).rel == only  # an old address: `.md` first, then `.mdx`
    assert wiki.find(project, "노트", "하나.mdx").rel == only          # the command line
    assert wiki.find(project, "노트", "하나").rel == only
    put(project, "노트/쌍.md", "마크다운\n")
    put(project, "노트/쌍.mdx", "엠디엑스\n")
    assert wiki.find(project, "노트/쌍").rel == "노트/쌍.md"             # `.md` wins a bare address
    assert wiki.find(project, "노트/쌍.mdx").rel == "노트/쌍.mdx"
    with pytest.raises(wiki.NotFound):
        wiki.find(project, "노트/없음")


def test_the_two_kinds_count_together(project, monkeypatch):
    monkeypatch.setattr(wiki, "MAX_PAGES", 3)
    put(project, "노트/a.md", "a\n")
    put(project, "노트/b.mdx", "b\n")
    put(project, "노트/c.md", "c\n")
    put(project, "노트/d.mdx", "d\n")
    # A creation limit never hides existing documents.
    assert len(wiki.pages(project)) == 4 and wiki_fs.count(project) == 4
    refused("full", wiki_fs.new_note, project, "", "넷째", type="mdx")


# --- D3: the built folders stay Markdown -----------------------------------------------------------

def test_mdx_does_not_live_in_the_built_folders(project):
    put(project, "terms/stray.mdx", "손으로 둔 것\n")
    assert "terms/stray.mdx" not in rels(project)
    exc = refused("reserved", wiki_fs.new_note, project, "terms", "용어", type="mdx")
    assert str(exc) == "MDX 노트는 이 폴더에 둘 수 없습니다."
    note = mdx_note(project, "", "옮길 것")
    sha = sha_of(project, note)
    refused("reserved", wiki_fs.move, project, note, "page", "terms", sha, True, False)
    refused("reserved", wiki_fs.move, project, note, "page", "terms", sha, True, True)   # a dry run says so too
    assert (project.wiki / note).exists()
    inside = wiki_fs.new_note(project, "terms", "용어2")
    from askdb import wiki_mdx
    refused("reserved", wiki_mdx.convert, project, inside, "mdx", None, True, True)
    assert inside.endswith(".md") and (project.wiki / inside).exists()


def test_restore_refuses_mdx_into_a_built_folder(project):
    note = mdx_note(project, "", "되살릴 것")
    wiki_fs.delete(project, note, "page")
    item = wiki_fs.trash(project)["items"][0]
    assert item["format"] == "mdx" and item["type"] == "page"
    # the record says it came from a built folder (a forged or old record): refused, nothing restored
    data = wiki.read_json(wiki_fs.trash_folder(project) / item["id"] / "item.json")
    data["rel"] = "terms/되살릴_것.mdx"
    wiki.write_json(wiki_fs.trash_folder(project) / item["id"] / "item.json", data)
    refused("reserved", wiki_fs.restore, project, item["id"])
    assert not (project.wiki / "terms").exists() or not list((project.wiki / "terms").glob("*"))


# --- D2: x.md and x.mdx are one name --------------------------------------------------------------------

def test_a_second_note_with_the_same_stem_is_numbered(project):
    first = wiki_fs.new_note(project, "", "문서")
    second = wiki_fs.new_note(project, "", "문서", type="mdx")
    third = wiki_fs.new_note(project, "", "문서", type="mdx")
    assert (first, second, third) == ("노트/문서.md", "노트/문서-2.mdx", "노트/문서-3.mdx")
    fourth = wiki_fs.new_note(project, "", "문서")
    assert fourth == "노트/문서-4.md"
    copy = wiki_fs.duplicate(project, second)   # a copy keeps the type and takes the next free stem
    assert copy.endswith(".mdx") and wiki.stem(copy).startswith("문서")


def test_rename_keeps_the_extension_and_refuses_a_taken_stem(project):
    a = wiki_fs.new_note(project, "", "에이")
    b = mdx_note(project, "", "비", "# 비\n\n본문\n")
    refused("exists", wiki_fs.rename, project, b, "page", "에이", sha_of(project, b))
    done = wiki_fs.rename(project, b, "page", "씨", sha_of(project, b))
    assert done["path"] == "노트/씨.mdx" and (project.wiki / "노트/씨.mdx").exists() and not (project.wiki / b).exists()
    assert body_of(project, "노트/씨.mdx").startswith("# 씨\n")        # the heading follows, as for `.md`
    again = wiki_fs.rename(project, "노트/씨.mdx", "page", "씨 둘", sha_of(project, "노트/씨.mdx"), dry=True)
    assert again["path"] == "노트/씨_둘.mdx" and (project.wiki / "노트/씨.mdx").exists()
    assert wiki.find(project, a).rel == a


def test_move_keeps_the_extension_and_refuses_a_taken_stem(project):
    for name in ("영업", "인사", "노트"):
        wiki_fs.new_folder(project, "", name)
    put(project, "영업/x.md", "마크다운\n")
    moving = mdx_note(project, "영업", "x", "내용\n")
    assert moving == "영업/x-2.mdx"   # the stem x is taken by x.md already
    free = mdx_note(project, "인사", "x", "인사 내용\n")
    assert free == "인사/x.mdx"
    put(project, "영업/y.md", "y\n")
    put(project, "인사/y.mdx", "y\n")
    refused("exists", wiki_fs.move, project, "인사/y.mdx", "page", "영업", sha_of(project, "인사/y.mdx"), True, False)
    done = wiki_fs.move(project, "인사/x.mdx", "page", "노트", sha_of(project, "인사/x.mdx"))
    assert done["path"] == "노트/x.mdx" and (project.wiki / "노트/x.mdx").exists()


def test_restore_numbers_a_stem_that_was_taken_meanwhile(project):
    gone = mdx_note(project, "", "사라질 것", "# 사라질 것\n\n내용\n")
    kept = (project.wiki / gone).read_bytes()
    wiki_fs.delete(project, gone, "page", sha_of(project, gone))
    taken = wiki_fs.new_note(project, "", "사라질 것")            # the `.md` with the same stem
    assert taken == "노트/사라질_것.md"
    restored = wiki_fs.restore(project, wiki_fs.trash(project)["items"][0]["id"])
    assert restored == "노트/사라질_것-2.mdx" and (project.wiki / restored).read_bytes() == kept


def test_trash_and_restore_keep_the_type_and_the_bytes(project):
    rel = mdx_note(project, "", "휴지통", "# 휴지통\n\n<Callout type=\"tip\">\n안\n</Callout>\n")
    before = (project.wiki / rel).read_bytes()
    wiki_fs.delete(project, rel, "page", sha_of(project, rel))
    assert rel not in rels(project) and wiki_fs.trash(project)["items"][0]["format"] == "mdx"
    back = wiki_fs.restore(project, wiki_fs.trash(project)["items"][0]["id"])
    assert back == rel and (project.wiki / back).read_bytes() == before


def test_a_pair_that_arrives_from_outside_is_listed_and_the_md_wins_a_link(project):
    put(project, "노트/쌍.md", "마크다운 본문\n", title="쌍")
    put(project, "노트/쌍.mdx", "엠디엑스 본문\n", title="쌍")
    put(project, "노트/링크.md", "[[노트/쌍]] [[쌍]]\n")
    assert {"노트/쌍.md", "노트/쌍.mdx"} <= set(rels(project))
    known = links.names(wiki.pages(project))
    assert links._by_name("노트/쌍", known) == "노트/쌍.md" and links._by_name("쌍", known) == "노트/쌍.md"
    assert [b["path"] for b in links.backlinks(project, "노트/쌍.md")] == ["노트/링크.md"]
    assert links.backlinks(project, "노트/쌍.mdx") == []
    # a relative link that names the extension reaches that page
    assert links._by_path("쌍.mdx", "노트/링크.md", known) == "노트/쌍.mdx"
    assert links._by_path("쌍.md", "노트/링크.md", known) == "노트/쌍.md"


# --- save, drafts, history --------------------------------------------------------------------------------

BODY = ('# 제목\n\n<Callout type="warn" title="주의">\n한글 본문과 `코드` {1 + 1}\n</Callout>\n\n'
        'import Foo from "./foo"\n\n<Tabs>\n  <Tab label="가">내용</Tab>\n</Tabs>\n')


def test_a_save_keeps_the_type_and_the_text_byte_for_byte(project):
    rel = mdx_note(project, "", "저장")
    done = wiki.save_page(project, rel, sha_of(project, rel), BODY)
    assert done["changed"] and (project.wiki / rel).exists() and not (project.wiki / rel.replace(".mdx", ".md")).exists()
    page = wiki.find(project, rel)
    assert wiki.held_body(page) == BODY and page.meta["status"] == "draft"
    assert wiki.detail(project, rel)["text"].endswith(BODY)
    again = wiki.save_page(project, rel, sha_of(project, rel), BODY)
    assert again["changed"] is False
    # the same normalisation `.md` gets: line ends, a final newline, no control characters
    wiki.save_page(project, rel, sha_of(project, rel), "a\r\n<A>\r\n\x07b\r\n\r\n\r\n")
    assert body_of(project, rel) == "a\n<A>\nb\n"
    with pytest.raises(wiki.WikiError):
        wiki.save_page(project, rel, sha_of(project, rel), "---\ntitle: x\n---\nbody\n")   # a front block is refused


def test_drafts_follow_the_extension_and_the_sweep_keeps_listed_pages(project):
    rel = mdx_note(project, "", "초안")
    sha = sha_of(project, rel)
    wiki_fs.draft_put(project, rel, sha, "# 초안\n\n<Card title=\"저장 전\" />\n")
    assert wiki_fs.draft_get(project, rel)["text"].startswith("# 초안")
    assert wiki_fs.draft_rel(rel) == rel and wiki_fs.draft_rel("노트/글") == "노트/글.md"
    wiki_fs.sweep_drafts(project, {r for r, _ in wiki._listing(project.wiki)})
    assert wiki_fs.draft_get(project, rel)["text"]                      # listed: kept
    wiki_fs.sweep_drafts(project, set())
    with pytest.raises(wiki.WikiError):
        wiki_fs.draft_get(project, rel)                                 # not listed: swept


def test_history_keeps_the_old_text_across_a_rename(project):
    rel = mdx_note(project, "", "기록", "# 기록\n\n첫째\n")
    wiki.save_page(project, rel, sha_of(project, rel), "# 기록\n\n둘째 <b>x</b>\n", first=True)
    before = [v["id"] for v in wiki_history.listing(project, rel)]
    assert before
    done = wiki_fs.rename(project, rel, "page", "새 기록", sha_of(project, rel))
    assert done["path"] == "노트/새_기록.mdx"
    assert [v["id"] for v in wiki_history.listing(project, done["path"])] == before


# --- links, tags, search: through the mask ---------------------------------------------------------------

def linked(project):
    put(project, "노트/대상.md", "대상\n", title="대상")
    return put(project, "노트/원문.mdx",
               SHELL + '\n```js\n[[대상]]\n```\n\n<Card href="대상.md" title="카드" />\n\n#표시 끝\n', title="원문")


def test_backlinks_of_an_mdx_page_are_found_where_they_are_written(project):
    src = linked(project)
    found = links.backlinks(project, "노트/대상.md")
    assert [b["path"] for b in found] == [src]
    lines = {e["line"]: e for e in found[0]["excerpts"]}
    assert sorted(lines) == [1, 2]                                    # the fence and the `href` prop are no links
    assert lines[1]["text"][lines[1]["start"]:lines[1]["end"]] == "[[대상]]"
    assert lines[2]["text"][lines[2]["start"]:lines[2]["end"]] == "[상대](대상.md)"
    assert lines[1]["text"].startswith("<Callout")                    # the excerpt is the source line
    assert {t["name"] for t in links.scan_page(src, wiki.split_front((project.wiki / src).read_text(encoding="utf-8"))[2])["tags"]} == {"표시"}


def test_a_rename_rewrites_the_links_of_an_mdx_source_in_place(project):
    src = linked(project)
    before = (project.wiki / src).read_text(encoding="utf-8")
    done = wiki_fs.rename(project, "노트/대상.md", "page", "새 대상", sha_of(project, "노트/대상.md"))
    assert done["path"] == "노트/새_대상.md" and [c["path"] for c in done["changed"]] == [src]
    after = (project.wiki / src).read_text(encoding="utf-8")
    assert after == before.replace("[[대상]]", "[[새 대상]]", 1).replace("[상대](대상.md)", "[상대](새_대상.md)")
    assert '<Card href="대상.md"' in after                              # a link in a prop is not tracked (said in the guide)


def test_moving_an_mdx_page_fixes_its_own_relative_links_and_pictures(project):
    made = assets.store(project, png())["name"]
    wiki_fs.new_folder(project, "", "영업")
    put(project, "terms/용어.md", "용어\n", title="용어")
    src = put(project, "노트/글.mdx", f'[용어](../terms/용어.md)\n\n<Image src="../assets/{made}" alt="그림" />\n\n![x](../assets/{made})\n')
    wiki_fs.new_folder(project, "영업", "깊은")
    done = wiki_fs.move(project, src, "page", "영업/깊은", sha_of(project, src))
    text = (project.wiki / done["path"]).read_text(encoding="utf-8")
    assert done["path"] == "영업/깊은/글.mdx"
    assert "[용어](../../terms/용어.md)" in text and f"![x](../../assets/{made})" in text
    assert f'src="../../assets/{made}"' in text                       # the `<Image>` picture follows too


def test_search_excerpts_point_at_the_source(project):
    put(project, "노트/검색.mdx",
        '# 검색\n\n<Callout type="tip" onClick={고유식}>\n가운데단어 안쪽\n</Callout>\n\n<Tabs>\n</Tabs>\n', title="검색")
    hit = links.search(project, "가운데단어")["results"]
    assert [(r["path"], r["where"], r["line"]) for r in hit] == [("노트/검색.mdx", "body", 4)]
    assert "가운데단어" in hit[0]["excerpt"]
    assert links.search(project, "onclick")["results"] == [] and links.search(project, "tabs")["results"] == []
    assert links.search(project, "고유식")["results"] == []             # the expression is no text of the note


def test_index_text_has_no_tag_noise(shop, scripted):
    build(shop)
    rel = wiki_fs.new_note(shop, "", "컴포넌트", type="mdx")
    wiki.save_page(shop, rel, sha_of(shop, rel),
                   '# 컴포넌트\n\n<Callout type="tip" title="핵심">\n유일한문장입니다\n</Callout>\n\n{1 + 1}\n')
    assert wiki.index(shop)
    got = rows(shop, f"SELECT content FROM docs.chunks WHERE source = 'wiki' AND path = '{rel}'")
    joined = " ".join(row[0] for row in got)
    assert "유일한문장입니다" in joined and "핵심" in joined
    assert "<Callout" not in joined and "type=" not in joined and "</Callout>" not in joined
    assert [rel] in rows(shop, "SELECT path FROM docs.wiki('유일한문장입니다')")
    assert [rel, "컴포넌트", "note", "draft", "human", False] in rows(
        shop, "SELECT path, title, kind, status, origin, stale FROM agents.wiki_pages")


def test_the_build_respects_a_stray_mdx_with_its_name(project):
    put(project, "terms/순매출.mdx", "손으로 둔 것\n")
    spec = {"kind": "term", "key": "k", "body": "composed", "tentative": False, "title": "순매출",
            "sources": [{"source": "s", "path": "p.md", "lines": "1-2", "sha256": "x"}],
            "block": lambda link: "AI가 쓴 내용이다.\n"}
    wiki.write_pages(project, [spec], True, set())
    assert (project.wiki / "terms/순매출-2.md").exists() and (project.wiki / "terms/순매출.mdx").read_text(encoding="utf-8").endswith("손으로 둔 것\n")


# --- pictures ---------------------------------------------------------------------------------------------------

def test_the_sweep_keeps_a_picture_only_an_image_component_names(project):
    kept, lost = (assets.store(project, png(n, n))["name"] for n in (1, 2))
    put(project, "노트/그림.mdx", f'<Image src="../assets/{kept}" alt="그림" width="300" />\n')
    age(project)
    assert assets.unused(project) == [lost]
    assert [u["path"] for u in assets.uses(project, kept)["pages"]] == ["노트/그림.mdx"]
    assert assets.uses(project, lost)["pages"] == []
    done = wiki_fs.sweep(project)
    assert done["count"] == 1 and (project.wiki / "assets" / kept).exists() and not (project.wiki / "assets" / lost).exists()


def test_a_trashed_mdx_page_still_names_its_picture(project):
    name = assets.store(project, png())["name"]
    rel = put(project, "노트/지움.mdx", f'<Image src="../assets/{name}" />\n')
    wiki_fs.delete(project, rel, "page", sha_of(project, rel))
    age(project)
    assert assets.unused(project) == []
    wiki_fs.restore(project, wiki_fs.trash(project, unused=False)["items"][0]["id"])


def test_replacing_a_picture_in_other_pages_reaches_an_image_component(project):
    old, new = (assets.store(project, png(n, n))["name"] for n in (1, 2))
    rel = put(project, "노트/바꿈.mdx", f'<Image src="../assets/{old}" />\n\n`<Image src="../assets/{old}" />`\n')
    skip = wiki_fs.new_note(project, "", "건너뜀")
    assert wiki_fs.swap_picture(project, old, new, skip) == [rel]
    text = (project.wiki / rel).read_text(encoding="utf-8")
    assert f'<Image src="../assets/{new}" />\n' in text and f"`<Image src=\"../assets/{old}\" />`" in text   # code is code


# --- the file, PDF, slides: all read the lowered text ---------------------------------------------------------

class Elements(HTMLParser):
    """Every tag, attribute name and attribute value of a page."""

    def __init__(self):
        super().__init__()
        self.tags, self.attributes, self.values = set(), [], []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        for name, value in attrs:
            self.attributes.append(name)
            self.values.append(value or "")


ATTACK = '''<script>alert(1)</script>

<img src=x onerror=alert(1)>

<Card href="javascript:alert(1)" title="나쁜 카드" onClick={alert(1)} />

<Callout type="note" title="안전한 알림" style={{color: "red"}}>
본문 {alert(2)} <a href="javascript:alert(3)">링크</a>
</Callout>

<Image src="data:text/html,<script>alert(4)</script>" alt="그림" />

<Chart data={[{"a": "x", "b": 1}]} dangerouslySetInnerHTML={{__html: "<script>"}} />
'''


def test_the_share_file_of_an_mdx_page_holds_nothing_that_runs(project):
    rel = put(project, "노트/공격.mdx", ATTACK, title="공격")
    built = wiki_share.build(project, rel, DAY)
    page = built.data.decode("utf-8")
    seen = Elements()
    seen.feed(page)
    assert "script" not in seen.tags and "iframe" not in seen.tags and "img" not in seen.tags
    assert not [a for a in seen.attributes if a.startswith("on")]
    assert not [v for v in seen.values if v.strip().lower().startswith(("javascript:", "data:", "vbscript:"))]
    assert page.lower().count("<script") == 0 and "&lt;script&gt;" in page      # the text of the attack is only text
    assert "안전한 알림" in page and "나쁜 카드" in page
    notes = built.report["mdx_notes"]
    assert notes.get("unsafe_prop", 0) >= 1 and sum(notes.values()) >= 3
    assert built.report["title"] == "공격"


def test_every_export_reads_the_lowered_text(project):
    rel = put(project, "노트/낮춤.mdx", '<Callout type="tip" title="핵심">\n본문입니다\n</Callout>\n\n{3 * 3}\n', title="낮춤")
    page = wiki.find(project, rel)
    text, notes = wiki_share._read(page)
    assert "<Callout" not in text and "본문입니다" in text and text.startswith("> [!tip] 핵심")
    assert {n["code"] for n in notes} == {"expr"}
    assert wiki_share._body(page) == text
    assert wiki.reading_body(page) == (text, notes)   # the index's reader
    plain = put(project, "노트/평범.md", "<Callout>\n그대로\n</Callout>\n", title="평범")
    assert wiki_share._read(wiki.find(project, plain)) == ("<Callout>\n그대로\n</Callout>\n", [])   # `.md` is untouched
    html = wiki_share.build(project, rel, DAY).data.decode("utf-8")
    assert "본문입니다" in html and "&lt;Callout" not in html


def test_a_parse_error_is_shared_as_plain_markdown(project):
    rel = put(project, "노트/깨짐.mdx", "앞\n\n<Callout>\n닫지 않음\n", title="깨짐")
    text, notes = wiki_share._read(wiki.find(project, rel))
    assert "닫지 않음" in text and [n["code"] for n in notes] == ["parse_error"]
    assert "닫지 않음" in wiki_share.build(project, rel, DAY).data.decode("utf-8")


# --- sync and import: a page that arrives outside askdb ---------------------------------------------------------

def test_a_page_pulled_in_by_git_is_noticed(project):
    from askdb import web, web_cats
    assert not web_cats.has_wiki(project)
    started = 0.0
    assert not web.newer_page(project.wiki, started)
    project.wiki.mkdir(exist_ok=True)
    put(project, "노트/풀.mdx", "새로 받음\n")
    os.utime(project.wiki / "노트/풀.mdx", (0, 5_000_000_000))
    assert web.newer_page(project.wiki, 1.0)
    assert web_cats.has_wiki(project)


# --- convert ---------------------------------------------------------------------------------------------------------

def test_md_to_mdx_escapes_what_would_open_a_tag_and_keeps_the_page(project):
    from askdb import mdx, wiki_mdx
    src = ("# 변환\n\n비교 a < b 와 {값} 그리고 <b>굵게</b> 입니다.\n\n```\n<Raw {x}>\n```\n\n`<i>` 와 [[링크]]\n")
    rel = put(project, "노트/변환.md", src, title="변환")
    sha = sha_of(project, rel)
    dry = wiki_mdx.convert(project, rel, "mdx", sha, True, True)
    assert dry["path"] == "노트/변환.mdx" and dry["escaped"] > 0 and "text" in dry
    assert (project.wiki / rel).exists() and not (project.wiki / dry["path"]).exists()   # a dry run writes nothing
    done = wiki_mdx.convert(project, rel, "mdx", sha, True, False)
    assert done["path"] == "노트/변환.mdx" and done["escaped"] == dry["escaped"]
    assert not (project.wiki / rel).exists()
    page = wiki.find(project, done["path"])
    assert page.meta["title"] == "변환" and wiki.held_body(page) == dry["text"]
    new = wiki.held_body(page)
    assert "```\n<Raw {x}>\n```" in new and "`<i>`" in new                   # fences and code spans stay
    assert mdx.parse(new)["error"] is None
    # the page reads the same afterwards: the lowered text, read as Markdown, is the original
    assert md.blocks(mdx.to_md(new)["markdown"]) == md.blocks(src)
    assert [v for v in wiki_history.listing(project, done["path"])]            # the old text is a version
    refused("same", wiki_mdx.convert, project, done["path"], "mdx", sha_of(project, done["path"]), True, False)


def test_mdx_to_md_lowers_the_page_and_keeps_history_links_and_pins(project):
    from askdb import mdx, wiki_mdx
    rel = put(project, "노트/컴포.mdx", '# 컴포\n\n<Callout type="tip" title="핵심">\n안\n</Callout>\n\n{2 * 2}\n', title="컴포")
    other = put(project, "노트/다른.md", "[상대](컴포.mdx) 와 [[컴포]]\n", title="다른")
    wiki_fs.pin(project, rel, True)
    wiki_fs.draft_put(project, rel, sha_of(project, rel), "# 컴포\n\n미저장\n")
    original = (project.wiki / rel).read_text(encoding="utf-8")
    dry = wiki_mdx.convert(project, rel, "md", sha_of(project, rel), True, True)
    assert dry["notes"] and [n["code"] for n in dry["notes"]] == ["expr"] and "<Callout" not in dry["text"]
    assert [c["path"] for c in dry["changed"]] == [other]
    done = wiki_mdx.convert(project, rel, "md", sha_of(project, rel), True, False)
    assert done["path"] == "노트/컴포.md" and not (project.wiki / rel).exists()
    now = (project.wiki / done["path"]).read_text(encoding="utf-8")
    assert "<Callout" not in now and "> [!tip] 핵심" in now and "컴포" in now
    assert (project.wiki / other).read_text(encoding="utf-8") == "---\ntitle: 다른\nstatus: draft\n---\n[상대](컴포.md) 와 [[컴포]]\n"
    assert wiki_fs.pins(project) == ["노트/컴포.md"]                       # the pin followed
    with pytest.raises(wiki.WikiError):
        wiki_fs.draft_get(project, rel)                                    # the draft of the old name is gone
    versions = wiki_history.listing(project, done["path"])
    assert versions and any("<Callout" in wiki_history.read(project, done["path"], v["id"])["text"] for v in versions)
    assert original  # (the version holds the text the page had before)


def test_convert_refusals(project):
    from askdb import wiki_mdx
    a = put(project, "노트/가.md", "가\n", title="가")
    with pytest.raises(wiki.Conflict):
        wiki_mdx.convert(project, a, "mdx", "0" * 64, True, False)
    refused("same", wiki_mdx.convert, project, a, "md", sha_of(project, a), True, False)
    with pytest.raises(wiki.WikiError):
        wiki_mdx.convert(project, a, "html", sha_of(project, a), True, False)
    put(project, "노트/쌍.md", "마크\n", title="쌍")
    put(project, "노트/쌍.mdx", "엠디\n", title="쌍")
    refused("exists", wiki_mdx.convert, project, "노트/쌍.md", "mdx", None, True, False)
    refused("exists", wiki_mdx.convert, project, "노트/쌍.mdx", "md", None, True, False)
    wiki.write_index(project)
    refused("system", wiki_mdx.convert, project, "index.md", "mdx", None, True, False)
    with pytest.raises(wiki.WikiError):
        wiki_mdx.convert(project, "노트/없음.md", "mdx", None, True, False)


def test_a_built_page_cannot_change_type(project):
    from askdb import wiki_mdx
    spec = {"kind": "topic", "key": "k", "body": "composed", "tentative": False, "title": "주제",
            "sources": [{"source": "s", "path": "p.md", "lines": "1-2", "sha256": "x"}],
            "block": lambda link: "AI가 쓴 내용이다.\n"}
    wiki.write_pages(project, [spec], True, set())
    refused("system", wiki_mdx.convert, project, "topics/주제.md", "mdx", None, True, False)


# --- the routes -------------------------------------------------------------------------------------------------------

def test_the_routes_make_and_convert_an_mdx_note(tmp_path):
    from starlette.testclient import TestClient
    from askdb import web
    from test_wiki_assets import API, BASE, PORT, TOKEN
    made = Project(tmp_path / "ws" / "shop")
    made.init()
    with TestClient(web.create_app(made.root.parent, PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        c.get(API)
        head = {"Origin": BASE}
        reply = c.post(API + "/tree/note", json={"folder": "", "title": "경로", "type": "mdx"}, headers=head)
        assert reply.status_code == 201 and reply.json()["path"] == "노트/경로.mdx"
        listed = c.get(API).json()["pages"]
        assert [(p["path"], p["type"]) for p in listed] == [("노트/경로.mdx", "mdx")]
        shown = c.get(f"{API}/pages/노트/경로.mdx").json()
        assert shown["type"] == "mdx" and shown["text"].endswith("# 경로\n")
        bad = c.post(API + "/tree/note", json={"folder": "terms", "title": "나쁨", "type": "mdx"}, headers=head)
        assert (bad.status_code, bad.json()["code"]) == (400, "reserved") and "MDX 노트는 이 폴더에 둘 수 없습니다." in bad.json()["error"]
        dry = c.post(API + "/tree/convert", json={"path": "노트/경로.mdx", "to": "md", "sha": shown["sha"], "dry": True}, headers=head)
        assert dry.status_code == 200 and dry.json()["path"] == "노트/경로.md" and "text" in dry.json()
        assert (made.wiki / "노트/경로.mdx").exists()
        stale = c.post(API + "/tree/convert", json={"path": "노트/경로.mdx", "to": "md", "sha": "0" * 64}, headers=head)
        assert stale.status_code == 409
        done = c.post(API + "/tree/convert", json={"path": "노트/경로.mdx", "to": "md", "sha": shown["sha"]}, headers=head)
        assert done.status_code == 200 and done.json()["path"] == "노트/경로.md" and (made.wiki / "노트/경로.md").exists()
        same = c.post(API + "/tree/convert", json={"path": "노트/경로.md", "to": "md", "sha": sha_of(made, "노트/경로.md")}, headers=head)
        assert (same.status_code, same.json()["code"]) == (400, "same")
        old = c.get(f"{API}/pages/노트/경로").json()                    # an address without an extension
        assert old["path"] == "노트/경로.md" and old["type"] == "md"


# --- the AI --------------------------------------------------------------------------------------------------------------

def test_the_ai_is_told_about_mdx_only_for_an_mdx_page(project):
    plain, _ = wiki_ai.prompt_for("edit", "제목", "고쳐 줘", "본문", [])
    told, _ = wiki_ai.prompt_for("edit", "제목", "고쳐 줘", "본문", [], mdx=True)
    assert "MDX" not in plain and "MDX" in told and "Callout" in told and "import" in told
    rel = mdx_note(project, "", "에이아이", "# 에이아이\n\n본문\n")
    base = body_of(project, rel)
    asked = wiki_ai.check(project, {"mode": "edit", "ask": "고쳐", "path": rel, "base": base, "from": 0, "to": len(base)})
    assert asked["type"] == "mdx" and asked["path"] == rel
    assert wiki_ai.check(project, {"mode": "new", "ask": "써 줘", "type": "mdx"})["type"] == "mdx"
    assert wiki_ai.check(project, {"mode": "new", "ask": "써 줘"})["type"] == "md"
    with pytest.raises(wiki.WikiError):
        wiki_ai.check(project, {"mode": "new", "ask": "써 줘", "type": "jsx"})
    reference = wiki_ai.reference_text(wiki.find(project, mdx_note(project, "", "참고", '<Callout type="tip">\n참고 글\n</Callout>\n')))
    assert "참고 글" in reference and "<Callout" not in reference


def test_a_dashboard_wiki_card_of_an_mdx_page_shows_the_lowered_text(project):
    """dash_fs._wiki_text: the card draws Markdown, so an `.mdx` page gives its lowered text, never its JSX."""
    from askdb import dash_fs
    put(project, "노트/카드.mdx", 'import X from "y"\n\n<Callout type="tip" title="알림">\n본문\n</Callout>\n')
    text = dash_fs._wiki_text(project, "노트/카드.mdx")
    assert "> [!tip] 알림" in text and "> 본문" in text
    assert "<Callout" not in text and "import X" not in text
    put(project, "노트/평범.md", "<Callout>그대로</Callout>\n")
    assert "<Callout>그대로</Callout>" in dash_fs._wiki_text(project, "노트/평범.md")   # an `.md` page is not lowered


def test_an_ai_note_is_saved_at_once_with_the_extension_of_the_chosen_type(project):
    """aijobs' journaled immediate save: `.mdx` when asked for it, `.md` otherwise and in the folders askdb builds."""
    from askdb import aijobs

    record = {"version": 1, "id": "0123456789abcdef", "title": "AI 글", "text": "본문", "folder": "", "path": None, "type": "mdx"}
    saved = aijobs.write_note(project, record)
    assert saved["path"].endswith(".mdx") and wiki.find(project, saved["path"]).meta.get("ai_created") == record["id"]
    other = aijobs.write_note(project, {**record, "id": "fedcba9876543210", "type": "md"})
    assert other["path"].endswith(".md") and not other["path"].endswith(".mdx")
    built = aijobs.write_note(project, {**record, "id": "00112233445566ff", "folder": "terms"})   # a built folder never holds MDX
    assert built["path"].endswith(".md") and not built["path"].endswith(".mdx")


def test_a_page_from_another_pc_is_never_shared_or_sent_on_whatever_its_extension(project):
    from askdb import peer_shares

    for ext in ("md", "mdx"):
        rel = put(project, f"노트/남의.{ext}", "내용입니다\n", title=f"남의 {ext}")
        path = project.wiki / rel
        path.write_text(path.read_text(encoding="utf-8").replace("status: draft", "status: draft\nfrom_peer: [pc1]"), encoding="utf-8")
        with pytest.raises(wiki_share.ShareError):
            wiki_share.build(project, rel, DAY)
        assert peer_shares.note_bytes(project, rel, False) is None
        marks = wiki_ai.peer_marks(project)
        assert marks.get(rel) == ["pc1"]
        assert wiki_ai.tainted({"sources": [{"source": wiki.SOURCE, "path": rel}]}, marks) == ["pc1"]   # an answer resting on it is marked too
