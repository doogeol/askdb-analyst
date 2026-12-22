"""그림 읽기 that sat at '0/300' with no reason (release notes 0.8.7): every way a job can stand still is made
to happen with a fixture of 300 pictures and a fake model, and each must end in a state the card can say."""
import asyncio
import json
import os

import pytest

from askdb import backends, imgjob, imgread
from askdb.config import Project
from tests import imgsynth
from tests.fakemodel import FakeVision

TIMING = {"class": "timing", "description": "RESET 신호가 내려간 뒤 READY 가 올라가는 타이밍도입니다.",
          "structured": {"signals": [{"name": "RESET"}, {"name": "READY"}], "events": [], "arrows": [],
                         "params": [], "conditions": []}}
PNG = imgsynth.picture([("RESET READY", 6, 10)], 120, 60, seed=5)[0]
SUPPORT = {"ok": True, "reason": None, "connection": "OpenCode · corp/vision"}


@pytest.fixture
def pictures(tmp_path, monkeypatch):
    """A project with 300 listed pictures of 30 documents (10 each), all agreed. No warehouse: `uses` is the
    listing a sync would have made; the files are where the store keeps them."""
    project = Project(tmp_path / "p")
    folder = imgjob.folder(project)
    folder.mkdir(parents=True)
    listed = []
    for n in range(300):
        sha = f"{n:064x}"
        (folder / f"{sha}.png").write_bytes(PNG)
        listed.append({"sha": sha, "format": "png", "file": f"{sha}.png", "class": None, "words": "[]",
                       "source": "docs", "path": f"spec-{n // 10:02d}.pdf", "page": n % 10 + 1, "label": None,
                       "caption": None, "labels": None, "section_id": None, "status": "listed"})
    monkeypatch.setattr(imgjob, "uses", lambda project: listed)
    monkeypatch.setattr(imgjob, "context_of", lambda project, use: ({"caption": "", "where": use["path"], "words": []}, []))
    imgjob.agree(project, SUPPORT["connection"], all_docs=True, per_doc=60, endpoint="E")
    yield project
    imgjob.JOBS.pop(imgjob.key_of(project.root), None)
    imgjob.TRIALS.pop(imgjob.key_of(project.root), None)


def go(project, call, **kw):
    async def main():
        imgjob.JOBS[imgjob.key_of(project.root)] = {"state": "running", "done": 0, "total": 0, "failed": 0}
        await imgjob.run(project, call, "corp/vision", **kw)
    asyncio.run(main())
    return imgjob.state(project)


def view(project, support=SUPPORT, current=True):
    data = imgjob.consent(project)
    return imgjob.describe(imgjob.state(project), support, data, current, imgjob.plan(project, data)["counts"])


def raising(exc):
    calls = []

    async def call(prompt, sent):
        calls.append(sent)
        raise exc
    call.calls = calls
    return call


def test_the_cap_of_one_run_is_the_300_of_the_card(pictures):
    plan = imgjob.plan(pictures)
    assert plan["counts"]["pending"] == 300 and imgjob.PER_RUN == 300
    got = view(pictures)
    assert got["phase"] == "idle" and "300장" in got["reason"] and got["action"] == "start"


def test_progress_counts_each_picture_as_it_ends_and_names_the_one_being_read(pictures, monkeypatch):
    monkeypatch.setattr(imgjob, "PER_RUN", 6)
    fake = FakeVision(TIMING)
    gate = asyncio.Semaphore(0)
    ready = asyncio.Semaphore(0)
    seen = []

    async def call(prompt, sent):
        ready.release()
        await gate.acquire()
        return await fake(prompt, sent)

    async def main():
        imgjob.start(pictures, call, "corp/vision", endpoint=lambda: "E")
        for _ in range(imgjob.CONCURRENCY):  # planning 300 pictures may take longer on a busy runner
            await asyncio.wait_for(ready.acquire(), timeout=10)
        first = imgjob.state(pictures)
        seen.append((first, imgjob.describe(first, SUPPORT, imgjob.consent(pictures), True, {"pending": 6})))
        for n in range(1, 7):  # one answer at a time: the count follows each
            gate.release()
            for _ in range(500):
                if imgjob.state(pictures)["done"] >= n:
                    break
                await asyncio.sleep(0.01)
            seen.append((imgjob.state(pictures)["done"], None))
        while imgjob.running(pictures):
            await asyncio.sleep(0.01)

    asyncio.run(main())
    first, card = seen[0]
    assert first["state"] == "running" and first["done"] == 0 and first["total"] == 6
    assert len(first["current"]) == imgjob.CONCURRENCY and first["current"][0].startswith("spec-00.pdf · ")
    assert card["phase"] == "running" and card["title"] == "읽는 중 0/6" and "첫 그림의 답을" in card["reason"]
    assert any(line.startswith("지금 그림: spec-00.pdf") for line in card["lines"])
    assert [done for done, _ in seen[1:]] == [1, 2, 3, 4, 5, 6]  # it moved one picture at a time, not at the end
    end = imgjob.state(pictures)
    assert end["state"] == "done" and end["done"] == 6 and end["errors"] == 0
    saved = json.loads((pictures.local / imgjob.JOB_FILE).read_text(encoding="utf-8"))
    assert saved["state"] == "done" and saved["pid"] == os.getpid() and saved["done"] == 6


def test_the_same_failure_five_times_stops_with_its_words_and_keeps_the_pictures_to_read(pictures):
    call = raising(backends.BackendError("OpenCode가 답을 제출하지 않고 끝났습니다 (종료 코드 1)."))
    state = go(pictures, call, endpoint=lambda: "E")
    assert state["state"] == "failed" and state["kind"] == "connection"
    assert state["error"].startswith("같은 오류가 5번 이어져 멈췄습니다: OpenCode가 답을 제출하지")
    assert state["done"] <= imgjob.STREAK + imgjob.CONCURRENCY and len(call.calls) < 10  # not 300 tries
    assert imgjob.plan(pictures)["counts"]["pending"] == 300  # a failed transport keeps nothing: read again later
    assert imgjob.consent(pictures)["running"] is False
    card = view(pictures)
    assert card["phase"] == "connection" and "corp/vision" in card["reason"] and "5번" in card["reason"]
    assert card["action"] == "retry"


def test_a_model_that_refuses_pictures_stops_at_once_and_says_so(pictures):
    call = raising(backends.BackendError("모델 오류: image input is not supported for this model"))
    state = go(pictures, call, endpoint=lambda: "E")
    assert state["state"] == "failed" and state["kind"] == "no_images"
    assert state["error"].startswith(imgjob.NO_IMAGES) and len(call.calls) <= imgjob.CONCURRENCY
    card = view(pictures)
    assert card["phase"] == "connection" and "그림을 읽을 수 있는 모델이 아닙니다" in card["reason"]


def test_askdbs_own_refusal_of_an_app_is_a_model_that_cannot_take_pictures():
    kind, words = imgjob.classify(backends.BackendError(backends.NO_IMAGES_CONNECTION.format(label="앱")))
    assert kind == "no_images" and words.startswith(imgjob.NO_IMAGES)
    assert imgjob.classify(asyncio.TimeoutError())[0] == "timeout"
    assert imgjob.classify(ValueError("x"))[0] == "error"
    assert imgjob.classify(backends.BackendError("연결 테스트를 통과하지 않았습니다."))[0] == "connection"


def test_a_model_that_hangs_times_out_per_picture_and_stops_after_five(pictures, monkeypatch):
    monkeypatch.setattr(imgjob, "PICTURE_SECONDS", 0.05)

    async def call(prompt, sent):
        await asyncio.sleep(3600)

    state = go(pictures, call, endpoint=lambda: "E")
    assert state["state"] == "failed" and state["kind"] == "timeout" and "같은 오류가 5번" in state["error"]
    assert view(pictures)["phase"] == "failed" and view(pictures)["action"] == "retry"


def test_bad_answers_five_times_stop_and_are_read_again_next_time(pictures):
    state = go(pictures, FakeVision(TIMING, "refuse"), endpoint=lambda: "E")
    assert state["state"] == "failed" and state["kind"] == "answer" and "JSON 이 아닙니다" in state["error"]
    again = imgjob.consent(pictures)["again"]
    assert len(again) >= imgjob.STREAK and imgjob.plan(pictures)["counts"]["pending"] == 300


def test_failures_between_good_readings_never_stop_the_job(pictures, monkeypatch):
    monkeypatch.setattr(imgjob, "PER_RUN", 30)
    fake = FakeVision(TIMING)
    n = [0]

    async def call(prompt, sent):
        n[0] += 1
        if n[0] % 3 == 0:
            raise backends.BackendError("잠깐 끊겼습니다")
        return await fake(prompt, sent)

    state = go(pictures, call, endpoint=lambda: "E")
    assert state["state"] == "done" and state["done"] == 30 and state["errors"] > 0
    assert state["last_error"] == "잠깐 끊겼습니다"
    card = view(pictures)
    assert card["phase"] == "idle" and "연결 문제로 읽지 못해" in card["reason"]
    assert "마지막 오류: 잠깐 끊겼습니다" in card["lines"]


def test_a_missing_picture_file_counts_and_says_why(pictures, monkeypatch):
    monkeypatch.setattr(imgjob, "PER_RUN", 8)
    for path in imgjob.folder(pictures).glob("*.png"):
        path.unlink()
    state = go(pictures, FakeVision(TIMING), endpoint=lambda: "E")
    assert state["done"] >= imgjob.STREAK and state["state"] == "failed" and "그림 파일을 열 수 없습니다" in state["error"]


def test_a_crash_inside_the_job_is_a_failed_state_never_a_running_one(pictures, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(imgjob, "_write_cache", broken)
    state = go(pictures, FakeVision(TIMING), endpoint=lambda: "E")
    assert state["state"] == "failed" and "disk gone" in state["error"]
    assert view(pictures)["phase"] == "failed"


def test_a_task_that_ended_without_a_word_is_seen(pictures):
    async def main():
        task = asyncio.get_running_loop().create_task(asyncio.sleep(0))
        await task
        imgjob.JOBS[imgjob.key_of(pictures.root)] = {"state": "running", "done": 0, "total": 300, "failed": 0, "task": task}
        return imgjob.state(pictures)
    state = asyncio.run(main())
    assert state["state"] == "failed" and "예기치 않게 끝났습니다" in state["error"]


def test_a_running_job_left_by_a_closed_app_is_cleared_with_a_note(pictures):
    pictures.local.mkdir(parents=True, exist_ok=True)
    (pictures.local / imgjob.JOB_FILE).write_text(json.dumps(
        {"state": "running", "done": 12, "total": 300, "pid": 999_999_999, "beat": "2026-12-15T10:20:30+09:00"}))
    state = imgjob.state(pictures)
    assert state["state"] == "idle" and "중단되었습니다 (12/300장 처리)" in state["note"] and "2026-12-15 10:20" in state["note"]
    assert json.loads((pictures.local / imgjob.JOB_FILE).read_text())["state"] == "interrupted"
    assert not imgjob.running(pictures)
    card = view(pictures)
    assert card["phase"] == "idle" and card["lines"][0] == state["note"] and card["action"] == "start"
    assert any("interrupted" in line for line in imgjob.log_tail(pictures))


def test_a_start_refused_at_the_apps_start_is_said(pictures):
    imgjob.refused(pictures, "앱을 다시 열 때 그림 읽기를 이어서 하지 못했습니다: 연결 없음")
    assert "이어서 하지 못했습니다" in view(pictures)["lines"][0]


def test_consent_and_connection_phases_say_which(pictures):
    no = {"ok": False, "reason": "corp/llm 모델이 사진을 읽는지 askdb 는 확인할 수 없어 보내지 않습니다.", "connection": "OpenCode · corp/llm"}
    card = view(pictures, support=no)
    assert card["phase"] == "connection" and card["reason"] == no["reason"] and card["action"] == "settings"
    other = {**SUPPORT, "connection": "OpenCode · other"}
    card = view(pictures, support=other, current=False)
    assert card["phase"] == "consent" and "corp/vision" in card["reason"] and "OpenCode · other" in card["reason"]
    imgjob.agree(pictures, "", all_docs=False, on=False, stamp=False)
    card = view(pictures)
    assert card["phase"] == "consent" and card["action"] == "agree" and "동의하지 않았습니다" in card["reason"]


def test_a_withdrawn_agreement_pauses_with_the_reason(pictures):
    state = go(pictures, FakeVision(TIMING), endpoint=lambda: "other")
    assert state["state"] == imgjob.PAUSED_CHANGED and state["error"] == imgjob.CHANGED_TEXT
    card = view(pictures)
    assert card["phase"] == "consent" and imgjob.REFUSALS["endpoint"] in card["reason"]


def test_every_refusal_at_the_moment_of_sending_has_words(pictures):
    use = imgjob.plan(pictures)["queue"][0]
    agreed = imgjob.consent(pictures)
    assert imgjob.why_not(pictures, use, agreed, lambda: "E") == ("ok", None)
    assert imgjob.why_not(pictures, use, {**agreed, "connection": "x"}) == ("changed", "connection")
    assert imgjob.why_not(pictures, use, {**agreed, "endpoint": "x"}) == ("changed", "endpoint")
    assert imgjob.why_not(pictures, use, agreed, lambda: "F") == ("changed", "endpoint")
    imgjob.hold(pictures, use["sha"], True)
    assert imgjob.why_not(pictures, use, agreed) == ("skip", "held")
    imgjob.agree(pictures, SUPPORT["connection"], all_docs=False, doc=("docs", "spec-29.pdf"), stamp=False)
    assert imgjob.why_not(pictures, use, imgjob.consent(pictures)) == ("skip", "not_agreed")
    imgjob.agree(pictures, SUPPORT["connection"], doc=("docs", "spec-29.pdf"), on=False, stamp=False)
    assert imgjob.why_not(pictures, use, imgjob.consent(pictures)) == ("changed", "withdrawn")
    assert set(imgjob.REFUSALS) == {"connection", "endpoint", "withdrawn", "not_agreed", "held"}


def test_one_test_picture_shows_what_was_sent_and_the_result(pictures):
    async def main(call):
        imgjob.start_trial(pictures, call, "corp/vision", endpoint=lambda: "E")
        await imgjob.TRIALS[imgjob.key_of(pictures.root)]["task"]
        return imgjob.trial(pictures)

    got = asyncio.run(main(FakeVision(TIMING)))
    assert got["state"] == "done" and got["error"] is None and got["result"]["label"] == "미검증"
    assert got["result"]["class"] == "timing" and got["seconds"] is not None
    sent = got["sent"]
    assert sent["type"] == "image/png" and sent["bytes"] == len(PNG) and sent["width"] == 120 and sent["file"] == "spec-00.pdf · 1쪽"
    assert "data" not in sent and "task" not in got
    first = imgjob.plan(pictures)["queue"][0]
    assert first["path"] == "spec-00.pdf" and first["page"] == 2  # the one tried is kept as the job keeps it

    got = asyncio.run(main(raising(backends.BackendError("image input is not supported"))))
    assert got["error"].startswith(imgjob.NO_IMAGES) and got["kind"] == "no_images" and got["sent"]["bytes"] == len(PNG)
    assert imgjob.plan(pictures)["counts"]["pending"] == 299  # a failed send keeps nothing
    log = "\n".join(imgjob.log_tail(pictures))
    assert "try " in log and "spec-" not in log and "RESET" not in log  # no document name, no words of a picture


def test_the_diagnosis_has_the_jobs_lines(pictures):
    go(pictures, raising(backends.BackendError("연결 테스트를 통과하지 않았습니다.")), endpoint=lambda: "E")
    text = imgjob.diagnosis([pictures])
    assert text.startswith("\n\n## 그림 읽기") and "상태 failed" in text and "fail " in text
    assert "spec-" not in text
    assert imgjob.diagnosis([Project(pictures.root.parent / "none")]) == ""


def test_the_log_stays_small(pictures, monkeypatch):
    monkeypatch.setattr(imgjob, "LOG_MOST", 2000)
    for n in range(200):
        imgjob.log(pictures, f"line {n} " + "x" * 40)
    assert (pictures.local / imgjob.LOG_FILE).stat().st_size < 3000
    assert imgjob.log_tail(pictures, 1)[0].endswith("x" * 40)


# --- the connections -------------------------------------------------------------------------------------------

def test_claude_code_is_given_the_picture_and_an_app_without_a_way_is_refused(monkeypatch, tmp_path):
    from askdb import apps, cli_claude, cli_codex
    seen = {}

    async def fake_app(choice, prompt, root, pictures=None):
        seen["pictures"] = pictures
        return "{}"

    monkeypatch.setattr(backends, "complete_app", fake_app)
    sent = imgread.Sent("png", PNG)
    out = asyncio.run(backends.complete(backends.Choice(cli_claude.NAME, None, "saved"), "p\nreport", tmp_path,
                                        loose=True, pictures=[sent]))
    assert out == "{}" and seen["pictures"] == [sent]
    assert backends.image_support({}, backends.Choice(cli_claude.NAME, None, "saved"), None)["ok"]
    assert not hasattr(cli_codex, "picture_input") and cli_codex.NAME in apps.ADAPTERS
    with pytest.raises(backends.BackendError) as caught:
        asyncio.run(backends.complete(backends.Choice(cli_codex.NAME, None, "saved"), "p\nreport", tmp_path,
                                      loose=True, pictures=[sent]))
    assert imgjob.classify(caught.value)[0] == "no_images"


def test_an_app_run_puts_the_picture_on_stdin_as_claude_code_reads_it():
    from askdb import cli_claude
    more, stdin = cli_claude.picture_input("읽어 주세요", [imgread.Sent("png", PNG)])
    message = json.loads(stdin)["message"]
    assert more == ["--input-format", "stream-json"] and message["content"][0]["source"]["media_type"] == "image/png"
    assert message["content"][-1] == {"type": "text", "text": "읽어 주세요"}


# --- the routes ------------------------------------------------------------------------------------------------

def test_the_reading_route_carries_the_cards_state_and_the_trial(tmp_path, monkeypatch):
    from askdb import model, sources, web_images, wiki_ocr
    from test_imgread import WORDS, make_project
    from test_web import POST, client

    data = tmp_path / "data"
    data.mkdir()
    (data / "fig.png").write_bytes(PNG)
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (imgsynth.Engine(WORDS), ""))
    ws = tmp_path / "ws"
    project = make_project(ws / "p", data)
    model.sync(project)
    mine = {"ok": True, "reason": None, "connection": "OpenCode · corp/vision", "model": "corp/vision",
            "destination": "사내", "endpoint": "E", "choice": backends.Choice("opencode", "corp/vision", "saved")}

    async def fake_support():
        return dict(mine)

    monkeypatch.setattr(web_images, "support", fake_support)
    monkeypatch.setattr(web_images, "endpoint_now", lambda: "E")
    monkeypatch.setattr(web_images, "picture_call", lambda project, choice: FakeVision(TIMING))
    try:
        with client(ws) as c:
            base = "/api/projects/p/images"
            got = c.get(base + "/reading").json()
            assert got["view"]["phase"] == "consent" and got["view"]["action"] == "agree" and got["trial"] == {"state": "idle"}
            refused = c.request("POST", base + "/reading/try", json={}, headers=POST)
            assert refused.status_code == 409 and refused.json()["code"] == "no_consent"  # no pixel without consent
            c.request("PUT", base + "/reading", json={"all": True, "agree": True, "connection": mine["connection"]}, headers=POST)
            got = c.request("POST", base + "/reading/try", json={}, headers=POST).json()
            assert got["trial"]["state"] in ("running", "done")
            for _ in range(200):
                got = c.get(base + "/reading").json()
                if got["trial"]["state"] == "done":
                    break
            assert got["trial"]["result"]["label"] == "미검증" and got["trial"]["sent"]["type"] == "image/png"
            assert got["view"]["phase"] == "done"
            mine["ok"], mine["reason"] = False, "그림을 읽는 모델로 표시되지 않았습니다."
            got = c.get(base + "/reading").json()
            assert got["view"]["phase"] == "connection" and got["view"]["reason"] == mine["reason"]
    finally:
        imgjob.JOBS.pop(imgjob.key_of(project.root), None)
        imgjob.TRIALS.pop(imgjob.key_of(project.root), None)
