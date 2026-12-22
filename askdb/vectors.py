"""의미 검색: finding chunks of `docs.chunks` by meaning, next to the BM25 of `docs.search`.

- The model, intfloat/multilingual-e5-small (MIT) as an int8 ONNX file with its tokenizer, ships inside
  the app (`models/multilingual-e5-small`, fetched at build time by exe/fetch_model.py). Nothing is
  downloaded at run time. Without the model, or with the setting off, search stays BM25 only.
- Vectors are kept in `<project>/vectors/<model>.duckdb`, keyed by the md5 of the chunk text exactly as
  the warehouse stores it (already redacted; encrypted and skipped files have no chunks). Backups and
  exports leave the folder out (they take named folders only); it is rebuilt from the warehouse.
- The warehouse holds the keys (`docs.chunk_keys`: chunk_id, source, hash). A vector is only ever reached
  through the keys of the warehouse being searched, so a narrowed copy (scoped.py) finds only the
  vectors of its own sources, and the model's query tools never see the vector file at all.
- A background job embeds the chunks that have no vector yet, in a child process of low priority, a
  bounded batch at a time; it can be stopped and picks up where it was. Sync and questions never wait.
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path

import duckdb

from . import osdep

NAME = "multilingual-e5-small"
LABEL = "intfloat/multilingual-e5-small"
LICENCE = "MIT"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"  # of huggingface.co/intfloat/multilingual-e5-small
# The files of the bundled model folder and their sha256 (exe/fetch_model.py checks them).
FILES = {"model.onnx": ("onnx/model_qint8_avx512_vnni.onnx",
                        "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"),
         "tokenizer.json": ("onnx/tokenizer.json",
                            "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39")}
MODEL_ID = f"e5-small-qint8-{REVISION[:7]}"
DIM = 384
MAX_TOKENS = 512  # e5's limit, the two special tokens included
MAX_CHARS = 4000  # of a chunk handed to the tokenizer; 512 tokens never need more
# e5 puts unrelated text at 0.75-0.85 and close text above: a hit by meaning must reach FLOOR and stay within
# SPREAD of the best one (measured on askdb's own documents; not yet on company data).
FLOOR, SPREAD = 0.83, 0.03
BATCH = 16  # chunks per request to the worker
TOKENS_PER_RUN = 2048  # padded tokens per model run (4 chunks of 512): bounds the worker's memory
CANDIDATES = 30  # from each ranking before fusion
MEANING_ONLY = 2  # of the best hits by meaning, how many may come in that no word found (they are the noisy ones)
RRF_K = 60  # reciprocal-rank fusion constant
CACHE_CONFIG = {"threads": "2", "memory_limit": "512MB"}
ENV = "ASKDB_EMBED_MODEL"  # a model folder; "off" for none; "fake" for the test embedder
DIR_ENV = "ASKDB_MODEL_DIR"  # a folder of models, used when ENV is not set
QUERY, BUILD, BENCH = "query", "build", "bench"  # the roles of an embedding process
ROLE_ENV = "ASKDB_EMBED_ROLE"
DEVICE_ENV = "ASKDB_EMBED_DEVICE"  # "cpu": this worker uses the CPU whatever the setting

STATE_WORDS = {"off": "꺼짐", "missing": "모델 없음", "idle": "대기", "running": "색인 중", "paused": "일시정지",
               "done": "최신", "stopped": "멈춤", "failed": "오류"}


class EmbedError(RuntimeError):
    """The model or its worker failed; str() says why, in Korean."""


# --- the model --------------------------------------------------------------------------------

def model_dir() -> Path | str | None:
    """The folder of the model, "fake" for the test embedder, or None."""
    given = os.environ.get(ENV, "").strip()
    if given in ("off", "fake"):
        return None if given == "off" else "fake"
    folder = os.environ.get(DIR_ENV, "").strip()
    if given:
        places = [Path(given)]
    elif folder:  # a folder of models (it holds multilingual-e5-small) or the model's own folder
        places = [Path(folder).expanduser() / NAME, Path(folder).expanduser()]
    elif osdep.frozen():
        places = [osdep.bundled_dir() / "models" / NAME]
    else:
        places = [Path(__file__).resolve().parent.parent / "models" / NAME]
    for place in places:
        if all((place / name).is_file() for name in FILES):
            return place
    return None


def licence_text() -> str:
    """The licence notice shipped beside the model ("" without one)."""
    found = model_dir()
    if not isinstance(found, Path):
        return ""
    try:
        return (found / "LICENSE.txt").read_text(encoding="utf-8")[:20000]
    except OSError:
        return ""


def present() -> bool:
    return model_dir() is not None


def enabled() -> bool:
    """The setting 설정 › 검색 › 의미 검색 (on unless turned off)."""
    from . import backends

    return bool(backends.load_settings()[0].get("semantic", True))


def _prefixed(texts: list[str], kind: str) -> list[str]:
    prefix = "query: " if kind == "query" else "passage: "
    return [prefix + " ".join(str(text)[:MAX_CHARS].split()) for text in texts]


class OnnxEmbedder:
    """e5 through onnxruntime: mean pooling over the attention mask, unit length. The device (계산 장치)
    and its safety are embed_device.Engine's; questions always run on the CPU."""

    def __init__(self, folder: Path, threads: int = 0, mode: str = "cpu", ort=None, keep: bool = True,
                 memory_mb: int | None = None):
        from . import embed_device

        self.id, self.dim, self.floor, self.spread = MODEL_ID, DIM, FLOOR, SPREAD
        self.tokenizer = load_tokenizer(folder)
        pad = self.tokenizer.token_to_id("<pad>")
        probe = [encoding.ids for encoding in self.tokenizer.encode_batch(embed_device.PARITY_TEXTS)]
        self.engine = embed_device.Engine(folder / "model.onnx", mode=mode, threads=threads, model=MODEL_ID,
                                          pad=1 if pad is None else pad, probe=probe, ort=ort, keep=keep,
                                          memory_mb=memory_mb or embed_device.MEMORY_MB)

    @property
    def provider(self) -> str:
        return self.engine.provider

    def tokens(self, texts: list[str], kind: str) -> list[list[int]]:
        return [encoding.ids for encoding in self.tokenizer.encode_batch(_prefixed(texts, kind))]

    def embed(self, texts: list[str], kind: str = "passage"):
        return self.engine.embed_ids(self.tokens(texts, kind), kind)

    def describe(self) -> dict:
        return self.engine.describe()

    def benchmark(self, count: int, mode: str = "auto") -> list[dict]:
        from . import embed_device

        return self.engine.benchmark(self.tokens(embed_device.synthetic(count), "passage"), mode)


def load_tokenizer(folder: Path):
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(MAX_TOKENS)
    tokenizer.no_padding()
    return tokenizer


class FakeEmbedder:
    """For tests: words hashed into buckets, Korean words by their first two letters (급여는 is 급여),
    with a few fixed synonyms. Deterministic, no model."""

    SYNONYMS = {"월급": "급여", "반품": "환불", "refund": "환불"}

    def __init__(self, dim: int = 256):
        self.id, self.dim, self.floor, self.spread = f"fake-hash-{dim}", dim, 0.2, 1.0

    def tokens(self, texts: list[str], kind: str) -> list[list[int]]:
        return [[len(word) for word in re.findall(r"\S+", text)][:MAX_TOKENS] for text in _prefixed(texts, kind)]

    def embed(self, texts: list[str], kind: str = "passage"):
        import numpy as np

        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for n, text in enumerate(texts):
            for word in re.findall(r"[가-힣]+|[a-z0-9]+", str(text)[:MAX_CHARS].lower()):
                word = self.SYNONYMS.get(word[:2] if "가" <= word[0] <= "힣" else word, word[:2] if "가" <= word[0] <= "힣" else word)
                digest = hashlib.sha256(word.encode()).digest()
                out[n, int.from_bytes(digest[:4], "big") % self.dim] += 1.0 if digest[4] & 1 else -1.0
        return _unit(out)


def _unit(matrix):
    import numpy as np

    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return (matrix / np.where(norms > 0, norms, 1)).astype(np.float32)


def load_embedder(threads: int = 0, mode: str = "cpu", memory_mb: int | None = None):
    """A new embedder of the available model on the device `mode` (embed_device.MODES). Raises EmbedError."""
    found = model_dir()
    if found is None:
        raise EmbedError("의미 검색 모델이 없습니다.")
    if found == "fake":
        return FakeEmbedder()
    try:
        return OnnxEmbedder(found, threads, mode, memory_mb=memory_mb)
    except ImportError:
        raise EmbedError("의미 검색에 필요한 구성 요소(onnxruntime, tokenizers)가 없습니다.") from None
    except Exception as exc:  # a damaged model file
        raise EmbedError(f"의미 검색 모델을 읽지 못했습니다 ({type(exc).__name__}).") from None


def model_key() -> tuple[str, int] | None:
    """(id, dim) of the available model without loading it."""
    found = model_dir()
    if found is None:
        return None
    return (FakeEmbedder().id, FakeEmbedder().dim) if found == "fake" else (MODEL_ID, DIM)


def question_vector(question: str):
    """The vector of a question, or None. The fake embedder answers here; the model only ever runs in
    the shared child process (`service`), so this server never holds its ~700 MB."""
    found = model_dir()
    if found is None:
        return None
    if found == "fake":
        return FakeEmbedder().embed([question], "query")[0], FakeEmbedder()
    return service().embed([question], "query")[0], _Spec(MODEL_ID, DIM, FLOOR, SPREAD)


class _Spec:
    def __init__(self, model_id: str, dim: int, floor: float, spread: float):
        self.id, self.dim, self.floor, self.spread = model_id, dim, floor, spread


# --- the vector file --------------------------------------------------------------------------

def cache_path(project, model_id: str) -> Path:
    return project.root / "vectors" / f"{re.sub(r'[^A-Za-z0-9._-]', '_', model_id)}.duckdb"


_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _lock(path: Path) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(str(path), threading.Lock())


class Busy(Exception):
    """Another program holds the vector file."""


def _discard(path: Path) -> None:
    for name in (path, path.with_name(path.name + ".wal")):
        with contextlib.suppress(FileNotFoundError):
            name.unlink()


def open_cache(path: Path, model_id: str, dim: int, create: bool):
    """A connection to the vector file, or None when there is none (`create` False). A file that is
    damaged or of another model is started again when `create`. Raises Busy."""
    if not create and not path.is_file():
        return None
    if create:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
    for attempt in (0, 1):
        try:
            con = duckdb.connect(str(path), config=CACHE_CONFIG)
        except duckdb.Error as exc:
            if "lock" in str(exc).lower():
                raise Busy() from None
            if not create or attempt:
                return None
            _discard(path)
            continue
        try:
            tables = {row[0] for row in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
            if not create and "meta" not in tables:
                con.close()
                return None
            con.execute("CREATE TABLE IF NOT EXISTS meta (model VARCHAR, dim INTEGER)")
            held = con.execute("SELECT model, dim FROM meta").fetchall()
            if held != [(model_id, dim)] or "vectors" not in tables:
                if not create:
                    con.close()
                    return None
                con.execute("DROP TABLE IF EXISTS vectors")
                con.execute("DROP TABLE IF EXISTS info")
                con.execute("DROP TABLE IF EXISTS failed")
                con.execute("DELETE FROM meta")
                con.execute("INSERT INTO meta VALUES (?, ?)", [model_id, dim])
                con.execute(f"CREATE TABLE vectors (hash VARCHAR, vec FLOAT[{int(dim)}])")
            if create:  # the last update and the chunks the model could not turn into numbers (0.8.4 files have neither)
                con.execute("CREATE TABLE IF NOT EXISTS info (k VARCHAR, v VARCHAR)")
                con.execute("CREATE TABLE IF NOT EXISTS failed (hash VARCHAR)")
            return con
        except duckdb.Error:
            con.close()
            if not create or attempt:
                return None
            _discard(path)
    return None


def _lit(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


@contextlib.contextmanager
def _attached(con, warehouse: Path):
    con.execute(f"ATTACH {_lit(str(warehouse))} AS wh (READ_ONLY)")
    try:
        yield
    finally:
        with contextlib.suppress(duckdb.Error):
            con.execute("DETACH wh")


def _keys(con) -> str:
    """The keys of the attached warehouse; one built before `docs.chunk_keys` existed hashes now."""
    have = con.execute("SELECT 1 FROM duckdb_tables() WHERE database_name = 'wh' AND schema_name = 'docs' "
                       "AND table_name = 'chunk_keys'").fetchall()
    return ("wh.docs.chunk_keys" if have else
            "(SELECT chunk_id, source, md5(content) AS hash FROM wh.docs.chunks)")


# --- searching --------------------------------------------------------------------------------

# Why a search went on by words alone, in the words of the screens (설정, 근거, `askdb embed status`).
WHY = {"off": "설정에서 꺼짐", "missing": "모델 파일 없음", "empty": "색인이 비어 있음", "running": "색인 중", "error": "오류"}
WHY_ANSWER = {"off": "설정에서 의미 검색을 꺼 두어 키워드로만 찾음",
              "missing": "의미 검색 모델 파일이 없어 키워드로만 찾음",
              "empty": "색인이 아직 만들어지지 않아 키워드로만 찾음",
              "running": "색인을 처음 만드는 중이라 키워드로만 찾음",
              "error": "의미 검색에 오류가 있어 키워드로만 찾음"}


def similar(project, question: str, only: list[str] | None = None, limit: int = CANDIDATES) -> list[dict]:
    """The chunks closest in meaning to `question`, best first: [{"source", "path", "start_line",
    "content", "score"}]. [] when the setting is off, there is no model or no vectors yet, or anything
    fails: search then goes on by words alone. `only` limits it to those sources."""
    return search(project, question, only, limit)[0]


def search(project, question: str, only: list[str] | None = None, limit: int = CANDIDATES,
           count: bool = True) -> tuple[list[dict], str | None]:
    """(hits, why): `why` is None when the search by meaning ran (it may still find nothing close
    enough), else a key of WHY. A failure while an index exists is a warning the screens show
    (`status()["warning"]`), never silent. `count`: it goes into the counters of this session."""
    if (only is not None and not only) or not question.strip() or not project.warehouse.is_file():
        return [], None
    hits, why = _search(project, question, only, limit)
    if count:
        _count(project, why)
    return hits, why


def _search(project, question, only, limit):
    if not enabled():
        return [], "off"
    key = model_key()
    if key is None:
        return [], "missing"
    path = cache_path(project, key[0])
    if not path.is_file():
        return [], _empty_why(project)
    try:
        asked = question_vector(question[:2000])
        if asked is None:
            return [], "missing"
        wanted, embedder = [float(x) for x in asked[0]], asked[1]
        within = f"WHERE k.source IN ({', '.join(map(_lit, only))})" if only else ""
        with _lock(path):
            con = open_cache(path, embedder.id, embedder.dim, create=False)
            if con is None:
                return [], _empty_why(project)
            try:
                if not con.execute("SELECT count(*) FROM main.vectors").fetchone()[0]:
                    return [], _empty_why(project)
                with _attached(con, project.warehouse):
                    rows = con.execute(
                        f"WITH hits AS (SELECT k.chunk_id, array_inner_product(v.vec, ?::FLOAT[{embedder.dim}]) AS score "
                        f"FROM {_keys(con)} k JOIN main.vectors v ON v.hash = k.hash {within}), "
                        "best AS (SELECT chunk_id, score FROM hits WHERE isfinite(score) AND score >= ? "
                        "AND score <= 1.001 ORDER BY score DESC LIMIT ?) "
                        "SELECT c.source, c.path, c.start_line, c.content, b.score FROM best b "
                        "JOIN wh.docs.chunks c USING (chunk_id) ORDER BY b.score DESC, c.chunk_id",
                        [wanted, embedder.floor, int(limit)]).fetchall()
            finally:
                con.close()
    except (Busy, duckdb.Error, EmbedError, OSError, ValueError) as exc:
        _warn(project, "의미 검색을 쓰지 못해 키워드로만 찾았습니다" + _reason(exc))
        return [], "error"
    best = rows[0][4] if rows else 0
    return ([{"source": s, "path": p, "start_line": line, "content": text, "score": round(float(score), 4)}
             for s, p, line, text, score in rows if score >= best - embedder.spread], None)


def _reason(exc: Exception) -> str:
    if isinstance(exc, Busy):
        return " (다른 프로그램이 색인 파일을 쓰는 중)"
    if isinstance(exc, EmbedError):
        return f" ({str(exc)[:200]})"
    return f" ({type(exc).__name__})"


def _empty_why(project) -> str:
    job = _jobs.get(str(project.root))
    return "running" if job is not None and job.running() else "empty"


def fuse(by_words: list[dict], by_meaning: list[dict], limit: int) -> list[dict]:
    """Reciprocal-rank fusion of the two rankings, `limit` best. Every item keeps the fields it came with
    and gains "by": "words", "meaning" or "both". A chunk is (source, path, start_line)."""
    scores: dict[tuple, float] = {}
    items: dict[tuple, dict] = {}
    seen: dict[tuple, set] = {}
    for name, ranking in (("words", by_words), ("meaning", by_meaning)):
        for rank, item in enumerate(ranking[:CANDIDATES]):
            key = (item["source"], item["path"], item["start_line"])
            if name in seen.setdefault(key, set()):
                continue
            seen[key].add(name)
            items.setdefault(key, item)
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
    alone = [key for key in scores if seen[key] == {"meaning"}]
    for key in alone[MEANING_ONLY:]:  # `alone` is in the order of the ranking by meaning
        del scores[key]
    ordered = sorted(scores, key=lambda key: (-scores[key], key))[:limit]
    return [{**items[key], "by": "both" if len(seen[key]) == 2 else next(iter(seen[key]))} for key in ordered]


# --- the job ----------------------------------------------------------------------------------

class Worker:
    """The model in a child process of low priority: texts in, vectors out (one JSON line each)."""

    def __init__(self, model_id: str, dim: int, role: str = QUERY, device: str | None = None):
        import numpy  # noqa: F401  (fail here, not in the child, when it is missing)

        options = osdep.background_options()
        self.dim, self.role = dim, role
        env = {**osdep.child_env(), "PYTHONIOENCODING": "utf-8", ROLE_ENV: role}
        if device:
            env[DEVICE_ENV] = device
        else:
            env.pop(DEVICE_ENV, None)
        self.proc = subprocess.Popen([*osdep.self_command(), "embed-worker"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, **options)
        hello = self._read()
        if hello.get("id") != model_id or hello.get("dim") != dim:
            self.close()
            raise EmbedError(hello.get("error") or "의미 검색 작업을 시작하지 못했습니다.")
        self.device = hello.get("device") if isinstance(hello.get("device"), dict) else {}
        self.provider = str(self.device.get("provider") or "CPUExecutionProvider")
        self.switched: str | None = None
        self.peak_mb: float | None = self.device.get("peak_mb")
        _log_device(role, self.device)

    def _read(self) -> dict:
        line = self.proc.stdout.readline()
        try:
            reply = json.loads(line)
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            raise EmbedError("의미 검색 작업이 중간에 끝났습니다.")
        return reply

    def embed(self, texts: list[str], kind: str = "passage"):
        import numpy as np

        try:
            self.proc.stdin.write(json.dumps({"texts": texts, "kind": kind}, ensure_ascii=False).encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        except OSError:
            raise EmbedError("의미 검색 작업이 중간에 끝났습니다.") from None
        reply = self._read()
        if "error" in reply:
            raise EmbedError(str(reply["error"])[:300])
        if reply.get("p"):
            self.provider = str(reply["p"])
        if isinstance(reply.get("m"), (int, float)):
            self.peak_mb = float(reply["m"])
        if reply.get("switched"):
            self.switched = str(reply["switched"])[:300]
            _log_device(self.role, {**self.device, "provider": self.provider, "switched": self.switched})
        data = np.frombuffer(base64.b64decode(reply.get("v", "")), dtype="<f4")
        if data.size != len(texts) * self.dim:
            raise EmbedError("의미 검색 작업의 답이 깨졌습니다.")
        return data.reshape(len(texts), self.dim)

    def benchmark(self, count: int, mode: str) -> dict:
        try:
            self.proc.stdin.write(json.dumps({"bench": {"chunks": count, "device": mode}}).encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        except OSError:
            raise EmbedError("의미 검색 작업이 중간에 끝났습니다.") from None
        reply = self._read()
        if "error" in reply:
            raise EmbedError(str(reply["error"])[:300])
        return reply

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.proc.stdin.close()
        osdep.kill_tree(self.proc.pid, self.proc.poll() is None)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            self.proc.wait(5)
        with contextlib.suppress(OSError):
            self.proc.stdout.close()


IDLE_SECONDS = 300  # the shared process ends after this long without work; it starts again when asked


class Service:
    """The one embedding process of this program, shared by the job and by questions, one request at a
    time. It ends when idle, so the model's memory is given back."""

    def __init__(self, model_id: str, dim: int, role: str = QUERY, device: str | None = None):
        self.model_id, self.dim, self.role, self.device = model_id, dim, role, device
        self.lock = threading.Lock()
        self.worker: Worker | None = None
        self.timer: threading.Timer | None = None
        self._queries = OrderedDict()  # digest -> one query vector, only for this worker's lifetime

    @property
    def provider(self) -> str | None:
        worker = self.worker
        return worker.provider if worker is not None else None

    @property
    def switched(self) -> str | None:
        worker = self.worker
        return worker.switched if worker is not None else None

    @property
    def peak_mb(self) -> float | None:
        worker = self.worker
        return worker.peak_mb if worker is not None else None

    def embed(self, texts: list[str], kind: str = "passage"):
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
            try:
                if self.worker is None or self.worker.proc.poll() is not None:
                    self._queries.clear()
                    self.worker = Worker(self.model_id, self.dim, self.role, self.device)
                if kind != "query" or len(texts) != 1:
                    return self.worker.embed(texts, kind)
                # The vector depends on the query and model only. Always rank against
                # the caller's current warehouse, source scope and index.
                key = hashlib.sha256(texts[0].encode("utf-8", "surrogatepass")).digest()
                if key in self._queries:
                    self._queries.move_to_end(key)
                else:
                    self._queries[key] = self.worker.embed(texts, kind)
                    if len(self._queries) > 64:
                        self._queries.popitem(last=False)
                return self._queries[key].copy()
            except EmbedError:
                self._close()
                raise
            finally:
                self.timer = threading.Timer(IDLE_SECONDS, self.close)
                self.timer.daemon = True
                self.timer.start()

    def _close(self) -> None:
        self._queries.clear()
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.close()

    def close(self) -> None:
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
            self._close()


_service: dict[tuple, Service] = {}
_service_lock = threading.Lock()


def build_role() -> tuple[str, str | None]:
    """(role, device) of the process a job embeds with. With CPU만, on battery, or when no graphics
    provider can be used, the job shares the questions' CPU process; else it gets one of its own (on the
    device of the setting), so a question never waits behind a graphics batch."""
    from . import embed_device

    mode = embed_device.setting()
    if model_dir() == "fake" or mode == "cpu" or not embed_device.gpu_expected(mode):
        return QUERY, None
    if on_battery():
        return QUERY, None
    return BUILD, None


def service(role: str = QUERY, device: str | None = None) -> Service:
    key = model_key()
    if key is None:
        raise EmbedError("의미 검색 모델이 없습니다.")
    with _service_lock:
        name = (*key, role, device)
        if name not in _service:
            _service[name] = Service(*key, role=role, device=device)
        return _service[name]


def close_build_service() -> None:
    """The setting 계산 장치 changed: the job's own process ends, the next job starts one anew."""
    with _service_lock:
        found = [item for name, item in _service.items() if name[2] != QUERY]
    for item in found:
        item.close()


_logged: dict[str, tuple] = {}


def _log_device(role: str, device: dict) -> None:
    """The device a worker chose, for the log (no content): once per change."""
    from . import embed_device

    said = (device.get("provider"), device.get("reason"), device.get("switched"))
    if _logged.get(role) == said:
        return
    _logged[role] = said
    available = ", ".join(embed_device.name(p) for p in device.get("available") or []) or "알 수 없음"
    extra = f" · CPU인 이유: {device['reason']}" if device.get("reason") else ""
    extra += f" · 그래픽 장치 오류로 CPU로 전환: {device['switched']}" if device.get("switched") else ""
    with contextlib.suppress(Exception):
        print(f"askdb: 의미 검색 계산 장치({ {QUERY: '질문', BUILD: '색인', BENCH: '시험'}.get(role, role) }): "
              f"{embed_device.label(device.get('provider'))} · 사용 가능: {available}{extra}", file=sys.stderr, flush=True)


@atexit.register
def close_service() -> None:
    with _service_lock:
        found = list(_service.values())
    for item in found:
        item.close()


class Shared:
    """What a job embeds with by default: the shared process of its role (build_role), or with `cpu` the
    questions' CPU process (after a graphics process failed)."""

    def __init__(self, cpu: bool = False):
        self.role, self.forced = (QUERY, None) if cpu else build_role()
        self.dim = self._service().dim

    def _service(self) -> Service:
        return service(self.role, self.forced)

    @property
    def info(self) -> dict:
        """What the process said it computes on (Worker.device), {} before it started."""
        worker = self._service().worker
        return worker.device if worker is not None else {}

    @property
    def provider(self) -> str | None:
        return self._service().provider

    @property
    def switched(self) -> str | None:
        return self._service().switched

    @property
    def peak_mb(self) -> float | None:
        return self._service().peak_mb

    @property
    def batch(self) -> int:
        from . import embed_device

        provider = self.provider
        return embed_device.GPU_REQUEST if provider and provider != embed_device.CPU else BATCH

    def embed(self, texts: list[str]):
        return self._service().embed(texts, "passage")

    def fallback(self) -> "Shared":
        """After this process failed on a graphics device: the questions' CPU process."""
        return Shared(cpu=True)

    def close(self) -> None:
        pass


def worker_threads() -> int:
    """The CPU threads of a worker: the setting 스레드 수, or min(physical cores, 8) less one."""
    from . import embed_device

    return embed_device.cpu_threads(embed_device.threads_setting())


def worker_main() -> int:
    """`askdb embed-worker`: the child of a job. Reads {"texts": [...]} lines, answers {"v": base64 of
    float32} lines; the first line says which model it holds."""
    if hasattr(os, "nice"):
        with contextlib.suppress(OSError):
            os.nice(10)
    out = sys.stdout.buffer

    def say(reply: dict) -> None:
        out.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
        out.flush()

    from . import embed_device

    role = os.environ.get(ROLE_ENV, QUERY)
    forced = os.environ.get(DEVICE_ENV, "")
    mode = forced if forced in embed_device.MODES else "cpu" if role in (QUERY, BENCH) else embed_device.setting()
    try:
        embedder = load_embedder(worker_threads(), mode, embed_device.memory_setting())
    except EmbedError as exc:
        say({"error": str(exc)})
        return 1
    device = device_of(embedder)
    with contextlib.suppress(Exception):
        embed_device.record_seen(device.get("available") or [embed_device.CPU], str(device.get("ort") or ""),
                                 embedder.id, device, role)
    say({"id": embedder.id, "dim": embedder.dim, "device": device})
    told = None
    for line in sys.stdin.buffer:
        try:
            asked = json.loads(line)
            if isinstance(asked.get("bench"), dict):
                say(_bench_reply(embedder, asked["bench"]))
                continue
            kind = "query" if asked.get("kind") == "query" else "passage"
            vectors = embedder.embed([str(t) for t in asked["texts"]], kind)
            reply = {"v": base64.b64encode(vectors.astype("<f4").tobytes()).decode("ascii"),
                     "p": getattr(embedder, "provider", embed_device.CPU), "m": osdep.peak_rss_mb()}
            switched = getattr(getattr(embedder, "engine", None), "switched", None)
            if switched and switched != told:
                reply["switched"] = told = switched
                with contextlib.suppress(Exception):
                    embed_device.record_seen(device.get("available") or [embed_device.CPU], str(device.get("ort") or ""),
                                             embedder.id, device_of(embedder), role)
            say(reply)
        except Exception as exc:  # one bad batch is reported; the job decides
            say({"error": f"{type(exc).__name__}: {exc}"[:300]})
    return 0


def device_of(embedder) -> dict:
    """What the embedder computes on (FakeEmbedder: the CPU)."""
    from . import embed_device

    if hasattr(embedder, "describe"):
        return embedder.describe()
    return {"provider": embed_device.CPU, "name": "CPU", "label": "CPU", "mode": "cpu", "reason": None, "switched": None,
            "available": [embed_device.CPU], "threads": None, "ort": None, "parity": {}}


def _bench_reply(embedder, asked: dict) -> dict:
    count = max(1, min(BENCH_MAX, int(asked.get("chunks") or BENCH_CHUNKS)))
    mode = asked.get("device") if asked.get("device") in ("auto", "cpu", "gpu") else "auto"
    if hasattr(embedder, "benchmark"):
        rows = embedder.benchmark(count, mode)
    else:  # the fake embedder: the CPU only
        from . import embed_device

        texts = embed_device.synthetic(count)
        began = time.perf_counter()
        embedder.embed(texts, "passage")
        spent = time.perf_counter() - began
        rows = [{"provider": embed_device.CPU, "name": "CPU", "rate": round(count / spent, 1) if spent > 0 else None,
                 "parity": 1.0, "ok": True, "result": "기준", "peak_mb": osdep.peak_rss_mb()}]
    return {"bench": rows, "chunks": count, "device": device_of(embedder), "peak_mb": osdep.peak_rss_mb()}


class Inline:
    """A worker in this process (tests, and a check of the model)."""

    def __init__(self, embedder):
        self.embedder, self.dim = embedder, embedder.dim

    def embed(self, texts: list[str]):
        return self.embedder.embed(texts, "passage")

    def close(self) -> None:
        pass


def _stamp(path: Path) -> tuple:
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return ()


def rebuild_path(path: Path) -> Path:
    """Where 새 만들기 builds: beside the index in use, swapped in only once it is complete."""
    return path.with_name(path.name + ".new")


clock = time.monotonic  # the clock of debouncing, rates and idleness (tests replace it)
PAUSE_POLL = 0.25  # seconds between looks while the job waits (paused, an answer, the battery)


def _now_text() -> str:
    import datetime as dt

    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Job:
    """업데이트 (the chunks of one project that have no vector yet) or 새로 만들기 (all of them, into a
    file of its own that replaces the index only once complete)."""

    def __init__(self, project, model_id: str, dim: int, make_worker=None):
        self.project, self.model_id, self.dim = project, model_id, dim
        self.final = cache_path(project, model_id)
        self.path = self.final
        self.make_worker = make_worker or Shared
        self.cancel = threading.Event()
        self.paused = threading.Event()  # 일시정지: the thread waits, keeping its place
        self.state, self.done, self.total, self.error = "idle", 0, 0, None
        self.finished_for: tuple = ()
        self.thread: threading.Thread | None = None
        self.worker = None
        self.rebuild = False
        self.auto = False  # started on its own (자동 업데이트): it also waits while the PC runs on battery
        self.retry = False  # a person's 업데이트: chunks that failed before are tried again, damaged vectors replaced
        self.waiting: str | None = None  # why it waits now
        self.started = 0.0
        self.made = 0  # chunks embedded by this run (the rate of the time estimate)
        self.busy_seconds = 0.0  # time spent embedding, waits left out (both start again when the device changes)
        self.provider: str | None = None  # the device of the last batch
        self.switched: str | None = None  # why it moved from a graphics device to the CPU
        self.noted: set[str] = set()  # devices written into the index's info
        self.peak_mb: float | None = None  # the most memory its embedding process held (as it reported)

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, rebuild: bool = False, auto: bool = False) -> None:
        self.cancel.clear()
        self.paused.clear()
        self.rebuild, self.auto, self.retry = rebuild, auto, not auto and not rebuild
        self.path = rebuild_path(self.final) if rebuild else self.final
        self.state, self.error, self.waiting = "running", None, None
        self.started, self.made, self.busy_seconds = clock(), 0, 0.0
        self.provider, self.switched, self.noted, self.peak_mb = None, None, set(), None
        if rebuild:
            with _lock(self.path):
                _discard(self.path)
        self.thread = threading.Thread(target=self.run, name="askdb-vectors", daemon=True)
        self.thread.start()

    def stop(self, wait: float = 10) -> None:
        self.cancel.set()
        self.paused.clear()
        worker = self.worker
        if worker is not None:
            worker.close()  # a worker of its own ends now; the shared one finishes its batch (about a second)
        if self.thread is not None:
            self.thread.join(wait)

    def eta(self) -> int | None:
        """Seconds left, from this run's own pace on its present device; None until it has made a batch."""
        if self.made < BATCH or self.busy_seconds <= 0:
            return None
        return max(1, round((self.total - self.done) * self.busy_seconds / self.made))

    def rate(self) -> float | None:
        """Chunks a second on the present device, measured."""
        if self.made < BATCH or self.busy_seconds <= 0:
            return None
        return round(self.made / self.busy_seconds, 1)

    def _embed(self, texts: list[str]):
        """One batch on the worker. A graphics worker that fails as a whole (its process ended: a driver
        reset, a lost device) is replaced by the questions' CPU process and the same batch is done again
        there; the batches already stored stay."""
        from . import embed_device

        try:
            vectors = self.worker.embed(texts)
        except EmbedError as exc:
            provider = getattr(self.worker, "provider", None)
            if (not hasattr(self.worker, "fallback") or not provider or provider == embed_device.CPU
                    or self.cancel.is_set()):
                raise
            self.worker.close()
            self.worker = self.worker.fallback()
            self._switch(f"{embed_device.name(provider)}: {str(exc)[:200]}")
            vectors = self.worker.embed(texts)
        peak = getattr(self.worker, "peak_mb", None)
        if isinstance(peak, (int, float)):
            self.peak_mb = max(self.peak_mb or 0.0, float(peak))
        switched = getattr(self.worker, "switched", None)
        if switched and switched != self.switched:
            self._switch(switched)
        return vectors

    def _switch(self, why: str) -> None:
        self.switched = why
        self.made, self.busy_seconds = 0, 0.0  # the pace of the CPU is another one
        with contextlib.suppress(Exception):
            print(f"askdb: 경고: 그래픽 장치 오류로 CPU로 전환했습니다 ({why})", file=sys.stderr, flush=True)

    def _note_device(self, con) -> None:
        """The devices that made this index's vectors, in its info ('devices'): {provider: {"parity",
        "ort", "at"}}. Vectors of a graphics device count as the CPU's only when its parity check passed."""
        from . import embed_device

        provider = getattr(self.worker, "provider", None) or embed_device.CPU
        self.provider = provider
        if provider in self.noted:
            return
        about = getattr(self.worker, "info", None) or {}
        verdict = (about.get("parity") or {}).get(provider) or {}
        held = con.execute("SELECT v FROM info WHERE k = 'devices'").fetchone()
        try:
            devices = json.loads(held[0]) if held else {}
        except ValueError:
            devices = {}
        devices = devices if isinstance(devices, dict) else {}
        devices[provider] = {"parity": True if provider == embed_device.CPU else bool(verdict.get("ok")),
                             "cos": verdict.get("cos"), "ort": about.get("ort"), "at": _now_text()}
        con.execute("DELETE FROM info WHERE k = 'devices'")
        con.execute("INSERT INTO info VALUES ('devices', ?)", [json.dumps(devices, ensure_ascii=False)])
        self.noted.add(provider)

    def _open(self):
        con = open_cache(self.path, self.model_id, self.dim, create=True)
        if con is None:
            raise EmbedError("색인 파일을 만들지 못했습니다.")
        return con

    def _plan(self) -> list[str]:
        with _lock(self.path):
            con = self._open()
            try:
                with _attached(con, self.project.warehouse):
                    keys = _keys(con)
                    self.total = con.execute(f"SELECT count(DISTINCT hash) FROM {keys}").fetchone()[0]
                    skip = "" if self.retry else "AND hash NOT IN (SELECT hash FROM main.failed) "
                    pending = [row[0] for row in con.execute(
                        f"SELECT hash FROM (SELECT hash, min(chunk_id) AS first FROM {keys} GROUP BY hash) "
                        f"WHERE hash NOT IN (SELECT hash FROM main.vectors) {skip}ORDER BY first").fetchall()]
            finally:
                con.close()
        self.done = self.total - len(pending)
        return pending

    def _repair(self) -> None:
        """A person's 업데이트 also mends what 점검 finds that it can mend: vectors that are not numbers or
        not of unit length, and a chunk with two vectors, are taken out and made again."""
        with _lock(self.path):
            con = self._open()
            try:
                con.execute("BEGIN")
                con.execute(f"DELETE FROM vectors WHERE {BAD_VECTOR} OR hash IN "
                            "(SELECT hash FROM vectors GROUP BY hash HAVING count(*) > 1)")
                con.execute("DELETE FROM failed")
                con.execute("COMMIT")
            finally:
                con.close()

    def _texts(self, hashes: list[str]) -> dict[str, str]:
        with _lock(self.path):
            con = self._open()
            try:
                with _attached(con, self.project.warehouse):
                    return dict(con.execute(
                        f"SELECT k.hash, any_value(substr(c.content, 1, {MAX_CHARS})) FROM {_keys(con)} k "
                        "JOIN wh.docs.chunks c USING (chunk_id) WHERE k.hash IN (SELECT unnest(?::VARCHAR[])) "
                        "GROUP BY k.hash", [hashes]).fetchall())
            finally:
                con.close()

    def _store(self, rows: list[tuple[str, list[float]]], failed: list[str]) -> None:
        with _lock(self.path):
            con = self._open()
            try:
                con.execute("BEGIN")
                con.execute("DELETE FROM vectors WHERE hash IN (SELECT unnest(?::VARCHAR[]))", [[h for h, _ in rows]])
                if rows:
                    con.executemany(f"INSERT INTO vectors VALUES (?, ?::FLOAT[{self.dim}])", rows)
                if failed:
                    con.executemany("INSERT INTO failed VALUES (?)", [[h] for h in failed])
                if rows:
                    self._note_device(con)
                con.execute("COMMIT")
            finally:
                con.close()

    def _finish(self) -> None:
        """Vectors no chunk has any more (files changed or removed) go; the time of this update is kept."""
        with _lock(self.path):
            con = self._open()
            try:
                with _attached(con, self.project.warehouse):
                    keys = _keys(con)
                    con.execute(f"DELETE FROM main.vectors WHERE hash NOT IN (SELECT hash FROM {keys})")
                    con.execute(f"DELETE FROM main.failed WHERE hash NOT IN (SELECT hash FROM {keys})")
                con.execute("DELETE FROM info WHERE k = 'updated_at'")
                con.execute("INSERT INTO info VALUES ('updated_at', ?)", [_now_text()])
                con.execute("CHECKPOINT")
            finally:
                con.close()

    def _swap(self) -> None:
        """The complete new index takes the place of the old one in one step (a rename)."""
        with _lock(self.final), _lock(self.path):
            for attempt in range(20):  # Windows: a reader that has the old file open for a moment
                try:
                    os.replace(self.path, self.final)
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.1)
            with contextlib.suppress(FileNotFoundError):
                self.final.with_name(self.final.name + ".wal").unlink()
        self.path = self.final

    def _why_wait(self) -> str | None:
        if self.paused.is_set():
            return "일시정지함"
        if answering():
            return "질문에 답하는 동안 쉼"
        if self.auto and on_battery():
            return "배터리로 실행 중"
        return None

    def _wait(self) -> None:
        while not self.cancel.is_set() and (why := self._why_wait()):
            self.waiting = why
            self.cancel.wait(PAUSE_POLL)
        self.waiting = None

    def run(self) -> None:
        warehouse = self.project.warehouse
        stamp = _stamp(warehouse)
        ahead = None  # (hashes, future of their texts): read while the worker embeds the batch before
        try:
            import numpy as np

            if self.retry and self.path.is_file() and stamp:
                self._repair()
            pending = self._plan() if stamp else []
            while pending and not self.cancel.is_set():
                self._wait()
                if self.cancel.is_set():
                    break
                size = max(1, int(getattr(self.worker, "batch", BATCH) or BATCH)) if self.worker is not None else BATCH
                batch, pending = pending[:size], pending[size:]
                if ahead is not None and ahead[0] == batch:
                    texts = ahead[1].result()
                else:
                    texts = self._texts(batch)
                ahead = None
                batch = [h for h in batch if h in texts]
                if batch:
                    if self.worker is None:
                        self.worker = self.make_worker()
                        if self.cancel.is_set():
                            break
                    if pending:
                        upcoming = pending[:max(1, int(getattr(self.worker, "batch", BATCH) or BATCH))]
                        ahead = (upcoming, _reader().submit(self._texts, upcoming))
                    began = clock()
                    vectors = self._embed([texts[h] for h in batch])
                    self.busy_seconds += max(0.0, clock() - began)
                    good = [bool(np.all(np.isfinite(vector))) for vector in vectors]
                    rows = [(h, [float(x) for x in vector]) for h, vector, ok in zip(batch, vectors, good) if ok]
                    self._store(rows, [h for h, ok in zip(batch, good) if not ok])
                    self.done += len(batch)
                    self.made += len(batch)
                if _stamp(warehouse) != stamp:  # a sync replaced the warehouse: what is missing now
                    stamp = _stamp(warehouse)
                    pending = self._plan() if stamp else []
                    if ahead is not None:
                        with contextlib.suppress(Exception):
                            ahead[1].result()
                        ahead = None
            if self.cancel.is_set():
                self.state = "stopped"
            else:
                if stamp:
                    self._finish()
                if self.rebuild:
                    self._swap()
                self.state, self.finished_for = "done", stamp
                with contextlib.suppress(Exception):
                    _keep_rate(self.provider, self.rate(), self.peak_mb)
        except Exception as exc:
            if self.cancel.is_set():
                self.state = "stopped"
            else:
                self.state, self.finished_for = "failed", stamp  # not tried again on its own until a sync
                self.error = str(exc)[:300] if isinstance(exc, EmbedError) else f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            if ahead is not None:  # a read of the next texts must not open the file after it is thrown away
                with contextlib.suppress(Exception):
                    ahead[1].result()
            worker, self.worker = self.worker, None
            if worker is not None:
                worker.close()
            if self.rebuild and self.path != self.final:  # cancelled or failed: the index in use is untouched
                with _lock(self.path):
                    _discard(self.path)
                self.path = self.final
            _coverage_cache.pop(str(self.project.root), None)


_reader_pool = None


def _reader():
    """The one thread that reads the next batch's texts while the device works on the present one."""
    global _reader_pool
    if _reader_pool is None:
        from concurrent.futures import ThreadPoolExecutor

        _reader_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="askdb-vectors-read")
    return _reader_pool


# A vector that is not numbers, or not of unit length (e5 and the fake embedder both give unit vectors).
BAD_VECTOR = ("NOT list_bool_and(list_transform(vec::FLOAT[], lambda x: isfinite(x))) "
              "OR abs(list_dot_product(vec::FLOAT[], vec::FLOAT[]) - 1) > 0.02")

_jobs: dict[str, Job] = {}
_jobs_lock = threading.Lock()
_held: set[str] = set()  # projects whose job the person stopped: not started again on its own


def _job(project, key) -> Job:
    name = str(project.root)
    job = _jobs.get(name)
    if job is None or job.model_id != key[0]:
        if job is not None and job.running():
            job.stop()
        job = _jobs[name] = Job(project, *key)
        with _lock(rebuild_path(job.final)):  # a 새로 만들기 the last run of askdb did not finish
            _discard(rebuild_path(job.final))
    job.project = project
    return job


def start(project, auto: bool = True, make_worker=None) -> bool:
    """업데이트: start the job of `project` unless it runs, is not needed, or (`auto`) the person stopped
    it. Never blocks on the model."""
    key = model_key()
    if key is None or not project.warehouse.is_file() or not enabled():
        return False
    _known_add(project)
    with _jobs_lock:
        name = str(project.root)
        if auto and name in _held:
            return False
        _held.discard(name)
        _due.pop(name, None)
        job = _job(project, key)
        if make_worker is not None:
            job.make_worker = make_worker
        if job.running() or (auto and job.state in ("done", "failed") and job.finished_for == _stamp(project.warehouse)):
            if job.running() and not auto:
                job.paused.clear()  # 업데이트 on a paused job goes on with it
            return False
        job.start(auto=auto)
        return True


update = start


def pause(project) -> bool:
    """일시정지: the job waits where it is; 재개 goes on."""
    job = _jobs.get(str(project.root))
    if job is None or not job.running():
        return False
    job.paused.set()
    return True


def resume(project, make_worker=None) -> bool:
    """재개: a paused job goes on; without one, an 업데이트 starts."""
    job = _jobs.get(str(project.root))
    if job is not None and job.running():
        job.paused.clear()
        return True
    return start(project, auto=False, make_worker=make_worker)


def stop(project, hold: bool = True) -> None:
    """중지: the job of `project` ends (a 새로 만들기 is thrown away, the index in use stays); `hold`: it
    is not started again on its own until a person starts it or a sync ends."""
    name = str(project.root)
    with _jobs_lock:
        job = _jobs.get(name)
        if hold:
            _held.add(name)
        _due.pop(name, None)
    if job is not None and job.running():
        job.stop()


def synced(project) -> None:
    """A sync ended: the person's stop no longer holds, and what is new is queued (자동 업데이트)."""
    with _jobs_lock:
        _held.discard(str(project.root))
    request(project)


def stop_all(wait: bool = True) -> None:
    """Every job ends (shutdown, a move of the data folder); they start again on their own later."""
    with _jobs_lock:
        jobs = list(_jobs.values())
        _due.clear()
    for job in jobs:
        job.cancel.set()
        job.paused.clear()
    for job in jobs:
        if job.running():
            job.stop(wait=5 if wait else 0)
    if wait:
        close_service()


def rebuild(project, make_worker=None) -> bool:
    """새로 만들기: every chunk is embedded again into a file of its own, which replaces the index only once
    it is complete. Until then the index in use answers; a failed or stopped rebuild changes nothing."""
    key = model_key()
    if key is None or not project.warehouse.is_file() or not enabled():
        return False
    stop(project, hold=False)
    _known_add(project)
    with _jobs_lock:
        _held.discard(str(project.root))
        job = _job(project, key)
        if make_worker is not None:
            job.make_worker = make_worker
        job.done, job.total, job.finished_for = 0, 0, ()
        job.start(rebuild=True)
    return True


# --- counting ---------------------------------------------------------------------------------

def _counts(project, key) -> dict | None:
    """{"chunks", "indexed", "stale", "failed", "updated_at"} from the files; None when they cannot be read."""
    path = cache_path(project, key[0])
    try:
        with _lock(path):
            con = open_cache(path, key[0], key[1], create=False)
            if con is None:
                return _no_index_counts(project)
            try:
                tables = {row[0] for row in con.execute(
                    "SELECT table_name FROM duckdb_tables() WHERE database_name = current_database()").fetchall()}
                with _attached(con, project.warehouse):
                    keys = _keys(con)
                    chunks, indexed = con.execute(
                        f"SELECT count(DISTINCT k.hash), count(DISTINCT k.hash) FILTER (WHERE k.hash IN "
                        f"(SELECT hash FROM main.vectors)) FROM {keys} k").fetchone()
                    stale = con.execute(f"SELECT count(DISTINCT hash) FROM main.vectors WHERE hash NOT IN "
                                        f"(SELECT hash FROM {keys})").fetchone()[0]
                    failed = con.execute(f"SELECT count(DISTINCT hash) FROM main.failed WHERE hash IN "
                                         f"(SELECT hash FROM {keys}) AND hash NOT IN (SELECT hash FROM main.vectors)"
                                         ).fetchone()[0] if "failed" in tables else 0
                at = con.execute("SELECT v FROM info WHERE k = 'updated_at'").fetchone() if "info" in tables else None
                devices = _devices(con) if "info" in tables else {}
            finally:
                con.close()
    except (Busy, duckdb.Error, OSError):
        return None
    return {"chunks": chunks, "indexed": indexed, "stale": stale, "failed": failed, "updated_at": at[0] if at else None,
            "devices": devices}


def _devices(con) -> dict:
    """The index's info 'devices' (Job._note_device); {} for an index made before 계산 장치 (the CPU)."""
    held = con.execute("SELECT v FROM info WHERE k = 'devices'").fetchone()
    try:
        found = json.loads(held[0]) if held else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _no_index_counts(project) -> dict | None:
    """The counts while there is no index (or none of this model): every chunk is still to be done."""
    try:
        con = duckdb.connect(":memory:")
        try:
            with _attached(con, project.warehouse):
                chunks = con.execute(f"SELECT count(DISTINCT hash) FROM {_keys(con)}").fetchone()[0]
        finally:
            con.close()
    except (duckdb.Error, OSError):
        return None
    return {"chunks": chunks, "indexed": 0, "stale": 0, "failed": 0, "updated_at": None, "devices": {}}


_coverage_cache: dict[str, tuple] = {}  # project -> ((warehouse stamp, index stamp), counts)


def coverage(project, key=None) -> dict | None:
    """_counts, kept while neither file changes (a question asks for it)."""
    key = key or model_key()
    if key is None or not project.warehouse.is_file():
        return None
    path = cache_path(project, key[0])
    stamps = (_stamp(project.warehouse), _stamp(path), _stamp(path.with_name(path.name + ".wal")))
    held = _coverage_cache.get(str(project.root))
    if held and held[0] == stamps:
        return held[1]
    counts = _counts(project, key)
    if counts is not None:
        _coverage_cache[str(project.root)] = (stamps, counts)
    return counts


def partial(project) -> bool:
    """The index is behind the documents: 의미 검색은 아직 일부만 반영됨."""
    job = _jobs.get(str(project.root))
    if job is not None and job.running() and not job.rebuild:
        return job.done < job.total
    counts = coverage(project)
    return bool(counts and counts["indexed"] < counts["chunks"])


# Searches of this session, per project: how many ran by meaning, how many by words alone (no content).
_usage: dict[str, dict] = {}
_usage_lock = threading.Lock()
_warnings: dict[str, dict] = {}


def _count(project, why: str | None) -> None:
    with _usage_lock:
        held = _usage.setdefault(str(project.root), {"meaning": 0, "keyword": 0, "why": {}})
        if why is None:
            held["meaning"] += 1
        else:
            held["keyword"] += 1
            held["why"][why] = held["why"].get(why, 0) + 1


def usage(project) -> dict:
    with _usage_lock:
        held = _usage.get(str(project.root), {"meaning": 0, "keyword": 0, "why": {}})
        out = {"meaning": held["meaning"], "keyword": held["keyword"], "why": dict(held["why"])}
    out["line"] = f"이번 세션에서 의미 검색으로 찾은 횟수 {out['meaning']}회 / 키워드만 사용한 횟수 {out['keyword']}회"
    return out


def _warn(project, text: str) -> None:
    """A search that fell back to words while an index exists: shown, and printed for the log."""
    _warnings[str(project.root)] = {"at": _now_text(), "text": text}
    with contextlib.suppress(Exception):
        print(f"askdb: 경고: {text}", file=sys.stderr, flush=True)


# --- the status line --------------------------------------------------------------------------

def _duration(seconds: int) -> str:
    if seconds < 60:
        return "1분 미만"
    minutes = round(seconds / 60)
    return f"약 {minutes}분" if minutes < 60 else f"약 {minutes // 60}시간 {minutes % 60}분" if minutes % 60 else f"약 {minutes // 60}시간"


def describe(facts: dict) -> dict:
    """The state machine of the status line, from plain facts:
    present, enabled, warehouse, running, rebuild, waiting, paused, stopped, error, done, total, eta,
    chunks, indexed, failed. Returns {"phase", "line", "use", "why", "use_line"}.

    phase: missing · off · empty · running · paused · failed · behind · latest."""
    f = {"present": True, "enabled": True, "warehouse": True, "running": False, "rebuild": False, "waiting": None,
         "paused": False, "stopped": False, "error": None, "done": 0, "total": 0, "eta": None,
         "chunks": 0, "indexed": 0, "failed": 0, **facts}
    behind = max(0, f["chunks"] - f["indexed"] - f["failed"])
    if not f["present"]:
        phase, line = "missing", "모델 없음"
    elif not f["enabled"]:
        phase, line = "off", "꺼짐 (설정에서 꺼 둠)"
    elif f["running"] and (f["paused"] or f["waiting"]):
        # a person's 일시정지 is said first: the job's own reason (battery, an answer) may lag one poll behind
        phase, line = "paused", f"멈춤 ({'일시정지함' if f['paused'] else f['waiting']})"
    elif f["running"]:
        left = f" · {_duration(f['eta'])} 남음" if f["eta"] else " · 남은 시간 계산 중"
        what = "새로 만드는 중" if f["rebuild"] else "색인 중"
        phase, line = "running", f"{what} ({f['done']:,}/{f['total']:,}{left})"
    elif f["error"]:
        phase, line = "failed", f"멈춤 (오류: {f['error']})"
    elif not f["warehouse"] or not f["chunks"]:
        phase, line = "empty", "색인할 자료 없음 (동기화하면 색인합니다)"
    elif f["stopped"] and behind:
        phase, line = "paused", f"멈춤 (중지함 · {behind:,}개 조각이 아직 색인되지 않음)"
    elif behind:
        phase, line = "behind", f"{behind:,}개 조각이 아직 색인되지 않음"
    else:
        phase, line = "latest", "최신"
    if not f["present"]:
        why = "missing"
    elif not f["enabled"]:
        why = "off"
    elif f["indexed"] > 0:  # a 새로 만들기 in progress: the old index answers meanwhile
        why = None
    elif f["running"]:
        why = "running"
    elif f["error"]:
        why = "error"
    else:
        why = "empty"
    use_line = "의미 검색: 사용 중" if why is None else f"의미 검색: 사용 안 함 ({WHY[why]})"
    if why is None and behind:
        use_line += " · 아직 일부만 반영됨"
    return {"phase": phase, "line": line, "use": why is None, "why": why, "use_line": use_line}


BEHIND_NOTE = ("색인이 문서보다 늦으면, 아직 색인되지 않은 조각은 키워드(단어)로만 찾습니다. "
               "이미 색인된 조각은 뜻으로도 찾습니다. 업데이트가 끝나면 모두 뜻으로 찾습니다.")
AUTO_WORDS = {"sync": "동기화 직후", "idle": "유휴일 때만", "off": "끔"}


def status(project) -> dict:
    """What 설정 › 의미 검색, the 자료 screen's line and `askdb embed status` show."""
    key = model_key()
    on = enabled()
    _known_add(project)
    out = {"model": {"name": LABEL, "licence": LICENCE, "present": key is not None,
                     "id": key[0] if key else None, "version": REVISION[:7], "dim": key[1] if key else None},
           "enabled": on, "auto": auto_mode(), "state": "missing" if key is None else "off" if not on else "idle",
           "done": 0, "total": 0, "bytes": 0, "error": None, "rebuild": False, "waiting": None, "eta": None,
           "counts": {"chunks": 0, "indexed": 0, "stale": 0, "failed": 0}, "updated_at": None,
           "usage": usage(project), "warning": _warnings.get(str(project.root)), "note": BEHIND_NOTE}
    facts = {"present": key is not None, "enabled": on, "warehouse": project.warehouse.is_file()}
    if key is not None:
        path = cache_path(project, key[0])
        with contextlib.suppress(OSError):
            out["bytes"] = sum(p.stat().st_size for p in (path, path.with_name(path.name + ".wal")) if p.exists())
        with _jobs_lock:
            job = _jobs.get(str(project.root))
            held = str(project.root) in _held
        counts = coverage(project, key) if facts["warehouse"] else None
        if counts is not None:
            out["counts"] = {k: counts[k] for k in ("chunks", "indexed", "stale", "failed")}
            out["updated_at"] = counts["updated_at"]
            out["done"], out["total"] = counts["indexed"], counts["chunks"]
        facts.update(out["counts"])
        if job is not None and job.model_id == key[0] and job.running():
            out.update(state="paused" if job.paused.is_set() else "running", done=job.done, total=job.total,
                       rebuild=job.rebuild, waiting=job.waiting, eta=job.eta())
            facts.update(running=True, rebuild=job.rebuild, waiting=job.waiting, paused=job.paused.is_set(),
                         done=job.done, total=job.total, eta=out["eta"])
            if not job.rebuild:  # the counts of a running update are the job's own, newer than the files'
                out["counts"]["indexed"] = facts["indexed"] = max(facts["indexed"], job.done - facts["failed"])
                out["counts"]["chunks"] = facts["chunks"] = max(facts["chunks"], job.total)
        elif job is not None and job.model_id == key[0] and job.state == "failed":
            out.update(state="failed", error=job.error)
            facts["error"] = job.error
        elif job is not None and job.model_id == key[0] and job.state == "stopped" or held:
            out["state"] = "stopped"
            facts["stopped"] = True
        elif counts is not None and counts["chunks"] and counts["indexed"] + counts["failed"] >= counts["chunks"]:
            out["state"] = "done"
        mine = job if job is not None and job.model_id == key[0] else None
        out["device"] = device_status(mine, (counts or {}).get("devices") or {})
    if not on:
        out["state"] = "off"
    out["words"] = STATE_WORDS[out["state"]]
    told = describe(facts)
    out.update(phase=told["phase"], line=told["line"], use={"on": told["use"], "why": told["why"],
                                                            "line": told["use_line"]})
    total = out["total"] or 0
    out["percent"] = min(100, int(out["done"] * 100 / total)) if total else (100 if told["phase"] == "latest" else 0)
    return out


# --- 계산 장치 ----------------------------------------------------------------------------------

BENCH_CHUNKS, BENCH_MAX = 200, 5000


def device_status(job=None, devices: dict | None = None) -> dict:
    """`job`: the project's last job (running or ended): its device, its switch to the CPU, its pace."""
    """설정 › 의미 검색 › 계산 장치 and the lines of `askdb embed status`: what the index is made on, what
    could be used, the measured pace, the parity verdicts, and the index's own record of its devices."""
    from . import embed_device as ed

    mode, threads = ed.setting(), ed.threads_setting()
    fake = model_dir() == "fake"
    state = {"available": [ed.CPU]} if fake else ed.load_state()
    available = state.get("available") if isinstance(state.get("available"), list) else None
    role = BUILD if mode != "cpu" and ed.gpu_expected(mode, state) else QUERY
    last = (state.get("last") or {}).get(role) or {}
    if role == BUILD and last.get("mode") != mode:
        last = {}  # chosen under another setting: the next job decides
    running = job is not None and job.running()
    provider = (job.provider if job is not None and job.provider else None) or last.get("provider") or ed.CPU
    reason = last.get("reason")
    if mode == "cpu":
        reason = "설정에서 CPU만 사용"
    elif not running and role == BUILD and on_battery():
        reason, provider = "배터리로 실행 중이라 CPU 사용", ed.CPU
    elif mode != "cpu" and role == QUERY and available is not None and not reason:
        reason = "쓸 수 있는 그래픽 장치 없음" if not ed.candidates(mode, available) else "그래픽 장치가 맞지 않아 CPU 사용"
    switched = (job.switched if job is not None else None) or (last.get("switched") if role == BUILD else None)
    if switched:
        provider = ed.CPU
    rate = job.rate() if running else None
    if rate is None:
        rate = (state.get("rates") or {}).get(provider)
    peak = job.peak_mb if job is not None and job.peak_mb else (state.get("peaks") or {}).get(provider)
    memory = ed.memory_setting()
    verdicts = []
    if available is not None and not fake:
        for gpu in ed.candidates("gpu", available):
            verdict = (state.get("parity") or {}).get(ed.verdict_key(gpu, MODEL_ID, str(state.get("ort"))))
            if isinstance(verdict, dict):
                verdicts.append({"name": ed.name(gpu), "ok": bool(verdict.get("ok")) and not verdict.get("error"),
                                 "cos": verdict.get("cos"), "slower": bool(verdict.get("slower")),
                                 "line": ed.verdict_line(gpu, verdict)})
    shown = [ed.name(p) for p in (available or []) if p != "AzureExecutionProvider"]
    index = ed.index_verdict(devices)
    line = f"계산 장치: {ed.label(provider)}" + (f" ({reason})" if provider == ed.CPU and reason and mode != "cpu" else "")
    return {"setting": mode, "setting_words": ed.MODE_WORDS[mode], "threads_setting": threads,
            "threads": last.get("threads") or ed.cpu_threads(threads), "provider": provider, "name": ed.name(provider),
            "label": ed.label(provider), "line": line, "available": shown,
            "available_line": ("사용 가능한 장치: " + ", ".join(shown)) if available is not None
            else "사용 가능한 장치: 아직 확인하지 않음 (첫 색인이나 장치 시험 때 확인합니다)",
            "reason": reason, "switched": switched,
            "switched_line": f"그래픽 장치 오류로 CPU로 전환했습니다 ({switched})" if switched else None,
            "rate": rate, "rate_line": f"초당 {rate:,.1f}개 조각" if rate else None,
            "parity": verdicts, "parity_line": ("일치 확인: " + " · ".join(v["line"] for v in verdicts)) if verdicts else None,
            "cpu_only": available is not None and not ed.candidates("gpu", available),
            "note": ed.cpu_only_note(available) if available is not None else None, "docs": ed.DOCS,
            "index": index, "query_line": ed.QUERY_LINE, "memory_mb": memory, "peak_mb": peak,
            "memory_line": (f"최대 메모리 {peak:,.0f} MB (한도 {memory:,} MB)" if peak else f"색인 메모리 한도 {memory:,} MB")}


def _keep_rate(provider: str | None, rate: float | None, peak_mb: float | None = None) -> None:
    from . import embed_device as ed

    if not provider or model_dir() == "fake":
        return

    def change(data):
        if rate:
            data.setdefault("rates", {})[provider] = rate
        if peak_mb:
            data.setdefault("peaks", {})[provider] = peak_mb

    ed._save_state(change)


_BENCH_RUNNING = threading.Lock()  # one 장치 시험 at a time: each starts a model worker of its own


def benchmark(device: str = "auto", chunks: int = BENCH_CHUNKS) -> dict:
    """One at a time (`_bench`); a second asked while one runs gets its refusal at once."""
    if not _BENCH_RUNNING.acquire(blocking=False):
        return {"ok": False, "chunks": 0, "device": device, "rows": [], "line": "", "peak_mb": None,
                "error": "장치 시험이 이미 실행 중입니다. 끝난 뒤 다시 시험하세요."}
    try:
        return _bench(device, chunks)
    finally:
        _BENCH_RUNNING.release()


def _bench(device: str = "auto", chunks: int = BENCH_CHUNKS) -> dict:
    """장치 시험: `chunks` synthetic passages (never the documents) on the CPU and on each graphics provider
    found, in a process of its own. {"ok", "chunks", "device", "rows": [{"provider", "name", "rate",
    "parity", "ok", "result"}], "line", "error"}."""
    from . import embed_device as ed

    count = max(1, min(BENCH_MAX, int(chunks or BENCH_CHUNKS)))
    device = device if device in ed.MODES else "auto"
    out = {"ok": False, "chunks": count, "device": device, "rows": [], "line": "", "error": None, "peak_mb": None}
    found = model_dir()
    try:
        if found is None:
            raise EmbedError("의미 검색 모델 파일이 없습니다.")
        if found == "fake":
            reply = _bench_reply(FakeEmbedder(), {"chunks": count, "device": device})
        else:
            worker = Worker(MODEL_ID, DIM, BENCH, "cpu")
            try:
                reply = worker.benchmark(count, device)
            finally:
                worker.close()
        rows = [row for row in reply.get("bench") or [] if isinstance(row, dict)]
        if device == "gpu":
            rows = [row for row in rows if row.get("provider") != ed.CPU] or rows
        out["rows"] = rows
        out["ok"] = bool(rows)
        cpu = next((row for row in rows if row.get("provider") == ed.CPU), None)
        if cpu is not None:
            _keep_rate(ed.CPU, cpu.get("rate"))
        out["peak_mb"] = reply.get("peak_mb")
        parts = [f"{row['name']} 초당 {row['rate']:,.1f}개 ({row['result']})" if row.get("rate") else
                 f"{row['name']} ({row['result']})" for row in rows]
        out["line"] = f"장치 시험 ({count:,}개 조각): " + " · ".join(parts)
        if out["peak_mb"]:
            out["line"] += f" · 최대 메모리 {out['peak_mb']:,.0f} MB"
        if not any(row.get("provider") != ed.CPU for row in rows) and device != "cpu":
            out["line"] += " · 그래픽 장치 없음"
    except EmbedError as exc:
        out["error"] = str(exc)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    if out["error"]:
        out["line"] = f"장치 시험 실패: {out['error']}"
    return out


# --- 점검 -------------------------------------------------------------------------------------

def verify(project) -> dict:
    """점검: is the index whole? {"ok", "problems": [{"code", "words", "count"}], "fix": "update" |
    "rebuild" | None, "line"}. Reads only."""
    key = model_key()
    problems: list[dict] = []

    def problem(code: str, words: str, count: int = 1, fix: str = "update") -> None:
        problems.append({"code": code, "words": words, "count": int(count), "fix": fix})

    if key is None:
        problem("no_model", "의미 검색 모델 파일이 없습니다.", fix="")
    elif not project.warehouse.is_file():
        problem("no_documents", "색인할 자료가 없습니다. 먼저 동기화하세요.", fix="")
    else:
        path = cache_path(project, key[0])
        if not path.is_file():
            problem("no_index", "색인이 아직 없습니다.")
        else:
            _check_file(project, path, key, problem)
    fixes = {p["fix"] for p in problems}
    fix = "rebuild" if "rebuild" in fixes else "update" if "update" in fixes else None
    if not problems:
        line = "점검 결과: 문제 없음"
    else:
        line = "점검 결과: " + " · ".join(p["words"] for p in problems)
    return {"ok": not problems, "problems": problems, "fix": fix, "line": line,
            "fix_words": {"update": "업데이트로 고치기", "rebuild": "새로 만들기", None: ""}[fix]}


def _check_file(project, path: Path, key, problem) -> None:
    try:
        with _lock(path):
            con = duckdb.connect(str(path), read_only=True)
            try:
                tables = {row[0] for row in con.execute(
                    "SELECT table_name FROM duckdb_tables() WHERE database_name = current_database()").fetchall()}
                if not {"meta", "vectors"} <= tables:
                    problem("damaged", "색인 파일의 구조가 깨졌습니다.", fix="rebuild")
                    return
                held = con.execute("SELECT model, dim FROM meta").fetchall()
                if len(held) != 1 or held[0][0] != key[0]:
                    problem("model", f"다른 모델로 만든 색인입니다 ({held[0][0] if held else '알 수 없음'}).", fix="rebuild")
                    return
                column = con.execute("SELECT data_type FROM duckdb_columns() WHERE table_name = 'vectors' "
                                     "AND column_name = 'vec' AND database_name = current_database()").fetchone()
                if held[0][1] != key[1] or not column or column[0] != f"FLOAT[{key[1]}]":
                    problem("dimension", f"벡터 길이가 모델({key[1]})과 다릅니다.", fix="rebuild")
                    return
                devices = _devices(con) if "info" in tables else {}
                bad = con.execute(f"SELECT count(*) FROM vectors WHERE {BAD_VECTOR}").fetchone()[0]
                twice = con.execute("SELECT count(*) FROM (SELECT hash FROM vectors GROUP BY hash "
                                    "HAVING count(*) > 1)").fetchone()[0]
                with _attached(con, project.warehouse):
                    keys = _keys(con)
                    missing = con.execute(f"SELECT count(DISTINCT hash) FROM {keys} WHERE hash NOT IN "
                                          "(SELECT hash FROM main.vectors)").fetchone()[0]
                    orphan = con.execute(f"SELECT count(DISTINCT hash) FROM main.vectors WHERE hash NOT IN "
                                         f"(SELECT hash FROM {keys})").fetchone()[0]
            finally:
                con.close()
    except duckdb.Error as exc:
        if "lock" in str(exc).lower():
            problem("busy", "다른 프로그램이 색인 파일을 쓰고 있어 점검하지 못했습니다.", fix="")
        else:
            problem("damaged", "색인 파일을 열 수 없습니다 (깨짐).", fix="rebuild")
        return
    from . import embed_device

    told = embed_device.index_verdict(devices)
    if not told["ok"]:
        problem("device", told["line"], fix="rebuild")
    if bad:
        problem("bad", f"숫자가 아니거나 길이가 맞지 않는 벡터 {bad:,}개", bad)
    if twice:
        problem("duplicate", f"한 조각에 벡터가 둘 이상인 경우 {twice:,}개", twice)
    if missing:
        problem("missing", f"색인되지 않은 조각 {missing:,}개", missing)
    if orphan:
        problem("orphan", f"어느 자료에도 없는 벡터 {orphan:,}개", orphan)


# --- 의미 검색 시험 ---------------------------------------------------------------------------

# Three passages and, for each, a question that shares no word with it but means the same.
SELFTEST_PASSAGES = ["급여는 매월 25일에 지급됩니다.", "반품은 구매 후 7일 안에 신청할 수 있습니다.", "점심 메뉴는 매일 바뀝니다."]
SELFTEST_QUERIES = [("월급은 언제 들어오나요?", 0), ("Can I get a refund?", 1), ("오늘 점심 메뉴 알려 줘", 2)]


def _embedder_for_test():
    found = model_dir()
    if found is None:
        raise EmbedError("의미 검색 모델 파일이 없습니다.")
    if found == "fake":
        return FakeEmbedder(), (FakeEmbedder().id, FakeEmbedder().dim)
    key = (MODEL_ID, DIM)

    class Via:
        def embed(self, texts, kind="passage"):
            return service().embed(texts, kind)

    return Via(), key


def selftest(embedder=None) -> dict:
    """의미 검색 시험: embed the fixed sentences and check that each question's nearest passage is its
    paraphrase. {"ok", "model", "version", "dim", "ms_per_chunk", "checks": [...], "line", "error"}."""
    out = {"ok": False, "model": None, "version": REVISION[:7], "dim": None, "ms_per_chunk": None, "checks": [],
           "error": None}
    try:
        if embedder is None:
            embedder, key = _embedder_for_test()
        else:
            key = (embedder.id, embedder.dim)
        out["model"], out["dim"] = key
        began = time.perf_counter()
        passages = embedder.embed(SELFTEST_PASSAGES, "passage")
        questions = embedder.embed([q for q, _ in SELFTEST_QUERIES], "query")
        spent = time.perf_counter() - began
        count = len(SELFTEST_PASSAGES) + len(SELFTEST_QUERIES)
        out["ms_per_chunk"] = round(spent * 1000 / count, 1)
        if passages.shape[1] != key[1]:
            raise EmbedError(f"벡터 길이가 {passages.shape[1]}로, 모델({key[1]})과 다릅니다.")
        for (asked, right), vector in zip(SELFTEST_QUERIES, questions):
            scores = passages @ vector
            got = int(scores.argmax())
            out["checks"].append({"query": asked, "expected": SELFTEST_PASSAGES[right], "got": SELFTEST_PASSAGES[got],
                                  "score": round(float(scores[got]), 4), "ok": got == right})
        out["ok"] = all(check["ok"] for check in out["checks"])
    except EmbedError as exc:
        out["error"] = str(exc)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    passed = sum(1 for check in out["checks"] if check["ok"])
    if out["error"]:
        out["line"] = f"시험 실패: {out['error']}"
    else:
        out["line"] = (f"시험 {'통과' if out['ok'] else '실패'}: {passed}/{len(SELFTEST_QUERIES)} 문장이 맞는 짝을 찾음 · "
                       f"{out['model']} · {out['dim']}차원 · 조각당 {out['ms_per_chunk']}ms")
    return out


# --- 자동 업데이트 ------------------------------------------------------------------------------

AUTO_MODES = ("sync", "idle", "off")
DEBOUNCE = 20.0  # seconds after the last change before an automatic update starts
MAX_WAIT = 120.0  # however many changes keep coming, it starts this long after the first one
IDLE_AFTER = 120.0  # 유휴일 때만: no question for this long
PUMP_EVERY = 5.0  # seconds between looks of the background pass

_due: dict[str, tuple[float, float]] = {}  # project -> (when it may start, when the first change came)
_known: dict[str, object] = {}  # projects seen: their warehouse is watched for changes
_answering = 0
_last_activity = -1e18
_state_lock = threading.Lock()
AUTO_THREAD = True  # tests turn the background pass off and call pump() with their own clock
_pumper: threading.Thread | None = None


def auto_mode() -> str:
    """The setting 자동 업데이트: 동기화 직후 (sync, the default) · 유휴일 때만 (idle) · 끔 (off)."""
    from . import backends

    value = backends.load_settings()[0].get("semantic_auto", "sync")
    return value if value in AUTO_MODES else "sync"


def answering() -> bool:
    return _answering > 0


@contextlib.contextmanager
def answer_running():
    """Around an answer: the background job waits, and 유휴일 때만 counts from its end."""
    global _answering, _last_activity
    with _state_lock:
        _answering += 1
        _last_activity = clock()
    try:
        yield
    finally:
        with _state_lock:
            _answering -= 1
            _last_activity = clock()


def _known_add(project) -> None:
    _known[str(project.root)] = project
    _ensure_pumper()


def request(project, now: float | None = None) -> None:
    """Changed text (a sync, a saved page): an automatic update is queued. Many changes close together
    become one run: it starts DEBOUNCE after the last of them, at most MAX_WAIT after the first."""
    now = clock() if now is None else now
    name = str(project.root)
    _known_add(project)
    with _jobs_lock:
        due, first = _due.get(name, (0.0, now))
        _due[name] = (min(now + DEBOUNCE, first + MAX_WAIT), first)


def _changed(project) -> bool:
    job = _jobs.get(str(project.root))
    stamp = _stamp(project.warehouse)
    if not stamp:
        return False
    if job is None:
        return coverage(project) is None or partial(project)  # never run in this session: only when behind
    return not job.running() and job.finished_for != stamp


def pump(projects=(), now: float | None = None) -> list[str]:
    """The background pass: queue the projects whose warehouse changed, start those whose time came.
    Returns the projects started."""
    now = clock() if now is None else now
    for project in projects:
        _known[str(project.root)] = project
    mode = auto_mode()
    if mode == "off" or not enabled() or model_key() is None:
        return []
    for name, project in list(_known.items()):
        with contextlib.suppress(Exception):
            if name not in _due and name not in _held and _changed(project):
                request(project, now)
    started = []
    for name, (due, _) in list(_due.items()):
        if now < due:
            continue
        if mode == "idle" and (answering() or now - _last_activity < IDLE_AFTER):
            continue
        project = _known.get(name)
        if project is None:
            _due.pop(name, None)
            continue
        with contextlib.suppress(Exception):
            if start(project, auto=True):
                started.append(name)
        _due.pop(name, None)
    return started


def tick(projects) -> None:
    """The scheduler's pass (every minute): the projects of the server are watched."""
    with contextlib.suppress(Exception):
        pump(projects)


def _ensure_pumper() -> None:
    global _pumper
    if not AUTO_THREAD or (_pumper is not None and _pumper.is_alive()):
        return
    with _state_lock:
        if _pumper is not None and _pumper.is_alive():
            return

        def loop() -> None:
            while AUTO_THREAD:
                time.sleep(PUMP_EVERY)
                with contextlib.suppress(Exception):
                    pump()

        _pumper = threading.Thread(target=loop, name="askdb-vectors-auto", daemon=True)
        _pumper.start()


# --- the battery ------------------------------------------------------------------------------

_battery: tuple[float, bool] = (-1e18, False)


def on_battery() -> bool:
    """Whether the PC runs on its battery now, where that can be told (else False). Looked at once a minute."""
    global _battery
    now = time.monotonic()
    if now - _battery[0] < 60:
        return _battery[1]
    found = False
    with contextlib.suppress(Exception):
        found = osdep.on_battery()
    _battery = (now, found)
    return found


def wait_idle(project, seconds: float = 30) -> None:
    """For tests: until the job of `project` has ended."""
    job = _jobs.get(str(project.root))
    end = time.monotonic() + seconds
    while job is not None and job.running() and time.monotonic() < end:
        time.sleep(0.02)
