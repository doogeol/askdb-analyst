"""일정 모아보기 (design-boards.md 5, T11): the read-only gathering of every dated item of every schedule block in the
wiki, its route, and the chat rule that the same module registers."""
from __future__ import annotations

import datetime as dt
import os
import time

import pytest
from starlette.testclient import TestClient

from askdb import schedule as S, web, wiki
from askdb.config import Project
from askdb.web_wiki_schedule import day_of

PORT, TOKEN = 8765, "tok"
BASE = f"http://127.0.0.1:{PORT}"
API = "/api/projects/shop/wiki/schedule"
TODAY = dt.date(2026, 3, 17)

LAUNCH = """제목: 3월 출시 준비
## 할 일
- 로그인 화면 시안 @김민수 #디자인 2026-03-20 !높음
- 결제 오류 수정 @이서연 #버그 2026-03-10~2026-03-14 40%
- 날짜 없는 카드
## 완료
- ◆ 출시 2026-03-31
- 끝난 일 2026-03-01
"""
PLAN = """## 1단계
- 설계 2026-03-02~2026-03-13 ^a
- 구현 2026-03-09~2026-03-27 60% <^a
"""


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    return p


def write(project, rel: str, body: str, front: str = "") -> None:
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(front + body, encoding="utf-8")


def seeded(project) -> None:
    front = "---\ntitle: 3월 출시\nstatus: draft\n---\n"
    write(project, "계획/3월 출시.md", f"{front}# 3월 출시\n\n앞 글\n\n```kanban\n{LAUNCH}```\n\n```python\nx = 1\n```\n\n"
                                      f"```timeline\n{PLAN}```\n")
    write(project, "회의/주간.md", "---\ntitle: 주간 회의\n---\n```kanban\n## a\n- 회의 준비 2026-03-18 @이서연 #회의\n```\n")
    write(project, "계획/버린 계획.md", "---\ntitle: 버린 계획\nstatus: rejected\n---\n```kanban\n## a\n- 버림 2026-03-18\n```\n")
    write(project, "index.md", "---\ntitle: 목차\n---\n```kanban\n## a\n- 목차 2026-03-18\n```\n")
    write(project, "계획/비밀.md", "---\ntitle: 비밀 점검\n---\n```kanban\n## a\n- password = hunter2hunter2 점검 2026-03-20 @김민수\n```\n")


def test_gather_lists_every_dated_item_with_the_way_back(project):
    seeded(project)
    got = S.gather(project, TODAY)
    rows = got["items"]
    assert got["today"] == "2026-03-17" and got["truncated"] is False
    paths = {r["path"] for r in rows}
    assert paths == {"계획/3월 출시.md", "회의/주간.md", "계획/비밀.md"}                 # not the index, not the rejected page
    first = next(r for r in rows if r["title"] == "로그인 화면 시안")
    assert first == {"path": "계획/3월 출시.md", "note": "3월 출시", "block": 0, "line": 9, "item": 0, "lang": "kanban",
                     "board": "3월 출시 준비", "title": "로그인 화면 시안", "status": "할 일", "done": False, "overdue": False,
                     "start": None, "end": "2026-03-20", "assignees": ["김민수"], "labels": ["디자인"], "priority": "high",
                     "progress": None, "milestone": False}
    assert not any(r["title"] == "날짜 없는 카드" for r in rows)                          # undated cards are not gathered
    late = next(r for r in rows if r["title"] == "결제 오류 수정")
    assert late["overdue"] is True and late["progress"] == 40 and late["item"] == 1 and late["start"] == "2026-03-10"
    done = next(r for r in rows if r["title"] == "끝난 일")
    assert done["done"] is True and done["overdue"] is False and done["status"] == "완료"
    ms = next(r for r in rows if r["title"] == "출시")
    assert ms["milestone"] is True and ms["item"] == 3
    build = next(r for r in rows if r["title"] == "구현")
    assert build["lang"] == "timeline" and build["block"] == 1 and build["status"] == "진행 중" and build["board"] == ""
    assert next(r for r in rows if r["title"] == "설계")["status"] == "예정"          # not started on its own days, not done
    assert [r["end"] for r in rows] == sorted(r["end"] for r in rows)                      # by end, then path, line
    facets = got["facets"]
    assert facets["folders"] == ["계획", "회의"] and facets["assignees"] == ["김민수", "이서연"]
    assert facets["labels"] == ["디자인", "버그", "회의"]
    assert set(facets["statuses"]) == {"할 일", "완료", "진행 중", "예정", "a"} and len(facets["statuses"]) == 5


def test_the_line_is_the_fence_as_the_editor_numbers_it(project):
    """1-based, over the file's own text (front matter included): `[data-line]` of the editor."""
    seeded(project)
    text = (project.wiki / "계획/3월 출시.md").read_text(encoding="utf-8").split("\n")
    rows = [r for r in S.gather(project, TODAY)["items"] if r["path"] == "계획/3월 출시.md"]
    assert {r["line"] for r in rows if r["lang"] == "kanban"} == {9}
    assert text[9 - 1] == "```kanban"
    timeline = next(r["line"] for r in rows if r["lang"] == "timeline")
    assert text[timeline - 1] == "```timeline"
    plain = "```kanban\n## a\n- x 2026-03-01\n```\n"
    write(project, "회의/무머리.md", plain)
    assert next(r for r in S.gather(project, TODAY)["items"] if r["path"] == "회의/무머리.md")["line"] == 1


def test_titles_names_and_labels_are_redacted(project):
    seeded(project)
    rows = S.gather(project, TODAY)["items"]
    secret = next(r for r in rows if r["path"] == "계획/비밀.md")
    assert "hunter2hunter2" not in secret["title"] and wiki.MASK in secret["title"] and secret["note"] == "비밀 점검"
    write(project, "회의/비밀2.md", "```kanban\n## a\n- x @password=hunter2hunter2 #password=hunter2hunter2 2026-03-20\n```\n")
    row = next(r for r in S.gather(project, TODAY)["items"] if r["path"] == "회의/비밀2.md")
    assert "hunter2hunter2" not in str(row)


def test_the_folder_filter(project):
    seeded(project)
    only = S.gather(project, TODAY, "회의")
    assert {r["path"] for r in only["items"]} == {"회의/주간.md"} and only["facets"]["folders"] == ["회의"]
    write(project, "계획/2026/하위.md", "```kanban\n## a\n- 아래 2026-03-19\n```\n")
    under = S.gather(project, TODAY, "계획")
    assert "계획/2026/하위.md" in {r["path"] for r in under["items"]} and "회의/주간.md" not in {r["path"] for r in under["items"]}
    assert S.gather(project, TODAY, "계획/")["items"] == under["items"]
    assert S.gather(project, TODAY, "없는폴더")["items"] == []
    assert S.gather(project, TODAY, "계")["items"] == []                                   # a folder name, not a prefix


def test_the_cap_marks_the_answer_truncated(project, monkeypatch):
    write(project, "회의/많이.md", "```kanban\n## a\n" + "".join(f"- {n} 2026-03-{n % 28 + 1:02d}\n" for n in range(40)) + "```\n")
    monkeypatch.setattr(S, "MAX_GATHER", 5)
    got = S.gather(project, TODAY)
    assert got["truncated"] is True and len(got["items"]) == 5
    assert [r["end"] for r in got["items"]] == sorted(r["end"] for r in got["items"])


def test_nothing_to_gather(project):
    assert S.gather(project, TODAY) == {"today": "2026-03-17", "truncated": False, "items": [],
                                        "facets": {"folders": [], "assignees": [], "labels": [], "statuses": []}}


def test_three_hundred_notes_in_under_a_second(project):
    for n in range(300):
        write(project, f"대량/노트{n:03d}.md", f"---\ntitle: 노트 {n}\n---\n# 노트\n\n```kanban\n## 할 일\n" +
              "".join(f"- 카드 {n}-{k} @k #l 2026-03-{(n + k) % 28 + 1:02d} !높음\n" for k in range(5)) + "```\n\n본문 " * 20)
    best = min(_timed(project) for _ in range(3))
    # a Windows runner reads 300 files through a virus scanner and runs the Python slower: 10 s there, 1 s elsewhere
    assert S.gather(project, TODAY)["items"] and best < (10.0 if os.name == "nt" else 1.0), best


def _timed(project) -> float:
    start = time.perf_counter()
    got = S.gather(project, TODAY)
    assert len(got["items"]) == 1500
    return time.perf_counter() - start


def test_the_calendar_day_is_the_browsers_only_near_this_pcs():
    now = dt.date(2026, 3, 17)
    assert day_of("2026-03-17", now) == now and day_of("2026-03-18", now) == dt.date(2026, 3, 18)
    assert day_of("2026-03-16", now) == dt.date(2026, 3, 16)
    for far in ("2026-03-19", "2025-03-17", "2026-02-30", "내일", "", None, "2026-3-17"):
        assert day_of(far, now) == now


def test_the_route_is_get_only_signed_in_and_redacted(project):
    seeded(project)
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        assert c.get(API + f"?today={dt.date.today().isoformat()}").status_code in (401, 403)     # no sign-in
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        today = dt.date.today().isoformat()
        got = c.get(API, params={"today": today})
        assert got.status_code == 200
        data = got.json()
        assert data["today"] == today and {"items", "facets", "truncated"} <= set(data)
        assert data["items"][0].keys() == {"path", "note", "block", "line", "item", "lang", "board", "title", "status", "done",
                                           "overdue", "start", "end", "assignees", "labels", "priority", "progress", "milestone"}
        assert "hunter2hunter2" not in got.text
        far = c.get(API, params={"today": "2001-01-01"}).json()
        assert far["today"] == today                                                        # not within a day: this PC's own
        assert {r["path"] for r in c.get(API, params={"folder": "회의"}).json()["items"]} == {"회의/주간.md"}
        assert c.get(API, params={"folder": "가" * 401}).status_code == 400
        assert c.post(API, json={}, headers={"Origin": BASE}).status_code == 405
        assert c.get("/api/projects/nothere/wiki/schedule").status_code == 404
        hooks = c.app.state.ctx
        assert S.extra_hook in hooks.extra_hooks and S.extra_hook in hooks.plain_hooks
