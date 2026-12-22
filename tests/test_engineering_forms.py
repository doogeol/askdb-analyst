"""A usable form needs an actionable outline, a reference example and a safe empty copy."""
from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pytest

from askdb import report_layout, writing_styles as styles, writing_templates as forms
from test_note_chat_web import CHATS, answered, ask, client, empty, model, post  # noqa: F401
from test_research_web import API, c, fake, project, send  # noqa: F401

FIELDS = {
    "fw_requirements": ("펌웨어", "FW-01", "합격 기준", "출처"),
    "sw_requirements": ("소프트웨어", "SW-01", "권한", "검증 방법"),
    "customer_application": ("고객사", "준비", "화면", "다음 행동"),
    "developer_application": ("개발자", "호출", "반환", "해제"),
    "product_scenario": ("제품 시나리오", "시작 조건", "대안", "종료 상태"),
    "rtos": ("RTOS", "우선순위", "마감", "스택"),
    "kernel": ("커널", "선점", "경쟁", "잠금"),
    "framework": ("프레임워크", "확장", "호환", "등록"),
    "subsystem": ("서브시스템", "책임", "의존", "복구"),
    "driver": ("드라이버", "인터럽트", "초기화", "해제"),
    "board_porting": ("BSP", "핀", "클록", "HAL"),
    "protocol": ("프로토콜", "바이트", "길이", "버전"),
}


def row(*cells):
    return "| " + " | ".join(cells) + " |"


def word_text(package):
    with ZipFile(BytesIO(package)) as z:
        assert z.testzip() is None
        assert all(b'TargetMode="External"' not in z.read(f) for f in z.namelist())
        body = ET.fromstring(z.read("word/document.xml"))
        return "".join(body.itertext())


@pytest.mark.parametrize("key", FIELDS)
def test_a_real_section_plan_and_an_isolated_example_for_every_audience(key):
    model = styles.BUILTIN[key]
    outline = forms.parts(model)
    assert len(outline) >= 5 and list(outline) == model["sections"]
    assert sum(bool(p.get("columns")) for p in outline.values()) >= 1
    prompt = styles.instruction(model)
    edit = styles.instruction(model, edit=True)
    assert "미확인" in prompt and "## " not in edit
    example = styles.form_text(model, example=True)
    empty = styles.form_text(model)
    assert "가상" in example and "잔량" in example and "75%" not in prompt + empty
    assert not styles.check(model, example)
    assert all(token in prompt + example for token in FIELDS[key])
    assert len(set(f["role"] for f in outline.values())) >= 4
    assert all("## " + title in empty and "## " + title in example for title in outline)
    for spec in outline.values():
        if cols := spec.get("columns"):
            assert 2 <= len(cols) <= 5
            assert row(*cols) in prompt and row(*cols) in empty and row(*cols) in example
            assert row(*cols) not in edit
    assert styles.template(model, "custom-0123456789abcdef")["layout"] == key
    assert forms.result_section(model, {"columns": ["외부"], "rows": [["삽입 금지"]]}) is None
    for text in (example, empty):
        doc = word_text(report_layout.export(text, model["numbered"], "docx", model))
        html = report_layout.export(text, model["numbered"], "html", model).decode()
        assert all(title in doc and title in html for title in outline)
        assert f'data-writing="{key}"' in html and "<table" in html


def test_the_catalog_separates_legacy_custom_and_technical_forms(c):
    def read(**kwargs):
        return send(c, "POST", API + "/writing", kwargs).json()
    data = read()
    assert len(data["templates"]) == 29
    assert set(data["index"]) == set(styles.BUILTIN)
    assert {k for k, m in data["index"].items() if m.get("example")} == set(FIELDS) | {"feature_spec"}
    assert all(m["group"] for m in data["index"].values())
    assert "srs" in data["index"]["sw_requirements"]["aliases"].lower()
    assert "driver" in data["index"]["driver"]["aliases"].lower()
    assert "75%" not in str(data)
    assert read(summary=True) == {"selected": data["selected"]}
    assert read(summary=True, scope="project", choice="rtos")["selected"]["id"] == "rtos"
    clone = read(template={**styles.BUILTIN["driver"], "sections": ["검토"], "name": "내 검토",
                           "example": "untrusted", "columns": ["untrusted"]})["template"]
    assert "untrusted" not in str(clone)
    assert "인터럽트" not in styles.instruction(clone)
    assert not styles.check(clone, "## 검토\n\n검토 내용\n\n| A | B |\n|---|---|\n| 1 | 2 |")
    assert "검토" in styles.form_text(clone) and "잔량" not in styles.form_text(clone)
    assert read()["index"][clone["id"]]["group"] == "내 양식"


def test_blank_and_sample_downloads_are_read_only_and_isolated(c, project):
    url = API + "/writing/form"
    for key in FIELDS:
        example = c.get(url, params=dict(id=key, kind="example", format="preview"))
        assert example.status_code == 200 and "가상" in str(example.json())
        assert len(example.json()["sections"]) == len(styles.BUILTIN[key]["sections"])
        for kind in ("blank", "example"):
            for fmt in ("md", "docx"):
                resp = c.get(url, params=dict(id=key, kind=kind, format=fmt))
                assert resp.status_code == 200
                assert resp.headers["content-type"].startswith(report_layout.MIME[fmt].split(";")[0])
                assert "attachment" in resp.headers["content-disposition"]
                body = word_text(resp.content) if fmt == "docx" else resp.content.decode()
                assert ("가상 장치와 앱의 작성 예시" in body) == (kind == "example")
                assert ("75%" in body) == (kind == "example")
                assert all(s in body for s in styles.BUILTIN[key]["sections"])
    for key, kind, fmt in [("general", "example", "md"), ("paper", "example", "docx"),
                           ("../driver", "blank", "md"), ("driver", "file", "md"),
                           ("driver", "blank", "html"), ("general", "blank", "md")]:
        assert c.get(url, params=dict(id=key, kind=kind, format=fmt)).status_code == 400
    assert not (project.local / "writing.json").exists()


@pytest.mark.parametrize("key,prefix", [("fw_requirements", "FW"), ("sw_requirements", "SW")])
def test_traceability_detects_orphans_duplicates_and_missing_coverage(key, prefix):
    model = styles.BUILTIN[key]
    sample = styles.form_text(model, example=True)
    rid = prefix + "-01"
    req = "| " + rid + " |"
    assert sample.count(req) >= 2
    bad = sample.replace(req, "| " + prefix + "-97 |", 1)
    alert = styles.check(model, bad)
    assert "검증 누락" in alert and prefix + "-97" in alert and "미등록" in alert and rid in alert
    dupe = sample.replace("| " + prefix + "-02 |", req, 1)
    assert "중복" in styles.check(model, dupe)
    assert "중복" not in styles.check(model, sample + "\n\n~~~md\n" + dupe + "\n~~~")


@pytest.mark.parametrize("key", FIELDS)
def test_each_missing_table_points_to_its_own_section_and_ignores_code(key):
    model = styles.BUILTIN[key]
    example = styles.form_text(model, example=True)
    title, part = next((k, v) for k, v in forms.parts(model).items() if v.get("columns"))
    header = row(*part["columns"])
    wrong = example.replace(header, row(*["값"] * len(part["columns"])), 1)
    assert title in styles.check(model, wrong) and "열" in styles.check(model, wrong)
    missing = example.replace(header, "~~~md\n" + header, 1)
    assert title in styles.check(model, missing + "\n~~~")


@pytest.mark.parametrize("key", FIELDS)
def test_real_chat_and_wiki_paths_use_the_selected_contract_but_never_send_our_example(key, empty, model, project, monkeypatch):
    from askdb import backends
    from test_wiki_ai import Model, given, note, propose

    style = styles.BUILTIN[key]
    answer = styles.form_text(style, example=True)
    base = CHATS.format("empty")
    with client(empty) as opened:
        cid = post(opened, base, {"type": "chat", "mode": "plain", "parent": None}).json()["node"]["id"]
        model.say["text"] = answer
        assert ask(opened, "empty", cid, "예시를 작성해 주세요.", writing_style=key).status_code == 202
        entry = answered(opened, base, cid)["entries"][-1]
        assert not entry.get("error") and entry["writing_style"]["id"] == key
        sent = str(model.seen[0])
        assert style["name"] in sent and "75%" not in sent
        assert "style_notice" not in entry and "75%" in entry["text"]
        doc = opened.get(f"{base}/{cid}/entries/{entry['id']}/document?format=docx")
        assert doc.is_success
        text = word_text(doc.content)
        assert all(title in text for title in style["sections"])
        assert "75%" in text
        with ZipFile(BytesIO(doc.content)) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        links = [a.get(w + "anchor") for a in root.iter(w + "hyperlink")]
        marks = [a.get(w + "name") for a in root.iter(w + "bookmarkStart")]
        assert len(marks) == len(set(marks)) and set(links) == set(marks)
        assert len(links) == len(style["sections"]) + sum(bool(s.get("columns")) for s in forms.parts(style).values())

    path = note(project)
    original = (project.wiki / path).read_bytes()
    styles.remember(project, "page", key, path=path)
    backend = Model("요약: 예시 문서\n===\n" + answer)
    monkeypatch.setattr(backends, "complete", backend)
    result = propose(project, given(project, path))
    assert style["name"] in backend.calls[0].prompt
    assert "75%" not in backend.calls[0].prompt
    assert not any(notice["code"] == "writing" for notice in result["notices"])
    assert (project.wiki / path).read_bytes() == original


def test_many_to_one_verification_and_header_reordering_are_supported():
    model = styles.BUILTIN["fw_requirements"]
    answer = styles.form_text(model, example=True)
    before, after = answer.split("## 검증 추적표")
    altered = []
    for line in after.splitlines():
        if line.startswith("|"):
            cells = [s.strip() for s in line.strip("|").split("|")]
            line = row(cells[1], cells[0], *cells[2:])
        altered.append(line)
    output = before + "## 검증 추적표" + "\n".join(altered) + "\n| T-03 | FW-01, FW-02 | 기록 비교 | 값 일치 |"
    assert not styles.check(model, output)
    assert "빈 칸" in styles.check(model, output.replace("기록 비교", ""))


def test_curated_examples_agree_on_headers_and_row_width():
    from askdb.engineering_examples import EXAMPLES
    assert set(EXAMPLES) == set(FIELDS) == set(forms.ENGINEERING)
    for key, (_, sections) in EXAMPLES.items():
        model = styles.BUILTIN[key]
        assert list(sections) == model["sections"]
        for title, spec in forms.parts(model).items():
            body = sections[title]
            if cols := spec.get("columns"):
                assert isinstance(body, tuple) and body
                assert all(len(r) == len(cols) and all(cell and "|" not in cell for cell in r) for r in body)
            else:
                assert isinstance(body, str) and body
