"""Validated document templates, scoped preferences and checks. Custom files contain data only."""
from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import PurePosixPath

from . import md, report_layout, wiki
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
    if not (isinstance(sections, list) and 1 <= len(sections) <= 20 and
            all(isinstance(s, str) and s.strip() and LABEL.fullmatch(s) for s in sections)):
        raise ValueError("절 제목은 각 60자 이내로 1개부터 20개까지 적으세요.")
    if len(set(s.strip() for s in sections)) != len(sections):
        raise ValueError("중복된 절 제목이 있습니다.")
    if any(raw.get(k) not in values for k, values in OPTIONS.items()):
        raise ValueError("문체, 시각 자료 또는 내보내기 형식을 확인하세요.")
    return {**{k: raw[k] for k in OPTIONS}, "id": key, "name": name.strip(), "sections": [s.strip() for s in sections],
            "numbered": raw.get("numbered") is True, "hint": ""}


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


def instruction(model, *, edit=False):
    if not model or model == BUILTIN["general"]:
        return ""
    parts = [f"[문서 양식] {model['name']}"]
    if model["sections"] and not edit:
        parts.append("## 절 제목을 다음 순서로 사용합니다. " + " → ".join(model["sections"]))
        if model["numbered"]:
            parts.append("제목과 표·그림의 번호는 앱이 붙입니다. 직접 번호를 쓰지 마세요.")
        if model.get("hint") and model["id"] != "custom":
            parts.append(model["hint"])
        if model["visual"] != "자동":
            parts.append(f"권장 시각 자료는 {model['visual']}입니다.")
    parts.extend(model[k] for k in TONE if model[k] != "기본")
    parts.append("근거가 없는 수치나 사실은 만들지 말고 자료가 부족한 곳은 명시하세요.")
    return "\n".join(parts)


def check(model, text):
    """Inspect only top-level sections, never sample headings inside a code block."""
    if not model or not model["sections"]:
        return ""
    titles = [b.label for b in report_layout.blocks(text, False) if b.kind in ("section", "title")]
    def normal(s):
        return re.sub(r"[\W_]", "", s.casefold())
    actual = [normal(h) for h in titles]
    indexes, missing = [], []
    for title in model["sections"]:
        index = next((i for i, h in enumerate(actual) if normal(title) in h), None)
        if index is None:
            missing.append(title)
        else:
            indexes.append(index)
    notices = []
    if missing:
        notices.append("빠진 절 " + ", ".join(missing))
    if indexes != sorted(indexes):
        notices.append("절 순서 확인 필요")
    if model["visual"] == "표" and not any(b["type"] == "table" for b in md.blocks(text)):
        notices.append("표 확인 필요")
    return " · ".join(notices)


def annotated(model, text):
    if not instruction(model):
        return {}
    fields = {"writing_style": model}
    if warning := check(model, text):
        fields["style_notice"] = warning
    if model["numbered"] or model["id"] == "wiki":
        fields["report_layout"] = report_layout.view(text, model["numbered"])
    return fields


def hook(project, hub, ask, found):
    model = ask.entry.get("writing_style")
    if not model or not found or getattr(getattr(ask, "note_work", None), "edit", False):
        return {}
    return annotated(model, found.text)


hook.alone = True
