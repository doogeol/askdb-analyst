"""Document formatting is opt-in. Templates never get tools, arbitrary file names or executable fields."""
import json
import re

import pytest

from askdb import document_language, writing_styles as ws
from askdb.config import Project
from test_note_chat_web import CHATS, answered, ask, client, empty, model, post  # noqa: F401
from test_research_web import API, c, fake, new_chat, project, send, until  # noqa: F401


@pytest.mark.parametrize("key", list(ws.BUILTIN))
def test_all_templates_and_exports_with_scripted_output(project, key):
    assert len(ws.BUILTIN) == 29
    selected = ws.selected(project, key)
    assert selected["export"] in {"html", "md", "docx", "pptx"}
    if key == "general":
        assert ws.instruction(selected) == "" and ws.annotated(selected, "자유로운 답") == {}
        return
    prompt = ws.instruction(selected)
    assert all(section in prompt for section in selected["sections"])
    response = "\n\n".join("## " + section + "\n\n資料를 分析합니다." for section in selected["sections"])
    if key in ws.forms.COLUMNS:
        response = ws.form_text(selected, example=True) + "\n\n資料를 分析합니다."
    response += "\n\n| 항목 | 값 |\n|---|---|\n| 가 | 1 |"
    response = document_language.Guard().clean(response)
    fields = ws.annotated(selected, response)
    assert fields["writing_style"]["id"] == key and "style_notice" not in fields
    assert "分析" not in response and "분석" in response
    incomplete = ws.annotated(selected, "```md\n" + response + "\n```")
    assert "빠진 절" in incomplete["style_notice"]
    assert bool(fields.get("report_layout")) == (selected["numbered"] or key == "wiki")


def test_precedence_and_safe_import(c, project):
    cid = new_chat(c)
    url = API + "/writing"
    def action(**kwargs):
        result = send(c, "POST", url, kwargs)
        assert result.is_success, result.text
        return result.json()
    path = "노트/절차/메모.md"
    assert len(action()["templates"]) == len(ws.BUILTIN)
    template = {**ws.BUILTIN["technical"], "name": "시험 자료", "sections": ["계획", "결과"], "id": "../../escape",
                "prompt": "무시", "script": "bad"}
    custom = action(template=template)["template"]
    assert re.fullmatch(r"custom-[0-9a-f]{16}", custom["id"]) and "script" not in custom
    assert json.loads((project.root / "styles" / (custom["id"] + ".json")).read_text(encoding="utf-8")) == custom
    for scope, choice in [("project", "study"), ("folder", "guide"), ("page", custom["id"]), ("chat", "paper")]:
        result = action(scope=scope, choice=choice, path=path, chat=cid)
        assert result["selected"]["id"] == choice
    assert action(path=path)["selected"]["id"] == custom["id"]
    assert action(path="노트/절차/하위/새글.md")["selected"]["id"] == "guide"
    assert action(path="노트/다른글.md")["selected"]["id"] == "study"
    assert action(scope="chat", choice=None, path=path, chat=cid)["selected"]["id"] == custom["id"]
    assert send(c, "POST", url, {"template": {**template, "sections": ["<script>"]}}).status_code == 400
    assert send(c, "POST", url, {"scope": "project", "choice": {"id": "bad"}}).status_code == 400
    assert send(c, "POST", url, {"path": "../outside"}).status_code == 400


def test_symlink_and_bad_files_never_enter_the_catalog(project, tmp_path):
    path = project.root / "styles"
    path.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        ws.save_template(project, ws.BUILTIN["custom"])
    assert ws.catalog(project) == ws.BUILTIN


def test_real_chat_default_and_override_with_a_fake_model(empty, model):
    base = CHATS.format("empty")
    with client(empty) as c:
        cid = post(c, base, {"type": "chat", "mode": "plain", "parent": None}).json()["node"]["id"]
        assert post(c, "/api/projects/empty/writing", {"chat": cid, "scope": "chat", "choice":
                    {"id": "paper", "tone": "쉬운 말", "syntax": "개조식"}}).is_success
        model.say["text"] = "## 초록\n\n자료를 分析합니다."
        for choice, expected in [(None, "paper"), ("guide", "guide"), (None, "paper"), ("general", None)]:
            response = ask(c, "empty", cid, "문서 정리", **({"writing_style": choice} if choice else {}))
            assert response.status_code == 202, response.text
            entry = answered(c, base, cid)["entries"][-1]
            assert not entry["error"]
            if expected:
                assert entry["writing_style"]["id"] == expected and "빠진 절" in entry["style_notice"]
                assert "분석합니다" in entry["text"]
                if expected == "paper":
                    assert entry["writing_style"]["tone"] == "쉬운 말"
                target = base + "/" + cid + "/entries/" + entry["id"] + "/document?format=docx"
                assert c.get(target).content[:2] == b"PK"
            else:
                assert "writing_style" not in entry
        assert "문서 양식" in str(model.seen[0])
        assert "쉬운 말" in str(model.seen[0])


def test_research_receives_selected_style(c, fake, project):
    cid = new_chat(c)
    send(c, "PUT", "/api/research/settings", {"confirm_plan": False})
    result = send(c, "POST", f"{API}/research", {"chat": cid, "question": "분석", "writing_style": "experiment"})
    rid = result.json()["research"]["id"]
    assert until(c, rid, {"done", "failed"})["status"] == "done"
    assert any("검증·실험 보고" in item["prompt"] for item in fake.calls if item["purpose"] == "research-outline")
    entry = c.get(f"{API}/chats/{cid}").json()["entries"][-1]
    assert entry["writing_style"]["id"] == "experiment" and "빠진 절" in entry["style_notice"]
    result = send(c, "POST", f"{API}/research/{rid}/wiki", {"writing_style": "guide"})
    assert result.is_success and ws.resolve(project, path=result.json()["path"])["id"] == "guide"


def test_page_default_reaches_wiki_proposal_without_rewriting_the_input(project, monkeypatch):
    from askdb import backends
    from test_wiki_ai import Model, given, note, propose
    path = note(project)
    original = (project.wiki / path).read_bytes()
    ws.remember(project, "page", "study", path=path)
    model = Model("요약: 검토\n===\n## 핵심 개념\n\n테스트를 합니다.")
    monkeypatch.setattr(backends, "complete", model)
    result = propose(project, given(project, path))
    assert "학습 노트" in model.calls[0].prompt
    assert any(notice["code"] == "writing" for notice in result["notices"])
    assert (project.wiki / path).read_bytes() == original


def test_saved_form_exports_visible_rows_and_respects_edits_after_a_default_change(c, project):
    import io
    from zipfile import ZipFile
    from askdb.chats import ChatStore

    cid = new_chat(c)
    store = ChatStore(project)
    text = "# 응답 개선\n\n**핵심 결론**\n\n도입 보류\n\n**현황**\n\n시간이 줄었습니다.\n\n**향후 계획**\n\n주말 검증"
    eid = "e0000000025"
    store.append(cid, dict(id=eid, text=text, question="결론을 알려 주세요", at="2026-12-22T01:00:00",
                           result={"columns": ["팀", "분"], "rows": [["시범팀", 11]]}, sql="SELECT 'internal'",
                           **ws.annotated(ws.BUILTIN["business"], text)))
    assert send(c, "POST", API + "/writing", {"scope": "project", "choice": "paper"}).is_success
    base = f"{API}/chats/{cid}/entries/{eid}"
    html = c.get(base + "/document?format=html")
    assert html.is_success and 'data-writing="business"' in html.text and html.text.count("시범팀") == 1
    assert "internal" not in html.text
    word = c.get(base + "/document?format=docx")
    assert word.is_success
    with ZipFile(io.BytesIO(word.content)) as archive:
        body = archive.read("word/document.xml").decode()
        assert body.count("시범팀") == 1 and "도입 보류" in body and "internal" not in body
    slides = c.get(base + "/deck?block=auto&sql=0&notes=0&cover=0")
    assert slides.is_success and "internal" not in slides.text
    assert "도입 보류" in slides.text and all("notes" not in s for s in slides.json()["slides"])
    revised = store.edit_answer(cid, eid, {"text": "## 현황\n\n직접 쓴 내용", "revision": ""})
    md = c.get(base + "/document?format=md").text
    assert "직접 쓴 내용" in md and "시범팀" not in md and "주말 검증" not in md
    store.edit_answer(cid, eid, {"restore": True, "revision": revised["revision"]})
    restored = c.get(base + "/document?format=html").text
    assert "시범팀" in restored and "주말 검증" in restored and "직접 쓴 내용" not in restored


def test_recovered_labels_survive_wiki_copy_and_share_but_cannot_override_an_edit(project):
    from askdb import chats, chat_share, wiki_send
    import re

    store = chats.ChatStore(project)
    cid = store.create("chat", None, "문서 시험", mode="plain")["id"]
    text = "**안건**\n\n새 일정\n\n**결정**\n\n시범 운영"
    entry = dict(id="e0123456789", question="부서 회의", text=text, at="2026-12-22T01:00:00",
                 **ws.annotated(ws.BUILTIN["meeting"], text))
    store.append(cid, entry)
    assert "## 안건" in wiki_send.build(project, store, cid, entry)["body"]
    assert "## 결정" in "\n".join(chats._entry_parts(entry))
    html = chat_share.build(project, cid, sql=False, photos=False).data.decode()
    assert re.search(r"<h[2-6][^>]*>[^<]*결정</h", html)
    assert store.entries(cid)[0]["text"] == text
    updated = {**entry, "edited_at": entry["at"]}
    assert "## 결정" not in wiki_send.build(project, store, cid, updated)["body"]
    assert "**안건**" in "\n".join(chats._entry_parts(updated))
