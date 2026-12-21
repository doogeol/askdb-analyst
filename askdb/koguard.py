"""Korean output guard (언어 점검): model text that should be Korean but drifts into Chinese
characters (한자), Japanese kana, other scripts, mojibake or repeated garbage.

Layers (docs/release-notes-0.8.9.md):

1. a language rule that goes with every question (`note`, `tail`), through the extra-notes hook;
2. a detector (`detect`): Unicode-script runs outside what is allowed (code, quotes, URLs,
   identifiers, the question's own script, words the evidence holds, 한자 병기 when allowed),
   plus garbage (U+FFFD, zero-width/bidi controls, lone surrogates, mojibake, repeats);
3. a deterministic repair (`process`): controls removed, mojibake decoded, repeats collapsed,
   full-width punctuation made ASCII in Korean lines, a stray ideograph next to Hangul read in
   Hangul from a curated table (koguard_hanja.txt), reasoning blocks (`<think>`, 'Thinking
   Process:', 'Final Answer') taken out; then, above the threshold, ONE rewrite call made by the
   caller (`rewrite_prompt`, accepted only when `verify` passes);
4. a streaming buffer (`StreamGuard`) that holds a sentence in which a stray script starts.

Pure functions, standard library only, O(n). Code, SQL, quotes and numbers are never rewritten:
the deterministic pass skips protected spans and a rewrite that changes a number, a code block,
a citation marker or a table's shape is refused.
"""
from __future__ import annotations

import bisect
import json
import os
import re
import tempfile
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

# --- settings values ------------------------------------------------------------------------------

LANGUAGES = ("ko", "follow", "any")  # 한국어 / 질문 언어 따라가기 / 제한 없음
SENSITIVITIES = ("auto", "low", "normal", "high")  # auto: high for a Qwen model, normal otherwise
DEFAULTS = {"language": "ko", "sensitivity": "auto", "gloss": False, "repair": True}
DRIFT_WINDOW, DRIFT_OFTEN = 20, 3  # ≥ 3 drifted answers of the last 20: the rule is strengthened
HOLD_MS = 600  # how long the stream holds a sentence in which a stray script started

LANGUAGE_NOTE = ("[답변 언어] 한국어(한글)로만 답한다. 한자·일본어·다른 문자를 섞지 않는다(출처를 그대로 "
                 "인용하거나 사용자가 그 언어로 쓴 경우만 예외). 한자어는 한글로 쓴다. Answer in Korean (Hangul) "
                 "only; no Chinese characters, Japanese or other scripts unless quoting a source verbatim.")
FOLLOW_NOTE = ("[답변 언어] 질문과 같은 언어로 답한다. 한국어 질문이면 한글로만 쓰고 한자·일본어를 섞지 않는다. "
               "Reply in the language of the question; for a Korean question use Hangul only.")
TAIL = "\n\n(답변은 한국어 한글로만 쓴다. 한자·일본어·생각 과정·영어 제목 없이. Korean only.)"
REWRITE = ("Rewrite the following answer in Korean only (한국어, 한글). Keep all numbers, code, tables, "
           "citations [n] and markdown structure exactly, do not add information. Write Sino-Korean words in "
           "Hangul. Reply with the rewritten answer only, between the markers.\n<<<{fence}\n{text}\n{fence}>>>")

# --- scripts --------------------------------------------------------------------------------------

HAN = "㐀-䶿一-鿿豈-﫿\U00020000-\U0002ebef\U00030000-\U0003134f"
SCRIPT_CLASSES = {
    "han": HAN,
    "kana": "぀-ゟ゠-ヿㇰ-ㇿｦ-ﾟ",
    "cyrillic": "Ѐ-ԯ",
    "thai": "฀-๿",
    "arabic": "؀-ۿݐ-ݿ",
    "devanagari": "ऀ-ॿ",
}
LABELS = {"han": "한자", "kana": "일본어", "cyrillic": "키릴 문자", "thai": "태국 문자", "arabic": "아랍 문자",
          "devanagari": "데바나가리 문자", "garbage": "깨진 글자", "reasoning": "생각 과정"}
HANGUL = "가-힣ᄀ-ᇿ㄰-㆏"
_STRAY_ANY = re.compile("[" + "".join(SCRIPT_CLASSES.values()) + "]+")
_SCRIPT_OF = {name: re.compile(f"[{chars}]") for name, chars in SCRIPT_CLASSES.items()}


class _Found:
    """One run of a single stray script (the shape `re.Match` gives the callers)."""
    __slots__ = ("lastgroup", "_text", "_start")

    def __init__(self, script, text, start):
        self.lastgroup, self._text, self._start = script, text, start

    def group(self, _=0):
        return self._text

    def start(self):
        return self._start

    def end(self):
        return self._start + len(self._text)


def _script(char: str) -> str:
    for name, pattern in _SCRIPT_OF.items():
        if pattern.match(char):
            return name
    return "other"


def _stray_runs(text: str, pos: int = 0):
    """Runs of one stray script each, in order."""
    for match in _STRAY_ANY.finditer(text, pos):
        run, at = match.group(0), match.start()
        first = _script(run[0])
        if len(run) == 1 or all(_SCRIPT_OF[first].match(c) for c in run):
            yield _Found(first, run, at)
            continue
        start, current = 0, first
        for i in range(1, len(run) + 1):
            script = _script(run[i]) if i < len(run) else None
            if script != current:
                yield _Found(current, run[start:i], at + start)
                start, current = i, script
_HANGUL = re.compile(f"[{HANGUL}]")
_HANGUL_RUN = re.compile(f"[{HANGUL}]+")
_HAN_RUN = re.compile(f"[{HAN}]+")
# U+FFFD, zero-width and bidi controls, BOM, other C0/C1 controls, lone surrogates, private use
_JUNK = re.compile("[�​-‏‪-‮⁠-⁤⁦-⁩﻿­"
                   "\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff-]")
# UTF-8 read as Latin-1/cp1252 (Korean: ê/ë/ì/í + continuation; Latin: Ã©), or as Shift-JIS (縺, 繧 ...)
_MOJI_LATIN = re.compile("(?=[ÂÃâãê-í])(?:[ÂÃâãê-í][\u0080-¿ŒœŠš"
                         "ŸŽžƒˆ˜–-…‰‹›€™]{1,2}){2,}")
_MOJI_SJIS = re.compile("(?:[縺繧繝郢蜈蜿荳譁髢陦螳逕驟邨隱莉霑豁蛻]\\S?){3,}")


class _Hinted:
    """A pattern scanned only when a cheap one-char search finds where it could start."""

    def __init__(self, pattern: re.Pattern, hint: str):
        self.pattern, self.hint = pattern, re.compile(hint)

    def finditer(self, text: str):
        return self.pattern.finditer(text) if self.hint.search(text) else iter(())


_MOJI = (_Hinted(_MOJI_LATIN, "[ÂÃâãê-í]"), _Hinted(_MOJI_SJIS, "[縺繧繝郢蜈蜿荳譁髢陦螳逕驟邨隱莉霑豁蛻]"))
_FULLWIDTH = {"，": ", ", "。": ". ", "：": ": ", "；": "; ", "（": " (", "）": ") ", "！": "! ", "？": "? ",
              "、": ", ", "　": " ", "％": "%", "～": "~", "＂": '"', "【": "[", "】": "]"}
_FULLWIDTH_RE = re.compile("[" + "".join(_FULLWIDTH) + "]")
_LETTER = re.compile(r"[^\W\d_]")
_NOT_LETTERS = re.compile(r"[\W\d_]+")
_LONG_RUN = re.compile(r"\S{120,}")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CITE = re.compile(r"\[\d{1,3}\]")
_URL = re.compile(r"(?:https?|ftp|file)://\S+|www\.\S+")

# --- protected spans ------------------------------------------------------------------------------

_FENCE = re.compile(r"^[ \t]*(```|~~~)[^\n]*\n.*?(?:^[ \t]*\1[ \t]*$|\Z)", re.M | re.S)
_INLINE = re.compile(r"`[^`\n]+`")
_QUOTE_LINE = re.compile(r"^[ \t]*>[^\n]*", re.M)
_QUOTED = re.compile(r"「[^」\n]*」|『[^』\n]*』|“[^”\n]*”|\"[^\"\n]{1,200}\"|《[^》\n]*》")
_EXTENSIONS = r"\.(?:py|js|ts|sql|csv|xlsx|json|md|txt|pdf|java|go|rs|c|h|cpp|yaml|yml|html)\b"
_PATHLIKE = re.compile(r"(?:[A-Za-z]:\\|[A-Za-z0-9_.-]*/)[^\s,;)]+|\b[\w.-]+" + _EXTENSIONS)
# the same two halves, run apart: the file-name half only when an extension is there at all
# Only the first possible directory start matters. Otherwise an unbroken ASCII paragraph is quadratic.
_PATH_DIR = re.compile(r"(?:[A-Za-z]:\\|(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]*/)[^\s,;)]+")
_PATH_FILE = re.compile(r"\b[\w.-]+" + _EXTENSIONS)
_PATH_EXT = re.compile(_EXTENSIONS)
# table.column and snake_case; after an ASCII start a part may be in any script (orders.数量, user_名前)
_IDENT = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.(?!\d)\w+)+\b|\b[a-z][a-z0-9]*_\w+\b")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


@lru_cache(maxsize=8)
def protected_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Sorted, merged (start, end) spans the guard never touches: fenced blocks (code, SQL,
    diagram and chart specs), inline code, blockquote lines, marked quotes, URLs, paths, identifiers."""
    spans = []
    patterns = [_FENCE, _INLINE, _QUOTE_LINE, _QUOTED, _URL, _PATH_DIR, _IDENT, _HTML_COMMENT]
    if _PATH_EXT.search(text):
        patterns.append(_PATH_FILE)
    for pattern in patterns:
        spans += [(m.start(), m.end()) for m in pattern.finditer(text)]
    return _merged(spans)


def _merged(spans: list) -> tuple[tuple[int, int], ...]:
    spans.sort()
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((a, b) for a, b in merged)


class _Spans:
    def __init__(self, spans):
        self.spans, self.starts = spans, [a for a, _ in spans]

    def covers(self, start: int, end: int) -> bool:
        i = bisect.bisect_right(self.starts, start) - 1
        return i >= 0 and self.spans[i][1] >= end


_NEWLINE = re.compile("\n")


class _LazySpans:
    """`_Spans(protected_spans(text))`, worked out only where it is asked: fenced blocks and HTML
    comments (which cross lines) for the whole text, the one-line patterns only for a line that
    holds something to check. Same answers, without scanning a long text with every pattern
    after each repair step."""

    def __init__(self, text: str):
        self.text, self.newlines, self.lines, self.whole = text, None, {}, None
        self.blocks = _Spans(_merged([(m.start(), m.end()) for pattern in (_FENCE, _HTML_COMMENT)
                                      for m in pattern.finditer(text)]))

    def covers(self, start: int, end: int) -> bool:
        if self.blocks.covers(start, end):
            return True
        if self.newlines is None:
            self.newlines = [m.start() for m in _NEWLINE.finditer(self.text)]
        i = bisect.bisect_left(self.newlines, start)
        line_end = self.newlines[i] if i < len(self.newlines) else len(self.text)
        if end > line_end:  # crosses a line break: only the whole picture answers
            if self.whole is None:
                self.whole = _Spans(protected_spans(self.text))
            return self.whole.covers(start, end)
        line_start = self.newlines[i - 1] + 1 if i else 0
        spans = self.lines.get(line_start)
        if spans is None:
            spans = self.lines[line_start] = self._line(line_start, line_end)
        return spans.covers(start, end)

    def _line(self, start: int, end: int) -> _Spans:
        text, blocks = self.text, self.blocks
        lo = max(0, bisect.bisect_right(blocks.starts, start) - 1)
        hi = bisect.bisect_right(blocks.starts, end)
        found = [(a, b) for a, b in blocks.spans[lo:hi] if b >= start]
        patterns = [_INLINE, _QUOTE_LINE, _QUOTED, _URL, _PATH_DIR, _IDENT]
        if _PATH_EXT.search(text, start, end):
            patterns.append(_PATH_FILE)
        for pattern in patterns:
            found += [(m.start(), m.end()) for m in pattern.finditer(text, start, end)]
        return _Spans(_merged(found))


@lru_cache(maxsize=4)
def _spans_for(text: str) -> _LazySpans:
    return _LazySpans(text)


# --- the hanja table ------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def readings() -> dict[str, tuple[str, ...]]:
    """{ideograph: (reading, ...)} from koguard_hanja.txt; the first reading is the common one."""
    table = {}
    path = Path(__file__).with_name("koguard_hanja.txt")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        if not line or line.startswith("#"):
            continue
        char, _, said = line.partition("\t")
        if len(char) == 1 and said:
            table[char] = tuple(said.split(","))
    return table


# Counted with a number in Chinese-style drift ("3个 파일"): read as the Korean counter.
MEASURE = {"个": "개", "個": "개", "件": "건", "条": "개", "條": "개", "次": "번", "种": "종", "種": "종",
           "名": "명", "位": "명", "项": "항목", "項": "항목", "张": "장", "張": "장", "台": "대", "份": "부",
           "页": "쪽", "頁": "쪽", "年": "년", "月": "월", "日": "일", "号": "호", "秒": "초", "分": "분",
           "天": "일", "周": "주", "週": "주", "倍": "배", "行": "행", "列": "열", "岁": "세", "歲": "세"}
_MEASURE = re.compile(r"(\d)\s?([" + "".join(MEASURE) + r"])(?=[\s,.)\]]|$|[" + HANGUL + "])")
# Chinese words whose Korean reading is not the Korean word ('数据' reads 수거, means 데이터).
WORDS = {"数据": "데이터", "數據": "데이터", "数据库": "데이터베이스", "我们": "우리", "我們": "우리", "用户": "사용자",
         "用戶": "사용자", "文件": "파일", "软件": "소프트웨어", "軟件": "소프트웨어", "视频": "동영상", "網絡": "네트워크",
         "网络": "네트워크", "信息": "정보", "服务器": "서버", "服務器": "서버", "模型": "모델", "因此": "따라서",
         "但是": "하지만", "所以": "그래서", "以及": "및", "或者": "또는", "已经": "이미", "已經": "이미", "这个": "이",
         "這個": "이", "那个": "그", "那個": "그", "什么": "무엇", "什麼": "무엇", "如果": "만약", "然后": "그다음",
         "然後": "그다음", "并且": "그리고", "並且": "그리고", "非常": "매우", "比较": "비교", "例如": "예를 들어",
         "总结": "요약", "總結": "요약", "报表": "보고서", "報表": "보고서", "图表": "차트", "圖表": "차트",
         "表格": "표", "字段": "필드", "查询": "조회", "查詢": "조회", "销售": "매출", "銷售": "매출", "营收": "매출",
         "營收": "매출", "增长": "증가", "增長": "증가", "下降": "감소", "同比": "전년 대비", "环比": "전월 대비",
         "以下": "다음", "如下": "다음과 같이", "的": "의"}
_PARTICLE_END = set("을를이가은는에의도와과로서만")  # a Hangul char before which a new word starts
_INITIAL = {"녀": "여", "뇨": "요", "뉴": "유", "니": "이", "랴": "야", "려": "여", "례": "예", "료": "요",
            "류": "유", "리": "이", "라": "나", "래": "내", "로": "노", "뢰": "뇌", "루": "누", "르": "느"}


def _initial_rule(syllable: str) -> str:
    """두음법칙 on a word's first syllable (리→이, 년→연, 량→양, 론→논)."""
    code = ord(syllable) - 0xAC00
    if not 0 <= code < 11172:
        return syllable
    final = code % 28
    bare = chr(0xAC00 + code - final)
    if bare in _INITIAL:
        return chr(ord(_INITIAL[bare]) + final)
    return syllable


def read_han(run: str, word_initial: bool) -> str | None:
    """The Hangul reading of a run of ideographs, or None when one of them is not in the table."""
    table = readings()
    out = []
    for i, char in enumerate(run):
        said = table.get(char) or table.get(unicodedata.normalize("NFC", char))
        if not said:
            return None
        reading = said[0]
        if i == 0 and word_initial:
            reading = _initial_rule(reading)
        elif i and reading in ("렬", "률") and (ord(out[-1]) - 0xAC00) % 28 in (0, 4):
            reading = "열" if reading == "렬" else "율"  # after a vowel or ㄴ: 효율, 비율, 나열, 선율
        out.append(reading)
    return "".join(out)


# --- context and report ---------------------------------------------------------------------------

@dataclass
class Context:
    """What a check of one text knows. `evidence`: the source texts the answer stands on."""
    question: str = ""
    evidence: tuple[str, ...] = ()
    language: str = "ko"
    sensitivity: str = "normal"  # low / normal / high (`effective_sensitivity` resolves "auto")
    gloss: bool = False  # 한자 병기 허용
    repair: bool = True  # whether the one rewrite call may be made
    reasoning_marked: bool = False  # the backend said this text is reasoning: never shown as an answer
    collapse: bool = True  # repeats collapsed; off for documents (a wiki page may repeat lines on purpose)


@dataclass
class Run:
    script: str
    text: str
    start: int
    end: int


@dataclass
class Report:
    runs: list[Run] = field(default_factory=list)
    garbage: list[Run] = field(default_factory=list)
    letters: int = 0

    @property
    def counts(self) -> dict[str, int]:
        return dict(Counter(run.script for run in self.runs))

    @property
    def stray_chars(self) -> int:
        return sum(len(run.text) for run in self.runs)

    @property
    def ratio(self) -> float:
        return self.stray_chars / self.letters if self.letters else 0.0

    def above(self, sensitivity: str) -> bool:
        """Whether what is left is worth the one rewrite call."""
        if not self.runs:
            return False
        if sensitivity == "high":
            return True
        if sensitivity == "low":
            return len(self.runs) >= 5 or self.ratio > 0.03
        return len(self.runs) >= 2 or any(len(run.text) >= 4 for run in self.runs) or self.ratio > 0.01


def scripts_in(text: str) -> set[str]:
    return {name for name, pattern in _SCRIPT_OF.items() if pattern.search(text or "")}


def question_language(question: str) -> str:
    """'ko', 'ja', 'zh', 'en' or 'other': the script the question is mostly written in."""
    counts = Counter()
    for char in question or "":
        if _HANGUL.match(char):
            counts["ko"] += 1
        elif _SCRIPT_OF["kana"].match(char):
            counts["ja"] += 3  # a Japanese sentence is mostly kanji with some kana
        elif _SCRIPT_OF["han"].match(char):
            counts["zh"] += 1
        elif char.isascii() and char.isalpha():
            counts["en"] += 0.3
        elif char.isalpha():
            counts["other"] += 1
    if not counts:
        return "ko"
    best = counts.most_common(1)[0][0]
    return "ja" if best == "zh" and counts["ja"] else best


def allowed_scripts(context: Context) -> set[str]:
    """Scripts that are not stray anywhere in this answer."""
    if context.language == "any":
        return set(SCRIPT_CLASSES)
    allowed = scripts_in(context.question)  # the person wrote in it
    if context.language == "follow":
        lang = question_language(context.question)
        allowed |= {"ja": {"han", "kana"}, "zh": {"han"}}.get(lang, set())
        if lang == "other":
            allowed |= scripts_in(context.question)
    return allowed


def _glossed(text: str, run: Run) -> bool:
    """`분석(分析)`: the ideographs in parentheses read as the Hangul word right before them."""
    if text[run.start - 1:run.start] not in "(（" or text[run.end:run.end + 1] not in ")）":
        return False
    before = _HANGUL_RUN.search(text[max(0, run.start - 1 - 20):run.start - 1] + "\0")
    word = re.search(f"[{HANGUL}]+$", text[max(0, run.start - 1 - 20):run.start - 1])
    if not word or before is None:
        return False
    said = read_han(run.text, False)
    plain = read_han(run.text, True)
    return bool(said) and (word.group(0).endswith(said) or word.group(0).endswith(plain or "\0"))


def detect(text: str, context: Context | None = None) -> Report:
    """Stray script runs and garbage in `text`, outside the allow rules. O(n)."""
    context = context or Context()
    report = Report()
    spans = _spans_for(text)
    allowed = allowed_scripts(context)
    evidence = "\n".join(context.evidence)
    for match in _stray_runs(text):
        script = match.lastgroup
        run = Run(script, match.group(0), match.start(), match.end())
        if script in allowed or spans.covers(run.start, run.end):
            continue
        if evidence and len(run.text) >= 2 and run.text in evidence:  # a name or term the sources hold
            continue
        if script == "han" and context.gloss and _glossed(text, run):
            continue
        report.runs.append(run)
    if report.runs:
        report.letters = len(text) - len(_NOT_LETTERS.sub("", text))  # no list of 1-char strings
    for match in _JUNK.finditer(text):
        report.garbage.append(Run("garbage", match.group(0), match.start(), match.end()))
    for pattern in _MOJI:
        for match in pattern.finditer(text):
            if not spans.covers(match.start(), match.end()):
                report.garbage.append(Run("garbage", match.group(0), match.start(), match.end()))
    for match in _LONG_RUN.finditer(text):
        if not spans.covers(match.start(), match.end()) and not _URL.match(match.group(0)):
            report.garbage.append(Run("garbage", match.group(0)[:40], match.start(), match.end()))
    for start, end, unit in _repeats(text):
        if spans.covers(start, end):  # code or a quote: never repaired, so not reported either
            continue
        report.garbage.append(Run("garbage", unit[:40], start, end))
    return report


# --- garbage --------------------------------------------------------------------------------------

REPEAT_TOKENS, REPEAT_LINES = 6, 3
_TOKEN = re.compile(r"\S+")
_REPEAT_CHAR = re.compile(r"([^\W\d_])\1{9,}")
_REPEAT_RUN = re.compile(r"(?<!\S)(\S+)(?:[^\S\n]+\1(?!\S)){%d,}" % (REPEAT_TOKENS - 1))


class _RepeatToken:
    """`finditer` over runs of ≥ REPEAT_TOKENS equal whitespace-separated tokens, or of one letter
    repeated ≥ 10 times; group(1) is the unit. A linear scan, no backtracking."""

    @staticmethod
    def finditer(text: str):
        return iter(_repeat_runs(text))


_MASKS = ("[REDACTED]", "(가린 값)", "(이메일 가림)")  # what askdb puts where a value was


def _masking(unit: str) -> bool:
    """A repeat that stands for hidden characters (XXXX) or holds a mask: never shortened."""
    return bool(re.fullmatch(r"[Xx\W_]+", unit)) or any(mask in unit for mask in _MASKS)


@lru_cache(maxsize=4)
def _repeat_runs(text: str) -> tuple:
    # one regex in C instead of a Python loop over every token (the loop was most of the time
    # on a long text); the same runs: equal tokens split by whitespace without a line break.
    # Kept for the text: the repair and the check after it scan the same text.
    found = [_Repeat(m.start(), m.end(), m.group(1), m.group(0)) for m in _REPEAT_RUN.finditer(text)]
    for match in _REPEAT_CHAR.finditer(text):
        found.append(_Repeat(match.start(), match.end(), match.group(1), match.group(0)))
    # the whole run is looked at: a mask of two words ("(가린 값)") repeats as neither of them alone
    return tuple(sorted((m for m in found if not _masking(m.unit) and not any(x in m.whole for x in _MASKS)),
                        key=lambda m: m.start()))


class _Repeat:
    __slots__ = ("_start", "_end", "unit", "whole")

    def __init__(self, start, end, unit, whole=""):
        self._start, self._end, self.unit, self.whole = start, end, unit, whole

    def start(self):
        return self._start

    def end(self):
        return self._end

    def group(self, n=0):
        return self.unit if n else self.whole


_REPEAT_TOKEN = _RepeatToken
_REPEAT_LINE_RE = re.compile(r"^([^\n]{3,})\n(?:\1\n?){%d,}" % (REPEAT_LINES - 1), re.M)


class _RepeatLine:
    """`_REPEAT_LINE_RE.finditer`, kept for the text like `_repeat_runs`."""

    @staticmethod
    def finditer(text: str):
        return iter(_repeat_lines(text))


@lru_cache(maxsize=4)
def _repeat_lines(text: str) -> tuple:
    return tuple(m for m in _REPEAT_LINE_RE.finditer(text) if not _masking(m.group(1)))


_REPEAT_LINE = _RepeatLine
_TABLE_RULE = re.compile(r"^[\s|:\-=+]+$")


def _repeats(text: str):
    for match in _REPEAT_LINE.finditer(text):
        if not _TABLE_RULE.match(match.group(1)) and not match.group(1).lstrip().startswith(("|", "```")):
            yield match.start(), match.end(), match.group(1)
    for match in _REPEAT_TOKEN.finditer(text):
        unit = match.group(1)
        if not re.fullmatch(r"[\W_]+", unit):  # not '----' or '===='
            yield match.start(), match.end(), unit


def _fix_mojibake(run: str) -> str | None:
    for codec in ("cp1252", "latin-1", "shift_jis", "cp932"):
        try:
            fixed = run.encode(codec).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if fixed and not _JUNK.search(fixed):
            return fixed
    return None


# --- reasoning blocks (Qwen, DeepSeek) ------------------------------------------------------------

_THINK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>\s*", re.S | re.I)
_THINK_OPEN_ONLY_END = re.compile(r"^.*?</(?:think|thinking|reasoning)>\s*", re.S | re.I)
_THINK_TAG = re.compile(r"</?(?:think|thinking|reasoning)>", re.I)
_THINK_HEAD = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*|\*\*)?(?:Thinking Process|Thought Process|Reasoning Process|"
                         r"Thinking|Reasoning|思考过程|思考過程|思考|推理过程|分析过程)[ \t]*[:：]?[ \t]*(?:\*\*)?[ \t]*$",
                         re.M | re.I)
_FINAL_HEAD = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*|\*\*)?(?:Final Answer|Answer|Response|Final Response|最终答案|最終答案|"
                         r"答案|回答|最终回答|최종 답변|답변)[ \t]*[:：]?[ \t]*(?:\*\*)?[ \t]*$", re.M | re.I)
_DISTINCT_FINAL = re.compile(r"Final Answer|Final Response|最终答案|最終答案|最终回答", re.I)  # removed even alone
_FINAL_INLINE = re.compile(r"^[ \t]*(?:\*\*)?(?:Final Answer|最终答案|最終答案)(?:\*\*)?[ \t]*[:：][ \t]*(?:\*\*)?[ \t]*",
                           re.M | re.I)


def split_reasoning(text: str) -> tuple[str, str]:
    """(visible answer, reasoning taken out). `<think>` blocks, a lone `</think>` (the opening tag
    sat in the template), a 'Thinking Process:' section up to the answer heading or the first
    paragraph written in Hangul, and the bare 'Final Answer' heading. Code blocks are untouched."""
    reasoning = []
    if "<" in text:
        def keep(match):
            reasoning.append(match.group(0))
            return ""
        text = _THINK.sub(keep, text)
        if _THINK_OPEN_ONLY_END.match(text) and "</" in text:
            text = _THINK_OPEN_ONLY_END.sub(keep, text, count=1)
        opened = re.search(r"<(?:think|thinking|reasoning)>", text, re.I)
        if opened:  # never closed: what came before it is the answer, if there is one
            if text[:opened.start()].strip():
                reasoning.append(text[opened.start():])
                text = text[:opened.start()]
            else:
                text = _THINK_TAG.sub("", text)
    head = _THINK_HEAD.search(text)
    if head and not _spans_for(text).covers(head.start(), head.end()):
        rest = text[head.end():]
        end = _FINAL_HEAD.search(rest)
        if end is None:
            paragraphs = list(re.finditer(r"(?:^|\n\s*\n)([^\n]+)", rest))
            end_at = next((p.start(1) for p in paragraphs if _hangul_share(p.group(1)) > 0.5), None)
        else:
            end_at = end.end()
        section = rest[:end_at] if end_at is not None else ""
        # only a section of thoughts in another language: a Korean '## Reasoning' part of the answer stays
        if end_at is not None and section.strip() and _hangul_share(section) < 0.3:
            reasoning.append(text[head.start():head.end() + end_at])
            text = text[:head.start()] + rest[end_at:].lstrip("\n")
    final = _FINAL_HEAD.search(text)
    while final and _hangul_share(final.group(0)) == 0 and not _spans_for(text).covers(final.start(), final.end()) and (
            reasoning or _DISTINCT_FINAL.search(final.group(0))):
        text = text[:final.start()] + text[final.end():].lstrip("\n")
        final = _FINAL_HEAD.search(text, final.start())
        if final and _hangul_share(final.group(0)) > 0:
            break
    text = _FINAL_INLINE.sub("", text)
    return text.strip("\n") if reasoning else text, "\n".join(r.strip() for r in reasoning)


def _hangul_share(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    return sum(1 for c in letters if _HANGUL.match(c)) / len(letters) if letters else 0.0


# --- the deterministic pass -----------------------------------------------------------------------

@dataclass
class Outcome:
    text: str
    original: str
    fixes: Counter = field(default_factory=Counter)  # kind -> places: han, punct, garbage, repeat, reasoning, gloss
    left: Report = field(default_factory=Report)
    needs_rewrite: bool = False
    reasoning: str = ""
    rewritten: Counter = field(default_factory=Counter)  # script -> places the rewrite fixed

    @property
    def changed(self) -> bool:
        return self.text != self.original

    def summary(self) -> dict | None:
        """What entry["koguard"] holds; None when nothing was found."""
        if not (self.fixes or self.rewritten or self.left.runs or self.left.garbage):
            return None
        out = {"fixed": dict(self.fixes), "rewritten": dict(self.rewritten),
               "left": len(self.left.runs) + len(self.left.garbage),
               "left_scripts": sorted({run.script for run in self.left.runs}),
               "notice": notice(self)}
        if self.changed:
            out["original"] = _shown_original(self.original)
        return out


def _shown_original(text: str) -> str:
    """The model's own text for '원문 보기': reasoning blocks are named, never shown with their tags."""
    text = _THINK.sub("[생각 과정 생략]\n", text)
    return _THINK_TAG.sub("", text)[:200_000]


def _outside(text: str, pattern: re.Pattern, replace, spans: _Spans, counter: Counter, kind: str) -> str:
    out, at = [], 0
    for match in pattern.finditer(text):
        if match.start() < at or spans.covers(match.start(), match.end()):
            continue  # inside what an earlier match replaced, or protected
        new = replace(match)
        if new is None or new == match.group(0):
            continue
        out.append(text[at:match.start()])
        out.append(new)
        at = match.end()
        counter[kind] += 1
    if not out:
        return text
    out.append(text[at:])
    return "".join(out)


def _fix_han(text: str, context: Context, counter: Counter) -> str:
    """A stray ideograph run inside a word with Hangul ('分析합니다'), at most 4 long, every
    ideograph in the table: read in Hangul. A counter after a number ('3个'): the Korean counter.
    With 병기 off, `분석(分析)` loses its parenthesis."""
    if not _HAN_RUN.search(text):
        return text
    allowed = allowed_scripts(context)
    if "han" in allowed:
        return text
    evidence = "\n".join(context.evidence)
    spans = _spans_for(text)

    if not context.gloss:
        def drop_gloss(match):
            run = Run("han", match.group(2), match.start(2), match.end(2))
            return match.group(1) if _glossed(text, run) else None
        text = _outside(text, re.compile(f"([{HANGUL}]+)[(（]([{HAN}]{{1,6}})[)）]"), drop_gloss, spans, counter, "han")
        spans = _spans_for(text)

    def measure(match):
        return match.group(1) + MEASURE[match.group(2)]
    text = _outside(text, _MEASURE, measure, spans, counter, "han")
    spans = _spans_for(text)

    def word(match):
        run = match.group(0)
        if len(run) > 4 or (evidence and len(run) >= 2 and run in evidence):
            return None
        before = text[match.start() - 1] if match.start() else " "
        after = text[match.end()] if match.end() < len(text) else " "
        if not (_HANGUL.match(before) or _HANGUL.match(after)):
            return None
        if run in WORDS and run != "的":
            return WORDS[run]
        if run == "的" and not _HANGUL.match(after):  # 'Chinese 的' between a word and a space: 의
            return "의" if _HANGUL.match(before) and after in " \n" else None
        initial = not _HANGUL.match(before) or before in _PARTICLE_END
        return read_han(run, initial)
    return _outside(text, _HAN_RUN, word, spans, counter, "han")


_PUNCT_RUN = re.compile(" ?([" + "".join(_FULLWIDTH) + "]) *")  # ' ?': a long run of spaces is not rescanned
_SPACED = set("，。：；！？、")  # a space follows these unless the line ends or a closing sign follows
_CLOSING = set(",.:;!?)]}%\"'") | set("，。：；！？、）】％＂")


def _fix_punct(text: str, spans: _Spans, counter: Counter) -> str:
    """Full-width punctuation in a line written in Korean: the ASCII sign. Each sign is replaced
    on its own with the spaces right around it, so code, quotes and URLs on the line keep theirs."""
    if not _FULLWIDTH_RE.search(text):
        return text
    korean: dict[int, bool] = {}  # line start -> whether the line holds Hangul
    seen = [0, 0]  # where the last match started, the start of its line: no rescan of a long line

    def sign(match):
        newline = text.rfind("\n", seen[0], match.start())
        if newline != -1:
            seen[1] = newline + 1
        seen[0], start = match.start(), seen[1]
        if start not in korean:
            end = text.find("\n", match.end())
            korean[start] = bool(_HANGUL.search(text, start, len(text) if end == -1 else end))
        if not korean[start]:
            return None
        char = match.group(1)
        new = _FULLWIDTH[char].strip() or " "
        if char not in _SPACED:
            return match.group(0).replace(char, new)
        after = text[match.end():match.end() + 1]  # '1월 120，2월' gives '120, 2월': numbers stay apart
        return new + (" " if after and after != "\n" and after not in _CLOSING else "")
    return _outside(text, _PUNCT_RUN, sign, spans, counter, "punct")


def clean_garbage(text: str, counter: Counter) -> str:
    """Controls, U+FFFD, zero-width and bidi marks, lone surrogates removed; mojibake decoded when
    it decodes cleanly; a run of one token or one line repeated collapsed to one."""
    return _collapse_repeats(_clean_junk(text, counter), counter)


def _clean_junk(text: str, counter: Counter) -> str:
    removed = len(_JUNK.findall(text))
    if removed:
        text = _JUNK.sub("", text)
        counter["garbage"] += removed
    for pattern in _MOJI:
        text = _outside(text, pattern, lambda m: _fix_mojibake(m.group(0)), _spans_for(text), counter, "garbage")
    return text


def _collapse_repeats(text: str, counter: Counter) -> str:
    spans = _spans_for(text)

    def one_line(match):
        unit = match.group(1)
        if _TABLE_RULE.match(unit) or unit.lstrip().startswith(("|", "```")):
            return None
        return unit + "\n"
    text = _outside(text, _REPEAT_LINE, one_line, spans, counter, "repeat")
    spans = _spans_for(text)

    def one_token(match):
        unit = match.group(1)
        if re.fullmatch(r"[\W_]+", unit):
            return None
        whole = text[match.start():match.end()]
        return unit * 3 if len(unit) == 1 and not any(c.isspace() for c in whole) else unit
    return _outside(text, _REPEAT_TOKEN, one_token, spans, counter, "repeat")


def process(text: str, context: Context | None = None) -> Outcome:
    """The deterministic pass over one finished text. Never touches code, SQL, quotes, URLs or numbers."""
    context = context or Context()
    original = text if isinstance(text, str) else ""
    fixes: Counter = Counter()
    text, reasoning = split_reasoning(original)
    if reasoning or text != original:  # a bare 'Final Answer' heading taken out counts too
        fixes["reasoning"] += 1
    text = _clean_junk(text, fixes)  # first: mojibake read as Shift-JIS looks like 한자
    if context.language != "any":
        text = _fix_han(text, context, fixes)
        text = _fix_punct(text, _spans_for(text), fixes)
    if context.collapse:
        text = _collapse_repeats(text, fixes)  # last: the check below scans the same text again
    left = detect(text, context)
    left.garbage = [run for run in left.garbage if run.script != "garbage" or not _JUNK.match(run.text)]
    if not context.collapse:  # a document: only other scripts are reported, not its long or repeated lines
        left.garbage = []
    return Outcome(text=text, original=original, fixes=fixes, left=left,
                   needs_rewrite=context.language != "any" and left.above(context.sensitivity),
                   reasoning=reasoning)


def clean(text: str, context: Context | None = None) -> str:
    """`process(...).text`: for short texts at the seams (titles, labels, folder names, summaries)."""
    return process(text, context).text if isinstance(text, str) and text else text


# --- the one rewrite ------------------------------------------------------------------------------

def rewrite_prompt(text: str, fence: str) -> str:
    return REWRITE.format(fence=fence, text=text)


def unwrap(reply: str, fence: str) -> str:
    start, end = reply.find(f"<<<{fence}"), reply.rfind(f"{fence}>>>")
    if start != -1 and end > start:
        reply = reply[start + len(fence) + 3:end]
    return split_reasoning(reply)[0].strip("\n")


def _code_blocks(text: str) -> list[str]:
    return [m.group(0).strip() for m in _FENCE.finditer(text)] + [m.group(0) for m in _INLINE.finditer(text)]


def _table_shape(text: str) -> list[tuple[int, int]]:
    shape, rows, cols = [], 0, 0
    for line in text.split("\n") + [""]:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.count("|") >= 2:
            rows += 1
            cols = max(cols, stripped.strip("|").count("|") + 1)
        elif rows:
            shape.append((rows, cols))
            rows = cols = 0
    return shape


def verify(before: str, after: str, context: Context | None = None) -> str | None:
    """None when a rewrite may replace `before`; else why not."""
    context = context or Context()
    if not after.strip():
        return "empty"
    if Counter(_NUMBER.findall(before)) != Counter(_NUMBER.findall(after)):
        return "numbers"
    if _code_blocks(before) != _code_blocks(after):
        return "code"
    if Counter(_CITE.findall(before)) != Counter(_CITE.findall(after)):
        return "citations"
    if _table_shape(before) != _table_shape(after):
        return "table"
    if Counter(_URL.findall(before)) != Counter(_URL.findall(after)):
        return "urls"
    if not 0.65 <= len(after) / max(1, len(before)) <= 1.35:
        return "length"
    if detect(after, context).runs:
        return "still_stray"
    return None


def accept_rewrite(outcome: Outcome, reply: str, fence: str, context: Context) -> Outcome:
    """The outcome with the rewrite in it when `verify` passes; else the deterministic one as it was."""
    candidate = process(unwrap(reply, fence), context).text
    if verify(outcome.text, candidate, context) is not None:
        return outcome
    rewritten = Counter(run.script for run in outcome.left.runs)
    return Outcome(text=candidate, original=outcome.original, fixes=outcome.fixes, left=Report(),
                   needs_rewrite=False, reasoning=outcome.reasoning, rewritten=rewritten)


def notice(outcome: Outcome) -> str:
    """'언어 점검: 한자 3곳 자동 수정 · 일본어 2곳 재작성 · 수정하지 못한 부분 1곳(표시됨)'."""
    parts = []
    fixed = outcome.fixes
    words = {"han": "한자", "punct": "전각 문장부호", "garbage": "깨진 글자", "repeat": "반복된 글",
             "reasoning": "생각 과정"}
    for kind, word in words.items():
        if fixed.get(kind):
            parts.append(f"{word} {'숨김' if kind == 'reasoning' else str(fixed[kind]) + '곳 자동 수정'}")
    for script, count in outcome.rewritten.items():
        parts.append(f"{LABELS.get(script, script)} {count}곳 재작성")
    left = len(outcome.left.runs) + len(outcome.left.garbage)
    if left:
        parts.append(f"수정하지 못한 부분 {left}곳(표시됨)")
    return "언어 점검: " + " · ".join(parts) if parts else ""


# --- the language rule ----------------------------------------------------------------------------

def is_qwen(model: str | None) -> bool:
    return "qwen" in (model or "").lower()


def effective_sensitivity(setting: str, model: str | None) -> str:
    if setting in ("low", "normal", "high"):
        return setting
    return "high" if is_qwen(model) else "normal"


def note(language: str) -> str:
    """The rule that goes with a question; "" for 제한 없음."""
    return {"ko": LANGUAGE_NOTE, "follow": FOLLOW_NOTE}.get(language, "")


def wants_tail(language: str, question: str, model: str | None, often: bool) -> bool:
    """Whether the rule is repeated at the end of the question: a Qwen model from the first answer,
    any other model once it drifted often. Only when the answer is to be Korean."""
    if language == "any" or (language == "follow" and question_language(question) != "ko"):
        return False
    return is_qwen(model) or often


def asked(question: str, tail: bool) -> str:
    return question + TAIL if tail else question


# --- streaming ------------------------------------------------------------------------------------

_BOUNDARY = re.compile(r"[.!?。！？\n]")


class StreamGuard:
    """Holds the sentence in which a stray script starts, for at most `hold_ms` or until the
    sentence ends, and lets it out repaired; what cannot be repaired comes out marked 'stray'.
    `feed(chunk, now_ms)` and `flush()` return [(text, "ok" | "stray")]. Each char is looked at
    a bounded number of times: O(n) over the stream."""

    def __init__(self, context: Context | None = None, hold_ms: int = HOLD_MS):
        self.context, self.hold_ms = context or Context(), hold_ms
        self.pending, self.held_since, self.fence, self.ticks = "", None, False, 0
        self.head, self.decided = "", False  # the start of the current line, for `_track_fences`
        self.allowed = allowed_scripts(self.context)

    def _stray(self, text: str) -> bool:
        return any(m.lastgroup not in self.allowed for m in _stray_runs(text)) or bool(_JUNK.search(text))

    def _release(self, text: str) -> list[tuple[str, str]]:
        if self.fence or not text:
            return [(text, "ok")] if text else []
        fixed = process(text, self.context)
        body = fixed.text + (text[len(text.rstrip(" ")):] if not fixed.text.endswith(" ") and text.endswith(" ") else "")
        if not fixed.left.runs:
            return [(body, "ok")]
        out, at = [], 0
        for run in fixed.left.runs:
            out += [(body[at:run.start], "ok"), (run.text, "stray")]
            at = run.end
        out.append((body[at:], "ok"))
        return [part for part in out if part[0]]

    def feed(self, chunk: str, now_ms: float | None = None) -> list[tuple[str, str]]:
        now = time.monotonic() * 1000 if now_ms is None else now_ms
        out: list[tuple[str, str]] = []
        self.pending += chunk
        while self.pending:
            if self.held_since is None:
                if self.fence:  # code passes as it is, up to the line that closes the fence
                    cut = self._through_fence(self.pending)
                    out.append((self.pending[:cut], "ok"))
                    self.pending = self.pending[cut:]
                    continue
                if not self._stray(self.pending):
                    ready, self.pending = self.pending, ""
                    self._track_fences(ready)
                    out.append((ready, "ok"))
                    return out
                # pass on what came before the sentence that holds the stray run
                first = min([m.start() for m in _stray_runs(self.pending) if m.lastgroup not in self.allowed]
                            + [m.start() for m in _JUNK.finditer(self.pending)])
                start = max((m.end() for m in _BOUNDARY.finditer(self.pending, 0, first)), default=0)
                if start:
                    before = self.pending[:start]
                    self._track_fences(before)
                    out.append((before, "ok"))
                    self.pending = self.pending[start:]
                    if self.fence:
                        continue
                self.held_since = now
            boundary = _BOUNDARY.search(self.pending, 1)
            if boundary is None and now - self.held_since < self.hold_ms:
                return out
            end = boundary.end() if boundary else len(self.pending)
            sentence, self.pending = self.pending[:end], self.pending[end:]
            self.held_since = None
            self._track_fences(sentence)
            out += self._release(sentence)
        return out

    def _through_fence(self, text: str) -> int:
        """How much of `text` is inside the open fence: all of it, or up to the end of the line that closes it."""
        at = 0
        while at < len(text):
            newline = text.find("\n", at)
            end = len(text) if newline == -1 else newline + 1
            self._track_fences(text[at:end])
            at = end
            if not self.fence:
                break
        return at

    def _track_fences(self, text: str) -> None:
        """A line that starts with ``` or ~~~ opens or closes a fence. The pieces come cut anywhere,
        so the start of the current line is carried over until its first three signs are known."""
        for i, part in enumerate(text.split("\n")):
            if i:
                self.head, self.decided = "", False
            if self.decided:
                continue
            self.head = (self.head + part).lstrip()
            if len(self.head) >= 3:
                self.decided = True
                if self.head.startswith(("```", "~~~")):
                    self.fence = not self.fence
                self.head = ""

    def flush(self) -> list[tuple[str, str]]:
        rest, self.pending, self.held_since = self.pending, "", None
        return self._release(rest)


# --- settings, per-chat choice and the drift counter ----------------------------------------------

def config_path() -> Path:
    given = os.environ.get("ASKDB_CONFIG_DIR")
    if given:
        return Path(given).expanduser() / "koguard.json"
    from . import osdep
    return osdep.config_home() / "koguard.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".koguard-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            json.dump(data, file, ensure_ascii=False, indent=1)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def check_settings(data) -> dict:
    """The settings as given, checked; raises ValueError with a Korean message."""
    if not isinstance(data, dict):
        raise ValueError("언어 점검 설정은 JSON 객체여야 합니다.")
    out = {}
    if "language" in data:
        if data["language"] not in LANGUAGES:
            raise ValueError("답변 언어는 ko, follow, any 중 하나여야 합니다.")
        out["language"] = data["language"]
    if "sensitivity" in data:
        if data["sensitivity"] not in SENSITIVITIES:
            raise ValueError("민감도는 auto, low, normal, high 중 하나여야 합니다.")
        out["sensitivity"] = data["sensitivity"]
    for key in ("gloss", "repair"):
        if key in data:
            if not isinstance(data[key], bool):
                raise ValueError(f"{key}: true 또는 false 여야 합니다.")
            out[key] = data[key]
    return out


def load_settings() -> dict:
    stored = _read(config_path())
    out = dict(DEFAULTS)
    try:
        out.update(check_settings({k: stored[k] for k in DEFAULTS if k in stored}))
    except ValueError:
        pass
    return out


def save_settings(changes: dict) -> dict:
    checked = check_settings(changes)
    path = config_path()
    stored = _read(path)
    stored.update(checked)
    _write(path, stored)
    return load_settings()


def model_key(backend: str | None, model: str | None) -> str:
    return f"{backend or ''}|{model or ''}"


def record_drift(key: str, drifted: bool) -> None:
    path = config_path()
    stored = _read(path)
    drift = stored.get("drift") if isinstance(stored.get("drift"), dict) else {}
    seen = [bool(x) for x in drift.get(key, []) if isinstance(x, (bool, int))][-(DRIFT_WINDOW - 1):]
    drift[key] = [*seen, bool(drifted)]
    if len(drift) > 200:  # models no longer used fall out
        drift = dict(list(drift.items())[-200:])
    stored["drift"] = drift
    _write(path, stored)


def drift_of(key: str | None = None) -> dict:
    """{model key: {"drifted", "of", "often"}}, or that of one key."""
    drift = _read(config_path()).get("drift")
    drift = drift if isinstance(drift, dict) else {}
    out = {k: {"drifted": sum(1 for x in v if x), "of": len(v), "often": sum(1 for x in v if x) >= DRIFT_OFTEN}
           for k, v in drift.items() if isinstance(v, list)}
    if key is not None:
        return out.get(key, {"drifted": 0, "of": 0, "often": False})
    return out


def chat_path(local: Path) -> Path:
    return Path(local) / "koguard-chats.json"


def chat_language(local: Path, cid: str) -> str | None:
    value = _read(chat_path(local)).get(cid)
    return value if value in LANGUAGES else None


def set_chat_language(local: Path, cid: str, language: str | None) -> None:
    if language is not None and language not in LANGUAGES:
        raise ValueError("답변 언어는 ko, follow, any 중 하나여야 합니다.")
    path = chat_path(local)
    stored = _read(path)
    if language is None:
        stored.pop(cid, None)
    else:
        stored[cid] = language
    _write(path, dict(list(stored.items())[-2000:]))


def guard_text(text: str, question: str = "", evidence=(), model: str | None = None) -> tuple[str, str]:
    """(repaired text, notice or "") of model text that is not a chat answer (wiki drafts, folder
    names, notes): the deterministic pass only, with the person's settings. `evidence`: the text
    the model was given (a prompt holding the source), so a term the source holds stays."""
    if not isinstance(text, str) or not text:
        return text, ""
    settings = load_settings()
    context = Context(question=question or "", evidence=tuple(e for e in evidence if isinstance(e, str) and e),
                      language=settings["language"],
                      sensitivity=effective_sensitivity(settings["sensitivity"], model),
                      gloss=settings["gloss"], repair=False, collapse=False)
    outcome = process(text, context)
    return outcome.text, notice(outcome)
