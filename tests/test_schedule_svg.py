"""Schedule blocks drawn without a script: the static figure, its fallbacks, its safety and the exports that carry it
(design-boards.md T8, T9)."""
from __future__ import annotations

import datetime as dt
import re
from html.parser import HTMLParser

import pytest

from askdb import chat_share, chats, faithful, md, schedule as S, schedule_svg as V, svg, wiki, wiki_fs, wiki_share
from askdb.config import Project

TODAY = dt.date(2026, 3, 17)
BOARD = """제목: 3월 출시 준비
## 할 일
- 로그인 화면 시안 [[디자인/로그인 화면]] @김민수 #디자인 2026-03-20 !높음
  - [x] 색 대비 확인
  - [ ] 아이콘 정리
- 결제 오류 수정 @이서연 #버그 2026-03-10~2026-03-14 40% ^pay
## 진행 중
- 베타 시험 2026-03-15~2026-03-25 <^pay
## 완료
- ◆ 출시 2026-03-31"""
TIMELINE = """제목: 3월 출시 일정
단위: 주
## 1단계
- 설계 2026-03-02~2026-03-13 ^design
- 구현 2026-03-09~2026-03-27 60% ^build <^design
- 문서 <^build 2026-03-10
## 2단계
- ◆ 출시 2026-03-31
- 배포 <^build 2026-03-30
- 날짜 없음"""

PAYLOADS = ['<img src=x onerror=alert(1)>', '"><script>alert(1)</script>', "javascript:alert(1)", "]]>", "&#x3c;script&#x3e;",
            "' onload='x", "<svg onload=alert(1)>", "a" * 300, "@import url(x)", "data:text/html;base64,AAAA", "\\u003cscript\\u003e",
            "</text><script>x</script>", "x=y:z(w)"]


class Tags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.attrs = [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, k, v or "") for k, v in attrs]

    handle_startendtag = handle_starttag


def parsed(text: str) -> Tags:
    p = Tags()
    p.feed(text)
    p.close()
    return p


def clean(text: str) -> None:
    assert "<script" not in text.lower() and " style=" not in text and "foreignobject" not in text.lower()
    assert "<a " not in text and "<img" not in text and "href=" not in text
    assert not [(t, k) for t, k, _ in parsed(text).attrs if k.startswith("on") or k in ("style", "href", "src", "srcset")]


# --- the figure ------------------------------------------------------------------------------------------------

def test_a_board_is_one_svg_with_its_table_under_it():
    html, drawn = V.figure_html("kanban", BOARD, TODAY)
    assert drawn and html.startswith('<figure class="sc-fig"><figcaption class="sc-cap">3월 출시 준비 · 기준일 2026-03-17</figcaption>')
    assert html.count("<svg class=\"sc-svg\"") == 1 and html.count("<details class=\"sc-data\">") == 1
    assert "<summary>표로 보기</summary>" in html and "<table>" in html and '<th scope="col">제목</th>' in html
    assert "기한 지남" in html and "할 일 2" in html and "진행 중 1" in html
    clean(html)
    assert svg.safe(re.search(r"<svg .*</svg>", html, re.S)[0])
    tags = set(parsed(html).tags)
    assert tags <= {"figure", "figcaption", "div", "svg", "g", "rect", "text", "title", "circle", "details", "summary", "table",
                    "thead", "tbody", "tr", "th", "td"}


def test_a_timeline_has_bars_a_milestone_a_today_line_and_a_dependency():
    html, drawn = V.figure_html("timeline", TIMELINE, TODAY)
    assert drawn
    for part in ('class="sc-bar"', 'class="sc-fill"', 'class="sc-ms"', 'class="sc-today"', ">오늘<", 'class="sc-dep"', 'class="sc-wk"',
                 "날짜 없음", ">10주<", "2026년 3월", 'class="sc-grid"'):
        assert part in html, part
    assert "순서 확인" in html and 'class="sc-late"' in html            # 문서 starts before 구현 ends
    clean(html)
    assert svg.safe(re.search(r"<svg .*</svg>", html, re.S)[0])
    for tag, name, value in parsed(html).attrs:                          # every attribute is numeric, a class or a known word
        assert name in {"class", "xmlns", "viewbox", "width", "height", "role", "aria-label", "x", "y", "x1", "x2", "y1", "y2", "d",
                        "cx", "cy", "r", "text-anchor", "scope"}, (tag, name)
        if name in {"x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "width", "height"}:
            assert re.fullmatch(r"-?\d+(\.\d+)?", value), (name, value)
        if name == "d":
            assert re.fullmatch(r"[MLZ0-9 .\-]+", value)


def test_every_zoom_draws_and_a_block_without_today_has_no_today_line():
    for zoom in ("일", "주", "월", "분기"):
        html, drawn = V.figure_html("timeline", f"단위: {zoom}\n## a\n- x 2026-03-02~2026-04-10\n- ◆ m 2026-05-01", None)
        assert drawn, zoom
        assert "오늘" not in html and "기준일" not in html and "기한 지남" not in html and 'class="sc-today"' not in html
    auto, drawn = V.figure_html("timeline", "## a\n- x 2026-03-02~2026-04-10", None)
    assert drawn and "주<" in auto


def test_the_year_is_written_when_there_is_no_today():
    none, _ = V.figure_html("kanban", "## a\n- x 2026-03-20", None)
    same, _ = V.figure_html("kanban", "## a\n- x 2026-03-20", TODAY)
    other, _ = V.figure_html("kanban", "## a\n- x 2027-03-20", TODAY)
    assert "2026년 3월 20일" in none and "3월 20일" in same and "2026년 3월 20일" not in same and "2027년 3월 20일" in other


def test_fallbacks_are_a_table_with_one_reason_and_the_source_closed():
    cases = {
        "항목이 많아 표로만 보여 줍니다.": ("kanban", "## a\n" + "".join(f"- {n}\n" for n in range(520))),
        "열이나 카드가 많아 표로 보여 줍니다.": ("kanban", "".join(f"## {n}\n- c\n" for n in range(7))),
        "날짜가 있는 항목이 없어 표로 보여 줍니다.": ("timeline", "## a\n- x\n- y"),
        "기간이 너무 길어 표로 보여 줍니다.": ("timeline", "## a\n- x 2020-01-01~2026-12-31"),
        "카드가 없습니다.": ("kanban", ""),
        "항목이 없습니다.": ("timeline", ""),
    }
    for reason, (lang, body) in cases.items():
        html, drawn = V.figure_html(lang, body, TODAY)
        assert not drawn and reason in html and "<svg" not in html, reason
        assert ("<table>" in html) or reason.endswith("없습니다.")
        if "<details" in html:
            assert '<details class="fx-code"><summary>코드 보기</summary>' in html and " open" not in html
        clean(html)
    big, _ = V.figure_html("kanban", "## a\n" + "".join(f"- {n}\n" for n in range(520)), TODAY)
    assert big.count("<tr>") == 501 and "외 20행은 이 파일에 없습니다." in big


def test_a_block_that_asks_for_the_table_gets_the_table_alone():
    html, drawn = V.figure_html("kanban", "보기: 표\n## a\n- x @k 2026-03-01", TODAY)
    assert not drawn and "<svg" not in html and "<details" not in html and "<td>x</td>" in html and "표로 보여 줍니다" not in html
    html, drawn = V.figure_html("timeline", "보기: 보드\n## a\n- x 2026-03-01", TODAY)       # the stored view, not the fence name
    assert drawn and "칸반 보드" in html and 'class="sc-card"' in html


def test_foreign_and_lenient_bodies_are_drawn_from_what_they_mean():
    html, drawn = V.figure_html("kanban", "- [ ] 가\n- [x] 나", TODAY)
    assert drawn and "할 일 1" in html and "완료 1" in html
    html, drawn = V.figure_html("timeline", "| 작업 | 시작 | 마감 |\n|---|---|---|\n| a | 2026-03-01 | 2026-03-05 |", TODAY)
    assert drawn and 'class="sc-bar"' in html
    html, drawn = V.figure_html("timeline", "## a\n- x 2026/3/1 - 2026/3/9", TODAY)
    assert drawn and 'class="sc-bar"' in html


# --- T8: nothing a card holds is ever markup --------------------------------------------------------------------------

@pytest.mark.parametrize("payload", PAYLOADS)
def test_card_text_only_appears_escaped(payload):
    word = " ".join(payload.split())[:60]
    pieces = {
        "title": f"제목: {word}\n## {word}\n- {word} @k #l 2026-03-20",
        "assignee": f"## a\n- x @{word.replace(' ', '')[:40]} 2026-03-20",
        "label": f"## a\n- x #{word.replace(' ', '')[:30]} 2026-03-20",
        "link": f"## a\n- x [[{word}]] 2026-03-20",
        "note": f"## a\n- x 2026-03-20\n  메모: {word}\n  - [ ] {word}",
        "id": f"## a\n- x 2026-03-20 ^{word.replace(' ', '')[:24]}",
    }
    for kind, body in pieces.items():
        for lang in ("kanban", "timeline"):
            html, _ = V.figure_html(lang, body, TODAY)
            clean(html)
            assert "<img" not in html and "<svg onload" not in html and "</text><script" not in html, (kind, lang)
            assert set(parsed(html).tags) <= {"figure", "figcaption", "div", "svg", "g", "rect", "text", "title", "circle", "path",
                                              "line", "details", "summary", "table", "thead", "tbody", "tr", "th", "td", "p",
                                              "pre", "code"}, (kind, lang)
            drawing = re.search(r"<svg .*</svg>", html, re.S)
            if drawing:
                assert svg.safe(drawing[0]), (kind, lang)
            wiki_share.check(html)       # the share checkers take it too
            chat_share.check(html)


def test_a_very_long_word_stays_inside_its_card():
    html, drawn = V.figure_html("kanban", "## a\n- " + "가" * 400 + " @k", TODAY)
    assert drawn and len(html) < 20_000
    widths = [float(w) for w in re.findall(r'<rect class="sc-card"[^>]* width="(\d+)"', html)]
    assert widths == [200.0]
    assert "…" in html


def test_the_page_css_uses_only_the_looks_tokens_and_no_import():
    css = V.page_css()
    assert "@import" not in css and "url(" not in css and "expression" not in css
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css) and "rgb(" not in css          # no colour of its own
    assert ".sc-fig{break-inside:avoid}" in css and "var(--lk-s8)" in css
    from askdb import look
    names = set(re.findall(r"var\(--lk-([a-z0-9-]+)", css))
    known = set(look.colours("light")) | {f"s{n}" for n in range(1, 9)} | {"font-sans"}
    assert names <= known, names - known


# --- T9: faithful, md.to_html and the exports ----------------------------------------------------------------------------

def test_the_faithful_view_draws_both_fences_and_counts_them():
    view = faithful.View(apps=False)
    view.today = TODAY
    assert 'class="sc-svg"' in view.fence("kanban", BOARD) and 'class="sc-svg"' in view.fence("timeline", TIMELINE)
    assert "<svg" not in view.fence("timeline", "## a\n- x")
    assert (view.counts["schedules"], view.counts["schedules_table"]) == (2, 1)
    assert view.fence("kanban", BOARD, top=False) is None                   # inside a quote or a list: shown as code
    assert "기준일 " + TODAY.isoformat() in view.fence("kanban", BOARD)
    assert dt.date.today() == faithful.View().today                          # the one clock read of an export
    masked = faithful.View(apps=False, mask=lambda t: t.replace("비밀", "[REDACTED]"))
    assert "비밀" not in masked.fence("kanban", "## a\n- 비밀 번호 2026-03-01")


def test_the_faithful_lists_take_every_class_of_the_figure():
    for cls in V.CLASSES:
        assert faithful.attribute_ok("g", "class", cls) is True
    assert faithful.attribute_ok("g", "class", "sc-bogus") is None
    assert V.attribute_ok("g", "class", "sc-t") is True and V.attribute_ok("g", "x", "1") is None


def test_md_to_html_draws_the_blocks_without_a_today_line():
    html = md.to_html(f"앞 글\n\n```kanban\n{BOARD}\n```\n\n```timeline\n{TIMELINE}\n```\n\n```python\nprint(1)\n```")
    assert html.count('<figure class="sc-fig">') == 2 and "기준일" not in html and "오늘" not in html.replace("<summary>", "")
    assert "<pre><code>" in html and ">print</span>" in html
    clean(html)
    quoted = md.to_html("> ```kanban\n> ## a\n> - x\n> ```")
    assert "sc-fig" in quoted or "<pre><code>" in quoted


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def test_a_note_with_both_blocks_is_shared_as_a_page_the_checker_accepts(project):
    rel = wiki_fs.new_note(project, "", "출시 일정")
    page = wiki.read_page(rel, project.wiki / rel)
    text = f"{page.head}# 출시 일정\n\n```kanban\n{BOARD}\n```\n\n```timeline\n{TIMELINE}\n```\n\n```kanban\n## a\n- x\n```\n"
    wiki.write_file(page.path, text)
    built = wiki_share.build(project, rel, today=TODAY, apps=False)
    html = built.data.decode("utf-8")
    assert html.count('<svg class="sc-svg"') == 3 and html.count('<figure class="sc-fig">') == 3 and "기준일 2026-03-17" in html
    assert "<summary>표로 보기</summary>" in html and "<script" not in html and ' style="' not in html
    assert not [k for _, k, _ in parsed(html).attrs if k.startswith("on")] and ".sc-fig{" in html
    assert '<figcaption class="sc-cap">칸반 보드 · 기준일 2026-03-17</figcaption>' in html       # a block with no title
    body = html.split("<body>")[1]
    wiki_share.check(body.rsplit("</body>", 1)[0])
    assert built.report["diagrams"] == 0


def test_a_conversation_with_both_blocks_is_shared_as_a_page_the_checker_accepts(project):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "일정")["id"]
    store.append(cid, {"id": "e1", "question": "3월 일정을 칸반으로", "at": "2026-12-16T10:00:00",
                       "text": f"보드입니다.\n\n```kanban\n{BOARD}\n```\n\n타임라인입니다.\n\n```timeline\n{TIMELINE}\n```\n"})
    built = chat_share.build(project, cid, False, 0, today=TODAY, apps=False)
    html = built.data.decode("utf-8")
    assert html.count('<svg class="sc-svg"') == 2 and "기준일 2026-03-17" in html
    assert "<script" not in html and ' style="' not in html and not [k for _, k, _ in parsed(html).attrs if k.startswith("on")]
    chat_share.check(html.split("<body>")[1].rsplit("</body>", 1)[0])


def test_a_secret_in_a_card_is_masked_in_the_shared_note(project):
    rel = wiki_fs.new_note(project, "", "비밀 시험")
    page = wiki.read_page(rel, project.wiki / rel)
    wiki.write_file(page.path, f"{page.head}# 비밀 시험\n\n```kanban\n## a\n- password = hunter2hunter2 점검 2026-03-20\n```\n")
    html = wiki_share.build(project, rel, today=TODAY, apps=False).data.decode("utf-8")
    assert "hunter2hunter2" not in html and "sc-fig" in html
