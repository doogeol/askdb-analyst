"""계산 장치 of 의미 검색 (embed_device.py and its use in vectors.py) with a fake onnxruntime: choosing the
provider, the parity check and its cache, bucketed shapes, out-of-memory halving, the switch to the CPU
at run time, the index's record of its devices, the job's own process, the status lines and the CLI.
Then the real onnxruntime: a hand-made ONNX file on the CPU (and on CoreML where it exists), and the
bundled model where its files are."""
import json
import os
from pathlib import Path

import duckdb
import pytest

np = pytest.importorskip("numpy")

from askdb import backends, cli, embed_device as ed, osdep, vectors  # noqa: E402
from fakeort import CPU, FakeOrt, FakeTokenizer, tiny_model  # noqa: E402
from test_vectors import Counting, fake, project, sync  # noqa: E402,F401

DML, CUDA, COREML = "DmlExecutionProvider", "CUDAExecutionProvider", "CoreMLExecutionProvider"
TEXTS = [("급여 지급일 안내 " * (1 + n % 9)) + f"문서 {n}" for n in range(60)]


@pytest.fixture(autouse=True)
def steady(request, monkeypatch):
    """The choice must not hang on the machine that runs the tests: the memory guard sees a small process (the test
    run itself may hold gigabytes on a CI runner), and a graphics provider is "slower" only in the tests about that
    (a busy runner can take longer for the fake device's arithmetic than for the CPU's short sleep)."""
    if "memory_settings" not in request.node.name:
        monkeypatch.setattr(osdep, "rss_mb", lambda: 100.0)
        monkeypatch.setattr(osdep, "peak_rss_mb", lambda: 150.0)
    if "slower" not in request.node.name:
        monkeypatch.setattr(ed, "SLOWER", 1e9)


@pytest.fixture
def tok(monkeypatch):
    monkeypatch.setattr(vectors, "load_tokenizer", lambda folder: FakeTokenizer())


def embedder(tmp_path, ort, mode="auto", keep=True):
    return vectors.OnnxEmbedder(tmp_path, mode=mode, ort=ort, keep=keep)


# --- choosing --------------------------------------------------------------------------------------

def test_the_order_of_providers_and_the_modes():
    found = [CPU, "AzureExecutionProvider", COREML, DML, CUDA, "ROCMExecutionProvider"]
    assert ed.candidates("auto", found) == [CUDA, DML, COREML, "ROCMExecutionProvider"]
    assert ed.candidates("gpu", [CPU, COREML]) == [COREML]
    assert ed.candidates("cpu", found) == [] and ed.candidates("auto", [CPU, "AzureExecutionProvider"]) == []
    assert ed.label(COREML) == "GPU (CoreML)" and ed.label(CPU) == "CPU" and ed.name(DML) == "DirectML"
    with pytest.raises(ValueError):
        ed.check_mode("fast")
    for bad in (-1, 17, True, "4", 2.5):
        with pytest.raises(ValueError):
            ed.check_threads(bad)


def test_cpu_threads_leave_one_for_the_screen(monkeypatch):
    monkeypatch.setattr(osdep, "physical_cores", lambda: 18)
    assert ed.cpu_threads(0) == 7
    monkeypatch.setattr(osdep, "physical_cores", lambda: 4)
    assert ed.cpu_threads(0) == 3 and ed.cpu_threads(6) == 6
    monkeypatch.setattr(osdep, "physical_cores", lambda: 1)
    assert ed.cpu_threads(0) == 1
    assert osdep.physical_cores() >= 1


def test_the_settings_auto_cpu_only_gpu_first(tmp_path):
    settings = backends.load_settings()[0]
    assert settings["semantic_device"] == "auto" and settings["semantic_threads"] == 0 and ed.setting() == "auto"
    backends.update_settings({"semantic_device": "gpu", "semantic_threads": 3})
    assert ed.setting() == "gpu" and ed.threads_setting() == 3
    backends.update_settings({"semantic_device": "cpu"})
    assert ed.setting() == "cpu" and backends.load_settings()[0]["semantic_threads"] == 3
    with pytest.raises(ValueError):
        backends.update_settings({"semantic_device": "npu"})
    with pytest.raises(ValueError):
        backends.update_settings({"semantic_threads": 99})
    assert ed.setting() == "cpu"
    path = backends.settings_path()  # a file with a damaged value keeps the default for it
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "semantic_device": 7, "semantic_threads": "x"}), encoding="utf-8")
    assert ed.setting() == "auto" and ed.threads_setting() == 0


def test_cpu_only_never_touches_a_graphics_provider(tmp_path, tok):
    ort = FakeOrt(providers=[CUDA, DML, CPU])
    made = embedder(tmp_path, ort, mode="cpu")
    assert made.provider == CPU and [p for p, _ in ort.created] == [CPU]
    assert made.describe()["available"] == [CUDA, DML, CPU]


def test_a_provider_that_cannot_start_means_the_cpu_and_is_not_tried_again(tmp_path, tok):
    ort = FakeOrt(providers=[DML, CPU], broken=[DML])
    made = embedder(tmp_path, ort, mode="gpu")
    told = made.describe()
    assert made.provider == CPU and "DirectML: 쓸 수 없음" in told["reason"] and "could not create" in told["reason"]
    assert ed.get_verdict(DML, vectors.MODEL_ID, ort.__version__)["ok"] is False
    ort.broken.clear()
    again = embedder(tmp_path, ort, mode="gpu")  # the kept verdict: no second try for this model and version
    assert again.provider == CPU and [p for p, _ in ort.created].count(DML) == 0
    ort.__version__ = "10.0.0-fake"  # another onnxruntime: checked anew
    assert embedder(tmp_path, ort, mode="gpu").provider == DML


def test_a_parity_mismatch_means_the_cpu_and_the_verdict_is_kept(tmp_path, tok):
    ort = FakeOrt(providers=[COREML, CPU], drift={COREML: 0.5})
    made = embedder(tmp_path, ort, mode="gpu")
    verdict = ed.get_verdict(COREML, vectors.MODEL_ID, ort.__version__)
    assert made.provider == CPU and verdict["ok"] is False and verdict["cos"] < ed.PARITY_MIN
    assert "CoreML: CPU와 결과가 다름" in made.describe()["reason"]
    assert ed.state_path().parent == backends.settings_path().parent  # beside settings.json
    created = len(ort.created)
    assert embedder(tmp_path, ort, mode="gpu").provider == CPU and len(ort.created) == created + 1  # the CPU only


def test_a_close_enough_provider_is_used_the_best_first(tmp_path, tok):
    ort = FakeOrt(providers=[COREML, DML, CUDA, CPU], drift={CUDA: 1e-5}, slow={CPU: 0.01})
    made = embedder(tmp_path, ort)
    assert made.provider == CUDA and made.describe()["reason"] is None
    verdict = ed.get_verdict(CUDA, vectors.MODEL_ID, ort.__version__)
    assert verdict["ok"] and verdict["cos"] >= ed.PARITY_MIN and not verdict["slower"]
    gpu = made.embed(TEXTS)
    cpu = embedder(tmp_path, ort, mode="cpu").embed(TEXTS)
    assert float(np.min(np.sum(gpu * cpu, axis=1))) >= ed.PARITY_MIN


def test_auto_passes_over_a_slower_provider_and_gpu_first_does_not(tmp_path, tok):
    ort = FakeOrt(providers=[COREML, CPU], slow={COREML: 0.02})
    made = embedder(tmp_path, ort, mode="auto")
    assert made.provider == CPU and "CoreML: CPU보다 느림" in made.describe()["reason"]
    assert embedder(tmp_path, ort, mode="gpu").provider == COREML  # GPU 우선: right, if slow


# --- running --------------------------------------------------------------------------------------

def test_graphics_runs_are_padded_to_buckets_and_vectors_do_not_change(tmp_path, tok):
    ort = FakeOrt(providers=[DML, CPU], slow={CPU: 0.002})
    made = embedder(tmp_path, ort)
    assert made.provider == DML
    ort.runs.clear()
    texts = TEXTS + ["가 " * 300, "나 " * 700, "짧음"] + ["다 라"] * 200
    got = made.embed(texts)
    shapes = [shape for provider, shape in ort.runs if provider == DML]
    assert shapes and {width for _, width in shapes} <= set(ed.BUCKETS)
    assert all(rows <= ed.GPU_ROWS and rows * width <= ed.GPU_TOKENS for rows, width in shapes)
    assert all(rows == ed.rows_for(DML, width) for rows, width in shapes)  # filled up: one shape per bucket
    assert len(set(shapes)) <= len(ed.BUCKETS)
    cpu = embedder(tmp_path, ort, mode="cpu")
    ort.runs.clear()
    assert np.allclose(got, cpu.embed(texts), atol=1e-5)  # padding is masked: the same vectors
    assert all(rows <= ed.CPU_ROWS and rows * width <= ed.CPU_TOKENS or rows == 1 for _, (rows, width) in ort.runs)


def test_session_options(tmp_path, tok, monkeypatch):
    monkeypatch.setattr(osdep, "physical_cores", lambda: 6)
    ort = FakeOrt(providers=[DML, CPU], slow={CPU: 0.002})
    made = embedder(tmp_path, ort)
    options = dict(ort.created)
    assert made.provider == DML and made.describe()["threads"] == 5
    for provider in (CPU, DML):
        assert options[provider].graph_optimization_level == ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        assert options[provider].enable_mem_pattern is False and options[provider].intra_op_num_threads == 5
    assert options[CPU].enable_cpu_mem_arena is False
    ort.created.clear()
    made.embed(TEXTS)
    made.embed(TEXTS)
    assert ort.created == []  # one session for every batch


def test_out_of_memory_halves_the_batch_and_goes_on_on_the_device(tmp_path, tok):
    ort = FakeOrt(providers=[DML, CPU], oom_over={DML: 20}, slow={CPU: 0.002})
    made = embedder(tmp_path, ort)
    ort.runs.clear()
    texts = ["다 라"] * 100
    got = made.embed(texts)
    assert made.provider == DML and made.describe()["switched"] is None
    done = [rows for provider, (rows, _) in ort.runs if provider == DML and rows <= 20]
    assert sum(done) >= 100 and made.engine.caps[64] <= 20 and len(set(done)) == 1
    assert all(provider == DML for provider, _ in ort.runs)
    assert np.allclose(got, embedder(tmp_path, ort, mode="cpu").embed(texts), atol=1e-5)


def test_a_device_lost_at_run_time_moves_to_the_cpu_and_keeps_what_was_done(tmp_path, tok):
    ort = FakeOrt(providers=[DML, CPU], die_after={DML: 3}, slow={CPU: 0.002})  # 2 parity runs, then 1 batch
    made = embedder(tmp_path, ort)
    assert made.provider == DML
    ort.runs.clear()
    texts = [("가 " * n) for n in range(1, 400, 3)]  # several buckets: several runs
    got = made.embed(texts)
    told = made.describe()
    assert made.provider == CPU and "DirectML" in told["switched"] and "DEVICE_REMOVED" in told["switched"]
    gpu_rows = [rows for provider, (rows, _) in ort.runs if provider == DML]
    assert len(gpu_rows) == 2  # one finished, one failed and done again on the CPU
    assert np.allclose(got, embedder(tmp_path, ort, mode="cpu").embed(texts), atol=1e-5)
    ort.runs.clear()
    made.embed(["또 하나"])
    assert [provider for provider, _ in ort.runs] == [CPU]  # it stays on the CPU


def test_questions_run_on_the_cpu_session(tmp_path, tok):
    ort = FakeOrt(providers=[CUDA, CPU], slow={CPU: 0.002})
    made = embedder(tmp_path, ort)
    assert made.provider == CUDA
    ort.runs.clear()
    made.embed(["월급은 언제 들어오나요?"], "query")
    assert [provider for provider, _ in ort.runs] == [CPU]


def test_the_benchmark_measures_each_provider_against_the_cpu(tmp_path, tok):
    ort = FakeOrt(providers=[COREML, DML, CPU], drift={COREML: 0.5})
    made = embedder(tmp_path, ort, mode="cpu")
    rows = made.benchmark(40, "auto")
    assert [row["name"] for row in rows] == ["CPU", "DirectML", "CoreML"]
    by = {row["name"]: row for row in rows}
    assert by["CPU"]["result"] == "기준" and by["CPU"]["rate"] > 0
    assert by["DirectML"]["ok"] and by["DirectML"]["parity"] >= ed.PARITY_MIN and by["DirectML"]["result"].startswith("통과")
    assert not by["CoreML"]["ok"] and by["CoreML"]["result"].startswith("불일치 (128토큰 이하 ")  # CoreML: short ones only
    assert [row["name"] for row in made.benchmark(10, "cpu")] == ["CPU"]
    ed_seconds = ed.BENCH_SECONDS
    try:
        ed.BENCH_SECONDS = 0.0  # a slow device: measured on its first part only, and said so
        slow = {row["name"]: row for row in made.benchmark(40, "gpu")}
    finally:
        ed.BENCH_SECONDS = ed_seconds
    assert slow["DirectML"]["measured"] == 8 and slow["DirectML"]["result"].endswith("(앞 8개로 측정)")
    assert len(ed.synthetic(200)) == 200 and ed.synthetic(5) == ed.synthetic(5)


# --- the index and the job ----------------------------------------------------------------------

def test_the_rules_for_vectors_of_several_devices():
    assert ed.index_verdict({}) == {"ok": True, "mixed": False, "devices": ["CPU"], "line": "색인을 만든 장치: CPU"}
    both = ed.index_verdict({CPU: {"parity": True}, COREML: {"parity": True}})
    assert both["ok"] and both["mixed"] and "결과 일치 확인됨" in both["line"]
    unsure = ed.index_verdict({CPU: {"parity": True}, DML: {"parity": False}})
    assert not unsure["ok"] and "DirectML" in unsure["line"] and "새로 만들기" in unsure["line"]


class OnDevice(Counting):
    """The fake embedder, saying it runs on a graphics provider; it can fail as a whole after some batches."""

    def __init__(self, provider=DML, fail_at=None, parity=True):
        super().__init__()
        self.provider, self.fail_at, self.calls = provider, fail_at, 0
        self.info = {"provider": provider, "ort": "9.9.9-fake", "parity": {provider: {"ok": parity, "cos": 0.9999}}}
        self.backup = None

    def embed(self, texts):
        self.calls += 1
        if self.fail_at is not None and self.calls >= self.fail_at:
            raise vectors.EmbedError("의미 검색 작업이 중간에 끝났습니다.")
        return super().embed(texts)

    def fallback(self):
        self.backup = Counting()
        return self.backup


def index_info(project, key="devices"):
    con = duckdb.connect(str(vectors.cache_path(project, vectors.FakeEmbedder().id)), read_only=True)
    try:
        held = con.execute("SELECT v FROM info WHERE k = ?", [key]).fetchone()
    finally:
        con.close()
    return json.loads(held[0]) if held else None


def test_the_index_records_the_provider_that_made_it(project):
    worker = OnDevice()
    assert vectors.start(project, auto=False, make_worker=lambda: worker)
    vectors.wait_idle(project)
    devices = index_info(project)
    assert list(devices) == [DML] and devices[DML]["parity"] is True and devices[DML]["ort"] == "9.9.9-fake"
    shown = vectors.status(project)["device"]["index"]
    assert shown["ok"] and shown["devices"] == ["DirectML"] and vectors.verify(project)["ok"]


def test_a_graphics_process_that_dies_is_replaced_by_the_cpu_from_the_last_batch(project, monkeypatch):
    monkeypatch.setattr(vectors, "BATCH", 1)
    worker = OnDevice(fail_at=2)
    assert vectors.start(project, auto=False, make_worker=lambda: worker)
    vectors.wait_idle(project)
    job = vectors._jobs[str(project.root)]
    status = vectors.status(project)
    assert job.state == "done" and status["phase"] == "latest"
    assert len(worker.texts) == 1 and len(worker.backup.texts) == 2  # nothing lost, nothing done twice
    assert sorted(worker.texts + worker.backup.texts) == sorted(set(worker.texts + worker.backup.texts))
    assert "DirectML" in job.switched
    assert status["device"]["switched_line"].startswith("그래픽 장치 오류로 CPU로 전환했습니다 (DirectML")
    devices = index_info(project)
    assert set(devices) == {DML, CPU} and all(about["parity"] for about in devices.values())
    assert status["device"]["index"]["mixed"] and status["device"]["index"]["ok"]


def test_a_switch_inside_the_worker_is_shown(project, monkeypatch):
    monkeypatch.setattr(vectors, "BATCH", 1)

    class Switching(OnDevice):
        def embed(self, texts):
            out = super().embed(texts)
            if self.calls == 2:
                self.provider, self.switched = CPU, "DirectML: RuntimeError: device hung"
            return out

    worker = Switching()
    worker.switched = None
    assert vectors.start(project, auto=False, make_worker=lambda: worker)
    vectors.wait_idle(project)
    job = vectors._jobs[str(project.root)]
    assert job.switched == "DirectML: RuntimeError: device hung" and job.provider == CPU
    assert set(index_info(project)) == {DML, CPU}


def test_an_index_with_unchecked_graphics_vectors_asks_for_a_rebuild(project):
    worker = OnDevice(parity=False)
    assert vectors.start(project, auto=False, make_worker=lambda: worker)
    vectors.wait_idle(project)
    assert index_info(project)[DML]["parity"] is False
    found = vectors.verify(project)
    assert not found["ok"] and found["fix"] == "rebuild"
    assert [p["code"] for p in found["problems"]] == ["device"] and "DirectML" in found["problems"][0]["words"]
    assert vectors.status(project)["device"]["index"]["ok"] is False
    assert vectors.rebuild(project, make_worker=Counting)  # 새로 만들기 on the CPU mends it
    vectors.wait_idle(project)
    assert list(index_info(project)) == [CPU] and vectors.verify(project)["ok"]


def test_questions_get_a_cpu_process_while_the_index_builds_on_a_graphics_device(monkeypatch, tmp_path):
    monkeypatch.setattr(vectors, "model_dir", lambda: tmp_path)  # a real model's key, no process started
    monkeypatch.setattr(vectors, "on_battery", lambda: False)
    assert vectors.build_role() == (vectors.BUILD, None)  # never looked: it may be a graphics device
    ed.record_seen([DML, CPU], "9.9.9", vectors.MODEL_ID)
    ed.put_verdict(DML, vectors.MODEL_ID, "9.9.9", {"ok": True, "cos": 0.9999, "slower": False})
    assert vectors.build_role() == (vectors.BUILD, None)
    query, build = vectors.service(), vectors.service(*vectors.build_role())
    assert query is not build and query.role == vectors.QUERY and build.role == vectors.BUILD
    monkeypatch.setattr(vectors, "on_battery", lambda: True)
    assert vectors.build_role() == (vectors.QUERY, None)  # on battery: the CPU, shared
    monkeypatch.setattr(vectors, "on_battery", lambda: False)
    ed.put_verdict(DML, vectors.MODEL_ID, "9.9.9", {"ok": False, "cos": 0.9})
    assert vectors.build_role() == (vectors.QUERY, None)  # unfit: one CPU process for both
    ed.put_verdict(DML, vectors.MODEL_ID, "9.9.9", {"ok": True, "cos": 0.9999, "slower": True})
    assert vectors.build_role() == (vectors.QUERY, None)  # 자동 passes over a slower one
    backends.update_settings({"semantic_device": "gpu"})
    assert vectors.build_role() == (vectors.BUILD, None)  # GPU 우선 takes it
    backends.update_settings({"semantic_device": "cpu"})
    assert vectors.build_role() == (vectors.QUERY, None)
    ed.record_seen([CPU], "9.9.9", vectors.MODEL_ID)
    backends.update_settings({"semantic_device": "auto"})
    assert vectors.build_role() == (vectors.QUERY, None)  # nothing but the CPU
    vectors.close_service()
    vectors._service.clear()


# --- what the screens and the CLI show -------------------------------------------------------------

def test_the_status_lines_of_the_device(project, monkeypatch):
    device = vectors.status(project)["device"]
    assert device["line"] == "계산 장치: CPU (쓸 수 있는 그래픽 장치 없음)"
    assert device["available_line"] == "사용 가능한 장치: CPU" and device["cpu_only"] is True
    assert device["setting"] == "auto" and device["setting_words"] == "자동" and device["query_line"] == ed.QUERY_LINE
    assert device["note"] == (ed.CPU_ONLY_WINDOWS if osdep.WINDOWS else ed.CPU_ONLY_OTHER) and device["docs"] == ed.DOCS
    monkeypatch.setattr(osdep, "WINDOWS", True)
    note = vectors.status(project)["device"]["note"]
    assert note == "Windows용 기본 빌드는 CPU만 사용합니다. 그래픽 가속을 쓰려면 DirectML 지원 빌드가 필요합니다."
    assert "설치" not in note and "회사" not in note
    backends.update_settings({"semantic_device": "cpu"})
    assert vectors.status(project)["device"]["line"] == "계산 장치: CPU"


def test_the_status_of_a_graphics_device_with_its_verdicts(project, monkeypatch, tmp_path):
    monkeypatch.setattr(vectors, "model_dir", lambda: tmp_path)
    monkeypatch.setattr(vectors, "on_battery", lambda: False)
    ed.put_verdict(COREML, vectors.MODEL_ID, "1.32.0", {"ok": False, "cos": 0.9941})
    ed.put_verdict(DML, vectors.MODEL_ID, "1.32.0", {"ok": True, "cos": 0.99995, "slower": False})
    described = {"provider": DML, "mode": "auto", "reason": None, "switched": None, "threads": 7}
    ed.record_seen([DML, COREML, "AzureExecutionProvider", CPU], "1.32.0", vectors.MODEL_ID, described, vectors.BUILD)
    ed._save_state(lambda data: data.setdefault("rates", {}).update({DML: 512.3}))
    device = vectors.device_status()
    assert device["line"] == "계산 장치: GPU (DirectML)" and device["available_line"] == "사용 가능한 장치: DirectML, CoreML, CPU"
    assert device["rate_line"] == "초당 512.3개 조각" and device["threads"] == 7 and not device["cpu_only"]
    assert device["parity_line"] == ("일치 확인: DirectML: CPU와 결과 일치 (최소 유사도 0.9999) · "
                                     "CoreML: CPU와 결과가 다름 (최소 유사도 0.9941, 기준 0.999)")
    assert device["note"] is None
    monkeypatch.setattr(vectors, "on_battery", lambda: True)
    assert vectors.device_status()["line"] == "계산 장치: CPU (배터리로 실행 중이라 CPU 사용)"


def run(capsys, *words):
    with pytest.raises(SystemExit) as stop:
        cli.main(["embed", *[str(w) for w in words]])
    out = capsys.readouterr()
    return stop.value.code, out.out, out.err


def test_the_cli_status_and_benchmark(project, capsys):
    code, out, _ = run(capsys, "status", project.root)
    lines = out.splitlines()
    assert lines[8].startswith("계산 장치: CPU") and "설정: 자동" in lines[8] and lines[9] == "사용 가능한 장치: CPU"
    assert any(line.startswith(ed.CPU_ONLY_OTHER if not osdep.WINDOWS else ed.CPU_ONLY_WINDOWS) for line in lines)
    code, out, _ = run(capsys, "status", project.root, "--json")
    assert json.loads(out)["device"]["provider"] == CPU
    code, out, _ = run(capsys, "benchmark", "--chunks", "20", "--json")
    found = json.loads(out)
    assert code == 0 and found["ok"] and found["chunks"] == 20 and [row["name"] for row in found["rows"]] == ["CPU"]
    assert found["rows"][0]["result"] == "기준" and found["line"].startswith("장치 시험 (20개 조각): CPU 초당")
    code, out, _ = run(capsys, "bench", project.root, "--device", "cpu", "--chunks", "10")
    assert code == 0 and "장치" in out.splitlines()[1] and out.splitlines()[2].startswith("CPU")
    code, _, err = run(capsys, "benchmark", "--chunks", "0")
    assert code == 1 and "--chunks" in err


def test_the_cli_benchmark_without_a_model(monkeypatch, capsys):
    monkeypatch.setenv(vectors.ENV, "off")
    code, out, _ = run(capsys, "benchmark", "--json")
    assert code == 2 and json.loads(out)["ok"] is False


def test_the_settings_routes_of_the_device(project):
    from starlette.testclient import TestClient

    from askdb import web

    base, post = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=base) as client:
        client.cookies.set("askdb_8765", "tok")
        path = "/api/projects/t/semantic"
        assert client.get(path).json()["device"]["setting"] == "auto"
        shown = client.put(path, json={"device": "gpu"}, headers=post).json()
        assert shown["device"]["setting"] == "gpu" and shown["device"]["setting_words"] == "GPU 우선"
        assert client.put(path, json={"device": "tpu"}, headers=post).status_code == 400
        assert client.put(path, json={"threads": 4}, headers=post).json()["device"]["threads_setting"] == 4
        assert client.put(path, json={"threads": 40}, headers=post).status_code == 400
        assert backends.load_settings()[0]["semantic_threads"] == 4
        found = client.post(path + "/benchmark", json={"device": "auto", "chunks": 20}, headers=post).json()
        assert found["ok"] and found["rows"][0]["name"] == "CPU"
        assert client.post(path + "/benchmark", json={"chunks": 5}, headers=post).status_code == 400
        assert client.post(path + "/benchmark", json={"device": "x"}, headers=post).status_code == 400


def test_the_worker_process_says_its_device_and_benchmarks(project):
    worker = vectors.Worker(vectors.FakeEmbedder().id, vectors.FakeEmbedder().dim, vectors.BENCH, "cpu")
    try:
        assert worker.device["provider"] == CPU and worker.provider == CPU
        worker.embed(["급여"])
        reply = worker.benchmark(12, "auto")
        assert reply["chunks"] == 12 and reply["bench"][0]["name"] == "CPU"
    finally:
        worker.close()


# --- the real onnxruntime ------------------------------------------------------------------------

def _real_ort():
    return pytest.importorskip("onnxruntime")


def test_real_onnxruntime_on_the_cpu_with_a_hand_made_model(tmp_path, tok):
    ort = _real_ort()
    tiny_model(tmp_path / "model.onnx")
    made = vectors.OnnxEmbedder(tmp_path, mode="cpu", ort=ort, keep=False)
    assert made.provider == CPU
    got = made.embed(TEXTS[:10])
    again = made.embed(TEXTS[:10][::-1])[::-1]
    assert got.shape == (10, vectors.DIM) and np.allclose(np.linalg.norm(got, axis=1), 1)
    assert np.allclose(got, again, atol=1e-5)  # order and padding do not matter
    rows = made.benchmark(20, "cpu")
    assert rows[0]["name"] == "CPU" and rows[0]["rate"] > 0


def test_real_coreml_with_a_hand_made_model_when_present(tmp_path, tok):
    ort = _real_ort()
    if COREML not in ort.get_available_providers():
        pytest.skip("no CoreML in this onnxruntime")
    tiny_model(tmp_path / "model.onnx")
    made = vectors.OnnxEmbedder(tmp_path, mode="gpu", ort=ort, keep=False)
    verdict = made.describe()["parity"][COREML]
    assert made.provider == (COREML if verdict["ok"] else CPU)  # either way, never a crash
    cpu = vectors.OnnxEmbedder(tmp_path, mode="cpu", ort=ort, keep=False)
    assert float(np.min(np.sum(made.embed(TEXTS) * cpu.embed(TEXTS), axis=1))) >= (ed.PARITY_MIN if verdict["ok"] else -1)


def _real_model() -> Path | None:
    for given in (os.environ.get("ASKDB_REAL_MODEL"), os.environ.get(vectors.DIR_ENV)):
        if given:
            for place in (Path(given), Path(given) / vectors.NAME):
                if all((place / name).is_file() for name in vectors.FILES):
                    return place
    place = Path(vectors.__file__).resolve().parent.parent / "models" / vectors.NAME
    return place if all((place / name).is_file() for name in vectors.FILES) else None


def test_real_model_on_coreml_falls_back_or_agrees(monkeypatch):
    """Where the bundled model and CoreML both are: CoreML is used only if it agrees with the CPU."""
    ort = _real_ort()
    folder = _real_model()
    if folder is None or COREML not in ort.get_available_providers():
        pytest.skip("no model files or no CoreML here")
    pytest.importorskip("tokenizers")
    made = vectors.OnnxEmbedder(folder, mode="gpu", ort=ort, keep=False)
    verdict = made.describe()["parity"][COREML]
    assert made.provider == (COREML if verdict.get("ok") else CPU)
    if not verdict.get("ok"):
        assert "CoreML" in made.describe()["reason"]
    q = made.embed(["퇴직금은 어떻게 계산하나요?"], "query")[0]
    p = made.embed(["퇴직연금 적립금 산정 방식과 지급 절차", "점심 메뉴는 매일 바뀝니다"])
    assert p[0] @ q > p[1] @ q


# --- memory --------------------------------------------------------------------------------------

def test_runs_are_bounded_by_the_token_budget_and_the_memory_guard_halves_them(tmp_path, tok, monkeypatch):
    monkeypatch.setattr(ed, "GUARD_EVERY", 0.0)
    held = {"mb": 100.0}
    ort = FakeOrt()
    made = embedder(tmp_path, ort, mode="cpu")
    made.engine.rss = lambda: held["mb"]
    texts = ["가 " * 120] * 64  # 122 tokens each
    ort.runs.clear()
    made.embed(texts)
    assert all(rows * width <= ed.CPU_TOKENS for _, (rows, width) in ort.runs) and made.engine.guarded == 0
    first = max(rows for _, (rows, _) in ort.runs)
    held["mb"] = made.engine.memory_mb + 1  # above 색인 메모리 한도
    ort.runs.clear()
    got = made.embed(texts)
    rows = [rows for _, (rows, _) in ort.runs]
    assert made.engine.guarded >= 1 and made.engine.cpu_tokens < ed.CPU_TOKENS
    assert rows[0] == first and max(rows[1:]) <= first // 2  # the runs after the look are halved
    assert made.engine.cpu_tokens >= ed.MIN_TOKENS
    held["mb"] = 100.0
    assert np.allclose(got, made.embed(texts), atol=1e-5)  # smaller runs, the same vectors


def test_the_memory_guard_halves_graphics_runs_too(tmp_path, tok, monkeypatch):
    monkeypatch.setattr(ed, "GUARD_EVERY", 0.0)
    ort = FakeOrt(providers=[DML, CPU], slow={CPU: 0.002})
    made = embedder(tmp_path, ort)
    assert made.provider == DML
    made.engine.rss = lambda: 99999.0
    ort.runs.clear()
    made.embed(["다 라"] * 300)
    shapes = [shape for provider, shape in ort.runs if provider == DML]
    assert all(rows * width <= ed.GPU_TOKENS for rows, width in shapes)
    assert shapes[0][0] == ed.GPU_ROWS and shapes[-1][0] < ed.GPU_ROWS and made.engine.caps[64] < ed.GPU_ROWS


def test_every_session_has_no_memory_arena(tmp_path, tok):
    ort = FakeOrt(providers=[COREML, CPU], slow={CPU: 0.002})
    embedder(tmp_path, ort)
    assert {provider for provider, _ in ort.created} == {COREML, CPU}
    assert all(options.enable_cpu_mem_arena is False for _, options in ort.created)


def test_memory_settings_lines_and_peaks(project, capsys):
    from starlette.testclient import TestClient

    from askdb import web

    assert ed.memory_setting() == ed.MEMORY_MB == 2048
    assert osdep.peak_rss_mb() > 0 and osdep.rss_mb() > 0
    device = vectors.status(project)["device"]
    assert device["memory_mb"] == 2048 and device["memory_line"] == "색인 메모리 한도 2,048 MB"
    base, post = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=base) as client:
        client.cookies.set("askdb_8765", "tok")
        path = "/api/projects/t/semantic"
        assert client.put(path, json={"memory_mb": 1024}, headers=post).json()["device"]["memory_mb"] == 1024
        assert client.put(path, json={"memory_mb": 100}, headers=post).status_code == 400
    assert backends.load_settings()[0]["semantic_memory_mb"] == 1024
    worker = OnDevice(provider=CPU)
    worker.peak_mb = 321.0
    assert vectors.start(project, auto=False, make_worker=lambda: worker)
    vectors.wait_idle(project)
    assert vectors.status(project)["device"]["memory_line"] == "최대 메모리 321 MB (한도 1,024 MB)"
    code, out, _ = run(capsys, "benchmark", "--chunks", "10")
    assert code == 0 and "최대 메모리" in out.splitlines()[1] and "MB" in out.splitlines()[2]


def test_coreml_runs_hold_few_rows_and_short_chunks(tmp_path, tok):
    assert ed.rows_for(COREML, 64) == 2 and ed.rows_for(DML, 64) == ed.GPU_ROWS
    ort = FakeOrt(providers=[COREML, CPU])
    made = embedder(tmp_path, ort, mode="gpu")
    assert made.provider == COREML
    ort.runs.clear()
    texts = ["다 라"] * 50 + ["가 " * 300] * 3
    got = made.embed(texts)
    coreml = [shape for provider, shape in ort.runs if provider == COREML]
    assert max(rows for rows, _ in coreml) == 2 and max(width for _, width in coreml) <= 128
    assert [rows for provider, (rows, width) in ort.runs if provider == CPU] == [3]  # the long ones on the CPU
    assert np.allclose(got, embedder(tmp_path, ort, mode="cpu").embed(texts), atol=1e-5)


def test_a_graphics_device_over_the_memory_limit_twice_gives_way_to_the_cpu(tmp_path, tok, monkeypatch):
    monkeypatch.setattr(ed, "GUARD_EVERY", 0.0)
    ort = FakeOrt(providers=[DML, CPU], slow={CPU: 0.002})
    made = embedder(tmp_path, ort)
    made.engine.rss = lambda: 99999.0
    got = made.embed(["다 라 " * n for n in range(1, 300)])
    assert made.provider == CPU and "메모리 한도 2,048 MB 초과" in made.describe()["switched"]
    assert np.allclose(got, embedder(tmp_path, ort, mode="cpu").embed(["다 라 " * n for n in range(1, 300)]), atol=1e-5)


def test_a_parity_check_that_uses_too_much_memory_fails(tmp_path, tok, monkeypatch):
    ort = FakeOrt(providers=[COREML, CPU])
    monkeypatch.setattr(osdep, "rss_mb", lambda: 99999.0)
    made = embedder(tmp_path, ort, mode="gpu")
    assert made.provider == CPU and "메모리를 너무 많이 씀" in made.describe()["reason"]
