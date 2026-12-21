"""The wiki guide's planning steps (design wiki guide §4.2, §4.5, §4.6, §4.7, §5.4): a bounded digest of the
documents, the two prompts that read it (a draft of the guide, a proposal of the outline) and their parsers,
the outlines askdb makes itself (one page per document, one per existing page), the names the cached notes
hold that no outline item covers, and the drift of the documents since an outline was accepted.

Nothing here calls a model, and the only files written are under `<artifacts>/wiki/guide/`. The digest is
never all of the text: per document its title lines and a short excerpt, as many documents as fit at most
three prompts, and it says how many documents it looked at. Every reply is parsed as data into fixed fields:
unknown words are dropped, free text goes through `wiki_guide.check` and the caps of the outline."""
from __future__ import annotations

import datetime as dt
import functools
import re
import secrets
from collections import Counter
from pathlib import PurePosixPath

from . import wiki, wiki_build, wiki_guide
from .config import Project
from .ingest import redact
from .sched_wiki import fenced

HEADINGS_MOST, HEADING_CHARS, EXCERPT = 8, 80, 200
MOST_PROMPTS = 3
TITLES_ROOM, NAMES_ROOM, NAMES_MOST, CANDIDATES_MOST = 2500, 1000, 30, 50
SCAN_CHARS = 60_000  # characters of one document the lens looks at
MARGIN = 200
SECONDS_PER_CALL = 20
LARGE_CALLS = 100  # reading calls from which the screen warns
DRIFT_SHARE, DRIFT_DOCS = 0.3, 20
BASIS_FILE, DRAFT_FILE, PROPOSAL_FILE = "basis.json", "draft.json", "proposal.json"
KINDS = ("term", "rule", "topic")
NO_DOCUMENTS = "(없음)"

DRAFT = """askdb 위키 작업(가이드 초안)입니다. {data_only}
[주제]에 맞는 위키 가이드의 초안을 제안합니다. [문서 목록]은 문서의 제목과 앞부분일 뿐이며 전부가 아닙니다.
- [주제]와 [문서 목록]에 있는 것만 근거로 삼습니다. 추측하지 않고, 모르는 줄은 쓰지 않습니다.
- 유형은 다음 중 하나입니다: 용어집, 업무 규칙집, 데이터 사전, 온보딩 가이드, 런북·절차서, 질문과 답, 결정 기록, 프로젝트·제품 개요, 회의록·이슈 이력, 분석 리포트 모음, 규정·준수 맵, 직접 정하기
- 읽는 사람은 다음 중 하나입니다: 새로 온 사람, 분석 담당, 실무 담당, 경영진, 고객 응대, 개발자
- 다룰 것, 다루지 않을 것, 꼭 쓰는 말은 짧은 낱말이나 구절로 쓰고 각각 10개 이내로 씁니다.
- 자료 역할은 [자료 이름]마다 기준, 참고, 읽지않음 중 하나입니다.

결과 형식 (이 줄들만):
유형: …
읽는 사람: …
다룰 것: 말, 말
다루지 않을 것: 말, 말
꼭 쓰는 말: 말 ← 다른 말 · 또 다른 말; 말
자료 역할: 이름=기준, 이름=참고

[주제] <<<{fence}
{subject}
{fence}>>>
[자료 이름] <<<{fence}
{sources}
{fence}>>>
[문서 목록 {looked}] <<<{fence}
{digest}
{fence}>>>
"""
DRAFT_PAGES = """askdb 위키 작업(가이드 초안)입니다. {data_only}
이미 있는 위키 문서의 제목과 종류를 보고, [주제]에 맞는 위키 가이드의 초안을 제안합니다. 문서의 내용은 보지 않습니다.
- [주제]와 [문서 제목]에 있는 것만 근거로 삼습니다. 추측하지 않고, 모르는 줄은 쓰지 않습니다.
- 유형은 다음 중 하나입니다: 용어집, 업무 규칙집, 데이터 사전, 온보딩 가이드, 런북·절차서, 질문과 답, 결정 기록, 프로젝트·제품 개요, 회의록·이슈 이력, 분석 리포트 모음, 규정·준수 맵, 직접 정하기
- 읽는 사람은 다음 중 하나입니다: 새로 온 사람, 분석 담당, 실무 담당, 경영진, 고객 응대, 개발자
- 다룰 것, 다루지 않을 것, 꼭 쓰는 말은 짧은 낱말이나 구절로 쓰고 각각 10개 이내로 씁니다.

결과 형식 (이 줄들만):
유형: …
읽는 사람: …
다룰 것: 말, 말
다루지 않을 것: 말, 말
꼭 쓰는 말: 말 ← 다른 말 · 또 다른 말; 말

[주제] <<<{fence}
{subject}
{fence}>>>
[문서 제목 {looked}] <<<{fence}
{titles}
{fence}>>>
"""
OUTLINE = """askdb 위키 작업(개요 제안)입니다. {data_only}
위키에 쓸 문서의 목록(개요)을 제안합니다. [문서 목록]은 문서의 제목과 앞부분일 뿐이며 전부가 아닙니다.
{section}- 문서는 최대 {most}개까지, 중요한 것부터 순서대로 씁니다. 제목은 2~40자 명사구이며 / \\ : * ? " < > | 는 쓰지 않습니다.
- [기존 문서 제목]과 같은 개념이면 그 제목을 그대로 씁니다. 같은 제목을 두 번 쓰지 않습니다.
- 종류는 용어, 규칙, 주제 중 하나입니다. 형식은 위 [가이드]의 쓸 수 있는 형식 이름 중에서 종류에 맞는 것을 고릅니다.
- 설명은 한 문장(120자 이내)입니다. 자료에는 근거가 되는 문서의 번호(d번호)를 적고, 없는 번호는 쓰지 않습니다.
- 목록에 없는 내용은 만들지 않습니다.

결과 형식 (문서마다 다섯 줄, 사이에 --- 한 줄):
종류: 규칙
형식: 규칙
제목: …
설명: …
자료: d3, d7
---
(다음 문서)

[기존 문서 제목] <<<{fence}
{titles}
{fence}>>>
{names}[문서 목록 {looked}] <<<{fence}
{digest}
{fence}>>>
"""
NAMES_HEAD = "[이미 읽은 자료에서 자주 나온 이름] <<<{fence}\n{names}\n{fence}>>>\n"


# --- which documents ---------------------------------------------------------------------------------

@functools.lru_cache(maxsize=256)
def _glob(pattern: str):
    out, at = [], 0
    while at < len(pattern):
        if pattern.startswith("**/", at):
            out.append("(?:.*/)?")
            at += 3
        elif pattern.startswith("**", at):
            out.append(".*")
            at += 2
        elif pattern[at] == "*":
            out.append("[^/]*")
            at += 1
        elif pattern[at] == "?":
            out.append("[^/]")
            at += 1
        else:
            out.append(re.escape(pattern[at]))
            at += 1
    return re.compile("".join(out))


def _matches(pattern: str, path: str) -> bool:
    """A glob of `sources.paths` / `skip`; one without a `/` also matches the file name alone."""
    if _glob(pattern).fullmatch(path):
        return True
    return "/" not in pattern and bool(_glob(pattern).fullmatch(path.rsplit("/", 1)[-1]))


def documents(data: dict, guide: dict | None, sources=None) -> list[tuple]:
    """The documents a guide reads, `[((source, path), role)]`: sources with role 'ignore' and paths outside
    the source's `paths` or inside its `skip` are left out; `sources`: only these source names. Ordered by
    role (기준 first), source, path."""
    roles = (guide or {}).get("sources") if isinstance((guide or {}).get("sources"), dict) else {}
    found = []
    for source, path in data["documents"]:
        if sources is not None and source not in sources:
            continue
        given = roles.get(source) if isinstance(roles.get(source), dict) else {}
        role = given.get("role", "background")
        if role == "ignore":
            continue
        if given.get("paths") and not any(_matches(p, path) for p in given["paths"]):
            continue
        if any(_matches(p, path) for p in given.get("skip") or ()):
            continue
        found.append(((source, path), role))
    return sorted(found, key=lambda item: (item[1] != "authoritative", item[0]))


def in_scope(project: Project, data: dict, guide: dict | None, sources=None) -> list[tuple]:
    """`documents` of the sources the build would read (`wiki_build.selection`)."""
    return documents(data, guide, set(wiki_build.selection(project, data, sources)))


def _text_of(document: dict) -> str:
    return "\n".join(part["text"] for part in document["parts"])


def _phrases(guide: dict | None, outline: dict | None) -> tuple[list[str], list[str]]:
    """(phrases, 2-character pieces of the subject) the lens looks for."""
    guide = guide or {}
    phrases = [str(p).casefold() for p in guide.get("include") or [] if isinstance(p, str) and p]
    for item in (outline or {}).get("items") or []:
        phrases += [str(t).casefold() for t in [item.get("title"), *(item.get("aliases") or [])] if t]
    pieces = set()
    for token in re.findall(r"[0-9A-Za-z가-힣]+", str(guide.get("subject") or "").casefold()):
        pieces |= {token[i:i + 2] for i in range(max(1, len(token) - 1)) if len(token[i:i + 2]) == 2}
    return list(dict.fromkeys(phrases)), sorted(pieces)


def lens_score(text: str, phrases: list[str], pieces: list[str]) -> int:
    """How many of the include phrases, outline titles and subject pieces the text holds (each once)."""
    low = text[:SCAN_CHARS].casefold()
    return sum(p in low for p in phrases) + sum(p in low for p in pieces)


# --- the digest --------------------------------------------------------------------------------------

_SENTENCE = re.compile(r"(?:[.,;:!?。]|다|니까|세요|해요|어요|아요|네요|죠)$")


def _headings(text: str) -> list[str]:
    """Up to 8 title lines of 80 characters: markdown headings, else short lines that stand alone and do not
    read as a sentence."""
    lines = text.split("\n")
    found = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            head = " ".join(stripped.lstrip("#").split())
            if head:
                found.append(head[:HEADING_CHARS])
        if len(found) >= HEADINGS_MOST:
            return found
    if found:
        return found
    blank = True
    for line in lines:
        stripped = " ".join(line.split())
        if (blank and 2 <= len(stripped) <= 40 and not _SENTENCE.search(stripped) and "|" not in stripped
                and not stripped.startswith(("-", "*", "•", "·", ">")) and not stripped.isdigit()):
            found.append(stripped[:HEADING_CHARS])
            if len(found) >= HEADINGS_MOST:
                break
        blank = not stripped
    return found


def _entry(number: int, key: tuple, document: dict) -> str:
    text = redact(_text_of(document), keep_lines=True)[0]
    heads = " | ".join(_headings(text))
    where = " ".join(f"{key[0]}/{key[1]}".split())
    return f"d{number}: {where}\n  제목들: {heads}\n  발췌: {' '.join(text.split())[:EXCERPT]}"


class Digest(list):
    """The digest: one string per prompt. `stats`: documents (in scope), looked, chars, prompts, words;
    `docs`: {d number: (source, path)}, numbered across the prompts."""
    stats: dict
    docs: dict


def looked_words(total: int, looked: int) -> str:
    if looked >= total:
        return f"문서 {total}개의 제목·첫 부분을 보았습니다"
    return f"문서 {total}개 중 {looked}개의 제목·첫 부분을 보았습니다"


def outline_room(guide: dict) -> int:
    """Characters of the digest one outline prompt has room for."""
    blank = OUTLINE.format(data_only=wiki_build.DATA_ONLY.format(what="문서 목록"), section="", most=2000, fence="0" * 12,
                           titles="", names="", looked="0000/0000개", digest="")
    section = wiki_guide.section(guide, "plan", fence="0" * 12)[0]
    return wiki_build.MAX_PROMPT - len(blank) - len(section) - len(wiki_build.TOOL_LINE) - TITLES_ROOM - NAMES_ROOM - MARGIN


def digest(project: Project, data: dict, guide: dict | None, outline: dict | None = None, most_prompts: int = MOST_PROMPTS,
           *, room: int | None = None, sources=None) -> Digest:
    """Per in-scope document `d<n>: source/path`, up to 8 title lines and a 200-character excerpt, documents
    ordered by role, lens score (descending) and path, as many as fit `room` characters per prompt, at most
    `most_prompts` prompts. Never all the text."""
    guide = guide or {}
    if room is None:
        room = outline_room(guide) if guide else 6000
    scoped = in_scope(project, data, guide, sources)
    phrases, pieces = _phrases(guide, outline)
    hinted = {h for item in (outline or {}).get("items") or [] for h in item.get("hints") or []}
    scored = sorted(
        ((0 if role == "authoritative" else 1, -lens_score(_text_of(data["documents"][key]), phrases, pieces)
          - (1000 if f"{key[0]}/{key[1]}" in hinted else 0), key) for key, role in scoped))
    out, docs, current, size, number = Digest(), {}, [], 0, 0
    for _, _, key in scored:
        entry = _entry(number + 1, key, data["documents"][key])
        if current and size + len(entry) + 1 > room:
            out.append("\n".join(current))
            current, size = [], 0
            if len(out) >= most_prompts:
                break
        if not current and 0 < room < len(entry):  # one document alone never breaks the budget
            entry = entry[:room]
        number += 1
        docs[number] = key
        current.append(entry)
        size += len(entry) + 1
    if current:
        out.append("\n".join(current))
    looked = len(docs)
    out.docs = docs
    out.stats = {"documents": len(scoped), "looked": looked, "chars": sum(len(t) for t in out), "prompts": len(out),
                 "words": looked_words(len(scoped), looked)}
    return out


# --- prompts -----------------------------------------------------------------------------------------

def _trim(text: str, room: int) -> str:
    """`text` cut at an entry boundary to at most `room` characters."""
    while len(text) > max(room, 0):
        cut = text.rfind("\nd")
        if cut <= 0:
            return text[:max(room, 0)]
        text = text[:cut]
    return text


def _lines(values: list[str], room: int) -> str:
    out, size = [], 0
    for value in values:
        value = " ".join(str(value).split())
        if not value or size + len(value) + 1 > room:
            continue
        out.append(value)
        size += len(value) + 1
    return "\n".join(out)


def _titles(project: Project) -> list[str]:
    return [wiki.clean(page.title) for page in wiki.pages(project)
            if page.kind in KINDS and page.status != "rejected"]


def names_of(project: Project, data: dict) -> list[dict]:
    """Every name the cached notes hold, `[{name, kind, count}]`, most frequent first, then by name."""
    groups: dict = {}
    for note in wiki_build.notes_of(project, data)[0]:
        name = " ".join(str(note.get("name") or "").split())
        if name:
            groups.setdefault(wiki.title_key(name), []).append((name, note.get("kind")))
    found = []
    for rows in groups.values():
        name = Counter(n for n, _ in rows).most_common(1)[0][0]
        kind = Counter(k for _, k in rows).most_common(1)[0][0]
        found.append({"name": name, "kind": kind, "count": len(rows)})
    return sorted(found, key=lambda row: (-row["count"], row["name"]))


def draft_prompt(subject: str, sources: list[str], dig: str, looked: str, fence: str | None = None) -> str:
    """The prompt of the guide draft (1 call). `subject`: cleaned like a guide field."""
    fence = fence or secrets.token_hex(6)
    clean = lambda text: fenced(" ".join(str(text).split()), fence)  # noqa: E731
    names = "\n".join(clean(s) for s in sources[:100]) or NO_DOCUMENTS
    values = {"data_only": wiki_build.DATA_ONLY.format(what="문서 목록"), "fence": fence, "subject": clean(subject),
              "sources": names, "looked": looked}
    room = wiki_build.MAX_PROMPT - len(DRAFT.format(**values, digest="")) - len(wiki_build.TOOL_LINE)
    return DRAFT.format(**values, digest=fenced(_trim(dig, room) or NO_DOCUMENTS, fence)) + wiki_build.TOOL_LINE


def draft_room(subject: str, sources: list[str]) -> int:
    values = {"data_only": wiki_build.DATA_ONLY.format(what="문서 목록"), "fence": "0" * 12, "subject": subject,
              "sources": "\n".join(sources[:100]), "looked": "0000/0000개", "digest": ""}
    return wiki_build.MAX_PROMPT - len(DRAFT.format(**values)) - len(wiki_build.TOOL_LINE) - MARGIN


def draft_from_pages_prompt(project: Project, subject: str, fence: str | None = None) -> str:
    """The guide draft of a wiki without a guide (design §4.7 step 1): only the titles and kinds of the pages."""
    fence = fence or secrets.token_hex(6)
    names = {"term": "용어", "rule": "규칙", "topic": "주제"}
    rows = [f"{names[page.kind]}: {' '.join(wiki.clean(page.title).split())}" for page in wiki.pages(project)
            if page.kind in KINDS and page.status != "rejected"]
    values = {"data_only": wiki_build.DATA_ONLY.format(what="문서 제목"), "fence": fence,
              "subject": fenced(" ".join(str(subject).split()), fence), "looked": f"{len(rows)}개", "titles": ""}
    room = wiki_build.MAX_PROMPT - len(DRAFT_PAGES.format(**values)) - len(wiki_build.TOOL_LINE) - MARGIN
    body = _lines([fenced(row, fence) for row in rows], room)
    return DRAFT_PAGES.format(**{**values, "titles": body or NO_DOCUMENTS}) + wiki_build.TOOL_LINE


def outline_prompts(project: Project, data: dict, guide: dict, outline: dict | None = None, sources=None) -> dict:
    """The 1 to 3 prompts of the outline proposal. -> {prompts, docs: {d number: (source, path)}, stats, notices}.
    Each prompt: the guide's plan section, the titles of the existing pages, the names the cached notes hold
    most often (when there are notes), and its share of the digest."""
    dig = digest(project, data, guide, outline, MOST_PROMPTS, sources=sources)
    titles = _titles(project)
    names = names_of(project, data)[:NAMES_MOST]
    cap = guide["character"]["page_cap"]
    prompts, notices = [], []
    for chunk in dig or [NO_DOCUMENTS]:
        fence = secrets.token_hex(6)
        section, notices = wiki_guide.section(guide, "plan", fence=fence)
        clean = lambda text: fenced(text, fence)  # noqa: E731
        listed = _lines([clean(t) for t in titles], TITLES_ROOM) or NO_DOCUMENTS
        said = _lines([clean(f"{n['name']} ({n['count']}회)") for n in names], NAMES_ROOM)
        values = {"data_only": wiki_build.DATA_ONLY.format(what="문서 목록"), "section": section, "most": cap,
                  "fence": fence, "titles": listed,
                  "names": NAMES_HEAD.format(fence=fence, names=said) if said else "",
                  "looked": f"{dig.stats['looked']}/{dig.stats['documents']}개"}
        room = wiki_build.MAX_PROMPT - len(OUTLINE.format(**values, digest="")) - len(wiki_build.TOOL_LINE)
        prompts.append(OUTLINE.format(**values, digest=clean(_trim(chunk, room))) + wiki_build.TOOL_LINE)
    return {"prompts": prompts, "docs": dict(dig.docs), "stats": dict(dig.stats), "notices": notices}


# --- parsing a guide draft ---------------------------------------------------------------------------

def _plain(word) -> str:
    return re.sub(r"[\s`*\"'“”()（）\[\]]", "", str(word or "")).casefold()


TYPE_WORDS = {_plain(name): key for key, (name, _) in wiki_guide.TYPES.items()}
TYPE_WORDS.update({key: key for key in wiki_guide.TYPES})
AUDIENCE_WORDS = {_plain(word): key for key, (word, _) in wiki_guide.ENUMS["audience"].items()}
AUDIENCE_WORDS.update({key: key for key in wiki_guide.ENUMS["audience"]})
ROLE_WORDS = {"기준": "authoritative", "기준자료": "authoritative", "authoritative": "authoritative",
              "참고": "background", "참고자료": "background", "background": "background",
              "읽지않음": "ignore", "읽지": "ignore", "무시": "ignore", "ignore": "ignore"}
DRAFT_LABELS = {"유형": "type", "읽는사람": "audience", "독자": "audience", "다룰것": "include",
                "다루지않을것": "exclude", "꼭쓰는말": "terms", "자료역할": "roles"}
LABEL = re.compile(r"[ \t]*(?:[-*•][ \t]+)?(?:\*\*)?([^:：\n]{1,12}?)(?:\*\*)?[ \t]*[:：][ \t]*(.*)")
LIST_MOST = 10


def _word_of(table: dict, value: str):
    """The id a word names: exactly, or by the longest name the value starts with ('업무 규칙집입니다')."""
    word = _plain(re.sub(r"\(.*", "", value))
    if word in table:
        return table[word]
    return next((table[name] for name in sorted(table, key=len, reverse=True) if len(name) >= 2 and word.startswith(name)),
                None)


def _phrase(value: str, cap: int = 40) -> str | None:
    text = fenced(" ".join(wiki.clean(str(value)[:400]).split()), "").strip(" `\"'“”-*•")
    return text if 1 <= len(text) <= cap else None


def _split_list(value: str) -> list[str]:
    return [p for p in re.split(r"[,、;\n]", value) if p.strip()]


def parse_draft(text, sources) -> dict:
    """The reply to the draft prompt -> {fields, dropped, notices}. `fields` holds only what was read and valid:
    type, audience, include, exclude, terms_use [{say, not}], roles {source: role} (only for names in `sources`).
    Tolerant and total: unknown words are dropped, every free-text value goes through `wiki_guide.check`."""
    sources = [s for s in sources if isinstance(s, str)] if isinstance(sources, (list, tuple)) else []
    rows: dict[str, list[str]] = {}
    key = None
    for line in str(text or "")[:100_000].split("\n"):
        line = line.rstrip("\r").replace("**", "")
        found = LABEL.fullmatch(line)
        label = DRAFT_LABELS.get(_plain(found[1])) if found else None
        if label:
            key = label
            rows.setdefault(key, []).append(found[2])
        elif not line.strip():
            continue
        elif key == "roles" or (key in ("include", "exclude", "terms") and not found):
            rows[key].append(re.sub(r"^[ \t]*[-*•][ \t]+", "", line))
        else:  # a label askdb does not know ends the one before
            key = None
    dropped = 0
    raw: dict = {}
    roles: dict = {}
    kind = _word_of(TYPE_WORDS, rows["type"][0]) if rows.get("type") else None
    if rows.get("type") and not kind:
        dropped += 1
    if kind:
        raw["type"] = kind
    audience = _word_of(AUDIENCE_WORDS, rows["audience"][0]) if rows.get("audience") else None
    if rows.get("audience") and not audience:
        dropped += 1
    if audience:
        raw["audience"] = audience
    for field in ("include", "exclude"):
        values = []
        for piece in _split_list("\n".join(rows.get(field, []))):
            word = _phrase(piece)
            if word is None:
                dropped += 1
            elif word not in values and len(values) < LIST_MOST:
                values.append(word)
        if values:
            raw[field] = values
    uses = []
    if rows.get("terms"):
        joined = "\n".join(rows["terms"])
        entries = [e for e in re.split(r"[;\n]", joined) if e.strip()]
        if len(entries) == 1 and "←" not in entries[0] and "<-" not in entries[0]:
            entries = _split_list(entries[0])
        for entry in entries:
            if "←" in entry:
                say, _, others = entry.partition("←")
            elif "<-" in entry:
                say, _, others = entry.partition("<-")
            else:
                say, others = entry, ""
            word = _phrase(say)
            if word is None:
                dropped += 1
                continue
            nots = [w for w in (_phrase(n) for n in re.split(r"[·,、]", others)) if w and w != word][:10]
            if all(u["say"] != word for u in uses) and len(uses) < LIST_MOST:
                uses.append({"say": word, "not": nots})
    if uses:
        raw["terms"] = {"use": uses}
    known = {s.casefold(): s for s in sources}
    for piece in re.split(r"[,;、\n]", "\n".join(rows.get("roles", []))):
        pair = re.fullmatch(r"[ \t]*(?:[-*•][ \t]+)?(.+?)[ \t]*(?:=|:|：|→|->)[ \t]*(.+?)[ \t]*", piece)
        name = known.get(_plain(pair[1])) or known.get(pair[1].strip(" `\"'").casefold()) if pair else None
        role = ROLE_WORDS.get(_plain(pair[2])) if pair else None
        if name and role:
            roles[name] = role
        elif piece.strip():
            dropped += 1
    notices: list[str] = []
    for _ in range(8):  # a value the check refuses is dropped with its field
        try:
            cleaned, notices = wiki_guide.check(raw, partial=True)
            break
        except wiki_guide.GuideError as exc:
            top = exc.field.split(".")[0]
            dropped += 1
            if top not in raw:
                raw, cleaned = {}, {}
                break
            raw.pop(top)
    else:
        cleaned = {}
    fields: dict = {}
    if "type" in raw:
        fields["type"] = cleaned.get("type", raw["type"])
    if "audience" in raw:
        fields["audience"] = cleaned["audience"]
    for field in ("include", "exclude"):
        if raw.get(field) and cleaned.get(field):
            fields[field] = cleaned[field]
    if raw.get("terms") and cleaned.get("terms", {}).get("use"):
        fields["terms_use"] = cleaned["terms"]["use"]
    if roles:
        fields["roles"] = roles
    return {"fields": fields, "dropped": dropped, "notices": notices}


# --- parsing an outline proposal ---------------------------------------------------------------------

OUTLINE_KEYS = {"종류": "kind", "kind": "kind", "형식": "form", "form": "form", "제목": "title", "title": "title",
                "이름": "title", "설명": "about", "about": "about", "자료": "docs", "docs": "docs"}
OUTLINE_FIELD = re.compile(r"[ \t]*(%s)[ \t]*[:：][ \t]*(.*)" % "|".join(OUTLINE_KEYS), re.I)
FORM_WORDS = {_plain(form["name"]): key for key, form in wiki_guide.FORMS.items()}
FORM_WORDS.update({key: key for key in wiki_guide.FORMS})
BAD_TITLE = wiki_guide.BAD_TITLE


def _blocks(text) -> list[dict]:
    blocks: list[dict] = [{}]
    key = None
    for line in str(text or "")[:200_000].split("\n"):
        line = line.rstrip("\r").replace("**", "")
        if line.lstrip().startswith(("```", "~~~")):
            continue
        if re.fullmatch(r"[ \t]*-{3,}[ \t]*", line):
            blocks.append({})
            key = None
            continue
        line = re.sub(r"^[ \t]{0,6}(?:[-*•]|#{1,6}|\d{1,3}[.)])[ \t]+", "", line)
        found = OUTLINE_FIELD.fullmatch(line)
        if found:
            key = OUTLINE_KEYS[found[1].lower()]
            if key in blocks[-1]:
                blocks.append({})
            blocks[-1][key] = [found[2]]
        elif key in ("about", "docs") and line.strip():
            blocks[-1][key].append(line)
    return [{name: " ".join(" ".join(value).split()) for name, value in block.items()} for block in blocks if block]


def forced_form(guide: dict | None, kind: str, form: str | None) -> str:
    """`form` when the guide allows it for this kind, else the first allowed form of the kind, else plain."""
    allowed = wiki_guide.allowed_forms(guide) if guide else list(wiki_guide.FORMS)
    if form in allowed and wiki_guide.FORMS[form]["kind"] in (kind, "any"):
        return form
    return next((f for f in allowed if wiki_guide.FORMS[f]["kind"] == kind), "plain")


def _title(value) -> str | None:
    title = " ".join(wiki.nfc(wiki.clean(str(value or "")[:200])).strip(" `\"'“”").split())
    if not 2 <= len(title) <= 40 or BAD_TITLE & set(title) or not re.search(r"\w", title):
        return None
    return title


def _docs(value: str, docs_by_number: dict) -> list[tuple]:
    seen = []
    for number in re.findall(r"d\s*(\d{1,5})", value or "", re.I):
        key = docs_by_number.get(int(number))
        if key and key not in seen and len(seen) < 10:
            seen.append(tuple(key))
    return seen


def _make(title: str, kind: str, form: str, about: str, docs: list) -> dict:
    hints = [h for h in (" ".join(f"{s}/{p}".split()) for s, p in docs) if len(h) <= 200]
    return {"kind": kind, "form": form, "title": title, "aliases": [], "about": about, "must": False, "hints": hints,
            "page": None, "doc": None, "docs": [{"source": s, "path": p} for s, p in docs]}


def parse_outline(text, docs_by_number: dict, guide: dict | None = None, stats: dict | None = None) -> list[dict]:
    """The reply to the outline prompt -> items (no id), in the given order, at most the guide's page_cap.
    Tolerant and total. An item needs a kind (or a form that implies one) and a clean title; its form is forced
    into the guide's allowed forms for the kind; `docs` come from the d numbers that exist. `stats["dropped"]`
    counts the blocks that were not used."""
    cap = guide["character"]["page_cap"] if guide else 2000
    items: dict[str, dict] = {}
    dropped = 0
    for block in _blocks(text):
        form = FORM_WORDS.get(_plain(block.get("form", "")))
        kind = wiki_build.KINDS.get(block.get("kind", "").strip(" `").lower())
        if kind is None and form and wiki_guide.FORMS[form]["kind"] in KINDS:
            kind = wiki_guide.FORMS[form]["kind"]
        title = _title(block.get("title"))
        if kind not in KINDS or not title:
            dropped += 1
            continue
        about = fenced(" ".join(wiki.clean(block.get("about", "")[:600]).split()), "")[:120].rstrip()
        item = _make(title, kind, forced_form(guide, kind, form), about, _docs(block.get("docs", ""), docs_by_number))
        key = wiki.title_key(title)
        if key in items:
            _join(items[key], item)
            continue
        if len(items) < cap:
            items[key] = item
        else:
            dropped += 1
    if stats is not None:
        stats["dropped"] = stats.get("dropped", 0) + dropped
    return list(items.values())


def _join(into: dict, item: dict) -> None:
    for doc in item["docs"]:
        if doc not in into["docs"] and len(into["docs"]) < 10:
            into["docs"].append(doc)
    for hint in item["hints"]:
        if hint not in into["hints"] and len(into["hints"]) < 10:
            into["hints"].append(hint)
    into["about"] = into["about"] or item["about"]


def merge(lists: list[list[dict]], guide: dict | None) -> list[dict]:
    """The items of several replies as one list: the same `wiki.title_key` is one item (its documents joined),
    the order is the order given, at most page_cap."""
    cap = guide["character"]["page_cap"] if guide else 2000
    found: dict[str, dict] = {}
    for items in lists:
        for item in items:
            key = wiki.title_key(item["title"])
            if key in found:
                _join(found[key], item)
            elif len(found) < cap:
                found[key] = {**item, "docs": list(item["docs"]), "hints": list(item["hints"])}
    return list(found.values())


# --- outlines askdb makes itself ---------------------------------------------------------------------

def _file_title(source: str, path: str, used: set) -> str:
    stem = " ".join(re.sub(r"[/\\:*?\"<>|\n]+", " ", PurePosixPath(path).stem).split()) or PurePosixPath(path).name
    stem = stem[:40].strip()
    for candidate in (stem, f"{stem[:30]} ({source})"[:40]):
        if len(candidate) >= 2 and wiki.title_key(candidate) not in used:
            return candidate
    number = 2
    while True:
        tail = f" {number}"
        candidate = stem[:40 - len(tail)] + tail
        if wiki.title_key(candidate) not in used:
            return candidate
        number += 1


def outline_from_documents(data: dict, guide: dict, sources=None) -> list[dict]:
    """`group_by: document`: one item per in-scope document, no model. Kind topic, the guide's first topic form
    (plain when it has none), `doc` set; at most page_cap."""
    form = forced_form(guide, "topic", None)
    used, items = set(), []
    for (source, path), _ in documents(data, guide, sources):
        if len(items) >= guide["character"]["page_cap"]:
            break
        title = _file_title(source, path, used)
        used.add(wiki.title_key(title))
        item = _make(title, "topic", form, "", [(source, path)])
        item["doc"] = {"source": source, "path": path}
        items.append(item)
    return items


_PAGE = re.compile(r"(terms|rules|topics)/[^/\\\x00-\x1f]{1,200}\.md")


def outline_from_pages(project: Project, guide: dict | None = None) -> list[dict]:
    """The retrofit outline (design §4.7 step 2), no model: one item per page of kind term, rule or topic that is
    not rejected, form by kind (definition, rule, plain; plain when the guide does not allow it), `page` set."""
    default = {"term": "definition", "rule": "rule", "topic": "plain"}
    used, items = set(), []
    pages = [p for p in wiki.pages(project) if p.kind in KINDS and p.status != "rejected"]
    for page in pages:  # titles first: an alias never takes another page's title
        used.add(wiki.title_key(" ".join(re.sub(r"[/\\:*?\"<>|\n]+", " ", page.title).split())[:40]))
    taken: set = set()
    cap = guide["character"]["page_cap"] if guide else 2000
    for page in pages:
        title = " ".join(re.sub(r"[/\\:*?\"<>|\n]+", " ", page.title).split())[:40].strip()
        key = wiki.title_key(title)
        if len(title) < 2 or key in taken or len(items) >= cap:
            continue
        taken.add(key)
        aliases = []
        for alias in page.aliases:
            alias = " ".join(re.sub(r"[/\\:*?\"<>|\n]+", " ", alias).split())[:40].strip()
            if len(alias) >= 2 and wiki.title_key(alias) not in used | taken and len(aliases) < 10:
                aliases.append(alias)
                taken.add(wiki.title_key(alias))
        item = _make(title, page.kind, forced_form(guide, page.kind, default[page.kind]), "", [])
        item["aliases"] = aliases
        item["page"] = page.rel if _PAGE.fullmatch(page.rel) and page.rel.split("/")[0] == wiki.FOLDERS[page.kind] else None
        item.pop("docs")
        items.append(item)
    return items


def candidates(project: Project, data: dict, guide: dict | None, outline: dict | None, names: list | None = None) -> list[dict]:
    """Names of cached notes that match no outline item ('자료에서 나온 이름'): `[{name, kind, count}]`, most
    frequent first, at most 50."""
    known = set()
    for item in (outline or {}).get("items") or []:
        known |= {wiki.title_key(t) for t in [item.get("title"), *(item.get("aliases") or [])] if t}
    rows = names if names is not None else names_of(project, data)
    return [row for row in rows if wiki.title_key(row["name"]) not in known][:CANDIDATES_MOST]


def diff_proposal(outline: dict | None, proposal: dict | None) -> dict:
    """A new proposal against the accepted outline -> {new: [titles of items the outline lacks], gone: [titles of
    outline items the proposal no longer has]}. Titles and aliases both match."""
    def keys(item):
        return {wiki.title_key(t) for t in [item.get("title"), *(item.get("aliases") or [])] if t}
    have = [item for item in (outline or {}).get("items") or [] if isinstance(item, dict)]
    asked = [item for item in (proposal or {}).get("items") or [] if isinstance(item, dict)]
    owned = set().union(*[keys(i) for i in have]) if have else set()
    wanted = set().union(*[keys(i) for i in asked]) if asked else set()
    return {"new": [i["title"] for i in asked if not keys(i) & owned],
            "gone": [i["title"] for i in have if not keys(i) & wanted]}


# --- scale -------------------------------------------------------------------------------------------

def _guided_key(guide: dict, part: dict) -> str:
    return wiki.sha(wiki_build.PROMPT_VERSION + wiki_guide.hashes(guide)["read"] + part["text"])


def _hours(calls: int) -> str:
    seconds = calls * SECONDS_PER_CALL
    return f"약 {max(1, round(seconds / 60))}분" if seconds < 3600 else f"약 {round(seconds / 3600 * 2) / 2:g}시간"


def scale(project: Project, data: dict, guide: dict, sources=None) -> dict:
    """What a large input costs, shown before the outline call: {documents, parts, parts_uncached, chars,
    tokens_approx, planning_calls, large, words, warning}. Parts are counted as the guided build keys them (the
    read hash of the guide); `chars` are those not read yet; tokens are chars/2. `wiki_build.estimate`, when it
    exists, is preferred for the reading calls."""
    scoped = in_scope(project, data, guide, sources)
    parts = [part for key, _ in scoped for part in data["documents"][key]["parts"]]
    waiting = [p for p in parts if not wiki_build.cache_path(project, "notes", _guided_key(guide, p)).is_file()]
    chars = sum(len(p["text"]) for p in waiting)
    calls = len(waiting)
    estimate = getattr(wiki_build, "estimate", None)
    if callable(estimate):
        try:
            found = estimate(project, data, guide, None, sources)
            given = found.get("calls_high") if isinstance(found, dict) else None
            calls = given if type(given) is int and given >= 0 else calls
            shallow = isinstance(found, dict) and (found.get("large") or found.get("depth_chosen") not in (None, "deep"))
        except Exception:  # an estimate that fails never hides the screen
            shallow = False
    else:
        shallow = False
    planning = digest(project, data, guide, None, MOST_PROMPTS, sources=sources).stats["prompts"] or 1
    large = calls > LARGE_CALLS or len(waiting) > LARGE_CALLS or shallow and len(parts) > LARGE_CALLS
    words = (f"읽을 문서 {len(scoped):,}개 · 읽을 부분 {len(parts):,}개 중 새로 읽을 것 {len(waiting):,}개 · "
             f"보낼 글자 약 {chars:,}자(약 {chars // 2:,} 토큰) · 개요 제안 호출 {planning}회")
    warning = f"자료가 많습니다 · 호출 약 {calls:,}회 · {_hours(calls)} · 일부는 얕게 읽습니다" if large else ""
    return {"documents": len(scoped), "parts": len(parts), "parts_uncached": len(waiting), "chars": chars,
            "tokens_approx": chars // 2, "planning_calls": planning, "large": large,
            "words": f"{words}\n{warning}" if warning else words, "warning": warning}


# --- drift -------------------------------------------------------------------------------------------

def guide_folder(project: Project):
    return project.artifacts / "wiki" / "guide"


def _shas(project: Project, data: dict, guide: dict | None) -> dict:
    return {key: data["documents"][key]["sha"] for key, _ in in_scope(project, data, guide)}


def store_basis(project: Project, data: dict, guide: dict) -> dict:
    """At outline accept: the in-scope documents' (source, path, sha) -> artifacts/wiki/guide/basis.json."""
    shas = _shas(project, data, guide)
    basis = {"version": 1, "guide": guide.get("id"), "made_at": dt.date.today().isoformat(),
             "documents": [{"source": s, "path": p, "sha": sha} for (s, p), sha in sorted(shas.items())]}
    wiki.write_json(guide_folder(project) / BASIS_FILE, basis)
    return basis


def load_basis(project: Project) -> dict | None:
    found = wiki.read_json(guide_folder(project) / BASIS_FILE)
    return found if isinstance(found.get("documents"), list) else None


def drift(project: Project, data: dict, guide: dict | None, outline: dict | None = None) -> dict:
    """The documents since the outline was accepted: {basis, new, changed, removed, total, warn, words}. `warn`
    when new + changed are 30% or more of the scope, or 20 or more. Without a stored basis everything is 0 and
    `basis` is False. (Notes outside the outline are a later part.)"""
    basis = load_basis(project)
    coverage = wiki.read_json(guide_folder(project) / "coverage.json") if guide and outline else {}
    matched = (coverage and coverage.get("guide") == guide["version"] and coverage.get("outline") == outline["version"])
    note_count = coverage.get("total", 0)
    unmatched = coverage.get("unmatched", 0)
    over = bool(matched and type(note_count) is int and type(unmatched) is int and
                0 < note_count and note_count * DRIFT_SHARE < unmatched <= note_count)
    if basis is None and over:
        return {"basis": True, "new": 0, "changed": 0, "removed": 0, "total": 0, "warn": True,
                "words": f"읽은 메모 {note_count}개 중 {unmatched}개가 개요에 맞지 않습니다."}
    if basis is None:
        return {"basis": False, "new": 0, "changed": 0, "removed": 0, "total": 0, "warn": False, "words": ""}
    old = {(d.get("source"), d.get("path")): d.get("sha") for d in basis["documents"] if isinstance(d, dict)}
    now = _shas(project, data, guide)
    new = sum(key not in old for key in now)
    changed = sum(key in old and old[key] != sha for key, sha in now.items())
    removed = sum(key not in now for key in old)
    total = len(now)
    warn = bool(new + changed) and (new + changed >= DRIFT_DOCS or new + changed >= DRIFT_SHARE * total)
    parts = [f"{label} {count}개" for label, count in (("새 문서", new), ("바뀐 문서", changed), ("없어진 문서", removed)) if count]
    words = ""
    if parts:
        words = ("자료가 많이 바뀌었습니다 (" if warn else "개요를 확정한 뒤 자료가 바뀌었습니다 (") + " · ".join(parts) + ")"
    if over:
        words = (words + " " if words else "") + f"읽은 메모 {note_count}개 중 {unmatched}개가 개요에 맞지 않습니다."
        warn = True
    return {"basis": True, "new": new, "changed": changed, "removed": removed, "total": total, "warn": warn, "words": words}
