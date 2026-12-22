"""Research settings, connection consent and new-chat selection in the actual composer, without an AI account."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402


@pytest.fixture
def page(tmp_path, monkeypatch):
    from askdb import chats, research
    from askdb.config import Project
    from askdb.model import sync

    monkeypatch.setenv("ASKDB_MAX_ASKS", "20")
    config = tmp_path / "config"
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(config))
    research.save_settings({"concurrency": 4})
    project = Project(tmp_path / "ws/p")
    project.init()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "memo.md").write_text("# 조사 자료\n월별 매출 현황", encoding="utf-8")
    project.save({"sources": [{"name": "manual", "type": "folder", "path": str(docs)}]})
    sync(project, pull=False, quick=True)
    cid = chats.ChatStore(project).create("chat", None, "조사 진행 확인")["id"]
    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no browser: {error}")
        server, url = note_server.start(project.root.parent, config, tmp_path / "fake.log")
        try:
            tab = browser.new_page(viewport={"width": 1720, "height": 960})
            tab.set_default_timeout(6000)
            errors = []
            tab.on("pageerror", lambda error: errors.append(str(error)))
            yield tab, url.split("#")[0] + "#/p/ask/", cid
            assert not errors
        finally:
            browser.close()
            server.terminate()
            server.wait(10)


def test_failed_item_displays_its_own_count_and_retry_button(page):
    tab, url, cid = page
    questions = [{"id": f"q{i}", "text": f"매출 {i}", "status": "done"} for i in range(1, 9)]
    questions[1].update(status="failed", error="조사 결과를 받지 못했습니다.", retries=2)
    view = {"id": "r1", "chat": cid, "question": "매출 조사", "phase": "done", "phase_label": "완료",
            "status": "done", "progress": {"research": [8, 8]}, "plan": {"questions": questions}}
    tab.route("**/research?chat=*", lambda route: route.fulfill(json={"items": [view], "mode": True}))
    tab.goto(url + cid)
    card = tab.locator(".rs-card")
    sync_api.expect(card).to_contain_text("성공 7 · 실패 1")
    sync_api.expect(card).not_to_contain_text("조사 8/8")
    row = card.locator('.rs-q[data-status="failed"]')
    sync_api.expect(row).to_contain_text("재시도 2회")
    sync_api.expect(row.locator("[data-key=rs-r1-redo-q2]")).to_be_visible()


@pytest.mark.parametrize("align", [False, True])
def test_research_card_settings_and_connection_consent(page, align):
    tab, url, cid = page
    view = {"id": "r1", "chat": cid, "question": "매출 조사", "phase": "research", "phase_label": "조사 중",
            "status": "running", "connection": "claude_code", "connection_name": "Claude Code",
            "model": "sonnet", "effort": "high", "last_activity": "자료 조회",
            "plan": {"questions": [{"id": "q2", "text": "월별 매출", "status": "running"}]}}
    tab.route("**/research?chat=*", lambda route: route.fulfill(json={"items": [view], "mode": True}))
    writes = []

    def capture(request):
        if request.method == "PUT" and request.url.endswith("/api/research/settings"):
            writes.append(("settings", request.post_data_json["concurrency"]))
        if request.method == "PATCH" and "/api/connections/" in request.url:
            writes.append((request.url.rsplit("/", 1)[-1], request.post_data_json))

    tab.on("request", capture)
    tab.goto(url + cid)
    card = tab.locator('.rs-card[data-status="running"]')
    info = card.locator("[data-key=rs-connection-info]")
    sync_api.expect(info).to_be_visible()
    for label in ("Claude Code", "sonnet", "추론 높음"):
        assert label in info.inner_text()
    card.locator("[data-key=rs-r1-gear]").click()
    dialog = tab.locator("#dlg")
    save = dialog.get_by_role("button", name="저장", exact=True)
    workers = dialog.locator("#rs-set-concurrency")
    sync_api.expect(workers).to_have_value("4")
    assert workers.get_attribute("max") == "16"
    workers.fill("17")
    save.click()
    sync_api.expect(workers).to_have_attribute("aria-invalid", "true")
    assert not writes
    workers.fill("16")
    consent = dialog.locator("[data-key=rs-align-limit]")
    sync_api.expect(consent).to_be_visible()
    assert not consent.is_checked()
    assert "모든 프로젝트" in dialog.inner_text()
    consent.check()
    workers.fill("15")
    assert not consent.is_checked()
    workers.fill("16")
    if align:
        consent.check()
    save.click()
    sync_api.expect(dialog).to_be_hidden()
    expected = [("settings", 16)]
    if align:
        expected.append(("claude_code", {"limit": 16}))
    assert writes == expected
    card.locator("[data-key=rs-r1-gear]").click()
    sync_api.expect(workers).to_be_visible()
    sync_api.expect(workers).to_have_value("16")
    sync_api.expect(consent).to_be_visible(visible=not align)


@pytest.mark.parametrize("refuse,purpose", [(False, False), (True, False), (False, True)])
def test_draft_saves_chosen_connection_model_and_effort_before_research(page, refuse, purpose):
    tab, url, _ = page
    events = []
    question = "월별 매출 현황을 조사해 줘"
    error = "선택한 조사 연결을 저장하지 못했습니다"

    def connections(route):
        response = route.fetch()
        data = response.json()
        if purpose:
            data["purposes"]["chat"] = {"connection": "opencode", "model": "mock-llm", "effort": "low"}
        mock = next(c for c in data["connections"] if c["connection"] == "opencode")
        mock.update(enabled=True, level="ok", level_chip="사용 가능", ready=True, name="조사용 모델",
                    app=False, default=False, limit=3, limit_effective=3)
        route.fulfill(response=response, json=data)

    def chat(route):
        if route.request.method != "PATCH":
            route.continue_()
            return
        cid = route.request.url.rsplit("/", 1)[-1]
        events.append(("save", cid, route.request.post_data_json))
        if refuse:
            route.fulfill(status=409, json={"error": error})
        else:
            route.fulfill(json={})

    def start(route):
        body = route.request.post_data_json
        events.append(("start", body["chat"], body["question"]))
        route.fulfill(json={"research": {"id": "r1", "chat": body["chat"], "question": question,
                                         "status": "running", "phase": "research"}})

    catalog = {"backend": "opencode", "supported": True, "variants_known": True,
               "default": {"resolved": "mock-llm"}, "models": [{"id": "mock-llm", "variants": ["low", "high"]}]}
    tab.route("**/api/connections", connections)
    tab.route("**/api/connections/opencode/models", lambda route: route.fulfill(json=catalog))
    tab.route("**/api/projects/p/chats/*", chat)
    tab.route("**/api/projects/p/research", start)
    tab.goto(url + "new")
    if not purpose:
        tab.locator("[data-key=pick-model]:visible").click()
        tab.locator("[data-key=opt-opencode-mock-llm]").click()
    tab.locator("[data-key=pick-effort]:visible").click()
    tab.locator("[data-key=eff-high]").click()
    if not refuse:
        tab.locator(".scope-pick:visible").click()
        tab.locator('.scope-list input[value="s:manual"]').check()
        tab.locator("#dlg[open]").get_by_role("button", name="적용", exact=True).click()
    tab.locator("[data-key=research]").click()
    tab.locator("#question").fill(question)
    if refuse:
        tab.locator("[data-key=send]").click()
        tab.get_by_text(error, exact=True).wait_for()
        sync_api.expect(tab.locator("#question")).to_have_value(question)
    else:
        with tab.expect_response("**/api/projects/p/research"):
            tab.locator("[data-key=send]").click()
    cid = events[0][1]
    assert cid and cid != "new"
    expected = [("save", cid, {"connection": "opencode", "model": "mock-llm", "effort": "high"})]
    if not refuse:
        expected.insert(0, ("save", cid, {"scope": ["s:manual"]}))
        expected.append(("start", cid, question))
    assert events == expected


@pytest.mark.parametrize("source", ["chat", "purpose", "blocked"])
def test_composer_uses_selected_claude_instead_of_app_default(page, tmp_path, source):
    from askdb import chats
    from askdb.config import Project

    tab, url, cid = page
    picked = {"connection": "claude_code", "model": "sonnet", "effort": None}
    if source != "purpose":
        chats.ChatStore(Project(tmp_path / "ws/p")).update(cid, **picked)
    blocked = source == "blocked"

    def status(route):
        response = route.fetch()
        data = response.json()
        data["ai"].update(backend="opencode", label="OpenCode", model_label="global", ready=blocked,
                          destination="OpenCode에 전송됩니다.", reason="기본 연결을 사용할 수 없습니다.")
        route.fulfill(response=response, json=data)

    def cards(route):
        response = route.fetch()
        data = response.json()
        data["default"] = "opencode"
        data["purposes"]["chat"] = picked if source == "purpose" else None
        for card in data["connections"]:
            card["default"] = card["connection"] == "opencode"
            if card["connection"] == "claude_code":
                card.update(name="Claude Code", enabled=True, ready=not blocked, level="check" if blocked else "ok",
                            reason="선택한 연결에 로그인이 필요합니다." if blocked else None,
                            destination="선택한 앱을 통해 전송됩니다.")
            if card["connection"] == "opencode":
                card.update(name="OpenCode", enabled=True, ready=blocked, level="ok" if blocked else "check")
        route.fulfill(response=response, json=data)

    tab.route("**/api/status", status)
    tab.route("**/api/connections", cards)
    tab.goto(url + cid)
    sync_api.expect(tab.locator("[data-key=pick-model]:visible")).to_contain_text("Claude Code")
    assert "앱 기본" in tab.locator("#sb-ai").text_content()
    assert "OpenCode" in tab.locator("#sb-ai").get_attribute("data-tip")
    if blocked:
        sync_api.expect(tab.locator("#question")).to_be_disabled()
        sync_api.expect(tab.locator(".composer-why")).to_contain_text("선택한 연결에 로그인이 필요합니다")
    else:
        sync_api.expect(tab.locator("#question")).to_be_enabled()
        sync_api.expect(tab.locator(".composer-why")).not_to_contain_text("기본 연결을 사용할 수 없습니다")
    tab.locator("[data-key=note-info]").click()
    tab.get_by_text("선택한 앱을 통해 전송됩니다.", exact=False).wait_for()
    detail = tab.get_by_text("선택한 앱을 통해 전송됩니다.", exact=False).inner_text()
    assert "Claude Code" in detail and "OpenCode" not in detail
