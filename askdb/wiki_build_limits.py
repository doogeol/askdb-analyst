"""위키 만들기의 한계: 한 곳에 모은 목록과 만들기 전 자료 점검.

`LIMITS` 는 위키 만들기가 실제로 쓰는 한계를 모두 적습니다. 값은 코드의 상수에서 읽거나(import), 상수가 없는 곳은
코드를 실제로 돌려 봐서 얻습니다(probe). 숫자를 여기에 옮겨 적지 않으므로 코드가 바뀌면 이 목록도 같이 바뀌고,
tests/test_wiki_build_limits.py 가 두 값이 같은지 확인합니다. `basis`:
  code     코드의 상수나 코드의 동작에서 읽은 값
  measured 합성 자료로 잰 값(MEASURED, docs/wiki-build-limits.md): 실제 문서나 업무 PC에서 잰 것이 아님
  assumed  가정(잰 적 없음)

`check_sources` 는 모델을 쓰지 않고, 만들기 전에 "이 자료에서 무엇이 위키에 들어가지 못하는가"를 알려 줍니다.
`mine` 은 그 결과를 사람 말 몇 줄로 줄입니다. 둘 다 읽기만 하고 아무것도 바꾸지 않습니다.
"""
from __future__ import annotations

import inspect
import os
import re
import time
from pathlib import Path

import duckdb

from . import extract, ingest, isolate, mail, wiki, wiki_batches, wiki_build, wiki_guide, wiki_limits, wiki_outline
from .config import Project
from .db import LOCKED

# --- 잰 값 (합성 자료, 실제 문서 아님) -------------------------------------------------------------------------
# scripts: measure.py (local measurement harness). 바뀐 뒤에는 docs/wiki-build-limits.md 와 같이 고칩니다.
MEASURED: dict = {
    "date": "2026-12-17", "machine": "Apple M5 Max, 메모리 69 GB, macOS, Python 3.12", "synthetic": True,
    # 문서 수, 부분 수, 부분 하나의 글자(약), gather(초), gather 때 늘어난 메모리(MB), 계획 plan(초, 노트 보관이 다 있을 때),
    # 추정 estimate(초), 자료 점검(초). 부분 3,000자 줄은 부분 하나가 큰 경우, 나머지는 600자 안팎.
    "scales": [
        {"docs": 2_000, "parts": 19_950, "chars": 630, "gather_s": 0.15, "memory_mb": 84, "plan_s": 0.19, "estimate_s": 0.16, "check_s": 0.06},
        {"docs": 10_000, "parts": 30_000, "chars": 3_000, "gather_s": 0.59, "memory_mb": 281, "plan_s": 0.81, "estimate_s": 1.15, "check_s": 0.82},
        {"docs": 20_000, "parts": 200_000, "chars": 700, "gather_s": 1.13, "memory_mb": 485, "plan_s": 2.83, "estimate_s": 1.58, "check_s": 0.41},
        {"docs": 50_000, "parts": 499_950, "chars": 630, "gather_s": 2.65, "memory_mb": 1_140, "plan_s": 3.71, "estimate_s": 3.94, "check_s": 1.11},
    ],
    "kb_per_part": "2.3", "kb_per_part_big": "9.5", "peak_mb": 1_585, "cold_plan_s": 24.4, "cold_plan_parts": 499_950,
    "cache_listing_s": {"20000": 0.011, "250000": 0.153}, "cache_kb_per_1000": 245, "digest_chars": 21_588, "digest_s": 3.4,
}

GROUPS = ("sync", "read", "notes", "write", "pages", "cost", "guide", "change", "trust", "run")
GROUP_WORDS = {
    "sync": "동기화가 담는 것 (위키가 읽기 전의 한계)",
    "read": "읽기: 문서를 부분으로 나누기",
    "notes": "노트: 한 부분에서 뽑는 것",
    "write": "쓰기와 점검: 노트를 페이지로",
    "pages": "위키의 크기",
    "cost": "호출·시간·재시도",
    "guide": "가이드와 개요",
    "change": "자료가 바뀌거나 지워지면",
    "trust": "근거와 믿을 수 있는 정도",
    "run": "동시에 하는 일",
}
BASES = ("code", "measured", "assumed")


# --- values from the code ----------------------------------------------------------------------------------------

def _source_ints(obj, pattern: str) -> list[int] | None:
    """The numbers of the first match of `pattern` in the source of `obj` (a module, class or function), for a limit
    that the code holds as a literal in a handler and not as a constant. None when the code no longer says it."""
    try:
        found = re.search(pattern, inspect.getsource(obj))
    except (OSError, TypeError):
        return None
    return [int(number.replace("_", "")) for number in re.findall(r"\d[\d_]*", " ".join(found.groups() or found[0:1]))] if found else None


def _largest(accepts, low: int, high: int) -> int | None:
    """The largest n in [low, high] that `accepts` takes (accepts is true up to a point, then false), or None."""
    if not accepts(low):
        return None
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if accepts(middle) else (low, middle - 1)
    return low


def _smallest(accepts, low: int, high: int) -> int | None:
    if not accepts(high):
        return None
    while low < high:
        middle = (low + high) // 2
        low, high = (low, middle) if accepts(middle) else (middle + 1, high)
    return low


def _notes_reply(items: list[tuple[str, str, str]], summary: str = "") -> str:
    blocks = [f"요약: {summary}"] if summary else []
    blocks += [f"종류: 용어\n이름: {name}\n내용: {text}\n근거: {quote}" for name, text, quote in items]
    return "\n---\n".join(blocks)


def _probe_items() -> int:
    return len(wiki_build.parse_notes(_notes_reply([(f"이름{i:03}", "내용입니다", "") for i in range(60)]))["items"])


def _probe_name_range() -> tuple[int | None, int | None]:
    def accepts(length: int) -> bool:
        return bool(wiki_build.parse_notes(_notes_reply([("가" * length, "내용입니다", "")]))["items"])

    low = next((n for n in range(1, 60) if accepts(n)), None)
    return low, _largest(accepts, low, 80) if low else None


def _probe_text() -> int:
    return len(wiki_build.parse_notes(_notes_reply([("이름이다", "가" * 5000, "")]))["items"][0]["text"])


def _probe_quote() -> int:
    return len(wiki_build.parse_notes(_notes_reply([("이름이다", "내용", "가" * 5000)]))["items"][0]["quote"])


def _probe_summary() -> int:
    return len(wiki_build.parse_notes(_notes_reply([], "가" * 5000))["summary"])


def _probe_cite() -> int | None:
    part = {"start": 1, "end": 9, "lines": [(1, "abcdefghij klmno")]}
    return _smallest(lambda n: bool(wiki_build.cite("abcdefghij"[:n], part)[2]), 1, 10)


def _probe_body() -> int | None:
    return _largest(lambda n: bool(wiki_build.accepted("가" * (n - 3) + "[1]", 1)), 4, 6000)


def _probe_part_size(asked: int) -> int:
    class Stub:
        def load(self):
            return {"wiki": {"part_chars": asked}}

    return wiki_build.part_size(Stub())


def _probe_pause() -> float:
    saved = os.environ.pop("ASKDB_WIKI_PAUSE", None)
    try:
        return wiki_build.Calls(None, Path("."), None, None, None).pause
    finally:
        if saved is not None:
            os.environ["ASKDB_WIKI_PAUSE"] = saved


def _guide_accepts(**fields) -> bool:
    raw = {"type": "rules", "subject": "이 위키는 업무 규칙을 모은 것입니다"}
    for name, value in fields.items():
        if name == "character":
            raw["character"] = value
        else:
            raw[name] = value
    try:
        wiki_guide.check(raw)
    except wiki_guide.GuideError:
        return False
    return True


def _guide_subject(length: int) -> bool:
    return _guide_accepts(subject="가" * length)


def _guide_cap(field: str, high: int = 400) -> int | None:
    makers = {"include": lambda n: [f"주제{i}" for i in range(n)], "exclude": lambda n: [f"제외{i}" for i in range(n)]}
    return _largest(lambda n: _guide_accepts(**{field: makers[field](n)}), 1, high)


def _guide_use() -> int | None:
    return _largest(lambda n: _guide_accepts(terms={"use": [{"say": f"말{i}", "not": []} for i in range(n)]}), 1, 400)


def _guide_forbid() -> int | None:
    return _largest(lambda n: _guide_accepts(terms={"forbid": [f"금지{i}" for i in range(n)]}), 1, 400)


def _guide_sources() -> int | None:
    return _largest(lambda n: _guide_accepts(sources={f"자료{i}": {"role": "background"} for i in range(n)}), 1, 400)


def _guide_page_cap() -> int | None:
    return _largest(lambda n: _guide_accepts(character={"page_cap": n}), 1, 5000)


def _guide_quote() -> int | None:
    return _largest(lambda n: _guide_accepts(character={"quote_chars": n}), 0, 2000)


# --- the list ----------------------------------------------------------------------------------------------------

def _entry(ident: str, group: str, what: str, number, over: str, avoid: str, basis: str = "code", *, unit: str = "",
           text: str | None = None) -> dict:
    """One limit. `number`: the value from the code (int or float; None when it is a sentence), shown with `unit`;
    `text` is the value when it is not one number (a list, a range, "없음")."""
    if text is not None:
        value = text
    elif number is None:
        value = "확인할 수 없음"
    else:
        if isinstance(number, float) and number.is_integer():
            number = int(number)
        value = f"{number:,}{unit}" if isinstance(number, int) else f"{number}{unit}"
    return {"id": ident, "group": group, "what": what, "value": value, "number": number, "over": over,
            "avoid": avoid, "basis": basis}


def _compose() -> list[dict]:
    entries: list[dict] = []
    add = lambda *args, **kwargs: entries.append(_entry(*args, **kwargs))  # noqa: E731
    deep = wiki_build.DEPTH_PARTS["deep"]
    low_name, high_name = _probe_name_range()
    from . import web_wiki
    minutes, calls, chosen = web_wiki.MINUTES_RANGE, [web_wiki.MOST_CALLS], [web_wiki.MOST_SOURCES]
    single = _source_ints(wiki_build.write_bodies, r"len\(s\[\"notes\"\]\) > (\d+)")
    tries = _source_ints(wiki_build.Calls.call, r"for attempt in \(([\d, ]+)\)")
    workers = inspect.signature(wiki_build.estimate).parameters["workers"].default

    # --- sync -----------------------------------------------------------------------------------------------
    code_ext = sorted(ingest.TEXT_EXT - set(wiki_build.EXTENSIONS))
    add("sync.extensions", "sync", "위키가 읽는 문서 형식", len(wiki_build.EXTENSIONS),
        "다른 형식은 동기화가 담았더라도(코드·설정·로그·메일) 위키는 읽지 않습니다. 목록에 그 파일이 '읽지 않음'으로 나옵니다.",
        "읽어야 할 내용을 위 형식(글, 웹 문서, 워드, 파워포인트, PDF, 한글)으로 바꾸어 두세요.",
        text=f"{len(wiki_build.EXTENSIONS)}가지: " + " ".join(wiki_build.EXTENSIONS))
    add("sync.code_ext", "sync", "동기화는 담지만 위키는 읽지 않는 글 형식(코드·설정·로그 등)", len(code_ext),
        "그 파일의 내용은 위키 노트가 되지 않습니다. 검색과 질문에는 쓰입니다.",
        "위키에 넣을 설명은 문서(.md, .docx 등)로 따로 적으세요.", unit="가지")
    add("sync.text_bytes", "sync", "글·코드 파일 하나의 크기", ingest.MAX_TEXT,
        "그보다 큰 글 파일은 동기화가 건너뜁니다('지원하지 않는 형식 또는 크기'). 워드·파워포인트는 글자를 이 길이까지만 담습니다.",
        "큰 문서는 나누어 저장하세요.", unit="바이트(워드·파워포인트는 글자 수)")
    add("sync.office_bytes", "sync", "워드·파워포인트·PDF·한글 파일 하나의 크기", ingest.MAX_OFFICE,
        "그보다 큰 파일은 건너뜁니다. 건너뛴 파일은 표 `agents.skipped` 에 이유와 함께 남습니다.",
        "파일을 나누거나 쪽 수를 줄이세요.", unit="바이트")
    add("sync.pdf_chars", "sync", "PDF·한글 한 문서에서 담는 글자", extract.MAX_CHARS,
        "그 뒤는 담지 않고 '본문 잘림'으로 표시됩니다.", "긴 문서는 나누세요.", unit="자")
    add("sync.pdf_pages", "sync", "PDF 한 문서에서 읽는 쪽", extract.MAX_PAGES,
        "그 뒤 쪽은 읽지 않습니다.", "쪽을 나누어 저장하세요.", unit="쪽")
    add("sync.file_seconds", "sync", "파일 하나를 읽는 시간", extract.TIMEOUT,
        "시간이 지나면 그 파일은 건너뛰고 이유가 남습니다.", "파일을 나누세요.", unit="초")
    add("sync.chunk", "sync", "동기화가 문서를 자르는 크기(검색 조각)", ingest.CHUNK_CHARS,
        f"{ingest.CHUNK_LINES}줄 또는 이 글자 수마다 조각이 나뉩니다. 위키는 이 조각을 이어 붙여 다시 부분으로 나눕니다.",
        "해당 없음(자동).", unit="자")
    add("sync.mail_chars", "sync", "메일 한 통에서 담는 글자", mail.MAX_CHARS,
        "메일은 위키가 읽는 형식이 아니라서 이 한계 전에 이미 위키 밖입니다. 첨부는 이름만 담습니다.",
        "메일 내용은 문서로 옮겨 적으세요.", unit="자")
    add("sync.hidden", "sync", "글자가 없는 문서(스캔한 PDF, 그림만 있는 파일)", None,
        "글자를 읽지 못하면 조각이 0개라서 위키에는 문서 자체가 없습니다. 그림 속 글자(OCR)는 위키가 읽지 않습니다.",
        "글자가 있는 PDF로 다시 저장하거나 내용을 문서로 옮기세요.", text="읽을 수 없음")
    add("sync.office_parts", "sync", "워드·파워포인트에서 읽는 곳", None,
        "워드는 본문(표 안의 글 포함), 파워포인트는 슬라이드만 읽습니다. 머리글·바닥글·각주·메모·발표자 노트·변경 내역의 지운 글·"
        "차트·그림·삽입한 개체는 읽지 않습니다. 표는 칸 구분 없이 줄로 풀려 읽힙니다.",
        "꼭 필요한 내용은 본문에 적으세요.", text="본문·슬라이드만")
    add("sync.secrets", "sync", "비밀번호·키처럼 보이는 값", None,
        "동기화가 [REDACTED] 로 바꾸어 담습니다. 위키는 그 값을 읽을 수 없고, 해당 줄은 '일부만 읽음'으로 나옵니다.",
        "비밀번호는 문서에 적지 마세요.", text="가려서 담음")
    add("sync.sources_chosen", "sync", "한 번에 고를 수 있는 자료 수", chosen[0] if chosen else None,
        "더 고르면 시작이 거절됩니다.", "자료를 나누어 만드세요.", unit="개")

    # --- read -----------------------------------------------------------------------------------------------
    add("read.part_chars", "read", "한 부분의 크기(기본)", wiki_build.PART_CHARS,
        "모델에는 한 번에 한 부분만 보냅니다. 부분보다 긴 줄은 이 길이에서 잘립니다.",
        "한 줄이 아주 긴 문서(표를 한 줄로 쓴 글)는 줄을 나누세요.", unit="자")
    add("read.part_chars_min", "read", "한 부분 크기를 바꿀 때 가장 작은 값", _probe_part_size(0),
        "프로젝트 설정(wiki.part_chars)이 이보다 작으면 이 값으로 읽습니다.", "해당 없음.", unit="자")
    add("read.part_chars_max", "read", "한 부분 크기를 바꿀 때 가장 큰 값", _probe_part_size(10 ** 9),
        "설정이 이보다 크면 이 값으로 읽습니다. 크기를 바꾸면 노트 키가 달라져 이미 만든 노트는 쓰이지 않습니다.",
        "크기를 바꾸기 전에 호출이 다시 드는 것을 확인하세요.", unit="자")
    add("read.parts_normal", "read", "문서 하나에서 읽는 부분(깊이 보통, 가이드 없음)", wiki_build.MAX_PARTS,
        "앞의 이만큼만 읽고 나머지는 읽지 않습니다. 개요 페이지에 '앞부분만 읽음 (몇 행까지)'이 남습니다.",
        "긴 문서는 나누거나, 가이드에서 깊이를 '깊게'로 하세요.", unit="부분")
    add("read.parts_light", "read", "문서 하나에서 읽는 부분(깊이 얕게)", wiki_build.LIGHT_PARTS,
        "앞의 이만큼만 읽습니다.", "더 읽으려면 깊이를 올리세요.", unit="부분")
    add("read.parts_deep", "read", "문서 하나에서 읽는 부분(깊이 깊게)", deep,
        "그보다 긴 문서는 앞의 이만큼만 읽습니다. 한 부분 4,000자면 약 80만 자입니다.",
        "아주 긴 문서는 장별로 나누세요.", unit="부분")
    add("read.depth_auto", "read", "깊이 '자동'이 고르는 기준(호출 수)", wiki_build.AUTO_CALLS,
        "가장 깊은 깊이의 호출 상한 추정이 이 값 이하면 그 깊이를 쓰고, 넘으면 한 단계씩 얕게 읽습니다(마지막은 얕게).",
        "범위를 좁히거나 깊이를 직접 정하세요.", unit="회")
    add("read.lens", "read", "가이드의 '관련 부분만 읽기'", None,
        "다룰 주제·개요 제목·주제 단어가 들어 있지 않은 부분은 읽지 않습니다. 개요 페이지에 '가이드와 관련이 없어 읽지 않음'이 남습니다.",
        "빠지면 안 되는 문서는 개요의 문서 위치에 적거나 '모두 읽기'를 고르세요.", text="관련 부분만(기본)")
    add("read.prompt", "read", "모델에 보내는 요청 하나의 크기", wiki_build.MAX_PROMPT,
        "넘는 요청은 보내지 않고 그 항목은 실패로 셉니다.",
        "가이드를 짧게 두고 부분 크기를 줄이세요.", unit="자")
    add("read.titles", "read", "읽을 때 모델에 알려 주는 기존 문서 이름 수", wiki_build.MAX_TITLES,
        "그 부분과 글자가 겹치는 이름부터 이만큼만 알려 줍니다. 나머지 이름은 모델이 모르므로 같은 개념이 다른 이름으로 노트가 될 수 있습니다.",
        "페이지 이름을 일관되게 두고, 가이드의 개요에 이름을 정해 두세요.", unit="개")
    add("read.line_control", "read", "문서의 제어 문자", None,
        "읽기 전에 지웁니다(보이지 않는 문자는 위키에 남지 않습니다).", "해당 없음.", text="지움")

    # --- notes ----------------------------------------------------------------------------------------------
    add("notes.items", "notes", "한 부분에서 받는 노트(항목)", _probe_items(),
        "넘는 항목은 버립니다. 프롬프트가 '최대 8개, 주제는 최대 2개'를 요청하지만 코드가 지키게 하는 것은 항목 합계뿐입니다.",
        "항목이 많은 부분은 부분 크기를 줄여 더 잘게 읽으세요.", unit="개")
    add("notes.name", "notes", "항목 이름의 길이", None,
        "이 길이 밖이거나 / \\ : * ? \" < > | 가 든 이름의 항목은 버립니다.",
        "짧은 명사구로 쓰이게 가이드의 이름 짓는 방식을 고르세요.",
        text=f"{low_name}~{high_name}자" if low_name else None)
    add("notes.text", "notes", "항목 내용의 길이", _probe_text(), "넘는 글은 잘립니다(1~4문장을 요청).",
        "해당 없음.", unit="자")
    add("notes.quote", "notes", "항목 근거 문장의 길이", _probe_quote(), "넘는 글은 잘립니다.", "해당 없음.", unit="자")
    add("notes.summary", "notes", "부분 요약의 길이", _probe_summary(), "넘는 글은 잘립니다.", "해당 없음.", unit="자")
    add("notes.reply", "notes", "모델 답에서 읽는 길이", (_source_ints(wiki_build.parse_notes, r"\[:([\d_]+)\]") or [None])[0],
        "그 뒤의 글은 읽지 않습니다. 멈추지 않는 답이 메모리를 채우는 것을 막는 상한입니다.", "해당 없음.", unit="자")
    add("notes.cite", "notes", "근거 문장을 원문에서 찾는 최소 길이(공백 제외)", _probe_cite(),
        "더 짧은 근거는 원문 위치를 찾지 못해 부분 전체의 줄 범위가 근거가 되고 인용문은 비웁니다('근거 문장 미확인').",
        "해당 없음.", unit="자")
    add("notes.cache", "notes", "노트 보관(캐시)", None,
        "부분의 글(과 가이드의 읽기 설정)이 같으면 같은 노트를 다시 쓰고 모델을 부르지 않습니다. 글이 한 글자라도 바뀌면 그 부분만 다시 읽습니다. "
        "보관 파일은 자동으로 지워지지 않습니다.", "해당 없음.", text="부분 글의 해시로 보관")

    # --- write ----------------------------------------------------------------------------------------------
    add("write.body", "write", "모델이 쓴 본문의 길이(가이드 없음)", _probe_body(),
        "넘거나 [번호] 인용이 없거나 받은 노트 수보다 큰 번호가 있으면 받지 않고 노트를 그대로 나열합니다.",
        "해당 없음.", unit="자")
    for length, chars in wiki_guide.LENGTH_CHARS.items():
        add(f"write.length_{length}", "write", f"가이드 분량 '{wiki_guide.ENUMS['length'][length][0]}'의 본문 길이",
            chars, "넘는 본문은 받지 않고 노트를 나열합니다.", "분량을 늘리거나 노트가 많은 항목을 나누세요.", unit="자")
    add("write.notes_room", "write", "한 페이지를 쓸 때 모델에 보여 주는 노트의 양", wiki_build.PART_CHARS,
        "가이드가 없을 때는 부분 크기만큼, 가이드가 있으면 요청 한도에서 가이드 글을 뺀 만큼입니다. 넘는 노트는 모델에게 보이지 않아 본문에 쓰이지 않습니다.",
        "한 이름에 노트가 아주 많으면 이름을 나누세요.", unit="자(기본 부분 크기)")
    add("write.min_notes", "write", "본문을 쓰는 페이지의 최소 노트 수", single[0] + 1 if single else None,
        "노트가 하나인 페이지는 모델이 쓰지 않고 노트 그대로 올립니다(검증 호출도 없음).", "해당 없음.", unit="개")
    add("write.rewrite", "write", "가이드 점검에서 다시 쓰는 횟수", None,
        "가이드에 맞지 않다고 점검이 지적한 본문을 한 번만 고쳐 쓰고 한 번 더 점검합니다(깊이 보통·깊게). 그래도 맞지 않으면 표시를 달고 그대로 둡니다.",
        "가이드 규칙을 줄이세요.", text="1번")
    add("write.cites", "write", "인용 번호", None, "[1]처럼 1~4자리 번호만 인용으로 칩니다.", "해당 없음.", text="1~9999")

    # --- pages ----------------------------------------------------------------------------------------------
    add("pages.max", "pages", "목록 한 화면의 문서 수", wiki.PAGE_SIZE,
        "더 많으면 목록을 나눠 표시합니다. 검색은 전체 문서를 대상으로 합니다.",
        "목록에서 다음을 눌러 나머지 문서를 확인하세요.", unit="개")
    add("pages.page_cap", "pages", "가이드의 페이지 수 상한", _guide_page_cap(),
        "가이드에서 정한 수를 넘는 새 이름은 만들지 않고 결과에 '한도 때문에 못 만든 수'로 남습니다(큰 것부터 만듭니다).",
        "상한을 올리거나 범위를 좁히세요.", unit="개")
    add("pages.folder_depth", "pages", "사람이 만든 폴더의 깊이", wiki.MAX_DEPTH,
        "더 깊은 폴더의 페이지는 목록에 나오지 않습니다.", "폴더를 얕게 두세요.", unit="단계")
    add("pages.front", "pages", "페이지 머리 정보(front matter)의 크기", wiki.MAX_FRONT,
        "넘으면 근거 목록을 줄여 담습니다.", "한 페이지가 인용하는 근거를 줄이세요.", unit="바이트")
    add("pages.file_name", "pages", "페이지 파일 이름의 길이", len(wiki.file_name("가" * 200)),
        "이름이 잘리고 같으면 -2, -3 을 붙입니다.", "해당 없음.", unit="자")
    add("pages.owner", "pages", "담당자 이름의 길이", wiki.MAX_OWNER, "넘으면 저장하지 않습니다.", "해당 없음.", unit="자")
    add("pages.note_ceiling", "pages", "노트(페이지) 하나의 파일 크기", wiki_limits.CEILING,
        "넘으면 저장을 거절합니다. 말없이 자르지 않습니다.", "노트를 나누세요.", unit="바이트")
    add("pages.note_limit_min", "pages", "내가 정하는 노트 길이 제한의 최솟값", wiki_limits.MIN_LIMIT,
        "설정 › 위키에서 '제한 없음'이 기본입니다. 정한 제한을 넘는 글은 저장하지 않습니다.", "해당 없음.", unit="자")
    add("pages.list_head", "pages", "목록이 페이지에서 읽는 앞부분", wiki_limits.LIST_HEAD,
        "목록(제목·종류·상태)은 앞부분만 읽습니다. 본문 전체는 열 때·저장할 때·검색할 때 읽습니다.", "해당 없음.", unit="바이트")
    add("pages.title_name", "pages", "같은 이름으로 치는 규칙", None,
        "공백·대소문자·한글 조합 차이는 같은 이름입니다(같은 페이지에 모음). 비슷한 이름('로그인'과 '로그인 방법')은 합치지 않아 두 페이지가 됩니다.",
        "가이드 개요의 '다른 이름'에 같은 말들을 적으세요.", text="공백·대소문자만 무시")

    # --- cost -----------------------------------------------------------------------------------------------
    add("cost.minutes", "cost", "시간 제한(요청에 줄 때)", None,
        f"기본은 제한이 없습니다. 정하면 {minutes[0]}~{minutes[1]}분 사이이고, 그 시간이 지나면 거기서 멈추고 지금까지 만든 것을 저장합니다."
        if minutes else "기본은 제한이 없습니다.", "오래 걸리는 작업은 나누어서 만드세요.", text="없음(기본)")
    add("cost.calls_auto", "cost", "가이드로 만들 때 호출 한도의 여유", wiki_build.BUDGET_MARGIN,
        "상한 추정(호출 수)에 이 비율을 곱한 값이 호출 한도가 됩니다. 한도에 닿으면 거기서 멈추고 읽은 만큼 저장합니다.",
        "화면의 추정을 보고 범위를 좁히세요.", unit="배")
    add("cost.calls_api", "cost", "호출 한도를 직접 줄 때의 최댓값", calls[0] if calls else None,
        "넘게 주면 요청이 거절됩니다. 0이면 모델을 쓰지 않고 있는 노트로만 페이지를 만듭니다.", "해당 없음.", unit="회")
    add("cost.large_calls", "cost", "'자료가 많습니다' 경고가 나오는 호출 수", wiki_build.LARGE_CALLS,
        "넘으면 만들기 전에 범위 좁히기·나눠서 만들기·자동 깊이를 권합니다. 막지는 않습니다.", "해당 없음.", unit="회")
    add("cost.large_minutes", "cost", "'자료가 많습니다' 경고가 나오는 시간", wiki_build.LARGE_MINUTES,
        "넘으면 같은 경고가 나옵니다.", "해당 없음.", unit="분")
    add("cost.seconds_default", "cost", "호출 한 번의 시간(기록이 없을 때 가정)", wiki_build.DEFAULT_SECONDS,
        "이 가정으로 시간을 추정합니다. 이 연결로 3번 이상 부른 기록이 있으면 그 평균을 씁니다.", "해당 없음.", "assumed", unit="초")
    add("cost.workers", "cost", "동시에 보내는 호출", workers,
        "호출은 하나씩 차례로 보냅니다. 시간 추정은 '호출 수 × 호출 시간'이고 병렬로 줄지 않습니다.", "해당 없음.", unit="개")
    add("cost.pause", "cost", "호출 사이에 쉬는 시간", _probe_pause(), "호출마다 이만큼 쉽니다(환경 변수 ASKDB_WIKI_PAUSE 로 바뀜).",
        "해당 없음.", unit="초")
    add("cost.tries", "cost", "한 호출의 시도 횟수", len(tries) if tries else None,
        f"실패하면 {wiki_build.RETRY_WAIT}초 쉬고 한 번 더 부릅니다. 그래도 실패하면 그 항목은 건너뜁니다.", "해당 없음.", unit="번")
    add("cost.failures", "cost", "연속으로 실패하면 멈추는 항목 수", wiki_build.FAILURES,
        "이만큼 연속 실패하면 만들기를 멈추고 지금까지 만든 것을 저장합니다.", "연결 상태를 확인한 뒤 다시 시작하세요.", unit="개")
    add("cost.listed", "cost", "결과·추정에 적는 문서 수", wiki_build.LISTED_ROWS,
        "그 뒤는 개수만 적고 이름은 적지 않습니다.", "해당 없음.", unit="개")
    add("cost.batch_ceiling", "cost", "나눠서 만들 때 묶음 하나의 호출 수(위쪽 추정)", None,
        "만들 호출 수의 위쪽 추정이 이 값을 넘으면 문서를 묶음으로 나눕니다(개요의 항목끼리, 개요가 없으면 자료·폴더 순서로). "
        "문서 하나가 혼자 넘으면 그 문서가 따로 한 묶음이 되고 '크다'고 표시됩니다.",
        "고른 묶음만 만들 수 있습니다. 한 번 만든 부분은 다시 읽지 않습니다.", text=f"{wiki_build.AUTO_CALLS:,}회")
    add("cost.batch_match", "cost", "개요 항목에 문서를 붙이는 글자 찾기의 양", None,
        "자료가 많아 '이름이 글에 있는지' 찾는 횟수(이름 수 × 부분 수)가 이 값을 넘으면 찾지 않고, 개요가 지정한 문서만 그 항목의 묶음에 넣습니다. "
        "나머지 문서는 자료·폴더별 묶음으로 따라옵니다.", "개요 항목마다 읽을 문서를 지정하세요.",
        text=f"{wiki_batches.MATCH_BUDGET:,}번")
    add("notes.index", "notes", "노트 요약 파일을 만드는 기준", None,
        "노트 보관이 이 개수 이상이면 위키 화면이 파일 하나(`notes-index.json`)에서 노트의 이름·종류·근거를 읽습니다. 요약이 없으면 보관 파일을 하나씩 읽어 처음 한 번 오래 걸립니다.",
        "만들기가 끝나면 요약을 새로 만듭니다.", text=f"노트 {wiki_build.INDEX_FROM:,}개부터")
    add("run.cache_clean", "run", "캐시 정리", None,
        "쓰이지 않는 보관 파일(지금 부분·페이지의 키가 가리키지 않는 것)만 지웁니다. 위키 페이지는 건드리지 않습니다. 만드는 중에는 정리하지 않습니다.",
        "가이드를 바꾸어 다시 만든 뒤 정리하면 이전 설정의 노트가 지워집니다.", text="쓰이지 않는 것만")
    if MEASURED:
        big, mid, row = MEASURED["scales"][-1], MEASURED["scales"][1], MEASURED["scales"][2]
        add("measured.memory", "cost", "읽을 문서를 메모리에 올리는 양(합성 자료로 잼)", None,
            f"부분({big['chars']:,}자 안팎) 하나당 약 {MEASURED['kb_per_part']} KB, 부분({mid['chars']:,}자)은 약 {MEASURED['kb_per_part_big']} KB가 듭니다. "
            f"부분이 {big['parts']:,}개(문서 {big['docs']:,}개)일 때 {big['memory_mb']:,} MB가 늘었고 추정까지 마쳤을 때 가장 높아 {MEASURED['peak_mb']:,} MB였습니다. "
            f"글자가 많으면 글자 수의 2배쯤이 들어(한글) 3,000자 부분 20만 개는 2 GB를 넘을 수 있습니다. 메모리가 부족하면 이 PC의 다른 일이 느려지거나 앱이 멈출 수 있습니다.",
            "자료를 나누어(범위 좁히기·나눠서 만들기) 만드세요.", "measured",
            text=f"부분 1개당 약 {MEASURED['kb_per_part']} KB({big['chars']:,}자)")
        add("measured.plan", "cost", "위키 화면이 '무엇을 할지' 계산하는 시간(합성 자료로 잼)", None,
            f"노트 보관이 다 있을 때 부분 {row['parts']:,}개에서 {row['plan_s']}초, {big['parts']:,}개(노트 절반)에서 {big['plan_s']}초가 걸렸습니다(문서 읽기 {row['gather_s']}초·{big['gather_s']}초는 따로). "
            f"노트 요약 파일이 아직 없을 때는 보관 파일을 하나씩 읽어 부분 {MEASURED['cold_plan_parts']:,}개에서 {MEASURED['cold_plan_s']}초까지 걸렸고, 그 뒤로는 위 시간입니다.",
            "자료를 나누거나 화면을 자주 열지 마세요. 5초를 넘으면 화면이 늦게 열린다고 느낍니다.", "measured",
            text=f"{row['parts']:,}부분에서 {row['plan_s']}초")
        add("measured.estimate", "cost", "가이드 추정이 걸리는 시간(합성 자료로 잼)", None,
            f"부분 {big['parts']:,}개에서 {big['estimate_s']}초, {row['parts']:,}개에서 {row['estimate_s']}초입니다(나눠서 만들 묶음 계산 포함).", "해당 없음.", "measured",
            text=f"{big['parts']:,}부분에서 {big['estimate_s']}초")
        add("measured.check", "cost", "자료 점검이 걸리는 시간(합성 자료로 잼)", None,
            f"파일 {big['docs']:,}개에서 {big['check_s']}초입니다. 모델은 쓰지 않습니다.", "해당 없음.", "measured",
            text=f"파일 {big['docs']:,}개에서 {big['check_s']}초")
        add("measured.cache", "cost", "노트 보관 폴더를 읽는 시간(합성 자료로 잼)", None,
            f"보관 파일 25만 개의 목록을 읽는 데 {MEASURED['cache_listing_s']['250000']}초가 걸렸습니다. 폴더를 나누지 않아도 충분합니다. "
            "보관 파일은 자동으로 지워지지 않고, '캐시 정리'로 쓰이지 않는 것만 지웁니다.", "해당 없음.",
            "measured", text=f"25만 개에 {MEASURED['cache_listing_s']['250000']}초")
        add("measured.cache_size", "cost", "노트 보관의 크기(합성 자료로 잼)", None,
            f"항목이 하나인 작은 노트로 노트 1,000개에 약 {MEASURED['cache_kb_per_1000']} KB입니다. 실제 노트는 항목이 여럿이라 더 크고, 파일마다 디스크에서 보통 4 KB 이상을 차지합니다. "
            "화면의 캐시 크기는 실제 값입니다.", "'캐시 정리'로 쓰이지 않는 것을 지우세요.", "measured",
            text=f"노트 1,000개에 약 {MEASURED['cache_kb_per_1000']} KB(작은 노트)")
        add("measured.outline_input", "guide", "개요 제안이 모델에 보내는 글의 양(합성 자료로 잼)", None,
            f"문서 {big['docs']:,}개에서도 문서 90개의 제목·첫 부분 {MEASURED['digest_chars']:,}자 안팎입니다(세 번에 나눔). 전체 글은 보내지 않습니다. 이 글을 만드는 데 {MEASURED['digest_s']}초가 걸렸습니다.",
            "해당 없음.", "measured", text=f"{MEASURED['digest_chars']:,}자 안팎(문서 수와 상관없음)")

    # --- guide ----------------------------------------------------------------------------------------------
    add("guide.file", "guide", "가이드 파일의 크기", wiki_guide.MAX_FILE, "넘으면 가져오기·저장을 거절합니다.", "해당 없음.", unit="바이트")
    add("guide.versions", "guide", "보관하는 이전 가이드", wiki_guide.KEEP, "그 이전 것은 지웁니다.", "필요한 것은 내려받아 두세요.", unit="개")
    add("guide.subject", "guide", "주제 한 문장의 길이", _largest(_guide_subject, 10, 400), "넘으면 저장을 거절합니다.", "줄여 적으세요.", unit="자(10자부터)")
    add("guide.include", "guide", "다룰 주제 수", _guide_cap("include"), "넘으면 저장을 거절합니다.", "묶어서 적으세요.", unit="개")
    add("guide.exclude", "guide", "다루지 않을 주제 수", _guide_cap("exclude"), "넘으면 저장을 거절합니다.", "묶어서 적으세요.", unit="개")
    add("guide.terms_use", "guide", "쓸 말(용어) 수", _guide_use(), "넘으면 저장을 거절합니다.", "핵심 용어만 두세요.", unit="개")
    add("guide.terms_forbid", "guide", "쓰지 않을 말 수", _guide_forbid(), "넘으면 저장을 거절합니다.", "핵심만 두세요.", unit="개")
    add("guide.sources", "guide", "자료별 역할을 정하는 자료 수", _guide_sources(), "넘으면 저장을 거절합니다.", "자료를 나누어 만드세요.", unit="개")
    add("guide.quote", "guide", "가이드의 근거 인용 길이 최댓값", _guide_quote(), "넘으면 저장을 거절합니다.", "해당 없음.", unit="자")
    for step, cap in wiki_guide.CAPS.items():
        add(f"guide.block_{step}", "guide", f"모델에 보내는 가이드 글의 크기({ {'read': '읽기', 'plan': '개요', 'write': '쓰기', 'check': '점검'}[step] })",
            cap, "넘으면 목록을 끝에서부터 줄여 보내고, 화면에 '30개 중 18개만 보냅니다'처럼 알립니다.", "가이드를 짧게 두세요.", unit="자")
    add("guide.outline_titles", "guide", "개요 제안 때 모델에 보여 주는 문서 목록", wiki_outline.MOST_PROMPTS,
        f"문서마다 제목 {wiki_outline.HEADINGS_MOST}개(각 {wiki_outline.HEADING_CHARS}자)와 앞 {wiki_outline.EXCERPT}자만 보냅니다. "
        "요청이 한도에 차면 나머지 문서는 보지 않고, 화면에 '몇 개 중 몇 개를 보았습니다'라고 알립니다.",
        "범위를 좁히거나, 제안 뒤에 문서를 직접 더하세요.", unit="번의 요청")
    add("guide.outline_scan", "guide", "개요 제안이 한 문서에서 훑는 글자", wiki_outline.SCAN_CHARS,
        "그 뒤는 훑지 않습니다.", "해당 없음.", unit="자")
    add("guide.outline_large", "guide", "개요 제안의 '자료가 많습니다' 경고(호출 수)", wiki_outline.LARGE_CALLS,
        "넘으면 경고합니다.", "해당 없음.", unit="회")
    add("guide.outline_pages", "guide", "개요 항목 수", None, "가이드의 페이지 수 상한 이하입니다.", "상한을 올리세요.", text="페이지 수 상한과 같음")

    # --- change ---------------------------------------------------------------------------------------------
    add("change.edited", "change", "자료의 글이 바뀌면", None,
        "바뀐 부분만 다시 읽고(호출), 그 부분이 들어간 페이지를 다시 씁니다. 바뀌지 않은 부분은 호출하지 않습니다.", "해당 없음.", text="바뀐 부분만")
    add("change.deleted", "change", "자료의 문서가 지워지면", None,
        "그 문서에서만 나온 AI 초안 페이지는, 모든 문서를 끝까지 읽은 만들기에서만 지웁니다. 읽다 멈춘 만들기는 지우지 않습니다. "
        "askdb가 쓴 뒤 사람이 고치거나 확정한 페이지는 지우지 않고 '근거를 잃은 페이지'로 표시해 둡니다.", "해당 없음.", text="완전히 읽은 뒤에만 정리")
    add("change.human", "change", "사람이 고친 페이지", None,
        "askdb가 쓴 칸 밖의 글은 건드리지 않습니다. 새 내용은 '제안'으로 따로 두고 사람이 받아야 반영됩니다.", "해당 없음.", text="덮어쓰지 않음")
    add("change.guide", "change", "가이드를 바꾸면", None,
        "읽기 항목(주제·포함·제외·가림·자료 역할)을 바꾸면 노트를 모두 다시 읽습니다. 쓰기 항목만 바꾸면 노트는 그대로 쓰고 페이지만 다시 씁니다.",
        "읽기 항목은 시작 전에 정하세요.", text="읽기 항목은 노트 키에 들어감")
    add("change.stop", "change", "도중에 멈추면", None,
        "시간·호출·오류로 멈추거나 취소해도 지금까지 읽은 노트로 페이지를 쓰고 저장합니다. 못 읽은 부분이 있는 문서의 페이지는 고치지 않습니다.",
        "다시 시작하면 읽은 부분은 건너뜁니다.", text="읽은 만큼 저장")

    # --- trust ----------------------------------------------------------------------------------------------
    add("trust.check", "trust", "점검이 비교하는 것", None,
        "본문을 노트와만 비교합니다. 노트가 원문과 맞는지는 다시 확인하지 않습니다(원문 확인은 근거 문장이 원문에 있는지로만).",
        "근거 목록의 줄 번호로 원문을 직접 확인하세요.", text="노트와 본문")
    add("trust.cite_found", "trust", "근거 문장이 원문에 있는지", None,
        "공백을 뺀 글이 원문 부분에 그대로 있을 때만 그 줄을 근거로 삼습니다. 없으면 부분 전체의 줄 범위만 적습니다.", "해당 없음.", text="글자 그대로 일치")
    add("trust.links", "trust", "페이지 사이의 링크", None,
        "askdb가 만듭니다(같은 부분에서 나온 페이지끼리, 가이드의 링크 수까지). 모델이 링크를 쓰지는 않습니다.", "해당 없음.", text="askdb가 만듦")
    for key, count in wiki_guide.LINKS_COUNT.items():
        add(f"trust.links_{key}", "trust", f"관련 링크 수({wiki_guide.ENUMS['links'][key][0]})", count,
            "더 많이 관련된 페이지가 있어도 이만큼만 이어 줍니다.", "링크 수를 올리세요.", unit="개")
    add("trust.pictures", "trust", "그림·사진 속 글자", None, "위키가 읽지 않습니다.", "내용을 글로 옮기세요.", text="읽지 않음")
    add("trust.language", "trust", "한국어가 아닌 문서", None,
        "읽을 수는 있지만 가이드의 언어가 다르면 옮겨 쓰며 뜻이 달라질 수 있습니다. 근거 문장은 원문 그대로입니다.",
        "가이드의 언어를 문서에 맞추세요.", text="막지 않음, 정확도 보장 못함")
    add("trust.duplicates", "trust", "내용이 같은 문서", None,
        "각각 읽습니다. 글이 같으면 노트는 한 번만 만들지만 두 문서가 모두 근거로 적혀 '두 곳에서 확인된 것'처럼 보일 수 있습니다.",
        "한 쪽을 빼세요.", text="걸러내지 않음")
    add("trust.conflict", "trust", "자료끼리 내용이 다를 때", None,
        "'자료마다 다릅니다'로 나란히 적습니다. 가이드에서 '기준 자료'를 고르면 그 자료를 앞에 둡니다.", "기준 자료를 정하세요.", text="나란히 적음")

    # --- run ------------------------------------------------------------------------------------------------
    add("run.one", "run", "위키 만들기는 한 번에 하나", None, "이미 만드는 중이면 시작이 거절됩니다(busy).", "끝나기를 기다리거나 중지하세요.", text="1개")
    add("run.sync", "run", "동기화와 만들기", None,
        "동기화 중에는 만들기 시작이 거절되고, 만드는 중에 동기화가 시작되면 만들기는 읽은 만큼 저장하고 끝날 수 있습니다. 가이드 저장도 동기화 중에는 거절됩니다.",
        "동기화가 끝난 뒤에 만드세요.", text="동시에 하지 않음")
    add("run.other", "run", "평가·연결 시험 중", None, "그동안에는 만들기를 시작하지 않습니다.", "끝난 뒤에 시작하세요.", text="동시에 하지 않음")
    return entries


def _measured_text() -> str:
    if not MEASURED:
        return "아직 잰 값이 없음"
    return f"{MEASURED.get('date', '')} {MEASURED.get('machine', '')} (합성 자료)".strip()


def limits() -> list[dict]:
    """Every limit of the build, in the order of GROUPS. Computed on each call from the live constants."""
    found = _compose()
    return sorted(found, key=lambda entry: GROUPS.index(entry["group"]))


def groups() -> list[dict]:
    return [{"id": key, "name": GROUP_WORDS[key]} for key in GROUPS]


BASIS_WORDS = {"code": "코드", "measured": "측정", "assumed": "가정"}


def markdown() -> str:
    """The tables of docs/wiki-build-limits.md (one per group)."""
    out = []
    for group in groups():
        rows = [entry for entry in limits() if entry["group"] == group["id"]]
        out += [f"### {group['name']}", "", "| 한계 | 값 | 넘으면 무슨 일이 생기나 | 피하는 방법 | 확인 방법 |", "| --- | --- | --- | --- | --- |"]
        cell = lambda text: str(text).replace("|", "\\|").replace("\n", " ")  # noqa: E731
        out += [f"| {cell(e['what'])} | {cell(e['value'])} | {cell(e['over'])} | {cell(e['avoid'])} | {BASIS_WORDS[e['basis']]} |" for e in rows]
        out.append("")
    return "\n".join(out)


# --- the check of the sources ----------------------------------------------------------------------------------

REASONS = {
    "code_type": "코드·설정·로그 형식이라 위키가 읽지 않습니다",
    "other_type": "위키가 읽지 않는 형식입니다",
    "mail_type": "메일은 위키가 읽지 않습니다",
    "no_text": "글자를 읽지 못했습니다(빈 파일이거나 그림뿐)",
    "scanned": "글자가 없는 PDF입니다(스캔한 문서일 수 있습니다)",
    "encrypted": "암호나 보안이 걸려 동기화가 읽지 못했습니다",
    "too_big": "파일이 커서 동기화가 건너뛰었습니다",
    "archive": "Outlook 데이터 파일은 폴더와 함께 읽지 않습니다",
    "unsupported": "동기화가 지원하지 않는 형식 또는 크기입니다",
    "failed": "동기화가 읽지 못했습니다",
    "guide_skip": "가이드가 읽지 않기로 한 문서입니다",
    "over_cap": "문서당 읽는 한도를 넘어 앞부분만 읽습니다",
    "masked": "비밀값처럼 보이는 줄이 가려져 있습니다",
    "very_long": "아주 긴 문서입니다(깊게 읽어도 뒤는 읽지 못합니다)",
    "duplicate": "내용이 같은 다른 문서가 있습니다(근거가 두 번 적힙니다)",
    "lang_other": "가이드의 언어와 다른 언어가 대부분입니다",
    "lang_mixed": "한국어와 영어가 섞여 있습니다",
    "tables": "표가 있습니다(칸 구분 없이 줄로 읽힙니다)",
}
STATES = ("not_read", "partly", "at_risk", "read")
STATE_WORDS = {"read": "읽음", "partly": "일부만 읽음", "not_read": "읽지 않음", "at_risk": "읽지만 주의"}
STATE_OF = {"code_type": "not_read", "other_type": "not_read", "mail_type": "not_read", "no_text": "not_read",
            "scanned": "not_read", "encrypted": "not_read", "too_big": "not_read", "archive": "not_read",
            "unsupported": "not_read", "failed": "not_read", "guide_skip": "not_read", "over_cap": "partly",
            "masked": "partly", "very_long": "at_risk", "duplicate": "at_risk", "lang_other": "at_risk",
            "lang_mixed": "at_risk", "tables": "at_risk"}
LIST_ROWS = 200  # documents a report lists; the rest are counted
LANG_SAMPLE = 4000  # characters of a document's first part the language test looks at
HANGUL = re.compile(r"[가-힣]")
LATIN = re.compile(r"[A-Za-z]")


def _connect(project: Project):
    try:
        return duckdb.connect(str(project.warehouse), read_only=True, config=LOCKED)
    except duckdb.IOException:
        time.sleep(0.2)
        return duckdb.connect(str(project.warehouse), read_only=True, config=LOCKED)


def _rows(con, sql: str, args: list) -> list:
    try:
        return con.execute(sql, args).fetchall()
    except duckdb.Error:  # an older warehouse without the table
        return []


def language_of(text: str) -> str | None:
    """"ko", "en", "mixed" of a text by its letters, None when there are too few letters to tell."""
    sample = text[:LANG_SAMPLE]
    hangul, latin = len(HANGUL.findall(sample)), len(LATIN.findall(sample))
    letters = hangul + latin
    if letters < 50:
        return None
    share = hangul / letters
    return "ko" if share >= 0.7 else "en" if share <= 0.3 else "mixed"


def _skip_reason(reason: str) -> str:
    text = str(reason)
    if text.startswith("암호화") or text.startswith(extract.ENCRYPTED[:6]):
        return "encrypted"
    if isolate.TOO_BIG in text:
        return "too_big"
    if text.startswith(mail.ARCHIVE_REASON[:12]):
        return "archive"
    if text.startswith("지원하지 않는"):
        return "unsupported"
    return "failed"


def _cap_of(guide: dict | None) -> tuple[int, str]:
    depth = (guide or {}).get("character", {}).get("depth")
    if depth in wiki_build.DEPTH_PARTS:
        return wiki_build.DEPTH_PARTS[depth], depth
    return wiki_build.MAX_PARTS, "normal"


def check_sources(project: Project, data: dict | None = None, guide: dict | None = None, sources=None) -> dict:
    """Before a build, no model: which documents of the chosen sources the build cannot read, reads in part, or reads
    with care. `data`: `wiki_build.gather(project, every=True)` (made when not given). Every file of the sources is
    looked at, not only the formats the build reads. At most LIST_ROWS documents are listed (the problem ones, most
    serious first); `more` counts the rest and `summary` counts all of them."""
    data = data or wiki_build.gather(project, every=True)
    chosen = list(dict.fromkeys(sources)) if sources is not None else wiki_build.selection(project, data)
    cap, depth = _cap_of(guide)
    rules = (guide or {}).get("sources") or {}
    language = (guide or {}).get("character", {}).get("language", "ko")
    wanted = {"ko": "ko", "en": "en"}.get(language)
    rows: dict[tuple, dict] = {}
    pictures = 0
    tables: dict = {}
    skipped: list = []
    if chosen and project.warehouse.is_file():
        con = _connect(project)
        try:
            files = con.execute("SELECT source, path, lower(ext), bytes, lines, sha256 FROM docs.files "
                                "WHERE source <> 'wiki' AND list_contains(?, source) ORDER BY 1, 2", [chosen]).fetchall()
            skipped = _rows(con, "SELECT source, path, reason FROM agents.skipped WHERE list_contains(?, source)", [chosen])
            pictures = sum(count for _, count in _rows(
                con, "SELECT source, count(*) FROM docs.media WHERE list_contains(?, source) GROUP BY 1", [chosen]))
            tables = {(s, p): n for s, p, n in _rows(
                con, "SELECT source, path, count(*) FROM docs.tables WHERE list_contains(?, source) GROUP BY 1, 2", [chosen])}
        finally:
            con.close()
    else:
        files = []
    readable = set(wiki_build.EXTENSIONS)
    seen: dict[str, tuple] = {}
    for source, path, ext, size, lines, digest in files:
        reasons: list[str] = []
        row = {"source": source, "path": path, "reasons": reasons, "parts": 0, "parts_total": 0, "ext": ext}
        rows[source, path] = row
        document = data["documents"].get((source, path))
        rule = rules.get(source) or {}
        if ext not in readable:
            reasons.append("mail_type" if ext in mail.FORMATS else "code_type" if ext in ingest.TEXT_EXT else "other_type")
            continue
        if document is None:
            reasons.append("scanned" if ext == ".pdf" else "no_text")
            continue
        total = len(document.get("every") or document["parts"])
        if document.get("cut") and not document.get("every"):
            total = max(total, wiki_build.MAX_PARTS + 1)
        row["parts_total"], row["parts"] = total, min(total, cap)
        if rule.get("role") == "ignore" or (rule.get("paths") and not wiki_build.path_matches(path, rule["paths"])) or (
                rule.get("skip") and wiki_build.path_matches(path, rule["skip"])):
            reasons.append("guide_skip")
            row["parts"] = 0
            continue
        if total > cap:
            reasons.append("over_cap")
        if total > wiki_build.DEPTH_PARTS["deep"]:
            reasons.append("very_long")
        if digest:
            if digest in seen:
                reasons.append("duplicate")
                row["same_as"] = f"{seen[digest][0]}/{seen[digest][1]}"
            else:
                seen[digest] = (source, path)
        found = language_of(document["parts"][0]["text"]) if document["parts"] else None
        if found == "mixed":
            reasons.append("lang_mixed")
        elif found and wanted and found != wanted:
            reasons.append("lang_other")
        if tables.get((source, path)):
            reasons.append("tables")
    for source, path, reason in skipped:
        if source == "-":
            continue
        if str(reason).startswith("비밀값 가림"):
            base = path.rsplit(":", 1)[0]
            if (source, base) in rows and "masked" not in rows[source, base]["reasons"]:
                rows[source, base]["reasons"].append("masked")
            continue
        if ":" in path or (source, path) in rows:
            continue  # a column of a data file, or a file the sync read in the end
        rows[source, path] = {"source": source, "path": path, "reasons": [_skip_reason(reason)], "parts": 0,
                              "parts_total": 0, "ext": Path(path).suffix.lower()}

    def state_of(row) -> str:
        found = {STATE_OF[r] for r in row["reasons"]}
        return next((state for state in STATES if state in found), "read")

    for row in rows.values():
        row["state"] = state_of(row)
    by_state = {state: sum(row["state"] == state for row in rows.values()) for state in STATES}
    by_reason: dict[str, int] = {}
    for row in rows.values():
        for reason in row["reasons"]:
            by_reason[reason] = by_reason.get(reason, 0) + 1
    problems = sorted((row for row in rows.values() if row["state"] != "read"),
                      key=lambda row: (STATES.index(row["state"]), row["source"], row["path"]))
    listed = [{key: value for key, value in row.items() if key != "ext"} for row in problems[:LIST_ROWS]]
    readable_count = sum(row["ext"] in readable for row in rows.values())
    summary = {"documents": len(rows), "readable": readable_count, **by_state, "by_reason": by_reason,
               "pictures": pictures, "sources": chosen, "cap": cap, "depth": depth, "listed": len(listed),
               "parts_total": sum(row["parts_total"] for row in rows.values()),
               "parts_read": sum(row["parts"] for row in rows.values())}
    return {"summary": summary, "documents": listed, "more": max(0, len(problems) - len(listed)),
            "reasons": {key: REASONS[key] for key in by_reason}}


def mine(project: Project, data: dict | None, guide: dict | None, sources=None, report: dict | None = None) -> dict:
    """The person's own numbers, as a few plain sentences and the numbers behind them."""
    data = data or wiki_build.gather(project, every=True)
    report = report or check_sources(project, data, guide, sources)
    summary = report["summary"]
    reasons = summary["by_reason"]
    cap = summary["cap"]
    over = reasons.get("over_cap", 0)
    chosen = set(summary["sources"])
    readable_docs = [(where, doc) for where, doc in data["documents"].items() if where[0] in chosen]
    keys = wiki_build.cached_keys(project)
    first = [p for _, doc in readable_docs for p in doc["parts"]]
    fresh = sum(p["key"] not in keys for p in first)
    try:
        pages = len([page for page in wiki.pages(project) if page.kind != "index"])
    except (OSError, wiki.WikiError):
        pages = None
    lines = [f"고른 문서 {summary['readable']:,}개 중 {over:,}개가 문서당 한도({cap}부분)를 넘습니다."]
    unread = summary["documents"] - summary["readable"]
    if unread:
        lines.append(f"고른 자료에는 위키가 읽지 않는 파일이 {unread:,}개 더 있습니다.")
    if summary["not_read"]:
        lines.append(f"읽지 않는 문서 {summary['not_read']:,}개, 일부만 읽는 문서 {summary['partly']:,}개, "
                     f"읽지만 주의할 문서 {summary['at_risk']:,}개입니다.")
    if pages is not None:
        lines.append(f"현재 문서 {pages:,}개를 한 목록에 {wiki.PAGE_SIZE:,}개씩 표시합니다.")
    return {"documents": summary["readable"], "over_cap": over, "cap": cap, "parts": len(first), "parts_uncached": fresh,
            "notes_cached": len(keys), "pages": pages, "pages_cap": wiki.MAX_PAGES, "sentence": lines[0], "lines": lines}
