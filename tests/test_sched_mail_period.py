"""Mail periods are local, half-open and separate from the job's execution time."""
from datetime import datetime as dt, timedelta

import pytest

from askdb import sched
from askdb.sched_mail_period import window


NOW = dt(2026, 1, 2, 7, 3, 5)  # Friday, previous Monday is in December.


@pytest.mark.parametrize("instruction", [
    "메일 내용을 요약해 줘", "매일 아침 7시에 메일 요약", "평일 오전 07:00에 받은 메일 보고",
    "지난 회의에서 논의한 이슈와 회신 기한, 최근 메일 10건 정리", "24시간마다 메일 요약",
    "Summarize my emails at 7 am every weekday", "전체 기간 메일에서 7일 이내 회신 요청 찾기",
])
def test_schedule_and_non_period_numbers_do_not_limit_mail(instruction):
    assert window(instruction, NOW, NOW - timedelta(days=1)) == (None, None, "전체 기간")


@pytest.mark.parametrize(("instruction", "start", "stop"), [
    ("매일 아침 7시에 오늘 받은 메일 요약", dt(2026, 1, 2), NOW),
    ("메일 어제자 정리", dt(2026, 1, 1), dt(2026, 1, 2)),
    ("그제 받은 메일 보고", dt(2025, 12, 31), dt(2026, 1, 1)),
    ("어제부터 오늘까지 수신한 메일", dt(2026, 1, 1), NOW),
    ("이번주 메일", dt(2025, 12, 29), NOW),
    ("지난 주에 받은 메일들", dt(2025, 12, 22), dt(2025, 12, 29)),
    ("이번 달 메일 목록", dt(2026, 1, 1), NOW),
    ("지난달 회신할 메일", dt(2025, 12, 1), dt(2026, 1, 1)),
    ("Yesterday's email digest", dt(2026, 1, 1), dt(2026, 1, 2)),
    ("Emails from last week", dt(2025, 12, 22), dt(2025, 12, 29)),
    ("summarize emails this month", dt(2026, 1, 1), NOW),
    ("2024년 2월 29일에 받은 메일", dt(2024, 2, 29), dt(2024, 3, 1)),
    ("2025-12-01~2025-12-10 메일", dt(2025, 12, 1), dt(2025, 12, 11)),
    ("2025.12.31.부터 2026.1.1.까지 메일", dt(2025, 12, 31), dt(2026, 1, 2)),
    ("2025/12/31 이후 받은 메일", dt(2025, 12, 31), NOW),
    ("from 2025-12-30 to 2026-01-08", dt(2025, 12, 30), NOW),
    ("2026-02-03에 받은 메일", NOW, NOW),
])
def test_calendar_windows(instruction, start, stop):
    since, until, label = window(instruction, NOW)
    assert (since, until) == (start, stop)
    assert label and label != "전체 기간"


@pytest.mark.parametrize(("instruction", "delta"), [
    ("지난 24시간 동안 받은 메일을 주제별로 요약해 줘.", timedelta(hours=24)),
    ("최근3일 메일을 요약해 줘.", timedelta(days=3)),
    ("최근 2주간 받은 메일", timedelta(weeks=2)),
    ("Summarize emails in the last 24 hours", timedelta(hours=24)),
    ("past 7 days of email", timedelta(days=7)),
    ("last 2 weeks", timedelta(weeks=2)),
])
def test_rolling_windows_keep_time_of_day(instruction, delta):
    assert window(instruction, NOW)[:2] == (NOW - delta, NOW)


def test_months_use_calendar_boundaries_in_a_leap_year():
    assert window("지난 달 메일", dt(2024, 3, 4, 7))[:2] == (dt(2024, 2, 1), dt(2024, 3, 1))


@pytest.mark.parametrize("instruction", ["지난 실행 이후 메일", "지난번 실행 뒤 메일", "emails since the last run"])
def test_since_previous_successful_run(instruction):
    previous = dt(2025, 11, 3, 8, 3)
    assert window(instruction, NOW, previous)[:2] == (previous, NOW)
    assert window(instruction, NOW) == (NOW - timedelta(days=1), NOW, "첫 실행 · 최근 24시간")
    assert window(instruction, NOW, NOW + timedelta(hours=4))[:2] == (NOW, NOW)


@pytest.mark.parametrize("instruction", [
    "2026-02-30 메일", "2026년 13월 1일 메일", "지난 0시간 메일", "최근 -1일 메일",
    "지난 3영업일 동안 수신한 메일", "이번 분기 메일", "최근 9999999999999999999일 메일",
    "2025-12-20 ~ 2025-12-01 메일", "2025-12-03~잘못된날짜", "어제와 그제 메일",
    "지난 주 금요일에 받은 편지", "어제 오후 3시부터 받은 메일", "2026-01-01 13:00 이후 메일",
    "emails from last quarter", "last six months", "2025-13-1 ~ 2026-01-01",
])
def test_invalid_or_unsupported_explicit_period_never_reads_all_mail(instruction):
    with pytest.raises(sched.SchedError, match="지난 24시간"):
        window(instruction, NOW)


@pytest.mark.parametrize(("instruction", "delta"), [
    ("최근 일주일 동안의 메일", timedelta(days=7)),
    ("지난 하루 메일 요약", timedelta(days=1)),
    ("지난 한 주간 수신한 메일", timedelta(days=7)),
    ("24시간 동안 받은 메일을 정리해 줘", timedelta(hours=24)),
    ("7일간의 메일", timedelta(days=7)),
    ("지난 이틀 동안 받은 메일", timedelta(days=2)),
    ("Summarize the past week of email", timedelta(days=7)),
])
def test_common_duration_words(instruction, delta):
    assert window(instruction, NOW)[:2] == (NOW - delta, NOW)


@pytest.mark.parametrize(("instruction", "start", "stop"), [
    ("2025. 12. 26. ~ 2025. 12. 31. 받은 메일", dt(2025, 12, 26), dt(2026, 1, 1)),
    ("2025년 12월 31일부터 2026년 1월 1일까지", dt(2025, 12, 31), dt(2026, 1, 2)),
    ("2025-12-31까지의 메일", None, dt(2026, 1, 1)),
    ("2025-12-31 이전의 메일", None, dt(2025, 12, 31)),
    ("이메일 since 2025-12-31", dt(2025, 12, 31), NOW),
    ("지난 24시간 동안 받은 메일 중 오늘까지 회신해야 할 일", NOW - timedelta(days=1), NOW),
    ("어제 받은 메일을 요약하고 내일이 마감인 일을 표시", dt(2026, 1, 1), dt(2026, 1, 2)),
    ("금주 받은 메일", dt(2025, 12, 29), NOW),
    ("전일 메일 요약", dt(2026, 1, 1), dt(2026, 1, 2)),
])
def test_explicit_calendar_bounds_and_reply_deadlines(instruction, start, stop):
    assert window(instruction, NOW)[:2] == (start, stop)


@pytest.mark.parametrize("instruction", [
    "받은 메일 중 내일까지 회신할 일", "매주 월요일 아침 7시 메일", "이번 주제는 메일 요약",
    "버그제보 메일 모아 줘", "금주령 관련 이메일", "지난 주문 메일", "전일제 근무 메일",
])
def test_non_temporal_homographs_and_due_dates(instruction):
    assert window(instruction, NOW) == (None, None, "전체 기간")


@pytest.mark.parametrize("instruction", [
    "2025년 2월", "last Friday's mail", "이번 주말", "최근 3개월", "12/17/2026 메일",
    "2026-01-01T00:30 메일", "지난해 12월 1일 메일", "일주일 전부터 메일",
    "2025-01-01 이후 2주간 받은 메일", "last 2 business days", "내달 3일 메일",
    "2025-06-01 to sometime", "yesterday morning emails", "최근 1.5일 메일",
])
def test_unclear_dates_are_not_silently_reinterpreted(instruction):
    with pytest.raises(sched.SchedError, match="지난 24시간"):
        window(instruction, NOW)


@pytest.mark.parametrize("instruction", [
    "12/20 ~ 12/25 메일", "지지난달 메일", "지지난주 메일", "이번 달 초 메일",
    "2026년 1월 1일 ~ 2026년 1월 2일 오후 3시까지", "최근 3일 전의 메일",
    "2025년 12월 31일에서 1월", "지난 달 15일까지 받은 메일", "12월에 받은 메일",
    "지난주부터 이틀 전까지 받은 메일", "올해 메일", "2025-01~2025-12 메일",
    "last month's first week", "between June 1 and June 3", "2025-12-01 ~ 2025-12-03 제외",
])
def test_do_not_default_a_partial_range_or_an_exclusion_to_a_different_filter(instruction):
    with pytest.raises(sched.SchedError, match="어제 받은 메일"):
        window(instruction, NOW)


@pytest.mark.parametrize(("instruction", "start", "stop"), [
    ("메일을 요약해줘.\n- 지난 24시간 기준\n- 회신이 필요한 업무 포함", NOW - timedelta(days=1), NOW),
    ("지난 실행 시점 이후 받은 메일 정리", dt(2025, 11, 30, 12, 5), NOW),
    ("지난 한 시간 동안의 메일", NOW - timedelta(hours=1), NOW),
    ("어제 수신한 메일 중 오늘 오전 10시까지 회신해야 하는 일", dt(2026, 1, 1), dt(2026, 1, 2)),
    ("오늘부터 지금까지", dt(2026, 1, 2), NOW),
    ("지난달부터 오늘까지", dt(2025, 12, 1), NOW),
    ("지난 1주일간", NOW - timedelta(days=7), NOW),
])
def test_many_ways_to_describe_the_same_receive_window(instruction, start, stop):
    assert window(instruction, NOW, dt(2025, 11, 30, 12, 5))[:2] == (start, stop)


@pytest.mark.parametrize(("instruction", "start", "stop"), [
    ("어제 ~ 지금까지 받은 메일", dt(2026, 1, 1), NOW),
    ("Summarize the past 24h of emails", NOW - timedelta(hours=24), NOW),
    ("Summarize the last 7 days of email", NOW - timedelta(days=7), NOW),
    ("2025-12-31 to now", dt(2025, 12, 31), NOW),
    ("메일 수신 기간 20251229~20260101", dt(2025, 12, 29), dt(2026, 1, 2)),
])
def test_short_date_notation(instruction, start, stop):
    assert window(instruction, NOW)[:2] == (start, stop)


@pytest.mark.parametrize("instruction", [
    "20260231 메일", "past 1.5 days", "최근 N일", "지난 2주 중 첫날", "past 2 minutes",
    "어제부터 다음 영업일까지", "마지막 동기화 이후 수신한 메일",
])
def test_malformed_or_unsupported_anchor_requires_help(instruction):
    with pytest.raises(sched.SchedError, match="지난 24시간"):
        window(instruction, NOW)


@pytest.mark.parametrize(("instruction", "start", "stop"), [
    ("받은 메일을 정리하고 내일 회신할 일 표시", None, None),
    ("어제 받은 메일 중 오늘 회신할 일", dt(2026, 1, 1), dt(2026, 1, 2)),
    ("지난 24시간 메일 중 금일 답장이 필요한 건", NOW - timedelta(days=1), NOW),
    ("받은 메일 중 오늘 오전 10시에 처리해야 하는 일", None, None),
    ("오늘 메일 요약", dt(2026, 1, 2), NOW),
    ("내일 받은 메일 요약", NOW, NOW),
    ("오늘 회신한 메일 정리", dt(2026, 1, 2), NOW),
    ("오늘 답장 받은 메일 정리", dt(2026, 1, 2), NOW),
])
def test_action_deadlines_do_not_replace_receive_dates(instruction, start, stop):
    assert window(instruction, NOW)[:2] == (start, stop)


def test_ambiguous_reply_dates_still_require_a_single_period():
    with pytest.raises(sched.SchedError):
        window("어제 받은 메일 중 오늘 회신한 메일 정리", NOW)
