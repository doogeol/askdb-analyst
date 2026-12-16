"""AI 검색 색인 (의미 검색): the status line, 업데이트, 새로 만들기, 점검, 시험, 자동 업데이트 and the
visibility of whether the search by meaning was used. The fake embedder; no model is loaded."""
import threading

import duckdb
import pytest

np = pytest.importorskip("numpy")

from askdb import agent, backends, cite, vectors  # noqa: E402
from test_vectors import Counting, embed_all, fake, project, sync  # noqa: E402,F401


def vector_rows(project) -> int:
    con = duckdb.connect(str(vectors.cache_path(project, vectors.FakeEmbedder().id)), read_only=True)
    try:
        return con.execute("SELECT count(*) FROM vectors").fetchone()[0]
    finally:
        con.close()


# --- the status line --------------------------------------------------------------------------

@pytest.mark.parametrize("facts, phase, line, use", [
    ({"present": False}, "missing", "모델 없음", "의미 검색: 사용 안 함 (모델 파일 없음)"),
    ({"enabled": False, "chunks": 3, "indexed": 3}, "off", "꺼짐 (설정에서 꺼 둠)", "의미 검색: 사용 안 함 (설정에서 꺼짐)"),
    ({"chunks": 0}, "empty", "색인할 자료 없음 (동기화하면 색인합니다)", "의미 검색: 사용 안 함 (색인이 비어 있음)"),
    ({"chunks": 10, "indexed": 0}, "behind", "10개 조각이 아직 색인되지 않음", "의미 검색: 사용 안 함 (색인이 비어 있음)"),
    ({"chunks": 10, "indexed": 7}, "behind", "3개 조각이 아직 색인되지 않음", "의미 검색: 사용 중 · 아직 일부만 반영됨"),
    ({"chunks": 10, "indexed": 10}, "latest", "최신", "의미 검색: 사용 중"),
    ({"chunks": 10, "indexed": 9, "failed": 1}, "latest", "최신", "의미 검색: 사용 중"),
    ({"running": True, "done": 40, "total": 120, "eta": 125, "chunks": 120}, "running",
     "색인 중 (40/120 · 약 2분 남음)", "의미 검색: 사용 안 함 (색인 중)"),
    ({"running": True, "done": 5, "total": 120, "chunks": 120, "indexed": 5}, "running",
     "색인 중 (5/120 · 남은 시간 계산 중)", "의미 검색: 사용 중 · 아직 일부만 반영됨"),
    ({"running": True, "rebuild": True, "done": 1, "total": 9, "eta": 30, "chunks": 9, "indexed": 9}, "running",
     "새로 만드는 중 (1/9 · 1분 미만 남음)", "의미 검색: 사용 중"),
    ({"running": True, "waiting": "질문에 답하는 동안 쉼", "chunks": 4}, "paused", "멈춤 (질문에 답하는 동안 쉼)",
     "의미 검색: 사용 안 함 (색인 중)"),
    ({"running": True, "paused": True, "chunks": 4}, "paused", "멈춤 (일시정지함)", "의미 검색: 사용 안 함 (색인 중)"),
    ({"stopped": True, "chunks": 4, "indexed": 1}, "paused", "멈춤 (중지함 · 3개 조각이 아직 색인되지 않음)",
     "의미 검색: 사용 중 · 아직 일부만 반영됨"),
    ({"error": "모델을 읽지 못했습니다", "chunks": 4}, "failed", "멈춤 (오류: 모델을 읽지 못했습니다)",
     "의미 검색: 사용 안 함 (오류)"),
])
def test_the_status_line_says_one_plain_thing(facts, phase, line, use):
    told = vectors.describe(facts)
    assert (told["phase"], told["line"], told["use_line"]) == (phase, line, use)


def test_the_status_of_a_project_goes_from_behind_to_latest(project):
    shown = vectors.status(project)
    assert (shown["phase"], shown["line"], shown["counts"]) == (
        "behind", "3개 조각이 아직 색인되지 않음", {"chunks": 3, "indexed": 0, "stale": 0, "failed": 0})
    assert shown["use"] == {"on": False, "why": "empty", "line": "의미 검색: 사용 안 함 (색인이 비어 있음)"}
    assert shown["updated_at"] is None and shown["auto"] == "sync"
    embed_all(project)
    shown = vectors.status(project)
    assert (shown["phase"], shown["line"], shown["percent"]) == ("latest", "최신", 100)
    assert shown["use"]["line"] == "의미 검색: 사용 중" and shown["updated_at"]
    assert shown["model"]["id"] == "fake-hash-256" and shown["model"]["dim"] == 256 and shown["bytes"] > 0


# --- 업데이트 -----------------------------------------------------------------------------------

def test_update_touches_only_the_changed_chunks(project, tmp_path):
    first = embed_all(project)
    assert len(first.texts) == 3
    (tmp_path / "hr" / "pay.md").write_text("# 급여 안내\n급여는 매월 20일에 들어옵니다.\n", encoding="utf-8")
    sync(project)
    assert vectors.status(project)["counts"] == {"chunks": 3, "indexed": 2, "stale": 1, "failed": 0}
    second = embed_all(project)
    assert second.texts == ["# 급여 안내\n급여는 매월 20일에 들어옵니다."]  # one call, one chunk
    assert vectors.status(project)["counts"] == {"chunks": 3, "indexed": 3, "stale": 0, "failed": 0}
    third = embed_all(project)
    assert third.texts == []  # nothing changed: the model is not called at all


def test_a_chunk_the_model_cannot_turn_into_numbers_is_counted_and_retried_only_by_hand(project):
    class Nan(Counting):
        def embed(self, texts):
            out = super().embed(texts)
            out[0] = np.nan
            return out

    embed_all(project, Nan())
    shown = vectors.status(project)
    assert shown["counts"]["failed"] == 1 and shown["phase"] == "latest"
    vectors._jobs[str(project.root)].finished_for = ()
    automatic = Counting()
    assert vectors.start(project, auto=True, make_worker=lambda: automatic)
    vectors.wait_idle(project)
    assert automatic.texts == []  # the automatic update does not try it again and again
    assert len(embed_all(project).texts) == 1  # a person's 업데이트 does
    assert vectors.status(project)["counts"]["failed"] == 0


# --- 새로 만들기 ---------------------------------------------------------------------------------

def test_rebuild_makes_everything_again_and_swaps_it_in(project):
    embed_all(project)
    worker = Counting()
    assert vectors.rebuild(project, make_worker=lambda: worker)
    vectors.wait_idle(project)
    assert len(worker.texts) == 3 and vector_rows(project) == 3
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    assert not vectors.rebuild_path(path).exists()
    assert vectors.status(project)["phase"] == "latest"


def test_a_failed_rebuild_changes_nothing(project):
    embed_all(project)
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    before = path.read_bytes()

    class Broken(Counting):
        def embed(self, texts):
            raise vectors.EmbedError("시험용 실패")

    assert vectors.rebuild(project, make_worker=Broken)
    vectors.wait_idle(project)
    assert path.read_bytes() == before and not vectors.rebuild_path(path).exists()
    assert vectors.similar(project, "월급 날짜")[0]["path"] == "pay.md"  # the old index still answers
    shown = vectors.status(project)
    assert shown["phase"] == "failed" and "시험용 실패" in shown["line"]


def test_a_stopped_rebuild_changes_nothing_and_the_old_index_answers_meanwhile(project, tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "BATCH", 1)
    embed_all(project)
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    before = path.read_bytes()
    entered, release = threading.Event(), threading.Event()

    def gate(done):
        if done == 1:
            entered.set()
            release.wait(10)

    assert vectors.rebuild(project, make_worker=lambda: Counting(gate))
    assert entered.wait(10)
    assert vectors.rebuild_path(path).exists()
    assert vectors.similar(project, "월급 날짜")[0]["path"] == "pay.md"  # while it runs
    shown = vectors.status(project)
    assert shown["rebuild"] and shown["line"].startswith("새로 만드는 중") and shown["use"]["on"]
    stopping = threading.Thread(target=vectors.stop, args=(project,))
    stopping.start()
    release.set()
    stopping.join(10)
    vectors.wait_idle(project)
    assert path.read_bytes() == before and not vectors.rebuild_path(path).exists()
    assert vector_rows(project) == 3


# --- 점검 --------------------------------------------------------------------------------------

def test_verify_finds_planted_damage_and_update_mends_it(project):
    assert vectors.verify(project)["problems"][0]["code"] == "no_index"
    embed_all(project)
    assert vectors.verify(project) == {"ok": True, "problems": [], "fix": None, "line": "점검 결과: 문제 없음",
                                       "fix_words": ""}
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    con = duckdb.connect(str(path))
    try:
        con.execute("INSERT INTO vectors SELECT 'orphan-hash', vec FROM vectors LIMIT 1")  # no chunk has it
        con.execute("UPDATE vectors SET vec = list_transform(vec, lambda x: 'nan'::FLOAT)::FLOAT[256] "
                    "WHERE hash = (SELECT min(hash) FROM vectors WHERE hash <> 'orphan-hash')")
        con.execute("DELETE FROM vectors WHERE hash = (SELECT max(hash) FROM vectors WHERE hash <> 'orphan-hash')")
    finally:
        con.close()
    found = vectors.verify(project)
    assert {p["code"] for p in found["problems"]} == {"bad", "missing", "orphan"}
    assert found["fix"] == "update" and found["fix_words"] == "업데이트로 고치기" and not found["ok"]
    worker = embed_all(project)
    assert len(worker.texts) == 2  # the damaged one and the missing one
    assert vectors.verify(project)["ok"]


def test_verify_asks_for_a_rebuild_when_the_file_is_of_another_model_or_broken(project):
    embed_all(project)
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    con = duckdb.connect(str(path))
    try:
        con.execute("UPDATE meta SET model = 'other-model'")
    finally:
        con.close()
    found = vectors.verify(project)
    assert found["fix"] == "rebuild" and found["problems"][0]["code"] == "model"
    path.write_bytes(b"not a database" * 100)
    found = vectors.verify(project)
    assert found["fix"] == "rebuild" and found["fix_words"] == "새로 만들기" and found["problems"][0]["code"] == "damaged"


# --- 시험 -------------------------------------------------------------------------------------

def test_the_selftest_finds_each_paraphrase():
    result = vectors.selftest(vectors.FakeEmbedder())
    assert result["ok"] and result["dim"] == 256 and result["model"] == "fake-hash-256"
    assert [check["ok"] for check in result["checks"]] == [True, True, True]
    assert result["line"].startswith("시험 통과: 3/3")


def test_the_selftest_reports_a_wrong_neighbour_and_a_missing_model(monkeypatch):
    class Shuffled(vectors.FakeEmbedder):
        def embed(self, texts, kind="passage"):
            out = super().embed(texts, kind)
            return out[::-1].copy() if kind == "passage" else out

    result = vectors.selftest(Shuffled())
    assert not result["ok"] and result["line"].startswith("시험 실패")
    monkeypatch.setenv(vectors.ENV, "off")
    result = vectors.selftest()
    assert not result["ok"] and "모델 파일이 없습니다" in result["line"]


# --- 자동 업데이트 -------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_automatic_update_is_debounced(project, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(vectors, "clock", clock)
    started = []
    monkeypatch.setattr(vectors, "start", lambda p, auto=True, make_worker=None: started.append(p) or True)
    vectors.request(project)
    for _ in range(5):  # many small changes, a few seconds apart
        clock.now += 5
        vectors.request(project)
        assert vectors.pump() == []
    clock.now += vectors.DEBOUNCE - 1
    assert vectors.pump() == []
    clock.now += 2
    assert vectors.pump() == [str(project.root)] and len(started) == 1  # one run for all of them
    assert vectors.pump() == []


def test_changes_that_never_stop_still_start_within_the_longest_wait(project, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(vectors, "clock", clock)
    monkeypatch.setattr(vectors, "start", lambda p, auto=True, make_worker=None: True)
    vectors.request(project)
    first = clock.now
    while clock.now - first < vectors.MAX_WAIT:
        clock.now += 10
        vectors.request(project)
        if vectors.pump():
            break
    assert clock.now - first <= vectors.MAX_WAIT


def test_idle_mode_waits_for_the_answer_and_then_for_quiet(project, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(vectors, "clock", clock)
    monkeypatch.setattr(vectors, "start", lambda p, auto=True, make_worker=None: True)
    backends.update_settings({"semantic_auto": "idle"})
    with vectors.answer_running():
        vectors.request(project)
        clock.now += vectors.DEBOUNCE + vectors.IDLE_AFTER + 1
        assert vectors.answering() and vectors.pump() == []  # never while a question is being answered
    assert not vectors.answering()
    clock.now += vectors.IDLE_AFTER - 1
    assert vectors.pump() == []
    clock.now += 2
    assert vectors.pump() == [str(project.root)]


def test_off_mode_never_starts_on_its_own(project, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(vectors, "clock", clock)
    backends.update_settings({"semantic_auto": "off"})
    vectors.request(project)
    clock.now += 10_000
    assert vectors.pump([project]) == []
    assert vectors.status(project)["auto"] == "off"


def test_a_sync_queues_the_new_chunks_and_the_pass_embeds_them(project, tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(vectors, "clock", clock)
    worker = Counting()
    embed_all(project)
    vectors._jobs[str(project.root)].make_worker = lambda: worker
    (tmp_path / "hr" / "new.md").write_text("# 새 문서\n출장비는 영수증으로 정산합니다.\n", encoding="utf-8")
    sync(project)
    vectors.synced(project)
    assert vectors.pump() == []
    clock.now += vectors.DEBOUNCE + 1
    assert vectors.pump() == [str(project.root)]
    vectors.wait_idle(project)
    assert worker.texts == ["# 새 문서\n출장비는 영수증으로 정산합니다."]


def test_the_job_waits_while_a_question_is_answered(project, monkeypatch):
    monkeypatch.setattr(vectors, "PAUSE_POLL", 0.01)
    worker = Counting()
    with vectors.answer_running():
        assert vectors.start(project, auto=False, make_worker=lambda: worker)
        for _ in range(50):
            if vectors.status(project)["waiting"]:
                break
            threading.Event().wait(0.01)
        shown = vectors.status(project)
        assert shown["phase"] == "paused" and shown["line"] == "멈춤 (질문에 답하는 동안 쉼)"
        assert worker.texts == []
    vectors.wait_idle(project)
    assert len(worker.texts) == 3


def test_an_automatic_job_waits_on_battery_and_a_paused_one_goes_on_after_resume(project, monkeypatch):
    monkeypatch.setattr(vectors, "PAUSE_POLL", 0.01)
    monkeypatch.setattr(vectors, "on_battery", lambda: True)
    worker = Counting()
    assert vectors.start(project, auto=True, make_worker=lambda: worker)
    for _ in range(100):
        if vectors.status(project)["waiting"]:
            break
        threading.Event().wait(0.01)
    assert vectors.status(project)["line"] == "멈춤 (배터리로 실행 중)" and worker.texts == []
    monkeypatch.setattr(vectors, "on_battery", lambda: False)
    assert vectors.pause(project)
    assert vectors.status(project)["line"] == "멈춤 (일시정지함)"  # at once, whatever the job's last poll saw
    threading.Event().wait(0.05)
    assert vectors.status(project)["line"] == "멈춤 (일시정지함)" and worker.texts == []
    assert vectors.resume(project)
    vectors.wait_idle(project)
    assert len(worker.texts) == 3 and vectors.status(project)["phase"] == "latest"


def test_the_setting_is_kept_and_checked():
    assert backends.load_settings()[0]["semantic_auto"] == "sync"
    backends.update_settings({"semantic_auto": "idle"})
    assert backends.load_settings()[0]["semantic_auto"] == "idle" and vectors.auto_mode() == "idle"
    with pytest.raises(ValueError):
        backends.update_settings({"semantic_auto": "sometimes"})
    assert backends.load_settings()[0]["semantic_auto"] == "idle"


# --- whether it is used ------------------------------------------------------------------------

def test_answers_really_search_by_meaning_when_an_index_exists(project, monkeypatch):
    embed_all(project)
    asked = []
    real = vectors.question_vector
    monkeypatch.setattr(vectors, "question_vector", lambda q: asked.append(q) or real(q))
    found = agent.find_snippets(project, "월급 날짜")
    assert asked == ["월급 날짜"]  # the hybrid path called the embedder
    assert found[0]["found"] == "meaning" and found[0]["scores"]["meaning"] > 0
    assert found.retrieval["meaning_runs"] == 1 and found.retrieval["meaning_new"] == 1 and found.retrieval["why"] is None
    assert found.retrieval["line"] == "이 답에서 의미 검색 1회, 키워드 검색 1회, 의미 검색이 찾은 새 조각 1개"
    both = agent.find_snippets(project, "급여 25일")
    assert both[0]["found"] == "both" and set(both[0]["scores"]) == {"words", "meaning"}
    assert vectors.usage(project)["line"] == "이번 세션에서 의미 검색으로 찾은 횟수 2회 / 키워드만 사용한 횟수 0회"


def test_a_silent_fall_back_to_keywords_while_an_index_exists_is_a_visible_warning(project, monkeypatch, capsys):
    embed_all(project)

    def broken(question):
        raise vectors.EmbedError("의미 검색 작업이 중간에 끝났습니다.")

    monkeypatch.setattr(vectors, "question_vector", broken)
    found = agent.find_snippets(project, "급여")
    assert found[0]["found"] == "words"
    assert found.retrieval["why"] == "error" and found.retrieval["meaning_runs"] == 0
    assert found.retrieval["why_text"] == "의미 검색에 오류가 있어 키워드로만 찾음"
    warning = vectors.status(project)["warning"]
    assert warning and "키워드로만" in warning["text"] and "중간에 끝났" in warning["text"]
    assert "경고" in capsys.readouterr().err
    assert vectors.usage(project)["keyword"] == 1


@pytest.mark.parametrize("setup, why, text", [
    ("off", "off", "설정에서 의미 검색을 꺼 두어 키워드로만 찾음"),
    ("missing", "missing", "의미 검색 모델 파일이 없어 키워드로만 찾음"),
    ("empty", "empty", "색인이 아직 만들어지지 않아 키워드로만 찾음"),
])
def test_why_an_answer_found_by_keywords_only(project, monkeypatch, setup, why, text):
    if setup == "off":
        embed_all(project)
        backends.update_settings({"semantic": False})
    elif setup == "missing":
        monkeypatch.setenv(vectors.ENV, "off")
    found = agent.find_snippets(project, "급여")
    assert (found.retrieval["why"], found.retrieval["why_text"]) == (why, text)
    assert found.retrieval["line"].startswith("이 답에서 의미 검색 0회, 키워드 검색 1회")
    assert vectors.usage(project)["why"] == {why: 1}


def test_a_partial_index_is_said_in_the_answer(project, tmp_path):
    embed_all(project)
    (tmp_path / "hr" / "new.md").write_text("# 새 문서\n월급 명세서는 메일로 옵니다.\n", encoding="utf-8")
    sync(project)
    assert agent.find_snippets(project, "급여").retrieval["partial"] is True
    embed_all(project)
    assert agent.find_snippets(project, "급여").retrieval["partial"] is False


def test_the_evidence_keeps_how_each_chunk_was_found(project):
    embed_all(project)

    class Answer:
        evidence = agent.find_snippets(project, "월급 날짜")
        sql, cite, text = None, True, ""

    items = cite.bind(project, Answer())
    assert items[0]["found"] == "meaning" and items[0]["by"] == "meaning" and "meaning" in items[0]["scores"]


def test_try_a_search_shows_the_three_rankings_side_by_side(project):
    embed_all(project)
    shown = agent.compare(project, "월급 날짜")
    assert shown["keyword"] == [] and shown["meaning"][0]["path"] == "pay.md"
    assert shown["combined"][0]["found"] == "meaning" and shown["why"] is None
    words = agent.compare(project, "급여")
    assert words["keyword"][0]["score"] > 0 and words["combined"][0]["found"] == "both"
    assert vectors.usage(project)["meaning"] == 0  # trying is not counted
