"""중요 키워드 색, the server half: md runs and HTML, shared pages and exports, the PPTX run, plain text for the
search index and copies, wiki source kept byte for byte, and the model note behind the ask body's `keywords`."""
from __future__ import annotations

import asyncio
import io
import re

import pytest
from pptx import Presentation

from askdb import (agent, backends, chart, chat_share, chats, keyword_note, keywords, koguard, md, slides, sources, wiki, wiki_ai,
                   wiki_chat, wiki_share)
from askdb.config import Project
from askdb.model import sync
from test_scope import CHOICE, HISTORY, QUESTION, TEXT, TOOL, project, sent  # noqa: F401
from test_show import asked, scope_project  # noqa: F401
from test_show import fresh as golden_of
from test_show import client as show_client

XSS = "{{k:<img src=x onerror=alert(1)>}}"


@pytest.fixture
def synced(tmp_path):
    """A synced project of its own: `test_scope.project` is shared and must keep its goldens."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "notes.md").write_text("# 환불 정책\n\n환불 금액은 매출에서 뺍니다.\n", encoding="utf-8")
    made = Project(tmp_path / "ws" / "shop")
    made.init()
    sources.add(made, str(tmp_path / "data"), "shop")
    sync(made)
    return made


@pytest.fixture
def fresh(tmp_path):
    made = Project(tmp_path / "ws" / "shop")
    made.init()
    return made


# ---- md ----------------------------------------------------------------------------------------

def test_inline_runs_carry_the_kind_of_a_model_mark():
    runs = md.inline("매출은 {{n:12.5%}} 늘었고 **{{k:환불}}** 은 빼고 {{x:모름}} 끝")
    marked = [(run["text"], run["kw"], run["bold"]) for run in runs if "kw" in run]
    assert marked == [("12.5%", "n", False), ("환불", "k", True)]
    assert md.plain("매출은 {{n:12.5%}} 늘었고 **{{k:환불}}** 은 빼고 {{x:모름}} 끝") == "매출은 12.5% 늘었고 환불 은 빼고 모름 끝"
    assert all(set(run) == {"text", "bold", "italic", "code", "strike", "href"} for run in md.inline("마크 없음 **굵게**"))


def test_no_mark_in_code_or_links_and_broken_ones_keep_their_words():
    runs = md.inline("`{{k:코드}}` [보기 {{k:링크}}](https://e.com) {{k:a{{k:b}}c}} {{k:열림")
    assert not any(run.get("kw") for run in runs if run["code"] or run["href"])
    assert [r["text"] for r in runs if r["code"]] == ["{{k:코드}}"]
    assert [r["text"] for r in runs if r["href"]] == ["보기 링크"]
    assert md.plain("끝 {{k:열림") == "끝 열림"  # an unclosed marker loses its marker
    assert md.plain("{{k:a{{k:b}}c}}") == "abc"  # the stray "}}" of the nested one goes
    assert sum(bool(r.get("kw")) for r in md.inline(" ".join(["{{k:x}}"] * 20))) == keywords.MAX_MARKS
    assert md.plain("{{chart}} {{table}}") == "{{chart}} {{table}}"  # the slides placeholders are no marks


def test_to_html_draws_marks_by_zone_and_escapes_them():
    out = md.to_html("# 제목 {{k:머리}}\n\n문단 {{k:핵심}}\n\n> 인용 {{w:경고}}\n\n| {{k:머리칸}} | b |\n|---|---|\n"
                     "| {{d:셀}} | 2 |\n\n```\n{{k:코드}}\n```\n\n- 항목 {{t:orders}}", keywords=False)
    assert "<h1>제목 머리</h1>" in out and "<th>머리칸</th>" in out
    for kind, words in (("k", "핵심"), ("w", "경고"), ("d", "셀"), ("t", "orders")):
        assert f'<span class="kw kw-{kind}">{words}</span>' in out
    assert "<pre><code>{{k:코드}}</code></pre>" in out
    safe = md.to_html(XSS)
    assert "<img" not in safe and '<span class="kw kw-k">&lt;img src=x onerror=alert(1)&gt;</span>' in safe
    assert re.findall(r"<(\w+)", md.to_html(XSS + " [a](https://e.com)")) == ["p", "span"]


def test_auto_marks_only_in_prose_and_only_when_asked():
    text = "매출이 2026-12-01 기준 12.5% 줄어 주의가 필요합니다.\n\n> 인용 12.5% 주의\n\n| a |\n|---|\n| 12.5% 주의 |"
    out = md.to_html(text, keywords=True)
    prose, rest = out.split("<blockquote>", 1)
    assert 'class="kw' in prose and 'class="kw' not in rest
    assert 'class="kw' not in md.to_html(text) and 'class="kw' not in md.to_html(text, keywords=False)
    assert 'class="kw' in md.to_html(text, keywords={"mode": "auto"}) and 'class="kw' not in md.to_html(
        text, keywords={"mode": "model"})
    assert 'class="kw' not in md.to_html("{{k:x}} 12.5%", keywords={"mode": "off"})
    assert '<span class="kw kw-t">orders</span>' in md.to_html("이 표는 orders 입니다", names=["orders"], keywords=True)


def test_unmarked_keeps_code_byte_for_byte():
    text = "a {{k:b}} `{{k:c}}` d\n```\n{{n:1}}\n```\n{{w:e}}"
    assert md.unmarked(text) == "a b `{{k:c}}` d\n```\n{{n:1}}\n```\ne"
    assert md.unmarked("마크 없음\r\n") == "마크 없음\r\n"


# ---- shared pages and exports ------------------------------------------------------------------

def test_wiki_share_carries_spans_and_the_css(fresh):
    rel = "노트/매출.md"
    (fresh.wiki / "노트").mkdir(parents=True, exist_ok=True)
    (fresh.wiki / rel).write_text("---\ntitle: 매출 정의\nstatus: draft\n---\n# 매출 {{k:정의}}\n\n"
                                  f"환불은 {{{{k:빼고}}}} 셉니다. {XSS}\n\n| {{{{k:머리}}}} |\n|---|\n| {{{{w:칸}}}} |\n",
                                  encoding="utf-8")
    page = wiki_share.build(fresh, rel).data.decode("utf-8")
    assert keywords.CSS in page
    assert '<span class="kw kw-k">빼고</span>' in page and '<span class="kw kw-w">칸</span>' in page
    assert "<th>머리</th>" in page and "{{" not in page.split("</style>", 1)[1]
    assert "<img" not in page
    off = wiki_share.build(fresh, rel, keywords_mode="off").data.decode("utf-8").split("</style>", 1)[1]
    assert 'class="kw' not in off and "환불은 빼고 셉니다." in off


def test_chat_share_carries_spans_and_the_css(fresh):
    store = chats.ChatStore(fresh)
    node = store.create("chat", None, "분기 {{k:보고}}")
    store.append(node["id"], {"id": "e1", "question": "매출은?", "at": "2026-12-11T10:00:00",
                              "text": f"## 결과 {{{{k:머리}}}}\n\n매출은 {{{{n:12.5%}}}} 늘었습니다. {XSS}"})
    built = chat_share.build(fresh, node["id"])
    page = built.data.decode("utf-8")
    assert keywords.CSS in page and built.report["title"] == "분기 보고"
    assert '<span class="kw kw-n">12.5%</span>' in page and "<h2>결과 머리</h2>" in page
    assert "<img" not in page


def test_the_answer_report_page_carries_the_css(fresh):
    answer = agent.Answer(text="매출은 {{n:12.5%}} 늘었습니다.", sql="SELECT 1", chart=None,
                          result={"columns": ["a"], "rows": [[1]], "truncated": False})
    page = chart.write_report(fresh, "질문", answer).read_text(encoding="utf-8")
    assert keywords.CSS in page and '<span class="kw kw-n">12.5%</span>' in page


def test_a_pptx_run_of_a_mark_has_its_colour_and_is_bold():
    deck = slides.from_block("# 제목 {{k:머리}}\n---\n## 장\n매출은 {{n:12.5%}} 늘고 {{w:주의}} 합니다", {})
    shown = Presentation(io.BytesIO(slides.to_pptx(deck, "p")))
    runs = [run for slide in shown.slides for shape in slide.shapes if shape.has_text_frame
            for paragraph in shape.text_frame.paragraphs for run in paragraph.runs]
    by_text = {run.text: run for run in runs}
    for words, kind in (("12.5%", "n"), ("주의", "w")):
        assert str(by_text[words].font.color.rgb) == keywords.COLOURS[kind] and by_text[words].font.bold
    assert not any("{{" in run.text for run in runs)
    title = next(run for run in runs if "머리" in run.text)   # a title: its words alone, in its own colour (slide_plan)
    assert title.text == "제목 머리" and str(title.font.color.rgb) != keywords.COLOURS["k"]


# ---- plain text and source ---------------------------------------------------------------------

def test_titles_copies_and_chat_search_are_plain(fresh):
    assert chats._first_title("{{k:매출}} 알려줘") == "매출 알려줘"
    assert wiki_chat.title_of("{{d:결론}} 노트") == "결론 노트"
    copied = chats.markdown_of("t", [{"question": "q", "text": "가 {{k:나}}\n```\n{{k:코드}}\n```"}])
    assert "가 나" in copied and "{{k:코드}}" in copied
    store = chats.ChatStore(fresh)
    node = store.create("chat", None, "대화")
    store.append(node["id"], {"id": "e1", "question": "q", "text": "환불 {{k:정책}} 은"})
    hit = store.search("환불 정책")[0]
    assert hit["match"] == "환불 정책" and "{{" not in hit["after"]


def test_wiki_keeps_markers_and_its_title_and_index_are_plain(synced):
    project = synced
    rel = "노트/키워드.md"
    body = "# {{k:키워드}} 정책\n\n환불은 {{n:12.5%}} 이고 {{w:주의}} 해야 합니다.\n```\n{{k:코드}}\n```\n"
    (project.wiki / "노트").mkdir(parents=True, exist_ok=True)
    (project.wiki / rel).write_text("---\ntitle: x\nstatus: draft\n---\n", encoding="utf-8", newline="\n")
    wiki.save_page(project, rel, wiki.sha((project.wiki / rel).read_bytes()), body)
    page = wiki.find(project, rel)
    assert body in page.raw.decode("utf-8")  # source: byte for byte
    (project.wiki / rel).write_text(body, encoding="utf-8", newline="\n")
    assert wiki.find(project, rel).title == "키워드 정책"
    wiki.index(project)
    import duckdb
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        content = "\n".join(row[0] for row in con.execute(
            "SELECT content FROM docs.chunks WHERE source = 'wiki' AND path = ?", [rel]).fetchall())
    finally:
        con.close()
    assert "환불은 12.5% 이고 주의 해야 합니다." in content and "{{n:" not in content  # searched and embedded
    assert "{{k:코드}}" in content  # code stays as written
    found = [s for s in agent.find_snippets(project, "환불 주의") if s["path"] == rel]
    assert found and "{{n:" not in found[0]["content"]


def test_the_wiki_ai_repair_path_keeps_markers():
    now, notices = wiki_ai.clean_body("가 {{k:핵심}} 나 {{n:12%}}\n\n- {{w:주의}}", "", "요청")
    assert now == "가 {{k:핵심}} 나 {{n:12%}}\n\n- {{w:주의}}" and notices == []


# ---- the model note ----------------------------------------------------------------------------

GUIDANCE = ("Mark at most a few key terms per paragraph with {{k:…}}, numbers with {{n:…}}, warnings with {{w:…}}, "
            "decisions with {{d:…}}; do not mark everything; never inside code, table headers or links.")


def test_the_guidance_golden():
    assert keywords.GUIDANCE == GUIDANCE and len(GUIDANCE) <= 400
    assert keywords.guidance({"mode": "off"}) is None


@pytest.mark.parametrize("given, mode", [({}, "auto"), ({"keywords": "auto"}, "auto"), ({"keywords": "model"}, "model"),
                                         ({"keywords": "off"}, "off"), ({"keywords": "OFF"}, "auto"),
                                         ({"keywords": 0}, "auto"), ({"keywords": ["off"]}, "auto"), (None, "auto")])
def test_the_ask_field_is_read_strictly(given, mode):
    assert keyword_note.mode_of(given) == mode
    notes = keyword_note.extra_hook(None, None, None, given if isinstance(given, dict) else {})[0]
    assert notes == ([] if mode == "off" else [GUIDANCE])


def test_the_hook_is_one_of_the_ask_hooks():
    import inspect
    from askdb import web
    assert "keyword_note.extra_hook" in inspect.getsource(web.create_app)


def _extra(field):
    notes = keyword_note.extra_hook(None, None, None, {"question": QUESTION, **field})[0]
    return agent.Extra(notes=notes) if notes else None


@pytest.mark.parametrize("mode, golden", [("ok", TOOL), ("text-only", TEXT)])
def test_the_note_reaches_the_prompt_only_when_asked(fake_cli, project, mode, golden):  # noqa: F811
    assert sent(fake_cli, project, mode, extra=_extra({"keywords": "off"})) == golden  # off: the 0.7.0 bytes
    with_note = sent(fake_cli, project, mode, extra=_extra({}))
    assert with_note.count(GUIDANCE) == 1 and with_note != golden
    assert with_note.replace("\n\n" + GUIDANCE, "", 1) == golden


@pytest.mark.parametrize("field", [{}, {"keywords": "auto"}, {"keywords": "model"}, {"keywords": "bogus"}, {"keywords": "off"}])
def test_the_ask_route_adds_the_note_unless_off(fake_cli, scope_project, tmp_path, monkeypatch, field):  # noqa: F811
    """Through the web ask: the 0.7.0 bytes of test_show with "off", one more note before the question otherwise."""
    monkeypatch.setenv("ASKDB_CITE", "0")
    monkeypatch.setenv("ASKDB_SCHEMA_NOTE", "0")  # the data's map (0.8.5) has its own test in test_show
    koguard.save_settings({"language": "any"})  # and the language rule (제한 없음)
    backends.update_settings({"followups": False, "visuals": "off"})  # 시각화 has its own note and test
    fake_cli.mode("ok")
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    with show_client(tmp_path / "ws") as c:
        # test_show.asked sends "off" unless the body says otherwise: no field at all is sent as a null one
        entry, prompt = asked(c, fake_cli, {"question": QUESTION, "keywords": None, **field})
    assert entry["error"] is None
    if field.get("keywords") == "off":
        assert prompt == golden_of(TOOL)
    else:
        assert prompt == golden_of(TOOL).replace("\n\n질문:", f"\n\n{GUIDANCE}\n\n질문:", 1)
