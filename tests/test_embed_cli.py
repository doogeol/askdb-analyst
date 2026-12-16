"""`askdb embed ...` (vectors_cli.py) with the fake embedder in this process: no model, no child process."""
import json
import threading

import duckdb
import pytest

np = pytest.importorskip("numpy")

from askdb import cli, vectors, vectors_cli  # noqa: E402
from test_vectors import Counting, fake, project, sync  # noqa: E402,F401


def run(capsys, *words):
    with pytest.raises(SystemExit) as stop:
        cli.main(["embed", *[str(w) for w in words]])
    out = capsys.readouterr()
    return stop.value.code, out.out, out.err


@pytest.fixture
def worker(monkeypatch):
    made = Counting()
    monkeypatch.setattr(vectors_cli, "MAKE_WORKER", lambda: made)
    return made


def index_file(project):
    return vectors.cache_path(project, vectors.FakeEmbedder().id)


def test_status_before_and_after_an_update(project, worker, capsys):
    code, out, _ = run(capsys, "status", project.root)
    lines = out.splitlines()
    assert code == 3
    assert lines[0].startswith("의미 검색: 사용 안 함")
    assert lines[1] == "상태: 3개 조각이 아직 색인되지 않음"
    assert lines[2] == "마지막 업데이트: 아직 없음"
    assert lines[3] == "조각 3 · 색인됨 0 · 오래된 0 · 실패 0"
    assert lines[4] == f"모델: {vectors.LABEL} (fake-hash-256, 버전 {vectors.REVISION[:7]}, 256차원, MIT)"
    assert lines[5].startswith("디스크: ") and lines[6].startswith("이번 세션에서")
    assert lines[7].startswith("자동 업데이트: ")

    code, out, err = run(capsys, "update", project.root)
    assert code == 0 and "업데이트했습니다. 상태: 최신" in out
    assert len(worker.texts) == 3

    code, out, _ = run(capsys, "status", project.root)
    lines = out.splitlines()
    assert code == 0 and lines[0] == "의미 검색: 사용 중" and lines[1] == "상태: 최신"
    assert lines[3] == "조각 3 · 색인됨 3 · 오래된 0 · 실패 0" and "아직 없음" not in lines[2]


def test_json_output(project, worker, capsys):
    code, out, _ = run(capsys, "status", project.root, "--json")
    shown = json.loads(out)
    assert code == 3 and shown["phase"] == "behind"
    assert {"use", "line", "phase", "counts", "updated_at", "model", "bytes", "usage", "warning", "auto"} <= set(shown)
    code, out, _ = run(capsys, "update", project.root, "--json")
    done = json.loads(out)
    assert code == 0 and done["result"] == "done" and done["phase"] == "latest"
    code, out, _ = run(capsys, "verify", project.root, "--json")
    assert code == 0 and json.loads(out)["ok"] is True
    code, out, _ = run(capsys, "selftest", "--json")
    assert code == 0 and json.loads(out)["ok"] is True


def test_update_embeds_only_new_and_changed_chunks(project, worker, tmp_path, capsys):
    assert run(capsys, "update", project.root)[0] == 0
    (tmp_path / "hr" / "new.md").write_text("# 새 문서\n출장비는 영수증으로 정산합니다.\n", encoding="utf-8")
    sync(project)
    worker.texts.clear()
    code, _, _ = run(capsys, "index", project.root)  # alias of update
    assert code == 0 and worker.texts == ["# 새 문서\n출장비는 영수증으로 정산합니다."]
    worker.texts.clear()
    assert run(capsys, "refresh", project.root)[0] == 0 and worker.texts == []


def test_update_shows_progress_on_stderr(project, worker, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(vectors, "BATCH", 1)
    monkeypatch.setattr(vectors_cli, "PROGRESS_EVERY", 0)
    monkeypatch.setattr(vectors_cli, "POLL", 0.005)
    worker.gate = lambda done: threading.Event().wait(0.05)
    code, _, err = run(capsys, "update", project.root)
    assert code == 0 and "색인 중 " in err and "/3" in err


def test_ctrl_c_stops_the_update_and_keeps_what_was_made(project, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(vectors, "BATCH", 1)
    entered = threading.Event()

    def gate(done):
        if done == 1:
            entered.set()
            vectors._jobs[str(project.root)].cancel.wait(10)

    monkeypatch.setattr(vectors_cli, "MAKE_WORKER", lambda: Counting(gate))

    def follow(job):
        assert entered.wait(10)
        raise KeyboardInterrupt

    monkeypatch.setattr(vectors_cli, "_follow", follow)
    code, _, err = run(capsys, "update", project.root)
    assert code == 130 and "중지했습니다. 만든 부분은 남습니다." in err
    assert not vectors._jobs[str(project.root)].running()
    shown = vectors.status(project)
    assert shown["phase"] == "paused" and 1 <= shown["counts"]["indexed"] < 3


def test_rebuild_needs_yes_off_a_terminal(project, worker, capsys):
    assert run(capsys, "update", project.root)[0] == 0
    before = index_file(project).read_bytes()
    worker.texts.clear()
    code, _, err = run(capsys, "rebuild", project.root)
    assert code == 2 and "--yes" in err
    assert worker.texts == [] and index_file(project).read_bytes() == before
    code, out, _ = run(capsys, "reindex", project.root, "--yes")
    assert code == 0 and "새로 만들었습니다. 상태: 최신" in out and len(worker.texts) == 3
    assert run(capsys, "status", project.root)[0] == 0


def test_rebuild_asks_on_a_terminal(project, worker, monkeypatch, capsys):
    assert run(capsys, "update", project.root)[0] == 0
    worker.texts.clear()
    monkeypatch.setattr(vectors_cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    code, out, _ = run(capsys, "rebuild", project.root)
    assert code == 2 and "지금 색인을 그대로 씁니다" in out and "아무것도 바뀌지 않습니다" in out
    assert worker.texts == []
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert run(capsys, "rebuild", project.root)[0] == 0 and len(worker.texts) == 3


def test_verify_finds_planted_damage_and_update_mends_it(project, worker, capsys):
    assert run(capsys, "update", project.root)[0] == 0
    assert run(capsys, "check", project.root)[:2] == (0, "점검 결과: 문제 없음\n")
    con = duckdb.connect(str(index_file(project)), config=vectors.CACHE_CONFIG)
    try:
        one = [1.0] + [0.0] * 255
        con.execute("INSERT INTO vectors VALUES ('orphan-hash', ?::FLOAT[256])", [one])
        con.execute("UPDATE vectors SET vec = list_transform(vec, lambda x: 'nan'::FLOAT)::FLOAT[256] "
                    "WHERE hash = (SELECT min(hash) FROM vectors WHERE hash <> 'orphan-hash')")
    finally:
        con.close()
    code, out, _ = run(capsys, "verify", project.root)
    assert code == 3
    assert "숫자가 아니거나 길이가 맞지 않는 벡터 1개" in out and "어느 자료에도 없는 벡터 1개" in out
    assert f"고치려면: askdb embed update {project.root}" in out
    worker.texts.clear()
    assert run(capsys, "update", project.root)[0] == 0 and len(worker.texts) == 1
    assert run(capsys, "verify", project.root)[0] == 0


def test_selftest_passes_with_the_fake_model(fake, capsys):
    code, out, _ = run(capsys, "selftest")
    assert code == 0 and out.startswith("시험 통과: 3/3")
    assert run(capsys, "test")[0] == 0


def test_without_the_model(project, monkeypatch, capsys):
    monkeypatch.setenv(vectors.ENV, "off")
    code, out, _ = run(capsys, "status", project.root)
    assert code == 2 and "모델 파일 없음" in out.splitlines()[0]
    code, _, err = run(capsys, "update", project.root)
    assert code == 2 and "모델 파일 없음" in err
    assert run(capsys, "selftest")[0] == 2
    code, out, _ = run(capsys, "verify", project.root)
    assert code == 2 and "모델 파일이 없습니다" in out


def test_not_a_project(tmp_path, fake, capsys):
    code, _, _ = run(capsys, "status", tmp_path)
    assert code not in (0, None)


def test_the_worker_child_entry_still_comes_first(monkeypatch):
    monkeypatch.setattr(vectors, "worker_main", lambda: 7)
    with pytest.raises(SystemExit) as stop:
        cli.main(["embed-worker"])
    assert stop.value.code == 7
