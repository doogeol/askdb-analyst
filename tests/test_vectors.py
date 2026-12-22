"""의미 검색 (vectors.py) with the deterministic fake embedder: no model is needed or loaded."""
import json
import threading

import duckdb
import pytest

np = pytest.importorskip("numpy")

from askdb import agent, backends, scoped, vectors, wiki_ai  # noqa: E402
from askdb.config import Project  # noqa: E402
from askdb.db import run_query  # noqa: E402
from askdb.model import build_warehouse  # noqa: E402

PAY = "# 급여 안내\n급여는 매월 25일에 들어옵니다.\n"
LEAVE = "# 휴가 규정\n연차는 입사일 기준으로 계산합니다.\n"
LUNCH = "# 식당\n점심 메뉴는 매일 바뀝니다.\n"


class Counting(vectors.Inline):
    """The fake embedder in this process, counting what it was given."""

    def __init__(self, gate=None):
        super().__init__(vectors.FakeEmbedder())
        self.texts, self.gate = [], gate

    def embed(self, texts):
        if self.gate is not None:
            self.gate(len(self.texts))
        self.texts += texts
        return super().embed(texts)


def sync(project):
    build_warehouse(project, pull=False, strict=False, progress=lambda *a: None)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv(vectors.ENV, "fake")
    monkeypatch.setattr(vectors, "AUTO_THREAD", False)  # the tests call pump() with their own clock
    monkeypatch.setattr(vectors, "on_battery", lambda: False)
    yield
    vectors.stop_all()
    vectors._jobs.clear()
    vectors._held.clear()
    vectors._due.clear()
    vectors._known.clear()
    vectors._usage.clear()
    vectors._warnings.clear()
    vectors._coverage_cache.clear()


@pytest.fixture
def project(tmp_path, fake):
    for name, files in (("hr", {"pay.md": PAY, "leave.md": LEAVE}), ("misc", {"lunch.md": LUNCH})):
        (tmp_path / name).mkdir()
        for file, body in files.items():
            (tmp_path / name / file).write_text(body, encoding="utf-8")
    root = tmp_path / "ws" / "t"
    root.mkdir(parents=True)
    (root / "project.yaml").write_text(
        "name: t\nsources:\n- {name: hr, type: folder, path: " + str(tmp_path / "hr") + "}\n"
        "- {name: misc, type: folder, path: " + str(tmp_path / "misc") + "}\n", encoding="utf-8")
    found = Project(root)
    sync(found)
    return found


def embed_all(project, worker=None):
    worker = worker or Counting()
    assert vectors.start(project, auto=False, make_worker=lambda: worker)
    vectors.wait_idle(project)
    return worker


def test_the_fake_embedder_is_deterministic_and_knows_its_synonyms():
    one, two = vectors.FakeEmbedder(), vectors.FakeEmbedder()
    a = one.embed(["월급 지급일", "급여는 매월 25일", "점심 메뉴"])
    assert np.array_equal(a, two.embed(["월급 지급일", "급여는 매월 25일", "점심 메뉴"]))
    assert np.allclose(np.linalg.norm(a, axis=1), 1)
    assert a[0] @ a[1] > a[0] @ a[2]


def test_every_chunk_has_a_key_of_its_stored_text(project):
    keys = run_query(project.warehouse, "SELECT k.source, k.hash = md5(c.content) FROM docs.chunk_keys k "
                                        "JOIN docs.chunks c USING (chunk_id) ORDER BY 1", max_rows=50)["rows"]
    count = run_query(project.warehouse, "SELECT count(*) FROM docs.chunks")["rows"][0][0]
    assert len(keys) == count and all(same for _, same in keys)


def test_a_question_finds_by_meaning_what_words_do_not(project):
    assert agent.find_snippets(project, "월급 날짜") == []  # BM25 only: no word in common
    worker = embed_all(project)
    assert len(worker.texts) == 3
    found = agent.find_snippets(project, "월급 날짜")
    assert [(item["path"], item.get("by")) for item in found][:1] == [("pay.md", "meaning")]
    assert agent.source_of(found[0]) == {"source": "hr", "path": "pay.md", "lines": found[0]["lines"], "by": "meaning"}
    # Found by words too: no mark.
    both = agent.find_snippets(project, "급여 25일")
    assert both[0]["path"] == "pay.md" and "by" not in both[0]


def test_only_new_and_changed_chunks_are_embedded(project, tmp_path):
    embed_all(project)
    (tmp_path / "hr" / "leave.md").write_text("# 휴가 규정\n반차는 오전과 오후로 나눕니다.\n", encoding="utf-8")
    (tmp_path / "hr" / "new.md").write_text("# 새 문서\n출장비는 영수증으로 정산합니다.\n", encoding="utf-8")
    (tmp_path / "misc" / "lunch.md").unlink()
    sync(project)
    worker = embed_all(project)
    assert sorted(worker.texts) == sorted(["# 휴가 규정\n반차는 오전과 오후로 나눕니다.", "# 새 문서\n출장비는 영수증으로 정산합니다."])
    status = vectors.status(project)
    assert (status["state"], status["done"], status["total"]) == ("done", 3, 3)
    con = duckdb.connect(str(vectors.cache_path(project, vectors.FakeEmbedder().id)), read_only=True)
    try:  # the vectors of the removed and the changed text are gone
        assert con.execute("SELECT count(*) FROM vectors").fetchone()[0] == 3
    finally:
        con.close()
    assert not vectors.start(project)  # nothing changed since: no job


def test_fusion_ranks_by_both_and_says_which(project):
    def item(path):
        return {"source": "s", "path": path, "start_line": 1, "content": path}

    fused = vectors.fuse([item("a"), item("b"), item("c")], [item("c"), item("d")], 3)
    assert [(f["path"], f["by"]) for f in fused] == [("c", "both"), ("a", "words"), ("b", "words")]
    assert [f["path"] for f in vectors.fuse([], [item("d"), item("e"), item("f")], 5)] == ["d", "e"]
    assert [f["path"] for f in vectors.fuse([item("f")], [item("d"), item("e"), item("f")], 5)] == ["f", "d", "e"]
    assert vectors.fuse([item("a"), item("a")], [], 5) == [{**item("a"), "by": "words"}]


def test_a_narrowed_search_never_reaches_another_sources_vectors(project):
    embed_all(project)
    narrow = scoped.narrowed(project, ["misc"])
    keys = run_query(narrow.warehouse, "SELECT DISTINCT source FROM docs.chunk_keys")["rows"]
    assert keys == [["misc"]]
    assert all(hit["source"] == "misc" for hit in vectors.similar(narrow, "월급 날짜"))
    assert vectors.similar(narrow, "급여")[:1] == [] or vectors.similar(narrow, "급여")[0]["source"] == "misc"
    assert all(item["source"] == "misc" for item in agent.find_snippets(project, "월급 날짜", ["misc"]))
    assert all(item["source"] == "misc" for item in wiki_ai.search(project, "월급 날짜", None, ["misc"]))
    assert vectors.similar(project, "월급 날짜", ["hr"])[0]["path"] == "pay.md"


def test_without_the_model_or_with_the_setting_off_search_is_by_words(project, monkeypatch):
    embed_all(project)
    backends.update_settings({"semantic": False})
    assert vectors.similar(project, "월급 날짜") == [] and agent.find_snippets(project, "월급 날짜") == []
    assert vectors.status(project)["state"] == "off" and not vectors.start(project, auto=False)
    backends.update_settings({"semantic": True})
    monkeypatch.setenv(vectors.ENV, "off")
    assert vectors.similar(project, "월급 날짜") == []
    assert [item["path"] for item in agent.find_snippets(project, "급여")] == ["pay.md"]
    status = vectors.status(project)
    assert (status["state"], status["model"]["present"], status["model"]["licence"]) == ("missing", False, "MIT")
    monkeypatch.setenv(vectors.ENV, str(project.root / "no-model-here"))
    assert vectors.model_dir() is None and not vectors.start(project, auto=False)


def test_a_stopped_job_keeps_what_it_made_and_goes_on_later(project, tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "BATCH", 1)
    for n in range(6):
        (tmp_path / "hr" / f"doc{n}.md").write_text(f"# 문서 {n}\n내용 번호 {n}\n", encoding="utf-8")
    sync(project)
    entered, release = threading.Event(), threading.Event()

    def gate(done):
        if done == 2:
            entered.set()
            release.wait(10)

    first = Counting(gate)
    assert vectors.start(project, auto=False, make_worker=lambda: first)
    assert entered.wait(10)
    vectors.stop(project)  # the person's 멈추기 while a batch is being made
    release.set()
    vectors.wait_idle(project)
    status = vectors.status(project)
    assert status["state"] == "stopped" and 2 <= status["done"] < status["total"] == 9
    assert not vectors.start(project)  # held: not started again on its own
    second = embed_all(project)
    assert len(first.texts) + len(second.texts) <= 9 + 1  # at most the batch in progress is made again
    assert vectors.status(project)["state"] == "done"
    vectors.stop(project)
    vectors.synced(project)  # a finished sync lifts the hold
    assert str(project.root) not in vectors._held


def test_a_damaged_vector_file_is_never_an_error_and_is_made_again(project):
    embed_all(project)
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    path.write_bytes(b"not a database" * 1000)
    assert vectors.similar(project, "월급 날짜") == []
    assert agent.find_snippets(project, "급여")[0]["path"] == "pay.md"
    worker = embed_all(project)
    assert len(worker.texts) == 3 and vectors.similar(project, "월급 날짜")[0]["path"] == "pay.md"


def test_vectors_that_are_not_numbers_or_too_long_are_never_hits(project):
    embed_all(project)
    path = vectors.cache_path(project, vectors.FakeEmbedder().id)
    con = duckdb.connect(str(path), config=vectors.CACHE_CONFIG)
    try:
        con.execute("UPDATE vectors SET vec = list_transform(vec, lambda x: 'nan'::FLOAT)::FLOAT[256]")
    finally:
        con.close()
    assert vectors.similar(project, "월급 날짜") == []
    con = duckdb.connect(str(path), config=vectors.CACHE_CONFIG)
    try:
        con.execute("UPDATE vectors SET vec = list_transform(vec, lambda x: 5::FLOAT)::FLOAT[256]")
    finally:
        con.close()
    assert vectors.similar(project, "월급 날짜") == []


def test_a_vector_file_of_another_model_is_started_again(project, tmp_path):
    path = tmp_path / "v.duckdb"
    con = vectors.open_cache(path, "one", 4, create=True)
    con.execute("INSERT INTO vectors VALUES ('h', [1, 0, 0, 0])")
    con.close()
    assert vectors.open_cache(path, "two", 4, create=False) is None
    con = vectors.open_cache(path, "two", 8, create=True)
    try:
        assert con.execute("SELECT count(*) FROM vectors").fetchone()[0] == 0
    finally:
        con.close()


def test_the_worker_process_answers_with_the_fake_model(project):
    worker = vectors.Worker(vectors.FakeEmbedder().id, vectors.FakeEmbedder().dim)
    try:
        got = worker.embed(["급여 안내", "점심"])
        assert np.allclose(got, vectors.FakeEmbedder().embed(["급여 안내", "점심"]), atol=1e-6)
        assert np.allclose(worker.embed(["급여"], "query"), vectors.FakeEmbedder().embed(["급여"], "query"), atol=1e-6)
    finally:
        worker.close()
    assert worker.proc.poll() is not None
    shared = vectors.service()
    shared.embed(["급여"])
    first = shared.worker.proc
    shared.embed(["점심"], "query")
    assert shared.worker.proc is first  # one process for the job and the questions
    shared.close()
    assert first.poll() is not None and shared.worker is None
    assert vectors.start(project, auto=False)  # the real path: a child process of low priority
    vectors.wait_idle(project)
    assert vectors.status(project)["state"] == "done"


def test_onnx_runs_stay_within_512_tokens_and_the_run_budget(monkeypatch, tmp_path):
    """The tokenizer truncates to e5's 512 tokens; the CPU's batches are cut by padded tokens."""
    tokenizers = pytest.importorskip("tokenizers")
    from tokenizers import models, pre_tokenizers, processors

    from fakeort import FakeOrt

    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3, "passage:": 4, "query:": 5, "가": 6}
    tok = tokenizers.Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok.post_processor = processors.TemplateProcessing(single="<s> $A </s>", special_tokens=[("<s>", 0), ("</s>", 2)])
    tok.enable_truncation(vectors.MAX_TOKENS)
    monkeypatch.setattr(vectors, "load_tokenizer", lambda folder: tok)
    ort = FakeOrt()
    embedder = vectors.OnnxEmbedder(tmp_path, mode="cpu", ort=ort)
    ort.runs.clear()
    texts = ["가 " * 3000, "가", "가 " * 600] + ["가 가"] * 20
    lengths = [len(ids) for ids in embedder.tokens(texts, "passage")]
    assert max(lengths) == vectors.MAX_TOKENS and lengths[1] < 10
    out = embedder.embed(texts)
    assert out.shape == (len(texts), vectors.DIM) and np.allclose(np.linalg.norm(out, axis=1), 1)
    runs = [shape for _, shape in ort.runs]
    assert all(width <= vectors.MAX_TOKENS and rows * width <= vectors.TOKENS_PER_RUN for rows, width in runs)
    assert sum(rows for rows, _ in runs) == len(texts)


def test_the_bundled_model_when_present_ranks_a_synonym_first(monkeypatch):
    """Run only where the model is: models/multilingual-e5-small, or ASKDB_REAL_MODEL naming its folder."""
    import os

    if os.environ.get("ASKDB_REAL_MODEL"):
        monkeypatch.setenv(vectors.ENV, os.environ["ASKDB_REAL_MODEL"])
    else:
        monkeypatch.delenv(vectors.ENV)
    if vectors.model_dir() is None:
        pytest.skip("no bundled model here")
    embedder = vectors.load_embedder()
    q = embedder.embed(["퇴직금은 어떻게 계산하나요?"], "query")[0]
    p = embedder.embed(["퇴직연금 적립금 산정 방식과 지급 절차", "점심 메뉴는 매일 바뀝니다"], "passage")
    assert p[0] @ q > p[1] @ q and p[0] @ q >= vectors.FLOOR
    assert len(embedder.tokens(["가 " * 5000], "passage")[0]) == vectors.MAX_TOKENS


def test_settings_page_routes(project, monkeypatch):
    import contextlib

    from starlette.testclient import TestClient

    from askdb import web

    made = []
    monkeypatch.setattr(vectors, "Shared", lambda: made.append(Counting()) or made[-1])
    base, post = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=base) as client:
        client.cookies.set("askdb_8765", "tok")
        path = "/api/projects/t/semantic"
        shown = client.get(path).json()
        assert shown["model"] == {"name": vectors.LABEL, "licence": "MIT", "present": True, "id": "fake-hash-256",
                                  "dim": 256, "version": vectors.REVISION[:7]}
        assert shown["state"] == "idle" and shown["enabled"] is True and shown["words"] == "대기"
        assert client.post(path + "/start", json={}, headers=post).status_code == 200
        vectors.wait_idle(project)
        shown = client.get(path).json()
        assert (shown["state"], shown["done"], shown["total"]) == ("done", 3, 3) and shown["bytes"] > 0
        off = client.put(path, json={"enabled": False}, headers=post).json()
        assert off["state"] == "off" and backends.load_settings()[0]["semantic"] is False
        assert client.put(path, json={"enabled": "yes"}, headers=post).status_code == 400
        client.put(path, json={"enabled": True}, headers=post)
        assert client.post(path + "/rebuild", json={}, headers=post).status_code == 200
        vectors.wait_idle(project)
        assert client.get(path).json()["state"] == "done" and len(made) == 2
        with contextlib.suppress(Exception):
            client.post(path + "/stop", json={}, headers=post)


def test_the_wiki_search_box_adds_pages_of_close_meaning(project):
    from askdb import wiki_links

    (project.wiki / "terms").mkdir(parents=True, exist_ok=True)
    (project.wiki / "terms" / "보수.md").write_text("---\ntitle: 보수\n---\n급여는 매월 지급합니다.\n", encoding="utf-8")
    (project.wiki / "terms" / "식당.md").write_text("---\ntitle: 식당\n---\n점심은 사내식당.\n", encoding="utf-8")
    sync(project)
    embed_all(project)
    found = wiki_links.search(project, "월급")
    assert found["results"] == []
    added = wiki_links.by_meaning(project, "월급", found)["results"]
    assert [(r["path"], r["where"]) for r in added][:1] == [("terms/보수.md", "meaning")]
    assert wiki_links.by_meaning(project, "#월급", found) == found


def test_a_failing_model_is_reported_and_not_tried_every_minute(project, tmp_path):
    class Broken(vectors.Inline):
        def __init__(self):
            super().__init__(vectors.FakeEmbedder())

        def embed(self, texts):
            raise vectors.EmbedError("의미 검색 모델을 읽지 못했습니다 (test).")

    assert vectors.start(project, auto=False, make_worker=Broken)
    vectors.wait_idle(project)
    status = vectors.status(project)
    assert status["state"] == "failed" and "test" in status["error"]
    assert not vectors.start(project)  # the scheduler's pass leaves it
    (tmp_path / "hr" / "more.md").write_text("# 더\n내용\n", encoding="utf-8")
    sync(project)
    vectors._jobs[str(project.root)].make_worker = Counting
    assert vectors.start(project)  # a changed warehouse is tried again
    vectors.wait_idle(project)
    assert vectors.status(project)["state"] == "done"


def test_query_vectors_share_work_without_reusing_passages_or_results(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    calls = []

    class Worker:
        proc = SimpleNamespace(poll=lambda: None)

        def __init__(self, *args):
            pass

        def embed(self, texts, kind):
            calls.append((list(texts), kind))
            return vectors.FakeEmbedder().embed(texts, kind)

        def close(self):
            pass

    monkeypatch.setattr(vectors, "Worker", Worker)
    service = vectors.Service("test", 256)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            copies = list(pool.map(lambda _: service.embed(["월급"], "query"), range(8)))
        assert len(calls) == 1
        copies[0].fill(0)
        assert np.array_equal(service.embed(["월급"], "query"), vectors.FakeEmbedder().embed(["월급"], "query"))
        service.embed(["월급"], "passage")
        service.embed(["월급", "급여"], "query")
        service.embed(["급여"], "query")
        assert len(calls) == 4
        service.close()
        service.embed(["월급"], "query")
        assert len(calls) == 5
    finally:
        service.close()
