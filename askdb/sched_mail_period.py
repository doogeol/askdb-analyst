"""Receive-time filters for scheduled mail. All times are local, like sched_when.now()."""
from __future__ import annotations

import datetime as dt
import re

from . import sched

DAY = dt.timedelta(days=1)
HELP = ("메일을 조회할 기간을 확인하세요. ‘어제 받은 메일’, ‘지난 24시간 동안 받은 메일’ 또는 "
        "‘2026-01-01~2026-01-07에 받은 메일’처럼 기간을 하나만 지정하세요.")

# A bare clock time, e.g. 매일 아침 7시, describes the schedule and never limits the mailbox.
# Without a deadline marker, require a prospective action (오늘 회신할 일 vs 오늘 회신한 메일).
DEADLINE = re.compile(r"""
    (?:오늘|금일|내일|이번\s*주)\s*
    (?:(?:(?:오전|오후)\s*)?\d{1,2}(?::\d{2}|\s*시)\s*)?
    (?:(?:까지|이|가)\s*(?=회신|답장|완료|마감|제출|처리|답변)
      |(?:에\s*)?(?=(?:회신|답장|완료|마감|제출|처리|답변)[이가을를]?\s*(?:할|해야|필요|예정)))
""", re.X)
PERIOD = re.compile(r"""
    (?P<previous>(?:지난번?|이전|직전|마지막)\s*실행\s*(?:시점\s*)?(?:이후|후|뒤|부터)
        |\bsince\s+(?:the\s+)?(?:last|previous)\s+run\b)
  | (?P<rolling>(?:지난|최근|직전|과거)\s*
             (?:[0-9]+\s*(?:시간|일(?!정)|주(?!제))|하루|이틀|사흘|한\s*(?:주|시간)|일주일)
        |(?<![0-9.])(?:[0-9]+\s*(?:시간|일|주)|일주일|하루|이틀|사흘)(?=\s*(?:동안|간))
        |\b(?:past|last|previous)\s+[0-9]+\s*(?:hours?|hrs?|h|days?|weeks?)\b
        |\bpast\s+(?:day|week)\b)
  | (?P<date>(?<!\d)(?:[0-9]{4}\s*년\s*)?[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일
        |(?<![\w#-])(?:19|20)[0-9]{6}(?![a-z0-9_-])
        |(?<!\d)[0-9]{4}[-./]\s*[0-9]{1,2}[-./]\s*[0-9]{1,2}(?!\d)\.?)
  | (?P<day>오늘|금일|어제|어저께|전날|전일(?!제)|그제(?!보)|그저께|내일(?!정)
        |\b(?:today|yesterday|tomorrow)\b)
  | (?P<calendar>(?<!지)(?:이번|지난|저번|다음)\s*(?:주(?!제|문|말|년)|달(?!력))|금주(?!령)
        |\b(?:this|last|next)\s+(?:week|month)\b)
""", re.I | re.X)
DAY_OFFSETS = {
    "그제": -2, "그저께": -2,
    "어제": -1, "어저께": -1, "전날": -1, "전일": -1, "yesterday": -1,
    "오늘": 0, "금일": 0, "today": 0,
    "내일": 1, "tomorrow": 1,
}
RANGE = re.compile(r"(?:부터|에서|~|～|–|—|-|to|through|until)", re.I)
QUALIFIER = re.compile(r"""
    ^(?:부터\s*)?(?:오전|오후|아침|저녁|밤|새벽|[월화수목금토일]요일|[0-9]{1,2}\s*시|T?[0-9]{1,2}:|[0-9]{1,2}일
                   |[~～–—-]|(?:을|은|는)?\s*제외|(?:이틀|사흘|서너)\s*전|전(?:\s|의|에|부터|까지|$)
                   |중\s*(?:첫날|마지막\s*날)|(?:초|중순|초순|말)(?:\s|의|에|부터|까지|$)
                   |(?:to|through|until|morning|afternoon|evening|night)\b|['’]s\s+(?:first|last)\s+)
""", re.I | re.X)
# Fail closed on an explicit period outside the grammar. Ordinary words such as 최근 메일,
# 지난 회의, 7일 이내 회신 or 매주 월요일 are not themselves a receive-time constraint.
UNKNOWN = re.compile(r"""
    (?:지난|최근|과거|직전|이전|이번|저번|다음|지지난)\s*
        (?:[-+]?\d+(?:\.\d+)?\s*(?:영업일|근무일|개월|시간|일(?!정)|주|년|달|분기?|월)
           |(?:몇|한|두|세|여러|N)\s*(?:시간|일|주|개월|달|년)|분기|주말|영업일|[월화수목금토일]요일)
  | (?:지난번?|이전|직전|마지막)\s*동기화\s*(?:이후|후|뒤|부터)
  | 지지난\s*(?:주|달)|지난\s*해|올해|작년|지난밤|내달|(?:일주일|하루|이틀|사흘|\d+\s*(?:주|시간|일))\s*전
  | (?<!\d)[0-9]{4}\s*(?:년|[-./]\s*\d)|(?<!\d)\d{1,2}\s*월(?!요일)|\d{1,2}/\d{1,2}/\d{4}
  | (?<!\d)\d{1,2}/\d{1,2}\s*(?:~|～|-|–|—|부터|to\b)
  | \b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2}\b
  | \b(?:last|this|past|next|previous)\s+(?:\w+(?:\.\d+)?\s+)?(?:(?:business\s+)?days?|minutes?|weeks?|months?|hours?
       |quarters?|years?|weekends?|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b
""", re.I | re.X)


def _rolling(token: str, now: dt.datetime):
    number = re.search(r"\d+", token)
    count = int(number[0]) if number else {"이틀": 2, "사흘": 3}.get(token[-2:], 1)
    if count < 1:
        raise ValueError
    if token.endswith(("시간", "hour", "hours", "hr", "hrs", "h")):
        return now - dt.timedelta(hours=count), now, f"최근 {count}시간"
    if token.endswith(("주", "일주일", "week", "weeks")):
        return now - dt.timedelta(weeks=count), now, f"최근 {count}주"
    return now - count * DAY, now, f"최근 {count}일"


def _calendar(match: re.Match, today: dt.datetime) -> tuple[dt.datetime, dt.datetime, str]:
    """Bounds of a named day, week or month before clipping to the execution time."""
    token = re.sub(r"\s+", "", match[0].lower())
    if match["date"]:
        if token.isdigit():
            start = dt.datetime.fromisoformat(token)
            return start, start + DAY, start.date().isoformat()
        parts = [int(n) for n in re.findall(r"\d+", token)]
        if len(parts) == 2:
            parts.insert(0, today.year)
        start = dt.datetime(*parts)
        return start, start + DAY, start.date().isoformat()
    if match["day"]:
        index = DAY_OFFSETS[token]
        start = today + index * DAY
        return start, start + DAY, ("그제", "어제", "오늘", "내일")[index + 2]
    offset = 0 if token.startswith(("이번", "this", "금주")) else 1 if token.startswith(("다음", "next")) else -1
    if token.endswith(("주", "week")):
        start = today + (7 * offset - today.weekday()) * DAY
        return start, start + 7 * DAY, ("지난 주", "이번 주", "다음 주")[offset + 1]

    def month_start(delta):
        years, month = divmod(today.month - 1 + delta, 12)
        return dt.datetime(today.year + years, month + 1, 1)

    return month_start(offset), month_start(offset + 1), ("지난 달", "이번 달", "다음 달")[offset + 1]


def _period(instruction: str, now: dt.datetime, previous: dt.datetime | None):
    instruction = DEADLINE.sub("", instruction)
    matches = list(PERIOD.finditer(instruction))
    if UNKNOWN.search(PERIOD.sub(" ", instruction)):
        raise ValueError
    if not matches:
        return None, None, "전체 기간"
    first, last = matches[0], matches[-1]
    prefix, suffix = instruction[:first.start()].rstrip(), instruction[last.end():].lstrip()
    through_now = re.match(r"^(?:~|～|–|—|-|to\s+|through\s+|until\s+)\s*(?:지금|현재|now\b)", suffix, re.I)
    if (not through_now and QUALIFIER.match(suffix)) or re.search(r"[~～–—]$", prefix):
        raise ValueError
    if len(matches) > 1:
        if through_now or len(matches) != 2 or not RANGE.fullmatch(instruction[first.end():last.start()].strip()):
            raise ValueError
        if any(m["previous"] or m["rolling"] for m in matches):
            raise ValueError
    if first["previous"]:
        if previous is None:
            return now - DAY, now, "첫 실행 · 최근 24시간"
        return min(previous, now), now, "지난 실행 이후"
    if first["rolling"]:
        return _rolling(first[0].lower(), now)

    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start, end, label = _calendar(first, today)
    if first is not last:
        _, end, other = _calendar(last, today)
        if end <= start:
            raise ValueError
        label += " ~ " + other
    elif through_now or suffix.startswith(("이후", "부터")) or re.search(r"\bsince$", prefix, re.I):
        end, label = now, label + "부터"
    elif suffix.startswith(("이전", "까지")) or re.search(r"\b(?:before|until|through)$", prefix, re.I):
        exclusive = suffix.startswith("이전") or re.search(r"\bbefore$", prefix, re.I)
        return None, min(start if exclusive else end, now), label + (" 이전" if exclusive else "까지")
    return min(start, now), min(end, now), label


def window(
    instruction: str, now: dt.datetime, previous: dt.datetime | None = None,
) -> tuple[dt.datetime | None, dt.datetime | None, str]:
    """Return [since, until) in local time. Include the final calendar day but never future mail."""
    try:
        return _period(instruction, now, previous)
    except (ValueError, OverflowError):
        raise sched.SchedError(HELP) from None
