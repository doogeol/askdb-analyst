"""The figures of the plan in the shared file, the wiki note, the chat's Markdown copy and the auto deck (design H)."""
from __future__ import annotations

import pytest

from askdb import chat_share, chats, md, visual_plan, wiki_apps
from askdb.config import Project

TEXT = "처리 절차입니다.\n1. 접수한다\n2. 확인한다\n3. 승인한다\n4. 지급한다\n"
RESULT = {"columns": ["월", "매출"], "rows": [[f"{m}월", 100 + m * 7] for m in range(1, 6)], "truncated": False}
SECRET = {"columns": ["월", "매출", "비밀번호"], "rows": [[f"{m}월", 100 + m * 7, "x"] for m in range(1, 6)], "truncated": False}
SETTINGS = {"visual_types": visual_plan.default_types(), "visual_max": 4}


def entry(result=RESULT, text=TEXT, **fields):
    base = {"id": "e1", "question": "월별 매출은?", "at": "2026-12-17T10:00:00", "text": text, "result": result, "chart": None,
            "sql": "select 1", "assumptions": [], "clarification": None, "error": None, "digest": "d"}
    base["visual_plan"] = visual_plan.plan(text, result, None, base["question"], "always", SETTINGS)
    return {**base, **fields}


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def stored(project, **fields):
    store = chats.ChatStore(project)
    node = store.create("chat", None, "제목")
    store.append(node["id"], entry(**fields))
    return store, node["id"]


def test_the_shared_file_draws_the_figures_and_passes_the_check(project):
    _, cid = stored(project)
    built = chat_share.build(project, cid, True, 10)
    html = built.data.decode()
    assert "<svg" in html and html.count("<svg") >= 2                       # the line chart and the flow
    assert "접수한다" in html and "월별 매출" in html
    assert "<script" not in html                                             # build() runs chat_share.check on the body itself
    off = chat_share.build(project, cid, True, 0)                            # tables off (rows 0): figures follow the tables' switch
    assert off.data


def test_the_shared_file_leaves_out_sql_figures_of_a_sensitive_result_and_masks_the_rest(project):
    _, cid = stored(project, result=SECRET)
    html = chat_share.build(project, cid, True, 10).data.decode()
    assert "(민감한 열이 있는 결과라 차트는 넣지 않았습니다.)" in html          # the same words as the wiki note
    assert "접수한다" in html and "월별 매출 추이" not in html                    # the flow stays, the SQL chart goes
    _, hostile = stored(project, text="1. <img src=x onerror=1>\n2. \"]; A-->B\n3. <script>x</script>\n")
    page = chat_share.build(project, hostile, True, 10).data.decode()
    assert "<img src=x" not in page and "<script>x" not in page and "접수" not in page


def test_the_wiki_note_has_the_fences_and_leaves_out_secret_charts(project):
    store, cid = stored(project)
    body = wiki_apps.answer_body(project, store, cid, store.entries(cid)[0], pictures=False)
    langs = [b["lang"] for b in md.blocks(body) if b["type"] == "code"]
    assert "chart" in langs and "diagram" in langs
    assert body.count("```chart") == 1 and "**월별 매출 추이**" in body
    store2, cid2 = stored(project, result=SECRET)
    secret = wiki_apps.answer_body(project, store2, cid2, store2.entries(cid2)[0], pictures=False)
    assert "```chart" not in secret and "```diagram" in secret
    assert secret.count("(민감한 열이 있는 결과라 차트는 넣지 않았습니다.)") >= 1


def test_the_chat_markdown_copy_and_export_carry_the_figures(project):
    store, cid = stored(project)
    text = store.export_markdown(cid)
    assert "```chart" in text and "```diagram" in text and "접수한다" in text
    assert "```chart" not in chats.markdown_of("t", [{**entry(), "visual_plan": None}])
    plain = chats.markdown_of("t", [entry(result=None, text=TEXT)])
    assert "```diagram" in plain and "```chart" not in plain


def test_the_auto_deck_has_slides_for_the_figures():
    from askdb import slides

    deck = slides.from_entry(entry(), "shop")
    blocks = [b for s in deck["slides"] for b in s["blocks"]]
    assert [b["type"] for b in blocks].count("chart") >= 1 and any(b["type"] == "diagram" and "접수한다" in b["text"] for b in blocks)
    sensitive = slides.from_entry(entry(result=SECRET), "shop")
    assert all(b["type"] != "chart" for s in sensitive["slides"] for b in s["blocks"])


def test_a_mind_map_and_a_waveform_figure_get_slides_and_a_pptx():
    from askdb import slides

    wave = ("| 신호 | 1 | 2 | 3 | 4 | 5 | 6 |\n|---|---|---|---|---|---|---|\n| clk | 0 | 1 | 0 | 1 | 0 | 1 |\n"
            "| en | 0 | 0 | 1 | 1 | 0 | 0 |\n")
    mind = "조직 구성입니다.\n\n- 본부\n  - 개발팀\n    - 백엔드\n    - 프론트\n  - 영업팀\n    - 국내\n    - 해외\n"
    for text, question, lang in ((wave, "신호 타이밍", "wave"), (mind, "마인드맵으로 보여줘", "mindmap")):
        made = entry(result=None, text=text, question=question)
        made["visual_plan"] = visual_plan.plan(text, None, None, question, "always", SETTINGS)   # (entry() plans with its own question)
        assert any(f.get("lang") == lang for f in made["visual_plan"]["figures"]), lang
        deck = slides.from_entry(made, "shop")
        assert any(b.get("lang") == lang or b["type"] == "image" for s in deck["slides"] for b in s["blocks"]), lang
        assert slides.to_pptx(deck, "shop")[:2] == b"PK"
