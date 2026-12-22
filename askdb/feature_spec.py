"""Draft a single feature from the user's material. Only an explicit example request loads example data."""
from __future__ import annotations

import base64
import hashlib
import re
from collections import Counter, defaultdict

from . import md
from .feature_chapters import BY_TITLE, CHAPTERS, GROUPS, KEY, NAME

# Schema examples use role names only. Missing product data must never look like a measured transition.
SLOTS = {
    "구성도": (("입력 주체", "처리 계층", "요청 항목"), ("처리 계층", "연동 대상", "전달 항목")),
    "흐름도": (("시작 단계", "판정 단계", "시작 조건"), ("판정 단계", "완료 경로", "충족"),
            ("판정 단계", "대안 경로", "미충족")),
    "시퀀스도": (("요청 주체", "처리 주체", "호출 항목"), ("처리 주체", "연동 대상", "요청 항목"),
              ("연동 대상", "처리 주체", "회신 항목"), ("처리 주체", "요청 주체", "완료 통지")),
    "FSM 상태도": (("시작", "초기 상태", "진입 사건"), ("초기 상태", "처리 상태", "시작 사건"),
                ("처리 상태", "종료", "종료 사건")),
}
BLANK = "미작성 · "
NO_ROWS = "도식 틀 · 아래 연결은 작성 위치를 보여 줍니다. 실제 경로와 조건을 확인하세요."


def expandable(text):
    from . import agent
    return bool(text.strip() and text.strip() not in ("모델이 이 요청을 거절했습니다.", agent.WIKI_CUT)
                and not text.rstrip().endswith(agent.PLAIN_CUT) and "(출력 길이 제한으로 잘렸습니다." not in text[-160:])


def _safe(value):
    # Keep the meaning of comparisons without passing links or syntax through to Mermaid.
    if not isinstance(value, str) or len(value) > 160 or re.search(r"[\n\r]|://|\]\(|-->|->>|%%|</|<[a-zA-Z][^<>]*>", value):
        return ""
    plain = " ".join(md.plain(value).split())
    plain = plain.translate(str.maketrans("<>()[]{}:&|#~", "＜＞（）［］｛｝：＆｜＃～"))
    return plain if re.fullmatch(r"[\w .·%+,/=!＜＞（）［］｛｝：＆｜＃～≤≥≠±×÷℃°→←↔≈µ-]+", plain) else ""


def drawing(kind, rows):
    """Build only from the first three named fields. Do not shorten or silently drop a transition."""
    if not rows or len(rows) > 30:
        return ""
    state = kind == "FSM 상태도"
    data = [tuple(("시작" if i == 0 else "종료") if state and i < 2 and v.strip() == "[*]" else _safe(v)
                  for i, v in enumerate(row[:3])) for row in rows]
    if any(len(r) < 3 or any(not s or s.upper() in ("미정", "미확인", "미작성", "TBD", "TBA", "-", "—") or len(s) > 48 for s in r) for r in data):
        return ""
    names = list(dict.fromkeys(name for pair in data for name in pair[:2]))
    nodes = {name: f"N{i}" for i, name in enumerate(names)}
    if kind == "시퀀스도":
        lines = ["sequenceDiagram", *(f"participant {nodes[n]} as {n}" for n in names)]
        for sender, receiver, message in data:
            lines.append(f"{nodes[sender]}->>{nodes[receiver]}: {message}")
    elif kind == "FSM 상태도":
        lines = ["stateDiagram-v2", "direction LR"]
        beginnings = {a for a, _, _ in data}
        endings = {b for _, b, _ in data}
        keys = {n: "[*]" if (n == "시작" and n not in endings) or (n == "종료" and n not in beginnings)
                else nodes[n] for n in names}
        lines.extend(f'state "{n}" as {keys[n]}' for n in names if keys[n] != "[*]")
        lines.extend(f"{keys[a]} --> {keys[b]} : {event}" for a, b, event in data)
    else:
        lines = ["flowchart LR"]
        forks = Counter(a for a, _, _ in data)
        for name in names:
            ends = "{}" if kind == "흐름도" and forks[name] > 1 else "[]"
            lines.append(nodes[name] + ends[0] + name + ends[1])
        lines.extend(f"{nodes[a]} -->|{action}| {nodes[b]}" for a, b, action in data)
    source = "\n".join(lines)
    if rows is SLOTS.get(kind):
        return source  # static templates are checked by the export tests
    from . import diagram_svg
    try:
        diagram_svg.checked_scene("mermaid", source)
    except diagram_svg.DiagramError:
        return ""
    return source


def _row(values):
    return "| " + " | ".join(values) + " |"


def _table(chapter, rows):
    cols = chapter.columns
    if not rows:
        rows = [("미작성", *("" for _ in cols[1:]))]
    return "\n".join([_row(cols), _row(["---"] * len(cols)), *map(_row, rows)])


def _image(source):
    from . import diagram_svg
    svg = diagram_svg.render("mermaid", source, theme="light", paper="#ffffff").svg
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _section(i, c, page=None, *, preview=False):
    rows = page.rows if page else ()
    item = {"title": c.title, "group": GROUPS[i // 4], "columns": c.columns, "rows": rows,
            "text": page.intro if page else BLANK + c.tip,
            "topics": [(label, content if page else question) for (label, question), content in
                       zip(c.topics, (page.first, page.second) if page else ("", ""))],
            "review": page.gate if page else c.review}
    if c.diagram:
        source = drawing(c.diagram, rows or SLOTS[c.diagram])
        item["diagram"] = c.diagram
        item["source"] = source
        if preview:
            item["image"] = _image(source)
    return item


def form_data(example=False, *, preview=False):
    title, pages, notice = NAME, {}, "작성용 초안 · 제품과 버전, 작성자, 변경 근거를 먼저 기록하세요. 미작성 항목과 도식 틀을 실제 정보로 교체하세요."
    if example:
        from .feature_example import PAGES, TITLE, NOTICE
        title, pages, notice = TITLE, PAGES, NOTICE
    return {"title": title, "notice": notice,
            "sections": [_section(i, c, pages.get(c.title), preview=preview) for i, c in enumerate(CHAPTERS)]}


def _stamp(source):
    # Mermaid ignores this line. If either the stamp or source changes, later refreshes leave it alone.
    tag = hashlib.sha256(source.encode("utf-8")).hexdigest()[:20]
    return f"{source}\n%% askdb-table {tag}"


def _figure(source, empty):
    diagram = source if empty else _stamp(source)
    return (["> " + NO_ROWS] if empty else []) + ["~~~mermaid\n" + diagram + "\n~~~"]


def _details(item, empty):
    out = []
    for title, text in (*item["topics"], ("검토 기준", item["review"])):
        out.extend(["### " + title, ("> " if empty else "") + text])
    return out


def _body(item, empty):
    chunks = [item["text"]]
    if item.get("source"):
        chunks.extend(_figure(item["source"], empty))
    chunks.append(_table(BY_TITLE[item["title"]], item["rows"]))
    chunks.extend(_details(item, empty))
    return chunks


def form_text(example=False):
    data = form_data(example)
    out = ["# " + data["title"], data["notice"]]
    for item in data["sections"]:
        out.append("## " + item["title"])
        out.extend(_body(item, not example))
    return "\n\n".join(out) + "\n"


def _plain(s):
    return re.sub(r"[\W_]", "", md.plain(s).casefold())


def _blocks(text):
    from .report_layout import blocks
    return list(blocks(text, False))


def _tables(c, items):
    """Find an actual table with the right headers, even if a writer reorders the columns."""
    columns = [_plain(name) for name in c.columns]
    for block in items:
        if block.kind != "rows":
            continue
        labels = [_plain(h) for h in md._cells(block.data[0])]
        if all(labels.count(key) == 1 for key in columns):
            use = [labels.index(key) for key in columns]
            yield [tuple(row[i] if i < len(row) else "" for i in use) for row in map(md._cells, block.data[2:])]


def _matching(c, items):
    return next(_tables(c, items), None)


def _existing(c, items):
    from . import diagram_svg
    expected = {"시퀀스도": "sequence", "FSM 상태도": "state"}.get(c.diagram, "flow")
    for b in items:
        if b.kind != "code" or b.data[0] not in ("mermaid", "diagram"):
            continue
        try:
            scene, _ = diagram_svg.checked_scene(*b.data)
        except diagram_svg.DiagramError:
            continue
        if scene.kind == expected or (c.diagram == "구성도" and scene.kind == "box"):
            return True
    return False


def _divide(text):
    from .report_layout import HEAD_NUMBER, restore_headings
    from .writing_templates import BUILTIN
    text, _ = restore_headings(text, BUILTIN[KEY])
    # A heading-looking line inside code or a table is never a chapter boundary.
    blocks = _blocks(text)
    lines = md._lines(text)
    heads = [b for b in blocks if b.level in (1, 2)]
    intro, title, chapters, extra = [], "", defaultdict(list), []
    intro.extend(lines[:heads[0].line] if heads else lines)
    for i, head in enumerate(heads):
        end = heads[i + 1].line if i + 1 < len(heads) else len(lines)
        label = HEAD_NUMBER.sub("", md.plain(head.label)).strip()
        label = re.sub(r"^(?:제\s*)?\d+\s*장(?:[.:：·\-]|\s)+", "", label)
        section = next((name for name in BY_TITLE if label == name or
                        (label.startswith(name) and label[len(name):].lstrip().startswith(("·", "—", "-", ":", "：")))), None)
        if section:
            if label != section:
                chapters[section].append("**" + label[len(section):].strip(" ·—-:：") + "**\n")
            chapters[section].extend(lines[head.line + 1:end])
        elif head.level == 1 and not title and i == 0:
            title = head.label
            intro.extend(lines[head.line + 1:end])
        else:
            extra.extend(lines[head.line:end])
    return title, "\n".join(intro).strip(), chapters, "\n".join(extra).strip()


def _complete(i, chapter, body):
    if not body:
        return _body(_section(i, chapter), True), True
    items = _blocks(body)
    rows = _matching(chapter, items)
    headings = {_plain(b.label) for b in items if b.level == 3}
    additions = []
    partial = False
    if chapter.diagram and not _existing(chapter, items):
        source = drawing(chapter.diagram, rows)
        additions.extend(_figure(source or drawing(chapter.diagram, SLOTS[chapter.diagram]), not source))
        partial |= not source
    if rows is None:
        additions += ["> " + BLANK + "근거 자료를 확인해 아래 표를 채우세요.", _table(chapter, ())]
        partial = True
    chunks = [body]
    if additions:
        lines = md._lines(body)
        at = next((b.line for b in items if b.kind in ("table", "figure") or b.level >= 3), len(lines))
        chunks = [piece for piece in ("\n".join(lines[:at]).rstrip(), *additions, "\n".join(lines[at:]).strip()) if piece]
    for title, tip in (*chapter.topics, ("검토 기준", chapter.review)):
        if _plain(title) not in headings:
            chunks += ["### " + title, "> " + BLANK + tip]
            partial = True
    return chunks, partial


def assemble(text):
    """Add missing work areas once. Keep unrelated author material verbatim. No model calls."""
    from . import wiki_longgen
    if not text.strip() or wiki_longgen.open_fence(text):
        return text, None  # an unfinished fence must not swallow a new chapter
    title, intro, sections, extra = _divide(text)
    out = ["# " + (title or NAME)]
    if intro:
        out.append(intro)
    empty, partial = 0, 0
    for i, chapter in enumerate(CHAPTERS):
        body = "\n".join(sections.get(chapter.title, [])).strip()
        contents, incomplete = _complete(i, chapter, body)
        out.extend(["## " + chapter.title, *contents])
        if not body or body.startswith(BLANK):
            empty += 1
        elif incomplete or BLANK in body or NO_ROWS in body:
            partial += 1
    if extra:
        out.append(extra)
    return "\n\n".join(out) + "\n", {"total": len(CHAPTERS), "empty": empty, "partial": partial}


def review(text):
    title, intro, chapters, extra = _divide(text)
    empty, partial, missing_pictures, outdated = 0, 0, [], []
    for c in CHAPTERS:
        body = "\n".join(chapters.get(c.title, [])).strip()
        if not body or body.startswith(BLANK):
            empty += 1
        elif BLANK in body or NO_ROWS in body:
            partial += 1
        if c.diagram and body:
            items = _blocks(body)
            if not _existing(c, items):
                missing_pictures.append(c.title)
            else:
                codes = [b.data[1] for b in items if b.kind == "code" and b.data[0] == "mermaid"]
                if len(codes) == 1 and _generated(c.diagram, codes[0]):
                    tables = list(_tables(c, items))
                    expected = drawing(c.diagram, tables[0]) if len(tables) == 1 else ""
                    if expected and codes[0] != _stamp(expected):
                        outdated.append(c.title)
                    elif not expected and codes[0] != drawing(c.diagram, SLOTS[c.diagram]):
                        missing_pictures.append(c.title)
    notices = []
    if empty or partial:
        notices.append(f"총 {len(CHAPTERS)}장 중 미작성 {empty}장, 보완 필요 {partial}장. 도식 틀과 미작성 항목을 확인하세요.")
    if outdated:
        notices.append("표로 그림 갱신 필요 " + ", ".join(outdated))
    if missing_pictures:
        notices.append("그림 확인 필요 " + ", ".join(missing_pictures))
    return notices


def selected(model, *, review_only=False):
    """A renamed copy with unchanged chapters can use the same layout. Never undo custom section edits."""
    if not isinstance(model, dict) or model.get("export") == "pptx" or (not review_only and model.get("preserve_text")):
        return False
    return model.get("id") == KEY or (model.get("layout") == KEY and model.get("sections") == list(BY_TITLE))


def outline_note():
    return ("단일 기능 상세 명세서의 본문은 여섯 묶음입니다. 아래 묶음 이름으로 순서대로 목차를 정합니다. "
            "이 단계에서는 각 장의 본문을 쓰지 않습니다.\n" + "\n".join(
                f"- {group} ({', '.join(c.title for c in CHAPTERS[i * 4:i * 4 + 4])})" for i, group in enumerate(GROUPS)))


def group_note(group):
    """Only a four-chapter brief is attached to a section call. Checks and summaries get their own protocols."""
    start = GROUPS.index(group) * 4
    out = [f"단일 기능 상세 명세서 중 ‘{group}’ 묶음의 본문만 작성합니다. 묶음 제목은 생략합니다.",
           "아래 ### 장 제목 4개를 그대로 사용합니다. 각 장의 핵심 동작과 이유를 먼저 설명하고 지정한 열로 마크다운 표를 만듭니다. "
           "세부 항목은 #### 제목으로 구분합니다. 자료의 용어, 수치, 단위와 식별자를 유지합니다. "
           "출처에 없는 동작과 시험 결과를 만들지 않습니다. 정보가 모자라면 미확인으로 적습니다. "
           "구성도, 흐름도, 시퀀스도와 FSM은 표의 첫 세 열에서 자동 구성합니다. 도식 코드를 별도로 만들지 않습니다."]
    for c in CHAPTERS[start:start + 4]:
        out.extend(["### " + c.title, c.tip, _row(c.columns)])
        out.extend(f"#### {name}\n{tip}" for name, tip in (*c.topics, ("검토 기준", c.review)))
    return "\n".join(out)


def group_text(group, body):
    """Promote the requested chapter headings only. Preserve literal examples, table cells and other prose."""
    if group not in GROUPS:
        return f"## {group}\n\n{body}"
    items = _blocks(body)
    lines = md._lines(body)
    begin = None
    for b in items:
        if b.level not in (2, 3) or b.label not in BY_TITLE:
            continue
        begin = b
        break
    if begin is None:
        return f"## {group}\n\n{body}"
    if begin.level == 3:
        for b in items:
            if b.line >= begin.line and b.level >= 3:
                lines[b.line] = lines[b.line].lstrip()[1:]
    if any(s.strip() for s in lines[:begin.line]):
        lines.insert(0, "## " + group + "\n")
    return "\n".join(lines).strip()


def research_sections(pairs):
    """Apply the chapter schema to the body only, leaving the research ledger and summary to the report writer."""
    text = "\n\n".join(group_text(group, body) for group, body in pairs)
    text, coverage = assemble("# " + NAME + "\n\n" + text)
    if not coverage:
        return pairs
    lines = md._lines(text)
    heads = [b for b in _blocks(text) if b.level == 2]
    return [(b.label, "\n".join(lines[b.line + 1:heads[i + 1].line if i + 1 < len(heads) else len(lines)]).strip())
            for i, b in enumerate(heads)]


def _by_heading(text):
    sections = defaultdict(list)
    current = None
    for b in _blocks(text):
        if b.level in (1, 2):
            current = []
            sections[md.plain(b.label).strip()].append(current)
        elif current is not None:
            current.append(b)
    return sections


def _generated(kind, code):
    if code == drawing(kind, SLOTS[kind]):
        return True
    base, mark, _ = code.rpartition("\n%% askdb-table ")
    return bool(mark and code == _stamp(base))


def _replace_figure(lines, items, source):
    """Touch the generated fence only. Keep surrounding prose, captions and the file's line endings."""
    figure = next((b for b in items if b.kind == "figure"), None)
    if not figure:
        at = next(b.line for b in items if b.kind == "rows")
        return at, at, "~~~mermaid\n" + source + "\n~~~\n\n"
    line = figure.line
    start = line
    while start > 0 and not lines[start - 1].strip():
        start -= 1
    label = line
    if start and re.fullmatch(r"\*\*그림 \d+(?: · .+)?\*\*", lines[start - 1]):
        label = start = start - 1  # Markdown exported to a wiki may already have a caption.
        while start > 0 and not lines[start - 1].strip():
            start -= 1
    if start and lines[start - 1] == "> " + NO_ROWS:
        start -= 1
    else:
        start = label = line
    end = md._fence_at(lines, line)[2] - 1
    return start, end, "\n".join(lines[label:line + 1]) + "\n" + source + "\n"


def redraw(text):
    """Redraw only known, intact diagrams on request. A manual edit always wins."""
    from . import wiki_longgen
    if not isinstance(text, str) or not text.strip():
        raise ValueError("명세서 본문을 확인하세요.")
    if wiki_longgen.open_fence(text):
        raise ValueError("닫히지 않은 코드 블록을 먼저 마무리하세요.")
    sections = _by_heading(text)
    lines = md._lines(text)
    starts = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", text))]
    changed, waiting, manual, edits = [], [], [], []
    for c in CHAPTERS:
        if not c.diagram or c.title not in sections:
            continue
        parts = sections[c.title]
        if len(parts) != 1:
            waiting.append(c.title)
            continue
        items = parts[0]
        figures = [b for b in items if b.kind == "figure"]
        if figures:
            code = next(b.data for b in items if b.kind == "code" and b.line == figures[0].line)
            if len(figures) != 1 or code[0] != "mermaid" or not _generated(c.diagram, code[1]):
                manual.append(c.title)
                continue
        tables = list(_tables(c, items))
        source = drawing(c.diagram, tables[0]) if len(tables) == 1 else ""
        if not source:
            waiting.append(c.title)
            continue
        stamped = _stamp(source)
        if figures and code[1] == stamped:
            continue
        a, b, replacement = _replace_figure(lines, items, stamped)
        newline = text[starts[a] + len(lines[a]):starts[a + 1]]
        edits.append((starts[a], starts[b], replacement.replace("\n", newline)))
        changed.append(c.title)

    # Positions for a browser selection count UTF-16 units, including characters outside the BMP.
    chunks, ranges, cursor, offset = [], [], 0, 0
    for a, b, replacement in sorted(edits):
        prefix = text[cursor:a]
        offset += len(prefix.encode("utf-16-le")) // 2
        end = offset + len(text[a:b].encode("utf-16-le")) // 2
        ranges.append([offset, end, len(replacement.encode("utf-16-le")) // 2])
        chunks.extend([prefix, replacement])
        cursor, offset = b, end
    chunks.append(text[cursor:])
    return {"text": "".join(chunks), "ranges": ranges, "changed": changed, "waiting": waiting, "manual": manual}
