"""A detailed feature must stay usable with short answers, malformed diagrams and no network."""
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from askdb import report_layout, writing_styles as styles, writing_templates as forms
from test_note_chat_web import CHATS, answered, ask, client, empty, model, post  # noqa: F401
from test_research_web import API, c, fake, project, send  # noqa: F401

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
KEY = "feature_spec"


def test_full_chapter_list_in_both_template_choosers(project):
    from askdb import wiki_templates, wiki_fs
    model = styles.BUILTIN[KEY]
    assert len(model["sections"]) == 24
    plan = forms.parts(model)
    assert len(plan) == 24 and all(p["columns"] for p in plan.values())
    assert len([p for p in plan.values() if p.get("diagram")]) >= 6
    assert all(t in styles.instruction(model) for t in plan)
    assert "시퀀스" in styles.instruction(model) and "FSM" in styles.instruction(model)
    assert "75%" not in styles.instruction(model)
    assert "## " not in styles.instruction(model, edit=True)
    custom = styles.save_template(project, model)
    assert custom["sections"] == model["sections"] and custom["layout"] == KEY
    assert len(styles.catalog(project)[custom["id"]]["sections"]) == 24
    raw = wiki_templates.read(project, KEY)
    assert raw["builtin"] and raw["body"].count("\n## ") >= 23
    rel = wiki_fs.new_note(project, "", "측정 화면", template=KEY)
    source = (project.wiki / rel).read_text(encoding="utf-8")
    assert "측정 화면" in source and "75%" not in source and source.count("\n## ") == 24
    assert "stateDiagram-v2" in source and "sequenceDiagram" in source


@pytest.mark.parametrize("example", (False, True))
def test_complete_editable_print_document_and_visuals(example):
    model = styles.BUILTIN[KEY]
    text = styles.form_text(model, example=example)
    assert ("75%" in text) == example and len(text) > 7000
    assert not example or not styles.check(model, text)
    assert all(x in text for x in ("flowchart", "sequenceDiagram", "stateDiagram-v2", "접근성", "복구"))
    counts = [b for b in report_layout.blocks(text, False) if b.kind == "figure"]
    assert len(counts) >= 6
    html = report_layout.export(text, True, "html", model).decode()
    assert html.count("<svg") >= len(counts) and "<script" not in html
    assert html.count("<table") >= 24
    package = report_layout.export(text, True, "docx", model)
    with ZipFile(BytesIO(package)) as z:
        assert z.testzip() is None
        for name in z.namelist():
            if name.endswith((".xml", ".rels", ".svg")):
                ET.fromstring(z.read(name))
                assert b'TargetMode="External"' not in z.read(name)
        body = ET.fromstring(z.read("word/document.xml"))
        assert len(list(body.iter(W + "pageBreakBefore"))) >= 24
        assert len(list(body.iter(W + "tbl"))) >= 24
        assert len(list(body.iter(W + "drawing"))) == len(counts)
        assert len([f for f in z.namelist() if f.endswith(".png")]) == len(counts)
        assert len([f for f in z.namelist() if f.endswith(".svg")]) == len(counts)
        assert "PAGE" in z.read("word/footer1.xml").decode()
        assert set(h.get(W + "anchor") for h in body.iter(W + "hyperlink")) <= {
            b.get(W + "name") for b in body.iter(W + "bookmarkStart")}
        plain = "".join(body.itertext())
        assert all(title in plain for title in model["sections"])
        assert "stateDiagram-v2" not in plain and "sequenceDiagram" not in plain


def test_short_answer_is_a_draft_with_real_content_and_explicit_gaps(empty, model):
    base = CHATS.format("empty")
    with client(empty) as api:
        cid = post(api, base, {"type": "chat", "mode": "plain", "parent": None}).json()["node"]["id"]
        model.say["text"] = "# 알림 일시 정지\n\n## 정상 흐름\n\n현재 알림을 8분 동안 미룹니다.\n\n## 기타\n\n예약 발송은 건드리지 않습니다."
        assert ask(api, "empty", cid, "새 기능을 명세해 줘.", writing_style=KEY).status_code == 202
        entry = answered(api, base, cid)["entries"][-1]
        text = entry["text"]
        assert "8분" in text and "예약 발송" in text and "75%" not in text and "FW-01" not in text
        assert text.count("8분") == 1 and text.count("\n## ") >= 24
        assert "미작성" in entry["style_notice"] and entry["writing_style"]["id"] == KEY
        assert all(x in text for x in ("sequenceDiagram", "stateDiagram-v2", "flowchart"))
        assert len(model.seen) == 1
        prefix = f"{base}/{cid}/entries/{entry['id']}/document?format="
        a = api.get(prefix+"md").content.decode()
        assert "8분" in a and "미작성" in a
        assert api.get(prefix+"html").text.count("<svg") >= 6


def test_research_groups_fit_the_outline_and_preserve_sources(c, fake, project):
    import re
    from test_research_web import new_chat, until
    from askdb import feature_spec as spec

    def section(prompt, engine):
        assert "75%" not in prompt
        found = re.findall(r"^### (.+)$", prompt, flags=re.M)
        names = [title for title in found if title in spec.BY_TITLE]
        return "\n\n".join("### " + name + "\n\n관찰한 결과 " + name + " [S1]" for name in names)

    fake.section = section
    cid = new_chat(c)
    send(c, "PUT", "/api/research/settings", {"confirm_plan": False})
    result = send(c, "POST", API + "/research", {"chat": cid, "question": "상세 명세를 작성해 줘", "writing_style": KEY})
    rid = result.json()["research"]["id"]
    assert until(c, rid, {"done", "failed"})["status"] == "done"
    calls = [item for item in fake.calls if item["purpose"] == "research-section"]
    assert len(calls) == 6
    entry = c.get(f"{API}/chats/{cid}").json()["entries"][-1]
    report = entry["text"]
    assert "## 출처 목록" in report and "## 방법과 한계" in report and "[S1]" in report
    assert all(report.count("관찰한 결과 " + ch.title + " [S1]") == 1 for ch in spec.CHAPTERS)
    assert all(report.count("\n## " + ch.title + "\n") == 1 for ch in spec.CHAPTERS)
    assert "미작성" in entry["style_notice"] and report.count("~~~mermaid") == 7
    assert "75%" not in report and "## 한눈에 보기" in report


def test_wiki_new_groups_do_not_leak_into_review_or_selected_edits(project, monkeypatch):
    import re
    from askdb import backends, feature_spec as spec
    from test_wiki_ai import Model, given, held_text, note, propose

    def answer(prompt):
        if "새 문서의 개요" in prompt:
            return "제목: 연결 끊기\n요약: 명세서\n===\n" + "\n".join("- " + name for name in spec.GROUPS)
        if "일관성 점검" in prompt or "점검" in prompt.splitlines()[0] or "검토" in prompt.splitlines()[0]:
            return '{"problems":[]}'
        if "[이번 섹션]" in prompt:
            names = [name for name in re.findall(r"^### (.+)$", prompt, re.M) if name in spec.BY_TITLE]
            return "===\n" + "\n\n".join(f"### {title}\n\n정리한 기록 {title}" for title in names)
        return "요약: 글 고침\n===\n보완했습니다."

    backend = Model(answer)
    monkeypatch.setattr(backends, "complete", backend)
    made = propose(project, {"mode": "new", "ask": "연결 끊기 기능을 설계합니다.", "evidence": False,
                             "answer_mode": "deep", "writing_style": KEY})
    assert made["sent"]["sections"] == 6
    assert all("75%" not in item.prompt for item in backend.calls)
    assert all(made["text"].count("정리한 기록 " + c.title) == 1 for c in spec.CHAPTERS)
    assert made["text"].count("~~~mermaid") == 7
    assert any(item["code"] == "writing" for item in made["notices"])
    rel = note(project)
    snapshot = (project.wiki / rel).read_bytes()
    base = held_text(project, rel)
    start = base.index("첫 문단")
    edit = propose(project, given(project, rel, start, base.index("\n", start) + 1, writing_style=KEY))
    assert "보완했습니다." in edit["text"] and "미작성" not in edit["text"] and "~~~mermaid" not in edit["text"]
    assert (project.wiki / rel).read_bytes() == snapshot


@pytest.mark.parametrize("source", ("", "모델이 이 요청을 거절했습니다.", "~~~text\n## 정상 흐름\n미완성",
                                    "작성 중\n(출력 길이 제한으로 잘렸습니다)"))
def test_never_expand_a_refusal_or_unfinished_message(source):
    from types import SimpleNamespace
    ask = SimpleNamespace(entry={"writing_style": styles.BUILTIN[KEY]})
    answer = SimpleNamespace(text=source)
    assert not styles.complete_spec(None, None, ask, answer) and answer.text == source


def test_answer_cap_and_clarification_override_template_expansion():
    from types import SimpleNamespace
    ask = SimpleNamespace(entry={"writing_style": styles.BUILTIN[KEY]}, answer_limit=320)
    draft = "# 새 설계\n\n제품 세 가지에 적용합니다."
    answer = SimpleNamespace(text=draft)
    styles.complete_spec(None, None, ask, answer)
    assert answer.text == draft
    ask.answer_limit = None
    answer.clarification = "어떤 버전인가요?"
    assert not styles.complete_spec(None, None, ask, answer) and answer.text == draft


def test_actual_rows_before_the_subheadings_supply_the_cycle_and_event_labels():
    from askdb import feature_spec as spec
    draft = """# 펌프 모니터

## 제11장 유한 상태 기계와 전이표

| 현재 상태 | 다음 상태 | 동작 | 이벤트 | 전이 조건 |
|---|---|---|---|---|
| [*] | 점검 | 표시 갱신 | 켜기 | 연결됨 |
| 점검 | 이송 | 모터 켜기 | 설정값 > 1 | 준비 |
| 이송 | 점검 | 모터 끄기 | 재검사 | 정상 |
| 점검 | [*] | 해제 | 종료 요청 | 가능 |

### 상태 불변 조건

한 번만 실행합니다."""
    result, counts = spec.assemble(draft)
    body = result.split("## 유한 상태 기계와 전이표\n")[1].split("\n## ")[0]
    assert 'state "점검"' in body and 'state "이송"' in body
    assert "설정값 ＞ 1" in body and "설정값 > 1" in body and "도식 틀" not in body
    assert counts["empty"] == 23 and counts["partial"] == 1
    assert body.index("stateDiagram-v2") < body.index("### 상태 불변 조건")
    assert spec.assemble(result)[0] == result


def test_user_text_boundaries_untrusted_cells_and_complete_visuals_are_stable():
    from askdb import feature_spec as spec
    for example in [True, False]:
        text = spec.form_text(example)
        rebuilt, count = spec.assemble(text)
        assert rebuilt == text and count["empty"] == (0 if example else 24)
    code = "~~~text\n## 정상 흐름\n커스텀 절\n~~~"
    doc = "# 작업 요청\n\n" + code + "\n\n**정상 흐름**\n\n새 동작\n\n**오류 분류와 사용자 대응**\n\n처음 오류"
    made, count = spec.assemble(doc)
    assert made.index("새 동작") > made.rindex("## 정상 흐름")
    assert code in made and made.count("새 동작") == 1 and count["empty"] == 22
    assert not spec.drawing("흐름도", [["A", "B", "안전\nN1-->N2"]])
    assert not spec.drawing("흐름도", [["A", "B", "[실행](https://example.test/)"]])
    assert not spec.drawing("흐름도", [["A", "B", "미확인"]])
    assert not spec.drawing("흐름도", [["A", "B", "OK"]] * 31)


def test_redraw_uses_draft_text_only_and_preserves_user_diagrams():
    from askdb import feature_spec as spec
    sample = spec.form_text(True)
    fresh = spec.redraw(sample)
    assert fresh["text"] == sample and fresh["changed"] == [] and not fresh["manual"] and not fresh["waiting"]
    draft = sample.replace("| 화면 진입 |", "| 창 열기 |").replace("| 조회 누름 |", "| 조회 선택 |")
    assert draft != sample
    issued = spec.redraw(draft)
    assert issued["changed"] == ["정상 흐름", "유한 상태 기계와 전이표"]
    assert " : 창 열기" in issued["text"] and "-->|조회 선택|" in issued["text"]
    second = spec.redraw(issued["text"])
    assert not second["changed"] and second["text"] == issued["text"]
    manual = draft.replace(" : 화면 진입", " : 작성자가 정한 시작")
    kept = spec.redraw(manual)
    assert kept["changed"] == ["정상 흐름"] and kept["manual"] == ["유한 상태 기계와 전이표"]
    assert " : 작성자가 정한 시작" in kept["text"]
    assert spec.redraw("그냥 표입니다.\n\n~~~text\n## 정상 흐름\n~~~")["changed"] == []


def test_fill_empty_diagrams_repeatedly_with_missing_unparseable_and_manual_content(c, project):
    from askdb import feature_spec as spec
    url = API + "/writing/figures"
    blank = spec.form_text()
    rows = "| 교대 | 운전 | 출근 | 확인 |\n| 운전 | 교대 | 퇴근 | 장비 점검 |"
    draft = blank
    at = draft.index("| 미작성", draft.index("## 정상 흐름\n"))
    draft = draft[:at] + rows + draft[draft.index("\n", at):]
    got = send(c, "POST", url, {"text": draft})
    assert got.is_success
    made = got.json()
    assert made["changed"] == ["정상 흐름"] and made["manual"] == []
    assert len(made["waiting"]) == 6 and made["text"].count(spec.NO_ROWS) == 6
    assert "운전" in made["text"] and "-->|퇴근|" in made["text"] and rows in made["text"]
    assert not (project.local / "writing.json").exists()
    assert send(c, "POST", url, {"text": ["잘못된 내용"]}).status_code == 400
    assert send(c, "POST", url, {"text": draft + "\n~~~mermaid\nflowchart LR"}).status_code == 400
    duplicate = draft.replace(rows, rows + "\n\n| 출발 | 도착 | 조건·사건 | 관찰 결과 |\n|---|---|---|---|\n" + rows)
    assert spec.redraw(duplicate)["text"] == duplicate
    alternate = draft.replace("퇴근", "미확인")
    assert spec.redraw(alternate)["text"] == alternate


def test_fresh_layout_after_moving_and_editing_a_table_then_reverting(project):
    from askdb import chats, feature_spec as spec, web_writing
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "작업", mode="plain")["id"]
    text = spec.form_text(True)
    store.append(cid, {"id": "e27", "text": text, "question": "기능", **styles.annotated(styles.BUILTIN[KEY], text)})
    draft = text.replace("## 정상 흐름", "내가 쓴 설명\n\n## 정상 흐름").replace("| 화면 진입 |", "| 창 열기 |")
    result = store.edit_answer(cid, "e27", {"revision": "", "text": draft})
    item = store.entries(cid)[0]
    current = item["edited_writing"]
    assert current["revision"] == result["revision"] and item["original_text"] == text
    assert current["layout"] == report_layout.view(draft, True)
    assert current["layout"] != item["report_layout"] and item["text"] == draft
    assert "그림 갱신 필요" in current["notice"] and "유한 상태 기계" in current["notice"]
    new = spec.redraw(draft)["text"]
    resaved = store.edit_answer(cid, "e27", {"revision": result["revision"], "text": new})
    item = store.entries(cid)[0]
    assert not item["edited_writing"]["notice"]
    docx = web_writing.document_of(item, "docx")
    with ZipFile(BytesIO(docx)) as z:
        word = z.read("word/document.xml").decode()
        assert "내가 쓴 설명" in word and "창 열기" in word and word.count("<w:pageBreakBefore") >= 24
    store.edit_answer(cid, "e27", {"revision": resaved["revision"], "restore": True})
    restored = store.entries(cid)[0]
    assert not restored.get("edited_writing") and restored["text"] == text
    assert restored["report_layout"] == report_layout.view(text, True)


def test_redraw_with_captions_mixed_text_and_reordered_tables():
    from askdb import feature_spec as spec
    text = report_layout.markdown(spec.form_text(), target="wiki", model=styles.BUILTIN[KEY])
    start = text.index("| 미작성", text.index("## 6. 정상 흐름"))
    text = text[:start] + "| 대기 | 꺼짐 | 퇴근 | 점검 |" + text[text.index("\n", start):]
    text = ("🔍\n\n" + text).replace("\n", "\r\n")
    changed = spec.redraw(text)
    assert changed["changed"] == ["정상 흐름"] and changed["text"].count(spec.NO_ROWS) == 6
    assert "**그림 " in changed["text"] and "-->|퇴근|" in changed["text"]
    assert "\n" not in changed["text"].replace("\r\n", "")
    before, after = text.encode("utf-16-le"), changed["text"].encode("utf-16-le")
    x, y, n = changed["ranges"][0]
    assert before[:x * 2] == after[:x * 2] and before[y * 2:] == after[(x + n) * 2:]
    assert spec.redraw(changed["text"])["text"] == changed["text"]


def test_presentation_pairs_key_points_with_exhibits_and_keeps_all_rows():
    from askdb import feature_spec as spec, slide_plan, slides
    text = spec.form_text(True)
    entry = {"text": text, "question": "발표", "writing_style": styles.BUILTIN[KEY]}
    deck = slides.deck(entry, "demo")
    pages = deck["slides"]
    tables = [s for s in pages if s["kind"] == "table"]
    diagrams = [s for s in pages if s["kind"] == "diagram"]
    assert len(tables) == 24 and len(diagrams) == 7 and len(pages) <= 34
    assert all(" (계속)" not in s["title"] and 0 < len(s.get("lead", "")) <= 80 for s in diagrams + tables)
    assert len({s["title"] for s in pages}) == len(pages)
    assert all(s.get("lead", "") not in ("검토 기준", "이전 중단") for s in pages)
    assert sum(len(s["blocks"][0]["rows"]) for s in tables) == sum(len(c["rows"]) for c in spec.form_data(True)["sections"])
    assert "합산하지 않는다" in "\n".join(s["notes"] for s in pages)
    plan = slide_plan.plan(deck, "demo", slides.options())
    grid = [e for s in plan["slides"] for e in s["elements"] if e.get("role") == "table"]
    assert len(grid) == 24 and min(b["size"] for b in grid) >= 16
    messages = [e for s in plan["slides"] for e in slide_plan.walk(s["elements"]) if e["name"].startswith("dg:label m")]
    assert messages and not any(e["wrap"] for e in messages)
    assert all("notes" not in s for s in slides.deck(entry, "demo", options={"notes": False})["slides"])
    assert len(slides.deck(entry, "demo", options={"density": "detailed"})["slides"]) > len(pages)


@pytest.mark.parametrize("kind", ["구성도", "흐름도", "시퀀스도", "FSM 상태도"])
def test_device_labels_and_guard_conditions_are_readable_in_every_renderer(kind):
    from askdb import diagram_svg, feature_spec as spec
    source = spec.drawing(kind, [("GPIO[3:0]", "RUN_MODE", "x<y && t≥2 ms"),
                                 ("RUN_MODE", "IDLE", "25 °C ± 2 || IRQ=0")])
    assert "RUN_MODE" in source and "x＜y ＆＆ t≥2 ms" in source and "25 °C ± 2 ｜｜ IRQ=0" in source
    scene = diagram_svg.render("mermaid", source)
    labels = [node.text.replace("\u200b", "") for node in ET.fromstring(scene.svg).iter() if node.tag.endswith("}text")]
    assert "GPIO［3：0］" in labels and "RUN_MODE" in labels and "25 °C ± 2 ｜｜ IRQ=0" in labels
    assert not spec.drawing(kind, [("A", "B", "tbd")])
    assert not spec.drawing(kind, [("A", "B", "<a href='https://example.test'>x</a>")])
