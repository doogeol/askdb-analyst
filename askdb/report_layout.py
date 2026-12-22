"""Report outline, citations and export. Stored evidence and the model's draft stay unnumbered."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field

from . import md, writing_templates as forms

FIGURES = {"diagram", "mermaid", "chart", "wave", "svg", "timeline", "kanban"}
HEAD_NUMBER = re.compile(r"^(?:\d+[.)]|\d+(?:\.\d+)+[.]?)\s+")
SOURCE = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")
SOURCE_ROW = re.compile(r"^(\s*\|\s*)S(\d+)(?=\s*\|)")
GROUPS = (("section", "목차"), ("table", "표 목차"), ("figure", "그림 목차"))
MIME = {"md": "text/markdown; charset=utf-8", "html": "text/html; charset=utf-8",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@dataclass
class Block:
    line: int
    kind: str
    label: str
    anchor: str = ""
    level: int = 0
    data: list = field(default_factory=list)
    part: str = "detail"
    first: bool = False


def references(text, screen):
    # The screen still binds S-numbers to the ledger buttons. A saved reference is a printed number.
    def one(match):
        return "".join("[" + (s if screen else s[1:]) + "]" for s in re.findall(r"S\d+", match[1]))
    line = SOURCE_ROW.sub(lambda m: m[1] + "[S" + m[2] + "]", text)
    segments = re.split(r"(`[^`\n]*`)", line)
    return "".join(s if n % 2 else SOURCE.sub(one, s) for n, s in enumerate(segments))


def blocks(text, numbered=True, screen=False):
    """Scan once by line. A fence is opaque and a skipped heading level does not create a phantom parent."""
    lines = md._lines(text)
    levels, counts, serial = [], [], Counter()
    section, i = "", 0

    def anchor(kind, title):
        serial[kind, title] += 1
        value = f"{kind}:{title}:{serial[kind, title]}".encode()
        return "r" + hashlib.sha256(value).hexdigest()[:16]

    def caption(kind, label):
        serial[kind] += 1
        title = f"{label} {serial[kind]}" + (f" · {section}" if section else "")
        return Block(i, kind, title, anchor(kind, section))

    while i < len(lines):
        line = lines[i]
        if fence := md._fence_at(lines, i):
            lang, body, end = fence
            if lang in FIGURES:
                yield caption("figure", "그림")
            yield Block(i, "code", "\n".join(lines[i:end]), data=[lang, body])
            i = end
            continue
        if heading := md._HEADING.fullmatch(line):
            level = len(heading[1])
            title = (heading[2] or "").strip()
            if level == 1:
                yield Block(i, "title", title, level=1)
            else:
                section = HEAD_NUMBER.sub("", title)
                while levels and levels[-1] >= level:
                    levels.pop()
                depth = len(levels)
                levels.append(level)
                counts = counts[:depth] + [(counts[depth] if depth < len(counts) else 0) + 1]
                prefix = ".".join(map(str, counts)) + ("." if not depth else "")
                label = f"{prefix} {section}" if numbered else section
                yield Block(i, "section", label, anchor("section", section), level)
        elif not md._QUOTE.match(line) and not md._item_at(line) and md._table_at(lines, i):
            yield caption("table", "표")
            end = i + 2
            while end < len(lines) and "|" in lines[end] and not md._FENCE.match(lines[end]):
                end += 1
            rows = [references(row, screen) for row in lines[i:end]]
            yield Block(i, "rows", "\n".join(rows), data=rows)
            i = end
            continue
        else:
            yield Block(i, "text", references(line, screen))
        i += 1


def outline(items, *, chapters_only=False):
    for kind, name in GROUPS:
        group = [b for b in items if b.kind == kind and (not chapters_only or b.level <= 2)]
        if group:
            yield name, group


def restore_headings(text, model):
    """Recover only standalone section labels from the selected form. Keep line numbers stable.

    A single bold phrase may be emphasis. Require two distinct labels, and ignore tables and
    code altogether. This is a presentation transform: it never replaces the stored draft.
    """
    if not model or model.get("preserve_text") or not model.get("sections") or not any(x in text for x in ("**", "__", ":", "：")):
        return text, {}
    labels = set(forms.parts(model))
    found, changes = set(), {}
    for b in blocks(text, False):
        if b.level == 2:
            if b.label in labels:
                found.add(b.label)
            continue
        if b.kind != "text" or len(b.label) > 100 or b.label.startswith(("    ", "\t")):
            continue
        line = b.label.strip()
        strong = line.startswith(("**", "__"))
        if not strong and not line.endswith((":", "：")):
            continue
        name = line.rstrip(":：").strip()
        if strong:
            if not name.endswith(name[:2]):
                continue
            name = name[2:-2].rstrip(":：").strip()
        if name in labels:
            found.add(name)
            changes[b.line] = name
    if not changes or len(found) < 2:
        return text, {}
    lines = md._lines(text)
    for line, label in changes.items():
        lines[line] = "## " + label
    return "\n".join(lines), changes


def view(text, numbered=True):
    return {"enabled": numbered, "items": [dict(line=b.line, kind=b.kind, label=b.label, id=b.anchor, level=b.level)
                                          for b in blocks(text, numbered, True) if b.anchor]}


def entry_markdown(text, entry, target="md", prefix=""):
    """Keep the same section titles on clipboard, wiki and share. They add query results separately."""
    model = entry.get("writing_style")
    if entry.get("edited_at"):
        model = {**model, "preserve_text": True} if forms.layout(model) in forms.COLUMNS else None
    if layout := entry.get("report_layout"):
        return markdown(text, layout.get("enabled", True), target, prefix, model)
    return restore_headings(text, model)[0]


def markdown(text, numbered=True, target="md", prefix="", model=None):
    """Standalone Markdown has stable anchor destinations. Wiki pages use the editor's own heading links."""
    body, links, parents, parent = [], [], {}, None
    design = format_of(model, numbered)
    toc_enabled = design.toc
    text, _ = restore_headings(text, model)
    for block in blocks(text, numbered):
        if not toc_enabled and block.kind in ("figure", "table"):
            continue
        if toc_enabled and block.anchor:
            links.append(block)
            if block.kind == "section":
                parent = block
            parents[block.anchor] = parent
            if target == "md":
                body.extend([f'<a id="{prefix}{block.anchor}"></a>', ""])
        if block.level:
            body.append("#" * block.level + " " + block.label)
        elif block.kind in ("table", "figure"):
            body.extend(["**" + block.label + "**", ""])
        else:
            body.append(block.label)
    toc = []
    for name, group in outline(links, chapters_only=design.specification):
        toc.extend(["", f"**{name}**", ""])
        for b in group:
            label = b.label.replace("[", "(").replace("]", ")").replace("|", "·")
            if target == "md":
                item = f"[{label}](#{prefix}{b.anchor})"
            elif target == "wiki":
                match = parents[b.anchor]
                item = f"[[#{match.label}|{label}]]" if match and not re.search(r"[\[\]|#]", match.label) else label
            else:
                item = label
            toc.append("  " * max(0, b.level - 2) + "- " + item)
    if toc:
        at = 1 if body and body[0].startswith("# ") else 0
        while at < len(body) and (not body[at] or body[at].startswith(">")):
            at += 1
        body[at:at] = [*toc, ""]
    return "\n".join(body)


# Only built-in palettes reach the exporters. Files copied from a project cannot inject CSS or XML.
PALETTES = {
    forms.feature.KEY: ("165277", "E8F2F8"),
    **{key: form.palette for key, form in forms.ENGINEERING.items()},
    "paper": ("384556", "F3F4F6"), "technical": ("185579", "EDF5FA"),
    "business": ("174775", "EBF2FA"), "executive": ("095D59", "E8F5F1"),
    "slides": ("1D5094", "ECF3FC"), "wiki": ("225F90", "EDF5FD"),
    "meeting": ("295885", "EDF3F9"), "mail": ("57528F", "F1EFF9"),
    "data": ("006268", "E8F6F6"), "compare": ("53498D", "F1EFF9"),
    "guide": ("176153", "E9F6F2"), "faq": ("245A94", "EFF5FB"),
    "study": ("855414", "FBF4E7"), "experiment": ("494B92", "EFF0FA"),
    "custom": ("3B5572", "F0F4F9"), "general": ("264F78", "EFF4FA"),
}


@dataclass
class Format:
    key: str
    name: str
    accent: str
    wash: str
    compact: bool
    toc: bool
    roles: dict

    @property
    def engineering(self):
        return self.key in forms.ENGINEERING or self.specification

    @property
    def specification(self):
        return self.key == forms.feature.KEY

    def section(self, label):
        header = HEAD_NUMBER.sub("", md.plain(label).strip())
        for title, spec in self.roles.items():
            if header == title or (header.startswith(title) and header[len(title):].lstrip().startswith(("—", "-", "·", ":", "："))):
                return spec
        return {}

    def role(self, label):
        return self.section(label).get("role", "detail")


def format_of(model, numbered):
    key = forms.layout(model)
    compact = key in forms.COMPACT or (key == "custom" and (model or {}).get("density") == "간결")
    toc = numbered or not compact
    label = (model or {}).get("name")
    if not isinstance(label, str) or not label.strip() or len(label) > 60:
        label = forms.BUILTIN[key]["name"]
    return Format(key, label, *PALETTES[key], compact, toc, forms.parts(model) if model else {})


def paragraphs(value, compact):
    """Soft wraps form one paragraph. Long, unmarked prose can break only between whole sentences."""
    text = " ".join(value.splitlines())
    limit = 105 if compact else 200
    if len(text) < limit or any(c in text for c in "*_~[]\x60{}<>"):
        return [text]
    pieces, group = [], []
    count = 0
    for sentence in re.split(r"(?<=[.!?。])\s+", text):
        if group and count >= limit * .55 and (len(group) >= (2 if compact else 3) or count + len(sentence) > limit):
            pieces.append(" ".join(group))
            group, count = [], 0
        group.append(sentence)
        count += len(sentence)
    return [*pieces, " ".join(group)]


def flow(items, fmt):
    """Keep navigable headings, captions, tables and opaque fences. Parse prose in contiguous runs."""
    role, first, index = "detail", True, 0
    while index < len(items):
        block = items[index]
        index += 1
        if block.kind == "text":
            start = index - 1
            while index < len(items) and items[index].kind == "text":
                index += 1
            for parsed in md.blocks("\n".join(b.label for b in items[start:index])):
                if parsed["type"] == "paragraph":
                    for text in paragraphs(parsed["text"], fmt.compact):
                        yield Block(block.line, "paragraph", text, part=role, first=first)
                        first = False
                elif parsed["type"] == "rule" and fmt.key == "slides":
                    continue
                else:
                    yield Block(block.line, "prose", "", data=[parsed], part=role, first=first)
                    first = False
            continue
        if block.kind == "title":
            role, first = "detail", True
        elif block.kind == "section":
            if block.level == 2:
                role = fmt.role(block.label)
            first = block.level == 2 or not fmt.specification
        elif block.kind in ("table", "figure") and not fmt.toc:
            continue
        block.part, block.first = role, first
        yield block
        if block.kind in ("rows", "code"):
            first = False


def export(text, numbered=True, fmt="md", model=None):
    design = format_of(model, numbered)
    if fmt == "md":
        return markdown(text, numbered, model=model).encode()
    text, _ = restore_headings(text, model)
    items = list(flow(list(blocks(text, numbered)), design))
    links = list(outline(items, chapters_only=design.specification)) if design.toc else []
    if fmt == "docx":
        from . import report_word
        return report_word.build(items, links, design)
    from . import report_web
    return report_web.build(items, links, design).encode()
