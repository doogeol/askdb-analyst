"""Chat and research timing in the actual conversation and status bar, with deterministic progress responses."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402


@pytest.fixture
def page(tmp_path):
    from askdb import chats
    from askdb.config import Project

    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no browser: {error}")
        project = Project(tmp_path / "ws/p")
        project.init()
        cid = chats.ChatStore(project).create("chat", None, "조사 진행 확인")["id"]
        server, url = note_server.start(project.root.parent, tmp_path / "config", tmp_path / "fake.log")
        try:
            tab = browser.new_page(viewport={"width": 1440, "height": 920})
            tab.set_default_timeout(8000)
            yield tab, url.split("#")[0] + f"#/p/ask/{cid}", cid
        finally:
            browser.close()
            server.terminate()
            server.wait(10)


def test_elapsed_time_is_not_an_error_for_research(page):
    tab, url, cid = page
    errors = []
    tab.on("pageerror", lambda error: errors.append(str(error)))
    silent = "응답 없음 4분째"
    view = {"id": "r1", "chat": cid, "question": "매출 조사", "phase": "research", "status": "running",
            "phase_label": "조사 중", "last_activity": "자료 조회", "live": {"line": "하위 질문 1/2"},
            "perf": {"line": "기타 76% · DB 24%", "wall_ms": 10000, "busy_ms": 20000, "summed_ms": 20000,
                     "cats": [{"key": "app", "total_ms": 15200, "share": 76}, {"key": "db", "total_ms": 4800, "share": 24}],
                     "app_steps": [{"key": "mcp_ready", "count": 3, "total_ms": 15000},
                                   {"key": "ext__private.sql", "count": 1, "total_ms": 200}]},
            "plan": {"questions": [{"id": "q2", "text": "월별 매출", "status": "running"}]},
            "watch": [{"qid": "q2", "label": "월별 매출", "line": f"{silent} · 원인 추정: DB 조회가 끝나지 않음"}]}
    failed = {"id": "r2", "chat": cid, "question": "이전 조사", "phase": "research", "status": "failed",
              "error": "데이터베이스 연결이 끊겼습니다."}
    run = {"kind": "research", "id": "investigation", "text": "예상 6분 · 경과 4:00", "basis": "지난 기록",
           "silent_text": silent, "actions": ["stop", "skip", "wait"], "reason": "응답 없음",
           "changes": [{"at": 240, "from": 180, "to": 360, "reason": "응답 없음"}]}
    runs = [run]
    tab.route("**/research?chat=*", lambda route: route.fulfill(json={"items": [view, failed], "mode": True}))
    tab.route("**/api/progress", lambda route: route.fulfill(json={"runs": runs}))
    tab.goto(url)
    card = tab.locator('.rs-card[data-status="running"]')
    card.wait_for()
    assert "하위 질문 1/2" in card.inner_text() and "월별 매출" in card.inner_text()
    assert card.locator("[data-key=rs-r1-stop]").is_visible()
    assert card.locator("[data-key=rs-r1-write-now]").is_visible()
    assert "데이터베이스 연결이 끊겼습니다." in tab.locator('.rs-card[data-status="failed"]').inner_text()
    assert tab.locator("[data-key=rs-r2-continue]").is_visible()
    assert not card.locator(".rs-watch, [data-key*=skip], [data-key*=retry]").count()
    for words in ("응답 없음", "원인 추정", "DB 조회가 끝나지 않음", "건너뛰기", "다시 시도"):
        assert words not in card.text_content()

    card.locator(".pf-toggle").click()
    panel = card.locator(".pf-panel")
    panel.wait_for()
    assert "실제 경과 시간 10초" in panel.inner_text() and "작업 시간 합계 20초" in panel.inner_text()
    assert "앱 내부 처리 세부 내역" in panel.inner_text() and "조회 도구 서버 준비" in panel.inner_text()
    assert "기타 처리" in panel.inner_text() and "private" not in panel.text_content()
    card.locator(".pf-toggle").click()

    pill = tab.locator("#sb-eta")
    pill.click()
    row = tab.locator("[data-key=eta-investigation]")
    assert row.locator("[data-key=eta-stop-investigation]").is_visible()
    assert run["text"] in row.inner_text()
    assert not row.locator("[data-key*=skip], [data-key*=wait]").count()
    assert "warn" not in pill.get_attribute("class").split()
    for content in (pill.get_attribute("title"), tab.locator(".eta-wrap").text_content(), row.text_content()):
        assert "응답 없음" not in content

    # The same period of silence on a different job still offers its own controls.
    runs.append(dict(run, id="other", kind="chat"))
    tab.locator("[data-key=eta-wait-other]").wait_for()
    assert silent in tab.locator("[data-key=eta-other]").inner_text()
    assert silent not in row.text_content()

    def stop(route):
        view.update(status="stopped", phase_label="중지")
        route.fulfill(json={"research": view})

    tab.route("**/research/r1/stop", stop)
    tab.locator("#eta-panel").get_by_role("button", name="닫기").click()
    with tab.expect_request("**/research/r1/stop") as stopping:
        card.locator("[data-key=rs-r1-stop]").click()
    assert stopping.value.method == "POST"
    tab.locator('[data-status="stopped"] [data-key=rs-r1-continue]').wait_for()
    assert not errors


@pytest.mark.parametrize("width", [1366, 390, 320])
def test_research_retries_distinguish_waiting_from_active_items(page, width):
    tab, url, cid = page
    tab.set_viewport_size({"width": width, "height": 840})
    questions = [{"id": "q1", "text": "월별 매출", "status": "running", "retries": 0, "retry_max": 3, "retry_waiting": True},
                 {"id": "q2", "text": "연간 수익", "status": "running", "retries": 1, "retry_max": 2, "retry_waiting": True},
                 {"id": "q3", "text": "지역별 주문", "status": "running", "retries": 1},
                 {"id": "q4", "text": "재고 변동", "status": "running", "retries": 3, "retry_max": 0, "retry_waiting": True}]
    workers = [{"key": q["id"], "label": q["text"], "state": "waiting", "state_word": "대기"} for q in questions[:2]]
    view = {"id": "r1", "chat": cid, "question": "매출 조사", "phase": "research", "status": "running",
            "phase_label": "조사 중", "workers": {"items": workers}, "plan": {"questions": questions}}
    tab.route("**/research?chat=*", lambda route: route.fulfill(json={"items": [view], "mode": True}))
    tab.goto(url)
    card = tab.locator(".rs-card")
    rows = card.locator(".rs-progress .rs-q")
    rows.first.wait_for()
    assert "재시도 대기 1/3" in rows.nth(0).inner_text()
    assert "재시도 대기 2/2" in rows.nth(1).inner_text() and "재시도 1회" not in rows.nth(1).inner_text()
    assert "재시도 1회" in rows.nth(2).inner_text() and rows.nth(2).locator(".spin").count() == 1
    assert rows.nth(3).locator(".chip").inner_text() == "재시도 대기"  # manual, no automatic retry counter
    assert rows.locator(".spin").count() == 1
    assert card.locator(".rs-crew-items li", has_text="재시도 대기").count() == 2
    assert card.inner_text().count("30초") == 1 and "한 번에 하나씩" in card.inner_text()
    assert card.locator("[data-key=rs-r1-stop]").is_visible()
    assert card.evaluate("el => el.scrollWidth <= el.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1")

    questions[0].update(retry_waiting=False, retries=1)
    questions[1].update(retry_waiting=False, retries=2, status="failed")
    questions[2].update(status="done")
    questions[3].update(retry_waiting=False, status="done")
    rows.filter(has_text="재시도 대기").first.wait_for(state="detached")
    assert "재시도 대기" not in card.inner_text() and "30초" not in card.inner_text()
    assert "조사 중" in rows.nth(0).inner_text() and "재시도 1회" in rows.nth(0).inner_text()
    assert "실패" in rows.nth(1).inner_text() and "재시도 2회" in rows.nth(1).inner_text()
    assert "완료" in rows.nth(2).inner_text() and "재시도 1회" in rows.nth(2).inner_text()


def test_chat_time_split_is_measured_and_compact(page):
    from datetime import datetime, timedelta, timezone
    import os
    from urllib.parse import urlsplit

    tab, url, cid = page
    errors = []
    tab.on("pageerror", lambda error: errors.append(str(error)))
    start = (datetime.now(timezone.utc) - timedelta(seconds=15)).isoformat()
    old = (datetime.now(timezone.utc) - timedelta(minutes=4)).isoformat()
    split = {"model": 12.0, "db": 2.0, "other": 1.0, "total": 15.0, "current": "db"}
    item = {"id": "e0000000001", "chat": cid, "question": "지난달 매출을 상품별로 정리해 줘",
            "phase": "model", "started_at": start, "queued_at": start, "last_activity": start,
            "phases": [["model", old]], "turn": 1, "queries": ["SELECT * FROM sales"],
            "time_split": split, "estimate": {"n": 5, "median": 25, "p80": 40},
            "perf": {"now": {"line": "지금: 모델 응답 기다리는 중"}, "wall_ms": 15000, "busy_ms": 15000,
                     "cats": [{"key": "db", "label": "DB", "count": 1, "total_ms": 2000}]}}
    finished = False

    def intercept(route):
        path = urlsplit(route.request.url).path
        if route.request.method != "GET" or not path.endswith(("/chats", f"/chats/{cid}")):
            route.continue_()
            return
        response = route.fetch()
        data = response.json()
        if path.endswith("/chats"):
            data["running"] = [] if finished else [item]
        elif "entries" in data:
            data["running"] = None if finished else item
            if finished:
                data["entries"] = [{"id": item["id"], "at": start, "question": item["question"], "text": "정리했습니다.",
                                    "timing": {"line": "걸린 시간 15초", "time_split": dict(split, current=None)}}]
                data["node"]["count"] = 1
        route.fulfill(response=response, json=data)

    tab.route("**/chats**", intercept)
    tab.goto(url)
    card = tab.locator(".steps-card")
    card.wait_for()
    graph = card.locator(".time-split")
    graph.wait_for(timeout=3500)
    assert "DB 조회 중" in card.inner_text()
    assert "모델 응답" not in card.inner_text() and "멈췄을 수도" not in card.inner_text()
    assert "예상 25초" in card.inner_text() and "0:15" in card.inner_text()
    assert not card.locator("progress").is_visible()
    assert card.locator("[data-key=pending-stop]").is_visible()
    assert all(label in graph.inner_text() for label in ("AI(LLM) 12초", "DB 2초", "기타 1초"))
    for width, height in [(1366, 850), (390, 844)]:
        tab.set_viewport_size({"width": width, "height": height})
        graph.scroll_into_view_if_needed()
        widths = graph.locator(".split-track > span").evaluate_all("xs => xs.map(x => x.getBoundingClientRect().width)")
        assert len(widths) == 3 and widths[0] / widths[2] == pytest.approx(12, abs=.1)
        assert widths[1] / widths[2] == pytest.approx(2, abs=.1)
        assert card.evaluate("el => el.scrollWidth <= el.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1")
        if directory := os.getenv("ASKDB_PROGRESS_SCREENSHOTS"):
            tab.screenshot(path=Path(directory) / f"screen-{width}.png")
            card.screenshot(path=Path(directory) / f"card-{width}.png")
    card.locator(".pf-toggle").click()
    card.locator(".pf-panel").wait_for()
    split["current"] = "model"
    tab.locator(".steps-head", has_text="AI 응답").wait_for()
    finished = True
    tab.reload()
    tab.locator("[data-key=e0000000001-how]").click()
    tab.locator(".time-split").wait_for()
    assert not tab.locator(".time-split [aria-current]").count()
    assert not errors
