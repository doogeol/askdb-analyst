"""Validated document templates, scoped preferences and checks. Custom files contain data only."""
from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import PurePosixPath

from . import engineering_checks, feature_spec, md, report_layout, wiki, writing_templates as forms
from .writing_templates import BUILTIN, OPTIONS

IDENT = re.compile(r"custom-[0-9a-f]{16}")
LABEL = re.compile(r"[\w 가-힣·&()（）,.+–\-/?]{1,60}")
MAX_CUSTOM = 64
TONE = ("syntax", "tone", "density")


def save_json(project, folder, name, value):
    folder.mkdir(mode=0o700, exist_ok=True)
    if not wiki.real_folder(folder, project.root):
        raise ValueError("양식을 저장할 폴더를 확인하세요.")
    path, temp = folder / name, folder / (".writing-" + secrets.token_hex(12))
    if path.is_symlink():
        raise ValueError("양식에 바로 가기 파일을 쓸 수 없습니다.")
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_json(project, folder, name, limit=16384):
    path = folder / name
    if not wiki.real_folder(folder, project.root) or path.is_symlink() or not path.is_file():
        return {}
    try:
        if path.stat().st_size > limit:
            return {}
        data = json.loads(path.read_text(encoding="utf8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError, RecursionError):
        return {}


def template(raw, key):
    if not isinstance(raw, dict) or not IDENT.fullmatch(key):
        raise ValueError("가져올 양식의 형식을 확인하세요.")
    name, sections = raw.get("name"), raw.get("sections")
    if not isinstance(name, str) or not name.strip() or not LABEL.fullmatch(name):
        raise ValueError("양식 이름은 60자 이내로 적으세요.")
    limit = len(forms.feature.CHAPTERS) if forms.layout(raw) == forms.feature.KEY else 20
    if not (isinstance(sections, list) and 1 <= len(sections) <= limit and
            all(isinstance(s, str) and s.strip() and LABEL.fullmatch(s) for s in sections)):
        raise ValueError(f"절 제목은 각 60자 이내로 1개부터 {limit}개까지 적으세요.")
    if len(set(s.strip() for s in sections)) != len(sections):
        raise ValueError("중복된 절 제목이 있습니다.")
    if any(raw.get(k) not in values for k, values in OPTIONS.items()):
        raise ValueError("문체, 시각 자료 또는 내보내기 형식을 확인하세요.")
    return {**{k: raw[k] for k in OPTIONS}, "id": key, "name": name.strip(), "sections": [s.strip() for s in sections],
            "numbered": raw.get("numbered") is True, "hint": "", "layout": forms.layout(raw)}


def catalog(project):
    out = dict(BUILTIN)
    folder = project.root / "styles"
    if wiki.real_folder(folder, project.root):
        for file in folder.glob("custom-*.json"):
            if IDENT.fullmatch(file.stem):
                try:
                    out[file.stem] = template(load_json(project, folder, file.name), file.stem)
                except ValueError:
                    continue
                if len(out) >= len(BUILTIN) + MAX_CUSTOM:
                    break
    return out


def save_template(project, raw):
    if len(catalog(project)) >= len(BUILTIN) + MAX_CUSTOM:
        raise ValueError("사용자 양식은 프로젝트마다 64개까지 저장할 수 있습니다.")
    custom = template(raw, "custom-" + secrets.token_hex(8))
    save_json(project, project.root / "styles", custom["id"] + ".json", custom)
    return custom


def keys(cid=None, path=None):
    yield "project"
    if path:
        if not isinstance(path, str) or len(path) > 500 or ".." in PurePosixPath(path).parts or path.startswith("/"):
            raise ValueError("노트 위치를 확인하세요.")
        parts = path.split("/")
        for n in range(1, len(parts)):
            yield "folder/" + "/".join(parts[:n])
        yield "page/" + path
    if cid and cid != "new":
        if not isinstance(cid, str) or not re.fullmatch(r"[\w-]{1,80}", cid):
            raise ValueError("대화를 확인하세요.")
        yield "chat/" + cid


def preferences(project):
    return load_json(project, project.local, "writing.json", 2_000_000)


def selected(project, choice):
    if isinstance(choice, str):
        choice = {"id": choice}
    if not isinstance(choice, dict) or not isinstance(choice.get("id"), str):
        raise ValueError("문서 양식을 확인하세요.")
    key = choice["id"]
    model = BUILTIN.get(key) or catalog(project).get(key)
    if not model:
        raise ValueError("양식을 찾을 수 없습니다. 다른 양식을 선택하세요.")
    result = dict(model)
    for field in TONE:
        if field in choice:
            if choice[field] not in OPTIONS[field]:
                raise ValueError("문체를 확인하세요.")
            result[field] = choice[field]
    return result


def resolve(project, cid=None, path=None, choice=None):
    if choice is not None:
        return selected(project, choice)
    prefs = preferences(project)
    for key in reversed(list(keys(cid, path))):
        if key in prefs:
            try:
                return selected(project, prefs[key])
            except ValueError:
                continue
    return BUILTIN["general"]


def remember(project, scope, choice, cid=None, path=None):
    valid = list(keys(cid, path))
    key = next((k for k in reversed(valid) if k.split("/", 1)[0] == scope), None)
    if not key:
        raise ValueError("적용할 위치를 확인하세요.")
    prefs = preferences(project)
    if choice is None:
        prefs.pop(key, None)
    else:
        model = selected(project, choice)
        prefs[key] = {k: model[k] for k in ("id", *TONE)}
    if len(json.dumps(prefs, ensure_ascii=False, indent=2).encode()) > 2_000_000:
        raise ValueError("저장할 양식 설정이 너무 큽니다.")
    save_json(project, project.local, "writing.json", prefs)


def _row(values):
    return "| " + " | ".join(values) + " |"


def form_data(model, *, example=False):
    """The dedicated example path is never consulted by instruction(), resolve() or annotated()."""
    if model.get("id") == forms.feature.KEY:
        return feature_spec.form_data(example, preview=True)
    if not model.get("sections"):
        raise ValueError("절이 있는 양식을 선택하세요.")
    title, notice, body = model["name"], "", {}
    if example:
        from .engineering_examples import EXAMPLES, NOTICE
        key = model["id"]
        if key not in EXAMPLES:
            raise ValueError("이 양식에는 작성 예시가 없습니다.")
        title, body = EXAMPLES[key]
        notice = NOTICE
    sections = []
    for name, spec in forms.parts(model).items():
        data = body.get(name, spec["tip"])
        columns = spec.get("columns", ())
        sections.append({"title": name, "text": data if isinstance(data, str) else "",
                         "columns": columns, "rows": data if isinstance(data, tuple) else []})
    return {"title": title, "notice": notice, "sections": sections}


def form_text(model, *, example=False):
    if model.get("id") == forms.feature.KEY:
        return feature_spec.form_text(example)
    data = form_data(model, example=example)
    chunks = ["# " + data["title"]]
    if data["notice"]:
        chunks.append(data["notice"])
    for section in data["sections"]:
        chunks.append("## " + section["title"])
        if section["text"]:
            chunks.append(section["text"] if example else "> " + section["text"])
        if cols := section["columns"]:
            rows = section["rows"] or [[""] * len(cols)]
            chunks.append("\n".join([_row(cols), _row(["---"] * len(cols)), *map(_row, rows)]))
    return "\n\n".join(chunks) + "\n"


def instruction(model, *, edit=False):
    if not model or model == BUILTIN["general"]:
        return ""
    parts = [f"[문서 양식] {model['name']}"]
    key = forms.layout(model)
    if model["sections"] and not edit:
        parts.append("문서 본문부터 시작합니다. 요청 문구를 옮기지 말고 # 제목은 주제를 담아 한 번만 씁니다.")
        parts.append("아래 ## 절 제목을 순서대로 사용합니다. 각 절의 작성 지시는 결과에 옮기지 않습니다.")
        if key == forms.feature.KEY and model["export"] != "pptx":
            parts.append("한 기능을 설계부터 검증까지 끝까지 다룹니다. 제공된 자료만 사용합니다. 각 장의 판단과 조건을 구체적으로 쓰고 "
                         "확인하지 못한 사실과 시험 결과는 미확인으로 표시합니다. 표의 ID와 단위는 장 사이에 유지합니다.")
            parts.append("구성도·흐름도·시퀀스도·FSM 상태도는 앱이 표에서 그립니다. 해당 장에서는 첫 두 열에 출발·도착, "
                         "세 번째 열에 사건을 한 행씩 적습니다. 상태 이름은 전이마다 같은 표기를 사용합니다. 각 장의 검토 기준은 ### 검토 기준 아래에 적습니다.")
        if key in forms.ENGINEERING:
            parts.append("대상 제품과 버전은 제공된 자료에 맞춥니다. 사양, 수치, 단위, API와 시험 결과를 임의로 만들지 말고 "
                         "확정되지 않은 값은 미확인으로 표시합니다. 가정과 실측을 구분합니다.")
            if model["export"] != "pptx":
                parts.append("열 제목이 있는 절에는 아래 열을 그대로 쓴 마크다운 표를 둡니다. "
                             "원문에 있는 식별자는 유지하고 같은 요구사항은 검증할 때도 같은 ID로 참조합니다.")
        for name, part in forms.parts(model).items():
            parts.append(f"## {name}\n  {part['tip']}")
            if part.get("columns") and model["export"] != "pptx":
                parts.append("  " + _row(part["columns"]))
                if part.get("topics"):
                    parts.append("  하위 절 " + ", ".join("### " + t for t in part["topics"]))
        if model["numbered"]:
            parts.append("제목과 표·그림의 번호는 앱이 붙입니다. 직접 번호를 쓰지 마세요.")
        if model.get("export") == "pptx":
            parts.append("각 ## 절은 발표 한 장입니다. '## 절 이름 — 결론이 보이는 짧은 제목'으로 쓰고 절 사이는 빈 줄과 --- 로 나눕니다. "
                         "한 장에 메시지 하나, 제목은 25자 안팎, 본문은 한 줄 35자 안팎의 항목 1~3개로 씁니다. "
                         "제목과 같은 문장, 목차, 인사말, 전환 문구와 긴 서술을 빼세요. 중요한 수치, 단위, 비교 기간과 부정·조건은 함께 둡니다. "
                         "문서 전체를 코드 블록으로 감싸지 마세요.")
        elif key in ("business", "executive"):
            parts.append("한 쪽 분량으로 압축합니다. 절마다 짧은 문장이나 항목 세 개 이내로 적습니다.")
        elif key == "data":
            parts.append("SQL은 근거 영역에만 둡니다.")
        elif key in ("meeting", "mail"):
            parts.append("날짜가 확인된 일정이 여러 개일 때만 timeline 블록을 씁니다.")
        if model["visual"] != "자동":
            parts.append(f"권장 시각 자료는 {model['visual']}입니다. 자료가 뒷받침할 때만 넣고 표의 각 행을 문장으로 반복하지 않습니다.")
    # Keep paragraph breaks explicit even in prose. Do not ask for document structure during a selection edit.
    parts.append("문단마다 주제 하나를 다루고 문단 사이와 제목·목록·표 앞뒤에 빈 줄을 둡니다. 문장 중간을 강제로 줄바꿈하지 않습니다.")
    if model["syntax"] == "개조식":
        parts.append("개조식으로 한 항목에 한 가지 사실만 적습니다. 하위 근거는 한 단계만 들여씁니다.")
    elif model["syntax"] == "서술형":
        parts.append("서술형으로 한 문단에 중심 문장 하나와 이를 뒷받침하는 설명을 묶습니다.")
    if model["density"] == "간결":
        parts.append("간결하게 씁니다. 문단은 한두 문장으로 끝내고 같은 주장을 되풀이하지 않습니다.")
    elif model["density"] == "상세":
        parts.append("상세한 근거와 예외를 분리합니다. 긴 설명은 뜻이 바뀌는 곳에서 새 문단으로 나눕니다.")
    if model["tone"] != "기본":
        parts.append("격식을 갖춰 씁니다." if model["tone"] == "격식" else "쉬운 말로 풀어 씁니다.")
    parts.append("근거가 없는 수치나 사실은 만들지 말고 자료가 부족한 곳은 명시하세요.")
    return "\n".join(parts)


def check(model, text, result=None):
    """Validate actual top-level headings, excluding a document title, nested headings and fences."""
    if not model or not model["sections"]:
        return ""
    text, _ = report_layout.restore_headings(text, model)
    items = list(report_layout.blocks(text, False))
    level = 2 if any(b.level == 2 for b in items) else 1
    headings = [b for b in items if b.level == level]

    def normal(s):
        return re.sub(r"[\W_]", "", s.casefold())

    actual = [normal(h.label) for h in headings]
    indexes, missing = [], []
    for title in model["sections"]:
        token = normal(title)
        index = next((i for i, h in enumerate(actual) if token and h.startswith(token)), None)
        if index is None:
            missing.append(title)
        else:
            indexes.append(index)
    notices = []
    if missing:
        notices.append("빠진 절 " + ", ".join(missing))
    if indexes != sorted(indexes):
        notices.append("절 순서 확인 필요")
    has_table = any(b.kind == "rows" for b in items)
    target = None if has_table else forms.result_section(model, result)
    if target and not any(h.label.strip() == target for h in headings):
        target = None
    plan = forms.parts(model)
    if forms.layout(model) in forms.COLUMNS and model["export"] != "pptx":
        notices.extend(engineering_checks.notices(plan, items, level))
    elif model["visual"] == "표" and not has_table and not target:
        notices.append("표 확인 필요")
    blank, current, count, lines, verbose = [], None, 0, 0, False
    for block in [*items, None]:
        if block is None or block.level == level:
            if current and count == 0 and current.strip() != target:
                blank.append(current[:48])
            if model["export"] == "pptx" and (lines > 3 or count > 130):
                verbose = True
            current = block.label if block else None
            count = lines = 0
        elif current and block.kind in ("text", "code", "rows"):
            value = block.label.strip()
            if value and not md._is_rule(value):
                if block.kind == "text":
                    count += len(value)
                    lines += 1
                else:
                    count += 1
    if feature_spec.selected(model, review_only=True):
        notices[0:0] = feature_spec.review(text)
    if blank:
        notices.append("내용 없는 절 " + ", ".join(blank[:3]))
    if verbose:
        notices.append("발표 본문 줄이기 · 한 장에 요점 세 가지 이내 권장")
    return " · ".join(notices)


def annotated(model, text, result=None):
    if not instruction(model):
        return {}
    fields = {"writing_style": model,
              "writing_parts": {title: part["role"] for title, part in forms.parts(model).items()}}
    text, changes = report_layout.restore_headings(text, model)
    if changes:
        fields["writing_headings"] = changes
    if warning := check(model, text, result):
        fields["style_notice"] = warning
    if model["numbered"] or forms.layout(model) == "wiki":
        fields["report_layout"] = report_layout.view(text, model["numbered"])
    return fields


def edited_layout(entry, text, revision):
    """Re-index the raw saved headings for navigation. The original layout remains available upon restore."""
    model = entry.get("writing_style")
    if forms.layout(model) not in forms.COLUMNS or len(text) > 1_000_000:
        return None
    if not isinstance(model.get("sections"), list) or not all(isinstance(x, str) for x in model["sections"]):
        return None
    numbered = (entry.get("report_layout") or {}).get("enabled", model.get("numbered", True))
    metadata = {**model, "preserve_text": True}
    notice = check(metadata, text) if "export" in model and "visual" in model else ""
    return {"revision": revision, "layout": report_layout.view(text, numbered), "notice": notice}


def complete_spec(project, hub, ask, found):
    """Run before citations and diagrams bind to line numbers. Never expand a selected passage or a question."""
    model = ask.entry.get("writing_style")
    if (not found or not feature_spec.selected(model) or getattr(found, "clarification", None)
            or getattr(getattr(ask, "note_work", None), "edit", False) or ask.entry.get("length_cut")):
        return {}
    if not feature_spec.expandable(found.text):
        return {}
    text, coverage = feature_spec.assemble(found.text)
    limit = getattr(ask, "answer_limit", None)
    if limit and len(text) > limit:
        return {}  # keep the actual answer within the user's cap, without cutting author prose
    found.text = text
    return {"spec_coverage": coverage} if coverage else {}


complete_spec.first = True


def hook(project, hub, ask, found):
    model = ask.entry.get("writing_style")
    if not model or not found or getattr(getattr(ask, "note_work", None), "edit", False):
        return {}
    if feature_spec.selected(model) and (getattr(found, "clarification", None) or not feature_spec.expandable(found.text)):
        return {}
    fields = annotated(model, found.text, getattr(found, "result", None))
    if feature_spec.selected(model) and getattr(ask, "answer_limit", None) and "빠진 절 " in fields.get("style_notice", ""):
        fields["style_notice"] = "설정한 답변 길이 안에서 일부 장만 작성했습니다. 긴 명세서는 길이 제한을 확인하세요."
    return fields


hook.alone = True
