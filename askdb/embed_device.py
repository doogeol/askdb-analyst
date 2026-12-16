"""계산 장치 of 의미 검색: which onnxruntime ExecutionProvider embeds, and the safety around it.

- The setting 설정 › 의미 검색 › 계산 장치 (`semantic_device`): 자동 (auto, the default) · CPU만 (cpu) ·
  GPU 우선 (gpu). Auto and GPU 우선 try, among the providers this onnxruntime has, CUDA > DirectML >
  CoreML > ROCm, else the CPU. The standard Windows wheel (the one the release bundles) has only the CPU.
- A graphics provider is used only after a parity check: four fixed sentences embedded by it and by the
  CPU must agree (cosine >= PARITY_MIN for every one). The verdict is kept per provider, model and
  onnxruntime version in `embed-devices.json` beside settings.json, so the check runs once. In 자동 a
  provider more than SLOWER times slower than the CPU on that check is passed over too (CoreML with the
  int8 e5 model is: measured about 23x slower on an Apple Silicon Mac). Any failure means the CPU, with
  the reason kept and shown; it never stops 의미 검색.
- Graphics providers get fixed shapes: each run is padded to a length of BUCKETS and holds up to
  GPU_ROWS sequences within GPU_TOKENS; an out-of-memory error halves the run and tries again; any other
  error at run time moves the session to the CPU for good (this process) and the run is done again
  there, so no finished work is lost.
- Questions (one short query) always run on the CPU session: a cold or busy graphics device would only
  slow every answer (measured: 2 ms on the CPU, 63 ms with CoreML).

No document text is written anywhere by this module: the parity and benchmark texts are fixed.
"""
from __future__ import annotations

import contextlib
import importlib
import json
import math
import os
import threading
import time
from pathlib import Path

from . import osdep

CPU = "CPUExecutionProvider"
GPU_ORDER = ("CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider", "ROCMExecutionProvider")
NAMES = {"CUDAExecutionProvider": "CUDA", "DmlExecutionProvider": "DirectML", "CoreMLExecutionProvider": "CoreML",
         "ROCMExecutionProvider": "ROCm", CPU: "CPU", "AzureExecutionProvider": "Azure"}
MODES = ("auto", "cpu", "gpu")
MODE_WORDS = {"auto": "자동", "cpu": "CPU만", "gpu": "GPU 우선"}
MAX_THREADS = 16

BUCKETS = (64, 128, 256, 512)
GPU_TOKENS = 8192  # padded tokens of one graphics run: 128 rows of 64, 64 of 128, 32 of 256, 16 of 512
GPU_ROWS = 128
# CoreML keeps a compiled copy per input shape and its memory grows with the batch: measured with the int8
# e5 model, about 150 MB a row at 64 tokens, never given back (16 rows: 2.4 GB; 128 rows would be ~19 GB).
# So CoreML gets at most 2 rows and 128 tokens; longer chunks go to the CPU session (about 1.3 GB in all).
PROVIDER_ROWS = {"CoreMLExecutionProvider": 2}
PROVIDER_WIDTH = {"CoreMLExecutionProvider": 128}
CPU_TOKENS = 2048  # padded tokens of one CPU run (bounds the worker's memory, as before)
MIN_TOKENS = 512  # the memory guard never cuts a CPU run below one full-length chunk
MEMORY_MB = 2048  # 색인 메모리 한도: above this the worker halves its runs and collects garbage
MEMORY_RANGE = (512, 16384)
GUARD_EVERY = 0.5  # seconds between looks at the worker's memory
CPU_ROWS = 32
BENCH_SECONDS = 20.0  # 장치 시험 stops measuring a slow device after this long
GPU_REQUEST = 256  # chunks the job asks a graphics worker for at a time (CPU: vectors.BATCH)

PARITY_MIN = 0.999
SLOWER = 2.0
PARITY_TEXTS = ["passage: 급여는 매월 25일에 지급되며, 휴일이면 그 전날 들어옵니다.",
                "passage: Refunds can be requested within seven days of purchase with the receipt.",
                "query: 연차 휴가는 입사일을 기준으로 계산하나요?",
                "passage: 회의실 예약은 사내 시스템에서 하루 전까지 신청합니다. Meeting rooms are booked a day ahead."]

CPU_ONLY_WINDOWS = "Windows용 기본 빌드는 CPU만 사용합니다. 그래픽 가속을 쓰려면 DirectML 지원 빌드가 필요합니다."
CPU_ONLY_OTHER = "이 설치본의 onnxruntime에는 그래픽 장치 지원이 없어 CPU만 사용합니다."
DOCS = "docs/gpu-embeddings.md"
QUERY_LINE = "질문 검색: 항상 CPU (짧은 질문 하나는 CPU가 더 빠릅니다)"


class DeviceError(RuntimeError):
    pass


def name(provider: str | None) -> str:
    return NAMES.get(provider or CPU, (provider or CPU).replace("ExecutionProvider", ""))


def label(provider: str | None) -> str:
    return "CPU" if (provider or CPU) == CPU else f"GPU ({name(provider)})"


def check_mode(value) -> str:
    if value in MODES:
        return value
    raise ValueError("계산 장치는 auto(자동), cpu(CPU만), gpu(GPU 우선) 중 하나여야 합니다.")


def check_threads(value) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_THREADS:
        return value
    raise ValueError(f"스레드 수는 0(자동)에서 {MAX_THREADS} 사이의 정수여야 합니다.")


def check_memory(value) -> int:
    low, high = MEMORY_RANGE
    if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
        return value
    raise ValueError(f"색인 메모리 한도는 {low}에서 {high} 사이의 MB 정수여야 합니다.")


def memory_setting() -> int:
    from . import backends

    value = backends.load_settings()[0].get("semantic_memory_mb", MEMORY_MB)
    low, high = MEMORY_RANGE
    return value if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high else MEMORY_MB


def setting() -> str:
    from . import backends

    value = backends.load_settings()[0].get("semantic_device", "auto")
    return value if value in MODES else "auto"


def threads_setting() -> int:
    from . import backends

    value = backends.load_settings()[0].get("semantic_threads", 0)
    return value if isinstance(value, int) and 0 <= value <= MAX_THREADS else 0


def cpu_threads(given: int = 0) -> int:
    """The CPU's intra-op threads: the setting, or min(physical cores, 8) less one for the screen."""
    if isinstance(given, int) and 1 <= given <= MAX_THREADS:
        return given
    return max(1, min(osdep.physical_cores(), 8) - 1)


def candidates(mode: str, available) -> list[str]:
    """The graphics providers to try, best first; [] for CPU만."""
    if mode == "cpu":
        return []
    return [provider for provider in GPU_ORDER if provider in set(available or ())]


def is_oom(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(word in text for word in ("failed to allocate", "out of memory", "outofmemory", "bad_alloc", " oom"))


def bucket(width: int) -> int:
    return next((size for size in BUCKETS if size >= width), width)


def rows_for(provider: str, width: int, caps: dict | None = None, tokens: int = CPU_TOKENS) -> int:
    if provider == CPU:
        return max(1, min(CPU_ROWS, tokens // max(1, width)))
    rows = max(1, min(GPU_ROWS, PROVIDER_ROWS.get(provider, GPU_ROWS), GPU_TOKENS // max(1, width)))
    return max(1, min(rows, (caps or {}).get(width, rows)))


def plan(lengths: list[int], provider: str, caps: dict | None = None,
         tokens: int = CPU_TOKENS) -> list[tuple[list[int], int]]:
    """Runs of the sequences of `lengths`, shortest first: [(indexes, padded width)]. The CPU pads a run
    to its longest; a graphics provider to the bucket of its longest, so it sees only a few shapes."""
    order = sorted(range(len(lengths)), key=lambda i: lengths[i])
    runs: list[tuple[list[int], int]] = []
    at = 0
    while at < len(order):
        if provider == CPU:
            longest, end = max(1, lengths[order[at]]), at
            while end < len(order) and end - at < CPU_ROWS and max(longest, lengths[order[end]]) * (end - at + 1) <= tokens:
                longest = max(longest, lengths[order[end]])
                end += 1
            end = max(end, at + 1)
            runs.append((order[at:end], max(1, max(lengths[i] for i in order[at:end]))))
        else:
            width = bucket(max(1, lengths[order[at]]))
            limit = rows_for(provider, width, caps)
            end = at
            while end < len(order) and end - at < limit and bucket(max(1, lengths[order[end]])) == width:
                end += 1
            end = max(end, at + 1)
            runs.append((order[at:end], width))
        at = end
    return runs


# --- the verdicts, kept beside the settings ---------------------------------------------------

_state_lock = threading.Lock()


def state_path() -> Path:
    from . import backends

    return backends.settings_path().parent / "embed-devices.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(change) -> None:
    with _state_lock, contextlib.suppress(OSError, ValueError, TypeError):
        data = load_state()
        change(data)
        path = state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        osdep.replace(temp, path)


def verdict_key(provider: str, model: str, ort_version: str) -> str:
    return f"{provider}|{model}|{ort_version}"


def get_verdict(provider: str, model: str, ort_version: str) -> dict | None:
    found = load_state().get("parity", {}).get(verdict_key(provider, model, ort_version))
    return found if isinstance(found, dict) else None


def put_verdict(provider: str, model: str, ort_version: str, verdict: dict) -> None:
    def change(data):
        data.setdefault("parity", {})[verdict_key(provider, model, ort_version)] = verdict

    _save_state(change)


def record_seen(available: list[str], ort_version: str, model: str, described: dict | None = None,
                role: str | None = None) -> None:
    """What a worker found: the providers, the onnxruntime version, and (per role) the device it chose."""
    def change(data):
        data.update(available=list(available), ort=ort_version, model=model)
        if described is not None and role:
            data.setdefault("last", {})[role] = described

    _save_state(change)


def gpu_expected(mode: str, state: dict | None = None) -> bool:
    """Whether a build worker could end up on a graphics provider (so questions get a CPU worker of their
    own). Unknown (never looked) counts as yes; a provider found unfit for this model and version, no."""
    if mode == "cpu":
        return False
    state = load_state() if state is None else state
    available = state.get("available")
    if not isinstance(available, list):
        return True
    for provider in candidates(mode, available):
        verdict = state.get("parity", {}).get(verdict_key(provider, str(state.get("model")), str(state.get("ort"))))
        if not isinstance(verdict, dict) or (verdict.get("ok") and not (mode == "auto" and verdict.get("slower"))):
            return True
    return False


def verdict_line(provider: str, verdict: dict | None) -> str:
    if not verdict:
        return f"{name(provider)}: 아직 확인하지 않음"
    if verdict.get("error"):
        return f"{name(provider)}: 쓸 수 없음 ({verdict['error']})"
    cos = verdict.get("cos")
    shown = f"최소 유사도 {math.floor(cos * 10000) / 10000:.4f}" if isinstance(cos, (int, float)) else ""
    if not verdict.get("ok"):
        return f"{name(provider)}: CPU와 결과가 다름 ({shown}, 기준 {PARITY_MIN})"
    slower = " · CPU보다 느림" if verdict.get("slower") else ""
    return f"{name(provider)}: CPU와 결과 일치 ({shown}){slower}"


def index_verdict(devices: dict | None) -> dict:
    """Whether vectors made on these devices may be searched together: {"ok", "mixed", "devices", "line"}.
    A graphics provider's vectors count only when its parity check passed when they were made."""
    devices = devices if isinstance(devices, dict) else {}
    names = [name(provider) for provider in devices] or ["CPU"]
    unsure = [name(p) for p, about in devices.items() if p != CPU and not (isinstance(about, dict) and about.get("parity"))]
    if unsure:
        line = (f"이 색인 일부는 CPU와 결과가 같은지 확인되지 않은 장치({', '.join(unsure)})로 만들어졌습니다. "
                "새로 만들기를 권합니다.")
        return {"ok": False, "mixed": len(devices) > 1, "devices": names, "line": line}
    if len(devices) > 1:
        return {"ok": True, "mixed": True, "devices": names,
                "line": f"색인을 만든 장치: {', '.join(names)} (결과 일치 확인됨)"}
    return {"ok": True, "mixed": False, "devices": names, "line": f"색인을 만든 장치: {names[0]}"}


# --- sessions ---------------------------------------------------------------------------------

def load_ort():
    return importlib.import_module("onnxruntime")


def session_options(ort, provider: str, threads: int):
    options = ort.SessionOptions()
    with contextlib.suppress(AttributeError):
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.log_severity_level = 3
    options.intra_op_num_threads = max(1, threads)
    options.inter_op_num_threads = 1
    options.enable_mem_pattern = False  # DirectML refuses it; with varying shapes it saves nothing
    # Every session, a graphics one too (its CPU fallback nodes allocate there): memory goes back after each
    # run instead of staying at the peak. With the arena on, a CoreML session of the int8 model grew a
    # worker to about 12 GB on a Mac (measured 2026-12-16).
    options.enable_cpu_mem_arena = False
    with contextlib.suppress(AttributeError):
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL  # DirectML needs sequential execution
    return options


def make_session(ort, path, provider: str, threads: int):
    providers = [CPU] if provider == CPU else [provider, CPU]
    session = ort.InferenceSession(str(path), session_options(ort, provider, threads), providers=providers)
    with contextlib.suppress(AttributeError):
        if provider not in session.get_providers():
            raise DeviceError(f"{name(provider)} 장치를 켜지 못했습니다")
    return session


def _short(exc: BaseException) -> str:
    text = " ".join(str(exc).split())[:120]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class Engine:
    """The model's sessions in one worker process: the chosen one for passages and the CPU one (always,
    for questions and as the fallback). Token ids in, pooled unit vectors out."""

    def __init__(self, model_path, mode: str = "cpu", threads: int = 0, model: str = "", pad: int = 1,
                 probe=None, ort=None, keep: bool = True, memory_mb: int = MEMORY_MB, rss=None):
        import numpy  # noqa: F401  (fail here when it is missing)

        self.ort = ort or load_ort()
        self.path, self.model, self.pad, self.keep = model_path, model, pad, keep
        self.mode = mode if mode in MODES else "auto"
        self.threads = cpu_threads(threads)
        self.version = str(getattr(self.ort, "__version__", "?"))
        try:
            self.available = [str(p) for p in self.ort.get_available_providers()]
        except Exception:
            self.available = [CPU]
        self.cpu = make_session(self.ort, model_path, CPU, self.threads)
        try:
            self.inputs = {item.name for item in self.cpu.get_inputs()}
        except AttributeError:
            self.inputs = {"input_ids", "attention_mask"}
        self.session, self.provider = self.cpu, CPU
        self.reason: str | None = None  # why the CPU although a graphics device was asked for
        self.switched: str | None = None  # a graphics error at run time moved it to the CPU
        self.verdicts: dict[str, dict] = {}
        self.caps: dict[int, int] = {}  # bucket -> rows, lowered by out-of-memory errors
        self.probe = probe or []
        self.memory_mb = memory_mb if isinstance(memory_mb, int) and memory_mb > 0 else MEMORY_MB
        self.rss = rss or osdep.rss_mb  # the memory guard's probe (tests give their own)
        self.cpu_tokens = CPU_TOKENS
        self.guarded = 0  # times the guard cut the runs
        self.gpu_guarded = 0
        self._looked = -1e18
        if self.mode != "cpu":
            self._choose()

    # choosing

    def _choose(self) -> None:
        import gc

        found = candidates(self.mode, self.available)
        if not found:
            self.reason = "그래픽 장치를 쓸 수 있는 onnxruntime이 아님"
            return
        why = []
        for provider in found:
            verdict = get_verdict(provider, self.model, self.version) if self.keep else None
            if verdict is not None and (verdict.get("error") or not verdict.get("ok")):
                self.verdicts[provider] = verdict
                why.append(verdict_line(provider, verdict))
                continue
            try:
                session = make_session(self.ort, self.path, provider, self.threads)
            except Exception as exc:
                verdict = {"ok": False, "error": _short(exc), "at": _now()}
                self.verdicts[provider] = verdict
                self._keep(provider, verdict)
                why.append(verdict_line(provider, verdict))
                continue
            if verdict is None:
                verdict = self.parity(session, provider)
                self._keep(provider, verdict)
            self.verdicts[provider] = verdict
            if verdict.get("ok") and not (self.mode == "auto" and verdict.get("slower")):
                self.session, self.provider, self.reason = session, provider, None
                return
            why.append(verdict_line(provider, verdict) if not verdict.get("ok") else f"{name(provider)}: CPU보다 느림")
            del session  # not used: its memory goes now, not at the end of the process
            gc.collect()
        self.reason = "; ".join(why) or "그래픽 장치를 쓰지 못함"

    def _keep(self, provider: str, verdict: dict) -> None:
        if self.keep:
            put_verdict(provider, self.model, self.version, verdict)

    def parity(self, session, provider: str) -> dict:
        """The probe sentences on `session` and on the CPU: the lowest cosine, and the time of a warm run."""
        import numpy as np

        if not self.probe:
            return {"ok": False, "error": "확인할 문장이 없음", "at": _now()}
        try:
            mine = self._pooled(session, provider, self.probe, switch=False)  # the first run warms up (compiles)
            began = time.perf_counter()
            mine = self._pooled(session, provider, self.probe, switch=False)
            gpu_ms = (time.perf_counter() - began) * 1000
            self._pooled(self.cpu, CPU, self.probe, switch=False)
            began = time.perf_counter()
            base = self._pooled(self.cpu, CPU, self.probe, switch=False)
            cpu_ms = (time.perf_counter() - began) * 1000
        except Exception as exc:
            return {"ok": False, "error": _short(exc), "at": _now()}
        if not np.all(np.isfinite(mine)):
            return {"ok": False, "cos": None, "error": "숫자가 아닌 결과", "at": _now()}
        held = self.rss()
        if held is not None and held > self.memory_mb:
            return {"ok": False, "error": f"메모리를 너무 많이 씀 ({held:,.0f} MB, 한도 {self.memory_mb:,} MB)", "at": _now()}
        cos = float(np.min(np.sum(_unit(mine) * _unit(base), axis=1)))
        return {"ok": cos >= PARITY_MIN, "cos": round(cos, 6), "gpu_ms": round(gpu_ms, 2), "cpu_ms": round(cpu_ms, 2),
                "slower": gpu_ms > SLOWER * max(cpu_ms, 0.01), "at": _now()}

    # running

    def _feed(self, rows: list[list[int]], width: int):
        import numpy as np

        batch = np.full((len(rows), width), self.pad, dtype=np.int64)
        mask = np.zeros((len(rows), width), dtype=np.int64)
        for n, row in enumerate(rows):
            row = row[:width]
            batch[n, :len(row)], mask[n, :len(row)] = row, 1
        feed = {"input_ids": batch, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(batch)
        return feed, mask

    def _run(self, session, rows, width, fill: int = 0):
        """One model run. `fill`: the batch is filled up to that many rows with one-token dummies, so a
        graphics device sees the same few shapes (CoreML compiles each new one; measured: several
        times slower without)."""
        import numpy as np

        real = len(rows)
        if fill > real:
            rows = list(rows) + [[self.pad]] * (fill - real)
        feed, mask = self._feed(rows, width)
        hidden = np.asarray(session.run(None, feed)[0], dtype=np.float32)
        pooled = (hidden * mask[..., None]).sum(1) / np.maximum(mask.sum(1, keepdims=True), 1)
        return pooled[:real]

    def _pooled(self, session, provider, ids: list[list[int]], switch: bool = True):
        """Mean-pooled vectors (not yet of unit length) of `ids`, in their order."""
        import numpy as np

        limit = PROVIDER_WIDTH.get(provider)
        if limit and any(bucket(len(row)) > limit for row in ids):  # too long for this device: the CPU's
            short = [i for i, row in enumerate(ids) if bucket(len(row)) <= limit]
            long = [i for i, row in enumerate(ids) if bucket(len(row)) > limit]
            done = self._pooled(self.cpu, CPU, [ids[i] for i in long], switch=False)
            out = np.zeros((len(ids), done.shape[1]), dtype=np.float32)
            out[long] = done
            if short:
                out[short] = self._pooled(session, provider, [ids[i] for i in short], switch)
            return out
        out = None
        todo = list(reversed(plan([len(row) for row in ids], provider, self.caps, self.cpu_tokens)))
        while todo:
            indexes, width = todo.pop()
            try:
                fill = 0 if provider == CPU else rows_for(provider, width, self.caps)
                pooled = self._run(session, [ids[i] for i in indexes], width, fill)
            except Exception as exc:
                if provider == CPU:
                    raise
                size = max(len(indexes), fill)
                if is_oom(exc) and size > 1:  # half as many and again; later runs of this width too
                    half = size // 2
                    self.caps[width] = max(1, min(self.caps.get(width, half), half))
                    todo += [(indexes[i:i + half], width) for i in reversed(range(0, len(indexes), half))]
                    continue
                if not switch:
                    raise
                self.to_cpu(exc)  # what is left (this run included) is planned again for the CPU
                session, provider = self.cpu, CPU
                left = [i for run, _ in todo for i in run] + list(indexes)
                todo = [([left[i] for i in run], width)
                        for run, width in reversed(plan([len(ids[i]) for i in left], CPU))]
                continue
            if out is None:
                out = np.zeros((len(ids), pooled.shape[1]), dtype=np.float32)
            out[indexes] = pooled
            del pooled
            if todo and self._over(provider, width, max(len(indexes), fill), switch):
                if provider != CPU and self.provider == CPU and switch:
                    session, provider = self.cpu, CPU
                left = [i for run, _ in todo for i in run]  # smaller runs from here on
                todo = [([left[i] for i in run], w) for run, w in
                        reversed(plan([len(ids[i]) for i in left], provider, self.caps, self.cpu_tokens))]
        return out if out is not None else np.zeros((0, 0), dtype=np.float32)

    def _over(self, provider: str, width: int, size: int, switch: bool = False) -> bool:
        """The memory guard: above 색인 메모리 한도, garbage is collected and runs of this kind halve."""
        import gc

        now = time.monotonic()
        if now - self._looked < GUARD_EVERY:
            return False
        self._looked = now
        held = self.rss()
        if held is None or held <= self.memory_mb:
            return False
        gc.collect()
        self.guarded += 1
        if provider == CPU:
            self.cpu_tokens = max(MIN_TOKENS, self.cpu_tokens // 2)
        elif self.gpu_guarded and switch:  # halving did not help: the graphics session goes (and its memory)
            self.to_cpu(DeviceError(f"메모리 한도 {self.memory_mb:,} MB 초과 ({held:,.0f} MB)"))
        else:
            self.gpu_guarded += 1
            self.caps[width] = max(1, min(self.caps.get(width, size), size) // 2)
        return True

    def to_cpu(self, exc: BaseException) -> None:
        import gc

        self.switched = f"{name(self.provider)}: {_short(exc)}"
        self.session, self.provider = self.cpu, CPU
        gc.collect()  # the graphics session is no longer held: its memory can go

    def embed_ids(self, ids: list[list[int]], kind: str = "passage"):
        if kind == "query":
            return _unit(self._pooled(self.cpu, CPU, ids))
        return _unit(self._pooled(self.session, self.provider, ids))

    def describe(self) -> dict:
        return {"provider": self.provider, "name": name(self.provider), "label": label(self.provider), "mode": self.mode,
                "reason": self.reason, "switched": self.switched, "available": list(self.available),
                "threads": self.threads, "ort": self.version, "memory_mb": self.memory_mb,
                "peak_mb": osdep.peak_rss_mb(), "guarded": self.guarded,
                "parity": {provider: verdict for provider, verdict in self.verdicts.items()}}

    # 장치 시험

    def benchmark(self, ids: list[list[int]], mode: str = "auto") -> list[dict]:
        """Each provider on `ids`: [{"provider", "name", "rate", "parity", "ok", "result"}], the CPU first
        (the reference). A graphics provider's run is warmed up on a few sequences first."""
        import gc

        import numpy as np

        rows = []
        began = time.perf_counter()
        base = _unit(self._pooled(self.cpu, CPU, ids, switch=False))
        spent = time.perf_counter() - began
        cpu_rate = len(ids) / spent if spent > 0 else None
        rows.append({"provider": CPU, "name": "CPU", "rate": _round(cpu_rate), "parity": 1.0, "ok": True, "result": "기준",
                     "peak_mb": osdep.peak_rss_mb()})
        for provider in ([] if mode == "cpu" else candidates("gpu", self.available)):
            row = {"provider": provider, "name": name(provider), "rate": None, "parity": None, "ok": False}
            session = None
            try:
                limit = PROVIDER_WIDTH.get(provider)
                mine_ids = [i for i, row in enumerate(ids) if not limit or bucket(len(row)) <= limit]
                if not mine_ids:
                    raise DeviceError(f"{limit}토큰 이하 조각이 없음")
                session = self.session if provider == self.provider else make_session(self.ort, self.path, provider, self.threads)
                self._pooled(session, provider, [ids[i] for i in mine_ids[:2]], switch=False)
                began, done, parts = time.perf_counter(), 0, []
                while done < len(mine_ids):  # a slow device, or one near the memory limit, on part of them
                    parts.append(self._pooled(session, provider, [ids[i] for i in mine_ids[done:done + 8]], switch=False))
                    done = min(len(mine_ids), done + 8)
                    if time.perf_counter() - began > BENCH_SECONDS or (self.rss() or 0) > self.memory_mb:
                        break
                spent = time.perf_counter() - began
                mine = _unit(np.concatenate(parts))
                rate = done / spent if spent > 0 else None
                if done < len(ids):
                    row["measured"] = done
                cos = (float(np.min(np.sum(mine * base[mine_ids[:done]], axis=1))) if np.all(np.isfinite(mine))
                       else float("nan"))
                row.update(rate=_round(rate), parity=round(cos, 4) if cos == cos else None, ok=cos >= PARITY_MIN)
                partly = ""
                if limit and len(mine_ids) < len(ids):
                    partly = f" ({limit}토큰 이하 {done}개로 측정)"
                elif done < len(ids):
                    partly = f" (앞 {done}개로 측정)"
                if not row["ok"]:
                    row["result"] = "불일치" + partly
                elif cpu_rate and rate and rate * SLOWER < cpu_rate:
                    row["result"] = "통과 · CPU보다 느림" + partly
                else:
                    row["result"] = "통과" + partly
            except Exception as exc:
                row["result"] = f"실패 ({_short(exc)[:80]})"
            if session is not None and session is not self.session:
                del session
                gc.collect()
            row["peak_mb"] = osdep.peak_rss_mb()  # of the process so far: never less than the rows before
            rows.append(row)
        return rows


def _round(value):
    return None if value is None else round(float(value), 1)


def _unit(matrix):
    import numpy as np

    matrix = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True) if matrix.size else matrix
    return (matrix / np.where(norms > 0, norms, 1)).astype(np.float32) if matrix.size else matrix


def _now() -> str:
    import datetime as dt

    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# --- synthetic chunks of 장치 시험 (never the person's documents) --------------------------------

_WORDS = ("급여", "휴가", "회의", "보고서", "일정", "예산", "계약", "검토", "승인", "문서", "고객", "제품", "품질", "출장",
          "정산", "교육", "안전", "점검", "설비", "the", "report", "budget", "schedule", "review", "meeting", "quality")


def synthetic(count: int) -> list[str]:
    """`count` passages of 10 to ~400 words, the same every time."""
    out = []
    for n in range(max(1, count)):
        size = 10 + (n * 37) % 390
        out.append(" ".join(_WORDS[(n * 7 + i * 13) % len(_WORDS)] for i in range(size)) + ".")
    return out


# --- what the screens show ----------------------------------------------------------------------

def cpu_only_note(available) -> str | None:
    """The plain explanation when there is nothing but the CPU (no promise, no install advice)."""
    if candidates("gpu", available):
        return None
    return CPU_ONLY_WINDOWS if osdep.WINDOWS else CPU_ONLY_OTHER
