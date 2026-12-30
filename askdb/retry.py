"""Automatic retry of a question run that ended with a transient error (0.8.10.5).

"Request timed out", a reset connection, an overloaded server (5xx, 529), an empty reply, a stream that broke
off: the same run is started again, after a wait of 2 s doubling up to 30 s (a little jitter), at most
`설정 › 답변 › 자동 재시도 횟수` times for one question (default 20, 0 to 50, 0 = off; `settings.json`
`answer_retries`). It builds on the one place every CLI question run passes (`backends._ask_cli.one_run`, which the
kept session's `Turn.run` also goes through) and the Claude API path of `web.answered`; there is no second loop
beside them.

Never retried: a sign-in or permission failure, a usage limit / 429 / billing (the existing limit message stands),
a rule broken by the run (`Violation`: a tool that ran, a file, the web), a person's 중지 (a cancel is never caught
here), a time limit, a run that met its budget, a reply that stopped at its length, a permanent error (context too
long, model not found, bad request, certificate), and a question during which a WRITE already happened: askdb's
own tools are all read-only (run_sql, read_web, find_pages, ...: a repeat reads again and is safe), so a write
is a call of an external tool (`ext__*`) that the registry does not mark read-only, or one whose result was lost
(failed, timed out). The report tool is the end of a run, never a write: a run that submitted its report succeeded.

The wait for the next try is cut short by nothing but 중지 (the sleep is cancelled with the question). The total time
of the retries is capped by the person's 전체 답변 limit, else 30 minutes, counted from the first attempt."""
from __future__ import annotations

import asyncio
import contextvars
import random
import re
import time
from dataclasses import dataclass

DEFAULT, MOST = 20, 50
FIRST, LAST = 2.0, 30.0  # seconds: the first wait, the longest wait
JITTER = 0.1  # +-10 %
CAP = 30 * 60  # seconds of retrying per question without a 전체 답변 limit
KEY = "answer_retries"
WHERE = "설정 › 답변 › 시간 제한과 한도"

clock = time.monotonic  # tests set fake ones
sleep = asyncio.sleep
jitter = random.random

TESTING: contextvars.ContextVar = contextvars.ContextVar("askdb_retries", default=None)  # tests: the count to use
SHARED: contextvars.ContextVar = contextvars.ContextVar("askdb_retry_shared", default=None)  # a list: one Budget per question
UNDO: contextvars.ContextVar = contextvars.ContextVar("askdb_retry_undo", default=None)  # (mark(), restore(mark)) of the screen
NOTE: contextvars.ContextVar = contextvars.ContextVar("askdb_retry_note", default=None)  # the screen: note(info)


def check(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MOST:
        raise ValueError(f"자동 재시도 횟수는 0부터 {MOST}까지의 정수여야 합니다 (0은 재시도 안 함).")
    return value


def load(value) -> int:
    try:
        return check(value)
    except ValueError:
        return DEFAULT


def configured(settings: dict | None = None) -> int:
    given = TESTING.get()
    if given is not None:
        return given
    if settings is None:
        try:
            from . import backends

            settings = backends.load_settings()[0]
        except Exception:
            return DEFAULT
    return load(settings.get(KEY, DEFAULT))


def wait_for(number: int) -> float:
    """Seconds before try `number` (1-based): 2, 4, 8, 16, 30, 30, ... with +-10 % of jitter, never over 30."""
    base = min(LAST, FIRST * 2 ** max(number - 1, 0))
    return round(min(LAST, base * (1 + JITTER * (2 * jitter() - 1))), 2)


# --- what is transient -------------------------------------------------------------------------------

AUTH = re.compile(r"authenticat|authoriz|not logged in|/login|log ?in (?:again|required)|sign.?in|api.?key|oauth|"
                  r"credential|token (?:has )?expired|\b40[13]\b|forbidden|permission|denied|unauthori", re.IGNORECASE)
LIMIT = re.compile(r"usage limit|limit reached|hit your (?:usage )?limit|rate.?limit|\b429\b|too many requests|"
                   r"out of (?:extra )?usage|(?:weekly|session|5-hour|daily|monthly) limit|quota|billing|credit balance|"
                   r"insufficient|exceeded your|limit_reached", re.IGNORECASE)
PERMANENT = re.compile(r"prompt is too long|context[ _-]?(?:length|window)|maximum context|too many (?:input )?tokens|"
                       r"input (?:is )?too long|model.{0,40}(?:not found|not exist|does not exist|unknown|invalid|"
                       r"not available)|model_not_found|unknown model|bad request|invalid[ _]request|\b400\b|\b404\b|"
                       r"\b413\b|\b422\b|unprocessable|certificate|self.signed|UNABLE_TO_VERIFY|issuer|content policy|"
                       r"unsupported", re.IGNORECASE)
TRANSIENT = re.compile(
    r"request timed? ?out|timed ?out|timeout|ETIMEDOUT|ECONNRESET|ECONNREFUSED|ECONNABORTED|EPIPE|EAI_AGAIN|ENETUNREACH|"
    r"EHOSTUNREACH|socket hang up|network (?:error|is unreachable|connection)|connection (?:error|reset|closed|refused|"
    r"lost|terminated|aborted)|unable to connect|fetch failed|premature close|unexpected end|stream (?:ended|closed|"
    r"disconnected|interrupted|error|was cut)|incomplete (?:chunked|response)|overloaded|\b529\b|\b5(?:00|02|03|04)\b|"
    r"internal server error|bad gateway|service unavailable|gateway time.?out|temporarily unavailable|"
    r"api_error|server_error|APIConnection|(?:API )?Error: terminated", re.IGNORECASE)


def classify(text: str | None) -> str | None:
    """"retry" for a transient error; "limit" or "stop" for one that must not be retried; None: nothing is said."""
    if not text or not text.strip():
        return None
    if LIMIT.search(text):
        return "limit"
    if AUTH.search(text) or PERMANENT.search(text):
        return "stop"
    return "retry" if TRANSIENT.search(text) else None


# A rate cap that can clear between sub-questions is different from a plan, account or spending limit.
# Keep this decision local to deep research. Ordinary answers continue to stop at all limits.
_RESEARCH_HARD_LIMIT = re.compile(
    r"usage.?limit|hit your (?:usage )?limit|out of (?:extra )?usage|quota|billing|credit.?balance|payment|\b402\b|"
    r"insufficient|spend(?:ing)?.?limit|budget|(?:weekly|session|5-hour|daily|monthly|plan).?limit|"
    r"(?:per |/)(?:day|week|month)|policy|결제|사용량?.?한도|잔액|할당량|권한|로그인|인증|시간 제한", re.I)
_RESEARCH_THROTTLE = re.compile(r"\b429\b|too many requests|rate.?limit|요청 한도 초과, 잠시 후", re.I)


def research_blocked(text: str) -> bool:
    """Permanent account errors still take precedence when a provider also sends a 429 or 5xx."""
    return bool(AUTH.search(text) or PERMANENT.search(text) or _RESEARCH_HARD_LIMIT.search(text))


def research_transient(text: str) -> bool:
    """Whether an individual research request can recover after the shared delay."""
    if not text or research_blocked(text):
        return False
    return bool(_RESEARCH_THROTTLE.search(text)) or classify(text) == "retry"


def research_api_transient(exc: BaseException) -> bool:
    """Use typed SDK errors while their status and quota details are still available."""
    import anthropic

    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code != 429 and not 500 <= exc.status_code < 600:
            return False
        signal = f"{type(exc).__name__} {exc} {exc.body}"
        return not research_blocked(signal)
    if isinstance(exc, anthropic.APIConnectionError) or type(exc).__module__.startswith(("httpx", "httpcore")):
        return not research_blocked(str(exc))
    return False


def empty(run) -> bool:
    """A run that ran, ended with a clean exit and said nothing at all: no error, no words, no tool, no query."""
    return (run.report is None and not (run.error or "").strip() and not run.stderr.strip() and not run.text.strip()
            and not run.final.strip() and not run.queries and not run.tool_events and not run.cut
            and run.code == 0 and not run.done and not run.violation and not run.timed_out and not run.budget)


def raw_line(run) -> str:
    """The program's own words of the failure, short."""
    from . import claude_compat

    from . import backends

    line = claude_compat.real_line(run.error, run.stderr, run.stdout) if run is not None else ""
    return " ".join(backends.redact(line).split())[:160]  # shown on the screen and stored: no secret in it


def cli_why(exc: BaseException, run) -> str | None:
    """Why a failed CLI question run may be tried again (its words), or None."""
    if type(exc).__name__ != "BackendError" or run is None:
        return None  # a Violation, a Cut, a stop of a limit: never
    if run.violation or run.timed_out or run.budget or run.cut or run.report is not None:
        return None
    from . import claude_compat

    kind = classify(claude_compat.failure_text(run.error, run.stderr))
    if kind == "retry":
        return raw_line(run) or "일시적인 오류"
    if kind is None and empty(run):
        return "빈 응답"
    return None


def api_why(exc: BaseException) -> str | None:
    """The same for the Claude API connection: a lost connection, a timeout, a 5xx or 529."""
    import anthropic

    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.RateLimitError,
                        anthropic.BadRequestError, anthropic.NotFoundError)):
        return None
    from . import backends

    def said(text: str) -> str:
        return " ".join(backends.redact(text).split())[:160]

    if isinstance(exc, anthropic.APIConnectionError):  # includes APITimeoutError
        return said(str(exc)) or "연결 오류"
    if isinstance(exc, anthropic.APIStatusError) and (exc.status_code >= 500 or exc.status_code == 529):
        return f"HTTP {exc.status_code}"
    if type(exc).__module__.startswith(("httpx", "httpcore")) and classify(f"{type(exc).__name__} {exc}") != "stop":
        return said(f"{type(exc).__name__} {exc}")  # a stream that broke off
    return None


def wrote() -> bool:
    """Whether this question already did something a repeat would do twice: an external tool call that is not
    known to be read-only (a refused call did nothing)."""
    try:
        from . import ext_runtime

        scope = ext_runtime.RUN.get()
        if scope is None:
            return False
        ext_runtime.read_events(scope)
        return scope.wrote  # every call counted, not only the 50 that are listed
    except Exception:  # what cannot be told is a write: nothing is repeated on a guess
        return True


# --- the loop ------------------------------------------------------------------------------------------

@dataclass
class Budget:
    """The retries of one question: counted across all of its runs (the continuations, the turns of a text model)."""
    most: int
    started: float
    cap: float
    used: int = 0

    @classmethod
    def begin(cls, settings: dict | None = None, limit: float | None = None) -> "Budget":
        slot = SHARED.get()  # `web.run_ask` opens one per question: its helpers and runs spend the same retries
        if slot:
            return slot[0]
        found = cls(configured(settings), clock(), float(limit) if limit else float(CAP))
        if slot is not None:
            slot.append(found)
        return found


async def attempts(budget: Budget, once, why, finish=None):
    """`once()` until it returns. A failure that `why(exc)` words as transient is tried again while the budget
    lasts. `finish(exc, text, used, reason)` makes the exception of the end (after at least one retry)."""
    undo = UNDO.get()
    mark = undo[0]() if undo else None  # what the screen showed before this call: a failed try's part is taken back
    while True:
        try:
            return await once()
        except Exception as exc:
            text = why(exc) if budget.most > 0 else None
            if text is None or wrote():
                raise
            reason = None
            number = budget.used + 1
            wait = wait_for(number)
            if budget.used >= budget.most:
                reason = f"자동 재시도 {budget.most}회를 모두 썼습니다"
            elif clock() - budget.started + wait >= budget.cap:
                reason = f"재시도에 쓸 수 있는 시간({int(budget.cap // 60)}분)을 모두 썼습니다"
            if reason:
                if budget.used and finish:
                    raise finish(exc, text, budget.used, reason) from exc
                raise
            budget.used = number
            if undo:
                undo[1](mark)
            if (note := NOTE.get()) is not None:
                note({"n": number, "of": budget.most, "why": text, "wait": wait})
            await sleep(wait)


def ended(exc: BaseException, text: str, used: int, reason: str) -> BaseException:
    """The last error with the count of the tries, in the words the person reads: the original line stays."""
    said = str(exc)
    tail = f"(원문: {text})" if text and text not in said else ""
    more = f"{reason} (총 {used}회 재시도, {WHERE}에서 바꿉니다). {tail}".strip()
    return type(exc)(f"{said}\n{more}")
