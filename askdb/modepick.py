"""답 방식 (answer mode) of a chat question or a note's AI request: 자동 / 가벼운 / 보통 / 깊은.

- light (가벼운): one run, no helper, small budgets (the old 빠른 답).
- normal (보통): one main run; at most ONE helper when the request clearly splits in two.
- deep (깊은): a planner, up to 3 helpers (조사 / 작성 / 점검) and a reducer, then one final answer.
- auto (자동, the default): `classify` picks one of the three for each request with a cheap deterministic
  look at the request (length, how many things it asks, cues such as 비교·분석·조사·정리·전부, how many
  sources it names, earlier turns, the note's size). No model call: what is unclear becomes 보통.

The old stored values are read as the new ones (`normalize`): fast -> light, detailed -> deep, normal stays.
딥리서치 is not a mode here: it stays its own explicit long-report action.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MODES = ("auto", "light", "normal", "deep")
FIXED = ("light", "normal", "deep")
LEGACY = {"fast": "light", "detailed": "deep"}
DEFAULT = "auto"
WORDS = {"auto": "자동", "light": "가벼운", "normal": "보통", "deep": "깊은"}
SHORT_WORDS = {"light": "가볍게", "normal": "보통", "deep": "깊게"}
HELPERS = {"light": 0, "normal": 1, "deep": 3}  # the most helpers a mode may use (deep: also the window cap)

DEEP_CUES = re.compile(r"비교|분석|조사|정리|전부|모두|모든|전체|종합|원인|왜\s|차이|장단점|추이|트렌드|검토|평가|"
                       r"보고서|리포트|조목조목|빠짐없이|하나하나|각각|전반|심층|자세히|상세|compare|analy[sz]e|"
                       r"investigat|overview|summari[sz]e all|in depth|pros and cons", re.I)
LIGHT_CUES = re.compile(r"^(몇|얼마|언제|어디|누구|무엇|뭐|무슨)|몇\s?(개|건|명|원|번)|합계|총\s|개수|"
                        r"알려\s?줘$|뭐야|뭔가요|인가요|입니까|있어\?|맞아\?|how many|what is|when", re.I)
GREETING = re.compile(r"^(안녕|고마워|감사|ㅎㅎ|ㅋㅋ|좋아|네|응|오케이|ok|thanks?|hi|hello)[\s!.~?]*$", re.I)
SPLIT = re.compile(r"(?:그리고|또한|또|아울러|및|와\s|과\s|하고\s|,|;|\?|\n|\d+[.)]\s)")
ASKS = re.compile(r"[?？]|(?:해\s?줘|해\s?주세요|알려\s?줘|알려\s?주세요|보여\s?줘|정리해|비교해|분석해|찾아\s?줘|"
                  r"설명해|만들어|써\s?줘|어때|인가요|일까|할까)")
# Try each word once. A pasted long document must not be scanned from every character.
VERSUS = re.compile(r"(?<![^\s,])((?:[^\s,]{1,128}\s){0,2}?[^\s,]{1,128}?)(?:와|과|랑|하고|\s+vs\.?|\s+대)\s+((?:[^\s,]{1,128}\s){0,2}?[^\s,]{1,128}?)(?:의)?\s*(?:비교|차이|중)", re.I)


@dataclass
class Pick:
    mode: str  # light / normal / deep: what runs
    asked: str  # what the person chose (auto or one of the three)
    reason: str  # one short Korean line
    helpers: int  # the most helpers this request may use
    split: list  # for normal: the two parts when it clearly splits; else []

    def label(self) -> str:
        """As the screen says it: '자동 → 깊게' or '보통'."""
        if self.asked == "auto":
            return f"{WORDS['auto']} → {SHORT_WORDS[self.mode]}"
        return WORDS[self.mode]

    def view(self) -> dict:
        return {"mode": self.mode, "asked": self.asked, "reason": self.reason, "helpers": self.helpers,
                "label": self.label(), "split": list(self.split)}


def normalize(value, default: str | None = DEFAULT) -> str | None:
    """A stored or sent mode as one of MODES (old values migrated); `default` for anything else."""
    if isinstance(value, str):
        value = LEGACY.get(value, value)
        if value in MODES:
            return value
    return default


def asks_of(text: str) -> int:
    """How many things the request asks: question marks and request endings, at least 1."""
    return max(1, len(ASKS.findall(text)))


def parts_of(text: str) -> list[str]:
    """The request's parts when it plainly names two things to look at ('A와 B 비교', two questions)."""
    found = VERSUS.search(text)
    if found:
        return [found[1].strip(" ,"), found[2].strip(" ,")]
    pieces = [p.strip() for p in re.split(r"[?？]\s*|\n+", text) if len(p.strip()) >= 6]
    return pieces[:2] if len(pieces) == 2 else []


def classify(text: str, *, asked: str = "auto", turns: int = 0, sources: int = 0, note_chars: int = 0,
             window_helpers: int = 3) -> Pick:
    """The mode a request runs in. `asked`: the person's choice (a fixed one is kept as it is); `turns`: earlier
    questions of the chat; `sources`: how many sources the request is scoped to or names; `note_chars`: the
    size of the note a note request works on. Deterministic: the same inputs give the same pick."""
    asked = normalize(asked)
    text = " ".join(str(text or "").split())
    cap = max(1, min(3, int(window_helpers)))
    if asked in FIXED:
        helpers = min(HELPERS[asked], cap)
        split = parts_of(text) if asked == "normal" else []
        return Pick(asked, asked, "직접 고른 방식", helpers if asked != "normal" or split else 0, split)
    length, asks = len(text), asks_of(text)
    deep_cues = len(set(m.group(0).lower() for m in DEEP_CUES.finditer(text)))
    split = parts_of(text)
    score = 0
    reasons = []
    if not text or GREETING.match(text):
        return Pick("light", "auto", "짧은 인사나 대답", 0, [])
    if length <= 40 and not deep_cues and asks <= 1 and LIGHT_CUES.search(text):
        return Pick("light", "auto", "짧은 사실 질문", 0, [])
    if length >= 200:
        score += 2
        reasons.append("긴 요청")
    elif length >= 90:
        score += 1
    if asks >= 3:
        score += 2
        reasons.append(f"묻는 것 {asks}개")
    elif asks == 2:
        score += 1
    if deep_cues >= 3:
        score += 3
        reasons.append("비교·분석·정리 요청")
    elif deep_cues == 2:
        score += 2
        reasons.append("비교·분석·정리 요청")
    elif deep_cues == 1:
        score += 1
    if sources >= 3:
        score += 1
        reasons.append(f"자료 {sources}개")
    if note_chars >= 30_000:
        score += 1
        reasons.append("긴 노트")
    if turns >= 6 and length < 60:
        score -= 1  # a short follow-up in a long talk leans on what was said
    if score >= 4:
        return Pick("deep", "auto", ", ".join(reasons[:3]) or "여러 갈래의 요청", cap, [])
    if score <= 0 and length <= 60:
        return Pick("light", "auto", "짧고 단순한 질문", 0, [])
    versus = bool(VERSUS.search(text))  # 'A와 B의 차이': two things to look at; two questions need a wider ask
    helpers = 1 if split and (score >= 2 or versus and score >= 1) else 0
    return Pick("normal", "auto", "보통 질문" if score < 2 else "조금 넓은 질문", helpers, split if helpers else [])
